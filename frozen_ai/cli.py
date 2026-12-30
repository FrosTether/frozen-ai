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
                pcm = (W.encode_compact(rep.text) if a.wave == "compact" else
                       W.encode_tokens(rep.tokens) if a.wave == "data" else W.music_tokens(rep.tokens))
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
    if a.mode == "compact":
        return W.encode_compact("".join(tokens), cfg)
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
    if W.is_compact(blob):
        toks = [W.unpack_compact(blob)]
    elif S.is_sealed(blob):
        if blob[3] == S.MODE_PASS:
            toks = S.open_sealed(blob, passphrase=_wave_pass())
        else:
            toks = S.open_sealed(blob, channels=Vault.open(_user(a), _pass()).channel_keys())
    else:
        toks = [c.decode("utf-8", errors="replace") for c in chunks]
    print("".join(toks))
    if a.show_tokens:
        print(toks)


def cmd_council(a):
    from . import council as C
    if a.action == "init":
        try:
            p = C.write_default(force=a.force)
        except FileExistsError as e:
            sys.exit(f"error: {e}")
        print(f"Wrote {p}. Edit seats, models and roles there; keys stay in environment variables.")
        return
    seats = C.load_seats()
    if a.action == "check":
        for seat, status in C.check(seats):
            print(f"{seat:8} {status}")
        return
    question = " ".join(a.question) if a.question else sys.stdin.read().strip()
    if not question:
        sys.exit("error: ask a question, e.g.  frozen council ask \"should I ...?\"")
    only = [x.strip() for x in a.seats.split(",")] if a.seats else None
    print("Asking the council (only your question is sent; your vault stays here)...", file=sys.stderr)
    ops = C.convene(question, seats, only=only, timeout=a.timeout)
    summary = ""
    if not a.no_clerk and a.local and a.local != "none":
        try:
            summary = C.clerk_summary(question, ops, Backend(a.local))
        except BackendError as e:
            summary = f"(your local model is offline, so no summary: {e})"
    text = C.render(question, ops, summary)
    print(text)
    if a.wave:
        # Fewest tones: the clerk's summary when there is one, else everything.
        pcm = W.encode_compact(summary if summary and not summary.startswith("(") else text)
        W.write_wav(a.wave, pcm)
        print(f"\nwave saved: {a.wave} ({len(pcm) / W.DEFAULT.rate:.1f} s, compact)")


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


def _load_json(path) -> dict:
    import json
    return json.loads(Path(path).read_text("utf-8"))


def _save_json(path, obj) -> None:
    from .token import _write, canonical
    _write(Path(path), canonical(obj) + b"\n")


def _examples(a, v) -> list:
    if a.ask or a.answer:
        if not (a.ask and a.answer):
            sys.exit("give both --ask and --answer")
        return [[{"role": "user", "content": a.ask}, {"role": "assistant", "content": a.answer}]]
    if a.file:
        import json
        return [json.loads(line)["messages"] for line in Path(a.file).read_text("utf-8").splitlines() if line.strip()]
    sys.exit("give --ask and --answer, or --file examples.jsonl")


def cmd_token(a):
    from . import token as T
    from .node import NodeError
    try:
        _token(a, T)
    except (T.TokenError, NodeError, KeyError) as e:
        sys.exit(f"error: {e}")
    except ConnectionError as e:
        sys.exit(f"error: no test-chain node on 127.0.0.1:{a.port} ({e})")


OUT_NAMES = {"start": "frozen-token-invite.json", "give": "contribution.json", "withdraw": "withdrawal.json",
             "send": "transfer.json", "dataset": "training-set.jsonl"}


def _notarize(a, led, T) -> dict:
    """Icelink for a hash of the ledger until a block carries it. A block keeps
    only the 32 best proofs, so one proof could be crowded out; keep making them."""
    import subprocess
    import time
    if not a.bin_dir:
        sys.exit("not on the chain yet. Give --bin-dir (the folder with frostweaver) to make the icelinker proofs")
    print("Making icelinker proofs until a block carries this ledger. It usually takes five to ten minutes.", flush=True)
    proof = subprocess.Popen([str(Path(a.bin_dir) / "frostweaver"), str(a.port), T.anchor_lock(led.state.tip), "--icelink"],
                             stdout=subprocess.DEVNULL)
    try:
        for _ in range(4 * 60):
            time.sleep(15)
            rec = led.find_anchor(a.port)
            if rec:
                return rec
            if proof.poll() is not None:
                break
        sys.exit("no block carried this ledger yet; run the command again")
    finally:
        proof.terminate()
        proof.wait()


def _token(a, T):
    act = a.action
    a.out = a.out or OUT_NAMES.get(act)
    if act == "check":  # needs no vault
        led = T.Ledger(a.ledger)
        st = led.state
        print(f"{len(st.hashes)} entries, all signatures and rules are good.")
        print(f"Issued {T.show(st.issued)} of {T.show(T.CAP)} FZT. {len(st.accepted())} examples accepted.")
        if a.no_node:
            print("Not checked against the chain (--no-node).")
        else:
            print(f"{led.check_chain(a.port)} block reference(s) match your own node.")
            if st.settled and not (st.anchors and st.anchors[-1][0] >= st.settled[-1][0]):
                print("The last settlement is not notarized on the chain yet.")
        return

    if act == "anchor":
        led = T.Ledger(a.ledger)
        v = Vault.open(_user(a), _pass())
        rec = led.find_anchor(a.port) or _notarize(a, led, T)
        wallet = T.Wallet.from_vault(v)
        led = T.Ledger(a.ledger)  # it may have grown while we waited
        led.append(wallet.sign(rec), wallet)
        print(f"Block {rec['height']} notarizes this ledger up to entry {rec['upto']}.")
        return

    v = Vault.open(_user(a), _pass())
    if act == "address":
        print(T.Wallet.from_vault(v).address)
    elif act == "start":
        led = T.Ledger.create(a.ledger, v, a.port, gap=a.gap)
        _save_json(a.out, led.invite())
        print(f"Started a test token ledger in {a.ledger}. No FZT exists yet.")
        print(f"Send {a.out} to people who want to contribute. Its code is {T.invite_code(led.state)}; tell them that separately.")
    elif act == "give":
        invite = T.read_invite(_load_json(a.invite))
        examples = _examples(a, v)
        for ex in examples:
            T.check_messages(ex)
            for m in ex:
                print(f"  {m['role']}: {m['content']}")
            print()
            found = T.private_things(ex)
            if found and not a.allow_private:
                sys.exit(f"This looks like it contains {', '.join(found)}. Remove it, or add --allow-private if you are sure.")
        print(f"The trainer with code {T.invite_code(invite)} will be able to read this and train a model on it.")
        print("You can withdraw it later, but a model already trained on it can't unlearn it.")
        if not a.yes and input("Share it? Type yes: ").strip().lower() != "yes":
            sys.exit("Nothing was shared.")
        _save_json(a.out, T.contribute(examples, invite, v))
        print(f"Encrypted {len(examples)} example(s) into {a.out}. Send that file to the trainer.")
    elif act == "given":
        for g in v.data.get("token_given", []):
            print(f"{g['blob'][:12]}  {g['text']}")
    elif act == "withdraw":
        _save_json(a.out, T.withdraw(a.what[0] if a.what else "", v))
        print(f"Send {a.out} to the trainer. They must delete that example and stop using it.")
    elif act == "send":
        if len(a.what) != 2:
            sys.exit("usage: frozen token send ADDRESS AMOUNT --ledger DIR --out FILE")
        _save_json(a.out, T.transfer(a.what[0], T.parse_amount(a.what[1]), T.Ledger(a.ledger).state, v))
        print(f"Signed. Send {a.out} to the trainer to put it in the ledger.")
    elif act == "balance":
        who = a.what[0] if a.what else T.Wallet.from_vault(v).address
        print(f"{T.show(T.Ledger(a.ledger).state.balances.get(who, 0))} FZT (test token, no value)")
    elif act == "receive":
        led = T.Ledger(a.ledger)
        for name in a.what:
            print(led.receive(_load_json(name), v))
    elif act == "review":
        led = T.Ledger(a.ledger)
        blobs = led.waiting()
        for blob, score in led.scores(blobs, v).items():
            print(f"[{blob[:12]}] new phrases: {score}")
            for m in led.read(blob, v):
                print(f"  {m['role']}: {m['content']}")
        print(f"{len(blobs)} waiting.")
    elif act == "accept":
        led = T.Ledger(a.ledger)
        for blob, paid in led.settle(a.what, v, a.port).items():
            print(f"[{blob[:12]}] " + (f"{T.show(paid)} FZT" if paid else "rejected: nothing new in it"))
        print("Now notarize it: frozen token anchor")
    elif act == "reject":
        print(f"Rejected and deleted {T.Ledger(a.ledger).reject(a.what, v)} example(s).")
    elif act == "dataset":
        print(f"Wrote {T.Ledger(a.ledger).export(Path(a.out), v)} examples to {a.out}. "
              "It is NOT encrypted: delete it after training.")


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
            s.add_argument("--wave", choices=["data", "compact", "music", "sealed"])
            s.add_argument("--channel", help="paired channel for --wave sealed")
            s.add_argument("--wave-dir", default="frozen-waves")
        else:
            s.add_argument("--host", default="127.0.0.1")
            s.add_argument("--port", type=int, default=8723)
            s.add_argument("--worker", action="store_true", help="enable local self-attested rehearsal receipts")
            s.add_argument("--model-file", help="locally pinned model artifact; required with --worker")
            s.add_argument("--model-name", help="backend model name; required with --worker")
        s.set_defaults(fn=fn)

    s = sub.add_parser("council", help="FrozenGPT: ask Gemini, Claude, Grok and an open model; you decide")
    s.add_argument("action", choices=["init", "check", "ask"])
    s.add_argument("question", nargs="*")
    s.add_argument("--seats", help="comma list, e.g. gemini,claude (default: every enabled seat)")
    s.add_argument("--local", default=DEFAULT_LOCAL, help="your own model, for the clerk's summary ('none' to skip)")
    s.add_argument("--no-clerk", action="store_true", help="show the answers only, no local summary")
    s.add_argument("--wave", metavar="OUT.wav", help="also save the result as compact tones")
    s.add_argument("--timeout", type=float, default=120.0)
    s.add_argument("--force", action="store_true", help="with init: overwrite council.json")
    s.set_defaults(fn=cmd_council)
    s = sub.add_parser("wave", help="turn text into tones or decode a WAV")
    s.add_argument("action", choices=["encode", "decode"])
    s.add_argument("file", nargs="?", help="WAV to decode")
    s.add_argument("--text", nargs="*")
    s.add_argument("--out", default="frozen.wav")
    s.add_argument("--mode", choices=["data", "compact", "music"], default="data")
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

    s = sub.add_parser("token", help="prototype FZT test token: give encrypted training examples, review and pay for them")
    s.add_argument("action", choices=["start", "receive", "review", "accept", "reject", "anchor", "dataset",
                                      "give", "given", "withdraw", "address", "balance", "send", "check"])
    s.add_argument("what", nargs="*", help="files (receive), example ids (accept, reject, withdraw), or ADDRESS AMOUNT (send)")
    s.add_argument("--ledger", default="frozen-token", help="ledger folder")
    s.add_argument("--port", type=int, default=35534, help="your own OM-REHEARSAL node")
    s.add_argument("--invite", default="frozen-token-invite.json", help="give: the trainer's invite file")
    s.add_argument("--ask", help="give: the question")
    s.add_argument("--answer", help="give: the answer the model should learn")
    s.add_argument("--file", help='give: JSONL, one {"messages": [...]} per line')
    s.add_argument("--yes", action="store_true", help="give: skip the question")
    s.add_argument("--allow-private", action="store_true", help="give: share even if it looks private")
    s.add_argument("--out", help="file to write")
    s.add_argument("--bin-dir", help="anchor: folder with frostweaver")
    s.add_argument("--gap", type=int, default=12, help="start: blocks between settlements")
    s.add_argument("--no-node", action="store_true", help="check: skip the chain")
    s.set_defaults(fn=cmd_token)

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
