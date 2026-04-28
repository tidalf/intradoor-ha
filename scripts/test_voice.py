"""
Standalone pyVoIP voice-call prototype against the Intratone PABX.

Goal: validate that we can place a SIP INVITE with audio (RTP) to a freshly
ringed LOGIN_TO_CALL@host, play a beep, record 5 s of inbound audio, and BYE
— without auth, just like the iPhone.

Usage:
    1. Sonner à la porte (or wait for an FCM ring); grab `sip_user` and
       `sip_host` from the HA logs (or python/daemon.py).
    2. Within ~25 s:
         python test_voice.py <sip_user> <sip_host>
    3. Listen physically at the door: you should hear the beep.
       Speak into the intercom mic during the recording window.
    4. Inspect the resulting `recorded_*.wav` for your own voice.

Setup:
    cd python && source venv/bin/activate
    pip install pyvoip audioop-lts

pyVoIP needs three monkey-patches to be compatible with Cogelec PABX:
  1. Skip REGISTER (PABX is unauthenticated; REGISTER returns 4xx and pyVoIP
     would refuse to start).
  2. Spoof User-Agent on every outgoing SIP message (PABX gates on
     "IntratoneIphone/X.Y").
  3. Offer PCMA in SDP (Intratone iPhone offers PCMA+PCMU+TE; pyVoIP only
     offers PCMU+TE which the PABX should still accept, so we leave SDP
     alone for now and revisit if we see codec NAK).
"""

from __future__ import annotations

import io
import logging
import math
import socket
import struct
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import pyVoIP
import pyVoIP.SIP as _sip
from pyVoIP.VoIP import CallState, VoIPPhone

LOG = logging.getLogger("test_voice")

USER_AGENT = "IntratoneIphone/5.3.105"


# --- patch 1: skip REGISTER ------------------------------------------------
def _no_register(self) -> bool:  # noqa: ARG001
    LOG.info("[patch] SIPClient.register skipped (PABX is unauthenticated)")
    return True


_sip.SIPClient.register = _no_register
_sip.SIPClient.deregister = _no_register


# --- patch 2: spoof User-Agent on every outgoing SIP message ---------------
# pyVoIP hardcodes "User-Agent: pyVoIP {pyVoIP.__version__}" in 11 sites in
# SIP.py. We don't know which gen_* methods will be hit on a given call, so
# we patch the source string globally by wrapping every gen_* method.
def _wrap_gen(method_name: str) -> None:
    if not hasattr(_sip.SIPClient, method_name):
        return
    original = getattr(_sip.SIPClient, method_name)

    def wrapped(self, *args, **kwargs):
        out = original(self, *args, **kwargs)
        if isinstance(out, str):
            out = out.replace(
                f"User-Agent: pyVoIP {pyVoIP.__version__}",
                f"User-Agent: {USER_AGENT}",
            )
        return out

    wrapped.__name__ = method_name
    setattr(_sip.SIPClient, method_name, wrapped)


for _name in (
    "gen_invite",
    "gen_ack",
    "gen_bye",
    "gen_register",
    "gen_response",
    "gen_busy",
    "gen_ok",
    "gen_ringing",
    "gen_message",
    "gen_first_response",
    "gen_authorization",
):
    _wrap_gen(_name)


# --- helpers ---------------------------------------------------------------
def _local_ip(host: str, port: int = 5060) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


def _make_beep_linear(seconds: float = 1.5, freq: float = 880.0,
                       sample_rate: int = 8000) -> bytes:
    """Generate a sine-wave beep as 8-bit signed linear PCM (what pyVoIP
    write_audio expects). Volume kept low so you don't overdrive the speaker."""
    n = int(seconds * sample_rate)
    out = bytearray()
    for i in range(n):
        sample = int(80 * math.sin(2 * math.pi * freq * i / sample_rate))
        # 8-bit signed in [-128, 127]
        out.append(struct.pack("b", max(-128, min(127, sample)))[0] & 0xFF)
    return bytes(out)


def _save_recorded(buf: bytes, sample_rate: int = 8000) -> Path:
    """Save linear-PCM bytes (read_audio output) as a 16-bit WAV for sanity."""
    out = Path(f"recorded_{datetime.now().strftime('%H%M%S')}.wav")
    # pyVoIP read_audio returns 8-bit linear; widen to 16-bit signed for
    # better compatibility with audio players.
    widened = bytearray()
    for b in buf:
        s8 = b - 256 if b >= 128 else b  # treat as signed 8-bit
        s16 = s8 << 8
        widened += struct.pack("<h", s16)
    with wave.open(str(out), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sample_rate)
        f.writeframes(bytes(widened))
    return out


# --- main ------------------------------------------------------------------
def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    if len(sys.argv) < 3:
        print("usage: python test_voice.py <sip_user_LOGIN_TO_CALL> <sip_host>")
        return 2

    sip_user = sys.argv[1]
    sip_host = sys.argv[2]
    record_seconds = int(sys.argv[3]) if len(sys.argv) > 3 else 5

    local_ip = _local_ip(sip_host)
    LOG.info("local IP for SIP/RTP: %s", local_ip)
    LOG.info("target: sip:%s@%s:5060", sip_user, sip_host)

    # NB: pyVoIP requires user/password even though we patch out REGISTER.
    phone = VoIPPhone(
        sip_host,
        5060,
        "intradoor",
        "intradoor",
        myIP=local_ip,
        sipPort=5060,
        rtpPortLow=10000,
        rtpPortHigh=20000,
    )
    LOG.info("starting phone (REGISTER patched out)…")
    phone.start()
    try:
        LOG.info("placing call → %s", sip_user)
        call = phone.call(sip_user)

        # Wait up to 8 s for the PABX to answer.
        t0 = time.monotonic()
        while call.state != CallState.ANSWERED:
            if call.state == CallState.ENDED:
                LOG.error("call ENDED before being answered (state=%s)",
                          call.state)
                return 1
            if time.monotonic() - t0 > 8:
                LOG.error("INVITE timed out (8 s)")
                call.hangup()
                return 1
            time.sleep(0.05)
        LOG.info("CONFIRMED — playing beep")

        # Play a beep so we know audio works in the outbound direction.
        beep = _make_beep_linear(seconds=1.5)
        call.write_audio(beep)

        LOG.info("recording %d s of inbound audio…", record_seconds)
        # read_audio returns 160 bytes per 20 ms frame at 8 kHz/8-bit linear.
        frames_per_sec = 50  # 1000ms / 20ms
        buf = bytearray()
        for _ in range(frames_per_sec * record_seconds):
            buf += call.read_audio(160, blocking=True)
        out = _save_recorded(bytes(buf))
        LOG.info("recorded → %s (%d bytes)", out, len(buf))

        LOG.info("hangup")
        call.hangup()
        return 0
    finally:
        phone.stop()


if __name__ == "__main__":
    sys.exit(main())
