# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class CreatorsImportMixin:
    def enrich_imported_creator(
        self,
        platform: str,
        imported_user_id: str,
        creator: dict[str, Any],
        account_id: str,
        query: str,
        selection_note: str = "",
    ) -> list[int]:
        row = self._conn.execute(
            "SELECT raw_json FROM creators WHERE platform = ? AND user_id = ?",
            (platform, imported_user_id),
        ).fetchone()
        try:
            original = json.loads((row["raw_json"] if row else "") or "{}")
        except (TypeError, json.JSONDecodeError):
            original = {}
        if not isinstance(original, dict):
            original = {}
        profile_raw = creator.get("raw_json") or "{}"
        try:
            profile = json.loads(profile_raw)
        except (TypeError, json.JSONDecodeError):
            profile = {}
        if isinstance(profile, dict):
            profile.pop("_backfill", None)
            profile.pop("_profile", None)
        original["_backfill"] = {
            "query": query,
            "matched_user_id": account_id,
            "imported_user_id": imported_user_id,
            "selection_note": selection_note,
        }
        original["_profile"] = profile
        enriched_raw = json.dumps(original, ensure_ascii=False)
        with self._conn:
            self._conn.execute(
                """
                UPDATE creators SET
                    red_id = COALESCE(NULLIF(?, ''), red_id),
                    nickname = COALESCE(NULLIF(?, ''), nickname),
                    avatar = COALESCE(NULLIF(?, ''), avatar),
                    fans = COALESCE(?, fans),
                    follows = COALESCE(?, follows),
                    liked = COALESCE(?, liked),
                    collected = COALESCE(?, collected),
                    posted = COALESCE(?, posted),
                    interaction = COALESCE(?, interaction),
                    desc = COALESCE(NULLIF(?, ''), desc),
                    tags_json = COALESCE(NULLIF(NULLIF(?, ''), '[]'), tags_json),
                    ip_location = COALESCE(NULLIF(?, ''), ip_location),
                    verify_info = COALESCE(NULLIF(?, ''), verify_info),
                    profile_url = COALESCE(NULLIF(?, ''), profile_url),
                    fetched_at = ?,
                    raw_json = ?
                WHERE platform = ? AND user_id = ?
                """,
                (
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
                    utc_now(),
                    enriched_raw,
                    platform,
                    imported_user_id,
                ),
            )
            self._conn.execute(
                "UPDATE creator_rounds SET account_id = ? WHERE platform = ? AND user_id = ?",
                (account_id, platform, imported_user_id),
            )
        self.record_backfill_attempt(
            platform,
            imported_user_id,
            "matched",
            query=query,
            matched_user_id=account_id,
            error=selection_note,
        )
        round_ids = [
            int(row["round_id"])
            for row in self._conn.execute(
                "SELECT DISTINCT round_id FROM creator_rounds "
                "WHERE platform = ? AND user_id = ?",
                (platform, imported_user_id),
            ).fetchall()
        ]
        if self._has_fts:
            for round_id in round_ids:
                self.rebuild_search_index(round_id)
        return round_ids

    def import_creator_rows(self, round_id: int, items: list[dict[str, Any]]) -> int:
        """Bulk import creators/notes/round rows in one transaction (Excel imports)."""
        self.last_import_warnings = []
        now = utc_now()
        identities = {
            (
                str(item["round"].get("platform", "xhs")),
                str(item["round"]["user_id"]),
            )
            for item in items
        }
        previous_adopted: dict[tuple[str, str], bool] = {}
        for platform, user_id in identities:
            previous_adopted[(platform, user_id)] = bool(
                self._conn.execute(
                    "SELECT 1 FROM creator_rounds "
                    "WHERE platform = ? AND user_id = ? AND status = 'adopted' LIMIT 1",
                    (platform, user_id),
                ).fetchone()
            )
        with self._conn:
            for item in items:
                creator = item["creator"]
                note = item.get("note")
                row = item["round"]
                tier_label = (
                    normalize_tier_label(creator.get("fans"), row.get("tier_label")) or None
                )
                self._conn.execute(
                    """
                    INSERT INTO creators
                    (platform, user_id, red_id, nickname, avatar, fans, follows, liked,
                     collected, posted, interaction, desc, tags_json, ip_location,
                     verify_info, profile_url, fetched_at, created_at, raw_json)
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
                        now,
                        creator.get("raw_json"),
                    ),
                )
                if note:
                    self._conn.execute(
                        """
                        INSERT INTO notes
                        (platform, note_id, author_id, title, desc, note_type, published_at,
                         liked, collected, comments, shares, url, hashtags, raw_json,
                         first_seen, last_seen)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(platform, note_id) DO UPDATE SET
                            author_id = excluded.author_id,
                            title = excluded.title,
                            desc = excluded.desc,
                            note_type = excluded.note_type,
                            published_at = excluded.published_at,
                            liked = excluded.liked,
                            collected = excluded.collected,
                            comments = excluded.comments,
                            shares = excluded.shares,
                            url = excluded.url,
                            hashtags = excluded.hashtags,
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
                self._conn.execute(
                    """
                    INSERT INTO creator_rounds
                    (round_id, platform, user_id, source_keywords, source_labels, sample_notes, sample_likes,
                     sample_collected, sample_comments, sample_interactions, top_note_id,
                     auto_tags, status, match_direction, tags_manual, remark, data_round,
                     tier_label, account_id, cooperation_platform, raw_title, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(round_id, platform, user_id) DO UPDATE SET
                        source_keywords = CASE WHEN excluded.source_keywords IN ('', '[]')
                            THEN creator_rounds.source_keywords ELSE excluded.source_keywords END,
                        source_labels = CASE WHEN excluded.source_labels IN ('', '[]')
                            THEN creator_rounds.source_labels ELSE excluded.source_labels END,
                        sample_notes = excluded.sample_notes,
                        sample_likes = excluded.sample_likes,
                        sample_collected = excluded.sample_collected,
                        sample_comments = excluded.sample_comments,
                        sample_interactions = excluded.sample_interactions,
                        top_note_id = COALESCE(NULLIF(excluded.top_note_id, ''), creator_rounds.top_note_id),
                        auto_tags = CASE WHEN excluded.auto_tags IN ('', '[]')
                            THEN creator_rounds.auto_tags ELSE excluded.auto_tags END,
                        data_round = COALESCE(NULLIF(excluded.data_round, ''), creator_rounds.data_round),
                        tier_label = COALESCE(NULLIF(excluded.tier_label, ''), creator_rounds.tier_label),
                        account_id = COALESCE(NULLIF(excluded.account_id, ''), creator_rounds.account_id),
                        cooperation_platform = COALESCE(NULLIF(excluded.cooperation_platform, ''), creator_rounds.cooperation_platform),
                        raw_title = COALESCE(NULLIF(excluded.raw_title, ''), creator_rounds.raw_title),
                        updated_at = excluded.updated_at
                    """,
                    (
                        round_id,
                        row.get("platform", "xhs"),
                        row["user_id"],
                        row.get("source_keywords", "[]"),
                        row.get("source_labels", "[]"),
                        int(row.get("sample_notes") or 0),
                        int(row.get("sample_likes") or 0),
                        int(row.get("sample_collected") or 0),
                        int(row.get("sample_comments") or 0),
                        int(row.get("sample_interactions") or 0),
                        row.get("top_note_id"),
                        row.get("auto_tags", "[]"),
                        normalize_status(row.get("status")),
                        row.get("match_direction"),
                        row.get("tags_manual"),
                        row.get("remark"),
                        row.get("data_round"),
                        tier_label,
                        row.get("account_id"),
                        row.get("cooperation_platform"),
                        row.get("raw_title"),
                        now,
                        now,
                    ),
                )
        explicit_cooperation: dict[tuple[str, str], tuple[str, str | None]] = {}
        for item in items:
            row = item["round"]
            identity = (str(row.get("platform", "xhs")), str(row["user_id"]))
            code = normalize_cooperation_status(item.get("cooperation_status"), default="")
            if code:
                imported_at = self._normalize_cooperation_timestamp(
                    item.get("cooperation_updated_at")
                )
                if identity in explicit_cooperation:
                    self.last_import_warnings.append(
                        f"{identity[0]}:{identity[1]} 多行合作状态，以最后一行为准"
                    )
                explicit_cooperation[identity] = (code, imported_at)
        with self._conn:
            for identity in identities:
                platform, user_id = identity
                if identity in explicit_cooperation:
                    if not self._cooperation_eligible(platform, user_id):
                        self.last_import_warnings.append(
                            f"{platform}:{user_id} 未采用，跳过导入的合作状态"
                        )
                        continue
                    status, imported_at = explicit_cooperation[identity]
                    existing_case = self._open_cooperation_case_locked(platform, user_id)
                    if existing_case:
                        try:
                            self._update_cooperation_case_status_locked(
                                int(existing_case["id"]),
                                status,
                                note="Excel 导入合作状态",
                            )
                        except ValueError as exc:
                            self.last_import_warnings.append(
                                f"{platform}:{user_id} 合作状态未更新：{exc}"
                            )
                    else:
                        latest_case = self._latest_cooperation_case_locked(
                            platform, user_id
                        )
                        already_current = bool(
                            latest_case
                            and latest_case["status"] == status
                            and (
                                not imported_at
                                or str(latest_case["updated_at"] or "") >= imported_at
                            )
                        )
                        if already_current:
                            self.last_import_warnings.append(
                                f"{platform}:{user_id} 合作状态与最近记录一致，跳过"
                            )
                        else:
                            self._insert_cooperation_case_locked(
                                platform,
                                user_id,
                                status,
                                note="Excel 导入合作状态",
                                allow_terminal=True,
                                occurred_at=imported_at,
                            )
                    if imported_at:
                        latest_case = self._latest_cooperation_case_locked(
                            platform, user_id
                        )
                        if latest_case:
                            completed_at = (
                                imported_at if status == "completed" else latest_case["completed_at"]
                            )
                            closed_at = (
                                imported_at
                                if status in ("declined", "cancelled")
                                else latest_case["closed_at"]
                            )
                            started_at = latest_case["started_at"] or imported_at
                            if started_at > imported_at:
                                started_at = imported_at
                            self._conn.execute(
                                "UPDATE cooperation_cases SET started_at = ?, "
                                "status_updated_at = ?, updated_at = ?, completed_at = ?, "
                                "closed_at = ? WHERE id = ?",
                                (
                                    started_at,
                                    imported_at,
                                    imported_at,
                                    completed_at,
                                    closed_at,
                                    int(latest_case["id"]),
                                ),
                            )
                            self._sync_cooperation_summary_locked(platform, user_id)
                    continue
                if previous_adopted.get(identity):
                    continue
                adopted = self._conn.execute(
                    "SELECT 1 FROM creator_rounds "
                    "WHERE platform = ? AND user_id = ? AND status = 'adopted' LIMIT 1",
                    (platform, user_id),
                ).fetchone()
                if adopted:
                    self._ensure_cooperation_enrolled_locked(platform, user_id)
        self.rebuild_search_index(round_id)
        return len(items)
