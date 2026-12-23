"""Fixture-based tests for the live Meu VW OIDC/IDKit authentication client."""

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
    Session,
    VwAuthClient,
)

IDENTITY = "https://identity.na.vwgroup.io"
AUTHORIZE_URL = f"{IDENTITY}/oidc/v1/authorize"
TOKEN_URL = f"{IDENTITY}/oidc/v1/token"
SIGNIN_IDENTIFIER_URL = f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}/login/identifier"
SIGNIN_AUTHENTICATE_URL = f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}/login/authenticate"
EXPECTED_BASIC = base64.b64encode(f"{DEFAULT_CLIENT_ID}:{EMBEDDED_CLIENT_SECRET}".encode()).decode(
    "ascii"
)

EMAIL = "driver@example.test"
PASSWORD = "synthetic-user-password"


def load_fixture(name: str) -> str:
    return (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")


def is_url(expected: str):
    return lambda url: url == expected


def is_signin_page(url: str) -> bool:
    return f"/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=" in url


def body_form(request) -> dict[str, str]:
    raw = request.body
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    parsed = parse_qs(raw or "", keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items()}


def build_happy_transport(
    *,
    token_body: dict | None = None,
    callback_url: str | None = None,
    identifier_html: str | None = None,
    password_html: str | None = None,
) -> FakeHttpTransport:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={
            "Location": (
                f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=synthetic-relay-0"
            )
        },
    )
    transport.add(
        "GET",
        is_signin_page,
        body=identifier_html or load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        is_url(SIGNIN_IDENTIFIER_URL),
        body=password_html
        if password_html is not None
        else load_fixture("auth_login_password.html"),
    )
    if callback_url is None:
        callback_url = (
            "myvw://callback#access_token=callback-access"
            "&id_token=callback-id"
            "&code=auth-code-123"
            "&expires_in=3600"
            "&token_type=Bearer"
            "&state=synthetic-state"
        )
    transport.add(
        "POST",
        is_url(SIGNIN_AUTHENTICATE_URL),
        status=302,
        headers={"Location": callback_url},
    )
    if token_body is None:
        token_body = {
            "access_token": "token-access",
            "id_token": "token-id",
            "refresh_token": "refresh-1",
            "expires_in": 3600,
            "token_type": "Bearer",
        }
    transport.add("POST", is_url(TOKEN_URL), json_data=token_body)
    return transport


def make_auth(transport: FakeHttpTransport, fixed_clock) -> VwAuthClient:
    return VwAuthClient(
        region="BR",
        session=transport.session(),
        clock=fixed_clock,
        state="synthetic-state",
        nonce="synthetic-nonce",
    )


def test_login_happy_path_request_sequence_and_session(fixed_clock, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    transport = build_happy_transport()
    auth = make_auth(transport, fixed_clock)
    session = auth.login(EMAIL, PASSWORD)

    assert session == Session(
        access_token="token-access",
        refresh_token="refresh-1",
        expires_at=fixed_clock() + timedelta(seconds=3590),
        token_type="Bearer",
        id_token="token-id",
    )

    requests_list = transport.requests
    assert [(r.method, urlsplit(r.url or "").path) for r in requests_list] == [
        ("GET", "/oidc/v1/authorize"),
        ("GET", f"/signin-service/v1/{DEFAULT_CLIENT_ID}"),
        ("POST", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/identifier"),
        ("POST", f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/authenticate"),
        ("POST", "/oidc/v1/token"),
    ]

    authorize_query = parse_qs(urlsplit(requests_list[0].url or "").query)
    assert authorize_query == {
        "client_id": [DEFAULT_CLIENT_ID],
        "scope": ["openid profile address cars phone"],
        "response_type": ["code id_token token"],
        "nonce": ["synthetic-nonce"],
        "redirect_uri": ["myvw://callback"],
        "ui_locales": ["pt-BR"],
        "state": ["synthetic-state"],
    }

    identifier_form = body_form(requests_list[2])
    assert identifier_form == {
        "_csrf": "synthetic-identifier-csrf",
        "relayState": "synthetic-identifier-relay",
        "hmac": "synthetic-identifier-hmac",
        "email": EMAIL,
    }
    assert requests_list[2].headers["Content-Type"].startswith("application/x-www-form-urlencoded")

    password_form = body_form(requests_list[3])
    assert password_form == {
        "_csrf": "synthetic-password-csrf",
        "relayState": "synthetic-password-relay",
        "hmac": "synthetic-password-hmac",
        "email": EMAIL,
        "password": PASSWORD,
    }

    token_request = requests_list[4]
    assert token_request.headers["Authorization"] == f"Basic {EXPECTED_BASIC}"
    assert token_request.headers["Content-Type"].startswith("application/x-www-form-urlencoded")
    assert body_form(token_request) == {
        "grant_type": "authorization_code",
        "code": "auth-code-123",
        "redirect_uri": "myvw://callback",
    }

    rendered_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert PASSWORD not in rendered_logs
    assert EMBEDDED_CLIENT_SECRET not in rendered_logs
    assert "refresh-1" not in rendered_logs


def test_login_accepts_nested_data_token_response_and_callback_id_token(fixed_clock) -> None:
    transport = build_happy_transport(
        token_body={
            "data": {
                "access_token": "nested-access",
                "refresh_token": "nested-refresh",
                "expires_in": "1800",
                "token_type": "Bearer",
            }
        }
    )
    auth = make_auth(transport, fixed_clock)
    session = auth.login(EMAIL, PASSWORD)
    assert session.access_token == "nested-access"
    assert session.refresh_token == "nested-refresh"
    assert session.id_token == "callback-id"
    assert session.expires_at == fixed_clock() + timedelta(seconds=1790)


def test_login_callback_query_tokens_instead_of_fragment(fixed_clock) -> None:
    transport = build_happy_transport(
        callback_url=(
            "myvw://callback?access_token=query-access&id_token=query-id"
            "&code=query-code&error_description="
        ),
    )
    auth = make_auth(transport, fixed_clock)
    session = auth.login(EMAIL, PASSWORD)
    assert session.access_token == "token-access"
    assert session.id_token == "token-id"
    token_request = transport.requests[-1]
    assert body_form(token_request)["code"] == "query-code"


def test_login_uses_callback_implicit_tokens_if_exchange_omits_them(fixed_clock) -> None:
    transport = build_happy_transport(
        token_body={
            "refresh_token": "refresh-only",
            "expires_in": 3600,
        }
    )
    auth = make_auth(transport, fixed_clock)
    session = auth.login(EMAIL, PASSWORD)
    assert session.access_token == "callback-access"
    assert session.id_token == "callback-id"
    assert session.refresh_token == "refresh-only"
    assert session.expires_at == fixed_clock() + timedelta(seconds=3590)


def test_login_wrong_credentials_error_in_idk(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=r"},
    )
    transport.add("GET", is_signin_page, body=load_fixture("auth_login_identifier.html"))
    transport.add(
        "POST",
        is_url(SIGNIN_IDENTIFIER_URL),
        body="""
        <html><script>
        window._IDK = {
          templateModel: {hmac: "h", relayState: "r", postAction: "/x", error: "Invalid credentials"},
          csrf_parameterName: "_csrf",
          csrf_token: "tok",
        }
        </script></html>
        """,
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="Invalid credentials") as exc_info:
        auth.login(EMAIL, PASSWORD)
    assert PASSWORD not in str(exc_info.value)
    assert len(transport.requests) == 3


def test_login_identifier_challenge_page_is_actionable(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=r"},
    )
    transport.add(
        "GET",
        is_signin_page,
        body="<html><title>Verify</title><div>Please complete the CAPTCHA challenge</div></html>",
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="interactive") as exc_info:
        auth.login(EMAIL, PASSWORD)
    message = str(exc_info.value)
    assert "session_token" in message
    assert "captcha" in message.lower()
    assert len(transport.requests) == 2


def test_login_missing_identifier_form_without_marker_is_clear(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=r"},
    )
    transport.add("GET", is_signin_page, body="<html><body>mystery page</body></html>")
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="emailPasswordForm"):
        auth.login(EMAIL, PASSWORD)


def test_login_password_challenge_after_submit(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=r"},
    )
    transport.add("GET", is_signin_page, body=load_fixture("auth_login_identifier.html"))
    transport.add(
        "POST", is_url(SIGNIN_IDENTIFIER_URL), body=load_fixture("auth_login_password.html")
    )
    transport.add(
        "POST",
        is_url(SIGNIN_AUTHENTICATE_URL),
        body="<html><body>Accept the terms of service and complete email verification</body></html>",
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="interactive") as exc_info:
        auth.login(EMAIL, PASSWORD)
    message = str(exc_info.value)
    assert "session_token" in message
    assert "verification" in message or "terms" in message


def test_login_callback_error_param(fixed_clock) -> None:
    transport = build_happy_transport(
        callback_url=(
            "myvw://callback#error=access_denied&error_description=User%20denied%20consent"
        )
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="access_denied") as exc_info:
        auth.login(EMAIL, PASSWORD)
    assert "User denied consent" in str(exc_info.value)
    assert all("/oidc/v1/token" not in (r.url or "") for r in transport.requests)


def test_login_callback_without_code_is_clear(fixed_clock) -> None:
    transport = build_happy_transport(
        callback_url="myvw://callback#access_token=only-access&id_token=only-id"
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="authorization code"):
        auth.login(EMAIL, PASSWORD)


def test_login_register_scheme_redirect_is_not_followed(fixed_clock) -> None:
    transport = build_happy_transport(
        callback_url="my.volkswagen.app.scheme://callback#error=server_error"
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="server_error"):
        auth.login(EMAIL, PASSWORD)


def test_login_http_error_is_sanitized(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=503,
        body="<html><body>  Service   Unavailable\n</body></html>",
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match=r"HTTP 503.*Service Unavailable"):
        auth.login(EMAIL, PASSWORD)


def test_login_refuses_form_post_to_other_host(fixed_clock) -> None:
    html = load_fixture("auth_login_identifier.html").replace(
        f"/signin-service/v1/{DEFAULT_CLIENT_ID}/login/identifier",
        "https://evil.example.test/steal",
    )
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=r"},
    )
    transport.add("GET", is_signin_page, body=html)
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="unexpected host"):
        auth.login(EMAIL, PASSWORD)
    assert len(transport.requests) == 2


def test_login_refuses_http_redirect(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": "http://identity.na.vwgroup.io/signin-service/v1/x"},
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="insecure HTTP"):
        auth.login(EMAIL, PASSWORD)


def test_token_endpoint_invalid_client_points_to_client_secret(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=r"},
    )
    transport.add("GET", is_signin_page, body=load_fixture("auth_login_identifier.html"))
    transport.add(
        "POST", is_url(SIGNIN_IDENTIFIER_URL), body=load_fixture("auth_login_password.html")
    )
    transport.add(
        "POST",
        is_url(SIGNIN_AUTHENTICATE_URL),
        status=302,
        headers={"Location": "myvw://callback#code=code-1"},
    )
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        status=401,
        json_data={
            "error": "invalid_client",
            "error_description": "Client authentication failed",
        },
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="client_secret") as exc_info:
        auth.login(EMAIL, PASSWORD)
    assert "invalid_client" in str(exc_info.value)
    assert EMBEDDED_CLIENT_SECRET not in str(exc_info.value)


def test_refresh_rotates_tokens_preserves_id_token(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={
            "data": {
                "access_token": "new-access",
                "refresh_token": "rotated-refresh",
                "expires_in": 1800,
            }
        },
    )
    auth = make_auth(transport, fixed_clock)
    previous = Session(
        access_token="old-access",
        refresh_token="old-refresh",
        expires_at=fixed_clock(),
        id_token="old-id",
    )
    refreshed = auth.refresh(previous)
    assert refreshed == Session(
        access_token="new-access",
        refresh_token="rotated-refresh",
        expires_at=fixed_clock() + timedelta(seconds=1790),
        token_type="Bearer",
        id_token="old-id",
    )
    token_request = transport.requests[0]
    assert token_request.headers["Authorization"] == f"Basic {EXPECTED_BASIC}"
    assert body_form(token_request) == {
        "grant_type": "refresh_token",
        "refresh_token": "old-refresh",
        "client_id": DEFAULT_CLIENT_ID,
    }


def test_refresh_preserves_refresh_token_when_omitted(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={"access_token": "new-access", "expires_in": 600},
    )
    auth = make_auth(transport, fixed_clock)
    previous = Session(
        access_token="old-access",
        refresh_token="keep-refresh",
        id_token="keep-id",
    )
    refreshed = auth.refresh(previous)
    assert refreshed.access_token == "new-access"
    assert refreshed.refresh_token == "keep-refresh"
    assert refreshed.id_token == "keep-id"


def test_refresh_requires_refresh_token() -> None:
    auth = VwAuthClient()
    with pytest.raises(AuthError, match="no refresh_token"):
        auth.refresh(Session(access_token="access"))
    auth.close()


def test_refresh_invalid_grant_is_actionable(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        status=400,
        json_data={
            "error": "invalid_grant",
            "error_description": "invalid refresh_token",
        },
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError, match="invalid_grant") as exc_info:
        auth.refresh(Session(access_token="old", refresh_token="expired-refresh"))
    message = str(exc_info.value)
    assert "session_token" in message
    assert "expired-refresh" not in message


def test_login_requires_username_and_password() -> None:
    auth = VwAuthClient()
    with pytest.raises(AuthError, match="username"):
        auth.login("  ", PASSWORD)
    with pytest.raises(AuthError, match="password"):
        auth.login(EMAIL, "")
    auth.close()


def test_custom_client_secret_override_is_used(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={"access_token": "access", "refresh_token": "refresh"},
    )
    auth = VwAuthClient(
        session=transport.session(),
        client_secret="override-secret",
        clock=fixed_clock,
    )
    auth.refresh(Session(access_token="old", refresh_token="refresh-old"))
    expected = base64.b64encode(f"{DEFAULT_CLIENT_ID}:override-secret".encode()).decode("ascii")
    assert transport.requests[0].headers["Authorization"] == f"Basic {expected}"


def test_parse_idk_handles_js_literals_with_nested_objects() -> None:
    from vwlib.auth import _parse_idk

    idk = _parse_idk(load_fixture("auth_login_password.html"))
    assert idk is not None
    template = idk["templateModel"]
    assert template["hmac"] == "synthetic-password-hmac"
    assert template["postAction"].endswith("/login/authenticate")
    assert idk["csrf_parameterName"] == "_csrf"
    assert idk["csrf_token"] == "synthetic-password-csrf"
    assert idk["currentLocale"] == "pt-BR"


def test_login_completes_immediate_sso_callback(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={
            "Location": (
                "myvw://callback#code=sso-code&state=synthetic-state"
                "&access_token=cb-access&id_token=cb-id"
            )
        },
    )
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={
            "access_token": "sso-access",
            "refresh_token": "sso-refresh",
            "id_token": "sso-id",
            "expires_in": 3600,
        },
    )
    auth = make_auth(transport, fixed_clock)
    session = auth.login(EMAIL, PASSWORD)
    assert session.access_token == "sso-access"
    assert session.refresh_token == "sso-refresh"
    assert session.id_token == "sso-id"
    token_requests = transport.calls("POST", "/oidc/v1/token")
    assert len(token_requests) == 1
    assert body_form(token_requests[0]) == {
        "grant_type": "authorization_code",
        "code": "sso-code",
        "redirect_uri": "myvw://callback",
    }
    assert len(transport.requests) == 2


def test_login_retries_password_flow_after_stale_sso_callback(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": "myvw://callback#error=access_denied&error_description=stale+sso"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={
            "Location": f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}?relayState=synthetic-relay-0"
        },
    )
    transport.add(
        "GET",
        is_signin_page,
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        is_url(SIGNIN_IDENTIFIER_URL),
        body=load_fixture("auth_login_password.html"),
    )
    transport.add(
        "POST",
        is_url(SIGNIN_AUTHENTICATE_URL),
        status=302,
        headers={"Location": "myvw://callback#code=form-code&state=synthetic-state"},
    )
    transport.add(
        "POST",
        is_url(TOKEN_URL),
        json_data={
            "access_token": "token-access",
            "id_token": "token-id",
            "refresh_token": "refresh-after-retry",
            "expires_in": 3600,
        },
    )
    auth = make_auth(transport, fixed_clock)
    session = auth.login(EMAIL, PASSWORD)
    assert session.refresh_token == "refresh-after-retry"
    assert len(transport.calls("GET", "/oidc/v1/authorize")) == 2
    assert len(transport.calls("POST", "/login/identifier")) == 1
