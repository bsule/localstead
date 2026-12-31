from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import EmailVerification

SALT = "localstead-email-verification"


def require_verified_email(user):
    if (
        settings.SERVICE_REQUIRE_VERIFIED_EMAIL
        and not EmailVerification.objects.filter(user=user, verified_email__iexact=user.email)
        .exclude(verified_email="")
        .exists()
    ):
        raise PermissionDenied("Verify your email from the Localstead account menu first.")


@transaction.atomic
def send_verification(user):
    """Email a link when one is due, and say what happened."""
    if not user.email:
        raise ValidationError("Add an email address to your account first.")
    verification, _ = EmailVerification.objects.select_for_update().get_or_create(user=user)
    now = timezone.now()
    if verification.verified_email.casefold() == user.email.casefold():
        return "already_verified"
    if verification.sent_at and (now - verification.sent_at).total_seconds() < 60:
        return "cooldown"
    verification.sent_at = now
    verification.save(update_fields=["sent_at"])
    token = signing.dumps([user.pk, user.email, now.isoformat()], salt=SALT)
    query = urlencode({"token": token})
    link = f"{settings.SERVICE_WEB_ORIGIN}/services/verify-email?{query}"
    send_mail(
        "Verify your Localstead email",
        f"Confirm your email address using this link within 24 hours.\n\n{link}",
        None,
        [user.email],
    )
    return "sent"


@transaction.atomic
def confirm_verification(token):
    try:
        user_id, email, sent_at = signing.loads(token, salt=SALT, max_age=86400)
    except signing.BadSignature:
        raise ValidationError("This verification link is invalid or has expired.") from None
    verification = (
        EmailVerification.objects.select_for_update()
        .filter(user_id=user_id, user__email=email)
        .first()
    )
    if (
        not verification
        or not verification.sent_at
        or verification.sent_at.isoformat() != sent_at
        or verification.verified_email == email
    ):
        raise ValidationError("This verification link is invalid or has expired.")
    verification.verified_email = email
    verification.save(update_fields=["verified_email"])
