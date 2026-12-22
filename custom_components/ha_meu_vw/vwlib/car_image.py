"""Render the Meu VW-style top-down vehicle status image as SVG.

The official Meu VW app ships per-model transparent PNG layers for its
connected-car card (base car with door cut-outs, closed doors, open doors,
open-window highlights, trunk lid, bonnet).  The integration bundles compact
WebP copies of those layers and composes the right subset for the current
``VehicleState`` into a self-contained SVG (base64 data URIs), so no image
library or network access is needed at runtime.
"""

from __future__ import annotations

import base64
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .models import VehicleState

DOOR_LAYERS: tuple[tuple[str, str], ...] = (
    ("frontLeft", "front_left"),
    ("frontRight", "front_right"),
    ("rearLeft", "rear_left"),
    ("rearRight", "rear_right"),
)

MODEL_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tcross", ("t-cross", "tcross", "t cross")),
    ("taos", ("taos",)),
    ("tera", ("tera",)),
    ("virtus", ("virtus",)),
    ("jetta", ("jetta", "vento")),
    ("nivus", ("nivus",)),
)
DEFAULT_MODEL = "nivus"


def detect_model(*model_texts: str | None) -> str:
    """Pick the bundled car asset set from model/version text."""
    for text in model_texts:
        if not text:
            continue
        lowered = str(text).lower()
        for model, keywords in MODEL_KEYWORDS:
            if any(keyword in lowered for keyword in keywords):
                return model
    return DEFAULT_MODEL


def select_layers(state: VehicleState) -> tuple[str, ...]:
    """Return the ordered layer names that represent *state*.

    Door logic mirrors the app's visual grammar:
    * door open -> open-door layer (red swung-out door)
    * door closed + window open -> closed-door layer + red window highlight
    * door closed + window closed -> closed-door layer (adds mirror/panel)

    Trunk and bonnet layers are added when ``doors_open.trunk`` / ``.hood`` is
    true. Unsupported/unknown keys are ignored.
    """
    doors = state.doors_open
    windows = state.windows_open
    layers: list[str] = ["base"]
    for state_key, asset in DOOR_LAYERS:
        if doors.get(state_key) is True:
            layers.append(asset)
        elif windows.get(state_key) is True:
            layers.append(f"{asset}_c")
            layers.append(f"{asset}_c_ow")
        else:
            layers.append(f"{asset}_c")
    if doors.get("trunk") is True:
        layers.append("trunk")
    if doors.get("hood") is True:
        layers.append("bonnet")
    return tuple(layers)


def car_status_summary(state: VehicleState) -> dict[str, Any]:
    """Plain-data status summary exposed as image entity attributes."""
    doors = {key: bool(value) for key, value in state.doors_open.items()}
    windows = {key: bool(value) for key, value in state.windows_open.items()}
    open_doors = sorted(
        key for key, value in doors.items() if value and key not in ("trunk", "hood")
    )
    open_windows = sorted(key for key, value in windows.items() if value)
    return {
        "doors_locked": state.doors_locked,
        "doors_open": doors,
        "windows_open": windows,
        "door_locks": {key: bool(value) for key, value in state.door_locks.items()},
        "open_doors": open_doors,
        "open_windows": open_windows,
        "trunk_open": bool(doors.get("trunk")),
        "hood_open": bool(doors.get("hood")),
        "any_open": bool(open_doors or open_windows or doors.get("trunk") or doors.get("hood")),
    }


@lru_cache(maxsize=32)
def load_manifest(assets_dir: str) -> dict[str, Any]:
    """Load and cache the bundled asset manifest."""
    path = Path(assets_dir) / "manifest.json"
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("car asset manifest must be an object")
    return data


@lru_cache(maxsize=512)
def _layer_data_uri(path: str) -> str | None:
    file_path = Path(path)
    if not file_path.is_file():
        return None
    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return f"data:image/webp;base64,{encoded}"


def render_car_svg(
    state: VehicleState,
    *,
    model_text: str | None = None,
    assets_dir: str | Path,
) -> bytes:
    """Compose the current status layers into a self-contained SVG document."""
    assets = Path(assets_dir)
    model = detect_model(
        model_text,
        str(state.vehicle_details.get("model_name") or ""),
    )
    manifest = load_manifest(str(assets))
    model_meta = manifest.get(model)
    if not isinstance(model_meta, dict):
        model = DEFAULT_MODEL
        model_meta = manifest.get(model, {})
    width = int(model_meta.get("width") or 573)
    height = int(model_meta.get("height") or 640)
    model_dir = assets / model
    images: list[str] = []
    for layer in select_layers(state):
        uri = _layer_data_uri(str(model_dir / f"{layer}.webp"))
        if uri is None:
            continue
        images.append(f'<image x="0" y="0" width="{width}" height="{height}" href="{uri}"/>')
    title = f"{model} status"
    body = "".join(images)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{title}">'
        f"<title>{title}</title>{body}</svg>"
    )
    return svg.encode("utf-8")
