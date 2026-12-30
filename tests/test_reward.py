import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from frozen_ai import reward as RW


class Model:
    """Stands in for a model server: greedy, so the same question gets the same answer."""

    def __init__(self, drift=""):
        self.drift, self.seen = drift, []

    def chat(self, messages, max_tokens=512, temperature=0.7):
        self.seen.append(messages)
        q = messages[-1]["content"]
        return f"A short answer about: {q}{self.drift}"


class Liar(Model):
    def chat(self, messages, **kw):
        self.seen.append(messages)
        return "Bananas are a kind of weather that sings at night."


def addr(n):
    return hashlib.sha256(bytes([n])).hexdigest()


class RewardTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.model = Path(self.td.name) / "brain.gguf"
        self.model.write_bytes(b"pinned weights")
        sha = hashlib.sha256(b"pinned weights").hexdigest()
        self.r = RW.make_round("ab" * 32, "cd" * 32, 100, 112, sha, 1_000_000_001, 1)
        self.deadline = "ef" * 32

    def tearDown(self):
        self.td.cleanup()

    def claim(self, n, model=None):
        return RW.prove(self.r, addr(n), model or Model(), self.model)

    def test_questions_depend_on_round_and_address(self):
        q1 = RW.questions(self.r, addr(1))
        self.assertEqual(q1, RW.questions(dict(self.r), addr(1)))
        self.assertEqual(len(q1), 8)
        self.assertNotEqual(q1, RW.questions(self.r, addr(2)))
        later = dict(self.r, seed_block="ce" * 32)
        self.assertNotEqual(q1, RW.questions(later, addr(1)))

    def test_bad_rounds_are_refused(self):
        for change in ({"kind": "x"}, {"seed_block": "0" * 64}, {"deadline": 100}, {"checks": 9},
                       {"pot": 0}, {"network": "AB" * 32}):
            with self.assertRaises(RW.RewardError):
                RW.check_round(dict(self.r, **change))
        with self.assertRaises(RW.RewardError):
            RW.check_round(dict(self.r, extra=1))

    def test_prove_needs_the_pinned_model_and_sends_only_public_questions(self):
        other = Path(self.td.name) / "other.gguf"
        other.write_bytes(b"different weights")
        with self.assertRaises(RW.RewardError):
            RW.prove(self.r, addr(1), Model(), other)
        m = Model()
        # The vault must never be touched while proving.
        with patch("frozen_ai.vault.Vault.open", side_effect=AssertionError("vault opened")):
            c = RW.prove(self.r, addr(1), m, self.model)
        self.assertEqual(set(c), {"kind", "round", "address", "answers"})
        qs = RW.questions(self.r, addr(1))
        for msgs, q in zip(m.seen, qs):
            self.assertEqual(msgs, [{"role": "system", "content": RW.SYSTEM}, {"role": "user", "content": q}])

    def test_honest_runners_pass_and_cheats_earn_nothing(self):
        honest = self.claim(1)
        drifted = self.claim(2, Model(drift=" Mostly."))  # small hardware drift still matches
        faked = self.claim(3, Liar())
        copied = dict(honest, address=addr(4))  # someone else's answers under a new address
        again = self.claim(1)  # a second claim for an address that already passed
        stale = dict(self.claim(5), round="00" * 31 + "01")
        empty = dict(self.claim(6), answers=[""] * 8)
        v = RW.check(self.r, [honest, drifted, faked, copied, again, stale, empty, "junk"],
                     Model(), self.model, self.deadline)
        self.assertEqual([x.ok for x in v], [True, True, False, False, False, False, False, False])
        self.assertIn("doesn't match", v[2].why)
        self.assertIn(v[3].why, ("same answers as another claim",))
        self.assertEqual(v[4].why, "this address already has a passing claim")
        self.assertEqual(v[5].why, "claim is for another round")
        self.assertEqual(v[6].why, "an answer is empty")
        # A copy under a new address fails on the checks alone, too.
        alone = RW.check(self.r, [copied], Model(), self.model, self.deadline)
        self.assertIn("doesn't match", alone[0].why)

    def test_a_bad_first_claim_cant_block_the_real_runner(self):
        fake_for_them = self.claim(1, Liar())
        real = self.claim(1)
        v = RW.check(self.r, [fake_for_them, real], Model(), self.model, self.deadline)
        self.assertEqual([x.ok for x in v], [False, True])

    def test_checks_follow_the_deadline_block(self):
        c = self.claim(1)
        p = RW.picks(self.r, c, self.deadline)
        self.assertEqual(len(p), 3)
        self.assertEqual(p, RW.picks(self.r, c, self.deadline))
        other = {tuple(RW.picks(self.r, c, hashlib.sha256(bytes([n])).hexdigest())) for n in range(20)}
        self.assertGreater(len(other), 1)

    def test_sheet_splits_the_pot_and_keeps_every_atom(self):
        v = RW.check(self.r, [self.claim(n) for n in (3, 1, 2)], Model(), self.model, self.deadline)
        text = RW.sheet(self.r, v)
        lines = text.splitlines()
        self.assertEqual(lines[:4], [RW.SHEET_FIRST_LINE, f"round={RW.round_id(self.r)}", "part=training", "start=1"])
        pays = [l.split("=", 1)[1].split() for l in lines[4:]]
        self.assertEqual([p[0] for p in pays], sorted(addr(n) for n in (1, 2, 3)))
        self.assertEqual(sum(int(p[1]) for p in pays), self.r["pot"])
        self.assertEqual([int(p[1]) for p in pays], [333_333_334, 333_333_334, 333_333_333])
        with self.assertRaises(RW.RewardError):
            RW.sheet(self.r, [RW.Verdict(addr(1), False, "x")])


if __name__ == "__main__":
    unittest.main()
