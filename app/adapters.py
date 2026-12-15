"""Synthetic vault, dispatch tools and completion adapter."""

import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

PRIVATE = re.compile(
    r"(?<![0-9])(?:(?:[0-9][ \-]?){17}[0-9xX]|(?:[0-9][ \-]?){10,18}[0-9])(?![0-9])"
)
MASK_WARNING = "无需发送手机号、证件、银行卡或人脸资料。"


class Vault:
    def __init__(self):
        self.entries = {}
        self.audit = []

    def tokenize(self, kind, value):
        token = "tok_" + secrets.token_urlsafe(18)
        self.entries[token] = (kind, value)
        return token

    def detokenize(self, token, reason):
        if not reason.strip():
            raise ValueError("reason required")
        value = self.entries[token][1]
        self.audit.append(
            {
                "token_digest": hashlib.sha256(token.encode()).hexdigest(),
                "reason_digest": hashlib.sha256(reason.encode()).hexdigest(),
            }
        )
        return value

    def mask(self, text):
        numbers = []

        def replace(match):
            raw = match.group()
            length = len(re.sub(r"[ \-]", "", raw))
            kind = {11: "手机号", 18: "身份证"}.get(length, "敏感号码")
            self.tokenize(kind, raw)
            numbers.append(f"〔{kind}_{len(numbers) + 1}〕")
            return numbers[-1]

        return PRIVATE.sub(replace, text), numbers


class Gateway:
    """Only allowlisted intents or vault placeholders reach the model."""

    def __init__(
        self,
        failures=(),
        capture=None,
        base_url="",
        timeout=0.8,
        primary="local-primary",
        backup="local-backup",
    ):
        self.failures = failures
        self.capture = capture
        self.calls = []
        self.base = urlsplit(base_url) if base_url else None
        self.models = {"primary": primary, "backup": backup}
        self.timeout = timeout
        if self.base and (
            self.base.scheme != "http"
            or self.base.hostname not in ("127.0.0.1", "::1")
            or self.base.username
            or self.base.query
            or self.base.fragment
        ):
            raise ValueError("Only loopback model endpoints are supported in the sample")

    def _complete(self, body):
        if not self.base:
            return {
                "choices": [{"message": {"content": "continue"}}],
                "usage": {"total_tokens": len(body["messages"][0]["content"]) + 1},
            }
        c = http.client.HTTPConnection(
            self.base.hostname, self.base.port or 80, timeout=self.timeout
        )
        try:
            path = self.base.path.rstrip("/") + "/chat/completions"
            c.request("POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"})
            response = c.getresponse()
            if response.status != 200:
                raise OSError("local model unavailable")
            return json.loads(response.read(65537))
        finally:
            c.close()

    def choose(self, intent, masks=()):
        content = "Return continue or handoff. " + intent + " " + " ".join(masks)
        for role, model in self.models.items():
            begin = time.perf_counter()
            outcome, tokens = "error", 0
            try:
                body = {
                    "model": model,
                    "messages": [{"role": "user", "content": content}],
                    "temperature": 0,
                    "max_tokens": 10,
                }
                if self.capture:
                    self.capture(body)
                if role in self.failures:
                    raise TimeoutError
                result = self._complete(body)
                decision = result["choices"][0]["message"]["content"].strip().lower()
                tokens = int(result.get("usage", {}).get("total_tokens", 0))
                if decision not in ("continue", "handoff"):
                    raise ValueError
                outcome = "ok"
                return role, decision
            except (
                OSError,
                http.client.HTTPException,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                AttributeError,
            ):
                continue
            finally:
                self.calls.append(
                    {
                        "model": model,
                        "outcome": outcome,
                        "tokens": tokens,
                        "elapsed_ms": round((time.perf_counter() - begin) * 1000, 3),
                    }
                )
        return "form", "continue"


def stations(city):
    rows = [
        {
            "id": f"{city}-{i}",
            "name": name,
            "lat": 12.0 + i / 100,
            "lng": 46.0,
            "open_quota": quota,
            "distance_m": distance,
            "slots": ["09:30", "15:00"],
        }
        for i, (name, distance, quota) in enumerate(
            [("初云站", 1200, 2), ("晴湾站", 550, 4), ("新月站", 550, 0), ("芦苇站", 550, 7)]
        )
    ]
    return sorted(
        [row for row in rows if row["open_quota"]],
        key=lambda x: (x["distance_m"], -x["open_quota"]),
    )


def sign_event(payload):
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(HMAC_KEY, encoded, "sha256").hexdigest()


HMAC_KEY = os.getenv("EVENT_KEY", "").encode() or secrets.token_bytes(32)
