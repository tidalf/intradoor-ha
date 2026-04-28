# Intradoor — Home Assistant integration

Native Home Assistant integration for **Intratone / Cogelec** intercom systems.
Receive doorbell rings as a sensor and open the door from HA — no Linphone,
no audio leg, no official app required.

## What you get

| Entity | Purpose |
|---|---|
| `binary_sensor.intradoor_..._ringing` | Pulses ON for a few seconds whenever someone rings your name on the door |
| `switch.intradoor_..._auto_open` | When ON, every ring opens the door automatically |
| `button.intradoor_..._open_door` | Manual open during a ring (active for ~60 s after a push) |
| `service.intradoor.open_door` | Same as the button, for automations |

A `intradoor_ring` event is fired on the bus on every push for custom automations.

## How it works

Reverse-engineered from the iOS app's SIP exchange:

1. The Cogelec backend pushes an FCM data message to your HA instance whenever
   a visitor presses your name on the intercom.
2. The push contains the SIP target for this specific call (`LOGIN_TO_CALL`,
   `ip_adress`, `codes`).
3. To open the door we send three UDP packets to the PABX:
   `INVITE → ACK → MESSAGE opendoor:<code> → BYE`. No authentication is
   required as long as the `User-Agent` header looks like the iOS app.

The FCM listener stays connected over MCS (Google's Firebase channel) for the
lifetime of the integration. Reconnects with exponential backoff on failure.

## Installation

### HACS (recommended)

1. HACS → Integrations → ⋮ → Custom repositories → add this repo URL with
   category "Integration".
2. Find "Intradoor" in HACS and install.
3. Restart Home Assistant.
4. Settings → Devices & Services → Add Integration → search "Intradoor".

### Manual

```bash
cd /config
git clone <this repo> /tmp/intradoor-ha
cp -r /tmp/intradoor-ha/custom_components/intradoor custom_components/
```

Restart HA, then add the integration.

## Onboarding

The config flow is two steps:

1. **Phone**: enter your number registered on the intercom (default country
   code 33). An SMS is sent to that number.
2. **SMS code**: enter the 4-digit code.

The integration reuses the existing Cogelec account — you don't need to
unregister your phone from the official app. Cogelec pushes rings to all
registered devices simultaneously.

## Caveats

- **The first device that answers wins**: when the integration auto-opens,
  the ring is cancelled on your phone. Decide which one of HA / your phone
  should respond.
- **No audio**: HA does not speak to the visitor. The door opens silently.
- **No video**: same.
- **Ring window**: the manual open button stays usable for ~60 s after a
  ring; after that, the per-call routing expires server-side and the open
  call would 404.

## Privacy

The integration stores three things in HA's `Store`:
- The JWT issued by Cogelec (refreshed automatically when expired).
- The FCM credentials handed back by Google's MCS.
- The numeric server-side device id.

Diagnostics (Settings → Devices → Intradoor → Download diagnostics) redacts
phone numbers and tokens.

## License

MIT
