"""16-Dec-2026: NIFTY feed dead 14:30-15:30 IST.

TickFeed._token_list() handed its own token lists to SmartWebSocketV2.subscribe(),
which stores them by reference (input_request_dict[mode][exch] = token["tokens"])
and, on any later subscribe on the same socket, does
input_request_dict[mode][exch].extend(token["tokens"]) -- i.e. the list extends
itself. Each repeat on_open (zombie sockets during reconnects) doubled the
subscription: 16 -> 239 -> 462 -> 924 -> 1848 -> 4811 -> 9622 -> 19244 tokens, and
from 14:30 the broker closed every connection right after the oversized subscribe.

Run: python -I tools/test_feed_resubscribe_20261216.py   (no broker, no network)
"""
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _import_feed():
    from kadima import audit
    audit.log = lambda *a, **k: None          # never write to the live audit log
    from kadima import feed
    return feed


class FakeSmartWS:
    """Mimics SmartApi.smartWebSocketV2.SmartWebSocketV2.subscribe bookkeeping."""

    def __init__(self):
        self.input_request_dict = {}
        self.sent = []

    def subscribe(self, correlation_id, mode, token_list):
        self.input_request_dict.setdefault(mode, {})
        for token in token_list:
            d = self.input_request_dict[mode]
            if token['exchangeType'] in d:
                d[token['exchangeType']].extend(token["tokens"])
            else:
                d[token['exchangeType']] = token["tokens"]
        self.sent.append(sum(len(t["tokens"]) for t in token_list))


class FeedResubscribeTest(unittest.TestCase):
    def setUp(self):
        self.feed = _import_feed()
        self.tf = self.feed.TickFeed(on_tick=lambda t: None)
        self.tf.subscribe(1, ["99926000", "99926009", "1333"])
        self.tf.subscribe(3, ["99919000"])

    def test_repeat_open_does_not_grow_subscription(self):
        ws = FakeSmartWS()
        self.tf._ws = ws
        for _ in range(8):                    # repeated on_open on the same socket
            self.tf._handle_open(None)
        sizes = [sum(len(v) for v in self.tf._subs.values())]
        self.assertEqual(sizes[0], 4, "TickFeed._subs grew: %r" % self.tf._subs)
        self.assertTrue(all(n == 4 for n in ws.sent), "sent sizes %r" % ws.sent)

    def test_new_socket_after_old_one_does_not_grow(self):
        old, new = FakeSmartWS(), FakeSmartWS()
        self.tf._ws = old
        self.tf._handle_open(None)
        self.tf._ws = new
        for _ in range(3):
            self.tf._handle_open(None)
        self.assertEqual(sum(len(v) for v in self.tf._subs.values()), 4)
        self.assertEqual(new.sent, [4, 4, 4])

    def test_subscribe_dedupes_and_keeps_order(self):
        self.tf.subscribe(1, ["1333", "4963", "99926000", "4963"])
        self.assertEqual(self.tf._subs["1"], ["99926000", "99926009", "1333", "4963"])

    def test_token_list_shape_unchanged(self):
        tl = self.tf._token_list()
        self.assertEqual(tl, [{"exchangeType": 1, "tokens": ["99926000", "99926009", "1333"]},
                              {"exchangeType": 3, "tokens": ["99919000"]}])
        tl[0]["tokens"].append("X")           # caller mutation must not leak back
        self.assertNotIn("X", self.tf._subs["1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
