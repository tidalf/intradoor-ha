"""Diagnostics for the Intratone integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_FINGERPRINT, CONF_PHONE, DOMAIN
from .coordinator import IntratoneCoordinator

REDACT = {CONF_PHONE, "fcm_token", "device_id", "wonderpush_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: IntratoneCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )

    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), REDACT),
            "options": dict(entry.options),
        },
        "coordinator": coordinator.diagnostics() if coordinator else None,
        "fingerprint": async_redact_data(
            entry.data.get(CONF_FINGERPRINT, {}), REDACT
        ),
    }
