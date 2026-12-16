# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class LeadConflictError(RuntimeError):
    """A lead changed after it was loaded."""


LEAD_SELECT_SQL = """
SELECT l.id, l.platform, l.nickname, l.account_id, l.platform_handle,
       l.identity_status, l.identity_confidence, l.identity_provider,
       l.identity_checked_at, l.identity_note,
       l.profile_url, l.raw_title,
       l.source, l.source_round_id, l.owner_user_id, l.status, l.legacy_user_id,
       l.created_by, l.created_at, l.updated_at,
       l.converted_platform, l.converted_user_id, l.converted_at,
       l.matched_platform, l.matched_user_id, l.matched_round_id, l.matched_at,
       l.match_confidence,
       u.username AS owner_username,
       COALESCE(
           r.name,
           (SELECT r2.name FROM lead_rounds lr2
            JOIN rounds r2 ON r2.id = lr2.round_id
            WHERE lr2.lead_id = l.id ORDER BY lr2.round_id DESC LIMIT 1)
       ) AS source_round_name,
       mr.name AS matched_round_name
"""


class LeadsMixin:
    def lead_link_count(self, round_id: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM lead_rounds WHERE round_id = ?", (round_id,)
        ).fetchone()
        return int(row["n"] or 0)

    def backfill_candidates(
        self,
        platform: str,
        limit: int = 20,
        retry_days: int = 7,
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT cr.platform, cr.user_id, MIN(cr.round_id) AS round_id,
                   c.nickname, c.raw_json, c.fans, c.fetched_at
            FROM creator_rounds cr
            JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            WHERE cr.platform = ?
              AND cr.status = 'pending'
              AND c.user_id LIKE 'import:%'
              AND (c.fans IS NULL OR c.fetched_at IS NULL OR c.fetched_at = '')
              AND NOT EXISTS (
                  SELECT 1 FROM backfill_attempts ba
                  WHERE ba.platform = cr.platform AND ba.user_id = cr.user_id
                    AND ba.status = 'matched'
              )
              AND NOT EXISTS (
                  SELECT 1 FROM backfill_attempts ba
                  WHERE ba.platform = cr.platform AND ba.user_id = cr.user_id
                    AND ba.status = 'no_match'
                    AND substr(ba.attempted_at, 1, 23) >=
                        strftime('%Y-%m-%dT%H:%M:%f', 'now', ?)
              )
            GROUP BY cr.platform, cr.user_id
            ORDER BY round_id, cr.user_id
            LIMIT ?
            """,
            (platform, f"-{max(0, retry_days)} days", max(1, limit)),
        ).fetchall()
        return [dict(row) for row in rows]

    def record_backfill_attempt(
        self,
        platform: str,
        user_id: str,
        status: str,
        query: str = "",
        matched_user_id: str = "",
        error: str = "",
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO backfill_attempts
                (platform, user_id, status, query, matched_user_id, error, attempted_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform, user_id) DO UPDATE SET
                    status = excluded.status,
                    query = excluded.query,
                    matched_user_id = excluded.matched_user_id,
                    error = excluded.error,
                    attempted_at = excluded.attempted_at
                """,
                (platform, user_id, status, query, matched_user_id, error, utc_now()),
            )

    def _lead_filter_sql(
        self,
        round_id: int | None = None,
        platform: str | None = None,
        search: str | None = None,
        statuses: Iterable[str] | None = None,
        sources: Iterable[str] | None = None,
        owner: str | None = None,
    ) -> tuple[str, list[Any]]:
        conditions: list[str] = ["1 = 1", platform_scope("l.platform")]
        params: list[Any] = []
        if round_id is not None:
            conditions.append(
                "EXISTS (SELECT 1 FROM lead_rounds lr "
                "WHERE lr.lead_id = l.id AND lr.round_id = ?)"
            )
            params.append(round_id)
        if platform:
            if is_visible_platform(platform):
                conditions.append("l.platform = ?")
                params.append(platform)
            else:
                conditions.append("1 = 0")
        if search and search.strip():
            escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{escaped}%"
            conditions.append(
                "(l.nickname LIKE ? ESCAPE '\\' OR l.raw_title LIKE ? ESCAPE '\\' "
                "OR l.account_id LIKE ? ESCAPE '\\' OR l.platform_handle LIKE ? ESCAPE '\\' "
                "OR l.profile_url LIKE ? ESCAPE '\\' "
                "OR l.legacy_user_id LIKE ? ESCAPE '\\')"
            )
            params.extend([like] * 6)
        status_values = [
            normalize_lead_status(value, default="")
            for value in (statuses or [])
            if value
        ]
        status_values = [value for value in status_values if value in LEAD_STATUS_CODES]
        if status_values:
            conditions.append(f"l.status IN ({','.join('?' * len(status_values))})")
            params.extend(status_values)
        source_values = [
            normalize_lead_source(value, default="")
            for value in (sources or [])
            if value
        ]
        source_values = [value for value in source_values if value]
        if source_values:
            conditions.append(f"l.source IN ({','.join('?' * len(source_values))})")
            params.extend(source_values)
        if owner:
            if owner == "unassigned":
                conditions.append("l.owner_user_id IS NULL")
            elif owner.isdigit():
                conditions.append("l.owner_user_id = ?")
                params.append(int(owner))
        return " AND ".join(conditions), params

    def query_leads(
        self,
        round_id: int | None = None,
        platform: str | None = None,
        search: str | None = None,
        statuses: Iterable[str] | None = None,
        sources: Iterable[str] | None = None,
        owner: str | None = None,
        sort: str = "updated_at",
        order: str = "desc",
        page: int = 1,
        page_size: int = 50,
        include_count: bool = True,
    ) -> dict[str, Any]:
        where, params = self._lead_filter_sql(
            round_id=round_id,
            platform=platform,
            search=search,
            statuses=statuses,
            sources=sources,
            owner=owner,
        )
        sort_map = {
            "updated_at": "l.updated_at",
            "created_at": "l.created_at",
            "nickname": "l.nickname",
            "status": "l.status",
        }
        sort_sql = sort_map.get(sort, sort_map["updated_at"])
        direction = "ASC" if str(order).lower() == "asc" else "DESC"
        page = max(1, int(page))
        page_size = max(1, min(200, int(page_size)))
        offset = (page - 1) * page_size
        total = (
            int(
                self._conn.execute(
                    f"SELECT COUNT(*) AS n {LEAD_FROM_SQL} WHERE {where}", params
                ).fetchone()["n"]
                or 0
            )
            if include_count
            else offset + page_size
        )
        rows = self._conn.execute(
            f"{LEAD_SELECT_SQL} {LEAD_FROM_SQL} WHERE {where} "
            f"ORDER BY {sort_sql} {direction}, l.id DESC "
            "LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
        return {
            "items": [dict(row) for row in rows],
            "total": int(total),
            "page": page,
            "page_size": page_size,
        }

    def iter_lead_export(
        self,
        round_id: int | None = None,
        platform: str | None = None,
        search: str | None = None,
        statuses: Iterable[str] | None = None,
        sources: Iterable[str] | None = None,
        owner: str | None = None,
        sort: str = "updated_at",
        order: str = "desc",
        page_size: int = 200,
    ) -> Iterable[dict[str, Any]]:
        where, params = self._lead_filter_sql(
            round_id=round_id,
            platform=platform,
            search=search,
            statuses=statuses,
            sources=sources,
            owner=owner,
        )
        sort_map = {
            "updated_at": "updated_at",
            "created_at": "created_at",
            "nickname": "nickname",
            "status": "status",
        }
        sort_sql = sort_map.get(sort, sort_map["updated_at"])
        direction = "ASC" if str(order).lower() == "asc" else "DESC"
        page_size = max(1, min(200, int(page_size)))
        select_sql = f"{LEAD_SELECT_SQL} {LEAD_FROM_SQL} WHERE {where}"
        table = f"_codata_lead_export_{uuid.uuid4().hex}"
        self._conn.execute(
            f'CREATE TEMP TABLE "{table}" AS '
            f"SELECT ROW_NUMBER() OVER ("
            f"ORDER BY {sort_sql} {direction}, id DESC"
            f") AS __seq, * "
            f"FROM ({select_sql}) AS exported",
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

    def get_lead(self, lead_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            f"""
            SELECT l.*, u.username AS owner_username, r.name AS source_round_name,
                   mr.name AS matched_round_name
            {LEAD_FROM_SQL} WHERE l.id = ?
            """,
            (lead_id,),
        ).fetchone()
        return dict(row) if row else None

    def lead_rounds(self, lead_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT lr.*, r.name AS round_name
            FROM lead_rounds lr
            LEFT JOIN rounds r ON r.id = lr.round_id
            WHERE lr.lead_id = ?
            ORDER BY lr.round_id DESC
            """,
            (lead_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def lead_attempts(self, lead_id: int, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM lead_attempts WHERE lead_id = ? ORDER BY id DESC LIMIT ?",
            (lead_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def normalize_lead_identities(self) -> int:
        rows = self._conn.execute(
            "SELECT id, platform, account_id, platform_handle, profile_url FROM leads"
        ).fetchall()
        updates: list[tuple[str, str, str, int]] = []
        for row in rows:
            platform = str(row["platform"] or "xhs")
            account, profile = normalize_identity(
                platform, row["account_id"], row["profile_url"]
            )
            handle = normalize_account_id(platform, row["platform_handle"] or "")
            if (
                account != (row["account_id"] or "")
                or handle != (row["platform_handle"] or "")
                or profile != (row["profile_url"] or "")
            ):
                updates.append((account, handle, profile, int(row["id"])))
        applied = 0
        if updates:
            with self.transaction():
                for account, handle, profile, lead_id in updates:
                    try:
                        self._conn.execute(
                            "UPDATE leads SET account_id = ?, platform_handle = ?, "
                            "profile_url = ? WHERE id = ?",
                            (account, handle, profile, lead_id),
                        )
                        applied += 1
                    except sqlite3.IntegrityError:
                        continue
        return applied

    def try_create_lead_unique_indexes(self) -> dict[str, bool]:
        result: dict[str, bool] = {}
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(leads)").fetchall()
        }
        statements = {
            "account": (
                "CREATE UNIQUE INDEX uq_leads_identity_account "
                "ON leads (platform, account_id) "
                "WHERE account_id IS NOT NULL AND account_id <> '' "
                "AND status NOT IN ('duplicate', 'discarded')",
                "account_id",
            ),
            "handle": (
                "CREATE UNIQUE INDEX uq_leads_identity_handle "
                "ON leads (platform, platform_handle) "
                "WHERE platform_handle IS NOT NULL AND platform_handle <> '' "
                "AND status NOT IN ('duplicate', 'discarded')",
                "platform_handle",
            ),
            "profile": (
                "CREATE UNIQUE INDEX uq_leads_identity_profile "
                "ON leads (platform, profile_url) "
                "WHERE profile_url IS NOT NULL AND profile_url <> '' "
                "AND status NOT IN ('duplicate', 'discarded')",
                "profile_url",
            ),
        }
        for key, (sql, column) in statements.items():
            if column not in columns:
                result[key] = False
                continue
            name = f"uq_leads_identity_{key}"
            existing = self._conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
                (name,),
            ).fetchone()
            existing_sql = str(existing["sql"] or "") if existing else ""
            if existing_sql and "status NOT IN" in existing_sql:
                result[key] = True
                continue
            duplicate = self._conn.execute(
                f"SELECT 1 FROM leads WHERE {column} IS NOT NULL AND {column} <> '' "
                "AND status NOT IN ('duplicate', 'discarded') "
                f"GROUP BY platform, {column} HAVING COUNT(*) > 1 LIMIT 1"
            ).fetchone()
            if duplicate:
                result[key] = False
                continue
            try:
                if existing_sql:
                    self._conn.execute(f"DROP INDEX IF EXISTS {name}")
                self._conn.execute(sql)
                self._conn.commit()
                result[key] = True
            except (sqlite3.IntegrityError, sqlite3.OperationalError):
                self._conn.rollback()
                result[key] = False
        return result

    def find_lead_by_identity(
        self,
        platform: str,
        account_id: str = "",
        profile_url: str = "",
        *,
        platform_handle: str = "",
        exclude_id: int | None = None,
    ) -> dict[str, Any] | None:
        account, profile = normalize_identity(platform, account_id, profile_url)
        handle = normalize_account_id(
            str(platform or "xhs").strip().lower(), platform_handle
        )
        if not account and not profile and not handle:
            return None
        conditions = ["platform = ?"]
        params: list[Any] = [str(platform or "xhs").strip().lower()]
        identity: list[str] = []
        if account:
            identity.append("account_id = ?")
            params.append(account)
        if handle:
            identity.append("platform_handle = ?")
            params.append(handle)
        if profile:
            identity.append("profile_url = ?")
            params.append(profile)
        conditions.append(f"({' OR '.join(identity)})")
        if exclude_id is not None:
            conditions.append("id <> ?")
            params.append(int(exclude_id))
        row = self._conn.execute(
            f"""
            SELECT * FROM leads WHERE {' AND '.join(conditions)}
            ORDER BY CASE status
                WHEN 'converted' THEN 0
                WHEN 'verifying' THEN 1
                WHEN 'unverified' THEN 2
                WHEN 'duplicate' THEN 3
                ELSE 4
            END, id
            LIMIT 1
            """,
            params,
        ).fetchone()
        return dict(row) if row else None

    def create_lead(
        self,
        *,
        platform: str,
        nickname: str = "",
        account_id: str = "",
        platform_handle: str = "",
        profile_url: str = "",
        raw_title: str = "",
        source: str = DEFAULT_LEAD_SOURCE,
        source_round_id: int | None = None,
        owner_user_id: int | None = None,
        raw_json: Any = None,
        created_by: int | None = None,
        legacy_user_id: str = "",
        status: str = DEFAULT_LEAD_STATUS,
        source_keywords: str = "[]",
        data_round: str = "",
    ) -> int:
        lead_id, _, _ = self.create_lead_dedup(
            platform=platform,
            nickname=nickname,
            account_id=account_id,
            platform_handle=platform_handle,
            profile_url=profile_url,
            raw_title=raw_title,
            source=source,
            source_round_id=source_round_id,
            owner_user_id=owner_user_id,
            raw_json=raw_json,
            created_by=created_by,
            legacy_user_id=legacy_user_id,
            status=status,
            source_keywords=source_keywords,
            data_round=data_round,
        )
        return lead_id

    def create_lead_dedup(
        self,
        *,
        platform: str,
        nickname: str = "",
        account_id: str = "",
        platform_handle: str = "",
        profile_url: str = "",
        raw_title: str = "",
        source: str = DEFAULT_LEAD_SOURCE,
        source_round_id: int | None = None,
        owner_user_id: int | None = None,
        raw_json: Any = None,
        created_by: int | None = None,
        legacy_user_id: str = "",
        status: str = DEFAULT_LEAD_STATUS,
        source_keywords: str = "[]",
        data_round: str = "",
    ) -> tuple[int, bool, bool]:
        code = str(platform or "xhs").strip().lower()
        account, profile = normalize_identity(code, account_id, profile_url)
        handle = normalize_account_id(code, platform_handle)
        existing = self.find_lead_by_identity(
            code, account, profile, platform_handle=handle
        )
        if existing:
            lead_id = int(existing["id"])
            if normalize_lead_status(existing.get("status")) in ("discarded", "duplicate"):
                now = utc_now()
                raw_provided = raw_json not in (None, "", {})
                raw_text = (
                    raw_json
                    if isinstance(raw_json, str)
                    else json.dumps(raw_json or {}, ensure_ascii=False)
                )
                round_id = (
                    source_round_id
                    if source_round_id is not None
                    else existing.get("source_round_id")
                )
                try:
                    with self._conn:
                        self._conn.execute(
                            """
                            UPDATE leads SET nickname = ?, account_id = ?, platform_handle = ?,
                                profile_url = ?, raw_title = ?, source = ?, source_round_id = ?,
                                owner_user_id = ?, status = 'unverified', legacy_user_id = ?,
                                raw_json = ?, matched_platform = NULL, matched_user_id = NULL,
                                matched_round_id = NULL, matched_at = NULL,
                                match_confidence = NULL, conversion_lock = NULL,
                                conversion_locked_at = NULL, converted_platform = NULL,
                                converted_user_id = NULL, converted_at = NULL,
                                identity_status = 'unverified', identity_confidence = '',
                                identity_provider = '', identity_checked_at = NULL,
                                identity_note = '', updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                nickname or existing.get("nickname") or "",
                                account or existing.get("account_id") or "",
                                handle or existing.get("platform_handle") or "",
                                profile or existing.get("profile_url") or "",
                                raw_title or existing.get("raw_title") or "",
                                normalize_lead_source(source),
                                round_id,
                                owner_user_id
                                if owner_user_id is not None
                                else existing.get("owner_user_id"),
                                legacy_user_id or existing.get("legacy_user_id") or "",
                                raw_text if raw_provided else (existing.get("raw_json") or ""),
                                now,
                                lead_id,
                            ),
                        )
                        if round_id is not None and self.get_round(int(round_id)):
                            self._conn.execute(
                                """
                                INSERT OR IGNORE INTO lead_rounds
                                (lead_id, round_id, source_keywords, raw_title, data_round,
                                 sample_notes, sample_likes, sample_collected, sample_comments,
                                 sample_interactions, updated_at)
                                VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?)
                                """,
                                (
                                    lead_id,
                                    int(round_id),
                                    source_keywords or "[]",
                                    raw_title or existing.get("raw_title") or "",
                                    data_round or "",
                                    now,
                                ),
                            )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        "该账号或主页已被其他线索占用，无法恢复该线索"
                    ) from exc
                return lead_id, False, True
            if source_round_id is not None and self.get_round(source_round_id):
                now = utc_now()
                with self._conn:
                    cur = self._conn.execute(
                        """
                        INSERT OR IGNORE INTO lead_rounds
                        (lead_id, round_id, source_keywords, raw_title, data_round,
                         sample_notes, sample_likes, sample_collected, sample_comments,
                         sample_interactions, updated_at)
                        VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?)
                        """,
                        (
                            lead_id,
                            source_round_id,
                            source_keywords or "[]",
                            raw_title or existing.get("raw_title") or "",
                            data_round or "",
                            now,
                        ),
                    )
                    if cur.rowcount:
                        self._conn.execute(
                            "UPDATE leads SET updated_at = ? WHERE id = ?",
                            (now, lead_id),
                        )
            return lead_id, False, False
        now = utc_now()
        raw_text = raw_json if isinstance(raw_json, str) else json.dumps(raw_json or {}, ensure_ascii=False)
        try:
            with self._conn:
                cur = self._conn.execute(
                    """
                    INSERT INTO leads
                    (platform, nickname, account_id, platform_handle, profile_url, raw_title, source,
                     source_round_id, owner_user_id, status, legacy_user_id, raw_json,
                     identity_status, created_by, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        code,
                        nickname or "",
                        account,
                        handle,
                        profile,
                        raw_title or "",
                        normalize_lead_source(source),
                        source_round_id,
                        owner_user_id,
                        normalize_lead_status(status),
                        legacy_user_id or "",
                        raw_text,
                        "verified" if normalize_lead_status(status) == "converted" else "unverified",
                        created_by,
                        now,
                        now,
                    ),
                )
                lead_id = int(cur.lastrowid)
                if source_round_id is not None and self.get_round(source_round_id):
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO lead_rounds
                        (lead_id, round_id, source_keywords, raw_title, data_round,
                         sample_notes, sample_likes, sample_collected, sample_comments,
                         sample_interactions, updated_at)
                        VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?)
                        """,
                        (
                            lead_id,
                            source_round_id,
                            source_keywords or "[]",
                            raw_title or "",
                            data_round or "",
                            now,
                        ),
                    )
        except sqlite3.IntegrityError:
            existing = self.find_lead_by_identity(
                code, account, profile, platform_handle=handle
            )
            if existing:
                return int(existing["id"]), False, False
            raise
        return lead_id, True, False

    def update_lead(
        self,
        lead_id: int,
        *,
        commit: bool = True,
        expected_updated_at: str | None = None,
        **fields: Any,
    ) -> None:
        allowed = {
            "platform",
            "nickname",
            "account_id",
            "platform_handle",
            "profile_url",
            "raw_title",
            "source",
            "source_round_id",
            "owner_user_id",
            "status",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return
        current = self.get_lead(lead_id)
        if not current:
            raise ValueError("线索不存在")
        if current.get("status") == "converted":
            raise ValueError("已转达人的线索不可修改")
        if "status" in updates:
            updates["status"] = normalize_lead_status(updates["status"])
            if updates["status"] == "converted":
                raise ValueError("请使用线索转换接口")
        if "source" in updates:
            updates["source"] = normalize_lead_source(updates["source"])
        identity_changed = False
        if {"platform", "account_id", "platform_handle", "profile_url"} & set(updates):
            platform = str(updates.get("platform", current.get("platform") or "xhs")).strip().lower()
            account, profile = normalize_identity(
                platform,
                updates.get("account_id", current.get("account_id") or ""),
                updates.get("profile_url", current.get("profile_url") or ""),
            )
            handle = normalize_account_id(
                platform,
                updates.get("platform_handle", current.get("platform_handle") or ""),
            )
            updates["account_id"] = account
            updates["profile_url"] = profile
            updates["platform_handle"] = handle
            identity_changed = (
                account != (current.get("account_id") or "")
                or handle != (current.get("platform_handle") or "")
                or profile != (current.get("profile_url") or "")
            )
            duplicate = self.find_lead_by_identity(
                platform,
                account,
                profile,
                platform_handle=handle,
                exclude_id=lead_id,
            )
            if duplicate:
                raise ValueError(f"该账号已存在线索 #{duplicate['id']}，请直接编辑原线索")
        if identity_changed:
            updates["identity_status"] = "unverified"
            updates["identity_confidence"] = ""
            updates["identity_provider"] = ""
            updates["identity_checked_at"] = None
            updates["identity_note"] = ""
            updates["matched_platform"] = None
            updates["matched_user_id"] = None
            updates["matched_round_id"] = None
            updates["matched_at"] = None
            updates["match_confidence"] = None
        if (
            "status" in updates
            and updates["status"] in ("unverified", "verifying")
            and normalize_lead_status(current.get("status")) in ("duplicate", "discarded")
        ):
            duplicate = self.find_lead_by_identity(
                str(current.get("platform") or "xhs"),
                current.get("account_id") or "",
                current.get("profile_url") or "",
                platform_handle=current.get("platform_handle") or "",
                exclude_id=lead_id,
            )
            if duplicate:
                raise ValueError(
                    f"该账号已被线索 #{duplicate['id']} 占用，无法恢复这条重复线索"
                )
        new_round = updates.get("source_round_id", current.get("source_round_id"))
        if new_round is not None and not self.get_round(int(new_round)):
            raise ValueError("来源轮次不存在")
        old_round = current.get("source_round_id")
        updates["updated_at"] = utc_now()
        sets = ", ".join(f"{key} = ?" for key in updates)
        expected = str(expected_updated_at or "").strip()
        where = " WHERE id = ?" + (" AND updated_at = ?" if expected else "")
        params: list[Any] = [*updates.values(), lead_id]
        if expected:
            params.append(expected)
        with self._write(commit):
            try:
                cur = self._conn.execute(f"UPDATE leads SET {sets}{where}", params)
                if expected and cur.rowcount == 0:
                    raise LeadConflictError("线索已被其他会话修改，请刷新后重试")
            except sqlite3.IntegrityError as exc:
                raise ValueError("账号或主页身份与已有线索冲突，无法保存") from exc
            if "source_round_id" in updates:
                if new_round is not None:
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO lead_rounds
                        (lead_id, round_id, source_keywords, raw_title, data_round, updated_at)
                        VALUES (?, ?, '[]', ?, '', ?)
                        """,
                        (lead_id, int(new_round), current.get("raw_title") or "", utc_now()),
                    )
                if old_round is not None and int(old_round) != int(new_round or 0):
                    self._conn.execute(
                        "DELETE FROM lead_rounds WHERE lead_id = ? AND round_id = ?",
                        (lead_id, int(old_round)),
                    )

    def add_lead_attempt(
        self,
        lead_id: int,
        status: str,
        provider: str = "",
        query: str = "",
        candidate_user_id: str = "",
        candidate_nickname: str = "",
        candidate_profile_url: str = "",
        confidence: str = "",
        error: str = "",
        cost: int = 0,
        cost_native: float = 0,
        cost_currency: str = "token",
        round_id: int | None = None,
        created_by: int | None = None,
        commit: bool = True,
    ) -> None:
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO lead_attempts
                (lead_id, provider, query, candidate_user_id, candidate_nickname,
                 candidate_profile_url, confidence, status, error, cost, cost_native,
                 cost_currency, round_id, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    provider or "",
                    query or "",
                    candidate_user_id or "",
                    candidate_nickname or "",
                    candidate_profile_url or "",
                    confidence or "",
                    status,
                    error or "",
                    int(cost or 0),
                    float(cost_native or 0),
                    cost_currency or "token",
                    round_id,
                    created_by,
                    utc_now(),
                ),
            )

    def add_lead_identity_event(
        self,
        lead_id: int,
        event_type: str,
        status: str,
        *,
        old_user_id: str = "",
        new_user_id: str = "",
        old_handle: str = "",
        new_handle: str = "",
        provider: str = "",
        confidence: str = "",
        note: str = "",
        actor_id: int | None = None,
        commit: bool = True,
    ) -> None:
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO lead_identity_events
                (lead_id, event_type, old_user_id, new_user_id, old_handle,
                 new_handle, provider, confidence, status, note, actor_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    event_type,
                    old_user_id or "",
                    new_user_id or "",
                    old_handle or "",
                    new_handle or "",
                    provider or "",
                    confidence or "",
                    status,
                    note or "",
                    actor_id,
                    utc_now(),
                ),
            )

    def lead_identity_events(
        self, lead_id: int, limit: int = 30
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM lead_identity_events WHERE lead_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (lead_id, max(1, int(limit))),
        ).fetchall()
        return [dict(row) for row in rows]

    def apply_lead_verification(
        self,
        lead_id: int,
        *,
        user_id: str,
        handle: str,
        identity_status: str,
        confidence: str,
        provider: str,
        note: str = "",
        profile_url: str = "",
        event_type: str = "",
        actor_id: int | None = None,
        commit: bool = True,
    ) -> bool:
        if identity_status not in LEAD_IDENTITY_STATUSES:
            raise ValueError("无效的身份校验状态")
        now = utc_now()
        with self._write(commit):
            row = self._conn.execute(
                "SELECT platform, account_id, platform_handle, profile_url, status "
                "FROM leads WHERE id = ?",
                (lead_id,),
            ).fetchone()
            if not row:
                raise ValueError("线索不存在")
            if row["status"] == "converted":
                raise ValueError("已转达人的线索不可修改")
            platform = str(row["platform"] or "xhs")
            account = normalize_account_id(platform, user_id or "") or ""
            normalized_handle = normalize_account_id(platform, handle or "") or ""
            _, normalized_profile = normalize_identity(
                platform, "", profile_url or ""
            )
            old_user = str(row["account_id"] or "")
            old_handle = str(row["platform_handle"] or "")
            old_profile = str(row["profile_url"] or "")
            conflict_conditions: list[str] = []
            conflict_params: list[Any] = [platform]
            if account and account != old_user:
                conflict_conditions.append("account_id = ?")
                conflict_params.append(account)
            if normalized_handle and normalized_handle != old_handle:
                conflict_conditions.append("platform_handle = ?")
                conflict_params.append(normalized_handle)
            if normalized_profile and normalized_profile != old_profile:
                conflict_conditions.append("profile_url = ?")
                conflict_params.append(normalized_profile)
            if conflict_conditions:
                conflict = self._conn.execute(
                    f"""
                    SELECT id FROM leads
                    WHERE platform = ? AND ({' OR '.join(conflict_conditions)})
                      AND id <> ? AND status NOT IN ('duplicate', 'discarded')
                    LIMIT 1
                    """,
                    [*conflict_params, lead_id],
                ).fetchone()
                if conflict:
                    raise ValueError(
                        f"该账号已存在线索 #{conflict['id']}，无法写入校验结果"
                    )
            self._conn.execute(
                """
                UPDATE leads
                SET account_id = ?, platform_handle = ?, identity_status = ?,
                    identity_confidence = ?, identity_provider = ?, identity_checked_at = ?,
                    identity_note = ?, profile_url = COALESCE(NULLIF(?, ''), profile_url),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    account,
                    normalized_handle,
                    identity_status,
                    confidence or "",
                    provider or "",
                    now,
                    note or "",
                    normalized_profile,
                    now,
                    lead_id,
                ),
            )
            self._conn.execute(
                """
                INSERT INTO lead_identity_events
                (lead_id, event_type, old_user_id, new_user_id, old_handle,
                 new_handle, provider, confidence, status, note, actor_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead_id,
                    event_type or f"verify_{identity_status}",
                    old_user,
                    account,
                    old_handle,
                    normalized_handle,
                    provider or "",
                    confidence or "",
                    identity_status,
                    note or "",
                    actor_id,
                    now,
                ),
            )
        return True


    def clear_lead_match(
        self, lead_id: int, *, actor_id: int | None = None, reason: str = "no_match"
    ) -> bool:
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE leads SET matched_platform = NULL, matched_user_id = NULL,
                    matched_round_id = NULL, matched_at = NULL, match_confidence = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, lead_id),
            )
            if cur.rowcount:
                self._conn.execute(
                    """
                    INSERT INTO lead_attempts
                    (lead_id, provider, query, confidence, status, error, created_by, created_at)
                    VALUES (?, 'round', '', '', 'unmatched', ?, ?, ?)
                    """,
                    (lead_id, reason, actor_id, now),
                )
            changed = bool(cur.rowcount)
        if changed:
            self.audit(
                actor_id,
                "lead.match_cleared",
                f"lead:{lead_id}",
                details={"reason": reason},
            )
        return changed



    def lead_owner_options(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, username, role, can_collect, can_edit_leads, can_send_email FROM users "
            "WHERE disabled = 0 AND (role = 'admin' OR can_edit_leads = 1) "
            "ORDER BY username COLLATE NOCASE"
        ).fetchall()
        return [dict(row) for row in rows]

    def acquire_lead_conversion(
        self, lead_id: int, token: str, stale_minutes: int = 15
    ) -> bool:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=max(1, stale_minutes))).isoformat(
            timespec="seconds"
        )
        now = utc_now()
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE leads SET conversion_lock = ?, conversion_locked_at = ?, updated_at = ?
                WHERE id = ? AND status IN ('unverified', 'verifying')
                  AND (
                      conversion_lock IS NULL OR conversion_locked_at IS NULL
                      OR conversion_locked_at < ?
                  )
                """,
                (token, now, now, lead_id, cutoff),
            )
        return cur.rowcount > 0

    def release_lead_conversion(self, lead_id: int, token: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE leads SET conversion_lock = NULL, conversion_locked_at = NULL "
                "WHERE id = ? AND conversion_lock = ?",
                (lead_id, token),
            )

    def mark_lead_converted(
        self,
        lead_id: int,
        platform: str,
        user_id: str,
        *,
        conversion_token: str | None = None,
        commit: bool = True,
    ) -> None:
        now = utc_now()
        with self._write(commit):
            cur = self._conn.execute(
                """
                UPDATE leads SET status = 'converted', converted_platform = ?,
                    converted_user_id = ?, converted_at = ?, updated_at = ?,
                    conversion_lock = NULL, conversion_locked_at = NULL,
                    matched_platform = NULL, matched_user_id = NULL,
                    matched_round_id = NULL, matched_at = NULL, match_confidence = NULL
                WHERE id = ? AND status IN ('unverified', 'verifying')
                  AND (? IS NULL OR conversion_lock = ?)
                """,
                (platform, user_id, now, now, lead_id, conversion_token, conversion_token),
            )
            if cur.rowcount == 0:
                raise ValueError("线索状态已变化，无法完成转换")
