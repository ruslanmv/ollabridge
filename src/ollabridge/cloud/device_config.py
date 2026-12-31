from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from ollabridge.core.settings import settings

# Backwards-compatible constant; prefer _default_path(), which honors the
# OLLABRIDGE_HOME override at call time.
DEFAULT_CLOUD_DEVICE_PATH: Path = settings.DATA_DIR / "cloud_device.json"


def _default_path() -> Path:
    home = os.environ.get("OLLABRIDGE_HOME", "").strip()
    if home:
        return Path(home).expanduser() / "cloud_device.json"
    return DEFAULT_CLOUD_DEVICE_PATH


@dataclass(frozen=True)
class CloudDeviceCredentials:
    cloud_url: str
    device_id: str
    device_token: str


def load_cloud_device_credentials(
    path: Path | None = None,
) -> CloudDeviceCredentials | None:
    p = path or _default_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        cloud_url = (data.get("cloud_url") or "").strip()
        device_id = (data.get("device_id") or "").strip()
        device_token = (data.get("device_token") or "").strip()
        if not (cloud_url and device_id and device_token):
            return None
        return CloudDeviceCredentials(
            cloud_url=cloud_url, device_id=device_id, device_token=device_token
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def save_cloud_device_credentials(
    creds: CloudDeviceCredentials, path: Path | None = None
) -> Path:
    p = path or _default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "cloud_url": creds.cloud_url,
                "device_id": creds.device_id,
                "device_token": creds.device_token,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    # Best-effort: tighten permissions on unix
    try:
        p.chmod(0o600)
    except OSError:
        pass
    return p
