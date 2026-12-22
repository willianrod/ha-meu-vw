"""Reusable Meu VW (Brazil) API/auth/state library.

Kept inside the integration directory so the HACS package is self-contained.
The add-on vendors an identical copy (see scripts/sync_vwlib.sh) and CI
checks that the two copies stay in sync.
"""

from __future__ import annotations

from .capabilities import Powertrain, VehicleCapabilities, derive_capabilities
from .client import (
    ApiError,
    CommandResult,
    VehicleClient,
    VehicleCommand,
    VehicleInfo,
    VwVehicleClient,
    create_client,
)
from .config import ClientConfig
from .models import StateValidationError, VehicleState

__all__ = [
    "ApiError",
    "ClientConfig",
    "CommandResult",
    "Powertrain",
    "StateValidationError",
    "VehicleCapabilities",
    "VehicleClient",
    "VehicleCommand",
    "VehicleInfo",
    "VehicleState",
    "VwVehicleClient",
    "create_client",
    "derive_capabilities",
]

__version__ = "0.1.0"
