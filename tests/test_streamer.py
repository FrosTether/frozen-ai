import unittest
from frozen_ai.streamer import summary


class StreamTests(unittest.TestCase):
    valid = dict(schema="graysons-session-v1", platform="Twitch", seconds=3600,
                 cap_atoms="3300000000000000", observer_height=None)

    def test_report(self):
        report = summary(dict(self.valid, receiver="DO_NOT_SEND", title="DO_NOT_SEND"))
        self.assertIn("12 complete", report)
        self.assertIn("No payout", report)
        self.assertNotIn("DO_NOT_SEND", report)

    def test_reject(self):
        for patch in [dict(seconds=True), dict(seconds=-1), dict(seconds=86401),
                      dict(cap_atoms="3300000008241991"), dict(observer_height=-1),
                      dict(platform="untrusted text"), dict(schema="other")]:
            with self.assertRaises(ValueError):
                summary(dict(self.valid, **patch))
