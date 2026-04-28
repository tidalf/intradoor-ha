"""
Voice-mode SIP call wrapper around pyVoIP.

Per-ring flow:
    INVITE sip:LOGIN_TO_CALL@host  (UDP/5060, UA spoofed, no auth)
    ← 200 OK
    → ACK
    play 1.5 s sine beep over RTP outbound
    record N seconds of RTP inbound
    → BYE
returns the recorded audio as a 16-bit PCM 8 kHz mono WAV (in-memory bytes).

pyVoIP needs three monkey-patches to be compatible with the Cogelec PABX:
  1. Skip REGISTER (PABX is unauthenticated; REGISTER returns 4xx and pyVoIP
     would refuse to start).
  2. Spoof User-Agent on every outgoing SIP message (PABX gates on
     "IntratoneIphone/X.Y").
  3. We DO NOT touch the SDP — pyVoIP offers PCMU+telephone-event by default,
     which the PABX should accept (it offers PCMA+PCMU+TE in pcaps; PCMU is
     in both lists).
"""

from __future__ import annotations

import io
import logging
import math
import socket
import struct
import time
import wave
from threading import Lock

LOG = logging.getLogger("intradoor.voice")

USER_AGENT_DEFAULT = "IntratoneIphone/5.3.105"

_PATCHED_LOCK = Lock()
_PATCHED = False


def _apply_patches(user_agent: str) -> None:
    """Idempotent monkey-patch of pyVoIP. Safe to call from many threads."""
    global _PATCHED
    with _PATCHED_LOCK:
        if _PATCHED:
            return
        # Heavy import deferred so the module doesn't drag pyVoIP unless
        # voice mode is actually used.
        import pyVoIP  # noqa: PLC0415
        import pyVoIP.SIP as _sip  # noqa: PLC0415

        # Patch 1: skip REGISTER / DEREGISTER — the PABX rejects them.
        def _no_register(self) -> bool:  # noqa: ARG001
            LOG.debug("SIPClient.register skipped (PABX is unauthenticated)")
            return True

        _sip.SIPClient.register = _no_register
        _sip.SIPClient.deregister = _no_register

        # Patch 2: spoof User-Agent on every outgoing SIP message. pyVoIP
        # bakes the UA into ~11 gen_* methods as f-strings, so we wrap each
        # one and rewrite the header on the way out.
        ua_old = f"User-Agent: pyVoIP {pyVoIP.__version__}"
        ua_new = f"User-Agent: {user_agent}"

        def _wrap(method_name: str) -> None:
            if not hasattr(_sip.SIPClient, method_name):
                return
            original = getattr(_sip.SIPClient, method_name)

            def wrapped(self, *args, **kwargs):
                out = original(self, *args, **kwargs)
                if isinstance(out, str):
                    out = out.replace(ua_old, ua_new)
                return out

            wrapped.__name__ = method_name
            setattr(_sip.SIPClient, method_name, wrapped)

        for name in (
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
            _wrap(name)

        _PATCHED = True
        LOG.info("pyVoIP monkey-patches applied (UA=%s)", user_agent)


def _local_ip(host: str, port: int = 5060) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


def _make_beep_signed8(seconds: float = 1.5, freq: float = 880.0,
                        sample_rate: int = 8000, amplitude: int = 80) -> bytes:
    """Generate a sine-wave beep as 8-bit signed linear PCM (what pyVoIP
    write_audio expects for outbound RTP). Amplitude kept low to avoid
    clipping the intercom speaker."""
    n = int(seconds * sample_rate)
    out = bytearray()
    for i in range(n):
        sample = int(amplitude * math.sin(2 * math.pi * freq * i / sample_rate))
        # Pack as signed 8-bit, then store the unsigned byte representation.
        out.append(struct.pack("b", max(-128, min(127, sample)))[0] & 0xFF)
    return bytes(out)


def _signed8_to_wav16(raw: bytes, sample_rate: int = 8000) -> bytes:
    """Widen pyVoIP's 8-bit signed linear PCM (read_audio output) to a
    16-bit PCM WAV blob — much friendlier for downstream players / STT."""
    widened = bytearray()
    for b in raw:
        s8 = b - 256 if b >= 128 else b  # treat byte as signed int8
        widened += struct.pack("<h", s8 << 8)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sample_rate)
        f.writeframes(bytes(widened))
    return buf.getvalue()


def place_voice_call(
    sip_user: str,
    sip_host: str,
    record_seconds: int = 5,
    *,
    user_agent: str = USER_AGENT_DEFAULT,
    invite_timeout: float = 8.0,
    sip_port: int = 5060,
    rtp_low: int = 10000,
    rtp_high: int = 20000,
) -> bytes:
    """Place an outgoing SIP call, beep, record audio, BYE.

    Synchronous — call from an HA executor thread. Returns the recorded
    audio as a 16-bit PCM 8 kHz mono WAV blob (suitable for direct write
    to disk / publish to MQTT). Raises RuntimeError on INVITE timeout or
    early call termination.
    """
    _apply_patches(user_agent)

    # Imported AFTER patches so any module-level state pyVoIP captures sees
    # the patched class methods.
    from pyVoIP.VoIP import CallState, VoIPPhone  # noqa: PLC0415

    local_ip = _local_ip(sip_host, sip_port)
    LOG.info("voice call → sip:%s@%s:%d (local=%s)",
             sip_user, sip_host, sip_port, local_ip)

    phone = VoIPPhone(
        sip_host,
        sip_port,
        "intradoor",
        "intradoor",
        myIP=local_ip,
        sipPort=sip_port,
        rtpPortLow=rtp_low,
        rtpPortHigh=rtp_high,
    )
    phone.start()
    try:
        call = phone.call(sip_user)
        deadline = time.monotonic() + invite_timeout
        while call.state != CallState.ANSWERED:
            if call.state == CallState.ENDED:
                raise RuntimeError(f"call ENDED before answer (state={call.state})")
            if time.monotonic() > deadline:
                call.hangup()
                raise RuntimeError(f"INVITE timeout after {invite_timeout}s")
            time.sleep(0.05)
        LOG.info("call confirmed — playing beep")

        # Outbound: 1.5 s ~880 Hz beep so we know the audio path is open
        # (and to greet the visitor briefly — they hear that the line is up).
        call.write_audio(_make_beep_signed8(seconds=1.5))

        # Inbound: 50 frames/sec at 160 bytes per 20 ms.
        LOG.info("recording %d s of inbound audio", record_seconds)
        buf = bytearray()
        for _ in range(50 * record_seconds):
            buf += call.read_audio(160, blocking=True)

        call.hangup()
        wav = _signed8_to_wav16(bytes(buf))
        LOG.info("voice call done — recorded %d bytes (WAV=%d bytes)",
                 len(buf), len(wav))
        return wav
    finally:
        phone.stop()
