"""Tests for the interactive VW ID login state machine and token revocation."""

from __future__ import annotations

import base64
import logging
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import FakeHttpTransport
from vwlib.auth import (
    DEFAULT_CLIENT_ID,
    EMBEDDED_CLIENT_SECRET,
    AuthError,
    InteractiveLogin,
    InteractiveLoginStep,
    Session,
    VwAuthClient,
)

IDENTITY = "https://identity.na.vwgroup.io"
AUTHORIZE_URL = f"{IDENTITY}/oidc/v1/authorize"
TOKEN_URL = f"{IDENTITY}/oidc/v1/token"
REVOKE_URL = f"{IDENTITY}/oidc/v1/revoke"
SIGNIN_PREFIX = f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}"
IDENTIFIER_URL = f"{SIGNIN_PREFIX}/login/identifier"
AUTHENTICATE_URL = f"{SIGNIN_PREFIX}/login/authenticate"
OTP_URL = f"{SIGNIN_PREFIX}/login/otp"
TERMS_URL = f"{SIGNIN_PREFIX}/consent/terms"

EMAIL = "driver@example.test"
PASSWORD = "synthetic-user-password"
OTP_CODE = "482913"
EXPECTED_BASIC = base64.b64encode(f"{DEFAULT_CLIENT_ID}:{EMBEDDED_CLIENT_SECRET}".encode()).decode(
    "ascii"
)


def load_fixture(name: str) -> str:
    return (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")


def is_url(expected: str):
    return lambda url: url == expected


def is_signin_page(url: str) -> bool:
    return url.startswith(f"{SIGNIN_PREFIX}?relayState=")


def body_form(request) -> dict[str, str]:
    raw = request.body
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    parsed = parse_qs(str(raw or ""), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items()}


def make_auth(transport: FakeHttpTransport, fixed_clock) -> VwAuthClient:
    return VwAuthClient(
        region="BR",
        session=transport.session(),
        clock=fixed_clock,
        state="synthetic-state",
        nonce="synthetic-nonce",
    )


def build_interactive_transport(
    *,
    password_body: str | None = None,
    otp_error_body: str | None = None,
) -> FakeHttpTransport:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=synthetic-relay-0"},
    )
    transport.add(
        "GET",
        is_signin_page,
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        is_url(IDENTIFIER_URL),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}/login/password?relayState=relay-password"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/login/password"),
        body=password_body
        if password_body is not None
        else load_fixture("auth_interactive_plain_password.html"),
    )
    transport.add(
        "POST",
        is_url(AUTHENTICATE_URL),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}/login/otp?relayState=relay-otp"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/login/otp"),
        body=load_fixture("auth_interactive_otp.html"),
    )
    transport.add(
        "POST",
        is_url(OTP_URL),
        status=200 if otp_error_body is not None else 302,
        body=otp_error_body or "",
        headers=None
        if otp_error_body is not None
        else {"Location": f"{SIGNIN_PREFIX}/consent/terms?relayState=relay-terms"},
    )
    if otp_error_body is None:
        transport.add(
            "GET",
            lambda url: url.startswith(f"{SIGNIN_PREFIX}/consent/terms"),
            body=load_fixture("auth_interactive_terms.html"),
        )
        transport.add(
            "POST",
            is_url(TERMS_URL),
            status=302,
            headers={
                "Location": (
                    "myvw://callback#access_token=callback-access"
                    "&id_token=callback-id&code=auth-code-interactive"
                    "&expires_in=3600&state=synthetic-state"
                )
            },
        )
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={
            "access_token": "token-access",
            "id_token": "token-id",
            "refresh_token": "refresh-interactive",
            "expires_in": 3600,
            "token_type": "Bearer",
        },
    )
    return transport


def test_interactive_login_auto_identifier_password_otp_terms_callback(fixed_clock, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    transport = build_interactive_transport()
    auth = make_auth(transport, fixed_clock)
    # Verify the shared requests.Session cookie jar is sent on every IdP request.
    auth._http.cookies.set(
        "synthetic_session", "cookie-123", domain="identity.na.vwgroup.io", path="/"
    )
    flow = auth.start_interactive_login(EMAIL, PASSWORD)
    outcome = flow.start()
    assert isinstance(outcome, InteractiveLoginStep)
    assert outcome.kind == "form"
    assert outcome.title == "Verificação em duas etapas"
    assert "Enviamos um código" in outcome.message
    assert urlsplit(outcome.url).path.endswith("/login/otp")
    assert outcome.action == OTP_URL
    assert outcome.method == "post"
    assert outcome.hidden == {
        "_csrf": "synthetic-otp-csrf",
        "relayState": "synthetic-otp-relay",
    }
    otp_field = next(field for field in outcome.fields if field.name == "otp")
    assert otp_field.kind == "text"
    assert otp_field.required is True
    assert otp_field.label == "Código de verificação"

    terms_outcome = flow.submit({"otp": OTP_CODE})
    assert isinstance(terms_outcome, InteractiveLoginStep)
    assert terms_outcome.kind == "form"
    assert terms_outcome.title == "Aceitar termos"
    assert terms_outcome.action == TERMS_URL
    assert terms_outcome.hidden["continueUrl"] == "myvw://callback?state=terms"
    fields_by_name = {field.name: field for field in terms_outcome.fields}
    assert fields_by_name["accept_terms"].kind == "checkbox"
    assert fields_by_name["accept_terms"].required is True
    assert fields_by_name["accept_terms"].value is False
    assert fields_by_name["accept_terms"].options == (("yes", ""),)
    assert fields_by_name["contact-channel"].kind == "select"
    assert fields_by_name["contact-channel"].value == "email"
    assert fields_by_name["contact-channel"].options == (("email", "E-mail"), ("sms", "SMS"))
    assert fields_by_name["display-name"].kind == "text"
    assert fields_by_name["display-name"].required is False

    session = flow.submit(
        {
            "accept_terms": True,
            "contact-channel": "sms",
            "display-name": "Driver",
        }
    )
    assert isinstance(session, Session)
    assert session == Session(
        access_token="token-access",
        refresh_token="refresh-interactive",
        expires_at=fixed_clock() + timedelta(seconds=3590),
        token_type="Bearer",
        id_token="token-id",
    )

    requests_list = transport.requests
    sequence = [(request.method, urlsplit(request.url or "").path) for request in requests_list]
    assert sequence == [
        ("GET", "/oidc/v1/authorize"),
        ("GET", f"/signin-service/v1/{DEFAULT_CLIENT_ID}"),
        ("POST", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/identifier"),
        ("GET", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/password"),
        ("POST", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/authenticate"),
        ("GET", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/otp"),
        ("POST", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/otp"),
        ("GET", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/consent/terms"),
        ("POST", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/consent/terms"),
        ("POST", "/oidc/v1/token"),
    ]
    for request in requests_list:
        assert "synthetic_session=cookie-123" in (request.headers.get("Cookie") or "")
    # Redirects are followed with GET by the client.
    authorize_query = parse_qs(urlsplit(requests_list[0].url or "").query)
    assert authorize_query["state"] == ["synthetic-state"]
    assert authorize_query["redirect_uri"] == ["myvw://callback"]
    assert authorize_query["nonce"] == ["synthetic-nonce"]
    assert body_form(requests_list[2]) == {
        "_csrf": "synthetic-identifier-csrf",
        "relayState": "synthetic-identifier-relay",
        "hmac": "synthetic-identifier-hmac",
        "email": EMAIL,
    }
    assert body_form(requests_list[4]) == {
        "_csrf": "synthetic-plain-password-csrf",
        "relayState": "synthetic-plain-password-relay",
        "hmac": "synthetic-plain-password-hmac",
        "email": EMAIL,
        "password": PASSWORD,
    }
    assert body_form(requests_list[6]) == {
        "_csrf": "synthetic-otp-csrf",
        "relayState": "synthetic-otp-relay",
        "otp": OTP_CODE,
    }
    assert body_form(requests_list[8]) == {
        "_csrf": "synthetic-terms-csrf",
        "continueUrl": "myvw://callback?state=terms",
        "accept_terms": "yes",
        "contact-channel": "sms",
        "display-name": "Driver",
    }
    token_request = requests_list[9]
    assert token_request.headers["Authorization"] == f"Basic {EXPECTED_BASIC}"
    assert body_form(token_request) == {
        "grant_type": "authorization_code",
        "code": "auth-code-interactive",
        "redirect_uri": "myvw://callback",
    }

    rendered_logs = "\n".join(record.getMessage() for record in caplog.records)
    for secret in (PASSWORD, OTP_CODE, EMBEDDED_CLIENT_SECRET, "refresh-interactive", "cookie-123"):
        assert secret not in rendered_logs


def test_interactive_login_supports_existing_idk_password_page(fixed_clock) -> None:
    transport = build_interactive_transport(password_body=load_fixture("auth_login_password.html"))
    # remove the intermediate redirect GET password route? It remains harmless (unused).
    auth = make_auth(transport, fixed_clock)
    flow = auth.start_interactive_login(EMAIL, PASSWORD)
    outcome = flow.start()
    assert isinstance(outcome, InteractiveLoginStep)
    requests_list = transport.requests
    password_request = next(
        request
        for request in requests_list
        if request.method == "POST" and request.url == AUTHENTICATE_URL
    )
    assert body_form(password_request) == {
        "_csrf": "synthetic-password-csrf",
        "relayState": "synthetic-password-relay",
        "hmac": "synthetic-password-hmac",
        "email": EMAIL,
        "password": PASSWORD,
    }


def test_interactive_login_rerendered_error_page_is_sanitized(fixed_clock) -> None:
    transport = build_interactive_transport(
        otp_error_body=load_fixture("auth_interactive_error.html")
    )
    auth = make_auth(transport, fixed_clock)
    flow = auth.start_interactive_login(EMAIL, PASSWORD)
    outcome = flow.start()
    assert isinstance(outcome, InteractiveLoginStep)
    with pytest.raises(AuthError, match="Invalid verification code") as exc_info:
        flow.submit({"otp": "987654"})
    message = str(exc_info.value)
    assert "987654" not in message
    assert PASSWORD not in message
    assert "refresh-interactive" not in message
    assert len(transport.requests) == 7


def test_interactive_login_idk_error_is_sanitized(fixed_clock) -> None:
    bad_page = """
    <html><script>
    window._IDK = {
      templateModel: {
        hmac: "h", relayState: "r", postAction: "/x",
        error: "Invalid credentials for synthetic-user-password",
      },
      csrf_parameterName: "_csrf",
      csrf_token: "tok",
    }
    </script></html>
    """
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=synthetic-relay-0"},
    )
    transport.add("GET", is_signin_page, body=load_fixture("auth_login_identifier.html"))
    transport.add(
        "POST",
        is_url(IDENTIFIER_URL),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}/login/password"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/login/password"),
        body=load_fixture("auth_login_password.html"),
    )
    transport.add("POST", is_url(AUTHENTICATE_URL), status=200, body=bad_page)
    auth = make_auth(transport, fixed_clock)
    flow = auth.start_interactive_login(EMAIL, PASSWORD)
    with pytest.raises(AuthError) as exc_info:
        flow.start()
    message = str(exc_info.value)
    assert "Invalid credentials" in message
    assert PASSWORD not in message


def test_interactive_login_manual_captcha_page(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=synthetic-relay-0"},
    )
    transport.add(
        "GET",
        is_signin_page,
        body=load_fixture("auth_interactive_captcha.html"),
    )
    auth = make_auth(transport, fixed_clock)
    outcome = auth.start_interactive_login(EMAIL, PASSWORD).start()
    assert isinstance(outcome, InteractiveLoginStep)
    assert outcome.kind == "manual"
    assert outcome.is_manual is True
    assert outcome.title == "Security check"
    assert "robô" in outcome.message
    assert "captcha" in outcome.instructions.lower()
    assert "session_token" in outcome.instructions
    assert outcome.fields == ()
    assert len(transport.requests) == 2


def test_revoke_endpoint_request_and_logout_url(fixed_clock, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    transport = FakeHttpTransport()
    transport.add("POST", is_url(REVOKE_URL), status=200, json_data={})
    auth = make_auth(transport, fixed_clock)
    auth.revoke(Session(access_token="access", refresh_token="secret-refresh"))
    assert len(transport.requests) == 1
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == REVOKE_URL
    assert request.headers["Authorization"] == f"Basic {EXPECTED_BASIC}"
    assert request.headers["Content-Type"].startswith("application/x-www-form-urlencoded")
    assert body_form(request) == {
        "token_type_hint": "refresh_token",
        "token": "secret-refresh",
    }
    # No refresh token -> no network call.
    auth.revoke(Session(access_token="access"))
    assert len(transport.requests) == 1
    assert auth.logout_url("id-token-123") == (
        f"{IDENTITY}/oidc/v1/logout?&state=12345&id_token_hint=id-token-123"
    )
    rendered_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "secret-refresh" not in rendered_logs


def test_revoke_error_does_not_leak_token(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        is_url(REVOKE_URL),
        status=400,
        json_data={
            "error": "invalid_request",
            "error_description": "bad token secret-refresh",
        },
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="invalid_request") as exc_info:
        auth.revoke(Session(access_token="access", refresh_token="secret-refresh"))
    assert "secret-refresh" not in str(exc_info.value)


def test_interactive_login_requires_username() -> None:
    auth = VwAuthClient()
    with pytest.raises(AuthError, match="username"):
        InteractiveLogin(auth).start()
    auth.close()


def test_interactive_login_completes_immediate_sso_callback(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": "myvw://callback#code=sso-interactive-code&state=synthetic-state"},
    )
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={
            "access_token": "sso-interactive-access",
            "refresh_token": "sso-interactive-refresh",
            "id_token": "sso-interactive-id",
            "expires_in": 3600,
        },
    )
    auth = make_auth(transport, fixed_clock)
    outcome = InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    assert isinstance(outcome, Session)
    assert outcome.access_token == "sso-interactive-access"
    assert outcome.refresh_token == "sso-interactive-refresh"
    assert len(transport.requests) == 2
