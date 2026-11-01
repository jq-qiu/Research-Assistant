"""小型本地业务资料库。用中文二元组和英文词检索，稳定排序并保留来源编号。"""

from collections import Counter
import json
from math import log
from pathlib import Path
import re


def tokens(text: str) -> list[str]:
    text = re.sub(r"\s+", "", text.lower())
    return re.findall(r"(?=([\u4e00-\u9fff]{2}))", text) + re.findall(r"[a-z_]+|\d+", text)


class Index:
    def __init__(self, documents: list[dict]):
        self.documents = documents
        self.counts = [Counter(tokens("。".join([doc["title"], *doc["terms"], doc["text"]]))) for doc in documents]
        self.df = Counter(word for words in self.counts for word in words)
        self.average = sum(c.total() for c in self.counts) / len(documents)

    def search(self, question: str, limit: int = 2) -> list[dict]:
        query = set(tokens(question))
        normalized = "".join(question.lower().split())
        hits = []
        for doc, words in zip(self.documents, self.counts, strict=True):
            overlap = query.intersection(words)
            exact = any(term.lower() in normalized for term in doc["terms"])
            if not exact and len(overlap) < 3:
                continue
            norm = 1.2 * (0.25 + 0.75 * words.total() / self.average)
            score = sum(log(1 + (len(self.documents) - self.df[w] + 0.5) / (self.df[w] + 0.5))
                        * 2.2 * words[w] / (words[w] + norm) for w in sorted(overlap))
            if exact or score >= 5:
                hits.append((exact, score, doc))
        hits.sort(key=lambda hit: (-hit[0], -hit[1], hit[2]["id"]))
        return [{k: doc[k] for k in ("id", "title", "text")} for _, _, doc in hits[:limit]]

    def ground(self, source: str, hits: list[dict]) -> list[dict]:
        """已确定指标后固定该口径的引用，第二个位置保留相关维度规则。"""
        item = next(doc for doc in self.documents if doc["id"] == source)
        primary = {k: item[k] for k in ("id", "title", "text")}
        return [primary, *[hit for hit in hits if hit["id"] != source][:1]]


SOURCE = Path(__file__).resolve().parents[1] / "olist" / "knowledge.json"
OLIST = Index(json.loads(SOURCE.read_text(encoding="utf-8")))
