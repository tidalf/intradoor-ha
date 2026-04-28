"""
Open the door by faithfully replaying the iPhone SIP exchange.

The PABX accepts unauthenticated UDP/5060 SIP from User-Agent
IntratoneIphone/X.Y. Reverse-engineered from a real wire capture:

  10:55:59.400  -> INVITE sip:<LOGIN_TO_CALL>@host
  10:55:59.679  <- 200 OK            (call established)
                 -> ACK
  10:56:01.116  -> MESSAGE sip:<LOGIN_TO_CALL>@host  body: opendoor:*
  10:56:01.288  <- 200 OK            (door unlocks)
  10:56:08.961  <- BYE
                 -> 200 OK
                 -> BYE              (terminate properly)

We DO NOT call HTTP /answer — that path tells the Cogelec backend the
call is taken, and the PABX consequently invalidates the routing for
<LOGIN_TO_CALL>, returning 404 on any subsequent SIP.
"""

from __future__ import annotations

import logging
import random
import socket
import string
import time

LOG = logging.getLogger("intradoor.sip_lite")
USER_AGENT = "IntratoneIphone/5.3.105"


def _rand(n: int) -> str:
    return "".join(random.choices(string.ascii_letters + string.digits, k=n))


def _local_ip(host: str, port: int = 5060) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


def _parse_status(line: bytes) -> int:
    parts = line.decode("ascii", "replace").split(" ", 2)
    if len(parts) >= 2 and parts[1].isdigit():
        return int(parts[1])
    return 0


def _recv_until(sock: socket.socket, want_method: str, deadline: float):
    """Read SIP responses until we see the response with want_method as CSeq method.
    Returns (status_code, full_body, headers_str)."""
    while time.monotonic() < deadline:
        sock.settimeout(max(0.1, deadline - time.monotonic()))
        try:
            data, _ = sock.recvfrom(8192)
        except socket.timeout:
            continue
        text = data.decode("utf-8", "replace")
        first = text.split("\r\n", 1)[0]
        if first.startswith("SIP/2.0"):
            # find CSeq
            for line in text.split("\r\n"):
                if line.lower().startswith("cseq:"):
                    if want_method.upper() in line.upper():
                        return _parse_status(first.encode()), text, first
                    break
        # ignore other messages (BYEs, etc) until we see the one we want
    return 0, "", "(timeout)"


def open_door(sip_user: str, sip_host: str, code: str = "*",
              port: int = 5060, total_timeout: float = 8.0) -> tuple[bool, str]:
    """Replay iPhone SIP flow: INVITE → ACK → MESSAGE → BYE.
    Returns (success, last_status). success=True iff MESSAGE got 200 OK.
    """
    local_ip = _local_ip(sip_host, port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 0))
    local_port = sock.getsockname()[1]

    target = f"sip:{sip_user}@{sip_host}"
    from_uri = f"<sip:mobile@{local_ip}>"
    invite_call_id = _rand(10)
    invite_branch = f"z9hG4bK.{_rand(9)}"
    from_tag = _rand(9)
    rtp_port = 50000 + random.randint(0, 5000)

    # Minimal SDP — speex audio only is sufficient (PABX doesn't enforce video).
    sdp = (
        f"v=0\r\n"
        f"o=mobile {random.randint(1000,9999)} {random.randint(1000,9999)} IN IP4 {local_ip}\r\n"
        f"s=Talk\r\n"
        f"c=IN IP4 {local_ip}\r\n"
        f"t=0 0\r\n"
        f"m=audio {rtp_port} RTP/AVP 8 0 101\r\n"
        f"a=rtpmap:8 PCMA/8000\r\n"
        f"a=rtpmap:0 PCMU/8000\r\n"
        f"a=rtpmap:101 telephone-event/8000\r\n"
    )

    invite = (
        f"INVITE {target} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch={invite_branch};rport\r\n"
        f"From: {from_uri};tag={from_tag}\r\n"
        f"To: {target}\r\n"
        f"CSeq: 20 INVITE\r\n"
        f"Call-ID: {invite_call_id}\r\n"
        f"Max-Forwards: 70\r\n"
        f"Allow: INVITE, ACK, CANCEL, OPTIONS, BYE, MESSAGE\r\n"
        f"Content-Type: application/sdp\r\n"
        f"Content-Length: {len(sdp)}\r\n"
        f"Contact: <sip:{local_ip}:{local_port};transport=udp>\r\n"
        f"User-Agent: {USER_AGENT}\r\n"
        f"\r\n"
        f"{sdp}"
    )

    deadline = time.monotonic() + total_timeout
    LOG.info("→ INVITE %s", target)
    sock.sendto(invite.encode(), (sip_host, port))

    # Read until 200 OK on INVITE (skip 100 Trying, 180 Ringing).
    status, body, line = 0, "", ""
    while status < 200 and time.monotonic() < deadline:
        sock.settimeout(max(0.1, deadline - time.monotonic()))
        try:
            data, _ = sock.recvfrom(8192)
        except socket.timeout:
            break
        text = data.decode("utf-8", "replace")
        first = text.split("\r\n", 1)[0]
        if first.startswith("SIP/2.0"):
            status = _parse_status(first.encode())
            line = first
            body = text
            LOG.info("← %s", first)
    if status != 200:
        sock.close()
        return False, f"INVITE rejected: {line}"

    # Find 'To' tag from 200 OK and Contact for ACK target.
    to_tag = ""
    contact = target
    for hdr in body.split("\r\n"):
        h_low = hdr.lower()
        if h_low.startswith("to:") and ";tag=" in hdr:
            to_tag = hdr.split(";tag=", 1)[1].split(";")[0].strip()
        elif h_low.startswith("contact:"):
            v = hdr.split(":", 1)[1].strip()
            if v.startswith("<") and v.endswith(">"):
                v = v[1:-1]
            elif v.startswith("<") and ">" in v:
                v = v.split(">", 1)[0][1:]
            contact = v.split(";", 1)[0]  # uri without ;params

    # ACK using request-URI from Contact (RFC compliant for 200).
    ack = (
        f"ACK {contact} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch=z9hG4bK.{_rand(9)};rport\r\n"
        f"From: {from_uri};tag={from_tag}\r\n"
        f"To: {target};tag={to_tag}\r\n"
        f"CSeq: 20 ACK\r\n"
        f"Call-ID: {invite_call_id}\r\n"
        f"Max-Forwards: 70\r\n"
        f"Content-Length: 0\r\n"
        f"User-Agent: {USER_AGENT}\r\n"
        f"\r\n"
    )
    LOG.info("→ ACK")
    sock.sendto(ack.encode(), (sip_host, port))

    # Wait a bit (iPhone waited ~1.4s) — this lets the door's PABX bridge
    # the audio session before we hit it with a MESSAGE.
    time.sleep(0.5)

    # Now the standalone MESSAGE that triggers the unlock. New Call-ID.
    msg_call_id = _rand(10)
    msg_body = f"opendoor:{code}"
    message = (
        f"MESSAGE {target} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch=z9hG4bK.{_rand(9)};rport\r\n"
        f"From: {from_uri};tag={_rand(9)}\r\n"
        f"To: {target}\r\n"
        f"CSeq: 20 MESSAGE\r\n"
        f"Call-ID: {msg_call_id}\r\n"
        f"Max-Forwards: 70\r\n"
        f"Content-Type: text/plain\r\n"
        f"Content-Length: {len(msg_body)}\r\n"
        f"User-Agent: {USER_AGENT}\r\n"
        f"\r\n"
        f"{msg_body}"
    )
    LOG.info("→ MESSAGE %r", msg_body)
    sock.sendto(message.encode(), (sip_host, port))

    msg_status, _, msg_line = _recv_until(sock, "MESSAGE", deadline)
    LOG.info("← %s", msg_line)

    # Send BYE to be polite (and stop the call ringing on user phones).
    bye = (
        f"BYE {contact} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch=z9hG4bK.{_rand(9)};rport\r\n"
        f"From: {from_uri};tag={from_tag}\r\n"
        f"To: {target};tag={to_tag}\r\n"
        f"CSeq: 21 BYE\r\n"
        f"Call-ID: {invite_call_id}\r\n"
        f"Max-Forwards: 70\r\n"
        f"Content-Length: 0\r\n"
        f"User-Agent: {USER_AGENT}\r\n"
        f"\r\n"
    )
    sock.sendto(bye.encode(), (sip_host, port))
    sock.close()

    if msg_status == 200:
        return True, "200 OK on MESSAGE — door unlocked"
    return False, f"MESSAGE rejected: {msg_line}"


# Backwards-compat alias for daemon.py
def open_door_via_sip_message(sip_user: str, sip_host: str, code: str = "*"):
    success, line = open_door(sip_user, sip_host, code)
    return (200 if success else 0), line


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(message)s")
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    ok, line = open_door(sys.argv[1], sys.argv[2],
                         sys.argv[3] if len(sys.argv) > 3 else "*")
    print(f"\n{'✓' if ok else '✗'} {line}\n")
    sys.exit(0 if ok else 1)
