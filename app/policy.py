"""Versioned, city-scoped retrieval over synthetic policy statements."""

import csv
import hashlib
import json
import math
import re
from pathlib import Path
from urllib.parse import urlsplit

import pg8000.dbapi

SOURCE = Path(__file__).resolve().parents[1] / "fixtures" / "policies.csv"
DIMENSION = 128


def embed(text):
    """Character-bigram feature hashing, normalized for cosine search."""
    text = re.sub(r"[^\w]", "", text.casefold())
    vector = [0.0] * DIMENSION
    for i in range(len(text) - 1):
        bucket = hashlib.blake2s(text[i : i + 2].encode(), digest_size=2).digest()
        vector[int.from_bytes(bucket) % DIMENSION] += 1
    scale = math.sqrt(sum(n * n for n in vector)) or 1
    return [n / scale for n in vector]


class PolicyBook:
    def __init__(self, url="", source=SOURCE):
        self.url = url
        with source.open(encoding="utf-8") as f:
            self.rows = list(csv.DictReader(f))
        self.versions = {}
        self.embeddings = {}
        for row in self.rows:
            city, version = row["city"], row["version"]
            if not re.fullmatch(r"\d+(?:\.\d+)*", version):
                raise ValueError("Invalid policy version")
            self.versions.setdefault(city, set()).add(version)
            key = (city, version, row["topic"])
            if key in self.embeddings:
                raise ValueError("Duplicate policy")
            self.embeddings[key] = embed(row["topic"] + row["terms"] + row["answer"])
        if url:
            self.install()

    def connect(self):
        p = urlsplit(self.url)
        return pg8000.dbapi.connect(
            host=p.hostname,
            port=p.port or 5432,
            user=p.username,
            password=p.password,
            database=p.path.lstrip("/"),
            timeout=8,
        )

    def install(self):
        connection = self.connect()
        try:
            cur = connection.cursor()
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute("""CREATE TABLE IF NOT EXISTS policy_documents (
                city text, version text, topic text, embedding vector(128) NOT NULL,
                PRIMARY KEY (city,version,topic))""")
            for key, vector in self.embeddings.items():
                cur.execute(
                    """INSERT INTO policy_documents VALUES (%s,%s,%s,%s::vector)
                               ON CONFLICT (city,version,topic)
                               DO UPDATE SET embedding=EXCLUDED.embedding""",
                    (*key, json.dumps(vector)),
                )
            connection.commit()
        finally:
            connection.close()

    def version(self, city):
        return max(self.versions[city], key=lambda v: tuple(map(int, v.split("."))))

    def search(self, city, text, version=None):
        version = version or self.version(city)
        vector = embed(text)
        if self.url:
            connection = self.connect()
            try:
                cur = connection.cursor()
                cur.execute(
                    """SELECT topic, 1 - (embedding <=> %s::vector)
                               FROM policy_documents WHERE city=%s AND version=%s""",
                    (json.dumps(vector), city, version),
                )
                similarity = dict(cur.fetchall())
            finally:
                connection.close()
        else:
            similarity = {
                key[2]: sum(a * b for a, b in zip(vector, values))
                for key, values in self.embeddings.items()
                if key[:2] == (city, version)
            }
        candidates = []
        for row in self.rows:
            if row["city"] != city or row["version"] != version:
                continue
            hits = [word for word in row["terms"].split("|") if word in text]
            if not hits:
                continue
            # A topic keyword alone is insufficient evidence for an unrelated policy.
            if row["topic"] == "面试材料" and not re.search(
                "材料|资料|准备|带|凭证|需要什么|报到", text
            ):
                continue
            if row["topic"] == "预约调整" and not re.search("改|调整|换|重新", text):
                continue
            if row["topic"] == "装备领取" and not re.search("领|拿|取|发放", text):
                continue
            if re.search("补贴|费用|罚款|保险|假期|报销|贷款|押金", text):
                continue
            score = len(hits) + 0.35 * float(similarity.get(row["topic"], 0))
            candidates.append((score, row))
        return max(candidates, key=lambda item: item[0])[1] if candidates else None
