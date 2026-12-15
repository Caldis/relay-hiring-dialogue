"""Local recruitment dialogue and synthetic adapters."""

import json
import os
import secrets
import threading
import time
from collections import Counter, defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from typing import Literal
from uuid import UUID

import jwt
import redis
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .adapters import Gateway, Vault
from .engine import QUESTIONS, Dialogue
from .policy import PolicyBook

PREFIX = "/api/v1"
TTL = 3600
bearer = HTTPBearer(auto_error=False)
credentials_dep = Depends(bearer)
secret = os.environ.get("JWT_SECRET") or secrets.token_urlsafe(48)


def token(sub, audience):
    return jwt.encode(
        {
            "sub": sub,
            "aud": audience,
            "iss": "dialogue-demo",
            "iat": int(time.time()),
            "exp": int(time.time()) + TTL,
        },
        secret,
        algorithm="HS256",
    )


def authenticate(credentials, audience):
    try:
        return jwt.decode(
            credentials.credentials if credentials else "",
            secret,
            algorithms=["HS256"],
            issuer="dialogue-demo",
            audience=audience,
            options={"require": ["sub", "exp", "iat"]},
        )["sub"]
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "身份校验失败") from exc


def employee(credentials=credentials_dep):
    if authenticate(credentials, "staff") != "mock-reviewer":
        raise HTTPException(403, "需要质检权限")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Registration(Input):
    city: Literal["星汀", "澄屿"] = "星汀"
    version: str | None = Field(default=None, max_length=24)


class InputMessage(Input):
    text: str = Field(min_length=1, max_length=400)


class Sensitive(Input):
    type: Literal["phone", "name", "other"]
    value: str = Field(min_length=1, max_length=100)


class Lookup(Input):
    token: str = Field(max_length=100)
    reason: str = Field(min_length=1, max_length=80)


class Session(BaseModel):
    session_id: UUID
    session_token: str
    reply: str


class Progress(BaseModel):
    fields: list[str]
    total: int
    done: int


class Candidate(BaseModel):
    id: UUID
    name_token: str
    phone_token: str | None
    birth_ym: str
    area_text: str
    job_type: Literal["fulltime", "parttime", "undecided"]
    has_ebike: bool | None
    start_text: str
    experience_text: str
    health_cert: Literal["none", "holding", "processing", "unknown"]
    source_channel: str
    station_id: str | None
    status: Literal["collecting", "complete"]
    consent_version: str
    consent_at: str
    retention_until: str
    created_at: str
    updated_at: str


class Answer(BaseModel):
    reply: str
    quick_replies: list[str]
    progress: Progress
    actions: list[Literal["end_minor", "handoff", "show_stations", "booking_confirmed"]]
    route: Literal["primary", "backup", "form", "rules"]
    guard: str | None = None
    stations: list[dict] | None = None
    candidate: Candidate | None = None
    source: dict[str, str] | None = None


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.book = PolicyBook(os.getenv("DATABASE_URL", ""))
        self.vault = Vault()
        self.cache = {}
        self.qa = defaultdict(Counter)
        self.calls = deque(maxlen=1000)
        self.valkey = (
            redis.Redis.from_url(os.environ["REDIS_URL"], socket_timeout=3)
            if os.getenv("REDIS_URL")
            else None
        )
        if self.valkey:
            self.valkey.ping()

    def save(self, state):
        key = "demo:session:" + state["id"]
        if self.valkey:
            self.valkey.setex(key, TTL, json.dumps(state))
        else:
            self.cache[key] = (time.time() + TTL, state)

    def get(self, sid):
        key = "demo:session:" + sid
        if self.valkey:
            data = self.valkey.get(key)
            return json.loads(data) if data else None
        expires, data = self.cache.get(key, (0, None))
        return data if expires > time.time() else None

    def record(self, result, calls):
        counter = self.qa[date.today().isoformat()]
        counter["sampled"] += 1
        counter["blocked"] += result.get("guard") == "blocked"
        counter["masked"] += result.get("guard") == "masked"
        counter["handoffs"] += "handoff" in result["actions"]
        counter["policy_answers"] += bool(result.get("source"))
        counter["form_fallbacks"] += result.get("route") == "form"
        for call in calls:
            self.calls.append({**call, "ts": int(time.time())})
            counter["model_calls"] += 1
            counter["tokens"] += call["tokens"]
            counter["elapsed_ms"] += call["elapsed_ms"]


@asynccontextmanager
async def lifespan(application):
    application.state.store = Store()
    yield
    if application.state.store.valkey:
        application.state.store.valkey.close()


app = FastAPI(title="Relay Dialogue", version="1.0", lifespan=lifespan, redoc_url=None)


@app.exception_handler(StarletteHTTPException)
async def on_http(request: Request, exc: StarletteHTTPException):
    return JSONResponse(
        {"code": exc.status_code, "message": exc.detail}, status_code=exc.status_code
    )


@app.exception_handler(RequestValidationError)
async def on_invalid(request: Request, exc: RequestValidationError):
    return JSONResponse({"code": 422, "message": "请检查输入格式"}, status_code=422)


@app.exception_handler(Exception)
async def on_unavailable(request: Request, exc: Exception):
    return JSONResponse({"code": 503, "message": "服务暂时不可用"}, status_code=503)


@app.get(PREFIX + "/health")
def health():
    db = app.state.store
    if db.valkey:
        db.valkey.ping()
    return {
        "retrieval": "pgvector" if db.book.url else "local",
        "sessions": "valkey" if db.valkey else "memory",
    }


@app.post(PREFIX + "/agent/sessions")
def start(body: Registration | None = None) -> Session:
    body = body or Registration()
    db = app.state.store
    if body.version is not None and body.version not in db.book.versions[body.city]:
        raise HTTPException(422, "未找到指定政策版本")
    dialog = Dialogue(db.book, Gateway(), body.city, body.version, vault=db.vault)
    dialog.emit("candidate.created")
    sid = dialog.state["id"]
    with db.lock:
        db.save(dialog.state)
    return Session(session_id=sid, session_token=token(sid, "applicant"), reply=QUESTIONS[0])


@app.post(PREFIX + "/agent/sessions/{sid}/messages", response_model_exclude_unset=True)
def messages(sid: UUID, body: InputMessage, credentials=credentials_dep) -> Answer:
    if authenticate(credentials, "applicant") != str(sid):
        raise HTTPException(401, "请使用本会话令牌")
    db = app.state.store
    gateway = Gateway(
        base_url=os.getenv("MODEL_BASE_URL", ""),
        primary=os.getenv("PRIMARY_MODEL", "local-primary"),
        backup=os.getenv("BACKUP_MODEL", "local-backup"),
    )
    with db.lock:
        state = db.get(str(sid))
        if not state:
            raise HTTPException(404, "会话已过期")
        d = Dialogue(db.book, gateway, state["city"], state["version"], state=state, vault=db.vault)
        answer = d.turn(body.text)
        db.save(d.state)
        db.record(answer, gateway.calls)
        return Answer(**answer)


@app.post(PREFIX + "/mock/staff")
def staff():
    if os.getenv("DEMO_LOGIN", "1") != "1":
        raise HTTPException(403, "演示账号已关闭")
    return {"access_token": token("mock-reviewer", "staff")}


@app.get(PREFIX + "/qa/daily", dependencies=[Depends(employee)])
def daily(day: date | None = None):
    day = (day or date.today()).isoformat()
    db = app.state.store
    with db.lock:
        return {"date": day, "sampled": 0, **db.qa.get(day, {})}


@app.post(PREFIX + "/vault/tokenize", dependencies=[Depends(employee)])
def tokenize(body: Sensitive):
    return {"token": app.state.store.vault.tokenize(body.type, body.value)}


@app.post(PREFIX + "/vault/detokenize", dependencies=[Depends(employee)])
def detokenize(body: Lookup):
    try:
        return {"value": app.state.store.vault.detokenize(body.token, body.reason)}
    except KeyError as exc:
        raise HTTPException(404, "无效令牌") from exc


@app.get(PREFIX + "/qa/usage", dependencies=[Depends(employee)])
def usage():
    db = app.state.store
    with db.lock:
        return {"calls": list(db.calls)}
