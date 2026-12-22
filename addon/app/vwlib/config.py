"""Credential/config object shared by the integration and the add-on."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ClientConfig:
    """Minimal credentials/options needed to build a live or mock client."""

    username: str = ""
    password: str = field(default="", repr=False)
    vin: str = ""
    region: str = "BR"
    mock: bool = False
    session_token: str = field(default="", repr=False)
    client_secret: str = field(default="", repr=False)
    spin: str = field(default="", repr=False)
    enable_trips: bool = True
    timeout: float = 30.0
    data_dir: str | Path | None = field(default=None, repr=False)
