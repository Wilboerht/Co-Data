# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class LeadsMatchingMixin:
    def apply_lead_matches(
        self, matches: list[dict[str, Any]], *, actor_id: int | None = None
    ) -> dict[str, int]:
        stats = {"matched": 0, "updated": 0, "attempts": 0, "skipped": 0}
        now = utc_now()
        if not matches:
            return stats
        audit_events: list[dict[str, Any]] = []
        with self._conn:
            for match in matches:
                lead_id = int(match["lead_id"])
                row = self._conn.execute(
                    "SELECT * FROM leads WHERE id = ?", (lead_id,)
                ).fetchone()
                if not row:
                    stats["skipped"] += 1
                    continue
                if row["status"] not in ("unverified", "verifying"):
                    stats["skipped"] += 1
                    continue
                platform = str(match.get("platform") or row["platform"] or "xhs")
                user_id = str(match.get("user_id") or "").strip()
                if not user_id:
                    stats["skipped"] += 1
                    continue
                match_account = str(match.get("account_id") or user_id).strip() or user_id
                confidence = str(match.get("confidence") or "matched")
                overwrite = (
                    bool(match.get("overwrite"))
                    and not row["matched_user_id"]
                    and row["status"] == "unverified"
                    and not row["converted_at"]
                )
                creator_nickname = str(match.get("nickname") or "").strip()
                creator_profile = str(match.get("profile_url") or "").strip()
                creator_raw = match.get("raw_json")
                _, resolved_handle = split_platform_identity(
                    platform,
                    match_account,
                    creator_profile,
                )
                creator_handle = normalize_account_id(
                    platform, str(match.get("handle") or "")
                )
                if str(user_id).startswith("import:"):
                    candidate_account = resolved_handle or match_account
                    candidate_handle = resolved_handle or creator_handle or match_account
                else:
                    candidate_account = user_id
                    candidate_handle = resolved_handle or creator_handle or ""
                current_account = str(row["account_id"] or "").strip()
                current_handle = str(row["platform_handle"] or "").strip()
                current_identity = str(row["identity_status"] or "unverified")
                current_confidence = str(row["identity_confidence"] or "")
                current_provider = str(row["identity_provider"] or "")
                provider_verified = (
                    current_identity == "verified"
                    and current_provider not in ("", "match")
                )
                # Local matching may only link; it must not silently replace an
                # identity that a provider or a human already verified.
                if provider_verified and current_account != candidate_account:
                    stats["skipped"] += 1
                    continue
                if (
                    confidence == "platform_handle"
                    and current_account
                    and current_account != candidate_account
                ):
                    stats["skipped"] += 1
                    continue
                strong = confidence == "account_id" or (
                    confidence == "platform_handle" and not current_account
                )
                account_id = current_account
                handle = current_handle
                identity_status = current_identity
                identity_confidence = current_confidence
                identity_provider = current_provider
                identity_checked_at = row["identity_checked_at"]
                identity_note = str(row["identity_note"] or "")
                if strong and not provider_verified:
                    account_id = candidate_account
                    handle = candidate_handle or current_handle
                    identity_status = "verified"
                    identity_confidence = confidence
                    identity_provider = "match"
                    identity_checked_at = now
                    identity_note = "本地达人匹配"
                elif not provider_verified:
                    if not account_id:
                        account_id = candidate_account
                    if not handle:
                        handle = candidate_handle
                nickname = row["nickname"] or ""
                raw_json = row["raw_json"] or ""
                if overwrite and creator_nickname:
                    nickname = creator_nickname
                if overwrite and isinstance(creator_raw, str) and creator_raw.strip():
                    raw_json = creator_raw
                changed = nickname != (row["nickname"] or "") or raw_json != (row["raw_json"] or "")
                current_profile = row["profile_url"] or ""
                if overwrite and creator_profile:
                    profile_url = creator_profile
                elif not current_profile:
                    profile_url = creator_profile
                else:
                    profile_url = current_profile
                if account_id != (row["account_id"] or ""):
                    changed = True
                if handle != (row["platform_handle"] or ""):
                    changed = True
                if profile_url != current_profile:
                    changed = True
                if identity_status != current_identity:
                    changed = True
                if identity_confidence != current_confidence:
                    changed = True
                if identity_provider != current_provider:
                    changed = True
                matched_round_id = match.get("round_id")
                if (
                    row["matched_user_id"] == user_id
                    and row["matched_round_id"] is not None
                    and matched_round_id is not None
                    and int(row["matched_round_id"]) > int(matched_round_id)
                ):
                    matched_round_id = int(row["matched_round_id"])
                conflict_conditions: list[str] = []
                conflict_params: list[Any] = [platform]
                if account_id and account_id != (row["account_id"] or ""):
                    conflict_conditions.append("account_id = ?")
                    conflict_params.append(account_id)
                if handle and handle != (row["platform_handle"] or ""):
                    conflict_conditions.append("platform_handle = ?")
                    conflict_params.append(handle)
                if profile_url and profile_url != (row["profile_url"] or ""):
                    conflict_conditions.append("profile_url = ?")
                    conflict_params.append(profile_url)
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
                        stats["skipped"] += 1
                        continue
                cur = self._conn.execute(
                    """
                    UPDATE leads SET nickname = ?, account_id = ?, platform_handle = ?,
                        profile_url = ?, raw_json = ?, matched_platform = ?, matched_user_id = ?,
                        matched_round_id = ?, matched_at = ?, match_confidence = ?,
                        identity_status = ?, identity_confidence = ?,
                        identity_provider = ?, identity_checked_at = ?,
                        identity_note = ?, updated_at = ?
                    WHERE id = ? AND status IN ('unverified', 'verifying')
                    """,
                    (
                        nickname,
                        account_id,
                        handle,
                        profile_url,
                        raw_json,
                        platform,
                        user_id,
                        matched_round_id,
                        now,
                        match.get("confidence") or "",
                        identity_status,
                        identity_confidence,
                        identity_provider,
                        identity_checked_at,
                        identity_note,
                        now if changed else (row["updated_at"] or now),
                        lead_id,
                    ),
                )
                if cur.rowcount == 0:
                    stats["skipped"] += 1
                    continue
                duplicate_attempt = self._conn.execute(
                    """
                    SELECT 1 FROM lead_attempts
                    WHERE lead_id = ? AND status = 'matched'
                      AND candidate_user_id = ?
                      AND COALESCE(round_id, -1) = COALESCE(?, -1)
                    LIMIT 1
                    """,
                    (lead_id, user_id, matched_round_id),
                ).fetchone()
                if not duplicate_attempt:
                    self._conn.execute(
                        """
                        INSERT INTO lead_attempts
                        (lead_id, provider, query, candidate_user_id, candidate_nickname,
                         candidate_profile_url, confidence, status, round_id, created_by,
                         created_at)
                        VALUES (?, 'round', ?, ?, ?, ?, ?, 'matched', ?, ?, ?)
                        """,
                        (
                            lead_id,
                            user_id,
                            user_id,
                            creator_nickname,
                            creator_profile,
                            match.get("confidence") or "",
                            matched_round_id,
                            actor_id,
                            now,
                        ),
                    )
                    stats["attempts"] += 1
                if matched_round_id is not None:
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO lead_rounds
                        (lead_id, round_id, source_keywords, raw_title, data_round,
                         sample_notes, sample_likes, sample_collected, sample_comments,
                         sample_interactions, updated_at)
                        VALUES (?, ?, '[]', ?, '', 0, 0, 0, 0, 0, ?)
                        """,
                        (lead_id, int(matched_round_id), row["raw_title"] or "", now),
                    )
                if changed and overwrite:
                    audit_events.append(
                        {
                            "lead_id": lead_id,
                            "platform": platform,
                            "user_id": user_id,
                            "round_id": matched_round_id,
                            "confidence": match.get("confidence") or "",
                        }
                    )
                stats["matched"] += 1
                if changed:
                    stats["updated"] += 1
        for event in audit_events:
            self.audit(
                actor_id,
                "lead.match_overwrite",
                f"lead:{event['lead_id']}",
                details=event,
            )
        return stats

    def apply_lead_suggestions(
        self, suggestions: list[dict[str, Any]], *, actor_id: int | None = None
    ) -> int:
        inserted = 0
        now = utc_now()
        if not suggestions:
            return inserted
        with self._conn:
            for suggestion in suggestions:
                lead_id = int(suggestion["lead_id"])
                row = self._conn.execute(
                    "SELECT status, account_id, matched_user_id FROM leads WHERE id = ?",
                    (lead_id,),
                ).fetchone()
                if not row or row["status"] not in ("unverified", "verifying"):
                    continue
                if row["account_id"] or row["matched_user_id"]:
                    continue
                user_id = str(suggestion.get("user_id") or "")
                round_id = suggestion.get("round_id")
                existing = self._conn.execute(
                    """
                    SELECT 1 FROM lead_attempts
                    WHERE lead_id = ? AND status = 'suggested' AND provider = 'round'
                      AND candidate_user_id = ?
                      AND COALESCE(round_id, -1) = COALESCE(?, -1)
                    LIMIT 1
                    """,
                    (lead_id, user_id, round_id),
                ).fetchone()
                if existing:
                    continue
                self._conn.execute(
                    """
                    INSERT INTO lead_attempts
                    (lead_id, provider, query, candidate_user_id, candidate_nickname,
                     candidate_profile_url, confidence, status, round_id, created_by,
                     created_at)
                    VALUES (?, 'round', ?, ?, ?, ?, 'nickname', 'suggested', ?, ?, ?)
                    """,
                    (
                        lead_id,
                        user_id,
                        user_id,
                        suggestion.get("nickname") or "",
                        suggestion.get("profile_url") or "",
                        round_id,
                        actor_id,
                        now,
                    ),
                )
                inserted += 1
        return inserted

    def dedupe_leads(self, *, apply: bool = False) -> dict[str, Any]:
        if apply:
            self.normalize_lead_identities()
        rows = [
            dict(row)
            for row in self._conn.execute(
                "SELECT * FROM leads ORDER BY id"
            ).fetchall()
        ]
        identity_updates = 0
        original_identities: dict[int, tuple[str, str, str]] = {}
        for index, row in enumerate(rows):
            platform = str(row.get("platform") or "xhs")
            original = (
                str(row.get("account_id") or ""),
                str(row.get("platform_handle") or ""),
                str(row.get("profile_url") or ""),
            )
            account, profile = normalize_identity(
                platform, original[0], original[2]
            )
            handle = normalize_account_id(platform, original[1])
            original_identities[index] = original
            if (account, handle, profile) != original:
                identity_updates += 1
            row["account_id"] = account
            row["platform_handle"] = handle
            row["profile_url"] = profile
        parents = list(range(len(rows)))

        def find(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        def union(first: int, second: int) -> None:
            root_a, root_b = find(first), find(second)
            if root_a != root_b:
                parents[max(root_a, root_b)] = min(root_a, root_b)

        account_seen: dict[tuple[str, str], int] = {}
        handle_seen: dict[tuple[str, str], int] = {}
        profile_seen: dict[tuple[str, str], int] = {}
        for index, row in enumerate(rows):
            platform = str(row.get("platform") or "xhs")
            account = str(row.get("account_id") or "")
            handle = str(row.get("platform_handle") or "")
            profile = str(row.get("profile_url") or "")
            if account:
                key = (platform, account)
                if key in account_seen:
                    union(index, account_seen[key])
                else:
                    account_seen[key] = index
            if handle:
                key = (platform, handle)
                if key in handle_seen:
                    union(index, handle_seen[key])
                else:
                    handle_seen[key] = index
            if profile:
                key = (platform, profile)
                if key in profile_seen:
                    union(index, profile_seen[key])
                else:
                    profile_seen[key] = index

        groups: dict[int, list[int]] = {}
        for index in range(len(rows)):
            groups.setdefault(find(index), []).append(index)
        status_rank = {"converted": 0, "verifying": 1, "unverified": 2, "duplicate": 3}
        report: dict[str, Any] = {
            "groups": 0,
            "duplicates": 0,
            "merged_rounds": 0,
            "conflict_groups": 0,
            "identity_updates": identity_updates,
            "samples": [],
        }
        now = utc_now()
        grouped_indices: set[int] = set()
        with self._conn:
            for members in groups.values():
                if len(members) < 2:
                    continue
                grouped_indices.update(members)
                members.sort(
                    key=lambda index: (
                        status_rank.get(str(rows[index].get("status") or ""), 4),
                        rows[index].get("created_at") or "",
                        rows[index]["id"],
                    )
                )
                primary = rows[members[0]]
                duplicates = [rows[index] for index in members[1:]]
                report["groups"] += 1
                report["duplicates"] += len(duplicates)
                conflicts = [
                    field
                    for field in (
                        "nickname",
                        "account_id",
                        "platform_handle",
                        "profile_url",
                        "owner_user_id",
                    )
                    if primary.get(field)
                    and any(
                        item.get(field)
                        and item.get(field) != primary.get(field)
                        for item in duplicates
                    )
                ]
                if conflicts:
                    report["conflict_groups"] += 1
                if len(report["samples"]) < 10:
                    report["samples"].append(
                        {
                            "keep": primary["id"],
                            "drop": [item["id"] for item in duplicates],
                            "platform": primary["platform"],
                            "account_id": primary.get("account_id") or "",
                            "conflicts": conflicts,
                        }
                    )
                if not apply:
                    continue
                converted = next(
                    (item for item in [primary, *duplicates] if item.get("status") == "converted"),
                    None,
                )
                merged = dict(primary)
                for field in ("nickname", "account_id", "platform_handle", "profile_url", "raw_title", "raw_json"):
                    if not merged.get(field):
                        merged[field] = next(
                            (item[field] for item in duplicates if item.get(field)), ""
                        )
                if merged.get("owner_user_id") is None:
                    merged["owner_user_id"] = next(
                        (
                            item["owner_user_id"]
                            for item in duplicates
                            if item.get("owner_user_id") is not None
                        ),
                        None,
                    )
                if merged.get("source_round_id") is None:
                    merged["source_round_id"] = next(
                        (
                            item["source_round_id"]
                            for item in duplicates
                            if item.get("source_round_id") is not None
                        ),
                        None,
                    )
                verified_identity = next(
                    (
                        item
                        for item in [primary, *duplicates]
                        if item.get("identity_status") == "verified"
                    ),
                    None,
                )
                if verified_identity:
                    for field in (
                        "identity_status",
                        "identity_confidence",
                        "identity_provider",
                        "identity_checked_at",
                        "identity_note",
                    ):
                        merged[field] = verified_identity.get(field)
                matched_source = next(
                    (
                        item
                        for item in [primary, *duplicates]
                        if item.get("matched_user_id")
                    ),
                    None,
                )
                if matched_source:
                    for field in (
                        "matched_platform",
                        "matched_user_id",
                        "matched_round_id",
                        "matched_at",
                        "match_confidence",
                    ):
                        if not merged.get(field):
                            merged[field] = matched_source.get(field)
                if converted:
                    merged["status"] = "converted"
                    merged["converted_platform"] = converted.get("converted_platform")
                    merged["converted_user_id"] = converted.get("converted_user_id")
                    merged["converted_at"] = converted.get("converted_at")
                for duplicate in duplicates:
                    self._conn.execute(
                        """
                        UPDATE leads SET status = 'duplicate',
                            matched_platform = NULL, matched_user_id = NULL,
                            matched_round_id = NULL, matched_at = NULL,
                            match_confidence = NULL,
                            conversion_lock = NULL, conversion_locked_at = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, duplicate["id"]),
                    )
                self._conn.execute(
                    """
                    UPDATE leads SET nickname = ?, account_id = ?, platform_handle = ?,
                        profile_url = ?, raw_title = ?, raw_json = ?,
                        owner_user_id = ?, source_round_id = ?, status = ?,
                        converted_platform = ?, converted_user_id = ?, converted_at = ?,
                        identity_status = ?, identity_confidence = ?, identity_provider = ?,
                        identity_checked_at = ?, identity_note = ?,
                        matched_platform = ?, matched_user_id = ?, matched_round_id = ?,
                        matched_at = ?, match_confidence = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        merged.get("nickname") or "",
                        merged.get("account_id") or "",
                        merged.get("platform_handle") or "",
                        merged.get("profile_url") or "",
                        merged.get("raw_title") or "",
                        merged.get("raw_json") or "",
                        merged.get("owner_user_id"),
                        merged.get("source_round_id"),
                        merged.get("status") or "unverified",
                        merged.get("converted_platform"),
                        merged.get("converted_user_id"),
                        merged.get("converted_at"),
                        merged.get("identity_status") or "unverified",
                        merged.get("identity_confidence") or "",
                        merged.get("identity_provider") or "",
                        merged.get("identity_checked_at"),
                        merged.get("identity_note") or "",
                        merged.get("matched_platform"),
                        merged.get("matched_user_id"),
                        merged.get("matched_round_id"),
                        merged.get("matched_at"),
                        merged.get("match_confidence"),
                        now,
                        primary["id"],
                    ),
                )
                for duplicate in duplicates:
                    rows_moved = self._conn.execute(
                        """
                        INSERT OR IGNORE INTO lead_rounds
                        (lead_id, round_id, source_keywords, raw_title, data_round,
                         top_note_id, sample_notes, sample_likes, sample_collected,
                         sample_comments, sample_interactions, updated_at)
                        SELECT ?, round_id, source_keywords, raw_title, data_round,
                               top_note_id, sample_notes, sample_likes, sample_collected,
                               sample_comments, sample_interactions, updated_at
                        FROM lead_rounds WHERE lead_id = ?
                        """,
                        (primary["id"], duplicate["id"]),
                    )
                    report["merged_rounds"] += max(0, rows_moved.rowcount)
                    self._conn.execute(
                        "DELETE FROM lead_rounds WHERE lead_id = ?", (duplicate["id"],)
                    )
                    self._conn.execute(
                        "UPDATE lead_attempts SET lead_id = ? WHERE lead_id = ?",
                        (primary["id"], duplicate["id"]),
                    )
                    self._conn.execute(
                        "UPDATE lead_identity_events SET lead_id = ? WHERE lead_id = ?",
                        (primary["id"], duplicate["id"]),
                    )
                    self._conn.execute(
                        """
                        UPDATE leads SET status = 'duplicate',
                            matched_platform = NULL, matched_user_id = NULL,
                            matched_round_id = NULL, matched_at = NULL,
                            match_confidence = NULL,
                            conversion_lock = NULL, conversion_locked_at = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, duplicate["id"]),
                    )
            if apply:
                for index, row in enumerate(rows):
                    if index in grouped_indices:
                        continue
                    account, handle, profile = (
                        row.get("account_id") or "",
                        row.get("platform_handle") or "",
                        row.get("profile_url") or "",
                    )
                    if (account, handle, profile) == original_identities[index]:
                        continue
                    self._conn.execute(
                        "UPDATE leads SET account_id = ?, platform_handle = ?, "
                        "profile_url = ? WHERE id = ?",
                        (account, handle, profile, int(row["id"])),
                    )
        if apply:
            report["indexes"] = self.try_create_lead_unique_indexes()
        return report
