# msnr-fvg-bot

بوت تلغرام لنظام **H1 FVG** — يفحص الأسواق، يبعت إشارات عربية منظّمة، ويدير
**محفظة ورقية** تبدأ من 1 000 $. لا يتصل بأي وسيط ولا يفتح صفقة حقيقية.

Telegram bot for the H1 FVG rule set the shadow tests left positive: it scans,
alerts in Arabic, and runs a paper book from 1 000 USD. It never trades.

## القاعدة / The rule

```
شمعة الفجوة (H1):   high[i-2] < low[i]        فجوة صاعدة
                    low[i-2]  > high[i]       فجوة هابطة
الدخول:            منتصف الفجوة عند عودة السعر إليها
الوقف:             الطرف البعيد للفجوة ± 0.25 ATR(14)
الهدف:             2R من الدخول
بلا فلتر عرض؛ الفجوة تموت إذا أغلق السعر خارجها بـ 0.25 ATR أو ما امتلأت خلال 120 شمعة
```

Same numbers as the accepted expanded backtest (15 Dec 2026): mid-gap entry, no
width filter, 2R.

## الرموز / Symbols

`XAUUSD` (gold), `BTCUSD`, `USDJPY`, `GBPUSD`, `US100`. Set `SYMBOLS` to narrow it.

## Endpoints

| Path | What it gives |
| --- | --- |
| `GET /health` | liveness, the loop's last run, provider, bar ages, paper balance |
| `POST /scan` (also `GET`) | scan now, open paper trades, close the touched ones |
| `GET /signals` | the last alerts this instance sent |
| `GET /paper` | the paper book: balance, win rate, total R, open trades, curve |
| `GET /market` | trend, nearest support/resistance and last price per symbol |
| `GET /bot` | what the Telegram poller has seen (no token, no chat id) |

## أوامر البوت / Bot commands

`/start` · `/menu` — قائمة بأزرار: 📊 فحص الآن · 📈 وضع السوق · 💰 المحفظة · 📜 آخر الصفقات · ⚙️ الحالة
`/scan` · `/market` · `/balance` (أو `/paper`) · `/trades` · `/status`

كل تنبيه إشارة يجي معه زرّان: **✅ تفاصيل** و **📉 إغلاق/تجاهل**.
«إغلاق/تجاهل» يقفل الصفقة الورقية بسعر السوق الحالي إذا كانت مفتوحة، وإذا كانت
مغلقة يعلّم الإشارة كمتجاهلة. كل ضغطة زر تُجاب بـ `answerCallbackQuery`.

## المحفظة الورقية / Paper book

- تبدأ من `PAPER_START_BALANCE` (1 000 $) وتخاطر `PAPER_RISK_PCT` (1%) من الرصيد الحالي في كل صفقة.
- الحجم يُحسب من مسافة الوقف، ويُعرض ما يعادلها بلوت الذهب (0.01 لوت ذهب = 1 أونصة).
- كل إشارة تفتح صفقة مرة واحدة؛ عند لمس الوقف أو الهدف تُقفل، يُحدَّث الرصيد، وتُرسل رسالة فيها:
  الرمز، الاتجاه، الدخول، الخروج، الربح/الخسارة بالدولار، R، الرصيد بعده، ونسبة النجاح.
- إذا لمست شمعة واحدة الوقف والهدف معاً، يُحسب الوقف أولاً (كما في الاختبارات).
- الحالة في `data/paper.json`. على خطة Render المجانية القرص غير دائم: بعد كل نشر
  تبدأ المحفظة من 1 000 من جديد. `PAPER_RESET=1` يصفّرها على أي حال.

## الحلقات / Loops inside the service

- **scan** كل `SCAN_INTERVAL_MINUTES` (5): فحص H1، إشارات جديدة، إقفال الصفقات الملموسة.
- **market** كل `MARKET_INTERVAL_MINUTES` (120)، على الساعات الزوجية: رسالة قصيرة لكل رمز.
- **poll** long-polling لتلغرام: أوامر وأزرار. يتوقف بهدوء إذا لم يكن التوكن مضبوطاً.

## التشغيل / Run

```bash
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=...   # never in the repo
export TELEGRAM_CHAT_ID=...
export OANDA_API_TOKEN=...      # practice token; without it the scanner falls back
uvicorn app:app --host 0.0.0.0 --port 8000
```

Render: build `pip install -r requirements.txt`, start
`uvicorn app:app --host 0.0.0.0 --port $PORT`, health check `/health`.
The service redeploys on every commit to `main`.

الخطة المجانية على Render تنام بعد ~15 دقيقة بدون طلب خارجي، ولهذا يحتاج
`/health` إلى بينغ خارجي كل 5 دقائق (cron-job.org) ليبقى الفحص شغّالاً.

## مزوّدو البيانات / Market data

بالترتيب: `OANDA v20` (إذا وُجد `OANDA_API_TOKEN`)، ثم `Twelve Data` (إذا وُجد
`TWELVEDATA_API_KEY`)، ثم `Yahoo` كخيار أخير — وياهو يرفض عناوين مراكز البيانات
(HTTP 429). الأسرار تُقرأ من البيئة فقط ولا تُطبع في أي سجل أو رد.

## الاختبار / Tests

```bash
python test_local.py    # 74 checks, synthetic candles, no network
```
