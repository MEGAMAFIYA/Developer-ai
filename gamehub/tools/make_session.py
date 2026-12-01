"""Telethon StringSession olish (bir marta, o'z kompyuteringizda ishga tushiring).

    pip install telethon
    python tools/make_session.py

1) https://my.telegram.org → API development tools → api_id va api_hash oling.
2) Skript telefon raqam va Telegram yuborgan kodni so'raydi.
3) Chiqqan uzun qatorni TG_SESSION muhit o'zgaruvchisiga qo'ying
   (Replit Secrets / Render Environment). TG_API_ID va TG_API_HASH ham kerak.

⚠️ TG_SESSION — akkauntingizga to'liq kirish kaliti. Uni hech kimga bermang,
GitHub'ga yuklamang va chatga yubormang.
Kodni botga/Telegramga yozib yubormang — Telegram bunday kodni bloklaydi.
"""
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

api_id = int(input("API_ID: ").strip())
api_hash = input("API_HASH: ").strip()

with TelegramClient(StringSession(), api_id, api_hash) as client:
    print("\nTG_SESSION=" + client.session.save())
