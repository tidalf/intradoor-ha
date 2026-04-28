"""Config flow for the Intratone integration.

Two-step onboarding:
    user: phone + indicatif → triggers SMS via /api/auth/register
    sms : 4-digit code → /api/auth/validate + /api/auth/device → JWT
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.storage import Store

from ._lib import DeviceFingerprint, IntratoneClient, IntratoneError, get_fcm_token
from .const import (
    CONF_AUTO_OPEN_DEFAULT,
    CONF_FINGERPRINT,
    CONF_INDICATIF,
    CONF_PHONE,
    CONF_RING_PULSE_SECONDS,
    CONF_VOICE_MODE_ENABLED,
    CONF_VOICE_RECORD_SECONDS,
    DEFAULT_INDICATIF,
    DEFAULT_RING_PULSE_SECONDS,
    DEFAULT_VOICE_RECORD_SECONDS,
    DOMAIN,
    STORAGE_KEY_FMT,
    STORAGE_VERSION,
    STORE_FCM_CREDS,
    STORE_JWT,
    STORE_SERVER_DEVICE_ID,
)

LOG = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): str,
        vol.Required(CONF_INDICATIF, default=DEFAULT_INDICATIF): str,
    }
)

SMS_SCHEMA = vol.Schema({vol.Required("code"): str})


def _normalize_phone(raw: str, indicatif: str) -> tuple[str, str]:
    """Strip leading '+', country prefix, and whitespace from a phone number.

    Returns (national_number, indicatif).
    """
    s = raw.strip().replace(" ", "").replace("-", "").replace(".", "")
    if s.startswith("+"):
        s = s[1:]
    # If the user entered the country code in the phone field, peel it off.
    if s.startswith(indicatif):
        s = s[len(indicatif):]
    if s.startswith("0"):
        s = s[1:]  # French national 0
    return s, indicatif


class IntratoneConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Two-step config flow."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            phone, indicatif = _normalize_phone(
                user_input[CONF_PHONE], user_input[CONF_INDICATIF]
            )
            unique_id = f"{indicatif}{phone}"
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            try:
                token, creds = await get_fcm_token()
            except Exception as err:  # noqa: BLE001
                LOG.exception("FCM checkin failed")
                errors["base"] = "fcm_failed"
                return self.async_show_form(
                    step_id="user",
                    data_schema=USER_SCHEMA,
                    errors=errors,
                    description_placeholders={"detail": str(err)},
                )

            fp = DeviceFingerprint(fcm_token=token)
            client = IntratoneClient()
            try:
                resp = await self.hass.async_add_executor_job(
                    client.register_device, phone, fp, indicatif
                )
            except IntratoneError as err:
                LOG.warning("register_device failed: %s", err)
                errors["base"] = "sms_failed"
                return self.async_show_form(
                    step_id="user",
                    data_schema=USER_SCHEMA,
                    errors=errors,
                    description_placeholders={"detail": str(err)},
                )

            data = resp.get("data") or {}
            server_device_id = data.get("id") or fp.device_id

            self._pending = {
                "phone": phone,
                "indicatif": indicatif,
                "fingerprint": asdict(fp),
                "fcm_creds": creds,
                "server_device_id": str(server_device_id),
            }
            return await self.async_step_sms()

        return self.async_show_form(step_id="user", data_schema=USER_SCHEMA, errors=errors)

    async def async_step_sms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            code = user_input["code"].strip()
            phone = self._pending["phone"]
            indicatif = self._pending["indicatif"]
            fp = DeviceFingerprint(**self._pending["fingerprint"])
            client = IntratoneClient()

            try:
                await self.hass.async_add_executor_job(
                    client.validate_sms, code, phone, fp.device_id, indicatif
                )
            except IntratoneError as err:
                LOG.warning("validate_sms failed: %s", err)
                errors["code"] = "invalid_sms_code"
                return self.async_show_form(
                    step_id="sms",
                    data_schema=SMS_SCHEMA,
                    errors=errors,
                    description_placeholders={"detail": str(err)},
                )

            try:
                await self.hass.async_add_executor_job(
                    client.auth_device, phone, fp.device_id
                )
            except IntratoneError as err:
                LOG.warning("auth_device failed: %s", err)
                errors["base"] = "auth_failed"
                return self.async_show_form(
                    step_id="sms",
                    data_schema=SMS_SCHEMA,
                    errors=errors,
                    description_placeholders={"detail": str(err)},
                )

            jwt = client.jwt
            if not jwt:
                errors["base"] = "auth_failed"
                return self.async_show_form(
                    step_id="sms", data_schema=SMS_SCHEMA, errors=errors
                )

            # Persist FCM creds + JWT + server_device_id to Store BEFORE
            # creating the entry, so the coordinator finds them on first
            # async_setup_entry.
            entry_id_unique = self.unique_id  # safe: set in async_step_user
            store: Store = Store(
                self.hass,
                STORAGE_VERSION,
                STORAGE_KEY_FMT.format(entry_id=entry_id_unique),
            )
            await store.async_save(
                {
                    STORE_FCM_CREDS: self._pending["fcm_creds"],
                    STORE_JWT: jwt,
                    STORE_SERVER_DEVICE_ID: self._pending["server_device_id"],
                }
            )

            return self.async_create_entry(
                title=f"Intratone +{indicatif}{phone}",
                data={
                    CONF_PHONE: phone,
                    CONF_INDICATIF: indicatif,
                    CONF_FINGERPRINT: self._pending["fingerprint"],
                },
                options={
                    CONF_AUTO_OPEN_DEFAULT: False,
                    CONF_RING_PULSE_SECONDS: DEFAULT_RING_PULSE_SECONDS,
                },
            )

        return self.async_show_form(step_id="sms", data_schema=SMS_SCHEMA, errors=errors)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Triggered when ConfigEntryAuthFailed is raised."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Try silently re-auth, fall back to full user flow."""
        if user_input is None:
            entry = self._get_reauth_entry()
            phone = entry.data[CONF_PHONE]
            fp = DeviceFingerprint(**entry.data[CONF_FINGERPRINT])
            client = IntratoneClient()
            try:
                await self.hass.async_add_executor_job(
                    client.auth_device, phone, fp.device_id
                )
            except IntratoneError as err:
                LOG.info("Silent re-auth failed (%s); restarting full flow", err)
                return await self.async_step_user()

            store: Store = Store(
                self.hass,
                STORAGE_VERSION,
                STORAGE_KEY_FMT.format(entry_id=entry.unique_id),
            )
            stored = await store.async_load() or {}
            stored[STORE_JWT] = client.jwt
            await store.async_save(stored)
            await self.hass.config_entries.async_reload(entry.entry_id)
            return self.async_abort(reason="reauth_successful")

        return self.async_show_form(step_id="reauth_confirm")

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> "IntratoneOptionsFlow":
        # Modern HA (2024.12+) sets `config_entry` on the OptionsFlow
        # instance automatically; assigning it in __init__ raises a
        # deprecation error on recent versions.
        return IntratoneOptionsFlow()


class IntratoneOptionsFlow(config_entries.OptionsFlow):
    """Allow the user to tweak auto-open default and ring pulse duration."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_AUTO_OPEN_DEFAULT,
                    default=opts.get(CONF_AUTO_OPEN_DEFAULT, False),
                ): bool,
                vol.Required(
                    CONF_RING_PULSE_SECONDS,
                    default=opts.get(
                        CONF_RING_PULSE_SECONDS, DEFAULT_RING_PULSE_SECONDS
                    ),
                ): vol.All(int, vol.Range(min=1, max=120)),
                vol.Required(
                    CONF_VOICE_MODE_ENABLED,
                    default=opts.get(CONF_VOICE_MODE_ENABLED, False),
                ): bool,
                vol.Required(
                    CONF_VOICE_RECORD_SECONDS,
                    default=opts.get(
                        CONF_VOICE_RECORD_SECONDS, DEFAULT_VOICE_RECORD_SECONDS
                    ),
                ): vol.All(int, vol.Range(min=1, max=15)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
