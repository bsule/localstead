import logging
from functools import partial

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, Throttled

from .models import SubmissionRestriction

logger = logging.getLogger(__name__)


def observe_submission(action, *, actor_id, record_id, provider_id=None):
    """Record a successful marketplace write after its transaction commits."""
    transaction.on_commit(
        partial(
            logger.info,
            "marketplace_submission action=%s outcome=accepted actor_id=%s record_id=%s provider_id=%s",
            action,
            actor_id,
            record_id,
            provider_id,
        )
    )


def check_submission_limit(action, *, actor_id, count, limit, message, provider_id=None):
    if count < limit:
        return
    logger.info(
        "marketplace_submission action=%s outcome=%s actor_id=%s provider_id=%s",
        action,
        "limited" if settings.SERVICE_SPAM_ENFORCE else "would_limit",
        actor_id,
        provider_id,
    )
    if settings.SERVICE_SPAM_ENFORCE:
        raise Throttled(detail=message)


def require_submission_access(user):
    if SubmissionRestriction.objects.filter(user=user, until__gt=timezone.now()).exists():
        raise PermissionDenied("New submissions are temporarily paused. Contact support for help.")
