"""Auto-open switch.

When ON, the coordinator's _on_ring path will call open_door() automatically
on every doorbell push. When OFF, only the binary_sensor pulses and the
button stays armed for manual opens.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import CONF_AUTO_OPEN_DEFAULT, DOMAIN
from .coordinator import IntratoneCoordinator

LOG = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IntratoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([IntratoneAutoOpenSwitch(coordinator, entry)])


class IntratoneAutoOpenSwitch(SwitchEntity, RestoreEntity):
    """Mirror state into coordinator.auto_open."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_name = "Auto open"
    _attr_icon = "mdi:door-open"

    def __init__(
        self, coordinator: IntratoneCoordinator, entry: ConfigEntry
    ) -> None:
        self._coordinator = coordinator
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_auto_open"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.server_device_id or entry.entry_id)},
        }
        self._attr_is_on = bool(
            entry.options.get(CONF_AUTO_OPEN_DEFAULT, False)
        )

    async def async_added_to_hass(self) -> None:
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self._attr_is_on = last.state == STATE_ON
        # Push the resolved value into the coordinator so the listener
        # uses it immediately.
        self._coordinator.auto_open = self._attr_is_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self._coordinator.auto_open = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._attr_is_on = False
        self._coordinator.auto_open = False
        self.async_write_ha_state()
