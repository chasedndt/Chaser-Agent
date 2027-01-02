"""Tests for Chaser Agent quiet peer awareness and ChaseOS Multi-Sync fleet bridge."""

from __future__ import annotations

import json
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from chaser_agent import agent_http, fleet_sync


class FleetSyncTests(unittest.TestCase):
    def test_beacon_and_quiet_offline_peer_awareness(self):
        with TemporaryDirectory() as tmp:
            ex = Path(tmp)
            (ex / "bus").mkdir()
            sr = ex / "shared-records"
            # Online peer beacon
            peer_online = sr / "PEER-ON"
            peer_online.mkdir(parents=True)
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            (peer_online / "chaser-peer.json").write_text(
                json.dumps({"host": "PEER-ON", "at": now_iso, "state": "online", "version": "0.2.2", "sessions_count": 2}),
                encoding="utf-8",
            )
            # Offline peer beacon (3 hours old -> quiet offline, zero spam)
            peer_off = sr / "PEER-OFF"
            peer_off.mkdir(parents=True)
            old_iso = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            (peer_off / "chaser-peer.json").write_text(
                json.dumps({"host": "PEER-OFF", "at": old_iso, "state": "online", "version": "0.2.1"}),
                encoding="utf-8",
            )
            # Pending kg-inbox capture
            (ex / "kg-inbox" / "PEER-ON").mkdir(parents=True)
            (ex / "kg-inbox" / "PEER-ON" / "kgx-1.json").write_text('{"id":"kgx-1"}', encoding="utf-8")

            with mock.patch.dict("os.environ", {"CHASEOS_EXCHANGE": str(ex), "COMPUTERNAME": "HOST-A"}), \
                 mock.patch.object(fleet_sync, "_personal_command_session", return_value=(None, "")):
                snap = fleet_sync.fleet_snapshot(runtime=None, port=8775)

            self.assertEqual(snap["host"], "HOST-A")
            self.assertTrue((sr / "HOST-A" / "chaser-peer.json").is_file())
            by_host = {p["host"]: p for p in snap["peers"]}
            self.assertEqual(by_host["HOST-A"]["state"], "online")
            self.assertEqual(by_host["PEER-ON"]["state"], "online")
            self.assertEqual(by_host["PEER-OFF"]["state"], "offline")
            self.assertIn("quiet", by_host["PEER-OFF"]["word"].lower())
            self.assertTrue(snap["summary"]["quiet_offline_awareness"])
            self.assertTrue(snap["summary"]["hard_gates_enforced"])
            adv_ids = {a["id"] for a in snap["advisories"]}
            self.assertIn("kg-drain-inbox", adv_ids)
            self.assertIn("peer-offline-quiet", adv_ids)

    def test_detects_separate_peer_kg_and_routes_registered(self):
        with TemporaryDirectory() as tmp:
            ex = Path(tmp)
            (ex / "bus").mkdir()
            peer = ex / "shared-records" / "PEER-KG"
            peer.mkdir(parents=True)
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            (peer / "now.json").write_text(
                json.dumps({"at": now_iso, "body": {"kg": {"separate_local_db": True}}}),
                encoding="utf-8",
            )
            with mock.patch.dict("os.environ", {"CHASEOS_EXCHANGE": str(ex), "COMPUTERNAME": "HOST-A"}), \
                 mock.patch.object(fleet_sync, "_personal_command_session", return_value=(None, "")):
                snap = fleet_sync.fleet_snapshot(runtime=None, port=8775)
            self.assertTrue(any(a["id"] == "kg-merge-peer-kg" for a in snap["advisories"]))
            self.assertTrue(agent_http.is_agent_post("/v1/agent/fleet/act"))

    def test_a_slow_personal_command_never_holds_the_page_up(self):
        asked, let_go = threading.Event(), threading.Event()

        def slow(*_args, **_options):
            asked.set()
            let_go.wait(20)
            return {"peers": [{"host": "HOST-A"}], "summary": {}, "advisories": [], "chaseos_connected": True}

        reading = fleet_sync._Reading()
        with mock.patch.object(fleet_sync, "_exchange_root", return_value=None), mock.patch.object(fleet_sync, "fleet_snapshot", side_effect=slow):
            began = time.monotonic()
            first = reading.current(None, 1)
            self.assertLess(time.monotonic() - began, 5)
            self.assertTrue(first["checking"])
            self.assertTrue(asked.wait(20))
            self.assertTrue(reading.current(None, 1)["checking"])  # a second look doesn't start a second reading
            let_go.set()
            deadline = time.monotonic() + 20
            while "checking" in reading.current(None, 1) and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(reading.current(None, 1)["chaseos_connected"])

    def test_a_chaser_that_was_closed_says_so(self):
        with TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {"CHASEOS_EXCHANGE": tmp, "COMPUTERNAME": "LAPTOP"}):
            (Path(tmp) / "bus").mkdir()
            fleet_sync.write_local_beacon(None, port=1, state="off")
            (peer,) = fleet_sync._read_exchange_peers("DESK")
            self.assertEqual((peer["state"], peer["word"]), ("offline", "Chaser is switched off"))


class GivingAJobTests(unittest.TestCase):
    """A job for another computer, sent to a stand-in for Personal Command."""

    def setUp(self):
        self.got, self.reply = [], (200, {"card_id": "c1", "bus": {"sent": True}})
        test = self

        class Desk(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.got.append((self.path, self.headers["X-ChaseInTech-Token"], body))
                status, answer = test.reply
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Desk)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        there = mock.patch.object(fleet_sync, "_personal_command_session", return_value=(self.server.server_port, "token"))
        there.start()
        self.addCleanup(there.stop)

    def test_it_goes_to_the_computer_and_the_ai_you_chose(self):
        done = fleet_sync.act({"action": "dispatch", "goal": "Check the site's links and list the broken ones", "target_host": "laptop", "harness": "codex"})
        ((path, token, body),) = self.got
        self.assertEqual((path, token), ("/api/chaser/orchestrator/dispatch", "token"))
        self.assertEqual((body["target_host"], body["harness"], body["title"]), ("LAPTOP", "codex", "Check the site's links and list the broken ones"))
        self.assertIn("for Codex on LAPTOP. Posting, spending and signing in still need your yes", done["words"])

    def test_it_never_says_it_was_sent_when_it_was_not(self):
        self.reply = (200, {"card_id": "c1", "bus": {"sent": False, "error": "no key"}})
        self.assertIn("couldn't be sent to LAPTOP", fleet_sync.act({"action": "dispatch", "goal": "Check the links", "target_host": "LAPTOP"})["words"])
        self.reply = (403, {"error": "Refused: that needs your approval."})
        with self.assertRaisesRegex(ValueError, "Refused: that needs your approval"):
            fleet_sync.act({"action": "dispatch", "goal": "auto-post everything", "target_host": "LAPTOP"})

    def test_a_job_with_something_missing_is_not_sent(self):
        for wrong in ({"goal": " "}, {"target_host": ""}, {"target_host": "a b"}, {"harness": "rm"}, {"goal": "x" * 3001}):
            with self.assertRaises(ValueError):
                fleet_sync.act({"action": "dispatch", "goal": "Check the links", "target_host": "LAPTOP", **wrong})
        self.assertEqual(self.got, [])


if __name__ == "__main__":
    unittest.main()
