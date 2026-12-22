"""Volkswagen Brazil "Meu VW" authentication and session storage.

The live flow mirrors the Android app (``br.com.vw.connected.car``, APK 52.5.0)
as documented in the API research:

1. ``GET https://identity.na.vwgroup.io/oidc/v1/authorize`` with the app's OAuth
   client, redirecting to the legacy VW ID IDKit sign-in service.
2. Submit the e-mail on ``form#emailPasswordForm`` (identifier step).
3. Read the password page's ``window._IDK`` JSON (CSRF token, HMAC, relay state
   and post action) and submit the password.
4. Follow HTTPS redirects manually until the IdP redirects to the custom
   scheme ``myvw://callback`` carrying the authorization code and hybrid
   tokens in the query/fragment.
5. Exchange the authorization code at ``/oidc/v1/token`` with HTTP Basic client
   authentication for the refresh token, then refresh with
   ``grant_type=refresh_token``.

Two credentials embedded in the public APK are reproduced as constants below:
the OAuth client id and the app-embedded OAuth client secret. The latter is an
application credential, **not** a user secret; it can be overridden with the
``client_secret`` addon option if VW rotates it. User passwords, access tokens,
id tokens, refresh tokens and the client secret are never logged.

Interactive VW ID steps (terms/consent, e-mail verification, MFA/OTP, CAPTCHA)
cannot be completed headlessly. When such a page is encountered the client
raises :class:`AuthError` telling the user how to resolve it (or to paste a
refresh token into ``session_token``).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

import requests
from requests.auth import HTTPBasicAuth

from .models import parse_timestamp

LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Identity provider constants (Brazil APK 52.5.0 BuildConfig).
# ---------------------------------------------------------------------------
DEFAULT_IDENTITY_BASE_URL = "https://identity.na.vwgroup.io/oidc/"
AUTHORIZE_PATH = "v1/authorize"
TOKEN_PATH = "v1/token"

# OAuth client id embedded in the public Meu VW APK.
DEFAULT_CLIENT_ID = "98a2cbe5-4f0e-4917-991f-78ffa7e07d00@apps_vw-dilab_com"

# App-embedded OAuth client credential extracted from the public APK
# (BuildConfig.VW_ID_CLIENT_SECRET). This is not a user secret; it is kept
# overridable via the ``client_secret`` addon option/env in case VW rotates it.
EMBEDDED_CLIENT_SECRET = "d15224c422972bc5dbbe46944d56e5a858783fe1c79d0f94a0d86e9490a63a4a"

DEFAULT_REDIRECT_URI = "myvw://callback"
DEFAULT_SCOPE = "openid profile address cars phone"
DEFAULT_RESPONSE_TYPE = "code id_token token"
DEFAULT_UI_LOCALES = "pt-BR"

# The app stores ``valid_time_token = now + (expires_in - 10) * 1000``.
TOKEN_EXPIRY_LEEWAY_SECONDS = 10
_MAX_LOGIN_REDIRECTS = 12
_MAX_ERROR_TEXT = 200

_CHALLENGE_MARKERS: tuple[str, ...] = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "two-factor",
    "two factor",
    "two-step",
    "two step",
    "2fa",
    "mfa",
    "otp",
    "one-time code",
    "one-time password",
    "verification",
    "verify",
    "confirm your email",
    "accept the terms",
    "terms of service",
    "terms and conditions",
    "terms",
    "privacy policy",
    "consent",
    "challenge",
    "passcode",
    "authenticator",
    "security code",
    "account is locked",
    "account locked",
)

_CHALLENGE_HINT = (
    "complete pending terms/verification/MFA/CAPTCHA in the official Meu VW app, "
    "then retry password login, or paste a refresh token in session_token"
)


class AuthError(RuntimeError):
    """Raised when authentication or token refresh fails."""


class SessionStoreError(RuntimeError):
    """Raised when the persisted session cannot be read or written."""


@dataclass(frozen=True)
class Session:
    """Token session returned by an :class:`AuthClient`."""

    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None
    token_type: str = "Bearer"
    id_token: str | None = None

    def is_expired(self, now: datetime | None = None, leeway_seconds: int = 60) -> bool:
        """Return True when the access token is expired (or about to expire)."""
        if self.expires_at is None:
            return False
        reference = now or datetime.now(UTC)
        if self.expires_at.tzinfo is None:
            raise ValueError("session expires_at must be timezone-aware")
        return reference + timedelta(seconds=leeway_seconds) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        """Serialize the session for storage (contains secrets)."""
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": (
                self.expires_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
                if self.expires_at is not None
                else None
            ),
            "token_type": self.token_type,
            "id_token": self.id_token,
        }

    @classmethod
    def from_dict(cls, data: Any) -> Session:
        """Deserialize a session from :meth:`to_dict` output."""
        if not isinstance(data, dict):
            raise AuthError("session data must be an object")
        access_token = data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise AuthError("session data missing access_token")
        refresh_token = data.get("refresh_token")
        if refresh_token is not None and not isinstance(refresh_token, str):
            raise AuthError("session refresh_token must be a string or null")
        token_type = data.get("token_type", "Bearer")
        if not isinstance(token_type, str):
            raise AuthError("session token_type must be a string")
        id_token = data.get("id_token")
        if id_token is not None and not isinstance(id_token, str):
            raise AuthError("session id_token must be a string or null")
        expires_raw = data.get("expires_at")
        expires_at = parse_timestamp(expires_raw, "expires_at") if expires_raw is not None else None
        return cls(
            access_token=access_token,
            refresh_token=refresh_token or None,
            expires_at=expires_at,
            token_type=token_type,
            id_token=id_token or None,
        )


class SessionStore:
    """Persist a :class:`Session` to a JSON file with ``0600`` permissions.

    The file lives under the addon's private ``/data`` volume so a restart does
    not necessarily require a fresh login.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)

    def load(self) -> Session | None:
        """Load the stored session, or return ``None`` if none exists."""
        if not self.path.exists():
            return None
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SessionStoreError(f"cannot read session file {self.path}: {exc}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SessionStoreError(f"session file {self.path} is not valid JSON: {exc}") from exc
        try:
            return Session.from_dict(data)
        except (AuthError, ValueError) as exc:
            raise SessionStoreError(f"session file {self.path} is invalid: {exc}") from exc

    def save(self, session: Session) -> None:
        """Atomically write the session with owner-only permissions."""
        parent = self.path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".session-", dir=parent)
            try:
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(session.to_dict(), handle, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)
                os.chmod(self.path, 0o600)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
        except OSError as exc:
            raise SessionStoreError(f"cannot write session file {self.path}: {exc}") from exc

    def clear(self) -> None:
        """Remove the stored session if it exists."""
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            raise SessionStoreError(f"cannot remove session file {self.path}: {exc}") from exc


class MemorySessionStore:
    """In-memory session store used by Home Assistant and tests."""

    def __init__(self, session: Session | None = None) -> None:
        self._session = session

    def load(self) -> Session | None:
        return self._session

    def save(self, session: Session) -> None:
        self._session = session

    def clear(self) -> None:
        self._session = None


class AuthClient(ABC):
    """Authentication contract shared by the mock and live adapters."""

    @abstractmethod
    def login(self, username: str, password: str) -> Session:
        """Authenticate and return a fresh session."""

    @abstractmethod
    def refresh(self, session: Session) -> Session:
        """Refresh an existing session, or raise :class:`AuthError`."""


class MockAuthClient(AuthClient):
    """Deterministic in-memory authentication for mock mode and tests."""

    def __init__(self, clock: Callable[[], datetime] | None = None, ttl_seconds: int = 3600):
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ttl = timedelta(seconds=ttl_seconds)
        self.login_calls = 0

    def login(self, username: str, password: str) -> Session:
        del username, password
        self.login_calls += 1
        now = self._clock()
        return Session(
            access_token="mock-access-token",
            refresh_token="mock-refresh-token",
            expires_at=now + self._ttl,
        )

    def refresh(self, session: Session) -> Session:
        del session
        now = self._clock()
        return Session(
            access_token="mock-access-token",
            refresh_token="mock-refresh-token",
            expires_at=now + self._ttl,
        )


# ---------------------------------------------------------------------------
# HTML / JS parsing helpers for the legacy VW ID IDKit pages.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ParsedForm:
    """A parsed HTML ``<form>`` with its action and input values."""

    action: str
    method: str
    form_id: str
    inputs: Mapping[str, str]


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        values = {key.lower(): (value if value is not None else "") for key, value in attrs}
        if lowered == "form":
            self._current = {
                "action": values.get("action", ""),
                "method": values.get("method", "get"),
                "id": values.get("id", ""),
                "inputs": {},
            }
            self.forms.append(self._current)
        elif lowered == "input" and self._current is not None:
            name = values.get("name")
            if name:
                self._current["inputs"][name] = values.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form":
            self._current = None


def _parse_forms(html: str) -> list[ParsedForm]:
    parser = _FormParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # pragma: no cover - html.parser is very lenient
        return []
    return [
        ParsedForm(
            action=str(form["action"]),
            method=str(form["method"]),
            form_id=str(form["id"]),
            inputs=dict(form["inputs"]),
        )
        for form in parser.forms
    ]


def _find_form(
    html: str,
    *,
    form_id: str | None = None,
    action_contains: str | None = None,
    input_name: str | None = None,
) -> ParsedForm | None:
    forms = _parse_forms(html)
    if form_id:
        for form in forms:
            if form.form_id == form_id:
                return form
    if action_contains:
        for form in forms:
            if action_contains in form.action:
                return form
    if input_name:
        for form in forms:
            if input_name in form.inputs:
                return form
    return None


def _extract_balanced_object(text: str, start: int) -> str | None:
    """Return the balanced ``{...}`` JS object beginning at *start*."""
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    quote_char: str | None = None
    escaped = False
    index = start
    while index < len(text):
        char = text[index]
        if quote_char is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote_char:
                quote_char = None
        else:
            if char in ("'", '"'):
                quote_char = char
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
        index += 1
    return None


def _js_object_to_json(text: str) -> dict[str, Any] | None:
    """Convert a JS object literal (unquoted keys/single quotes) to a dict.

    The IdP emits ``window._IDK = {templateModel: {...}, currentLocale: 'pt-BR'}``
    with unquoted keys and single-quoted strings, plus optional trailing commas.
    We tokenize the small subset used by IDKit rather than using a JS engine.
    """
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            return loaded
    except json.JSONDecodeError:
        pass

    out: list[str] = []
    index = 0
    length = len(text)
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "b": "\b",
        "f": "\f",
        "/": "/",
        "\\": "\\",
        '"': '"',
        "'": "'",
    }
    while index < length:
        char = text[index]
        if char in ("'", '"'):
            quote_char = char
            index += 1
            buffer: list[str] = []
            while index < length:
                current = text[index]
                if current == "\\" and index + 1 < length:
                    nxt = text[index + 1]
                    if nxt == "u" and index + 5 < length:
                        try:
                            buffer.append(chr(int(text[index + 2 : index + 6], 16)))
                        except ValueError:
                            buffer.append("\\u" + text[index + 2 : index + 6])
                        index += 6
                        continue
                    buffer.append(escapes.get(nxt, nxt))
                    index += 2
                    continue
                if current == quote_char:
                    index += 1
                    break
                if current == "\n":
                    buffer.append("\\n")
                    index += 1
                    continue
                buffer.append(current)
                index += 1
            out.append(json.dumps("".join(buffer)))
            continue
        if char.isalpha() or char in ("_", "$"):
            end = index + 1
            while end < length and (text[end].isalnum() or text[end] in ("_", "$")):
                end += 1
            identifier = text[index:end]
            lookahead = end
            while lookahead < length and text[lookahead].isspace():
                lookahead += 1
            if lookahead < length and text[lookahead] == ":":
                out.append(json.dumps(identifier))
            elif identifier == "true":
                out.append("true")
            elif identifier == "false":
                out.append("false")
            elif identifier in ("null", "undefined"):
                out.append("null")
            else:
                out.append(json.dumps(identifier))
            index = end
            continue
        if char == ",":
            lookahead = index + 1
            while lookahead < length and text[lookahead].isspace():
                lookahead += 1
            if lookahead < length and text[lookahead] in ("}", "]"):
                index += 1
                continue
        out.append(char)
        index += 1
    try:
        loaded = json.loads("".join(out))
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def _parse_idk(html: str) -> dict[str, Any] | None:
    match = re.search(r"window\._IDK\s*=\s*", html)
    if not match:
        return None
    brace = html.find("{", match.end())
    if brace < 0:
        return None
    literal = _extract_balanced_object(html, brace)
    if literal is None:
        return None
    return _js_object_to_json(literal)


def _sanitize_text(value: Any, limit: int = _MAX_ERROR_TEXT) -> str:
    """Collapse whitespace, strip HTML tags and trim a backend message."""
    if value is None:
        return ""
    text = str(value)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Strip control characters defensively.
    text = "".join(ch for ch in text if ch.isprintable())
    if len(text) > limit:
        return text[: limit - 3].rstrip() + "..."
    return text


def _idk_error(idk: Mapping[str, Any]) -> str:
    template = idk.get("templateModel")
    error: Any = None
    if isinstance(template, Mapping):
        error = template.get("error")
    if error is None:
        error = idk.get("error")
    if error is None or error == "" or error == {} or error == []:
        return ""
    if isinstance(error, Mapping):
        for key in ("message", "description", "title", "code", "error"):
            candidate = error.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return _sanitize_text(candidate)
        return _sanitize_text(json.dumps(error, ensure_ascii=False))
    return _sanitize_text(error)


def _looks_like_challenge(html: str) -> str | None:
    """Detect a non-headless IdP page (terms/consent/MFA/OTP/CAPTCHA)."""
    # Ignore scripts/styles/attributes: normal IDKit pages load consent.js and
    # carry terms-related identifiers in their JS bundle, which are not prompts.
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", text).lower()
    text = re.sub(r"\s+", " ", text)
    for marker in _CHALLENGE_MARKERS:
        if marker in text:
            return marker
    return None


def _error_from_response_body(response: requests.Response) -> str:
    """Extract a short, safe error message from an HTTP response."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, Mapping):
        for key in ("error_description", "message", "error", "detail"):
            candidate = data.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return _sanitize_text(candidate)
        nested = data.get("data")
        if isinstance(nested, Mapping):
            for key in ("error_description", "message", "error", "detail"):
                candidate = nested.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return _sanitize_text(candidate)
    text = ""
    try:
        text = response.text or ""
    except Exception:  # pragma: no cover - defensive
        text = ""
    return (
        _sanitize_text(text) or _sanitize_text(getattr(response, "reason", "")) or "request failed"
    )


_MANUAL_CHALLENGE_MARKERS: tuple[str, ...] = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "g-recaptcha",
    "h-captcha",
    "cf-challenge",
    "challenge-platform",
    "turnstile",
    "data-sitekey",
    "are you a robot",
    "nao sou um robo",
    "não sou um robô",
    "device approval",
    "approve on your phone",
    "approve the request",
    "confirm on your device",
    "check your phone",
    "aprovar no celular",
    "aprovar no aplicativo",
    "autorizar no celular",
    "enable javascript",
    "javascript is required",
    "checking your browser",
    "just a moment",
    "verify you are human",
)

_INTERACTIVE_MANUAL_INSTRUCTIONS = (
    "Complete this step in the official Meu VW app (or a browser), then paste a refresh token "
    "from the app in the session_token field. CAPTCHA, device approval and other interactive "
    "VW ID verification pages are not solved automatically."
)

_SENSITIVE_FIELD_MARKERS: tuple[str, ...] = (
    "password",
    "senha",
    "otp",
    "code",
    "codigo",
    "código",
    "mfa",
    "pin",
    "token",
    "secret",
    "passcode",
    "verification",
)

_ERROR_ATTRIBUTE_MARKERS: tuple[str, ...] = (
    "error",
    "erro",
    "invalid",
    "inválid",
    "invalid",
    "wrong",
    "incorrect",
    "incorreto",
    "danger",
    "failure",
    "failed",
    "field-error",
    "form-error",
    "is-invalid",
)

_ERROR_TEXT_MARKERS: tuple[str, ...] = (
    "error",
    "erro",
    "invalid",
    "inválid",
    "incorrect",
    "incorreto",
    "wrong",
    "expired",
    "expirado",
    "rejected",
    "failed",
    "falhou",
)

_VOID_HTML_TAGS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


@dataclass(frozen=True)
class InteractiveLoginField:
    """A visible field on an interactive VW ID HTML form."""

    name: str
    kind: str
    label: str = ""
    required: bool = False
    value: str | bool = ""
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class InteractiveLoginStep:
    """Next required step in an interactive VW ID login.

    ``kind`` is ``"form"`` when the caller must submit ``fields`` or ``"manual"`` when
    the IdP returned an unsupported/opaque page (CAPTCHA, device approval, JS-only
    challenge) and the user must paste a refresh token instead.
    """

    kind: str
    url: str
    title: str = ""
    message: str = ""
    fields: tuple[InteractiveLoginField, ...] = ()
    hidden: Mapping[str, str] = dataclass_field(default_factory=dict)
    action: str = ""
    method: str = "post"
    form_id: str = ""
    submit_label: str = "Continue"
    instructions: str = ""

    @property
    def is_manual(self) -> bool:
        return self.kind == "manual"

    @property
    def is_form(self) -> bool:
        return self.kind == "form"


def _safe_display_url(url: str) -> str:
    """Keep a page URL useful for display while redacting secret query values."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if not parsed.scheme or not parsed.netloc:
        return ""
    redacted = {"access_token", "id_token", "refresh_token", "code", "token", "secret"}
    if parsed.query:
        pairs = parse_qs(parsed.query, keep_blank_values=True)
        query = urlencode(
            [
                (key, "***" if key.lower() in redacted else value)
                for key, values in pairs.items()
                for value in values
            ],
            doseq=True,
        )
    else:
        query = ""
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}" + (f"?{query}" if query else "")


def _is_error_attributes(values: Mapping[str, str]) -> tuple[bool, bool]:
    """Return (strong_error_hint, alert_hint) for an element's attributes."""
    identifier = " ".join(
        values.get(key, "")
        for key in ("class", "id", "role", "aria-live", "data-testid", "data-test")
    ).lower()
    strong = any(marker in identifier for marker in _ERROR_ATTRIBUTE_MARKERS)
    alert = "alert" in identifier
    return strong, alert


class _InteractiveHTMLParser(HTMLParser):
    """Small HTML parser for IdP forms (labels, selects, hidden inputs, errors)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, Any]] = []
        self.title_parts: list[str] = []
        self.heading_parts: list[str] = []
        self.text_parts: list[str] = []
        self.error_parts: list[str] = []
        self.alert_parts: list[str] = []
        self._tag_stack: list[tuple[str, bool, bool]] = []
        self._current_form: dict[str, Any] | None = None
        self._label_stack: list[dict[str, Any]] = []
        self._label_for_id: dict[str, str] = {}
        self._select_stack: list[dict[str, Any]] = []
        self._option_stack: list[dict[str, Any]] = []
        self._textarea_stack: list[tuple[dict[str, Any], list[str]]] = []
        self._button_stack: list[tuple[dict[str, Any], list[str], str]] = []

    def _inside(self, tag: str) -> bool:
        return any(entry[0] == tag for entry in self._tag_stack)

    def _in_error_context(self) -> tuple[bool, bool]:
        strong = any(entry[1] for entry in self._tag_stack)
        alert = any(entry[2] for entry in self._tag_stack)
        return strong, alert

    def _attach_label(self, control: dict[str, Any]) -> None:
        if self._label_stack:
            self._label_stack[-1]["controls"].append(control)

    def _add_control(self, control: dict[str, Any]) -> None:
        if self._current_form is not None:
            self._current_form["raw_controls"].append(control)
            self._attach_label(control)

    def _handle_input(self, values: Mapping[str, str]) -> None:
        form = self._current_form
        if form is None:
            return
        input_type = (values.get("type") or "text").strip().lower()
        name = (values.get("name") or "").strip()
        if input_type == "hidden":
            if name:
                form["hidden"][name] = values.get("value", "")
            return
        if input_type in ("submit", "button", "image", "reset"):
            if input_type in ("submit", "image") and not form["submit_label"]:
                label = values.get("value") or values.get("aria-label") or values.get("title")
                if label:
                    form["submit_label"] = _sanitize_text(label, 80)
            return
        if not name:
            return
        kind = input_type
        if kind not in ("password", "email", "tel", "number", "checkbox", "radio"):
            kind = "text"
        control: dict[str, Any] = {
            "name": name,
            "kind": kind,
            "id": values.get("id", ""),
            "required": "required" in values
            or str(values.get("aria-required", "")).lower() == "true",
            "label_attr": values.get("aria-label")
            or values.get("placeholder")
            or values.get("title")
            or "",
            "value": values.get("value", ""),
        }
        if kind == "password":
            control["value"] = ""
        elif kind in ("checkbox", "radio"):
            control["checked"] = "checked" in values
            control["html_value"] = values.get("value", "on")
        self._add_control(control)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        values = {key.lower(): (value if value is not None else "") for key, value in attrs}
        strong_error, alert_hint = _is_error_attributes(values)
        if lowered not in _VOID_HTML_TAGS:
            self._tag_stack.append((lowered, strong_error, alert_hint))
        if lowered in ("script", "style"):
            return
        if lowered == "form":
            form = {
                "action": values.get("action", ""),
                "method": values.get("method", "get") or "get",
                "id": values.get("id", "") or values.get("name", ""),
                "hidden": {},
                "raw_controls": [],
                "submit_label": "",
            }
            self.forms.append(form)
            self._current_form = form
            return
        if lowered == "label":
            self._label_stack.append({"for": values.get("for", ""), "parts": [], "controls": []})
            return
        if lowered == "input":
            self._handle_input(values)
            return
        if lowered == "select" and self._current_form is not None:
            control = {
                "name": (values.get("name") or "").strip(),
                "kind": "select",
                "id": values.get("id", ""),
                "required": "required" in values
                or str(values.get("aria-required", "")).lower() == "true",
                "label_attr": values.get("aria-label") or values.get("title") or "",
                "options": [],
                "value": "",
            }
            if control["name"]:
                self._add_control(control)
            self._select_stack.append(control)
            return
        if lowered == "option" and self._select_stack:
            selected = "selected" in values
            self._option_stack.append(
                {
                    "value": values.get("value"),
                    "selected": selected,
                    "parts": [],
                }
            )
            return
        if lowered == "textarea" and self._current_form is not None:
            name = (values.get("name") or "").strip()
            control = {
                "name": name,
                "kind": "textarea",
                "id": values.get("id", ""),
                "required": "required" in values
                or str(values.get("aria-required", "")).lower() == "true",
                "label_attr": values.get("aria-label")
                or values.get("placeholder")
                or values.get("title")
                or "",
                "value": "",
            }
            if name:
                self._add_control(control)
            self._textarea_stack.append((control, []))
            return
        if lowered == "button" and self._current_form is not None:
            button_type = (values.get("type") or "submit").strip().lower()
            self._button_stack.append((self._current_form, [], button_type))

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._inside("script") or self._inside("style"):
            return
        if self._inside("title"):
            self.title_parts.append(data)
        if self._inside("h1") or self._inside("h2") or self._inside("h3") or self._inside("legend"):
            self.heading_parts.append(data)
        if self._label_stack:
            self._label_stack[-1]["parts"].append(data)
        if self._option_stack:
            self._option_stack[-1]["parts"].append(data)
        if self._textarea_stack:
            self._textarea_stack[-1][1].append(data)
        if self._button_stack:
            self._button_stack[-1][1].append(data)
        self.text_parts.append(data)
        strong, alert = self._in_error_context()
        current_tag = self._tag_stack[-1][0] if self._tag_stack else ""
        if current_tag not in ("title", "head", "script", "style"):
            if strong:
                self.error_parts.append(data)
            elif alert:
                self.alert_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "label" and self._label_stack:
            label = self._label_stack.pop()
            text = _sanitize_text(" ".join(label["parts"]), 120)
            if label["for"] and text:
                self._label_for_id[label["for"]] = text
            if text:
                for control in label["controls"]:
                    if not control.get("label"):
                        control["label"] = text
        elif lowered == "option" and self._option_stack:
            option = self._option_stack.pop()
            text = _sanitize_text(" ".join(option["parts"]), 120)
            value = option["value"] if option["value"] is not None else text
            if self._select_stack:
                self._select_stack[-1]["options"].append(
                    {
                        "value": str(value),
                        "label": text or str(value),
                        "selected": bool(option["selected"]),
                    }
                )
        elif lowered == "select" and self._select_stack:
            self._select_stack.pop()
        elif lowered == "textarea" and self._textarea_stack:
            control, parts = self._textarea_stack.pop()
            control["value"] = _sanitize_text(" ".join(parts), 400)
        elif lowered == "button" and self._button_stack:
            form, parts, button_type = self._button_stack.pop()
            if button_type == "submit" and not form["submit_label"]:
                text = _sanitize_text(" ".join(parts), 80)
                if text:
                    form["submit_label"] = text
        if lowered == "form":
            self._current_form = None
        for index in range(len(self._tag_stack) - 1, -1, -1):
            if self._tag_stack[index][0] == lowered:
                del self._tag_stack[index:]
                break

    def feed_html(self, html: str) -> None:
        try:
            self.feed(html)
            self.close()
        except Exception:  # pragma: no cover - html.parser is lenient
            return
        for form in self.forms:
            for control in form["raw_controls"]:
                if not control.get("label"):
                    label = control.get("label_attr") or self._label_for_id.get(
                        control.get("id", "")
                    )
                    control["label"] = label or ""


def _finalize_controls(
    controls: list[dict[str, Any]], hidden: Mapping[str, str]
) -> tuple[InteractiveLoginField, ...]:
    """Convert parser controls into public fields, merging radio groups."""
    del hidden
    items: list[tuple[str, Any]] = []
    radio_groups: dict[str, dict[str, Any]] = {}
    for control in controls:
        name = str(control.get("name") or "").strip()
        if not name:
            continue
        kind = str(control.get("kind") or "text")
        if kind == "radio":
            group = radio_groups.get(name)
            if group is None:
                group = {
                    "name": name,
                    "label": str(control.get("label") or name),
                    "required": bool(control.get("required")),
                    "options": [],
                    "value": "",
                }
                radio_groups[name] = group
                items.append(("radio", group))
            option_value = str(control.get("html_value") or "on")
            option_label = _sanitize_text(
                control.get("label") or control.get("label_attr") or option_value, 120
            )
            group["options"].append((option_value, option_label))
            if control.get("checked"):
                group["value"] = option_value
            group["required"] = group["required"] or bool(control.get("required"))
            continue
        label = _sanitize_text(control.get("label") or control.get("name") or "", 120)
        if kind == "checkbox":
            field_value: str | bool = bool(control.get("checked"))
            field = InteractiveLoginField(
                name=name,
                kind="checkbox",
                label=label or name,
                required=bool(control.get("required")),
                value=field_value,
                options=((str(control.get("html_value") or "on"), ""),),
            )
        elif kind == "select":
            options_raw = control.get("options") or []
            options = tuple(
                (
                    str(option.get("value", "")),
                    _sanitize_text(option.get("label") or option.get("value") or "", 120),
                )
                for option in options_raw
                if isinstance(option, Mapping)
            )
            selected = next(
                (
                    str(option.get("value", ""))
                    for option in options_raw
                    if isinstance(option, Mapping) and option.get("selected")
                ),
                options[0][0] if options else "",
            )
            field = InteractiveLoginField(
                name=name,
                kind="select",
                label=label or name,
                required=bool(control.get("required")),
                value=selected,
                options=options,
            )
        elif kind == "textarea":
            field = InteractiveLoginField(
                name=name,
                kind="text",
                label=label or name,
                required=bool(control.get("required")),
                value=str(control.get("value") or ""),
            )
        elif kind in ("password", "email", "tel", "number"):
            field = InteractiveLoginField(
                name=name,
                kind=kind,
                label=label or name,
                required=bool(control.get("required")),
                value="" if kind == "password" else str(control.get("value") or ""),
            )
        else:
            field = InteractiveLoginField(
                name=name,
                kind="text",
                label=label or name,
                required=bool(control.get("required")),
                value=str(control.get("value") or ""),
            )
        items.append(("field", field))
    ordered: list[InteractiveLoginField] = []
    for item_kind, item in items:
        if item_kind == "radio":
            ordered.append(
                InteractiveLoginField(
                    name=item["name"],
                    kind="radio",
                    label=item["label"],
                    required=bool(item["required"]),
                    value=str(item["value"] or ""),
                    options=tuple(item["options"]),
                )
            )
        else:
            ordered.append(item)
    return tuple(ordered)


def _field_score(field: InteractiveLoginField) -> int:
    score = 0
    name = field.name.lower()
    if field.kind == "password":
        score += 10
    if field.kind == "email" or "email" in name:
        score += 5
    if any(marker in name for marker in ("otp", "code", "mfa", "token", "verification", "pin")):
        score += 6
    if field.kind in ("checkbox", "select", "radio"):
        score += 4
    if field.required:
        score += 2
    return score


def _parse_interactive_page(html: str) -> dict[str, Any]:
    parser = _InteractiveHTMLParser()
    parser.feed_html(html)
    title = _sanitize_text(" ".join(parser.title_parts), 120)
    heading = _sanitize_text(" ".join(parser.heading_parts), 160)
    message = _sanitize_text(" ".join(parser.text_parts), 400)
    strong_error = _sanitize_text(" ".join(parser.error_parts), 300)
    alert_error = _sanitize_text(" ".join(parser.alert_parts), 300)
    error = strong_error
    if not error and alert_error:
        lower_alert = alert_error.lower()
        if any(marker in lower_alert for marker in _ERROR_TEXT_MARKERS):
            error = alert_error
    forms: list[dict[str, Any]] = []
    for raw_form in parser.forms:
        fields = _finalize_controls(raw_form["raw_controls"], raw_form["hidden"])
        score = sum(_field_score(field) for field in fields)
        if raw_form["hidden"]:
            score += min(len(raw_form["hidden"]), 3)
        if raw_form["method"].lower() == "post":
            score += 1
        forms.append(
            {
                "action": str(raw_form["action"] or ""),
                "method": str(raw_form["method"] or "get").lower(),
                "form_id": str(raw_form["id"] or ""),
                "hidden": dict(raw_form["hidden"]),
                "fields": fields,
                "submit_label": _sanitize_text(raw_form["submit_label"] or "", 80) or "Continue",
                "score": score,
            }
        )
    if not error and not forms:
        lower_message = f"{title} {heading} {message}".lower()
        if any(marker in lower_message for marker in _ERROR_TEXT_MARKERS) and not any(
            marker in lower_message for marker in ("captcha", "recaptcha", "hcaptcha", "challenge")
        ):
            error = heading or message[:300]
    return {
        "title": title,
        "heading": heading,
        "message": message,
        "error": error,
        "forms": forms,
    }


def _challenge_kind(html: str, page: Mapping[str, Any]) -> str | None:
    raw_lower = html.lower()
    visible = " ".join(str(page.get(key) or "") for key in ("title", "heading", "message")).lower()
    combined = f"{raw_lower} {visible}"
    for marker in _MANUAL_CHALLENGE_MARKERS:
        if marker in combined:
            return marker
    forms = page.get("forms") or []
    if not forms:
        challenge = _looks_like_challenge(html)
        if challenge:
            return challenge
        if "<script" in raw_lower and any(
            marker in visible for marker in ("challenge", "verify", "verification", "security")
        ):
            return "javascript-only challenge"
    return None


def _best_form(page: Mapping[str, Any]) -> dict[str, Any] | None:
    forms = page.get("forms") or []
    if not forms:
        return None
    return max(forms, key=lambda form: int(form.get("score") or 0))


def _form_by_id_or_action(
    page: Mapping[str, Any],
    *,
    form_id: str | None = None,
    action_contains: str | None = None,
    field_kinds: tuple[str, ...] = (),
    field_names: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    forms = page.get("forms") or []
    if form_id:
        for form in forms:
            if form.get("form_id") == form_id:
                return form
    if action_contains:
        for form in forms:
            if action_contains in str(form.get("action") or ""):
                return form
    for form in forms:
        for field in form.get("fields") or ():
            if field.kind in field_kinds:
                return form
            if field.name.lower() in field_names:
                return form
    return None


def _normalize_submitted_value(field: InteractiveLoginField, value: Any) -> str | bool:
    if field.kind == "checkbox":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "checked")
        return bool(value)
    if value is None:
        return ""
    return str(value)


def _is_sensitive_field(field: InteractiveLoginField) -> bool:
    if field.kind == "password":
        return True
    name = field.name.lower()
    return any(marker in name for marker in _SENSITIVE_FIELD_MARKERS)


def _normalize_timestamp(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class VwAuthClient(AuthClient):
    """Live Volkswagen Brazil (Meu VW) OAuth/IDKit client.

    Parameters
    ----------
    region:
        Informational region label (the researched backend is Brazil/``BR``).
    client_id / client_secret:
        OAuth client credentials. The defaults are the app credentials embedded
        in the public APK; ``client_secret`` can be overridden via the addon
        option or constructor.
    session:
        Optional ``requests.Session`` (with a fake adapter in tests). When not
        supplied a dedicated session with a cookie jar is created.
    timeout:
        Per-request timeout in seconds.
    clock:
        Injectable clock for deterministic token-expiry tests.
    state / nonce:
        Optional fixed OAuth state/nonce values (tests); random by default.
    """

    def __init__(
        self,
        region: str = "BR",
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        session: requests.Session | None = None,
        timeout: float = 30.0,
        clock: Callable[[], datetime] | None = None,
        state: str | None = None,
        nonce: str | None = None,
        identity_base_url: str | None = None,
        ui_locales: str = DEFAULT_UI_LOCALES,
    ) -> None:
        self.region = region
        self.client_id = (client_id or DEFAULT_CLIENT_ID).strip()
        # Empty string from config means "use the embedded app credential".
        self.client_secret = (client_secret or EMBEDDED_CLIENT_SECRET).strip()
        self._http = session or requests.Session()
        self.timeout = timeout
        self._clock = clock or (lambda: datetime.now(UTC))
        self._state = state
        self._nonce = nonce
        self.ui_locales = ui_locales
        base = (identity_base_url or DEFAULT_IDENTITY_BASE_URL).strip()
        if not base.endswith("/"):
            base += "/"
        self.identity_base_url = base
        parsed = urlsplit(base)
        if parsed.scheme != "https" or not parsed.netloc:
            raise AuthError("identity_base_url must be an https URL")
        self.identity_origin = f"{parsed.scheme}://{parsed.netloc}"
        self.authorize_url = urljoin(base, AUTHORIZE_PATH)
        self.token_url = urljoin(base, TOKEN_PATH)
        self.revoke_url = urljoin(base, "v1/revoke")
        self.logout_endpoint = urljoin(base, "v1/logout")

    # -- public AuthClient API ------------------------------------------------
    def _build_authorize_url(self, state: str, nonce: str) -> str:
        params = [
            ("client_id", self.client_id),
            ("scope", DEFAULT_SCOPE),
            ("response_type", DEFAULT_RESPONSE_TYPE),
            ("nonce", nonce),
            ("redirect_uri", DEFAULT_REDIRECT_URI),
            ("ui_locales", self.ui_locales),
            ("state", state),
        ]
        query = "&".join(
            f"{quote(key, safe='')}={quote(str(value), safe='@/:')}" for key, value in params
        )
        return f"{self.authorize_url}?{query}"

    def login(self, username: str, password: str) -> Session:
        """Run the headless IDKit login flow and return a fresh session."""
        if not isinstance(username, str) or not username.strip():
            raise AuthError("username (e-mail) is required for password login")
        if not isinstance(password, str) or not password:
            raise AuthError("password is required for password login")
        email = username.strip()

        state = self._state or secrets.token_urlsafe(24)
        nonce = self._nonce or secrets.token_urlsafe(24)
        authorize_url = self._build_authorize_url(state, nonce)

        response = self._request("GET", authorize_url, context="authorize request")
        self._raise_for_status(response, "VW authorize request")
        response, callback = self._follow_https_redirects(response)
        if callback is not None:
            raise AuthError(
                "VW authorize redirected straight to the app callback without a "
                "login page; try again or check the IdP status"
            )
        self._raise_for_status(response, "VW authorize request")
        page_url = response.url or authorize_url
        html = response.text or ""

        form = _find_form(
            html,
            form_id="emailPasswordForm",
            action_contains="/login/identifier",
        )
        if form is None:
            challenge = _looks_like_challenge(html)
            if challenge:
                raise AuthError(
                    f"VW login requires an interactive step ({challenge}); {_CHALLENGE_HINT}."
                )
            idk = _parse_idk(html)
            if idk:
                error = _idk_error(idk)
                if error:
                    raise AuthError(f"VW login rejected before the e-mail step: {error}")
            raise AuthError(
                "unexpected VW login page: identifier form #emailPasswordForm not found; "
                "the IdP flow may have changed"
            )

        missing = [name for name in ("_csrf", "relayState", "hmac") if name not in form.inputs]
        if missing:
            raise AuthError(
                "unexpected VW login form: missing hidden field(s) " + ", ".join(missing)
            )
        identifier_url = self._identity_action_url(form.action, page_url)
        identifier_data = {
            "_csrf": form.inputs.get("_csrf", ""),
            "relayState": form.inputs.get("relayState", ""),
            "hmac": form.inputs.get("hmac", ""),
            "email": email,
        }
        identifier_response = self._request(
            "POST",
            identifier_url,
            data=identifier_data,
            context="identifier submission",
        )
        self._raise_for_status(identifier_response, "VW identifier step")
        identifier_response, callback = self._follow_https_redirects(identifier_response)
        if callback is not None:
            raise AuthError(
                "VW login redirected to the app callback before the password step; "
                "unexpected IDKit flow"
            )
        self._raise_for_status(identifier_response, "VW identifier step")
        password_page_url = identifier_response.url or identifier_url
        password_html = identifier_response.text or ""

        idk = _parse_idk(password_html)
        if idk is None:
            challenge = _looks_like_challenge(password_html)
            if challenge:
                raise AuthError(
                    f"VW login requires an interactive step ({challenge}); {_CHALLENGE_HINT}."
                )
            raise AuthError(
                "unexpected VW password page: window._IDK form data not found; "
                "the IdP flow may have changed or an error page was returned"
            )
        error = _idk_error(idk)
        if error:
            raise AuthError(f"VW login rejected e-mail or credentials: {error}")

        template = idk.get("templateModel")
        if not isinstance(template, Mapping):
            template = {}
        csrf_parameter = str(idk.get("csrf_parameterName") or "_csrf")
        csrf_token = str(idk.get("csrf_token") or "")
        hmac = str(template.get("hmac") or "")
        relay_state = str(template.get("relayState") or "")
        post_action = str(template.get("postAction") or "")

        password_form = _find_form(
            password_html,
            form_id="emailPasswordForm",
            action_contains="/login/authenticate",
            input_name="password",
        )
        if not csrf_token and password_form is not None:
            csrf_token = password_form.inputs.get(csrf_parameter, "")
        if not hmac and password_form is not None:
            hmac = password_form.inputs.get("hmac", "")
        if not relay_state and password_form is not None:
            relay_state = password_form.inputs.get("relayState", "")
        if not post_action and password_form is not None:
            post_action = password_form.action
        if not csrf_token:
            raise AuthError("unexpected VW password page: missing CSRF token in window._IDK")
        if not post_action:
            raise AuthError("unexpected VW password page: missing postAction in window._IDK")
        if not hmac or not relay_state:
            raise AuthError("unexpected VW password page: missing hmac/relayState in window._IDK")
        authenticate_url = self._identity_action_url(post_action, password_page_url)

        password_data = {
            csrf_parameter: csrf_token,
            "relayState": relay_state,
            "hmac": hmac,
            "email": email,
            "password": password,
        }
        auth_response = self._request(
            "POST",
            authenticate_url,
            data=password_data,
            context="password submission",
        )
        self._raise_for_status(auth_response, "VW password step")
        auth_response, callback = self._follow_https_redirects(auth_response)
        if callback is None:
            # A 200 HTML response means the IdP re-rendered a page (wrong password,
            # consent/challenge, etc.) instead of redirecting to myvw://callback.
            self._raise_for_status(auth_response, "VW password step")
            body = auth_response.text or ""
            idk = _parse_idk(body)
            if idk is not None:
                error = _idk_error(idk)
                if error:
                    raise AuthError(f"VW login rejected credentials or requires attention: {error}")
            challenge = _looks_like_challenge(body)
            if challenge:
                raise AuthError(
                    f"VW login stopped at an interactive step ({challenge}); {_CHALLENGE_HINT}."
                )
            raise AuthError(
                "VW login did not redirect to myvw://callback after password submission "
                f"(HTTP {auth_response.status_code}); credentials may be wrong or further "
                f"verification is pending — {_CHALLENGE_HINT}"
            )

        return self._complete_callback(callback)

    def _complete_callback(self, callback: str) -> Session:
        """Parse the custom-scheme callback and exchange its code for tokens."""
        callback_params = self._parse_callback(callback)
        callback_error = callback_params.get("error")
        if callback_error:
            description = callback_params.get("error_description")
            detail = _sanitize_text(description) if description else ""
            error_code = _sanitize_text(callback_error)
            message = f"VW login callback returned an error ({error_code})"
            if detail and detail != error_code:
                message += f": {detail}"
            raise AuthError(message)
        code = callback_params.get("code")
        if not code:
            raise AuthError(
                "VW login callback did not include an authorization code; "
                "cannot obtain a refresh token"
            )

        token_payload = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": DEFAULT_REDIRECT_URI,
            },
            context="authorization code exchange",
        )
        return self._session_from_payload(
            token_payload,
            callback_params=callback_params,
        )

    def refresh(self, session: Session) -> Session:
        """Refresh an access token using the session's refresh token."""
        if session is None or not session.refresh_token:
            raise AuthError(
                "cannot refresh VW session: no refresh_token stored; log in with "
                "username/password or provide a refresh token in session_token"
            )
        payload = self._token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": session.refresh_token,
                "client_id": self.client_id,
            },
            context="refresh token exchange",
        )
        return self._session_from_payload(payload, previous=session)

    def revoke(self, session: Session | None) -> None:
        """Revoke the session's refresh token at the IdP (best effort, RFC 7009)."""
        token = session.refresh_token if session is not None else None
        if not token:
            return
        try:
            response = self._http.request(
                "POST",
                self.revoke_url,
                data={"token_type_hint": "refresh_token", "token": token},
                auth=HTTPBasicAuth(self.client_id, self.client_secret),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AuthError(
                f"VW token revoke failed: network error ({exc.__class__.__name__})"
            ) from exc
        if response.status_code >= 400:
            error_code = ""
            description = ""
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, Mapping):
                raw_error = body.get("error")
                raw_desc = body.get("error_description")
                if isinstance(raw_error, str):
                    error_code = raw_error.strip()
                if isinstance(raw_desc, str):
                    description = _sanitize_text(raw_desc)
            if not description:
                description = _error_from_response_body(response)
            label = f"{error_code}: " if error_code else ""
            detail = f"{label}{description}".replace(token, "***")
            raise AuthError(f"VW token revoke failed (HTTP {response.status_code}): {detail}")

    def logout_url(self, id_token: str | None = None, *, state: str = "12345") -> str:
        """Build the IdP logout URL used by the official app's WebView."""
        query = f"state={quote(state, safe='')}&id_token_hint={quote(id_token or '', safe='')}"
        return f"{self.logout_endpoint}?&{query}"

    def start_interactive_login(self, username: str = "", password: str = "") -> InteractiveLogin:
        """Create an :class:`InteractiveLogin` state machine for this client."""
        return InteractiveLogin(self, username=username, password=password)

    def close(self) -> None:
        """Close the underlying HTTP session."""
        self._http.close()

    # -- internals ------------------------------------------------------------
    def _request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        context: str = "request",
        timeout: float | None = None,
    ) -> requests.Response:
        del context  # context is included only in exception messages by callers
        try:
            return self._http.request(
                method,
                url,
                data=data,
                params=params,
                timeout=timeout or self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AuthError(f"VW {method} request failed: {exc.__class__.__name__}: {exc}") from exc

    def _raise_for_status(self, response: requests.Response, context: str) -> None:
        if response.status_code < 400:
            return
        detail = _error_from_response_body(response)
        if response.status_code == 401:
            raise AuthError(
                f"{context} failed (HTTP 401): client authentication failed — "
                f"the embedded app client secret may have rotated; set the "
                f"client_secret option ({detail})"
            )
        raise AuthError(f"{context} failed (HTTP {response.status_code}): {detail}")

    def _follow_https_redirects(
        self, response: requests.Response
    ) -> tuple[requests.Response, str | None]:
        """Follow HTTPS redirects manually; stop at the custom-scheme callback."""
        current = response
        for _ in range(_MAX_LOGIN_REDIRECTS):
            if current.status_code not in (301, 302, 303, 307, 308):
                return current, None
            location = current.headers.get("Location") or current.headers.get("location")
            if not location:
                raise AuthError(
                    f"VW redirect response (HTTP {current.status_code}) has no Location header"
                )
            target = urljoin(current.url or self.identity_origin + "/", location)
            parsed = urlsplit(target)
            scheme = parsed.scheme.lower()
            if scheme not in ("http", "https"):
                return current, target
            if scheme != "https":
                raise AuthError(
                    f"refusing insecure HTTP redirect during VW login: {parsed.scheme}://{parsed.netloc}"
                )
            current = self._request("GET", target, context="login redirect")
            self._raise_for_status(current, "VW login redirect")
        raise AuthError("too many redirects during VW login")

    def _identity_action_url(self, action: str, page_url: str) -> str:
        if not action:
            raise AuthError("VW login page returned an empty form action")
        target = urljoin(page_url or self.identity_origin + "/", action)
        parsed = urlsplit(target)
        origin = urlsplit(self.identity_origin)
        if parsed.scheme.lower() != "https" or parsed.netloc.lower() != origin.netloc.lower():
            raise AuthError(
                "refusing to submit VW login form to an unexpected host "
                f"({parsed.scheme}://{parsed.netloc}); expected {origin.netloc}"
            )
        return target

    def _parse_callback(self, callback_url: str) -> dict[str, str]:
        parsed = urlsplit(callback_url)
        values: dict[str, str] = {}
        if parsed.query:
            for key, items in parse_qs(parsed.query, keep_blank_values=True).items():
                if items:
                    values[key] = items[0]
        if parsed.fragment:
            # The Android app replaces '#' with '?' before parsing the hybrid
            # OAuth response, so fragment parameters are the primary source.
            for key, items in parse_qs(parsed.fragment, keep_blank_values=True).items():
                if items:
                    values[key] = items[0]
        return values

    def _token_request(self, form: Mapping[str, str], *, context: str) -> Mapping[str, Any]:
        try:
            response = self._http.request(
                "POST",
                self.token_url,
                data=dict(form),
                auth=HTTPBasicAuth(self.client_id, self.client_secret),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AuthError(
                f"VW token {context} failed: network error ({exc.__class__.__name__})"
            ) from exc

        try:
            body = response.json()
        except ValueError:
            body = None

        if response.status_code >= 400:
            error_code = ""
            description = ""
            if isinstance(body, Mapping):
                raw_error = body.get("error")
                raw_desc = body.get("error_description")
                if isinstance(raw_error, str):
                    error_code = raw_error.strip()
                if isinstance(raw_desc, str):
                    description = _sanitize_text(raw_desc)
            if not description:
                description = _error_from_response_body(response)
            if response.status_code == 401 and error_code == "invalid_client":
                raise AuthError(
                    "VW token endpoint rejected the client credentials "
                    "(invalid_client, HTTP 401): the embedded app client secret may "
                    "have rotated; set the client_secret option"
                )
            if error_code == "invalid_grant":
                if form.get("grant_type") == "refresh_token":
                    raise AuthError(
                        "VW refresh token rejected or expired (invalid_grant): "
                        f"{description}; sign in again with username/password or "
                        "update session_token with a fresh refresh token"
                    )
                raise AuthError(
                    f"VW authorization code rejected (invalid_grant): {description}; retry login"
                )
            label = f"{error_code}: " if error_code else ""
            raise AuthError(
                f"VW token {context} failed (HTTP {response.status_code}): {label}{description}"
            )

        if not isinstance(body, Mapping):
            raise AuthError(f"VW token {context} returned an unexpected response (not JSON object)")
        return body

    @staticmethod
    def _extract_token_payload(body: Mapping[str, Any]) -> Mapping[str, Any]:
        """Accept token responses either top-level or nested under ``data``."""
        nested = body.get("data")
        if isinstance(nested, Mapping) and any(
            key in nested
            for key in ("access_token", "refresh_token", "id_token", "expires_in", "error")
        ):
            return nested
        return body

    @staticmethod
    def _extract_token_error(body: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
        error = payload.get("error") or body.get("error")
        description = (
            payload.get("error_description")
            or body.get("error_description")
            or payload.get("message")
            or body.get("message")
        )
        parts = []
        if isinstance(error, str) and error.strip():
            parts.append(_sanitize_text(error))
        if isinstance(description, str) and description.strip():
            parts.append(_sanitize_text(description))
        return ": ".join(parts)

    @staticmethod
    def _parse_expires_in(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            return None
        if seconds <= 0:
            return None
        return seconds

    def _session_from_payload(
        self,
        body: Mapping[str, Any],
        *,
        previous: Session | None = None,
        callback_params: Mapping[str, str] | None = None,
    ) -> Session:
        payload = self._extract_token_payload(body)
        error = self._extract_token_error(body, payload)
        if error:
            raise AuthError(f"VW token response returned an error: {error}")

        callback = callback_params or {}

        def pick(key: str) -> Any:
            value = payload.get(key)
            if value is None or value == "":
                value = body.get(key)
            if (value is None or value == "") and callback:
                value = callback.get(key)
            return value

        access_token = pick("access_token")
        if not isinstance(access_token, str) or not access_token.strip():
            raise AuthError("VW token response did not include an access_token")
        access_token = access_token.strip()

        id_token: str | None
        id_token_raw = payload.get("id_token")
        if not isinstance(id_token_raw, str) or not id_token_raw.strip():
            if previous is not None and previous.id_token:
                id_token = previous.id_token
            else:
                fallback = callback.get("id_token")
                id_token = (
                    fallback.strip() if isinstance(fallback, str) and fallback.strip() else None
                )
        else:
            id_token = id_token_raw.strip()

        refresh_raw = payload.get("refresh_token")
        if not isinstance(refresh_raw, str) or not refresh_raw.strip():
            refresh_token = previous.refresh_token if previous is not None else None
        else:
            refresh_token = refresh_raw.strip()

        expires_in = self._parse_expires_in(pick("expires_in"))
        if expires_in is None:
            expires_at = None
        else:
            now = _normalize_timestamp(self._clock())
            # Match the app: consider the token stale 10 seconds early.
            expires_at = now + timedelta(seconds=max(expires_in - TOKEN_EXPIRY_LEEWAY_SECONDS, 0))

        token_type_raw = payload.get("token_type")
        if isinstance(token_type_raw, str) and token_type_raw.strip():
            token_type = token_type_raw.strip()
        elif previous is not None and previous.token_type:
            token_type = previous.token_type
        else:
            token_type = "Bearer"

        return Session(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            token_type=token_type,
            id_token=id_token,
        )


class InteractiveLogin:
    """State machine for VW ID login pages that need interactive steps.

    ``start()`` performs authorize/identifier/password automatically, and returns either a
    :class:`Session` (when the IdP reached ``myvw://callback`` and token exchange succeeded)
    or an :class:`InteractiveLoginStep` describing the next form/manual action. ``submit()``
    continues from a form step with user-supplied values and again returns a Session or the
    next step.
    """

    def __init__(
        self,
        client: VwAuthClient,
        *,
        username: str = "",
        password: str = "",
    ) -> None:
        self._client = client
        self._username = username.strip()
        self._password = password
        self._step: InteractiveLoginStep | None = None
        self._secrets: set[str] = set()
        if self._password:
            self._secrets.add(self._password)
        if client.client_secret:
            self._secrets.add(client.client_secret)

    @property
    def step(self) -> InteractiveLoginStep | None:
        """The currently pending interactive step, if any."""
        return self._step

    def start(
        self, username: str | None = None, password: str | None = None
    ) -> Session | InteractiveLoginStep:
        """Begin the authorize flow and auto-submit identifier/password when possible."""
        if username is not None:
            self._username = username.strip()
        if password is not None:
            self._password = password
            if password:
                self._secrets.add(password)
        if not self._username:
            raise AuthError("username (e-mail) is required for interactive login")

        state = self._client._state or secrets.token_urlsafe(24)
        nonce = self._client._nonce or secrets.token_urlsafe(24)
        authorize_url = self._client._build_authorize_url(state, nonce)
        try:
            response = self._client._request("GET", authorize_url, context="authorize request")
            self._client._raise_for_status(response, "VW authorize request")
            response, callback = self._client._follow_https_redirects(response)
        except AuthError as exc:
            raise AuthError(self._scrub(str(exc))) from None
        if callback is not None:
            raise AuthError(
                "VW authorize redirected straight to the app callback without a login page; "
                "try again or check the IdP status"
            )
        try:
            self._client._raise_for_status(response, "VW authorize request")
        except AuthError as exc:
            raise AuthError(self._scrub(str(exc))) from None
        return self._handle_auto_page(
            response.url or authorize_url, response.text or "", stage="identifier"
        )

    def submit(self, values: Mapping[str, Any]) -> Session | InteractiveLoginStep:
        """Submit user values for the current form step and continue the flow."""
        step = self._step
        if step is None or step.kind != "form":
            raise AuthError("no interactive VW ID form is pending")
        data: dict[str, str] = dict(step.hidden)
        for field in step.fields:
            raw = values.get(field.name, field.value)
            coerced = _normalize_submitted_value(field, raw)
            if _is_sensitive_field(field) and isinstance(coerced, str) and coerced:
                self._secrets.add(coerced)
            if field.kind == "checkbox":
                if coerced:
                    data[field.name] = field.options[0][0] if field.options else "on"
                continue
            data[field.name] = str(coerced) if coerced is not None else ""
        try:
            response, callback = self._submit_form(step.action, step.method, data)
        except AuthError as exc:
            raise AuthError(self._scrub(str(exc))) from None
        if callback is not None:
            return self._finish_callback(callback)
        return self._handle_post_password_page(response.url or step.url, response.text or "")

    # -- internals ------------------------------------------------------------
    def _add_secret_value(self, value: Any) -> None:
        if isinstance(value, str) and value:
            self._secrets.add(value)

    def _scrub(self, text: str) -> str:
        cleaned = text
        for secret in sorted(self._secrets, key=len, reverse=True):
            if secret:
                cleaned = cleaned.replace(secret, "***")
        return cleaned

    def _display_text(self, value: Any, limit: int = _MAX_ERROR_TEXT) -> str:
        return self._scrub(_sanitize_text(value, limit))

    def _resolve_action(self, action: str, page_url: str) -> str:
        target = action or page_url
        try:
            return self._client._identity_action_url(target, page_url)
        except AuthError as exc:
            raise AuthError(self._scrub(str(exc))) from None

    def _submit_form(
        self, action_url: str, method: str, data: Mapping[str, str]
    ) -> tuple[requests.Response, str | None]:
        method_upper = "GET" if method.strip().lower() == "get" else "POST"
        try:
            response = self._client._request(
                method_upper,
                action_url,
                data=None if method_upper == "GET" else dict(data),
                params=dict(data) if method_upper == "GET" else None,
                context="interactive form submission",
            )
            self._client._raise_for_status(response, "VW interactive form submission")
            response, callback = self._client._follow_https_redirects(response)
            if callback is None:
                self._client._raise_for_status(response, "VW interactive form submission")
        except AuthError as exc:
            raise AuthError(self._scrub(str(exc))) from None
        return response, callback

    def _finish_callback(self, callback: str) -> Session:
        callback_params = self._client._parse_callback(callback)
        for key in ("access_token", "id_token", "refresh_token", "code"):
            self._add_secret_value(callback_params.get(key))
        try:
            return self._client._complete_callback(callback)
        except AuthError as exc:
            raise AuthError(self._scrub(str(exc))) from None

    def _page_error(
        self,
        html: str,
        page: Mapping[str, Any],
        idk: Mapping[str, Any] | None,
    ) -> str:
        if idk is not None:
            error = _idk_error(idk)
            if error:
                return self._scrub(error)
        page_error = page.get("error")
        if isinstance(page_error, str) and page_error.strip():
            return self._scrub(page_error)
        return ""

    def _manual_step(
        self, page_url: str, page: Mapping[str, Any], challenge: str
    ) -> InteractiveLoginStep:
        title = self._display_text(page.get("title") or page.get("heading") or "VW ID", 120)
        message = self._display_text(page.get("message") or page.get("heading") or "", 400)
        instructions = f"Page requirement ({challenge}): {_INTERACTIVE_MANUAL_INSTRUCTIONS}"
        step = InteractiveLoginStep(
            kind="manual",
            url=_safe_display_url(page_url),
            title=title,
            message=message,
            instructions=self._scrub(instructions),
        )
        self._step = step
        return step

    def _form_step(
        self,
        page_url: str,
        page: Mapping[str, Any],
        form: Mapping[str, Any],
    ) -> InteractiveLoginStep:
        action = self._resolve_action(str(form.get("action") or ""), page_url)
        fields = tuple(form.get("fields") or ())
        title = self._display_text(page.get("title") or page.get("heading") or "VW ID", 120)
        message = self._display_text(page.get("message") or page.get("heading") or "", 400)
        step = InteractiveLoginStep(
            kind="form",
            url=_safe_display_url(page_url),
            title=title,
            message=message,
            fields=fields,
            hidden=dict(form.get("hidden") or {}),
            action=action,
            method=str(form.get("method") or "post").lower(),
            form_id=str(form.get("form_id") or ""),
            submit_label=str(form.get("submit_label") or "Continue"),
        )
        self._step = step
        return step

    def _form_auto_data(
        self,
        form: Mapping[str, Any],
        *,
        fill_email: bool,
        fill_password: bool,
        extra_values: Mapping[str, str] | None = None,
    ) -> tuple[dict[str, str], bool]:
        data: dict[str, str] = dict(form.get("hidden") or {})
        complete = True
        for field in form.get("fields") or ():
            if not isinstance(field, InteractiveLoginField):
                continue
            name_lower = field.name.lower()
            if field.kind == "checkbox":
                if field.value is True:
                    data[field.name] = field.options[0][0] if field.options else "on"
                elif field.required:
                    complete = False
                continue
            if field.kind in ("select", "radio"):
                value = str(field.value or "")
                if value:
                    data[field.name] = value
                elif field.required:
                    complete = False
                continue
            value = str(field.value or "")
            if field.kind == "password" and fill_password:
                value = self._password
            elif fill_email and (
                field.kind == "email"
                or name_lower in ("email", "username", "login", "user", "userid", "user_id")
            ):
                value = self._username
            if extra_values and field.name in extra_values:
                value = extra_values[field.name]
            if field.required and not value:
                complete = False
            data[field.name] = value
        return data, complete

    def _handle_auto_page(
        self, page_url: str, html: str, *, stage: str
    ) -> Session | InteractiveLoginStep:
        page = _parse_interactive_page(html)
        idk = _parse_idk(html)
        error = self._page_error(html, page, idk)
        if error:
            raise AuthError(self._scrub(f"VW login failed: {error}"))
        challenge = _challenge_kind(html, page)
        if challenge:
            return self._manual_step(page_url, page, challenge)
        if stage == "identifier":
            return self._handle_identifier_page(page_url, page, idk)
        if stage == "password":
            return self._handle_password_page(page_url, page, idk)
        return self._handle_post_password_page(page_url, html)

    def _handle_identifier_page(
        self, page_url: str, page: Mapping[str, Any], idk: Mapping[str, Any] | None
    ) -> Session | InteractiveLoginStep:
        form = _form_by_id_or_action(
            page,
            form_id="emailPasswordForm",
            action_contains="/login/identifier",
        )
        if form is None:
            form = _form_by_id_or_action(
                page,
                field_kinds=("email",),
                field_names=("email", "username", "login", "user"),
            )
        if form is None:
            best = _best_form(page)
            if best is not None:
                return self._form_step(page_url, page, best)
            raise AuthError(
                "unexpected VW login page: identifier form #emailPasswordForm not found; "
                "the IdP flow may have changed"
            )
        del idk
        data, complete = self._form_auto_data(
            form,
            fill_email=True,
            fill_password=bool(self._password),
        )
        if not complete:
            return self._form_step(page_url, page, form)
        if self._password:
            self._secrets.add(self._password)
        action = self._resolve_action(str(form.get("action") or ""), page_url)
        response, callback = self._submit_form(action, str(form.get("method") or "post"), data)
        if callback is not None:
            return self._finish_callback(callback)
        return self._handle_auto_page(
            response.url or page_url, response.text or "", stage="password"
        )

    def _handle_password_page(
        self, page_url: str, page: Mapping[str, Any], idk: Mapping[str, Any] | None
    ) -> Session | InteractiveLoginStep:
        form = _form_by_id_or_action(
            page,
            form_id="emailPasswordForm",
            action_contains="/login/authenticate",
            field_kinds=("password",),
        )
        if idk is not None:
            error = _idk_error(idk)
            if error:
                raise AuthError(self._scrub(f"VW login rejected credentials: {error}"))
            template_raw = idk.get("templateModel")
            template = template_raw if isinstance(template_raw, Mapping) else {}
            csrf_parameter = str(idk.get("csrf_parameterName") or "_csrf")
            csrf_token = str(idk.get("csrf_token") or "")
            hmac = str(template.get("hmac") or "")
            relay_state = str(template.get("relayState") or "")
            post_action = str(template.get("postAction") or "")
            hidden = dict(form.get("hidden") or {}) if form is not None else {}
            if not csrf_token:
                csrf_token = hidden.get(csrf_parameter, "")
            if not hmac:
                hmac = hidden.get("hmac", "")
            if not relay_state:
                relay_state = hidden.get("relayState", "")
            if not post_action and form is not None:
                post_action = str(form.get("action") or "")
            if not self._password:
                if form is None:
                    action = self._resolve_action(post_action, page_url)
                    field = InteractiveLoginField(
                        name="password",
                        kind="password",
                        label="Password",
                        required=True,
                    )
                    step = InteractiveLoginStep(
                        kind="form",
                        url=_safe_display_url(page_url),
                        title=self._display_text(
                            page.get("title") or page.get("heading") or "VW ID", 120
                        ),
                        message=self._display_text(
                            page.get("message") or page.get("heading") or "", 400
                        ),
                        fields=(field,),
                        hidden={
                            **hidden,
                            csrf_parameter: csrf_token,
                            "hmac": hmac,
                            "relayState": relay_state,
                            "email": self._username,
                        },
                        action=action,
                        method="post",
                        form_id=str(form.get("form_id") or "") if form else "",
                        submit_label=str(form.get("submit_label") or "Continue")
                        if form
                        else "Continue",
                    )
                    self._step = step
                    return step
                return self._form_step(page_url, page, form)
            if form is not None:
                data, complete = self._form_auto_data(
                    form,
                    fill_email=True,
                    fill_password=True,
                )
                if not complete:
                    return self._form_step(page_url, page, form)
            else:
                data = {}
            if not csrf_token:
                raise AuthError("unexpected VW password page: missing CSRF token in window._IDK")
            if not post_action:
                raise AuthError("unexpected VW password page: missing postAction in window._IDK")
            if not hmac or not relay_state:
                raise AuthError(
                    "unexpected VW password page: missing hmac/relayState in window._IDK"
                )
            data[csrf_parameter] = csrf_token
            data["relayState"] = relay_state
            data["hmac"] = hmac
            data["email"] = self._username
            data["password"] = self._password
            self._secrets.add(self._password)
            action = self._resolve_action(post_action, page_url)
            response, callback = self._submit_form(action, "post", data)
            if callback is not None:
                return self._finish_callback(callback)
            return self._handle_post_password_page(response.url or page_url, response.text or "")
        if form is None:
            best = _best_form(page)
            if best is not None:
                return self._form_step(page_url, page, best)
            raise AuthError(
                "unexpected VW password page: window._IDK form data not found; "
                "the IdP flow may have changed or an error page was returned"
            )
        data, complete = self._form_auto_data(
            form,
            fill_email=True,
            fill_password=bool(self._password),
        )
        if not complete or not self._password:
            return self._form_step(page_url, page, form)
        self._secrets.add(self._password)
        action = self._resolve_action(str(form.get("action") or ""), page_url)
        response, callback = self._submit_form(action, str(form.get("method") or "post"), data)
        if callback is not None:
            return self._finish_callback(callback)
        return self._handle_post_password_page(response.url or page_url, response.text or "")

    def _handle_post_password_page(
        self, page_url: str, html: str
    ) -> Session | InteractiveLoginStep:
        page = _parse_interactive_page(html)
        idk = _parse_idk(html)
        error = self._page_error(html, page, idk)
        if error:
            raise AuthError(self._scrub(f"VW login requires attention: {error}"))
        challenge = _challenge_kind(html, page)
        if challenge:
            return self._manual_step(page_url, page, challenge)
        best = _best_form(page)
        if best is not None:
            return self._form_step(page_url, page, best)
        raise AuthError(
            self._scrub(
                "VW login did not redirect to myvw://callback after password submission; "
                "credentials may be wrong or further verification is pending — " + _CHALLENGE_HINT
            )
        )
