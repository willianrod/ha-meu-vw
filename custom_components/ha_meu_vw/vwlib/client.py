"""Vehicle client boundary and live Meu VW API client.

Everything above this layer (Home Assistant coordinator/entities, or the
optional add-on service loop) talks to a :class:`VehicleClient` and the
normalized :class:`~vwlib.models.VehicleState`.

The live implementation uses the Brazil "Meu VW"
(``myvw-core-api.itd.vw.com.br``) REST contract recovered from APK 52.5.0 /
60.6.4. Remote request shapes for lock/unlock, honk/flash (`{horn, lights}`),
engine start/stop, SPIN and pairing are implemented from static evidence;
server-side SPIN enforcement and engine-start pairing acceptance remain
unverified live (see ``docs/API-RESEARCH.md``).
"""

from __future__ import annotations

import logging
import math
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from .auth import (
    AuthClient,
    AuthError,
    MemorySessionStore,
    MockAuthClient,
    Session,
    SessionStore,
    VwAuthClient,
)
from .capabilities import VehicleCapabilities, derive_capabilities
from .models import LocationReading, VehicleState, format_timestamp

LOGGER = logging.getLogger(__name__)

DEFAULT_API_BASE_URL = "https://myvw-core-api.itd.vw.com.br/api/"
SOB_API_BASE_URL = "https://sob-api-global.itd.vw.com.br/api/"
DEALER_API_BASE_URL = "https://myvw-international-dealers.itd.vw.com.br/api/"
ZAPAY_URL = "https://vw.usezapay.com.br/"
CONFIG_PATH = "v2/core/configuration/country"
GARAGE_PATH = "v2/core/vehicles/garage"
CARNET_GARAGE_PATH = "v2/carnet/garage"
CARNET_VEHICLE_VIN_PATH = "v2/carnet/vehicles/vin/{vin}"
CARNET_USER_PATH = "v2/carnet/user/{email}"
STATUS_PATH = "v2/carnet/vehiclesStatus/vehicle/{vehicle_id}"
ONLINE_STATUS_PATH = "v2/carnet/vehiclesStatus/onlinestatus/vehicle/{vehicle_id}"
LATEST_LOCATION_PATH = "v2/carnet/vehiclesStatus/latestLocation/vehicle/{vehicle_id}"
LOCK_UNLOCK_PATH = "v2/carnet/remote/lockunlock/vehicle/{vehicle_id}"
HONKFLASH_PATH = "v2/carnet/remote/honkflash/vehicle/{vehicle_id}"
ENGINE_START_PATH = "v2/carnet/remote/engine/start/vehicle/{vehicle_id}"
ENGINE_STOP_PATH = "v2/carnet/remote/engine/stop/vehicle/{vehicle_id}"
SPIN_PATH = "v2/carnet/user/{user_id}/spin"
SPIN_STATUS_PATH = "v2/carnet/user/{user_id}/spin/status"
SPIN_CHECK_PATH = "v2/carnet/user/{user_id}/check"
SPIN_OTP_TRIGGER_PATH = "v2/carnet/user/{user_id}/spin/otp/trigger"
SPIN_OTP_PATH = "v2/carnet/user/{user_id}/spin/otp"
PAIRING_PATH = "v2/carnet/pair/vehicle/{vehicle_id}"
PAIRING_PROCESS_PATH = "v2/carnet/pair/vehicle/{vehicle_id}/pairingProcess"
PAIRING_REQUEST_PATH = "v2/carnet/pair/vehicle/{vehicle_id}/pairingRequests/{request_id}"
PAIRING_REQUESTS_PATH = "v2/carnet/pair/vehicle/{vehicle_id}/pairingRequests/"
STATUS_REFRESH_PATH = "v2/carnet/vehiclesStatus/vehicle/{vehicle_id}/refresh"
HISTORY_PATH = "v2/carnet/history/vehicle/{vehicle_id}/correlationId/{correlation_id}"
MAINTENANCE_DETAILED_PATH = (
    "v1/service-package/maintenance/detailed/{model_code_id}/{dealer_region}/{revision}"
)
SERVICE_OFFERS_PATH = "v1/service-package/offers/{model_code_id}/{dealer_code}"
DEALER_BY_CODE_PATH = "v1/dealers/byCode/{partner_id}"
TRIP_STATS_PATH = "v2/carnet/remotetripstats/vehicle/{vehicle_id}"
TRIP_STATS_SUMMARY_PATH = "v2/carnet/remotetripstats/vehicle/{vehicle_id}/summary"
CARNET_TERMS_PATH = "v2/carnet/tsds/securecontent/tos"
CARNET_ACCEPT_TOS_PATH = "v2/carnet/tsds/enrollment/tos"
CARNET_ACCEPT_OWNER_PATH = "v2/carnet/account/enrollment/owner"
CARNET_ACCEPT_PRIVACY_PATH = "v2/carnet/account/enrollment/privacy"

MAX_GET_RETRIES = 2
RETRY_BACKOFF_SECONDS = 1.0
ERROR_MESSAGE_LIMIT = 200
SERVICE_CACHE_TTL = timedelta(hours=24)
SERVICE_FAILURE_RETRY = timedelta(minutes=30)
TRIP_CACHE_TTL = timedelta(hours=1)
TRIP_FAILURE_RETRY = timedelta(minutes=15)
TELEMETRY_FRESH_AGE = timedelta(days=7)
RECENT_TRIPS_LIMIT = 10

# Upstream telemetry timestamps like "2022-11-27 17:45" are naive; the app's
# market is Brazil, so naive timestamps are interpreted as America/Sao_Paulo
# (fixed -03:00; Brazil has not observed DST since 2019). [inferred]
BRAZIL_STANDARD_OFFSET = timezone(timedelta(hours=-3))


class ApiError(RuntimeError):
    """Raised when a live Meu VW API request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class VehicleCommand(StrEnum):
    """Remote commands supported by the integration/add-on."""

    LOCK = "lock"
    UNLOCK = "unlock"
    HONK = "honk"
    FLASH = "flash"
    HONK_FLASH = "honk_flash"
    ENGINE_START = "engine_start"
    ENGINE_STOP = "engine_stop"

    @classmethod
    def from_mqtt_payload(cls, payload: str) -> VehicleCommand:
        """Map a command payload (e.g. ``LOCK``, ``HONK_FLASH``) to a command."""
        normalized = payload.strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "start": "engine_start",
            "start_engine": "engine_start",
            "engine_start": "engine_start",
            "stop": "engine_stop",
            "stop_engine": "engine_stop",
            "engine_stop": "engine_stop",
            "honk_flash": "honk_flash",
            "honkflash": "honk_flash",
            "jingle": "honk_flash",
        }
        normalized = aliases.get(normalized, normalized)
        try:
            return cls(normalized)
        except ValueError as exc:
            allowed = ", ".join(item.value.upper() for item in cls)
            raise ValueError(
                f"unsupported command payload {payload!r}; expected one of {allowed}"
            ) from exc


@dataclass(frozen=True)
class CommandResult:
    """Outcome of a remote command request."""

    success: bool
    message: str = ""
    correlation_id: str | None = None


@dataclass(frozen=True)
class VehicleInfo:
    """Basic vehicle identity returned by the account."""

    vin: str
    nickname: str = ""
    model: str = ""
    version_name: str = ""
    model_year: int | None = None
    license_plate: str = ""
    vehicle_id: str | None = None
    capabilities: VehicleCapabilities = field(default_factory=VehicleCapabilities)


class VehicleClient(ABC):
    """Interface the service loop and Home Assistant coordinator depend on."""

    @abstractmethod
    def login(self) -> None:
        """Authenticate with the backend. Must be idempotent."""

    @abstractmethod
    def list_vehicles(self) -> list[VehicleInfo]:
        """Return vehicles visible to the authenticated account."""

    @abstractmethod
    def get_telemetry(self, vin: str) -> VehicleState:
        """Fetch and normalize the current state of *vin*."""

    def get_latest_location(self, vin: str) -> LocationReading | None:
        """Fetch a location-only update; default implementations may return ``None``."""
        del vin
        return None

    def get_capabilities(self, vin: str) -> VehicleCapabilities:
        """Return the capability snapshot derived during discovery/polling."""
        del vin
        return VehicleCapabilities()

    @abstractmethod
    def send_command(
        self,
        vin: str,
        command: VehicleCommand,
        *,
        spin: str | None = None,
        pairing: Mapping[str, Any] | None = None,
    ) -> CommandResult:
        """Send a remote command to *vin*."""

    def close(self) -> None:  # noqa: B027 - optional cleanup hook
        """Release backend resources. The default implementation is a no-op."""


# ---------------------------------------------------------------------------
# Tolerant parsing helpers for upstream payloads.
# ---------------------------------------------------------------------------
def _normalize_base_url(url: str) -> str:
    base = url.strip()
    if not base.endswith("/"):
        base += "/"
    return base


def _enabled_module_names(raw: Any) -> set[str]:
    """Extract enabled module names from the config list or legacy boolean map."""
    names: set[str] = set()
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            if value and isinstance(key, str) and key.strip():
                names.add(key.strip())
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, Mapping):
                name = _text(_pick(item, "moduleName", "name"))
            else:
                name = _text(item)
            if name:
                names.add(name)
    return names


def _snake_case(key: str) -> str:
    text = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", key.strip())
    text = re.sub(r"[^0-9A-Za-z_]+", "_", text)
    return re.sub(r"_+", "_", text).strip("_").lower()


def _boolish(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes", "on", "available", "active"}:
            return True
        if text in {"false", "0", "no", "off", "not_available", "unavailable", "inactive"}:
            return False
    return None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError:
            return None
    return None


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def parse_api_timestamp(value: Any) -> datetime | None:
    """Parse an upstream timestamp, returning ``None`` when invalid.

    Accepts ISO-8601 strings (with ``Z``/offset), naive datetime strings such as
    ``"2022-11-27 17:45"`` (interpreted as ``-03:00``, see
    :data:`BRAZIL_STANDARD_OFFSET`), and :class:`datetime` objects. Never raises:
    a malformed optional timestamp must not fail a poll.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        # Live latestLocation/vhs timestamps are epoch milliseconds; accept
        # epoch seconds too (unknown units are not invented).
        timestamp = float(value)
        if not math.isfinite(timestamp):
            return None
        if abs(timestamp) > 1e11:  # milliseconds
            timestamp /= 1000.0
        if timestamp < 1e9:  # reject tiny numbers (not a plausible Unix timestamp)
            return None
        try:
            parsed = datetime.fromtimestamp(timestamp, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            # Numeric strings can also carry epoch milliseconds/seconds.
            try:
                numeric = float(text)
            except ValueError:
                return None
            return parse_api_timestamp(numeric)
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BRAZIL_STANDARD_OFFSET)
    try:
        return parsed.astimezone(UTC)
    except (OverflowError, ValueError):
        return None


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _unwrap_data(body: Any) -> Mapping[str, Any]:
    """Return ``body['data']`` when it is an object, else the body object."""
    if not isinstance(body, Mapping):
        return {}
    data = body.get("data")
    if isinstance(data, Mapping):
        return data
    return body


def _safe_float(
    value: Any, *, minimum: float | None = None, maximum: float | None = None
) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def _pick(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None and mapping[key] != "":
            return mapping[key]
    return None


def _extract_coordinates(obj: Any) -> tuple[float | None, float | None]:
    mapping = _as_mapping(obj)
    if not mapping:
        return None, None
    lat = _safe_float(_pick(mapping, "latitude", "lat", "Latitude"), minimum=-90.0, maximum=90.0)
    lon = _safe_float(
        _pick(mapping, "longitude", "lng", "lon", "long", "Longitude"),
        minimum=-180.0,
        maximum=180.0,
    )
    return lat, lon


def _extract_timestamp_field(obj: Any, *keys: str) -> datetime | None:
    mapping = _as_mapping(obj)
    if not mapping:
        return None
    if not keys:
        keys = ("timestamp", "eventTimeStamp", "eventTimestamp", "timeStamp")
    return parse_api_timestamp(_pick(mapping, *keys))


def parse_latest_location(body: Any) -> LocationReading | None:
    """Parse a ``latestLocation`` response without raising on partial/invalid data.

    Live shape (2026-12-22)::

        {"data": {"eventTimeStamp": <epoch ms>, "source": "vehicleStatus",
                  "location": {"latitude": ..., "longitude": ...,
                               "headingDirection": "NORTH"}}}

    Top-level coordinates/ISO timestamps are also tolerated. Missing fields
    stay ``None`` so callers preserve cached values instead of overwriting
    them with blank or fabricated timestamps.
    """
    if not isinstance(body, Mapping):
        return None
    latest = _unwrap_data(body)
    if not latest:
        return None
    latest_loc = _as_mapping(latest.get("location"))
    latitude, longitude = _extract_coordinates(latest_loc)
    if latitude is None or longitude is None:
        fallback_lat, fallback_lon = _extract_coordinates(latest)
        if latitude is None:
            latitude = fallback_lat
        if longitude is None:
            longitude = fallback_lon
    location_at = None
    if latitude is not None and longitude is not None:
        location_at = _extract_timestamp_field(
            latest,
            "eventTimeStamp",
            "eventTimestamp",
            "timestamp",
            "timeStamp",
        )
    heading_raw = latest_loc.get("headingDirection") or latest.get("headingDirection")
    heading = heading_raw.strip() if isinstance(heading_raw, str) and heading_raw.strip() else None
    source_raw = latest.get("source")
    location_source = (
        source_raw.strip() if isinstance(source_raw, str) and source_raw.strip() else None
    )
    if latitude is None or longitude is None:
        latitude = None
        longitude = None
        location_at = None
    if (
        latitude is None
        and longitude is None
        and location_at is None
        and heading is None
        and location_source is None
    ):
        return None
    return LocationReading(
        latitude=latitude,
        longitude=longitude,
        location_at=location_at,
        heading=heading,
        location_source=location_source,
    )


def _sanitize_message(value: Any, limit: int = ERROR_MESSAGE_LIMIT) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = " ".join(text.split())
    text = "".join(ch for ch in text if ch.isprintable())
    if len(text) > limit:
        return text[: limit - 3].rstrip() + "..."
    return text


def _error_message(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, Mapping):
        for key in ("message", "error_description", "error", "detail"):
            candidate = body.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return _sanitize_message(candidate)
        nested = body.get("data")
        if isinstance(nested, Mapping):
            for key in ("message", "error_description", "error", "detail"):
                candidate = nested.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return _sanitize_message(candidate)
    try:
        text = response.text or ""
    except Exception:  # pragma: no cover - defensive
        text = ""
    sanitized = _sanitize_message(text)
    if sanitized:
        return sanitized
    reason = getattr(response, "reason", "")
    return _sanitize_message(reason) or "request failed"


def _iter_dicts(value: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _iter_dicts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_dicts(item)


def _extract_garage_items(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]
    if isinstance(payload, Mapping):
        for key in ("data", "vehicles", "garage"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                return [item for item in candidate if isinstance(item, Mapping)]
            if isinstance(candidate, Mapping):
                nested = _extract_garage_items(candidate)
                if nested:
                    return nested
        if any(key in payload for key in ("vin", "vinNumber")):
            return [payload]
    return []


def _explicit_carnet_vehicle_id(payload: Any, vin: str) -> str | None:
    """Read ``config.carnet.vehicle.vehicleId`` if present and applicable."""
    config = _as_mapping(payload)
    carnet = _as_mapping(config.get("carnet"))
    vehicle = _as_mapping(carnet.get("vehicle"))
    vehicle_id = _pick(vehicle, "vehicleId", "vehicleID")
    if vehicle_id is None:
        vehicle_id = _pick(carnet, "vehicleId", "vehicleID")
    if vehicle_id is None:
        return None
    vehicle_vin = vehicle.get("vin") if isinstance(vehicle, Mapping) else None
    if (
        isinstance(vehicle_vin, str)
        and vehicle_vin.strip()
        and vehicle_vin.strip().upper() != vin.strip().upper()
    ):
        return None
    return str(vehicle_id).strip() or None


def _match_vin(mapping: Mapping[str, Any], vin: str) -> bool:
    target = vin.strip().upper()
    for key in ("vin", "vinNumber", "vehicleVin", "chassi", "chassis"):
        value = mapping.get(key)
        if isinstance(value, str) and value.strip().upper() == target:
            return True
    return False


def _search_vehicle_id(
    payload: Any,
    vin: str,
    *,
    keys: tuple[str, ...],
) -> str | None:
    for mapping in _iter_dicts(payload):
        if not _match_vin(mapping, vin):
            continue
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
    return None


# ---------------------------------------------------------------------------
# SOB / dealer / trip statistics normalization helpers.
# ---------------------------------------------------------------------------
_ORDINAL_REVISIONS: dict[str, int] = {
    "primeira": 1,
    "first": 1,
    "segunda": 2,
    "second": 2,
    "terceira": 3,
    "third": 3,
    "quarta": 4,
    "fourth": 4,
    "quinta": 5,
    "fifth": 5,
    "sexta": 6,
    "sixth": 6,
    "setima": 7,
    "seventh": 7,
    "oitava": 8,
    "eighth": 8,
    "nona": 9,
    "ninth": 9,
    "decima": 10,
    "tenth": 10,
}


def _ordinal_revision(title: Any) -> int | None:
    if not isinstance(title, str) or not title.strip():
        return None
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    for word, number in _ORDINAL_REVISIONS.items():
        if re.search(rf"\b{word}\b", text):
            return number
    match = re.search(r"(\d+)\s*(?:a|o|st|nd|rd|th)?\s*revis", text)
    if not match:
        match = re.search(r"revis\w*\s*(\d+)", text)
    if match:
        return int(match.group(1))
    return None


def _derive_revision_number(sob: Mapping[str, Any]) -> int | None:
    next_service = _as_mapping(sob.get("nextService"))
    from_title = _ordinal_revision(next_service.get("title"))
    if from_title is not None and from_title > 0:
        return from_title
    history = sob.get("automaticVehicleHistorical")
    if isinstance(history, list):
        return len(history) + 1
    planned = _as_mapping(sob.get("revisionPlannedDetail"))
    from_plan = _int_or_none(planned.get("revisionCount"))
    if from_plan is not None and from_plan > 0:
        return from_plan
    return None


def _normalize_complementary_item(item: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    mapping = (
        ("Id", "id", _int_or_none),
        ("Preco", "price", _safe_float),
        ("PrecoTotal", "total_price", _safe_float),
        ("PrecoKit", "kit_price", _safe_float),
        ("PrecoRegiao", "region_price", _safe_float),
        ("ItemDescricao", "description", _text),
        ("Tempo", "time", _safe_float),
        ("Quantidade", "quantity", _safe_float),
        ("Dica", "tip", _text),
        ("Imagem", "image", _image_url),
        ("TempoServico", "service_time", _text),
        ("Periodicidade", "periodicity", _text),
    )
    for src, dst, converter in mapping:
        if src in item:
            value = converter(item.get(src))
            if value is not None and value != "":
                result[dst] = value
    return result


def _image_url(value: Any) -> str | None:
    text = _text(value)
    if text is None:
        return None
    if text.startswith("http://"):
        return "https://" + text[len("http://") :]
    return text


def _normalize_replaced_item(item: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    mapping = (
        ("Id", "id", _int_or_none),
        ("Item", "item", _text),
        ("Quantidade", "quantity", _safe_float),
        ("Dica", "tip", _text),
        ("UnidadeMedida", "unit", _text),
        ("Imagem", "image", _image_url),
    )
    for src, dst, converter in mapping:
        if src in item:
            value = converter(item.get(src))
            if value is not None and value != "":
                result[dst] = value
    return result


def _normalize_checked_item(item: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    mapping = (
        ("Id", "id", _int_or_none),
        ("Item", "item", _text),
        ("Dica", "tip", _text),
        ("Imagem", "image", _image_url),
    )
    for src, dst, converter in mapping:
        if src in item:
            value = converter(item.get(src))
            if value is not None and value != "":
                result[dst] = value
    return result


def _normalize_maintenance_plan(body: Any) -> dict[str, Any]:
    if not isinstance(body, Mapping) or not body:
        return {}
    if not any(
        body.get(key) not in (None, "")
        for key in (
            "Revisao",
            "RevisaoDesc",
            "ItensComplementares",
            "ItensSubstituidos",
            "ItensVerificados",
            "Preco",
        )
    ):
        return {}
    plan: dict[str, Any] = {
        "description": _text(body.get("RevisaoDesc")),
        "revision": _int_or_none(body.get("Revisao")),
        "old_plan": _boolish(body.get("PlanoAntigo")),
        "series_review": _boolish(body.get("RevisaoSerie")),
        "duration": _text(body.get("TempoRevisao")),
        "price": _safe_float(body.get("Preco"), minimum=0.0),
        "discount": _safe_float(body.get("Desconto"), minimum=0.0),
        "discount_price": _safe_float(body.get("PrecoDesconto"), minimum=0.0),
        "complementary_items": [],
        "replaced_items": [],
        "checked_items": [],
    }
    for src, dst, converter in (
        ("ItensComplementares", "complementary_items", _normalize_complementary_item),
        ("ItensSubstituidos", "replaced_items", _normalize_replaced_item),
        ("ItensVerificados", "checked_items", _normalize_checked_item),
    ):
        raw_items = body.get(src)
        if isinstance(raw_items, list):
            plan[dst] = [converter(item) for item in raw_items if isinstance(item, Mapping)]
    return plan


def _normalize_offer(item: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    mapping = (
        ("offerProviderId", "provider_id", _text),
        ("offer", "name", _text),
        ("value", "value", _safe_float),
        ("promotionalValue", "promotional_value", _safe_float),
        ("promotionalEnd", "promotional_end", _text),
        ("author", "author", _text),
        ("allCar", "all_car", _boolish),
        ("isBigCar", "is_big_car", _boolish),
        ("specialOffer", "special_offer", _boolish),
        ("freeOffer", "free_offer", _boolish),
    )
    for src, dst, converter in mapping:
        if src in item:
            value = converter(item.get(src))
            if value is not None and value != "":
                result[dst] = value
    return result


def _normalize_localization(raw: Any) -> dict[str, Any]:
    loc = _as_mapping(raw)
    result: dict[str, Any] = {}
    for src, dst in (
        ("city", "city"),
        ("state", "state"),
        ("country", "country"),
        ("district", "district"),
        ("street", "street"),
        ("zipCode", "zip_code"),
        ("region", "region"),
    ):
        value = _pick(loc, src)
        if value is not None and value != "":
            result[dst] = value
    return result


def _normalize_service_flags(raw: Any) -> dict[str, bool]:
    services = _as_mapping(raw)
    result: dict[str, bool] = {}
    for key, value in services.items():
        if not isinstance(key, str) or not key.strip():
            continue
        flag = _boolish(value)
        if flag is not None:
            result[_snake_case(key)] = flag
    return result


def _normalize_opening_hours(raw: Any) -> dict[str, Any]:
    hours = _as_mapping(raw)
    result: dict[str, Any] = {}
    boolean_keys = {
        "opensSaturdays": "opens_saturdays",
        "openSundays": "opens_sundays",
        "opensSundays": "opens_sundays",
        "opensHolidays": "opens_holidays",
    }
    for source_key, value in hours.items():
        if not isinstance(source_key, str) or not source_key.strip():
            continue
        if source_key in boolean_keys:
            flag = _boolish(value)
            if flag is not None:
                result[boolean_keys[source_key]] = flag
            continue
        text = _text(value)
        if text is not None:
            result[_snake_case(source_key)] = text
    return result


def _normalize_dealer_api(body: Any) -> dict[str, Any]:
    item: Mapping[str, Any] | None = None
    if isinstance(body, Mapping):
        item = body
    elif isinstance(body, list):
        for candidate in body:
            if isinstance(candidate, Mapping):
                item = candidate
                break
    if item is None:
        return {}
    result: dict[str, Any] = {}
    for src, dst in (
        ("partnerID", "partner_id"),
        ("name", "name"),
        ("fullName", "full_name"),
        ("isIntegrated", "is_integrated"),
        ("establishmentType", "establishment_type"),
    ):
        value = item.get(src)
        if src == "isIntegrated":
            flag = _boolish(value)
            if flag is not None:
                result[dst] = flag
        else:
            text = _text(value)
            if text is not None:
                result[dst] = text
    contact_raw = _as_mapping(item.get("contact"))
    contact: dict[str, Any] = {}
    for src, dst in (
        ("phone", "phone"),
        ("email", "email"),
        ("serviceEmail", "service_email"),
        ("url", "url"),
        ("urlService", "url_service"),
    ):
        value = _text(contact_raw.get(src))
        if value is not None:
            contact[dst] = value
    if contact:
        result["contact"] = contact
        for key in ("phone", "email", "url"):
            if key in contact:
                result.setdefault(key, contact[key])
    services = _normalize_service_flags(item.get("services"))
    if services:
        result["services"] = services
    localization = _normalize_localization(item.get("localization"))
    if localization:
        result["localization"] = localization
    hours = _normalize_opening_hours(item.get("openingHours"))
    if hours:
        result["opening_hours"] = hours
    return result


def _normalize_dealer_config(raw_dealer: Any) -> dict[str, Any]:
    dealer = _as_mapping(raw_dealer)
    if not dealer:
        return {}
    result: dict[str, Any] = {}
    for src, dst in (
        ("partnerID", "partner_id"),
        ("partnerId", "partner_id"),
        ("code", "partner_id"),
        ("dealerCode", "partner_id"),
        ("name", "name"),
        ("dealerPhone", "phone"),
        ("phone", "phone"),
    ):
        value = _text(dealer.get(src))
        if value is not None and not result.get(dst):
            result[dst] = value
    for src, dst in (
        ("isIntegrated", "is_integrated"),
        ("hasDealer", "has_dealer"),
    ):
        if src in dealer:
            flag = _boolish(dealer.get(src))
            if flag is not None:
                result[dst] = flag
    services = _normalize_service_flags(dealer.get("services"))
    if services:
        result["services"] = services
    localization = _normalize_localization(dealer.get("localization"))
    if localization:
        result["localization"] = localization
    if not any(result.get(key) for key in ("partner_id", "name", "phone")):
        return {}
    return result


def _merge_dealer(base: Mapping[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, value in extra.items():
        existing = merged.get(key)
        if isinstance(value, Mapping) and isinstance(existing, Mapping):
            merged[key] = _merge_dealer(existing, value)
        else:
            merged[key] = value
    return merged


def _normalize_recall_item(item: Mapping[str, Any]) -> dict[str, Any]:
    mapping = (
        ("serviceCampaignId", "campaign_id"),
        ("campaignDescription", "description"),
        ("campaignDetails", "details"),
        ("title", "title"),
        ("name", "name"),
        ("status", "status"),
        ("date", "date"),
        ("showCustomer", "show_customer"),
    )
    result: dict[str, Any] = {}
    known: set[str] = set()
    for src, dst in mapping:
        known.add(src)
        if src in item:
            value = item.get(src)
            if value is not None and value != "":
                if dst == "show_customer":
                    flag = _boolish(value)
                    if flag is not None:
                        result[dst] = flag
                elif isinstance(value, (str, int, float, bool)):
                    result[dst] = value
    for key, value in item.items():
        if key in known or not isinstance(key, str) or not key.strip():
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            result[_snake_case(key)] = value
    return result


def _normalize_schedule(raw_schedule: Any) -> dict[str, Any]:
    if not isinstance(raw_schedule, Mapping) or not raw_schedule:
        return {"scheduled": False}
    appointment = _as_mapping(raw_schedule.get("Agendamento")) or raw_schedule
    result: dict[str, Any] = {"scheduled": True}
    for src, dst in (
        ("DataAgendamentoInicio", "date_start"),
        ("DataAgendamentoFim", "date_end"),
        ("IdDealer", "dealer_code"),
        ("IdStatus", "status_id"),
        ("TipoAgendamento", "appointment_type"),
    ):
        appointment_value = _pick(appointment, src)
        if appointment_value is not None and appointment_value != "":
            result[dst] = appointment_value
    dealer = _as_mapping(raw_schedule.get("Dealer"))
    dealer_name = _pick(dealer, "Nome", "name", "NomeFantasia")
    if isinstance(dealer_name, str) and dealer_name.strip():
        result["dealer_name"] = dealer_name.strip()
    if "dealer_code" not in result:
        dealer_code = _pick(raw_schedule, "DN", "dealerCode", "partnerID")
        if dealer_code is not None and dealer_code != "":
            result["dealer_code"] = dealer_code
    services = appointment.get("Servicos")
    service_types: list[Any] = []
    if isinstance(services, list):
        for item in services:
            if not isinstance(item, Mapping):
                continue
            raw_type = _pick(item, "TipoServico", "tipoServico")
            if raw_type is None:
                continue
            parsed = _int_or_none(raw_type)
            value: Any = parsed if parsed is not None else raw_type
            if value not in service_types:
                service_types.append(value)
    result["service_types"] = service_types
    return result


def _map_seals(sob: Mapping[str, Any]) -> dict[str, Any]:
    seals: dict[str, Any] = {}
    for src, dst in (
        ("hasWarrantySeal", "has_warranty_seal"),
        ("hasCertificateService", "has_certificate_service"),
        ("vehicleBefore2020", "vehicle_before_2020"),
        ("hasAutomaticRevisions", "has_automatic_revisions"),
    ):
        if src in sob:
            flag = _boolish(sob.get(src))
            if flag is not None:
                seals[dst] = flag
    warranty = _as_mapping(sob.get("warrantyDetail"))
    if warranty:
        for src, dst in (
            ("warrantyStatus", "warranty_status"),
            ("type", "warranty_type"),
            ("limitMonth", "warranty_months"),
            ("extendedWarrantyMonth", "extended_warranty_months"),
            ("limitWarrantyDate", "warranty_until"),
        ):
            value = warranty.get(src)
            if value is not None and value != "":
                seals[dst] = value
        if "hasWarranty" in warranty:
            flag = _boolish(warranty.get("hasWarranty"))
            if flag is not None:
                seals["has_warranty"] = flag
    warranty_status = seals.get("warranty_status")
    if isinstance(warranty_status, str) and warranty_status.strip():
        seals["seal_ok"] = (
            warranty_status.strip().upper() == "HAS_WARRANTY"
            and seals.get("has_warranty_seal") is not False
        )
    has_certificate = seals.get("has_certificate_service")
    if isinstance(has_certificate, bool):
        seals["certificate_ok"] = has_certificate
    revalidate = _as_mapping(sob.get("revalidateDetail"))
    if revalidate:
        normalized_revalidate: dict[str, Any] = {}
        status = _text(revalidate.get("status"))
        if status is not None:
            normalized_revalidate["status"] = status
            seals["revalidate_status"] = status
        for src, dst in (
            ("hasIntention", "has_intention"),
            ("limitOdometer", "limit_odometer"),
            ("limitDate", "limit_date"),
        ):
            if src not in revalidate:
                continue
            value = revalidate.get(src)
            if dst == "has_intention":
                flag = _boolish(value)
                if flag is not None:
                    normalized_revalidate[dst] = flag
            elif value is not None and value != "":
                normalized_revalidate[dst] = value
        if normalized_revalidate:
            seals["revalidate"] = normalized_revalidate
    planned = _as_mapping(sob.get("revisionPlannedDetail"))
    if planned:
        revision_plan: dict[str, Any] = {}
        for src, dst in (
            ("revisions", "revisions"),
            ("startDate", "start_date"),
            ("endDate", "end_date"),
        ):
            text = _text(planned.get(src))
            if text is not None:
                revision_plan[dst] = text
        revision_count = _int_or_none(planned.get("revisionCount"))
        if revision_count is not None:
            revision_plan["revision_count"] = revision_count
        if revision_plan:
            seals["revision_plan"] = revision_plan
    return seals


def _map_trip_summary(raw: Any) -> dict[str, Any]:
    summary = _as_mapping(raw)
    return {
        "distance_km": _safe_float(_pick(summary, "totalDistanceDriven"), minimum=0.0),
        "trip_count": _int_or_none(_pick(summary, "totalTrips")),
        "avg_fuel_economy_kmpl": _safe_float(_pick(summary, "avgFuelEconomy"), minimum=0.0),
        "avg_speed_kmh": _safe_float(_pick(summary, "avgSpeed"), minimum=0.0),
    }


def _epoch_ms_to_iso(value: Any) -> str | None:
    parsed = parse_api_timestamp(value)
    if parsed is None:
        return None
    return format_timestamp(parsed)


def _normalize_trip_detail(item: Mapping[str, Any]) -> tuple[datetime | None, dict[str, Any]]:
    trip_summary = _as_mapping(item.get("tripSummary"))
    start_dt = parse_api_timestamp(item.get("startTime"))
    end_dt = parse_api_timestamp(item.get("endTime"))
    trip = {
        "start": format_timestamp(start_dt) if start_dt is not None else None,
        "end": format_timestamp(end_dt) if end_dt is not None else None,
        "distance_km": _safe_float(_pick(trip_summary, "distanceDriven"), minimum=0.0),
        "fuel_economy_kmpl": _safe_float(_pick(trip_summary, "fuelEconomy"), minimum=0.0),
        "avg_speed_kmh": _safe_float(_pick(trip_summary, "avgSpeed"), minimum=0.0),
        "stops": _int_or_none(item.get("tripStopCount")),
    }
    return start_dt, trip


def _normalize_trip_comparison(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping) or not raw:
        return None
    saving = _boolish(raw.get("saving")) if "saving" in raw else None
    return {
        "avg_fuel_economy_variation_percent": _safe_float(
            raw.get("avgFuelEconomyVariationPercent")
        ),
        "avg_speed_variation_percent": _safe_float(raw.get("avgSpeedVariationPercent")),
        "total_distance_variation_percent": _safe_float(raw.get("totalDistanceVariationPercent")),
        "saving": saving,
        "previous_period_start": _epoch_ms_to_iso(raw.get("previousPeriodStart")),
        "previous_period_end": _epoch_ms_to_iso(raw.get("previousPeriodEnd")),
    }


class VwVehicleClient(VehicleClient):
    """Live Meu VW / Carro Conectado vehicle client.

    * ``login()`` is idempotent: it reuses the stored session, refreshes an
      expired one, seeds from ``config.session_token`` when no session file
      exists, or performs password login via :class:`AuthClient`.
    * ``list_vehicles()`` reads ``v2/core/vehicles/garage`` (falling back to the
      active vehicle in ``v2/core/configuration/country``).
    * ``get_telemetry(vin)`` resolves the Carro Conectado ``vehicleId`` from the
      country config (or recursively from config/garage/carnet responses), then
      combines Carro Conectado status, embedded Meu VW Connect telemetry,
      optional online status and optional latest location.
    * ``send_command`` implements lock/unlock, honk/flash, engine start/stop
      with SPIN validation/header support; SPIN, pairing and Carro Conectado
      terms methods are available on the client for the UI/flow and tests.
    """

    def __init__(
        self,
        config: Any,
        auth: AuthClient | None = None,
        session_store: Any | None = None,
        *,
        http_session: requests.Session | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        timeout: float = 30.0,
        base_url: str | None = None,
        sob_base_url: str | None = None,
        dealer_base_url: str | None = None,
    ) -> None:
        self.config = config
        self.auth = auth or VwAuthClient(
            region=getattr(config, "region", "BR") or "BR",
            client_secret=getattr(config, "client_secret", "") or None,
        )
        if session_store is not None:
            self.session_store = session_store
        else:
            data_dir = getattr(config, "data_dir", None)
            self.session_store = (
                SessionStore(Path(data_dir) / "session.json")
                if data_dir is not None
                else MemorySessionStore()
            )
        self._http = http_session or requests.Session()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep or time.sleep
        self.timeout = timeout
        self.base_url = _normalize_base_url(base_url or DEFAULT_API_BASE_URL)
        self.sob_base_url = _normalize_base_url(sob_base_url or SOB_API_BASE_URL)
        self.dealer_base_url = _normalize_base_url(dealer_base_url or DEALER_API_BASE_URL)

        self._session: Session | None = None
        self._config_payload: Mapping[str, Any] | None = None
        self._garage_payload: Any = None
        self._vehicle_infos: list[VehicleInfo] = []
        self._vehicle_payloads: dict[str, Mapping[str, Any]] = {}
        self._vehicle_ids: dict[str, str] = {}
        self._capabilities: dict[str, VehicleCapabilities] = {}
        self._carnet_payloads: list[Any] = []
        self._carnet_fetched = False
        self._user_id: str | None = None
        self._validated_spin: str | None = None
        self._pairing_ids: dict[str, str] = {}
        self._pairing_private_keys: dict[str, str] = {}
        self._service_cache: dict[tuple[Any, ...], tuple[datetime, Any]] = {}
        self._trip_cache: dict[tuple[Any, ...], tuple[datetime, dict[str, Any]]] = {}

    # -- session management ---------------------------------------------------
    @property
    def session(self) -> Session | None:
        """Current session (read-only view for tests/diagnostics)."""
        return self._session

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _save_session(self, session: Session) -> None:
        self.session_store.save(session)
        self._session = session

    def _password_login(self) -> Session:
        if not self.config.username or not self.config.password:
            raise AuthError(
                "no stored session/refresh token and username/password are not configured"
            )
        return self.auth.login(self.config.username, self.config.password)

    def _refresh(self, session: Session) -> Session:
        if session.refresh_token:
            try:
                return self.auth.refresh(session)
            except AuthError as exc:
                # A revoked/expired refresh token should not wedge the addon
                # forever when the user configured username/password.
                if self.config.username and self.config.password:
                    LOGGER.warning("VW refresh failed (%s); falling back to password login", exc)
                    try:
                        return self._password_login()
                    except AuthError as login_exc:
                        LOGGER.warning("VW password login fallback failed: %s", login_exc)
                        raise
                raise
        return self._password_login()

    def login(self) -> None:
        """Authenticate and persist a usable session. Idempotent."""
        now = self._now()
        current = self._session
        if (
            current is not None
            and current.access_token
            and not current.is_expired(now=now, leeway_seconds=0)
        ):
            return

        stored = self.session_store.load() if current is None else None
        seed = self.config.session_token.strip()

        if current is not None:
            if current.access_token and not current.is_expired(now=now, leeway_seconds=0):
                return
            try:
                refreshed = self._refresh(current)
            except AuthError:
                if stored is None and seed and current.refresh_token != seed:
                    refreshed = self.auth.refresh(Session(access_token="", refresh_token=seed))
                else:
                    raise
            self._save_session(refreshed)
            return

        if stored is not None:
            if stored.access_token and not stored.is_expired(now=now, leeway_seconds=0):
                self._session = stored
                return
            try:
                refreshed = self._refresh(stored)
            except AuthError:
                if seed and stored.refresh_token != seed:
                    refreshed = self.auth.refresh(Session(access_token="", refresh_token=seed))
                else:
                    raise
            self._save_session(refreshed)
            return

        if seed:
            refreshed = self.auth.refresh(Session(access_token="", refresh_token=seed))
            self._save_session(refreshed)
            return

        session = self._password_login()
        self._save_session(session)

    def _ensure_session(self) -> Session:
        if self._session is None:
            raise AuthError("not logged in; call login() first")
        session = self._session
        if not session.access_token or session.is_expired(now=self._now(), leeway_seconds=0):
            refreshed = self._refresh(session)
            self._save_session(refreshed)
            session = refreshed
            if not session.access_token:
                raise AuthError("token refresh returned an empty access token")
        return session

    def _refresh_after_401(self) -> None:
        if self._session is None:
            raise AuthError("not logged in; cannot refresh after HTTP 401")
        refreshed = self._refresh(self._session)
        self._save_session(refreshed)

    # -- HTTP layer -----------------------------------------------------------
    def _headers(self, path: str, session: Session, vin: str | None) -> dict[str, str]:
        country = (self.config.region or "BR").strip().upper()
        headers = {
            "Authorization": f"Bearer {session.access_token}",
            "countryCode": country,
            "x-country-code": country,
            "Content-Type": "application/json",
        }
        if session.id_token:
            headers["idToken"] = session.id_token
        if vin:
            headers["vin"] = vin
        if "carnet" in path:
            headers["x-user-locale"] = "pt-BR" if country == "BR" else country
            if self._user_id:
                headers["x-user-id"] = self._user_id
            if self._validated_spin:
                headers["SPIN"] = self._validated_spin
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        vin: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        base_url: str | None = None,
        retry_get: bool = True,
        _retry_auth: bool = True,
    ) -> Any:
        method = method.upper()
        if path.startswith(("http://", "https://")):
            clean_path = path
            url = path
        else:
            clean_path = path.lstrip("/")
            url = _normalize_base_url(base_url or self.base_url) + clean_path
        retries = 0
        while True:
            session = self._ensure_session()
            headers = self._headers(clean_path, session, vin)
            if extra_headers:
                headers.update(extra_headers)
            try:
                response = self._http.request(
                    method,
                    url,
                    headers=headers,
                    params=dict(params) if params else None,
                    json=dict(json_body) if json_body is not None else None,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise ApiError(
                    f"VW API {method} {clean_path} network error: {exc.__class__.__name__}"
                ) from exc

            status = response.status_code
            if status == 401 and _retry_auth:
                self._refresh_after_401()
                _retry_auth = False
                continue
            if retry_get and status in (500, 504) and method == "GET" and retries < MAX_GET_RETRIES:
                retries += 1
                delay = RETRY_BACKOFF_SECONDS * retries
                LOGGER.warning(
                    "VW API %s %s returned HTTP %s; retrying in %.1fs (%s/%s)",
                    method,
                    clean_path,
                    status,
                    delay,
                    retries,
                    MAX_GET_RETRIES,
                )
                self._sleep(delay)
                continue
            if status == 429:
                retry_after = response.headers.get("Retry-After")
                hint = (
                    f"retry after {retry_after}s"
                    if retry_after
                    else "retry later (do not poll faster than the official app)"
                )
                message = _error_message(response)
                raise ApiError(
                    f"VW API {method} {clean_path} rate limited (HTTP 429): {message}; {hint}",
                    status_code=429,
                    retry_after=retry_after,
                )
            if status >= 400:
                message = _error_message(response)
                raise ApiError(
                    f"VW API {method} {clean_path} failed (HTTP {status}): {message}",
                    status_code=status,
                )
            if not 200 <= status < 300:
                raise ApiError(
                    f"VW API {method} {clean_path} returned unexpected HTTP {status}",
                    status_code=status,
                )
            if not getattr(response, "content", b""):
                return None
            try:
                return response.json()
            except ValueError as exc:
                raise ApiError(
                    f"VW API {method} {clean_path} returned invalid JSON (HTTP {status})",
                    status_code=status,
                ) from exc

    def close(self) -> None:
        """Close HTTP resources held by this client and its auth client."""
        try:
            self._http.close()
        finally:
            close_auth = getattr(self.auth, "close", None)
            if callable(close_auth):
                close_auth()

    # -- vehicle discovery ----------------------------------------------------
    def _load_config(self, *, force: bool = False) -> Mapping[str, Any]:
        if self._config_payload is not None and not force:
            return self._config_payload
        payload = self._request("GET", CONFIG_PATH)
        self._config_payload = _as_mapping(payload)
        return self._config_payload

    @staticmethod
    def _active_config_vin(config_payload: Mapping[str, Any]) -> str:
        carnet_vehicle = _as_mapping(_as_mapping(config_payload.get("carnet")).get("vehicle"))
        for candidate in (
            _as_mapping(config_payload.get("vehicle")).get("vin"),
            carnet_vehicle.get("vin"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip().upper()
        return ""

    def _config_for_vin(self, config_payload: Mapping[str, Any], vin: str) -> Mapping[str, Any]:
        """Return vehicle-scoped config, avoiding active-car data leaking to others.

        ``configuration/country`` describes the active vehicle (privileges,
        telemetry, isElectric, etc.). Other vehicles in a multi-car garage get
        only account-level ``modules`` from it; their model/status/telemetry
        are resolved independently.
        """
        active = self._active_config_vin(config_payload)
        if not active or active == vin.strip().upper():
            return config_payload
        modules = config_payload.get("modules")
        return {"modules": modules} if isinstance(modules, Mapping) else {}

    def list_vehicles(self) -> list[VehicleInfo]:
        config_payload = self._load_config(force=True)
        garage_payload = self._request("GET", GARAGE_PATH)
        self._garage_payload = garage_payload
        self._vehicle_payloads = {}
        self._capabilities = {}

        items = _extract_garage_items(garage_payload)
        if not items:
            active = _as_mapping(config_payload.get("vehicle"))
            if active.get("vin"):
                items = [active]

        vehicles: list[VehicleInfo] = []
        seen: set[str] = set()
        for item in items:
            vin_raw = _pick(item, "vin", "vinNumber")
            if not isinstance(vin_raw, str) or not vin_raw.strip():
                continue
            vin = vin_raw.strip()
            key = vin.upper()
            if key in seen:
                continue
            seen.add(key)
            nickname_raw = item.get("nickname")
            nickname = (
                nickname_raw.strip()
                if isinstance(nickname_raw, str) and nickname_raw.strip()
                else ""
            )
            model_raw = _pick(item, "vehicleModel", "model")
            model = model_raw.strip() if isinstance(model_raw, str) and model_raw.strip() else ""
            version_raw = _pick(
                item, "vehicleVersionName", "versionName", "vehicleVersion", "version"
            )
            version_name = (
                version_raw.strip() if isinstance(version_raw, str) and version_raw.strip() else ""
            )
            year_raw = _pick(item, "vehicleVersionYear", "modelYear", "year")
            model_year: int | None = None
            if year_raw is not None and not isinstance(year_raw, bool):
                try:
                    model_year = int(float(str(year_raw).strip()))
                except ValueError:
                    model_year = None
            plate_raw = _pick(item, "licensePlate", "plate")
            license_plate = (
                plate_raw.strip() if isinstance(plate_raw, str) and plate_raw.strip() else ""
            )
            model_text = " ".join(part for part in (model, version_name, nickname) if part)
            capabilities = derive_capabilities(
                info_payload=item,
                config_payload=self._config_for_vin(config_payload, vin),
                model_text=model_text,
            )
            vehicle_id = None
            # Cache IDs that are already present in payloads collected so far
            # (no extra network calls during list_vehicles()).
            for candidate in (
                _explicit_carnet_vehicle_id(config_payload, vin),
                _search_vehicle_id(
                    config_payload,
                    vin,
                    keys=("vehicleId", "vehicleID", "carnetVehicleId"),
                ),
                _search_vehicle_id(
                    garage_payload,
                    vin,
                    keys=("vehicleId", "vehicleID", "carnetVehicleId"),
                ),
            ):
                if candidate:
                    self._vehicle_ids[key] = candidate
                    vehicle_id = candidate
                    break
            self._vehicle_payloads[key] = item
            self._capabilities[key] = capabilities
            vehicles.append(
                VehicleInfo(
                    vin=vin,
                    nickname=nickname,
                    model=model,
                    version_name=version_name,
                    model_year=model_year,
                    license_plate=license_plate,
                    vehicle_id=vehicle_id,
                    capabilities=capabilities,
                )
            )
        self._vehicle_infos = vehicles
        return list(vehicles)

    def get_capabilities(self, vin: str) -> VehicleCapabilities:
        key = vin.strip().upper()
        if key in self._capabilities:
            return self._capabilities[key]
        info_payload = self._vehicle_payloads.get(key)
        config_payload = self._config_payload
        if info_payload is None and config_payload is not None:
            active = _as_mapping(config_payload.get("vehicle"))
            if _match_vin(active, vin):
                info_payload = active
        model_text = ""
        if info_payload:
            model_text = " ".join(
                str(info_payload.get(k) or "")
                for k in ("vehicleModel", "model", "vehicleVersionName", "nickname")
            )
        scoped_config = (
            self._config_for_vin(config_payload, vin) if config_payload is not None else None
        )
        return derive_capabilities(
            info_payload=info_payload,
            config_payload=scoped_config,
            model_text=model_text,
        )

    def _config_user_email(self) -> str:
        config = _as_mapping(self._config_payload)
        user = _as_mapping(config.get("user"))
        email = user.get("email")
        if isinstance(email, str) and email.strip():
            return email.strip()
        return getattr(self.config, "username", "").strip()

    @staticmethod
    def _extract_user_id(payload: Any) -> str | None:
        def walk(node: Any, depth: int = 0) -> str | None:
            if depth > 10:
                return None
            if isinstance(node, Mapping):
                for key, value in node.items():
                    if (
                        str(key).lower().replace("_", "") == "userid"
                        and isinstance(value, (str, int))
                        and str(value).strip()
                    ):
                        return str(value).strip()
                for value in node.values():
                    if isinstance(value, (Mapping, list)):
                        found = walk(value, depth + 1)
                        if found:
                            return found
            elif isinstance(node, list):
                for item in node:
                    if isinstance(item, (Mapping, list)):
                        found = walk(item, depth + 1)
                        if found:
                            return found
            return None

        return walk(payload)

    @staticmethod
    def _extract_carnet_user_id(payload: Any) -> str | None:
        """Prefer the Carnet UUID userId (live SPIN endpoints reject the core numeric id)."""
        if not isinstance(payload, Mapping):
            return None
        root = _as_mapping(payload)
        # configuration/country -> carnet.userId
        carnet = _as_mapping(root.get("carnet"))
        candidate = carnet.get("userId")
        if isinstance(candidate, (str, int)) and str(candidate).strip():
            return str(candidate).strip()
        # v2/carnet/garage -> data.user.userId
        data = _as_mapping(root.get("data"))
        user = _as_mapping(data.get("user"))
        candidate = user.get("userId")
        if isinstance(candidate, (str, int)) and str(candidate).strip():
            return str(candidate).strip()
        return None

    def _resolve_user_id(self) -> str:
        if self._user_id:
            return self._user_id
        if self._config_payload is None:
            self._load_config()
        found = self._extract_carnet_user_id(self._config_payload)
        if not found:
            found = self._extract_user_id(self._config_payload)
        if not found:
            self._fetch_carnet_discovery()
            for payload in self._carnet_payloads:
                found = self._extract_carnet_user_id(payload) or self._extract_user_id(payload)
                if found:
                    break
        if not found:
            raise ApiError(
                "could not resolve the Carnet userId from configuration/country or "
                "v2/carnet/garage; SPIN/pairing/terms calls need it"
            )
        self._user_id = found
        return found

    def user_profile(self) -> Mapping[str, Any]:
        """Return the account profile fields from configuration/country."""
        config = _as_mapping(self._config_payload)
        return _as_mapping(config.get("user"))

    def _fetch_carnet_discovery(self) -> None:
        if self._carnet_fetched:
            return
        payloads: list[Any] = []
        email = self._config_user_email()
        if email:
            path = CARNET_USER_PATH.format(email=quote(email, safe=""))
            try:
                payloads.append(self._request("GET", path))
            except ApiError as exc:
                LOGGER.warning("Carnet user lookup failed while resolving vehicleId: %s", exc)
        try:
            payloads.append(self._request("GET", CARNET_GARAGE_PATH))
        except ApiError as exc:
            LOGGER.warning("Carnet garage lookup failed while resolving vehicleId: %s", exc)
        self._carnet_payloads = payloads
        self._carnet_fetched = True
        if self._user_id is None:
            for payload in payloads:
                found = self._extract_carnet_user_id(payload) or self._extract_user_id(payload)
                if found:
                    self._user_id = found
                    break

    def _resolve_vehicle_id(self, vin: str) -> str:
        key = vin.strip().upper()
        if key in self._vehicle_ids:
            return self._vehicle_ids[key]
        if self._config_payload is None:
            self._load_config()
        config_payload = self._config_payload or {}

        found = _explicit_carnet_vehicle_id(config_payload, vin)
        if not found:
            found = _search_vehicle_id(
                config_payload,
                vin,
                keys=("vehicleId", "vehicleID", "carnetVehicleId"),
            )
        if not found and self._garage_payload is not None:
            found = _search_vehicle_id(
                self._garage_payload,
                vin,
                keys=("vehicleId", "vehicleID", "carnetVehicleId"),
            )
        # Fall back to the ``id`` field only in Carro Conectado payloads (the
        # core garage ``id`` is a different identifier).
        if not found:
            carnet_subtree = _as_mapping(config_payload).get("carnet")
            if carnet_subtree is not None:
                found = _search_vehicle_id(
                    carnet_subtree, vin, keys=("vehicleId", "vehicleID", "id")
                )
        if not found and self._carnet_payloads:
            found = self._search_carnet_payloads(vin)
        if not found:
            self._fetch_carnet_discovery()
            found = self._search_carnet_payloads(vin)
        if not found:
            # Multi-vehicle accounts: resolve a VIN that is not the active
            # configuration/country vehicle via the confirmed Carnet by-VIN
            # enrollment lookup (GET v2/carnet/vehicles/vin/{VIN}).
            vin_path = CARNET_VEHICLE_VIN_PATH.format(vin=quote(vin, safe=""))
            try:
                by_vin = self._request("GET", vin_path, vin=vin)
            except ApiError as exc:
                LOGGER.warning("Carnet VIN lookup failed for %s: %s", vin, exc)
                by_vin = None
            if by_vin is not None:
                found = _search_vehicle_id(
                    by_vin,
                    vin,
                    keys=("vehicleId", "vehicleID", "carnetVehicleId", "id"),
                )
                if not found:
                    self._carnet_payloads.append(by_vin)
                    found = self._search_carnet_payloads(vin)
        if found:
            self._vehicle_ids[key] = found
            return found
        raise ApiError(
            f"could not resolve Carro Conectado vehicleId for VIN {vin}: checked "
            "configuration/country, core garage, carnet user, carnet garage and "
            "v2/carnet/vehicles/vin responses; ensure the vehicle is associated "
            "with Carro Conectado in the official Meu VW app"
        )

    def _search_carnet_payloads(self, vin: str) -> str | None:
        for payload in self._carnet_payloads:
            found = _search_vehicle_id(
                payload,
                vin,
                keys=("vehicleId", "vehicleID", "carnetVehicleId", "id"),
            )
            if found:
                return found
        return None

    # -- telemetry ------------------------------------------------------------
    @staticmethod
    def _parse_openings(value: Any) -> dict[str, bool] | None:
        if not isinstance(value, Mapping):
            return None
        result: dict[str, bool] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if isinstance(item, bool):
                result[key] = item
            elif isinstance(item, str):
                text = item.strip().lower()
                if text in {"open", "aberto", "ajar", "true", "1"}:
                    result[key] = True
                elif text in {"closed", "fechado", "false", "0", "locked"}:
                    result[key] = False
        return result or None

    @staticmethod
    def _parse_locks(value: Any) -> dict[str, bool] | None:
        """Parse a keyed lock map (LOCKED -> True, UNLOCKED -> False)."""
        if not isinstance(value, Mapping):
            return None
        result: dict[str, bool] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if isinstance(item, bool):
                result[key] = item
            elif isinstance(item, str):
                text = item.strip().lower()
                if text in {"locked", "lock", "closed", "true", "1"}:
                    result[key] = True
                elif text in {"unlocked", "unlock", "open", "false", "0"}:
                    result[key] = False
        return result or None

    def _map_vehicle_fields(self, data: Mapping[str, Any], canonical: dict[str, Any]) -> None:
        """Extract canonical fields from a status or telemetry payload.

        Uses tolerant aliases for fields observed across powertrains/models.
        Only sets a key when a usable value is present.
        """
        if not data:
            return

        def first(*keys: str) -> Any:
            return _pick(data, *keys)

        def set_float(name: str, keys: tuple[str, ...], **limits: float) -> None:
            if name in canonical and canonical[name] is not None:
                return
            value = _safe_float(first(*keys), **limits)
            if value is not None:
                canonical[name] = value

        def set_bool(name: str, keys: tuple[str, ...]) -> None:
            if name in canonical and canonical[name] is not None:
                return
            raw = first(*keys)
            if raw is None:
                return
            if isinstance(raw, bool):
                canonical[name] = raw
            elif isinstance(raw, (int, float)) and raw in (0, 1):
                canonical[name] = bool(raw)
            elif isinstance(raw, str):
                text = raw.strip().lower()
                if text in {
                    "true",
                    "1",
                    "yes",
                    "on",
                    "active",
                    "charging",
                    "plugged",
                    "connected",
                    "running",
                    "started",
                    "engine_on",
                }:
                    canonical[name] = True
                elif text in {
                    "false",
                    "0",
                    "no",
                    "off",
                    "inactive",
                    "idle",
                    "stopped",
                    "not_charging",
                    "not charging",
                    "unplugged",
                    "disconnected",
                    "not_running",
                    "engine_off",
                }:
                    canonical[name] = False

        set_float(
            "odometer_km",
            (
                "odometer",
                "odometerKm",
                "mileage",
                "millage",
                "currentMileage",
                "totalDistance",
            ),
            minimum=0.0,
        )
        if "fuel_level_percent" not in canonical or canonical.get("fuel_level_percent") is None:
            fuel = _safe_float(
                first(
                    "fuellevel",
                    "fuelLevel",
                    "fuel_level",
                    "fuelPercent",
                    "fuelGauge",
                    "fuelLevelPercent",
                ),
                minimum=0.0,
                maximum=100.0,
            )
            if fuel is not None:
                canonical["fuel_level_percent"] = fuel
        set_float(
            "ethanol_level_percent",
            (
                "ethanolLevel",
                "ethanol_level",
                "ethanolPercent",
                "ethanolLevelPercent",
            ),
            minimum=0.0,
            maximum=100.0,
        )
        set_float(
            "fuel_consumption_kmpl",
            (
                "long_fuel_consumption",
                "longFuelConsumption",
                "fuelConsumption",
                "averageConsumption",
                "avgFuelConsumption",
            ),
            minimum=0.0,
        )
        set_float(
            "battery_voltage",
            (
                "bateryvoltage",
                "batteryvoltage",
                "batteryVoltage",
                "bateryVoltage",
                "batteryVoltage12v",
                "auxiliaryBatteryVoltage",
            ),
            minimum=0.0,
        )
        set_float(
            "battery_level_percent",
            (
                "batteryLevel",
                "batteryLevelPercent",
                "battery_level",
                "batteryPercentage",
                "batteryPercent",
                "soc",
                "socPercent",
                "stateOfCharge",
                "highVoltageBatteryLevel",
                "highVoltageBatterySoc",
                "tractionBatteryLevel",
            ),
            minimum=0.0,
            maximum=100.0,
        )
        set_float(
            "range_km",
            (
                "range",
                "rangeKm",
                "remainingRange",
                "totalRange",
                "maxRange",
                "autonomy",
                "distanceToEmpty",
            ),
            minimum=0.0,
        )
        set_float(
            "electric_range_km",
            (
                "electricRange",
                "electricRangeKm",
                "eRange",
                "batteryRange",
                "rangeElectric",
            ),
            minimum=0.0,
        )
        set_float(
            "charge_power_kw",
            (
                "chargePower",
                "chargePowerKw",
                "chargingPower",
                "chargingPowerKw",
                "chargeRate",
            ),
            minimum=0.0,
        )
        set_float(
            "charge_time_remaining_minutes",
            (
                "chargeTimeRemaining",
                "chargingTimeRemaining",
                "remainingChargingTime",
                "timeToFullCharge",
                "chargeRemainingTime",
            ),
            minimum=0.0,
        )
        set_bool(
            "charging",
            (
                "charging",
                "isCharging",
                "chargingState",
                "chargingStatus",
                "chargeState",
            ),
        )
        set_bool(
            "plugged_in",
            (
                "pluggedIn",
                "isPluggedIn",
                "plugConnected",
                "plugStatus",
                "plug_status",
                "chargingPlugConnected",
                "plugged",
            ),
        )
        set_bool(
            "engine_running",
            (
                "engineRunning",
                "isEngineRunning",
                "engineStatus",
                "engineState",
                "running",
            ),
        )

        lock_raw = first("lockStatus", "lockState", "centralLockStatus")
        if lock_raw is None:
            candidate = first("doorLockStatus")
            if isinstance(candidate, str):
                lock_raw = candidate
        if isinstance(lock_raw, str) and (
            "doors_locked" not in canonical or canonical.get("doors_locked") is None
        ):
            canonical["doors_locked"] = lock_raw

        exterior = _as_mapping(data.get("exteriorStatus"))
        doors = (
            exterior.get("doorStatus")
            if exterior.get("doorStatus") is not None
            else first("doorStatus", "doors", "doorsStatus")
        )
        parsed_doors = self._parse_openings(doors)
        if parsed_doors is not None and not canonical.get("doors_open"):
            canonical["doors_open"] = parsed_doors
        windows = (
            exterior.get("windowStatus")
            if exterior.get("windowStatus") is not None
            else first("windowStatus", "windows", "windowsStatus")
        )
        parsed_windows = self._parse_openings(windows)
        if parsed_windows is not None and not canonical.get("windows_open"):
            canonical["windows_open"] = parsed_windows

        # Live 2026-12-22 shapes: per-door lock map, light map, clamp/ignition
        # and instrument cluster time are present in vehiclesStatus but were not
        # mapped before.
        per_door_locks = exterior.get("doorLockStatus")
        if per_door_locks is None:
            per_door_locks = first("doorLockStatus", "doorLocks")
        parsed_locks = self._parse_locks(per_door_locks)
        if parsed_locks is not None and not canonical.get("door_locks"):
            canonical["door_locks"] = parsed_locks
        lights = exterior.get("lightStatus")
        if lights is None:
            lights = first("lightStatus", "lights")
        if isinstance(lights, Mapping):
            parsed_lights: dict[str, bool] = {}
            for key, item in lights.items():
                if not isinstance(key, str):
                    continue
                if isinstance(item, bool):
                    parsed_lights[key] = item
                elif isinstance(item, str):
                    text = item.strip().lower()
                    if text in {"on", "true", "1", "active"}:
                        parsed_lights[key] = True
                    elif text in {"off", "false", "0", "inactive"}:
                        parsed_lights[key] = False
            if parsed_lights and not canonical.get("lights"):
                canonical["lights"] = parsed_lights
        clamp_state = first("clampState", "clamp_state")
        if isinstance(clamp_state, str) and clamp_state.strip():
            canonical["clamp_state"] = clamp_state.strip()
        cluster_at = parse_api_timestamp(
            first("instrumentCluserTime", "instrumentClusterTime", "instrument_cluster_time")
        )
        if cluster_at is not None and canonical.get("instrument_cluster_at") is None:
            canonical["instrument_cluster_at"] = format_timestamp(cluster_at)

        warnings = first("last_warnings", "warnings")
        if warnings is not None and "warnings" not in canonical:
            canonical["warnings"] = warnings

        # Some models/trims expose range/fuel only inside ``powerStatus``.
        power_status = _as_mapping(data.get("powerStatus"))
        if power_status:
            if canonical.get("fuel_level_percent") is None:
                fuel = _safe_float(
                    _pick(
                        power_status,
                        "fuelPercentRemaining",
                        "fuelLevelPercent",
                        "fuelPercent",
                        "fuellevel",
                    ),
                    minimum=0.0,
                    maximum=100.0,
                )
                if fuel is not None:
                    canonical["fuel_level_percent"] = fuel
            if canonical.get("range_km") is None:
                cruise_range = _safe_float(
                    _pick(
                        power_status,
                        "cruiseRange",
                        "rangeKm",
                        "range",
                        "remainingRange",
                    ),
                    minimum=0.0,
                )
                if cruise_range is not None:
                    canonical["range_km"] = cruise_range
            if canonical.get("battery_level_percent") is None:
                soc = _safe_float(
                    _pick(
                        power_status,
                        "batteryLevelPercent",
                        "batteryLevel",
                        "soc",
                        "stateOfCharge",
                    ),
                    minimum=0.0,
                    maximum=100.0,
                )
                if soc is not None:
                    canonical["battery_level_percent"] = soc

    def _map_telemetry(
        self, config_payload: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return (canonical telemetry fields, raw telemetry data)."""
        telemetry = _as_mapping(config_payload.get("telemetry"))
        status_value = telemetry.get("status")
        active = status_value in (1, "1") or status_value is True
        data = _as_mapping(telemetry.get("data")) if active else {}
        if not data:
            return {}, {}
        canonical: dict[str, Any] = {}
        self._map_vehicle_fields(data, canonical)
        return canonical, dict(data)

    @staticmethod
    def _map_service_info(
        config_payload: Mapping[str, Any], status_data: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Extract service/warranty/dealer/recall data from the country config."""
        sob = _as_mapping(config_payload.get("sobConfig"))
        vehicle = _as_mapping(config_payload.get("vehicle"))
        service: dict[str, Any] = {}
        if sob:
            next_service = _as_mapping(sob.get("nextService"))
            if next_service:
                if next_service.get("km") is not None:
                    service["next_service_km"] = next_service.get("km")
                normalized_next: dict[str, Any] = {}
                if next_service.get("km") is not None:
                    normalized_next["km"] = next_service.get("km")
                for src, dst in (
                    ("date", "next_service_date"),
                    ("title", "next_service_title"),
                    ("revisionType", "next_service_type"),
                ):
                    value = next_service.get(src)
                    if isinstance(value, (str, int, float)) and str(value).strip():
                        service[dst] = value
                for src, dst in (
                    ("km", "km"),
                    ("date", "date"),
                    ("title", "title"),
                    ("revisionType", "revision_type"),
                ):
                    value = next_service.get(src)
                    if value is not None and value != "":
                        normalized_next[dst] = value
                if normalized_next:
                    service["next_service"] = normalized_next
            warranty = _as_mapping(sob.get("warrantyDetail"))
            if warranty:
                for src, dst in (
                    ("warrantyStatus", "warranty_status"),
                    ("limitWarrantyDate", "warranty_until"),
                    ("limitMonth", "warranty_months"),
                    ("type", "warranty_type"),
                    ("hasWarranty", "warranty_active"),
                    ("extendedWarrantyMonth", "extended_warranty_months"),
                ):
                    value = warranty.get(src)
                    if value is not None and value != "":
                        service[dst] = value
            history: list[dict[str, Any]] = []
            for source_key, history_type in (
                ("automaticVehicleHistorical", "automatic"),
                ("manualVehicleHistorical", "manual"),
            ):
                raw_history = sob.get(source_key)
                if not isinstance(raw_history, list):
                    continue
                for item in raw_history:
                    if not isinstance(item, Mapping):
                        continue
                    entry: dict[str, Any] = {"source": history_type}
                    for src, dst in (
                        ("title", "title"),
                        ("date", "date"),
                        ("odometer", "odometer_km"),
                        ("revalidated", "revalidated"),
                        ("expired", "expired"),
                    ):
                        value = item.get(src)
                        if value is not None and value != "":
                            entry[dst] = value
                    if len(entry) > 1:
                        history.append(entry)
            if history:
                service["history"] = history
            if sob.get("firstServiceOdometer") is not None:
                service["first_service_odometer_km"] = sob.get("firstServiceOdometer")
            if sob.get("engineType") is not None:
                service["service_engine_type"] = sob.get("engineType")
            seals = _map_seals(sob)
            if seals:
                service["seals"] = seals
                for key in ("seal_ok", "certificate_ok", "revalidate_status"):
                    if key in seals:
                        service[key] = seals[key]
            scheduled = _normalize_schedule(sob.get("schedule"))
            service["scheduled"] = scheduled
            recall_scheduled = bool(
                scheduled.get("scheduled")
                and any(str(item).strip() == "3" for item in scheduled.get("service_types", []))
            )
            service["recall_scheduled"] = recall_scheduled
        else:
            recall_scheduled = False
        recalls = VwVehicleClient._map_recalls(config_payload)
        if recalls or "recall" in config_payload:
            normalized_recalls = [dict(item) for item in recalls]
            service["recalls"] = normalized_recalls
            service["recall_count"] = len(normalized_recalls)
            service["has_recall"] = bool(normalized_recalls)
            service["recall_scheduled"] = recall_scheduled
        raw_dealer = _as_mapping(config_payload.get("dealer")) or _as_mapping(
            config_payload.get("favoriteDealer")
        )
        dealer = _normalize_dealer_config(raw_dealer)
        if dealer:
            service["dealer"] = dealer
        if vehicle.get("lastVehicleServiceMileage") is not None:
            service["last_service_odometer_km"] = vehicle.get("lastVehicleServiceMileage")
        if isinstance(vehicle.get("vwServiceEndDate"), str):
            service["service_end_date"] = vehicle.get("vwServiceEndDate")
        milestone = _as_mapping(status_data.get("nextMaintenanceMilestone"))
        if milestone:
            if milestone.get("absoluteMileage") is not None:
                service["next_maintenance_milestone_km"] = milestone.get("absoluteMileage")
            if milestone.get("mileageInterval") is not None:
                service["next_maintenance_interval_km"] = milestone.get("mileageInterval")
        return service

    @staticmethod
    def _map_health(config_payload: Mapping[str, Any]) -> dict[str, Any]:
        """Extract the embedded Vehicle Health Report (same shape as /vhs)."""
        carnet = _as_mapping(config_payload.get("carnet"))
        raw = _as_mapping(carnet.get("vehicleHealthData"))
        if not raw:
            return {}
        health: dict[str, Any] = {}
        if isinstance(raw.get("overAllPriorityDescription"), str):
            health["status"] = raw.get("overAllPriorityDescription")
        if isinstance(raw.get("overallPriorityCode"), str):
            health["priority"] = raw.get("overallPriorityCode")
        checked = parse_api_timestamp(raw.get("vhrTimeStamp"))
        if checked is not None:
            health["checked_at"] = format_timestamp(checked)
        if raw.get("odoReadCount") is not None:
            health["odo_read_count"] = raw.get("odoReadCount")
        if isinstance(raw.get("odoUOM"), str):
            health["odo_unit"] = raw.get("odoUOM")
        categories: list[dict[str, Any]] = []
        raw_categories = raw.get("applicableCategories")
        if isinstance(raw_categories, list):
            for item in raw_categories:
                if not isinstance(item, Mapping):
                    continue
                categories.append(
                    {
                        "code": item.get("categoryCode"),
                        "description": item.get("categoryDesc"),
                        "priority": item.get("categoryPriorityCode"),
                        "messages": list(item.get("diagnosticMessages") or []),
                    }
                )
        if categories:
            health["categories"] = categories
        maintenance = raw.get("vhrMaintEvents")
        if isinstance(maintenance, list) and maintenance:
            health["maintenance"] = [
                dict(item) for item in maintenance if isinstance(item, Mapping)
            ]
        legend = raw.get("priorityCodeLegend")
        if isinstance(legend, list) and legend:
            health["priority_legend"] = [dict(item) for item in legend if isinstance(item, Mapping)]
        return health

    @staticmethod
    def _map_vehicle_details(
        config_payload: Mapping[str, Any], *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Safe subset of static/manufacturing/connectivity fields (no identifiers)."""
        vehicle = _as_mapping(config_payload.get("vehicle"))
        carnet = _as_mapping(config_payload.get("carnet"))
        carnet_vehicle = _as_mapping(carnet.get("vehicle"))
        telemetry = _as_mapping(config_payload.get("telemetry"))
        details: dict[str, Any] = {}

        def put(key: str, value: Any) -> None:
            if value is not None and value != "":
                details[key] = value

        put("model_name", carnet_vehicle.get("modelName") or vehicle.get("vehicleModel"))
        put("version_name", vehicle.get("vehicleVersionName"))
        put("model_year", vehicle.get("vehicleVersionYear"))
        put("model_code", carnet_vehicle.get("modelCode") or vehicle.get("vehicleVersionCode"))
        put("color", vehicle.get("vehicleVersionColor") or carnet_vehicle.get("modelColorName"))
        put(
            "engine",
            carnet_vehicle.get("engineDescription") or carnet_vehicle.get("engineTypeCode"),
        )
        put("engine_code", carnet_vehicle.get("engineCode"))
        put("fuel_type", carnet_vehicle.get("fuelType"))
        put("fuel_description", carnet_vehicle.get("fuelDescription"))
        put("transmission", carnet_vehicle.get("transmissionDescription"))
        put("drive_type", carnet_vehicle.get("driveTypeDescription"))
        put("manufacturer", carnet_vehicle.get("manufacturerName"))
        put("factory_model_code", carnet_vehicle.get("factoryModelCode"))
        put("production_date", carnet_vehicle.get("productionDate"))
        put("platform", carnet_vehicle.get("platform"))
        put("tsp_provider", carnet_vehicle.get("tspProvider"))
        put("navigation_available", carnet_vehicle.get("navigationAvailable"))
        put("last_otar_date", carnet_vehicle.get("lastOtarDate"))
        put("has_vw_play", vehicle.get("hasVwPlay"))
        put("has_carnet", vehicle.get("hasCarnet"))
        put("has_smart_manual", vehicle.get("hasSmartManual"))
        put("has_otto", vehicle.get("hasOtto"))
        put("has_cognitive", vehicle.get("hasCognitive"))
        put("connect_status", vehicle.get("connectStatus"))
        put("connectivity_status", carnet.get("statusDesc"))
        put("carnet_status", carnet.get("status"))
        put("association_status", carnet.get("associationStatus"))
        put("tos_status", carnet.get("tosStatus"))
        put("spin_status", carnet.get("spinStatus"))
        put("stolen_flag", vehicle.get("isStolenFlag"))
        if "stolen_flag" not in details and carnet_vehicle.get("stolenFlag") is not None:
            details["stolen_flag"] = carnet_vehicle.get("stolenFlag")
        if telemetry:
            put("telemetry_status", telemetry.get("statusDesc") or telemetry.get("status"))
            raw_status = telemetry.get("status")
            status_code = _int_or_none(raw_status)
            if status_code is not None:
                details["telemetry_status_code"] = status_code
            telemetry_data = _as_mapping(telemetry.get("data"))
            active = raw_status in (1, "1", True)
            fresh_at = parse_api_timestamp(
                telemetry_data.get("max_timestamp_long_fuel_consumption")
            )
            if fresh_at is not None:
                details["telemetry_last_update"] = format_timestamp(fresh_at)
            reference = now or datetime.now(UTC)
            details["telemetry_fresh"] = bool(
                active and fresh_at is not None and fresh_at >= reference - TELEMETRY_FRESH_AGE
            )
        ocu = _as_mapping(carnet_vehicle.get("ocuSim"))
        if ocu:
            put("ocu_state", ocu.get("ocuState"))
            put("ocu_carrier", ocu.get("defaultMno"))
            put("ocu_market", ocu.get("market"))
            profile = _as_mapping(ocu.get("ocuSimProfile"))
            if profile:
                put("ocu_sim_state", profile.get("simState"))
                put("ocu_sim_provider", profile.get("mnoProvider"))
        privileges = _as_mapping(carnet.get("privileges"))
        if privileges:
            available = sorted(
                str(name)
                for name, item in privileges.items()
                if isinstance(item, Mapping)
                and str(item.get("capabilityStatus") or "").strip().upper() == "AVAILABLE"
            )
            details["available_privileges"] = available
        feature_data = _as_mapping(carnet.get("featureData"))
        features = feature_data.get("features")
        if isinstance(features, list):
            trip_stats = [
                item
                for item in features
                if isinstance(item, Mapping) and item.get("featureCode") == "TripStats"
            ]
            if trip_stats:
                details["trip_stats_available"] = any(
                    str(item.get("capability") or "").upper() == "AVAILABLE" for item in trip_stats
                )
        if "zapay" in _enabled_module_names(config_payload.get("modules")):
            details["zapay_available"] = True
            details["zapay_url"] = ZAPAY_URL
        return details

    @staticmethod
    def _map_recalls(config_payload: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
        recall = _as_mapping(config_payload.get("recall"))
        service_list = recall.get("serviceList")
        if not isinstance(service_list, list):
            return ()
        return tuple(
            _normalize_recall_item(item) for item in service_list if isinstance(item, Mapping)
        )

    def _cached_optional_get(
        self,
        cache_key: tuple[Any, ...],
        *,
        base_url: str,
        path: str,
        label: str,
        ttl: timedelta,
        failure_ttl: timedelta = SERVICE_FAILURE_RETRY,
        params: Mapping[str, Any] | None = None,
        vin: str | None = None,
    ) -> Any:
        now = self._now()
        cached = self._service_cache.get(cache_key)
        if cached is not None:
            fetched_at, value = cached
            age = now - fetched_at
            max_age = ttl if value is not None else min(ttl, failure_ttl)
            if timedelta(0) <= age < max_age:
                return value
        try:
            value = self._request(
                "GET",
                path,
                base_url=base_url,
                params=params,
                vin=vin,
                retry_get=False,
            )
        except Exception as exc:
            LOGGER.warning("optional %s request failed: %s", label, exc)
            self._service_cache[cache_key] = (now, None)
            return None
        self._service_cache[cache_key] = (now, value)
        return value

    @staticmethod
    def _dealer_source(
        config_payload: Mapping[str, Any],
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        dealer = _as_mapping(config_payload.get("dealer"))
        favorite = _as_mapping(config_payload.get("favoriteDealer"))
        return dealer, favorite

    def _enrich_service_info(
        self, service: dict[str, Any], config_payload: Mapping[str, Any]
    ) -> None:
        """Fetch daily-cached SOB plan/offers and dealer details (read-only GETs)."""
        sob = _as_mapping(config_payload.get("sobConfig"))
        dealer_config, favorite = self._dealer_source(config_payload)
        primary_dealer = dealer_config or favorite
        dealer_code = _text(_pick(primary_dealer, "partnerID", "partnerId", "code", "dealerCode"))
        if dealer_code is None and favorite:
            dealer_code = _text(_pick(favorite, "partnerID", "partnerId", "code", "dealerCode"))
        existing_dealer = service.get("dealer")
        dealer: dict[str, Any] = (
            dict(existing_dealer) if isinstance(existing_dealer, Mapping) else {}
        )
        if dealer_code:
            api_body = self._cached_optional_get(
                ("dealer", dealer_code),
                base_url=self.dealer_base_url,
                path=DEALER_BY_CODE_PATH.format(partner_id=quote(dealer_code, safe="")),
                label=f"dealer {dealer_code}",
                ttl=SERVICE_CACHE_TTL,
            )
            api_dealer = _normalize_dealer_api(api_body)
            if api_dealer:
                dealer = _merge_dealer(dealer, api_dealer)
        if dealer:
            service["dealer"] = dealer
        if not sob:
            return
        model_code_id = _text(_pick(sob, "modelCodeId", "modelCodeid"))
        if model_code_id == "0":
            model_code_id = None
        primary_localization = _as_mapping(primary_dealer.get("localization"))
        dealer_region = _text(_pick(primary_localization, "region"))
        if dealer_region is None:
            favorite_localization = _as_mapping(favorite.get("localization"))
            dealer_region = _text(_pick(favorite_localization, "region"))
        revision_number = _derive_revision_number(sob)
        plan_available = False
        if model_code_id and dealer_region and revision_number is not None:
            plan_path = MAINTENANCE_DETAILED_PATH.format(
                model_code_id=quote(model_code_id, safe=""),
                dealer_region=quote(dealer_region, safe=""),
                revision=quote(str(revision_number), safe=""),
            )
            plan_body = self._cached_optional_get(
                ("maintenance", model_code_id, dealer_region, revision_number),
                base_url=self.sob_base_url,
                path=plan_path,
                label=f"maintenance plan {model_code_id}/{dealer_region}/{revision_number}",
                ttl=SERVICE_CACHE_TTL,
            )
            plan = _normalize_maintenance_plan(plan_body)
            if plan:
                service["plan"] = plan
                service["plan_available"] = True
                service["plan_status"] = "available"
                plan_available = True
        if not plan_available:
            service["plan_available"] = False
            service["plan_status"] = "unknown"
        if model_code_id and dealer_code:
            offers_path = SERVICE_OFFERS_PATH.format(
                model_code_id=quote(model_code_id, safe=""),
                dealer_code=quote(dealer_code, safe=""),
            )
            offers_body = self._cached_optional_get(
                ("offers", model_code_id, dealer_code),
                base_url=self.sob_base_url,
                path=offers_path,
                label=f"service offers {model_code_id}/{dealer_code}",
                ttl=SERVICE_CACHE_TTL,
            )
            if isinstance(offers_body, Mapping):
                raw_offers = offers_body.get("complementaryServices")
                if isinstance(raw_offers, list):
                    service["offers"] = [
                        _normalize_offer(item) for item in raw_offers if isinstance(item, Mapping)
                    ]

    @staticmethod
    def _trip_stats_feature_available(config_payload: Mapping[str, Any]) -> bool:
        carnet = _as_mapping(config_payload.get("carnet"))
        feature_data = _as_mapping(carnet.get("featureData"))
        features = feature_data.get("features")
        if not isinstance(features, list):
            return False
        for item in features:
            if not isinstance(item, Mapping) or item.get("featureCode") != "TripStats":
                continue
            capability = str(item.get("capability") or "").strip().upper()
            subscription = str(item.get("subscription") or "").strip().upper()
            if capability == "AVAILABLE" and subscription == "AVAILABLE":
                return True
        return False

    @staticmethod
    def _parse_month(value: str | date | datetime | None) -> tuple[int, int] | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.year, value.month
        if isinstance(value, date):
            return value.year, value.month
        if isinstance(value, str):
            match = re.fullmatch(r"(\d{4})-(\d{1,2})", value.strip())
            if match:
                year = int(match.group(1))
                month = int(match.group(2))
                if 1 <= month <= 12:
                    return year, month
        raise ValueError(f"invalid month {value!r}; expected YYYY-MM")

    @staticmethod
    def _month_bounds(
        now: datetime, month: str | date | datetime | None
    ) -> tuple[datetime, datetime, str]:
        brt_now = now.astimezone(BRAZIL_STANDARD_OFFSET)
        parsed = VwVehicleClient._parse_month(month)
        explicit = parsed is not None
        year, month_number = parsed if parsed is not None else (brt_now.year, brt_now.month)
        start = datetime(year, month_number, 1, tzinfo=BRAZIL_STANDARD_OFFSET)
        if not explicit or (year, month_number) == (brt_now.year, brt_now.month):
            end = now.astimezone(UTC)
        else:
            if month_number == 12:
                next_month = datetime(year + 1, 1, 1, tzinfo=BRAZIL_STANDARD_OFFSET)
            else:
                next_month = datetime(year, month_number + 1, 1, tzinfo=BRAZIL_STANDARD_OFFSET)
            end = next_month - timedelta(milliseconds=1)
        return start, end, f"{year:04d}-{month_number:02d}"

    @staticmethod
    def _valid_trip_response(body: Any) -> bool:
        if not isinstance(body, Mapping):
            return False
        data = _unwrap_data(body)
        if not isinstance(data, Mapping) or not data:
            return False
        summary = data.get("consolidateTripSummary")
        details = data.get("tripDetails")
        return isinstance(summary, Mapping) or isinstance(details, list)

    def _fetch_trip_payload(
        self,
        *,
        vehicle_id: str,
        vin: str,
        start_ms: int,
        end_ms: int,
    ) -> Mapping[str, Any] | None:
        params = {"startDate": str(start_ms), "endDate": str(end_ms), "type": "monthly"}
        encoded_id = quote(vehicle_id, safe="")
        attempts = (
            ("summary", TRIP_STATS_SUMMARY_PATH.format(vehicle_id=encoded_id)),
            ("full", TRIP_STATS_PATH.format(vehicle_id=encoded_id)),
        )
        for label, path in attempts:
            try:
                body = self._request(
                    "GET",
                    path,
                    params=params,
                    vin=vin,
                    retry_get=False,
                )
            except Exception as exc:
                LOGGER.warning("trip stats %s request failed for %s: %s", label, vin, exc)
                continue
            if self._valid_trip_response(body):
                return _unwrap_data(body)
            LOGGER.warning("trip stats %s response lacked expected data for %s", label, vin)
        return None

    @staticmethod
    def _normalize_trip_data(
        data: Mapping[str, Any],
        *,
        month_key: str,
        start: datetime,
        end: datetime,
    ) -> dict[str, Any]:
        items: list[tuple[float, dict[str, Any]]] = []
        raw_details = data.get("tripDetails")
        if isinstance(raw_details, list):
            for item in raw_details:
                if not isinstance(item, Mapping):
                    continue
                start_dt, trip = _normalize_trip_detail(item)
                sort_key = start_dt.timestamp() if start_dt is not None else 0.0
                items.append((sort_key, trip))
        items.sort(key=lambda pair: pair[0], reverse=True)
        recent_trips = [trip for _, trip in items[:RECENT_TRIPS_LIMIT]]
        return {
            "available": True,
            "month": month_key,
            "start": format_timestamp(start),
            "end": format_timestamp(end),
            "summary": _map_trip_summary(data.get("consolidateTripSummary")),
            "last_trip": recent_trips[0] if recent_trips else None,
            "comparison": _normalize_trip_comparison(data.get("comparison")),
            "recent_trips": recent_trips,
        }

    def _resolve_trips(
        self,
        config_payload: Mapping[str, Any],
        vehicle_id: str,
        vin: str,
        *,
        month: str | date | datetime | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if not bool(getattr(self.config, "enable_trips", True)):
            return {"available": False}
        if not self._trip_stats_feature_available(config_payload):
            return {"available": False}
        reference = now.astimezone(UTC) if now is not None else self._now()
        start, end, month_key = self._month_bounds(reference, month)
        cache_key = ("trips", vehicle_id, month_key)
        cached = self._trip_cache.get(cache_key)
        if cached is not None:
            fetched_at, value = cached
            age = reference - fetched_at
            max_age = TRIP_CACHE_TTL if value.get("available") else TRIP_FAILURE_RETRY
            if timedelta(0) <= age < max_age:
                return dict(value)
        if self._user_id is None:
            found = self._extract_carnet_user_id(config_payload) or self._extract_user_id(
                config_payload
            )
            if found:
                self._user_id = found
        start_ms = int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        data = self._fetch_trip_payload(
            vehicle_id=vehicle_id,
            vin=vin,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        if data is None:
            unavailable: dict[str, Any] = {"available": False}
            self._trip_cache[cache_key] = (reference, unavailable)
            return dict(unavailable)
        normalized = self._normalize_trip_data(
            data,
            month_key=month_key,
            start=start,
            end=end,
        )
        self._trip_cache[cache_key] = (reference, normalized)
        return dict(normalized)

    def get_trip_stats(
        self,
        vin: str,
        *,
        month: str | date | datetime | None = None,
    ) -> dict[str, Any]:
        """Return normalized monthly trip statistics (sanitized, no locations)."""
        vin = vin.strip()
        if not vin:
            raise ValueError("vin must not be empty")
        config_payload = self._load_config()
        vehicle_id = self._resolve_vehicle_id(vin)
        scoped_config = self._config_for_vin(config_payload, vin)
        return self._resolve_trips(scoped_config, vehicle_id, vin, month=month)

    def _request_optional(self, path: str, *, vin: str, label: str) -> Any:
        try:
            return self._request("GET", path, vin=vin)
        except Exception as exc:
            LOGGER.warning("optional %s request failed for %s: %s", label, vin, exc)
            return None

    def get_latest_location(self, vin: str) -> LocationReading | None:
        """Fetch only ``latestLocation`` for adaptive on/grace tracking.

        This deliberately skips status, online, telemetry and config/trip
        lookups; the coordinator still polls full telemetry at the normal slow
        interval. HTTP/rate-limit errors propagate so the caller can back off.
        """
        vin = vin.strip()
        if not vin:
            raise ValueError("vin must not be empty")
        vehicle_id = self._resolve_vehicle_id(vin)
        path = LATEST_LOCATION_PATH.format(vehicle_id=quote(vehicle_id, safe=""))
        body = self._request("GET", path, vin=vin)
        return parse_latest_location(body)

    def get_telemetry(self, vin: str) -> VehicleState:
        vin = vin.strip()
        if not vin:
            raise ValueError("vin must not be empty")
        key = vin.upper()

        config_payload = self._load_config()
        vehicle_id = self._resolve_vehicle_id(vin)
        status_body = self._request(
            "GET",
            STATUS_PATH.format(vehicle_id=quote(vehicle_id, safe="")),
            vin=vin,
        )
        status_data = _unwrap_data(status_body)

        now = self._now()
        canonical: dict[str, Any] = {
            "vin": vin,
            "captured_at": format_timestamp(now),
        }
        self._map_vehicle_fields(status_data, canonical)

        status_at = _extract_timestamp_field(status_data, "timestamp")
        if status_at is not None:
            canonical["status_at"] = format_timestamp(status_at)

        # Status location: lastParkedLocation, falling back to location.
        status_loc: Mapping[str, Any] = {}
        for loc_key in ("lastParkedLocation", "location"):
            candidate = _as_mapping(status_data.get(loc_key))
            if not candidate:
                continue
            candidate_lat, candidate_lon = _extract_coordinates(candidate)
            if candidate_lat is not None or candidate_lon is not None:
                status_loc = candidate
                break
            if not status_loc:
                status_loc = candidate
        status_lat, status_lon = _extract_coordinates(status_loc)
        location_at = _extract_timestamp_field(
            status_loc, "timestamp", "eventTimeStamp", "eventTimestamp"
        )

        scoped_config = self._config_for_vin(config_payload, vin)
        telemetry_fields, telemetry_data = self._map_telemetry(scoped_config)
        canonical.update(telemetry_fields)

        tele_lat, tele_lon = _extract_coordinates(telemetry_data)
        if status_lat is None:
            status_lat = tele_lat
        if status_lon is None:
            status_lon = tele_lon
        if location_at is None and (telemetry_data or telemetry_fields):
            location_at = _extract_timestamp_field(
                telemetry_data,
                "max_timestamp_location",
                "timestamp",
                "eventTimeStamp",
            )

        # Optional: online status (live 2026-12-22: {vid, status, time, statusCode}).
        online_path = ONLINE_STATUS_PATH.format(vehicle_id=quote(vehicle_id, safe=""))
        online_body = self._request_optional(online_path, vin=vin, label="online status")
        online: bool | None = None
        if isinstance(online_body, Mapping):
            status_text = online_body.get("status")
            if isinstance(status_text, str) and status_text.strip():
                online = status_text == "device.connected"
            checked_at = parse_api_timestamp(online_body.get("time"))
            if checked_at is not None:
                canonical["online_checked_at"] = format_timestamp(checked_at)
            status_code = online_body.get("statusCode")
            if isinstance(status_code, int) and not isinstance(status_code, bool):
                canonical["online_status_code"] = status_code
            elif isinstance(status_code, str) and status_code.strip().lstrip("-").isdigit():
                canonical["online_status_code"] = int(status_code.strip())
        if online is not None:
            canonical["online"] = online

        # Optional: latest location. Live shape:
        # {data: {eventTimeStamp: <epoch ms>, source: "vehicleStatus",
        #         location: {latitude, longitude, headingDirection}}}
        location_path = LATEST_LOCATION_PATH.format(vehicle_id=quote(vehicle_id, safe=""))
        latest_body = self._request_optional(location_path, vin=vin, label="latest location")
        if latest_body is not None:
            reading = parse_latest_location(latest_body)
            if reading is not None:
                if reading.latitude is not None and reading.longitude is not None:
                    status_lat, status_lon = reading.latitude, reading.longitude
                if reading.location_at is not None:
                    location_at = reading.location_at
                if reading.heading:
                    canonical["heading"] = reading.heading
                if reading.location_source:
                    canonical["location_source"] = reading.location_source

        if status_lat is not None:
            canonical["latitude"] = status_lat
        if status_lon is not None:
            canonical["longitude"] = status_lon
        if location_at is not None:
            canonical["location_at"] = format_timestamp(location_at)
        if "heading" not in canonical:
            heading = status_loc.get("headingDirection")
            if isinstance(heading, str) and heading.strip():
                canonical["heading"] = heading.strip()

        # Embedded service/warranty/recall, vehicle health report and static
        # vehicle/connectivity details from the config payload already fetched.
        service = self._map_service_info(scoped_config, status_data)
        try:
            self._enrich_service_info(service, scoped_config)
        except Exception as exc:  # optional enrichment must never break telemetry
            LOGGER.warning("optional service enrichment failed for %s: %s", vin, exc)
        if service:
            canonical["service"] = service
        health = self._map_health(scoped_config)
        if health:
            canonical["health"] = health
        details = self._map_vehicle_details(scoped_config, now=now)
        if details:
            canonical["vehicle_details"] = details
        recalls = self._map_recalls(scoped_config)
        if recalls:
            canonical["recalls"] = list(recalls)
        try:
            canonical["trips"] = self._resolve_trips(scoped_config, vehicle_id, vin, now=now)
        except Exception as exc:  # optional trip stats must never break telemetry
            LOGGER.warning("optional trip statistics failed for %s: %s", vin, exc)
            canonical["trips"] = {"available": False}

        info_payload = self._vehicle_payloads.get(key)
        model_text = ""
        if info_payload:
            model_text = " ".join(
                str(info_payload.get(field) or "")
                for field in ("vehicleModel", "model", "vehicleVersionName", "nickname")
            )
        self._capabilities[key] = derive_capabilities(
            info_payload=info_payload,
            config_payload=scoped_config,
            status_data=status_data,
            telemetry_data=telemetry_data,
            model_text=model_text,
        )
        return VehicleState.from_dict(canonical)

    # -- remote commands / SPIN / pairing / terms ------------------------------
    @staticmethod
    def _correlation_id(response: Any) -> str | None:
        if not isinstance(response, Mapping):
            return None
        data = response.get("data")
        if isinstance(data, Mapping):
            correlation = data.get("correlationId")
            if correlation:
                return str(correlation)
        correlation = response.get("correlationId")
        return str(correlation) if correlation else None

    def _safe_path(self, path: str, **values: str) -> str:
        return path.format(**{key: quote(str(val), safe="") for key, val in values.items()})

    def _configured_spin(self, spin: str | None) -> str:
        value = spin if spin is not None else getattr(self.config, "spin", "")
        return str(value or "").strip()

    def send_command(
        self,
        vin: str,
        command: VehicleCommand,
        *,
        spin: str | None = None,
        pairing: Mapping[str, Any] | None = None,
    ) -> CommandResult:
        if not isinstance(command, VehicleCommand):
            raise ValueError(f"unsupported command {command!r}")
        vin = vin.strip()
        if not vin:
            raise ValueError("vin must not be empty")
        vehicle_id = self._resolve_vehicle_id(vin)
        safe_vehicle_id = quote(vehicle_id, safe="")
        spin_value = self._configured_spin(spin)

        if command is VehicleCommand.ENGINE_START:
            if not spin_value:
                raise ApiError(
                    "remote engine start requires a SPIN; configure it in the "
                    "integration options or pass spin"
                )
            # The app always calls validateSpin(pin) right before building the
            # start payload, and the success path stores the validated spin for
            # the SPIN header.
            self.validate_spin(spin_value)
            start_payload = self._build_engine_start_payload(
                vin=vin,
                spin=spin_value,
                pairing=pairing,
            )
            response = self._request(
                "POST",
                self._safe_path(ENGINE_START_PATH, vehicle_id=safe_vehicle_id),
                json_body=start_payload,
                vin=vin,
            )
        elif command is VehicleCommand.ENGINE_STOP:
            if spin_value and spin_value != self._validated_spin:
                self.validate_spin(spin_value)
            response = self._request(
                "POST",
                self._safe_path(ENGINE_STOP_PATH, vehicle_id=safe_vehicle_id),
                vin=vin,
            )
        else:
            if spin_value and spin_value != self._validated_spin:
                self.validate_spin(spin_value)
            if command in (VehicleCommand.LOCK, VehicleCommand.UNLOCK):
                response = self._request(
                    "PUT",
                    self._safe_path(LOCK_UNLOCK_PATH, vehicle_id=safe_vehicle_id),
                    json_body={"lock": command is VehicleCommand.LOCK},
                    vin=vin,
                )
            elif command is VehicleCommand.FLASH:
                response = self._request(
                    "PUT",
                    self._safe_path(HONKFLASH_PATH, vehicle_id=safe_vehicle_id),
                    json_body={"horn": False, "lights": True},
                    vin=vin,
                )
            elif command in (VehicleCommand.HONK, VehicleCommand.HONK_FLASH):
                response = self._request(
                    "PUT",
                    self._safe_path(HONKFLASH_PATH, vehicle_id=safe_vehicle_id),
                    json_body={"horn": True, "lights": True},
                    vin=vin,
                )
            else:  # pragma: no cover - enum exhaustiveness
                raise ValueError(f"unsupported command {command!r}")

        correlation = self._correlation_id(response)
        message = f"{command.value} accepted"
        if correlation:
            message = f"{command.value} accepted (correlationId {correlation})"
        return CommandResult(success=True, message=message, correlation_id=correlation)

    def _build_engine_start_payload(
        self,
        *,
        vin: str,
        spin: str,
        pairing: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Build the engine-start body recovered from APK 52.5.0/60.6.4.

        Shape::

            {
              "timestamp": {
                "remoteStartButtonSelect": <epoch seconds>,
                "firstSPINDigitEntry": <epoch seconds>,
                "lastSPINDigitEntry": <epoch seconds>
              },
              "pairingId": "<stored/server pairing id or empty>",
              "privateKey": "-----BEGIN PRIVATE KEY-----..."
            }

        A pre-built ``pairing`` mapping with ``timestamp``/``pairingId``/
        ``privateKey`` is sent as-is. Otherwise a P-256 keypair is generated
        (unless ``privateKey`` is supplied) and ``pairingId`` comes from the
        supplied pairing metadata or the last pairing response for this VIN.
        A server-recognized pairingId tied to the key remains a live-account
        prerequisite; see ``docs/API-RESEARCH.md``.
        """
        del spin  # validation happens before payload construction
        now_seconds = int(self._now().timestamp())
        pairing = pairing or {}
        if all(key in pairing for key in ("timestamp", "pairingId", "privateKey")):
            return dict(pairing)
        private_key = pairing.get("privateKey")
        if not isinstance(private_key, str) or not private_key.strip():
            private_key, _public_key = generate_ec_key_pair()
        pairing_id = pairing.get("pairingId")
        if pairing_id is None:
            pairing_id = self._pairing_ids.get(vin.strip().upper(), "")
        timestamp = pairing.get("timestamp")
        if not isinstance(timestamp, Mapping):
            timestamp = {
                "remoteStartButtonSelect": now_seconds,
                "firstSPINDigitEntry": now_seconds,
                "lastSPINDigitEntry": now_seconds,
            }
        return {
            "timestamp": dict(timestamp),
            "pairingId": str(pairing_id or ""),
            "privateKey": private_key,
        }

    # -- SPIN -----------------------------------------------------------------
    def get_spin_status(self, user_id: str | None = None) -> Mapping[str, Any]:
        uid = user_id or self._resolve_user_id()
        response = self._request("GET", self._safe_path(SPIN_STATUS_PATH, user_id=uid))
        return _unwrap_data(response)

    def create_spin(self, spin: str, user_id: str | None = None) -> Mapping[str, Any]:
        uid = user_id or self._resolve_user_id()
        response = self._request(
            "POST",
            self._safe_path(SPIN_PATH, user_id=uid),
            json_body={"spin": spin},
        )
        self._validated_spin = spin.strip()
        return _unwrap_data(response)

    def update_spin(
        self,
        current_spin: str,
        new_spin: str,
        reenter_new_spin: str,
        user_id: str | None = None,
    ) -> Mapping[str, Any]:
        uid = user_id or self._resolve_user_id()
        response = self._request(
            "PUT",
            self._safe_path(SPIN_PATH, user_id=uid),
            json_body={
                "spin": current_spin,
                "newSpin": new_spin,
                "reenterNewSpin": reenter_new_spin,
            },
        )
        self._validated_spin = new_spin.strip()
        return _unwrap_data(response)

    def delete_spin(self, user_id: str | None = None) -> None:
        uid = user_id or self._resolve_user_id()
        self._request("DELETE", self._safe_path(SPIN_PATH, user_id=uid))
        self._validated_spin = None

    def validate_spin(self, spin: str, user_id: str | None = None) -> Mapping[str, Any]:
        """Validate a SPIN via ``POST v2/carnet/user/{userId}/check``.

        On success the SPIN is remembered and sent in the ``SPIN`` header on
        subsequent Carnet requests (matching the app's ``@carnet:spin`` store).
        """
        text = str(spin or "").strip()
        if not text:
            raise ApiError("SPIN must not be empty")
        uid = user_id or self._resolve_user_id()
        response = self._request(
            "POST",
            self._safe_path(SPIN_CHECK_PATH, user_id=uid),
            json_body={"spin": text},
        )
        self._validated_spin = text
        return _unwrap_data(response)

    def send_spin_otp_trigger(self, user_id: str | None = None) -> Any:
        uid = user_id or self._resolve_user_id()
        return self._request("POST", self._safe_path(SPIN_OTP_TRIGGER_PATH, user_id=uid))

    def send_spin_otp(self, otp: str, spin: str, user_id: str | None = None) -> Mapping[str, Any]:
        uid = user_id or self._resolve_user_id()
        response = self._request(
            "POST",
            self._safe_path(SPIN_OTP_PATH, user_id=uid),
            json_body={"otp": otp, "spin": spin},
        )
        self._validated_spin = spin.strip()
        return _unwrap_data(response)

    # -- pairing --------------------------------------------------------------
    def list_pairings(self, vin: str) -> list[Mapping[str, Any]]:
        vehicle_id = self._resolve_vehicle_id(vin.strip())
        response = self._request(
            "GET", self._safe_path(PAIRING_PATH, vehicle_id=vehicle_id), vin=vin
        )
        data = _unwrap_data(response)
        pairings = data.get("pairings") if isinstance(data, Mapping) else None
        if not isinstance(pairings, list):
            return []
        return [item for item in pairings if isinstance(item, Mapping)]

    def create_pairing(
        self,
        vin: str,
        *,
        phone_name: str,
        phone_number: str,
        mobile_app_id: str | None = None,
        public_key: str | None = None,
        private_key: str | None = None,
    ) -> Mapping[str, Any]:
        """Send a pairing request (``pairingProcess``).

        The vehicle panel must confirm the pairing and server acceptance of a
        third-party keypair is unverified live; see docs/API-RESEARCH.md.
        """
        vin = vin.strip()
        vehicle_id = self._resolve_vehicle_id(vin)
        if public_key is None:
            if private_key is None:
                private_key, public_key = generate_ec_key_pair()
            else:
                public_key = public_key_from_private_key(private_key)
        if private_key:
            self._pairing_private_keys[vin.upper()] = private_key
        app_id = mobile_app_id
        if app_id is None:
            app_id = str(getattr(self.config, "app_uuid", "") or "")
        digits = re.sub(r"\D", "", str(phone_number or ""))
        body = {
            "mobileAppId": app_id,
            "phoneName": phone_name,
            "phoneNumber": digits,
            "mobileAppPublicKey": public_key,
            "vin": vin,
        }
        response = self._request(
            "POST",
            self._safe_path(PAIRING_PROCESS_PATH, vehicle_id=vehicle_id),
            json_body=body,
            vin=vin,
        )
        data = _unwrap_data(response)
        pairing_id = data.get("pairingId") if isinstance(data, Mapping) else None
        if isinstance(pairing_id, (str, int)) and str(pairing_id).strip():
            self._pairing_ids[vin.upper()] = str(pairing_id).strip()
        return data

    def delete_pairing(self, vin: str, request_id: str) -> Any:
        vehicle_id = self._resolve_vehicle_id(vin.strip())
        return self._request(
            "DELETE",
            self._safe_path(
                PAIRING_REQUEST_PATH,
                vehicle_id=vehicle_id,
                request_id=request_id,
            ),
            vin=vin,
        )

    def delete_all_pairings(self, vin: str) -> Any:
        vehicle_id = self._resolve_vehicle_id(vin.strip())
        return self._request(
            "DELETE",
            self._safe_path(PAIRING_REQUESTS_PATH, vehicle_id=vehicle_id),
            vin=vin,
        )

    # -- Carro Conectado terms / enrollment -----------------------------------
    def _default_vin(self, vin: str | None = None) -> str:
        if vin and vin.strip():
            return vin.strip()
        config = _as_mapping(self._config_payload)
        carnet_vehicle = _as_mapping(_as_mapping(config.get("carnet")).get("vehicle"))
        for candidate in (
            carnet_vehicle.get("vin"),
            _as_mapping(config.get("vehicle")).get("vin"),
        ):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        infos = self._vehicle_infos
        if len(infos) == 1:
            return infos[0].vin
        raise ApiError("no VIN available for the Carro Conectado terms request")

    def needs_terms_acceptance(self, vin: str | None = None) -> bool:
        """Whether the active account/vehicle still needs Carro Conectado TOS acceptance."""
        del vin
        if self._config_payload is None:
            self._load_config()
        config = _as_mapping(self._config_payload)
        carnet = config.get("carnet")
        if not isinstance(carnet, Mapping) or not carnet:
            return False
        status = carnet.get("status")
        if status is not None and status not in (1, "1", True):
            return False
        tos_status = carnet.get("tosStatus")
        if isinstance(tos_status, str) and tos_status.strip():
            return tos_status.strip() != "TOS_ACCEPTED"
        return True

    def fetch_carnet_terms(self) -> Mapping[str, Any]:
        response = self._request("GET", CARNET_TERMS_PATH)
        return _unwrap_data(response)

    def accept_carnet_terms(
        self,
        vin: str | None = None,
        *,
        manifest: Any = None,
        manifest_version: Any = None,
    ) -> Mapping[str, Any] | None:
        uid = self._resolve_user_id()
        target_vin = self._default_vin(vin)
        vehicle_id = self._resolve_vehicle_id(target_vin)
        if manifest is None or manifest_version is None:
            terms = self.fetch_carnet_terms()
            if manifest is None:
                manifest = terms.get("manifest")
            if manifest_version is None:
                manifest_version = terms.get("manifestVersion")
        if manifest is None or manifest_version is None:
            raise ApiError(
                "Carro Conectado terms response did not include manifest/manifestVersion"
            )
        response = self._request(
            "PUT",
            CARNET_ACCEPT_TOS_PATH,
            json_body={
                "userId": uid,
                "vehicleId": vehicle_id,
                "metadata": {
                    "manifestVersion": manifest_version,
                    "manifest": manifest,
                },
            },
            vin=target_vin,
        )
        return _unwrap_data(response) if isinstance(response, Mapping) else None

    def accept_owner_terms(
        self, vin: str, first_name: str, last_name: str
    ) -> Mapping[str, Any] | None:
        target_vin = self._default_vin(vin)
        vehicle_id = self._resolve_vehicle_id(target_vin)
        response = self._request(
            "POST",
            CARNET_ACCEPT_OWNER_PATH,
            json_body={
                "firstName": first_name,
                "lastName": last_name,
                "vehicleId": vehicle_id,
                "accepted": True,
            },
            vin=target_vin,
        )
        return _unwrap_data(response) if isinstance(response, Mapping) else None

    def accept_privacy_terms(self, first_name: str, last_name: str) -> Mapping[str, Any] | None:
        response = self._request(
            "POST",
            CARNET_ACCEPT_PRIVACY_PATH,
            json_body={
                "firstName": first_name,
                "lastName": last_name,
                "accepted": True,
            },
        )
        return _unwrap_data(response) if isinstance(response, Mapping) else None


def generate_ec_key_pair() -> tuple[str, str]:
    """Generate a P-256 keypair (PKCS#8 private PEM, SPKI public PEM).

    Matches the APK's ``createECDH('prime256v1')`` + PKCS#8/SPKI PEM export.
    """
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise ApiError(
            "the 'cryptography' package is required to generate remote-start keys"
        ) from exc
    key = ec.generate_private_key(ec.SECP256R1())
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )
    return private_pem, public_pem


def public_key_from_private_key(private_key_pem: str) -> str:
    """Derive the SPKI public PEM from a PKCS#8 private PEM."""
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:  # pragma: no cover
        raise ApiError(
            "the 'cryptography' package is required to derive pairing public keys"
        ) from exc
    try:
        key = serialization.load_pem_private_key(private_key_pem.encode("ascii"), None)
    except (ValueError, TypeError) as exc:
        raise ApiError("invalid pairing private key PEM") from exc
    return (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )


def create_client(
    config: Any,
    *,
    session_store: Any | None = None,
    auth: AuthClient | None = None,
) -> VehicleClient:
    """Build the client selected by ``config.mock``."""
    if getattr(config, "mock", False):
        from .mock import MockVehicleClient

        return MockVehicleClient(
            vin=getattr(config, "vin", "") or None,
            auth=auth if isinstance(auth, MockAuthClient) else None,
            spin=getattr(config, "spin", "") or "",
        )
    return VwVehicleClient(config, auth=auth, session_store=session_store)
