"""Runtime names of WiFi stations.

The orchestrator image and the emulation image are built separately, so each carries a
copy of this file; tests/unit/test_station_names.py fails when the copies differ.
"""

import hashlib

# mn-wifi calls the radio of a station `<name>-wlan0` and Linux allows 15 characters
# (IFNAMSIZ). With a longer name the rename fails silently and the station never associates.
STATION_NAME_MAX_LEN = 15 - len("-wlan0")


def station_runtime_name(name: str, seed: str) -> str:
    """Return `name` if its interface name fits, else a short name derived from `seed`."""
    if name and len(name) <= STATION_NAME_MAX_LEN:
        return name
    return "w" + hashlib.sha1(seed.encode()).hexdigest()[: STATION_NAME_MAX_LEN - 1]
