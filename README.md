# Mini-o-yinlar

## Reklama yuborish (Telethon-first + Bot API fallback)

Reklama avval mavjud Telethon inline usulida yuboriladi. Faqat Telegram aynan
`ChatSendInlineForbiddenError` qaytarganda Bot API fallback ishga tushadi.
Fallback uchun bot tegishli guruhga qo'shilgan va xabar/media yuborish huquqiga
ega bo'lishi kerak.

Render Environment Variables:

- `BOT_TOKEN` — Telegram bot tokeni (Bot API fallback uchun ham shart).
- `ADMIN_ID` — administratorning Telegram numeric ID qiymati.
- `BOT_USERNAME` — bot username, `@` belgisiz.
- `TG_API_ID`, `TG_API_HASH`, `TG_SESSION` — mavjud Telethon user-session (asosiy usul).
- `GLOBAL_DATABASE_URL`, `GAME_DATABASE_URL` — PostgreSQL ulanishlari.
- `WEBAPP_URL` — Render servisining HTTPS manzili.
- `SESSION_SECRET`, `SECRET_KEY` — ilovaning mavjud maxfiy kalitlari.
- `DEVELOPER_MODE=true` — administrator panelini yoqish kerak bo'lsa.

Deploy: o'zgarishlarni GitHub'ga yuklang va Render'da manual deploy/redeploy
qiling. Birinchi marta ishga tushgach `WEBAPP_URL` qiymati servisning haqiqiy
`https://...onrender.com` manziliga tengligini tekshiring. Reklama guruhida bot
xabar yubora olishi va media huquqlari cheklanmagan bo'lishi kerak.

Regression test:

```bash
python -m unittest discover -s gamehub/tests -p 'test_reklama_fallback.py' -v
```


### Telegram reklama yuborish: Bot API fallback va GIF

Agar Telethon `ChatSendInlineForbiddenError` qaytarsa, reklama Bot API orqali yuboriladi.
Buning uchun aynan `BOT_TOKEN` dagi bot ham reklama yuboriladigan har bir guruhga qo'shilgan
bo'lishi kerak. Telethon user-session guruhda bo'lishi Bot API botiga huquq bermaydi.
`chat not found` xatosida botni guruhga qo'shing/qayta qo'shing va reklama ro'yxatidagi
guruh ID ni tekshiring. Botga xabar hamda kerakli media (rasm, GIF/animation, video)
yuborish huquqini bering.

Inline usulida o'yin kartasini keyin haqiqiy GIF/video/rasmga almashtirish uchun
@BotFather ichida `/setinlinefeedback` buyrug'ini tanlab, ushbu bot uchun **100%**
qiymatini yoqing. Bu sozlama o'chirilgan bo'lsa, `chosen_inline_result` yangilanishida
`inline_message_id` kelmaydi va guruhda faqat matnli karta qolishi mumkin.

Telegram'ning `message.animation` fayllari MP4 kodlangan bo'lishi mumkin. Yuklash vaqtida
`.gif` deb saqlangan eski MP4 animatsiyalar aniqlanib, FFmpeg orqali haqiqiy GIF formatiga
aylantiriladi. Render Docker image ichida FFmpeg mavjud bo'lishi kerak (loyihaning Dockerfile
uni o'rnatadi).
