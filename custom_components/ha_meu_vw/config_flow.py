"""Config flow and options flow for Meu VW."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from collections.abc import Mapping
from functools import partial
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_CLIENT_SECRET,
    CONF_ENABLE_COMMANDS,
    CONF_ENABLE_LOCATION_TRACKING,
    CONF_ENABLE_TRIPS,
    CONF_LOCATION_GRACE_PERIOD,
    CONF_LOCATION_POLL_INTERVAL,
    CONF_MOCK,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_REGION,
    CONF_SESSION,
    CONF_SESSION_TOKEN,
    CONF_SPIN,
    CONF_USERNAME,
    CONF_VIN,
    CONF_VINS,
    DEFAULT_ENABLE_LOCATION_TRACKING,
    DEFAULT_LOCATION_GRACE_PERIOD,
    DEFAULT_LOCATION_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_REGION,
    DOMAIN,
    MAX_LOCATION_GRACE_PERIOD,
    MAX_LOCATION_POLL_INTERVAL,
    MAX_POLL_INTERVAL,
    MIN_LOCATION_GRACE_PERIOD,
    MIN_LOCATION_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    NAME,
)
from .vwlib.auth import (
    AuthError,
    AuthNetworkError,
    InteractiveLogin,
    InteractiveLoginField,
    InteractiveLoginStep,
    MemorySessionStore,
    Session,
    VwAuthClient,
)
from .vwlib.client import ApiError, VwVehicleClient
from .vwlib.config import ClientConfig

LOGGER = logging.getLogger(__name__)

_PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)
_TEXT_SELECTOR = selector.TextSelector()

_CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
        ),
        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
    }
)

_TOKEN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SESSION_TOKEN): _PASSWORD_SELECTOR,
    }
)

_REAUTH_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_USERNAME, default=""): _TEXT_SELECTOR,
        vol.Optional(CONF_PASSWORD, default=""): _PASSWORD_SELECTOR,
        vol.Optional(CONF_SESSION_TOKEN, default=""): _PASSWORD_SELECTOR,
    }
)


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _build_client(
    *,
    username: str,
    password: str,
    session_token: str,
    region: str,
    mock: bool,
    spin: str = "",
    client_secret: str = "",
    vin: str = "",
) -> tuple[VwVehicleClient | Any, MemorySessionStore]:
    store = MemorySessionStore()
    config = ClientConfig(
        username=username,
        password=password,
        session_token=session_token,
        region=region,
        mock=mock,
        spin=spin,
        client_secret=client_secret,
        vin=vin,
    )
    from .vwlib.client import create_client

    return create_client(config, session_store=store), store


_CONF_ACCEPT_TERMS = "accept_terms"
_CONF_FIRST_NAME = "first_name"
_CONF_LAST_NAME = "last_name"
_CONF_CALLBACK_URL = "callback_url"
_MAX_UI_ERROR_DETAIL = 320

_TOKEN_LIKE_RE = re.compile(
    r"(?i)\b(password|senha|passcode|pin|token|code|otp|secret|refresh_token|"
    r"access_token|id_token|session_token|callback_url)=([^&\s\"'<>]+)"
)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}")


def _safe_display(value: Any, limit: int = 300) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    text = "".join(ch for ch in text if ch.isprintable())
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        return text[: limit - 3].rstrip() + "..."
    return text


def _error_detail(exc: BaseException, pending: Mapping[str, Any] | None = None) -> str:
    """Return a short, secret-scrubbed diagnostic string for UI/logs."""
    text = str(exc) or exc.__class__.__name__
    secrets_list = []
    if pending:
        for key in (CONF_PASSWORD, CONF_SESSION_TOKEN):
            value = pending.get(key)
            if isinstance(value, str) and len(value) >= 3:
                secrets_list.append(value)
    for secret in sorted(set(secrets_list), key=len, reverse=True):
        text = text.replace(secret, "***")
    text = _TOKEN_LIKE_RE.sub(r"\1=***", text)
    text = _JWT_RE.sub("***", text)
    text = _safe_display(text, _MAX_UI_ERROR_DETAIL)
    return f"{exc.__class__.__name__}: {text}"


def _safe_field_key(name: str, index: int, used: set[str]) -> str:
    candidate = re.sub(r"[^a-zA-Z0-9_]", "_", (name or "").strip().lower())
    candidate = re.sub(r"_+", "_", candidate).strip("_")
    if not candidate or not candidate[0].isalpha() or candidate.startswith("_"):
        candidate = f"vw_field_{index}"
    base = candidate
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _field_default(field: InteractiveLoginField) -> Any:
    if field.kind == "checkbox":
        return bool(field.value)
    if field.kind in ("select", "radio"):
        options = [value for value, _label in field.options]
        if field.value in options:
            return field.value
        return options[0] if options else ""
    if field.kind == "password":
        return ""
    return str(field.value or "")


def _field_selector(field: InteractiveLoginField) -> Any:
    if field.kind == "checkbox":
        return selector.BooleanSelector()
    if field.kind in ("select", "radio") and field.options:
        options = [{"value": value, "label": label or value} for value, label in field.options]
        return selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=options,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
    if field.kind == "password":
        return _PASSWORD_SELECTOR
    if field.kind == "email":
        return selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
        )
    if field.kind == "tel":
        return selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.TEL)
        )
    if field.kind == "number":
        return selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.NUMBER)
        )
    return _TEXT_SELECTOR


def _interactive_fields_help(step: InteractiveLoginStep) -> str:
    parts: list[str] = []
    for field in step.fields:
        label = _safe_display(field.label or field.name, 80)
        required = " *" if field.required else ""
        parts.append(f"{label}{required} [{field.kind}]")
    return _safe_display("; ".join(parts), 500) or "-"


def _terms_info(terms: Mapping[str, Any]) -> dict[str, str]:
    def first_text(keys: tuple[str, ...]) -> str:
        for key in keys:
            value = terms.get(key)
            if isinstance(value, str) and value.strip():
                return _safe_display(value, 300)
        return ""

    summary = first_text(("summary", "description", "text", "message", "content"))
    manifest = terms.get("manifest")
    if not summary:
        if isinstance(manifest, str):
            summary = _safe_display(manifest, 300)
        elif isinstance(manifest, (Mapping, list, tuple)):
            summary = _safe_display(
                str(manifest),
                300,
            )
    version = terms.get("manifestVersion")
    if version is None:
        version = terms.get("manifest_version")
    return {
        "title": first_text(("title", "name", "heading", "termTitle")) or "Carro Conectado terms",
        "summary": summary,
        "url": first_text(("url", "link", "href", "termUrl")),
        "manifest_version": _safe_display(version, 80) if version is not None else "",
    }


def _association_verified(client: Any) -> bool:
    payload = getattr(client, "_config_payload", None)

    def walk(value: Any) -> bool:
        if isinstance(value, Mapping):
            for key, item in value.items():
                normalized = str(key).replace("_", "").lower()
                if (
                    normalized == "associationstatus"
                    and isinstance(item, str)
                    and item.strip().upper() == "ASSOCIATION_VERIFIED"
                ):
                    return True
                if walk(item):
                    return True
        elif isinstance(value, (list, tuple)):
            return any(walk(item) for item in value)
        return False

    return walk(payload)


def _guess_owner_names(client: Any, username: str) -> tuple[str, str]:
    del username
    payload = getattr(client, "_config_payload", None)
    user: Any = None
    if isinstance(payload, Mapping):
        user = payload.get("user")
    if not isinstance(user, Mapping):
        return "", ""
    first = user.get("firstName") or user.get("first_name") or user.get("name") or ""
    last = user.get("lastName") or user.get("last_name") or ""
    return _safe_display(first, 80), _safe_display(last, 80)


class MeuVwConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Meu VW."""

    VERSION = 1

    # -- small helpers --------------------------------------------------------
    def _record_error(
        self,
        context: str,
        exc: BaseException,
        pending: Mapping[str, Any] | None = None,
    ) -> str:
        """Log and return a secret-scrubbed error detail for the UI."""
        detail = _error_detail(exc, pending)
        LOGGER.warning("Meu VW %s failed: %s", context, detail)
        LOGGER.debug(
            "Meu VW %s failure attributes: stage=%s status=%s error_code=%s",
            context,
            getattr(exc, "stage", None),
            getattr(exc, "status_code", None),
            getattr(exc, "error_code", None),
        )
        return detail

    def _show_menu(self) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user",
            menu_options=["credentials", "token", "browser", "mock"],
        )

    def _show_credentials_form(
        self, errors: dict[str, str] | None = None, *, detail: str = ""
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="credentials",
            data_schema=_CREDENTIALS_SCHEMA,
            errors=errors or {},
            description_placeholders={"error_detail": detail or "-"},
        )

    def _show_token_form(
        self, errors: dict[str, str] | None = None, *, detail: str = ""
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="token",
            data_schema=_TOKEN_SCHEMA,
            errors=errors or {},
            description_placeholders={"error_detail": detail or "-"},
        )

    def _new_browser_signin(self) -> str:
        """Generate a fresh authorize URL/state for the browser fallback."""
        state = secrets.token_urlsafe(24)
        auth = VwAuthClient(region=DEFAULT_REGION)
        try:
            url = auth.authorize_url(state=state)
        finally:
            auth.close()
        self._browser_state = state
        self._browser_authorize_url = url
        return url

    def _show_browser_form(
        self,
        errors: dict[str, str] | None = None,
        *,
        detail: str = "",
        refresh_url: bool = False,
    ) -> ConfigFlowResult:
        if refresh_url or not getattr(self, "_browser_authorize_url", None):
            self._new_browser_signin()
        schema = vol.Schema(
            {
                vol.Required(_CONF_CALLBACK_URL): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                )
            }
        )
        return self.async_show_form(
            step_id="browser",
            data_schema=schema,
            errors=errors or {},
            description_placeholders={
                "authorize_url": getattr(self, "_browser_authorize_url", "") or "-",
                "error_detail": detail or "-",
            },
        )

    def _show_reauth_form(
        self,
        entry: Any,
        errors: dict[str, str] | None = None,
        *,
        detail: str = "",
    ) -> ConfigFlowResult:
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_USERNAME, default=entry.data.get(CONF_USERNAME, "")
                ): _TEXT_SELECTOR,
                vol.Optional(CONF_PASSWORD, default=""): _PASSWORD_SELECTOR,
                vol.Optional(CONF_SESSION_TOKEN, default=""): _PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors or {},
            description_placeholders={"name": entry.title, "error_detail": detail or "-"},
        )

    async def _async_close_client(self, client: Any) -> None:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                await self.hass.async_add_executor_job(close)
            except Exception:  # pragma: no cover - defensive cleanup
                LOGGER.debug("Failed to close Meu VW client", exc_info=True)

    @staticmethod
    def _interactive_supported(client: Any) -> bool:
        auth = getattr(client, "auth", None)
        return callable(getattr(auth, "start_interactive_login", None))

    async def _async_start_interactive(
        self, client: Any, username: str, password: str
    ) -> tuple[InteractiveLogin | None, Session | InteractiveLoginStep | None]:
        auth = getattr(client, "auth", None)
        starter = getattr(auth, "start_interactive_login", None)
        if not callable(starter):
            return None, None
        interaction: InteractiveLogin = starter(username, password)
        outcome = await self.hass.async_add_executor_job(interaction.start)
        self._interactive = interaction
        return interaction, outcome

    def _show_interactive_step(
        self,
        step: InteractiveLoginStep,
        errors: dict[str, str] | None = None,
        *,
        detail: str = "",
    ) -> ConfigFlowResult:
        self._interactive_step = step
        used: set[str] = set()
        schema_fields: dict[Any, Any] = {}
        field_map: dict[str, str] = {}
        for index, field in enumerate(step.fields):
            safe_key = _safe_field_key(field.name, index, used)
            field_map[safe_key] = field.name
            default = _field_default(field)
            if field.required:
                schema_key: Any = vol.Required(safe_key, default=default)
            else:
                schema_key = vol.Optional(safe_key, default=default)
            schema_fields[schema_key] = _field_selector(field)
        self._interactive_field_map = field_map
        placeholders = {
            "title": _safe_display(step.title or step.form_id or "VW ID", 120),
            "message": _safe_display(step.message or "", 400) or "-",
            "url": _safe_display(step.url, 300) or "-",
            "fields": _interactive_fields_help(step),
            "error_detail": detail or "-",
        }
        return self.async_show_form(
            step_id="interactive",
            data_schema=vol.Schema(schema_fields),
            errors=errors or {},
            description_placeholders=placeholders,
        )

    def _show_manual_step(
        self,
        step: InteractiveLoginStep | None,
        errors: dict[str, str] | None = None,
        *,
        detail: str = "",
    ) -> ConfigFlowResult:
        if step is not None:
            self._interactive_manual = step
        manual = step or getattr(self, "_interactive_manual", None)
        title = _safe_display(getattr(manual, "title", "") or "VW ID verification", 120)
        message = _safe_display(getattr(manual, "message", "") or "", 400) or "-"
        url = _safe_display(getattr(manual, "url", "") or "", 300) or "-"
        instructions = _safe_display(
            getattr(manual, "instructions", "")
            or (
                "Complete the VW ID verification in the official Meu VW app, then paste a "
                "refresh token from the app here."
            ),
            500,
        )
        schema = vol.Schema({vol.Required(CONF_SESSION_TOKEN): _PASSWORD_SELECTOR})
        return self.async_show_form(
            step_id="manual_auth",
            data_schema=schema,
            errors=errors or {},
            description_placeholders={
                "title": title,
                "message": message,
                "url": url,
                "instructions": instructions,
                "error_detail": detail or "-",
            },
        )

    async def _async_apply_session(
        self, client: Any, store: MemorySessionStore | Any, session: Session
    ) -> None:
        if store is not None and hasattr(store, "save"):
            await self.hass.async_add_executor_job(store.save, session)
        client_store = getattr(client, "session_store", None)
        if client_store is not None and client_store is not store and hasattr(client_store, "save"):
            await self.hass.async_add_executor_job(client_store.save, session)
        login_fn = getattr(client, "login", None)
        if callable(login_fn):
            await self.hass.async_add_executor_job(login_fn)

    async def _async_handle_interactive_outcome(
        self, outcome: Session | InteractiveLoginStep | None
    ) -> ConfigFlowResult:
        if isinstance(outcome, Session):
            return await self._async_complete_interactive(outcome)
        if isinstance(outcome, InteractiveLoginStep):
            if outcome.kind == "manual":
                return self._show_manual_step(outcome)
            return self._show_interactive_step(outcome)
        raise AuthError("unexpected interactive login result")

    async def _async_complete_interactive(self, session: Session) -> ConfigFlowResult:
        client = getattr(self, "_interactive_client", None)
        store = getattr(self, "_interactive_store", None)
        pending = getattr(self, "_interactive_pending", {})
        if client is None:
            return self.async_abort(reason="interactive_failed")
        try:
            await self._async_apply_session(client, store, session)
        except AuthNetworkError as exc:
            detail = self._record_error("interactive session apply", exc, pending)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "cannot_connect", detail=detail)
        except AuthError as exc:
            detail = self._record_error("interactive session apply", exc, pending)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "invalid_auth", detail=detail)
        except Exception as exc:
            detail = self._record_error("interactive session apply", exc, pending)
            LOGGER.debug("Unexpected error applying Meu VW interactive session", exc_info=True)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "unknown", detail=detail)
        return await self._async_validate_and_finish(client, store, session, pending)

    async def _async_show_login_error(
        self, pending: Mapping[str, Any], error: str, *, detail: str = ""
    ) -> ConfigFlowResult:
        if pending.get("reauth"):
            entry = getattr(self, "_reauth_entry", None)
            if entry is not None:
                return self._show_reauth_form(entry, {"base": error}, detail=detail)
            return self.async_abort(reason="reauth_failed")
        source = pending.get("source")
        if source == "token":
            return self._show_token_form({"base": error}, detail=detail)
        if source == "browser":
            return self._show_browser_form({"base": error}, detail=detail, refresh_url=True)
        return self._show_credentials_form({"base": error}, detail=detail)

    async def _async_validate_and_finish(
        self,
        client: Any,
        store: MemorySessionStore | Any,
        session: Session | None,
        pending: dict[str, Any],
    ) -> ConfigFlowResult:
        try:
            vehicles = await self.hass.async_add_executor_job(client.list_vehicles)
        except AuthNetworkError as exc:
            detail = self._record_error("vehicle discovery", exc, pending)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "cannot_connect", detail=detail)
        except AuthError as exc:
            detail = self._record_error("vehicle discovery", exc, pending)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "invalid_auth", detail=detail)
        except ApiError as exc:
            detail = self._record_error("vehicle discovery API", exc, pending)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "cannot_connect", detail=detail)
        except Exception as exc:
            detail = self._record_error("vehicle discovery", exc, pending)
            LOGGER.debug("Unexpected error validating Meu VW credentials", exc_info=True)
            await self._async_close_client(client)
            return await self._async_show_login_error(pending, "unknown", detail=detail)

        if pending.get("reauth"):
            return await self._async_update_reauth(client, session, pending)
        if not vehicles:
            await self._async_close_client(client)
            return await self._async_show_login_error(
                pending,
                "no_vehicles",
                detail="Meu VW returned no vehicles in v2/core/vehicles/garage",
            )

        vin = str(pending.get(CONF_VIN) or "")
        target_vin = vin or (vehicles[0].vin if vehicles else "")
        needs_terms = False
        terms_check = getattr(client, "needs_terms_acceptance", None)
        if callable(terms_check):
            try:
                needs_terms = bool(
                    await self.hass.async_add_executor_job(partial(terms_check, vin or None))
                )
            except Exception as exc:
                LOGGER.warning("Could not check Meu VW terms status: %s", exc)
                needs_terms = False
        if needs_terms:
            self._terms_client = client
            self._terms_store = store
            self._terms_session = session
            self._terms_pending_data = pending
            self._terms_vin = target_vin
            self._terms_fetched = False
            self._terms_info = {}
            self._terms_fetch_failed = False
            self._terms_owner_names = _guess_owner_names(
                client, str(pending.get(CONF_USERNAME) or "")
            )
            return await self.async_step_accept_terms()

        result = self._create_entry_from_session(pending, session)
        await self._async_close_client(client)
        return result

    def _create_entry_from_session(
        self, pending: Mapping[str, Any], session: Session | None
    ) -> ConfigFlowResult:
        username = str(pending.get(CONF_USERNAME) or "")
        if username:
            title = f"{NAME} ({username})"
        elif pending.get("source") == "browser":
            title = f"{NAME} (browser sign-in)"
        else:
            title = f"{NAME} (refresh token)"
        return self.async_create_entry(
            title=title,
            data={
                CONF_MOCK: False,
                CONF_USERNAME: username,
                CONF_PASSWORD: str(pending.get(CONF_PASSWORD) or ""),
                CONF_SESSION_TOKEN: str(pending.get(CONF_SESSION_TOKEN) or ""),
                CONF_REGION: str(pending.get(CONF_REGION) or DEFAULT_REGION),
                CONF_VIN: str(pending.get(CONF_VIN) or ""),
                CONF_ENABLE_COMMANDS: bool(pending.get(CONF_ENABLE_COMMANDS, True)),
                CONF_SESSION: session.to_dict() if isinstance(session, Session) else None,
            },
        )

    async def _async_update_reauth(
        self,
        client: Any,
        session: Session | None,
        pending: Mapping[str, Any],
    ) -> ConfigFlowResult:
        entry = getattr(self, "_reauth_entry", None)
        if entry is None:
            await self._async_close_client(client)
            return self.async_abort(reason="reauth_failed")
        new_data = {
            **entry.data,
            CONF_USERNAME: str(pending.get(CONF_USERNAME) or entry.data.get(CONF_USERNAME, "")),
            CONF_PASSWORD: str(pending.get(CONF_PASSWORD) or ""),
            CONF_SESSION_TOKEN: str(pending.get(CONF_SESSION_TOKEN) or ""),
            CONF_SESSION: session.to_dict() if isinstance(session, Session) else None,
        }
        self.hass.config_entries.async_update_entry(entry, data=new_data)
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self._async_close_client(client)
        return self.async_abort(reason="reauth_successful")

    # -- onboarding: menu -> credentials / token / mock -----------------------
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Entry point: pick the simple e-mail/password path or an alternative."""
        del user_input
        return self._show_menu()

    async def async_step_mock(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Create the offline demo vehicle without asking for anything."""
        del user_input
        await self.async_set_unique_id("mock-default")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"{NAME} (mock demo)",
            data={
                CONF_MOCK: True,
                CONF_REGION: DEFAULT_REGION,
                CONF_VIN: "",
                CONF_ENABLE_COMMANDS: True,
            },
        )

    async def async_step_token(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Advanced fallback: paste a refresh token from the official app."""
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            token = _clean(user_input.get(CONF_SESSION_TOKEN))
            if not token:
                errors[CONF_SESSION_TOKEN] = "credentials_required"
                return self._show_token_form(errors)
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
            await self.async_set_unique_id(f"token-{token_hash}")
            self._abort_if_unique_id_configured()
            pending = {
                CONF_USERNAME: "",
                CONF_PASSWORD: "",
                CONF_SESSION_TOKEN: token,
                CONF_REGION: DEFAULT_REGION,
                CONF_VIN: "",
                CONF_ENABLE_COMMANDS: True,
                "source": "token",
                "reauth": False,
            }
            client, store = _build_client(
                username="",
                password="",
                session_token=token,
                region=DEFAULT_REGION,
                mock=False,
            )
            try:
                await self.hass.async_add_executor_job(client.login)
                session = getattr(client, "session", None)
                return await self._async_validate_and_finish(client, store, session, pending)
            except AuthNetworkError as exc:
                detail = self._record_error("token login", exc, pending)
                await self._async_close_client(client)
                errors["base"] = "cannot_connect"
            except AuthError as exc:
                detail = self._record_error("token login", exc, pending)
                await self._async_close_client(client)
                errors["base"] = "invalid_auth"
            except ApiError as exc:
                detail = self._record_error("token login API", exc, pending)
                await self._async_close_client(client)
                errors["base"] = "cannot_connect"
            except Exception as exc:
                detail = self._record_error("token login", exc, pending)
                LOGGER.debug("Unexpected error validating Meu VW token", exc_info=True)
                await self._async_close_client(client)
                errors["base"] = "unknown"
        return self._show_token_form(errors, detail=detail)

    async def async_step_browser(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Robust fallback: sign in via a real browser and paste the callback URL."""
        errors: dict[str, str] = {}
        detail = ""
        if user_input is None:
            return self._show_browser_form()
        callback_url = _clean(user_input.get(_CONF_CALLBACK_URL))
        if not callback_url:
            errors[_CONF_CALLBACK_URL] = "credentials_required"
            return self._show_browser_form(errors, refresh_url=True)
        expected_state = getattr(self, "_browser_state", None)
        if not expected_state:
            self._new_browser_signin()
            expected_state = self._browser_state
        pending = {
            CONF_USERNAME: "",
            CONF_PASSWORD: "",
            CONF_SESSION_TOKEN: "",
            CONF_REGION: DEFAULT_REGION,
            CONF_VIN: "",
            CONF_ENABLE_COMMANDS: True,
            "source": "browser",
            "reauth": False,
        }
        client, store = _build_client(
            username="",
            password="",
            session_token="",
            region=DEFAULT_REGION,
            mock=False,
        )
        auth = getattr(client, "auth", None)
        complete = getattr(auth, "complete_manual_callback", None)
        try:
            if not callable(complete):
                raise AuthError("browser sign-in callback exchange is not available")
            session = await self.hass.async_add_executor_job(
                partial(
                    complete,
                    callback_url,
                    expected_state=expected_state,
                )
            )
            if not isinstance(session, Session):
                raise AuthError("browser sign-in did not return a valid VW session")
            token_seed = session.refresh_token or session.access_token
            digest = hashlib.sha256(token_seed.encode("utf-8")).hexdigest()[:12]
            await self.async_set_unique_id(f"browser-{digest}")
            self._abort_if_unique_id_configured()
            await self._async_apply_session(client, store, session)
            return await self._async_validate_and_finish(client, store, session, pending)
        except AuthNetworkError as exc:
            detail = self._record_error("browser callback", exc, pending)
            await self._async_close_client(client)
            errors["base"] = "cannot_connect"
        except AuthError as exc:
            detail = self._record_error("browser callback", exc, pending)
            await self._async_close_client(client)
            errors["base"] = "invalid_auth"
        except ApiError as exc:
            detail = self._record_error("browser callback API", exc, pending)
            await self._async_close_client(client)
            errors["base"] = "cannot_connect"
        except Exception as exc:
            detail = self._record_error("browser callback", exc, pending)
            LOGGER.debug("Unexpected error completing browser sign-in", exc_info=True)
            await self._async_close_client(client)
            errors["base"] = "unknown"
        return self._show_browser_form(errors, detail=detail, refresh_url=True)

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The primary onboarding: Meu VW e-mail and password only."""
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            username = _clean(user_input.get(CONF_USERNAME))
            # Passwords are kept verbatim (do not strip whitespace).
            password = str(user_input.get(CONF_PASSWORD) or "")
            if not username:
                errors[CONF_USERNAME] = "credentials_required"
            if not password:
                errors[CONF_PASSWORD] = "credentials_required"
            if errors:
                return self._show_credentials_form(errors)

            await self.async_set_unique_id(username.lower())
            self._abort_if_unique_id_configured()
            pending = {
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
                CONF_SESSION_TOKEN: "",
                CONF_REGION: DEFAULT_REGION,
                CONF_VIN: "",
                CONF_ENABLE_COMMANDS: True,
                "source": "credentials",
                "reauth": False,
            }
            client, store = _build_client(
                username=username,
                password=password,
                session_token="",
                region=DEFAULT_REGION,
                mock=False,
            )
            if self._interactive_supported(client):
                self._interactive_client = client
                self._interactive_store = store
                self._interactive_pending = pending
                self._interactive_manual = None
                self._interactive_step = None
                try:
                    _interaction, outcome = await self._async_start_interactive(
                        client, username, password
                    )
                    return await self._async_handle_interactive_outcome(outcome)
                except AuthNetworkError as exc:
                    detail = self._record_error("interactive login start", exc, pending)
                    await self._async_close_client(client)
                    return self._show_credentials_form({"base": "cannot_connect"}, detail=detail)
                except AuthError as exc:
                    detail = self._record_error("interactive login start", exc, pending)
                    await self._async_close_client(client)
                    return self._show_credentials_form({"base": "invalid_auth"}, detail=detail)
                except ApiError as exc:
                    detail = self._record_error("interactive login start API", exc, pending)
                    await self._async_close_client(client)
                    return self._show_credentials_form({"base": "cannot_connect"}, detail=detail)
                except Exception as exc:
                    detail = self._record_error("interactive login start", exc, pending)
                    LOGGER.debug(
                        "Unexpected error starting Meu VW interactive login", exc_info=True
                    )
                    await self._async_close_client(client)
                    return self._show_credentials_form({"base": "unknown"}, detail=detail)

            try:
                await self.hass.async_add_executor_job(client.login)
                session = getattr(client, "session", None)
                return await self._async_validate_and_finish(client, store, session, pending)
            except AuthNetworkError as exc:
                detail = self._record_error("login", exc, pending)
                await self._async_close_client(client)
                errors["base"] = "cannot_connect"
            except AuthError as exc:
                detail = self._record_error("login", exc, pending)
                await self._async_close_client(client)
                errors["base"] = "invalid_auth"
            except ApiError as exc:
                detail = self._record_error("login API", exc, pending)
                await self._async_close_client(client)
                errors["base"] = "cannot_connect"
            except Exception as exc:
                detail = self._record_error("login", exc, pending)
                LOGGER.debug("Unexpected error validating Meu VW credentials", exc_info=True)
                await self._async_close_client(client)
                errors["base"] = "unknown"

        return self._show_credentials_form(errors, detail=detail)

    async def async_step_interactive(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        interaction = getattr(self, "_interactive", None)
        step = getattr(self, "_interactive_step", None)
        if interaction is None or step is None:
            pending = getattr(self, "_interactive_pending", {})
            if pending.get("reauth"):
                return self.async_abort(reason="reauth_failed")
            return self.async_abort(reason="interactive_failed")
        if user_input is None:
            return self._show_interactive_step(step)
        field_map = getattr(self, "_interactive_field_map", {})
        values = {
            raw_name: user_input.get(safe_key)
            for safe_key, raw_name in field_map.items()
            if safe_key in user_input
        }
        pending = getattr(self, "_interactive_pending", {})
        try:
            outcome = await self.hass.async_add_executor_job(interaction.submit, values)
        except AuthNetworkError as exc:
            detail = self._record_error("interactive step", exc, pending)
            return self._show_interactive_step(step, {"base": "cannot_connect"}, detail=detail)
        except AuthError as exc:
            detail = self._record_error("interactive step", exc, pending)
            return self._show_interactive_step(step, {"base": "invalid_auth"}, detail=detail)
        except ApiError as exc:
            detail = self._record_error("interactive step API", exc, pending)
            return self._show_interactive_step(step, {"base": "cannot_connect"}, detail=detail)
        except Exception as exc:
            detail = self._record_error("interactive step", exc, pending)
            LOGGER.debug("Unexpected error during Meu VW interactive step", exc_info=True)
            return self._show_interactive_step(step, {"base": "unknown"}, detail=detail)
        try:
            return await self._async_handle_interactive_outcome(outcome)
        except AuthNetworkError as exc:
            detail = self._record_error("interactive step", exc, pending)
            return self._show_interactive_step(step, {"base": "cannot_connect"}, detail=detail)
        except AuthError as exc:
            detail = self._record_error("interactive step", exc, pending)
            return self._show_interactive_step(step, {"base": "invalid_auth"}, detail=detail)

    async def async_step_manual_auth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        manual = getattr(self, "_interactive_manual", None)
        pending = dict(getattr(self, "_interactive_pending", {}) or {})
        if manual is None and not pending:
            return self.async_abort(reason="interactive_failed")
        if user_input is not None:
            token = _clean(user_input.get(CONF_SESSION_TOKEN))
            if not token:
                errors["base"] = "credentials_required"
                return self._show_manual_step(manual, errors)

            new_pending = {
                **pending,
                CONF_SESSION_TOKEN: token,
            }
            client, store = _build_client(
                username="",
                password="",
                session_token=token,
                region=str(new_pending.get(CONF_REGION) or DEFAULT_REGION),
                mock=False,
                vin=str(new_pending.get(CONF_VIN) or ""),
            )
            old_client = getattr(self, "_interactive_client", None)
            try:
                await self.hass.async_add_executor_job(client.login)
                session = getattr(client, "session", None)
                if old_client is not None and old_client is not client:
                    await self._async_close_client(old_client)
                self._interactive_client = client
                self._interactive_store = store
                self._interactive_pending = new_pending
                return await self._async_validate_and_finish(client, store, session, new_pending)
            except AuthNetworkError as exc:
                detail = self._record_error("manual session token", exc, new_pending)
                await self._async_close_client(client)
                errors["base"] = "cannot_connect"
            except AuthError as exc:
                detail = self._record_error("manual session token", exc, new_pending)
                await self._async_close_client(client)
                errors["base"] = "invalid_auth"
            except ApiError as exc:
                detail = self._record_error("manual session token API", exc, new_pending)
                await self._async_close_client(client)
                errors["base"] = "cannot_connect"
            except Exception as exc:
                detail = self._record_error("manual session token", exc, new_pending)
                LOGGER.debug("Unexpected error validating Meu VW session token", exc_info=True)
                await self._async_close_client(client)
                errors["base"] = "unknown"
        return self._show_manual_step(manual, errors, detail=detail)

    async def _async_fetch_terms(self, client: Any) -> tuple[dict[str, Any], bool]:
        fetch = getattr(client, "fetch_carnet_terms", None)
        if not callable(fetch):
            return {}, True
        try:
            terms = await self.hass.async_add_executor_job(fetch)
        except Exception as exc:
            LOGGER.warning("Could not fetch Carro Conectado terms: %s", exc)
            return {}, False
        if isinstance(terms, Mapping):
            return dict(terms), True
        return {}, True

    async def async_step_accept_terms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        client = getattr(self, "_terms_client", None)
        session = getattr(self, "_terms_session", None)
        pending = getattr(self, "_terms_pending_data", None)
        vin = str(getattr(self, "_terms_vin", "") or "")
        if client is None or pending is None:
            return self.async_abort(reason="interactive_failed")

        if not getattr(self, "_terms_fetched", False):
            terms, ok = await self._async_fetch_terms(client)
            self._terms_info = terms
            self._terms_fetch_failed = not ok
            self._terms_fetched = True
        info = _terms_info(getattr(self, "_terms_info", {}) or {})
        default_first, default_last = getattr(self, "_terms_owner_names", ("", ""))
        errors: dict[str, str] = {}
        if user_input is None:
            if getattr(self, "_terms_fetch_failed", False):
                errors["base"] = "terms_unavailable"
        else:
            accept = bool(user_input.get(_CONF_ACCEPT_TERMS, False))
            if not accept:
                await self._async_close_client(client)
                return self.async_abort(reason="terms_declined")
            first_name = _clean(user_input.get(_CONF_FIRST_NAME)) or default_first
            last_name = _clean(user_input.get(_CONF_LAST_NAME)) or default_last
            terms_raw = getattr(self, "_terms_info", {}) or {}
            manifest = terms_raw.get("manifest") if isinstance(terms_raw, Mapping) else None
            manifest_version = (
                terms_raw.get("manifestVersion") if isinstance(terms_raw, Mapping) else None
            )
            if manifest_version is None and isinstance(terms_raw, Mapping):
                manifest_version = terms_raw.get("manifest_version")
            accept_terms = getattr(client, "accept_carnet_terms", None)
            try:
                if callable(accept_terms):
                    await self.hass.async_add_executor_job(
                        partial(
                            accept_terms,
                            vin,
                            manifest=manifest,
                            manifest_version=manifest_version,
                        )
                    )
                if not _association_verified(client) and first_name and last_name:
                    owner = getattr(client, "accept_owner_terms", None)
                    if callable(owner):
                        await self.hass.async_add_executor_job(
                            partial(owner, vin, first_name, last_name)
                        )
                    privacy = getattr(client, "accept_privacy_terms", None)
                    if callable(privacy):
                        await self.hass.async_add_executor_job(
                            partial(privacy, first_name, last_name)
                        )
            except AuthError as exc:
                LOGGER.warning("Carro Conectado terms acceptance failed: %s", exc)
                errors["base"] = "terms_accept_failed"
            except ApiError as exc:
                LOGGER.warning("Carro Conectado terms API error: %s", exc)
                errors["base"] = "terms_accept_failed"
            except Exception:
                LOGGER.exception("Unexpected error accepting Carro Conectado terms")
                errors["base"] = "terms_accept_failed"
            else:
                result = self._create_entry_from_session(pending, session)
                await self._async_close_client(client)
                return result

        schema = vol.Schema(
            {
                vol.Required(_CONF_ACCEPT_TERMS, default=False): selector.BooleanSelector(),
                vol.Optional(_CONF_FIRST_NAME, default=default_first): _TEXT_SELECTOR,
                vol.Optional(_CONF_LAST_NAME, default=default_last): _TEXT_SELECTOR,
            }
        )
        placeholders = {
            "title": info["title"],
            "summary": info["summary"] or "-",
            "url": info["url"] or "-",
            "vin": vin or "-",
            "manifest_version": info["manifest_version"] or "-",
        }
        return self.async_show_form(
            step_id="accept_terms",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    # -- reauth ---------------------------------------------------------------
    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        del entry_data
        entry_id = self.context.get("entry_id")
        self._reauth_entry = (
            self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        entry = getattr(self, "_reauth_entry", None)
        if entry is None:
            return self.async_abort(reason="reauth_failed")
        if user_input is not None:
            username = _clean(user_input.get(CONF_USERNAME)) or entry.data.get(CONF_USERNAME, "")
            password = str(user_input.get(CONF_PASSWORD) or "")
            session_token = _clean(user_input.get(CONF_SESSION_TOKEN))
            if not session_token and not (username and password):
                errors["base"] = "credentials_required"
            else:
                pending = {
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                    CONF_SESSION_TOKEN: session_token,
                    CONF_REGION: entry.data.get(CONF_REGION, DEFAULT_REGION),
                    CONF_VIN: entry.data.get(CONF_VIN, ""),
                    CONF_ENABLE_COMMANDS: entry.data.get(CONF_ENABLE_COMMANDS, True),
                    "reauth": True,
                }
                client, store = _build_client(
                    username=username,
                    password=password,
                    session_token=session_token,
                    region=entry.data.get(CONF_REGION, DEFAULT_REGION),
                    mock=False,
                    client_secret=entry.data.get(CONF_CLIENT_SECRET, ""),
                )
                if (
                    not session_token
                    and username
                    and password
                    and self._interactive_supported(client)
                ):
                    self._interactive_client = client
                    self._interactive_store = store
                    self._interactive_pending = pending
                    self._interactive_manual = None
                    self._interactive_step = None
                    try:
                        _interaction, outcome = await self._async_start_interactive(
                            client, username, password
                        )
                        return await self._async_handle_interactive_outcome(outcome)
                    except AuthNetworkError as exc:
                        detail = self._record_error("interactive reauth", exc, pending)
                        await self._async_close_client(client)
                        errors["base"] = "cannot_connect"
                    except AuthError as exc:
                        detail = self._record_error("interactive reauth", exc, pending)
                        await self._async_close_client(client)
                        errors["base"] = "invalid_auth"
                    except ApiError as exc:
                        detail = self._record_error("interactive reauth API", exc, pending)
                        await self._async_close_client(client)
                        errors["base"] = "cannot_connect"
                    except Exception as exc:
                        detail = self._record_error("interactive reauth", exc, pending)
                        LOGGER.debug(
                            "Unexpected error during Meu VW interactive reauth", exc_info=True
                        )
                        await self._async_close_client(client)
                        errors["base"] = "unknown"
                else:
                    try:
                        await self.hass.async_add_executor_job(client.login)
                        session = getattr(client, "session", None)
                        return await self._async_validate_and_finish(
                            client, store, session, pending
                        )
                    except AuthNetworkError as exc:
                        detail = self._record_error("reauth", exc, pending)
                        await self._async_close_client(client)
                        errors["base"] = "cannot_connect"
                    except AuthError as exc:
                        detail = self._record_error("reauth", exc, pending)
                        await self._async_close_client(client)
                        errors["base"] = "invalid_auth"
                    except ApiError as exc:
                        detail = self._record_error("reauth API", exc, pending)
                        await self._async_close_client(client)
                        errors["base"] = "cannot_connect"
                    except Exception as exc:
                        detail = self._record_error("reauth", exc, pending)
                        LOGGER.debug("Unexpected error during Meu VW reauth", exc_info=True)
                        await self._async_close_client(client)
                        errors["base"] = "unknown"

        return self._show_reauth_form(entry, errors, detail=detail)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> OptionsFlow:
        return MeuVwOptionsFlow()


class MeuVwOptionsFlow(OptionsFlow):
    """Options: poll interval, vehicle selection, commands and SPIN."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        coordinator = (self.hass.data.get(DOMAIN) or {}).get(entry.entry_id)
        available_vins: list[str] = []
        if coordinator is not None and getattr(coordinator, "data", None):
            available_vins = sorted(coordinator.data.keys())

        legacy_vin = _clean(entry.options.get(CONF_VIN, entry.data.get(CONF_VIN, ""))).upper()
        raw_vins = entry.options.get(CONF_VINS)
        if isinstance(raw_vins, list):
            selected_vins = sorted(
                {str(item).strip().upper() for item in raw_vins if str(item).strip()}
            )
        else:
            selected_vins = [legacy_vin] if legacy_vin else []
        if available_vins:
            selected_vins = [vin for vin in selected_vins if vin in available_vins]

        if user_input is not None:
            if available_vins and CONF_VINS in user_input:
                vins = sorted(
                    {
                        str(item).strip().upper()
                        for item in (user_input.get(CONF_VINS) or [])
                        if str(item).strip()
                    }
                )
                vin_value = ""
            else:
                vins = []
                vin_value = _clean(user_input.get(CONF_VIN)).upper()
            options = {
                CONF_POLL_INTERVAL: int(user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)),
                CONF_ENABLE_LOCATION_TRACKING: bool(
                    user_input.get(
                        CONF_ENABLE_LOCATION_TRACKING,
                        DEFAULT_ENABLE_LOCATION_TRACKING,
                    )
                ),
                CONF_LOCATION_POLL_INTERVAL: int(
                    user_input.get(
                        CONF_LOCATION_POLL_INTERVAL,
                        DEFAULT_LOCATION_POLL_INTERVAL,
                    )
                ),
                CONF_LOCATION_GRACE_PERIOD: int(
                    user_input.get(
                        CONF_LOCATION_GRACE_PERIOD,
                        DEFAULT_LOCATION_GRACE_PERIOD,
                    )
                ),
                CONF_VIN: vin_value,
                CONF_VINS: vins,
                CONF_SPIN: str(user_input.get(CONF_SPIN) or "").strip(),
                CONF_ENABLE_COMMANDS: bool(user_input.get(CONF_ENABLE_COMMANDS, True)),
                CONF_ENABLE_TRIPS: bool(user_input.get(CONF_ENABLE_TRIPS, True)),
            }
            return self.async_create_entry(title="", data=options)

        schema_fields: dict[Any, Any] = {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=entry.options.get(
                    CONF_POLL_INTERVAL,
                    entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MIN_POLL_INTERVAL, max=MAX_POLL_INTERVAL),
            ),
            vol.Optional(
                CONF_ENABLE_LOCATION_TRACKING,
                default=entry.options.get(
                    CONF_ENABLE_LOCATION_TRACKING,
                    entry.data.get(
                        CONF_ENABLE_LOCATION_TRACKING,
                        DEFAULT_ENABLE_LOCATION_TRACKING,
                    ),
                ),
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_LOCATION_POLL_INTERVAL,
                default=entry.options.get(
                    CONF_LOCATION_POLL_INTERVAL,
                    entry.data.get(
                        CONF_LOCATION_POLL_INTERVAL,
                        DEFAULT_LOCATION_POLL_INTERVAL,
                    ),
                ),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(
                    min=MIN_LOCATION_POLL_INTERVAL,
                    max=MAX_LOCATION_POLL_INTERVAL,
                ),
            ),
            vol.Optional(
                CONF_LOCATION_GRACE_PERIOD,
                default=entry.options.get(
                    CONF_LOCATION_GRACE_PERIOD,
                    entry.data.get(
                        CONF_LOCATION_GRACE_PERIOD,
                        DEFAULT_LOCATION_GRACE_PERIOD,
                    ),
                ),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(
                    min=MIN_LOCATION_GRACE_PERIOD,
                    max=MAX_LOCATION_GRACE_PERIOD,
                ),
            ),
        }
        options_union = sorted(set(available_vins) | set(selected_vins))
        if options_union:
            schema_fields[vol.Optional(CONF_VINS, default=selected_vins)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options_union,
                    multiple=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        else:
            schema_fields[vol.Optional(CONF_VIN, default=legacy_vin)] = _TEXT_SELECTOR
        schema_fields[
            vol.Optional(
                CONF_SPIN,
                default=entry.options.get(CONF_SPIN, entry.data.get(CONF_SPIN, "")),
            )
        ] = _PASSWORD_SELECTOR
        schema_fields[
            vol.Required(
                CONF_ENABLE_COMMANDS,
                default=entry.options.get(
                    CONF_ENABLE_COMMANDS,
                    entry.data.get(CONF_ENABLE_COMMANDS, True),
                ),
            )
        ] = selector.BooleanSelector()
        schema_fields[
            vol.Required(
                CONF_ENABLE_TRIPS,
                default=entry.options.get(
                    CONF_ENABLE_TRIPS,
                    entry.data.get(CONF_ENABLE_TRIPS, True),
                ),
            )
        ] = selector.BooleanSelector()
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema_fields))
