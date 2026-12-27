"""A sample worker's optional read-only observation of local qoin-node status.

No node process, data directory, wallet, signing key, peer, mutation or other
RPC command is needed. This is a bounded observation, not an independent
verification of consensus, proof of work, or network synchronization.
"""
from __future__ import annotations

import re
import socket
import struct
import time
from dataclasses import dataclass

# qoin-primitives/src/om.rs rehearsal_network() v3, independently derived from
# its SHA3-256 domains and WAV_DIGEST, and checked against compiled qoin-node.
# A different network/version requires an explicit source review, not a CLI
# override supplied by a local process.
OM_REHEARSAL_NETWORK_ID = "51f0fe8daeb58d7b664a95bb287f79a7e9476bb2d11a80ac19f491773a4809ed"
STATUS_TIMEOUT_SECONDS = 2.0
MAX_STATUS_BYTES = 256
_MAGIC = b"QDEV"
_REQUEST = _MAGIC + struct.pack(">I", 6) + b"status"
_U64_MAX = (1 << 64) - 1
_HEX64 = re.compile(r"[0-9a-f]{64}")
_UINT = re.compile(r"(?:0|[1-9][0-9]{0,19})")
_AMOUNT = re.compile(r"(0|[1-9][0-9]{0,11})\.([0-9]{8})")


class NodeStatusError(Exception):
    """The configured local rehearsal node could not be observed safely."""


@dataclass(frozen=True)
class NodeStatus:
    tip: str
    next_height: int
    issued_atoms: int
    chainwork: int
    blocks: int


def validate_port(port: int) -> None:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("worker node port must be between 1 and 65535")


def _u64(field: str) -> int:
    if not _UINT.fullmatch(field):
        raise NodeStatusError("invalid rehearsal status")
    value = int(field)
    if value > _U64_MAX:
        raise NodeStatusError("invalid rehearsal status")
    return value


def parse_status(raw: bytes) -> NodeStatus:
    if not 1 <= len(raw) <= MAX_STATUS_BYTES:
        raise NodeStatusError("invalid rehearsal status")
    try:
        # qoin-node emits exactly seven single-space-separated ASCII fields:
        # network, network id, next height, tip, issued QOIN, chainwork, blocks.
        fields = raw.decode("ascii").split(" ")
    except UnicodeError:
        raise NodeStatusError("invalid rehearsal status") from None
    if len(fields) != 7:
        raise NodeStatusError("invalid rehearsal status")
    network, ident, height, tip, issued, chainwork, blocks = fields
    if network != "OM-REHEARSAL" or ident != OM_REHEARSAL_NETWORK_ID:
        raise NodeStatusError("unexpected rehearsal network")
    if not _HEX64.fullmatch(tip) or tip == "0" * 64:
        raise NodeStatusError("invalid rehearsal tip")
    next_height, work, total_blocks = _u64(height), _u64(chainwork), _u64(blocks)
    decimal = _AMOUNT.fullmatch(issued)
    if decimal is None:
        raise NodeStatusError("invalid rehearsal status")
    issued_atoms = int(decimal[1]) * 100_000_000 + int(decimal[2])
    if issued_atoms > _U64_MAX or total_blocks < next_height:
        raise NodeStatusError("invalid rehearsal status")
    # A newly opened empty node reports the pinned network ID as its tip.
    # Nonempty chains use a block ID and positive chainwork; the total stored
    # entries may exceed the active height when competing branches exist.
    if next_height == 0:
        if tip != ident or work != 0 or issued_atoms != 0 or total_blocks != 0:
            raise NodeStatusError("inconsistent empty rehearsal status")
    elif tip == ident or work == 0:
        raise NodeStatusError("inconsistent nonempty rehearsal status")
    return NodeStatus(tip, next_height, issued_atoms, work, total_blocks)


def _set_deadline(sock: socket.socket, end: float) -> None:
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise NodeStatusError("local rehearsal status timed out")
    sock.settimeout(remaining)


def _recv_exact(sock: socket.socket, size: int, end: float) -> bytes:
    output = bytearray()
    while len(output) < size:
        _set_deadline(sock, end)
        chunk = sock.recv(size - len(output))
        if not chunk:
            raise NodeStatusError("incomplete rehearsal status")
        output.extend(chunk)
    return bytes(output)


def observe_status(port: int) -> NodeStatus:
    """Issue the one fixed read-only RPC over numeric IPv4 loopback."""
    validate_port(port)
    deadline = time.monotonic() + STATUS_TIMEOUT_SECONDS
    try:
        # No DNS resolution, proxy, caller-supplied host or arbitrary command.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            _set_deadline(sock, deadline)
            sock.connect(("127.0.0.1", port))
            _set_deadline(sock, deadline)
            sock.sendall(_REQUEST)
            frame = _recv_exact(sock, 8, deadline)
            if frame[:4] != _MAGIC:
                raise NodeStatusError("invalid rehearsal status frame")
            size = struct.unpack(">I", frame[4:])[0]
            if not 1 <= size <= MAX_STATUS_BYTES:
                raise NodeStatusError("invalid rehearsal status size")
            raw = _recv_exact(sock, size, deadline)
    except OSError:
        # Keep low-level endpoint/error text out of public responses.
        raise NodeStatusError("local rehearsal status unavailable") from None
    if time.monotonic() >= deadline:
        raise NodeStatusError("local rehearsal status timed out")
    return parse_status(raw)
