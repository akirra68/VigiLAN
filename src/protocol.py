"""
protocol.py — VigiLAN Wire Protocol Constants & TCP Length-Prefix Framing Utilities.

Defines shared network ports, timing thresholds, MAC address discovery,
and deterministic 4-byte Big-Endian framing helpers for raw TCP streams.
"""

import json
import socket
import struct
import uuid
from typing import Any, Dict, Optional

# Network Port Allocations
TCP_PORT: int = 5050
UDP_PORT: int = 5051

# Telemetry & Watchdog Timing (seconds)
TELEMETRY_INTERVAL: float = 3.0
WATCHDOG_TIMEOUT: float = 10.0
WATCHDOG_CHECK_INTERVAL: float = 2.0

# Framing & Buffer Limits
HEADER_FORMAT: str = "!I"  # 4-byte unsigned int (Network Byte Order / Big-Endian)
HEADER_SIZE: int = struct.calcsize(HEADER_FORMAT)
MAX_MESSAGE_SIZE: int = 1024 * 1024  # 1 MiB safety cap
UDP_BUFFER_SIZE: int = 4096


def get_mac_address() -> str:
    """Return the formatted hardware MAC address of the local host."""
    mac_int = uuid.getnode()
    return ":".join(f"{(mac_int >> ele) & 0xFF:02X}" for ele in range(40, -8, -8))


def send_tcp_json(sock: socket.socket, payload: Dict[str, Any]) -> None:
    """Serialize a dictionary to UTF-8 JSON and send it with a 4-byte length prefix."""
    raw_bytes = json.dumps(payload).encode("utf-8")
    header = struct.pack(HEADER_FORMAT, len(raw_bytes))
    sock.sendall(header + raw_bytes)


def _recv_exact(sock: socket.socket, num_bytes: int) -> Optional[bytes]:
    """Read exactly `num_bytes` from a TCP stream, returning None on clean EOF."""
    chunks = bytearray()
    while len(chunks) < num_bytes:
        packet = sock.recv(num_bytes - len(chunks))
        if not packet:
            return None
        chunks.extend(packet)
    return bytes(chunks)


def recv_tcp_json(sock: socket.socket) -> Optional[Dict[str, Any]]:
    """Read a length-prefixed JSON frame from a TCP stream and decode it."""
    header_bytes = _recv_exact(sock, HEADER_SIZE)
    if header_bytes is None:
        return None

    (payload_length,) = struct.unpack(HEADER_FORMAT, header_bytes)
    if payload_length == 0 or payload_length > MAX_MESSAGE_SIZE:
        raise ValueError(f"Invalid TCP frame length: {payload_length} bytes")

    payload_bytes = _recv_exact(sock, payload_length)
    if payload_bytes is None:
        return None

    return json.loads(payload_bytes.decode("utf-8"))
