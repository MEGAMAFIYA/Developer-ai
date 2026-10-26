from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message

from handlers.games import _send_all

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    name = message.from_user.first_name or "O'yinchi"
    await message.answer(
        f"👋 Salom, <b>{name}</b>!\n\n"
        "🎮 <b>Mini O'yinlar Botiga xush kelibsiz!</b>\n\n"
        "📋 Mavjud buyruqlar:\n"
        "  /oyinlar — barcha o'yinlar\n"
        "  /oyinlar &lt;slug&gt; — bitta o'yin kartochkasi\n"
        "  /reyting — reyting va yuqori natijalar\n\n"
        "🕹 Quyida barcha o'yinlar — O'ynashni boshlang!",
        parse_mode="HTML",
    )

    # /start berilganda ham barcha o'yinlar kartochkalari chiqariladi
    await _send_all(message)
