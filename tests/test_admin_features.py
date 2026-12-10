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
ADMIN_USER = "root-admin"
ADMIN_PASS = "admin-secret-pass-1234"


class AdminFeaturesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {
            "OPS_ADMIN_USERNAME": ADMIN_USER,
            "OPS_ADMIN_PASSWORD": ADMIN_PASS,
            "OPS_SECURE_COOKIE": "0",
            "OPS_CLUSTERS_FILE": "",
            "OPS_WECOM_KEY": "local-test",
            "OPS_AI_API_KEY": "",
        }).start()
        self.path = Path(temp.name) / "admin.sqlite3"
        self.settings = Settings(database=self.path)
        self.app = create_app(self.settings)

    def client(self):
        return TestClient(self.app, base_url="http://127.0.0.1", client=("127.0.0.1", 45001))

    def login_as(self, http, username, password):
        res = http.post("/api/login", headers=ACTION, json={"username": username, "password": password})
        return res

    def test_user_management_and_rbac_isolation(self):
        with self.client() as admin_http:
            login = self.login_as(admin_http, ADMIN_USER, ADMIN_PASS)
            self.assertEqual(login.status_code, 200)
            self.assertEqual(login.json()["user"]["role"], "admin")
            self.assertTrue(login.json()["user"]["builtin"])

            # Root admin is protected from modification or deletion
            self.assertEqual(admin_http.put("/api/users/root", headers=ACTION, json={"role": "operator"}).status_code, 409)
            self.assertEqual(admin_http.delete("/api/users/root", headers=ACTION).status_code, 409)

            # Validation errors must not leak passwords
            bad = admin_http.post("/api/users", headers=ACTION, json={
                "username": "x", "password": "secret-leak-check-password", "role": "operator",
            })
            self.assertEqual(bad.status_code, 422)
            self.assertNotIn("secret-leak-check-password", bad.text)

            # Create operator and secondary admin
            op_res = admin_http.post("/api/users", headers=ACTION, json={
                "username": "ops_alice", "display_name": "Alice", "role": "operator", "password": "alice-password-1",
            })
            self.assertEqual(op_res.status_code, 201)
            op_id = op_res.json()["id"]
            self.assertNotIn("password", op_res.text)

            adm2_res = admin_http.post("/api/users", headers=ACTION, json={
                "username": "admin_bob", "display_name": "Bob", "role": "admin", "password": "bob-password-1",
            })
            self.assertEqual(adm2_res.status_code, 201)
            adm2_id = adm2_res.json()["id"]

            # Duplicate username rejected
            dup = admin_http.post("/api/users", headers=ACTION, json={
                "username": "OPS_ALICE", "role": "operator", "password": "another-password",
            })
            self.assertEqual(dup.status_code, 409)

            # Operator login and RBAC verification (separate cookie jar, same running app)
            op_http = self.client()
            self.assertEqual(self.login_as(op_http, "ops_alice", "alice-password-1").status_code, 200)
            sess = op_http.get("/api/session").json()
            self.assertEqual(sess["user"]["role"], "operator")

            # Operator CAN access operational overview & register servers
            ov = op_http.get("/api/overview")
            self.assertEqual(ov.status_code, 200)
            self.assertEqual(ov.json()["deliveries"], [])
            srv = op_http.post("/api/servers", headers=ACTION, json={"name": "web-1", "address": "10.0.0.10"})
            self.assertEqual(srv.status_code, 201)

            # Operator CANNOT access system settings / admin endpoints
            self.assertEqual(op_http.get("/api/settings/ai").status_code, 403)
            self.assertEqual(op_http.put("/api/settings/ai", headers=ACTION, json={
                "enabled": True, "provider": "openai_compatible",
                "base_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini", "api_key": "sk-123",
            }).status_code, 403)
            self.assertEqual(op_http.post("/api/settings/ai/test", headers=ACTION, json={
                "provider": "openai_compatible", "base_url": "https://api.openai.com/v1",
                "model": "gpt-4.1-mini", "api_key": "sk-123",
            }).status_code, 403)
            self.assertEqual(op_http.get("/api/users").status_code, 403)
            self.assertEqual(op_http.post("/api/users", headers=ACTION, json={
                "username": "hacker", "role": "admin", "password": "password123",
            }).status_code, 403)
            self.assertEqual(op_http.post("/api/channels/wecom/test", headers=ACTION).status_code, 403)

            # Operator CAN change own password
            self.assertEqual(op_http.put("/api/account/password", headers=ACTION, json={
                "current_password": "wrong-password", "new_password": "alice-password-2",
            }).status_code, 401)
            self.assertEqual(op_http.put("/api/account/password", headers=ACTION, json={
                "current_password": "alice-password-1", "new_password": "alice-password-2",
            }).status_code, 200)

            # Admin disables operator -> operator session is revoked immediately
            self.assertEqual(admin_http.put(f"/api/users/{op_id}", headers=ACTION, json={"enabled": False}).status_code, 200)
            self.assertEqual(op_http.get("/api/overview").status_code, 401)
            self.assertEqual(self.login_as(op_http, "ops_alice", "alice-password-2").status_code, 403)

            # Secondary admin cannot disable, demote, or delete themselves
            adm2_http = self.client()
            self.assertEqual(self.login_as(adm2_http, "admin_bob", "bob-password-1").status_code, 200)
            self.assertEqual(adm2_http.put(f"/api/users/{adm2_id}", headers=ACTION, json={"enabled": False}).status_code, 409)
            self.assertEqual(adm2_http.put(f"/api/users/{adm2_id}", headers=ACTION, json={"role": "operator"}).status_code, 409)
            self.assertEqual(adm2_http.delete(f"/api/users/{adm2_id}", headers=ACTION).status_code, 409)

            # Root admin deletes secondary admin
            self.assertEqual(admin_http.delete(f"/api/users/{adm2_id}", headers=ACTION).status_code, 200)
            usernames = [u["username"] for u in admin_http.get("/api/users").json()["users"]]
            self.assertNotIn("admin_bob", usernames)

    def test_ai_settings_encrypted_storage_test_and_operator_usage(self):
        secret_key = "sk-deepseek-super-secret-999"
        with self.client() as admin_http:
            self.assertEqual(self.login_as(admin_http, ADMIN_USER, ADMIN_PASS).status_code, 200)

            # Default unconfigured state
            initial = admin_http.get("/api/settings/ai").json()
            self.assertFalse(initial["ready"])
            self.assertEqual(initial["origin"], "none")

            # Remote URL without key fails validation
            no_key = admin_http.put("/api/settings/ai", headers=ACTION, json={
                "enabled": True, "provider": "openai_compatible",
                "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
            })
            self.assertEqual(no_key.status_code, 422)

            # Save OpenAI-compatible config
            saved = admin_http.put("/api/settings/ai", headers=ACTION, json={
                "enabled": True, "provider": "openai_compatible",
                "base_url": "https://api.deepseek.com/v1/", "model": "deepseek-chat",
                "api_key": secret_key,
            })
            self.assertEqual(saved.status_code, 200, saved.text)
            body = saved.json()
            self.assertTrue(body["ready"])
            self.assertTrue(body["has_api_key"])
            self.assertEqual(body["origin"], "db")
            self.assertEqual(body["base_url"], "https://api.deepseek.com/v1")
            self.assertNotIn(secret_key, saved.text)

            # Verify ciphertext in SQLite does not contain plaintext key
            with closing(sqlite3.connect(self.path)) as db:
                blob = db.execute("SELECT api_key FROM ai_settings WHERE id=1").fetchone()[0]
                self.assertIsNotNone(blob)
                self.assertNotIn(secret_key.encode(), blob)

            # Test connection using saved key
            with patch("opsconsole.terminal_assistant.requests.post") as upstream:
                resp = upstream.return_value.__enter__.return_value
                resp.status_code = 200
                resp.json.return_value = {"choices": [{"message": {"content": "OK"}}]}
                tested = admin_http.post("/api/settings/ai/test", headers=ACTION, json={
                    "provider": "openai_compatible", "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat", "use_saved_key": True,
                })
                self.assertEqual(tested.status_code, 200, tested.text)
                self.assertTrue(tested.json()["ok"])
                self.assertEqual(upstream.call_args.args[0], "https://api.deepseek.com/v1/chat/completions")
                self.assertEqual(upstream.call_args.kwargs["headers"]["Authorization"], "Bearer " + secret_key)

            # Prepare an SSH server + an operator account and verify operator can USE the configured AI model
            srv = admin_http.post("/api/servers", headers=ACTION, json={"name": "ssh-box", "address": "10.0.1.50"}).json()
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("""INSERT INTO remote_collectors
                              (server_id,method,port,credentials,fingerprint,version,next_at,error)
                              VALUES(?, 'ssh', 22, X'00', 'SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA', 'v1', 9999999999, NULL)""",
                           (srv["id"],))
            admin_http.post("/api/users", headers=ACTION, json={
                "username": "ops_user", "role": "operator", "password": "operator-pass-1",
            })

            op_http = self.client()
            self.assertEqual(self.login_as(op_http, "ops_user", "operator-pass-1").status_code, 200)
            assistant_url = f'/api/servers/{srv["id"]}/terminal-assistant'
            mode = op_http.get(assistant_url).json()
            self.assertEqual(mode["source"], "ai")
            self.assertEqual(mode["model"], "deepseek-chat")
            self.assertEqual(mode["default_id"], "default-model")

            with patch("opsconsole.terminal_assistant.requests.post") as upstream:
                resp = upstream.return_value.__enter__.return_value
                resp.status_code = 200
                resp.json.return_value = {
                    "choices": [{"message": {"content": '```json\n{"answer":"先检查磁盘空间。","checks":["disk"]}\n```'}}]
                }
                reply = op_http.post(assistant_url, headers=ACTION, json={
                    "mode": "command", "use_model": True, "question": "看下磁盘",
                }).json()
                self.assertEqual(reply["source"], "ai")
                self.assertEqual(reply["answer"], "先检查磁盘空间。")
                self.assertEqual(reply["suggestions"][0]["command"], "df -h")

            # Admin disables AI -> operator immediately falls back to local rules
            admin_http.put("/api/settings/ai", headers=ACTION, json={
                "enabled": False, "provider": "openai_compatible",
                "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat",
            })
            disabled_mode = op_http.get(assistant_url).json()
            self.assertEqual(disabled_mode["source"], "local")
            self.assertIsNone(disabled_mode["model"])

            # Local Ollama URL allowed without API key
            ollama = admin_http.put("/api/settings/ai", headers=ACTION, json={
                "enabled": True, "provider": "openai_compatible",
                "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b",
                "clear_api_key": True,
            })
            self.assertEqual(ollama.status_code, 200, ollama.text)
            self.assertTrue(ollama.json()["ready"])
            self.assertFalse(ollama.json()["has_api_key"])

    def test_notification_settings_encrypted_config_and_rbac(self):
        with self.client() as admin_http:
            self.assertEqual(self.login_as(admin_http, ADMIN_USER, ADMIN_PASS).status_code, 200)
            # Save SMTP email settings
            res = admin_http.put("/api/settings/notifications/email", headers=ACTION, json={
                "smtp_host": "smtp.example.com", "smtp_port": 465, "smtp_mode": "ssl",
                "smtp_user": "ops@example.com", "smtp_password": "smtp-secret-password",
                "smtp_from": "ops@example.com", "smtp_to": "a@example.com, b@example.com",
            })
            self.assertEqual(res.status_code, 200, res.text)
            self.assertTrue(res.json()["email"]["ready"])
            self.assertTrue(res.json()["email"]["has_password"])
            self.assertNotIn("smtp-secret-password", res.text)

            # Save WeCom using full webhook URL -> auto-extracts key and encrypts it
            wres = admin_http.put("/api/settings/notifications/wecom", headers=ACTION, json={
                "wecom_key": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=my-wecom-bot-key-99",
            })
            self.assertEqual(wres.status_code, 200, wres.text)
            self.assertTrue(wres.json()["wecom"]["ready"])
            self.assertNotIn("my-wecom-bot-key-99", wres.text)

            with closing(sqlite3.connect(self.path)) as db:
                row = db.execute("SELECT smtp_password, wecom_key FROM notification_settings WHERE id=1").fetchone()
                self.assertNotIn(b"smtp-secret-password", row[0])
                self.assertNotIn(b"my-wecom-bot-key-99", row[1])

            # Operator cannot access notification settings
            admin_http.post("/api/users", headers=ACTION, json={
                "username": "ops_n", "role": "operator", "password": "operator-pass-1",
            })
            op_http = self.client()
            self.assertEqual(self.login_as(op_http, "ops_n", "operator-pass-1").status_code, 403 if False else 200)
            self.assertEqual(op_http.get("/api/settings/notifications").status_code, 403)
            self.assertEqual(op_http.put("/api/settings/notifications/wecom", headers=ACTION, json={"clear_key": True}).status_code, 403)

    def test_multi_model_registry_probe_and_selection(self):
        with self.client() as admin_http:
            self.assertEqual(self.login_as(admin_http, ADMIN_USER, ADMIN_PASS).status_code, 200)
            m1 = admin_http.post("/api/settings/ai/models", headers=ACTION, json={
                "name": "通义千问 3.6", "provider": "openai_compatible",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "model": "qwen3.6-plus", "api_key": "sk-qwen-secret-1", "enabled": True,
            })
            self.assertEqual(m1.status_code, 201, m1.text)
            m1_id = m1.json()["id"]
            self.assertTrue(m1.json()["is_default"])
            self.assertNotIn("sk-qwen-secret-1", m1.text)

            m2 = admin_http.post("/api/settings/ai/models", headers=ACTION, json={
                "name": "本地 Ollama", "provider": "openai_compatible",
                "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b", "enabled": True,
            })
            self.assertEqual(m2.status_code, 201, m2.text)
            m2_id = m2.json()["id"]

            # Probe m1 (succeeds) and m2 (fails) -> persists status & latency
            with patch("opsconsole.terminal_assistant.requests.post") as upstream:
                resp = upstream.return_value.__enter__.return_value
                resp.status_code = 200
                resp.json.return_value = {"choices": [{"message": {"content": "OK"}}]}
                p1 = admin_http.post(f"/api/settings/ai/models/{m1_id}/test", headers=ACTION).json()
                self.assertTrue(p1["ok"])
                self.assertEqual(p1["model"]["status"], "ok")

                resp.status_code = 401
                p2 = admin_http.post(f"/api/settings/ai/models/{m2_id}/test", headers=ACTION).json()
                self.assertFalse(p2["ok"])
                self.assertEqual(p2["model"]["status"], "error")

            # Operator can read picker models (with status, without api_key/base_url) but cannot edit models
            admin_http.post("/api/users", headers=ACTION, json={
                "username": "ops_m", "role": "operator", "password": "operator-pass-1",
            })
            op_http = self.client()
            self.assertEqual(self.login_as(op_http, "ops_m", "operator-pass-1").status_code, 200)
            picker = op_http.get("/api/ai/models")
            self.assertEqual(picker.status_code, 200)
            self.assertNotIn("sk-qwen-secret-1", picker.text)
            self.assertNotIn("dashscope.aliyuncs.com", picker.text)
            statuses = {m["id"]: m["status"] for m in picker.json()["models"]}
            self.assertEqual(statuses[m1_id], "ok")
            self.assertEqual(statuses[m2_id], "error")
            self.assertEqual(statuses["local"], "ok")
            self.assertEqual(op_http.get("/api/settings/ai/models").status_code, 403)

            # Selecting "local" explicitly uses local engine even when m1 is default
            local_reply = op_http.post("/api/agent/analyze", headers=ACTION, json={
                "question": "当前电算态势如何？", "model_id": "local",
            }).json()
            self.assertEqual(local_reply["source"], "local")


if __name__ == "__main__":
    unittest.main()
