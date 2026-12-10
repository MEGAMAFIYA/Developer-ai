"""Static regression checks for Render webhook rollout and inline GIF delivery.

Run: python -m unittest gamehub.tests.test_webhook_rollout -v
"""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class WebhookRolloutTests(unittest.TestCase):
    def test_render_defaults_to_webhook_and_registers_secret(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"RENDER_EXTERNAL_URL"', source)
        self.assertIn('bot.set_webhook(', source)
        self.assertIn('secret_token=_webhook_secret()', source)
        self.assertIn('drop_pending_updates=False', source)

    def test_chosen_inline_result_is_allowed_for_both_delivery_modes(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count('"chosen_inline_result"'), 2)

    def test_webhook_validates_secret_and_dispatches_update(self):
        source = (ROOT / "api" / "app.py").read_text(encoding="utf-8")
        for marker in (
            '@app.post("/telegram/webhook")',
            "X-Telegram-Bot-Api-Secret-Token",
            "hmac.compare_digest",
            "Update.model_validate",
            "feed_update",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

    def test_inline_media_logs_success_and_failure_reasons(self):
        source = (ROOT / "handlers" / "inline.py").read_text(encoding="utf-8")
        for marker in (
            "[INLINE_MEDIA] chosen result received",
            "NO_MEDIA",
            "LOCAL_FILE_MISSING",
            "GIF_PREPARATION_FAILED",
            "PUBLIC_URL_RESOLUTION_FAILED",
            "TELEGRAM_EDIT_MEDIA_FAILED",
            "[INLINE_MEDIA] SUCCESS",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, source)


if __name__ == "__main__":
    unittest.main()
