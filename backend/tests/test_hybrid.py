"""检查向量召回、重排、超时降级和证据隔离。"""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from app.models.client import ModelError
from app.olist.investigation import plan
from app.retrieval.business import OLIST
from app.retrieval.hybrid import HybridSearch, fuse


class HybridTests(IsolatedAsyncioTestCase):
    def test_combines_ranks_without_score_calibration(self):
        self.assertEqual(fuse(["a", "b"], ["c", "b"]), ["b", "a", "c"])

    async def test_vectors_are_reused_and_weak_results_omitted(self):
        model = AsyncMock()
        vectors = [[0, 1]] * len(OLIST.documents)
        vectors[1] = [1, 0]
        model.embed.side_effect = [[[1, 0], *vectors], [[1, 0]]]
        model.rerank.return_value = [{"index": 0, "relevance_score": 0.95},
                                     {"index": 1, "relevance_score": 0.1}]
        retriever = HybridSearch(OLIST, model)
        question = "超出承诺时点的比例"
        self.assertEqual(OLIST.search(question), [])
        ask = AsyncMock()
        scope = await plan(question, [], {}, ask, retriever=retriever)
        self.assertEqual([d["id"] for d in scope["knowledge"]], ["K02"])
        self.assertEqual(len(model.rerank.await_args.args[1]), 4)
        model.rerank.return_value = [{"index": 0, "relevance_score": 0.001}]
        self.assertFalse(await retriever.search("天气"))
        model.embed.assert_awaited_with(["天气"])
        ask.assert_not_awaited()

    async def test_falls_back_to_local_when_service_unavailable(self):
        model = AsyncMock()
        for error in [ModelError("配置缺失"), TimeoutError()]:
            model.embed.side_effect = error
            with self.assertLogs("app.retrieval.hybrid", level="WARNING"):
                self.assertEqual(await HybridSearch(OLIST, model).search("复购率"), OLIST.search("复购率"))
        model.rerank.assert_not_awaited()
