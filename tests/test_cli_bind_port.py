"""``ollabridge start --port N`` must make N the gateway's own PORT.

The cloud bridge calls the gateway at 127.0.0.1:{settings.PORT}; on any port
but the default it used to publish no models and fail relayed chats.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ollabridge.cli.main import apply_bind_port
from ollabridge.core.settings import settings


def test_bind_port_becomes_the_gateway_port(monkeypatch):
    monkeypatch.setattr(settings, "PORT", 11435)
    monkeypatch.delenv("PORT", raising=False)
    apply_bind_port(18123)
    assert settings.PORT == 18123
    assert os.environ["PORT"] == "18123"  # reload and worker processes see it too
