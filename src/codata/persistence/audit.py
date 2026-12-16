# ruff: noqa: F403, F405
from __future__ import annotations

from .common import *  # noqa: F401,F403

import logging

logger = logging.getLogger("codata.audit")


class AuditMixin:
    def audit(
        self,
        user_id: int | None,
        action: str,
        target: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        try:
            with self.transaction():
                self._conn.execute(
                    """
                    INSERT INTO audit_log (user_id, action, target, ip, user_agent, details, ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        action,
                        target,
                        ip,
                        (user_agent or "")[:300],
                        json.dumps(details or {}, ensure_ascii=False),
                        utc_now(),
                    ),
                )
        except Exception:
            logger.exception("audit write failed: %s", action)
