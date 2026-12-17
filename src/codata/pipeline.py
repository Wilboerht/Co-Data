from __future__ import annotations

import time
from typing import Any, Callable

from .api import XHS_COST
from .client import ProviderError
from .config import Settings
from .db import Database
from .matching import match_round_leads
from .normalize import utc_now
from .platforms import Registry, load_registry
from .providers import Provider, SearchResponse, build_provider, resolve_provider


class JobCancelled(RuntimeError):
    """Raised when another request cancels the active job."""


def _fatal_provider_error(exc: ProviderError) -> bool:
    return getattr(exc, "status", None) in {401, 402, 403} or getattr(exc, "code", None) == 1001


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        api: Any | None = None,
        client: Any | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.client = client
        self.api = api
        self.provider: Provider | None = None
        self._provider_pool: list[Provider] = []
        self._target_cleanup: (
            tuple[int, int, set[str]] | None
        ) = None
        self._target_stubs: set[tuple[str, str]] = set()
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for provider in self._provider_pool:
            if provider is not self.provider:
                try:
                    provider.close()
                except Exception:
                    pass
        if self.provider is not None:
            self.provider.close()
        self._provider_pool = []

    def _cleanup_target_run(self) -> None:
        state = self._target_cleanup
        if state is None:
            return
        round_id, job_id, attempted = state
        self.db.discard_unattempted_note_hits(round_id, job_id, attempted)
        self.db.delete_unfetched_creators(self._target_stubs)
        self.db.cleanup_orphans(keep_enriched=True)
        self._target_cleanup = None
        self._target_stubs.clear()

    @staticmethod
    def estimate(
        keyword_count: int,
        pages: int,
        max_creators: int | None,
        unit_cost: int = XHS_COST,
    ) -> dict[str, int]:
        if keyword_count <= 0:
            return {"search_calls": 0, "user_calls": 0, "total_calls": 0, "tokens": 0}
        search_calls = max(0, keyword_count) * max(1, pages)
        user_calls = max_creators if max_creators is not None else search_calls * 10
        return {
            "search_calls": search_calls,
            "user_calls": max(0, user_calls),
            "total_calls": search_calls + max(0, user_calls),
            "tokens": (search_calls + max(0, user_calls)) * int(unit_cost),
        }

    def estimate_for(
        self,
        provider: Provider,
        keyword_count: int,
        pages: int,
        max_creators: int | None,
    ) -> dict[str, Any]:
        if keyword_count <= 0:
            return {
                "search_calls": 0,
                "user_calls": 0,
                "total_calls": 0,
                "tokens": 0,
                "provider": provider.provider_id,
            }
        search_calls = max(0, keyword_count) * max(1, pages)
        page_size = max(1, int(getattr(provider, "search_page_size", 10) or 10))
        user_calls = (
            max_creators
            if max_creators is not None
            else search_calls * page_size
        )
        total_calls = search_calls + max(0, user_calls)
        return {
            "search_calls": search_calls,
            "user_calls": max(0, user_calls),
            "total_calls": total_calls,
            "tokens": search_calls * provider.search_cost_tokens
            + max(0, user_calls) * provider.user_cost_tokens,
            "provider": provider.provider_id,
        }

    def run_round(
        self,
        round_id: int,
        job_id: int | None = None,
        refresh_users: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        round_row = self.db.get_round(round_id)
        if not round_row:
            raise ValueError(f"轮次不存在: {round_id}")
        if round_row.get("archived_at"):
            raise ValueError("已归档轮次不能运行采集，请先恢复")
        if job_id is None:
            job_id = self.db.claim_job(
                round_id,
                getattr(self.settings, "max_active_jobs", None),
                getattr(self.settings, "job_stale_minutes", 30),
            )
        current_job = self.db.get_job(job_id)
        if not current_job:
            raise ValueError(f"任务记录不存在: {job_id}")
        if int(current_job.get("round_id") or 0) != int(round_id):
            raise ValueError(f"任务 #{job_id} 不属于轮次 #{round_id}")
        if current_job.get("status") not in ("pending", "running"):
            raise JobCancelled("任务已结束，不能重复执行")
        self._active_job_id = job_id
        self._job_cost = self.db.sum_job_cost(job_id)
        self._round_cost = self.db.sum_round_cost(round_id)

        self.db.update_round(
            round_id,
            status="running",
            started_at=utc_now(),
            error=None,
            cost_tokens=self._round_cost,
        )
        self.db.update_job(
            job_id,
            status="running",
            stage="准备",
            started_at=utc_now(),
            error=None,
            cost=self._job_cost,
        )

        try:
            summary = self._run(round_id, round_row, job_id, refresh_users=refresh_users, force=force)
        except BaseException as exc:
            try:
                self._cleanup_target_run()
            except Exception:
                pass
            current = self.db.get_job(job_id)
            cancelled = isinstance(exc, (JobCancelled, KeyboardInterrupt)) or (
                current is not None and current.get("status") == "cancelled"
            )
            message = "任务已取消" if cancelled else str(exc)
            round_cost = self.db.sum_round_cost(round_id)
            job_cost = self.db.sum_job_cost(job_id)
            if current is None or current.get("status") in ("pending", "running"):
                self.db.finish_job(
                    job_id,
                    round_id,
                    status="cancelled" if cancelled else "failed",
                    stage="已取消" if cancelled else "失败",
                    error=message,
                    cost=job_cost,
                    round_cost=round_cost,
                    finished_at=utc_now(),
                )
            raise
        finally:
            self.close()
        return summary

    def _check_active(self, job_id: int) -> None:
        job = self.db.get_job(job_id)
        if not job:
            raise JobCancelled("任务记录不存在")
        if job.get("status") == "cancelled":
            raise JobCancelled("任务已取消")
        if job.get("status") not in ("pending", "running"):
            raise RuntimeError("任务已停止")
        self.db.update_job(job_id, heartbeat_at=utc_now())

    def _provider_candidates(
        self, platform: str, requested: str
    ) -> list[Provider]:
        fallback = bool(getattr(self, "_provider_fallback", True))
        if self.api is not None:
            provider, _ = resolve_provider(self.settings, platform, requested, api=self.api)
            return [provider]
        registry: Registry = load_registry(self.settings)
        if requested == "default":
            option = registry.default_provider(platform)
            if option is not None:
                options = [option]
                if fallback:
                    alternatives = [
                        item
                        for item in registry.options(platform)
                        if item.ready
                        and item.auto_eligible
                        and item.provider.id != option.provider.id
                    ]
                    alternatives.sort(
                        key=lambda item: (
                            item.search.price.tokens(
                                registry.usd_cny, registry.token_cny
                            ),
                            list(registry.platform(platform).providers).index(
                                item.provider.id
                            ),
                        )
                    )
                    options.extend(alternatives)
                return [
                    build_provider(self.settings, item, platform)
                    for item in options
                ]
        if requested not in {"auto", "cheapest", "default"}:
            option = registry.resolve(platform, requested)
            options = [option]
            if fallback:
                alternatives = [
                    item
                    for item in registry.options(platform)
                    if item.ready
                    and item.auto_eligible
                    and item.provider.id != option.provider.id
                ]
                alternatives.sort(
                    key=lambda item: (
                        item.search.price.tokens(registry.usd_cny, registry.token_cny),
                        list(registry.platform(platform).providers).index(
                            item.provider.id
                        ),
                    )
                )
                options.extend(alternatives)
            return [build_provider(self.settings, item, platform) for item in options]
        options = [
            option
            for option in registry.options(platform)
            if option.ready and option.auto_eligible
        ]
        options.sort(
            key=lambda option: (
                option.search.price.tokens(registry.usd_cny, registry.token_cny),
                list(registry.platform(platform).providers).index(option.provider.id),
            )
        )
        if not options:
            registry.resolve(platform, "auto")
        return [build_provider(self.settings, option, platform) for option in options]

    def _finish_completed_target(
        self,
        round_id: int,
        round_row: dict[str, Any],
        job_id: int,
        target_new: int,
        target_enriched: int,
    ) -> dict[str, Any]:
        job_cost = self.db.sum_job_cost(job_id)
        round_cost = self.db.sum_round_cost(round_id)
        self.db.update_job(job_id, progress_done=1, progress_total=1)
        if not self.db.finish_job(
            job_id,
            round_id,
            status="done",
            stage="完成（目标已完成，无需继续采集）",
            progress_done=1,
            cost=job_cost,
            round_cost=round_cost,
            finished_at=utc_now(),
        ):
            raise JobCancelled("任务已取消")
        summary = {
            "round_id": round_id,
            "provider": str(round_row.get("provider") or "auto"),
            "keywords": len(self.db.get_round_keywords(round_id)),
            "notes": self.db.round_summary(round_id)["notes"],
            "authors": 0,
            "creators": self.db.round_metrics(round_id)["creators"],
            "enriched": 0,
            "failed_calls": 0,
            "search_failed_calls": 0,
            "search_complete": True,
            "collection_mode": "target_new",
            "target_new": target_new,
            "target_enriched": target_enriched,
            "new_creators": 0,
            "target_reached": True,
            "partial_snapshot": False,
            "snapshot_updated": False,
            "failed_cost_estimate": 0,
            "cost_tokens": round_cost,
            "job_cost_tokens": job_cost,
            "leads_matched": 0,
            "leads_updated": 0,
            "leads_ambiguous": 0,
            "leads_suggested": 0,
            "estimate": {},
        }
        return summary

    def _run(
        self,
        round_id: int,
        round_row: dict[str, Any],
        job_id: int,
        refresh_users: bool,
        force: bool,
    ) -> dict[str, Any]:
        keywords = self.db.get_round_keywords(round_id)
        if not keywords:
            raise ValueError("该轮次没有启用中的关键词")

        platform = str(round_row.get("platform") or "xhs")
        requested = str(round_row.get("provider") or "auto")
        provider_fallback = bool(round_row.get("provider_fallback", 1))
        self._provider_fallback = provider_fallback
        pages = int(round_row.get("pages") or 1)
        max_creators = round_row.get("max_creators")
        max_creators = int(max_creators) if max_creators else None
        collection_mode = str(round_row.get("collection_mode") or "pages")
        target_new = max_creators if collection_mode == "target_new" else None
        if collection_mode == "target_new" and target_new is None:
            raise ValueError("目标新增达人模式需要填写目标人数")
        target_enriched_before = (
            self.db.target_new_count(round_id) if target_new is not None else 0
        )
        if target_new is not None and target_enriched_before >= target_new:
            return self._finish_completed_target(
                round_id, round_row, job_id, target_new, target_enriched_before
            )
        if target_new is not None:
            self.db.cleanup_target_stubs()
        existing_creator_ids = (
            self.db.existing_creator_keys(platform) if target_new is not None else set()
        )
        new_creator_ids: set[str] = set()
        attempted_new_ids: set[str] = set()
        successful_new_ids: set[str] = set()
        self._target_cleanup = (
            (round_id, job_id, attempted_new_ids)
            if target_new is not None
            else None
        )
        self._target_stubs = set()
        previous_creators = int(self.db.round_summary(round_id).get("creators") or 0)

        candidates = self._provider_candidates(platform, requested)
        if requested in {"auto", "cheapest", "default"} and len(candidates) > 1:
            candidates.sort(
                key=lambda candidate: self.estimate_for(
                    candidate, len(keywords), pages, max_creators
                )["tokens"]
            )
        self._provider_pool = candidates
        provider: Provider | None = None
        provider_index = 0
        estimate: dict[str, Any] = {}
        last_error: Exception | None = None
        for index, candidate in enumerate(candidates):
            candidate_estimate = self.estimate_for(candidate, len(keywords), pages, max_creators)
            try:
                self._check_balance(candidate_estimate, force=force, provider=candidate)
            except Exception as exc:
                last_error = exc
                candidate.close()
                if index == len(candidates) - 1:
                    raise
                continue
            provider = candidate
            provider_index = index
            estimate = candidate_estimate
            self.provider = candidate
            break
        if provider is None:
            raise last_error or ProviderError(None, "没有可用的采集服务商")

        def switch_provider(failed_index: int) -> tuple[Provider | None, int]:
            for index in range(failed_index + 1, len(candidates)):
                candidate = candidates[index]
                candidate_estimate = self.estimate_for(
                    candidate, len(keywords), pages, max_creators
                )
                try:
                    self._check_balance(
                        candidate_estimate, force=force, provider=candidate
                    )
                except Exception:
                    candidate.close()
                    continue
                self.provider = candidate
                return candidate, index
            return None, failed_index

        search_total = sum(int(row.get("pages") or pages) for row in keywords)
        self.db.update_job(
            job_id,
            stage="搜索新增达人" if target_new is not None else "搜索笔记",
            progress_done=0,
            progress_total=target_new if target_new is not None else search_total,
        )

        done = 0
        failures = 0
        search_failures = 0
        consecutive_failures = 0
        hit_count = 0
        target_reached = False
        for row in keywords:
            word = row["word"]
            keyword_pages = int(row.get("pages") or pages)
            search_state: dict[str, str] = {}
            page = 1
            while page <= keyword_pages:
                self._check_active(job_id)
                try:
                    response = self._call(
                        round_id,
                        platform,
                        "search",
                        lambda word=word, page=page, state=search_state: provider.search(word, page, state),
                        {"keyword": word, "page": page},
                        cost=provider.search_cost_tokens,
                        label=f"round{round_id}_{provider.provider_id}_search_{word}_{page}",
                        path=provider.search_path,
                        provider=provider.provider_id,
                        cost_native=provider.search_price,
                        provider_obj=provider,
                    )
                except ProviderError as exc:
                    failures += 1
                    search_failures += 1
                    consecutive_failures += 1
                    print(f"[search] {word} 第 {page} 页失败: {exc}")
                    if _fatal_provider_error(exc) or consecutive_failures >= 5:
                        replacement, replacement_index = switch_provider(provider_index)
                        if replacement is not None:
                            print(
                                f"[search] 切换服务商继续："
                                f"{provider.provider_id} -> {replacement.provider_id}"
                            )
                            provider = replacement
                            provider_index = replacement_index
                            consecutive_failures = 0
                            search_failures = max(0, search_failures - 1)
                            search_state = {}
                            page = 1
                            continue
                        raise
                    break
                if not isinstance(response, SearchResponse):
                    raise ProviderError(None, "搜索适配器返回了无效响应")
                items = response.items
                if response.state:
                    search_state = {
                        **search_state,
                        **{key: value for key, value in response.state.items() if value},
                    }
                with self.db.transaction():
                    for rank, item in enumerate(items, 1):
                        note, author = provider.normalize_search(item)
                        if not note.get("note_id"):
                            continue
                        if author:
                            if target_new is not None:
                                author_platform = str(
                                    author.get("platform") or platform
                                )
                                author_key = str(author.get("user_id") or "")
                                if author_key:
                                    self._target_stubs.add(
                                        (author_platform, author_key)
                                    )
                            self.db.upsert_creator_basic(
                                author,
                                commit=False,
                                marker_job_id=job_id if target_new is not None else None,
                            )
                        self.db.upsert_note(note, commit=False)
                        author_id = str(
                            note.get("author_id")
                            or (author or {}).get("user_id")
                            or ""
                        )
                        include_hit = bool(author_id)
                        if target_new is not None and author_id:
                            if author_id in existing_creator_ids:
                                include_hit = False
                            elif author_id in new_creator_ids:
                                include_hit = True
                            else:
                                new_creator_ids.add(author_id)
                                include_hit = True
                        if include_hit:
                            self.db.add_note_hit(
                                round_id,
                                note["platform"],
                                note["note_id"],
                                word,
                                page,
                                rank,
                                run_id=job_id,
                                commit=False,
                            )
                            hit_count += 1
                done += 1
                consecutive_failures = 0
                if target_new is not None:
                    self.db.update_job(
                        job_id,
                        stage=(
                            f"搜索新增达人 · 已发现 "
                            f"{len(new_creator_ids)} · 目标 {target_new}"
                        ),
                        progress_done=min(len(new_creator_ids), target_new),
                        progress_total=target_new,
                    )
                else:
                    self.db.update_job(job_id, progress_done=done)
                print(f"[search] {word} 第 {page} 页: {len(items)} 条")
                if response.has_more is False or not items:
                    break
                page += 1

        if done == 0 and keywords:
            raise RuntimeError("所有搜索页均失败，未采集到任何数据")

        stats = self.db.round_author_stats(round_id, run_id=job_id)
        to_fetch: list[dict[str, Any]] = []
        for entry in stats:
            if (
                target_new is None
                and max_creators is not None
                and len(to_fetch) >= max_creators
            ):
                break
            if not refresh_users and self.db.creator_is_fresh(
                entry["platform"], entry["user_id"], self.settings.cache_days
            ):
                continue
            to_fetch.append(entry)

        if target_new is not None and target_enriched_before >= target_new:
            to_fetch = []

        total_progress = done + len(to_fetch)
        self.db.update_job(
            job_id,
            stage="补全达人" if not search_failures else "搜索未完整，保留上一快照",
            progress_done=done,
            progress_total=total_progress,
        )

        enriched = 0
        entry_index = 0
        while entry_index < len(to_fetch):
            entry = to_fetch[entry_index]
            self._check_active(job_id)
            platform_code = entry["platform"]
            user_id = entry["user_id"]
            profile_url = entry.get("profile_url") or ""
            numeric_uid = (
                platform_code == "douyin"
                and str(user_id).strip().isdigit()
                and bool(getattr(provider, "supports_profile_by_id", False))
            )
            if target_new is not None:
                attempted_new_ids.add(str(user_id))
            try:
                payload = self._call(
                    round_id,
                    platform_code,
                    "user",
                    lambda user_id=user_id, profile_url=profile_url, numeric_uid=numeric_uid: (
                        provider.user_by_id(user_id)
                        if numeric_uid
                        else provider.user(user_id, profile_url)
                    ),
                    {"uid" if numeric_uid else "userId": user_id},
                    cost=provider.user_cost_tokens,
                    label=f"round{round_id}_{provider.provider_id}_user_{user_id}",
                    path=provider.user_path,
                    provider=provider.provider_id,
                    cost_native=provider.user_price,
                    provider_obj=provider,
                )
                creator = provider.normalize_user(payload, user_id)
                if not creator.get("user_id"):
                    creator["user_id"] = user_id
                self.db.upsert_creator(creator)
                resolved_user_id = str(creator.get("user_id") or "")
                if numeric_uid and resolved_user_id and resolved_user_id != user_id:
                    attempted_new_ids.add(resolved_user_id)
                    remapped = self.db.remap_note_authors(
                        platform_code, user_id, resolved_user_id
                    )
                    if remapped:
                        print(
                            f"[user] {user_id} -> {resolved_user_id}: "
                            f"updated {remapped} notes"
                        )
                if target_new is not None:
                    canonical_user_id = resolved_user_id or str(user_id)
                    if canonical_user_id not in existing_creator_ids:
                        successful_new_ids.add(canonical_user_id)
                enriched += 1
                consecutive_failures = 0
                print(f"[user] {creator.get('nickname') or user_id}: 粉丝 {creator.get('fans')}")
            except ProviderError as exc:
                failures += 1
                consecutive_failures += 1
                print(f"[user] {user_id} 失败: {exc}")
                if _fatal_provider_error(exc) or consecutive_failures >= 5:
                    replacement, replacement_index = switch_provider(provider_index)
                    if replacement is not None:
                        print(
                            f"[user] 切换服务商继续："
                            f"{provider.provider_id} -> {replacement.provider_id}"
                        )
                        provider = replacement
                        provider_index = replacement_index
                        consecutive_failures = 0
                        continue
                    raise
            except ValueError as exc:
                failures += 1
                consecutive_failures += 1
                print(f"[user] {user_id} 资料格式异常: {exc}")
                if consecutive_failures >= 5:
                    raise
            done += 1
            self.db.update_job(job_id, progress_done=done)
            entry_index += 1
            if (
                target_new is not None
                and target_enriched_before + len(successful_new_ids) >= target_new
            ):
                target_reached = True
                break

        if target_new is not None:
            self.db.discard_unattempted_note_hits(
                round_id, job_id, attempted_new_ids
            )

        search_complete = search_failures == 0
        self._check_active(job_id)
        empty_snapshot = hit_count == 0 and previous_creators > 0
        partial_snapshot = not search_complete and hit_count > 0
        snapshot_updated = (
            not empty_snapshot and (search_complete or partial_snapshot)
        )
        if snapshot_updated:
            if search_complete and target_new is None:
                self.db.prune_snapshot_creators(round_id, job_id)
            self.db.refresh_creator_rounds(round_id, run_id=job_id)
            if target_new is not None:
                self.db.mark_target_new_creators(
                    round_id, platform, successful_new_ids
                )
                self.db.cleanup_orphans()
            elif max_creators is not None:
                self.db.prune_round_creators(round_id, max_creators)
                self.db.cleanup_orphans()
            rows = self.db.round_metrics(round_id)["creators"]
        else:
            rows = self.db.round_metrics(round_id)["creators"]
        lead_matches = {"matched": 0, "updated": 0, "ambiguous": 0}
        if getattr(self.settings, "lead_match_enabled", True):
            self._check_active(job_id)
            try:
                lead_matches = match_round_leads(self.db, round_id)
            except Exception as exc:
                print(f"[lead-match] 轮次 {round_id} 匹配线索失败: {exc}")
                try:
                    self.db.audit(
                        None,
                        "lead.match_failed",
                        f"round:{round_id}",
                        details={"error": str(exc)},
                    )
                except Exception:
                    pass
        self._check_active(job_id)
        round_cost = self.db.sum_round_cost(round_id)
        job_cost = self.db.sum_job_cost(job_id)
        new_creator_count = len(new_creator_ids)
        target_enriched_total = (
            self.db.target_new_count(round_id) if target_new is not None else 0
        )
        target_reached = (
            target_new is not None and target_enriched_total >= target_new
        )
        if target_new is not None:
            target_label = (
                f"本轮补全成功 {target_enriched_total} / {target_new}"
                f"（本次 {enriched}，发现 {new_creator_count}）"
            )
            if target_reached:
                stage = f"完成（目标达成：{target_label}）"
            elif hit_count:
                stage = f"完成（未达目标：{target_label}，已保存新增结果）"
            else:
                stage = f"完成（未达目标：{target_label}）"
        elif empty_snapshot:
            stage = "完成（本次无搜索结果，已保留上一快照）"
        elif partial_snapshot:
            stage = f"完成（搜索失败 {search_failures} 次，已保存部分结果）"
        elif not search_complete:
            stage = f"完成（搜索失败 {search_failures} 次，已保留上一快照）"
        elif failures:
            stage = f"完成（失败 {failures} 次）"
        else:
            stage = "完成"
        updates: dict[str, Any] = {}
        if requested in {"auto", "cheapest", "default"}:
            updates["provider"] = requested
        elif provider.provider_id == requested:
            updates["provider"] = requested
        if snapshot_updated and search_complete and target_new is None:
            updates["latest_run_id"] = job_id
        with self.db.transaction():
            if not self.db.finish_job(
                job_id,
                round_id,
                status="done",
                stage=stage,
                progress_done=total_progress,
                cost=job_cost,
                round_cost=round_cost,
                finished_at=utc_now(),
            ):
                raise JobCancelled("任务已取消")
            self.db.update_round(round_id, **updates)
        self._target_cleanup = None
        self._target_stubs.clear()

        summary = {
            "round_id": round_id,
            "provider": provider.provider_id,
            "keywords": len(keywords),
            "notes": self.db.round_summary(round_id)["notes"],
            "authors": len(stats),
            "creators": rows,
            "enriched": enriched,
            "failed_calls": failures,
            "search_failed_calls": search_failures,
            "search_complete": search_complete,
            "collection_mode": collection_mode,
            "target_new": target_new,
            "target_enriched": target_enriched_total
            if target_new is not None
            else None,
            "new_creators": new_creator_count,
            "target_reached": target_reached
            if target_new is not None
            else None,
            "partial_snapshot": partial_snapshot,
            "snapshot_updated": snapshot_updated,
            "failed_cost_estimate": self.db.sum_failed_estimate(job_id),
            "cost_tokens": round_cost,
            "job_cost_tokens": job_cost,
            "leads_matched": int(lead_matches.get("matched") or 0),
            "leads_updated": int(lead_matches.get("updated") or 0),
            "leads_ambiguous": int(lead_matches.get("ambiguous") or 0),
            "leads_suggested": int(lead_matches.get("suggested") or 0),
            "estimate": estimate,
        }
        print(
            f"[done] 轮次 {round_id} ({provider.label}): 关键词 {len(keywords)} 个, "
            f"作者 {len(stats)} 个, 补全 {enriched} 个, 线索匹配 {summary['leads_matched']} 个, "
            f"花费 {job_cost} token"
        )
        return summary

    def _check_balance(
        self,
        estimate: dict[str, Any],
        force: bool,
        provider: Provider,
    ) -> None:
        if not getattr(provider, "supports_balance", True):
            return
        needed_tokens = int(estimate["tokens"])
        if needed_tokens <= 0:
            return
        try:
            balance = provider.balance()
        except Exception as exc:
            if force:
                return
            raise RuntimeError(f"无法查询余额，已停止采集：{exc}") from exc
        if balance.remaining_tokens is None:
            if force:
                return
            raise RuntimeError(
                f"{provider.label} 余额接口未返回剩余额度，已停止采集；"
                "确认后可在任务详情勾选“跳过余额检查”重试。"
            )
        if balance.remaining_tokens < needed_tokens and not force:
            raise RuntimeError(
                f"{provider.label} 余额不足：{balance.text}，预计需要 {needed_tokens} token。"
                "请充值或确认余额后再试，或在任务详情勾选“跳过余额检查”。"
            )

    def _call(
        self,
        round_id: int,
        platform: str,
        kind: str,
        fn: Callable[[], Any],
        params: dict[str, Any],
        cost: int,
        label: str,
        path: str,
        provider: str = "dataflow",
        cost_native: Any = None,
        provider_obj: Any = None,
    ) -> Any:
        start = time.monotonic()
        try:
            result = fn()
        except ProviderError as exc:
            duration = int((time.monotonic() - start) * 1000)
            client = getattr(provider_obj, "client", None)
            attempts = getattr(client, "last_attempts", 0)
            charged_cost = int(getattr(client, "last_cost", 0) or 0)
            raw_file = None
            if exc.payload is not None:
                raw_file = self.db.save_raw(label + "_error", exc.payload)
            self.db.log_api_call(
                round_id,
                platform,
                kind,
                params,
                raw_file,
                exc.code,
                0,
                duration,
                path=path,
                job_id=getattr(self, "_active_job_id", None),
                provider=provider,
                cost_native=(
                    float(cost_native.amount) * max(1, int(attempts or 1))
                    if cost_native is not None
                    else 0
                ),
                cost_currency=cost_native.unit if cost_native is not None else "token",
                estimated_cost=charged_cost or cost * max(1, int(attempts or 1)),
                attempt=max(1, int(attempts or 1)),
                status="error",
                error=str(exc)[:1000],
            )
            raise
        duration = int((time.monotonic() - start) * 1000)
        payload = result.payload if isinstance(result, SearchResponse) else result
        raw_file = self.db.save_raw(label, payload)
        code = payload.get("code") if isinstance(payload, dict) else None
        if code is None:
            code = 200
        native_currency = cost_native.unit if cost_native is not None else "token"
        job_id = getattr(self, "_active_job_id", None)
        client = getattr(provider_obj, "client", None)
        attempts = getattr(client, "last_attempts", 0)
        attempt_count = max(1, int(attempts or 1))
        reported_cost = int(getattr(client, "last_cost", 0) or 0)
        cost_known = getattr(client, "last_cost_known", None)
        actual_cost = (
            reported_cost
            if cost_known is True
            else (reported_cost or cost * attempt_count)
        )
        native_amount = (
            float(cost_native.amount) * (actual_cost / cost if cost else attempt_count)
            if cost_native is not None
            else float(actual_cost)
        )
        self.db.log_api_call(
            round_id,
            platform,
            kind,
            params,
            raw_file,
            code,
            actual_cost,
            duration,
            path=path,
            job_id=job_id,
            provider=provider,
            cost_native=native_amount,
            cost_currency=native_currency,
            estimated_cost=cost * attempt_count,
            attempt=attempt_count,
            status="ok",
        )
        if job_id:
            self._job_cost = self.db.sum_job_cost(job_id)
            self._round_cost = self.db.sum_round_cost(round_id)
            self.db.update_job(job_id, cost=self._job_cost)
            self.db.update_round(round_id, cost_tokens=self._round_cost)
        return result
