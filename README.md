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
