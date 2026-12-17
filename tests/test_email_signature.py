from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codata.email_signature import compose_email_bodies
from codata.email_templates import render_template, sender_context


class EmailSignatureTests(unittest.TestCase):
    def signature(self, **overrides):
        value = {
            "enabled": 1,
            "brand_name": "Moidas",
            "tagline": "Data <Work>",
            "website": "https://example.com/?a=1&b=2",
            "contact_email": "hello@example.com",
            "contact_phone": "123",
            "contact_wechat": "wx-123",
            "address": "Road 1",
            "footer_text": "Footer",
            "accent_color": "#ff0000",
            "logo_path": "a" * 32 + ".png",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
        value.update(overrides)
        return value

    def test_html_and_text_signature(self) -> None:
        text, html_body = compose_email_bodies(
            body="Hello <world>\nline2\n\n第二段",
            signature=self.signature(),
            public_url="https://codata.example.com",
            unsubscribe_url="https://codata.example.com/u?token=x",
            contact="reply@example.com",
        )
        self.assertIn("Moidas", text)
        self.assertIn("微信：wx-123", text)
        self.assertIn("https://codata.example.com/u?token=x", text)
        self.assertIsNotNone(html_body)
        assert html_body is not None
        self.assertIn("https://codata.example.com/api/email/signature/logo?v=", html_body)
        self.assertIn("Hello &lt;world&gt;<br>", html_body)
        self.assertEqual(html_body.count('<p style="margin:0 0 16px 0;">'), 2)
        self.assertIn("Data &lt;Work&gt;", html_body)
        self.assertIn("微信：wx-123", html_body)
        self.assertIn("https://example.com/?a=1&amp;b=2", html_body)
        self.assertLess(html_body.index("Moidas"), html_body.index("退订"))
        self.assertIn("退订", html_body)
        self.assertIn("border-top:1px solid #e5e7eb", html_body)
        self.assertNotIn("background:#f5f5f4", html_body)
        self.assertNotIn("border-radius:12px", html_body)
        self.assertNotIn("max-width:600px", html_body)

    def test_empty_sender_labels_are_removed_from_rendered_template(self) -> None:
        rendered = render_template(
            "Hi {{nickname}},\n\nWeChat:\n微信：{{sender_wechat}}\n\nThanks",
            {"nickname": "Mia", "sender_wechat": ""},
        )
        self.assertEqual(rendered, "Hi Mia,\n\nThanks")

    def test_sender_contact_name_and_legacy_variable_fallback(self) -> None:
        context = sender_context(
            {
                "from_name": "NIHPLOD Brand Media Department",
                "sender_contact_name": "Jessi Zhang",
                "from_email": "contact@nihplod.cn",
                "sender_title": "品牌经理",
                "sender_wechat": "jessi3587",
                "label": "内部备注",
            }
        )
        self.assertEqual(context["from_name"], "NIHPLOD Brand Media Department")
        self.assertEqual(context["contact_name"], "Jessi Zhang")
        self.assertEqual(context["sender_name"], "Jessi Zhang")
        self.assertEqual(context["account_name"], "NIHPLOD Brand Media Department")
        self.assertEqual(
            render_template("{{sender_title}} {{sender_name}}", context),
            "品牌经理 Jessi Zhang",
        )
        fallback = sender_context(
            {
                "from_name": "NIHPLOD Brand Media Department",
                "sender_contact_name": "",
            }
        )
        self.assertEqual(fallback["contact_name"], "NIHPLOD Brand Media Department")
        self.assertEqual(fallback["sender_name"], "NIHPLOD Brand Media Department")

    def test_disabled_signature_keeps_text_only(self) -> None:
        text, html_body = compose_email_bodies(
            body="Body",
            signature=self.signature(enabled=0),
            public_url="",
            unsubscribe_url="",
            contact="reply@example.com",
        )
        self.assertIsNone(html_body)
        self.assertNotIn("退订", text)
        self.assertNotIn("Moidas", text)


if __name__ == "__main__":
    unittest.main()
