# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class AnalyticsMixin:
    def lead_metrics(self, round_id: int | None = None) -> dict[str, int]:
        conditions = [platform_scope("l.platform")]
        params: list[Any] = []
        if round_id is not None:
            conditions.append(
                "EXISTS (SELECT 1 FROM lead_rounds lr "
                "WHERE lr.lead_id = l.id AND lr.round_id = ?)"
            )
            params = [round_id]
        where = "WHERE " + " AND ".join(conditions)
        rows = self._conn.execute(
            f"SELECT l.status, COUNT(*) AS n FROM leads l {where} GROUP BY l.status",
            params,
        ).fetchall()
        result = {code: 0 for code in LEAD_STATUS_CODES}
        for row in rows:
            result[normalize_lead_status(row["status"])] += int(row["n"])
        result["leads"] = sum(result.values())
        return result

    def lead_facets(self, round_id: int | None = None) -> dict[str, Any]:
        conditions = [platform_scope("l.platform")]
        params: list[Any] = []
        if round_id is not None:
            conditions.append(
                "EXISTS (SELECT 1 FROM lead_rounds lr "
                "WHERE lr.lead_id = l.id AND lr.round_id = ?)"
            )
            params = [round_id]
        where = "WHERE " + " AND ".join(conditions)

        def facet(column: str) -> list[dict[str, Any]]:
            rows = self._conn.execute(
                f"SELECT {column} AS value, COUNT(*) AS count FROM leads l {where} "
                f"GROUP BY {column} ORDER BY count DESC",
                params,
            ).fetchall()
            return [
                {"value": str(row["value"] or ""), "count": int(row["count"])}
                for row in rows
            ]

        round_conditions = [platform_scope("l.platform")]
        round_params: list[Any] = []
        if round_id is not None:
            round_conditions.append("lr.round_id = ?")
            round_params.append(round_id)
        round_where = "WHERE " + " AND ".join(round_conditions)
        round_rows = self._conn.execute(
            f"SELECT lr.round_id AS value, COUNT(DISTINCT lr.lead_id) AS count "
            f"FROM lead_rounds lr JOIN leads l ON l.id = lr.lead_id {round_where} "
            f"GROUP BY lr.round_id ORDER BY count DESC",
            round_params,
        ).fetchall()

        return {
            "platforms": facet("l.platform"),
            "statuses": facet("l.status"),
            "sources": facet("l.source"),
            "owners": facet("l.owner_user_id"),
            "rounds": [
                {"value": str(row["value"] or ""), "count": int(row["count"])}
                for row in round_rows
            ],
        }

    def lead_identity_health(self) -> dict[str, Any]:
        indexes = {
            row["name"]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'leads'"
            ).fetchall()
        }

        def duplicate_groups(column: str) -> int:
            scope = platform_scope("platform")
            row = self._conn.execute(
                f"""
                SELECT COUNT(*) AS n FROM (
                    SELECT 1 FROM leads
                    WHERE {column} IS NOT NULL AND {column} <> ''
                      AND status NOT IN ('duplicate', 'discarded')
                      AND {scope}
                    GROUP BY platform, {column}
                    HAVING COUNT(*) > 1
                )
                """
            ).fetchone()
            return int(row["n"] or 0)

        return {
            "account_index": "uq_leads_identity_account" in indexes,
            "handle_index": "uq_leads_identity_handle" in indexes,
            "profile_index": "uq_leads_identity_profile" in indexes,
            "duplicate_account_groups": duplicate_groups("account_id"),
            "duplicate_handle_groups": duplicate_groups("platform_handle"),
            "duplicate_profile_groups": duplicate_groups("profile_url"),
        }

    def counts(self) -> dict[str, int]:
        def count(table: str, column: str = "platform") -> int:
            return int(
                self._conn.execute(
                    f"SELECT COUNT(*) AS n FROM {table} WHERE {platform_scope(column)}"
                ).fetchone()["n"]
            )

        return {
            "rounds": count("rounds"),
            "keywords": int(
                self._conn.execute("SELECT COUNT(*) AS n FROM keywords").fetchone()["n"]
            ),
            "notes": count("notes"),
            "creators": count("creators"),
            "creator_rounds": count("creator_rounds"),
            "leads": count("leads"),
        }

    def dashboard_breakdown(
        self, round_id: int | None = None, stale_days: int = 7
    ) -> dict[str, Any]:
        if round_id is None:
            from_sql = """
            FROM (
                SELECT cr.*,
                       ROW_NUMBER() OVER (
                           PARTITION BY cr.platform, cr.user_id
                           ORDER BY cr.round_id DESC, cr.updated_at DESC
                       ) AS rn
                FROM creator_rounds cr
                JOIN rounds active_round ON active_round.id = cr.round_id
                WHERE active_round.archived_at IS NULL
            ) cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            """
            where = f"cr.rn = 1 AND {platform_scope('cr.platform')}"
            params: tuple[Any, ...] = ()
            status_sql = "cr.status"
        else:
            from_sql = """
            FROM creator_rounds cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            """
            where = f"cr.round_id = ? AND {platform_scope('cr.platform')}"
            params = (round_id,)
            status_sql = "cr.status"
        rows = self._conn.execute(
            f"""
            SELECT {status_sql} AS status_value,
                   {TIER_SQL} AS label_value,
                   COUNT(*) AS n,
                   SUM(CASE WHEN {ENRICHMENT_SQL} = 'complete' THEN 1 ELSE 0 END) AS enriched
            {from_sql}
            WHERE {where}
            GROUP BY status_value, label_value
            """,
            params,
        ).fetchall()
        metrics = {"creators": 0, "enriched": 0, "pending": 0, "adopted": 0}
        status_counts: dict[str, int] = {}
        tier_counts = {label: 0 for label in TIER_LABELS}
        tier_counts["未补全"] = 0
        for row in rows:
            count = int(row["n"] or 0)
            metrics["creators"] += count
            metrics["enriched"] += int(row["enriched"] or 0)
            status = str(row["status_value"] or "")
            status_counts[status] = status_counts.get(status, 0) + count
            if status == "pending":
                metrics["pending"] += count
            elif status == "adopted":
                metrics["adopted"] += count
            label = str(row["label_value"] or "未补全")
            tier_counts[label] = tier_counts.get(label, 0) + count

        cooperation_rows = self._conn.execute(
            f"""
            SELECT c.cooperation_status AS cooperation_status_value,
                   COUNT(*) AS n
            {from_sql}
            WHERE {where}
            GROUP BY c.cooperation_status
            """,
            params,
        ).fetchall()
        cooperation_counts = {
            str(row["cooperation_status_value"] or "none"): int(row["n"] or 0)
            for row in cooperation_rows
        }
        days = max(1, min(365, int(stale_days)))
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat(timespec="milliseconds")
        placeholders = ",".join("?" * len(COOPERATION_OPEN_CODES))
        stale_row = self._conn.execute(
            f"""
            SELECT COUNT(*) AS n
            {from_sql}
            WHERE {where}
              AND c.cooperation_status IN ({placeholders})
              AND c.cooperation_updated_at IS NOT NULL
              AND c.cooperation_updated_at < ?
            """,
            [*params, *COOPERATION_OPEN_CODES, cutoff],
        ).fetchone()
        case_stats = self._conn.execute(
            f"""
            WITH scoped AS (
                SELECT DISTINCT cr.platform, cr.user_id
                {from_sql}
                WHERE {where}
            )
            SELECT COUNT(cc.id) AS total_cases,
                   COALESCE(SUM(CASE WHEN cc.status = 'completed' THEN 1 ELSE 0 END), 0)
                       AS completed_cases,
                   (
                       SELECT COUNT(*) FROM (
                           SELECT s.platform, s.user_id, COUNT(*) AS n
                           FROM cooperation_cases cc2
                           JOIN scoped s
                             ON s.platform = cc2.platform AND s.user_id = cc2.user_id
                           GROUP BY s.platform, s.user_id
                           HAVING n > 1
                       )
                   ) AS repeat_creators
            FROM cooperation_cases cc
            JOIN scoped s ON s.platform = cc.platform AND s.user_id = cc.user_id
            """,
            params,
        ).fetchone()
        cooperation_metrics = {
            "enrolled": sum(
                count
                for status, count in cooperation_counts.items()
                if status != "none"
            ),
            "open": sum(
                cooperation_counts.get(code, 0)
                for code in COOPERATION_OPEN_CODES
            ),
            "stale": int(stale_row["n"] or 0),
            "cooperating": cooperation_counts.get("cooperating", 0),
            "completed": cooperation_counts.get("completed", 0),
            "declined": cooperation_counts.get("declined", 0),
            "cancelled": cooperation_counts.get("cancelled", 0),
            "total_cases": int(case_stats["total_cases"] or 0) if case_stats else 0,
            "completed_cases": int(case_stats["completed_cases"] or 0) if case_stats else 0,
            "repeat_creators": int(case_stats["repeat_creators"] or 0) if case_stats else 0,
        }
        return {
            "metrics": metrics,
            "status_counts": status_counts,
            "tier_counts": tier_counts,
            "cooperation_counts": cooperation_counts,
            "cooperation_metrics": cooperation_metrics,
            "cooperation_stale_days": days,
        }

    def action_queue(
        self,
        *,
        actor_id: int,
        is_admin: bool,
        round_id: int | None,
        scope: str = "all",
        sort: str = "potential",
        limit: int = 6,
        include_others: bool = False,
    ) -> dict[str, Any]:
        if round_id is None:
            from_sql = """
            FROM (
                SELECT cr.*,
                       ROW_NUMBER() OVER (
                           PARTITION BY cr.platform, cr.user_id
                           ORDER BY cr.round_id DESC, cr.updated_at DESC
                       ) AS rn
                FROM creator_rounds cr
                JOIN rounds active_round ON active_round.id = cr.round_id
                WHERE active_round.archived_at IS NULL
            ) cr
            JOIN rounds r ON r.id = cr.round_id
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            LEFT JOIN users u ON u.id = c.follow_up_user_id
            """
            base_where = f"cr.rn = 1 AND {platform_scope('cr.platform')}"
        else:
            from_sql = """
            FROM creator_rounds cr
            JOIN rounds r ON r.id = cr.round_id
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            LEFT JOIN users u ON u.id = c.follow_up_user_id
            """
            base_where = f"cr.round_id = {int(round_id)} AND {platform_scope('cr.platform')}"
        if is_admin and include_others:
            pending_visible = "cr.status = 'pending'"
        else:
            pending_visible = (
                "(cr.status = 'pending' AND "
                f"(c.follow_up_user_id IS NULL OR c.follow_up_user_id = {int(actor_id)}))"
            )
        unclaimed = "(c.follow_up_user_id IS NULL AND cr.status IN ('pending', 'shortlisted'))"
        scope_condition = {
            "all": f"(({pending_visible}) OR ({unclaimed}))",
            "pending": pending_visible,
            "unclaimed": unclaimed,
        }.get(scope, f"(({pending_visible}) OR ({unclaimed}))")

        counts_row = self._conn.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN {pending_visible} THEN 1 ELSE 0 END), 0) AS pending,
                COALESCE(SUM(CASE WHEN {unclaimed} THEN 1 ELSE 0 END), 0) AS unclaimed,
                COALESCE(SUM(CASE WHEN ({pending_visible}) OR ({unclaimed}) THEN 1 ELSE 0 END), 0) AS all_count
            {from_sql}
            WHERE {base_where}
            """
        ).fetchone()
        if sort == "ratio":
            order = (
                "CASE WHEN c.fans > 0 "
                "THEN CAST(cr.sample_interactions AS REAL) / c.fans ELSE 0 END DESC, "
                "cr.updated_at DESC, cr.user_id ASC"
            )
        elif sort == "potential":
            order = (
                "CASE WHEN cr.sample_notes > 0 "
                "THEN CAST(cr.sample_interactions AS REAL) / cr.sample_notes ELSE 0 END DESC, "
                "cr.updated_at DESC, cr.user_id ASC"
            )
        else:
            order = "cr.updated_at DESC, cr.user_id ASC"
        rows = self._conn.execute(
            f"""
            SELECT cr.round_id, cr.platform, cr.user_id, cr.status,
                   c.follow_up_user_id AS owner_user_id,
                   cr.sample_notes, cr.sample_interactions, cr.match_direction, cr.source_keywords,
                   cr.updated_at, cr.tier_label, c.nickname, c.avatar, c.fans, c.interaction,
                   r.name AS round_name, COALESCE(u.username, '') AS owner_username,
                   {TIER_SQL} AS derived_tier
            {from_sql}
            WHERE {base_where} AND ({scope_condition})
            ORDER BY {order}
            LIMIT ?
            """,
            (max(1, min(20, int(limit))),),
        ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "counts": {
                "all": int(counts_row["all_count"] or 0),
                "pending": int(counts_row["pending"] or 0),
                "unclaimed": int(counts_row["unclaimed"] or 0),
            },
        }

    def activity_calendar(
        self,
        days: int = 365,
        tz_offset: int = 480,
        round_id: int | None = None,
    ) -> dict[str, Any]:
        days = max(30, min(730, int(days)))
        tz_offset = max(-720, min(840, int(tz_offset)))
        end = (datetime.now(timezone.utc) + timedelta(minutes=tz_offset)).date()
        start = end - timedelta(days=days - 1)
        modifier = f"{tz_offset:+d} minutes"
        cutoff = f"-{days + 5} days"
        collected_from = (
            "creator_rounds cr JOIN creators ON creators.platform = cr.platform "
            "AND creators.user_id = cr.user_id"
            if round_id is not None
            else "creators"
        )
        collected_timestamp = (
            "COALESCE(NULLIF(cr.created_at, ''), cr.updated_at, creators.created_at)"
            if round_id is not None
            else "creators.created_at"
        )
        collected_round = "AND cr.round_id = ?" if round_id is not None else ""
        collected_platform = (
            platform_scope("cr.platform")
            if round_id is not None
            else platform_scope("creators.platform")
        )
        collected_params: list[Any] = [modifier, cutoff]
        if round_id is not None:
            collected_params.append(int(round_id))
        collected_rows = self._conn.execute(
            f"""
            SELECT date(datetime(substr({collected_timestamp}, 1, 19), ?)) AS day,
                   COUNT(*) AS n
            FROM {collected_from}
            WHERE {collected_timestamp} IS NOT NULL AND {collected_timestamp} <> ''
              AND substr({collected_timestamp}, 1, 19) >= datetime('now', ?)
              AND {collected_platform}
              {collected_round}
            GROUP BY day
            """,
            collected_params,
        ).fetchall()
        processed_round = ""
        processed_params: list[Any] = [modifier, cutoff]
        if round_id is not None:
            processed_round = (
                "AND ((action = 'creator.review_updated' AND target LIKE ?) "
                "OR (action = 'creator.review_bulk_updated' AND target = ?))"
            )
            processed_params.extend([f"{int(round_id)}:%", str(int(round_id))])
        processed_rows = self._conn.execute(
            f"""
            SELECT date(datetime(substr(ts, 1, 19), ?)) AS day,
                   SUM(CASE
                       WHEN action = 'creator.review_updated' THEN 1
                       WHEN action = 'creator.review_bulk_updated' THEN
                           COALESCE(CAST(json_extract(details, '$.changed') AS INTEGER), 0)
                       ELSE 0
                   END) AS n
            FROM audit_log
            WHERE action IN ('creator.review_updated', 'creator.review_bulk_updated')
              AND substr(ts, 1, 19) >= datetime('now', ?)
              AND datetime(ts) > COALESCE(
                  (
                      SELECT datetime(MAX(ts)) FROM audit_log
                      WHERE action = 'data.review_reset'
                  ),
                  '0001-01-01'
              )
              {processed_round}
            GROUP BY day
            """,
            processed_params,
        ).fetchall()
        collected = {
            str(row["day"]): int(row["n"] or 0)
            for row in collected_rows
            if row["day"]
        }
        processed = {
            str(row["day"]): int(row["n"] or 0)
            for row in processed_rows
            if row["day"]
        }
        items: list[dict[str, Any]] = []
        for offset in range(days):
            day = start + timedelta(days=offset)
            key = day.isoformat()
            items.append(
                {
                    "date": key,
                    "collected": collected.get(key, 0),
                    "processed": processed.get(key, 0),
                }
            )
        return {
            "days": days,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "items": items,
            "totals": {
                "collected": sum(item["collected"] for item in items),
                "processed": sum(item["processed"] for item in items),
            },
        }

    def all_status_counts(self) -> dict[str, int]:
        scope = platform_scope("cr.platform")
        rows = self._conn.execute(
            f"""
            WITH latest AS (
                SELECT cr.status,
                       ROW_NUMBER() OVER (
                           PARTITION BY cr.platform, cr.user_id
                           ORDER BY cr.round_id DESC, cr.updated_at DESC
                       ) AS rn
                FROM creator_rounds cr
                JOIN rounds active_round ON active_round.id = cr.round_id
                WHERE active_round.archived_at IS NULL
                  AND {scope}
            )
            SELECT status, COUNT(*) AS n FROM latest WHERE rn = 1 GROUP BY status
            """
        ).fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    def all_tier_counts(self) -> dict[str, int]:
        rows = self._conn.execute(
            f"""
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
            SELECT {TIER_SQL} AS label, COUNT(*) AS n
            FROM latest cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            WHERE cr.rn = 1
            GROUP BY label
            """
        ).fetchall()
        result = {label: 0 for label in TIER_LABELS}
        result["未补全"] = 0
        for row in rows:
            result[row["label"]] = result.get(row["label"], 0) + int(row["n"])
        return result

    def status_counts(self, round_id: int | None) -> dict[str, int]:
        conditions = [platform_scope("platform")]
        params: tuple[Any, ...] = ()
        if round_id is not None:
            conditions.append("round_id = ?")
            params = (round_id,)
        rows = self._conn.execute(
            f"SELECT status, COUNT(*) AS n FROM creator_rounds "
            f"WHERE {' AND '.join(conditions)} GROUP BY status",
            params,
        ).fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    def tier_counts(self, round_id: int | None) -> dict[str, int]:
        conditions = [platform_scope("cr.platform")]
        params: tuple[Any, ...] = ()
        if round_id is not None:
            conditions.append("cr.round_id = ?")
            params = (round_id,)
        rows = self._conn.execute(
            f"""
            SELECT {TIER_SQL} AS label, COUNT(*) AS n
            FROM creator_rounds cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            WHERE {' AND '.join(conditions)}
            GROUP BY label
            """,
            params,
        ).fetchall()
        result = {label: 0 for label in TIER_LABELS}
        result["未补全"] = 0
        for row in rows:
            result[row["label"]] = result.get(row["label"], 0) + int(row["n"])
        return result
