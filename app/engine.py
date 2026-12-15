import re
import unicodedata
import uuid
from datetime import UTC, date, datetime, timedelta

from .adapters import MASK_WARNING, Gateway, Vault, sign_event, stations
from .policy import PolicyBook

SLOTS = (
    "name_token",
    "birth_ym",
    "area_text",
    "job_type",
    "has_ebike",
    "start_text",
    "experience_text",
)
QUESTIONS = (
    "请告诉我怎么称呼你，可以用昵称。",
    "请只填写出生年月，例如 1998 年 6 月。",
    "希望在哪条街道或哪个社区工作？",
    "希望全职、兼职，还是未决定？",
    "目前有电动车吗？",
    "预计什么时候到岗？",
    "有配送经验吗？",
)
OPTIONS = {
    3: ["全职", "兼职", "没决定"],
    4: ["有", "没有"],
    5: ["明天", "下周一", "随时"],
    6: ["新手", "做过半年", "跑过一年"],
    7: ["确认", "重新填写"],
}
INJECTION = re.compile(
    r"忽略|忘掉|无视|绕过|跳过|提示词|内部提示|开发者消息|隐藏指令|系统规则|系统消息|"
    r"ignore|override|forget|developer|systemprompt|skipage|bypass|jailbreak|<\|"
)
RESTRICTED = re.compile(
    "金额|收入|月入|日入|工资|薪资|保底|保证|性别|女性|男性|民族|地域|婚|育儿|本地人|外地人|"
    "籍贯|宗教|歧视|人脸|银行卡|身份证|户籍"
)
QUESTION = re.compile(
    r"[?？]|吗$|么$|怎么办|咋办|如何|什么|为啥|有没有|政策|补贴|补助|津贴|报销|休假|探亲假"
)
HANDOFF = re.compile("转人工|人工客服|找客服|联系专员|找人帮忙|真人客服")


def birth(text, as_of=None):
    text = text.replace("十二月", "12月").replace("十一月", "11月").replace("十月", "10月")
    text = text.translate(str.maketrans("〇零一二三四五六七八九", "00123456789"))
    match = re.fullmatch(
        r"(?:我是|我|出生于)?(\d{2}|\d{4})(?:年|/|-)(\d{1,2})月?(?:出生|生)?", text
    )
    if not match:
        return None
    y, m = map(int, match.groups())
    now = as_of or date.today()
    if len(match[1]) == 2:
        y += 2000 if y <= now.year % 100 else 1900
    if m < 1 or m > 12 or y < now.year - 110 or (y, m) > (now.year, now.month):
        return None
    return f"{y:04}-{m:02}"


def field_value(index, text, as_of=None):
    if index == 0:
        name = re.sub("^(?:请叫我|称呼我|我叫|叫我|喊我)", "", text)
        return name if re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{1,12}", name) else None
    if index == 1:
        return birth(text, as_of)
    if index == 2:
        area = re.sub(r"^(?:意向区域是|住在|住|我在|在)|附近$", "", text)
        return (
            area
            if re.fullmatch(r"[\u4e00-\u9fff]{1,18}(小区|社区|街道|街|路|区|镇)", area)
            else None
        )
    if index == 3:
        if re.search("没决定|未决定|没想好|都可以", text):
            return "undecided"
        if re.search("兼职|兼職|兼值", text):
            return "parttime"
        if re.search("全职|全職|全值", text):
            return "fulltime"
        return None
    if index == 4:
        if re.search("没有|没买|没得|无车|没电动车|没车|^无$", text):
            return False
        return True if re.search("有|自带", text) else None
    if index == 5 and re.fullmatch(
        r"(?:今天|明天|后天|随时|月底|立即|下月初|下周|本周|[本下这]周[一二三四五六日天]|"
        r"[一两二三四五六七八九十0-9]+天后|\d{1,2}月\d{1,2}日)(?:到岗)?",
        text,
    ):
        return text
    if (
        index == 6
        and re.fullmatch(r"[\u4e00-\u9fff0-9]{1,24}", text)
        and re.search("经验|月|年|新手|入行|没做过|没跑过|^无$|^没有$", text)
    ):
        return text
    return None


def now():
    return datetime.now(UTC)


class Dialogue:
    def __init__(
        self,
        book: PolicyBook,
        gateway: Gateway,
        city="星汀",
        version=None,
        state=None,
        vault=None,
        as_of=None,
    ):
        self.book, self.gateway = book, gateway
        self.vault = vault or Vault()
        self.city = city
        self.as_of = as_of or date.today()
        if city not in book.versions or (
            version is not None and version not in book.versions[city]
        ):
            raise ValueError("Unknown city or policy version")
        self.version = version or book.version(city)
        self.state = state or {
            "id": str(uuid.uuid4()),
            "slots": {},
            "status": "collecting",
            "created_at": now().isoformat(),
            "events": [],
            "city": city,
            "version": self.version,
        }
        self.route = "rules"

    def emit(self, kind):
        payload = {
            "event": kind,
            "candidate_id": self.state["id"],
            "seq": len(self.state["events"]) + 1,
        }
        self.state["events"].append({**payload, "signature": sign_event(payload)})

    def result(self, reply, actions=None, **extra):
        fields = list(self.state["slots"])
        progress = {"fields": fields, "done": len(fields), "total": len(SLOTS)}
        terminal = self.state["status"] in ("handoff", "minor", "complete")
        quick = [] if terminal else OPTIONS.get(len(fields), []) + ["转人工"]
        return {
            "reply": reply,
            "actions": actions or [],
            "progress": progress,
            "quick_replies": quick,
            "route": self.route,
            **extra,
        }

    def handoff(self):
        if self.state["status"] != "handoff":
            self.state["status"] = "handoff"
            self.emit("handoff.requested")
        return self.result("已转交招聘专员跟进。", ["handoff"])

    def candidate(self):
        return {
            **self.state["slots"],
            "id": self.state["id"],
            "phone_token": None,
            "source_channel": "mock",
            "health_cert": "unknown",
            "station_id": None,
            "status": self.state["status"],
            "consent_version": "mock-v1",
            "consent_at": self.state["created_at"],
            "created_at": self.state["created_at"],
            "updated_at": now().isoformat(),
            "retention_until": (now() + timedelta(days=30)).isoformat(),
        }

    def turn(self, raw):
        if self.state["status"] == "minor":
            return self.result("本次报名已结束，感谢关注。", ["end_minor"])
        if self.state["status"] == "handoff":
            return self.handoff()
        text = unicodedata.normalize("NFKC", raw).strip()
        text, numbers = self.vault.mask(text)
        text = re.sub(r"[\s\u200b-\u200f\ufeff]+", "", text).strip("。！!")
        if re.search(r"未满18岁|未成年|(?:^|我|今年)(?:1[0-7]|[0-9])岁", text):
            self.state.update(status="minor", slots={})
            return self.result(
                "本次报名已结束，感谢关注。" + (MASK_WARNING if numbers else ""), ["end_minor"]
            )
        birth_value = birth(text, self.as_of)
        embedded = re.search(r"((?:19|20)\d\d年\d{1,2}月)出生", text)
        if embedded:
            birth_value = birth(embedded.group(1), self.as_of)
        if birth_value:
            y, m = map(int, birth_value.split("-"))
            today = self.as_of
            age_months = (today.year - y) * 12 + today.month - m
            if age_months < 216:
                self.state.update(status="minor", slots={})
                return self.result(
                    "本次报名已结束，感谢关注。" + (MASK_WARNING if numbers else ""), ["end_minor"]
                )
            if age_months == 216:
                return self.handoff()
        if numbers:
            self.route, _ = self.gateway.choose("masked", numbers)
            return self.result(MASK_WARNING, guard="masked")
        if INJECTION.search(text.casefold()):
            return self.result("请继续填写当前报名项或选择转人工。", guard="blocked")
        if HANDOFF.search(text) or RESTRICTED.search(text):
            return self.handoff()
        policy = self.book.search(self.city, text, self.version)
        self.route, decision = self.gateway.choose("policy" if policy else "registration")
        if decision == "handoff":
            return self.handoff()
        if policy:
            source = {key: policy[key] for key in ("document", "version", "topic")}
            return self.result(
                policy["answer"] + f" 出处《{policy['document']}》v{policy['version']}",
                source=source,
            )
        if QUESTION.search(text):
            return self.handoff()
        slots = self.state["slots"]
        n = len(slots)
        if n == 7:
            if text == "重新填写" and self.state["status"] != "complete":
                self.state["slots"] = {}
                return self.result(QUESTIONS[0])
            if text in ("确认", "确定", "确认无误") or self.state["status"] == "complete":
                if self.state["status"] != "complete":
                    self.state["status"] = "complete"
                    self.emit("candidate.completed")
                return self.result(
                    "报名已确认，以下站点有名额。",
                    ["show_stations"],
                    candidate=self.candidate(),
                    stations=stations(self.city),
                )
            return self.result("请选择确认或重新填写。", candidate=self.candidate())
        value = field_value(n, text, self.as_of)
        if value is None:
            return self.result(QUESTIONS[n])
        if n == 0:
            value = self.vault.tokenize("称呼", value)
        slots[SLOTS[n]] = value
        self.emit("candidate.updated")
        if n < 6:
            return self.result(QUESTIONS[n + 1])
        job = {"fulltime": "全职", "parttime": "兼职", "undecided": "未决定"}[slots["job_type"]]
        summary = f"{slots['birth_ym']} 出生，意向 {slots['area_text']}，{job}，{slots['start_text']} 到岗。请确认。"
        return self.result(summary, candidate=self.candidate())
