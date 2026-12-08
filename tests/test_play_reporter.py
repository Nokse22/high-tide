# What High Tide keeps of the plays it reports to TIDAL after each kind of reply.
# A play is done only when TIDAL's reply lists it as sent, or as refused for a
# fault of its own; everything else is kept and sent again later. Nothing is
# sent: requests.post is replaced.

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import support  # noqa: F401
import requests

from high_tide.lib import play_reporter

NS = ' xmlns="http://queue.amazonaws.com/doc/2012-11-05/"'


def reply(sent=(), failed=(), sender_fault=False):
    fault = "true" if sender_fault else "false"
    ok = "".join(
        f"<SendMessageBatchResultEntry><Id>{i}</Id><MessageId>m</MessageId>"
        "</SendMessageBatchResultEntry>"
        for i in sent
    )
    bad = "".join(
        f"<BatchResultErrorEntry><Id>{i}</Id><SenderFault>{fault}</SenderFault>"
        "</BatchResultErrorEntry>"
        for i in failed
    )
    return (
        f'<?xml version="1.0"?><SendMessageBatchResponse{NS}>'
        f"<SendMessageBatchResult>{ok}{bad}</SendMessageBatchResult>"
        "</SendMessageBatchResponse>"
    )


def response(status=200, text=""):
    r = requests.Response()
    r.status_code = status
    r._content = text.encode()
    return r


def refresh_fails(token):
    raise RuntimeError("no refresh")


class PlayReporterTest(unittest.TestCase):
    def send(self, replies, count=1, waiting=(), **session_changes):
        """Send count plays with these replies, with the plays waiting in the file:
        the plays kept, and how many posts"""
        with tempfile.TemporaryDirectory() as tmp:
            queue_path = Path(tmp) / "queue.json"
            if waiting:
                queue_path.write_text(json.dumps(list(waiting)))
            reporter = play_reporter.PlayReporter.__new__(play_reporter.PlayReporter)
            reporter.version = "test"
            reporter.queue_path = queue_path
            reporter.queue_lock = mock.MagicMock()
            reporter.session = SimpleNamespace(
                access_token="h.e30.s",
                refresh_token="r",
                is_pkce=True,
                config=SimpleNamespace(client_id_pkce="c", client_id="c"),
                token_refresh=lambda token: True,
                user=SimpleNamespace(id=1),
            )
            vars(reporter.session).update(session_changes)
            plays = [
                {"ts": play_reporter.time.time() * 1000, "uuid": f"e{i}", "payload": {}}
                for i in range(count)
            ]
            with mock.patch.object(
                play_reporter.requests, "post", side_effect=replies
            ) as post:
                reporter._send(plays)
            kept = json.loads(queue_path.read_text()) if queue_path.exists() else []
            return [e["uuid"] for e in kept], post.call_count

    def test_accepted(self):
        self.assertEqual(self.send([response(text=reply(["e0"]))]), ([], 1))

    def test_kept_on_rate_limit(self):
        self.assertEqual(self.send([response(429, "slow")]), (["e0"], 1))

    def test_kept_on_bad_request(self):
        self.assertEqual(self.send([response(400, "bad")]), (["e0"], 1))

    def test_kept_on_server_error(self):
        self.assertEqual(self.send([response(503, "x")]), (["e0"], 1))

    def test_kept_on_a_wifi_login_page(self):
        self.assertEqual(
            self.send([response(text="<html><p>Wi-Fi</html>")]), (["e0"], 1)
        )

    def test_kept_when_not_xml(self):
        self.assertEqual(self.send([response(text="Log in to Wi-Fi")]), (["e0"], 1))

    def test_kept_on_an_empty_reply(self):
        self.assertEqual(self.send([response(text="")]), (["e0"], 1))

    def test_kept_when_another_play_is_listed(self):
        self.assertEqual(self.send([response(text=reply(["zz"]))]), (["e0"], 1))

    def test_one_sent_one_server_fault(self):
        self.assertEqual(
            self.send([response(text=reply(["e0"], ["e1"]))], 2), (["e1"], 1)
        )

    def test_refused_for_its_own_fault_is_dropped(self):
        refused = reply(failed=["e0"], sender_fault=True)
        self.assertEqual(self.send([response(text=refused)]), ([], 1))

    def test_stops_at_the_first_failure_and_keeps_the_rest(self):
        ten = [f"e{i}" for i in range(10)]
        self.assertEqual(
            self.send([response(text=reply(ten)), response(503, "x")], 25),
            ([f"e{i}" for i in range(10, 25)], 2),
        )

    def test_expired_login_is_renewed_once(self):
        self.assertEqual(
            self.send([response(401, "x"), response(text=reply(["e0"]))]), ([], 2)
        )

    def test_kept_when_the_login_cant_be_renewed(self):
        kept = self.send([response(401, "x")], token_refresh=refresh_fails)
        self.assertEqual(kept, (["e0"], 1))

    def test_another_accounts_plays_wait_for_it(self):
        theirs = {
            "ts": play_reporter.time.time() * 1000,
            "uuid": "x0",
            "payload": {},
            "user": 2,
        }
        kept = self.send([response(text=reply(["e0"]))], waiting=[theirs])
        self.assertEqual(kept, (["x0"], 1))

    def test_renewed_through_python_tidal_with_the_key_sent(self):
        # python-tidal renews once for everyone asking at the same time
        asked = []

        def renew(sent_token):
            asked.append(sent_token)
            return True

        request = SimpleNamespace(_refresh_access_token=renew)
        replies = [response(401, "x"), response(text=reply(["e0"]))]
        self.assertEqual(self.send(replies, request=request), ([], 2))
        self.assertEqual(asked, ["h.e30.s"])

    def test_kept_offline(self):
        self.assertEqual(self.send([requests.ConnectionError("offline")]), (["e0"], 1))


if __name__ == "__main__":
    unittest.main()
