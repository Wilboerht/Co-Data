# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class CooperationMixin:
    @staticmethod
    def _normalize_cooperation_timestamp(value: Any) -> str | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            for fmt in (
                "%Y-%m-%d %H:%M:%S",
                "%Y/%m/%d %H:%M:%S",
                "%Y-%m-%d",
                "%Y/%m/%d",
            ):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds")

    def _cooperation_summary_row_locked(
        self, platform: str, user_id: str
    ) -> dict[str, Any] | None:
        return self._conn.execute(
            "SELECT cooperation_status, cooperation_updated_at, cooperation_count, "
            "cooperation_last_completed_at, cooperation_case_id "
            "FROM creators WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()

    def _latest_cooperation_case_locked(
        self, platform: str, user_id: str
    ) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM cooperation_cases "
            "WHERE platform = ? AND user_id = ? ORDER BY seq DESC LIMIT 1",
            (platform, user_id),
        ).fetchone()
        return dict(row) if row else None

    def _open_cooperation_case_locked(
        self, platform: str, user_id: str
    ) -> dict[str, Any] | None:
        placeholders = ",".join("?" * len(COOPERATION_OPEN_CODES))
        row = self._conn.execute(
            f"SELECT * FROM cooperation_cases WHERE platform = ? AND user_id = ? "
            f"AND status IN ({placeholders}) ORDER BY seq DESC LIMIT 1",
            (platform, user_id, *COOPERATION_OPEN_CODES),
        ).fetchone()
        return dict(row) if row else None

    def _sync_cooperation_summary_locked(
        self, platform: str, user_id: str
    ) -> dict[str, Any]:
        self._ensure_creator_stub(platform, user_id)
        latest = self._latest_cooperation_case_locked(platform, user_id)
        count_row = self._conn.execute(
            "SELECT COUNT(*) AS n, MAX(completed_at) AS completed "
            "FROM cooperation_cases WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        count = int(count_row["n"] or 0) if count_row else 0
        completed = count_row["completed"] if count_row else None
        if latest:
            self._conn.execute(
                "UPDATE creators SET cooperation_status = ?, cooperation_updated_at = ?, "
                "cooperation_count = ?, cooperation_last_completed_at = ?, "
                "cooperation_case_id = ? WHERE platform = ? AND user_id = ?",
                (
                    latest["status"],
                    latest["updated_at"],
                    count,
                    completed,
                    latest["id"],
                    platform,
                    user_id,
                ),
            )
        else:
            self._conn.execute(
                "UPDATE creators SET cooperation_status = NULL, cooperation_updated_at = NULL, "
                "cooperation_count = 0, cooperation_last_completed_at = NULL, "
                "cooperation_case_id = NULL WHERE platform = ? AND user_id = ?",
                (platform, user_id),
            )
        return {
            "cooperation_status": latest["status"] if latest else "",
            "cooperation_updated_at": latest["updated_at"] if latest else "",
            "cooperation_count": count,
            "cooperation_last_completed_at": completed or "",
            "cooperation_case_id": latest["id"] if latest else None,
        }

    def _add_cooperation_event_locked(
        self,
        case_id: int,
        event_type: str,
        *,
        status_from: str | None = None,
        status_to: str | None = None,
        note: str | None = None,
        metadata: dict[str, Any] | None = None,
        actor_user_id: int | None = None,
        now: str | None = None,
    ) -> int:
        stamp = now or utc_now()
        cur = self._conn.execute(
            "INSERT INTO cooperation_events "
            "(case_id, event_type, status_from, status_to, note, metadata, actor_user_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                case_id,
                event_type,
                status_from,
                status_to,
                note,
                json.dumps(metadata or {}, ensure_ascii=False),
                actor_user_id,
                stamp,
            ),
        )
        self._conn.execute(
            "UPDATE cooperation_cases SET updated_at = ? WHERE id = ?",
            (stamp, case_id),
        )
        return int(cur.lastrowid)

    def _insert_cooperation_case_locked(
        self,
        platform: str,
        user_id: str,
        status: str,
        *,
        note: str | None = None,
        created_by: int | None = None,
        allow_terminal: bool = False,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        self._ensure_creator_stub(platform, user_id)
        code = normalize_cooperation_status(status, default="")
        if code not in COOPERATION_STATUS_CODES:
            raise ValueError("无效的合作状态")
        if not allow_terminal and code not in COOPERATION_OPEN_CODES:
            raise ValueError("新合作必须从未联系、已联系、洽谈中或合作中开始")
        if self._open_cooperation_case_locked(platform, user_id):
            raise ValueError("该达人已有进行中的合作")
        self._conn.execute(
            "UPDATE creators SET cooperation_reset_at = NULL "
            "WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        )
        seq_row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM cooperation_cases "
            "WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        seq = int(seq_row["next_seq"] or 1)
        now = occurred_at or utc_now()
        completed_at = now if code == "completed" else None
        closed_at = now if code in ("declined", "cancelled") else None
        cur = self._conn.execute(
            "INSERT INTO cooperation_cases "
            "(platform, user_id, seq, status, summary, started_at, status_updated_at, "
            "completed_at, closed_at, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)",
            (
                platform,
                user_id,
                seq,
                code,
                now,
                now,
                completed_at,
                closed_at,
                created_by,
                now,
                now,
            ),
        )
        case_id = int(cur.lastrowid)
        self._add_cooperation_event_locked(
            case_id,
            "created",
            status_to=code,
            note=note or "开始合作跟进",
            metadata={"seq": seq, "auto": created_by is None},
            actor_user_id=created_by,
            now=now,
        )
        self._sync_cooperation_summary_locked(platform, user_id)
        return {
            "case_id": case_id,
            "seq": seq,
            "status": code,
            "created": True,
        }

    def _ensure_cooperation_enrolled_locked(
        self, platform: str, user_id: str
    ) -> dict[str, Any]:
        self._ensure_creator_stub(platform, user_id)
        creator = self._conn.execute(
            "SELECT cooperation_reset_at FROM creators "
            "WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        if creator and creator["cooperation_reset_at"]:
            summary = self._cooperation_summary_row_locked(platform, user_id)
            return {
                "enrolled": False,
                "previous_status": summary["cooperation_status"] if summary else "",
                "status": summary["cooperation_status"] if summary else "",
                "cooperation_updated_at": "",
                "case_id": summary["cooperation_case_id"] if summary else None,
            }
        existing = self._conn.execute(
            "SELECT COUNT(*) AS n FROM cooperation_cases WHERE platform = ? AND user_id = ?",
            (platform, user_id),
        ).fetchone()
        if int(existing["n"] or 0) > 0:
            summary = self._cooperation_summary_row_locked(platform, user_id)
            return {
                "enrolled": False,
                "previous_status": summary["cooperation_status"] if summary else "",
                "status": summary["cooperation_status"] if summary else "",
                "cooperation_updated_at": "",
                "case_id": summary["cooperation_case_id"] if summary else None,
            }
        created = self._insert_cooperation_case_locked(
            platform,
            user_id,
            DEFAULT_COOPERATION_STATUS,
            note="采用后自动进入合作跟进",
        )
        return {
            "enrolled": True,
            "previous_status": "",
            "status": created["status"],
            "cooperation_updated_at": utc_now(),
            "case_id": created["case_id"],
        }

    def _cooperation_case_locked(self, case_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM cooperation_cases WHERE id = ?", (int(case_id),)
        ).fetchone()
        return dict(row) if row else None

    def _update_cooperation_case_status_locked(
        self,
        case_id: int,
        status: str,
        *,
        note: str | None = None,
        expected_updated_at: str | None = None,
        actor_user_id: int | None = None,
        claim_user_id: int | None = None,
        allow_terminal_correction: bool = False,
    ) -> dict[str, Any]:
        case = self._cooperation_case_locked(case_id)
        if not case:
            raise ValueError("合作记录不存在")
        code = normalize_cooperation_status(status, default="")
        if code not in COOPERATION_STATUS_CODES:
            raise ValueError("无效的合作状态")
        if expected_updated_at is not None and case["updated_at"] != expected_updated_at:
            raise ValueError("合作记录已被其他人更新，请刷新后重试")
        current = case["status"]
        if current in COOPERATION_TERMINAL_CODES and code != current:
            if not allow_terminal_correction:
                raise ValueError("已结束的合作不能直接修改状态，请开启新一轮合作")
        placeholders = ",".join("?" * len(COOPERATION_OPEN_CODES))
        other_open = self._conn.execute(
            f"SELECT id FROM cooperation_cases WHERE platform = ? AND user_id = ? "
            f"AND status IN ({placeholders}) AND id != ? LIMIT 1",
            (case["platform"], case["user_id"], *COOPERATION_OPEN_CODES, int(case_id)),
        ).fetchone()
        if code in COOPERATION_OPEN_CODES and other_open:
            raise ValueError("该达人已有其他进行中的合作")
        now = utc_now()
        if current == code:
            if note and str(note).strip():
                self._add_cooperation_event_locked(
                    case_id,
                    "note_added",
                    note=str(note).strip(),
                    actor_user_id=actor_user_id,
                    now=now,
                )
                self._sync_cooperation_summary_locked(
                    case["platform"], case["user_id"]
                )
                return {
                    "changed": False,
                    "note_added": True,
                    "previous_status": current,
                    "status": code,
                    "cooperation_updated_at": now,
                    "case_id": int(case_id),
                    "claimed": False,
                }
            return {
                "changed": False,
                "note_added": False,
                "previous_status": current,
                "status": code,
                "cooperation_updated_at": case["updated_at"],
                "case_id": int(case_id),
                "claimed": False,
            }
        completed_at = case["completed_at"]
        closed_at = case["closed_at"]
        if code == "completed":
            completed_at = now
            closed_at = None
        elif code in ("declined", "cancelled"):
            closed_at = now
            completed_at = None
        elif allow_terminal_correction:
            completed_at = None
            closed_at = None
        if expected_updated_at is None:
            cur = self._conn.execute(
                "UPDATE cooperation_cases SET status = ?, status_updated_at = ?, "
                "completed_at = ?, closed_at = ?, updated_at = ? WHERE id = ?",
                (code, now, completed_at, closed_at, now, int(case_id)),
            )
        else:
            cur = self._conn.execute(
                "UPDATE cooperation_cases SET status = ?, status_updated_at = ?, "
                "completed_at = ?, closed_at = ?, updated_at = ? "
                "WHERE id = ? AND updated_at = ?",
                (
                    code,
                    now,
                    completed_at,
                    closed_at,
                    now,
                    int(case_id),
                    expected_updated_at,
                ),
            )
        if cur.rowcount != 1:
            raise ValueError("合作记录已被其他人更新，请刷新后重试")
        self._add_cooperation_event_locked(
            case_id,
            "status_corrected" if allow_terminal_correction else "status_changed",
            status_from=current,
            status_to=code,
            note=str(note).strip() if note and str(note).strip() else None,
            actor_user_id=actor_user_id,
            now=now,
        )
        claimed = self._claim_creator_locked(
            case["platform"], case["user_id"], claim_user_id, now
        )
        self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
        return {
            "changed": True,
            "note_added": bool(note and str(note).strip()),
            "previous_status": current,
            "status": code,
            "cooperation_updated_at": now,
            "case_id": int(case_id),
            "claimed": claimed,
        }

    def _cooperation_eligible(self, platform: str, user_id: str) -> bool:
        if self._open_cooperation_case_locked(platform, user_id):
            return True
        return bool(
            self._conn.execute(
                "SELECT 1 FROM creator_rounds "
                "WHERE platform = ? AND user_id = ? AND status = 'adopted' LIMIT 1",
                (platform, user_id),
            ).fetchone()
        )

    def _require_cooperation_eligible(self, platform: str, user_id: str) -> None:
        if not self._cooperation_eligible(platform, user_id):
            raise ValueError("只有已采用达人可写合作状态")

    def _update_cooperation_locked(
        self,
        platform: str,
        user_id: str,
        status: str | None,
        expected_status: str | None = None,
        expected_updated_at: str | None = None,
        claim_user_id: int | None = None,
        allow_adoption: bool = False,
    ) -> dict[str, Any]:
        self._ensure_creator_stub(platform, user_id)
        if not self._creator_exists(platform, user_id):
            raise ValueError("达人不存在")
        if not allow_adoption:
            self._require_cooperation_eligible(platform, user_id)
        code = normalize_cooperation_status(status, default="")
        if not code:
            raise ValueError("合作状态不能为空，请使用已取消结束合作")
        if code not in COOPERATION_STATUS_CODES:
            raise ValueError("无效的合作状态")
        summary = self._cooperation_summary_row_locked(platform, user_id)
        current = summary["cooperation_status"] if summary else ""
        current_updated = summary["cooperation_updated_at"] if summary else ""
        if expected_status is not None:
            expected = normalize_cooperation_status(expected_status, default="")
            if str(expected_status).strip() and expected not in COOPERATION_STATUS_CODES:
                raise ValueError("无效的期望合作状态")
            if (current or "") != expected:
                raise ValueError("合作状态已被其他人更新，请刷新后重试")
        if expected_updated_at is not None and (current_updated or "") != expected_updated_at:
            raise ValueError("合作状态已被其他人更新，请刷新后重试")
        open_case = self._open_cooperation_case_locked(platform, user_id)
        if open_case:
            result = self._update_cooperation_case_status_locked(
                int(open_case["id"]),
                code,
                expected_updated_at=expected_updated_at,
                actor_user_id=claim_user_id,
                claim_user_id=claim_user_id,
            )
            result["previous_status"] = current or ""
            result["status"] = code
            return result
        count = int(summary["cooperation_count"] or 0) if summary else 0
        if count > 0:
            raise ValueError("当前没有进行中的合作，请开启新一轮合作")
        if code not in COOPERATION_OPEN_CODES:
            raise ValueError("新合作必须从进行中状态开始")
        created = self._insert_cooperation_case_locked(
            platform, user_id, code, created_by=claim_user_id
        )
        now = utc_now()
        claimed = self._claim_creator_locked(platform, user_id, claim_user_id, now)
        return {
            "changed": True,
            "previous_status": "",
            "status": code,
            "cooperation_updated_at": now,
            "case_id": created["case_id"],
            "claimed": claimed,
        }

    def update_cooperation(
        self,
        platform: str,
        user_id: str,
        status: str | None,
        expected_status: str | None = None,
        expected_updated_at: str | None = None,
        claim_user_id: int | None = None,
    ) -> dict[str, Any]:
        with self._conn:
            return self._update_cooperation_locked(
                platform,
                user_id,
                status,
                expected_status=expected_status,
                expected_updated_at=expected_updated_at,
                claim_user_id=claim_user_id,
            )

    def bulk_update_cooperation(
        self,
        items: Iterable[Any],
        status: str | None,
        claim_user_id: int | None = None,
    ) -> dict[str, Any]:
        code = normalize_cooperation_status(status, default="")
        if code not in COOPERATION_OPEN_CODES:
            raise ValueError("批量只能更新进行中的合作状态")
        item_list = [
            item if isinstance(item, dict) else {"platform": item[0], "user_id": item[1]}
            for item in items
        ]
        changes: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        with self._conn:
            for item in item_list:
                platform = str(item["platform"])
                user_id = str(item["user_id"])
                summary = self._cooperation_summary_row_locked(platform, user_id)
                if summary is None:
                    conflicts.append({
                        "platform": platform,
                        "user_id": user_id,
                        "reason": "missing",
                        "cooperation_status": "",
                        "cooperation_updated_at": "",
                    })
                    continue
                open_case = self._open_cooperation_case_locked(platform, user_id)
                if not open_case and int(summary["cooperation_count"] or 0) > 0:
                    conflicts.append({
                        "platform": platform,
                        "user_id": user_id,
                        "reason": "no_open_case",
                        "cooperation_status": summary["cooperation_status"] or "",
                        "cooperation_updated_at": summary["cooperation_updated_at"] or "",
                    })
                    continue
                if not open_case and not self._cooperation_eligible(platform, user_id):
                    conflicts.append({
                        "platform": platform,
                        "user_id": user_id,
                        "reason": "not_adopted",
                        "cooperation_status": "",
                        "cooperation_updated_at": "",
                    })
                    continue
                if not open_case:
                    try:
                        created = self._insert_cooperation_case_locked(
                            platform, user_id, code, created_by=claim_user_id
                        )
                    except ValueError as exc:
                        conflicts.append({
                            "platform": platform,
                            "user_id": user_id,
                            "reason": "no_open_case",
                            "cooperation_status": "",
                            "cooperation_updated_at": "",
                            "message": str(exc),
                        })
                        continue
                    now = utc_now()
                    claimed = self._claim_creator_locked(
                        platform, user_id, claim_user_id, now
                    )
                    changes.append({
                        "platform": platform,
                        "user_id": user_id,
                        "previous_status": "",
                        "status": code,
                        "cooperation_updated_at": now,
                        "case_id": created["case_id"],
                        "claimed": claimed,
                    })
                    continue
                current = summary["cooperation_status"] or ""
                current_updated = summary["cooperation_updated_at"] or ""
                conflict_reason = ""
                if item.get("expected_status") is not None:
                    expected = normalize_cooperation_status(
                        item["expected_status"], default=""
                    )
                    if (
                        str(item["expected_status"]).strip()
                        and expected not in COOPERATION_STATUS_CODES
                    ):
                        raise ValueError("无效的期望合作状态")
                    if current != expected:
                        conflict_reason = "cooperation_status"
                if not conflict_reason and item.get("expected_updated_at") is not None:
                    if current_updated != item["expected_updated_at"]:
                        conflict_reason = "cooperation_updated_at"
                if conflict_reason:
                    conflicts.append({
                        "platform": platform,
                        "user_id": user_id,
                        "reason": conflict_reason,
                        "cooperation_status": current,
                        "cooperation_updated_at": current_updated,
                    })
                    continue
                result = self._update_cooperation_case_status_locked(
                    int(open_case["id"]),
                    code,
                    expected_updated_at=item.get("expected_updated_at"),
                    claim_user_id=claim_user_id,
                )
                if result["changed"]:
                    changes.append({
                        "platform": platform,
                        "user_id": user_id,
                        "previous_status": result["previous_status"],
                        "status": result["status"],
                        "cooperation_updated_at": result["cooperation_updated_at"],
                        "case_id": result["case_id"],
                        "claimed": result["claimed"],
                    })
        return {
            "changed": len(changes),
            "conflicts": conflicts,
            "changes": changes,
        }

    def create_cooperation_case(
        self,
        platform: str,
        user_id: str,
        status: str | None = None,
        *,
        note: str | None = None,
        created_by: int | None = None,
    ) -> dict[str, Any]:
        with self._conn:
            self._ensure_creator_stub(platform, user_id)
            if not self._creator_exists(platform, user_id):
                raise ValueError("达人不存在")
            if not self._cooperation_eligible(platform, user_id):
                raise ValueError("只有已采用达人可开始合作")
            summary = self._cooperation_summary_row_locked(platform, user_id)
            count = int(summary["cooperation_count"] or 0) if summary else 0
            code = normalize_cooperation_status(status, default="")
            if not code:
                code = NEW_COOPERATION_STATUS if count > 0 else DEFAULT_COOPERATION_STATUS
            if code not in COOPERATION_OPEN_CODES:
                raise ValueError("新合作必须从进行中状态开始")
            created = self._insert_cooperation_case_locked(
                platform, user_id, code, note=note, created_by=created_by
            )
            claimed = self._claim_creator_locked(
                platform, user_id, created_by, utc_now()
            )
            created["claimed"] = claimed
            created["summary"] = self._sync_cooperation_summary_locked(
                platform, user_id
            )
            return created

    def update_cooperation_case_status(
        self,
        case_id: int,
        status: str,
        *,
        note: str | None = None,
        expected_updated_at: str | None = None,
        actor_user_id: int | None = None,
        claim_user_id: int | None = None,
    ) -> dict[str, Any]:
        with self._conn:
            result = self._update_cooperation_case_status_locked(
                case_id,
                status,
                note=note,
                expected_updated_at=expected_updated_at,
                actor_user_id=actor_user_id,
                claim_user_id=claim_user_id,
            )
            case = self._cooperation_case_locked(case_id)
            if case:
                result["summary"] = self._sync_cooperation_summary_locked(
                    case["platform"], case["user_id"]
                )
            return result

    def complete_cooperation_case(
        self,
        case_id: int,
        *,
        note: str | None = None,
        works: Iterable[dict[str, Any]] | None = None,
        expected_updated_at: str | None = None,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        with self._conn:
            case = self._cooperation_case_locked(case_id)
            if not case:
                raise ValueError("合作记录不存在")
            if case["status"] in COOPERATION_TERMINAL_CODES:
                raise ValueError("该合作已经结束")
            if expected_updated_at is not None and case["updated_at"] != expected_updated_at:
                raise ValueError("合作记录已被其他人更新，请刷新后重试")
            now = utc_now()
            result = self._update_cooperation_case_status_locked(
                case_id,
                "completed",
                note=note,
                expected_updated_at=expected_updated_at,
                actor_user_id=actor_user_id,
                claim_user_id=actor_user_id,
            )
            work_ids: list[int] = []
            for work in works or []:
                cur = self._conn.execute(
                    "INSERT INTO cooperation_works "
                    "(case_id, platform, url, title, published_at, note, created_by, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        int(case_id),
                        str(work.get("platform") or ""),
                        str(work["url"]),
                        str(work.get("title") or ""),
                        work.get("published_at") or None,
                        str(work.get("note") or ""),
                        actor_user_id,
                        now,
                        now,
                    ),
                )
                work_id = int(cur.lastrowid)
                work_ids.append(work_id)
                self._add_cooperation_event_locked(
                    case_id,
                    "work_added",
                    status_from=case["status"],
                    status_to="completed",
                    metadata={"work_id": work_id, "url": work["url"]},
                    actor_user_id=actor_user_id,
                    now=now,
                )
            result["work_ids"] = work_ids
            result["summary"] = self._sync_cooperation_summary_locked(
                case["platform"], case["user_id"]
            )
            return result

    def correct_cooperation_status(
        self,
        case_id: int,
        status: str,
        *,
        note: str,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        if not str(note or "").strip():
            raise ValueError("更正合作状态必须填写原因")
        with self._conn:
            result = self._update_cooperation_case_status_locked(
                case_id,
                status,
                note=note,
                actor_user_id=actor_user_id,
                allow_terminal_correction=True,
            )
            case = self._cooperation_case_locked(case_id)
            result["summary"] = self._sync_cooperation_summary_locked(
                case["platform"], case["user_id"]
            )
            return result

    def update_cooperation_case_summary(
        self,
        case_id: int,
        summary: str,
        *,
        expected_updated_at: str | None = None,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        with self.transaction():
            case = self._cooperation_case_locked(case_id)
            if not case:
                raise ValueError("合作记录不存在")
            if expected_updated_at is not None and case["updated_at"] != expected_updated_at:
                raise ValueError("合作记录已被其他人更新，请刷新后重试")
            value = str(summary or "").strip()
            if value == str(case["summary"] or ""):
                return {"changed": False, "case_id": int(case_id)}
            now = utc_now()
            if expected_updated_at is not None:
                cur = self._conn.execute(
                    "UPDATE cooperation_cases SET summary = ?, updated_at = ? "
                    "WHERE id = ? AND updated_at = ?",
                    (value, now, int(case_id), expected_updated_at),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE cooperation_cases SET summary = ?, updated_at = ? WHERE id = ?",
                    (value, now, int(case_id)),
                )
            if cur.rowcount != 1:
                raise ValueError("合作记录已被其他人更新，请刷新后重试")
            self._add_cooperation_event_locked(
                case_id,
                "summary_updated",
                note=value or "清空合作摘要",
                metadata={"previous": case["summary"] or "", "summary": value},
                actor_user_id=actor_user_id,
                now=now,
            )
            self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {"changed": True, "case_id": int(case_id), "summary": value}

    def add_cooperation_note(
        self,
        case_id: int,
        note: str,
        *,
        actor_user_id: int | None = None,
    ) -> dict[str, Any]:
        value = str(note or "").strip()
        if not value:
            raise ValueError("备注不能为空")
        with self._conn:
            case = self._cooperation_case_locked(case_id)
            if not case:
                raise ValueError("合作记录不存在")
            now = utc_now()
            event_id = self._add_cooperation_event_locked(
                case_id,
                "note_added",
                note=value,
                actor_user_id=actor_user_id,
                now=now,
            )
            self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {"event_id": event_id, "case_id": int(case_id)}

    def cooperation_cases(
        self, platform: str, user_id: str
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT cc.*,
                   (SELECT COUNT(*) FROM cooperation_events ce WHERE ce.case_id = cc.id)
                       AS event_count,
                   (SELECT COUNT(*) FROM cooperation_attachments ca
                    WHERE ca.case_id = cc.id AND ca.deleted_at IS NULL)
                       AS attachment_count,
                   (SELECT COUNT(*) FROM cooperation_works cw
                    WHERE cw.case_id = cc.id AND cw.deleted_at IS NULL)
                       AS work_count
            FROM cooperation_cases cc
            WHERE cc.platform = ? AND cc.user_id = ?
            ORDER BY cc.seq DESC
            """,
            (platform, user_id),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["active"] = item["status"] in COOPERATION_OPEN_CODES
            result.append(item)
        return result

    def cooperation_summary(self, platform: str, user_id: str) -> dict[str, Any]:
        row = self._cooperation_summary_row_locked(platform, user_id)
        if not row:
            return {
                "cooperation_status": "",
                "cooperation_updated_at": "",
                "cooperation_count": 0,
                "cooperation_last_completed_at": "",
                "cooperation_case_id": None,
            }
        return {
            "cooperation_status": row["cooperation_status"] or "",
            "cooperation_updated_at": row["cooperation_updated_at"] or "",
            "cooperation_count": int(row["cooperation_count"] or 0),
            "cooperation_last_completed_at": row["cooperation_last_completed_at"] or "",
            "cooperation_case_id": row["cooperation_case_id"],
        }

    def cooperation_case_detail(self, case_id: int) -> dict[str, Any] | None:
        case = self._cooperation_case_locked(case_id)
        if not case:
            return None
        events = [
            dict(row)
            for row in self._conn.execute(
                """
                SELECT e.*, COALESCE(u.username, '') AS actor_username
                FROM cooperation_events e
                LEFT JOIN users u ON u.id = e.actor_user_id
                WHERE e.case_id = ? ORDER BY e.id ASC
                """,
                (int(case_id),),
            ).fetchall()
        ]
        for event in events:
            try:
                event["metadata"] = json.loads(event.get("metadata") or "{}")
            except (TypeError, json.JSONDecodeError):
                event["metadata"] = {}
        attachments = [
            dict(row)
            for row in self._conn.execute(
                """
                SELECT a.*, COALESCE(u.username, '') AS uploaded_by_username
                FROM cooperation_attachments a
                LEFT JOIN users u ON u.id = a.uploaded_by
                WHERE a.case_id = ? AND a.deleted_at IS NULL
                ORDER BY a.id DESC
                """,
                (int(case_id),),
            ).fetchall()
        ]
        works = [
            dict(row)
            for row in self._conn.execute(
                """
                SELECT w.*, COALESCE(u.username, '') AS created_by_username
                FROM cooperation_works w
                LEFT JOIN users u ON u.id = w.created_by
                WHERE w.case_id = ? AND w.deleted_at IS NULL
                ORDER BY w.id ASC
                """,
                (int(case_id),),
            ).fetchall()
        ]
        return {
            "case": case,
            "events": events,
            "attachments": attachments,
            "works": works,
            "summary": self.cooperation_summary(
                case["platform"], case["user_id"]
            ),
        }

    def add_cooperation_attachment(
        self,
        case_id: int,
        *,
        original_name: str,
        storage_key: str,
        content_type: str,
        size_bytes: int,
        sha256: str,
        category: str,
        description: str,
        uploaded_by: int | None,
    ) -> dict[str, Any]:
        with self._conn:
            case = self._cooperation_case_locked(case_id)
            if not case:
                raise ValueError("合作记录不存在")
            now = utc_now()
            event_id = self._add_cooperation_event_locked(
                case_id,
                "attachment_added",
                note=description or None,
                metadata={
                    "name": original_name,
                    "category": category,
                    "size": int(size_bytes),
                    "sha256": sha256,
                },
                actor_user_id=uploaded_by,
                now=now,
            )
            cur = self._conn.execute(
                "INSERT INTO cooperation_attachments "
                "(case_id, event_id, original_name, storage_key, content_type, "
                "size_bytes, sha256, category, description, uploaded_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(case_id),
                    event_id,
                    original_name,
                    storage_key,
                    content_type,
                    int(size_bytes),
                    sha256,
                    category,
                    description,
                    uploaded_by,
                    now,
                ),
            )
            self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {
                "id": int(cur.lastrowid),
                "case_id": int(case_id),
                "event_id": event_id,
                "original_name": original_name,
                "storage_key": storage_key,
                "content_type": content_type,
                "size_bytes": int(size_bytes),
                "sha256": sha256,
                "category": category,
                "description": description,
                "uploaded_by": uploaded_by,
                "created_at": now,
            }

    def get_cooperation_attachment(self, attachment_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM cooperation_attachments WHERE id = ?",
            (int(attachment_id),),
        ).fetchone()
        return dict(row) if row else None

    def delete_cooperation_attachment(
        self, attachment_id: int, *, actor_user_id: int | None
    ) -> dict[str, Any]:
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM cooperation_attachments WHERE id = ?",
                (int(attachment_id),),
            ).fetchone()
            if not row:
                raise ValueError("附件不存在")
            if row["deleted_at"]:
                return {"changed": False, "case_id": int(row["case_id"])}
            now = utc_now()
            self._conn.execute(
                "UPDATE cooperation_attachments SET deleted_at = ?, deleted_by = ? "
                "WHERE id = ?",
                (now, actor_user_id, int(attachment_id)),
            )
            case = self._cooperation_case_locked(int(row["case_id"]))
            self._add_cooperation_event_locked(
                int(row["case_id"]),
                "attachment_removed",
                metadata={"attachment_id": int(attachment_id), "name": row["original_name"]},
                actor_user_id=actor_user_id,
                now=now,
            )
            if case:
                self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {"changed": True, "case_id": int(row["case_id"])}

    def add_cooperation_work(
        self,
        case_id: int,
        work: dict[str, Any],
        *,
        actor_user_id: int | None,
    ) -> dict[str, Any]:
        with self._conn:
            case = self._cooperation_case_locked(case_id)
            if not case:
                raise ValueError("合作记录不存在")
            now = utc_now()
            cur = self._conn.execute(
                "INSERT INTO cooperation_works "
                "(case_id, platform, url, title, published_at, note, created_by, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(case_id),
                    str(work.get("platform") or ""),
                    str(work["url"]),
                    str(work.get("title") or ""),
                    work.get("published_at") or None,
                    str(work.get("note") or ""),
                    actor_user_id,
                    now,
                    now,
                ),
            )
            work_id = int(cur.lastrowid)
            self._add_cooperation_event_locked(
                case_id,
                "work_added",
                metadata={"work_id": work_id, "url": work["url"]},
                actor_user_id=actor_user_id,
                now=now,
            )
            self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {"id": work_id, "case_id": int(case_id), "created_at": now}

    def get_cooperation_work(self, work_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM cooperation_works WHERE id = ? AND deleted_at IS NULL",
            (int(work_id),),
        ).fetchone()
        return dict(row) if row else None

    def update_cooperation_work(
        self,
        work_id: int,
        work: dict[str, Any],
        *,
        actor_user_id: int | None,
    ) -> dict[str, Any]:
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM cooperation_works WHERE id = ? AND deleted_at IS NULL",
                (int(work_id),),
            ).fetchone()
            if not row:
                raise ValueError("作品不存在")
            case = self._cooperation_case_locked(int(row["case_id"]))
            if not case:
                raise ValueError("合作记录不存在")
            now = utc_now()
            self._conn.execute(
                "UPDATE cooperation_works SET platform = ?, url = ?, title = ?, "
                "published_at = ?, note = ?, updated_at = ? WHERE id = ?",
                (
                    str(work.get("platform") or ""),
                    str(work["url"]),
                    str(work.get("title") or ""),
                    work.get("published_at") or None,
                    str(work.get("note") or ""),
                    now,
                    int(work_id),
                ),
            )
            self._add_cooperation_event_locked(
                int(row["case_id"]),
                "work_updated",
                metadata={
                    "work_id": int(work_id),
                    "before": {
                        "url": row["url"],
                        "title": row["title"],
                        "published_at": row["published_at"],
                    },
                    "after": {
                        "url": str(work["url"]),
                        "title": str(work.get("title") or ""),
                        "published_at": work.get("published_at") or None,
                    },
                },
                actor_user_id=actor_user_id,
                now=now,
            )
            self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {"id": int(work_id), "case_id": int(row["case_id"]), "updated_at": now}

    def delete_cooperation_work(
        self, work_id: int, *, actor_user_id: int | None
    ) -> dict[str, Any]:
        with self._conn:
            row = self._conn.execute(
                "SELECT * FROM cooperation_works WHERE id = ? AND deleted_at IS NULL",
                (int(work_id),),
            ).fetchone()
            if not row:
                return {"changed": False}
            now = utc_now()
            self._conn.execute(
                "UPDATE cooperation_works SET deleted_at = ?, deleted_by = ? WHERE id = ?",
                (now, actor_user_id, int(work_id)),
            )
            case = self._cooperation_case_locked(int(row["case_id"]))
            self._add_cooperation_event_locked(
                int(row["case_id"]),
                "work_removed",
                metadata={"work_id": int(work_id), "url": row["url"]},
                actor_user_id=actor_user_id,
                now=now,
            )
            if case:
                self._sync_cooperation_summary_locked(case["platform"], case["user_id"])
            return {"changed": True, "case_id": int(row["case_id"])}

    def delete_cooperation_case(self, case_id: int) -> dict[str, Any]:
        with self._conn:
            case = self._cooperation_case_locked(case_id)
            if not case:
                raise ValueError("合作记录不存在")
            case_id = int(case_id)
            counts = self._conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM cooperation_events WHERE case_id = ?) AS events,
                    (SELECT COUNT(*) FROM cooperation_works WHERE case_id = ?) AS works,
                    (SELECT COUNT(*) FROM cooperation_works
                     WHERE case_id = ? AND deleted_at IS NULL) AS active_works,
                    (SELECT COUNT(*) FROM cooperation_attachments WHERE case_id = ?) AS attachments,
                    (SELECT COUNT(*) FROM cooperation_attachments
                     WHERE case_id = ? AND deleted_at IS NULL) AS active_attachments
                """,
                (case_id, case_id, case_id, case_id, case_id),
            ).fetchone()
            attachment_rows = self._conn.execute(
                "SELECT storage_key FROM cooperation_attachments WHERE case_id = ?",
                (case_id,),
            ).fetchall()
            self._conn.execute(
                "DELETE FROM cooperation_attachments WHERE case_id = ?", (case_id,)
            )
            self._conn.execute(
                "DELETE FROM cooperation_works WHERE case_id = ?", (case_id,)
            )
            self._conn.execute(
                "DELETE FROM cooperation_events WHERE case_id = ?", (case_id,)
            )
            self._conn.execute(
                "DELETE FROM cooperation_cases WHERE id = ?", (case_id,)
            )
            remaining = self._conn.execute(
                "SELECT COUNT(*) AS n FROM cooperation_cases "
                "WHERE platform = ? AND user_id = ?",
                (case["platform"], case["user_id"]),
            ).fetchone()
            reset = int(remaining["n"] or 0) == 0
            if reset:
                self._conn.execute(
                    "UPDATE creators SET cooperation_reset_at = ? "
                    "WHERE platform = ? AND user_id = ?",
                    (utc_now(), case["platform"], case["user_id"]),
                )
            summary = self._sync_cooperation_summary_locked(
                case["platform"], case["user_id"]
            )
        return {
            "case_id": case_id,
            "platform": case["platform"],
            "user_id": case["user_id"],
            "seq": int(case["seq"]),
            "status": case["status"],
            "reset": reset,
            "storage_keys": [row["storage_key"] for row in attachment_rows],
            "impact": {
                "events": int(counts["events"] or 0),
                "works": int(counts["works"] or 0),
                "active_works": int(counts["active_works"] or 0),
                "attachments": int(counts["attachments"] or 0),
                "active_attachments": int(counts["active_attachments"] or 0),
            },
            "summary": summary,
        }

    def cooperation_history(
        self, platform: str, user_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        case = self._latest_cooperation_case_locked(platform, user_id)
        if not case:
            return []
        rows = self._conn.execute(
            """
            SELECT e.*, COALESCE(u.username, '') AS actor_username
            FROM cooperation_events e
            LEFT JOIN users u ON u.id = e.actor_user_id
            WHERE e.case_id = ? ORDER BY e.id DESC LIMIT ?
            """,
            (int(case["id"]), max(1, min(100, int(limit)))),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                metadata = json.loads(row["metadata"] or "{}")
            except (TypeError, json.JSONDecodeError):
                metadata = {}
            result.append({
                "id": int(row["id"]),
                "case_id": int(row["case_id"]),
                "ts": row["created_at"],
                "from_status": str(row["status_from"] or ""),
                "to_status": str(row["status_to"] or ""),
                "event_type": str(row["event_type"] or ""),
                "note": str(row["note"] or ""),
                "auto": bool(metadata.get("auto")),
                "batch": False,
                "actor_username": row["actor_username"] or "",
            })
        return result
