"""Frozen AI desktop app (Windows, Linux, Mac): one window, no terminal.

`frozen app` (or double-clicking FrozenAI.exe on Windows) does everything
`scripts/install.sh` does, from a bright, large-print page in an app window:

1. Pick a brain size (it suggests the one that fits this PC's memory).
2. Download that model once from Hugging Face and pin its SHA-256, so a
   swapped file is refused on later starts.
3. Start the bundled llama.cpp `llama-server` on 127.0.0.1 only.
4. Unlock (or make) your encrypted vault and chat. Replies can be played or
   saved as tones, plain or locked with a passphrase.

Optional: "Let my phone use this PC" opens a second port on your network that
only forwards chat requests to this PC's model, and only with a 6-word code
shown on screen. Your vault never leaves the device that holds it: the phone
sends the question and the few notes it picked, not its vault.

The page talks to `/app/*` endpoints, which answer only to this computer
(127.0.0.1). The Android app ships the same page and answers the same calls
from Java, so both look and work alike.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import seal as S
from . import tiers
from . import wave as W
from .backend import Backend, BackendError
from .engine import Engine
from .integrity import pin, verify
from .router import Router
from .dino import Dino, summary  # imported here too so the Windows build bundles it
from .vault import Vault, VaultError, WrongPassphrase, frozen_home, vault_path

APP_PORT = 8724      # the page and /app/* (this computer only)
MODEL_PORT = 8725    # llama-server (this computer only)
LAN_PORT = 8726      # optional: phone -> this PC's model, needs the code
DESKTOP_TIERS = ["nano", "small", "default", "big"]
WORDS = ("ice snow frost polar glacier north winter cold storm cloud river stone maple cedar pine birch "
         "otter falcon raven wolf bear moose lynx hawk ember amber cobalt silver copper iron quartz jade").split()


def ui_path() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    for p in (base / "frozen_ai" / "ui" / "index.html", base / "ui" / "index.html", Path(__file__).parent / "ui" / "index.html"):
        if p.exists():
            return p
    raise FileNotFoundError("ui/index.html is missing from this install")


def find_llama_server() -> str | None:
    """Bundled copy first (next to FrozenAI.exe), then FROZEN_LLAMA_SERVER, then PATH."""
    exe = "llama-server.exe" if os.name == "nt" else "llama-server"
    roots = [Path(sys.executable).parent, Path(getattr(sys, "_MEIPASS", "")), Path(__file__).parent.parent]
    env = os.environ.get("FROZEN_LLAMA_SERVER")
    if env and Path(env).exists():
        return env
    for r in roots:
        for p in (r / "llama" / exe, r / exe):
            if p.exists():
                return str(p)
    return shutil.which(exe)


def local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 9))  # no packet is sent; this just picks the LAN interface
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class Settings:
    def __init__(self, path: Path):
        self.path = path
        self.data = {"tier": None, "user": None, "pc_url": "", "pc_code": "", "lan": False, "lan_code": "", "act": False}
        if path.exists():
            try:
                self.data.update(json.loads(path.read_text("utf-8")))
            except ValueError:
                pass

    def __getitem__(self, k):
        return self.data.get(k)

    def update(self, **kw):
        self.data.update(kw)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), "utf-8")
        os.replace(tmp, self.path)


class App:
    """Everything the page can ask for. Kept apart from HTTP so tests can call it."""

    def __init__(self, home: Path | None = None, model_port: int = MODEL_PORT, local_url: str | None = None):
        self.home = home or frozen_home()
        self.settings = Settings(self.home / "app.json")
        self.model_port = model_port
        self.local_url = local_url  # tests point this at a stand-in model server
        self.proc: subprocess.Popen | None = None
        self.server_state = "off"   # off, starting, ready, error, missing
        self.server_error = ""
        self.dl = {"active": False, "done": 0, "total": 0, "error": "", "tier": None}
        self.vault: Vault | None = None
        self.engine: Engine | None = None
        self.last_tokens: list[str] = []
        self.lock = threading.Lock()
        self.lan_server: ThreadingHTTPServer | None = None
        self.quit_event = threading.Event()

    # ------------------------------------------------------------ model
    def models_dir(self) -> Path:
        return self.home / "models"

    def model_file(self, tier: str) -> Path:
        return self.models_dir() / Path(tiers.TIERS[tier]["file"]).name

    def model_ready(self, tier: str | None) -> bool:
        return bool(tier) and tier in tiers.TIERS and tiers.TIERS[tier].get("model") and self.model_file(tier).exists()

    def status(self) -> dict:
        ram = tiers.total_ram_gb()
        tier = self.settings["tier"]
        user = self.settings["user"] or ""
        return {
            "platform": "android" if tiers.is_android() else sys.platform,
            "ram_gb": round(ram, 1),
            "recommended": max(tiers.recommend(ram), "nano", key=lambda t: tiers.ORDER.index(t)),
            "tiers": [{"name": n, "model": tiers.TIERS[n]["model"], "file_gb": tiers.TIERS[n]["file_gb"],
                       "ram_gb": tiers.TIERS[n]["ram_gb"], "fits": tiers.TIERS[n]["ram_gb"] <= ram or ram == 0,
                       "does": tiers.TIERS[n]["does"], "ready": bool(self.model_ready(n))} for n in DESKTOP_TIERS],
            "tier": tier,
            "model_ready": bool(self.model_ready(tier)) or bool(self.local_url),
            "download": dict(self.dl),
            "server": self.server_state,
            "server_error": self.server_error,
            "unlocked": self.vault.user if self.vault else None,
            "user": user,
            "vault_exists": bool(user) and vault_path(user).exists(),
            "pc_url": self.settings["pc_url"] or "",
            "pc_set": bool(self.settings["pc_url"]),
            "act": bool(self.settings["act"]),
            "lan": {"on": bool(self.lan_server), "address": f"http://{local_ip()}:{LAN_PORT}" if self.lan_server else "",
                    "code": self.settings["lan_code"] if self.lan_server else ""},
        }

    def setup(self, tier: str) -> dict:
        if tier not in DESKTOP_TIERS:
            raise ValueError("unknown brain size")
        self.settings.update(tier=tier)
        if self.model_ready(tier) and not verify(self.model_file(tier))[0] and "not pinned" not in verify(self.model_file(tier))[1]:
            self.model_file(tier).unlink()   # changed since download: get a fresh copy
        if self.model_ready(tier):
            self.start_model()
            return self.status()
        with self.lock:
            if not self.dl["active"]:
                self.dl = {"active": True, "done": 0, "total": int(tiers.TIERS[tier]["file_gb"] * 1e9), "error": "", "tier": tier}
                threading.Thread(target=self._download, args=(tier,), daemon=True).start()
        return self.status()

    def _download(self, tier: str) -> None:
        t = tiers.TIERS[tier]
        files = [t["file"]]
        if "00001-of-00002" in t["file"]:
            files.append(t["file"].replace("00001-of-00002", "00002-of-00002"))
        try:
            self.models_dir().mkdir(parents=True, exist_ok=True)
            done_before = 0
            for f in files:
                dest = self.models_dir() / Path(f).name
                if dest.exists():
                    continue
                url = f"https://huggingface.co/{t['hf_repo']}/resolve/main/{f}"
                part = dest.with_name(dest.name + ".part")
                have = part.stat().st_size if part.exists() else 0
                req = urllib.request.Request(url, headers={"User-Agent": "frozen-ai-app"})
                if have:
                    req.add_header("Range", f"bytes={have}-")   # resume after a dropped connection
                with urllib.request.urlopen(req, timeout=60) as r:
                    if have and r.status != 206:
                        have = 0
                    total = int(r.headers.get("Content-Length") or 0) + have
                    if len(files) == 1 and total:
                        self.dl["total"] = total
                    with open(part, "ab" if have else "wb") as out:
                        got = have
                        while True:
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
                            got += len(chunk)
                            self.dl["done"] = done_before + got
                done_before += got
                os.replace(part, dest)
            pin(self.model_file(tier))   # freeze it: later starts refuse a swapped file
            self.dl["active"] = False
            self.start_model()
        except Exception as e:  # shown on the page; the .part file stays so it can resume
            self.dl.update(active=False, error=f"Download stopped: {e}")

    def start_model(self) -> None:
        if self.local_url:
            self.server_state = "ready"
            return
        tier = self.settings["tier"]
        if not self.model_ready(tier):
            return
        if self.proc and self.proc.poll() is None:
            return
        exe = find_llama_server()
        if not exe:
            self.server_state, self.server_error = "missing", "The model program (llama-server) is missing from this install."
            return
        model = self.model_file(tier)
        ok, msg = verify(model)
        if not ok and "not pinned" in msg:
            pin(model)
        elif not ok:
            self.server_state, self.server_error = "error", "The model file changed since it was downloaded, so Frozen AI won't run it. Pick the same brain size in Settings to download a fresh copy."
            return
        threads = max(1, (os.cpu_count() or 4) - 1)
        ctx = "2048" if tier == "nano" else "4096"
        log = open(self.models_dir() / "server.log", "w")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen([exe, "-m", str(model), "--host", "127.0.0.1", "--port", str(self.model_port),
                                      "-c", ctx, "-t", str(threads)], stdout=log, stderr=subprocess.STDOUT,
                                     creationflags=flags)
        self.server_state, self.server_error = "starting", ""
        threading.Thread(target=self._wait_model, daemon=True).start()

    def _wait_model(self) -> None:
        b = Backend(self.model_url())
        for _ in range(600):
            if self.proc is None or self.proc.poll() is not None:
                tail = ""
                try:
                    tail = (self.models_dir() / "server.log").read_text(errors="replace")[-400:]
                except OSError:
                    pass
                self.server_state, self.server_error = "error", "The model stopped while starting. " + tail
                return
            if b.alive():
                self.server_state = "ready"
                return
            time.sleep(0.5)
        self.server_state, self.server_error = "error", "The model took too long to start."

    def model_url(self) -> str:
        return self.local_url or f"http://127.0.0.1:{self.model_port}/v1"

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self.lan_server:
            self.lan_server.shutdown()
            self.lan_server = None

    # ------------------------------------------------------------ vault
    def router(self) -> Router:
        local = Backend(self.model_url()) if (self.server_state == "ready" or self.local_url) else None
        up = None
        if self.settings["pc_url"]:
            up = Backend(self.settings["pc_url"].rstrip("/") + "/v1", api_key=self.settings["pc_code"] or None)
        if not local and not up:
            raise BackendError("The model isn't running yet. Wait for it to finish starting.")
        return Router(local, up)

    def unlock(self, user: str, passphrase: str) -> dict:
        user = " ".join((user or "").split())
        if not user:
            raise VaultError("Type your name first.")
        if vault_path(user).exists():
            v = Vault.open(user, passphrase)
        else:
            v = Vault.create(user, passphrase)
        self.vault, self.last_tokens = v, []
        self.settings.update(user=user)
        return self.status()

    def lock_vault(self) -> dict:
        self.vault, self.engine, self.last_tokens = None, None, []
        return self.status()

    def _need_vault(self) -> Vault:
        if not self.vault:
            raise VaultError("Unlock your vault first.")
        return self.vault

    def chat(self, prompt: str, on_token) -> dict:
        v = self._need_vault()
        eng = Engine(v, self.router(), act=bool(self.settings["act"]))
        rep = eng.ask(prompt, on_token=on_token, max_tokens=700)
        self.last_tokens = rep.tokens
        out = {"route": rep.route, "learned": rep.learned, "forgot": rep.forgot}
        if rep.dino:
            out["dino"] = summary(rep.dino)
        if rep.dino_error:
            out["dino_error"] = rep.dino_error
        return out

    # ------------------------------------------------------------ dido (approve actions, like sudo)
    def _dino(self):
        return Dino(self._need_vault())

    def dido_pending(self) -> dict:
        return {"pending": [summary(p) for p in self._dino().pending()]}

    def dido_run(self, rid: str, passphrase: str, only=None, seen: str | None = None) -> dict:
        only = [int(x) for x in only] if isinstance(only, list) and only else None
        d = self._dino()
        run = d.run(rid, passphrase, only=only, seen=seen if isinstance(seen, str) else None)
        return {"run": run["id"], "done": run["done"], "undo_hours": round(d.window() / 3600, 2)}

    def dido_deny(self, rid: str) -> dict:
        self._dino().deny(rid)
        return {"ok": True}

    def dido_undo(self, run_id: str | None = None) -> dict:
        return self._dino().undo(run_id or None)

    def dido_log(self) -> dict:
        return {"log": self._dino().log()}

    def set_act(self, on: bool) -> dict:
        self.settings.update(act=bool(on))
        return self.status()

    def facts(self) -> dict:
        return {"facts": [{"id": f["id"], "text": f["text"]} for f in self._need_vault().facts]}

    def teach(self, text: str) -> dict:
        self._need_vault().teach(text)
        return self.facts()

    def forget(self, text: str) -> dict:
        n = self._need_vault().forget(text)
        return {**self.facts(), "removed": n}

    # ------------------------------------------------------------ tones
    def wave(self, mode: str, passphrase: str = "") -> dict:
        if not self.last_tokens:
            raise ValueError("Ask something first, then turn the answer into tones.")
        if mode == "music":
            pcm = W.music_tokens(self.last_tokens)
        elif mode == "locked":
            if len(passphrase) < 8:
                raise ValueError("Use a tone passphrase of at least 8 characters.")
            pcm = W.encode_bytes(S.seal_with_passphrase(self.last_tokens, passphrase))
        else:
            pcm = W.encode_tokens(self.last_tokens)
        return {"wav_b64": base64.b64encode(W.wav_bytes(pcm)).decode(), "seconds": round(len(pcm) / 16000, 1)}

    def decode(self, wav_b64: str, passphrase: str = "") -> dict:
        import io
        pcm, rate = W.read_wav(io.BytesIO(base64.b64decode(wav_b64)))
        cfg = W.config_for_rate(rate)
        try:
            blob = W.decode_bytes(pcm, cfg)
        except ValueError:
            raise ValueError("No Frozen AI tones found in that sound file.") from None
        if S.is_sealed(blob):
            chans = self.vault.channel_keys() if self.vault else {}
            toks = S.open_sealed(blob, passphrase=passphrase or None, channels=chans)
            return {"text": "".join(toks), "locked": True}
        return {"text": "".join(W.decode_tokens(pcm, cfg)), "locked": False}

    # ------------------------------------------------------------ phone and PC
    def set_pc(self, url: str, code: str) -> dict:
        url = (url or "").strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            url = "http://" + url
        if url.endswith("/v1"):
            url = url[:-3]
        self.settings.update(pc_url=url, pc_code=" ".join((code or "").lower().split()))
        return self.status()

    def set_lan(self, on: bool) -> dict:
        if on and not self.lan_server:
            code = self.settings["lan_code"] or " ".join(secrets.choice(WORDS) for _ in range(6))
            self.settings.update(lan=True, lan_code=code)
            self.lan_server = ThreadingHTTPServer(("0.0.0.0", LAN_PORT), make_lan_handler(self))
            threading.Thread(target=self.lan_server.serve_forever, daemon=True).start()
        elif not on and self.lan_server:
            self.lan_server.shutdown()
            self.lan_server = None
            self.settings.update(lan=False)
        return self.status()

    def new_lan_code(self) -> dict:
        self.settings.update(lan_code=" ".join(secrets.choice(WORDS) for _ in range(6)))
        return self.status()


# ---------------------------------------------------------------- HTTP
CALLS = {
    "status": lambda app, a: app.status(),
    "setup": lambda app, a: app.setup(a.get("tier", "")),
    "unlock": lambda app, a: app.unlock(a.get("user", ""), a.get("pass", "")),
    "lock": lambda app, a: app.lock_vault(),
    "facts": lambda app, a: app.facts(),
    "teach": lambda app, a: app.teach(a.get("text", "")),
    "forget": lambda app, a: app.forget(a.get("text", "")),
    "wave": lambda app, a: app.wave(a.get("mode", "data"), a.get("pass", "")),
    "decode": lambda app, a: app.decode(a.get("wav_b64", ""), a.get("pass", "")),
    "set_pc": lambda app, a: app.set_pc(a.get("url", ""), a.get("code", "")),
    "set_lan": lambda app, a: app.set_lan(bool(a.get("on"))),
    "new_lan_code": lambda app, a: app.new_lan_code(),
    "set_act": lambda app, a: app.set_act(bool(a.get("on"))),
    "dido_pending": lambda app, a: app.dido_pending(),
    "dido_run": lambda app, a: app.dido_run(a.get("id", ""), a.get("pass", ""), a.get("only"), a.get("hash")),
    "dido_deny": lambda app, a: app.dido_deny(a.get("id", "")),
    "dido_undo": lambda app, a: app.dido_undo(a.get("run")),
    "dido_log": lambda app, a: app.dido_log(),
}


def friendly(e: Exception) -> str:
    if isinstance(e, WrongPassphrase):
        return "That passphrase doesn't open this vault. Check it and try again."
    return str(e) or e.__class__.__name__


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # prompts stay private: no request log
            pass

        def _local(self) -> bool:
            return self.client_address[0] in ("127.0.0.1", "::1")

        def _json(self, code: int, obj: dict):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._local():
                return self._json(403, {"error": "this page only opens on the computer running Frozen AI"})
            if self.path in ("/", "/index.html"):
                body = ui_path().read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/app/ping":
                return self._json(200, {"frozen_ai": True})
            self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._local():
                return self._json(403, {"error": "not allowed from the network"})
            # A web page in another tab can't call us: it would need this exact Origin.
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{self.server.server_address[1]}",
                                         f"http://localhost:{self.server.server_address[1]}"):
                return self._json(403, {"error": "wrong origin"})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                args = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad request"})
            name = self.path.removeprefix("/app/")
            if name == "quit":
                self._json(200, {"ok": True})
                app.quit_event.set()
                return
            if name == "chat":
                return self._chat(args)
            fn = CALLS.get(name)
            if not fn:
                return self._json(404, {"error": "unknown call"})
            try:
                self._json(200, fn(app, args))
            except Exception as e:
                self._json(400, {"error": friendly(e)})

        def _chat(self, args):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            def line(obj):
                self.wfile.write((json.dumps(obj) + "\n").encode())
                self.wfile.flush()
            try:
                done = app.chat(args.get("prompt", ""), on_token=lambda t: line({"t": t}))
                line({"done": True, **done})
            except Exception as e:
                line({"error": friendly(e)})
    return H


def make_lan_handler(app: App):
    """Phone -> PC: forwards chat requests to this PC's model, nothing else."""
    class L(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _authed(self) -> bool:
            want = (app.settings["lan_code"] or "").encode()
            got = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip().lower().encode()
            return bool(want) and secrets.compare_digest(" ".join(got.decode().split()).encode(), want)

        def _deny(self, code=401):
            body = b'{"error":"wrong or missing code"}'
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.rstrip("/") != "/v1/models" or not self._authed():
                return self._deny()
            self._proxy("GET", b"")

        def do_POST(self):
            if self.path.rstrip("/") != "/v1/chat/completions" or not self._authed():
                return self._deny()
            n = int(self.headers.get("Content-Length") or 0)
            self._proxy("POST", self.rfile.read(n))

        def _proxy(self, method: str, body: bytes):
            if app.server_state != "ready" and not app.local_url:
                return self._deny(503)
            url = app.model_url().rsplit("/v1", 1)[0] + self.path
            req = urllib.request.Request(url, data=body if method == "POST" else None, method=method,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    self.send_response(r.status)
                    self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
                    self.end_headers()
                    while True:
                        chunk = r.read1(4096) if hasattr(r, "read1") else r.read(4096)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (urllib.error.URLError, OSError):
                self._deny(502)
    return L


def already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/app/ping", timeout=1) as r:
            return json.loads(r.read()).get("frozen_ai", False)
    except Exception:
        return False


def open_window(url: str) -> None:
    """An app-style window (Edge or Chrome --app), or the normal browser."""
    candidates = []
    if os.name == "nt":
        for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                candidates += [Path(base) / "Microsoft/Edge/Application/msedge.exe",
                               Path(base) / "Google/Chrome/Application/chrome.exe"]
    else:
        for name in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge"):
            w = shutil.which(name)
            if w:
                candidates.append(Path(w))
    for c in candidates:
        if c.exists():
            try:
                subprocess.Popen([str(c), f"--app={url}", "--window-size=1100,900"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="frozen app", description="Frozen AI in an app window")
    p.add_argument("--port", type=int, default=APP_PORT)
    p.add_argument("--no-open", action="store_true", help="don't open a window")
    p.add_argument("--selftest", metavar="OUT.json", help="check this install (page and model program) and exit")
    a = p.parse_args(argv)
    if a.selftest:
        exe = find_llama_server()
        ok_exe = False
        if exe:
            try:
                flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                ok_exe = subprocess.run([exe, "--version"], capture_output=True, timeout=60, creationflags=flags).returncode == 0
            except (OSError, subprocess.SubprocessError):
                pass
        Path(a.selftest).write_text(json.dumps({"ui": ui_path().exists(), "llama_server": exe, "llama_server_runs": ok_exe,
                                                "ram_gb": round(tiers.total_ram_gb(), 1)}))
        return
    url = f"http://127.0.0.1:{a.port}/"
    if already_running(a.port):
        open_window(url)
        return
    app = App()
    if app.settings["tier"]:
        app.start_model()
    if app.settings["lan"]:
        try:
            app.set_lan(True)
        except OSError:
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not a.no_open:
        open_window(url)
    print(f"Frozen AI is open at {url}  (close it from Settings > Quit, or press Ctrl-C here)")
    try:
        app.quit_event.wait()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        app.stop()


if __name__ == "__main__":
    main()
