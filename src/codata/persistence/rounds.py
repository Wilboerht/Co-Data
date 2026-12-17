# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class RoundsMixin:
    def ensure_keyword(self, word: str, category: str | None = None, commit: bool = True) -> int:
        word = (word or "").strip()
        if not word:
            raise ValueError("关键词不能为空")
        category = (category or "").strip() or None
        row = self._conn.execute(
            "SELECT id, category FROM keywords WHERE word = ? COLLATE NOCASE",
            (word,),
        ).fetchone()
        if row:
            if category and category != row["category"]:
                if commit:
                    with self._conn:
                        self._conn.execute("UPDATE keywords SET category = ? WHERE id = ?", (category, row["id"]))
                else:
                    self._conn.execute("UPDATE keywords SET category = ? WHERE id = ?", (category, row["id"]))
            return int(row["id"])
        if commit:
            with self._conn:
                cur = self._conn.execute(
                    "INSERT INTO keywords (word, category, enabled, created_at) VALUES (?, ?, 1, ?)",
                    (word, category, utc_now()),
                )
        else:
            cur = self._conn.execute(
                "INSERT INTO keywords (word, category, enabled, created_at) VALUES (?, ?, 1, ?)",
                (word, category, utc_now()),
            )
        return int(cur.lastrowid)

    def list_keywords(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT k.*, COUNT(rk.round_id) AS rounds
            FROM keywords k
            LEFT JOIN round_keywords rk ON rk.keyword_id = k.id
            GROUP BY k.id
            ORDER BY k.enabled DESC, k.id DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def get_keyword(self, keyword_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM keywords WHERE id = ?", (keyword_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_keyword(self, keyword_id: int, category: str | None = None, enabled: bool | None = None) -> None:
        sets, values = [], []
        if category is not None:
            sets.append("category = ?")
            values.append(category.strip() or None)
        if enabled is not None:
            sets.append("enabled = ?")
            values.append(1 if enabled else 0)
        if not sets:
            return
        values.append(keyword_id)
        with self._conn:
            self._conn.execute(f"UPDATE keywords SET {', '.join(sets)} WHERE id = ?", values)

    def delete_keyword(self, keyword_id: int) -> None:
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            used = self._conn.execute(
                "SELECT COUNT(*) AS n FROM round_keywords WHERE keyword_id = ?",
                (keyword_id,),
            ).fetchone()["n"]
            if used:
                raise ValueError("该关键词已被轮次使用，请改为停用")
            self._conn.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def create_round(
        self,
        keyword_words: Iterable[str],
        pages: int = 1,
        max_creators: int | None = 20,
        name: str | None = None,
        category: str | None = None,
        categories: dict[str, str] | None = None,
        platform: str = "xhs",
        provider: str = "auto",
        provider_fallback: bool = True,
        collection_mode: str = "pages",
    ) -> int:
        words = []
        for word in keyword_words:
            word = str(word).strip()
            if word and word not in words:
                words.append(word)
        if not words:
            raise ValueError("至少需要一个关键词")
        pages = max(1, int(pages))
        if max_creators is not None and int(max_creators) <= 0:
            max_creators = None
        category = (category or "").strip() or None
        collection_mode = str(collection_mode or "pages").strip().lower()
        if collection_mode not in {"pages", "target_new"}:
            raise ValueError("无效的采集模式")
        if collection_mode == "target_new" and max_creators is None:
            raise ValueError("目标新增达人模式需要填写目标人数")

        now = utc_now()
        if not name:
            prefix = datetime.now().strftime("R%Y%m%d")
            rows = self._conn.execute(
                "SELECT name FROM rounds WHERE name LIKE ?", (prefix + "-%",)
            ).fetchall()
            max_suffix = 0
            for row in rows:
                suffix = str(row["name"]).rsplit("-", 1)[-1]
                if suffix.isdigit():
                    max_suffix = max(max_suffix, int(suffix))
            name = f"{prefix}-{max_suffix + 1:02d}"

        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO rounds
                (name, category, status, pages, max_creators, platform, provider,
                 provider_fallback, collection_mode, created_at)
                VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    category,
                    pages,
                    max_creators,
                    platform,
                    provider,
                    1 if provider_fallback else 0,
                    collection_mode,
                    now,
                ),
            )
            round_id = int(cur.lastrowid)
            for word in words:
                keyword_id = self.ensure_keyword(word, (categories or {}).get(word), commit=False)
                keyword_row = self._conn.execute(
                    "SELECT enabled FROM keywords WHERE id = ?", (keyword_id,)
                ).fetchone()
                if keyword_row is not None and not int(keyword_row["enabled"]):
                    raise ValueError(f"关键词已停用，请先在关键词库启用：{word}")
                self._conn.execute(
                    "INSERT OR IGNORE INTO round_keywords (round_id, keyword_id, pages) VALUES (?, ?, ?)",
                    (round_id, keyword_id, pages),
                )
        return round_id

    def get_round(self, round_id: int) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()
        return dict(row) if row else None

    def list_rounds(
        self, limit: int | None = None, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        limit_sql = " LIMIT ?" if limit is not None else ""
        params: list[Any] = [int(limit)] if limit is not None else []
        where = f"WHERE {platform_scope('r.platform')}"
        if not include_archived:
            where += " AND r.archived_at IS NULL"
        rows = self._conn.execute(
            f"""
            SELECT r.*,
                   COALESCE((
                       SELECT GROUP_CONCAT(k.word, '、')
                       FROM round_keywords rk JOIN keywords k ON k.id = rk.keyword_id
                       WHERE rk.round_id = r.id
                   ), '') AS keywords,
                   (SELECT COUNT(*) FROM creator_rounds cr
                    WHERE cr.round_id = r.id AND {platform_scope('cr.platform')}) AS creators
            FROM rounds r
            {where}
            ORDER BY r.id DESC{limit_sql}
            """,
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def archive_round(self, round_id: int) -> dict[str, Any]:
        row = self.get_round(round_id)
        if not row:
            raise ValueError(f"轮次不存在: {round_id}")
        active = self._conn.execute(
            "SELECT 1 FROM jobs WHERE round_id = ? AND status IN ('pending', 'running') LIMIT 1",
            (round_id,),
        ).fetchone()
        if active:
            raise ValueError("该轮次已有任务在运行，请取消或等待结束")
        if self._round_has_live_job_process(round_id):
            raise ValueError("上一任务进程仍在退出，请稍后再归档")
        if row.get("archived_at"):
            return row
        with self._conn:
            self._conn.execute(
                "UPDATE rounds SET archived_at = ? WHERE id = ?",
                (utc_now(), round_id),
            )
        return self.get_round(round_id) or row

    def restore_round(self, round_id: int) -> dict[str, Any]:
        row = self.get_round(round_id)
        if not row:
            raise ValueError(f"轮次不存在: {round_id}")
        if not row.get("archived_at"):
            return row
        with self._conn:
            self._conn.execute(
                "UPDATE rounds SET archived_at = NULL WHERE id = ?", (round_id,)
            )
        return self.get_round(round_id) or row

    def round_impact(self, round_id: int) -> dict[str, Any]:
        row = self.get_round(round_id)
        if not row:
            raise ValueError(f"轮次不存在: {round_id}")
        counts: dict[str, Any] = {
            "round_id": round_id,
            "name": row.get("name") or "",
            "archived_at": row.get("archived_at"),
        }
        queries = {
            "creators": "SELECT COUNT(*) AS n FROM creator_rounds WHERE round_id = ?",
            "creators_reviewed": "SELECT COUNT(*) AS n FROM creator_rounds cr "
            "WHERE cr.round_id = ? AND cr.status <> 'pending'",
            "creators_claimed": "SELECT COUNT(DISTINCT cr.platform || '|' || cr.user_id) AS n FROM creator_rounds cr "
            "LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id "
            "WHERE cr.round_id = ? AND c.follow_up_user_id IS NOT NULL",
            "notes": "SELECT COUNT(DISTINCT nh.note_id) AS n FROM note_hits nh "
            "WHERE nh.round_id = ?",
            "note_hits": "SELECT COUNT(*) AS n FROM note_hits WHERE round_id = ?",
            "leads": "SELECT COUNT(DISTINCT lead_id) AS n FROM lead_rounds WHERE round_id = ?",
            "leads_converted": "SELECT COUNT(DISTINCT lr.lead_id) AS n FROM lead_rounds lr "
            "JOIN leads l ON l.id = lr.lead_id WHERE lr.round_id = ? AND l.status = 'converted'",
            "jobs": "SELECT COUNT(*) AS n FROM jobs WHERE round_id = ?",
            "jobs_active": "SELECT COUNT(*) AS n FROM jobs "
            "WHERE round_id = ? AND status IN ('pending', 'running')",
            "api_calls": "SELECT COUNT(*) AS n FROM api_calls WHERE round_id = ?",
        }
        for key, sql in queries.items():
            counts[key] = int(self._conn.execute(sql, (round_id,)).fetchone()["n"] or 0)
        cost = self._conn.execute(
            """
            SELECT COALESCE(
                (SELECT total FROM round_cost_totals WHERE round_id = ?), 0
            ) + COALESCE(
                (SELECT SUM(cost) FROM api_calls WHERE round_id = ?), 0
            ) AS n
            """,
            (round_id, round_id),
        ).fetchone()["n"]
        counts["cost_tokens"] = int(cost or 0)
        raw_files = [
            item["raw_file"]
            for item in self._conn.execute(
                "SELECT DISTINCT raw_file FROM api_calls "
                "WHERE round_id = ? AND raw_file IS NOT NULL AND raw_file != ''",
                (round_id,),
            ).fetchall()
        ]
        counts["raw_files"] = len(raw_files)
        log_dir = self.root / "logs"
        counts["log_files"] = len(list(log_dir.glob(f"round_{round_id}_*.log")))
        counts["live_process"] = self._round_has_live_job_process(round_id)
        counts["can_purge"] = (
            counts["jobs_active"] == 0
            and counts["leads"] == 0
            and not counts["live_process"]
        )
        return counts

    def round_keyword_words(self, round_id: int) -> set[str]:
        rows = self._conn.execute(
            "SELECT k.word FROM round_keywords rk "
            "JOIN keywords k ON k.id = rk.keyword_id WHERE rk.round_id = ?",
            (round_id,),
        ).fetchall()
        return {str(row["word"]) for row in rows}

    def get_round_keywords(
        self, round_id: int, *, include_disabled: bool = False
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            f"""
            SELECT k.id, k.word, k.category, k.enabled, COALESCE(rk.pages, r.pages) AS pages
            FROM round_keywords rk
            JOIN keywords k ON k.id = rk.keyword_id
            JOIN rounds r ON r.id = rk.round_id
            WHERE rk.round_id = ? {"AND k.enabled = 1" if not include_disabled else ""}
            ORDER BY k.id
            """,
            (round_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_round(self, round_id: int, force: bool = False) -> dict[str, Any]:
        row = self.get_round(round_id)
        if not row:
            raise ValueError(f"轮次不存在: {round_id}")
        active = self._conn.execute(
            "SELECT 1 FROM jobs WHERE round_id = ? AND status IN ('pending', 'running') LIMIT 1",
            (round_id,),
        ).fetchone()
        if active:
            raise ValueError("该轮次仍有运行中的任务，请先取消或等待结束")
        if not force and self._round_has_live_job_process(round_id):
            raise ValueError("该轮次仍有存活的采集进程，请先取消并确认进程结束")
        lead_links = self.lead_link_count(round_id)
        if lead_links and not force:
            raise ValueError(
                f"该轮次关联 {lead_links} 条线索，不能永久删除；请改为归档。"
                f"如确需强制删除，请使用命令行 --force 并先备份数据库。"
            )
        raw_files = [
            Path(item["raw_file"])
            for item in self._conn.execute(
                "SELECT DISTINCT raw_file FROM api_calls "
                "WHERE round_id = ? AND raw_file IS NOT NULL AND raw_file != ''",
                (round_id,),
            ).fetchall()
        ]
        counts: dict[str, Any] = {"lead_links": lead_links}
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM lead_rounds WHERE round_id = ?", (round_id,)
            )
            counts["lead_rounds"] = max(0, cur.rowcount)
            cur = self._conn.execute(
                "UPDATE leads SET source_round_id = NULL, updated_at = ? "
                "WHERE source_round_id = ?",
                (utc_now(), round_id),
            )
            counts["leads_unlinked"] = max(0, cur.rowcount)
            self._conn.execute(
                "UPDATE lead_attempts SET round_id = NULL WHERE round_id = ?",
                (round_id,),
            )
            cur = self._conn.execute(
                """
                UPDATE leads SET matched_platform = NULL, matched_user_id = NULL,
                    matched_round_id = NULL, matched_at = NULL, match_confidence = NULL
                WHERE matched_round_id = ?
                """,
                (round_id,),
            )
            counts["leads_unmatched"] = max(0, cur.rowcount)
            for table in ("creator_rounds", "note_hits", "jobs", "api_calls", "round_keywords"):
                cur = self._conn.execute(f"DELETE FROM {table} WHERE round_id = ?", (round_id,))
                counts[table] = max(0, cur.rowcount)
            if self._has_fts:
                self._conn.execute(
                    "DELETE FROM creator_search WHERE round_id = ?", (str(round_id),)
                )
            self._conn.execute(
                "DELETE FROM round_cost_totals WHERE round_id = ?", (round_id,)
            )
            self._conn.execute(
                "DELETE FROM job_cost_totals WHERE round_id = ?", (round_id,)
            )
            cur = self._conn.execute("DELETE FROM rounds WHERE id = ?", (round_id,))
            counts["rounds"] = max(0, cur.rowcount)
            cur = self._conn.execute(
                """
                DELETE FROM creators
                WHERE NOT EXISTS (
                    SELECT 1 FROM creator_rounds cr
                    WHERE cr.platform = creators.platform AND cr.user_id = creators.user_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM leads l
                    WHERE l.converted_platform = creators.platform
                      AND l.converted_user_id = creators.user_id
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
                    WHERE er.creator_platform = creators.platform AND er.creator_user_id = creators.user_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM email_creator_state es
                    WHERE es.platform = creators.platform AND es.user_id = creators.user_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM email_campaign_skips sk
                    WHERE sk.creator_platform = creators.platform AND sk.creator_user_id = creators.user_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM backfill_attempts ba
                    WHERE ba.platform = creators.platform AND ba.user_id = creators.user_id
                )
                """
            )
            counts["orphan_creators"] = max(0, cur.rowcount)
            cur = self._conn.execute(
                """
                DELETE FROM notes
                WHERE NOT EXISTS (
                    SELECT 1 FROM note_hits nh
                    WHERE nh.platform = notes.platform AND nh.note_id = notes.note_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM creator_rounds cr
                    WHERE cr.platform = notes.platform AND cr.top_note_id = notes.note_id
                )
                """
            )
            counts["orphan_notes"] = max(0, cur.rowcount)
        log_files = list((self.root / "logs").glob(f"round_{round_id}_*.log"))
        trash = self.root / "trash" / f"round_{round_id}_{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        moved_files = 0
        for path in [*raw_files, *log_files]:
            try:
                path = Path(path)
                if not path.exists():
                    continue
                trash.mkdir(parents=True, exist_ok=True)
                target = trash / path.name
                if target.exists():
                    target = trash / f"{path.stem}-{moved_files}{path.suffix}"
                shutil.move(str(path), str(target))
                moved_files += 1
            except OSError:
                pass
        counts["raw_files"] = len(raw_files)
        counts["log_files"] = len(log_files)
        counts["trashed_files"] = moved_files
        counts["trash_dir"] = str(trash) if moved_files else ""
        return {"id": round_id, "name": row["name"], **counts}

    def update_round(self, round_id: int, **fields: Any) -> None:
        updates = {key: value for key, value in fields.items() if key in ROUND_FIELDS}
        if not updates:
            return
        sets = ", ".join(f"{key} = ?" for key in updates)
        with self._write():
            self._conn.execute(f"UPDATE rounds SET {sets} WHERE id = ?", [*updates.values(), round_id])

    def round_author_stats(
        self, round_id: int, run_id: int | None = None
    ) -> list[dict[str, Any]]:
        conditions = [
            "nh.round_id = ?",
            "n.author_id IS NOT NULL",
            "n.author_id != ''",
        ]
        params: list[Any] = [round_id]
        effective_run = self._effective_run_id(round_id, run_id)
        if effective_run is not None:
            conditions.append("nh.last_run_id = ?")
            params.append(effective_run)
        rows = self._conn.execute(
            f"""
            SELECT nh.keyword, nh.page, n.*, c.profile_url AS profile_url,
                   c.verify_info AS creator_verify_info
            FROM note_hits nh
            JOIN notes n ON n.platform = nh.platform AND n.note_id = nh.note_id
            LEFT JOIN creators c ON c.platform = n.platform AND c.user_id = n.author_id
            WHERE {' AND '.join(conditions)}
            """,
            params,
        ).fetchall()

        stats: dict[tuple[str, str], dict[str, Any]] = {}
        seen: set[tuple[str, str, str]] = set()
        for row in rows:
            user_id = row["author_id"]
            note_id = row["note_id"]
            key = (row["platform"], user_id)
            entry = stats.setdefault(
                key,
                {
                    "platform": row["platform"],
                    "user_id": user_id,
                    "profile_url": row["profile_url"] or "",
                    "verify_info": row["creator_verify_info"] or "",
                    "sample_notes": 0,
                    "sample_likes": 0,
                    "sample_collected": 0,
                    "sample_comments": 0,
                    "sample_interactions": 0,
                    "keywords": [],
                    "hashtags": [],
                    "top_note_id": None,
                    "top_note_liked": -1,
                },
            )
            if row["keyword"] not in entry["keywords"]:
                entry["keywords"].append(row["keyword"])
            seen_key = (row["platform"], user_id, note_id)
            if seen_key in seen:
                continue
            seen.add(seen_key)
            liked = int(row["liked"] or 0)
            collected = int(row["collected"] or 0)
            comments = int(row["comments"] or 0)
            shares = int(row["shares"] or 0)
            entry["sample_notes"] += 1
            entry["sample_likes"] += liked
            entry["sample_collected"] += collected
            entry["sample_comments"] += comments
            entry["sample_interactions"] += liked + collected + comments + shares
            if liked > entry["top_note_liked"]:
                entry["top_note_liked"] = liked
                entry["top_note_id"] = note_id
            try:
                hashtags = json.loads(row["hashtags"] or "[]")
            except (TypeError, json.JSONDecodeError):
                hashtags = []
            for tag in hashtags:
                if tag not in entry["hashtags"]:
                    entry["hashtags"].append(tag)

        result = []
        for entry in stats.values():
            entry.pop("top_note_liked", None)
            entry["keywords"].sort()
            result.append(entry)
        result.sort(key=lambda item: (-item["sample_likes"], -item["sample_notes"], item["user_id"]))
        return result

    def round_summary(self, round_id: int) -> dict[str, Any]:
        run_id = self._effective_run_id(round_id, None)
        hit_filter = "AND last_run_id = ?" if run_id is not None else ""
        nh_filter = "AND nh.last_run_id = ?" if run_id is not None else ""
        params: list[Any] = [round_id, round_id, round_id]
        if run_id is not None:
            params.append(run_id)
        params.append(round_id)
        if run_id is not None:
            params.append(run_id)
        params.extend([round_id, round_id, round_id])
        row = self._conn.execute(
            f"""
            SELECT
                (SELECT COUNT(*) FROM creator_rounds WHERE round_id = ?) AS creators,
                (SELECT COUNT(*) FROM lead_rounds WHERE round_id = ?) AS leads,
                (SELECT COUNT(*) FROM note_hits WHERE round_id = ? {hit_filter}) AS note_hits,
                (SELECT COUNT(DISTINCT note_id) FROM (
                    SELECT n.note_id FROM note_hits nh
                    JOIN notes n ON n.platform = nh.platform AND n.note_id = nh.note_id
                    WHERE nh.round_id = ? {nh_filter}
                    UNION
                    SELECT top_note_id AS note_id FROM creator_rounds
                    WHERE round_id = ? AND top_note_id IS NOT NULL
                      AND top_note_id != ''
                )) AS notes,
                COALESCE((SELECT total FROM round_cost_totals WHERE round_id = ?), 0)
                    + COALESCE((SELECT SUM(cost) FROM api_calls WHERE round_id = ?), 0) AS cost
            """,
            params,
        ).fetchone()
        return dict(row)

    def round_metrics(self, round_id: int | None) -> dict[str, int]:
        conditions = [platform_scope("cr.platform")]
        params: tuple[Any, ...] = ()
        if round_id is not None:
            conditions.append("cr.round_id = ?")
            params = (round_id,)
        where = "WHERE " + " AND ".join(conditions)
        row = self._conn.execute(
            f"""
            SELECT
                COUNT(*) AS creators,
                SUM(CASE WHEN {ENRICHMENT_SQL} = 'complete' THEN 1 ELSE 0 END) AS enriched,
                SUM(CASE WHEN cr.status = 'pending' THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN cr.status = 'adopted' THEN 1 ELSE 0 END) AS adopted
            FROM creator_rounds cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            {where}
            """,
            params,
        ).fetchone()
        return {key: int(row[key] or 0) for key in ("creators", "enriched", "pending", "adopted")}

    def all_round_metrics(self) -> dict[str, int]:
        row = self._conn.execute(
            """
            WITH latest AS (
                SELECT cr.*,
                       ROW_NUMBER() OVER (
                           PARTITION BY cr.platform, cr.user_id
                           ORDER BY cr.round_id DESC, cr.updated_at DESC
                       ) AS rn
                FROM creator_rounds cr
                JOIN rounds active_round ON active_round.id = cr.round_id
                WHERE active_round.archived_at IS NULL
                  AND {platform_scope('cr.platform')}
            )
            SELECT
                COUNT(*) AS creators,
                SUM(CASE WHEN {ENRICHMENT_SQL} = 'complete' THEN 1 ELSE 0 END) AS enriched,
                SUM(CASE WHEN cr.status = 'pending' THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN cr.status = 'adopted' THEN 1 ELSE 0 END) AS adopted
            FROM latest cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            WHERE cr.rn = 1
            """
        ).fetchone()
        return {key: int(row[key] or 0) for key in ("creators", "enriched", "pending", "adopted")}


    def create_job(self, round_id: int, created_by: int | None = None) -> int:
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO jobs (round_id, status, stage, created_by, created_at, heartbeat_at) "
                "VALUES (?, 'pending', '排队中', ?, ?, ?)",
                (round_id, created_by, now, now),
            )
        return int(cur.lastrowid)

    def reconcile_stale_jobs(self, stale_minutes: int = 30) -> list[int]:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, int(stale_minutes)))
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE status IN ('pending', 'running')"
        ).fetchall()
        stale: list[int] = []
        for row in rows:
            raw = row["heartbeat_at"] or row["started_at"] or row["created_at"]
            if row["status"] == "running" and row["pid"]:
                if process_matches(row["pid"], row["round_id"], row["id"]):
                    continue
                # A running job whose recorded process is gone is stale
                # immediately, even if its heartbeat is still recent.
            else:
                try:
                    last = datetime.fromisoformat(str(raw))
                except (TypeError, ValueError):
                    continue
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                if last >= cutoff:
                    continue
                if row["status"] == "pending" and pid_alive(row["pid"]):
                    continue
                if row["status"] == "running" and row["pid"] and process_matches(
                    row["pid"], row["round_id"], row["id"]
                ):
                    continue
            finished = utc_now()
            stage = "启动超时" if row["status"] == "pending" else "执行超时"
            error = "任务进程已失联，系统已自动标记失败"
            job_cost = self.sum_job_cost(int(row["id"]))
            round_cost = (
                self.sum_round_cost(int(row["round_id"]))
                if row["round_id"] is not None
                else 0
            )
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE jobs SET status = 'failed', stage = ?, error = ?, cost = ?, "
                    "finished_at = ?, heartbeat_at = ? WHERE id = ? "
                    "AND status IN ('pending', 'running') "
                    "AND COALESCE(heartbeat_at, started_at, created_at) = ?",
                    (stage, error, job_cost, finished, finished, row["id"], raw),
                )
                if cur.rowcount == 0:
                    continue
                if row["round_id"] is not None:
                    self._conn.execute(
                        "UPDATE rounds SET status = 'failed', finished_at = ?, error = ?, "
                        "cost_tokens = ? WHERE id = ? AND status IN ('pending', 'running')",
                        (finished, error, round_cost, row["round_id"]),
                    )
            stale.append(int(row["id"]))
        return stale

    def _round_has_live_job_process(self, round_id: int) -> bool:
        row = self._conn.execute(
            "SELECT id, pid, status FROM jobs WHERE round_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (round_id,),
        ).fetchone()
        if not row or row["status"] != "cancelled" or not row["pid"]:
            return False
        return process_matches(row["pid"], round_id, row["id"])

    def claim_job(
        self,
        round_id: int,
        max_active: int | None = None,
        stale_minutes: int = 30,
        created_by: int | None = None,
    ) -> int:
        """Atomically create a job unless the round already has an active one."""
        self.reconcile_stale_jobs(stale_minutes)
        if self._round_has_live_job_process(round_id):
            raise JobBusyError("上一任务进程仍在退出，请稍后再试")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            mode_row = self._conn.execute(
                "SELECT collection_mode FROM rounds WHERE id = ?", (round_id,)
            ).fetchone()
            target_mode = bool(
                mode_row and str(mode_row["collection_mode"]) == "target_new"
            )
            active_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) AS n FROM jobs "
                    "WHERE status IN ('pending', 'running')"
                ).fetchone()["n"]
            )
            if target_mode and active_count > 0:
                raise JobBusyError(
                    "\u76ee\u6807\u65b0\u589e\u6a21\u5f0f\u9700\u8981\u7b49\u5f85\u5176\u4ed6\u91c7\u96c6\u4efb\u52a1\u7ed3\u675f\uff0c\u4ee5\u4fdd\u8bc1\u5168\u5e93\u53bb\u91cd\u51c6\u786e"
                )
            if not target_mode:
                active_target = self._conn.execute(
                    "SELECT 1 FROM jobs j JOIN rounds r ON r.id = j.round_id "
                    "WHERE j.status IN ('pending', 'running') "
                    "AND r.collection_mode = 'target_new' LIMIT 1"
                ).fetchone()
                if active_target:
                    raise JobBusyError(
                        "\u76ee\u6807\u65b0\u589e\u4efb\u52a1\u6b63\u5728\u8fd0\u884c\uff0c\u8bf7\u7b49\u5f85\u5b83\u7ed3\u675f\u540e\u518d\u5f00\u59cb\u5176\u4ed6\u91c7\u96c6"
                    )
            if max_active is not None and max_active > 0:
                count = active_count
                if count >= max_active:
                    raise JobBusyError(
                        "\u5f53\u524d\u91c7\u96c6\u4efb\u52a1\u5df2\u8fbe\u5e76\u53d1\u4e0a\u9650\uff0c\u8bf7\u7a0d\u540e\u518d\u8bd5"
                    )
            active = self._conn.execute(
                "SELECT id FROM jobs WHERE round_id = ? AND status IN ('pending', 'running') "
                "ORDER BY id DESC LIMIT 1",
                (round_id,),
            ).fetchone()
            if active:
                raise JobBusyError(
                    "\u8be5\u8f6e\u6b21\u5df2\u6709\u4efb\u52a1\u5728\u8fd0\u884c\uff0c\u8bf7\u7b49\u5f85\u7ed3\u675f\u6216\u5148\u91cd\u7f6e\u4efb\u52a1"
                )
            now = utc_now()
            cur = self._conn.execute(
                "INSERT INTO jobs (round_id, status, stage, created_by, created_at, heartbeat_at) "
                "VALUES (?, 'pending', ?, ?, ?, ?)",
                (round_id, "\u6392\u961f\u4e2d", created_by, now, now),
            )
            self._conn.commit()
            return int(cur.lastrowid)
        except JobBusyError:
            self._conn.rollback()
            raise
        except Exception:
            self._conn.rollback()
            raise

    def update_job(self, job_id: int, **fields: Any) -> None:
        updates = {key: value for key, value in fields.items() if key in JOB_FIELDS}
        if not updates:
            return
        updates.setdefault("heartbeat_at", utc_now())
        sets = ", ".join(f"{key} = ?" for key in updates)
        with self._write():
            self._conn.execute(f"UPDATE jobs SET {sets} WHERE id = ?", [*updates.values(), job_id])

    def finish_job(
        self,
        job_id: int,
        round_id: int | None,
        *,
        status: str,
        stage: str,
        error: str | None = None,
        progress_done: int | None = None,
        cost: int | None = None,
        round_cost: int | None = None,
        finished_at: str | None = None,
    ) -> bool:
        finished = finished_at or utc_now()
        with self._write():
            cur = self._conn.execute(
                """
                UPDATE jobs SET status = ?, stage = ?, error = ?,
                    progress_done = COALESCE(?, progress_done),
                    cost = COALESCE(?, cost),
                    finished_at = ?, heartbeat_at = ?
                WHERE id = ? AND status IN ('pending', 'running')
                """,
                (
                    status,
                    stage,
                    error,
                    progress_done,
                    cost,
                    finished,
                    finished,
                    job_id,
                ),
            )
            if cur.rowcount == 0:
                return False
            if round_id is not None:
                self._conn.execute(
                    """
                    UPDATE rounds SET status = ?, finished_at = ?, error = ?,
                        cost_tokens = COALESCE(?, cost_tokens)
                    WHERE id = ? AND status IN ('pending', 'running', 'failed')
                    """,
                    (status, finished, error, round_cost, round_id),
                )
        return True

    def cancel_job(
        self, job_id: int, cancelled_by: int | None = None
    ) -> dict[str, Any] | None:
        job = self.get_job(job_id)
        if not job:
            return None
        if job["status"] not in ("pending", "running"):
            return job
        finished = utc_now()
        job_cost = self.sum_job_cost(job_id)
        round_cost = (
            self.sum_round_cost(int(job["round_id"]))
            if job["round_id"] is not None
            else 0
        )
        with self._conn:
            cur = self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', stage = '已取消', error = '任务已取消', "
                "cost = ?, cancelled_by = ?, cancelled_at = ?, finished_at = ?, heartbeat_at = ? "
                "WHERE id = ? AND status IN ('pending', 'running')",
                (job_cost, cancelled_by, finished, finished, finished, job_id),
            )
            if cur.rowcount and job["round_id"] is not None:
                self._conn.execute(
                    "UPDATE rounds SET status = 'cancelled', finished_at = ?, error = '任务已取消', "
                    "cost_tokens = ? WHERE id = ? AND status IN ('pending', 'running', 'failed')",
                    (finished, round_cost, job["round_id"]),
                )
        return self.get_job(job_id)

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def latest_job(self, round_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE round_id = ? ORDER BY id DESC LIMIT 1", (round_id,)
        ).fetchone()
        return dict(row) if row else None

    def latest_job_overall(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            f"SELECT j.* FROM jobs j JOIN rounds r ON r.id = j.round_id "
            f"WHERE {platform_scope('r.platform')} ORDER BY j.id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def jobs_for_round(self, round_id: int, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE round_id = ? ORDER BY id DESC LIMIT ?",
            (int(round_id), max(1, min(100, int(limit)))),
        ).fetchall()
        return [dict(row) for row in rows]

    def latest_jobs_by_round(self) -> dict[int, dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT j.*
            FROM jobs j
            JOIN (
                SELECT round_id, MAX(id) AS id FROM jobs GROUP BY round_id
            ) latest ON latest.id = j.id
            """
        ).fetchall()
        return {int(row["round_id"]): dict(row) for row in rows if row["round_id"] is not None}

    def latest_active_job(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            f"SELECT j.* FROM jobs j JOIN rounds r ON r.id = j.round_id "
            f"WHERE j.status IN ('pending', 'running') "
            f"AND {platform_scope('r.platform')} ORDER BY j.id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def count_active_jobs(self) -> int:
        row = self._conn.execute(
            f"SELECT COUNT(*) AS n FROM jobs j JOIN rounds r ON r.id = j.round_id "
            f"WHERE j.status IN ('pending', 'running') "
            f"AND {platform_scope('r.platform')}"
        ).fetchone()
        return int(row["n"])

    def _effective_run_id(self, round_id: int, run_id: int | None = None) -> int | None:
        if run_id is not None:
            return int(run_id)
        row = self._conn.execute(
            "SELECT latest_run_id FROM rounds WHERE id = ?", (round_id,)
        ).fetchone()
        if row and row["latest_run_id"] is not None:
            return int(row["latest_run_id"])
        return None
