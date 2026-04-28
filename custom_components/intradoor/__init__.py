"""The Intratone integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import ATTR_CODE, DOMAIN, SERVICE_OPEN_DOOR, SERVICE_SIMULATE_RING
from .coordinator import IntratoneCoordinator

LOG = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
]

OPEN_DOOR_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("entry_id"): str,
        vol.Optional(ATTR_CODE): str,
    }
)

SIMULATE_RING_SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional("entry_id"): str,
        vol.Optional("sip_user", default="SIM"): str,
        vol.Optional("sip_host", default="0.0.0.0"): str,
        vol.Optional("codes", default="*"): str,
        vol.Optional("nbcodes", default=1): vol.All(int, vol.Range(min=1, max=10)),
        vol.Optional("door_number", default="0"): str,
    }
)


def _resolve_coordinator(
    hass: HomeAssistant, entry_id: str | None
) -> IntratoneCoordinator:
    """Pick the right coordinator for a service call (entry_id or singleton)."""
    coords: dict[str, IntratoneCoordinator] = hass.data.get(DOMAIN, {})
    if entry_id:
        coord = coords.get(entry_id)
        if coord is None:
            raise HomeAssistantError(f"Unknown entry_id: {entry_id}")
        return coord
    if len(coords) == 1:
        return next(iter(coords.values()))
    raise HomeAssistantError(
        "Multiple Intradoor accounts configured; pass entry_id to the service"
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Intratone from a config entry."""
    coordinator = IntratoneCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_start()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    # Register the device once so all entities can attach to it.
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, coordinator.server_device_id or entry.entry_id)},
        manufacturer="Cogelec",
        name=entry.title,
        model="Intratone Intercom",
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    if not hass.services.has_service(DOMAIN, SERVICE_OPEN_DOOR):
        async def _open_door(call: ServiceCall) -> None:
            coord = _resolve_coordinator(hass, call.data.get("entry_id"))
            await coord.async_open_door(call.data.get(ATTR_CODE))

        hass.services.async_register(
            DOMAIN, SERVICE_OPEN_DOOR, _open_door, schema=OPEN_DOOR_SERVICE_SCHEMA
        )

    if not hass.services.has_service(DOMAIN, SERVICE_SIMULATE_RING):
        async def _simulate_ring(call: ServiceCall) -> None:
            coord = _resolve_coordinator(hass, call.data.get("entry_id"))
            await coord.async_simulate_ring(
                sip_user=call.data["sip_user"],
                sip_host=call.data["sip_host"],
                codes=call.data["codes"],
                nbcodes=call.data["nbcodes"],
                door_number=call.data["door_number"],
            )

        hass.services.async_register(
            DOMAIN,
            SERVICE_SIMULATE_RING,
            _simulate_ring,
            schema=SIMULATE_RING_SERVICE_SCHEMA,
        )

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    coordinator: IntratoneCoordinator | None = hass.data.get(DOMAIN, {}).pop(
        entry.entry_id, None
    )
    if coordinator is not None:
        await coordinator.async_stop()

    # Remove the services if this was the last entry.
    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, SERVICE_OPEN_DOOR)
        hass.services.async_remove(DOMAIN, SERVICE_SIMULATE_RING)
        hass.data.pop(DOMAIN, None)

    return unloaded
