# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class ReviewsMixin:
    def update_review(
        self,
        round_id: int,
        platform: str,
        user_id: str,
        status: str | None = None,
        cooperation_status: str | None = None,
        match_direction: str | None = None,
        tags_manual: str | None = None,
        remark: str | None = None,
        expected_updated_at: str | None = None,
        expected_status: str | None = None,
        expected_cooperation_status: str | None = None,
        expected_cooperation_updated_at: str | None = None,
        claim_user_id: int | None = None,
    ) -> None:
        updates: dict[str, Any] = {}
        new_status: str | None = None
        if status is not None:
            new_status = normalize_status(status)
            updates["status"] = new_status
        if match_direction is not None:
            updates["match_direction"] = match_direction
        if tags_manual is not None:
            updates["tags_manual"] = tags_manual
        if remark is not None:
            updates["remark"] = remark
        updates = {key: value for key, value in updates.items() if key in REVIEW_FIELDS}
        if not updates and cooperation_status is None:
            return
        sets = ""
        values: list[Any] = []
        where = "round_id = ? AND platform = ? AND user_id = ?"
        if updates:
            updates["updated_at"] = utc_now()
            sets = ", ".join(f"{key} = ?" for key in updates)
            values = [*updates.values(), round_id, platform, user_id]
            if expected_updated_at is not None:
                where += " AND updated_at = ?"
                values.append(expected_updated_at)
            if expected_status is not None:
                expected = normalize_status(expected_status, default="")
                if not expected:
                    raise ValueError("无效的期望状态")
                where += " AND status = ?"
                values.append(expected)
        if cooperation_status is not None and not str(cooperation_status or "").strip():
            raise ValueError("合作状态不能为空，请使用已取消结束合作")
        with self._conn:
            if cooperation_status is not None:
                self._update_cooperation_locked(
                    platform,
                    user_id,
                    cooperation_status,
                    expected_status=expected_cooperation_status,
                    expected_updated_at=expected_cooperation_updated_at,
                    claim_user_id=claim_user_id,
                    allow_adoption=new_status == "adopted",
                )
            if updates:
                current_status: str | None = None
                if status is not None:
                    current = self._conn.execute(
                        "SELECT status FROM creator_rounds "
                        "WHERE round_id = ? AND platform = ? AND user_id = ?",
                        (round_id, platform, user_id),
                    ).fetchone()
                    current_status = current["status"] if current else None
                cur = self._conn.execute(
                    f"UPDATE creator_rounds SET {sets} WHERE {where}",
                    values,
                )
                if (expected_updated_at is not None or expected_status is not None) and cur.rowcount == 0:
                    raise ValueError("数据已被其他人更新，请刷新后重试")
                if claim_user_id is not None:
                    self._conn.execute(
                        "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                        "ON CONFLICT(platform, user_id) DO NOTHING",
                        (platform, user_id),
                    )
                    self._conn.execute(
                        "UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
                        "WHERE platform = ? AND user_id = ? AND follow_up_user_id IS NULL",
                        (claim_user_id, utc_now(), platform, user_id),
                    )
                if status is not None:
                    if (
                        new_status == "adopted"
                        and current_status != "adopted"
                        and cooperation_status is None
                    ):
                        self._ensure_cooperation_enrolled_locked(platform, user_id)
        if tags_manual is not None:
            self._refresh_search_row(round_id, platform, user_id)

    def bulk_update_review(
        self,
        round_id: int,
        items: Iterable[Any],
        status: str | None = None,
        cooperation_status: str | None = None,
        match_direction: str | None = None,
        tags_manual: str | None = None,
        remark: str | None = None,
        claim_user_id: int | None = None,
        set_owner: bool = False,
        owner_user_id: int | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        new_status = normalize_status(status) if status is not None else None
        new_cooperation = (
            normalize_cooperation_status(cooperation_status, default="")
            if cooperation_status is not None
            else None
        )
        if cooperation_status is not None:
            if not new_cooperation:
                raise ValueError("合作状态不能为空，请使用已取消结束合作")
            if new_cooperation not in COOPERATION_OPEN_CODES:
                raise ValueError("批量只能更新进行中的合作状态")
        if status is not None:
            updates["status"] = new_status
        if match_direction is not None:
            updates["match_direction"] = match_direction
        if tags_manual is not None:
            updates["tags_manual"] = tags_manual
        if remark is not None:
            updates["remark"] = remark
        updates = {key: value for key, value in updates.items() if key in REVIEW_FIELDS}
        if not updates and cooperation_status is None and not set_owner:
            return {
                "changed": 0,
                "conflicts": [],
                "enrolled": [],
                "cooperation_changes": [],
            }
        if updates:
            updates["updated_at"] = utc_now()
        sets = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values())
        item_list = [
            item if isinstance(item, dict) else {"platform": item[0], "user_id": item[1]}
            for item in items
        ]
        changed = 0
        conflicts: list[dict[str, Any]] = []
        enrolled: list[dict[str, str]] = []
        cooperation_changes: list[dict[str, Any]] = []
        with self._conn:
            for item in item_list:
                platform = str(item["platform"])
                user_id = str(item["user_id"])
                current = self._conn.execute(
                    "SELECT status, updated_at FROM creator_rounds "
                    "WHERE round_id = ? AND platform = ? AND user_id = ?",
                    (round_id, platform, user_id),
                ).fetchone()
                creator = self._conn.execute(
                    "SELECT cooperation_status, cooperation_updated_at, cooperation_count "
                    "FROM creators WHERE platform = ? AND user_id = ?",
                    (platform, user_id),
                ).fetchone()
                conflict_reason = ""
                if current is None:
                    conflict_reason = "missing"
                elif (
                    updates
                    and item.get("expected_updated_at") is not None
                    and current["updated_at"] != item["expected_updated_at"]
                ):
                    conflict_reason = "updated_at"
                elif (
                    updates
                    and item.get("expected_status") is not None
                    and current["status"] != normalize_status(item["expected_status"], default="")
                ):
                    conflict_reason = "status"
                if cooperation_status is not None and not conflict_reason:
                    current_cooperation = (creator["cooperation_status"] if creator else None) or ""
                    current_cooperation_updated = creator["cooperation_updated_at"] if creator else None
                    if (
                        item.get("expected_cooperation_status") is not None
                        and current_cooperation != normalize_cooperation_status(
                            item["expected_cooperation_status"], default=""
                        )
                    ):
                        conflict_reason = "cooperation_status"
                    elif (
                        item.get("expected_cooperation_updated_at") is not None
                        and (current_cooperation_updated or "")
                        != item["expected_cooperation_updated_at"]
                    ):
                        conflict_reason = "cooperation_updated_at"
                    if not conflict_reason:
                        open_case = self._open_cooperation_case_locked(platform, user_id)
                        if not open_case and int(
                            (creator["cooperation_count"] if creator else 0) or 0
                        ) > 0:
                            conflict_reason = "no_open_case"
                        elif (
                            not open_case
                            and new_status != "adopted"
                            and not self._cooperation_eligible(platform, user_id)
                        ):
                            conflict_reason = "not_adopted"
                if conflict_reason:
                    conflicts.append({
                        "platform": platform,
                        "user_id": user_id,
                        "reason": conflict_reason,
                        "status": current["status"] if current else None,
                        "updated_at": current["updated_at"] if current else None,
                        "cooperation_status": (creator["cooperation_status"] if creator else None) or "",
                        "cooperation_updated_at": creator["cooperation_updated_at"] if creator else None,
                    })
                    continue
                item_changed = False
                if updates:
                    where = "round_id = ? AND platform = ? AND user_id = ?"
                    where_params: list[Any] = [round_id, platform, user_id]
                    if item.get("expected_updated_at") is not None:
                        where += " AND updated_at = ?"
                        where_params.append(item["expected_updated_at"])
                    if item.get("expected_status") is not None:
                        where += " AND status = ?"
                        where_params.append(
                            normalize_status(item["expected_status"], default="")
                        )
                    cur = self._conn.execute(
                        f"UPDATE creator_rounds SET {sets} WHERE {where}",
                        [*values, *where_params],
                    )
                    if cur.rowcount == 0:
                        conflicts.append(
                            {
                                "platform": platform,
                                "user_id": user_id,
                                "reason": "updated_at",
                                "status": current["status"],
                                "updated_at": current["updated_at"],
                            }
                        )
                        continue
                    item_changed = item_changed or cur.rowcount > 0
                    if status is not None:
                        previous_status = current["status"] if current else None
                        if (
                            new_status == "adopted"
                            and previous_status != "adopted"
                            and cooperation_status is None
                        ):
                            enrollment = self._ensure_cooperation_enrolled_locked(
                                platform, user_id
                            )
                            if enrollment.get("enrolled"):
                                enrolled.append({
                                    "platform": platform,
                                    "user_id": user_id,
                                })
                                item_changed = True
                if cooperation_status is not None:
                    previous_status = current_cooperation
                    change = self._update_cooperation_locked(
                        platform,
                        user_id,
                        new_cooperation,
                        expected_status=(
                            item.get("expected_cooperation_status")
                            if item.get("expected_cooperation_status") is not None
                            else None
                        ),
                        expected_updated_at=(
                            item.get("expected_cooperation_updated_at")
                            if item.get("expected_cooperation_updated_at") is not None
                            else None
                        ),
                        claim_user_id=claim_user_id,
                    )
                    if change.get("changed"):
                        cooperation_changes.append({
                            "platform": platform,
                            "user_id": user_id,
                            "previous_status": previous_status,
                            "status": change.get("status") or "",
                            "cooperation_updated_at": change.get("cooperation_updated_at") or "",
                            "case_id": change.get("case_id"),
                        })
                        item_changed = True
                if set_owner:
                    self._conn.execute(
                        "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                        "ON CONFLICT(platform, user_id) DO NOTHING",
                        (platform, user_id),
                    )
                    now = utc_now()
                    cur = self._conn.execute(
                        "UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
                        "WHERE platform = ? AND user_id = ?",
                        (
                            owner_user_id,
                            now if owner_user_id is not None else None,
                            platform,
                            user_id,
                        ),
                    )
                    item_changed = item_changed or cur.rowcount > 0
                elif claim_user_id is not None:
                    self._conn.execute(
                        "INSERT INTO creators (platform, user_id) VALUES (?, ?) "
                        "ON CONFLICT(platform, user_id) DO NOTHING",
                        (platform, user_id),
                    )
                    cur = self._conn.execute(
                        "UPDATE creators SET follow_up_user_id = ?, followed_at = ? "
                        "WHERE platform = ? AND user_id = ? AND follow_up_user_id IS NULL",
                        (claim_user_id, utc_now(), platform, user_id),
                    )
                    item_changed = item_changed or cur.rowcount > 0
                if item_changed:
                    changed += 1
        if tags_manual is not None:
            for item in item_list:
                self._refresh_search_row(round_id, item["platform"], item["user_id"])
        return {
            "changed": changed,
            "conflicts": conflicts,
            "enrolled": enrolled,
            "cooperation_changes": cooperation_changes,
        }
