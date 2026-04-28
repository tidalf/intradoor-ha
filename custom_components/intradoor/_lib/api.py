"""
Intratone "My Intratone" REST API client.

Reversed from com.cogelec.notificationpush v4.6.3.

Base: https://sip.intratone.info/
Auth (most endpoints): Authorization: Bearer <jwt>
The jwt is returned by /api/auth/device after the phone has been registered
and the SMS code validated.

Static credentials baked in the APK (NetworkHelper.kt):
    app_id    = "app_apisip_android"
    app_token = ">KompY95?oijeIKR8049?OLysIekjpceKejLAHhh"

Endpoints used by the app (retrofit interfaces):
    POST /api/auth/verify           -> check if phone already registered
    POST /api/auth/register         -> create/refresh device, triggers SMS
    POST /api/auth/registercodes    -> register with installer invitation code
    POST /api/auth/validate         -> validate the SMS code
    POST /api/auth/device           -> authenticate, returns jwt
    GET  /api/devices?limit=99      -> list intercoms attached to account
    POST /api/devices/new           -> add an intercom
    GET  /api/calls/{call_id}       -> details of an incoming call
    POST /api/calls/{call_id}/answer-> mark call as picked up
    POST /api/calls/{call_id}       -> stats
"""

import platform
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import requests

BASE_URL = "https://sip.intratone.info"
APP_ID = "app_apisip_android"
APP_TOKEN = ">KompY95?oijeIKR8049?OLysIekjpceKejLAHhh"

BUNDLE_ID = "com.cogelec.notificationpush"
APP_VERSION = "4.6.3"


@dataclass
class DeviceFingerprint:
    """The device-identity fields the app sends on every register call.

    The app fills these from TelephonyManager / Build / Locale. We just
    pretend to be a generic Android handset; the API doesn't appear to
    cross-check anything beyond device_id uniqueness.
    """
    device_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    os: str = "ANDROID"
    osv: str = "33"
    manufacturer: str = "Google"
    model: str = "Pixel 7"
    description: str = "python-intratone"
    app_version: str = APP_VERSION
    bundle_id: str = BUNDLE_ID
    fcm_token: str = ""
    wonderpush_id: str = ""

    def base_form(self) -> dict[str, str]:
        return {
            "os": self.os,
            "osv": self.osv,
            "model": self.model,
            "manufacturer": self.manufacturer,
            "device_id": self.device_id,
            "description": self.description,
            "appversion": self.app_version,
            "bundleid": self.bundle_id,
            "id_fcm": self.fcm_token,
            "id_wonderpush": self.wonderpush_id,
        }


class IntratoneError(RuntimeError):
    pass


class IntratoneClient:
    def __init__(self, jwt: str | None = None, session: requests.Session | None = None):
        self.jwt = jwt
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = f"AndroidPhone/{APP_VERSION}"

    # --- low-level ---------------------------------------------------------
    def _post(self, path: str, data: dict[str, Any], auth: bool = True) -> dict:
        headers = {}
        # The Android client only sends Bearer for non /auth/ paths.
        if auth and self.jwt and "/auth/" not in path:
            headers["Authorization"] = f"Bearer {self.jwt}"
        r = self.s.post(f"{BASE_URL}{path}", data=data, headers=headers, timeout=15)
        return self._unwrap(r)

    def _get(self, path: str) -> dict:
        headers = {}
        if self.jwt and "/auth/" not in path:
            headers["Authorization"] = f"Bearer {self.jwt}"
        r = self.s.get(f"{BASE_URL}{path}", headers=headers, timeout=15)
        return self._unwrap(r)

    @staticmethod
    def _unwrap(r: requests.Response) -> dict:
        try:
            body = r.json()
        except ValueError:
            raise IntratoneError(f"HTTP {r.status_code}: {r.text!r}")
        # HTTPResponse model has {"error": 0|1, "data": ..., "message": ...}
        if isinstance(body, dict) and body.get("error") == 1:
            raise IntratoneError(body.get("message") or body)
        if not r.ok:
            raise IntratoneError(f"HTTP {r.status_code}: {body}")
        return body

    # --- auth / registration ----------------------------------------------
    def verify_user(self, phone: str, indicatif: str = "33") -> dict:
        """Ask the API whether this phone number is already registered.

        Maps to AuthApi.verifyUser -> POST /api/auth/verify.
        """
        return self._post("/api/auth/verify", {
            "tel": phone,
            "tel_indicatif": indicatif,
        }, auth=False)

    def register_device(self, phone: str, fp: DeviceFingerprint, indicatif: str = "33") -> dict:
        """Create a device record and trigger an SMS code.

        Maps to AuthenticationViewModel.createDeviceRegistrationMap +
        AuthApi.registerDevice -> POST /api/auth/register.
        """
        form = fp.base_form() | {
            "tel": phone,
            "tel_indicatif": indicatif,
        }
        return self._post("/api/auth/register", form, auth=False)

    def register_with_invitation_code(self, code: str, codepass: str,
                                      fp: DeviceFingerprint) -> dict:
        """Register using the installer's invitation code (e.g. 0123456789-0000).

        Maps to AuthenticationViewModel.createInvitationCodeRegistrationMap +
        AuthApi.registerWithCode -> POST /api/auth/registercodes.
        """
        form = fp.base_form() | {
            "app_id": APP_ID,
            "app_token": APP_TOKEN,
            "code": code,
            "codepass": codepass,
            "device_country": "FRA",
            "device_language": "fra",
            "carrier_name": "",
            "carrier_countrycode": "33",
            "carrier_countryiso": "fr",
            "carrier_networkcode": "",
            "id_pushkit": "",
        }
        return self._post("/api/auth/registercodes", form, auth=False)

    def validate_sms(self, code: str, phone: str, device_id: str,
                     indicatif: str = "33", param_code: str = "code") -> dict:
        """Confirm the 4-digit SMS code received on the phone.

        Maps to AuthApi.validateCodeSms -> POST /api/auth/validate.
        AuthRepositoryImpl posts {tel, device_id, <param_code>}; param_code
        is the literal "code" for SMS or "badge" for badge enrollment.
        device_id is the *local* id we sent at register (uuid/IMEI), not
        the server-assigned numeric id from the register response.
        """
        return self._post("/api/auth/validate", {
            "tel": phone,
            "tel_indicatif": indicatif,
            "device_id": device_id,
            param_code: code,
        }, auth=False)

    def auth_device(self, phone: str, device_id: str) -> dict:
        """Exchange app_id+app_token+phone+device_id for a JWT.

        Maps to AuthApi.authDevice -> POST /api/auth/device.
        Stores the jwt on this client for follow-up calls.
        """
        body = self._post("/api/auth/device", {
            "app_id": APP_ID,
            "app_token": APP_TOKEN,
            "tel": phone,
            "device_id": device_id,
            "appversion": APP_VERSION,
        }, auth=False)
        data = body.get("data") or {}
        self.jwt = data.get("jwt")
        return body

    # --- intercoms attached to the account --------------------------------
    def list_devices(self) -> dict:
        """List the physical intercoms (doors) linked to this account."""
        return self._get("/api/devices?limit=99")

    def get_device(self, device_id: str) -> dict:
        return self._get(f"/api/devices/{device_id}")

    # --- "clé mobile" (mobile key) — HTTP door open, no SIP ----------
    def list_accesses(self) -> dict:
        """List doors openable via the HTTP "clé mobile" feature.

        Maps to AccessApiService.getAccesses -> GET /api/access. Each
        entry is a RemoteAccess with id, name, residence, phonenumber
        and openmode (e.g. ["clemobil", "DTMF"]). Returned by the
        backend — no SIP involved.
        """
        return self._get("/api/access")

    def open_access(self, phonenumber: str, access_id: int | str) -> dict:
        """Open a door over HTTP, no SIP call required.

        Maps to AccessApiService.openApnAccessOnAPI ->
            POST /api/access/open/clemobil
            phonenumber=<the door's E.164 number from list_accesses>
            access_id=<the door's id from list_accesses>

        This is the "Clé Mobile" (mobile-key) path the Android app uses
        from the access-list / favourites screen; it bypasses Linphone
        entirely. The backend talks to the door's PABX server-side.
        """
        return self._post("/api/access/open/clemobil", {
            "phonenumber": str(phonenumber),
            "access_id": str(access_id),
        })

    # --- per-call -------------------------------------------------------
    def get_call_detail(self, call_id: str) -> dict:
        """Fetch full details of an incoming call after the FCM push arrives."""
        return self._get(f"/api/calls/{call_id}")

    def inform_call_picked_up(self, call_id: str, smartphone_id: str) -> dict:
        """Tell the backend the call was answered from this device.

        smartphone_id is the *server-assigned numeric id* returned by
        /api/auth/register (stored as deviceToken in the Android prefs,
        see AuthenticationViewModel:1170 and CallViewModel:processInformCallPickedUp).
        Pass session["device_id"] from intratone_session.json.
        """
        return self._post(f"/api/calls/{call_id}/answer", {
            "smartphone_id": smartphone_id,
            "answer_by": "Phone",
        })
