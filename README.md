# Bot Creater v1.1.3 🤖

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
- **🧠 AI Settings** — **provider picker** (OpenRouter / Groq / Gemini) +
  **per-provider model picker** (Groq/Gemini: Chulbuli ki exact lists;
  OpenRouter: 2026-12-09 live free list), API key status
  **har provider ke liye** sirf **Set/Not set** (value kabhi nahi dikhti/log
  nahi hoti), default system prompt **view/change/reset**.
- **📣 Broadcast** — message likho → preview + Confirm → sab master-bot
  users ko jata hai, sent count ke saath.
- **📜 Logs** — master-bot ke recent events/errors (last 20).
- **🛠️ Maintenance** — New Bot creation ON/OFF. Band ho to users ko
  "paused" message milta hai; owner phir bhi bana sakta hai.

Har panel screen pe **⬅️ Back** button hai.

## v1.1.3 — OpenRouter list, aaj ki live free list pe refresh (2026-12-09)

v1.1.2 ki Chulbuli list me se 5 ids aaj ki live list me hain hi nahi —
wo 404 dete: ernie-5.5-flash, dots-3-note, north-mini-code, flint-v1.0
(v1.1 ne replace kar diya), aur `openrouter/free` (live list me bilkul nahi
hai). OpenRouter list ab **exactly 10 ids** hai, live list se liya gaya
(2026-12-09, GET https://openrouter.ai/api/v1/models): gemma-4-31b,
gemma-4-26b, nemotron-3-ultra-550b, nemotron-3-nano-omni, nemotron-3.5-lightning,
nemotron-3.5-super-vl, particle-1, flint-v1.1, muse-ember-1.1, lfm-3-1.7b.
Default ab **`auto`** hai (plain list order) — `openrouter/free` model id
ki tarah kahin nahi raha. Groq/Gemini lists same hain (Chulbuli ki exact).

**Free ids rotate karte hain** — list is date pe pin hai. Agar koi picked
model 404 dene lage to public list dobara check karke refresh karo.

## v1.1.2 — Chulbuli ka AI setup, exact port (2026-12-09)

v1.1.1 live test me progress/crash fix tha ("sab badiya hai"), par AI khud
error deta tha — Railway logs: agent step 1 pe "AI se jawab nahi aaya"
(empty) aur "AI error 429" (rate limit). Wajah: Bot Creater ek hi OpenRouter
call karta tha, ek hi model (`openrouter/free`) se. Chulbuli kabhi ek model
pe bharosa nahi karti — poori model chain, phir poori provider chain try
karti hai. Ab Bot Creater me **wahi exact setup** hai:

- **Providers, order me:** OpenRouter → Groq → Gemini. Picked provider
  pehle, phir baaki jinke paas usable key hai. Bina key wala provider kabhi
  call hi nahi hota. Galat format ki key ignore hoti hai (kabhi bheji nahi jati).
- **OpenRouter models (13, isi order me):** gemma-4-31b, gemma-4-26b,
  nemotron-3-ultra-550b, nemotron-3-nano-omni, ernie-5.5-flash,
  nemotron-3.5-lightning, nemotron-3.5-super-vl, particle-1, flint-v1.0,
  dots-3-note, lfm-3-1.7b, north-mini-code, aur `openrouter/free` LAST.
- **Groq models (4):** gpt-oss-120b, gpt-oss-20b, qwen3.8-27b, allam-2-7b.
- **Gemini models (7):** gemini-3.8-flash, gemini-4-hydrogen,
  gemini-3.6-flash, gemini-3-flash-preview, gemini-3.5-flash-lite,
  gemini-3.1-flash-lite, gemini-2.5-flash-lite.
- **Request details Chulbuli jaise:** max_tokens 800, timeout 8s, temperature
  0.7, headers (Authorization Bearer, Content-Type, User-Agent
  `BotCreater/{version}`, OpenRouter pe HTTP-Referer + X-Title bhi).
- **Quality gate:** khaali / refuse karne wala / confuse-ramling wala /
  user ki baat echo karne wala reply reject hota hai — agla model try hota
  hai, kharab reply kabhi accept nahi hota. 429 wala model 60s ke liye skip
  hota hai.
- **Agent loop aur child-bot AI chat dono** isi chain se chalte hain. Total
  failure pe LAST asli error user ko dikhta hai — fake success nahi.
- Picked model "auto" ho to plain list order chalti hai (gemma pehle,
  `openrouter/free` last); koi specific model pick karo to wo apne provider
  me pehle try hota hai.

## v1.1.1 fix — live crash (2026-12-09)

Live pe agent loop pehli progress edit pe crash kar raha tha — user ko
"🤖 AI kaam kar rahi hai..." hi dikhta rehta tha, koi reply nahi aata tha.
Railway logs me `RuntimeError: ... attached to a different loop` (do baar,
03:08:54 aur 03:12:13 IST). Root cause: loop `asyncio.to_thread` me chal
raha tha aur progress edit `run_coroutine_threadsafe` se hoti thi — Pyrogram
ka sync `edit_text` worker thread ke loop se bind ho jata tha.

Fix:
1. **Agent loop ab poora async hai** — main event loop pe chalta hai. Sirf
   blocking AI HTTP call `asyncio.to_thread` se hoti hai, ek baar me
   ek. Progress edits plain `await progress_msg.edit_text(...)` hain.
   `run_coroutine_threadsafe` mechanism poora hata diya gaya.
2. **Error honesty** — pehle AI error pe `ai_call` `/complete` laga ke
   failure ko success dikhata tha. Ab loop error pe rukta hai
   (`completed=False`, `error` set, `log.error` bhi) aur user ko asli error
   Hinglish me dikhta hai + kya karein (dobara try / Owner Panel me model badlo).
3. **Model list refresh** — `openrouter/free` (default) abhi bhi valid hai
   (OpenRouter ki public list se verify kiya, 2026-12-09). Lekin purane picker
   ke 8 models (Llama 3.3, Gemini 2.0 Flash, DeepSeek V3/R1, Qwen 2.5,
   Mistral Small 3.1, Gemma 3, Nemotron 70B) ab free me serve nahi hote —
   wo 404 dete. Picker ko usi fetched list ke real free ids se badal diya
   (Gemma 4, Muse Ember, Nemotron 3, LFM 3, Particle 1, Flint). Agar koi
   purana model save tha to `get_ai_model` ab default pe fall back karta hai.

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
| `OPENROUTER_API_KEY` | AI ke liye OpenRouter key (AI features ke liye kam se kam ek key chahiye) |
| `GROQ_API_KEY` | Optional — Groq fallback ke liye (chain me second provider) |
| `GEMINI_API_KEY` | Optional — Gemini fallback ke liye (chain me third provider) |
| `API_ID` / `API_HASH` | Telegram API credentials (required, my.telegram.org) |
| `OPENROUTER_MODEL` | Optional, default `auto` (panel se bhi badal sakte ho) |
| `OWNER_ID` | Optional, default `7966027018` (Owner Panel ke liye) |
| `BOTMAKER_DATA_FILE` | Optional, default `./data.json` |

## User se kya chahiye (abhi baaki)

1. **v1.1.3 ka push + Railway redeploy** — v1.1.1 LIVE hai (Railway service
   `bot-maker`, deployment ACTIVE); ye refresh abhi local hi hai, deploy parent
   karega. Groq/Gemini keys optional hain — agar set karni hon to Railway
   vars me daalni hongi (parent karega, key values yahan nahi hain).
2. **Live test** — Sanji se: `/start` → New Bot flow → AI se baat → Finish.

## Tests

```bash
./venv/bin/python test_bot_maker.py
```

**70 tests, sab pass** (do baar run karke verify kiya). Cover karte hain:
JSON store save/load, max-3-bots enforcement, child command routing,
agent-loop completion marker + 8-step cap, token verification (mocked getMe),
Back-button navigation, templates, log cap (20), draft cleanup,
code me hardcoded secrets nahi hain, **Owner Panel** (owner gating,
dashboard counts, maintenance toggle, broadcast recipients, AI model picker,
API key status Set/Not set, system prompt change/reset),
**v1.1.1 regression** (progress edits main loop pe — cross-loop crash guard,
AI error pe loop rukta hai + asli error user ko dikhta hai, default model
picker me hai, stale saved model default pe fall back karta hai),
**v1.1.2 AI chain** (model fallback, provider fallback OpenRouter→Groq,
keyless providers kabhi call nahi hote, wrong-format key ignore hoti hai,
bad/empty/refusal replies reject hote hain, 429 cooldown skip, picker lists
Chulbuli ke exact lists, agent loop chain se end-to-end bot banata hai).

## Notes / limits (v1)

- Child bots ek hi process me chalte hain (in-memory sessions) — ek service
  pe sab. Heavy load ya bahut saare bots ke liye alag hosting sochni padegi.
- Logs **basic** hain: start/stop, errors, broadcast counts, last 20 entries.
  Live log streaming nahi hai.
- File Store template ek **starter** hai — asli file-save backend v1 me nahi hai.
- Child bot tokens `data.json` me save hote hain (bot chalane ke liye zaroori);
  kabhi log/print nahi hote. User BotFather `/revoke` se kabhi bhi band kar
  sakta hai.
- Free-plan AI models kabhi 429 (rate limit) de sakte hain — tab chain agle
  model/provider pe fall through karta hai (429 wala model 60s skip hota
  hai); sab fail hon to asli error user ko dikhta hai.
