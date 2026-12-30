import unittest
from unittest import mock

from chaser_agent import ecosystem_synergy


class TestChaserEcosystemSynergy(unittest.TestCase):
    def test_full_stack_detection_from_personal_command(self):
        fake_pc = {
            "schema": "chaseos.ecosystem-synergy.v1",
            "checked_at": "2026-12-26T23:00:00Z",
            "tier": "full_stack",
            "apps": [
                {"id": "personal_command", "name": "Personal Command", "detected": True, "status": "Live"},
                {"id": "chaser_agent", "name": "Chaser Agent", "detected": True, "status": "Live"},
                {"id": "chaseos_studio", "name": "ChaseOS Studio", "detected": True, "status": "Live"},
                {"id": "chaseos_cloud", "name": "ChaseOS Cloud", "detected": True, "status": "Vault active"},
            ],
            "knowledge_graph": {"nodes": 110869, "edges": 587524},
        }
        with mock.patch.object(ecosystem_synergy, "_http_json", return_value=fake_pc):
            data = ecosystem_synergy.snapshot()
        self.assertEqual(data["tier"], "full_stack")
        self.assertEqual(data["active_count"], 4)
        self.assertEqual(data["kg_nodes"], 110869)
        self.assertIn("110,869 KG nodes", data["message"])
        self.assertTrue(any(u["id"] == "drop_to_tab" for u in data["unlocked"]))

    def test_standalone_fallback_when_other_apps_offline(self):
        with mock.patch.object(ecosystem_synergy, "_http_json", return_value=None), \
             mock.patch.object(ecosystem_synergy, "_studio_process_live", return_value=False), \
             mock.patch.object(ecosystem_synergy, "_cloud_ready", return_value={"detected": False, "detail": "Local"}):
            data = ecosystem_synergy.snapshot()
        self.assertEqual(data["tier"], "standalone")
        self.assertEqual(data["active_count"], 1)
        self.assertTrue(data["systems"]["chaser_agent"]["detected"])
        self.assertFalse(data["systems"]["personal_command"]["detected"])

    def test_security_telemetry_passthrough_and_exchange_kg_capture(self):
        import json, tempfile
        from pathlib import Path
        fake_pc = {
            "apps": [{"id": "personal_command", "detected": True}],
            "security_telemetry": {"status": "alert", "active_leases": 1, "blocked_24h": 2, "failed_totp_24h": 1},
        }
        with mock.patch.object(ecosystem_synergy, "_http_json", return_value=fake_pc), \
             mock.patch.object(ecosystem_synergy, "_studio_process_live", return_value=False):
            data = ecosystem_synergy.snapshot()
        self.assertEqual(data["security_telemetry"]["status"], "alert")
        self.assertEqual(data["security_telemetry"]["active_leases"], 1)
        self.assertEqual(data["security_telemetry"]["blocked_24h"], 2)

        with tempfile.TemporaryDirectory() as td:
            res = ecosystem_synergy.capture_to_master_kg(
                title="Design reference",
                note="Use this layout pattern",
                app="Chrome",
                window_title="Design reference",
                project="Personal Command",
                inbox_root=Path(td),
            )
            self.assertTrue(res["captured"])
            saved = Path(res["path"])
            self.assertTrue(saved.is_file())
            payload = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "chaseos.kg-exchange-capture.v1")
            self.assertIn("drop-to-tab", payload["tags"])


if __name__ == "__main__":
    unittest.main()
