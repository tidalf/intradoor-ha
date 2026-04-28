# Intradoor (Home Assistant)

Receive doorbell rings from your **Intratone / Cogelec** intercom in Home Assistant and open the door automatically (or via a button) — without going through the official mobile app.

- **`binary_sensor`** that pulses on every ring
- **`switch`** to enable auto-open
- **`button`** to open the door manually during a ring
- **Service** `intradoor.open_door` for automations
- **Onboarding via SMS** (same flow as the My Intratone app)

Reverse-engineered SIP path; no audio, no Linphone, ~60 lines of stdlib socket code per door open.
