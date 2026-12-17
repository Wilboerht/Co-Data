from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codata.admin_cli import _backup, _backup_drill, _restore, _verify_backup
from codata.config import Settings
from codata.db import Database


class BackupRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.settings = Settings(host="", token="", output_dir=self.data)
        self.runtime_env = self.data / "runtime.env"
        (self.root / ".env").write_text("A=1\n", encoding="utf-8")
        self.runtime_env.write_text("TOKEN=runtime\n", encoding="utf-8")
        self.db = Database(self.data)
        self.round_id = self.db.create_round(
            ["咖啡"], pages=1, max_creators=None, name="BACKUP-ROUND"
        )
        attachments = self.data / "cooperation_attachments" / "1"
        attachments.mkdir(parents=True)
        (attachments / "quote.txt").write_text("evidence", encoding="utf-8")
        assets = self.data / "email_assets"
        assets.mkdir()
        (assets / ("a" * 32 + ".png")).write_bytes(b"logo")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _create_backup(self) -> Path:
        backup_root = self.root / "backups"
        _backup(
            self.db,
            self.settings,
            str(backup_root),
            project_root=self.root,
            runtime_env=self.runtime_env,
        )
        return next(backup_root.iterdir())

    def test_backup_manifest_and_verify(self) -> None:
        target = self._create_backup()
        report = _verify_backup(target)
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["has_manifest"])
        self.assertTrue((target / "manifest.json").is_file())
        self.assertTrue(
            (target / "cooperation_attachments" / "1" / "quote.txt").is_file()
        )
        self.assertTrue(
            (target / "email_assets" / ("a" * 32 + ".png")).is_file()
        )

    @unittest.skipIf(os.name == "nt", "Windows 不提供 POSIX 权限位")
    def test_backup_permissions_are_private(self) -> None:
        target = self._create_backup()
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)
        for path in target.rglob("*"):
            expected = 0o700 if path.is_dir() else 0o600
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected, str(path))

    def test_restore_overwrites_database_env_and_attachments(self) -> None:
        target = self._create_backup()
        self.db.delete_round(self.round_id, force=True)
        (self.data / "cooperation_attachments" / "1" / "quote.txt").unlink()
        (self.data / "email_assets" / ("a" * 32 + ".png")).unlink()
        (self.root / ".env").write_text("A=2\n", encoding="utf-8")
        self.runtime_env.write_text("TOKEN=changed\n", encoding="utf-8")
        self.db.close()
        _restore(
            self.settings,
            str(target),
            check_only=False,
            yes=True,
            project_root=self.root,
            runtime_env=self.runtime_env,
        )
        self.db = Database(self.data)
        self.assertIsNotNone(self.db.get_round(self.round_id))
        self.assertEqual((self.root / ".env").read_text(encoding="utf-8"), "A=1\n")
        self.assertEqual(
            self.runtime_env.read_text(encoding="utf-8"), "TOKEN=runtime\n"
        )
        self.assertTrue(
            (self.data / "cooperation_attachments" / "1" / "quote.txt").is_file()
        )
        self.assertTrue(
            (self.data / "email_assets" / ("a" * 32 + ".png")).is_file()
        )
        self.assertTrue(
            list(self.data.glob("codata.sqlite.bak-restore-before-*"))
        )

    def test_backup_drill_restores_into_temp_directory(self) -> None:
        _backup_drill(
            self.db,
            self.settings,
            project_root=self.root,
            runtime_env=self.runtime_env,
        )

    def test_backup_and_restore_email_key(self) -> None:
        from codata.email_crypto import decrypt_secret, encrypt_secret

        old_key = os.environ.get("CODATA_EMAIL_KEY_FILE")
        key_path = self.root / "email.key"
        os.environ["CODATA_EMAIL_KEY_FILE"] = str(key_path)
        try:
            token = encrypt_secret("smtp-client-secret")
            target = self._create_backup()
            self.assertTrue((target / "email.key").is_file())
            report = _verify_backup(target)
            self.assertTrue(report["ok"], report)

            self.db.close()
            key_path.unlink()
            try:
                _restore(
                    self.settings,
                    str(target),
                    check_only=False,
                    yes=True,
                    project_root=self.root,
                    runtime_env=self.runtime_env,
                )
                self.assertTrue(key_path.is_file())
                self.assertEqual(decrypt_secret(token), "smtp-client-secret")
            finally:
                self.db = Database(self.data)
        finally:
            if old_key is None:
                os.environ.pop("CODATA_EMAIL_KEY_FILE", None)
            else:
                os.environ["CODATA_EMAIL_KEY_FILE"] = old_key

    @unittest.skipIf(os.name == "nt", "Windows 不提供 POSIX 权限位")
    def test_restore_fresh_email_key_is_group_readable(self) -> None:
        from codata.email_crypto import encrypt_secret

        old_key = os.environ.get("CODATA_EMAIL_KEY_FILE")
        source_key = self.root / "source-email.key"
        os.environ["CODATA_EMAIL_KEY_FILE"] = str(source_key)
        try:
            encrypt_secret("smtp-secret")
            target = self._create_backup()
            self.db.close()
            destination = self.data / "restored-email.key"
            try:
                _restore(
                    self.settings,
                    str(target),
                    check_only=False,
                    yes=True,
                    project_root=self.root,
                    runtime_env=self.runtime_env,
                    email_key_path=destination,
                )
                self.assertTrue(destination.is_file())
                self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o640)
            finally:
                self.db = Database(self.data)
        finally:
            if old_key is None:
                os.environ.pop("CODATA_EMAIL_KEY_FILE", None)
            else:
                os.environ["CODATA_EMAIL_KEY_FILE"] = old_key

    def test_verify_detects_tampered_email_key(self) -> None:
        target = self._create_backup()
        (target / "email.key").write_bytes(b"tampered-key")
        report = _verify_backup(target)
        self.assertFalse(report["ok"])
        self.assertTrue(any("email.key" in item for item in report["errors"]))

    def test_verify_detects_missing_file(self) -> None:
        target = self._create_backup()
        (target / "cooperation_attachments" / "1" / "quote.txt").unlink()
        report = _verify_backup(target)
        self.assertFalse(report["ok"])
        self.assertTrue(any("缺少文件" in item for item in report["errors"]))


if __name__ == "__main__":
    unittest.main()
