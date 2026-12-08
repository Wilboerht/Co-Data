from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codata.db import Database


class EmailAccountDbTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name))
        self.round_id = self.db.create_round(
            ["咖啡"], pages=1, max_creators=None, name="EMAIL-DB"
        )
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "u-email", "nickname": "达人"}
        )
        self.db.add_creator_round(self.round_id, "xhs", "u-email")
        self.db.update_review(
            self.round_id, "xhs", "u-email", status="adopted"
        )
        self.db.update_review(self.round_id, "xhs", "u-email", status="adopted")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _account(self, *, scope: str = "personal", owner: int | None = 1) -> int:
        return self.db.create_email_account(
            scope=scope,
            owner_user_id=owner,
            label="测试",
            from_name="运营",
            from_email="ops@example.com",
            reply_to="",
            host="smtp.example.com",
            port=587,
            security="starttls",
            username="ops@example.com",
            password_encrypted="token",
            key_fingerprint="fp",
            daily_limit=20,
            created_by=1,
        )

    def _campaign(
        self,
        *,
        account_id: int,
        recipients: list[dict[str, str]] | None = None,
        schedule: bool = False,
        policy_mode: str = "campaign",
    ) -> dict:
        return self.db.create_email_campaign(
            name="外联",
            account_id=account_id,
            subject="Hi",
            body="Hello",
            timezone="UTC",
            window_start="00:00",
            window_end="23:59",
            weekdays="[1,2,3,4,5,6,7]",
            interval_seconds=60,
            jitter_seconds=0,
            daily_limit=20,
            auto_mark_contacted=False,
            recipients=recipients
            or [
                {
                    "platform": "xhs",
                    "user_id": "u-email",
                    "email": "cool@example.com",
                }
            ],
            created_by=1,
            scheduled_start="2030-01-01T00:00:00+00:00" if schedule else None,
            schedule=schedule,
            policy_mode=policy_mode,
        )

    def test_account_scope_and_updates(self) -> None:
        personal = self._account(owner=7)
        shared = self._account(scope="shared", owner=None)
        self.assertEqual(
            [item["id"] for item in self.db.list_email_accounts(7)],
            [shared, personal],
        )
        self.assertEqual(
            [item["id"] for item in self.db.list_email_accounts(8)], [shared]
        )
        self.db.update_email_account(personal, label="新名称", daily_limit=50)
        row = self.db.get_email_account(personal)
        self.assertEqual(row["label"], "新名称")
        self.assertEqual(row["daily_limit"], 50)
        self.db.update_email_account(personal, daily_limit=0)
        self.assertEqual(self.db.get_email_account(personal)["daily_limit"], 0)
        self.db.mark_email_account_test(personal, "认证失败")
        self.assertEqual(self.db.get_email_account(personal)["last_test_error"], "认证失败")
        self.db.delete_email_account(personal)
        self.assertIsNone(self.db.get_email_account(personal))

    def test_creator_emails_primary_switch_and_dedupe(self) -> None:
        first = self.db.add_creator_email(
            "xhs", "u-email", "A@Example.com", label="主邮箱", is_primary=True
        )
        self.assertEqual(first["email_normalized"], "a@example.com")
        self.assertEqual(first["is_primary"], 1)
        second = self.db.add_creator_email(
            "xhs", "u-email", "b@example.com", is_primary=False
        )
        self.assertEqual(second["is_primary"], 0)
        promoted = self.db.set_primary_creator_email(second["id"])
        self.assertEqual(promoted["is_primary"], 1)
        items = self.db.creator_emails("xhs", "u-email")
        self.assertEqual([item["email_normalized"] for item in items], ["b@example.com", "a@example.com"])
        self.assertEqual([item["is_primary"] for item in items], [1, 0])
        updated = self.db.add_creator_email(
            "xhs", "u-email", "a@example.com", label="更新", is_primary=False
        )
        self.assertEqual(updated["label"], "更新")
        with self.assertRaises(ValueError):
            self.db.add_creator_email("xhs", "u-email", "bad-email")
        with self.assertRaises(ValueError):
            self.db.add_creator_email(
                "xhs",
                "u-email",
                "a@example.com><img/src=x/onerror=alert(1)>",
            )


    def test_outbox_includes_not_adopted_with_reason(self) -> None:
        self.db.add_creator_email(
            "xhs", "u-email", "email@example.com", is_primary=True
        )
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "u-pending", "nickname": "未采用"}
        )
        self.db.add_creator_round(self.round_id, "xhs", "u-pending")
        self.db.add_creator_email(
            "xhs", "u-pending", "pending@example.com", is_primary=True
        )
        result = self.db.email_outbox(platform="xhs")
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["counts"]["ready"], 1)
        self.assertEqual(result["counts"]["not_adopted"], 1)
        statuses = {item["user_id"]: item["status"] for item in result["items"]}
        self.assertEqual(statuses["u-email"], "ready")
        self.assertEqual(statuses["u-pending"], "not_adopted")
        filtered = self.db.email_outbox(platform="xhs", status="not_adopted")
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["user_id"], "u-pending")
        by_round = self.db.email_outbox(platform="xhs", round_id=self.round_id)
        self.assertEqual(by_round["total"], 2)
        self.assertEqual(by_round["counts"]["not_adopted"], 1)

    def test_outbox_status_and_recipient_actions(self) -> None:
        self.db.update_review(
            self.round_id, "xhs", "u-email", status="adopted"
        )
        self.db.add_creator_email(
            "xhs", "u-email", "cool@example.com", is_primary=True
        )
        account_id = self._account()
        ready = self.db.email_outbox(
            platform="xhs", cooldown_days=30, creator_cooldown_days=90
        )
        self.assertEqual(ready["total"], 1)
        self.assertEqual(ready["items"][0]["status"], "ready")
        self.assertEqual(ready["counts"]["ready"], 1)

        self._campaign(account_id=account_id, schedule=True)
        pending = self.db.email_outbox(platform="xhs", status="pending")
        self.assertEqual(pending["total"], 1)
        recipient_id = pending["items"][0]["recipient_id"]
        self.assertIsNotNone(recipient_id)
        self.db.cancel_email_recipient(int(recipient_id))
        cancelled = self.db.email_outbox(platform="xhs", status="skipped")
        self.assertEqual(cancelled["total"], 1)
        self.assertEqual(cancelled["items"][0]["error_code"], "cancelled")

        second = self._campaign(account_id=account_id, schedule=True)
        recipient = self.db._conn.execute(
            "SELECT id FROM email_recipients WHERE campaign_id = ?",
            (second["campaign_id"],),
        ).fetchone()
        self.db._conn.execute(
            "UPDATE email_recipients SET status = 'failed', "
            "error_code = 'permanent', error_message = '拒绝', updated_at = ? "
            "WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), int(recipient["id"])),
        )
        self.db._conn.commit()
        self.db.sync_email_creator_state("xhs", "u-email")
        failed = self.db.email_outbox(platform="xhs", status="failed")
        self.assertEqual(failed["total"], 1)
        self.assertEqual(
            self.db.retry_email_recipient(int(recipient["id"])),
            second["campaign_id"],
        )
        retried = self.db.email_outbox(platform="xhs", status="pending")
        self.assertEqual(retried["total"], 1)
        self.assertEqual(
            self.db.cancel_email_recipient(int(recipient["id"])), second["campaign_id"]
        )

    def test_user_permission_column(self) -> None:
        user_id = self.db.create_user("sender", "hash", can_send_email=True)
        self.assertTrue(self.db.get_user(user_id)["can_send_email"])
        self.db.update_user(user_id, can_send_email=False)
        self.assertFalse(self.db.get_user(user_id)["can_send_email"])
    def test_connection_update_invalidates_test_and_auth_state(self) -> None:
        account_id = self._account()
        self.db.mark_email_account_test(account_id, None)
        self.db.mark_email_account_auth_failed(account_id, "旧认证错误")
        self.db.update_email_account(account_id, host="smtp.new.example.com")
        account = self.db.get_email_account(account_id)
        self.assertIsNone(account["last_test_at"])
        self.assertEqual(account["last_test_error"], "")
        self.assertIsNone(account["auth_failed_at"])
        self.assertEqual(account["auth_error"], "")

    def test_deleting_primary_email_promotes_next(self) -> None:
        first = self.db.add_creator_email(
            "xhs", "u-email", "first@example.com", is_primary=True
        )
        second = self.db.add_creator_email(
            "xhs", "u-email", "second@example.com"
        )
        self.db.delete_creator_email(first["id"])
        emails = self.db.creator_emails("xhs", "u-email")
        self.assertEqual(len(emails), 1)
        self.assertEqual(emails[0]["id"], second["id"])
        self.assertEqual(emails[0]["is_primary"], 1)

    def test_atomic_schedule_duplicate_protection_and_account_delete_guard(self) -> None:
        account_id = self._account()
        first = self._campaign(account_id=account_id, schedule=True)
        self.assertEqual(
            self.db.email_campaign_detail(first["campaign_id"])["status"],
            "scheduled",
        )
        with self.assertRaises(ValueError):
            self.db.delete_email_account(account_id)
        with self.assertRaises(ValueError):
            self._campaign(account_id=account_id)
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "u-two", "nickname": "达人二"}
        )
        self.db.add_creator_round(self.round_id, "xhs", "u-two")
        self.db.update_review(self.round_id, "xhs", "u-two", status="adopted")
        mixed = self._campaign(
            account_id=account_id,
            recipients=[
                {
                    "platform": "xhs",
                    "user_id": "u-email",
                    "email": "cool@example.com",
                },
                {
                    "platform": "xhs",
                    "user_id": "u-two",
                    "email": "two@example.com",
                },
            ],
        )
        self.assertEqual(mixed["inserted"], 1)
        self.assertEqual(len(mixed["skipped"]), 1)
        self.assertIn("未结束", mixed["skipped"][0]["reason"])

    def test_zero_valid_recipients_rolls_back_campaign_and_email(self) -> None:
        account_id = self._account()
        self.db.add_email_suppression("cool@example.com", reason="退订")
        with self.assertRaises(ValueError):
            self._campaign(account_id=account_id)
        campaigns = self.db._conn.execute(
            "SELECT COUNT(*) AS n FROM email_campaigns"
        ).fetchone()["n"]
        self.assertEqual(campaigns, 0)
        self.assertEqual(self.db.creator_emails("xhs", "u-email"), [])

    def test_disabled_account_cannot_be_scheduled(self) -> None:
        account_id = self._account()
        campaign = self._campaign(account_id=account_id)
        self.db.update_email_account(account_id, enabled=False)
        with self.assertRaises(ValueError):
            self.db.schedule_email_campaign(
                campaign["campaign_id"],
                scheduled_start=None,
                timezone="UTC",
                window_start="00:00",
                window_end="23:59",
                weekdays="[1,2,3,4,5,6,7]",
                interval_seconds=60,
                jitter_seconds=0,
                daily_limit=20,
            )
        self.assertEqual(
            self.db.email_campaign_detail(campaign["campaign_id"])["status"],
            "draft",
        )
    def test_unknown_retry_requires_confirmation_and_preserves_pause(self) -> None:
        account_id = self._account()
        campaign = self._campaign(account_id=account_id, schedule=True)
        recipient = self.db.email_campaign_recipients(campaign["campaign_id"])["items"][0]
        self.db._conn.execute(
            "UPDATE email_recipients SET status = 'failed', error_code = 'unknown' WHERE id = ?",
            (recipient["id"],),
        )
        self.db.pause_email_campaign(campaign["campaign_id"], "用户暂停")
        self.db._conn.commit()
        self.db.sync_email_creator_state("xhs", "u-email")
        with self.assertRaises(ValueError):
            self.db.retry_email_recipient(int(recipient["id"]))
        self.db.retry_email_recipient(int(recipient["id"]), confirm_unknown=True)
        self.assertEqual(
            self.db.email_recipient(int(recipient["id"]))["status"], "pending"
        )
        self.assertEqual(
            self.db.email_campaign_detail(campaign["campaign_id"])["status"],
            "paused",
        )

    def test_unknown_blocks_new_campaign_until_resolved(self) -> None:
        account_id = self._account()
        campaign = self._campaign(account_id=account_id, schedule=True)
        recipient = self.db.email_campaign_recipients(campaign["campaign_id"])["items"][0]
        self.db._conn.execute(
            "UPDATE email_recipients SET status = 'failed', error_code = 'unknown' WHERE id = ?",
            (recipient["id"],),
        )
        self.db._conn.commit()
        self.db.sync_email_creator_state("xhs", "u-email")
        with self.assertRaises(ValueError):
            self._campaign(account_id=account_id, schedule=True)
        resolved = self.db.resolve_email_unknown(
            int(recipient["id"]), delivered=True, actor_user_id=1
        )
        self.assertEqual(resolved["id"], recipient["id"])
        self.assertEqual(
            self.db.email_recipient(int(recipient["id"]))["status"], "sent"
        )
        again = self._campaign(account_id=account_id, schedule=True)
        self.assertEqual(again["inserted"], 1)

    def test_unknown_resolution_uses_account_timezone_for_sent_date(self) -> None:
        account_id = self._account()
        self.db.update_email_account(account_id, timezone="Asia/Shanghai")
        campaign = self._campaign(account_id=account_id, schedule=True)
        recipient = self.db.email_campaign_recipients(campaign["campaign_id"])["items"][0]
        self.db._conn.execute(
            "UPDATE email_recipients SET status = 'failed', error_code = 'unknown' WHERE id = ?",
            (recipient["id"],),
        )
        self.db._conn.commit()
        self.db.sync_email_creator_state("xhs", "u-email")

        with patch(
            "codata.persistence.email_accounts.utc_now",
            return_value="2026-01-01T16:30:00+00:00",
        ):
            self.db.resolve_email_unknown(
                int(recipient["id"]), delivered=True, actor_user_id=1
            )

        resolved = self.db.email_recipient(int(recipient["id"]))
        self.assertEqual(resolved["sent_at"], "2026-01-01T16:30:00+00:00")
        self.assertEqual(resolved["sent_date"], "2026-01-02")

    def test_bulk_resume_only_recovers_fixed_auth_campaigns(self) -> None:
        account_id = self._account()
        manual = self._campaign(account_id=account_id, schedule=True)
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "u-two", "nickname": "达人二"}
        )
        self.db.add_creator_round(self.round_id, "xhs", "u-two")
        self.db.update_review(self.round_id, "xhs", "u-two", status="adopted")
        auth = self._campaign(
            account_id=account_id,
            recipients=[
                {"platform": "xhs", "user_id": "u-two", "email": "two@example.com"}
            ],
            schedule=True,
        )
        self.db.pause_email_campaign(manual["campaign_id"], "用户暂停")
        self.db.pause_email_campaign(auth["campaign_id"], "发件账号认证失败，请更新密码")
        self.db.clear_email_account_auth(account_id)
        resumed = self.db.resume_paused_campaigns_for_account(account_id)
        self.assertEqual(resumed, 1)
        self.assertEqual(
            self.db.email_campaign_detail(manual["campaign_id"])["status"], "paused"
        )
        self.assertEqual(
            self.db.email_campaign_detail(auth["campaign_id"])["status"], "scheduled"
        )
        self.assertEqual(
            self.db.list_email_accounts(1)[0]["recoverable_campaigns"], 0
        )

    def test_outbox_after_cooldown_is_ready_and_has_campaign_metadata(self) -> None:
        account_id = self._account()
        campaign = self._campaign(account_id=account_id, schedule=True)
        self.db._conn.execute(
            "UPDATE email_recipients SET status = 'sent', sent_at = ?, "
            "sent_date = '2020-01-01', next_attempt_at = NULL WHERE campaign_id = ?",
            ("2020-01-01T00:00:00+00:00", campaign["campaign_id"]),
        )
        self.db._conn.execute(
            "UPDATE email_campaigns SET status = 'completed' WHERE id = ?",
            (campaign["campaign_id"],),
        )
        self.db._conn.commit()
        self.db.sync_email_creator_state("xhs", "u-email")
        result = self.db.email_outbox(platform="xhs")
        self.assertEqual(result["items"][0]["status"], "ready")
        self.assertEqual(result["items"][0]["campaign_status"], "completed")
        self.assertIn("campaign_name", result["items"][0])
        self.assertIn("next_attempt_at", result["items"][0])

    def test_creation_skips_are_persisted_and_email_label_is_preserved(self) -> None:
        account_id = self._account()
        self.db.add_creator_email(
            "xhs", "u-email", "cool@example.com", label="重要客户"
        )
        self.db.upsert_creator_basic(
            {"platform": "xhs", "user_id": "u-two", "nickname": "达人二"}
        )
        self.db.add_creator_round(self.round_id, "xhs", "u-two")
        self.db.update_review(self.round_id, "xhs", "u-two", status="adopted")
        self.db.add_email_suppression("two@example.com", reason="退订")
        result = self._campaign(
            account_id=account_id,
            recipients=[
                {"platform": "xhs", "user_id": "u-email", "email": "cool@example.com"},
                {"platform": "xhs", "user_id": "u-two", "email": "two@example.com"},
            ],
        )
        self.assertEqual(result["inserted"], 1)
        skips = self.db.email_campaign_skips(result["campaign_id"])
        self.assertEqual(len(skips), 1)
        self.assertEqual(skips[0]["reason"], "邮箱在退订名单")
        self.assertEqual(
            self.db.creator_emails("xhs", "u-email")[0]["label"], "重要客户"
        )

    def test_unsubscribe_page_escapes_dynamic_content(self) -> None:
        from codata.http_api.common import _unsubscribe_page

        page = _unsubscribe_page(
            "<script>alert(1)</script>",
            '***@example.com"><img/src=x/onerror=alert(1)>',
            token='"><script>alert(2)</script>',
            confirm=True,
        )
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("<img/src=x/onerror=alert(1)>", page)
        self.assertNotIn('"><script>alert(2)</script>', page)
        self.assertIn("&lt;script&gt;", page)


if __name__ == "__main__":
    unittest.main()
