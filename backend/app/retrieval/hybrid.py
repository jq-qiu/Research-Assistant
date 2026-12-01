"""按名次融合词法和向量检索，只向重排服务提供候选口径。"""

import asyncio
from collections import Counter
import logging
from math import hypot, sumprod

from app.models.client import ModelClient, ModelError
from .business import Index


def fuse(*rankings: list[str], limit: int = 4) -> list[str]:
    scores = Counter()
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            scores[key] += 1 / (60 + rank)
    return [key for key, _ in scores.most_common(limit)]


def cosine(a: list[float], b: list[float]) -> float:
    norm = hypot(*a) * hypot(*b)
    if len(a) != len(b) or not norm:
        raise ModelError("无法计算口径向量相似度")
    return sumprod(a, b) / norm


class HybridSearch:
    def __init__(self, index: Index, model: ModelClient):
        self.index = index
        self.model = model
        self.documents = {d["id"]: {k: d[k] for k in ("id", "title", "text")} for d in index.documents}
        self.texts = {key: f"{doc['title']}。{doc['text']}" for key, doc in self.documents.items()}
        self.vectors = None

    async def search(self, question: str) -> list[dict]:
        local = self.index.search(question, limit=4)
        try:
            async with asyncio.timeout(8):
                if self.vectors is None:
                    query, *vectors = await self.model.embed([question, *self.texts.values()])
                    self.vectors = dict(zip(self.texts, vectors, strict=True))
                else:
                    query, = await self.model.embed([question])
                dense = sorted(self.vectors, key=lambda key: -cosine(query, self.vectors[key]))[:4]
                pool = fuse([d["id"] for d in local], dense)
                ranked = await self.model.rerank(question, [self.texts[k] for k in pool], top_n=min(2, len(pool)))
                # 重排分数不是概率。保留高于本地样例下限、且与首位相近的候选。
                cutoff = max(0.1, max(r["relevance_score"] for r in ranked) / 4)
                hits = [self.documents[pool[r["index"]]] for r in ranked if r["relevance_score"] >= cutoff]
                return hits or local[:2]
        except (ModelError, TimeoutError):
            logging.getLogger(__name__).warning("混合检索不可用，已改用本地口径检索。")
            return local[:2]
