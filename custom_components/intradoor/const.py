"""Constants for the Intradoor integration."""

from __future__ import annotations

DOMAIN = "intradoor"

# Storage
STORAGE_VERSION = 1
STORAGE_KEY_FMT = "intradoor.{entry_id}"
STORE_FCM_CREDS = "fcm_credentials"
STORE_JWT = "jwt"
STORE_SERVER_DEVICE_ID = "server_device_id"

# Dispatcher signal: an IncomingRing arrived for the given config entry.
SIGNAL_RING = "intradoor_ring_{entry_id}"

# Config / options keys
CONF_PHONE = "phone"
CONF_INDICATIF = "indicatif"
CONF_FINGERPRINT = "fingerprint"
CONF_AUTO_OPEN_DEFAULT = "auto_open_default"
CONF_RING_PULSE_SECONDS = "ring_pulse_seconds"

# Defaults
DEFAULT_INDICATIF = "33"
DEFAULT_RING_PULSE_SECONDS = 6
RING_BUTTON_WINDOW_SECONDS = 60  # how long after a ring the open-door button stays usable

# FCM listener supervision
FCM_BACKOFF_INITIAL = 1
FCM_BACKOFF_MAX = 300

# HA event fired on every ring (decoupled from entities, useful for automations)
EVENT_RING = "intradoor_ring"

# Service
SERVICE_OPEN_DOOR = "open_door"
ATTR_CODE = "code"
