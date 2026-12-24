"""Vehicle status image for Meu VW vehicles.

Renders the same layered top-down car used by the official app, reflecting
open doors, open windows, trunk, bonnet and (for models with assets) the roof.
The image is served as a self-contained SVG through Home Assistant's image
entity proxy; no extra Python imaging dependency is required.

All disk reads of the bundled car assets happen in the executor via
``async_refresh_image`` so entity setup and coordinator updates never block
the event loop.
"""

from __future__ import annotations

import asyncio
from functools import partial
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
        self._refresh_task: asyncio.Task[None] | None = None
        self._refresh_pending = False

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

    async def async_refresh_image(
        self,
        *,
        force: bool = False,
        hass: HomeAssistant | None = None,
    ) -> None:
        """Render the status SVG in the executor (all asset file reads off-loop)."""
        active_hass = hass or self.hass
        if active_hass is None:
            return
        state = self.vehicle_state
        if state is None:
            self._cached_image = None
            self._attr_image_last_updated = None
            self._signature = None
            return
        model_text = self._model_text()
        signature = (detect_model(model_text), select_layers(state))
        if not force and signature == self._signature and self._cached_image is not None:
            return
        svg = await active_hass.async_add_executor_job(
            partial(
                render_car_svg,
                state,
                model_text=model_text,
                assets_dir=ASSETS_DIR,
            )
        )
        self._cached_image = Image(content_type="image/svg+xml", content=svg)
        self._attr_image_last_updated = state.status_at or state.captured_at
        self._signature = signature

    async def _async_refresh_and_write(self) -> None:
        while True:
            self._refresh_pending = False
            await self.async_refresh_image()
            self.async_write_ha_state()
            if not self._refresh_pending:
                return

    @callback
    def _handle_coordinator_update(self) -> None:
        # Coordinator updates arrive on the event loop; schedule the render
        # off-loop and coalesce updates that arrive while it is running.
        if self.hass is None:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_pending = True
            return
        self._refresh_task = self.hass.async_create_task(self._async_refresh_and_write())

    def image(self) -> bytes | None:
        """Return cached SVG bytes (async_image renders it off-loop if needed)."""
        return None if self._cached_image is None else self._cached_image.content

    async def async_image(self) -> bytes | None:
        """Return the current image bytes, rendering off-loop on first access."""
        if self._cached_image is None:
            await self.async_refresh_image()
        return None if self._cached_image is None else self._cached_image.content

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
    if entities:
        await asyncio.gather(*(entity.async_refresh_image(hass=hass) for entity in entities))
    async_add_entities(entities)
