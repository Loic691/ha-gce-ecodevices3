"""Latest firmware of the EcoDevices 3 that GCE publishes.

The device does not know whether a newer firmware exists: its own web interface
reads, from the browser, the list of files of the GCE download site and compares
the highest ``ED3_Vx.xx.xx.zip`` it finds with the version installed. The same is
done here. It is the only request of the integration that leaves the local
network; nothing about the device or the installation is sent with it.
"""

from __future__ import annotations

import logging
import re
from typing import Final

import aiohttp

_LOGGER = logging.getLogger(__name__)

DOWNLOAD_PAGE: Final = "https://download.gce-electronics.com/"
_FILES_URL: Final = "https://download.gce-electronics.com/dir.php"
_TIMEOUT: Final = aiohttp.ClientTimeout(total=10)
_PACKAGE: Final = re.compile(r"ED3_V(\d+)\.(\d+)\.(\d+)\.zip", re.IGNORECASE)
_VERSION: Final = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def normalized(version: str | None) -> str | None:
    """Return a version as ``1.4.0``, whether written ``1.4.0`` or ``V1.04.00``."""
    found = _VERSION.search(version or "")
    return ".".join(str(int(part)) for part in found.groups()) if found else None


def latest_in(files: str) -> str | None:
    """Return the highest firmware version named in the list of files, if any."""
    versions = [tuple(int(part) for part in found) for found in _PACKAGE.findall(files)]
    return ".".join(str(part) for part in max(versions)) if versions else None


async def async_latest_firmware(session: aiohttp.ClientSession) -> str | None:
    """Return the latest firmware version GCE publishes, ``None`` when it cannot be read."""
    try:
        async with session.get(_FILES_URL, timeout=_TIMEOUT) as response:
            response.raise_for_status()
            latest = latest_in(await response.text(errors="replace"))
    except (aiohttp.ClientError, TimeoutError) as err:
        _LOGGER.debug("The list of firmwares of GCE cannot be read: %s", type(err).__name__)
        return None
    _LOGGER.debug("Latest firmware in the list of GCE: %s", latest)
    return latest
