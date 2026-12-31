import pytest
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db

PASSWORD = "Copper-Lantern-83!"
REGISTRATION = {
    "username": "Demo",
    "email": "demo@example.com",
    "first_name": "Demo",
    "last_name": "User",
    "password": PASSWORD,
    "password2": PASSWORD,
}


def test_register_login_profile_and_refresh():
    client = APIClient()
    response = client.post("/api/users/register/", REGISTRATION, format="json")
    assert response.status_code == 201
    assert response.json()["user"]["username"] == "Demo"
    duplicate = client.post(
        "/api/users/register/", {**REGISTRATION, "username": "demo"}, format="json"
    )
    assert set(duplicate.json()["fields"]) == {"username", "email"}
    bad_login = client.post("/api/users/login/", {"username": "demo", "password": "wrong"})
    assert bad_login.status_code == 401
    assert bad_login.json()["code"] == "not_authenticated"

    login = client.post("/api/users/login/", {"username": "dEmO", "password": PASSWORD})
    assert login.status_code == 200
    tokens = login.json()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    assert client.get("/api/users/me/").json()["email"] == "demo@example.com"
    profile = client.patch("/api/users/me/", {"first_name": "New"}, format="json")
    assert profile.json()["first_name"] == "New"

    refresh = {"refresh": tokens["refresh"]}
    assert set(client.post("/api/users/token/refresh/", refresh).json()) == {"access"}
    assert client.post("/api/users/logout/", refresh).status_code == 204
    assert client.post("/api/users/logout/", refresh).status_code == 204
    rejected = client.post("/api/users/token/refresh/", refresh)
    assert rejected.status_code == 401
    assert rejected.json()["code"] == "token_invalid"


@pytest.mark.parametrize(
    ("password", "confirmation", "field"),
    [
        (PASSWORD, "different", "password2"),
        ("12345678", "12345678", "password"),
    ],
)
def test_registration_validates_password(password, confirmation, field):
    response = APIClient().post(
        "/api/users/register/",
        {**REGISTRATION, "password": password, "password2": confirmation},
        format="json",
    )
    assert response.status_code == 400
    assert field in response.json()["fields"]


def test_change_password(django_user_model):
    user = django_user_model.objects.create_user(username="demo", password=PASSWORD)
    client = APIClient()
    client.force_authenticate(user)
    payload = {"current_password": "incorrect", "new_password": "Arctic-Orchard-75!"}
    assert client.post("/api/users/me/password/", payload).status_code == 400
    payload["current_password"] = PASSWORD
    assert client.post("/api/users/me/password/", payload).status_code == 204
    user.refresh_from_db()
    assert user.check_password(payload["new_password"])


def test_sign_in_rate_limit_returns_retry_after():
    client = APIClient()
    for _ in range(10):
        assert client.post("/api/users/login/", {}, format="json").status_code == 400
    response = client.post("/api/users/login/", {}, format="json")
    assert response.status_code == 429
    assert int(response["Retry-After"]) > 0
    assert response.json()["code"] == "throttled"


def test_email_verification_link_is_single_use(settings, mailoutbox):
    from urllib.parse import parse_qs, urlsplit

    from django.contrib.auth import get_user_model

    from .models import EmailVerification

    user = get_user_model().objects.create_user(username="verify", email="verify@example.com")
    client = APIClient()
    client.force_authenticate(user)
    assert client.post("/api/users/verify-email/").json() == {"status": "sent"}
    assert client.post("/api/users/verify-email/").json() == {"status": "cooldown"}
    assert len(mailoutbox) == 1
    link = next(line for line in mailoutbox[0].body.splitlines() if line.startswith("http"))
    token = parse_qs(urlsplit(link).query)["token"][0]
    anonymous = APIClient()
    endpoint = "/api/users/verify-email/confirm/"
    assert anonymous.post(endpoint, {"token": token}).status_code == 204
    assert EmailVerification.objects.get(user=user).verified_email == user.email
    assert anonymous.post(endpoint, {"token": token}).status_code == 400
    assert client.post("/api/users/verify-email/").json() == {"status": "already_verified"}
    assert len(mailoutbox) == 1


def test_failed_attempts_elsewhere_do_not_lock_out_the_owner(django_user_model):
    django_user_model.objects.create_user(username="owner", password=PASSWORD)
    url = "/api/users/login/"
    attacker = APIClient(REMOTE_ADDR="203.0.113.9")
    wrong = {"username": "owner", "password": "wrong"}
    codes = [attacker.post(url, wrong).status_code for _ in range(11)]
    assert codes[-1] == 429
    owner = APIClient(REMOTE_ADDR="198.51.100.4")
    assert owner.post(url, {"username": "owner", "password": PASSWORD}).status_code == 200


def test_signup_requires_robot_token_when_enabled(settings):
    settings.TURNSTILE_SECRET_KEY = "configured"
    client = APIClient()
    response = client.post("/api/users/register/", REGISTRATION, format="json")
    assert response.status_code == 400
    assert "robot check" in response.json()["message"]


@pytest.mark.parametrize(
    "hostname, action, expected",
    [
        ("localhost", "signup", 201),
        ("untrusted.example", "signup", 400),
        ("localhost", "login", 400),
    ],
)
def test_signup_checks_robot_token_context(settings, monkeypatch, hostname, action, expected):
    import io
    import json

    settings.TURNSTILE_SECRET_KEY = "configured"
    settings.TURNSTILE_HOSTNAMES = ["localhost"]
    response = json.dumps({"success": True, "hostname": hostname, "action": action})
    monkeypatch.setattr(
        "users.robot_check.urlopen", lambda *args, **kwargs: io.BytesIO(response.encode())
    )
    result = APIClient().post(
        "/api/users/register/", {**REGISTRATION, "challenge_token": "placeholder"}, format="json"
    )
    assert result.status_code == expected


def test_login_steps_up_after_failed_attempts(django_user_model, settings, monkeypatch):
    import io

    settings.TURNSTILE_SECRET_KEY = "configured"
    settings.TURNSTILE_LOGIN_FAILURE_LIMIT = 2
    settings.TURNSTILE_HOSTNAMES = ["localhost"]
    django_user_model.objects.create_user(username="step-up", password=PASSWORD)
    client = APIClient()
    url = "/api/users/login/"
    for _ in range(2):
        assert client.post(url, {"username": "step-up", "password": "wrong"}).status_code == 401
    login = {"username": "step-up", "password": PASSWORD}
    result = client.post(url, login)
    assert result.status_code == 400
    assert result.json()["code"] == "robot_check_required"
    monkeypatch.setattr(
        "users.robot_check.urlopen",
        lambda *args, **kwargs: io.BytesIO(
            b'{"success": true, "hostname": "localhost", "action": "login"}'
        ),
    )
    assert client.post(url, {**login, "challenge_token": "placeholder"}).status_code == 200
    assert client.post(url, login).status_code == 200
