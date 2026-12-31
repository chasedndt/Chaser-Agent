"""Tests for Chaser Agent quiet peer awareness and ChaseOS Multi-Sync fleet bridge."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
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


if __name__ == "__main__":
    unittest.main()
