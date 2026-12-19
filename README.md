# msnr-fvg-bot

بوت تلغرام لنظام **H1 FVG** — يفحص الأسواق، يبعت إشارات عربية منظّمة، ويدير
**محفظة ورقية** تبدأ من 1,000 $. لا يتصل بأي وسيط ولا يفتح صفقة حقيقية.

Telegram bot for the H1 FVG rule set the shadow tests left positive: it scans,
alerts in Arabic, and runs a paper book from 1,000 USD. It never trades.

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
| `GET /health` | liveness, the loop's last run, provider, bar ages, paper balance, user counts |
| `POST /scan` (also `GET`) | scan now, open paper trades, close the touched ones |
| `GET /signals` | the last alerts this instance sent |
| `GET /paper` | the paper book: balance, win rate, total R, open trades, curve |
| `GET /strategies` | the five strategy books: balance, stats, open/pending trades, last trades |
| `GET /state` | the whole runtime state (paper, store, kv, users, strategy books) for backups |
| `GET /market` | trend, nearest support/resistance and last price per symbol |
| `GET /bot` | what the Telegram poller has seen (no token, no chat id) |
| `GET /preview` | the three owner screens (menu, market, wallet) rendered from live data, sent nowhere |
| `GET /selftest` | send menu + market + wallet to the bound owner chat and report each result |

## أوامر البوت / Bot commands

`/start` · `/menu` — قائمة بأزرار في سطرين: 📊 فحص · 📈 السوق · 💰 المحفظة · 📜 الصفقات · ⚙️ الحالة
`/scan` · `/market` · `/balance` (أو `/paper`) · `/trades` · `/strategies` · `/status`

كل تنبيه إشارة يجي معه زرّان: **✅ تفاصيل** و **📉 تجاهل**.
«تجاهل» يقفل الصفقة الورقية بسعر السوق الحالي إذا كانت مفتوحة، وإذا كانت
مغلقة يعلّم الإشارة كمتجاهلة. كل ضغطة زر تُجاب بـ `answerCallbackQuery`.

## المستخدمون والأدمن / Multi-user and admin

- كل محادثة خاصة ترسل `/start` تُسجَّل تلقائياً (رقم تلغرام، username، الاسم، أول ظهور) بحالة **pending**، ويوصلها ردّ قصير واحد: «طلبك عند الأدمن».
- المالك (`TELEGRAM_CHAT_ID`) **admin دائم** ولا يمكن إيقافه.
- أوامر الأدمن في تلغرام فقط: `/users` (المنتظرون والمعتمدون والموقوفون)، `/approve <id>`، `/block <id>`، `/unblock <id>`.
- **البث:** الأدمن يبعت رسالة عادية للبوت فتتوزع على المعتمدين، أو `/say <النص>` — ويوصله تأكيد بعدد المستلمين.
- **الصيانة:** `/maintenance on|off` (أو `/maint on|off`) يوقف الفحص والإشارات والسوق والاستراتيجيات، وأي مستخدم يراسل البوت يوصله «البوت تحت الصيانة حاليًا».
- **الاشتراك الإجباري (اختياري، افتراضياً off):** `/require_channel @channel` أو رقم القناة، و`/require_channel off` للإيقاف. البوت يتحقق من العضوية عبر `getChatMember` (لازم يكون أدمن/عضو بالقناة)، ومن لا يشترك لا يستلم إشارات ولا تُنفَّذ أوامره. القناة تُحفظ في الستيت أو تُقرأ من `CHANNEL_ID`.
- **محاكاة/تجربة:** `/sim <الاسم>` يضيف حساباً تجريبياً بحالة pending ويرسل للأدمن، بالترتيب، رسائل سيناريو كامل (فتح، تحقق Tp1، تحقق Tp2، إغلاق ربح، ثم فتح وإغلاق على الوقف) ليرى ما سيصل الحساب التجريبي.
- **أزرار للأدمن فقط:** `/users` يجي معه أزرار تفعيل/إيقاف/رفع إيقاف لكل مستخدم، و`/trades` معه أزرار إغلاق الصفقات المفتوحة، ونسخة الأدمن من الإشارة فيها زر «🔒 إغلاق» — غير الأدمن لا يشوف هالأزرار، وأي ضغطة على `adm:` من غير الأدمن تُرفض.
- **متابعة الأهداف تدريجياً:** عند تحقق TP1 في محافظ الاستراتيجيات يوصل تحديث «تحقق Tp1 — الباقي: Tp2/Tp3 والوقف»، وعند TP2 تحديث ثاني «تحقق Tp2 — الباقي: Tp3 والوقف»، ورسالة الإغلاق النهائية توضّح النتيجة («النتيجة: خسارة على الوقف» أو ربح الهدف) وما صار. منطق الإغلاق ما تغيّر: الدفتر الرئيسي يغلق على Tp1/Sl والمحافظ على إدارتها المجرّبة.
- الإشارات وتنبيهات الإغلاق وملخص السوق تُرسل **للمعتمدين فقط** (مع الأدمن). المنتظر لا يستلم تنبيهات، والموقوف لا يستلم شيئاً ولا يُرد عليه.
- `users` تُحفظ في `data/users.json` وهي ضمن `GET /state` و`PAPER_STATE_GZ`، فتبقى بعد أي redeploy.
- لا توجد لوحة ويب للأدمن ولا رمز ويب: `/admin` غير موجود (404) والإدارة كلها بأوامر تلغرام.

## قواعد الرسائل / Message rules

رسائل الإشارات والإغلاق ورسائل محافظ الاستراتيجيات الخمس بنمط موحّد، سطر لكل حقل:

```
✅ Sell |XAUUSD| Now (3657.90)
✅ Tp1 : 3634.92
✅ Tp2 : 3612.00
✅ Tp3 : 3589.10
👎 Sl : 3667.81
```

رأس الرسالة: الاتجاه (Buy/Sell) والرمز والسعر الحالي وقت الإرسال بين قوسين، ثم
الأهداف المرقّمة (Tp1 هو الهدف الرسمي 2R الذي يغلق عليه البوت، وTp2/Tp3 إضافيان
3R و4R)، وآخر سطر الوقف مع 👎. الإغلاق: `✅ WIN |XAUUSD| Tp1 (...)` أو
`👎 LOSS |XAUUSD| Sl (...)` مع أسطر Entry/Exit/Pnl/R/Balance. بقية الرسائل
(القائمة، السوق، المحفظة، الحالة) تبقى بقالب البلوك: عنوان عريض مع إيموجي، سطر
فارغ، حقل في كل سطر، سطر فارغ، وسطر ختامي قصير بـ `<i>`.
HTML فقط (`<b>`, `<i>`, `<code>`) — بلا Markdown، وبلا خطوط فاصلة طويلة.

- **الاتجاه (bidi):** كل رقم أو رمز لاتيني داخل جملة عربية يُغلَّف بعلامة عزل
  LTR (`U+2066 … U+2069`)، داخل `<code>` إذا كان قيمة. هذا يمنع انقلاب
  `2R` و`XAU/USD` و`3,704.14`.
- **الأرقام:** أرقام لاتينية فقط، فاصلة للآلاف، وعدد الخانات العشرية الخاص
  بالرمز (2 للذهب، 3 للين، 5 للكيبل) — `3,704.14` لا `3 704` ولا `٣٧٠٤`.
- **الأزرار:** نص قصير (18 حرفاً كحد أقصى) في سطرين كحد أقصى.
- `test_local.py` يفحص كل قالب: لا أرقام هندية، كل رمز لاتيني داخل عزل،
  وسوم HTML متوازنة، فاصلة الآلاف، وطول الأسطر.

## المحفظة الورقية / Paper book

- تبدأ من `PAPER_START_BALANCE` (1,000 $) وتخاطر `PAPER_RISK_PCT` (1%) من الرصيد الحالي في كل صفقة.
- الحجم يُحسب من مسافة الوقف، ويُعرض ما يعادلها بلوت الذهب (0.01 لوت ذهب = 1 أونصة).
- كل إشارة تفتح صفقة مرة واحدة؛ عند لمس الوقف أو الهدف تُقفل، يُحدَّث الرصيد، وتُرسل رسالة فيها:
  الرمز، الاتجاه، الدخول، الخروج، الربح/الخسارة بالدولار، R، الرصيد بعده، ونسبة النجاح.
- إذا لمست شمعة واحدة الوقف والهدف معاً، يُحسب الوقف أولاً (كما في الاختبارات).
- الحالة في `data/paper.json`. على خطة Render المجانية القرص غير دائم: بعد كل نشر
  تبدأ المحفظة من 1,000 من جديد. `PAPER_RESET=1` يصفّرها على أي حال.

## الحلقات / Loops inside the service

- **scan** كل `SCAN_INTERVAL_MINUTES` (5): فحص H1، إشارات جديدة، إقفال الصفقات الملموسة.
- **strategy** كل `STRATEGY_INTERVAL_MINUTES` (5): خمس استراتيجيات من نظام الذهب، كل واحدة بمحفظة ورقية مستقلة (تبدأ من 1,000 $ ومخاطرة 1%):
  - `SAC` — QTH_HERMES_SAC (M15، أمر معلّق عند إعادة الاختبار) على XAUUSD وBTCUSD وUS100
  - `FVG4` — QTH_FVG_FOUR_RULES (M15 مع اتجاه H4، أمر معلّق منتصف الفجوة) على نفس الرموز
  - `SMC` — QTH_ALAA_SMC_GOLD (M15، دخول عند الإغلاق) على نفس الرموز
  - `CRT_CLOSE` — CRT+CISD بنسخة الدخول عند إغلاق شمعة الإشارة c3 (M15) على XAUUSD
  - `ALAA_ADV` — «علاء متطورة» (تصويت 6 فريمات M5 + محفّز M1 + H1 EMA200 + CHOP) على XAUUSD
  نفس بوابات الباك تست (`v31_gate` + فلتر ADX المعاكس + سقف 0.00375×الدخول)، إدارة الأثلاث TP1/TP2/TP3 مع نقل الوقف للدخول بعد TP1 وتعامل عند +1R، مهلة 672 شمعة، وكلفة 0.0001×الدخول محسومة من R. الحالة في `data/strategies/<id>.json`.
- **market** كل `MARKET_INTERVAL_MINUTES` (120)، على الساعات الزوجية: رسالة واحدة، سطر لكل رمز.
- **poll** long-polling لتلغرام: أوامر وأزرار. يتوقف بهدوء إذا لم يكن التوكن مضبوطاً.

## استرجاع الحالة قبل أي deploy (State before a redeploy)

Render المجاني بلا قرص دائم: كل نشر يمسح `data/` (المحفظة الورقية، `kv`، المحافظ الخمس، والمستخدمين). لذلك قبل أي deploy:

1. خذ الحالة الحالية من `GET /state` (JSON).
2. اضغطها gzip ثم base64 والصقها في متغير البيئة `PAPER_STATE_GZ` على Render.
3. انشر الكود بعدها فقط — إذا كان `data/state.json` مفقوداً والبوت أقلع و`PAPER_STATE_GZ` مضبوط، يعيد المستخدمين والمحفظة الورقية وحالة التنبيهات و`kv` والمحافظ الخمس من ذلك المتغير قبل بدء الحلقات.
4. تحقق بعد النشر: `GET /paper` (الرصيد وعدد الصفقات)، `GET /state` (المستخدمون داخل `users`)، و`GET /health` (`state_restore: restored`).

إذا أقلع البوت بحالة فارغة تماماً (بلا ملف ولا snapshot) ينتظر `FRESH_BOOT_HOLD_SECONDS`
(600 ثانية افتراضياً) قبل أول فحص كي لا يفتح/ينبّه على محفظة جديدة من 1,000.

## التشغيل / Run

```bash
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=...   # never in the repo
export TELEGRAM_CHAT_ID=...     # the admin chat id
export CHANNEL_ID=              # optional: required channel (@channel or id)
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
python test_local.py    # checks, synthetic candles, no network
```
