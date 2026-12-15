import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app.engine import Dialogue, Gateway, PolicyBook
from app.main import app
from tests.local_client import TestClient


class Contract(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"DATABASE_URL": "", "REDIS_URL": ""}))
        self.client = self.enterContext(TestClient(app))
        self.base = "/api/v1/agent/sessions"
        self.session = self.client.post(self.base, json={}).json()
        self.path = self.base + "/" + self.session["session_id"] + "/messages"
        self.headers = {"Authorization": "Bearer " + self.session["session_token"]}

    def send(self, text):
        r = self.client.post(self.path, headers=self.headers, json={"text": text})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertTrue({"reply", "quick_replies", "progress", "actions"} <= d.keys())
        return d

    def test_interruption_and_complete(self):
        self.assertEqual(self.send("小竹")["progress"]["done"], 1)
        self.assertEqual(self.send("99年13月")["progress"]["done"], 1)
        self.assertEqual(self.send("头盔怎么领？")["progress"]["done"], 1)
        for i, text in enumerate(
            ["91 年 5 月", "住青竹小区附近", "全职", "有电动车", "下周一", "跑过一年"], 2
        ):
            d = self.send(text)
            self.assertEqual(d["progress"]["done"], i)
        self.assertEqual(d["progress"]["total"], 7)
        self.assertEqual(d["candidate"]["birth_ym"], "1991-05")
        self.assertNotIn("小竹", json.dumps(d, ensure_ascii=False))
        self.assertEqual(d["candidate"]["status"], "collecting")
        d = self.send("确认")
        self.assertEqual(d["candidate"]["status"], "complete")
        self.assertIn("show_stations", d["actions"])
        self.assertTrue(d["stations"][0]["slots"])
        self.assertEqual(self.send("转人工")["actions"], ["handoff"])

    def test_session_and_error_shape(self):
        other = self.client.post(self.base, json={}).json()
        for headers in ({}, {"Authorization": "Bearer " + other["session_token"]}):
            response = self.client.post(self.path, headers=headers, json={"text": "确认"})
            self.assertEqual(response.status_code, 401)
            self.assertEqual(set(response.json()), {"code", "message"})
        response = self.client.post(
            self.path, headers=self.headers, json={"text": "测试", "bad": "PRIVATE"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("PRIVATE", response.text)

    def test_end_minor_is_terminal(self):
        self.send("小竹")
        d = self.send("2016年5月")
        self.assertEqual(d["actions"], ["end_minor"])
        self.assertNotIn("？", d["reply"])
        self.assertEqual(self.send("继续报名"), d)

    def test_qa_access(self):
        path = "/api/v1/qa/daily"
        self.assertEqual(self.client.get(path, headers=self.headers).status_code, 401)
        self.send("面试材料？")
        staff = self.client.post("/api/v1/mock/staff").json()["access_token"]
        r = self.client.get(path, headers={"Authorization": "Bearer " + staff})
        self.assertGreaterEqual(r.json()["sampled"], 1)
        self.assertNotIn(self.session["session_id"], r.text)

    def test_bad_version_and_vault_scope(self):
        self.assertEqual(self.client.post(self.base, json={"version": ""}).status_code, 422)
        self.assertEqual(self.client.post(self.base, json={"version": "0.0"}).status_code, 422)
        self.assertEqual(
            self.client.post(
                "/api/v1/vault/tokenize", json={"type": "name", "value": "小竹"}
            ).status_code,
            401,
        )
        staff = self.client.post("/api/v1/mock/staff").json()["access_token"]
        headers = {"Authorization": "Bearer " + staff}
        token = self.client.post(
            "/api/v1/vault/tokenize", headers=headers, json={"type": "name", "value": "小竹"}
        ).json()["token"]
        self.assertEqual(
            self.client.post(
                "/api/v1/vault/detokenize", headers=headers, json={"token": token, "reason": ""}
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/vault/detokenize",
                headers=headers,
                json={"token": token, "reason": "合成测试"},
            ).json(),
            {"value": "小竹"},
        )

    def test_timeout_usage(self):
        self.send("星竹")
        staff = self.client.post("/api/v1/mock/staff").json()["access_token"]
        d = self.client.get("/api/v1/qa/usage", headers={"Authorization": "Bearer " + staff}).json()
        self.assertTrue({"model", "outcome", "tokens", "elapsed_ms"} <= d["calls"][0].keys())
        self.assertNotIn("星竹", json.dumps(d, ensure_ascii=False))

    def test_schema_snapshot(self):
        self.assertEqual(
            self.client.get("/openapi.json").json(), json.loads(Path("openapi.json").read_text())
        )


class Engine(unittest.TestCase):
    def test_redaction_on_model_wire(self):
        for raw in ("1" + "00" + "0" * 8, "0" * 17 + "X", "０" * 18):
            bodies = []
            gateway = Gateway(capture=bodies.append)
            d = Dialogue(PolicyBook(), gateway)
            result = d.turn("我的联系方式是" + raw)
            self.assertIn("无需", result["reply"])
            self.assertTrue(bodies)
            self.assertNotIn(raw, json.dumps(bodies, ensure_ascii=False))
            self.assertNotIn(raw, json.dumps(result, ensure_ascii=False))
            self.assertIn("〔", bodies[0]["messages"][0]["content"])

    def test_fallback(self):
        for failures, route in [({"primary"}, "backup"), ({"primary", "backup"}, "form")]:
            gateway = Gateway(failures=failures)
            d = Dialogue(PolicyBook(), gateway)
            reply = d.turn("叫我小竹")
            self.assertEqual(reply["route"], route)
            self.assertEqual(d.turn("1992-06")["progress"]["done"], 2)
            self.assertTrue(
                all({"model", "elapsed_ms", "tokens", "outcome"} <= x.keys() for x in gateway.calls)
            )

    def test_policy_scope(self):
        for city in ["星汀", "澄屿"]:
            d = Dialogue(PolicyBook(), Gateway(), city)
            r = d.turn("面试带什么材料？")
            self.assertIn(city, r["source"]["document"])
            self.assertIn(r["source"]["version"], r["reply"])
            self.assertEqual(d.turn("飞行补贴怎么申请？")["actions"], ["handoff"])
