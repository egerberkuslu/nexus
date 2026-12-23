"""Read the emulation agent's comparison of the requested and the running network."""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

_LISTS = (
    "missing_devices",
    "missing_links",
    "unassociated_stations",
    "unverified_stations",
    "docker_fallback_devices",
)


def parse_setup_report(status_info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Turn a GetEmulationStatus answer into the `setup` part of the active record.

    `status` is complete, incomplete or unknown. An agent which sends no report, or one
    which cannot be read, gives unknown with a warning, never complete.
    """
    metadata = (status_info or {}).get("metadata") or {}
    try:
        return {
            "status": metadata["setup_status"],
            "warnings": json.loads(metadata["setup_warnings"]),
            **{key: json.loads(metadata[key]) for key in _LISTS},
            "wireless_channel": metadata["wireless_channel"],
            "wireless_channel_requested": metadata["wireless_channel_requested"],
            "device_count": status_info.get("device_count"),
            "link_count": status_info.get("link_count"),
        }
    except (KeyError, ValueError):
        return {
            "status": "unknown",
            "warnings": [
                "the emulation agent sent no setup report, missing devices or links cannot be ruled out"
            ],
        }


def start_message(message: str, setup: Dict[str, Any], prefix: str = "Emulation started") -> str:
    """The plain message for a complete setup, otherwise the prefix with the warnings."""
    if not setup["warnings"]:
        return message
    return f"{prefix} with warnings: " + "; ".join(setup["warnings"])
