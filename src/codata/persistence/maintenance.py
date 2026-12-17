# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class MaintenanceMixin:
    def prune_trash(
        self, retention_days: int = 90, *, apply: bool = True
    ) -> dict[str, Any]:
        trash_dir = self.root / "trash"
        files = (
            [path for path in trash_dir.rglob("*") if path.is_file()]
            if trash_dir.exists()
            else []
        )
        cutoff = datetime.now().timestamp() - max(1, retention_days) * 86400
        stale = [path for path in files if path.stat().st_mtime < cutoff]
        report: dict[str, Any] = {
            "files": len(files),
            "expired": len(stale),
            "bytes": sum(path.stat().st_size for path in stale),
            "deleted": 0,
            "errors": [],
        }
        if not apply:
            return report
        for path in stale:
            try:
                path.unlink()
                report["deleted"] += 1
            except OSError as exc:
                report["errors"].append(f"{path.name}: {exc}")
        return report

    def cleanup_orphans(self, keep_enriched: bool = True) -> dict[str, int]:
        counts: dict[str, int] = {}
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM api_calls WHERE round_id IS NOT NULL AND NOT EXISTS "
                "(SELECT 1 FROM rounds r WHERE r.id = api_calls.round_id)"
            )
            counts["api_calls"] = max(0, cur.rowcount)
            cur = self._conn.execute(
                "DELETE FROM creators WHERE NOT EXISTS "
                "(SELECT 1 FROM creator_rounds cr WHERE cr.platform = creators.platform "
                "AND cr.user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM leads l "
                "WHERE l.converted_platform = creators.platform "
                "AND l.converted_user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM cooperation_cases cc "
                "WHERE cc.platform = creators.platform AND cc.user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM creator_emails ce "
                "WHERE ce.platform = creators.platform AND ce.user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM email_recipients er "
                "WHERE er.creator_platform = creators.platform AND er.creator_user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM email_creator_state es "
                "WHERE es.platform = creators.platform AND es.user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM email_campaign_skips sk "
                "WHERE sk.creator_platform = creators.platform AND sk.creator_user_id = creators.user_id) "
                "AND NOT EXISTS (SELECT 1 FROM backfill_attempts ba "
                "WHERE ba.platform = creators.platform AND ba.user_id = creators.user_id) "
                "AND (creators.fetched_at IS NULL OR ? = 0)",
                (1 if keep_enriched else 0,),
            )
            counts["creators"] = max(0, cur.rowcount)
            cur = self._conn.execute(
                """
                UPDATE leads SET matched_platform = NULL, matched_user_id = NULL,
                    matched_round_id = NULL, matched_at = NULL, match_confidence = NULL
                WHERE matched_user_id IS NOT NULL AND matched_user_id <> ''
                  AND NOT EXISTS (
                      SELECT 1 FROM creators c
                      WHERE c.platform = leads.matched_platform
                        AND c.user_id = leads.matched_user_id
                  )
                """
            )
            counts["lead_matches"] = max(0, cur.rowcount)
            cur = self._conn.execute(
                "DELETE FROM notes WHERE NOT EXISTS "
                "(SELECT 1 FROM note_hits nh WHERE nh.platform = notes.platform "
                "AND nh.note_id = notes.note_id) AND NOT EXISTS "
                "(SELECT 1 FROM creator_rounds cr WHERE cr.platform = notes.platform "
                "AND cr.top_note_id = notes.note_id)"
            )
            counts["notes"] = max(0, cur.rowcount)
            if self._has_fts:
                cur = self._conn.execute(
                    "DELETE FROM creator_search WHERE NOT EXISTS "
                    "(SELECT 1 FROM creator_rounds cr "
                    "WHERE cr.platform = creator_search.platform "
                    "AND cr.user_id = creator_search.user_id "
                    "AND CAST(cr.round_id AS TEXT) = creator_search.round_id)"
                )
                counts["search_rows"] = max(0, cur.rowcount)
        return counts

    def prune_maintenance(self, audit_retention_days: int = 365) -> dict[str, int]:
        now = utc_now()
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=max(1, int(audit_retention_days)))
        ).isoformat(timespec="seconds")
        with self._conn:
            expired = self._conn.execute(
                "DELETE FROM sessions WHERE expires_at <= ?", (now,)
            ).rowcount
            overflow = self._conn.execute(
                """
                DELETE FROM sessions WHERE token_hash IN (
                    SELECT token_hash FROM (
                        SELECT token_hash,
                               ROW_NUMBER() OVER (
                                   PARTITION BY user_id
                                   ORDER BY created_at DESC, last_seen DESC, token_hash DESC
                               ) AS rn
                        FROM sessions
                    )
                    WHERE rn > 20
                )
                """
            ).rowcount
            audits = self._conn.execute(
                "DELETE FROM audit_log WHERE ts < ?", (cutoff,)
            ).rowcount
            tokens = self._conn.execute(
                "DELETE FROM email_unsubscribe_tokens "
                "WHERE expires_at < ? OR (used_at IS NOT NULL AND used_at < ?)",
                (now, cutoff),
            ).rowcount
        return {
            "sessions": max(0, expired) + max(0, overflow),
            "sessions_expired": max(0, expired),
            "sessions_overflow": max(0, overflow),
            "audit_log": max(0, audits),
            "email_unsubscribe_tokens": max(0, tokens),
        }

    def prune_raw_and_calls(
        self, raw_retention_days: int = 365, api_call_retention_days: int = 365
    ) -> dict[str, int]:
        calls = 0
        if api_call_retention_days > 0:
            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=api_call_retention_days)
            ).isoformat(timespec="milliseconds")
            with self._conn:
                now = utc_now()
                self._conn.execute(
                    """
                    INSERT INTO round_cost_totals (round_id, total, updated_at)
                    SELECT round_id, SUM(cost), ? FROM api_calls
                    WHERE round_id IS NOT NULL AND ts < ? GROUP BY round_id
                    ON CONFLICT(round_id) DO UPDATE SET
                        total = round_cost_totals.total + excluded.total,
                        updated_at = excluded.updated_at
                    """,
                    (now, cutoff),
                )
                self._conn.execute(
                    """
                    INSERT INTO job_cost_totals (job_id, round_id, total, updated_at)
                    SELECT job_id, round_id, SUM(cost), ? FROM api_calls
                    WHERE job_id IS NOT NULL AND ts < ? GROUP BY job_id, round_id
                    ON CONFLICT(job_id) DO UPDATE SET
                        round_id = excluded.round_id,
                        total = job_cost_totals.total + excluded.total,
                        updated_at = excluded.updated_at
                    """,
                    (now, cutoff),
                )
                calls = max(
                    0,
                    self._conn.execute(
                        "DELETE FROM api_calls WHERE ts < ?", (cutoff,)
                    ).rowcount,
                )
        raw = 0
        if raw_retention_days > 0:
            referenced = {
                str(Path(row["raw_file"]).resolve())
                for row in self._conn.execute(
                    "SELECT DISTINCT raw_file FROM api_calls "
                    "WHERE raw_file IS NOT NULL AND raw_file != ''"
                ).fetchall()
            }
            cutoff = datetime.now().timestamp() - raw_retention_days * 86400
            for path in self.raw_dir.glob("*.json"):
                try:
                    if str(path.resolve()) in referenced or path.stat().st_mtime >= cutoff:
                        continue
                    path.unlink()
                    raw += 1
                except OSError:
                    continue
        return {"api_calls": calls, "raw_files": raw}
