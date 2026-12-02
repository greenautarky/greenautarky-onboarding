"""Core -> host bridge for the Ethernet choice (Odoo #2226).

The Core container cannot run host commands (it has no ``ga-manage-ethernet``
and no way out). So Core FILES a request in the config directory and the host
(``ga-ethernet-request``, started by a systemd path unit) answers it in a result
file. The host treats the request as untrusted input; the verbs are
``enable``, ``withdraw`` (guarded on the host) and ``check`` (read-only).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from .const import ETHERNET_REQUEST_FILE, ETHERNET_RESULT_FILE

#: Seconds to wait for the host. A withdrawal measures the alternative uplink
#: twice (before and after switching), so it gets the longer allowance.
HOST_TIMEOUT_CHECK_S = 50
HOST_TIMEOUT_WITHDRAW_S = 100
HOST_TIMEOUT_ENABLE_S = 30
_POLL_S = 0.5

# ─── The bridge to the host ─────────────────────────────────────────────────


class HostUnavailable(Exception):
    """The host did not answer (older OS without the bridge, or it is stuck)."""


def _bridge_paths(hass: HomeAssistant) -> tuple[Path, Path]:
    return Path(hass.config.path(ETHERNET_REQUEST_FILE)), Path(
        hass.config.path(ETHERNET_RESULT_FILE)
    )


def _file_request(req: Path, res: Path, payload: dict[str, Any]) -> None:
    """Drop the old answer and file the request atomically (SYNC, executor).

    Atomic because the host reacts to the file APPEARING: it must never read a
    half-written document.
    """
    req.parent.mkdir(parents=True, exist_ok=True)
    res.unlink(missing_ok=True)
    tmp = req.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, req)


def _read_result(res: Path, req_id: str) -> dict[str, Any] | None:
    try:
        doc = json.loads(res.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(doc, dict) and doc.get("id") == req_id:
        result = doc.get("result")
        return result if isinstance(result, dict) else {}
    return None


async def async_host_request(
    hass: HomeAssistant, action: str, timeout_s: float | None = None
) -> dict[str, Any]:
    """Ask the host to ``enable`` | ``withdraw`` | ``check``; return its answer.

    Raises :class:`HostUnavailable` when no answer carrying THIS request's id
    arrives in time. One request at a time.
    """
    if action not in ("enable", "withdraw", "check"):
        raise ValueError(action)
    if timeout_s is None:
        timeout_s = {
            "check": HOST_TIMEOUT_CHECK_S,
            "withdraw": HOST_TIMEOUT_WITHDRAW_S,
            "enable": HOST_TIMEOUT_ENABLE_S,
        }[action]
    lock: asyncio.Lock = hass.data.setdefault("_ga_ethernet_lock", asyncio.Lock())
    req, res = _bridge_paths(hass)
    async with lock:
        req_id = secrets.token_hex(8)
        await hass.async_add_executor_job(
            _file_request, req, res, {"id": req_id, "action": action}
        )
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            answer = await hass.async_add_executor_job(_read_result, res, req_id)
            if answer is not None:
                return answer
            await asyncio.sleep(_POLL_S)
        # Nobody took it. Do not leave a request around that could fire later,
        # long after the resident has given up on it.
        await hass.async_add_executor_job(lambda: req.unlink(missing_ok=True))
        raise HostUnavailable(f"no answer to {action!r} within {timeout_s} s")
