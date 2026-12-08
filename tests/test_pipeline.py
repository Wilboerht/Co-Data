from __future__ import annotations

import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from codata.config import Settings
from codata.db import Database
from codata.pipeline import JobCancelled, Pipeline
from codata.providers import BalanceResponse, Provider, SearchResponse
from helpers import search_item, search_payload, user_payload


class FakeAPI:
    def __init__(self) -> None:
        self.search_calls = 0
        self.user_calls: list[str] = []
        self.client = SimpleNamespace(cost=0)
        self.search_result = search_payload(
            [
                search_item("n1", "u1", "咖啡师", liked=100, collected=10, comments=5, shares=1),
                search_item("n2", "u1", "咖啡师", liked=50, collected=2),
                search_item("n3", "u2", "新人", liked=10),
            ]
        )
        self.users = {
            "u1": user_payload("u1", "咖啡师", fans=19360),
            "u2": user_payload("u2", "新人", fans=5000, posted=20),
        }

    def balance(self):
        return {"code": 0, "data": {"remaining_calls": 100000}}

    def xhs_search(self, keyword: str, page: int = 1):
        self.search_calls += 1
        return self.search_result

    def xhs_user(self, user_id: str):
        self.user_calls.append(user_id)
        return self.users[user_id]


class StubProvider(Provider):
    supports_profile_by_id = True
    search_cost_tokens = 1
    user_cost_tokens = 1

    def __init__(
        self,
        provider_id: str,
        *,
        fail_balance: bool = False,
        items: list[dict] | None = None,
        resolved_ids: dict[str, str] | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.label = provider_id
        self.fail_balance = fail_balance
        self.items = items or []
        self.resolved_ids = resolved_ids or {}
        self.balance_calls = 0
        self.user_calls: list[str] = []

    def balance(self) -> BalanceResponse:
        self.balance_calls += 1
        if self.fail_balance:
            raise RuntimeError("balance unavailable")
        return BalanceResponse(Decimal(1000), "token", 1000, "ok")

    def search(self, keyword: str, page: int, state: dict[str, str]) -> SearchResponse:
        return SearchResponse(
            payload={"code": 0}, items=self.items, state={}, has_more=False
        )

    def normalize_search(self, item: dict) -> tuple[dict, dict]:
        return dict(item["note"]), dict(item["author"])

    def user_by_id(self, user_id: str) -> dict:
        self.user_calls.append(user_id)
        return {"code": 0, "user_id": user_id}

    def normalize_user(self, payload: dict, user_id: str) -> dict:
        return {
            "platform": "douyin",
            "user_id": self.resolved_ids.get(user_id, user_id),
            "nickname": user_id,
            "fans": 100,
            "posted": 1,
            "liked": 1,
        }

    def close(self) -> None:
        return None


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name))
        self.settings = Settings(host="", token="", output_dir=Path(self.tmp.name))

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _round(self, max_creators: int | None) -> int:
        return self.db.create_round(
            ["咖啡"],
            pages=1,
            max_creators=max_creators,
            category="咖啡",
            categories={"咖啡": "咖啡"},
        )

    def test_remap_note_authors_moves_creator_rounds(self) -> None:
        round_id = self.db.create_round(["骑行"], platform="douyin")
        self.db.upsert_creator_basic(
            {"platform": "douyin", "user_id": "123456789", "nickname": "旧达人"}
        )
        self.db.upsert_note(
            {
                "platform": "douyin",
                "note_id": "n-remap",
                "author_id": "123456789",
                "title": "骑行",
                "desc": "骑行",
            }
        )
        self.db.add_note_hit(round_id, "douyin", "n-remap", "骑行", 1, 1)
        self.db.refresh_creator_rounds(round_id)
        old_rows = self.db._conn.execute(
            "SELECT user_id FROM creator_rounds WHERE round_id = ?", (round_id,)
        ).fetchall()
        self.assertEqual([row["user_id"] for row in old_rows], ["123456789"])

        updated = self.db.remap_note_authors(
            "douyin", "123456789", "MS4wLjABAAAAremapped-secuid"
        )
        self.assertEqual(updated, 1)
        note = self.db._conn.execute(
            "SELECT author_id FROM notes WHERE note_id = 'n-remap'"
        ).fetchone()
        self.assertEqual(note["author_id"], "MS4wLjABAAAAremapped-secuid")
        rows = self.db._conn.execute(
            "SELECT user_id FROM creator_rounds WHERE round_id = ?", (round_id,)
        ).fetchall()
        self.assertEqual([row["user_id"] for row in rows], ["MS4wLjABAAAAremapped-secuid"])
        stub = self.db._conn.execute(
            "SELECT 1 FROM creators WHERE platform = 'douyin' AND user_id = '123456789'"
        ).fetchone()
        self.assertIsNone(stub)

    def test_run_round_limits_enrichment(self) -> None:
        api = FakeAPI()
        round_id = self._round(1)
        summary = Pipeline(self.settings, self.db, api=api).run_round(round_id)

        self.assertEqual(api.search_calls, 1)
        self.assertEqual(api.user_calls, ["u1"])
        self.assertEqual(summary["cost_tokens"], 90)
        self.assertEqual(summary["authors"], 2)
        self.assertEqual(summary["enriched"], 1)

        rows = self.db.creator_table(round_id)
        self.assertEqual(len(rows), 1)
        u1 = next(row for row in rows if row["user_id"] == "u1")
        self.assertEqual(u1["fans"], 19360)
        self.assertFalse(any(row["user_id"] == "u2" for row in rows))
        self.assertEqual(u1["sample_notes"], 2)
        self.assertEqual(u1["sample_likes"], 150)

        round_row = self.db.get_round(round_id)
        self.assertEqual(round_row["status"], "done")
        job = self.db.latest_job(round_id)
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["cost"], 90)

    def test_target_new_mode_dedupes_against_existing_creators(self) -> None:
        class TargetAPI(FakeAPI):
            def __init__(self) -> None:
                super().__init__()
                self.search_result = search_payload(
                    [
                        search_item("n1", "existing", "已有达人"),
                        search_item("n2", "new1", "新达人1"),
                        search_item("n3", "new2", "新达人2"),
                        search_item("n4", "new3", "新达人3"),
                    ]
                )
                self.users = {
                    "new1": user_payload("new1", "新达人1", fans=1000),
                    "new2": user_payload("new2", "新达人2", fans=2000),
                    "new3": user_payload("new3", "新达人3", fans=3000),
                }

        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "existing", "nickname": "已有达人"}
        )
        round_id = self.db.create_round(
            ["咖啡"],
            pages=3,
            max_creators=2,
            category="咖啡",
            collection_mode="target_new",
        )
        api = TargetAPI()
        summary = Pipeline(self.settings, self.db, api=api).run_round(round_id)

        self.assertEqual(api.search_calls, 3)
        self.assertEqual(sorted(api.user_calls), ["new1", "new2"])
        self.assertTrue(summary["target_reached"])
        self.assertEqual(summary["new_creators"], 3)
        self.assertEqual(
            {row["user_id"] for row in self.db.creator_table(round_id)},
            {"new1", "new2"},
        )
        self.assertIsNone(self.db.get_creator("xhs", "new3"))
        self.assertIn("目标达成", self.db.latest_job(round_id)["stage"])
        self.assertEqual(self.db.target_new_count(round_id), 2)

        rerun_api = TargetAPI()
        rerun_summary = Pipeline(
            self.settings, self.db, api=rerun_api
        ).run_round(round_id)
        self.assertEqual(rerun_api.user_calls, [])
        self.assertTrue(rerun_summary["target_reached"])
        self.assertEqual(rerun_summary["target_enriched"], 2)
        self.assertEqual(
            {row["user_id"] for row in self.db.creator_table(round_id)},
            {"new1", "new2"},
        )

    def test_run_round_matches_existing_leads(self) -> None:
        lead_id = self.db.create_lead(
            platform="xhs", nickname="线索昵称", account_id="u1"
        )
        round_id = self._round(1)
        summary = Pipeline(self.settings, self.db, api=FakeAPI()).run_round(round_id)
        lead = self.db.get_lead(lead_id)
        self.assertEqual(lead["status"], "unverified")
        self.assertEqual(lead["matched_user_id"], "u1")
        self.assertEqual(lead["matched_round_id"], round_id)
        self.assertEqual(lead["nickname"], "咖啡师")
        self.assertEqual(summary["leads_matched"], 1)

    def test_run_round_uses_cache(self) -> None:
        first = FakeAPI()
        Pipeline(self.settings, self.db, api=first).run_round(self._round(1))
        self.assertEqual(first.user_calls, ["u1"])

        second = FakeAPI()
        round_id = self._round(None)
        Pipeline(self.settings, self.db, api=second).run_round(round_id)
        self.assertEqual(second.user_calls, ["u2"])
        self.assertEqual(self.db.get_round(round_id)["cost_tokens"], 90)

    def test_run_round_refresh_users(self) -> None:
        Pipeline(self.settings, self.db, api=FakeAPI()).run_round(self._round(None))

        api = FakeAPI()
        round_id = self._round(None)
        Pipeline(self.settings, self.db, api=api).run_round(round_id, refresh_users=True)
        self.assertEqual(sorted(api.user_calls), ["u1", "u2"])
        self.assertEqual(self.db.get_round(round_id)["cost_tokens"], 135)

    def test_run_round_rejects_job_from_another_round(self) -> None:
        first_round = self._round(None)
        second_round = self._round(None)
        job_id = self.db.claim_job(first_round)
        with self.assertRaises(ValueError):
            Pipeline(self.settings, self.db, api=FakeAPI()).run_round(
                second_round, job_id=job_id
            )

    def test_run_round_rejects_finished_job(self) -> None:
        round_id = self._round(None)
        job_id = self.db.claim_job(round_id)
        self.db.finish_job(
            job_id, round_id, status="done", stage="完成", progress_done=1
        )
        with self.assertRaises(JobCancelled):
            Pipeline(self.settings, self.db, api=FakeAPI()).run_round(
                round_id, job_id=job_id
            )

    def test_partial_search_failure_preserves_existing_creators(self) -> None:
        from codata.client import ProviderError

        class PartialAPI(FakeAPI):
            def __init__(self, fail_keyword: str | None = None) -> None:
                super().__init__()
                self.fail_keyword = fail_keyword

            def xhs_search(self, keyword: str, page: int = 1):
                self.search_calls += 1
                if keyword == self.fail_keyword:
                    raise ProviderError(None, "temporary", retryable=True)
                user_id = "u1" if keyword == "咖啡" else "u2"
                note_id = "n1" if user_id == "u1" else "n3"
                return search_payload(
                    [search_item(note_id, user_id, user_id)]
                )

        round_id = self.db.create_round(
            ["咖啡", "护肤"], max_creators=None, category="测试"
        )
        first = PartialAPI()
        first_summary = Pipeline(self.settings, self.db, api=first).run_round(round_id)
        first_run_id = self.db.get_round(round_id)["latest_run_id"]
        before = {row["user_id"] for row in self.db.creator_table(round_id)}

        second = PartialAPI("护肤")
        summary = Pipeline(self.settings, self.db, api=second).run_round(round_id)

        self.assertEqual(before, {"u1", "u2"})
        self.assertEqual(
            {row["user_id"] for row in self.db.creator_table(round_id)}, before
        )
        self.assertEqual(self.db.get_round(round_id)["latest_run_id"], first_run_id)
        self.assertTrue(summary["snapshot_updated"])
        self.assertTrue(summary["partial_snapshot"])
        self.assertEqual(summary["search_failed_calls"], 1)
        self.assertEqual(second.user_calls, [])
        self.assertIn("已保存部分结果", self.db.latest_job(round_id)["stage"])
        self.assertEqual(
            self.db.round_summary(round_id)["notes"], first_summary["notes"]
        )

    def test_partial_search_failure_keeps_successful_hits(self) -> None:
        from codata.client import ProviderError

        class PartialAPI(FakeAPI):
            def xhs_search(self, keyword: str, page: int = 1):
                self.search_calls += 1
                if keyword == "护肤":
                    raise ProviderError(None, "temporary", retryable=True)
                return search_payload([search_item("n1", "u1", "u1")])

        round_id = self.db.create_round(
            ["咖啡", "护肤"], max_creators=None, category="测试"
        )
        summary = Pipeline(self.settings, self.db, api=PartialAPI()).run_round(round_id)

        self.assertTrue(summary["snapshot_updated"])
        self.assertTrue(summary["partial_snapshot"])
        self.assertIsNone(self.db.get_round(round_id)["latest_run_id"])
        self.assertEqual(
            {row["user_id"] for row in self.db.creator_table(round_id)}, {"u1"}
        )
        self.assertEqual(self.db.round_summary(round_id)["notes"], 1)
        self.assertIn("已保存部分结果", self.db.latest_job(round_id)["stage"])

    def test_pruned_enriched_creator_is_not_fetched_again(self) -> None:
        first = FakeAPI()
        round_id = self._round(2)
        Pipeline(self.settings, self.db, api=first).run_round(round_id)
        self.assertEqual(sorted(first.user_calls), ["u1", "u2"])
        self.db.update_round(round_id, max_creators=1)

        second = FakeAPI()
        Pipeline(self.settings, self.db, api=second).run_round(round_id)
        self.assertEqual(second.user_calls, [])
        rows = self.db.creator_table(round_id)
        self.assertEqual([row["user_id"] for row in rows], ["u1"])
        self.assertIsNotNone(self.db.get_creator("xhs", "u2"))

    def test_call_recomputes_costs_after_concurrent_writes(self) -> None:
        round_id = self._round(1)
        job_id = self.db.claim_job(round_id)
        pipeline = Pipeline(self.settings, self.db)
        pipeline._active_job_id = job_id
        provider = SimpleNamespace(
            client=SimpleNamespace(last_attempts=1, last_cost=45)
        )
        for index in range(2):
            pipeline._call(
                round_id,
                "xhs",
                "search",
                lambda: {"code": 0, "data": []},
                {},
                45,
                f"cost-{index}",
                "/search",
                provider_obj=provider,
            )
            if index == 0:
                self.db.log_api_call(
                    round_id, "xhs", "search", {}, None, 200, 100, 1, job_id=job_id
                )
        self.assertEqual(self.db.get_job(job_id)["cost"], 190)
        self.assertEqual(self.db.get_round(round_id)["cost_tokens"], 190)


    def test_explicit_provider_falls_back_when_preflight_fails(self) -> None:
        round_id = self.db.create_round(
            ["咖啡"], platform="douyin", provider="primary", max_creators=1
        )
        primary = StubProvider("primary", fail_balance=True)
        fallback = StubProvider("fallback")
        pipeline = Pipeline(self.settings, self.db)
        pipeline._provider_candidates = lambda _platform, _requested: [
            primary,
            fallback,
        ]

        summary = pipeline.run_round(round_id)

        self.assertEqual(primary.balance_calls, 1)
        self.assertEqual(fallback.balance_calls, 1)
        self.assertEqual(summary["provider"], "fallback")
        self.assertEqual(self.db.latest_job(round_id)["status"], "done")

    def test_target_new_uses_canonical_ids_after_remapping(self) -> None:
        old_round = self.db.create_round(["旧数据"], platform="douyin")
        self.db.upsert_creator(
            {
                "platform": "douyin",
                "user_id": "resolved-existing",
                "nickname": "已有达人",
                "fans": 100,
                "posted": 1,
                "liked": 1,
            }
        )
        self.db.add_creator_round(old_round, "douyin", "resolved-existing")
        items = [
            {
                "note": {
                    "platform": "douyin",
                    "note_id": "note-existing",
                    "author_id": "123456",
                },
                "author": {"platform": "douyin", "user_id": "123456"},
            },
            {
                "note": {
                    "platform": "douyin",
                    "note_id": "note-new",
                    "author_id": "654321",
                },
                "author": {"platform": "douyin", "user_id": "654321"},
            },
        ]
        provider = StubProvider(
            "douyin-provider",
            items=items,
            resolved_ids={"123456": "resolved-existing"},
        )
        round_id = self.db.create_round(
            ["新数据"],
            platform="douyin",
            provider="douyin-provider",
            max_creators=1,
            collection_mode="target_new",
        )
        pipeline = Pipeline(self.settings, self.db)
        pipeline._provider_candidates = lambda _platform, _requested: [provider]

        summary = pipeline.run_round(round_id)

        self.assertEqual(provider.user_calls, ["123456", "654321"])
        self.assertTrue(summary["target_reached"])
        self.assertEqual(summary["target_enriched"], 1)
        self.assertEqual(summary["enriched"], 2)
        self.assertEqual(self.db.target_new_count(round_id), 1)
        rows = {
            row["user_id"]: row
            for row in self.db._conn.execute(
                "SELECT user_id, target_new FROM creator_rounds WHERE round_id = ?",
                (round_id,),
            ).fetchall()
        }
        self.assertEqual(rows["resolved-existing"]["target_new"], 0)
        self.assertEqual(rows["654321"]["target_new"], 1)

    def test_remap_preserves_target_new_marker(self) -> None:
        round_id = self.db.create_round(
            ["目标"], platform="douyin", collection_mode="target_new", max_creators=1
        )
        self.db.add_creator_round(round_id, "douyin", "old-id")
        self.db.add_creator_round(round_id, "douyin", "new-id")
        self.db.mark_target_new_creators(round_id, "douyin", ["old-id"])

        self.db.remap_note_authors("douyin", "old-id", "new-id")

        rows = self.db._conn.execute(
            "SELECT user_id, target_new FROM creator_rounds WHERE round_id = ?",
            (round_id,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], "new-id")
        self.assertEqual(rows[0]["target_new"], 1)


if __name__ == "__main__":
    unittest.main()
