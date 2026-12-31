from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.email_verification import require_verified_email

from .abuse_observation import check_submission_limit, observe_submission, require_submission_access
from .availability import occupied_interval
from .booking_views import Conflict, snapshot_terms, validate_slot
from .models import (
    Booking,
    Listing,
    Provider,
    ProviderMembership,
    QuoteSpamReport,
    ServiceJob,
    ServiceOffer,
)
from .notifications import record_event


class JobDetails(serializers.ModelSerializer):
    request_key = serializers.UUIDField(write_only=True, required=False)
    service_address = serializers.CharField(
        write_only=True, required=False, allow_blank=True, max_length=240
    )
    in_home = serializers.SerializerMethodField()

    def get_in_home(self, job) -> bool:
        return bool(job.service_address)

    zip_code = serializers.RegexField(r"^[0-9]{5}$")
    id = serializers.IntegerField(read_only=True)
    status = serializers.SerializerMethodField()

    @extend_schema_field(serializers.ChoiceField(choices=("open", "booked", "closed", "expired")))
    def get_status(self, job):
        if job.booking_id:
            return "booked"
        if job.closed:
            return "closed"
        return "expired" if job.expires_at <= timezone.now() else "open"

    @staticmethod
    def validate_coverage(attrs):
        listings = Listing.objects.filter(
            published=True,
            provider__approved=True,
            provider__coverage__zip_code=attrs["zip_code"],
            category__iexact=attrs["category"],
        )
        if attrs.get("service_address"):
            listings = listings.filter(offers_in_home=True)
        if not listings.exists():
            raise ValidationError(
                {
                    "zip_code": "No providers offer this service in that ZIP code yet. "
                    "Try a nearby ZIP code or another category."
                }
            )

    class Meta:
        model = ServiceJob
        fields = (
            "id",
            "request_key",
            "zip_code",
            "category",
            "scope",
            "expires_at",
            "closed",
            "booking",
            "service_address",
            "in_home",
            "status",
        )
        read_only_fields = ("expires_at", "closed", "booking")


class OfferDetails(serializers.ModelSerializer):
    id = serializers.IntegerField(read_only=True)
    revision = serializers.IntegerField(read_only=True)
    provider_name = serializers.CharField(source="listing.provider.name", read_only=True)
    timezone = serializers.CharField(source="listing.provider.timezone", read_only=True)
    price_cents = serializers.IntegerField(min_value=1, max_value=10000000)
    status = serializers.SerializerMethodField()

    @extend_schema_field(
        serializers.ChoiceField(choices=("open", "withdrawn", "expired", "accepted", "closed"))
    )
    def get_status(self, offer):
        job = offer.job
        if job.accepted_offer_id == offer.pk:
            return "accepted"
        if offer.withdrawn:
            return "withdrawn"
        if job.closed:
            return "closed"
        return "expired" if min(offer.expires_at, job.expires_at) <= timezone.now() else "open"

    class Meta:
        model = ServiceOffer
        fields = (
            "id",
            "listing",
            "provider_name",
            "timezone",
            "price_cents",
            "scope",
            "start",
            "expires_at",
            "withdrawn",
            "revision",
            "status",
        )
        read_only_fields = ("expires_at",)


def eligible(user, job):
    listings = Listing.objects.filter(
        published=True,
        provider__approved=True,
        provider__memberships__user=user,
        provider__memberships__role__in=("owner", "manager"),
        provider__coverage__zip_code=job.zip_code,
        category__iexact=job.category,
    )

    return listings.filter(offers_in_home=True) if job.service_address else listings


class JobsView(APIView):
    throttle_scope = "service_write"
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=JobDetails(many=True))
    def get(self, request):
        return Response(
            JobDetails(
                ServiceJob.objects.filter(customer=request.user).order_by("-pk"), many=True
            ).data
        )

    @extend_schema(request=JobDetails, responses={201: JobDetails})
    @transaction.atomic
    def post(self, request):
        form = JobDetails(data=request.data)
        form.is_valid(raise_exception=True)
        type(request.user).objects.select_for_update().get(pk=request.user.pk)
        request_key = form.validated_data.get("request_key")
        if request_key:
            existing = ServiceJob.objects.filter(
                customer=request.user, request_key=request_key
            ).first()
            if existing:
                if any(
                    getattr(existing, field) != form.validated_data.get(field, "")
                    for field in ("category", "zip_code", "scope", "service_address")
                ):
                    raise Conflict("This request key was already used.", "idempotency_conflict")
                return Response(JobDetails(existing).data, status=201)
        check_submission_limit(
            "quote_requested",
            actor_id=request.user.pk,
            count=ServiceJob.objects.filter(
                customer=request.user,
                closed=False,
                booking__isnull=True,
                expires_at__gt=timezone.now(),
            ).count(),
            limit=settings.SERVICE_OPEN_QUOTE_LIMIT,
            message="You have too many open quote requests. Close a request before posting another.",
        )
        require_submission_access(request.user)
        require_verified_email(request.user)
        form.validate_coverage(form.validated_data)
        job = form.save(customer=request.user, expires_at=timezone.now() + timedelta(days=7))
        observe_submission("quote_requested", actor_id=request.user.pk, record_id=job.pk)
        return Response(form.data, status=201)


class OfferableListing(serializers.Serializer):
    id = serializers.IntegerField()
    title = serializers.CharField()


class MatchingJob(JobDetails):
    listings = serializers.SerializerMethodField()

    @extend_schema_field(OfferableListing(many=True))
    def get_listings(self, job):
        return list(eligible(self.context["user"], job).values("id", "title"))

    class Meta(JobDetails.Meta):
        fields = (*JobDetails.Meta.fields, "listings")


class MatchingJobsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=MatchingJob(many=True))
    def get(self, request):
        listings = Listing.objects.filter(
            published=True,
            provider__approved=True,
            provider__memberships__user=request.user,
            provider__memberships__role__in=("owner", "manager"),
        )

        matches = listings.filter(
            provider__coverage__zip_code=OuterRef("zip_code"), category__iexact=OuterRef("category")
        )
        jobs = (
            ServiceJob.objects.filter(
                (Q(service_address="") & Exists(matches))
                | (~Q(service_address="") & Exists(matches.filter(offers_in_home=True))),
                closed=False,
                expires_at__gt=timezone.now(),
            )
            .exclude(customer=request.user)
            .order_by("-pk")[:100]
        )
        return Response(MatchingJob(jobs, many=True, context={"user": request.user}).data)


def add_travel_buffers(listing, job):
    """In-home visits reserve the listing's travel time on both sides."""
    if job.service_address:
        listing.buffer_before = max(listing.travel_minutes, listing.buffer_before)
        listing.buffer_after = max(listing.travel_minutes, listing.buffer_after)


class JobOffersView(APIView):
    throttle_scope = "service_write"
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=OfferDetails(many=True))
    def get(self, request, pk):
        job = get_object_or_404(ServiceJob, pk=pk)
        offers = job.offers.select_related("listing__provider", "job").order_by("price_cents", "pk")
        if job.customer_id != request.user.pk:
            offers = offers.filter(listing__in=eligible(request.user, job))
        else:
            offers = offers.filter(removed_by_staff=False)
        return Response(OfferDetails(offers, many=True).data)

    @extend_schema(request=OfferDetails, responses=OfferDetails)
    @transaction.atomic
    def put(self, request, pk):
        job = get_object_or_404(ServiceJob.objects.select_for_update(), pk=pk)
        if job.customer_id == request.user.pk:
            raise ValidationError("You cannot quote your own job.")
        if job.closed or job.expires_at <= timezone.now():
            raise Conflict("This job is closed.")
        form = OfferDetails(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        listing = get_object_or_404(eligible(request.user, job), pk=data["listing"].pk)
        listing.provider = Provider.objects.select_for_update().get(pk=listing.provider_id)
        listing.refresh_from_db()
        add_travel_buffers(listing, job)
        existing = job.offers.filter(listing=listing).first()
        if existing and existing.removed_by_staff:
            raise PermissionDenied("Staff removed this offer. Contact support for help.")
        if not data.get("withdrawn", False):
            require_submission_access(request.user)
            require_verified_email(request.user)
            validate_slot(listing, data["start"])
        elif not existing:
            raise ValidationError("There is no offer to withdraw.")
        recent_contacts = ServiceOffer.objects.filter(
            listing__provider_id=listing.provider_id,
            created_at__gte=timezone.now() - timedelta(days=1),
        )
        if not existing and not recent_contacts.filter(job=job).exists():
            check_submission_limit(
                "offer_created",
                actor_id=request.user.pk,
                provider_id=listing.provider_id,
                count=recent_contacts.values("job_id").distinct().count(),
                limit=settings.SERVICE_DAILY_OFFER_CONTACT_LIMIT,
                message="Your workshop has reached its offer limit for the past 24 hours.",
            )
        offer, created = ServiceOffer.objects.update_or_create(
            job=job,
            listing=listing,
            defaults={
                "price_cents": data["price_cents"],
                "scope": data["scope"],
                "start": data["start"],
                "expires_at": min(
                    job.expires_at, data["start"], timezone.now() + timedelta(days=2)
                ),
                "withdrawn": data.get("withdrawn", False),
                "revision": existing.revision + 1 if existing else 1,
            },
        )
        if created:
            observe_submission(
                "offer_created",
                actor_id=request.user.pk,
                record_id=offer.pk,
                provider_id=listing.provider_id,
            )
        return Response(OfferDetails(offer).data)


class OfferAcceptance(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)


class AcceptOfferView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=OfferAcceptance, responses=JobDetails)
    @transaction.atomic
    def post(self, request, pk, offer_id):
        job = get_object_or_404(
            ServiceJob.objects.select_for_update(), pk=pk, customer=request.user
        )
        form = OfferAcceptance(data=request.data)
        form.is_valid(raise_exception=True)
        offer = get_object_or_404(job.offers.select_related("listing"), pk=offer_id)
        if job.accepted_offer_id == offer.pk and offer.revision == form.validated_data["revision"]:
            return Response(JobDetails(job).data)
        now = timezone.now()
        still_open = [
            other.pk
            for other in job.offers.filter(withdrawn=False, expires_at__gt=now).exclude(pk=offer.pk)
        ]
        if job.closed or offer.withdrawn or min(job.expires_at, offer.expires_at) <= now:
            raise Conflict(
                "This offer is no longer open."
                + (
                    f" {len(still_open)} other offer(s) are still open."
                    if still_open and not job.closed
                    else ""
                ),
                details={"open_offers": [] if job.closed else still_open},
            )
        if offer.revision != form.validated_data["revision"]:
            raise Conflict(
                "The provider changed this offer after you opened it. Review the latest "
                "version before accepting.",
                "stale_version",
                {"open_offers": [offer.pk, *still_open]},
            )
        listing = offer.listing
        listing.provider = Provider.objects.select_for_update().get(pk=listing.provider_id)
        listing.refresh_from_db()
        if (
            not listing.provider.coverage.filter(zip_code=job.zip_code).exists()
            or listing.category.casefold() != job.category.casefold()
        ):
            raise Conflict("The provider no longer covers this job.")
        if job.service_address and not listing.offers_in_home:
            raise Conflict("This provider no longer offers in-home work.")
        add_travel_buffers(listing, job)
        staff_calendar_id = validate_slot(listing, offer.start)
        end, left, right = occupied_interval(
            offer.start, listing.duration_minutes, listing.buffer_before, listing.buffer_after
        )
        job.booking = Booking.objects.create(
            provider=listing.provider,
            listing=listing,
            customer=request.user,
            start=offer.start,
            requested_start=offer.start,
            end=end,
            occupied_start=left,
            occupied_end=right,
            deadline=offer.start,
            status=Booking.Status.CONFIRMED,
            staff_calendar_id=staff_calendar_id,
            service_address=job.service_address,
            request_key=uuid4(),
            **{
                **snapshot_terms(listing, in_home=bool(job.service_address)),
                "scope": offer.scope,
                "price_cents": offer.price_cents,
            },
        )
        job.closed = True
        job.accepted_offer = offer
        job.save(update_fields=["closed", "booking", "accepted_offer"])
        record_event(booking=job.booking, action="accept", actor=request.user)
        return Response(JobDetails(job).data)


class CloseJobView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses=JobDetails)
    @transaction.atomic
    def post(self, request, pk):
        job = get_object_or_404(
            ServiceJob.objects.select_for_update(), pk=pk, customer=request.user
        )
        if job.booking_id:
            raise Conflict("Manage confirmed work from your appointments.")
        if not job.closed:
            job.closed = True
            job.save(update_fields=["closed"])
        return Response(JobDetails(job).data)


class WithdrawOfferView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=OfferAcceptance, responses=OfferDetails)
    @transaction.atomic
    def post(self, request, pk, offer_id):
        job = get_object_or_404(ServiceJob.objects.select_for_update(), pk=pk)
        offer = get_object_or_404(
            job.offers.filter(
                listing__provider__memberships__user=request.user,
                listing__provider__memberships__role__in=ProviderMembership.LISTING_ROLES,
            ),
            pk=offer_id,
        )
        form = OfferAcceptance(data=request.data)
        form.is_valid(raise_exception=True)
        if job.closed or offer.revision != form.validated_data["revision"]:
            raise Conflict("This offer changed or the job is closed.")
        offer.withdrawn = True
        offer.revision += 1
        offer.save(update_fields=["withdrawn", "revision"])
        return Response(OfferDetails(offer).data)


class QuoteSpamReportWrite(serializers.Serializer):
    target = serializers.ChoiceField(choices=QuoteSpamReport.Target.choices)
    target_id = serializers.IntegerField(min_value=1)


class QuoteSpamReportView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_scope = "service_write"

    @extend_schema(request=QuoteSpamReportWrite, responses={204: None})
    def post(self, request):
        form = QuoteSpamReportWrite(data=request.data)
        form.is_valid(raise_exception=True)
        target = form.validated_data["target"]
        target_id = form.validated_data["target_id"]
        if target == QuoteSpamReport.Target.OFFER:
            offer = get_object_or_404(
                ServiceOffer, pk=target_id, job__customer=request.user, removed_by_staff=False
            )
            revision, text = offer.revision, offer.scope
        else:
            job = get_object_or_404(ServiceJob, pk=target_id)
            if job.customer_id == request.user.pk or not eligible(request.user, job).exists():
                raise Http404
            revision, text = 1, job.scope
        QuoteSpamReport.objects.get_or_create(
            reporter=request.user,
            target=target,
            target_id=target_id,
            target_revision=revision,
            defaults={"reported_text": text},
        )
        return Response(status=204)
