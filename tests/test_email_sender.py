from __future__ import annotations

import os
import smtplib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codata.email_sender import (
    EmailSendError,
    _TOKEN_CACHE,
    _open_server,
    _validate_host,
    get_smtp_credential,
    send_plain_email,
    test_smtp,
    validate_microsoft_oauth_account,
)

ACCOUNT = {
    "host": "smtp.example.com",
    "port": 587,
    "security": "starttls",
    "username": "ops@example.com",
    "from_name": "运营",
    "from_email": "ops@example.com",
    "reply_to": "",
}


class FakeSMTP:
    def __init__(self, *args, **kwargs) -> None:
        self.messages = []
        self.started_tls = False
        self.logged_in = False
        self.quit_called = False
        self.close_called = False

    def ehlo(self) -> None:
        return None

    def starttls(self, context=None) -> None:
        self.started_tls = True

    def login(self, username: str, password: str) -> None:
        self.logged_in = True

    def auth(self, mechanism, authobject, *, initial_response_ok=True) -> None:
        self.oauth_mechanism = mechanism
        self.oauth_response = authobject()

    def send_message(self, message) -> None:
        self.messages.append(message)

    def quit(self) -> None:
        self.quit_called = True

    def close(self) -> None:
        self.close_called = True


class EmailSenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.old_private = os.environ.pop("CODATA_SMTP_ALLOW_PRIVATE", None)
        self.old_plain = os.environ.pop("CODATA_SMTP_ALLOW_PLAINTEXT", None)

    def tearDown(self) -> None:
        for key, value in (
            ("CODATA_SMTP_ALLOW_PRIVATE", self.old_private),
            ("CODATA_SMTP_ALLOW_PLAINTEXT", self.old_plain),
        ):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_private_host_is_rejected_by_default(self) -> None:
        with patch(
            "codata.email_sender.socket.getaddrinfo",
            return_value=[(None, None, None, None, ("10.0.0.5", 0))],
        ):
            with self.assertRaises(EmailSendError):
                _validate_host("smtp.internal")

    def test_private_host_allowed_with_flag(self) -> None:
        os.environ["CODATA_SMTP_ALLOW_PRIVATE"] = "true"
        with patch(
            "codata.email_sender.socket.getaddrinfo",
            return_value=[(None, None, None, None, ("10.0.0.5", 0))],
        ):
            self.assertEqual(_validate_host("smtp.internal"), "smtp.internal")

    def test_plaintext_smtp_requires_flag(self) -> None:
        account = {**ACCOUNT, "security": "none"}
        with patch("codata.email_sender._validate_host", return_value="smtp.example.com"):
            with self.assertRaises(EmailSendError):
                _open_server(account, timeout=1)

    def test_unknown_security_mode_is_rejected(self) -> None:
        account = {**ACCOUNT, "security": "bogus"}
        with patch("codata.email_sender._validate_host", return_value="smtp.example.com"):
            with self.assertRaises(EmailSendError) as raised:
                _open_server(account, timeout=1)
        self.assertEqual(raised.exception.kind, "config")

    def test_header_injection_is_sanitized(self) -> None:
        fake = FakeSMTP()
        with patch("codata.email_sender._validate_host", return_value="smtp.example.com"):
            with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                message_id = send_plain_email(
                    ACCOUNT,
                    "password",
                    to="to@example.com",
                    subject="Hello\r\nBcc: evil@example.com",
                    body="正文",
                )
        self.assertTrue(message_id)
        self.assertTrue(fake.started_tls)
        self.assertTrue(fake.logged_in)
        message = fake.messages[0]
        self.assertNotIn("\r", message["Subject"])
        self.assertNotIn("\n", message["Subject"])
        self.assertNotIn("Bcc", message)

    def test_test_smtp_connect_only(self) -> None:
        fake = FakeSMTP()
        with patch("codata.email_sender._validate_host", return_value="smtp.example.com"):
            with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                result = test_smtp(ACCOUNT, "password")
        self.assertEqual(result, {"ok": True, "sent_test": False})
        self.assertTrue(fake.logged_in)
    def test_starttls_failure_closes_connection(self) -> None:
        fake = FakeSMTP()
        with patch.object(
            fake, "starttls", side_effect=smtplib.SMTPException("TLS unavailable")
        ):
            with patch(
                "codata.email_sender._validate_host", return_value="smtp.example.com"
            ):
                with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                    with self.assertRaises(EmailSendError):
                        _open_server(ACCOUNT)
        self.assertTrue(fake.quit_called)

    def test_fixed_message_id_and_unsubscribe_headers(self) -> None:
        fake = FakeSMTP()
        with patch("codata.email_sender._validate_host", return_value="smtp.example.com"):
            with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                result = send_plain_email(
                    ACCOUNT,
                    "password",
                    to="to@example.com",
                    subject="Subject",
                    body="Body",
                    message_id="<fixed-id@example.com>",
                    headers={"List-Unsubscribe": "<https://example.com/unsubscribe>"},
                )
        self.assertEqual(result, "<fixed-id@example.com>")
        self.assertTrue(fake.messages[0]["Date"])
        self.assertEqual(fake.messages[0]["Message-ID"], "<fixed-id@example.com>")
        self.assertEqual(
            fake.messages[0]["List-Unsubscribe"],
            "<https://example.com/unsubscribe>",
        )

    def test_html_alternative_is_added(self) -> None:
        fake = FakeSMTP()
        with patch("codata.email_sender._validate_host", return_value="smtp.example.com"):
            with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                send_plain_email(
                    ACCOUNT,
                    "password",
                    to="to@example.com",
                    subject="Subject",
                    body="Plain",
                    html_body="<p>HTML</p>",
                )
        message = fake.messages[0]
        self.assertTrue(message.is_multipart())
        self.assertEqual(
            [part.get_content_type() for part in message.iter_parts()],
            ["text/plain", "text/html"],
        )

    def test_network_failure_during_send_is_unknown(self) -> None:
        fake = FakeSMTP()
        with patch.object(fake, "send_message", side_effect=OSError("connection lost")):
            with patch(
                "codata.email_sender._validate_host", return_value="smtp.example.com"
            ):
                with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                    with self.assertRaises(EmailSendError) as raised:
                        send_plain_email(
                            ACCOUNT,
                            "password",
                            to="to@example.com",
                            subject="Subject",
                            body="Body",
                        )
        self.assertEqual(raised.exception.kind, "unknown")
        self.assertTrue(fake.quit_called)

    def oauth_account(self) -> dict:
        return {
            **ACCOUNT,
            "host": "smtp.office365.com",
            "port": 587,
            "security": "starttls",
            "auth_method": "microsoft_oauth",
            "oauth_tenant_id": "00000000-0000-0000-0000-000000000001",
            "oauth_client_id": "00000000-0000-0000-0000-000000000002",
        }

    def test_microsoft_oauth_rejects_untrusted_host(self) -> None:
        with self.assertRaises(EmailSendError) as raised:
            validate_microsoft_oauth_account(
                {**self.oauth_account(), "host": "smtp.example.com"}
            )
        self.assertEqual(raised.exception.kind, "config")

    def test_microsoft_token_is_scoped_and_cached(self) -> None:
        _TOKEN_CACHE.clear()
        self.addCleanup(_TOKEN_CACHE.clear)
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                json={"access_token": "oauth-access-token", "expires_in": 3600},
            )

        real_client = httpx.Client

        def client_factory(*args, **kwargs):
            return real_client(
                *args,
                transport=httpx.MockTransport(handler),
                **kwargs,
            )

        with patch("codata.email_sender.httpx.Client", new=client_factory):
            first = get_smtp_credential(self.oauth_account(), "client-secret")
            second = get_smtp_credential(self.oauth_account(), "client-secret")
        self.assertEqual(first, "oauth-access-token")
        self.assertEqual(second, first)
        self.assertEqual(len(requests), 1)
        self.assertIn("client_credentials", requests[0].content.decode())
        self.assertIn("https%3A%2F%2Foutlook.office365.com%2F.default", requests[0].content.decode())

    def test_microsoft_oauth_uses_xoauth2(self) -> None:
        fake = FakeSMTP()
        with patch("codata.email_sender._validate_host", return_value="smtp.office365.com"):
            with patch("codata.email_sender.smtplib.SMTP", return_value=fake):
                result = test_smtp(self.oauth_account(), "oauth-access-token")
        self.assertTrue(result["ok"])
        self.assertEqual(fake.oauth_mechanism, "XOAUTH2")
        self.assertIn("user=ops@example.com", fake.oauth_response)
        self.assertIn("auth=Bearer oauth-access-token", fake.oauth_response)


if __name__ == "__main__":
    unittest.main()
