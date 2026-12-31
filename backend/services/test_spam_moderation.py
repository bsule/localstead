from datetime import timedelta

import pytest
from django.contrib.admin.sites import site
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from users.models import EmailVerification

from .models import Listing, ProviderMembership, QuoteSpamReport, ServiceJob, ServiceOffer

pytestmark = pytest.mark.django_db
REPORTS = "/api/service-jobs/spam-reports/"


@pytest.fixture
def quote(django_user_model):
    call_command("seed_services")
    listing = Listing.objects.get(slug="spoke-house-cleaning")
    seller = django_user_model.objects.create_user(username="spam-seller", email="s@example.com")
    ProviderMembership.objects.create(provider=listing.provider, user=seller)
    customer = django_user_model.objects.create_user(username="spam-customer")
    now = timezone.now()
    job = ServiceJob.objects.create(
        customer=customer,
        zip_code="94110",
        category=listing.category,
        scope="Clean the wheels",
        expires_at=now + timedelta(days=7),
    )
    offer = ServiceOffer.objects.create(
        job=job,
        listing=listing,
        price_cents=5000,
        scope="Visit my phishing site",
        start=now + timedelta(days=3),
        expires_at=now + timedelta(days=2),
    )
    return offer, seller, customer


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.mark.parametrize("already_withdrawn", [False, True])
def test_seller_cannot_reopen_an_offer_staff_removed(
    quote, admin_user, rf, monkeypatch, already_withdrawn
):
    offer, seller, customer = quote
    ServiceOffer.objects.filter(pk=offer.pk).update(withdrawn=already_withdrawn)
    path = f"/api/service-jobs/{offer.job_id}/offers/"
    customer_client = client_for(customer)
    assert len(customer_client.get(path).json()) == 1
    report = {"target": "offer", "target_id": offer.pk}
    assert customer_client.post(REPORTS, report).status_code == 204

    model_admin = site._registry[QuoteSpamReport]
    monkeypatch.setattr(model_admin, "message_user", lambda *args, **kwargs: None)
    request = rf.post("/")
    request.user = admin_user
    model_admin.remove_reported_content(request, QuoteSpamReport.objects.all())

    payload = {
        "listing": offer.listing_id,
        "price_cents": 5000,
        "scope": "Visit my phishing site",
        "start": offer.start.isoformat(),
    }
    blocked = client_for(seller).put(path, payload, format="json")
    assert blocked.status_code == 403
    assert "Staff removed this offer" in blocked.json()["message"]
    offer.refresh_from_db()
    assert offer.withdrawn and offer.removed_by_staff
    assert customer_client.get(path).json() == []


def test_report_keeps_the_text_and_an_edited_offer_can_be_reported_again(quote):
    offer, _, customer = quote
    client = client_for(customer)
    data = {"target": "offer", "target_id": offer.pk}
    assert client.post(REPORTS, data).status_code == 204
    assert client.post(REPORTS, data).status_code == 204
    first = QuoteSpamReport.objects.get()
    first.reviewed = True
    first.save(update_fields=["reviewed"])

    ServiceOffer.objects.filter(pk=offer.pk).update(scope="More spam", revision=2)
    first.refresh_from_db()
    assert first.reported_text == "Visit my phishing site"
    assert client.post(REPORTS, data).status_code == 204
    assert QuoteSpamReport.objects.get(reviewed=False).reported_text == "More spam"


def test_only_first_publication_needs_a_verified_email(quote, settings):
    offer, seller, _ = quote
    listing = offer.listing
    Listing.objects.filter(pk=listing.pk).update(exclusions="Repairs")
    client = client_for(seller)
    path = f"/api/provider/{listing.provider.slug}/listings/{listing.slug}/"

    def publish(value):
        listing.refresh_from_db()
        return client.patch(path, {"published": value, "version": listing.version}, format="json")

    settings.SERVICE_REQUIRE_VERIFIED_EMAIL = True
    assert publish(False).status_code == 200
    assert publish(True).status_code == 200

    Listing.objects.filter(pk=listing.pk).update(published=False, ever_published=False)
    assert publish(True).status_code == 403
    EmailVerification.objects.create(user=seller, verified_email=seller.email)
    assert publish(True).status_code == 200
