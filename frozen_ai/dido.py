"""`dido`: approve Frozen AI's dino/act requests, like sudo.

    dido list                 what Frozen AI is waiting to do
    dido show ID              the steps of one request
    dido run ID [--only 1,3]  run it (asks for your vault passphrase, every time)
    dido deny ID              say no
    dido undo [RUN]           put the last run back (or a named one)
    dido log                  what ran, and what was undone
    dido where                your workspace folder
    dido window HOURS         how long runs can be undone (default 24); then their keys are thrown away
    dido do ACTION key=value  ask for an action yourself, then approve it

Approving always means typing your passphrase at the prompt. $FROZEN_PASS is
never used for it, so a script or a model can't approve on its own.

Forward secrecy: each run's undo data is sealed with its own throwaway key.
When you undo a run, or its undo window ends, the key is destroyed, so nobody
can read what that run changed, even with your passphrase.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import time

from .dino import ACTIONS, ActError, Dino, workspace_root
from .vault import Vault, VaultError, WrongPassphrase


def _user(a) -> str:
    return a.user or os.environ.get("FROZEN_USER") or getpass.getuser()


def _open(a) -> Vault:
    from .cli import _pass
    return Vault.open(_user(a), _pass())


def print_plan(plan: dict, out=None) -> None:
    out = out or sys.stdout
    who = "Frozen AI is" if plan.get("from") == "frozen-ai" else "You are"
    print(f"\n[dido] {who} asking for kernel access (request {plan['id']}):", file=out)
    if plan.get("goal"):
        print(f"       goal: {plan['goal']}", file=out)
    for i, s in enumerate(plan["steps"], 1):
        print(f"  {i}. {s['preview']}", file=out)
        if s.get("why"):
            print(f"     why: {s['why']}", file=out)


def ask_and_run(d: Dino, plan: dict, only: list[int] | None = None, prompt=getpass.getpass) -> dict | None:
    """Show the request and ask for the passphrase, like sudo. Enter alone says not now."""
    print_plan(plan)
    pw = prompt(f"[dido] passphrase for {d.vault.user} to run it (Enter = not now): ")
    if not pw:
        print(f"[dido] Not run. It's waiting: `dido run {plan['id']}` or `dido deny {plan['id']}`.")
        return None
    run = d.run(plan["id"], pw, only=only)
    print(f"[dido] Done ({run['id']}): " + "; ".join(run["done"]))
    print(f"[dido] To put it back: dido undo {run['id']} (for {d.window() / 3600:g} hours)")
    return run


def _only(s: str | None) -> list[int] | None:
    if not s:
        return None
    try:
        return [int(x) for x in s.replace(" ", "").split(",") if x]
    except ValueError:
        raise ActError("--only takes step numbers like 1,3") from None


def _kv(items: list[str]) -> dict:
    out = {}
    for it in items:
        if "=" not in it:
            raise ActError(f"{it!r}: write it as key=value")
        k, v = it.split("=", 1)
        out[k.strip()] = v.replace("\\n", "\n")
    return out


def main(argv=None, prompt=getpass.getpass) -> None:
    p = argparse.ArgumentParser(prog="dido", description="Approve Frozen AI's dino/act requests, like sudo.")
    p.add_argument("--user", help="vault owner (default: $FROZEN_USER or your login)")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("list", help="requests waiting for you")
    s = sub.add_parser("show", help="the steps of one request"); s.add_argument("id")
    s = sub.add_parser("run", help="approve and run a request"); s.add_argument("id"); s.add_argument("--only", help="step numbers to run, like 1,3")
    s = sub.add_parser("deny", help="say no to a request"); s.add_argument("id")
    s = sub.add_parser("undo", help="put a run back"); s.add_argument("run", nargs="?")
    sub.add_parser("log", help="what ran")
    sub.add_parser("where", help="your workspace folder")
    s = sub.add_parser("window", help="how long runs can be undone, in hours (default 24)"); s.add_argument("hours", type=float, nargs="?")
    s = sub.add_parser("do", help="ask for an action yourself: dido do file.write path=a.txt text=hi")
    s.add_argument("action", choices=sorted(ACTIONS)); s.add_argument("args", nargs="*"); s.add_argument("--why", default="")
    a = p.parse_args(argv)
    try:
        cmd = a.cmd or "list"
        if cmd == "where":
            print(workspace_root(_user(a)))
            return
        if cmd == "run":
            # The approval passphrase is typed here and opens the vault: one prompt, like sudo.
            pw = prompt(f"[dido] passphrase for {_user(a)}: ")
            d = Dino(Vault.open(_user(a), pw))
            print_plan(d.get(a.id))
            run = d.run(a.id, pw, only=_only(a.only))
            print(f"[dido] Done ({run['id']}): " + "; ".join(run["done"]))
            print(f"[dido] To put it back: dido undo {run['id']} (for {d.window() / 3600:g} hours)")
            return
        d = Dino(_open(a))
        if cmd == "list":
            pend = d.pending()
            if not pend:
                print("[dido] Nothing is waiting.")
            for pl in pend:
                n = len(pl["steps"])
                print(f"{pl['id']}  {n} step{'s' if n != 1 else ''}  {pl['goal'] or pl['steps'][0]['preview']}")
        elif cmd == "show":
            print_plan(d.get(a.id))
        elif cmd == "deny":
            d.deny(a.id)
            print(f"[dido] Said no to {a.id}. Nothing ran.")
        elif cmd == "undo":
            r = d.undo(a.run)
            msg = f"[dido] Undid {r['id']}"
            if r["kept"]:
                msg += f". {r['kept']} change{'s were' if r['kept'] > 1 else ' was'} edited since, so I left {'them' if r['kept'] > 1 else 'it'} as it is"
            print(msg + ".")
        elif cmd == "log":
            for r in d.log():
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["ts"]))
                st = {"undone": "undone ", "expired": "sealed "}.get(r["state"], f"undo {r['undo_left_s'] // 3600:>2}h")
                print(f"{r['id']}  {when}  {st}  {'; '.join(r['done'])}")
            print("[dido] 'sealed' means the undo window passed and that run's key is gone.")
        elif cmd == "window":
            if a.hours is None:
                print(f"[dido] Runs can be undone for {d.window() / 3600:g} hours. Then their keys are thrown away.")
            else:
                d.set_window(a.hours)
                print(f"[dido] Runs can now be undone for {a.hours:g} hours.")
        elif cmd == "do":
            plan = d.request([{"action": a.action, "args": _kv(a.args), "why": a.why}], source="you")
            ask_and_run(d, plan, prompt=prompt)
    except WrongPassphrase:
        sys.exit("[dido] wrong passphrase, nothing ran")
    except VaultError as e:  # ActError is one too
        sys.exit(f"[dido] {e}")


if __name__ == "__main__":
    main()
