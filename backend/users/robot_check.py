import json
import logging
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from django.conf import settings
from rest_framework.exceptions import APIException, ValidationError

from core.exceptions import StoreError

logger = logging.getLogger("services.accounts")
TEST_SECRET_KEYS = {
    "1x0000000000000000000000000000000AA",
    "2x0000000000000000000000000000000AA",
    "3x0000000000000000000000000000000AA",
}


class RobotCheckUnavailable(APIException):
    status_code = 503
    default_detail = "The robot check is temporarily unavailable. Please try again."


class RobotCheckRequired(StoreError):
    status_code = 400
    default_code = "robot_check_required"
    default_detail = "Complete the robot check to continue."


def verify_robot_check(token, *, action):
    if not settings.TURNSTILE_SECRET_KEY:
        return
    if not isinstance(token, str) or not token or len(token) > 2048:
        raise RobotCheckRequired()
    test_key = settings.TURNSTILE_SECRET_KEY in TEST_SECRET_KEYS
    if test_key and not settings.DEBUG:
        raise RobotCheckUnavailable()
    body = urlencode({"secret": settings.TURNSTILE_SECRET_KEY, "response": token}).encode()
    try:
        with urlopen(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify", body, timeout=5
        ) as response:
            result = json.load(response)
    except (URLError, OSError, ValueError):
        logger.warning("robot_check action=%s outcome=unavailable", action)
        raise RobotCheckUnavailable() from None
    if not isinstance(result, dict):
        raise RobotCheckUnavailable()
    expected_context = (
        result.get("hostname") == "example.com"
        if test_key
        else result.get("action") == action
        and result.get("hostname") in settings.TURNSTILE_HOSTNAMES
    )
    if result.get("success") is not True or not expected_context:
        logger.info("robot_check action=%s outcome=rejected", action)
        raise ValidationError("The robot check expired or failed. Please try again.")
