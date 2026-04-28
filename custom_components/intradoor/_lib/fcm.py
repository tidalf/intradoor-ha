"""
FCM doorbell push receiver for Cogelec / Intratone, refactored for HA.

Differences from the standalone CLI version (python/intratone_fcm.py):
- `listen_forever` takes an async `credentials_updated` callback instead
  of writing to a file path. The HA coordinator uses this to persist FCM
  credentials in HA's Store.
- `listen_forever` takes an optional `stop_event: asyncio.Event` for
  clean cancellation; when set, the listener tears down the FCM client
  and returns.
- `get_fcm_token()` is split out so the config flow can mint a token
  during onboarding without spawning a long-lived listener.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from firebase_messaging import FcmPushClient, FcmPushClientConfig, FcmRegisterConfig

LOG = logging.getLogger("intradoor.fcm")

# Pulled from apk_res/res/values/strings.xml of the decompiled APK.
FIREBASE_PROJECT_ID = "android-ipvideo-studio"
FIREBASE_APP_ID = "1:676502914290:android:5393f05ec7f22bd6"
FIREBASE_API_KEY = "AIzaSyB7RtCyt6LZWMruWKj7Z_9Ii7_VAIVdSKU"
FIREBASE_SENDER_ID = "676502914290"
ANDROID_PACKAGE = "com.cogelec.notificationpush"
APP_VERSION_FOR_FCM = "4.6.3"


def _fcm_config() -> FcmRegisterConfig:
    return FcmRegisterConfig(
        project_id=FIREBASE_PROJECT_ID,
        app_id=FIREBASE_APP_ID,
        api_key=FIREBASE_API_KEY,
        messaging_sender_id=FIREBASE_SENDER_ID,
        bundle_id=ANDROID_PACKAGE,
        chrome_id=ANDROID_PACKAGE,
        chrome_version=APP_VERSION_FOR_FCM,
    )


@dataclass
class IncomingRing:
    call_id: str
    sip_user: str
    sip_host: str
    door_number: str
    codes: str       # comma-separated open-door codes (or single code)
    nbcodes: int     # how many codes are offered; if 1 the app sends it directly
    sip_login: str   # SIP digest username (LOGIN in the FCM push)
    sip_pass: str    # SIP digest password (PASS in the FCM push)
    raw: dict

    @classmethod
    def from_fcm(cls, payload: dict) -> "IncomingRing | None":
        """Replicates FirebaseMessaging.detectNotificationTypeFromData + launchCall."""
        data = payload.get("data") or payload
        is_call = (data.get("call_id") and data.get("message")) or data.get("TYPE") == "24"
        if not is_call:
            return None
        sip_host = data.get("domain_sip") or data.get("ip_adress") or ""
        sip_user = data.get("LOGIN_TO_CALL") or ""
        if not (sip_host and sip_user):
            LOG.warning("Ring push missing SIP target: %s", data)
            return None
        try:
            nbcodes = int(data.get("nbcodes") or "0")
        except ValueError:
            nbcodes = 0
        return cls(
            call_id=data.get("call_id") or data.get("NOTIFICATION_UUID", ""),
            sip_user=sip_user,
            sip_host=sip_host,
            door_number=data.get("NBPORTE", ""),
            codes=data.get("codes", ""),
            nbcodes=nbcodes,
            sip_login=data.get("LOGIN", ""),
            sip_pass=data.get("PASS", ""),
            raw=data,
        )

    @property
    def first_code(self) -> str:
        return self.codes.split(",")[0].strip() if self.codes else ""


RingHandler = Callable[[IncomingRing], Awaitable[None]]
CredsCallback = Callable[[dict], Awaitable[None]]
StateCallback = Callable[[bool], Awaitable[None]]


async def get_fcm_token(credentials: dict | None = None) -> tuple[str, dict]:
    """Mint or refresh an FCM token without starting a long-lived listener.

    Used by the config flow during initial onboarding. Returns
    (token, credentials_dict). Caller is responsible for persisting the
    credentials.
    """
    holder: dict = dict(credentials) if credentials else {}

    def remember(c: dict) -> None:
        holder.clear()
        holder.update(c)

    client = FcmPushClient(
        callback=lambda *_a, **_k: None,
        fcm_config=_fcm_config(),
        credentials=credentials,
        credentials_updated_callback=remember,
        config=FcmPushClientConfig(log_debug_verbose=False),
    )
    token = await client.checkin_or_register()
    if not holder and getattr(client, "credentials", None):
        holder.update(client.credentials)
    return token, holder


async def listen_forever(
    on_ring: RingHandler,
    credentials: dict | None = None,
    credentials_updated: CredsCallback | None = None,
    stop_event: asyncio.Event | None = None,
    on_state_change: StateCallback | None = None,
) -> None:
    """Open the FCM channel and dispatch each ring to `on_ring`.

    Args:
        on_ring: async coroutine called for every doorbell push.
        credentials: previously-persisted FCM credentials (None on first run).
        credentials_updated: optional async callback invoked when the
            firebase-messaging library rotates the credentials. The HA
            coordinator passes a callback that writes to Store; the CLI
            register flow can use it to persist to disk.
        stop_event: when set, the listener cleanly shuts down. If None,
            the listener runs until cancelled.
        on_state_change: optional async callback fired with True after the
            FCM client successfully starts and False when it stops or
            crashes. Used by the HA coordinator to drive a connectivity
            sensor.
    """
    loop = asyncio.get_running_loop()

    def on_message(notification, _persistent_id=None, _context=None) -> None:
        # firebase-messaging callback runs on a worker thread.
        if isinstance(notification, (bytes, bytearray)):
            notification = notification.decode("utf-8", "replace")
        if isinstance(notification, str):
            try:
                notification = json.loads(notification)
            except json.JSONDecodeError:
                LOG.warning("non-JSON push: %r", notification)
                return
        LOG.debug("FCM push received: %s", notification)
        ring = IncomingRing.from_fcm(notification)
        if ring is None:
            return
        asyncio.run_coroutine_threadsafe(on_ring(ring), loop)

    def on_creds_update(c: dict) -> None:
        # firebase-messaging calls this on its own thread; bounce to loop.
        if credentials_updated is None:
            return
        asyncio.run_coroutine_threadsafe(credentials_updated(c), loop)

    client = FcmPushClient(
        callback=on_message,
        fcm_config=_fcm_config(),
        credentials=credentials,
        credentials_updated_callback=on_creds_update,
        config=FcmPushClientConfig(log_debug_verbose=False),
    )

    fcm_token = await client.checkin_or_register()
    LOG.info("FCM token acquired (%d chars)", len(fcm_token))
    await client.start()
    if on_state_change is not None:
        try:
            await on_state_change(True)
        except Exception:  # noqa: BLE001
            LOG.debug("on_state_change(True) raised", exc_info=True)
    try:
        if stop_event is None:
            stop_event = asyncio.Event()
        await stop_event.wait()
    finally:
        if on_state_change is not None:
            try:
                await on_state_change(False)
            except Exception:  # noqa: BLE001
                LOG.debug("on_state_change(False) raised", exc_info=True)
        try:
            await client.stop()
        except Exception:  # noqa: BLE001
            LOG.debug("FCM client.stop() raised", exc_info=True)
