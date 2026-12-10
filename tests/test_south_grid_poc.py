import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from opsconsole.app import create_app
from opsconsole.config import Settings

ACTION = {"X-Ops-Action": "1"}
ADMIN_USER = "ops-admin"
ADMIN_PASS = "test-southgrid-pass-2026"


class SouthGridPocTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {
            "OPS_ADMIN_USERNAME": ADMIN_USER,
            "OPS_ADMIN_PASSWORD": ADMIN_PASS,
            "OPS_SECURE_COOKIE": "0",
            "OPS_CLUSTERS_FILE": "",
            "OPS_AI_API_KEY": "",
        }).start()
        self.path = Path(temp.name) / "sg.sqlite3"
        self.settings = Settings(database=self.path)
        self.client = self.enterContext(
            TestClient(create_app(self.settings), base_url="http://127.0.0.1", client=("127.0.0.1", 45123))
        )
        res = self.client.post("/api/login", headers=ACTION, json={"username": ADMIN_USER, "password": ADMIN_PASS})
        self.assertEqual(res.status_code, 200)

    def test_topology_heterogeneous_assets_and_dispatch_lifecycle(self):
        # 1. Verify South Grid 3+1+X topology seeded cleanly
        topo = self.client.get("/api/topology").json()
        center_ids = [c["id"] for c in topo["centers"]]
        self.assertEqual(center_ids, ["tangxia", "jidi", "guizhou"])
        self.assertEqual(len(topo["links"]), 3)
        biz_names = {b["name"] for b in topo["businesses"]}
        self.assertEqual(biz_names, {"电网管理平台", "95598", "南网在线", "统一物联网"})

        # 2. Register heterogeneous Ascend GPU node and submit GPU/RTT telemetry
        srv = self.client.post("/api/servers", headers=ACTION, json={
            "name": "tx-ascend-01", "address": "10.88.1.10",
            "device_type": "gpu", "chip_arch": "ascend",
            "center_id": "tangxia", "security_zone": "IV区", "business": "电网管理平台",
        })
        self.assertEqual(srv.status_code, 201, srv.text)
        server_id = srv.json()["id"]
        token = srv.json()["token"]
        sample = {
            "cpu": 76.0, "memory": 72.0, "disk": 48.0,
            "hostname": "tx-ascend-01", "platform": "openEuler 22.03",
            "gpu_util": 89.5, "gpu_mem": 82.0, "power_w": 330.0, "temp_c": 65.0, "rtt_ms": 1.4,
        }
        self.assertEqual(
            self.client.post("/api/metrics", headers={"Authorization": "Bearer " + token}, json=sample).status_code,
            202,
        )
        row = self.client.get("/api/overview").json()["servers"][0]
        self.assertEqual(row["device_type"], "gpu")
        self.assertEqual(row["chip_arch"], "ascend")
        self.assertEqual(row["center_id"], "tangxia")
        self.assertEqual(row["gpu_util"], 89.5)
        self.assertEqual(row["rtt_ms"], 1.4)

        # Update profile
        upd = self.client.put(f"/api/servers/{server_id}/profile", headers=ACTION, json={
            "center_id": "jidi", "security_zone": "III区", "chip_arch": "kunpeng",
        })
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["center_id"], "jidi")

        # 3. Security-zone compliance check: 南网在线 (V区) must NEVER route to 贵州 (no V区 in customer PDF!)
        csg_rec = self.client.post("/api/dispatch/recommend", headers=ACTION, json={
            "business": "南网在线", "source_center": "tangxia", "strategy": "green_energy", "shift_pct": 25,
        }).json()["recommendations"]
        self.assertTrue(csg_rec)
        self.assertTrue(all(item["target_center"] != "guizhou" for item in csg_rec))

        # 4. Electro-computing green-energy dispatch for 电网管理平台 (IV区) prefers 贵州
        grid_rec = self.client.post("/api/dispatch/recommend", headers=ACTION, json={
            "business": "电网管理平台", "source_center": "tangxia", "strategy": "green_energy", "shift_pct": 25,
        }).json()["recommendations"]
        self.assertEqual(grid_rec[0]["target_center"], "guizhou")
        self.assertGreater(grid_rec[0]["impact"]["green_gain_pct"], 0)

        # 5. Execute dispatch and verify weights updated, then rollback and verify exact restoration
        before_topo = self.client.get("/api/topology").json()
        before_grid = next(b["allocations"] for b in before_topo["businesses"] if b["name"] == "电网管理平台")
        executed = self.client.post("/api/dispatch/execute", headers=ACTION, json={
            "business": "电网管理平台", "source_center": "tangxia", "target_center": "guizhou",
            "shift_pct": 20, "strategy": "green_energy",
        })
        self.assertEqual(executed.status_code, 201, executed.text)
        plan_id = executed.json()["id"]
        after_topo = self.client.get("/api/topology").json()
        after_grid = next(b["allocations"] for b in after_topo["businesses"] if b["name"] == "电网管理平台")
        self.assertAlmostEqual(after_grid["tangxia"], before_grid["tangxia"] - 20.0)
        self.assertAlmostEqual(after_grid["guizhou"], before_grid["guizhou"] + 20.0)

        rb = self.client.post(f"/api/dispatch/{plan_id}/rollback", headers=ACTION)
        self.assertEqual(rb.status_code, 200)
        restored_topo = self.client.get("/api/topology").json()
        restored_grid = next(b["allocations"] for b in restored_topo["businesses"] if b["name"] == "电网管理平台")
        self.assertEqual(restored_grid, before_grid)

        # 6. Update center electro-computing signal
        center_upd = self.client.put("/api/centers/tangxia", headers=ACTION, json={
            "grid_signal": "normal", "green_ratio": 45.0, "pue": 1.33,
        })
        self.assertEqual(center_upd.status_code, 200)
        self.assertEqual(center_upd.json()["grid_signal"], "normal")
        self.assertEqual(center_upd.json()["green_ratio"], 45.0)

    def test_forecasting_and_global_agent_in_demo_mode(self):
        demo_path = self.path.with_name("demo-sg.sqlite3")
        with TestClient(create_app(Settings(demo=True, database=demo_path))) as demo_http:
            # Demo mode seeds 15 South Grid heterogeneous nodes + rising trend on Tangxia
            ov = demo_http.get("/api/overview").json()
            self.assertEqual(len(ov["servers"]), 15)
            self.assertTrue(any(s["device_type"] == "gpu" and s["chip_arch"] == "ascend" for s in ov["servers"]))
            self.assertTrue(len(ov["proactive_warnings"]) >= 1)

            trends = demo_http.get("/api/trends", params={"hours": 6}).json()
            self.assertEqual(len(trends["forecast"]), 6)
            self.assertIsNotNone(trends["accuracy"])

            # Local Global Agent synthesis works with zero external keys and returns executable actions
            agent = demo_http.post("/api/agent/analyze", headers=ACTION, json={
                "question": "当前如何做电算协同削峰？",
            })
            self.assertEqual(agent.status_code, 200, agent.text)
            body = agent.json()
            self.assertEqual(body["source"], "local")
            self.assertGreaterEqual(body["health_score"], 45)
            self.assertTrue(any(a["kind"] == "dispatch" for a in body["actions"]))

    def test_global_agent_uses_configured_llm(self):
        # Configure OpenAI-compatible AI model in DB and verify Global Agent invokes it
        self.assertEqual(self.client.put("/api/settings/ai", headers=ACTION, json={
            "enabled": True, "provider": "openai_compatible",
            "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
            "api_key": "sk-test-agent-key",
        }).status_code, 200)
        with patch("opsconsole.agent_brain.requests.post") as upstream:
            resp = upstream.return_value.__enter__.return_value
            resp.status_code = 200
            resp.json.return_value = {
                "choices": [{"message": {"content": '{"answer":"棠下处于削峰期，建议向贵州迁移 25% 电网管理平台负载。","action_ids":["dispatch:电网管理平台:tangxia:guizhou"]}'}}]
            }
            reply = self.client.post("/api/agent/analyze", headers=ACTION, json={"question": "给个调度建议"}).json()
            self.assertEqual(reply["source"], "ai")
            self.assertEqual(reply["model"], "deepseek-chat")
            self.assertIn("贵州", reply["answer"])
            self.assertEqual(reply["actions"][0]["kind"], "dispatch")


if __name__ == "__main__":
    unittest.main()
