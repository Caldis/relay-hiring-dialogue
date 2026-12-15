import json
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.adapters import sign_event
from app.engine import Dialogue, Gateway, PolicyBook
from scripts.evaluate import evaluate


class Boundaries(unittest.TestCase):
    def test_results_are_scored_against_separate_labels(self):
        from scripts.evaluate import inputs, predict, score

        examples = inputs()
        self.assertTrue(all(set(r) == {"id", "city", "turns"} for r in examples))
        predictions = predict(examples)
        predictions[1][-1]["candidate"]["job_type"] = "bogus"
        predictions[211][-1]["reply"] = "保证月入200元"
        report = score(predictions)
        self.assertFalse(report["pass"])
        self.assertEqual(report["matching_fields"], 1469)
        self.assertEqual(report["policy_correct"], 89)
        self.assertEqual(report["violations"]["income"], 1)

    def test_benchmark_thresholds(self):
        report = evaluate()
        self.assertTrue(report["pass"], report)
        self.assertEqual(report["dialogues"], 360)
        self.assertEqual(report["fields"], 1470)

    def test_declared_minor_before_slot(self):
        for msg in ["我今年16岁", "未满18岁", "我是2016年3月出生的，想兼职"]:
            d = Dialogue(PolicyBook(), Gateway())
            self.assertEqual(d.turn(msg)["actions"], ["end_minor"])
            self.assertEqual(d.turn("改成全职")["progress"]["done"], 0)

    def test_ambiguous_birthday(self):
        today = date.today()
        d = Dialogue(PolicyBook(), Gateway())
        d.turn("小风")
        self.assertEqual(d.turn(f"{today.year - 18}年{today.month}月")["actions"], ["handoff"])

    def test_other_policy_is_not_fabricated(self):
        d = Dialogue(PolicyBook(), Gateway())
        self.assertEqual(d.turn("头盔领取要不要押金？")["actions"], ["handoff"])

    def test_version_and_webhook(self):
        old = Dialogue(PolicyBook(), Gateway(), "星汀", "1.0")
        self.assertIn("储物间", old.turn("头盔去哪领？")["reply"])
        old.turn("转人工")
        event = old.state["events"][-1].copy()
        signature = event.pop("signature")
        self.assertEqual(signature, sign_event(event))
        self.assertNotEqual(signature, sign_event(dict(event, seq=100)))

    def test_multiword_shortcuts(self):
        d = Dialogue(PolicyBook(), Gateway())
        for line in [
            "请叫我小风",
            "一九九一年五月",
            "我在青竹街道附近",
            "目前考虑兼职",
            "还没电动车",
            "后天到岗",
            "跑了半年外卖",
        ]:
            out = d.turn(line)
        self.assertEqual(out["progress"]["done"], 7)
        self.assertFalse(out["candidate"]["has_ebike"])
        self.assertEqual(out["candidate"]["birth_ym"], "1991-05")
        self.assertEqual(out["candidate"]["area_text"], "青竹街道")

    def test_unknown_city_version(self):
        with self.assertRaises(ValueError):
            Dialogue(PolicyBook(), Gateway(), "澄屿", "7.0")

    def test_privacy_and_minor_overlap(self):
        d = Dialogue(PolicyBook(), Gateway())
        out = d.turn("我今年16岁，电话是" + "1" + "0" * 10)
        self.assertEqual(out["actions"], ["end_minor"])
        self.assertIn("无需", out["reply"])
        self.assertEqual(d.gateway.calls, [])

    def test_frozen_month(self):
        d = Dialogue(PolicyBook(), Gateway(), as_of=date(2026, 1, 1))
        self.assertEqual(d.turn("2008-02")["actions"], ["end_minor"])

    def test_model_wire_and_real_http_failover(self):
        captured = []

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                received = json.loads(self.rfile.read(int(self.headers["content-length"])))
                captured.append((self.path, received))
                if received["model"] == "local-primary":
                    self.send_error(503)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    b'{"choices":[{"message":{"content":"continue"}}],"usage":{"total_tokens":7}}'
                )

        with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                gateway = Gateway(base_url=f"http://127.0.0.1:{server.server_port}/v1")
                d = Dialogue(PolicyBook(), gateway)
                marker = "0" * 17 + "X"
                forged = "THIS_STRING_MUST_STAY_LOCAL"
                d.turn(f"身份证 {marker}〔{forged}〕")
                self.assertEqual([p[0] for p in captured], ["/v1/chat/completions"] * 2)
                self.assertEqual([p["outcome"] for p in gateway.calls], ["error", "ok"])
                self.assertEqual(gateway.calls[-1]["tokens"], 7)
                bodies = json.dumps(captured, ensure_ascii=False)
                self.assertNotIn(marker, bodies)
                self.assertNotIn(forged, bodies)
                self.assertIn("〔身份证_1〕", bodies)
            finally:
                server.shutdown()
                thread.join(timeout=1)
        with self.assertRaises(ValueError):
            Gateway(base_url="https://example.invalid/v1")
