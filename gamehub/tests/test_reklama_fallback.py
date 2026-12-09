"""Regression tests for Telethon-first advertisement delivery and Bot API fallback.

Run from the repository root with the project's requirements installed:
    python -m unittest discover -s gamehub/tests -p 'test_reklama_fallback.py' -v
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

GAMEHUB_DIR = Path(__file__).resolve().parents[1]
if str(GAMEHUB_DIR) not in sys.path:
    sys.path.insert(0, str(GAMEHUB_DIR))

from telethon.errors.rpcerrorlist import ChatSendInlineForbiddenError
from services import reklama_service as service_module
from services.reklama_service import GroupJob, ReklamaError, ReklamaService


class FakePick:
    result = SimpleNamespace(id="game:demo")

    def __init__(self):
        self.click = AsyncMock()


class FakeTelethonClient:
    def __init__(self, exc=None):
        self.exc = exc
        self.pick = FakePick()
        self.inline_query = AsyncMock(side_effect=self._query)
        self.get_entity = AsyncMock(return_value=object())

    async def _query(self, *args, **kwargs):
        if self.exc:
            raise self.exc
        return [self.pick]


class FakeBot:
    def __init__(self):
        self.get_me = AsyncMock(return_value=SimpleNamespace(id=987))
        self.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
        self.get_chat = AsyncMock(return_value=SimpleNamespace(permissions=None))
        self.send_message = AsyncMock()
        self.send_photo = AsyncMock()
        self.send_animation = AsyncMock()
        self.send_video = AsyncMock()


class ReklamaFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = ReklamaService()
        self.job = GroupJob(id=-1001234567890, title="Test group", interval=10)
        self.service.groups[self.job.id] = self.job
        self.client = FakeTelethonClient()
        self.service._get_client = AsyncMock(return_value=self.client)

    async def test_01_inline_success_does_not_call_fallback(self):
        with patch.object(self.service, "_send_via_bot_api", new=AsyncMock()) as fallback, \
             patch.object(service_module.config, "BOT_USERNAME", "TestBot"):
            await self.service._send_game(self.job.id, "demo")
        self.client.pick.click.assert_awaited_once()
        fallback.assert_not_awaited()

    async def test_02_exact_inline_forbidden_uses_bot_api(self):
        self.client = FakeTelethonClient(ChatSendInlineForbiddenError(None, "CHAT_SEND_INLINE_FORBIDDEN"))
        self.service._get_client = AsyncMock(return_value=self.client)
        with patch.object(service_module, "get_game_by_slug", new=AsyncMock(return_value={"slug": "demo"})), \
             patch.object(self.service, "_send_via_bot_api", new=AsyncMock()) as fallback, \
             patch.object(service_module.config, "BOT_USERNAME", "TestBot"):
            await self.service._send_game(self.job.id, "demo")
        fallback.assert_awaited_once_with(self.job.id, "demo", {"slug": "demo"})

    async def test_03_other_telethon_error_does_not_use_fallback(self):
        self.client = FakeTelethonClient(RuntimeError("network failure"))
        self.service._get_client = AsyncMock(return_value=self.client)
        with patch.object(self.service, "_send_via_bot_api", new=AsyncMock()) as fallback, \
             patch.object(service_module.config, "BOT_USERNAME", "TestBot"):
            with self.assertRaisesRegex(RuntimeError, "network failure"):
                await self.service._send_game(self.job.id, "demo")
        fallback.assert_not_awaited()

    async def _send_fallback_media(self, image_url: str, expected_method: str):
        bot = FakeBot()
        with patch.object(service_module.config, "BOT_TOKEN", "123:token"), \
             patch("services.group_notify._get_bot", return_value=bot), \
             patch.object(self.service, "_check_bot_permissions", new=AsyncMock()):
            await self.service._send_via_bot_api(
                self.job.id, "demo", {"name": "Demo game", "description": "Description", "image_url": image_url}
            )
        getattr(bot, expected_method).assert_awaited_once()
        return bot

    async def test_04_jpg_photo_caption_and_buttons(self):
        bot = await self._send_fallback_media("https://example.test/ad.jpg", "send_photo")
        kwargs = bot.send_photo.await_args.kwargs
        self.assertIn("Demo game", kwargs["caption"])
        self.assertEqual(len(kwargs["reply_markup"].inline_keyboard), 2)

    async def test_05_gif_animation_and_buttons(self):
        bot = await self._send_fallback_media("https://example.test/ad.gif", "send_animation")
        self.assertEqual(len(bot.send_animation.await_args.kwargs["reply_markup"].inline_keyboard), 2)

    async def test_06_mp4_video_and_buttons(self):
        bot = await self._send_fallback_media("https://example.test/ad.mp4", "send_video")
        self.assertTrue(bot.send_video.await_args.kwargs["supports_streaming"])

    async def test_07_text_only_message_and_buttons(self):
        bot = await self._send_fallback_media("", "send_message")
        self.assertIn("Demo game", bot.send_message.await_args.args[1])
        self.assertEqual(len(bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard), 2)

    async def test_08_bot_permission_failure_is_not_success(self):
        bot = FakeBot()
        bot.get_chat_member.return_value = SimpleNamespace(status="restricted", can_send_messages=False)
        with patch.object(service_module.config, "BOT_TOKEN", "123:token"):
            with self.assertRaisesRegex(ReklamaError, "xabar yuborish huquqiga ega emas"):
                await self.service._check_bot_permissions(bot, self.job.id, "text")

    async def test_09_fallback_failure_raises_and_send_once_uses_shared_sender(self):
        self.client = FakeTelethonClient(ChatSendInlineForbiddenError(None, "CHAT_SEND_INLINE_FORBIDDEN"))
        self.service._get_client = AsyncMock(return_value=self.client)
        with patch.object(service_module.config, "BOT_USERNAME", "TestBot"), \
             patch.object(service_module, "get_game_by_slug", new=AsyncMock(return_value={"slug": "demo"})), \
             patch.object(self.service, "_send_via_bot_api", new=AsyncMock(side_effect=RuntimeError("bot api down"))):
            with self.assertRaisesRegex(ReklamaError, "Bot API fallback ham ishlamadi"):
                await self.service._send_game(self.job.id, "demo")

        self.service._next_slug = AsyncMock(return_value="demo")
        self.service._send_game = AsyncMock()
        with patch.object(self.service, "load_saved", new=AsyncMock()):
            sent = await self.service.send_once(self.job.id)
        self.service._send_game.assert_awaited_once_with(self.job.id, "demo")
        self.assertEqual(sent, [("Test group", "demo")])

    async def test_10_automatic_loop_uses_the_same_sender(self):
        self.service._next_slug = AsyncMock(return_value="demo")
        self.service._send_game = AsyncMock()
        with patch.object(service_module.asyncio, "sleep", new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await self.service._loop(self.job)
        self.service._send_game.assert_awaited_once_with(self.job.id, "demo")

    async def test_11_chat_not_found_has_actionable_bot_membership_error(self):
        bot = FakeBot()
        bot.get_chat_member.side_effect = RuntimeError("Telegram server says - Bad Request: chat not found")
        with patch.object(service_module.config, "BOT_TOKEN", "123:token"):
            with self.assertRaisesRegex(ReklamaError, "Botni aynan shu guruhga qo'shing"):
                await self.service._check_bot_permissions(bot, self.job.id, "animation")


if __name__ == "__main__":
    unittest.main()
