from aiogram import Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message

from handlers.games import _send_all
from services.reklama_service import notify_join

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    # Reklama guruhidagi "Botga o'tish" tugmasi orqali kelgan bo'lsa — adminga xabar.
    arg = (command.args or "").strip()
    if arg.startswith("ad_"):
        u = message.from_user
        await notify_join(
            ad_param=arg,
            user_id=u.id,
            username=u.username or "",
            first_name=u.first_name or "",
        )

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
