# Bot Creater v1.1 🤖

Ek Telegram **master bot** jisse users apna khud ka bot bana sakte hain —
**bina code, bina hosting**. AI se baat karo, bot ready!

## Owner Panel 👑 (v1.1, owner-only)

Owner (Sanji, ID `7966027018`, ya `OWNER_ID` env var) ke liye full control —
entry `/panel` command se ya main menu ke **👑 Owner Panel** button se
(ye button sirf owner ko dikhta hai). Koi aur try kare to sirf
"Ye sirf owner ke liye hai 🙂" milta hai, aur kuch nahi.

- **📊 Dashboard** — total users, total child bots, active (ON) bots,
  total messages/commands served.
- **👥 Users** — sab users + unke bot counts; user pe tap karo to uske bots.
- **🤖 All Bots** — har child bot + owner + ON/OFF status; tap karo to
  owner override — **Force Start/Stop, Delete**.
- **🧠 AI Settings** — OpenRouter **free model picker** (9 models),
  API key status sirf **Set/Not set** (value kabhi nahi dikhti/log nahi hoti),
  default system prompt **view/change/reset**.
- **📣 Broadcast** — message likho → preview + Confirm → sab master-bot
  users ko jata hai, sent count ke saath.
- **📜 Logs** — master-bot ke recent events/errors (last 20).
- **🛠️ Maintenance** — New Bot creation ON/OFF. Band ho to users ko
  "paused" message milta hai; owner phir bhi bana sakta hai.

Har panel screen pe **⬅️ Back** button hai.

## Kaise kaam karta hai

1. Master bot pe **🆕 New Bot** dabao — template chuno (AI Chat / Welcome /
   File Store) ya **Custom** se AI ko batao kaisa bot chahiye.
2. AI **agent ki tarah** kaam karti hai: commands **batches me** banati hai
   (pehle aadhe, phir baaki), har step pe progress batati hai, aur jab kaam
   poora ho jaye to **/complete** bhejti hai — tab loop ruk jata hai.
   Loop max **8 steps** tak chalta hai, kabhi infinite nahi.
3. **Finish** dabao → BotFather token bhejo → token `getMe` se check hota hai
   → **Confirm** → tumhara bot turant live ✅
4. **🤖 My Bots** me bot chuno: **On/Off, Edit, API Key badlo, Logs, Delete**.
   Edit pe AI ko bot ki **poori details pehle** milti hain, phir tum bologe
   "ye change karo" aur AI agent ki tarah edit karegi.
5. Har user **max 3 bots** bana sakta hai. Har screen pe **⬅️ Back** button hai.

## Child bot kya-kya karta hai (v1)

- Custom commands + text replies (`/start`, `/help`, apne commands)
- AI chat toggle (ON = anjaan messages ka AI jawab, Hinglish me)
- Welcome message (DM + naye group members)
- Replies pe inline URL buttons
- Keyword auto-replies (whole-word match)
- Owner-only `/broadcast` (child bot ke users ko)
- Owner-only `/stats` (users, messages)
- Templates: 🤖 AI Chat Bot, 👋 Welcome Bot, 📁 File Store Bot

## Run kaise karein

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
MASTER_BOT_TOKEN=... OPENROUTER_API_KEY=... API_ID=... API_HASH=... \
  ./venv/bin/python bot.py
```

Env vars (secrets **sirf env vars** me — code/data me kabhi nahi):

| Var | Kya hai |
|---|---|
| `MASTER_BOT_TOKEN` | Master bot ka BotFather token (required) |
| `OPENROUTER_API_KEY` | AI ke liye OpenRouter key (required for AI features) |
| `API_ID` / `API_HASH` | Telegram API credentials (required, my.telegram.org) |
| `OPENROUTER_MODEL` | Optional, default `openrouter/free` (panel se bhi badal sakte ho) |
| `OWNER_ID` | Optional, default `7966027018` (Owner Panel ke liye) |
| `BOTMAKER_DATA_FILE` | Optional, default `./data.json` |

## User se kya chahiye (abhi baaki)

1. **Master bot ka BotFather token** (`MASTER_BOT_TOKEN`) — BotFather pe
   `/newbot` se banao, naam Sanji batayega.
2. **Railway deploy** — ek service, root `bot.py` + `requirements.txt`;
   env vars Railway me set karne hain. Deploy is build me **nahi** kiya gaya
   (local build + tests only).

## Tests

```bash
./venv/bin/python test_bot_maker.py
```

**51 tests, sab pass** (do baar run karke verify kiya). Cover karte hain:
JSON store save/load, max-3-bots enforcement, child command routing,
agent-loop completion marker + 8-step cap, token verification (mocked getMe),
Back-button navigation, templates, log cap (20), draft cleanup,
code me hardcoded secrets nahi hain, **Owner Panel** (owner gating,
dashboard counts, maintenance toggle, broadcast recipients, AI model picker,
API key status Set/Not set, system prompt change/reset).

## Notes / limits (v1)

- Child bots ek hi process me chalte hain (in-memory sessions) — ek service
  pe sab. Heavy load ya bahut saare bots ke liye alag hosting sochni padegi.
- Logs **basic** hain: start/stop, errors, broadcast counts, last 20 entries.
  Live log streaming nahi hai.
- File Store template ek **starter** hai — asli file-save backend v1 me nahi hai.
- Child bot tokens `data.json` me save hote hain (bot chalane ke liye zaroori);
  kabhi log/print nahi hote. User BotFather `/revoke` se kabhi bhi band kar
  sakta hai.
- Free-plan AI models kabhi 429 (rate limit) de sakte hain — tab agent loop
  error batakar ruk jayega, dobara try karne pe chalega.
