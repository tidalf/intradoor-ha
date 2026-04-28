"""Ringing binary_sensor — pulses ON for ring_pulse_seconds on every push."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from ._lib import IncomingRing
from .const import (
    CONF_RING_PULSE_SECONDS,
    DEFAULT_RING_PULSE_SECONDS,
    DOMAIN,
    SIGNAL_FCM_STATE,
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
    async_add_entities(
        [
            IntratoneRingingBinarySensor(coordinator, entry),
            IntradoorFcmConnectedSensor(coordinator, entry),
        ]
    )


class IntratoneRingingBinarySensor(BinarySensorEntity):
    """ON briefly whenever an FCM doorbell push arrives."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _attr_should_poll = False
    _attr_name = "Ringing"

    def __init__(
        self, coordinator: IntratoneCoordinator, entry: ConfigEntry
    ) -> None:
        self._coordinator = coordinator
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_ringing"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.server_device_id or entry.entry_id)},
        }
        self._attr_is_on = False
        self._attr_extra_state_attributes: dict[str, Any] = {}
        self._cancel_pulse_end: CALLBACK_TYPE | None = None
        self._cancel_signal: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        self._cancel_signal = async_dispatcher_connect(
            self.hass,
            SIGNAL_RING.format(entry_id=self._entry.entry_id),
            self._handle_ring,
        )

    async def async_will_remove_from_hass(self) -> None:
        if self._cancel_signal is not None:
            self._cancel_signal()
            self._cancel_signal = None
        if self._cancel_pulse_end is not None:
            self._cancel_pulse_end()
            self._cancel_pulse_end = None

    @callback
    def _handle_ring(self, ring: IncomingRing) -> None:
        # Cancel any in-flight pulse-end so back-to-back rings extend.
        if self._cancel_pulse_end is not None:
            self._cancel_pulse_end()

        self._attr_is_on = True
        self._attr_extra_state_attributes = {
            "call_id": ring.call_id,
            "door_number": ring.door_number,
            "codes": ring.codes,
            "nbcodes": ring.nbcodes,
            "sip_host": ring.sip_host,
        }
        self.async_write_ha_state()

        pulse = self._entry.options.get(
            CONF_RING_PULSE_SECONDS, DEFAULT_RING_PULSE_SECONDS
        )
        self._cancel_pulse_end = async_call_later(
            self.hass, pulse, self._end_pulse
        )

    @callback
    def _end_pulse(self, _now) -> None:
        self._attr_is_on = False
        self._cancel_pulse_end = None
        self.async_write_ha_state()


class IntradoorFcmConnectedSensor(BinarySensorEntity):
    """Mirrors the FCM listener connection state for diagnostics."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_should_poll = False
    _attr_name = "FCM connected"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: IntratoneCoordinator, entry: ConfigEntry
    ) -> None:
        self._coordinator = coordinator
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_fcm_connected"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coordinator.server_device_id or entry.entry_id)},
        }
        self._attr_is_on = coordinator.fcm_connected
        self._cancel_signal: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        self._cancel_signal = async_dispatcher_connect(
            self.hass,
            SIGNAL_FCM_STATE.format(entry_id=self._entry.entry_id),
            self._handle_state,
        )
        # Sync to current state in case we missed a dispatch before added.
        self._attr_is_on = self._coordinator.fcm_connected

    async def async_will_remove_from_hass(self) -> None:
        if self._cancel_signal is not None:
            self._cancel_signal()
            self._cancel_signal = None

    @callback
    def _handle_state(self, connected: bool) -> None:
        self._attr_is_on = connected
        self.async_write_ha_state()
