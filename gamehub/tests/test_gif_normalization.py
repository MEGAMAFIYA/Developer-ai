"""GIF upload normalization regression tests.

Run with: python -m unittest gamehub.tests.test_gif_normalization -v
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from services.upload_service import ensure_gif_file


class GifNormalizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_gif_is_left_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "valid.gif"
            original = b"GIF89a" + b"\x00" * 32
            path.write_bytes(original)
            await ensure_gif_file(path)
            self.assertEqual(path.read_bytes(), original)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
    async def test_telegram_mp4_animation_saved_as_gif_is_converted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mp4 = root / "source.mp4"
            gif = root / "legacy-animation.gif"
            subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=red:s=160x120:d=1:r=8",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(mp4),
                ],
                check=True,
            )
            gif.write_bytes(mp4.read_bytes())
            await ensure_gif_file(gif)
            self.assertTrue(gif.read_bytes().startswith((b"GIF87a", b"GIF89a")))


if __name__ == "__main__":
    unittest.main()
