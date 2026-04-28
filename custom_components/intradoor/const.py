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
# Dispatcher signal: FCM listener connection state changed (bool payload).
SIGNAL_FCM_STATE = "intradoor_fcm_state_{entry_id}"

# Config / options keys
CONF_PHONE = "phone"
CONF_INDICATIF = "indicatif"
CONF_FINGERPRINT = "fingerprint"
CONF_AUTO_OPEN_DEFAULT = "auto_open_default"
CONF_RING_PULSE_SECONDS = "ring_pulse_seconds"

# Voice-mode options: on each ring, take the SIP audio call, beep, record N
# seconds, save WAV, then open the door. All off by default.
CONF_VOICE_MODE_ENABLED = "voice_mode_enabled"
CONF_VOICE_RECORD_SECONDS = "voice_record_seconds"

# Defaults
DEFAULT_INDICATIF = "33"
DEFAULT_RING_PULSE_SECONDS = 6
RING_BUTTON_WINDOW_SECONDS = 60  # how long after a ring the open-door button stays usable
DEFAULT_VOICE_RECORD_SECONDS = 5

# FCM listener supervision
FCM_BACKOFF_INITIAL = 1
FCM_BACKOFF_MAX = 300

# HA event fired on every ring (decoupled from entities, useful for automations)
EVENT_RING = "intradoor_ring"
# HA event fired after each voice-mode recording, carrying the WAV path so
# users can wire MQTT/STT/automations downstream.
EVENT_VOICE_RECORDED = "intradoor_voice_recorded"

# Subdir under hass.config.config_dir where voice-mode WAV captures land.
VOICE_RECORDINGS_DIR = "intradoor/voice"

# Services
SERVICE_OPEN_DOOR = "open_door"
SERVICE_SIMULATE_RING = "simulate_ring"
ATTR_CODE = "code"
