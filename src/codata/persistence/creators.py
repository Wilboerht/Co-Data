# ruff: noqa: F403, F405
from __future__ import annotations

import json

from .common import *  # noqa: F401,F403


class CreatorsMixin:
    def prune_round_creators(self, round_id: int, max_creators: int | None) -> int:
        if not max_creators or max_creators <= 0:
            return 0
        protected = [
            (row["platform"], row["user_id"])
            for row in self._conn.execute(
                "SELECT cr.platform, cr.user_id FROM creator_rounds cr "
                "LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id "
                "WHERE cr.round_id = ? AND (cr.status <> 'pending' OR c.follow_up_user_id IS NOT NULL)",
                (round_id,),
            ).fetchall()
        ]
        remaining = max(0, int(max_creators) - len(protected))
        pending = [
            (row["platform"], row["user_id"])
            for row in self._conn.execute(
                """
                SELECT cr.platform, cr.user_id
                FROM creator_rounds cr
                LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
                WHERE cr.round_id = ? AND cr.status = 'pending'
                  AND c.follow_up_user_id IS NULL
                ORDER BY
                    CASE WHEN c.fans IS NULL THEN 1 ELSE 0 END,
                    COALESCE(c.fans, 0) DESC,
                    COALESCE(cr.sample_interactions, 0) DESC,
                    cr.user_id
                LIMIT ?
                """,
                (round_id, remaining),
            ).fetchall()
        ]
        keep = protected + pending
        if not keep:
            return 0
        keep_sql = " OR ".join("(platform = ? AND user_id = ?)" for _ in keep)
        keep_params = [value for pair in keep for value in pair]
        with self._conn:
            cur = self._conn.execute(
                f"DELETE FROM creator_rounds WHERE round_id = ? AND status = 'pending' "
                f"AND NOT ({keep_sql})",
                (round_id, *keep_params),
            )
            deleted = max(0, cur.rowcount)
        if deleted and self._has_fts:
            self.rebuild_search_index(round_id)
        return deleted

    def prune_snapshot_creators(self, round_id: int, run_id: int) -> int:
        current = {
            (entry["platform"], entry["user_id"])
            for entry in self.round_author_stats(round_id, run_id=run_id)
        }
        rows = self._conn.execute(
            """
            SELECT DISTINCT cr.platform, cr.user_id
            FROM creator_rounds cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            WHERE cr.round_id = ? AND cr.status = 'pending'
              AND c.follow_up_user_id IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM note_hits nh
                  JOIN notes n ON n.platform = nh.platform AND n.note_id = nh.note_id
                  WHERE nh.round_id = cr.round_id
                    AND n.platform = cr.platform AND n.author_id = cr.user_id
              )
            """,
            (round_id,),
        ).fetchall()
        stale = [
            (row["platform"], row["user_id"])
            for row in rows
            if (row["platform"], row["user_id"]) not in current
        ]
        if not stale:
            return 0
        with self._conn:
            for platform, user_id in stale:
                self._conn.execute(
                    "DELETE FROM creator_rounds WHERE round_id = ? AND platform = ? "
                    "AND user_id = ? AND status = 'pending'",
                    (round_id, platform, user_id),
                )
        return len(stale)

    def upsert_note(self, note: dict[str, Any], *, commit: bool = True) -> None:
        now = utc_now()
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO notes
                (platform, note_id, author_id, title, desc, note_type, published_at,
                 liked, collected, comments, shares, url, hashtags, raw_json, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, note_id) DO UPDATE SET
                    author_id = COALESCE(NULLIF(excluded.author_id, ''), notes.author_id),
                    title = COALESCE(NULLIF(excluded.title, ''), notes.title),
                    desc = COALESCE(NULLIF(excluded.desc, ''), notes.desc),
                    note_type = COALESCE(NULLIF(excluded.note_type, ''), notes.note_type),
                    published_at = COALESCE(excluded.published_at, notes.published_at),
                    liked = COALESCE(excluded.liked, notes.liked),
                    collected = COALESCE(excluded.collected, notes.collected),
                    comments = COALESCE(excluded.comments, notes.comments),
                    shares = COALESCE(excluded.shares, notes.shares),
                    url = COALESCE(NULLIF(excluded.url, ''), notes.url),
                    hashtags = COALESCE(NULLIF(excluded.hashtags, ''), notes.hashtags),
                    raw_json = excluded.raw_json,
                    last_seen = excluded.last_seen
                """,
                (
                    note.get("platform", "xhs"),
                    note["note_id"],
                    note.get("author_id"),
                    note.get("title", ""),
                    note.get("desc", ""),
                    note.get("note_type", ""),
                    note.get("published_at"),
                    int(note.get("liked") or 0),
                    int(note.get("collected") or 0),
                    int(note.get("comments") or 0),
                    int(note.get("shares") or 0),
                    note.get("url", ""),
                    note.get("hashtags", "[]"),
                    note.get("raw_json", "{}"),
                    now,
                    now,
                ),
            )

    def add_note_hit(
        self,
        round_id: int,
        platform: str,
        note_id: str,
        keyword: str,
        page: int | None,
        rank: int | None,
        run_id: int | None = None,
        commit: bool = True,
    ) -> None:
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO note_hits
                (round_id, platform, note_id, keyword, page, rank, last_run_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(round_id, platform, note_id, keyword) DO UPDATE SET
                    page = COALESCE(excluded.page, note_hits.page),
                    rank = COALESCE(excluded.rank, note_hits.rank),
                    last_run_id = COALESCE(excluded.last_run_id, note_hits.last_run_id)
                """,
                (round_id, platform, note_id, keyword, page, rank, run_id),
            )

    def discard_unattempted_note_hits(
        self,
        round_id: int,
        run_id: int,
        keep_user_ids: Iterable[str],
    ) -> int:
        keep = sorted({str(value) for value in keep_user_ids if value})
        if not keep:
            with self._conn:
                cur = self._conn.execute(
                    "DELETE FROM note_hits WHERE round_id = ? AND last_run_id = ?",
                    (round_id, run_id),
                )
            return max(0, cur.rowcount)
        placeholders = ",".join("?" for _ in keep)
        with self._conn:
            cur = self._conn.execute(
                f"""
                DELETE FROM note_hits
                WHERE round_id = ? AND last_run_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM notes n
                      WHERE n.platform = note_hits.platform
                        AND n.note_id = note_hits.note_id
                        AND n.author_id IN ({placeholders})
                  )
                """,
                (round_id, run_id, *keep),
            )
        return max(0, cur.rowcount)

    def remap_note_authors(
        self,
        platform: str,
        old_user_id: str,
        new_user_id: str,
        *,
        commit: bool = True,
    ) -> int:
        if (
            not platform
            or not old_user_id
            or not new_user_id
            or old_user_id == new_user_id
        ):
            return 0
        with self._write(commit):
            cur = self._conn.execute(
                "UPDATE notes SET author_id = ? WHERE platform = ? AND author_id = ?",
                (new_user_id, platform, old_user_id),
            )
            self._merge_remapped_creator_rounds(
                platform, old_user_id, new_user_id, utc_now()
            )
            self._merge_remapped_creators(
                platform, old_user_id, new_user_id, utc_now()
            )
            self._conn.execute(
                """
                DELETE FROM creators
                WHERE platform = ? AND user_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM creator_rounds cr
                      WHERE cr.platform = creators.platform
                        AND cr.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM leads l
                      WHERE (l.converted_platform = creators.platform
                             AND l.converted_user_id = creators.user_id)
                         OR (l.matched_platform = creators.platform
                             AND l.matched_user_id = creators.user_id)
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM cooperation_cases cc
                      WHERE cc.platform = creators.platform
                        AND cc.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM creator_emails ce
                      WHERE ce.platform = creators.platform
                        AND ce.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM email_recipients er
                      WHERE er.creator_platform = creators.platform
                        AND er.creator_user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM email_creator_state es
                      WHERE es.platform = creators.platform
                        AND es.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM email_campaign_skips sk
                      WHERE sk.creator_platform = creators.platform
                        AND sk.creator_user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM backfill_attempts ba
                      WHERE ba.platform = creators.platform
                        AND ba.user_id = creators.user_id
                  )
                """,
                (platform, old_user_id),
            )
            return max(0, cur.rowcount)

    @staticmethod
    def _merge_json_lists(first: Any, second: Any) -> str:
        values: list[str] = []
        for raw in (first, second):
            if not raw:
                continue
            parsed: Any = raw
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = [part.strip() for part in raw.split(",") if part.strip()]
            if isinstance(parsed, str):
                parsed = [parsed]
            if not isinstance(parsed, list):
                continue
            for item in parsed:
                text = str(item).strip()
                if text and text not in values:
                    values.append(text)
        return json.dumps(values, ensure_ascii=False)

    def _merge_remapped_creators(
        self, platform: str, old_user_id: str, new_user_id: str, now: str
    ) -> None:
        old_row = self._conn.execute(
            "SELECT * FROM creators WHERE platform = ? AND user_id = ?",
            (platform, old_user_id),
        ).fetchone()
        if not old_row:
            return
        new_row = self._conn.execute(
            "SELECT * FROM creators WHERE platform = ? AND user_id = ?",
            (platform, new_user_id),
        ).fetchone()
        if not new_row:
            self._conn.execute(
                "UPDATE creators SET user_id = ? WHERE platform = ? AND user_id = ?",
                (new_user_id, platform, old_user_id),
            )
            return
        old = dict(old_row)
        new = dict(new_row)

        # Merge email contacts, preserving a single primary per creator.
        new_primary = bool(
            self._conn.execute(
                "SELECT 1 FROM creator_emails WHERE platform = ? AND user_id = ? "
                "AND is_primary = 1 LIMIT 1",
                (platform, new_user_id),
            ).fetchone()
        )
        old_emails = self._conn.execute(
            "SELECT * FROM creator_emails WHERE platform = ? AND user_id = ?",
            (platform, old_user_id),
        ).fetchall()
        for email_row in old_emails:
            existing = self._conn.execute(
                "SELECT * FROM creator_emails WHERE platform = ? AND user_id = ? "
                "AND email_normalized = ?",
                (platform, new_user_id, email_row["email_normalized"]),
            ).fetchone()
            if existing:
                promote = bool(email_row["is_primary"]) and not new_primary
                self._conn.execute(
                    "UPDATE creator_emails SET "
                    "last_sent_at = COALESCE(last_sent_at, ?), "
                    "label = CASE WHEN label = '' THEN ? ELSE label END, "
                    "source = CASE WHEN source = '' THEN ? ELSE source END, "
                    "is_primary = CASE WHEN is_primary = 1 OR ? = 1 THEN 1 ELSE 0 END, "
                    "updated_at = ? WHERE id = ?",
                    (
                        email_row["last_sent_at"],
                        email_row["label"],
                        email_row["source"],
                        int(promote),
                        now,
                        int(existing["id"]),
                    ),
                )
                if promote or int(existing["is_primary"] or 0):
                    new_primary = True
                self._conn.execute(
                    "DELETE FROM creator_emails WHERE id = ?", (int(email_row["id"]),)
                )
                continue
            primary = bool(email_row["is_primary"]) and not new_primary
            self._conn.execute(
                "UPDATE creator_emails SET user_id = ?, is_primary = ?, updated_at = ? "
                "WHERE id = ?",
                (new_user_id, int(primary), now, int(email_row["id"])),
            )
            if primary:
                new_primary = True

        # Merge email recipient rows where the campaign has no target conflict.
        old_recipients = self._conn.execute(
            "SELECT * FROM email_recipients WHERE creator_platform = ? "
            "AND creator_user_id = ?",
            (platform, old_user_id),
        ).fetchall()
        for recipient in old_recipients:
            conflict = self._conn.execute(
                "SELECT 1 FROM email_recipients WHERE campaign_id = ? "
                "AND creator_platform = ? AND creator_user_id = ?",
                (int(recipient["campaign_id"]), platform, new_user_id),
            ).fetchone()
            if conflict:
                continue
            self._conn.execute(
                "UPDATE email_recipients SET creator_user_id = ?, updated_at = ? "
                "WHERE id = ?",
                (new_user_id, now, int(recipient["id"])),
            )

        old_state = self._conn.execute(
            "SELECT * FROM email_creator_state WHERE platform = ? AND user_id = ?",
            (platform, old_user_id),
        ).fetchone()
        if old_state:
            new_state = self._conn.execute(
                "SELECT * FROM email_creator_state WHERE platform = ? AND user_id = ?",
                (platform, new_user_id),
            ).fetchone()
            if not new_state:
                self._conn.execute(
                    "UPDATE email_creator_state SET user_id = ? "
                    "WHERE platform = ? AND user_id = ?",
                    (new_user_id, platform, old_user_id),
                )
            elif str(old_state["updated_at"] or "") > str(new_state["updated_at"] or ""):
                self._conn.execute(
                    "UPDATE email_creator_state SET recipient_id = ?, campaign_id = ?, "
                    "status = ?, error_code = ?, error_message = ?, attempts = ?, "
                    "manual_retries = ?, sent_at = ?, sent_date = ?, "
                    "next_attempt_at = ?, updated_at = ? "
                    "WHERE platform = ? AND user_id = ?",
                    (
                        old_state["recipient_id"],
                        old_state["campaign_id"],
                        old_state["status"],
                        old_state["error_code"],
                        old_state["error_message"],
                        old_state["attempts"],
                        old_state["manual_retries"],
                        old_state["sent_at"],
                        old_state["sent_date"],
                        old_state["next_attempt_at"],
                        old_state["updated_at"],
                        platform,
                        new_user_id,
                    ),
                )
                self._conn.execute(
                    "DELETE FROM email_creator_state WHERE platform = ? AND user_id = ?",
                    (platform, old_user_id),
                )

        old_skips = self._conn.execute(
            "SELECT * FROM email_campaign_skips WHERE creator_platform = ? "
            "AND creator_user_id = ?",
            (platform, old_user_id),
        ).fetchall()
        for skip in old_skips:
            try:
                self._conn.execute(
                    "UPDATE email_campaign_skips SET creator_user_id = ? WHERE id = ?",
                    (new_user_id, int(skip["id"])),
                )
            except sqlite3.IntegrityError:
                self._conn.execute(
                    "DELETE FROM email_campaign_skips WHERE id = ?", (int(skip["id"]),)
                )

        # Move cooperation cases when the canonical creator has none; otherwise
        # retain old cases so no history is lost.
        old_cases = int(
            self._conn.execute(
                "SELECT COUNT(*) AS n FROM cooperation_cases WHERE platform = ? "
                "AND user_id = ?",
                (platform, old_user_id),
            ).fetchone()["n"]
            or 0
        )
        new_cases = int(
            self._conn.execute(
                "SELECT COUNT(*) AS n FROM cooperation_cases WHERE platform = ? "
                "AND user_id = ?",
                (platform, new_user_id),
            ).fetchone()["n"]
            or 0
        )
        cases_moved = old_cases > 0 and new_cases == 0
        if cases_moved:
            self._conn.execute(
                "UPDATE cooperation_cases SET user_id = ? WHERE platform = ? AND user_id = ?",
                (new_user_id, platform, old_user_id),
            )

        old_attempts = self._conn.execute(
            "SELECT * FROM backfill_attempts WHERE platform = ? AND user_id = ?",
            (platform, old_user_id),
        ).fetchone()
        if old_attempts:
            new_attempts = self._conn.execute(
                "SELECT * FROM backfill_attempts WHERE platform = ? AND user_id = ?",
                (platform, new_user_id),
            ).fetchone()
            if not new_attempts:
                self._conn.execute(
                    "UPDATE backfill_attempts SET user_id = ? "
                    "WHERE platform = ? AND user_id = ?",
                    (new_user_id, platform, old_user_id),
                )
            elif str(old_attempts["attempted_at"] or "") > str(
                new_attempts["attempted_at"] or ""
            ):
                self._conn.execute(
                    "UPDATE backfill_attempts SET status = ?, query = ?, "
                    "matched_user_id = ?, error = ?, attempted_at = ? "
                    "WHERE platform = ? AND user_id = ?",
                    (
                        old_attempts["status"],
                        old_attempts["query"],
                        old_attempts["matched_user_id"],
                        old_attempts["error"],
                        old_attempts["attempted_at"],
                        platform,
                        new_user_id,
                    ),
                )
                self._conn.execute(
                    "DELETE FROM backfill_attempts WHERE platform = ? AND user_id = ?",
                    (platform, old_user_id),
                )

        for table, user_column in (
            ("leads", "matched_user_id"),
        ):
            self._conn.execute(
                f"UPDATE {table} SET {user_column} = ? "
                f"WHERE matched_platform = ? AND {user_column} = ?",
                (new_user_id, platform, old_user_id),
            )
        self._conn.execute(
            "UPDATE leads SET converted_user_id = ? "
            "WHERE converted_platform = ? AND converted_user_id = ?",
            (new_user_id, platform, old_user_id),
        )

        updates: dict[str, Any] = {}
        for key in (
            "red_id", "nickname", "avatar", "fans", "follows", "liked",
            "collected", "posted", "interaction", "desc", "tags_json",
            "ip_location", "verify_info", "profile_url", "raw_json",
        ):
            if (new.get(key) is None or new.get(key) == "") and old.get(key) not in (None, ""):
                updates[key] = old[key]
        if new.get("follow_up_user_id") is None and old.get("follow_up_user_id") is not None:
            updates["follow_up_user_id"] = old["follow_up_user_id"]
            updates["followed_at"] = new.get("followed_at") or old.get("followed_at")
        if not str(new.get("cooperation_status") or "").strip() and str(
            old.get("cooperation_status") or ""
        ).strip():
            updates["cooperation_status"] = old.get("cooperation_status")
            updates["cooperation_updated_at"] = old.get("cooperation_updated_at")
            updates["cooperation_last_completed_at"] = old.get(
                "cooperation_last_completed_at"
            )
            updates["cooperation_case_id"] = old.get("cooperation_case_id")
            updates["cooperation_reset_at"] = old.get("cooperation_reset_at")
        if int(old.get("cooperation_count") or 0) > int(new.get("cooperation_count") or 0):
            updates["cooperation_count"] = int(old.get("cooperation_count") or 0)
        if cases_moved and new.get("cooperation_case_id") is None:
            updates["cooperation_case_id"] = old.get("cooperation_case_id")
        if updates:
            assignments = ", ".join(f"{key} = ?" for key in updates)
            self._conn.execute(
                f"UPDATE creators SET {assignments} WHERE platform = ? AND user_id = ?",
                [*updates.values(), platform, new_user_id],
            )

    def _merge_remapped_creator_rounds(
        self, platform: str, old_user_id: str, new_user_id: str, now: str
    ) -> None:
        old_rows = self._conn.execute(
            "SELECT * FROM creator_rounds WHERE platform = ? AND user_id = ?",
            (platform, old_user_id),
        ).fetchall()
        for old_row in old_rows:
            round_id = int(old_row["round_id"])
            new_row = self._conn.execute(
                "SELECT * FROM creator_rounds "
                "WHERE round_id = ? AND platform = ? AND user_id = ?",
                (round_id, platform, new_user_id),
            ).fetchone()
            if new_row is None:
                self._conn.execute(
                    "UPDATE creator_rounds SET user_id = ?, updated_at = ? "
                    "WHERE round_id = ? AND platform = ? AND user_id = ?",
                    (new_user_id, now, round_id, platform, old_user_id),
                )
                continue
            old = dict(old_row)
            new = dict(new_row)
            status = new.get("status") or "pending"
            if status == "pending" and old.get("status") != "pending":
                status = old.get("status") or status
            values = {
                "status": status,
                "source_keywords": self._merge_json_lists(
                    new.get("source_keywords"), old.get("source_keywords")
                ),
                "source_labels": self._merge_json_lists(
                    new.get("source_labels"), old.get("source_labels")
                ),
                "sample_notes": new.get("sample_notes") or old.get("sample_notes") or 0,
                "sample_likes": new.get("sample_likes") or old.get("sample_likes") or 0,
                "sample_collected": new.get("sample_collected")
                or old.get("sample_collected")
                or 0,
                "sample_comments": new.get("sample_comments")
                or old.get("sample_comments")
                or 0,
                "sample_interactions": new.get("sample_interactions")
                or old.get("sample_interactions")
                or 0,
                "top_note_id": new.get("top_note_id") or old.get("top_note_id"),
                "auto_tags": new.get("auto_tags") or old.get("auto_tags"),
                "match_direction": new.get("match_direction")
                or old.get("match_direction"),
                "tags_manual": new.get("tags_manual") or old.get("tags_manual"),
                "remark": new.get("remark") or old.get("remark"),
                "data_round": new.get("data_round") or old.get("data_round"),
                "tier_label": new.get("tier_label") or old.get("tier_label"),
                "account_id": new.get("account_id") or old.get("account_id"),
                "owner_user_id": (
                    new.get("owner_user_id")
                    if new.get("owner_user_id") is not None
                    else old.get("owner_user_id")
                ),
                "claimed_at": new.get("claimed_at") or old.get("claimed_at"),
                "cooperation_platform": new.get("cooperation_platform")
                or old.get("cooperation_platform"),
                "raw_title": new.get("raw_title") or old.get("raw_title"),
                "created_at": old.get("created_at") or new.get("created_at"),
                "target_new": int(
                    bool(old.get("target_new")) or bool(new.get("target_new"))
                ),
                "updated_at": now,
            }
            assignments = ", ".join(f"{key} = ?" for key in values)
            self._conn.execute(
                f"UPDATE creator_rounds SET {assignments} "
                "WHERE round_id = ? AND platform = ? AND user_id = ?",
                [*values.values(), round_id, platform, new_user_id],
            )
            self._conn.execute(
                "DELETE FROM creator_rounds "
                "WHERE round_id = ? AND platform = ? AND user_id = ?",
                (round_id, platform, old_user_id),
            )

    def upsert_creator_basic(
        self,
        creator: dict[str, Any],
        *,
        commit: bool = True,
        marker_job_id: int | None = None,
    ) -> None:
        if not creator.get("user_id"):
            return
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO creators
                (platform, user_id, red_id, nickname, avatar, profile_url, created_at, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, user_id) DO UPDATE SET
                    red_id = COALESCE(NULLIF(excluded.red_id, ''), creators.red_id),
                    nickname = COALESCE(NULLIF(excluded.nickname, ''), creators.nickname),
                    avatar = COALESCE(NULLIF(excluded.avatar, ''), creators.avatar),
                    profile_url = COALESCE(NULLIF(excluded.profile_url, ''), creators.profile_url)
                """,
                (
                    creator.get("platform", "xhs"),
                    creator["user_id"],
                    creator.get("red_id"),
                    creator.get("nickname"),
                    creator.get("avatar"),
                    creator.get("profile_url"),
                    utc_now(),
                    json.dumps({"_target_job": int(marker_job_id)})
                    if marker_job_id is not None
                    else None,
                ),
            )

    def upsert_creator(self, creator: dict[str, Any], *, commit: bool = True) -> None:
        if not creator.get("user_id"):
            raise ValueError("达人 user_id 不能为空")
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO creators
                (platform, user_id, red_id, nickname, avatar, fans, follows, liked, collected,
                 posted, interaction, desc, tags_json, ip_location, verify_info, profile_url,
                 fetched_at, created_at, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, user_id) DO UPDATE SET
                    red_id = COALESCE(NULLIF(excluded.red_id, ''), creators.red_id),
                    nickname = COALESCE(NULLIF(excluded.nickname, ''), creators.nickname),
                    avatar = COALESCE(NULLIF(excluded.avatar, ''), creators.avatar),
                    fans = COALESCE(excluded.fans, creators.fans),
                    follows = COALESCE(excluded.follows, creators.follows),
                    liked = COALESCE(excluded.liked, creators.liked),
                    collected = COALESCE(excluded.collected, creators.collected),
                    posted = COALESCE(excluded.posted, creators.posted),
                    interaction = COALESCE(excluded.interaction, creators.interaction),
                    desc = COALESCE(NULLIF(excluded.desc, ''), creators.desc),
                    tags_json = CASE WHEN excluded.tags_json IN ('', '[]', 'null')
                        THEN creators.tags_json ELSE excluded.tags_json END,
                    ip_location = COALESCE(NULLIF(excluded.ip_location, ''), creators.ip_location),
                    verify_info = COALESCE(NULLIF(excluded.verify_info, ''), creators.verify_info),
                    profile_url = COALESCE(NULLIF(excluded.profile_url, ''), creators.profile_url),
                    fetched_at = COALESCE(excluded.fetched_at, creators.fetched_at),
                    raw_json = COALESCE(NULLIF(excluded.raw_json, ''), creators.raw_json)
                """,
                (
                    creator.get("platform", "xhs"),
                    creator["user_id"],
                    creator.get("red_id"),
                    creator.get("nickname"),
                    creator.get("avatar"),
                    creator.get("fans"),
                    creator.get("follows"),
                    creator.get("liked"),
                    creator.get("collected"),
                    creator.get("posted"),
                    creator.get("interaction"),
                    creator.get("desc"),
                    creator.get("tags_json"),
                    creator.get("ip_location"),
                    creator.get("verify_info"),
                    creator.get("profile_url"),
                    creator.get("fetched_at"),
                    utc_now(),
                    creator.get("raw_json"),
                ),
            )

    def get_creator(self, platform: str, user_id: str) -> dict[str, Any] | None:
        if not is_visible_platform(platform):
            return None
        row = self._conn.execute(
            "SELECT * FROM creators WHERE platform = ? AND user_id = ?", (platform, user_id)
        ).fetchone()
        return dict(row) if row else None

    def target_new_count(self, round_id: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM creator_rounds "
            "WHERE round_id = ? AND target_new = 1",
            (int(round_id),),
        ).fetchone()
        return int(row["n"] or 0)

    def mark_target_new_creators(
        self,
        round_id: int,
        platform: str,
        user_ids: Iterable[str],
    ) -> int:
        keep = sorted({str(value) for value in user_ids if value})
        if not keep:
            return 0
        placeholders = ",".join("?" for _ in keep)
        with self._conn:
            cur = self._conn.execute(
                f"""
                UPDATE creator_rounds SET target_new = 1
                WHERE round_id = ? AND platform = ?
                  AND user_id IN ({placeholders})
                """,
                (int(round_id), platform, *keep),
            )
        return max(0, cur.rowcount)

    def existing_creator_keys(self, platform: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT user_id AS key FROM creators WHERE platform = ? "
            "UNION SELECT red_id AS key FROM creators "
            "WHERE platform = ? AND red_id IS NOT NULL AND red_id <> '' "
            "UNION SELECT user_id AS key FROM creator_rounds WHERE platform = ? "
            "UNION SELECT account_id AS key FROM creator_rounds "
            "WHERE platform = ? AND account_id IS NOT NULL AND account_id <> ''",
            (platform, platform, platform, platform),
        ).fetchall()
        return {str(row["key"]) for row in rows}

    def cleanup_target_stubs(self) -> int:
        rows = self._conn.execute(
            "SELECT platform, user_id, raw_json FROM creators "
            "WHERE fetched_at IS NULL AND raw_json IS NOT NULL AND raw_json <> ''"
        ).fetchall()
        keys: list[tuple[str, str]] = []
        for row in rows:
            try:
                payload = json.loads(row["raw_json"])
            except ValueError:
                continue
            if isinstance(payload, dict) and payload.get("_target_job"):
                keys.append((str(row["platform"]), str(row["user_id"])))
        return self.delete_unfetched_creators(keys)

    def delete_unfetched_creators(
        self, keys: Iterable[tuple[str, str]]
    ) -> int:
        pairs = sorted({(str(platform), str(user_id)) for platform, user_id in keys if user_id})
        if not pairs:
            return 0
        condition = " OR ".join("(platform = ? AND user_id = ?)" for _ in pairs)
        params = [value for pair in pairs for value in pair]
        with self._conn:
            cur = self._conn.execute(
                f"""
                DELETE FROM creators
                WHERE ({condition})
                  AND fetched_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM creator_rounds cr
                      WHERE cr.platform = creators.platform AND cr.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM leads l
                      WHERE (l.converted_platform = creators.platform
                             AND l.converted_user_id = creators.user_id)
                         OR (l.matched_platform = creators.platform
                             AND l.matched_user_id = creators.user_id)
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM cooperation_cases cc
                      WHERE cc.platform = creators.platform AND cc.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM creator_emails ce
                      WHERE ce.platform = creators.platform AND ce.user_id = creators.user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM email_recipients er
                      WHERE er.creator_platform = creators.platform
                        AND er.creator_user_id = creators.user_id
                  )
                """,
                params,
            )
            return max(0, cur.rowcount)

    def _creator_exists(self, platform: str, user_id: str) -> bool:
        if self._conn.execute(
            "SELECT 1 FROM creators WHERE platform = ? AND user_id = ? LIMIT 1",
            (platform, user_id),
        ).fetchone():
            return True
        if self._conn.execute(
            "SELECT 1 FROM creator_rounds WHERE platform = ? AND user_id = ? LIMIT 1",
            (platform, user_id),
        ).fetchone():
            return True
        return bool(
            self._conn.execute(
                "SELECT 1 FROM leads WHERE converted_platform = ? AND converted_user_id = ? LIMIT 1",
                (platform, user_id),
            ).fetchone()
        )

    def _ensure_creator_stub(self, platform: str, user_id: str) -> None:
        self._conn.execute(
            "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
            "ON CONFLICT(platform, user_id) DO NOTHING",
            (platform, user_id),
        )

    def _claim_creator_locked(
        self, platform: str, user_id: str, claim_user_id: int | None, now: str
    ) -> bool:
        if claim_user_id is None:
            return False
        cur = self._conn.execute(
            "UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
            "WHERE platform = ? AND user_id = ? AND follow_up_user_id IS NULL",
            (int(claim_user_id), now, platform, user_id),
        )
        return cur.rowcount > 0

    def creator_is_fresh(self, platform: str, user_id: str, cache_days: int) -> bool:
        row = self._conn.execute(
            "SELECT fetched_at, fans, posted, liked FROM creators WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        if not row or not row["fetched_at"]:
            return False
        if any(row[field] is None for field in ("fans", "posted", "liked")):
            return False
        try:
            fetched = datetime.fromisoformat(row["fetched_at"])
        except ValueError:
            return False
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - fetched < timedelta(days=max(0, cache_days))


    def refresh_creator_rounds(self, round_id: int, run_id: int | None = None) -> int:
        round_row = self._conn.execute(
            "SELECT category FROM rounds WHERE id = ?", (round_id,)
        ).fetchone()
        round_category = (round_row["category"] or "").strip() if round_row else ""
        stats = self.round_author_stats(round_id, run_id=run_id)
        now = utc_now()
        with self._conn:
            for entry in stats:
                auto_tags = derive_tags(
                    [round_category] if round_category else [],
                    entry["hashtags"],
                    entry.get("verify_info") or "",
                )
                self._conn.execute(
                    """
                    INSERT INTO creator_rounds
                    (round_id, platform, user_id, source_keywords, source_labels, sample_notes, sample_likes,
                     sample_collected, sample_comments, sample_interactions, top_note_id,
                     auto_tags, status, match_direction, tags_manual, remark, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)
                    ON CONFLICT(round_id, platform, user_id) DO UPDATE SET
                        source_keywords = excluded.source_keywords,
                        sample_notes = excluded.sample_notes,
                        sample_likes = excluded.sample_likes,
                        sample_collected = excluded.sample_collected,
                        sample_comments = excluded.sample_comments,
                        sample_interactions = excluded.sample_interactions,
                        top_note_id = excluded.top_note_id,
                        auto_tags = excluded.auto_tags,
                        updated_at = excluded.updated_at
                    """,
                    (
                        round_id,
                        entry["platform"],
                        entry["user_id"],
                        json.dumps(entry["keywords"], ensure_ascii=False),
                        entry["sample_notes"],
                        entry["sample_likes"],
                        entry["sample_collected"],
                        entry["sample_comments"],
                        entry["sample_interactions"],
                        entry["top_note_id"],
                        json.dumps(auto_tags, ensure_ascii=False),
                        DEFAULT_STATUS,
                        None,
                        now,
                        now,
                    ),
                )
        self.rebuild_search_index(round_id)
        return len(stats)


    def creator_owner_options(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, username, role, can_collect, can_edit_leads, can_send_email FROM users "
            "WHERE disabled = 0 ORDER BY username COLLATE NOCASE"
        ).fetchall()
        return [dict(row) for row in rows]

    def assign_creator(
        self,
        round_id: int,
        platform: str,
        user_id: str,
        owner_user_id: int | None,
        expected_owner_user_id: int | None = None,
    ) -> dict[str, Any]:
        row = self._creator_owner_row(round_id, platform, user_id)
        if not row:
            raise ValueError("达人不存在")
        current = row["owner_user_id"]
        if expected_owner_user_id is None:
            condition = "follow_up_user_id IS NULL"
            params: list[Any] = []
        else:
            condition = "follow_up_user_id = ?"
            params = [int(expected_owner_user_id)]
        now = utc_now()
        claimed_at = now if owner_user_id is not None else None
        with self._conn:
            self._conn.execute(
                "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                "ON CONFLICT(platform, user_id) DO NOTHING",
                (platform, user_id),
            )
            cur = self._conn.execute(
                f"UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
                f"WHERE platform = ? AND user_id = ? AND {condition}",
                [owner_user_id, claimed_at, platform, user_id, *params],
            )
            if cur.rowcount == 0:
                raise ValueError("跟进人已变化，请刷新后重试")
        return {"previous_owner_user_id": current, "owner_user_id": owner_user_id}

    def _creator_owner_row(
        self, round_id: int, platform: str, user_id: str
    ) -> sqlite3.Row | None:
        if not is_visible_platform(platform):
            return None
        scope = platform_scope("r.platform")
        return self._conn.execute(
            f"""
            SELECT c.follow_up_user_id AS owner_user_id, c.followed_at AS claimed_at,
                   COALESCE(u.username, '') AS owner_username
            FROM creator_rounds cr
            JOIN rounds r ON r.id = cr.round_id
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            LEFT JOIN users u ON u.id = c.follow_up_user_id
            WHERE cr.round_id = ? AND cr.platform = ? AND cr.user_id = ?
              AND {scope}
            """,
            (round_id, platform, user_id),
        ).fetchone()

    def creator_owner(self, round_id: int, platform: str, user_id: str) -> dict[str, Any] | None:
        row = self._creator_owner_row(round_id, platform, user_id)
        return dict(row) if row else None

    def claim_creator(
        self, round_id: int, platform: str, user_id: str, owner_user_id: int
    ) -> dict[str, Any]:
        row = self._creator_owner_row(round_id, platform, user_id)
        if not row:
            raise ValueError("达人不存在")
        current = row["owner_user_id"]
        if current is not None and int(current) != int(owner_user_id):
            return {
                "ok": False,
                "owner_user_id": int(current),
                "owner_username": row["owner_username"],
            }
        if current is None:
            now = utc_now()
            with self._conn:
                self._conn.execute(
                    "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                    "ON CONFLICT(platform, user_id) DO NOTHING",
                    (platform, user_id),
                )
                cur = self._conn.execute(
                    "UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
                    "WHERE platform = ? AND user_id = ? AND follow_up_user_id IS NULL",
                    (owner_user_id, now, platform, user_id),
                )
            if cur.rowcount > 0:
                return {"ok": True, "owner_user_id": int(owner_user_id), "already_mine": False}
            latest = self._creator_owner_row(round_id, platform, user_id)
            if not latest:
                raise ValueError("达人不存在")
            if latest["owner_user_id"] is not None:
                if int(latest["owner_user_id"]) == int(owner_user_id):
                    return {"ok": True, "owner_user_id": int(owner_user_id), "already_mine": True}
                return {
                    "ok": False,
                    "owner_user_id": int(latest["owner_user_id"]),
                    "owner_username": latest["owner_username"],
                }
            return {"ok": False, "owner_user_id": None, "owner_username": ""}
        return {"ok": True, "owner_user_id": int(owner_user_id), "already_mine": True}

    def release_creator(
        self,
        round_id: int,
        platform: str,
        user_id: str,
        expected_owner_user_id: int | None = None,
    ) -> dict[str, Any]:
        row = self._creator_owner_row(round_id, platform, user_id)
        if not row:
            raise ValueError("达人不存在")
        current = row["owner_user_id"]
        if current is None:
            return {"ok": True, "released": False, "previous": None}
        if expected_owner_user_id is None or int(current) != int(expected_owner_user_id):
            return {
                "ok": False,
                "owner_user_id": int(current),
                "owner_username": row["owner_username"],
            }
        with self._conn:
            cur = self._conn.execute(
                "UPDATE creators SET follow_up_user_id = NULL, followed_at = NULL "
                "WHERE platform = ? AND user_id = ? AND follow_up_user_id = ?",
                (platform, user_id, int(current)),
            )
        if cur.rowcount == 0:
            latest = self._creator_owner_row(round_id, platform, user_id)
            if latest and latest["owner_user_id"] is not None:
                return {
                    "ok": False,
                    "owner_user_id": int(latest["owner_user_id"]),
                    "owner_username": latest["owner_username"],
                }
            return {"ok": True, "released": False, "previous": None}
        return {
            "ok": True,
            "released": True,
            "previous": {
                "owner_user_id": int(current),
                "owner_username": row["owner_username"],
            },
        }

    def claim_creators(
        self,
        round_id: int,
        items: Iterable[tuple[str, str]],
        owner_user_id: int,
    ) -> dict[str, int]:
        now = utc_now()
        result = {"claimed": 0, "already_mine": 0, "skipped": 0, "missing": 0}
        with self._conn:
            for platform, user_id in items:
                row = self._conn.execute(
                    "SELECT c.follow_up_user_id AS owner_user_id "
                    "FROM creator_rounds cr "
                    "LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id "
                    "WHERE cr.round_id = ? AND cr.platform = ? AND cr.user_id = ?",
                    (round_id, platform, user_id),
                ).fetchone()
                if not row:
                    result["missing"] += 1
                    continue
                current = row["owner_user_id"]
                if current is not None:
                    if int(current) == int(owner_user_id):
                        result["already_mine"] += 1
                    else:
                        result["skipped"] += 1
                    continue
                self._conn.execute(
                    "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                    "ON CONFLICT(platform, user_id) DO NOTHING",
                    (platform, user_id),
                )
                cur = self._conn.execute(
                    "UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
                    "WHERE platform = ? AND user_id = ? AND follow_up_user_id IS NULL",
                    (owner_user_id, now, platform, user_id),
                )
                if cur.rowcount > 0:
                    result["claimed"] += 1
        return result

    def creator_table(
        self,
        round_id: int,
        platform: str | None = None,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conditions = ["cr.round_id = ?", platform_scope("cr.platform")]
        params: list[Any] = [round_id]
        if platform:
            if is_visible_platform(platform):
                conditions.append("cr.platform = ?")
                params.append(platform)
            else:
                conditions.append("1 = 0")
        if user_id:
            conditions.append("cr.user_id = ?")
            params.append(user_id)
        rows = self._conn.execute(
            f"""
            SELECT cr.round_id, cr.platform, cr.user_id,
                   c.nickname, c.avatar, c.fans, c.follows, c.posted, c.liked, c.collected, c.interaction,
                   c.red_id, c.profile_url, c.verify_info, c.ip_location, c.tags_json AS creator_tags,
                   cr.source_keywords, cr.source_labels,
                   cr.sample_notes, cr.sample_likes, cr.sample_collected,
                   cr.sample_comments, cr.sample_interactions, cr.top_note_id,
                   cr.auto_tags, cr.status, cr.status AS round_status, cr.match_direction, cr.tags_manual, cr.remark,
                   cr.data_round, cr.tier_label, cr.account_id,
                   c.follow_up_user_id AS owner_user_id, c.followed_at AS claimed_at,
                   COALESCE(u.username, '') AS owner_username,
                   c.cooperation_status, c.cooperation_updated_at,
                   c.cooperation_count, c.cooperation_last_completed_at, c.cooperation_case_id,
                   cr.updated_at, cr.cooperation_platform, cr.raw_title,
                   n.title AS top_title, n.url AS top_url, n.liked AS top_liked,
                   r.name AS round_name, {ENRICHMENT_SQL} AS enrichment_status
            FROM creator_rounds cr
            JOIN rounds r ON r.id = cr.round_id
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            LEFT JOIN notes n ON n.platform = cr.platform AND n.note_id = cr.top_note_id
            LEFT JOIN users u ON u.id = c.follow_up_user_id
            WHERE {' AND '.join(conditions)}
            ORDER BY cr.sample_likes DESC, cr.sample_notes DESC
            """,
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def _creator_conditions(
        self,
        round_id: int | None,
        platform: str | None = None,
        search: str | None = None,
        statuses: Iterable[str] | None = None,
        tiers: Iterable[str] | None = None,
        directions: Iterable[str] | None = None,
        sources: Iterable[str] | None = None,
        source_mode: str = "any",
        labels: Iterable[str] | None = None,
        owner: str | None = None,
        cooperation: Iterable[str] | None = None,
        cooperation_stale_days: int | None = None,
        min_fans: int | None = None,
        max_fans: int | None = None,
        only_unenriched: bool = False,
        needs_action: bool = False,
        action_actor_id: int | None = None,
        action_include_others: bool = False,
    ) -> tuple[str, list[Any]]:
        conditions = (
            ["cr.rn = 1", platform_scope("cr.platform")]
            if round_id is None
            else ["cr.round_id = ?", platform_scope("cr.platform")]
        )
        params: list[Any] = [] if round_id is None else [round_id]
        if platform:
            if is_visible_platform(platform):
                conditions.append("cr.platform = ?")
                params.append(platform)
            else:
                conditions.append("1 = 0")
        if owner == "unassigned":
            conditions.append("c.follow_up_user_id IS NULL")
        elif owner and str(owner).isdigit():
            conditions.append("c.follow_up_user_id = ?")
            params.append(int(owner))
        if search:
            text = search.strip()
            if self._has_fts and self._fts_trigram and len(text) >= 3:
                fts_query = '"' + text.replace('"', '""') + '"'
                if round_id is None:
                    conditions.append(
                        "(cr.platform || '|' || cr.user_id) IN ("
                        "SELECT creator_search.platform || '|' || creator_search.user_id "
                        "FROM creator_search "
                        "JOIN rounds search_round "
                        "ON search_round.id = CAST(creator_search.round_id AS INTEGER) "
                        "WHERE creator_search MATCH ? "
                        "AND search_round.archived_at IS NULL)"
                    )
                    params.append(fts_query)
                else:
                    conditions.append(
                        "(cr.platform || '|' || cr.user_id) IN ("
                        "SELECT platform || '|' || user_id FROM creator_search "
                        "WHERE creator_search MATCH ? AND creator_search.round_id = ?)"
                    )
                    params.extend([fts_query, str(round_id)])
            else:
                escaped = (
                    text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                )
                like = f"%{escaped}%"
                source_search = (
                    "EXISTS (SELECT 1 FROM creator_round_sources s "
                    "WHERE s.platform = cr.platform AND s.user_id = cr.user_id "
                    "AND s.kind IN ('keyword', 'label') "
                )
                source_params: list[Any] = []
                if round_id is None:
                    source_search += (
                        "AND s.round_id IN "
                        "(SELECT id FROM rounds WHERE archived_at IS NULL) "
                    )
                else:
                    source_search += "AND s.round_id = ? "
                    source_params.append(round_id)
                source_search += "AND s.value LIKE ? ESCAPE '\\')"
                source_params.append(like)
                conditions.append(
                    "("
                    "c.nickname LIKE ? ESCAPE '\\' OR "
                    "cr.account_id LIKE ? ESCAPE '\\' OR "
                    "cr.user_id LIKE ? ESCAPE '\\' OR "
                    "cr.raw_title LIKE ? ESCAPE '\\' OR "
                    "cr.tags_manual LIKE ? ESCAPE '\\' OR "
                    + source_search
                    + ")"
                )
                params.extend([like] * 5)
                params.extend(source_params)
        status_values = [value for value in (statuses or []) if value]
        if status_values:
            status_sql = "cr.status"
            conditions.append(f"{status_sql} IN ({','.join('?' * len(status_values))})")
            params.extend(status_values)
        cooperation_values: list[str] = []
        for value in cooperation or []:
            if not value:
                continue
            if str(value) == "none":
                cooperation_values.append("none")
                continue
            code = normalize_cooperation_status(value, default="")
            if code in COOPERATION_STATUS_CODES:
                cooperation_values.append(code)
        if cooperation_values:
            parts: list[str] = []
            codes = [value for value in cooperation_values if value != "none"]
            if codes:
                parts.append(
                    f"c.cooperation_status IN ({','.join('?' * len(codes))})"
                )
                params.extend(codes)
            if "none" in cooperation_values:
                parts.append("COALESCE(c.cooperation_status, '') = ''")
            conditions.append("(" + " OR ".join(parts) + ")")
        if cooperation_stale_days is not None:
            days = max(1, min(365, int(cooperation_stale_days)))
            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=days)
            ).isoformat(timespec="milliseconds")
            placeholders = ",".join("?" * len(COOPERATION_OPEN_CODES))
            conditions.append(
                f"c.cooperation_status IN ({placeholders}) "
                "AND c.cooperation_updated_at IS NOT NULL "
                "AND c.cooperation_updated_at < ?"
            )
            params.extend([*COOPERATION_OPEN_CODES, cutoff])
        tier_values = [value for value in (tiers or []) if value]
        if tier_values:
            conditions.append(f"({TIER_SQL}) IN ({','.join('?' * len(tier_values))})")
            params.extend(tier_values)
        direction_values = [value for value in (directions or []) if value]
        if direction_values:
            conditions.append(
                f"cr.match_direction IN ({','.join('?' * len(direction_values))})"
            )
            params.extend(direction_values)
        def add_source_filter(
            kind: str, values: list[str], mode: str = "any"
        ) -> None:
            prefix = (
                "EXISTS (SELECT 1 FROM creator_round_sources s "
                "WHERE s.platform = cr.platform AND s.user_id = cr.user_id "
                "AND s.kind = ? "
            )
            base_params: list[Any] = [kind]
            if round_id is None:
                prefix += "AND s.round_id IN (SELECT id FROM rounds WHERE archived_at IS NULL) "
            else:
                prefix += "AND s.round_id = ? "
                base_params.append(round_id)
            if mode == "all":
                for value in values:
                    conditions.append(prefix + "AND s.value = ?)")
                    params.extend([*base_params, value])
            else:
                placeholders = ",".join("?" * len(values))
                conditions.append(prefix + f"AND s.value IN ({placeholders}))")
                params.extend([*base_params, *values])

        source_values = [value for value in (sources or []) if value]
        if source_values:
            add_source_filter("keyword", source_values, source_mode)
        label_values = [value for value in (labels or []) if value]
        if label_values:
            add_source_filter("label", label_values)
        if only_unenriched:
            conditions.append(f"({ENRICHMENT_SQL}) != 'complete'")
        if needs_action:
            unclaimed = "(c.follow_up_user_id IS NULL AND cr.status IN ('pending', 'shortlisted'))"
            if action_actor_id is not None and not action_include_others:
                pending = (
                    "(cr.status = 'pending' AND "
                    "(c.follow_up_user_id IS NULL OR c.follow_up_user_id = ?))"
                )
                params.append(int(action_actor_id))
            else:
                pending = "cr.status = 'pending'"
            conditions.append(f"(({pending}) OR ({unclaimed}))")
        if min_fans is not None:
            conditions.append("c.fans >= ?")
            params.append(min_fans)
        if max_fans is not None:
            conditions.append("c.fans <= ?")
            params.append(max_fans)
        return " AND ".join(conditions), params

    def rebuild_search_index(self, round_id: int | None = None) -> int:
        if not self._has_fts:
            return 0
        where = ""
        params: list[Any] = []
        if round_id is not None:
            where = " WHERE cr.round_id = ?"
            params.append(round_id)
        with self._conn:
            if round_id is None:
                self._conn.execute("DELETE FROM creator_search")
            else:
                self._conn.execute(
                    "DELETE FROM creator_search WHERE round_id = ?", (str(round_id),)
                )
            cur = self._conn.execute(
                f"""
                INSERT INTO creator_search
                (round_id, platform, user_id, nickname, account_id,
                 raw_title, tags_manual, source_keywords, source_labels)
                SELECT CAST(cr.round_id AS TEXT), cr.platform, cr.user_id, c.nickname,
                       cr.account_id, cr.raw_title, cr.tags_manual,
                       cr.source_keywords, cr.source_labels
                FROM creator_rounds cr
                LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
                {where}
                """,
                params,
            )
        return max(0, cur.rowcount)

    def _refresh_search_row(self, round_id: int, platform: str, user_id: str) -> None:
        if not self._has_fts:
            return
        with self._conn:
            self._conn.execute(
                "DELETE FROM creator_search "
                "WHERE round_id = ? AND platform = ? AND user_id = ?",
                (str(round_id), platform, user_id),
            )
            self._conn.execute(
                """
                INSERT INTO creator_search
                (round_id, platform, user_id, nickname, account_id,
                 raw_title, tags_manual, source_keywords, source_labels)
                SELECT CAST(cr.round_id AS TEXT), cr.platform, cr.user_id, c.nickname,
                       cr.account_id, cr.raw_title, cr.tags_manual,
                       cr.source_keywords, cr.source_labels
                FROM creator_rounds cr
                LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
                WHERE cr.round_id = ? AND cr.platform = ? AND cr.user_id = ?
                """,
                (round_id, platform, user_id),
            )

    @staticmethod
    def _creator_sort_map(direction: str, *, qualified: bool) -> dict[str, str]:
        c = "c." if qualified else ""
        cr = "cr." if qualified else ""
        data_round = (
            f"({DATA_ROUND_SQL})"
            if qualified
            else "COALESCE(NULLIF(data_round, ''), round_name)"
        )
        return {
            "fans": f"({c}fans IS NULL) ASC, {c}fans {direction}",
            "interaction": f"({c}interaction IS NULL) ASC, {c}interaction {direction}",
            "liked": f"({c}liked IS NULL) ASC, {c}liked {direction}",
            "posted": f"({c}posted IS NULL) ASC, {c}posted {direction}",
            "sample_likes": f"{cr}sample_likes {direction}",
            "ratio": (
                f"CASE WHEN {c}fans > 0 "
                f"THEN CAST({cr}sample_interactions AS REAL) / {c}fans ELSE 0 END {direction}"
            ),
            "sample_average": (
                f"CASE WHEN {cr}sample_notes > 0 "
                f"THEN CAST({cr}sample_interactions AS REAL) / {cr}sample_notes "
                f"ELSE 0 END {direction}"
            ),
            "nickname": f"{c}nickname {direction}",
            "data_round": f"{data_round} {direction}",
            "updated_at": f"{cr}updated_at {direction}",
            "cooperation_updated_at": (
                f"({c}cooperation_updated_at IS NULL) ASC, "
                f"{c}cooperation_updated_at {direction}"
            ),
        }

    def query_creators(
        self,
        round_id: int | None,
        platform: str | None = None,
        search: str | None = None,
        statuses: Iterable[str] | None = None,
        tiers: Iterable[str] | None = None,
        directions: Iterable[str] | None = None,
        sources: Iterable[str] | None = None,
        source_mode: str = "any",
        labels: Iterable[str] | None = None,
        owner: str | None = None,
        cooperation: Iterable[str] | None = None,
        cooperation_stale_days: int | None = None,
        min_fans: int | None = None,
        max_fans: int | None = None,
        only_unenriched: bool = False,
        needs_action: bool = False,
        action_actor_id: int | None = None,
        action_include_others: bool = False,
        sort: str = "fans",
        order: str = "desc",
        page: int = 1,
        page_size: int = 50,
        include_count: bool = True,
    ) -> dict[str, Any]:
        from_sql = ALL_ROUNDS_FROM_SQL if round_id is None else CREATOR_FROM_SQL
        where, params = self._creator_conditions(
            round_id,
            platform=platform,
            search=search,
            statuses=statuses,
            tiers=tiers,
            directions=directions,
            sources=sources,
            source_mode=source_mode,
            labels=labels,
            owner=owner,
            cooperation=cooperation,
            cooperation_stale_days=cooperation_stale_days,
            min_fans=min_fans,
            max_fans=max_fans,
            only_unenriched=only_unenriched,
            needs_action=needs_action,
            action_actor_id=action_actor_id,
            action_include_others=action_include_others,
        )
        direction = "DESC" if str(order).lower() != "asc" else "ASC"
        sort_map = self._creator_sort_map(direction, qualified=True)
        sort_clause = sort_map.get(sort, sort_map["fans"])
        page = max(1, int(page))
        page_size = max(1, min(500, int(page_size)))
        offset = (page - 1) * page_size
        total = (
            int(
                self._conn.execute(
                    f"SELECT COUNT(*) AS n {from_sql} WHERE {where}",
                    params,
                ).fetchone()["n"]
                or 0
            )
            if include_count
            else offset + page_size
        )
        select_sql = CREATOR_SELECT_ALL_SQL if round_id is None else CREATOR_SELECT_SQL
        rows = self._conn.execute(
            f"{select_sql} {from_sql} WHERE {where} "
            f"ORDER BY {sort_clause}, cr.platform ASC, cr.user_id ASC LIMIT ? OFFSET ?",
            [*params, page_size, offset],
        ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "total": int(total),
            "page": page,
            "page_size": page_size,
        }

    def iter_creator_export(
        self,
        round_id: int | None,
        platform: str | None = None,
        search: str | None = None,
        statuses: Iterable[str] | None = None,
        tiers: Iterable[str] | None = None,
        directions: Iterable[str] | None = None,
        sources: Iterable[str] | None = None,
        source_mode: str = "any",
        labels: Iterable[str] | None = None,
        owner: str | None = None,
        cooperation: Iterable[str] | None = None,
        cooperation_stale_days: int | None = None,
        min_fans: int | None = None,
        max_fans: int | None = None,
        only_unenriched: bool = False,
        needs_action: bool = False,
        action_actor_id: int | None = None,
        action_include_others: bool = False,
        sort: str = "fans",
        order: str = "desc",
        page_size: int = 500,
    ) -> Iterable[dict[str, Any]]:
        from_sql = ALL_ROUNDS_FROM_SQL if round_id is None else CREATOR_FROM_SQL
        where, params = self._creator_conditions(
            round_id,
            platform=platform,
            search=search,
            statuses=statuses,
            tiers=tiers,
            directions=directions,
            sources=sources,
            source_mode=source_mode,
            labels=labels,
            owner=owner,
            cooperation=cooperation,
            cooperation_stale_days=cooperation_stale_days,
            min_fans=min_fans,
            max_fans=max_fans,
            only_unenriched=only_unenriched,
            needs_action=needs_action,
            action_actor_id=action_actor_id,
            action_include_others=action_include_others,
        )
        direction = "DESC" if str(order).lower() != "asc" else "ASC"
        sort_map = self._creator_sort_map(direction, qualified=False)
        sort_clause = sort_map.get(sort, sort_map["fans"])
        select_sql = CREATOR_SELECT_ALL_SQL if round_id is None else CREATOR_SELECT_SQL
        page_size = max(1, min(500, int(page_size)))
        table = f"_codata_creator_export_{uuid.uuid4().hex}"
        self._conn.execute(
            f'CREATE TEMP TABLE "{table}" AS '
            f"SELECT ROW_NUMBER() OVER ("
            f"ORDER BY {sort_clause}, platform ASC, user_id ASC"
            f") AS __seq, * "
            f"FROM ({select_sql} {from_sql} WHERE {where}) AS exported",
            params,
        )
        try:
            cursor = 0
            while True:
                rows = self._conn.execute(
                    f'SELECT * FROM "{table}" WHERE __seq > ? '
                    "ORDER BY __seq LIMIT ?",
                    (cursor, page_size),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    cursor = int(row["__seq"])
                    yield dict(row)
                if len(rows) < page_size:
                    break
        finally:
            self._conn.execute(f'DROP TABLE IF EXISTS "{table}"')

    def creator_facets(self, round_id: int | None, platform: str | None = None) -> dict[str, Any]:
        from_sql = ALL_ROUNDS_FROM_SQL if round_id is None else CREATOR_FROM_SQL
        base_condition = (
            f"cr.rn = 1 AND {platform_scope('cr.platform')}"
            if round_id is None
            else f"cr.round_id = ? AND {platform_scope('cr.platform')}"
        )
        base_params: list[Any] = [] if round_id is None else [round_id]
        platform_rows = self._conn.execute(
            f"SELECT cr.platform AS value, COUNT(*) AS count {from_sql} "
            f"WHERE {base_condition} GROUP BY cr.platform ORDER BY count DESC",
            base_params,
        ).fetchall()
        platform_condition = ""
        params: list[Any] = [*base_params]
        if platform:
            if is_visible_platform(platform):
                platform_condition = " AND cr.platform = ?"
                params.append(platform)
            else:
                platform_condition = " AND 1 = 0"
        status_sql = "cr.status"
        status_rows = self._conn.execute(
            f"SELECT {status_sql} AS value, COUNT(*) AS count {from_sql} "
            f"WHERE {base_condition}{platform_condition} GROUP BY value ORDER BY count DESC",
            params,
        ).fetchall()
        cooperation_rows = self._conn.execute(
            "SELECT c.cooperation_status AS value, COUNT(*) AS count "
            f"{from_sql} WHERE {base_condition}{platform_condition} "
            "GROUP BY c.cooperation_status ORDER BY count DESC",
            params,
        ).fetchall()
        tier_rows = self._conn.execute(
            f"SELECT {TIER_SQL} AS value, COUNT(*) AS count {from_sql} "
            f"WHERE {base_condition}{platform_condition} GROUP BY value ORDER BY count DESC",
            params,
        ).fetchall()
        direction_rows = self._conn.execute(
            f"SELECT cr.match_direction AS value, COUNT(*) AS count {from_sql} "
            f"WHERE {base_condition}{platform_condition} AND cr.match_direction != '' "
            "GROUP BY cr.match_direction ORDER BY count DESC",
            params,
        ).fetchall()
        def source_facet(kind: str) -> list[Any]:
            source_conditions = ["s.kind = ?", platform_scope("s.platform")]
            source_params: list[Any] = [kind]
            if round_id is not None:
                source_conditions.append("s.round_id = ?")
                source_params.append(round_id)
            else:
                source_conditions.append("r.archived_at IS NULL")
            if platform:
                if is_visible_platform(platform):
                    source_conditions.append("s.platform = ?")
                    source_params.append(platform)
                else:
                    source_conditions.append("1 = 0")
            return self._conn.execute(
                "SELECT s.value AS value, "
                "COUNT(DISTINCT s.platform || '|' || s.user_id) AS count "
                "FROM creator_round_sources s "
                "JOIN rounds r ON r.id = s.round_id "
                f"WHERE {' AND '.join(source_conditions)} "
                "GROUP BY s.value ORDER BY count DESC",
                source_params,
            ).fetchall()

        source_rows = source_facet("keyword")
        label_rows = source_facet("label")

        def rows_to_list(rows: list[Any]) -> list[dict[str, Any]]:
            return [{"value": row["value"], "count": int(row["count"])} for row in rows]

        return {
            "platforms": rows_to_list(platform_rows),
            "statuses": rows_to_list(status_rows),
            "cooperation_statuses": [
                {
                    "value": "none" if row["value"] in (None, "") else str(row["value"]),
                    "count": int(row["count"]),
                }
                for row in cooperation_rows
            ],
            "tiers": rows_to_list(tier_rows),
            "directions": rows_to_list(direction_rows),
            "sources": rows_to_list(source_rows),
            "labels": rows_to_list(label_rows),
        }

    def creator_detail(self, round_id: int, platform: str, user_id: str) -> dict[str, Any] | None:
        if not is_visible_platform(platform):
            return None
        row = self._conn.execute(
            """
            SELECT cr.*, c.*, r.name AS round_name, COALESCE(u.username, '') AS owner_username
            FROM creator_rounds cr
            JOIN rounds r ON r.id = cr.round_id
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            LEFT JOIN users u ON u.id = c.follow_up_user_id
            WHERE cr.round_id = ? AND cr.platform = ? AND cr.user_id = ?
            """,
            (round_id, platform, user_id),
        ).fetchone()
        if not row:
            return None
        detail = dict(row)
        notes = self.creator_notes(round_id, platform, user_id)
        detail["notes"] = notes
        return detail

    def creator_notes(self, round_id: int, platform: str, user_id: str) -> list[dict[str, Any]]:
        if not is_visible_platform(platform):
            return []
        run_id = self._effective_run_id(round_id)
        conditions = ["nh.round_id = ?", "n.platform = ?", "n.author_id = ?"]
        params: list[Any] = [round_id, platform, user_id]
        if run_id is not None:
            current = self._conn.execute(
                "SELECT 1 FROM note_hits nh JOIN notes n "
                "ON n.platform = nh.platform AND n.note_id = nh.note_id "
                "WHERE nh.round_id = ? AND n.platform = ? AND n.author_id = ? "
                "AND nh.last_run_id = ? LIMIT 1",
                (round_id, platform, user_id, run_id),
            ).fetchone()
            if current:
                conditions.append("nh.last_run_id = ?")
                params.append(run_id)
        rows = self._conn.execute(
            f"""
            SELECT nh.keyword, n.*
            FROM note_hits nh
            JOIN notes n ON n.platform = nh.platform AND n.note_id = nh.note_id
            WHERE {' AND '.join(conditions)}
            ORDER BY n.liked DESC
            """,
            params,
        ).fetchall()
        notes: dict[str, dict[str, Any]] = {}
        for row in rows:
            note = notes.setdefault(
                row["note_id"],
                {
                    "note_id": row["note_id"],
                    "title": row["title"],
                    "desc": row["desc"],
                    "type": row["note_type"],
                    "published_at": row["published_at"],
                    "liked": row["liked"],
                    "collected": row["collected"],
                    "comments": row["comments"],
                    "shares": row["shares"],
                    "url": row["url"],
                    "keywords": [],
                },
            )
            if row["keyword"] not in note["keywords"]:
                note["keywords"].append(row["keyword"])
        return list(notes.values())

    def add_creator_round(
        self,
        round_id: int,
        platform: str,
        user_id: str,
        *,
        source_keywords: str = "[]",
        source_labels: str = "[]",
        raw_title: str = "",
        account_id: str = "",
        data_round: str = "",
        top_note_id: str = "",
        sample_notes: int = 0,
        sample_likes: int = 0,
        sample_collected: int = 0,
        sample_comments: int = 0,
        sample_interactions: int = 0,
        status: str = DEFAULT_STATUS,
        owner_user_id: int | None = None,
        commit: bool = True,
    ) -> bool:
        if not self.get_round(round_id):
            raise ValueError(f"轮次不存在: {round_id}")
        now = utc_now()
        normalized_status = normalize_status(status)
        previous = self._conn.execute(
            "SELECT status FROM creator_rounds "
            "WHERE round_id = ? AND platform = ? AND user_id = ?",
            (round_id, platform, user_id),
        ).fetchone()
        previous_status = previous["status"] if previous else None
        with self._write(commit):
            cur = self._conn.execute(
                """
                INSERT INTO creator_rounds
                (round_id, platform, user_id, source_keywords, source_labels, sample_notes, sample_likes,
                 sample_collected, sample_comments, sample_interactions, top_note_id,
                 auto_tags, status, match_direction, tags_manual, remark, data_round,
                 tier_label, account_id, cooperation_platform, raw_title, owner_user_id,
                 claimed_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, NULL, '', '', ?, NULL, ?, '', ?, ?, ?, ?, ?)
                ON CONFLICT(round_id, platform, user_id) DO UPDATE SET
                    owner_user_id = COALESCE(creator_rounds.owner_user_id, excluded.owner_user_id),
                    claimed_at = COALESCE(creator_rounds.claimed_at, excluded.claimed_at),
                    source_keywords = CASE WHEN excluded.source_keywords IN ('', '[]')
                        THEN creator_rounds.source_keywords ELSE excluded.source_keywords END,
                    source_labels = CASE WHEN excluded.source_labels IN ('', '[]')
                        THEN creator_rounds.source_labels ELSE excluded.source_labels END,
                    account_id = COALESCE(NULLIF(excluded.account_id, ''), creator_rounds.account_id),
                    data_round = COALESCE(NULLIF(excluded.data_round, ''), creator_rounds.data_round),
                    top_note_id = COALESCE(NULLIF(excluded.top_note_id, ''), creator_rounds.top_note_id),
                    raw_title = COALESCE(NULLIF(excluded.raw_title, ''), creator_rounds.raw_title),
                    updated_at = excluded.updated_at
                """,
                (
                    round_id,
                    platform,
                    user_id,
                    source_keywords or "[]",
                    source_labels or "[]",
                    int(sample_notes or 0),
                    int(sample_likes or 0),
                    int(sample_collected or 0),
                    int(sample_comments or 0),
                    int(sample_interactions or 0),
                    top_note_id or "",
                    normalized_status,
                    data_round or "",
                    account_id or user_id,
                    raw_title or "",
                    owner_user_id,
                    now if owner_user_id is not None else None,
                    now,
                    now,
                ),
            )
            inserted = cur.rowcount > 0
            if owner_user_id is not None:
                self._conn.execute(
                    "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                    "ON CONFLICT(platform, user_id) DO NOTHING",
                    (platform, user_id),
                )
                self._conn.execute(
                    "UPDATE creators SET "
                    "follow_up_user_id = COALESCE(follow_up_user_id, ?), "
                    "followed_at = COALESCE(followed_at, ?) "
                    "WHERE platform = ? AND user_id = ?",
                    (owner_user_id, now, platform, user_id),
                )
            if normalized_status == "adopted" and previous_status != "adopted":
                stored = self._conn.execute(
                    "SELECT status FROM creator_rounds "
                    "WHERE round_id = ? AND platform = ? AND user_id = ?",
                    (round_id, platform, user_id),
                ).fetchone()
                if stored and stored["status"] == "adopted":
                    self._ensure_cooperation_enrolled_locked(platform, user_id)
        if commit and self._has_fts:
            self.rebuild_search_index(round_id)
        return inserted
