"""Tests for the composited vehicle status image."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from vwlib.car_image import (
    car_status_summary,
    detect_model,
    render_car_svg,
    select_layers,
)
from vwlib.models import VehicleState

APP_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "ha_meu_vw"
ASSETS_DIR = APP_DIR / "car_assets"
FIXTURE = Path(__file__).parent / "fixtures" / "sample_telemetry.json"


def _state(**overrides) -> VehicleState:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data.update(overrides)
    return VehicleState.from_dict(data)


def test_model_detection() -> None:
    assert detect_model("Novo Nivus Highline") == "nivus"
    assert detect_model("", "T-Cross Highline") == "tcross"
    assert detect_model("Taos Comfortline") == "taos"
    assert detect_model("Novo Tera") == "tera"
    assert detect_model("Virtus GTS") == "virtus"
    assert detect_model("Jetta GLI") == "jetta"
    assert detect_model("Mock Vehicle", "Unknown Model") == "nivus"
    assert detect_model(None) == "nivus"


def test_select_layers_closed_and_special_cases() -> None:
    closed = _state(
        doors_open={
            "frontLeft": False,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
            "trunk": False,
            "hood": False,
        },
        windows_open={
            "frontLeft": False,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
        },
    )
    assert select_layers(closed) == (
        "base",
        "front_left_c",
        "front_right_c",
        "rear_left_c",
        "rear_right_c",
    )

    door_open = _state(
        doors_open={
            "frontLeft": True,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
            "trunk": False,
            "hood": False,
        },
        windows_open={
            "frontLeft": False,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
        },
    )
    assert select_layers(door_open) == (
        "base",
        "front_left",
        "front_right_c",
        "rear_left_c",
        "rear_right_c",
    )

    window_open = _state(
        doors_open={
            "frontLeft": False,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
            "trunk": True,
            "hood": True,
        },
        windows_open={
            "frontLeft": False,
            "frontRight": True,
            "rearLeft": False,
            "rearRight": False,
        },
    )
    assert select_layers(window_open) == (
        "base",
        "front_left_c",
        "front_right_c",
        "front_right_c_ow",
        "rear_left_c",
        "rear_right_c",
        "trunk",
        "bonnet",
    )


def test_render_svg_embeds_only_selected_layers() -> None:
    closed = _state()
    svg = render_car_svg(closed, assets_dir=ASSETS_DIR)
    text = svg.decode("utf-8")
    assert text.startswith("<svg ")
    assert 'viewBox="0 0 573 640"' in text
    assert text.count("<image ") == 5
    assert "data:image/webp;base64," in text
    assert text.endswith("</svg>")

    open_all = _state(
        doors_open={
            "frontLeft": True,
            "frontRight": True,
            "rearLeft": True,
            "rearRight": True,
            "trunk": True,
            "hood": True,
        },
        windows_open={
            "frontLeft": False,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
        },
    )
    svg_open = render_car_svg(open_all, assets_dir=ASSETS_DIR).decode("utf-8")
    # base + four open doors + trunk + bonnet
    assert svg_open.count("<image ") == 7
    assert svg_open != text

    window = _state(
        doors_open={
            "frontLeft": False,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
            "trunk": False,
            "hood": False,
        },
        windows_open={
            "frontLeft": True,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
        },
        vehicle_details={"model_name": "T-Cross Highline"},
    )
    svg_tcross = render_car_svg(window, assets_dir=ASSETS_DIR).decode("utf-8")
    assert 'viewBox="0 0 640 558"' in svg_tcross
    assert svg_tcross.count("<image ") == 6  # base + closed/open-window pair + 3 closed


def test_status_summary_attributes() -> None:
    state = _state(
        doors_locked=False,
        doors_open={
            "frontLeft": True,
            "frontRight": False,
            "rearLeft": False,
            "rearRight": False,
            "trunk": True,
            "hood": False,
        },
        windows_open={
            "frontLeft": False,
            "frontRight": True,
            "rearLeft": False,
            "rearRight": False,
        },
    )
    summary = car_status_summary(state)
    assert summary["doors_locked"] is False
    assert summary["open_doors"] == ["frontLeft"]
    assert summary["open_windows"] == ["frontRight"]
    assert summary["trunk_open"] is True
    assert summary["hood_open"] is False
    assert summary["any_open"] is True
    assert summary["doors_open"]["trunk"] is True


@pytest.mark.parametrize(
    "model",
    ["nivus", "tcross", "taos", "tera", "virtus", "jetta"],
)
def test_every_bundled_model_has_core_layers(model: str) -> None:
    manifest = json.loads((ASSETS_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert model in manifest
    assert manifest[model]["width"] > 0
    assert manifest[model]["height"] > 0
    for layer in (
        "base",
        "front_left",
        "front_left_c",
        "front_left_c_ow",
        "front_right",
        "front_right_c",
        "front_right_c_ow",
        "rear_left",
        "rear_left_c",
        "rear_left_c_ow",
        "rear_right",
        "rear_right_c",
        "rear_right_c_ow",
        "trunk",
        "bonnet",
    ):
        assert (ASSETS_DIR / model / f"{layer}.webp").is_file(), (model, layer)
