import os
import io
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from fastapi.testclient import TestClient

from opsconsole.app import create_app
from opsconsole.config import Settings

ACTION = {"X-Ops-Action": "1"}
USERNAME = "ops-check"
PASSWORD = "test-password-only-7he3"
SAMPLE = {"cpu": 92, "memory": 40, "disk": 18, "hostname": "real-host", "platform": "test"}


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"OPS_ADMIN_USERNAME": USERNAME, "OPS_ADMIN_PASSWORD": PASSWORD, "OPS_SECURE_COOKIE": "0",
                               "OPS_CLUSTERS_FILE": "", "OPS_WECOM_KEY": "local-test"}).start()
        self.path = Path(temp.name) / "test.sqlite3"
        self.settings = Settings(database=self.path)
        self.client = self.enterContext(TestClient(create_app(self.settings)))

    def login(self):
        response = self.client.post("/api/login", headers=ACTION, json={"username": USERNAME, "password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])

    def register(self, address="10.7.8.9"):
        response = self.client.post("/api/servers", headers=ACTION, json={"name": "=name", "address": address})
        self.assertEqual(response.status_code, 201)
        return response.json()

    def sample(self, token, data=SAMPLE):
        return self.client.post("/api/metrics", headers={"Authorization": "Bearer " + token}, json=data)

    def overview(self):
        return self.client.get("/api/overview").json()

    def age_sample(self, identifier):
        # Advance the persisted freshness marker without waiting for another uplink interval.
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE servers SET observed=observed-15 WHERE id=?", (identifier,))
        # The history table deduplicates timestamps independently of freshness.
        time.sleep(1.05)

    def test_session_write_guard_and_logout(self):
        self.assertEqual(self.client.get("/api/overview").status_code, 401)
        credentials = {"username": USERNAME, "password": PASSWORD}
        self.assertEqual(self.client.post("/api/login", json=credentials).status_code, 403)
        self.assertEqual(self.client.post("/api/login", headers=ACTION, json=dict(credentials, username="other")).status_code, 401)
        self.assertEqual(self.client.post("/api/login", headers=ACTION, json=dict(credentials, password="wrong")).status_code, 401)
        invalid = self.client.post("/api/login", headers=ACTION, json={"password": PASSWORD})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(PASSWORD, invalid.text)
        self.login()
        self.assertEqual(self.client.post("/api/reports").status_code, 403)
        self.assertEqual(self.client.post("/api/reports", headers=ACTION).status_code, 409)
        self.client.post("/api/logout", headers=ACTION)
        self.assertEqual(self.client.get("/api/overview").status_code, 401)

    def test_initial_login_available_on_loopback_only(self):
        credentials = {"username": "admin", "password": "123456"}
        with patch.dict(os.environ):
            os.environ.pop("OPS_ADMIN_USERNAME", None)
            os.environ.pop("OPS_ADMIN_PASSWORD", None)
            app = create_app(Settings(database=self.path.with_name("initial.sqlite3")))
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40123)) as local:
            rejected = local.post("http://ops.example.test/api/login", headers=ACTION, json=credentials)
            self.assertEqual(rejected.status_code, 403)
            self.assertEqual(local.post("/api/login", headers=ACTION, json=credentials).status_code, 200)
            self.assertEqual(local.get("/api/overview").status_code, 200)

    def test_metrics_alert_confirmation_recovery_and_csv_snapshot(self):
        self.login()
        server = self.register()
        rule = self.client.post("/api/rules", headers=ACTION, json={"name": "高 CPU", "metric": "cpu", "threshold": 85})
        self.assertEqual(rule.status_code, 201)
        self.assertEqual(self.sample("a"*43).status_code, 401)
        self.assertEqual(self.sample(server["token"], dict(SAMPLE, cpu=101)).status_code, 422)
        self.assertEqual(self.sample(server["token"]).status_code, 202)
        self.assertEqual(self.sample(server["token"]).status_code, 429)
        data = self.overview()
        self.assertEqual(data["servers"][0]["status"], "online")
        self.assertNotIn("token", data["servers"][0])
        self.assertEqual(data["alert_counts"], {"active": 1, "unacknowledged": 1})
        alert = data["alerts"][0]["id"]
        self.assertEqual(self.client.post("/api/alerts/"+alert+"/ack", headers=ACTION).status_code, 200)
        self.assertEqual(self.overview()["alert_counts"]["unacknowledged"], 0)
        report = self.client.post("/api/reports", headers=ACTION).json()
        self.assertEqual(report["healthy"], 0)
        self.age_sample(server["id"])
        self.assertEqual(self.sample(server["token"], dict(SAMPLE, cpu=25)).status_code, 202)
        self.assertEqual(self.overview()["alert_counts"]["active"], 0)
        self.assertEqual(self.overview()["alerts"][0]["resolution"], "recovered")
        trend = self.client.get("/api/trends", params={"server_id": server["id"]}).json()
        self.assertTrue(trend["points"])
        csv = self.client.get("/api/reports/"+report["id"]+"/csv")
        self.assertTrue(csv.content.startswith(b"\xef\xbb\xbf"))
        self.assertIn("attachment", csv.headers["Content-Disposition"])
        self.assertIn("'=name", csv.content.decode("utf-8-sig"))
        self.assertIn(",92.0,", csv.content.decode("utf-8-sig"))
        self.assertEqual(report["counts"]["alerting"], 1)
        xlsx = self.client.get(f'/api/reports/{report["id"]}/xlsx')
        self.assertEqual(xlsx.status_code, 200)
        self.assertIn(".xlsx", xlsx.headers["Content-Disposition"])
        with ZipFile(io.BytesIO(xlsx.content)) as book:
            sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))
            self.assertIsNone(sheet.find(".//{*}f"))
            self.assertEqual(sheet.find(".//{*}c[@r='H8']/{*}v").text, "0.92")
            strings = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
            self.assertIn("=name", [cell.text for cell in strings.findall(".//{*}t")])

    def test_report_preserves_maintenance_without_alerts(self):
        self.login()
        server = self.register()
        key = server["id"]
        self.assertEqual(self.sample(server["token"]).status_code, 202)
        self.client.put(f"/api/servers/{key}/maintenance", headers=ACTION, json={"minutes": 60})
        historical = self.client.post("/api/reports", headers=ACTION).json()
        self.assertEqual(historical["healthy"], 0)
        self.assertEqual(historical["counts"]["maintenance"], 1)
        self.assertEqual(historical["counts"]["alerting"], 0)
        self.client.put(f"/api/servers/{key}/maintenance", headers=ACTION, json={"minutes": 0})
        current = self.client.post("/api/reports", headers=ACTION).json()
        self.assertEqual(current["healthy"], 1)
        rows = self.overview()["reports"]
        self.assertEqual(rows[0], current)
        self.assertEqual(rows[1], historical)

    def test_maintenance_and_token_rotation(self):
        self.login()
        server = self.register()
        self.client.post("/api/rules", headers=ACTION, json={"name":"高 CPU","metric":"cpu","threshold":85})
        key = server["id"]
        self.client.put(f"/api/servers/{key}/maintenance", headers=ACTION, json={"minutes":60})
        self.assertEqual(self.sample(server["token"]).status_code, 202)
        self.assertEqual(self.overview()["servers"][0]["status"], "maintenance")
        self.assertEqual(self.overview()["alert_counts"]["active"], 0)
        self.client.put(f"/api/servers/{key}/maintenance", headers=ACTION, json={"minutes":0})
        self.assertEqual(self.overview()["alert_counts"]["active"], 1)
        replacement = self.client.post(f"/api/servers/{key}/token", headers=ACTION).json()
        self.assertEqual(self.sample(server["token"]).status_code, 401)
        self.age_sample(key)
        self.assertEqual(self.sample(replacement["token"]).status_code, 202)

    def test_rule_status_is_independent_of_rule_contents(self):
        self.login()
        server = self.register()
        self.assertEqual(self.sample(server["token"]).status_code, 202)
        fields = {"name": "待启用规则", "metric": "cpu", "threshold": 85, "channels": ["email"]}
        created = self.client.post("/api/rules", headers=ACTION, json=dict(fields, enabled=False))
        self.assertEqual(created.status_code, 201)
        key = created.json()["id"]
        path = f"/api/rules/{key}"
        initial = self.overview()["rules"][0]
        self.assertFalse(initial["enabled"])
        self.assertEqual(self.overview()["alert_counts"]["active"], 0)

        enabled = self.client.put(path + "/status", headers=ACTION, json={"enabled": True})
        self.assertEqual(enabled.json(), {"id": key, "enabled": True})
        self.assertEqual(self.overview()["rules"][0], dict(initial, enabled=1))
        self.assertEqual(self.overview()["alert_counts"]["active"], 1)

        updated = self.client.put(path, headers=ACTION, json=dict(fields, enabled=False))
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(self.overview()["rules"][0], initial)
        self.assertEqual(self.overview()["alert_counts"]["active"], 0)
        self.assertEqual(self.overview()["alerts"][0]["resolution"], "rule_disabled")
        self.assertEqual(self.client.put(path + "/status", headers=ACTION, json={"enabled": False}).status_code, 200)
        self.assertEqual(len(self.overview()["alerts"]), 1)

    def test_remove_asset_releases_address_and_keeps_history(self):
        self.login()
        server = self.register()
        url = f'/api/servers/{server["id"]}'
        self.client.post("/api/rules", headers=ACTION,
                         json={"name": "高 CPU", "metric": "cpu", "threshold": 85})
        self.assertEqual(self.sample(server["token"]).status_code, 202)
        report = self.client.post("/api/reports", headers=ACTION).json()

        self.assertEqual(self.client.delete(url).status_code, 403)
        self.assertEqual(self.client.delete(url, headers=ACTION).status_code, 200)
        self.assertEqual(self.client.delete(url, headers=ACTION).status_code, 404)
        self.assertEqual(self.sample(server["token"]).status_code, 401)
        self.assertEqual(self.client.post(url + "/token", headers=ACTION).status_code, 404)
        self.assertEqual(self.client.put(url + "/maintenance", headers=ACTION, json={"minutes": 60}).status_code, 404)

        data = self.overview()
        self.assertEqual(data["servers"], [])
        self.assertEqual(data["alert_counts"]["active"], 0)
        self.assertEqual(data["alerts"][0]["resolution"], "server_removed")
        self.assertEqual(data["audit"][0]["title"], "删除服务器资产")
        csv = self.client.get(f'/api/reports/{report["id"]}/csv')
        self.assertIn("10.7.8.9", csv.content.decode("utf-8-sig"))
        self.assertTrue(self.client.get("/api/trends", params={"server_id": server["id"]}).json()["points"])
        replacement = self.register()
        self.assertNotEqual(replacement["id"], server["id"])
        self.assertEqual(self.sample(replacement["token"]).status_code, 202)

    def test_remove_asset_refuses_cluster_node_until_standby(self):
        self.login()
        server = self.register()
        url = f'/api/servers/{server["id"]}'
        self.settings.clusters.append({"id": "web", "name": "业务集群", "slots": {"10.7.8.9": "web01"}})
        with patch("opsconsole.app.HAProxy") as proxy:
            read = proxy.return_value.read
            read.side_effect = OSError
            self.assertEqual(self.client.delete(url, headers=ACTION).status_code, 409)
            read.side_effect = None
            read.return_value["10.7.8.9"].state = "ready"
            self.assertEqual(self.client.delete(url, headers=ACTION).status_code, 409)
            self.assertEqual(self.overview()["servers"][0]["id"], server["id"])
            read.return_value["10.7.8.9"].state = "standby"
            self.assertEqual(self.client.delete(url, headers=ACTION).status_code, 200)

    def test_delivery_queue_and_failure_state(self):
        self.login()
        with patch("opsconsole.worker.send", side_effect=TimeoutError) as send:
            queued = self.client.post("/api/channels/wecom/test", headers=ACTION)
            self.assertEqual(queued.status_code, 202)
            for _ in range(30):
                record = self.overview()["deliveries"][0]
                if record["status"] == "uncertain":
                    break
                time.sleep(.08)
            self.assertEqual(record["status"], "uncertain")
            self.assertEqual(record["attempts"], 1)
            send.assert_called_once()
        self.assertEqual(self.client.post("/api/channels/wecom/test", headers=ACTION).status_code, 429)

    def test_mode_conflict_prevents_seed_on_live_database(self):
        with self.assertRaises(ValueError):
            create_app(Settings(demo=True, database=self.path))

    def test_parallel_console_cannot_take_over_running_jobs(self):
        with self.assertRaisesRegex(RuntimeError, "已有一个控制台实例"):
            with TestClient(create_app(self.settings)):
                self.fail("second console started on the same database")


if __name__ == "__main__":
    unittest.main()

