"""Tests for auth diagnostics, browser-like headers and manual callback fallback."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from conftest import FakeHttpTransport
from vwlib.auth import (
    DEFAULT_CLIENT_ID,
    DEFAULT_USER_AGENT,
    EMBEDDED_CLIENT_SECRET,
    AuthError,
    AuthNetworkError,
    InteractiveLogin,
    Session,
    VwAuthClient,
)

IDENTITY = "https://identity.na.vwgroup.io"
AUTHORIZE_URL = f"{IDENTITY}/oidc/v1/authorize"
TOKEN_URL = f"{IDENTITY}/oidc/v1/token"
SIGNIN_PREFIX = f"{IDENTITY}/signin-service/v1/{DEFAULT_CLIENT_ID}"
IDENTIFIER_URL = f"{SIGNIN_PREFIX}/login/identifier"
EMAIL = "driver@example.test"
PASSWORD = "synthetic-user-password"
EXPECTED_BASIC = base64.b64encode(f"{DEFAULT_CLIENT_ID}:{EMBEDDED_CLIENT_SECRET}".encode()).decode(
    "ascii"
)


def load_fixture(name: str) -> str:
    return (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")


def body_form(request) -> dict[str, str]:
    raw = request.body
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return {
        key: values[0] for key, values in parse_qs(str(raw or ""), keep_blank_values=True).items()
    }


def make_auth(transport: FakeHttpTransport, fixed_clock) -> VwAuthClient:
    return VwAuthClient(
        region="BR",
        session=transport.session(),
        clock=fixed_clock,
        state="synthetic-state",
        nonce="synthetic-nonce",
    )


def test_authorize_url_and_manual_callback_code_exchange(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        TOKEN_URL,
        json_data={
            "access_token": "manual-access",
            "id_token": "manual-id",
            "refresh_token": "manual-refresh",
            "expires_in": 3600,
            "token_type": "Bearer",
        },
    )
    auth = make_auth(transport, fixed_clock)
    authorize = auth.authorize_url()
    parsed = urlsplit(authorize)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "identity.na.vwgroup.io"
    assert query["client_id"] == [DEFAULT_CLIENT_ID]
    assert query["redirect_uri"] == ["myvw://callback"]
    assert query["scope"] == ["openid profile address cars phone"]
    assert query["response_type"] == ["code id_token token"]
    assert query["state"] and query["nonce"]

    session = auth.complete_manual_callback(
        "myvw://callback#access_token=cb-access&id_token=cb-id"
        "&code=manual-code&expires_in=3600&state=synthetic-state",
        expected_state="synthetic-state",
    )
    assert isinstance(session, Session)
    assert session.access_token == "manual-access"
    assert session.refresh_token == "manual-refresh"
    assert session.id_token == "manual-id"
    request = transport.requests[0]
    assert request.url == TOKEN_URL
    assert request.headers["Authorization"] == f"Basic {EXPECTED_BASIC}"
    assert request.headers["User-Agent"] == DEFAULT_USER_AGENT
    assert body_form(request) == {
        "grant_type": "authorization_code",
        "code": "manual-code",
        "redirect_uri": "myvw://callback",
    }


def test_manual_callback_refresh_token_and_errors(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "POST",
        TOKEN_URL,
        json_data={
            "access_token": "refreshed-access",
            "refresh_token": "rotated-refresh",
            "expires_in": 1800,
        },
    )
    auth = make_auth(transport, fixed_clock)
    session = auth.complete_manual_callback(
        "myvw://callback?refresh_token=pasted-refresh&state=synthetic-state",
        expected_state="synthetic-state",
    )
    assert session.access_token == "refreshed-access"
    assert session.refresh_token == "rotated-refresh"
    body = body_form(transport.requests[0])
    assert body["grant_type"] == "refresh_token"
    assert body["refresh_token"] == "pasted-refresh"
    assert body["client_id"] == DEFAULT_CLIENT_ID

    with pytest.raises(AuthError, match="access_denied") as error:
        auth.complete_manual_callback(
            "myvw://callback#error=access_denied&error_description=User+cancelled"
        )
    assert "User cancelled" in str(error.value)
    assert error.value.stage == "callback"

    with pytest.raises(AuthError, match="state does not match"):
        auth.complete_manual_callback(
            "myvw://callback#code=abc&state=wrong-state",
            expected_state="synthetic-state",
        )
    with pytest.raises(AuthError, match="did not contain"):
        auth.complete_manual_callback("myvw://callback#state=synthetic-state")
    with pytest.raises(AuthError, match="empty"):
        auth.complete_manual_callback("   ")


def test_network_errors_are_classified_and_keep_stage(fixed_clock) -> None:
    auth = VwAuthClient(
        region="BR",
        session=requests.Session(),
        clock=fixed_clock,
        state="s",
        nonce="n",
    )

    def _timeout(*args, **kwargs):
        del args, kwargs
        raise requests.Timeout("timed out")

    auth._http.request = _timeout  # type: ignore[method-assign]
    with pytest.raises(AuthNetworkError) as error:
        auth._request("GET", AUTHORIZE_URL, context="authorize request")
    assert "TimedOut" not in str(error.value) or "Timeout" in str(error.value)
    assert error.value.stage == "authorize request"

    with pytest.raises(AuthNetworkError):
        auth.complete_manual_callback("myvw://callback#code=abc")


def test_interactive_http_error_includes_status_and_redacts_secrets(fixed_clock, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=live-relay"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}?relayState="),
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        IDENTIFIER_URL,
        status=403,
        json_data={
            "error": "access_denied",
            "message": "Request blocked by VW token=super-secret-token",
        },
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError) as error:
        InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    message = str(error.value)
    assert "HTTP 403" in message
    assert "Request blocked by VW" in message
    assert "super-secret-token" not in message
    assert "token=***" in message
    assert error.value.status_code == 403
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "HTTP 403" in logs
    assert PASSWORD not in logs
    assert "super-secret-token" not in logs


def test_interactive_form_posts_send_browser_headers(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=relay-0"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}?relayState="),
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        IDENTIFIER_URL,
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}/login/password?relayState=relay-p"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/login/password"),
        body=load_fixture("auth_login_password.html"),
    )
    transport.add(
        "POST",
        f"{SIGNIN_PREFIX}/login/authenticate",
        status=403,
        json_data={"message": "blocked"},
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError):
        InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    identifier_post = transport.calls("POST", "/login/identifier")[0]
    assert identifier_post.headers["User-Agent"] == DEFAULT_USER_AGENT
    assert identifier_post.headers["Origin"] == IDENTITY
    assert identifier_post.headers["Referer"].startswith(f"{SIGNIN_PREFIX}?relayState=")
    assert identifier_post.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert identifier_post.headers["Accept-Language"].startswith("pt-BR")
    password_post = transport.calls("POST", "/login/authenticate")[0]
    assert password_post.headers["Origin"] == IDENTITY
    assert "/login/password" in password_post.headers["Referer"]
    assert body_form(password_post)["password"] == PASSWORD


def test_error_body_html_title_and_redaction(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=500,
        body="<html><head><title>Erro VW</title></head><body>"
        "<script>var token='leak'</script><p>Serviço indisponível token=abc123</p>"
        "</body></html>",
        headers={"Content-Type": "text/html"},
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError) as error:
        InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    message = str(error.value)
    assert "HTTP 500" in message
    assert "Erro VW" in message
    assert "Serviço indisponível" in message
    assert "abc123" not in message
    assert "token=***" in message


def test_registration_page_is_detected_before_submitting_password(fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=relay-0"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}?relayState="),
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        IDENTIFIER_URL,
        status=303,
        headers={"Location": f"{SIGNIN_PREFIX}/register?relayState=relay-0&fromLogin=true"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/register"),
        body=(
            "<html><head><title>Cadastrar - Definir senha</title></head><body>"
            f'<form id="emailPasswordForm" method="POST" action="{SIGNIN_PREFIX}/register">'
            '<input type="password" name="password"></form></body></html>'
        ),
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError) as error:
        InteractiveLogin(auth, username="not-registered@example.test", password=PASSWORD).start()
    assert "registration" in str(error.value).lower()
    assert error.value.error_code == "email_not_registered"
    # The password must not be posted to the registration endpoint.
    assert transport.calls("POST", "/register") == []


def _password_page_html(*, form_action: str, post_action: str | None = "login/authenticate") -> str:
    idk_post = f'postAction: "{post_action}",' if post_action is not None else ""
    return (
        "<!DOCTYPE html><html><head>"
        '<meta name="identitykit" content="loginPassword"/>'
        "<title>Bem-vindo - Introduzir palavra-passe</title>"
        "<script>window._IDK = {"
        "templateModel: {"
        'template: "loginPassword", hmac: "pw-hmac", relayState: "pw-relay",'
        f"{idk_post}"
        "error: null"
        "},"
        'csrf_parameterName: "_csrf", csrf_token: "pw-csrf"'
        "};</script></head><body>"
        f'<form id="emailPasswordForm" method="POST" action="{form_action}">'
        '<input type="hidden" name="_csrf" value="pw-csrf"/>'
        '<input type="hidden" name="relayState" value="pw-relay"/>'
        '<input type="hidden" name="hmac" value="pw-hmac"/>'
        '<input name="email" type="email" value="driver@example.test"/>'
        '<input name="password" type="password"/>'
        "</form></body></html>"
    )


@pytest.mark.parametrize("form_action", ["login/authenticate?relayState=pw-relay", ""])
def test_relative_or_query_password_action_resolves_to_clean_authenticate(
    fixed_clock, form_action: str
) -> None:
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=relay-0"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}?relayState="),
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        IDENTIFIER_URL,
        status=303,
        headers={"Location": f"{SIGNIN_PREFIX}/login/identifier?relayState=pw-relay"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/login/identifier?"),
        body=_password_page_html(form_action=form_action),
    )
    transport.add(
        "POST",
        f"{SIGNIN_PREFIX}/login/authenticate",
        status=302,
        headers={"Location": "myvw://callback#code=clean-code&state=synthetic-state"},
    )
    transport.add(
        "POST",
        TOKEN_URL,
        json_data={
            "access_token": "clean-access",
            "refresh_token": "clean-refresh",
            "id_token": "clean-id",
            "expires_in": 3600,
        },
    )
    auth = make_auth(transport, fixed_clock)
    session = InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    assert isinstance(session, Session)
    assert session.access_token == "clean-access"
    auth_requests = [
        request
        for request in transport.requests
        if request.method == "POST" and "/login/authenticate" in (request.url or "")
    ]
    assert len(auth_requests) == 1
    assert auth_requests[0].url == f"{SIGNIN_PREFIX}/login/authenticate"
    assert "login/login" not in (auth_requests[0].url or "")
    assert "relayState=" not in (auth_requests[0].url or "")
    assert body_form(auth_requests[0])["password"] == PASSWORD
    assert body_form(auth_requests[0])["_csrf"] == "pw-csrf"
    assert body_form(auth_requests[0])["hmac"] == "pw-hmac"


def test_action_resolution_preserves_query_for_empty_consent_action(fixed_clock) -> None:
    auth = make_auth(FakeHttpTransport(), fixed_clock)
    terms_url = (
        f"{SIGNIN_PREFIX}/consent/terms?relayState=rs1&hmac=terms-hmac&callback=myvw%3A%2F%2Fcb"
    )
    assert auth._resolve_form_action("", terms_url, credential=False) == terms_url
    assert (
        auth._resolve_form_action("login/authenticate?relayState=rs1", terms_url, credential=True)
        == f"{SIGNIN_PREFIX}/login/authenticate"
    )


def test_general_error_page_detail_and_bounded_redacted_body_log(fixed_clock, caplog) -> None:
    caplog.set_level(logging.WARNING)
    secret_csrf = "SuperSecretCsrfToken1234567890abcdefghijklmnopqrstuvwxyz"
    html = (
        "<!DOCTYPE html><html><head><title>Volkswagen ID</title></head><body>"
        "<div>Alguma coisa deu errado. Tente novamente.</div>"
        "<script>window._IDK = {templateModel: {"
        'template: "generalErrorBranded", errorTitle: "Acesso bloqueado",'
        ' errorDescription: "Muitas tentativas de login"},'
        f' csrf_token: "{secret_csrf}", csrf_parameterName: "_csrf"'
        "};</script></body></html>"
    )
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=relay-0"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}?relayState="),
        status=400,
        body=html,
        headers={"Content-Type": "text/html"},
    )
    auth = make_auth(transport, fixed_clock)
    with pytest.raises(AuthError) as error:
        InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    message = str(error.value)
    assert "HTTP 400" in message
    assert "Acesso bloqueado" in message
    assert "Muitas tentativas de login" in message
    assert error.value.status_code == 400
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "response body (redacted, bounded)" in logs
    assert "generalErrorBranded" in logs
    assert "Alguma coisa deu errado" in logs
    assert secret_csrf not in logs
    assert PASSWORD not in logs


def test_live_shaped_client_rendered_password_page_relative_post_action(fixed_clock) -> None:
    """Synthetic copy of the live 2026-12-22 password page shape.

    VW ID serves a client-rendered ``loginAuthenticate`` page with no HTML
    form and ``postAction: "login/authenticate"`` while the page URL is
    ``/login/authenticate?relayState=...``. Naive urljoin produced
    ``/login/login/authenticate`` (HTTP 400 generalErrorBranded); the fixed
    resolver must POST to the clean authenticate URL.
    """
    password_page = (
        "<!DOCTYPE html><html><head>"
        '<meta name="identitykit" content="loginAuthenticate"/>'
        "<title>Fazer login - Introduzir senha</title>"
        "<script>window._IDK = {"
        "templateModel: {"
        'template: "loginAuthenticate", hmac: "live-hmac", relayState: "live-relay",'
        'postAction: "login/authenticate", identifierUrl: "login/identifier", error: null'
        "},"
        'csrf_parameterName: "_csrf", csrf_token: "live-csrf"'
        '};</script></head><body><div id="app"></div></body></html>'
    )
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(AUTHORIZE_URL + "?"),
        status=302,
        headers={"Location": f"{SIGNIN_PREFIX}?relayState=relay-0"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}?relayState="),
        body=load_fixture("auth_login_identifier.html"),
    )
    transport.add(
        "POST",
        IDENTIFIER_URL,
        status=303,
        headers={"Location": f"{SIGNIN_PREFIX}/login/authenticate?relayState=live-relay"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{SIGNIN_PREFIX}/login/authenticate?"),
        body=password_page,
    )
    transport.add(
        "POST",
        f"{SIGNIN_PREFIX}/login/authenticate",
        status=302,
        headers={
            "Location": f"{IDENTITY}/oidc/v1/oauth/sso?state=live",
        },
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{IDENTITY}/oidc/v1/oauth/sso?"),
        status=302,
        headers={"Location": "myvw://callback#code=live-code&state=synthetic-state"},
    )
    transport.add(
        "POST",
        TOKEN_URL,
        json_data={
            "access_token": "live-access",
            "refresh_token": "live-refresh",
            "id_token": "live-id",
            "expires_in": 3600,
        },
    )
    auth = make_auth(transport, fixed_clock)
    session = InteractiveLogin(auth, username=EMAIL, password=PASSWORD).start()
    assert isinstance(session, Session)
    assert session.access_token == "live-access"
    password_posts = [
        request
        for request in transport.requests
        if request.method == "POST" and "/login/authenticate" in (request.url or "")
    ]
    assert len(password_posts) == 1
    assert password_posts[0].url == f"{SIGNIN_PREFIX}/login/authenticate"
    assert "login/login" not in (password_posts[0].url or "")
    assert "relayState=" not in (password_posts[0].url or "")
    post_body = body_form(password_posts[0])
    assert post_body["email"] == EMAIL
    assert post_body["password"] == PASSWORD
    assert post_body["hmac"] == "live-hmac"
    assert post_body["relayState"] == "live-relay"
    assert post_body["_csrf"] == "live-csrf"
