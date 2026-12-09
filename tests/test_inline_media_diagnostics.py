"""Regression tests for actionable inline-media failure diagnostics.

Run with: python -m unittest gamehub.tests.test_inline_media_diagnostics -v
"""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InlineMediaDiagnosticsTests(unittest.TestCase):
    def test_polling_subscribes_to_chosen_inline_result(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"chosen_inline_result"', source)

    def test_handler_logs_each_early_exit_and_telegram_failure(self):
        source = (ROOT / "handlers" / "inline.py").read_text(encoding="utf-8")
        for marker in (
            "[INLINE_MEDIA] chosen result received",
            "inline_message_id",
            "NO_MEDIA",
            "LOCAL_FILE_MISSING",
            "GIF_PREPARATION_FAILED",
            "PUBLIC_URL_RESOLUTION_FAILED",
            "TELEGRAM_EDIT_MEDIA_FAILED",
            "[INLINE_MEDIA] SUCCESS",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, source)

    def test_failure_log_includes_exception_type_and_text(self):
        source = (ROOT / "handlers" / "inline.py").read_text(encoding="utf-8")
        self.assertIn("type(exc).__name__", source)
        self.assertIn("exc,", source)
        self.assertIn("logger.exception(", source)


if __name__ == "__main__":
    unittest.main()
