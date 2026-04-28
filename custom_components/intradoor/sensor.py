"""Observability sensors: last ring timestamp, last door, ring count today."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from ._lib import IncomingRing
from .const import DOMAIN, SIGNAL_RING
from .coordinator import IntratoneCoordinator

LOG = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coord: IntratoneCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            IntradoorLastRingSensor(coord, entry),
            IntradoorLastDoorSensor(coord, entry),
            IntradoorRingCountTodaySensor(coord, entry),
        ]
    )


class _BaseRingSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self, coord: IntratoneCoordinator, entry: ConfigEntry, suffix: str
    ) -> None:
        self._coord = coord
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{suffix}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, coord.server_device_id or entry.entry_id)},
        }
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

    @callback
    def _handle_ring(self, ring: IncomingRing) -> None:
        raise NotImplementedError


class IntradoorLastRingSensor(_BaseRingSensor):
    """Timestamp of the most recent doorbell ring."""

    _attr_name = "Last ring"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coord: IntratoneCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coord, entry, "last_ring")
        self._attr_native_value: datetime | None = coord.last_ring_at

    @callback
    def _handle_ring(self, _ring: IncomingRing) -> None:
        self._attr_native_value = self._coord.last_ring_at or dt_util.utcnow()
        self.async_write_ha_state()


class IntradoorLastDoorSensor(_BaseRingSensor):
    """NBPORTE field of the most recent ring (which door rang)."""

    _attr_name = "Last door"

    def __init__(self, coord: IntratoneCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coord, entry, "last_door")
        self._attr_native_value: str | None = (
            coord.last_ring.door_number if coord.last_ring else None
        )

    @callback
    def _handle_ring(self, ring: IncomingRing) -> None:
        self._attr_native_value = ring.door_number or None
        self.async_write_ha_state()


class IntradoorRingCountTodaySensor(_BaseRingSensor, RestoreEntity):
    """Number of rings observed since local midnight. Resets at midnight."""

    _attr_name = "Rings today"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = "rings"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coord: IntratoneCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coord, entry, "ring_count_today")
        self._attr_native_value: int = 0
        self._cancel_midnight: CALLBACK_TYPE | None = None
        self._counted_date: str | None = None  # ISO yyyy-mm-dd

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Restore previous count and the date it represents.
        last = await self.async_get_last_state()
        today = dt_util.now().date().isoformat()
        if last is not None and last.attributes.get("counted_date") == today:
            try:
                self._attr_native_value = int(last.state)
            except (TypeError, ValueError):
                self._attr_native_value = 0
        else:
            self._attr_native_value = 0
        self._counted_date = today
        self._attr_extra_state_attributes = {"counted_date": today}
        # Reset at local midnight.
        self._cancel_midnight = async_track_time_change(
            self.hass, self._reset_at_midnight, hour=0, minute=0, second=0
        )

    async def async_will_remove_from_hass(self) -> None:
        await super().async_will_remove_from_hass()
        if self._cancel_midnight is not None:
            self._cancel_midnight()
            self._cancel_midnight = None

    @callback
    def _handle_ring(self, _ring: IncomingRing) -> None:
        # If a ring spans the midnight cutover and the time-change callback
        # hasn't fired yet, roll over here defensively.
        today = dt_util.now().date().isoformat()
        if self._counted_date != today:
            self._attr_native_value = 0
            self._counted_date = today
        self._attr_native_value = (self._attr_native_value or 0) + 1
        self._attr_extra_state_attributes = {"counted_date": today}
        self.async_write_ha_state()

    @callback
    def _reset_at_midnight(self, _now: datetime) -> None:
        self._attr_native_value = 0
        self._counted_date = dt_util.now().date().isoformat()
        self._attr_extra_state_attributes = {"counted_date": self._counted_date}
        self.async_write_ha_state()
