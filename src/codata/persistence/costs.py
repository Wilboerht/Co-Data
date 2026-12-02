# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403


class CostsMixin:
    def log_api_call(
        self,
        round_id: int | None,
        platform: str,
        kind: str,
        params: dict[str, Any] | None,
        raw_file: Path | None,
        code: int | None,
        cost: int,
        duration_ms: int,
        path: str = "",
        job_id: int | None = None,
        provider: str = "dataflow",
        cost_native: float | None = None,
        cost_currency: str = "token",
        estimated_cost: int | None = None,
        attempt: int = 1,
        status: str = "ok",
        error: str | None = None,
        commit: bool = True,
    ) -> None:
        with self._write(commit):
            self._conn.execute(
                """
                INSERT INTO api_calls
                (round_id, job_id, platform, provider, kind, path, params, code, cost,
                 cost_native, cost_currency, estimated_cost, attempt, status, error,
                 duration_ms, raw_file, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    round_id,
                    job_id,
                    platform,
                    provider,
                    kind,
                    path,
                    json.dumps(params or {}, ensure_ascii=False),
                    code,
                    cost,
                    float(cost_native if cost_native is not None else cost),
                    cost_currency,
                    int(estimated_cost if estimated_cost is not None else cost),
                    max(1, int(attempt or 1)),
                    status,
                    (error or None) and str(error)[:1000],
                    duration_ms,
                    str(raw_file) if raw_file else None,
                    utc_now(),
                ),
            )

    def sum_round_cost(self, round_id: int | None) -> int:
        archived = self._conn.execute(
            "SELECT COALESCE(SUM(total), 0) AS total FROM round_cost_totals"
            + (" WHERE round_id = ?" if round_id is not None else ""),
            (round_id,) if round_id is not None else (),
        ).fetchone()
        row = self._conn.execute(
            "SELECT COALESCE(SUM(cost), 0) AS total FROM api_calls"
            + (" WHERE round_id = ?" if round_id is not None else ""),
            (round_id,) if round_id is not None else (),
        ).fetchone()
        archived_total = int((archived["total"] if archived else 0) or 0)
        return archived_total + int(row["total"] or 0)

    def sum_job_cost(self, job_id: int) -> int:
        archived = self._conn.execute(
            "SELECT total FROM job_cost_totals WHERE job_id = ?", (int(job_id),)
        ).fetchone()
        row = self._conn.execute(
            "SELECT COALESCE(SUM(cost), 0) AS total FROM api_calls WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        archived_total = int((archived["total"] if archived else 0) or 0)
        return archived_total + int(row["total"] or 0)

    def sum_failed_estimate(self, job_id: int | None = None) -> int:
        if job_id is None:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(estimated_cost), 0) AS total FROM api_calls "
                "WHERE status = 'error'"
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(estimated_cost), 0) AS total FROM api_calls "
                "WHERE status = 'error' AND job_id = ?",
                (job_id,),
            ).fetchone()
        return int(row["total"] or 0)

    def recent_api_calls(
        self, round_id: int, limit: int = 20, job_id: int | None = None
    ) -> list[dict[str, Any]]:
        if job_id is None:
            rows = self._conn.execute(
                "SELECT * FROM api_calls WHERE round_id = ? ORDER BY id DESC LIMIT ?",
                (round_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM api_calls WHERE round_id = ? AND job_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (round_id, job_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_raw(self, label: str, payload: Any) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label)[:120]
        path = self.raw_dir / f"{stamp}_{safe}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
