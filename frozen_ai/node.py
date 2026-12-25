"""Dual use: run a FrostQore verifying node and the IceLynx observer next to
Frozen AI on the same machine.

The AI itself can't validate blocks; a separate program does. This module
starts FrostQore's `qoin-node` (which checks every block it receives) and,
optionally, `icelynx --http` (the chain viewer), keeps them running, and gives
the model first claim on the machine: the node runs at the lowest CPU priority
and can be held to a few cores.

Safety for this first version:
* Only the zero-value OM-REHEARSAL network can be started. QTST, QOIN-RC and
  any live network are refused.
* Loopback only: QOIN_PUBLIC_ADDR and QOIN_PEERS are removed from the node's
  environment, so it joins nothing and serves nobody outside this machine.
* Nothing here spends, mines for value or creates a genesis.

Build the binaries in a frost-qore checkout first:
    cargo build --release --locked -p qoin-node -p icelynx
"""
from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .vault import frozen_home

ALLOWED_NETWORKS = {"OM-REHEARSAL"}
STRIP_ENV = ("QOIN_PUBLIC_ADDR", "QOIN_PEERS")
MAGIC = b"QDEV"


class NodeError(Exception):
    pass


def rpc(port: int, cmd: str, host: str = "127.0.0.1", timeout: float = 5.0) -> str:
    """One request to a qoin-node, using its framing: b'QDEV' + u32 length + text."""
    data = cmd.encode()
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(20)
        s.sendall(MAGIC + struct.pack(">I", len(data)) + data)
        head = _recv(s, 8)
        if head[:4] != MAGIC:
            raise NodeError("not a FrostQore node on that port")
        n = struct.unpack(">I", head[4:])[0]
        if n == 0 or n > 16 * 1024 * 1024:
            raise NodeError("bad reply size")
        reply = _recv(s, n).decode("utf-8", "replace")
    if reply.startswith("ERR "):
        raise NodeError(reply[4:])
    return reply


def _recv(s: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise NodeError("node closed the connection")
        buf += chunk
    return buf


def status(port: int) -> dict:
    """Parse `status`: network, network id, next height, tip, issued, chainwork, blocks."""
    f = rpc(port, "status").split()
    if len(f) != 7:
        raise NodeError("unexpected status reply")
    return {"network": f[0], "network_id": f[1], "next_height": int(f[2]), "tip": f[3],
            "issued": f[4], "chainwork": f[5], "blocks": int(f[6])}


@dataclass
class NodeConfig:
    bin_dir: Path
    network: str = "OM-REHEARSAL"
    port: int = 35534
    data_dir: Path = field(default_factory=lambda: frozen_home() / "qoin-rehearsal")
    viewer: str | None = "127.0.0.1:8088"  # icelynx web view; None to skip
    cores: int = 1                          # CPU cores the node may use; the model keeps the rest

    def check(self) -> None:
        if self.network not in ALLOWED_NETWORKS:
            raise NodeError(f"{self.network} is not allowed here; only the zero-value OM-REHEARSAL network can run "
                            "next to Frozen AI until the owner approves a live network")
        if self.viewer and not self.viewer.startswith(("127.0.0.1:", "localhost:", "[::1]:")):
            raise NodeError("the IceLynx viewer must listen on this machine only (127.0.0.1)")
        for name in ("qoin-node",) + (("icelynx",) if self.viewer else ()):
            if not (self.bin_dir / name).exists():
                raise NodeError(f"{self.bin_dir / name} not found; build frost-qore first")


def _child_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
    return env


def _low_priority(cores: int):
    def apply():
        try:
            os.nice(19)
        except OSError:
            pass
        try:  # leave the first cores to the model, give the node the last `cores`
            avail = sorted(os.sched_getaffinity(0))
            if cores and len(avail) > cores:
                os.sched_setaffinity(0, avail[-cores:])
        except (AttributeError, OSError):
            pass
    return apply


def command(cfg: NodeConfig) -> tuple[list[str], list[str] | None]:
    node = [str(cfg.bin_dir / "qoin-node"), str(cfg.data_dir), str(cfg.port), cfg.network]
    if shutil.which("ionice"):
        node = ["ionice", "-c", "3"] + node
    viewer = [str(cfg.bin_dir / "icelynx"), "--http", cfg.viewer, str(cfg.port)] if cfg.viewer else None
    return node, viewer


def wait_ready(port: int, timeout: float = 60.0) -> dict:
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            return status(port)
        except (OSError, NodeError) as e:
            last = e
            time.sleep(1)
    raise NodeError(f"node did not answer on port {port}: {last}")


def run(cfg: NodeConfig, log=print, max_restarts: int = 10) -> None:
    """Start the node (and viewer), restart it if it crashes, stop both on Ctrl-C."""
    cfg.check()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    import signal

    def _stop(*_):
        raise KeyboardInterrupt
    try:  # systemd and `kill` send SIGTERM: stop the children cleanly too
        signal.signal(signal.SIGTERM, _stop)
    except ValueError:
        pass  # not in the main thread
    node_cmd, viewer_cmd = command(cfg)
    restarts, viewer = 0, None
    try:
        while True:
            log(f"starting {cfg.network} node on 127.0.0.1:{cfg.port} (lowest priority, {cfg.cores} core(s))")
            node = subprocess.Popen(node_cmd, env=_child_env(), preexec_fn=_low_priority(cfg.cores))
            try:
                st = wait_ready(cfg.port)
                if st["network"] != cfg.network:
                    node.terminate()
                    raise NodeError(f"node reports {st['network']}, expected {cfg.network}; stopped it")
                log(f"node verifying: height {st['next_height']}, {st['blocks']} blocks stored")
                if viewer_cmd and viewer is None:
                    viewer = subprocess.Popen(viewer_cmd, env=_child_env(), preexec_fn=_low_priority(cfg.cores))
                    log(f"IceLynx viewer on http://{cfg.viewer}")
            except NodeError:
                if node.poll() is None:
                    node.terminate()
                raise
            code = node.wait()
            restarts += 1
            if restarts > max_restarts:
                raise NodeError(f"node exited {restarts} times (last code {code}); giving up")
            delay = min(60, 2 ** restarts)
            log(f"node exited with code {code}; restarting in {delay}s")
            time.sleep(delay)
    except KeyboardInterrupt:
        log("stopping")
    finally:
        for p in (viewer,):
            if p and p.poll() is None:
                p.terminate()
                p.wait(timeout=10)
        try:
            node.terminate()  # noqa: F821 - defined once the loop has started
        except (NameError, UnboundLocalError, ProcessLookupError):
            pass


if __name__ == "__main__":  # pragma: no cover
    run(NodeConfig(bin_dir=Path(sys.argv[1])))
