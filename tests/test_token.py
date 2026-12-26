import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from frozen_ai import token as T
from frozen_ai.vault import Vault

NET = "ab" * 32


class FakeChain:
    """Stands in for a qoin-node: real header layout, no proof of work."""

    def __init__(self):
        self.blocks = []

    def mine(self, extra=b""):
        prev = bytes.fromhex(self.id(-1)) if self.blocks else bytes(32)
        header = b"QOMR" + b"\x02\0\x04\x01" + len(self.blocks).to_bytes(8, "little") + bytes(8) + prev + bytes(48) + b"body"
        self.blocks.append(header + extra)

    def id(self, n):
        import hashlib
        return hashlib.sha3_256(b"WAVENOTE_TAPE_A_HDR_V2" + self.blocks[n][:104]).hexdigest()

    def rpc(self, port, cmd):
        return self.blocks[int(cmd.split()[1])].hex()

    def status(self, port):
        return {"network": "OM-REHEARSAL", "network_id": NET, "next_height": len(self.blocks),
                "tip": self.id(-1) if self.blocks else NET}


def example(answer, ask="What is it?"):
    return [{"role": "user", "content": ask}, {"role": "assistant", "content": answer}]


class TokenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.chain = FakeChain()
        for name in ("rpc", "status"):
            p = mock.patch.object(T, name, getattr(self.chain, name))
            p.start()
            self.addCleanup(p.stop)
        self.trainer, self.ann, self.bob = (
            Vault.create(n, "long enough", light=True, path=self.dir / n) for n in ("trainer", "ann", "bob"))
        self.chain.mine()
        self.led = T.Ledger.create(self.dir / "led", self.trainer, 1, gap=2)
        self.invite = T.read_invite(self.led.invite())

    def give(self, vault, *answers):
        out = T.contribute([example(a) for a in answers], self.invite, vault)
        self.led.receive(json.loads(json.dumps(out)), self.trainer)
        return [r["rec"]["body"]["blob"] for r in out["records"]]

    def notarize(self):
        self.chain.mine(bytes.fromhex(T.anchor_lock(self.led.state.tip)))
        w = T.Wallet.from_vault(self.trainer)
        self.led.append(w.sign(self.led.find_anchor(1)), w)

    def balance(self, vault):
        return self.led.state.balances.get(T.Wallet.from_vault(vault).address, 0)

    def test_earn_send_export_and_replay(self):
        a, = self.give(self.ann, "Ice is frozen water and it floats on lakes")
        b, = self.give(self.bob, "Snow is made of small ice crystals")
        self.assertEqual(self.led.state.issued, 0)
        self.led.settle([a, b], self.trainer, 1)
        self.assertEqual(self.led.state.issued, T.POT)
        self.assertEqual(self.balance(self.ann) + self.balance(self.bob), T.POT)
        self.assertGreater(self.balance(self.ann), self.balance(self.bob))
        before = self.balance(self.ann)
        to = T.Wallet.from_vault(self.bob).address
        sent = T.transfer(to, T.ATOMS, self.led.state, self.ann)
        self.assertIn("Added 1", self.led.receive(sent, self.trainer))
        self.assertEqual(self.balance(self.ann), before - T.ATOMS)
        self.assertIn("already used", self.led.receive(sent, self.trainer))  # no replay
        with self.assertRaisesRegex(T.TokenError, "not enough"):
            T.transfer(to, T.POT * 5, self.led.state, self.ann)
        self.notarize()
        out = self.dir / "set.jsonl"
        self.assertEqual(self.led.export(out, self.trainer), 2)
        self.assertIn("Ice is frozen", out.read_text())
        if os.name == "posix":
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        again = T.Ledger(self.led.dir)
        self.assertEqual(again.state, self.led.state)
        self.assertEqual(again.check_chain(1), 2)

    def test_examples_are_unreadable_without_the_trainer(self):
        blob, = self.give(self.ann, "The secret ingredient is cold smoke")
        for f in self.led.dir.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"cold smoke", f.read_bytes())
        raw = self.led.blob_path(blob).read_bytes()
        with self.assertRaises(T.TokenError):
            T.open_example(raw, T.training_identity(self.bob), self.led.state.ledger)
        for i in (0, 10, 60, len(raw) - 1):
            bad = bytearray(raw)
            bad[i] ^= 1
            with self.assertRaises(T.TokenError):
                T.open_example(bytes(bad), T.training_identity(self.trainer), self.led.state.ledger)

    def test_copies_and_withdrawn_text_earn_nothing(self):
        text = "Ice is frozen water and it floats on lakes"
        a, = self.give(self.ann, text)
        self.led.settle([a], self.trainer, 1)
        self.notarize()
        self.led.receive(T.withdraw(a, self.ann), self.trainer)
        self.assertFalse(self.led.blob_path(a).exists())
        with self.assertRaisesRegex(T.TokenError, "no accepted"):
            self.led.export(self.dir / "x", self.trainer)
        for _ in range(3):
            self.chain.mine()
        copy1, = self.give(self.bob, text)
        with self.assertRaisesRegex(T.TokenError, "nothing new"):
            self.led.settle([copy1], self.trainer, 1)
        fresh, = self.give(self.ann, "Glaciers carve wide valleys over many centuries")
        paid = self.led.settle([copy1, fresh], self.trainer, 1)
        self.assertEqual((paid[copy1], paid[fresh]), (0, T.POT))
        self.assertEqual(self.led.state.examples[copy1].state, "rejected")

    def test_minting_is_limited_by_the_chain(self):
        a, b = self.give(self.ann, "one two three four five", "six seven eight nine ten")
        self.led.settle([a], self.trainer, 1)
        for _ in range(9):
            self.chain.mine()
        with self.assertRaisesRegex(T.TokenError, "notarize"):
            self.led.settle([b], self.trainer, 1)
        self.notarize()  # lands in block 10
        with self.assertRaisesRegex(T.TokenError, "block 12"):
            self.led.settle([b], self.trainer, 1)
        self.chain.mine()
        self.chain.mine()
        self.led.settle([b], self.trainer, 1)
        self.assertEqual(self.led.state.issued, 2 * T.POT)

    def test_supply_stops_at_the_cap(self):
        a, b = self.give(self.ann, "one two three four five", "six seven eight nine ten")
        self.led.state.issued = T.CAP - 7
        self.led.settle([a], self.trainer, 1)
        self.assertEqual((self.balance(self.ann), self.led.state.issued), (7, T.CAP))
        self.notarize()
        for _ in range(3):
            self.chain.mine()
        with self.assertRaisesRegex(T.TokenError, "whole supply"):
            self.led.settle([b], self.trainer, 1)

    def test_tampering_and_impostors(self):
        a, = self.give(self.ann, "one two three four five")
        with self.assertRaises(T.TokenError):  # Bob can't withdraw Ann's example
            self.led.state.check_record(T.Wallet.from_vault(self.bob).sign(
                {"type": "withdraw", "ledger": self.led.state.ledger, "blob": a}))
        self.led.settle([a], self.trainer, 1)
        lines = [json.loads(x) for x in self.led.file.read_text().splitlines()]
        for change in (lambda e: e[2]["rec"]["body"].update(height=99),
                       lambda e: e[1]["rec"]["body"].update(size=1),
                       lambda e: e.pop(1),
                       lambda e: e[1].update(seal=e[0]["seal"])):
            bad = copy.deepcopy(lines)
            change(bad)
            self.led.file.write_text("\n".join(map(json.dumps, bad)))
            with self.assertRaises(T.TokenError):
                T.Ledger(self.led.dir)
        # Bob's own vault can't mint, even with a valid signature of his.
        rec = T.Wallet.from_vault(self.bob).sign({"type": "reject", "ledger": self.led.state.ledger, "blob": a})
        with self.assertRaisesRegex(T.TokenError, "only the trainer"):
            self.led.state.check_record(rec)

    def test_chain_check_catches_a_false_anchor(self):
        a, = self.give(self.ann, "one two three four five")
        self.led.settle([a], self.trainer, 1)
        self.chain.mine()
        self.assertIsNone(self.led.find_anchor(1))
        w = T.Wallet.from_vault(self.trainer)
        self.led.append(w.sign({"type": "anchor", "ledger": self.led.state.ledger, "upto": 2, "height": 1,
                                "block": self.chain.id(1)}), w)
        with self.assertRaisesRegex(T.TokenError, "does not notarize"):
            self.led.check_chain(1)

    def test_split_and_amounts(self):
        self.assertEqual(T.split_pot(10, [1, 1, 1]), [4, 3, 3])
        self.assertEqual(sum(T.split_pot(T.POT, [7, 11, 200, 3])), T.POT)
        self.assertEqual(T.parse_amount("12.5"), 1_250_000_000)
        for bad in ("0", "-1", "1e3", "1.123456789", ""):
            with self.assertRaises(T.TokenError):
                T.parse_amount(bad)

    def test_private_data_warning(self):
        for text in ("mail me at a@b.com", "call 555 123 4567 now", "f" * 64):
            self.assertTrue(T.private_things(example(text)), text)
        self.assertEqual(T.private_things(example("Water freezes at 0 C, or 273.15 K, since 1742.")), [])

    def test_only_the_rehearsal_chain(self):
        with mock.patch.object(T, "status", lambda port: {"network": "QTST", "network_id": NET, "next_height": 1, "tip": NET}):
            with self.assertRaises(T.NodeError):
                T.Ledger.create(self.dir / "other", self.trainer, 1)


if __name__ == "__main__":
    unittest.main()
