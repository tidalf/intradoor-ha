"""Open-door button — pressable while a recent ring is still routable."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from ._lib import IncomingRing
from .const import (
    DOMAIN,
    RING_BUTTON_WINDOW_SECONDS,
    SIGNAL_RING,
)
from .coordinator import IntratoneCoordinator

LOG = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IntratoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([IntratoneOpenDoorButton(coordinator, entry)])


class IntratoneOpenDoorButton(ButtonEntity):
    """Button that opens the door using the most recent ring's SIP target."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_name = "Open door"
    _attr_icon = "mdi:lock-open"

    def __init__(
        self, coordinator: IntratoneCoordinator, entry: ConfigEntry
    ) -> None:
        self._coordinator = coordinator
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_open_door"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.server_device_id or entry.entry_id)},
        }
        self._cancel_signal: CALLBACK_TYPE | None = None
        self._cancel_window: CALLBACK_TYPE | None = None

    @property
    def available(self) -> bool:
        return self._coordinator.ring_window_open()

    async def async_added_to_hass(self) -> None:
        self._cancel_signal = async_dispatcher_connect(
            self.hass,
            SIGNAL_RING.format(entry_id=self._entry.entry_id),
            self._on_ring,
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._cancel_signal is not None:
            self._cancel_signal()
            self._cancel_signal = None
        if self._cancel_window is not None:
            self._cancel_window()
            self._cancel_window = None

    @callback
    def _on_ring(self, _ring: IncomingRing) -> None:
        # Make available now, schedule a state-write when the window
        # closes so the UI reflects the unavailability.
        self.async_write_ha_state()
        if self._cancel_window is not None:
            self._cancel_window()
        self._cancel_window = async_call_later(
            self.hass,
            RING_BUTTON_WINDOW_SECONDS,
            self._on_window_close,
        )

    @callback
    def _on_window_close(self, _now) -> None:
        self._cancel_window = None
        self.async_write_ha_state()

    async def async_press(self) -> None:
        await self._coordinator.async_open_door()
