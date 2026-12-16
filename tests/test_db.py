from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from codata import jobs
from codata.config import Settings
from codata.db import Database, JobBusyError, SCHEMA, SCHEMA_VERSION
from codata.persistence.leads import LeadConflictError
from codata.normalize import normalize_user_info
from helpers import user_payload


def make_note(
    note_id: str,
    author_id: str,
    liked: int,
    collected: int = 0,
    comments: int = 0,
    shares: int = 0,
    hashtags: list[str] | None = None,
) -> dict:
    return {
        "platform": "xhs",
        "note_id": note_id,
        "author_id": author_id,
        "title": f"笔记 {note_id}",
        "desc": "正文",
        "note_type": "normal",
        "published_at": 1_730_000_000,
        "liked": liked,
        "collected": collected,
        "comments": comments,
        "shares": shares,
        "url": f"https://www.xiaohongshu.com/explore/{note_id}",
        "hashtags": json.dumps(hashtags or ["咖啡"], ensure_ascii=False),
        "raw_json": "{}",
    }


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _seed_round(self) -> int:
        round_id = self.db.create_round(
            ["咖啡"],
            pages=1,
            max_creators=None,
            name="R-TEST-01",
            category="咖啡",
            categories={"咖啡": "咖啡"},
        )
        self.db.upsert_note(make_note("n1", "u1", 100, 10, 5, 1, ["咖啡", "手冲"]))
        self.db.upsert_note(make_note("n2", "u1", 50, 2, 0, 0, ["咖啡"]))
        self.db.upsert_note(make_note("n3", "u2", 10, 0, 0, 0, ["咖啡"]))
        self.db.add_note_hit(round_id, "xhs", "n1", "咖啡", 1, 1)
        self.db.add_note_hit(round_id, "xhs", "n1", "手冲", 1, 2)
        self.db.add_note_hit(round_id, "xhs", "n2", "咖啡", 1, 3)
        self.db.add_note_hit(round_id, "xhs", "n3", "咖啡", 1, 4)
        creator = normalize_user_info(user_payload("u1", "咖啡师", 19360))
        self.db.upsert_creator(creator)
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "u2", "nickname": "新人", "red_id": "r2"}
        )
        self.db.refresh_creator_rounds(round_id)
        return round_id

    def test_aggregation(self) -> None:
        round_id = self._seed_round()
        rows = self.db.creator_table(round_id)
        self.assertEqual(len(rows), 2)
        u1 = next(row for row in rows if row["user_id"] == "u1")
        u2 = next(row for row in rows if row["user_id"] == "u2")

        self.assertEqual(u1["fans"], 19360)
        self.assertEqual(u1["posted"], 399)
        self.assertEqual(u1["sample_notes"], 2)
        self.assertEqual(u1["sample_likes"], 150)
        self.assertEqual(u1["sample_interactions"], 168)
        self.assertEqual(u1["top_note_id"], "n1")
        self.assertIsNone(u1["match_direction"])
        self.assertEqual(u1["status"], "pending")
        tags = json.loads(u1["auto_tags"])
        self.assertIn("咖啡", tags)
        self.assertIn("咖啡师", tags)
        self.assertIn("手冲", tags)

        self.assertIsNone(u2["fans"])
        self.assertEqual(u2["sample_notes"], 1)

        summary = self.db.round_summary(round_id)
        self.assertEqual(summary["creators"], 2)
        self.assertEqual(summary["notes"], 3)
        self.assertEqual(summary["note_hits"], 4)
        tiers = self.db.tier_counts(round_id)
        self.assertEqual(tiers["尾部"], 1)
        self.assertEqual(tiers["未补全"], 1)

    def test_review_preserved_after_refresh(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(
            round_id,
            "xhs",
            "u1",
            status="adopted",
            match_direction="母婴",
            tags_manual="重点,复投",
            remark="联系过了",
        )
        self.db.refresh_creator_rounds(round_id)
        u1 = next(row for row in self.db.creator_table(round_id) if row["user_id"] == "u1")
        self.assertEqual(u1["status"], "adopted")
        self.assertEqual(u1["match_direction"], "母婴")
        self.assertEqual(u1["tags_manual"], "重点,复投")
        self.assertEqual(u1["remark"], "联系过了")

    def test_delete_round(self) -> None:
        round_id = self._seed_round()
        round2 = self.db.create_round(
            ["护肤"],
            pages=1,
            max_creators=None,
            name="KEEP-TEST",
            category="护肤",
            categories={"护肤": "护肤"},
        )
        for note_id in ("n1", "n2", "n3"):
            self.db.add_note_hit(round2, "xhs", note_id, "护肤", 1, 1)
        self.db.refresh_creator_rounds(round2)

        result = self.db.delete_round(round_id)
        self.assertEqual(result["creator_rounds"], 2)
        self.assertIsNone(self.db.get_round(round_id))
        self.assertIsNotNone(self.db.get_round(round2))
        self.assertEqual(len(self.db.creator_table(round2)), 2)
        self.assertIsNotNone(self.db.get_creator("xhs", "u1"))
        self.assertIsNotNone(self.db.get_creator("xhs", "u2"))

    def test_import_creator_rows(self) -> None:
        round_id = self.db.create_round(
            ["护肤"],
            pages=1,
            max_creators=None,
            name="IMPORT-TEST",
            category="护肤",
            categories={"护肤": "护肤"},
        )
        self.db.import_creator_rows(
            round_id,
            [
                {
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import:abc",
                        "nickname": "导入达人",
                        "fans": 123456,
                        "posted": 10,
                        "liked": 1000,
                        "interaction": 2000,
                        "profile_url": "https://example.com",
                        "raw_json": "{}",
                    },
                    "note": {
                        "platform": "xhs",
                        "note_id": "import:note1",
                        "author_id": "import:abc",
                        "title": "代表作标题",
                        "note_type": "import",
                    },
                    "round": {
                        "platform": "xhs",
                        "user_id": "import:abc",
                        "source_keywords": json.dumps(["护肤达人池"], ensure_ascii=False),
                        "top_note_id": "import:note1",
                        "status": "已推荐",
                        "match_direction": "高端护肤",
                        "tags_manual": "上海",
                        "data_round": "第1轮",
                        "tier_label": "腰部（30-100w）",
                        "account_id": "",
                        "cooperation_platform": "小红书",
                        "raw_title": "原始标题",
                    },
                },
                {
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import:nofans",
                        "nickname": "缺粉丝数",
                        "raw_json": "{}",
                    },
                    "round": {
                        "platform": "xhs",
                        "user_id": "import:nofans",
                        "status": "待审核",
                        "tier_label": "中小（1-30w）",
                    },
                },
            ],
        )
        rows = {
            row["user_id"]: row for row in self.db.creator_table(round_id)
        }
        row = rows["import:abc"]
        self.assertEqual(row["nickname"], "导入达人")
        self.assertEqual(row["account_id"], "")
        self.assertEqual(row["data_round"], "第1轮")
        self.assertEqual(row["tier_label"], "腰部")
        self.assertEqual(row["owner_user_id"], None)
        self.assertEqual(row["owner_username"], "")
        self.assertEqual(row["cooperation_platform"], "小红书")
        self.assertEqual(row["raw_title"], "原始标题")
        self.assertEqual(row["status"], "adopted")
        self.assertEqual(row["top_title"], "代表作标题")
        self.assertIsNone(rows["import:nofans"]["tier_label"])
        tiers = self.db.tier_counts(round_id)
        self.assertEqual(
            set(tiers), {"素人", "尾部", "腰部", "头部", "顶流", "未补全"}
        )
        self.assertEqual(tiers["腰部"], 1)
        self.assertEqual(tiers["未补全"], 1)
        facet_values = {item["value"] for item in self.db.creator_facets(round_id)["tiers"]}
        self.assertTrue(facet_values <= set(tiers))
        self.assertEqual(self.db.round_summary(round_id)["notes"], 1)

    def test_multiple_source_keyword_filter_uses_or(self) -> None:
        round_id = self._seed_round()
        both = self.db.query_creators(
            round_id, sources=["咖啡", "手冲"]
        )["items"]
        self.assertEqual({item["user_id"] for item in both}, {"u1", "u2"})
        only_handbrew = self.db.query_creators(round_id, sources=["手冲"])["items"]
        self.assertEqual({item["user_id"] for item in only_handbrew}, {"u1"})
        all_mode = self.db.query_creators(
            round_id, sources=["咖啡", "手冲"], source_mode="all"
        )["items"]
        self.assertEqual({item["user_id"] for item in all_mode}, {"u1"})
        u1 = next(item for item in both if item["user_id"] == "u1")
        self.assertEqual(set(json.loads(u1["source_keywords"])), {"咖啡", "手冲"})

    def test_all_rounds_merges_keywords(self) -> None:
        first = self.db.create_round(["??"], pages=1, max_creators=None, name="ALL-1")
        second = self.db.create_round(["??"], pages=1, max_creators=None, name="ALL-2")
        self.db.upsert_creator(normalize_user_info(user_payload("u1", "多关键词达人", 1000)))
        self.db.upsert_note(make_note("n-all-1", "u1", 10))
        self.db.upsert_note(make_note("n-all-2", "u1", 20))
        self.db.add_note_hit(first, "xhs", "n-all-1", "??", 1, 1)
        self.db.add_note_hit(second, "xhs", "n-all-2", "??", 1, 1)
        self.db.refresh_creator_rounds(first)
        self.db.refresh_creator_rounds(second)

        found = self.db.query_creators(None, sources=["??"])["items"]
        self.assertEqual({item["user_id"] for item in found}, {"u1"})
        self.assertEqual(
            set(json.loads(found[0]["source_keywords"])), {"??", "??"}
        )
        both = self.db.query_creators(
            None, sources=["??", "??"], source_mode="all"
        )["items"]
        self.assertEqual({item["user_id"] for item in both}, {"u1"})

    def test_source_labels_migration(self) -> None:
        import_round = self.db.create_round(
            ["护肤"], pages=1, max_creators=None, name="IMPORT-SOURCE"
        )
        self.db.import_creator_rows(
            import_round,
            [
                {
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import:legacy",
                        "nickname": "导入达人",
                        "raw_json": "{}",
                    },
                    "round": {
                        "platform": "xhs",
                        "user_id": "import:legacy",
                        "source_keywords": json.dumps(["护肤达人池"], ensure_ascii=False),
                    },
                }
            ],
        )
        self.db._migrate_source_labels()
        row = self.db.creator_table(import_round)[0]
        self.assertEqual(json.loads(row["source_keywords"]), [])
        self.assertEqual(json.loads(row["source_labels"]), ["护肤达人池"])
        by_label = self.db.query_creators(import_round, labels=["护肤达人池"])["items"]
        self.assertEqual({item["user_id"] for item in by_label}, {"import:legacy"})
        self.assertTrue(
            any(
                item["value"] == "护肤达人池"
                for item in self.db.creator_facets(import_round)["labels"]
            )
        )
        self.assertEqual(
            self.db.query_creators(import_round, search="护肤达人池")["total"], 1
        )

    def test_source_table_repairs_when_out_of_sync(self) -> None:
        round_id = self._seed_round()
        with self.db._conn:
            self.db._conn.execute("DELETE FROM creator_round_sources")
        self.db._ensure_creator_sources()
        rows = self.db._conn.execute(
            "SELECT kind, COUNT(*) AS count FROM creator_round_sources "
            "WHERE round_id = ? GROUP BY kind",
            (round_id,),
        ).fetchall()
        self.assertTrue(rows)
        self.assertGreater(
            sum(int(row["count"]) for row in rows),
            0,
        )

    def test_bulk_update_review(self) -> None:
        round_id = self._seed_round()
        changed = self.db.bulk_update_review(
            round_id,
            [("xhs", "u1"), ("xhs", "u2")],
            status="shortlisted",
            match_direction="咖啡",
            remark="批量",
        )
        self.assertEqual(changed["changed"], 2)
        self.assertEqual(changed["conflicts"], [])
        rows = {row["user_id"]: row for row in self.db.creator_table(round_id)}
        self.assertEqual(rows["u1"]["status"], "shortlisted")
        self.assertEqual(rows["u2"]["match_direction"], "咖啡")
        self.assertEqual(rows["u2"]["remark"], "批量")

    def test_stale_job_recovery_and_cancel(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.update_job(
            job_id,
            status="running",
            started_at="2000-01-01T00:00:00+00:00",
            heartbeat_at="2000-01-01T00:00:00+00:00",
        )
        stale = self.db.reconcile_stale_jobs(1)
        self.assertIn(job_id, stale)
        self.assertEqual(self.db.get_job(job_id)["status"], "failed")
        job2 = self.db.claim_job(round_id)
        cancelled = self.db.cancel_job(job2)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["stage"], "已取消")
        self.assertEqual(self.db.get_round(round_id)["status"], "cancelled")

    def test_stale_job_keeps_running_while_job_process_alive(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.update_job(
            job_id,
            status="running",
            pid=424242,
            started_at="2000-01-01T00:00:00+00:00",
            heartbeat_at="2000-01-01T00:00:00+00:00",
        )
        with patch("codata.persistence.rounds.process_matches", return_value=True):
            self.assertEqual(self.db.reconcile_stale_jobs(1), [])
        self.assertEqual(self.db.get_job(job_id)["status"], "running")

    def test_stale_pending_job_keeps_queued_while_process_alive(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.update_job(
            job_id,
            status="pending",
            pid=424242,
            heartbeat_at="2000-01-01T00:00:00+00:00",
        )
        with patch("codata.persistence.rounds.pid_alive", return_value=True):
            self.assertEqual(self.db.reconcile_stale_jobs(1), [])
        self.assertEqual(self.db.get_job(job_id)["status"], "pending")

    def test_mark_start_failure_closes_pending_job(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        settings = Settings(host="", token="", output_dir=Path(self.tmp.name))
        with patch("codata.jobs.load_settings", return_value=settings):
            jobs._mark_start_failure(round_id, job_id, "启动失败: 测试")
        job = self.db.get_job(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["stage"], "启动失败")
        self.assertIn("启动失败", job["error"])
        self.assertEqual(self.db.get_round(round_id)["status"], "failed")

    def test_rerun_snapshot_keeps_reviewed_and_drops_stale_collected(self) -> None:
        round_id = self._seed_round()
        self.db._conn.execute(
            "UPDATE note_hits SET last_run_id = 11 WHERE round_id = ?", (round_id,)
        )
        self.db.update_round(round_id, latest_run_id=11)
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.db.add_creator_round(round_id, "xhs", "lead-only")

        self.db.upsert_note(make_note("n4", "u3", 30, 2, 0, 0, ["咖啡"]), commit=True)
        self.db.add_note_hit(round_id, "xhs", "n4", "咖啡", 1, 1, run_id=22)

        removed = self.db.prune_snapshot_creators(round_id, 22)
        self.assertEqual(removed, 1)
        rows = self.db.refresh_creator_rounds(round_id, run_id=22)
        self.assertEqual(rows, 1)
        self.db.update_round(round_id, latest_run_id=22)

        stats = self.db.round_author_stats(round_id)
        self.assertEqual([entry["user_id"] for entry in stats], ["u3"])
        table = {row["user_id"]: row for row in self.db.creator_table(round_id)}
        self.assertIn("u1", table)
        self.assertEqual(table["u1"]["status"], "adopted")
        self.assertIn("u3", table)
        self.assertIn("lead-only", table)
        self.assertNotIn("u2", table)

        summary = self.db.round_summary(round_id)
        self.assertEqual(summary["note_hits"], 1)
        self.assertEqual(summary["notes"], 2)

    def test_note_hit_rerun_updates_last_run(self) -> None:
        round_id = self._seed_round()
        self.db.add_note_hit(round_id, "xhs", "n1", "咖啡", 1, 1, run_id=1)
        self.db.add_note_hit(round_id, "xhs", "n1", "咖啡", 2, 5, run_id=2)
        row = self.db._conn.execute(
            "SELECT page, rank, last_run_id FROM note_hits "
            "WHERE round_id = ? AND note_id = 'n1' AND keyword = '咖啡'",
            (round_id,),
        ).fetchone()
        self.assertEqual(row["page"], 2)
        self.assertEqual(row["rank"], 5)
        self.assertEqual(row["last_run_id"], 2)

    def test_prune_trash_removes_expired_files(self) -> None:
        trash = Path(self.tmp.name) / "trash"
        trash.mkdir()
        old = trash / "old.json"
        old.write_text("{}", encoding="utf-8")
        os.utime(old, (0, 0))
        report = self.db.prune_trash(1)
        self.assertEqual(report["deleted"], 1)
        self.assertFalse(old.exists())

    def test_cancelled_process_blocks_claim_and_archive(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.cancel_job(job_id)
        self.db.update_job(job_id, pid=424242)
        with patch("codata.persistence.rounds.process_matches", return_value=True):
            with self.assertRaises(JobBusyError):
                self.db.claim_job(round_id)
            with self.assertRaises(ValueError):
                self.db.archive_round(round_id)
            impact = self.db.round_impact(round_id)
            self.assertTrue(impact["live_process"])
            self.assertFalse(impact["can_purge"])
        with patch("codata.persistence.rounds.process_matches", return_value=False):
            self.assertIsInstance(self.db.claim_job(round_id), int)


    def test_prune_preserves_claimed_creator(self) -> None:
        round_id = self._seed_round()
        self.db.claim_creator(round_id, "xhs", "u2", 1)
        deleted = self.db.prune_round_creators(round_id, 1)
        self.assertEqual(deleted, 1)
        rows = {row["user_id"]: row for row in self.db.creator_table(round_id)}
        self.assertEqual(set(rows), {"u2"})
        self.assertEqual(rows["u2"]["owner_user_id"], 1)

    def test_delete_round_cleans_lead_references(self) -> None:
        round_id = self._seed_round()
        lead_id = self.db.create_lead(
            platform="xhs", nickname="线索", source_round_id=round_id
        )
        self.assertTrue(self.db.lead_rounds(lead_id))
        with self.assertRaises(ValueError):
            self.db.delete_round(round_id)
        self.db.delete_round(round_id, force=True)
        self.assertIsNone(self.db.get_lead(lead_id)["source_round_id"])
        self.assertEqual(self.db.lead_rounds(lead_id), [])

    def test_delete_round_rejects_active_job(self) -> None:
        round_id = self._seed_round()
        self.db.claim_job(round_id)
        with self.assertRaises(ValueError):
            self.db.delete_round(round_id)

    def test_update_lead_source_round_sync(self) -> None:
        first = self._seed_round()
        second = self.db.create_round(
            ["护肤"], pages=1, max_creators=None, name="LEAD-ROUND-2"
        )
        lead_id = self.db.create_lead(
            platform="xhs", nickname="线索", source_round_id=first
        )
        self.db.update_lead(lead_id, source_round_id=second)
        self.assertEqual(
            [row["round_id"] for row in self.db.lead_rounds(lead_id)], [second]
        )

    def test_update_lead_optimistic_lock(self) -> None:
        lead_id = self.db.create_lead(platform="xhs", nickname="lock")
        before = self.db.get_lead(lead_id)
        self.db.update_lead(
            lead_id,
            nickname="first",
            expected_updated_at=before["updated_at"],
        )
        with self.assertRaises(LeadConflictError):
            self.db.update_lead(
                lead_id,
                nickname="second",
                expected_updated_at=before["updated_at"],
            )
        self.assertEqual(self.db.get_lead(lead_id)["nickname"], "first")

    def test_creator_claim(self) -> None:
        round_id = self._seed_round()
        first = self.db.claim_creator(round_id, "xhs", "u1", 1)
        self.assertTrue(first["ok"])
        self.assertFalse(first["already_mine"])
        owner = self.db.creator_owner(round_id, "xhs", "u1")
        self.assertEqual(owner["owner_user_id"], 1)
        self.assertIsNotNone(owner["claimed_at"])

        conflict = self.db.claim_creator(round_id, "xhs", "u1", 2)
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["owner_user_id"], 1)

        mine = self.db.claim_creators(round_id, [("xhs", "u1"), ("xhs", "u2")], 1)
        self.assertEqual(mine["already_mine"], 1)
        self.assertEqual(mine["claimed"], 1)
        owned = self.db.query_creators(round_id, owner="1")["items"]
        self.assertEqual({item["user_id"] for item in owned}, {"u1", "u2"})
        unassigned = self.db.query_creators(round_id, owner="unassigned")["items"]
        self.assertEqual(unassigned, [])

        conflict_release = self.db.release_creator(
            round_id, "xhs", "u1", expected_owner_user_id=2
        )
        self.assertFalse(conflict_release["ok"])
        released = self.db.release_creator(round_id, "xhs", "u1", expected_owner_user_id=1)
        self.assertTrue(released["released"])
        self.assertEqual(released["previous"]["owner_user_id"], 1)
        self.assertIsNone(self.db.creator_owner(round_id, "xhs", "u1")["owner_user_id"])

    def test_creator_cache_and_jobs(self) -> None:
        self.db.upsert_creator(normalize_user_info(user_payload("u1")))
        self.assertTrue(self.db.creator_is_fresh("xhs", "u1", 7))
        self.assertFalse(self.db.creator_is_fresh("xhs", "u1", 0))
        self.assertFalse(self.db.creator_is_fresh("xhs", "missing", 7))

        job_id = self.db.create_job(1)
        self.db.update_job(job_id, status="running", stage="搜索", progress_done=1, progress_total=3)
        job = self.db.latest_job(1)
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "running")
        self.assertEqual(job["progress_done"], 1)

    def test_keywords_and_rounds(self) -> None:
        keyword_id = self.db.ensure_keyword("咖啡", "咖啡")
        self.db.update_keyword(keyword_id, category="饮品", enabled=False)
        keyword = next(row for row in self.db.list_keywords() if row["id"] == keyword_id)
        self.assertEqual(keyword["category"], "饮品")
        self.assertEqual(keyword["enabled"], 0)
        with self.assertRaises(ValueError):
            self.db.create_round([], pages=1)

    def test_disabled_keyword_blocks_round_creation(self) -> None:
        keyword_id = self.db.ensure_keyword("停用词")
        self.db.update_keyword(keyword_id, enabled=False)
        with self.assertRaises(ValueError):
            self.db.create_round(["停用词"])
        self.assertEqual(self.db.list_rounds(), [])

    def test_archive_hides_round_from_all_round_views(self) -> None:
        round_id = self._seed_round()
        self.db.archive_round(round_id)
        self.assertEqual(self.db.list_rounds(), [])
        self.assertEqual(self.db.list_rounds(include_archived=True)[0]["id"], round_id)
        self.assertEqual(self.db.query_creators(None)["total"], 0)
        self.db.restore_round(round_id)
        self.assertEqual(self.db.list_rounds()[0]["id"], round_id)
        self.assertEqual(self.db.query_creators(None)["total"], 2)

    def test_cancel_updates_costs(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.update_job(job_id, status="running")
        self.db.log_api_call(
            round_id, "xhs", "search", {"keyword": "咖啡"}, None, 200, 45, 10,
            job_id=job_id,
        )
        cancelled = self.db.cancel_job(job_id, cancelled_by=1)
        self.assertIsNotNone(cancelled)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["cost"], 45)
        self.assertEqual(self.db.get_round(round_id)["cost_tokens"], 45)

    def test_missing_profile_metrics_stay_null(self) -> None:
        creator = normalize_user_info({"code": 0, "data": {"userid": "u-empty"}})
        self.db.upsert_creator(creator)
        row = self.db.get_creator("xhs", "u-empty")
        self.assertIsNone(row["fans"])
        self.assertIsNone(row["posted"])
        updated = normalize_user_info(
            {
                "code": 0,
                "data": {"userid": "u-empty", "fans": 123, "note_num_stat": {"posted": 4}},
            }
        )
        self.db.upsert_creator(updated)
        self.assertEqual(self.db.get_creator("xhs", "u-empty")["fans"], 123)
        missing_again = normalize_user_info({"code": 0, "data": {"userid": "u-empty"}})
        self.db.upsert_creator(missing_again)
        self.assertEqual(self.db.get_creator("xhs", "u-empty")["fans"], 123)

    def test_upsert_creator_does_not_clear_fields_with_empty_values(self) -> None:
        self.db.upsert_creator(normalize_user_info(user_payload()))
        self.db.upsert_creator(
            {
                "platform": "xhs",
                "user_id": "u1",
                "red_id": "",
                "nickname": "",
                "avatar": "",
                "desc": "",
                "tags_json": "[]",
                "ip_location": "",
                "verify_info": "",
                "profile_url": "",
                "raw_json": "",
            }
        )
        row = self.db.get_creator("xhs", "u1")
        self.assertEqual(row["nickname"], "咖啡师")
        self.assertEqual(row["fans"], 19360)
        self.assertEqual(json.loads(row["tags_json"]), ["女", "上海"])
        self.assertEqual(
            row["profile_url"], "https://www.xiaohongshu.com/user/profile/u1"
        )

    def test_dedupe_dry_run_does_not_modify_identities(self) -> None:
        now = self.db._conn.execute("SELECT datetime('now')").fetchone()[0]
        cur = self.db._conn.execute(
            """
            INSERT INTO leads (platform, nickname, account_id, profile_url, raw_title,
                source, status, legacy_user_id, raw_json, created_at, updated_at)
            VALUES ('xhs', '未规范化', '', ?, '', 'manual', 'unverified', '', '{}', ?, ?)
            """,
            (
                "https://www.xiaohongshu.com/user/profile/u20?xsec_token=abc",
                now,
                now,
            ),
        )
        lead_id = int(cur.lastrowid)
        self.db._conn.commit()
        before = self.db.get_lead(lead_id)["profile_url"]
        report = self.db.dedupe_leads(apply=False)
        self.assertGreaterEqual(report["identity_updates"], 1)
        self.assertEqual(self.db.get_lead(lead_id)["profile_url"], before)
        applied = self.db.dedupe_leads(apply=True)
        self.assertEqual(applied["identity_updates"], 0)
        self.assertEqual(
            self.db.get_lead(lead_id)["profile_url"],
            "https://www.xiaohongshu.com/user/profile/u20",
        )

    def test_finish_job_does_not_overwrite_cancelled_job(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.cancel_job(job_id)
        ok = self.db.finish_job(
            job_id,
            round_id,
            status="done",
            stage="完成",
            progress_done=1,
            cost=10,
            round_cost=10,
        )
        self.assertFalse(ok)
        self.assertEqual(self.db.get_job(job_id)["status"], "cancelled")
        self.assertEqual(self.db.get_round(round_id)["status"], "cancelled")

    def test_backup_retention_policy_supports_dry_run_and_apply(self) -> None:
        root = Path(self.tmp.name)
        for index in range(5):
            (root / f"codata.sqlite.bak-test-{index:02d}").write_bytes(b"x" * 100)
        report = self.db.prune_backups(retention_days=0, retention_count=2)
        self.assertEqual(report["backups"], 5)
        self.assertEqual(report["expired"], 3)
        self.assertEqual(report["bytes"], 300)
        self.assertEqual(len(list(root.glob("codata.sqlite.bak-*"))), 5)
        applied = self.db.prune_backups(
            retention_days=0,
            retention_count=2,
            apply=True,
        )
        self.assertEqual(applied["deleted"], 3)
        self.assertEqual(applied["errors"], [])
        self.assertEqual(
            {path.name for path in root.glob("codata.sqlite.bak-*")},
            {"codata.sqlite.bak-test-03", "codata.sqlite.bak-test-04"},
        )

    def test_full_backup_directories_follow_retention_policy(self) -> None:
        root = Path(self.tmp.name)
        backup_root = root / "backups"
        for index in range(3):
            target = backup_root / f"codata-2026010{index + 1}-000000"
            target.mkdir(parents=True)
            (target / "codata.sqlite").write_bytes(b"x" * 100)
            timestamp = 1_767_225_600 + index
            (target / "codata.sqlite").touch()
            target.touch()
            os.utime(target, (timestamp, timestamp))
        report = self.db.prune_backups(retention_days=0, retention_count=1)
        self.assertEqual(report["backups"], 3)
        self.assertEqual(report["expired"], 2)
        self.assertEqual(report["bytes"], 200)
        applied = self.db.prune_backups(
            retention_days=0, retention_count=1, apply=True
        )
        self.assertEqual(applied["deleted"], 2)
        self.assertEqual(
            [path.name for path in backup_root.iterdir()],
            ["codata-20260103-000000"],
        )

    def test_schema_v24_adds_email_policy_and_skip_tables(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v24"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(
            SCHEMA.replace(
                "    paused_reason TEXT NOT NULL DEFAULT '',\n"
                "    policy_mode TEXT NOT NULL DEFAULT 'campaign'\n",
                "    paused_reason TEXT NOT NULL DEFAULT ''\n",
            )
            .replace("    sender_title TEXT NOT NULL DEFAULT '',\n", "")
            .replace("    sender_wechat TEXT NOT NULL DEFAULT '',\n", "")
        )
        legacy.execute("DROP TABLE email_campaign_skips")
        legacy.execute("PRAGMA user_version = 24")
        legacy.execute(
            "INSERT INTO rounds (id, name, status, created_at) "
            "VALUES (1, 'OLD-V24', 'done', '2026-01-01')"
        )
        legacy.commit()
        legacy.close()

        self.db = Database(path)

        campaign_columns = {
            row["name"]
            for row in self.db._conn.execute("PRAGMA table_info(email_campaigns)")
        }
        tables = {
            row["name"]
            for row in self.db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertIn("policy_mode", campaign_columns)
        self.assertIn("email_campaign_skips", tables)
        self.assertIn("round_cost_totals", tables)
        self.assertEqual(
            self.db._conn.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION,
        )
        self.assertEqual(self.db.get_round(1)["name"], "OLD-V24")

    def test_schema_v28_adds_microsoft_oauth_columns(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v28"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(
            SCHEMA.replace("    auth_method TEXT NOT NULL DEFAULT 'password',\n", "")
            .replace("    oauth_tenant_id TEXT NOT NULL DEFAULT '',\n", "")
            .replace("    oauth_client_id TEXT NOT NULL DEFAULT '',\n", "")
        )
        legacy.execute("PRAGMA user_version = 28")
        legacy.execute(
            "INSERT INTO rounds (id, name, status, created_at) "
            "VALUES (1, 'OLD-V28', 'done', '2026-01-01')"
        )
        legacy.commit()
        legacy.close()

        self.db = Database(path)

        columns = {
            row["name"]
            for row in self.db._conn.execute("PRAGMA table_info(email_accounts)")
        }
        self.assertTrue(
            {"auth_method", "oauth_tenant_id", "oauth_client_id"}.issubset(columns)
        )
        self.assertEqual(
            self.db._conn.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION,
        )
        self.assertEqual(self.db.get_round(1)["name"], "OLD-V28")

    def test_cost_totals_survive_repeated_api_retention(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)

        def add_call(cost: int, timestamp: str) -> None:
            self.db.log_api_call(
                round_id,
                "xhs",
                "search",
                {},
                None,
                200,
                cost,
                10,
                job_id=job_id,
            )
            self.db._conn.execute(
                "UPDATE api_calls SET ts = ? WHERE id = (SELECT MAX(id) FROM api_calls)",
                (timestamp,),
            )
            self.db._conn.commit()

        add_call(10, "2020-01-01T00:00:00.000+00:00")
        add_call(20, "2020-01-02T00:00:00.000+00:00")
        add_call(30, "2999-01-01T00:00:00.000+00:00")
        self.assertEqual(self.db.prune_raw_and_calls(0, 1)["api_calls"], 2)
        self.assertEqual(self.db.sum_round_cost(round_id), 60)
        self.assertEqual(self.db.sum_job_cost(job_id), 60)
        self.assertEqual(self.db.prune_raw_and_calls(0, 1)["api_calls"], 0)
        self.assertEqual(self.db.sum_round_cost(round_id), 60)
        self.assertEqual(self.db.sum_job_cost(job_id), 60)

        add_call(5, "2020-01-03T00:00:00.000+00:00")
        self.assertEqual(self.db.prune_raw_and_calls(0, 1)["api_calls"], 1)
        self.assertEqual(self.db.sum_round_cost(round_id), 65)
        self.assertEqual(self.db.sum_job_cost(job_id), 65)

    def test_cooperation_status_is_independent_of_latest_round(self) -> None:
        old_round = self._seed_round()
        self.db.update_review(old_round, "xhs", "u1", status="adopted")
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "not_contacted")
        old_cooperation = creator["cooperation_updated_at"]
        self.assertTrue(old_cooperation)
        new_round = self.db.create_round(["新轮次"], name="COOP-NEW")
        self.db.add_creator_round(new_round, "xhs", "u1")
        row = self.db.query_creators(None)["items"][0]
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["cooperation_status"], "not_contacted")
        self.assertEqual(row["round_status"], "pending")
        self.assertEqual(row["round_id"], new_round)
        self.assertTrue(row["updated_at"])
        self.assertEqual(row["enrichment_status"], "complete")
        self.assertEqual(self.db.dashboard_breakdown(None)["metrics"]["adopted"], 0)
        all_facets = self.db.creator_facets(None)
        all_cooperation_facets = {
            item["value"]: item["count"]
            for item in all_facets["cooperation_statuses"]
        }
        self.assertEqual(all_cooperation_facets.get("not_contacted", 0), 1)
        old_facets = self.db.creator_facets(old_round)
        old_cooperation_facets = {
            item["value"]: item["count"]
            for item in old_facets["cooperation_statuses"]
        }
        self.assertEqual(old_cooperation_facets["not_contacted"], 1)

        result = self.db.update_cooperation(
            "xhs",
            "u1",
            "contacted",
            expected_status="not_contacted",
            expected_updated_at=old_cooperation,
        )
        self.assertTrue(result["changed"])
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "contacted"
        )
        with self.assertRaises(ValueError):
            self.db.update_cooperation(
                "xhs",
                "u1",
                "negotiating",
                expected_status="not_contacted",
                expected_updated_at=old_cooperation,
            )

        self.db.update_review(new_round, "xhs", "u1", status="rejected")
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "contacted")
        self.assertEqual(self.db.query_creators(None)["items"][0]["status"], "rejected")

        with self.assertRaises(ValueError):
            self.db.update_cooperation("xhs", "u1", "")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "contacted"
        )

    def test_cooperation_status_survives_round_delete(self) -> None:
        old_round = self._seed_round()
        self.db.update_review(old_round, "xhs", "u1", status="adopted")
        self.assertTrue(self.db.get_creator("xhs", "u1")["cooperation_status"])
        new_round = self.db.create_round(["新轮次"], name="COOP-DELETE")
        self.db.add_creator_round(new_round, "xhs", "u1")
        self.db.update_cooperation("xhs", "u1", "cooperating")
        self.db.delete_round(old_round)
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "cooperating"
        )
        self.db.update_cooperation("xhs", "u1", "negotiating")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "negotiating"
        )

    def test_cooperation_enrollment_transition_and_cancel(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "not_contacted"
        )
        with self.assertRaises(ValueError):
            self.db.update_cooperation("xhs", "u1", "")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "not_contacted"
        )
        self.db.update_review(round_id, "xhs", "u1", remark="只改备注")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "not_contacted"
        )
        self.db.update_cooperation("xhs", "u1", "contacted")
        self.db.update_review(round_id, "xhs", "u1", status="rejected")
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "contacted")
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "contacted"
        )
        self.db.update_cooperation("xhs", "u1", "cancelled")
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "cancelled")
        self.assertEqual(creator["cooperation_count"], 1)

    def test_delete_cooperation_case_cascades_and_recomputes_summary(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        first = self.db.cooperation_cases("xhs", "u1")[0]
        self.db.add_cooperation_work(
            first["id"],
            {"platform": "xhs", "url": "https://example.com/work/1"},
            actor_user_id=None,
        )
        self.db.add_cooperation_attachment(
            first["id"],
            original_name="quote.txt",
            storage_key="cooperation_attachments/1/quote.txt",
            content_type="text/plain",
            size_bytes=10,
            sha256="0" * 64,
            category="other",
            description="",
            uploaded_by=None,
        )
        self.db.complete_cooperation_case(first["id"])
        second = self.db.create_cooperation_case("xhs", "u1")

        result = self.db.delete_cooperation_case(first["id"])
        self.assertEqual(result["seq"], 1)
        self.assertEqual(result["impact"]["works"], 1)
        self.assertEqual(result["impact"]["attachments"], 1)
        self.assertEqual(
            result["storage_keys"], ["cooperation_attachments/1/quote.txt"]
        )
        self.assertEqual(
            [item["id"] for item in self.db.cooperation_cases("xhs", "u1")],
            [second["case_id"]],
        )
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_count"], 1)
        self.assertEqual(creator["cooperation_case_id"], second["case_id"])
        for table in (
            "cooperation_events",
            "cooperation_works",
            "cooperation_attachments",
        ):
            remaining = self.db._conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE case_id = ?",
                (first["id"],),
            ).fetchone()["n"]
            self.assertEqual(remaining, 0)

        self.db.delete_cooperation_case(second["case_id"])
        creator = self.db.get_creator("xhs", "u1")
        self.assertFalse(creator["cooperation_status"])
        self.assertEqual(creator["cooperation_count"], 0)
        self.assertIsNone(creator["cooperation_case_id"])
        self.assertTrue(creator["cooperation_reset_at"])
        self.assertEqual(self.db.cooperation_cases("xhs", "u1"), [])
        with self.assertRaises(ValueError):
            self.db.delete_cooperation_case(first["id"])

        # Re-saving adoption must not silently re-enroll a deleted cooperation.
        self.db.update_review(round_id, "xhs", "u1", status="pending")
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.assertEqual(self.db.cooperation_cases("xhs", "u1"), [])
        creator = self.db.get_creator("xhs", "u1")
        self.assertFalse(creator["cooperation_status"])
        self.assertEqual(creator["cooperation_count"], 0)

        # Explicitly starting cooperation clears the reset marker.
        self.db.create_cooperation_case("xhs", "u1")
        cases = self.db.cooperation_cases("xhs", "u1")
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["seq"], 1)
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "not_contacted")
        self.assertEqual(creator["cooperation_count"], 1)
        self.assertIsNone(creator["cooperation_reset_at"])

    def test_explicit_status_wins_over_auto_enroll(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(
            round_id,
            "xhs",
            "u1",
            status="adopted",
            cooperation_status="contacted",
            expected_cooperation_status="",
        )
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "contacted")
        cases = self.db.cooperation_cases("xhs", "u1")
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["status"], "contacted")
        row = next(
            row
            for row in self.db.creator_table(round_id)
            if row["user_id"] == "u1"
        )
        self.assertEqual(row["status"], "adopted")

    def test_combined_review_and_cooperation_update_is_atomic(self) -> None:
        round_id = self._seed_round()
        with self.assertRaises(ValueError):
            self.db.update_review(
                round_id,
                "xhs",
                "u1",
                status="adopted",
                cooperation_status="contacted",
                expected_status="shortlisted",
            )
        creator = self.db.get_creator("xhs", "u1")
        self.assertFalse(creator["cooperation_status"])
        row = next(
            row
            for row in self.db.creator_table(round_id)
            if row["user_id"] == "u1"
        )
        self.assertEqual(row["status"], "pending")
        self.assertFalse(row["cooperation_status"])

        with self.assertRaises(ValueError):
            self.db.update_review(
                round_id,
                "xhs",
                "u1",
                status="adopted",
                cooperation_status="contacted",
                expected_cooperation_status="declined",
            )
        creator = self.db.get_creator("xhs", "u1")
        self.assertFalse(creator["cooperation_status"])

    def test_cancelled_cooperation_survives_refresh_and_same_adoption(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.db.update_cooperation("xhs", "u1", "cancelled")
        self.db.refresh_creator_rounds(round_id)
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "cancelled"
        )
        self.db.add_creator_round(round_id, "xhs", "u1", status="adopted")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "cancelled"
        )
        self.db.update_review(round_id, "xhs", "u1", status="rejected")
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "cancelled")
        self.assertEqual(creator["cooperation_count"], 1)

    def test_bulk_update_cooperation_and_conflicts(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.db.update_review(round_id, "xhs", "u2", status="adopted")
        result = self.db.bulk_update_cooperation(
            [
                {"platform": "xhs", "user_id": "u1", "expected_status": "not_contacted"},
                {"platform": "xhs", "user_id": "u2", "expected_status": "declined"},
            ],
            "contacted",
        )
        self.assertEqual(result["changed"], 1)
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(result["conflicts"][0]["user_id"], "u2")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "contacted"
        )
        self.assertEqual(self.db.get_creator("xhs", "u2")["cooperation_status"], "not_contacted")
        user_id = self.db.create_user("coop-user", None)
        result = self.db.bulk_update_cooperation(
            [{"platform": "xhs", "user_id": "u2"}],
            "cooperating",
            claim_user_id=user_id,
        )
        self.assertEqual(result["changed"], 1)
        creator = self.db.get_creator("xhs", "u2")
        self.assertEqual(creator["cooperation_status"], "cooperating")
        self.assertEqual(creator["follow_up_user_id"], user_id)

    def test_cooperation_filters_facets_and_stale(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.db.update_review(round_id, "xhs", "u2", status="adopted")
        self.db.update_cooperation("xhs", "u1", "contacted")
        result = self.db.query_creators(round_id, cooperation=["contacted"])
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["user_id"], "u1")
        result = self.db.query_creators(round_id, cooperation=["none"])
        self.assertEqual(result["total"], 0)
        facets = self.db.creator_facets(round_id)
        counts = {
            item["value"]: item["count"]
            for item in facets["cooperation_statuses"]
        }
        self.assertEqual(counts["contacted"], 1)
        self.assertEqual(counts["not_contacted"], 1)
        self.db._conn.execute(
            "UPDATE creators SET cooperation_updated_at = ? "
            "WHERE platform = 'xhs' AND user_id = 'u1'",
            ("2000-01-01T00:00:00.000+00:00",),
        )
        self.db._conn.commit()
        result = self.db.query_creators(round_id, cooperation_stale_days=7)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["user_id"], "u1")

    def test_dashboard_all_rounds_uses_latest_review_and_cooperation(self) -> None:
        old_round = self._seed_round()
        self.db.update_review(old_round, "xhs", "u1", status="adopted")
        new_round = self.db.create_round(["新轮次"], name="DASH-NEW")
        self.db.add_creator_round(new_round, "xhs", "u1")
        breakdown = self.db.dashboard_breakdown(None)
        self.assertEqual(breakdown["metrics"]["creators"], 2)
        self.assertEqual(breakdown["metrics"]["adopted"], 0)
        self.assertEqual(breakdown["status_counts"].get("adopted", 0), 0)
        self.assertEqual(breakdown["status_counts"]["pending"], 2)
        self.assertEqual(breakdown["cooperation_counts"].get("not_contacted"), 1)
        self.assertEqual(breakdown["cooperation_counts"].get("none"), 1)
        self.assertEqual(breakdown["cooperation_metrics"]["enrolled"], 1)
        self.assertEqual(breakdown["cooperation_metrics"]["open"], 1)
        old_breakdown = self.db.dashboard_breakdown(old_round)
        self.assertEqual(old_breakdown["cooperation_counts"]["not_contacted"], 1)

    def test_cooperation_creator_survives_round_delete(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.db.update_review(round_id, "xhs", "u2", status="adopted")
        self.db.update_cooperation("xhs", "u2", "contacted")
        self.db.delete_round(round_id)
        self.assertIsNotNone(self.db.get_creator("xhs", "u1"))
        self.assertIsNotNone(self.db.get_creator("xhs", "u2"))
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "not_contacted"
        )
        self.assertEqual(
            self.db.get_creator("xhs", "u2")["cooperation_status"], "contacted"
        )

    def test_import_creator_rows_with_cooperation_status(self) -> None:
        round_id = self.db.create_round(["导入"], name="IMPORT-COOP")
        self.db.import_creator_rows(
            round_id,
            [
                {
                    "cooperation_status": "合作中",
                    "cooperation_updated_at": "2026-01-03T00:00:00.000+00:00",
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import-coop",
                        "nickname": "导入合作达人",
                    },
                    "note": None,
                    "round": {
                        "platform": "xhs",
                        "user_id": "import-coop",
                        "status": "adopted",
                        "account_id": "import-coop",
                    },
                }
            ],
        )
        creator = self.db.get_creator("xhs", "import-coop")
        self.assertEqual(creator["cooperation_status"], "cooperating")
        self.assertEqual(
            creator["cooperation_updated_at"], "2026-01-03T00:00:00.000+00:00"
        )
        self.db.import_creator_rows(
            round_id,
            [
                {
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import-adopted",
                        "nickname": "导入已采用",
                    },
                    "note": None,
                    "round": {
                        "platform": "xhs",
                        "user_id": "import-adopted",
                        "status": "adopted",
                        "account_id": "import-adopted",
                    },
                }
            ],
        )
        creator = self.db.get_creator("xhs", "import-adopted")
        self.assertEqual(creator["cooperation_status"], "not_contacted")

        self.db.import_creator_rows(
            round_id,
            [
                {
                    "cooperation_status": "已联系",
                    "cooperation_updated_at": "2026-01-04 08:30:00",
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import-normalized-time",
                        "nickname": "导入时间格式",
                    },
                    "note": None,
                    "round": {
                        "platform": "xhs",
                        "user_id": "import-normalized-time",
                        "status": "adopted",
                        "account_id": "import-normalized-time",
                    },
                }
            ],
        )
        creator = self.db.get_creator("xhs", "import-normalized-time")
        self.assertEqual(
            creator["cooperation_updated_at"], "2026-01-04T08:30:00.000+00:00"
        )

        self.db.import_creator_rows(
            round_id,
            [
                {
                    "cooperation_status": "completed",
                    "cooperation_updated_at": "2026-01-05T00:00:00.000+00:00",
                    "creator": {
                        "platform": "xhs",
                        "user_id": "import-completed",
                        "nickname": "导入已完成",
                    },
                    "note": None,
                    "round": {
                        "platform": "xhs",
                        "user_id": "import-completed",
                        "status": "adopted",
                        "account_id": "import-completed",
                    },
                }
            ],
        )
        creator = self.db.get_creator("xhs", "import-completed")
        self.assertEqual(creator["cooperation_status"], "completed")
        self.assertEqual(creator["cooperation_count"], 1)
        cases = self.db.cooperation_cases("xhs", "import-completed")
        self.assertEqual(cases[0]["status"], "completed")
        self.assertEqual(
            cases[0]["completed_at"], "2026-01-05T00:00:00.000+00:00"
        )

    def test_import_cooperation_after_terminal_creates_new_case(self) -> None:
        round_id = self._seed_round()
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        self.db.update_cooperation("xhs", "u1", "completed")
        new_round = self.db.create_round(["咖啡"], name="IMPORT-RERUN")
        self.db.import_creator_rows(
            new_round,
            [
                {
                    "cooperation_status": "cooperating",
                    "cooperation_updated_at": "2026-02-01T00:00:00+00:00",
                    "creator": {
                        "platform": "xhs",
                        "user_id": "u1",
                        "nickname": "咖啡师",
                    },
                    "note": None,
                    "round": {
                        "platform": "xhs",
                        "user_id": "u1",
                        "status": "adopted",
                        "account_id": "u1",
                    },
                }
            ],
        )
        cases = self.db.cooperation_cases("xhs", "u1")
        self.assertEqual(len(cases), 2)
        self.assertEqual(cases[0]["status"], "cooperating")
        self.assertEqual(cases[0]["started_at"], "2026-02-01T00:00:00.000+00:00")
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "cooperating"
        )
        self.assertEqual(self.db.last_import_warnings, [])

    def test_import_cooperation_warns_when_not_adopted(self) -> None:
        round_id = self.db.create_round(["咖啡"], name="IMPORT-WARN")
        self.db.import_creator_rows(
            round_id,
            [
                {
                    "cooperation_status": "contacted",
                    "creator": {
                        "platform": "xhs",
                        "user_id": "u-warn",
                        "nickname": "未采用达人",
                    },
                    "note": None,
                    "round": {
                        "platform": "xhs",
                        "user_id": "u-warn",
                        "status": "shortlisted",
                        "account_id": "u-warn",
                    },
                }
            ],
        )
        self.assertEqual(self.db.cooperation_cases("xhs", "u-warn"), [])
        self.assertTrue(
            any("未采用" in item for item in self.db.last_import_warnings)
        )

    def test_enrichment_status_partial_and_complete(self) -> None:
        round_id = self._seed_round()
        partial = normalize_user_info({"code": 0, "data": {"userid": "u-partial"}})
        self.db.upsert_creator(partial)
        self.db.add_creator_round(round_id, "xhs", "u-partial")
        result = self.db.query_creators(None, search="u-partial", only_unenriched=True)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["enrichment_status"], "partial")
        self.assertFalse(self.db.creator_is_fresh("xhs", "u-partial", 30))
        self.assertEqual(self.db.dashboard_breakdown(None)["metrics"]["enriched"], 1)

        complete = normalize_user_info(user_payload("u-partial"))
        self.db.upsert_creator(complete)
        result = self.db.query_creators(None, search="u-partial", only_unenriched=True)
        self.assertEqual(result["total"], 0)
        self.assertTrue(self.db.creator_is_fresh("xhs", "u-partial", 30))
        self.assertEqual(self.db.dashboard_breakdown(None)["metrics"]["enriched"], 2)

    def test_bulk_combined_adoption_and_cooperation_is_atomic(self) -> None:
        round_id = self._seed_round()
        result = self.db.bulk_update_review(
            round_id,
            [{
                "platform": "xhs",
                "user_id": "u1",
                "expected_status": "pending",
                "expected_cooperation_status": "",
            }],
            status="adopted",
            cooperation_status="contacted",
        )
        self.assertEqual(result["changed"], 1)
        self.assertEqual(result["conflicts"], [])
        row = next(
            item for item in self.db.creator_table(round_id) if item["user_id"] == "u1"
        )
        self.assertEqual(row["status"], "adopted")
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "contacted")
        cases = self.db.cooperation_cases("xhs", "u1")
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["status"], "contacted")

    def test_bulk_update_returns_version_conflicts(self) -> None:
        round_id = self._seed_round()
        rows = {row["user_id"]: row for row in self.db.creator_table(round_id)}
        result = self.db.bulk_update_review(
            round_id,
            [
                {
                    "platform": "xhs",
                    "user_id": "u1",
                    "expected_updated_at": rows["u1"]["updated_at"],
                    "expected_status": "pending",
                },
                {
                    "platform": "xhs",
                    "user_id": "u2",
                    "expected_updated_at": "stale-version",
                    "expected_status": "pending",
                },
            ],
            status="shortlisted",
        )
        self.assertEqual(result["changed"], 1)
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(result["conflicts"][0]["user_id"], "u2")
        statuses = {
            row["user_id"]: row["status"]
            for row in self.db.creator_table(round_id)
        }
        self.assertEqual(statuses["u1"], "shortlisted")
        self.assertEqual(statuses["u2"], "pending")
        self.db.update_review(round_id, "xhs", "u1", status="adopted")
        global_result = self.db.bulk_update_review(
            round_id,
            [{
                "platform": "xhs",
                "user_id": "u1",
                "expected_updated_at": "stale-round-version",
                "expected_cooperation_status": "not_contacted",
            }],
            cooperation_status="contacted",
        )
        self.assertEqual(global_result["changed"], 1)
        self.assertEqual(global_result["conflicts"], [])
        self.assertEqual(len(global_result["cooperation_changes"]), 1)
        self.assertEqual(
            self.db.get_creator("xhs", "u1")["cooperation_status"], "contacted"
        )

    def test_schema_v14_without_snapshot_columns_migrates(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v14"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(
            SCHEMA.replace("    latest_run_id INTEGER,\n", "")
            .replace("    last_run_id INTEGER,\n", "")
            .replace("    cooperation_reset_at TEXT,\n", "")
            .replace("    created_at TEXT,\n    updated_at TEXT NOT NULL,", "    updated_at TEXT NOT NULL,")
        )
        legacy.execute("PRAGMA user_version = 14")
        legacy.execute(
            "INSERT INTO rounds (id, name, status, created_at) "
            "VALUES (1, 'OLD-V14', 'done', '2026-01-01')"
        )
        legacy.commit()
        legacy.close()

        self.db = Database(path)

        self.assertEqual(
            self.db._conn.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION,
        )
        self.assertIn(
            "latest_run_id",
            {row["name"] for row in self.db._conn.execute("PRAGMA table_info(rounds)")},
        )
        self.assertIn(
            "last_run_id",
            {row["name"] for row in self.db._conn.execute("PRAGMA table_info(note_hits)")},
        )
        self.assertEqual(self.db.get_round(1)["name"], "OLD-V14")

    def test_schema_v8_migrates_to_cooperation(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v8"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(
            SCHEMA.replace(
                "    cooperation_status TEXT,\n    cooperation_updated_at TEXT,\n",
                "",
            )
        )
        legacy.execute("PRAGMA user_version = 8")
        legacy.execute("INSERT INTO rounds (id, name, status, created_at) VALUES (1, 'OLD', 'done', '2026-01-01')")
        legacy.execute("INSERT INTO creators (platform, user_id, nickname) VALUES ('xhs', 'u1', '达人')")
        legacy.execute(
            "INSERT INTO creator_rounds (round_id, platform, user_id, status, updated_at) "
            "VALUES (1, 'xhs', 'u1', 'adopted', '2026-01-02')"
        )
        legacy.commit()
        legacy.close()
        self.db = Database(path)
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "not_contacted")
        self.assertTrue(creator["cooperation_updated_at"])
        self.assertNotIn(
            "adoption_status",
            {
                row["name"]
                for row in self.db._conn.execute("PRAGMA table_info(creators)").fetchall()
            },
        )
        self.assertEqual(self.db._conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_schema_v9_resets_old_cooperation_rollup(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v9"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(SCHEMA)
        legacy.execute("PRAGMA user_version = 9")
        legacy.execute("INSERT INTO rounds (id, name, status, created_at) VALUES (1, 'OLD', 'done', '2026-01-01')")
        legacy.execute(
            "INSERT INTO creators "
            "(platform, user_id, nickname, cooperation_status, cooperation_updated_at) "
            "VALUES ('xhs', 'u1', '达人', 'adopted', '2026-01-02')"
        )
        legacy.execute(
            "INSERT INTO creator_rounds (round_id, platform, user_id, status, updated_at) "
            "VALUES (1, 'xhs', 'u1', 'adopted', '2026-01-02')"
        )
        legacy.commit()
        legacy.close()
        self.db = Database(path)
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "not_contacted")
        self.assertNotEqual(creator["cooperation_updated_at"], "2026-01-02")
        self.assertEqual(self.db._conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_schema_v10_drops_adoption_columns_and_preserves_cooperation(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v10"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(SCHEMA)
        legacy.execute("ALTER TABLE creators ADD COLUMN adoption_status TEXT")
        legacy.execute("ALTER TABLE creators ADD COLUMN adoption_updated_at TEXT")
        legacy.execute(
            "CREATE INDEX idx_creators_adoption_status ON creators (adoption_status)"
        )
        legacy.execute("PRAGMA user_version = 10")
        legacy.execute("INSERT INTO rounds (id, name, status, created_at) VALUES (1, 'OLD', 'done', '2026-01-01')")
        legacy.execute(
            "INSERT INTO creators "
            "(platform, user_id, nickname, adoption_status, cooperation_status) "
            "VALUES ('xhs', 'u1', '达人', 'adopted', 'contacted')"
        )
        legacy.execute(
            "INSERT INTO creator_rounds (round_id, platform, user_id, status, updated_at) "
            "VALUES (1, 'xhs', 'u1', 'adopted', '2026-01-02')"
        )
        legacy.commit()
        legacy.close()
        self.db = Database(path)
        creator = self.db.get_creator("xhs", "u1")
        self.assertEqual(creator["cooperation_status"], "contacted")
        columns = {
            row["name"]
            for row in self.db._conn.execute("PRAGMA table_info(creators)").fetchall()
        }
        self.assertNotIn("adoption_status", columns)
        self.assertNotIn("adoption_updated_at", columns)
        self.assertEqual(self.db._conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_schema_v20_migrates_legacy_weekdays(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "legacy-v20"
        path.mkdir()
        legacy = sqlite3.connect(path / "codata.sqlite")
        legacy.executescript(SCHEMA)
        legacy.execute("PRAGMA user_version = 20")
        legacy.execute(
            "INSERT INTO email_campaigns "
            "(id, account_id, weekdays, created_at, updated_at) "
            "VALUES (1, 1, '[0,1,2,3,4,5,6]', '2026-01-01', '2026-01-01')"
        )
        legacy.execute(
            "INSERT INTO email_campaigns "
            "(id, account_id, weekdays, created_at, updated_at) "
            "VALUES (2, 1, '[1,2,3,4,5]', '2026-01-01', '2026-01-01')"
        )
        legacy.commit()
        legacy.close()

        self.db = Database(path)

        rows = self.db._conn.execute(
            "SELECT id, weekdays FROM email_campaigns ORDER BY id"
        ).fetchall()
        self.assertEqual(json.loads(rows[0]["weekdays"]), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(json.loads(rows[1]["weekdays"]), [1, 2, 3, 4, 5])
        self.assertEqual(
            self.db._conn.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION,
        )

    def test_failed_api_call_records_estimated_cost(self) -> None:
        round_id = self._seed_round()
        job_id = self.db.claim_job(round_id)
        self.db.log_api_call(
            round_id,
            "xhs",
            "search",
            {"keyword": "咖啡"},
            None,
            500,
            0,
            120,
            provider="dataflow",
            cost_native=45,
            cost_currency="token",
            estimated_cost=45,
            attempt=3,
            status="error",
            job_id=job_id,
        )
        self.assertEqual(self.db.sum_job_cost(job_id), 0)
        self.assertEqual(self.db.sum_failed_estimate(job_id), 45)
        row = self.db.recent_api_calls(round_id)[0]
        self.assertEqual(row["attempt"], 3)
        self.assertEqual(row["status"], "error")

    def test_creator_created_at_is_set_on_insert(self) -> None:
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "created-basic", "nickname": "基础"}
        )
        basic = self.db.get_creator("xhs", "created-basic")
        self.assertTrue(basic["created_at"])
        self.db.upsert_creator(normalize_user_info(user_payload("created-full")))
        full = self.db.get_creator("xhs", "created-full")
        self.assertTrue(full["created_at"])
        self.db.upsert_creator(
            normalize_user_info(user_payload("created-full", "更新后"))
        )
        self.assertEqual(
            self.db.get_creator("xhs", "created-full")["created_at"],
            full["created_at"],
        )

    def test_creator_notes_follow_latest_run_and_preserve_kept_creator(self) -> None:
        round_id = self.db.create_round(["快照"], name="NOTE-SNAPSHOT")
        self.db.upsert_creator({"platform": "xhs", "user_id": "snapshot-user"})
        self.db.add_creator_round(round_id, "xhs", "snapshot-user")
        for note_id, run_id in (("snapshot-n1", 1), ("snapshot-n2", 2)):
            self.db.upsert_note(make_note(note_id, "snapshot-user", 10))
            self.db.add_note_hit(
                round_id, "xhs", note_id, "快照", 1, 1, run_id=run_id
            )
        self.db.update_round(round_id, latest_run_id=2)
        self.assertEqual(
            [item["note_id"] for item in self.db.creator_notes(round_id, "xhs", "snapshot-user")],
            ["snapshot-n2"],
        )
        self.db.update_round(round_id, latest_run_id=3)
        self.assertEqual(
            {item["note_id"] for item in self.db.creator_notes(round_id, "xhs", "snapshot-user")},
            {"snapshot-n1", "snapshot-n2"},
        )

    def test_round_activity_uses_creator_round_added_at(self) -> None:
        round_id = self.db.create_round(["日历"], name="ROUND-ADDED-AT")
        self.db.upsert_creator({"platform": "xhs", "user_id": "existing-creator"})
        self.db._conn.execute(
            "UPDATE creators SET created_at = '2000-01-01T00:00:00+00:00' "
            "WHERE platform = 'xhs' AND user_id = 'existing-creator'"
        )
        self.db.add_creator_round(round_id, "xhs", "existing-creator")
        added_at = self.db._conn.execute(
            "SELECT created_at FROM creator_rounds WHERE round_id = ? AND user_id = 'existing-creator'",
            (round_id,),
        ).fetchone()["created_at"]
        result = self.db.activity_calendar(days=30, tz_offset=0, round_id=round_id)
        self.assertEqual(result["totals"]["collected"], 1)
        self.db.update_review(round_id, "xhs", "existing-creator", status="shortlisted")
        self.assertEqual(
            self.db._conn.execute(
                "SELECT created_at FROM creator_rounds WHERE round_id = ? AND user_id = 'existing-creator'",
                (round_id,),
            ).fetchone()["created_at"],
            added_at,
        )

    def test_activity_calendar_counts_creators_and_review_actions(self) -> None:
        now = datetime.now(timezone.utc)
        today = now.date().isoformat()
        yesterday = (now - timedelta(days=1)).date().isoformat()
        self.db._conn.execute(
            "INSERT INTO creators (platform, user_id, created_at) VALUES (?, ?, ?)",
            ("xhs", "cal-today", f"{today}T01:00:00.000+00:00"),
        )
        self.db._conn.execute(
            "INSERT INTO creators (platform, user_id, created_at) VALUES (?, ?, ?)",
            ("xhs", "cal-yesterday", f"{yesterday}T01:00:00.000+00:00"),
        )
        self.db._conn.execute(
            """
            INSERT INTO audit_log (user_id, action, target, details, ts)
            VALUES (NULL, 'creator.review_updated', 'cal-today', ?, ?)
            """,
            ('{"status": "adopted"}', f"{today}T02:00:00.000+00:00"),
        )
        self.db._conn.execute(
            """
            INSERT INTO audit_log (user_id, action, target, details, ts)
            VALUES (NULL, 'creator.review_bulk_updated', 'cal-bulk', ?, ?)
            """,
            ('{"changed": 3, "status": "adopted"}', f"{today}T03:00:00.000+00:00"),
        )
        self.db._conn.commit()

        result = self.db.activity_calendar(days=30, tz_offset=0)
        self.assertEqual(result["days"], 30)
        by_date = {item["date"]: item for item in result["items"]}
        self.assertEqual(by_date[today]["collected"], 1)
        self.assertEqual(by_date[today]["processed"], 4)
        self.assertEqual(by_date[yesterday]["collected"], 1)
        self.assertEqual(by_date[yesterday]["processed"], 0)
        self.assertEqual(result["totals"], {"collected": 2, "processed": 4})
        scoped = self.db.activity_calendar(days=30, tz_offset=0, round_id=12345)
        self.assertEqual(scoped["totals"], {"collected": 0, "processed": 0})

    def test_zero_note_metrics_replace_previous_values(self) -> None:
        note = make_note("zero-note", "u1", 100, 10, 5, 1)
        self.db.upsert_note(note)
        self.db.upsert_note({**note, "liked": 0, "collected": 0, "comments": 0, "shares": 0})
        row = self.db._conn.execute(
            "SELECT liked, collected, comments, shares FROM notes WHERE note_id = 'zero-note'"
        ).fetchone()
        self.assertEqual(dict(row), {"liked": 0, "collected": 0, "comments": 0, "shares": 0})

    def test_round_history_can_include_disabled_keywords(self) -> None:
        round_id = self._seed_round()
        keyword_id = self.db.get_round_keywords(round_id)[0]["id"]
        self.db.update_keyword(keyword_id, enabled=False)
        self.assertEqual(self.db.get_round_keywords(round_id), [])
        historical = self.db.get_round_keywords(round_id, include_disabled=True)
        self.assertEqual(len(historical), 1)
        self.assertEqual(historical[0]["enabled"], 0)

    def test_future_schema_is_rejected(self) -> None:
        self.db.close()
        path = Path(self.tmp.name) / "future"
        path.mkdir()
        connection = sqlite3.connect(path / "codata.sqlite")
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        connection.close()
        with self.assertRaisesRegex(RuntimeError, "高于当前支持"):
            Database(path)

    def test_raw_and_api_call_retention(self) -> None:
        old_raw = self.db.save_raw("old", {"old": True})
        old_stamp = "2000-01-01T00:00:00.000+00:00"
        self.db.log_api_call(None, "xhs", "user", {}, old_raw, 200, 1, 1)
        self.db._conn.execute("UPDATE api_calls SET ts = ?", (old_stamp,))
        self.db._conn.commit()
        unreferenced = self.db.save_raw("unreferenced", {})
        old_time = datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp()
        os.utime(old_raw, (old_time, old_time))
        os.utime(unreferenced, (old_time, old_time))
        result = self.db.prune_raw_and_calls(365, 365)
        self.assertEqual(result, {"api_calls": 1, "raw_files": 2})
        self.assertFalse(old_raw.exists())
        self.assertFalse(unreferenced.exists())

    def test_numeric_uid_remap_merges_creator_rounds(self) -> None:
        round_id = self._seed_round()
        self.db.add_creator_round(round_id, "douyin", "123456789", status="adopted")
        self.db._conn.execute(
            "UPDATE creator_rounds SET tags_manual = ?, remark = ? "
            "WHERE round_id = ? AND platform = 'douyin' AND user_id = ?",
            ("重点", "保留备注", round_id, "123456789"),
        )
        self.db._conn.commit()
        self.db.add_creator_round(round_id, "douyin", "MS4wLjABAAAAresolved")
        self.db.remap_note_authors("douyin", "123456789", "MS4wLjABAAAAresolved")
        rows = self.db._conn.execute(
            "SELECT user_id, status, tags_manual, remark FROM creator_rounds "
            "WHERE round_id = ? AND platform = 'douyin'",
            (round_id,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], "MS4wLjABAAAAresolved")
        self.assertEqual(rows[0]["status"], "adopted")
        self.assertEqual(rows[0]["tags_manual"], "重点")
        self.assertEqual(rows[0]["remark"], "保留备注")

    def test_transaction_savepoint_and_base_exception_rollback(self) -> None:
        with self.db.transaction():
            self.db._conn.execute(
                "INSERT INTO keywords (word, category, enabled, created_at) "
                "VALUES ('outer-a', '', 1, '2026-01-01')"
            )
            try:
                with self.db.transaction():
                    self.db._conn.execute(
                        "INSERT INTO keywords (word, category, enabled, created_at) "
                        "VALUES ('inner', '', 1, '2026-01-01')"
                    )
                    raise RuntimeError("inner failure")
            except RuntimeError:
                pass
            self.db._conn.execute(
                "INSERT INTO keywords (word, category, enabled, created_at) "
                "VALUES ('outer-b', '', 1, '2026-01-01')"
            )
        words = {
            row["word"]
            for row in self.db._conn.execute("SELECT word FROM keywords").fetchall()
        }
        self.assertIn("outer-a", words)
        self.assertIn("outer-b", words)
        self.assertNotIn("inner", words)
        try:
            with self.db.transaction():
                self.db._conn.execute(
                    "INSERT INTO keywords (word, category, enabled, created_at) "
                    "VALUES ('interrupted', '', 1, '2026-01-01')"
                )
                raise KeyboardInterrupt()
        except KeyboardInterrupt:
            pass
        self.assertFalse(
            self.db._conn.execute(
                "SELECT 1 FROM keywords WHERE word = 'interrupted'"
            ).fetchone()
        )

    def test_numeric_uid_remap_merges_creator_state(self) -> None:
        self.db.upsert_creator_basic(
            {"platform": "douyin", "user_id": "123456789", "nickname": "old"}
        )
        self.db.upsert_creator_basic(
            {"platform": "douyin", "user_id": "MS4wLjABAAAAresolved", "nickname": "new"}
        )
        self.db._conn.execute(
            "UPDATE creators SET follow_up_user_id = 1, cooperation_status = 'contacted', "
            "cooperation_count = 2, profile_url = 'https://example.com/old' "
            "WHERE platform = 'douyin' AND user_id = '123456789'"
        )
        self.db._conn.execute(
            "INSERT INTO creator_emails "
            "(platform, user_id, email, email_normalized, label, source, is_primary, "
            " created_at, updated_at) VALUES "
            "('douyin', '123456789', 'old@example.com', 'old@example.com', '', 'manual', 1, '2026-01-01', '2026-01-01')"
        )
        lead_id = self.db.create_lead(platform="douyin", nickname="lead")
        self.db._conn.execute(
            "UPDATE leads SET matched_platform = 'douyin', matched_user_id = '123456789' "
            "WHERE id = ?",
            (lead_id,),
        )
        self.db._conn.commit()
        self.db.remap_note_authors(
            "douyin", "123456789", "MS4wLjABAAAAresolved"
        )
        creator = self.db.get_creator("douyin", "MS4wLjABAAAAresolved")
        self.assertIsNotNone(creator)
        self.assertEqual(creator["follow_up_user_id"], 1)
        self.assertEqual(creator["cooperation_status"], "contacted")
        self.assertEqual(creator["cooperation_count"], 2)
        self.assertIsNone(self.db.get_creator("douyin", "123456789"))
        email = self.db._conn.execute(
            "SELECT user_id FROM creator_emails WHERE email_normalized = 'old@example.com'"
        ).fetchone()
        self.assertEqual(email["user_id"], "MS4wLjABAAAAresolved")
        lead = self.db.get_lead(lead_id)
        self.assertEqual(lead["matched_user_id"], "MS4wLjABAAAAresolved")

    def test_schema_source_does_not_repeat_index_names(self) -> None:
        names = re.findall(
            r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS ([A-Za-z0-9_]+)", SCHEMA
        )
        self.assertEqual(len(names), len(set(names)))

    def test_schema_indexes_are_unique_and_email_order_index_exists(self) -> None:
        indexes = {
            str(row["name"])
            for row in self.db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        self.assertIn("idx_creator_emails_primary", indexes)
        self.assertIn("idx_creator_emails_primary_order", indexes)

    def test_export_snapshots_support_all_sorts_and_clean_up(self) -> None:
        round_id = self._seed_round()
        for sort in (
            "fans",
            "interaction",
            "liked",
            "posted",
            "sample_likes",
            "ratio",
            "sample_average",
            "nickname",
            "data_round",
            "updated_at",
            "cooperation_updated_at",
        ):
            rows = list(
                self.db.iter_creator_export(
                    round_id, sort=sort, order="asc", page_size=1
                )
            )
            self.assertEqual(len(rows), 2, sort)
        lead_id = self.db.create_lead(platform="xhs", nickname="导出线索")
        leads = list(
            self.db.iter_lead_export(sort="created_at", order="asc", page_size=1)
        )
        self.assertIn(lead_id, {row["id"] for row in leads})
        temp_tables = self.db._conn.execute(
            "SELECT name FROM sqlite_temp_master "
            "WHERE name LIKE '_codata_%_export_%'"
        ).fetchall()
        self.assertEqual(temp_tables, [])


if __name__ == "__main__":
    unittest.main()
