"""Coordinator for the Intratone integration.

Owns the single FCM listener task per ConfigEntry, keeps the JWT and FCM
credentials in HA's Store, exposes a thin async wrapper over the sync
IntratoneClient, and fans ring events out through the dispatcher.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ._lib import (
    DeviceFingerprint,
    IncomingRing,
    IntratoneClient,
    IntratoneError,
    listen_forever,
    open_door,
    place_voice_call,
)
from .const import (
    CONF_FINGERPRINT,
    CONF_INDICATIF,
    CONF_PHONE,
    CONF_VOICE_MODE_ENABLED,
    CONF_VOICE_RECORD_SECONDS,
    DEFAULT_VOICE_RECORD_SECONDS,
    DOMAIN,
    EVENT_RING,
    EVENT_VOICE_RECORDED,
    FCM_BACKOFF_INITIAL,
    FCM_BACKOFF_MAX,
    RING_BUTTON_WINDOW_SECONDS,
    SIGNAL_FCM_STATE,
    SIGNAL_RING,
    STORAGE_KEY_FMT,
    STORAGE_VERSION,
    STORE_FCM_CREDS,
    STORE_JWT,
    STORE_SERVER_DEVICE_ID,
    VOICE_RECORDINGS_DIR,
)

LOG = logging.getLogger(__name__)


class IntratoneCoordinator:
    """Owns the FCM listener task and shared state for one ConfigEntry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        # Storage key uses entry.unique_id (= f"{indicatif}{phone}") so it
        # matches the key the config_flow saved to before the entry existed.
        self._store: Store = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_FMT.format(entry_id=entry.unique_id)
        )
        self._stored: dict[str, Any] = {}
        self._client = IntratoneClient()
        self.fingerprint = DeviceFingerprint(**entry.data[CONF_FINGERPRINT])
        self.phone: str = entry.data[CONF_PHONE]
        self.indicatif: str = entry.data[CONF_INDICATIF]

        # Runtime state
        self.auto_open: bool = bool(
            entry.options.get("auto_open_default", False)
        )
        self.last_ring: IncomingRing | None = None
        self.last_ring_at: datetime | None = None
        self.fcm_connected: bool = False

        # Supervision
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task | None = None

    # --- lifecycle --------------------------------------------------------

    async def async_load(self) -> None:
        """Load persisted JWT, FCM credentials, and server-side device id."""
        self._stored = await self._store.async_load() or {}
        self._client.jwt = self._stored.get(STORE_JWT)

    async def async_start(self) -> None:
        """Start the supervised FCM listener as a background task."""
        self._stop_event = asyncio.Event()
        self._task = self.entry.async_create_background_task(
            self.hass, self._run_listener(), f"{DOMAIN}_fcm_{self.entry.entry_id}"
        )

    async def async_stop(self) -> None:
        """Stop the FCM listener cleanly."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            self._task = None

    # --- properties -------------------------------------------------------

    @property
    def server_device_id(self) -> str | None:
        return self._stored.get(STORE_SERVER_DEVICE_ID)

    def ring_window_open(self) -> bool:
        """True if the open-door button can usefully be pressed right now."""
        if self.last_ring_at is None:
            return False
        return (dt_util.utcnow() - self.last_ring_at) < timedelta(
            seconds=RING_BUTTON_WINDOW_SECONDS
        )

    # --- public actions ---------------------------------------------------

    async def async_simulate_ring(
        self,
        *,
        sip_user: str = "SIM",
        sip_host: str = "0.0.0.0",
        codes: str = "*",
        nbcodes: int = 1,
        door_number: str = "0",
    ) -> None:
        """Inject a synthetic ring into the pipeline (for testing automations).

        Fires the same dispatcher signal and HA event as a real FCM push but
        carries `raw["simulated"] = True` so downstream paths (notably the
        voice challenge) can opt out.
        """
        fake = IncomingRing(
            call_id=f"sim-{uuid4().hex[:8]}",
            sip_user=sip_user,
            sip_host=sip_host,
            door_number=door_number,
            codes=codes,
            nbcodes=nbcodes,
            sip_login="",
            sip_pass="",
            raw={"simulated": True},
        )
        LOG.info("simulated ring → %s", fake.call_id)
        await self._on_ring(fake)

    async def async_open_door(
        self,
        code: str | None = None,
        *,
        ring: IncomingRing | None = None,
    ) -> None:
        """Send the SIP MESSAGE that unlocks the door.

        Uses the supplied ring (when called from voice mode after the call
        finishes) or falls back to `self.last_ring` (button / service).
        Raises HomeAssistantError when no recent ring exists (PABX has
        rotated LOGIN_TO_CALL).
        """
        if ring is None:
            if self.last_ring is None or not self.ring_window_open():
                raise HomeAssistantError(
                    "no recent doorbell ring; LOGIN_TO_CALL has expired server-side"
                )
            ring = self.last_ring
        chosen = code or ring.first_code or "*"
        success, line = await self.hass.async_add_executor_job(
            open_door, ring.sip_user, ring.sip_host, chosen
        )
        if success:
            LOG.info("door opened (%s)", line)
        else:
            LOG.warning("door open failed: %s", line)
            raise HomeAssistantError(f"door open failed: {line}")

    # --- API adapter (sync→async) ----------------------------------------

    async def _run_in_executor(self, fn: Callable, *args, **kwargs):
        return await self.hass.async_add_executor_job(
            lambda: fn(*args, **kwargs)
        )

    async def async_inform_call_picked_up(self, call_id: str) -> None:
        """Fire-and-forget /api/calls/{id}/answer. Never raises."""
        if self.server_device_id is None:
            return
        try:
            await self._with_jwt_refresh(
                self._client.inform_call_picked_up, call_id, self.server_device_id
            )
        except Exception:  # noqa: BLE001
            LOG.debug("inform_call_picked_up failed", exc_info=True)

    async def _with_jwt_refresh(self, fn: Callable, *args, **kwargs):
        """Run a sync IntratoneClient method, refreshing JWT once on auth-fail."""
        try:
            return await self._run_in_executor(fn, *args, **kwargs)
        except IntratoneError as err:
            msg = str(err).lower()
            if "auth" not in msg and "401" not in msg and "unauthor" not in msg:
                raise
            LOG.info("JWT looks expired (%s); refreshing via auth_device", err)
            try:
                await self._run_in_executor(
                    self._client.auth_device, self.phone, self.fingerprint.device_id
                )
            except IntratoneError as auth_err:
                raise ConfigEntryAuthFailed(str(auth_err)) from auth_err
            await self._save({STORE_JWT: self._client.jwt})
            return await self._run_in_executor(fn, *args, **kwargs)

    # --- FCM listener supervisor -----------------------------------------

    async def _set_fcm_state(self, connected: bool) -> None:
        if self.fcm_connected == connected:
            return
        self.fcm_connected = connected
        async_dispatcher_send(
            self.hass,
            SIGNAL_FCM_STATE.format(entry_id=self.entry.entry_id),
            connected,
        )

    async def _run_listener(self) -> None:
        backoff = FCM_BACKOFF_INITIAL
        creds = self._stored.get(STORE_FCM_CREDS)
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await listen_forever(
                    on_ring=self._on_ring,
                    credentials=creds,
                    credentials_updated=self._on_creds_update,
                    stop_event=self._stop_event,
                    on_state_change=self._set_fcm_state,
                )
                # Normal exit (stop_event was set).
                return
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                LOG.exception(
                    "FCM listener crashed; reconnect in %ss", backoff
                )
                await self._set_fcm_state(False)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    return  # stop requested while waiting
                except asyncio.TimeoutError:
                    backoff = min(backoff * 2, FCM_BACKOFF_MAX)
                # On reconnect attempt, refresh creds from storage in case
                # they were rotated by another path.
                creds = self._stored.get(STORE_FCM_CREDS, creds)

    # --- callbacks --------------------------------------------------------

    async def _on_ring(self, ring: IncomingRing) -> None:
        """Called from the FCM listener loop on every doorbell push."""
        self.last_ring = ring
        self.last_ring_at = dt_util.utcnow()

        # Fan out to entities first (binary_sensor pulse, button availability).
        async_dispatcher_send(
            self.hass, SIGNAL_RING.format(entry_id=self.entry.entry_id), ring
        )

        # Fire HA event for user automations (redact creds).
        self.hass.bus.async_fire(
            EVENT_RING,
            {
                "entry_id": self.entry.entry_id,
                "call_id": ring.call_id,
                "door_number": ring.door_number,
                "codes": ring.codes,
                "nbcodes": ring.nbcodes,
                "sip_host": ring.sip_host,
            },
        )

        # Best-effort backend ack (never blocks auto-open).
        await self.async_inform_call_picked_up(ring.call_id)

        # Voice mode wins over auto-open when both are configured. Skip for
        # simulated rings since their sip_host is fake.
        if self._voice_mode_enabled() and not ring.raw.get("simulated"):
            self.entry.async_create_background_task(
                self.hass,
                self._run_voice_mode(ring),
                f"{DOMAIN}_voice_{ring.call_id}",
            )
            return

        if self.auto_open:
            try:
                await self.async_open_door(ring=ring)
            except HomeAssistantError as err:
                LOG.warning("auto-open failed: %s", err)

    def _voice_mode_enabled(self) -> bool:
        return bool(self.entry.options.get(CONF_VOICE_MODE_ENABLED, False))

    def _voice_record_seconds(self) -> int:
        return int(
            self.entry.options.get(
                CONF_VOICE_RECORD_SECONDS, DEFAULT_VOICE_RECORD_SECONDS
            )
        )

    async def _run_voice_mode(self, ring: IncomingRing) -> None:
        """Voice mode pipeline: SIP audio call (beep + record) → save WAV →
        fire event → open door.

        Audio capture is best-effort: if the SIP call fails (timeout, codec
        mismatch, …), we log a warning and still open the door so the user
        isn't locked out.
        """
        record_seconds = self._voice_record_seconds()
        wav_path: str | None = None
        wav_size: int | None = None
        try:
            wav_bytes = await self.hass.async_add_executor_job(
                place_voice_call, ring.sip_user, ring.sip_host, record_seconds
            )
            recordings_dir = (
                Path(self.hass.config.config_dir) / VOICE_RECORDINGS_DIR
            )
            target = recordings_dir / f"voice_{ring.call_id}.wav"

            def _persist() -> None:
                recordings_dir.mkdir(parents=True, exist_ok=True)
                target.write_bytes(wav_bytes)

            await self.hass.async_add_executor_job(_persist)
            wav_path = str(target)
            wav_size = len(wav_bytes)
            LOG.info("voice mode: recorded %s (%d bytes)", wav_path, wav_size)
        except Exception as err:  # noqa: BLE001
            LOG.warning("voice mode SIP call failed: %s", err)

        # Always open the door, even if the audio capture failed — the user's
        # intent for voice mode is "record and let in".
        self.hass.bus.async_fire(
            EVENT_VOICE_RECORDED,
            {
                "entry_id": self.entry.entry_id,
                "call_id": ring.call_id,
                "wav_path": wav_path,
                "wav_bytes": wav_size,
                "record_seconds": record_seconds,
                "door_number": ring.door_number,
            },
        )

        try:
            await self.async_open_door(ring=ring)
        except HomeAssistantError as err:
            LOG.warning("voice mode: door open failed: %s", err)

    async def _on_creds_update(self, creds: dict) -> None:
        """firebase-messaging callback when FCM credentials rotate."""
        await self._save({STORE_FCM_CREDS: creds})

    # --- storage helpers --------------------------------------------------

    async def async_save_initial(
        self,
        fcm_creds: dict,
        jwt: str,
        server_device_id: str,
    ) -> None:
        """Called once by the config flow on successful onboarding."""
        await self._save(
            {
                STORE_FCM_CREDS: fcm_creds,
                STORE_JWT: jwt,
                STORE_SERVER_DEVICE_ID: server_device_id,
            }
        )
        self._client.jwt = jwt

    async def _save(self, partial: dict[str, Any]) -> None:
        self._stored.update(partial)
        await self._store.async_save(self._stored)

    # --- diagnostics ------------------------------------------------------

    def diagnostics(self) -> dict[str, Any]:
        return {
            "phone_tail": self.phone[-3:] if self.phone else None,
            "indicatif": self.indicatif,
            "server_device_id": self.server_device_id,
            "auto_open": self.auto_open,
            "fcm_connected": self.fcm_connected,
            "last_ring_at": self.last_ring_at.isoformat()
            if self.last_ring_at
            else None,
            "ring_window_open": self.ring_window_open(),
            "has_jwt": bool(self._client.jwt),
            "has_fcm_creds": bool(self._stored.get(STORE_FCM_CREDS)),
        }
