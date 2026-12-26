"""`frozen` command line."""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from . import tiers
from . import wave as W
from .backend import Backend, BackendError
from .vault import Vault, VaultError

DEFAULT_LOCAL = os.environ.get("FROZEN_LOCAL", "http://127.0.0.1:8080/v1")
DEFAULT_UP = os.environ.get("FROZEN_UPSTREAM")  # e.g. http://192.168.1.20:8080/v1 (your PC)


def _pass(confirm: bool = False) -> str:
    pw = os.environ.get("FROZEN_PASS")
    if pw:
        return pw
    pw = getpass.getpass("Vault passphrase: ")
    if confirm and getpass.getpass("Again: ") != pw:
        sys.exit("passphrases did not match")
    return pw


def _user(a) -> str:
    return a.user or os.environ.get("FROZEN_USER") or getpass.getuser()


def _router(a):
    from .router import Router
    local = Backend(a.local) if a.local and a.local != "none" else None
    up = Backend(a.upstream) if a.upstream else None
    return Router(local, up, prefer=a.prefer)


def cmd_tiers(a):
    print(tiers.describe())


def cmd_init(a):
    v = Vault.create(_user(a), _pass(confirm=True), light=a.light)
    print(f"Created an encrypted vault for {v.user} at {v.path}")


def cmd_teach(a):
    f = Vault.open(_user(a), _pass()).teach(" ".join(a.text))
    print(f"Remembered [{f['id']}]: {f['text']}")


def cmd_facts(a):
    for f in Vault.open(_user(a), _pass()).facts:
        print(f"[{f['id']}] {f['text']}")


def cmd_recall(a):
    for hit in Vault.open(_user(a), _pass()).recall(" ".join(a.query), k=a.k):
        print(f"{hit['score']:6.2f}  {hit['kind']:4}  {hit['text'][:160]}")


def cmd_forget(a):
    v = Vault.open(_user(a), _pass())
    if a.all:
        v.wipe()
        print("Erased every note and the chat history in this vault.")
    else:
        print(f"Forgot {v.forget(' '.join(a.what))} note(s).")


def cmd_chat(a):
    from .engine import Engine
    v = Vault.open_or_create(_user(a), _pass())
    eng = Engine(v, _router(a))
    print("Frozen AI. Type 'remember: ...' to teach it, 'forget: ...' to remove a note, Ctrl-D to quit.")
    n = 0
    while True:
        try:
            prompt = input("\nyou> ").strip()
        except EOFError:
            print()
            return
        if not prompt:
            continue
        print("ai > ", end="", flush=True)
        try:
            rep = eng.ask(prompt, on_token=lambda t: print(t, end="", flush=True), max_tokens=a.max_tokens)
        except BackendError as e:
            print(f"\n[{e}]")
            continue
        tag = f"  [{rep.route}"
        if rep.learned:
            tag += f", learned: {rep.learned}"
        if rep.forgot:
            tag += f", forgot {rep.forgot}"
        print(tag + "]")
        if a.wave:
            n += 1
            if a.wave == "sealed":
                from . import seal as S
                key, kid = v.channel(a.channel)
                pcm = W.encode_bytes(S.seal_with_channel(rep.tokens, key, kid))
            else:
                pcm = W.encode_tokens(rep.tokens) if a.wave == "data" else W.music_tokens(rep.tokens)
            out = Path(a.wave_dir) / f"reply-{n:03d}.wav"
            out.parent.mkdir(parents=True, exist_ok=True)
            W.write_wav(out, pcm)
            print(f"  wave saved: {out}")


def cmd_serve(a):
    from .server import serve
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("Warning: passphrases travel in each request; only listen beyond this device behind a VPN or TLS.")
    router = _router(a)
    try:
        if a.worker:
            from .integrity import sha256_file, verify
            from .worker import WorkerIdentity
            if a.host not in ("127.0.0.1", "localhost") or router.local is None or router.upstream is not None:
                raise ValueError("worker mode requires loopback and no upstream model")
            router.local.restrict_to_loopback()
            if not a.model_file or not a.model_name:
                raise ValueError("--worker requires --model-file and --model-name")
            ok, result = verify(Path(a.model_file))
            if not ok:
                raise ValueError(result)
            digest = sha256_file(Path(a.model_file))
            if result != f"OK {digest}":
                raise ValueError("model changed during verification")
            router.local.model = a.model_name
            httpd = serve(router, a.host, a.port, a.model_name,
                          worker=WorkerIdentity.load_or_create(), model_sha256=digest)
        else:
            if a.model_file or a.model_name:
                raise ValueError("--model-file and --model-name require --worker")
            httpd = serve(router, a.host, a.port)
    except (ValueError, OSError) as e:
        sys.exit(f"Frozen AI: {e}")
    print(f"Frozen AI listening on http://{a.host}:{a.port}/v1 (OpenAI-compatible). Ctrl-C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def _wave_pass(confirm: bool = False) -> str:
    pw = os.environ.get("FROZEN_WAVE_PASS")
    if pw:
        return pw
    pw = getpass.getpass("Tone passphrase (share it with the other device): ")
    if confirm and getpass.getpass("Again: ") != pw:
        sys.exit("passphrases did not match")
    return pw


def seal_pcm(tokens, a, cfg):
    """Tones for a reply: plain, music, or sealed (encrypted first)."""
    from . import seal as S
    if getattr(a, "seal_channel", None):
        key, kid = Vault.open(_user(a), _pass()).channel(a.seal_channel)
        return W.encode_bytes(S.seal_with_channel(tokens, key, kid), cfg)
    if getattr(a, "seal_pass", False):
        return W.encode_bytes(S.seal_with_passphrase(tokens, _wave_pass(confirm=True)), cfg)
    return W.encode_tokens(tokens, cfg) if a.mode == "data" else W.music_tokens(tokens)


def cmd_wave(a):
    from . import seal as S
    cfg = W.FAST if a.fast else W.DEFAULT
    if a.action == "encode":
        if a.send_file:  # raw bytes, e.g. a public key or handshake sent by sound
            pcm = W.encode_bytes(Path(a.send_file).read_bytes(), cfg)
            W.write_wav(a.out, pcm, cfg.rate)
            print(f"wrote {a.out} ({len(pcm) / cfg.rate:.1f} s)")
            return
        text = " ".join(a.text) if a.text else sys.stdin.read()
        toks = text.split(" ")
        toks = [t if i == 0 else " " + t for i, t in enumerate(toks)]  # word-level tokens
        pcm = seal_pcm(toks, a, cfg)
        W.write_wav(a.out, pcm, cfg.rate)
        kind = "sealed" if (a.seal_channel or a.seal_pass) else a.mode
        print(f"wrote {a.out} ({len(pcm) / cfg.rate:.1f} s, {len(toks)} tokens, {kind})")
        return
    pcm, rate = W.read_wav(a.file)
    rcfg = W.config_for_rate(rate, a.fast)
    chunks = W.decode_chunks(pcm, rcfg)
    blob = b"".join(chunks)
    if a.raw_out:
        Path(a.raw_out).write_bytes(blob)
        print(f"saved {len(blob)} bytes to {a.raw_out}")
        return
    if S.is_sealed(blob):
        if blob[3] == S.MODE_PASS:
            toks = S.open_sealed(blob, passphrase=_wave_pass())
        else:
            toks = S.open_sealed(blob, channels=Vault.open(_user(a), _pass()).channel_keys())
    else:
        toks = [c.decode("utf-8", errors="replace") for c in chunks]
    print("".join(toks))
    if a.show_tokens:
        print(toks)


def cmd_key(a):
    from . import seal as S
    v = Vault.open(_user(a), _pass())
    if a.action == "mine":
        Path(a.out).write_bytes(S.public_key_bytes(v.identity()))
        print(f"Your public key is in {a.out}. It is safe to share; send it to the other device.")
    elif a.action == "join":
        key, kx = S.join(Path(a.file).read_bytes())
        ch = v.add_channel(a.name, key)
        Path(a.out).write_bytes(kx)
        print(f"Paired as {a.name!r}. Send {a.out} back to them.")
        print(f"Check code: {ch['code']}  (their screen must show the same code)")
    elif a.action == "accept":
        key = S.accept(v.identity(), Path(a.file).read_bytes())
        ch = v.add_channel(a.name, key)
        print(f"Paired as {a.name!r}. Check code: {ch['code']}  (must match the other device)")
    else:
        for name, ch in v.data.get("channels", {}).items():
            print(f"{name:16} check code {ch['code']}")


def cmd_node(a):
    from . import node as N
    if a.action == "status":
        try:
            st = N.status(a.port)
        except (OSError, N.NodeError) as e:
            sys.exit(f"no node answering on 127.0.0.1:{a.port}: {e}")
        print(f"{st['network']}: next height {st['next_height']}, {st['blocks']} blocks, issued {st['issued']}")
        return
    if not a.bin_dir:
        sys.exit("give --bin-dir: the folder with qoin-node and icelynx from a frost-qore build")
    cfg = N.NodeConfig(bin_dir=Path(a.bin_dir), network=a.network, port=a.port,
                       viewer=None if a.no_viewer else a.viewer, cores=a.cores)
    try:
        N.run(cfg)
    except N.NodeError as e:
        sys.exit(f"error: {e}")


def cmd_export(a):
    n = Vault.open(_user(a), _pass()).export_training(Path(a.out))
    print(f"Wrote {n} examples to {a.out}. It is NOT encrypted: keep it on your own device.")


def cmd_pin(a):
    from .integrity import pin
    print(pin(Path(a.model)))


def cmd_verify(a):
    from .integrity import verify
    ok, msg = verify(Path(a.model))
    print(msg)
    sys.exit(0 if ok else 1)


def main(argv=None):
    p = argparse.ArgumentParser(prog="frozen", description="Frozen AI: open source, private, runs on your own devices")
    p.add_argument("--user", help="vault owner (default: $FROZEN_USER or your login)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("tiers", help="what this device can run").set_defaults(fn=cmd_tiers)
    s = sub.add_parser("init", help="create your encrypted vault"); s.add_argument("--light", action="store_true", help="faster unlock for old phones"); s.set_defaults(fn=cmd_init)
    s = sub.add_parser("teach", help="remember a fact"); s.add_argument("text", nargs="+"); s.set_defaults(fn=cmd_teach)
    sub.add_parser("facts", help="list what it remembers").set_defaults(fn=cmd_facts)
    s = sub.add_parser("recall", help="search your notes"); s.add_argument("query", nargs="+"); s.add_argument("-k", type=int, default=5); s.set_defaults(fn=cmd_recall)
    s = sub.add_parser("forget", help="remove notes"); s.add_argument("what", nargs="*"); s.add_argument("--all", action="store_true"); s.set_defaults(fn=cmd_forget)

    for name, fn in (("chat", cmd_chat), ("serve", cmd_serve)):
        s = sub.add_parser(name)
        s.add_argument("--local", default=DEFAULT_LOCAL, help="model server on this device ('none' for a relay device)")
        s.add_argument("--upstream", default=DEFAULT_UP, help="your bigger node for hard questions")
        s.add_argument("--prefer", choices=["auto", "local", "upstream"], default="auto")
        if name == "chat":
            s.add_argument("--max-tokens", type=int, default=512)
            s.add_argument("--wave", choices=["data", "music", "sealed"])
            s.add_argument("--channel", help="paired channel for --wave sealed")
            s.add_argument("--wave-dir", default="frozen-waves")
        else:
            s.add_argument("--host", default="127.0.0.1")
            s.add_argument("--port", type=int, default=8723)
            s.add_argument("--worker", action="store_true", help="enable local self-attested rehearsal receipts")
            s.add_argument("--model-file", help="locally pinned model artifact; required with --worker")
            s.add_argument("--model-name", help="backend model name; required with --worker")
        s.set_defaults(fn=fn)

    s = sub.add_parser("wave", help="turn text into tones or decode a WAV")
    s.add_argument("action", choices=["encode", "decode"])
    s.add_argument("file", nargs="?", help="WAV to decode")
    s.add_argument("--text", nargs="*")
    s.add_argument("--out", default="frozen.wav")
    s.add_argument("--mode", choices=["data", "music"], default="data")
    s.add_argument("--fast", action="store_true")
    s.add_argument("--show-tokens", action="store_true")
    s.add_argument("--seal-channel", help="encrypt for a paired channel before turning into tones")
    s.add_argument("--seal-pass", action="store_true", help="encrypt with a shared passphrase first")
    s.add_argument("--send-file", help="encode: send this file's raw bytes as tones (a key or handshake)")
    s.add_argument("--raw-out", help="decode: save the raw bytes (for a key or handshake)")
    s.set_defaults(fn=cmd_wave)

    s = sub.add_parser("key", help="pair two devices for encrypted tones (X25519 + ML-KEM-768)")
    s.add_argument("action", choices=["mine", "join", "accept", "list"])
    s.add_argument("name", nargs="?", help="channel name (join/accept)")
    s.add_argument("file", nargs="?", help="their public key (join) or handshake (accept)")
    s.add_argument("--out", default="frozen.fzpk")
    s.set_defaults(fn=cmd_key)

    s = sub.add_parser("node", help="dual use: run a FrostQore verifying node + IceLynx next to the AI (test network only)")
    s.add_argument("action", choices=["run", "status"])
    s.add_argument("--bin-dir", help="folder with qoin-node and icelynx")
    s.add_argument("--network", default="OM-REHEARSAL")
    s.add_argument("--port", type=int, default=35534)
    s.add_argument("--viewer", default="127.0.0.1:8088")
    s.add_argument("--no-viewer", action="store_true")
    s.add_argument("--cores", type=int, default=1, help="CPU cores the node may use")
    s.set_defaults(fn=cmd_node)

    s = sub.add_parser("export", help="write your own data as JSONL for a personal adapter"); s.add_argument("out"); s.set_defaults(fn=cmd_export)
    s = sub.add_parser("pin", help="record a model file's SHA-256"); s.add_argument("model"); s.set_defaults(fn=cmd_pin)
    s = sub.add_parser("verify", help="check a model file against its pin"); s.add_argument("model"); s.set_defaults(fn=cmd_verify)

    a = p.parse_args(argv)
    try:
        a.fn(a)
    except VaultError as e:
        sys.exit(f"error: {e}")
    except Exception as e:  # SealError, bad WAV, missing file: short message, no traceback
        from .seal import SealError
        if isinstance(e, (SealError, ValueError, FileNotFoundError)):
            sys.exit(f"error: {e}")
        raise


if __name__ == "__main__":
    main()
