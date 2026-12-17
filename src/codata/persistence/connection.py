# ruff: noqa: F403, F405
from __future__ import annotations

import json
import os

from .common import *  # noqa: F401,F403
from .common import _SCHEMA_LOCK, _SCHEMA_READY


class ConnectionMixin:
    def __init__(self, root: Path, *, _allow_copy_migration: bool = True) -> None:
        self.root = Path(root)
        self.last_import_warnings: list[str] = []
        self.root.mkdir(parents=True, exist_ok=True)
        self.raw_dir = self.root / "raw"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self.root / "codata.sqlite"
        self._allow_copy_migration = _allow_copy_migration
        db_key = str(self._db_path.resolve())
        if _allow_copy_migration and db_key in _SCHEMA_READY and self._db_path.exists():
            self._open_connection()
            self._has_fts, self._fts_trigram = _SCHEMA_READY[db_key]
            return
        startup_lock = self._acquire_startup_lock()
        try:
            self._initialize_schema()
        finally:
            startup_lock.close()

    def _assert_other_web_stopped(self) -> None:
        lock_path = self.root / ".codata-web.lock"
        if not lock_path.exists():
            return
        try:
            payload = json.loads(lock_path.read_text(encoding="utf-8"))
            pid = int(payload.get("pid") or 0)
        except (OSError, ValueError, TypeError):
            return
        if pid and pid != os.getpid() and pid_alive(pid):
            raise RuntimeError(
                "检测到 codata-web 正在运行，请先停止服务再执行数据库迁移"
            )
        try:
            rows = self._conn.execute(
                "SELECT id, round_id, pid, status FROM jobs "
                "WHERE status IN ('pending', 'running')"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            job_pid = int(row["pid"] or 0)
            if not job_pid:
                continue
            if row["status"] == "running" and process_matches(
                job_pid, row["round_id"], row["id"]
            ):
                raise RuntimeError(
                    "检测到运行中的采集任务，请先停止任务再执行数据库迁移"
                )
            if row["status"] == "pending" and job_pid != os.getpid() and pid_alive(job_pid):
                raise RuntimeError(
                    "检测到活动采集任务，请先停止任务再执行数据库迁移"
                )

    def _acquire_startup_lock(self) -> sqlite3.Connection:
        lock_path = self.root / ".codata-schema.lock.sqlite"
        lock = sqlite3.connect(
            lock_path, timeout=30, isolation_level=None
        )
        lock.execute("PRAGMA busy_timeout=30000")
        lock.execute("BEGIN EXCLUSIVE")
        lock.execute("CREATE TABLE IF NOT EXISTS schema_startup_lock (id INTEGER)")
        return lock

    def _initialize_schema(self) -> None:
        self._open_connection()
        db_key = str(self._db_path.resolve())
        with _SCHEMA_LOCK:
            current_version = int(
                self._conn.execute("PRAGMA user_version").fetchone()[0]
            )
            has_data = bool(
                self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rounds'"
                ).fetchone()
            )
            if (
                self._allow_copy_migration
                and has_data
                and current_version < SCHEMA_VERSION
            ):
                self._assert_other_web_stopped()
                self._migrate_by_copy(current_version)
                _SCHEMA_READY.pop(db_key, None)
            state = _SCHEMA_READY.get(db_key)
            if state is None:
                self._has_fts = False
                self._fts_trigram = False
                try:
                    self._migrate_schema()
                except Exception:
                    self._conn.close()
                    raise
                _SCHEMA_READY[db_key] = (self._has_fts, self._fts_trigram)
            else:
                self._has_fts, self._fts_trigram = state

    def _open_connection(self) -> None:
        self._conn = sqlite3.connect(
            self._db_path,
            timeout=30,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=8000")

    @staticmethod
    def invalidate_schema_cache(root: Path) -> None:
        path = Path(root) / "codata.sqlite"
        _SCHEMA_READY.pop(str(path.resolve()), None)

    @staticmethod
    def _integrity_check_path(path: Path) -> tuple[bool, str]:
        try:
            conn = sqlite3.connect(path)
            try:
                detail = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            finally:
                conn.close()
        except Exception as exc:
            return False, str(exc)
        return detail.lower() == "ok", detail

    def _ensure_schema_migrations_table(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                app_version TEXT NOT NULL,
                checksum TEXT NOT NULL,
                duration_ms INTEGER NOT NULL DEFAULT 0
            )
            """
        )

    def _record_schema_migration(self, version: int, name: str) -> None:
        self._ensure_schema_migrations_table()
        checksum = hashlib.sha256(f"{version}:{name}".encode("utf-8")).hexdigest()[:16]
        self._conn.execute(
            """
            INSERT OR IGNORE INTO schema_migrations
            (version, name, applied_at, app_version, checksum, duration_ms)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (int(version), str(name), utc_now(), APP_VERSION, checksum),
        )

    def _migrate_by_copy(self, current_version: int) -> None:
        """Migrate a temporary copy, then atomically replace the live database.

        Existing upgrade functions commit their own work; running them against a
        copy keeps the live database untouched until every step and the schema
        validation have succeeded.
        """
        backup = self._backup_before_migration(current_version)
        if not backup.is_file() or backup.stat().st_size <= 0:
            raise RuntimeError("迁移前备份失败，已停止升级")
        ok, detail = self._integrity_check_path(backup)
        if not ok:
            raise RuntimeError(f"迁移前备份完整性检查失败: {detail}")
        temp_root = self.root / f".migrate-{uuid.uuid4().hex}"
        temp_root.mkdir(parents=True, exist_ok=False)
        temp_db = temp_root / "codata.sqlite"
        try:
            target = sqlite3.connect(temp_db)
            try:
                self._conn.backup(target)
            finally:
                target.close()
            self._conn.close()
            temp = type(self)(temp_root, _allow_copy_migration=False)
            try:
                temp._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                temp.close()
            ok, detail = self._integrity_check_path(temp_db)
            if not ok:
                raise RuntimeError(f"迁移后的数据库完整性检查失败: {detail}")
            conn = sqlite3.connect(temp_db)
            try:
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
            if version != SCHEMA_VERSION:
                raise RuntimeError(
                    f"迁移后的 schema 版本为 v{version}，预期 v{SCHEMA_VERSION}"
                )
            for suffix in ("-wal", "-shm", "-journal"):
                (self.root / f"codata.sqlite{suffix}").unlink(missing_ok=True)
                (temp_root / f"codata.sqlite{suffix}").unlink(missing_ok=True)
            os.replace(temp_db, self._db_path)
            shutil.rmtree(temp_root, ignore_errors=True)
            self._open_connection()
            type(self).invalidate_schema_cache(self.root)
        except Exception:
            try:
                self._conn.close()
            except Exception:
                pass
            shutil.rmtree(temp_root, ignore_errors=True)
            self._open_connection()
            raise

    def _detect_fts(self) -> None:
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'creator_search'"
        ).fetchone()
        sql = str(row["sql"] or "").lower() if row else ""
        self._has_fts = bool(row)
        self._fts_trigram = "trigram" in sql

    def _migrate_schema(self) -> None:
        self._ensure_schema_migrations_table()
        current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if current > SCHEMA_VERSION:
            raise RuntimeError(
                f"数据库 schema v{current} 高于当前支持的 v{SCHEMA_VERSION}，请升级应用后再启动"
            )
        if current == SCHEMA_VERSION:
            self._detect_fts()
            self._ensure_current_compat_columns()
            self._ensure_creator_sources()
            if not self._conn.execute(
                "SELECT 1 FROM schema_migrations LIMIT 1"
            ).fetchone():
                with self._conn:
                    self._record_schema_migration(current, "baseline")
            return
        has_data = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rounds'"
        ).fetchone()
        if has_data:
            self._backup_before_migration(current)
        self._init_db()
        self._migrate_cooperation_v11(current)
        self._migrate_source_labels()
        self._rebuild_creator_sources()
        self._migrate_cooperation_cases_v13(current)
        self._migrate_lead_identity_v14(current)
        self._migrate_cooperation_v15(current)
        self._migrate_snapshot_v16(current)
        self._migrate_email_v18(current)
        self._migrate_email_v19(current)
        self._migrate_email_v20(current)
        self._migrate_email_v21(current)
        self._migrate_email_v22(current)
        self._migrate_email_v23(current)
        self._migrate_email_v24(current)
        self._migrate_email_v25(current)
        self._migrate_email_v26(current)
        self._migrate_email_v27(current)
        self._migrate_email_v28(current)
        self._migrate_email_v29(current)
        self._migrate_email_v30(current)
        self._ensure_current_compat_columns()
        self._ensure_creator_round_added_at()
        self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._record_schema_migration(
            SCHEMA_VERSION, f"migrated-from-v{current}"
        )
        self._conn.commit()

    def _ensure_current_compat_columns(self) -> None:
        with self._conn:
            user_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if "can_collect" not in user_columns:
                self._conn.execute(
                    "ALTER TABLE users ADD COLUMN can_collect INTEGER NOT NULL DEFAULT 0"
                )
            if "can_edit_leads" not in user_columns:
                self._conn.execute(
                    "ALTER TABLE users ADD COLUMN can_edit_leads INTEGER NOT NULL DEFAULT 0"
                )
                self._conn.execute(
                    "UPDATE users SET can_edit_leads = 1 WHERE can_collect = 1"
                )
            if "can_send_email" not in user_columns:
                self._conn.execute(
                    "ALTER TABLE users ADD COLUMN can_send_email INTEGER NOT NULL DEFAULT 0"
                )
            if "must_change_password" not in user_columns:
                self._conn.execute(
                    "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
                )
            creator_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(creators)").fetchall()
            }
            if "cooperation_count" not in creator_columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_count "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            if "cooperation_last_completed_at" not in creator_columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_last_completed_at TEXT"
                )
            if "cooperation_case_id" not in creator_columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_case_id INTEGER"
                )
            if "cooperation_reset_at" not in creator_columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_reset_at TEXT"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_creators_cooperation_count "
                "ON creators (cooperation_count)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_creator_emails_primary_order "
                "ON creator_emails (platform, user_id, is_primary DESC, id)"
            )
            account_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_accounts)"
                ).fetchall()
            }
            if "sender_contact_name" not in account_columns:
                self._conn.execute(
                    "ALTER TABLE email_accounts ADD COLUMN "
                    "sender_contact_name TEXT NOT NULL DEFAULT ''"
                )
            creator_round_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(creator_rounds)"
                ).fetchall()
            }
            if "target_new" not in creator_round_columns:
                self._conn.execute(
                    "ALTER TABLE creator_rounds ADD COLUMN target_new "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            round_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(rounds)").fetchall()
            }
            if "latest_run_id" not in round_columns:
                self._conn.execute(
                    "ALTER TABLE rounds ADD COLUMN latest_run_id INTEGER"
                )
            if "collection_mode" not in round_columns:
                self._conn.execute(
                    "ALTER TABLE rounds ADD COLUMN collection_mode "
                    "TEXT NOT NULL DEFAULT 'pages'"
                )
            if "provider_fallback" not in round_columns:
                self._conn.execute(
                    "ALTER TABLE rounds ADD COLUMN provider_fallback "
                    "INTEGER NOT NULL DEFAULT 1"
                )
            hit_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(note_hits)").fetchall()
            }
            if "last_run_id" not in hit_columns:
                self._conn.execute(
                    "ALTER TABLE note_hits ADD COLUMN last_run_id INTEGER"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_note_hits_run "
                "ON note_hits (round_id, last_run_id)"
            )
            self._ensure_lead_identity_columns()
        self._ensure_creator_round_added_at()
        self.try_create_lead_unique_indexes()

    def _ensure_creator_round_added_at(self) -> None:
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(creator_rounds)").fetchall()
            }
            if "created_at" not in columns:
                self._conn.execute("ALTER TABLE creator_rounds ADD COLUMN created_at TEXT")
            self._conn.execute(
                "UPDATE creator_rounds SET created_at = updated_at "
                "WHERE created_at IS NULL OR created_at = ''"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_creator_rounds_added "
                "ON creator_rounds (round_id, created_at)"
            )

    def _ensure_lead_identity_columns(self) -> None:
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(leads)").fetchall()
        }
        for column, ddl in (
            ("platform_handle", "TEXT"),
            ("identity_status", "TEXT NOT NULL DEFAULT 'unverified'"),
            ("identity_confidence", "TEXT NOT NULL DEFAULT ''"),
            ("identity_provider", "TEXT NOT NULL DEFAULT ''"),
            ("identity_checked_at", "TEXT"),
            ("identity_note", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in columns:
                self._conn.execute(f"ALTER TABLE leads ADD COLUMN {column} {ddl}")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_handle ON leads (platform, platform_handle)"
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lead_identity_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                old_user_id TEXT,
                new_user_id TEXT,
                old_handle TEXT,
                new_handle TEXT,
                provider TEXT,
                confidence TEXT,
                status TEXT NOT NULL,
                note TEXT,
                actor_id INTEGER,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lead_identity_events_lead "
            "ON lead_identity_events (lead_id, id)"
        )

    def _migrate_lead_identity_v14(self, current: int) -> None:
        if current >= 14:
            return
        with self._conn:
            self._ensure_lead_identity_columns()
            rows = self._conn.execute(
                """
                SELECT id, platform, account_id, profile_url, raw_title, status,
                       converted_user_id, converted_at
                FROM leads
                """
            ).fetchall()
            now = utc_now()
            updates: list[tuple[Any, ...]] = []
            for row in rows:
                platform = str(row["platform"] or "xhs")
                account = str(row["account_id"] or "").strip()
                profile = str(row["profile_url"] or "").strip()
                user_id, handle = split_platform_identity(platform, account, profile)
                status = str(row["status"] or "")
                identity_status = "unverified"
                confidence = ""
                checked_at = None
                if status == "converted":
                    user_id = str(row["converted_user_id"] or user_id or account).strip()
                    handle = handle or handle_from_raw_title(row["raw_title"] or "")
                    identity_status = "verified"
                    confidence = "conversion"
                    checked_at = row["converted_at"] or now
                updates.append(
                    (
                        user_id,
                        handle,
                        identity_status,
                        confidence,
                        checked_at,
                        int(row["id"]),
                    )
                )
            if updates:
                self._conn.executemany(
                    """
                    UPDATE leads
                    SET account_id = ?, platform_handle = ?, identity_status = ?,
                        identity_confidence = ?, identity_checked_at = ?
                    WHERE id = ?
                    """,
                    updates,
                )
        self.try_create_lead_unique_indexes()

    def _migrate_cooperation_v15(self, current: int) -> None:
        if current >= 15:
            return
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(creators)").fetchall()
            }
            if "cooperation_reset_at" not in columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_reset_at TEXT"
                )

    def _migrate_snapshot_v16(self, current: int) -> None:
        if current >= 16:
            return
        with self._conn:
            round_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(rounds)").fetchall()
            }
            if "latest_run_id" not in round_columns:
                self._conn.execute(
                    "ALTER TABLE rounds ADD COLUMN latest_run_id INTEGER"
                )
            hit_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(note_hits)").fetchall()
            }
            if "last_run_id" not in hit_columns:
                self._conn.execute(
                    "ALTER TABLE note_hits ADD COLUMN last_run_id INTEGER"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_note_hits_run "
                "ON note_hits (round_id, last_run_id)"
            )

    def _migrate_email_v18(self, current: int) -> None:
        if current >= 18:
            return
        with self._conn:
            user_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if "can_send_email" not in user_columns:
                self._conn.execute(
                    "ALTER TABLE users ADD COLUMN can_send_email INTEGER NOT NULL DEFAULT 0"
                )

    def _migrate_email_v19(self, current: int) -> None:
        if current >= 19:
            return
        with self._conn:
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_email_campaigns_status "
                "ON email_campaigns (status, scheduled_start)"
            )

    def _migrate_email_v20(self, current: int) -> None:
        if current >= 20:
            return
        with self._conn:
            account_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_accounts)"
                ).fetchall()
            }
            if "auth_failed_at" not in account_columns:
                self._conn.execute(
                    "ALTER TABLE email_accounts ADD COLUMN auth_failed_at TEXT"
                )
            if "auth_error" not in account_columns:
                self._conn.execute(
                    "ALTER TABLE email_accounts ADD COLUMN auth_error TEXT NOT NULL DEFAULT ''"
                )
            recipient_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_recipients)"
                ).fetchall()
            }
            if "sent_date" not in recipient_columns:
                self._conn.execute(
                    "ALTER TABLE email_recipients ADD COLUMN sent_date TEXT"
                )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS email_worker_state "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), owner TEXT NOT NULL DEFAULT '', "
                "heartbeat_at TEXT)"
            )

    def _migrate_email_v21(self, current: int) -> None:
        if current >= 21:
            return
        with self._conn:
            account_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_accounts)"
                ).fetchall()
            }
            if "min_interval_seconds" not in account_columns:
                self._conn.execute(
                    "ALTER TABLE email_accounts ADD COLUMN "
                    "min_interval_seconds INTEGER NOT NULL DEFAULT 60"
                )
            recipient_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_recipients)"
                ).fetchall()
            }
            if "manual_retries" not in recipient_columns:
                self._conn.execute(
                    "ALTER TABLE email_recipients ADD COLUMN "
                    "manual_retries INTEGER NOT NULL DEFAULT 0"
                )
            worker_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_worker_state)"
                ).fetchall()
            }
            if "last_tick_at" not in worker_columns:
                self._conn.execute(
                    "ALTER TABLE email_worker_state ADD COLUMN last_tick_at TEXT"
                )
            if "last_error" not in worker_columns:
                self._conn.execute(
                    "ALTER TABLE email_worker_state ADD COLUMN "
                    "last_error TEXT NOT NULL DEFAULT ''"
                )
            campaigns = self._conn.execute(
                "SELECT id, weekdays FROM email_campaigns"
            ).fetchall()
            for campaign in campaigns:
                try:
                    days = [int(day) for day in json.loads(campaign["weekdays"])]
                except (TypeError, ValueError):
                    continue
                if 0 in days and all(0 <= day <= 6 for day in days):
                    self._conn.execute(
                        "UPDATE email_campaigns SET weekdays = ? WHERE id = ?",
                        (json.dumps(sorted({day + 1 for day in days})), campaign["id"]),
                    )

    def _migrate_email_v22(self, current: int) -> None:
        if current >= 22:
            return
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_accounts)"
                ).fetchall()
            }
            additions = {
                "template_subject": "TEXT NOT NULL DEFAULT ''",
                "template_body": "TEXT NOT NULL DEFAULT ''",
                "timezone": "TEXT NOT NULL DEFAULT 'Asia/Shanghai'",
                "window_start": "TEXT NOT NULL DEFAULT '09:00'",
                "window_end": "TEXT NOT NULL DEFAULT '18:00'",
                "weekdays": "TEXT NOT NULL DEFAULT '[1,2,3,4,5]'",
                "jitter_seconds": "INTEGER NOT NULL DEFAULT 30",
                "auto_mark_contacted": "INTEGER NOT NULL DEFAULT 1",
            }
            for name, ddl in additions.items():
                if name not in columns:
                    self._conn.execute(
                        f"ALTER TABLE email_accounts ADD COLUMN {name} {ddl}"
                    )

    def _migrate_email_v23(self, current: int) -> None:
        if current >= 23:
            return
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS email_signature (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    enabled INTEGER NOT NULL DEFAULT 0,
                    brand_name TEXT NOT NULL DEFAULT '',
                    tagline TEXT NOT NULL DEFAULT '',
                    website TEXT NOT NULL DEFAULT '',
                    contact_email TEXT NOT NULL DEFAULT '',
                    contact_phone TEXT NOT NULL DEFAULT '',
                    address TEXT NOT NULL DEFAULT '',
                    footer_text TEXT NOT NULL DEFAULT '',
                    accent_color TEXT NOT NULL DEFAULT '#1c1917',
                    logo_path TEXT NOT NULL DEFAULT '',
                    logo_content_type TEXT NOT NULL DEFAULT '',
                    updated_by INTEGER,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO email_signature (id) VALUES (1)"
            )

    def _migrate_email_v24(self, current: int) -> None:
        if current >= 24:
            return
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS email_template (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    updated_by INTEGER,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO email_template (id) VALUES (1)"
            )
            row = self._conn.execute(
                "SELECT subject, body FROM email_template WHERE id = 1"
            ).fetchone()
            if row and not str(row["subject"] or "").strip() and not str(
                row["body"] or ""
            ).strip():
                legacy = self._conn.execute(
                    "SELECT template_subject, template_body, updated_at "
                    "FROM email_accounts "
                    "WHERE TRIM(template_subject) <> '' OR TRIM(template_body) <> '' "
                    "ORDER BY updated_at DESC, id DESC LIMIT 1"
                ).fetchone()
                if legacy:
                    self._conn.execute(
                        "UPDATE email_template SET subject = ?, body = ?, "
                        "updated_at = ? WHERE id = 1",
                        (
                            str(legacy["template_subject"] or ""),
                            str(legacy["template_body"] or ""),
                            str(legacy["updated_at"] or utc_now()),
                        ),
                    )

    def _migrate_email_v25(self, current: int) -> None:
        if current >= 25:
            return
        with self._conn:
            campaign_columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_campaigns)"
                ).fetchall()
            }
            if "policy_mode" not in campaign_columns:
                self._conn.execute(
                    "ALTER TABLE email_campaigns ADD COLUMN "
                    "policy_mode TEXT NOT NULL DEFAULT 'campaign'"
                )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS email_campaign_skips (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id INTEGER NOT NULL,
                    creator_platform TEXT NOT NULL,
                    creator_user_id TEXT NOT NULL,
                    email_normalized TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (campaign_id, creator_platform, creator_user_id, email_normalized, reason)
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_email_campaign_skips_campaign "
                "ON email_campaign_skips (campaign_id, id)"
            )

    def _migrate_email_v26(self, current: int) -> None:
        if current >= 26:
            return
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_accounts)"
                ).fetchall()
            }
            for name in ("sender_title", "sender_wechat"):
                if name not in columns:
                    self._conn.execute(
                        f"ALTER TABLE email_accounts ADD COLUMN "
                        f"{name} TEXT NOT NULL DEFAULT ''"
                    )

    def _migrate_email_v27(self, current: int) -> None:
        if current >= 27:
            return
        now = utc_now()
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS email_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'shared',
                    owner_user_id INTEGER,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    created_by INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            existing = self._conn.execute(
                "SELECT COUNT(*) AS n FROM email_templates"
            ).fetchone()
            if int(existing["n"] or 0) == 0:
                legacy = self._conn.execute(
                    "SELECT subject, body FROM email_template WHERE id = 1"
                ).fetchone()
                self._conn.execute(
                    "INSERT INTO email_templates "
                    "(name, subject, body, scope, owner_user_id, is_default, "
                    "created_by, created_at, updated_at) "
                    "VALUES ('默认模板', ?, ?, 'shared', NULL, 1, NULL, ?, ?)",
                    (
                        str(legacy["subject"] or "") if legacy else "",
                        str(legacy["body"] or "") if legacy else "",
                        now,
                        now,
                    ),
                )

    def _migrate_email_v28(self, current: int) -> None:
        if current >= 28:
            return
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_signature)"
                ).fetchall()
            }
            if "contact_wechat" not in columns:
                self._conn.execute(
                    "ALTER TABLE email_signature ADD COLUMN "
                    "contact_wechat TEXT NOT NULL DEFAULT ''"
                )

    def _migrate_email_v29(self, current: int) -> None:
        if current >= 29:
            return
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute(
                    "PRAGMA table_info(email_accounts)"
                ).fetchall()
            }
            for name, definition in (
                ("auth_method", "TEXT NOT NULL DEFAULT 'password'"),
                ("oauth_tenant_id", "TEXT NOT NULL DEFAULT ''"),
                ("oauth_client_id", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in columns:
                    self._conn.execute(
                        f"ALTER TABLE email_accounts ADD COLUMN {name} {definition}"
                    )

    def _migrate_email_v30(self, current: int) -> None:
        if current >= 30:
            return
        now = utc_now()
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS email_creator_state (
                    platform TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    recipient_id INTEGER,
                    campaign_id INTEGER,
                    status TEXT NOT NULL,
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    manual_retries INTEGER NOT NULL DEFAULT 0,
                    sent_at TEXT,
                    sent_date TEXT,
                    next_attempt_at TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (platform, user_id)
                )
                """
            )
            self._conn.execute(
                """
                INSERT INTO email_creator_state
                (platform, user_id, recipient_id, campaign_id, status, error_code,
                 error_message, attempts, manual_retries, sent_at, sent_date,
                 next_attempt_at, updated_at)
                SELECT r.creator_platform, r.creator_user_id, r.id, r.campaign_id,
                       r.status, r.error_code, r.error_message, r.attempts,
                       r.manual_retries, r.sent_at, r.sent_date, r.next_attempt_at,
                       r.updated_at
                FROM email_recipients r
                WHERE r.id = (
                    SELECT MAX(r2.id) FROM email_recipients r2
                    WHERE r2.creator_platform = r.creator_platform
                      AND r2.creator_user_id = r.creator_user_id
                )
                ON CONFLICT(platform, user_id) DO UPDATE SET
                    recipient_id = excluded.recipient_id,
                    campaign_id = excluded.campaign_id,
                    status = excluded.status,
                    error_code = excluded.error_code,
                    error_message = excluded.error_message,
                    attempts = excluded.attempts,
                    manual_retries = excluded.manual_retries,
                    sent_at = excluded.sent_at,
                    sent_date = excluded.sent_date,
                    next_attempt_at = excluded.next_attempt_at,
                    updated_at = excluded.updated_at
                """
            )
            self._conn.execute(
                """
                UPDATE email_campaigns SET status = 'cancelled',
                    paused_reason = 'campaign UI removed',
                    finished_at = COALESCE(finished_at, ?), updated_at = ?
                WHERE status = 'draft'
                """,
                (now, now),
            )

    def _migrate_cooperation_cases_v13(self, current: int) -> None:
        if current >= 13:
            return
        with self._conn:
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(creators)").fetchall()
            }
            if "cooperation_count" not in columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_count "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            if "cooperation_last_completed_at" not in columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_last_completed_at TEXT"
                )
            if "cooperation_case_id" not in columns:
                self._conn.execute(
                    "ALTER TABLE creators ADD COLUMN cooperation_case_id INTEGER"
                )
            rows = self._conn.execute(
                "SELECT platform, user_id, cooperation_status, cooperation_updated_at "
                "FROM creators WHERE COALESCE(cooperation_status, '') != ''"
            ).fetchall()
            for row in rows:
                code = normalize_cooperation_status(
                    row["cooperation_status"], default=""
                )
                if code not in COOPERATION_STATUS_CODES:
                    continue
                existing = self._conn.execute(
                    "SELECT 1 FROM cooperation_cases "
                    "WHERE platform = ? AND user_id = ? LIMIT 1",
                    (row["platform"], row["user_id"]),
                ).fetchone()
                if existing:
                    continue
                now = utc_now()
                stamp = str(row["cooperation_updated_at"] or now)
                completed_at = stamp if code == "completed" else None
                closed_at = (
                    stamp if code in ("declined", "cancelled") else None
                )
                cur = self._conn.execute(
                    """
                    INSERT INTO cooperation_cases
                    (platform, user_id, seq, status, summary, started_at,
                     status_updated_at, completed_at, closed_at, created_at, updated_at)
                    VALUES (?, ?, 1, ?, '', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["platform"],
                        row["user_id"],
                        code,
                        stamp,
                        stamp,
                        completed_at,
                        closed_at,
                        stamp,
                        stamp,
                    ),
                )
                case_id = int(cur.lastrowid)
                self._conn.execute(
                    """
                    INSERT INTO cooperation_events
                    (case_id, event_type, status_from, status_to, note, metadata, created_at)
                    VALUES (?, 'migrated', '', ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        code,
                        "由旧版合作状态迁移",
                        json.dumps({"legacy_status": code}, ensure_ascii=False),
                        stamp,
                    ),
                )
                self._conn.execute(
                    """
                    UPDATE creators
                    SET cooperation_count = 1,
                        cooperation_last_completed_at = ?,
                        cooperation_case_id = ?
                    WHERE platform = ? AND user_id = ?
                    """,
                    (
                        completed_at,
                        case_id,
                        row["platform"],
                        row["user_id"],
                    ),
                )

    def _migrate_source_labels(self) -> None:
        rows = self._conn.execute(
            """
            SELECT cr.round_id, cr.platform, cr.user_id, cr.source_keywords,
                   cr.top_note_id, c.raw_json AS creator_raw_json
            FROM creator_rounds cr
            LEFT JOIN creators c ON c.platform = cr.platform AND c.user_id = cr.user_id
            WHERE TRIM(COALESCE(cr.source_keywords, '')) NOT IN ('', '[]')
            """
        ).fetchall()
        keyword_cache: dict[int, set[str]] = {}
        updates: list[tuple[str, str, int, str, str]] = []
        for row in rows:
            try:
                values = json.loads(row["source_keywords"] or "[]")
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(values, list):
                continue
            values = list(
                dict.fromkeys(
                    str(value).strip() for value in values if str(value).strip()
                )
            )
            raw_json = str(row["creator_raw_json"] or "")
            imported = (
                str(row["user_id"] or "").startswith("import:")
                or str(row["top_note_id"] or "").startswith("import:")
                or '"数据来源"' in raw_json
                or '"序号"' in raw_json
            )
            if imported:
                keywords: list[str] = []
                labels = values
            else:
                round_id = int(row["round_id"])
                if round_id not in keyword_cache:
                    keyword_cache[round_id] = {
                        str(item["word"])
                        for item in self._conn.execute(
                            "SELECT k.word FROM round_keywords rk "
                            "JOIN keywords k ON k.id = rk.keyword_id WHERE rk.round_id = ?",
                            (round_id,),
                        ).fetchall()
                    }
                words = keyword_cache[round_id]
                keywords = [value for value in values if value in words]
                labels = [value for value in values if value not in words]
            if labels or len(keywords) != len(values):
                updates.append(
                    (
                        json.dumps(keywords, ensure_ascii=False),
                        json.dumps(labels, ensure_ascii=False),
                        int(row["round_id"]),
                        str(row["platform"]),
                        str(row["user_id"]),
                    )
                )
        if updates:
            with self._conn:
                self._conn.executemany(
                    "UPDATE creator_rounds SET source_keywords = ?, source_labels = ? "
                    "WHERE round_id = ? AND platform = ? AND user_id = ?",
                    updates,
                )
            self.rebuild_search_index()

    def _migrate_cooperation_v11(self, current: int) -> None:
        if current >= 11:
            return
        now = utc_now()
        with self._conn:
            if current < 10:
                # v8/v9 stored the latest review result in cooperation_status.
                # Reset it and enroll creators that were actually adopted in a round.
                self._conn.execute(
                    """
                    UPDATE creators
                    SET cooperation_status = NULL, cooperation_updated_at = NULL
                    WHERE cooperation_status IN ('pending', 'shortlisted', 'adopted', 'rejected')
                    """
                )
                self._conn.execute(
                    """
                    UPDATE creators
                    SET cooperation_status = ?, cooperation_updated_at = ?
                    WHERE COALESCE(cooperation_status, '') = ''
                      AND EXISTS (
                          SELECT 1 FROM creator_rounds cr
                          WHERE cr.platform = creators.platform
                            AND cr.user_id = creators.user_id
                            AND cr.status = 'adopted'
                      )
                    """,
                    (DEFAULT_COOPERATION_STATUS, now),
                )
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(creators)").fetchall()
            }
            self._conn.execute("DROP INDEX IF EXISTS idx_creators_adoption_status")
            if "adoption_updated_at" in columns:
                self._conn.execute("ALTER TABLE creators DROP COLUMN adoption_updated_at")
            if "adoption_status" in columns:
                self._conn.execute("ALTER TABLE creators DROP COLUMN adoption_status")

    def _rebuild_creator_sources(self) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM creator_round_sources")
            for kind, column in (("keyword", "source_keywords"), ("label", "source_labels")):
                self._conn.execute(
                    f"""
                    INSERT OR IGNORE INTO creator_round_sources
                    (round_id, platform, user_id, kind, value)
                    SELECT cr.round_id, cr.platform, cr.user_id, ?,
                           TRIM(je.value)
                    FROM creator_rounds cr
                    JOIN json_each(
                        CASE WHEN json_valid(cr.{column})
                        THEN cr.{column} ELSE '[]' END
                    ) AS je
                    WHERE TRIM(COALESCE(je.value, '')) != ''
                    """,
                    (kind,),
                )

    def _ensure_creator_sources(self) -> None:
        actual = int(
            self._conn.execute("SELECT COUNT(*) FROM creator_round_sources").fetchone()[0]
        )
        expected = int(
            self._conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT cr.round_id, cr.platform, cr.user_id, 'keyword' AS kind,
                           TRIM(je.value) AS value
                    FROM creator_rounds cr
                    JOIN json_each(CASE WHEN json_valid(cr.source_keywords)
                                   THEN cr.source_keywords ELSE '[]' END) AS je
                    WHERE TRIM(COALESCE(je.value, '')) != ''
                    UNION
                    SELECT cr.round_id, cr.platform, cr.user_id, 'label' AS kind,
                           TRIM(je.value) AS value
                    FROM creator_rounds cr
                    JOIN json_each(CASE WHEN json_valid(cr.source_labels)
                                   THEN cr.source_labels ELSE '[]' END) AS je
                    WHERE TRIM(COALESCE(je.value, '')) != ''
                )
                """
            ).fetchone()[0]
        )
        if actual != expected:
            self._rebuild_creator_sources()

    def _backup_before_migration(self, version: int) -> Path:
        return self.backup(f"schema-v{version}")

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _init_db(self) -> None:
        self._conn.executescript(SCHEMA)
        round_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(rounds)").fetchall()
        }
        if "category" not in round_columns:
            self._conn.execute("ALTER TABLE rounds ADD COLUMN category TEXT")
        if "platform" not in round_columns:
            self._conn.execute(
                "ALTER TABLE rounds ADD COLUMN platform TEXT NOT NULL DEFAULT 'xhs'"
            )
        if "provider" not in round_columns:
            self._conn.execute(
                "ALTER TABLE rounds ADD COLUMN provider TEXT NOT NULL DEFAULT 'dataflow'"
            )
        if "archived_at" not in round_columns:
            self._conn.execute("ALTER TABLE rounds ADD COLUMN archived_at TEXT")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rounds_archived ON rounds (archived_at)"
        )
        rows = self._conn.execute(
            """
            SELECT r.id AS round_id,
                   MIN(k.category) AS category,
                   COUNT(DISTINCT NULLIF(TRIM(k.category), '')) AS category_count
            FROM rounds r
            JOIN round_keywords rk ON rk.round_id = r.id
            JOIN keywords k ON k.id = rk.keyword_id
            WHERE COALESCE(TRIM(r.category), '') = ''
              AND COALESCE(TRIM(k.category), '') != ''
            GROUP BY r.id
            """
        ).fetchall()
        for row in rows:
            if int(row["category_count"] or 0) == 1 and row["category"]:
                self._conn.execute(
                    "UPDATE rounds SET category = ? WHERE id = ?",
                    (str(row["category"]).strip(), row["round_id"]),
                )
        creator_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(creators)").fetchall()
        }
        if "created_at" not in creator_columns:
            self._conn.execute("ALTER TABLE creators ADD COLUMN created_at TEXT")
            self._conn.execute(
                """
                UPDATE creators SET created_at = COALESCE(
                    (SELECT MIN(n.first_seen) FROM notes n
                     WHERE n.platform = creators.platform
                       AND n.author_id = creators.user_id),
                    fetched_at
                )
                WHERE created_at IS NULL
                """
            )
        if "follow_up_user_id" not in creator_columns:
            self._conn.execute("ALTER TABLE creators ADD COLUMN follow_up_user_id INTEGER")
            self._conn.execute("ALTER TABLE creators ADD COLUMN followed_at TEXT")
            self._conn.execute(
                """
                UPDATE creators SET
                    follow_up_user_id = (
                        SELECT cr.owner_user_id FROM creator_rounds cr
                        WHERE cr.platform = creators.platform
                          AND cr.user_id = creators.user_id
                          AND cr.owner_user_id IS NOT NULL
                        ORDER BY cr.round_id DESC, cr.updated_at DESC
                        LIMIT 1
                    ),
                    followed_at = (
                        SELECT cr.claimed_at FROM creator_rounds cr
                        WHERE cr.platform = creators.platform
                          AND cr.user_id = creators.user_id
                          AND cr.owner_user_id IS NOT NULL
                        ORDER BY cr.round_id DESC, cr.updated_at DESC
                        LIMIT 1
                    )
                WHERE EXISTS (
                    SELECT 1 FROM creator_rounds cr
                    WHERE cr.platform = creators.platform
                      AND cr.user_id = creators.user_id
                      AND cr.owner_user_id IS NOT NULL
                )
                """
            )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creators_follow_up ON creators (follow_up_user_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creators_created_at ON creators (created_at)"
        )
        if "cooperation_status" not in creator_columns:
            self._conn.execute("ALTER TABLE creators ADD COLUMN cooperation_status TEXT")
            self._conn.execute("ALTER TABLE creators ADD COLUMN cooperation_updated_at TEXT")
        if "cooperation_count" not in creator_columns:
            self._conn.execute(
                "ALTER TABLE creators ADD COLUMN cooperation_count "
                "INTEGER NOT NULL DEFAULT 0"
            )
        if "cooperation_last_completed_at" not in creator_columns:
            self._conn.execute(
                "ALTER TABLE creators ADD COLUMN cooperation_last_completed_at TEXT"
            )
        if "cooperation_case_id" not in creator_columns:
            self._conn.execute(
                "ALTER TABLE creators ADD COLUMN cooperation_case_id INTEGER"
            )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creators_cooperation_status ON creators (cooperation_status)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creators_cooperation_owner "
            "ON creators (cooperation_status, follow_up_user_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creators_cooperation_count "
            "ON creators (cooperation_count)"
        )
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(creator_rounds)").fetchall()
        }
        for column in (
            "data_round",
            "tier_label",
            "account_id",
            "cooperation_platform",
            "raw_title",
            "source_labels",
        ):
            if column not in existing:
                self._conn.execute(f"ALTER TABLE creator_rounds ADD COLUMN {column} TEXT")
        if "owner_user_id" not in existing:
            self._conn.execute("ALTER TABLE creator_rounds ADD COLUMN owner_user_id INTEGER")
        if "claimed_at" not in existing:
            self._conn.execute("ALTER TABLE creator_rounds ADD COLUMN claimed_at TEXT")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creator_rounds_owner "
            "ON creator_rounds (round_id, owner_user_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creator_rounds_owner_user "
            "ON creator_rounds (owner_user_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creator_rounds_lookup "
            "ON creator_rounds (platform, user_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_creator_rounds_latest "
            "ON creator_rounds (platform, user_id, round_id DESC, updated_at DESC)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_note_hits_note "
            "ON note_hits (platform, note_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_legacy "
            "ON leads (platform, legacy_user_id)"
        )
        canonical_placeholders = ", ".join("?" for _ in TIER_LABELS)
        self._conn.execute(
            f"""
            UPDATE creator_rounds
            SET tier_label = (
                SELECT CASE
                    WHEN c.fans >= 1000000 THEN '顶流'
                    WHEN c.fans >= 500000 THEN '头部'
                    WHEN c.fans >= 100000 THEN '腰部'
                    WHEN c.fans >= 10000 THEN '尾部'
                    WHEN c.fans IS NOT NULL THEN '素人'
                END
                FROM creators c
                WHERE c.platform = creator_rounds.platform
                  AND c.user_id = creator_rounds.user_id
            )
            WHERE tier_label IS NOT NULL
              AND tier_label NOT IN ({canonical_placeholders})
            """,
            TIER_LABELS,
        )
        status_map = {
            "待审核": "pending",
            "候选": "shortlisted",
            "备选": "shortlisted",
            "已推荐": "adopted",
            "已联系": "shortlisted",
            "已采用": "adopted",
            "未采用": "rejected",
            "已淘汰": "rejected",
            "candidate": "shortlisted",
            "recommended": "adopted",
            "contacted": "shortlisted",
            "dropped": "rejected",
        }
        for old, code in status_map.items():
            self._conn.execute(
                "UPDATE creator_rounds SET status = ? WHERE status = ?",
                (code, old),
            )
        api_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(api_calls)").fetchall()
        }
        if "job_id" not in api_columns:
            self._conn.execute("ALTER TABLE api_calls ADD COLUMN job_id INTEGER")
        if "provider" not in api_columns:
            self._conn.execute(
                "ALTER TABLE api_calls ADD COLUMN provider TEXT NOT NULL DEFAULT 'dataflow'"
            )
        if "cost_native" not in api_columns:
            self._conn.execute(
                "ALTER TABLE api_calls ADD COLUMN cost_native REAL NOT NULL DEFAULT 0"
            )
            self._conn.execute(
                "UPDATE api_calls SET cost_native = cost WHERE cost_native = 0"
            )
        if "cost_currency" not in api_columns:
            self._conn.execute(
                "ALTER TABLE api_calls ADD COLUMN cost_currency TEXT NOT NULL DEFAULT 'token'"
            )
        if "estimated_cost" not in api_columns:
            self._conn.execute(
                "ALTER TABLE api_calls ADD COLUMN estimated_cost INTEGER NOT NULL DEFAULT 0"
            )
        if "attempt" not in api_columns:
            self._conn.execute(
                "ALTER TABLE api_calls ADD COLUMN attempt INTEGER NOT NULL DEFAULT 1"
            )
        if "status" not in api_columns:
            self._conn.execute(
                "ALTER TABLE api_calls ADD COLUMN status TEXT NOT NULL DEFAULT 'ok'"
            )
        if "error" not in api_columns:
            self._conn.execute("ALTER TABLE api_calls ADD COLUMN error TEXT")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_api_calls_job ON api_calls (job_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_api_calls_provider ON api_calls (provider)"
        )
        user_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "can_collect" not in user_columns:
            self._conn.execute("ALTER TABLE users ADD COLUMN can_collect INTEGER NOT NULL DEFAULT 0")
        if "can_edit_leads" not in user_columns:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN can_edit_leads INTEGER NOT NULL DEFAULT 0"
            )
            self._conn.execute(
                "UPDATE users SET can_edit_leads = 1 WHERE can_collect = 1"
            )
        if "must_change_password" not in user_columns:
            self._conn.execute(
                "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
            )
        lead_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(leads)").fetchall()
        }
        if "conversion_lock" not in lead_columns:
            self._conn.execute("ALTER TABLE leads ADD COLUMN conversion_lock TEXT")
        if "conversion_locked_at" not in lead_columns:
            self._conn.execute("ALTER TABLE leads ADD COLUMN conversion_locked_at TEXT")
        lead_round_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(lead_rounds)").fetchall()
        }
        if "source_labels" not in lead_round_columns:
            self._conn.execute("ALTER TABLE lead_rounds ADD COLUMN source_labels TEXT")
        needs_lead_normalization = False
        for column, ddl in (
            ("matched_platform", "TEXT"),
            ("matched_user_id", "TEXT"),
            ("matched_round_id", "INTEGER"),
            ("matched_at", "TEXT"),
            ("match_confidence", "TEXT"),
        ):
            if column not in lead_columns:
                self._conn.execute(f"ALTER TABLE leads ADD COLUMN {column} {ddl}")
                needs_lead_normalization = True
        attempt_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(lead_attempts)").fetchall()
        }
        if "round_id" not in attempt_columns:
            self._conn.execute("ALTER TABLE lead_attempts ADD COLUMN round_id INTEGER")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_account ON leads (platform, account_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_profile ON leads (platform, profile_url)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_matched_round ON leads (matched_round_id)"
        )
        self._conn.commit()
        if needs_lead_normalization:
            self.normalize_lead_identities()
        job_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        if "heartbeat_at" not in job_columns:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN heartbeat_at TEXT")
        if "created_by" not in job_columns:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN created_by INTEGER")
        if "cancelled_by" not in job_columns:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN cancelled_by INTEGER")
        if "cancelled_at" not in job_columns:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN cancelled_at TEXT")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_status "
            "ON jobs (status, heartbeat_at)"
        )
        self._conn.commit()

        existing_fts = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'creator_search'"
        ).fetchone()
        if existing_fts:
            sql = str(existing_fts["sql"] or "").lower()
            self._has_fts = True
            self._fts_trigram = "trigram" in sql
        else:
            for tokenizer in ("trigram", "unicode61"):
                try:
                    self._conn.execute(
                        "CREATE VIRTUAL TABLE creator_search USING fts5("
                        "nickname, account_id, raw_title, tags_manual, source_keywords, "
                        "source_labels, round_id UNINDEXED, platform UNINDEXED, "
                        "user_id UNINDEXED, "
                        f"tokenize='{tokenizer}')"
                    )
                    self._has_fts = True
                    self._fts_trigram = tokenizer == "trigram"
                    break
                except sqlite3.OperationalError:
                    self._has_fts = False
        if self._has_fts:
            try:
                fts_count = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM creator_search"
                ).fetchone()["n"]
                creator_count = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM creator_rounds"
                ).fetchone()["n"]
                if int(fts_count) != int(creator_count):
                    self.rebuild_search_index()
            except sqlite3.OperationalError:
                self._has_fts = False
        self._conn.commit()
        indexes = self.try_create_lead_unique_indexes()
        if indexes and not all(indexes.values()):
            print("[leads] 存在重复线索，唯一索引未启用；可运行 codata-admin leads-dedupe --apply 清理")

    @contextmanager
    def transaction(self):
        if self._conn.in_transaction:
            depth = int(getattr(self, "_transaction_depth", 0)) + 1
            self._transaction_depth = depth
            savepoint = f"codata_sp_{depth}"
            self._conn.execute(f"SAVEPOINT {savepoint}")
            try:
                yield
            except BaseException:
                self._conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            finally:
                self._transaction_depth = max(0, depth - 1)
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.rollback()
            raise
        else:
            self._conn.commit()

    def _write(self, commit: bool = True):
        if not commit or self._conn.in_transaction:
            return nullcontext()
        return self._conn

    def close(self) -> None:
        self._conn.close()
