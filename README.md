# MSNR FVG bot — Render + Telegram

سكانر فجوات FVG على فريم H1 للرموز المعتمدة (XAUUSD, BTCUSD, USDJPY, GBPUSD, US100)
يرسل إشافة تلغرام عربية لكل فجوة جديدة، ويشتغل كخدمة دائمة على Render.
**لا يتداول ولا يلمس MT5 ولا يفتح أي صفقة — تنبيهات فقط.**

## القاعدة المطبّقة (نفس قواعد الاختبار الظلي المعتمد)

- فجوة صاعدة: `high[i-2] < low[i]` → المنطقة `[high[i-2], low[i]]`
- فجوة هابطة: `low[i-2] > high[i]` → المنطقة `[high[i], low[i-2]]`
- الدخول: منتصف الفجوة عند عودة السعر إليها
- الوقف: الضلع البعيد للفجوة ± 0.25 × ATR(14) لشمعة الدخول
- الهدف: 2R من الدخول
- بلا فلتر عرض للفجوة، والفجوة تُلغى إذا أغلق السعر خارجها بأكثر من 0.25 ATR أو لم تُملأ خلال 120 شمعة
- الإشارة تُطلق عند أول لمس لمنتصف الفجوة، ويشمل الفحص الشمعة قيد التكوين كي تصل الإشارة خلال دقائق لا بعد ساعة. لمن يريد الإغلاق المؤكد فقط: `USE_LAST_CLOSED_BAR=1` (تصبح الإشارة عند إغلاق شمعة الدخول).
- كل إشارة تحمل مستويات الدخول/الوقف/الهدف كما في الاختبار، والدخول الفعلي من منتصف الفجوة بأمر معلّق أو تنفيذ يدوي — البوت لا ينفّذ.

## الملفات

| الملف | الوظيفة |
|---|---|
| `app.py` | خدمة FastAPI: `/health`, `/scan`, `/signals` + حلقة الفحص كل 5 دقائق |
| `scanner.py` | كشف FVG وحساب الدخول/الوقف/الهدف وATR (بايثون صافي، بلا numpy) |
| `providers.py` | جلب الشموع: OANDA أولاً (v20)، ثم Twelve Data، ثم Yahoo كخيار أخير |
| `providers_oanda.py` | OANDA v20 REST: شموع الوسيط نفسه (practice أو live) عبر `OANDA_API_TOKEN` |
| `telegram.py` | صياغة الرسالة العربية وإرسالها عبر Bot API |
| `runner.py` | دورة الفحص: جلب → كشف → منع التكرار → إرسال |
| `store.py` | حالة JSON لمنع تكرار نفس الإشارة |
| `requirements.txt` / `render.yaml` | المتطلبات ووصف الخدمة على Render |
| `test_local.py` | فحوص محلية بلا إنترنت (كشف صاعد/هابط، بلا امتلاء، نقاط النهاية) |

## المفاتيح: تُقرأ من متغيرات البيئة فقط

لا يوجد أي مفتاح أو توكن في الكود ولا في `render.yaml` (الحقول الحساسة `sync: false`).

- `TELEGRAM_BOT_TOKEN` — توكن البوت من @BotFather
- `TELEGRAM_CHAT_ID` — معرّف محادثتك مع البوت
- `TWELVEDATA_API_KEY` — اختياري، فقط إن أردت تبديل المصدر
- `ADMIN_TOKEN` — اختياري، يحمي `POST /scan`

مكان إدخالها في Render: **Dashboard → الخدمة → Environment → Environment Variables → Add Environment Variable**، ثم Save (الخدمة تعيد النشر تلقائياً).
أو من ملف `render.yaml` عند استخدام Blueprint: الحقول التي تحمل `sync: false` يطلبها Render منك عند الإنشاء.

مصدر الشموع (بالأولوية):
- **OANDA v20 (الأساسي):** `OANDA_API_TOKEN` مع `OANDA_ENV=practice` (أو `live`). الشموع من محرّك الوسيط نفسه: `GET /v3/instruments/{instrument}/candles?granularity=H1&count=400&price=M`، والرموز: `XAU_USD`, `BTC_USD`, `USD_JPY`, `GBP_USD`, `NAS100_USD`. لا تأخير من طرف ثالث: السعر سعر الوسيط، والشمعة H1 تُقرأ بعد إغلاقها.
- **Twelve Data (بديل):** `TWELVEDATA_API_KEY` فقط. الخطّة المجانية تأخيرها غير محدد رسمياً وسقفها 8 طلبات/دقيقة و800/يوم، ولذلك لا تكفي خمسة رموز كل ٥ دقائق (1440 طلباً/يوم) — عند الاعتماد عليها اجعل `SCAN_INTERVAL_MINUTES=15`.
- **Yahoo (خيار أخير):** بلا مفتاح، لكنه يرفض عناوين مراكز البيانات (HTTP 429) فلا يصلح على Render. الذهب عبر `GC=F` لأنه لا يوفر XAUUSD الفوري.
- `MARKET_PROVIDER=auto` (الافتراضي) يختار من المفاتيح الموجودة؛ وضبطه على اسم مزوّد يجبره أولاً. المفاتيح تُقرأ من البيئة وقت الطلب فقط ولا تُكتب في ملف أو سجل.

## النشر

Render ينشر من مستودع Git. مسارَان:

**أ) بلا ربط GitHub (Public Git Repository)** — لا يحتاج صلاحيات حساب:
1. ارفع هذا المجلد إلى مستودع عام (GitHub/GitLab/Bitbucket).
2. Dashboard → New → Web Service → تبويب **Public Git Repository** → ضع رابط المستودع → Connect.
3. Runtime: Python · Build: `pip install -r requirements.txt` · Start: `uvicorn app:app --host 0.0.0.0 --port $PORT` · Plan: Free.
4. Advanced → Health Check Path: `/health`، وأضف متغيرات البيئة.

**ب) بربط GitHub** — يعطي نشراً تلقائياً مع كل push، ويحتاج ربط حساب Git في Account Settings → Git Deployment Credentials.

بعد النشر:
5. افتح `https://<اسم-الخدمة>.onrender.com/health` — يجب أن يظهر `"status": "ok"` و`"telegram_configured": true`.
6. اختبر فوراً: `POST /scan` (أو افتحه بالمتصفح) — يعيد نتيجة الفحص كاملة.

الخطة المجانية لا تحتاج بطاقة دفع. مسار Blueprint (`render.yaml`) يعمل مع المستودعات العامة أيضاً.

## ملاحظات تشغيل

- الخطة المجانية تُنيم الخدمة بعد ~15 دقيقة بلا طلب خارجي. الحل: ping خارجي كل 10 دقائق على `/health` (cron-job.org أو UptimeRobot)، أو خطة تدفع شهرياً.
- قرص الخطة المجانية غير دائم: بعد إعادة النشر تُفقد حالة منع التكرار، فقد تتكرر إشارة فجوة ما زالة حيّة مرة واحدة. الحل: Disk مدفوع و`DATA_DIR` عليه.
- ياهو قد يحدّ الطلبات (429) أحياناً؛ الكود يجرّب مرة ثانية، ورسالة الخطأ تظهر في `/health` بحقل `last_error`.
- لا تنفيذ صفقات، ولا اتصال بـMT5.

## تشغيل محلي

```bash
cd render-bot
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=...
uvicorn app:app --reload
```
