"""Vehicle status image for Meu VW vehicles.

Renders the same layered top-down car used by the official app, reflecting
open doors, open windows, trunk, bonnet and (for models with assets) the roof.
The image is served as a self-contained SVG through Home Assistant's image
entity proxy; no extra Python imaging dependency is required.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from homeassistant.components.image import Image, ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MeuVwCoordinator
from .entity import MeuVwEntity
from .vwlib.car_image import (
    car_status_summary,
    detect_model,
    render_car_svg,
    select_layers,
)

ASSETS_DIR = Path(__file__).parent / "car_assets"


class MeuVwCarImage(MeuVwEntity, ImageEntity):
    """Image entity showing the car with its current openings highlighted."""

    _attr_content_type = "image/svg+xml"
    _attr_translation_key = "vehicle_status"

    def __init__(self, hass: HomeAssistant, coordinator: MeuVwCoordinator, vin: str) -> None:
        MeuVwEntity.__init__(self, coordinator, vin, "image_vehicle_status")
        ImageEntity.__init__(self, hass)
        self._signature: tuple[Any, ...] | None = None
        self._refresh_image()

    def _model_text(self) -> str:
        info = self.vehicle_info
        state = self.vehicle_state
        parts = []
        if info is not None:
            parts.extend([info.model, info.version_name])
        if state is not None:
            parts.append(str(state.vehicle_details.get("model_name") or ""))
            parts.append(str(state.vehicle_details.get("version_name") or ""))
        return " ".join(part for part in parts if part)

    def _refresh_image(self) -> None:
        state = self.vehicle_state
        if state is None:
            self._cached_image = None
            self._attr_image_last_updated = None
            self._signature = None
            return
        model_text = self._model_text()
        signature = (detect_model(model_text), select_layers(state))
        if signature == self._signature and self._cached_image is not None:
            return
        svg = render_car_svg(state, model_text=model_text, assets_dir=ASSETS_DIR)
        self._cached_image = Image(content_type="image/svg+xml", content=svg)
        self._attr_image_last_updated = state.status_at or state.captured_at
        self._signature = signature

    @callback
    def _handle_coordinator_update(self) -> None:
        self._refresh_image()
        super()._handle_coordinator_update()

    def image(self) -> bytes | None:
        """Return the SVG bytes of the current car status image."""
        if self._cached_image is None:
            self._refresh_image()
        return None if self._cached_image is None else self._cached_image.content

    async def async_image(self) -> bytes | None:
        """Return the current image bytes (already generated in memory)."""
        return self.image()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        state = self.vehicle_state
        if state is not None:
            attrs.update(car_status_summary(state))
            attrs["image_model"] = detect_model(self._model_text())
        return attrs


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MeuVwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [MeuVwCarImage(hass, coordinator, vin) for vin in (coordinator.data or {})]
    async_add_entities(entities)
