# Bot Creater v1.1.59 🤖

Ek Telegram **master bot** jisse users apna khud ka bot bana sakte hain —
**bina code, bina hosting**. AI se baat karo, bot ready!

## v1.1.59 — Live AI outage fix: dead OpenRouter models removed, agent gate accepts greetings (2026-12-11)

Sanji live (23:03 IST): "AI se jawab nahi aaya: OpenRouter: reply reject hua (quality gate) | Groq: reply reject hua (quality gate)".

- **💀 Dead OpenRouter :free models removed** — 2026-12-11 live list
  (GET https://openrouter.ai/api/v1/models, sirf 11 :free ids bache):
  `particle-ai/particle-1:free` 404 karta hai, list se hata diya (9 models
  bache). Baaki list wahi — gemma-4-31b/26b, nemotron (ultra, nano,
  3.5-lightning, 3.5-super-vl), flint-v1.1, muse-ember-1.1, lfm-3-1.7b.
- **🤖 Agent gate ab greetings accept karta hai** — pehle ek plain
  greeting ("Hello! How can I assist you today? 😊") JSON na hone par
  reject ho jata tha, to poora build fail ho jata tha jabki model ne
  jawab diya tha. Ab chhota plain reply pass hota hai — loop use step
  ka progress note dikhata hai aur agle batch ke liye nudge karta hai.
  Khali reply, refusal aur confused rambling ab bhi reject hote hain.
- **🧪 Tests** — 1760 tests: agent-gate greeting/refusal/JSON checks
  naye; do pre-existing date flakes bhi fix hue (Dec 9 wala fixed
  NOW_UTC aur hardcoded 2026-12-11 date).

## v1.1.58 — Child-bot /coinflip, Yoga Bot template, per-group /rank + /top, /ping, Owner Panel "Saare AFK users" (2026-12-10)

Cycle 57 of the 30-min improvement loop.

- **🪙 Child-bot /coinflip** — `/coinflip` likho to ek coin flip
  ("🪙 Heads aaya!"); `/coinflip 3` likho to 3 flip ek saath, har
  result + Heads/Tails tally ke saath (`/coinflip 1`–`/coinflip 5`
  tak). Galat arg ("/coinflip 0", "/coinflip 9", "/coinflip abc")
  pe chhota usage hint milta hai — kabhi error nahi. /dice N wale
  pattern par: template /coinflip command text aur custom /coinflip
  ab bhi pehle jeet te hain (reserved nahi hai). /help + menu me
  listed hai, kabhi counted nahi hota.
- **🧘 Yoga Bot template (48th)** — New Bot picker me 48th
  template: Hinglish welcome, /yoga (8 yoga aasan — Surya
  Namaskar, Vrikshasana, Bhujangasana, Pranayama, Tadasana,
  Balasana, Shavasana, Anulom-Vilom — har ek ke saath ek line ka
  fayda, msg count se rotate hota hai), /about aur /help.
  Keywords: yoga, aasan, saans, dhyaan, pose. Dusre template pe
  switch karne se pose list clear ho jati hai, baaki rotating
  templates ki tarah.
- **🏆 Per-group /rank + /top leaderboards** — Cycle 55 me flag
  hua future work: /rank aur /top ab group me usi group ke counts
  se jawab dete hain, DM me pehle jaise bot-wide. Naya field
  `per_group_user_msgs` (`{"<chat_id>": {"<user_id>": count}}`)
  har counted group message ke saath tick hota hai — wahi point
  jahan `per_group_msgs` tick hota hai, isliye quiet-hours /
  banned-word / blocked messages kabhi count nahi hote.
  Purane bots (jinme ye field nahi hai) bina crash ke chalte hain
  — group board khaali dikhta hai, DM board pehle jaisa. `user_msgs`
  aur `per_group_msgs` ka shape bilkul nahi badla.
- **🏓 Child-bot /ping** — `/ping` likho: "🏓 Pong!" + handler
  ki apni processing time ms me (route entry se `time.monotonic`
  se measure, /uptime wale style me). Template /ping command text
  aur custom /ping ab bhi pehle jeet te hain (reserved nahi hai).
  DM + group. /help + menu me listed hai, kabhi counted nahi hota.
- **😴 Owner Panel "Saare AFK users"** — Owner Panel me naya
  read-only overview: saare child bots ke abhi-AFK users — bot
  naam + user first name + AFK reason (jab set ho) + kitne time se
  AFK hai, newest-first, 30 rows cap + "…aur N AFK users". "Saare
  streaks" wale pattern par (button + screen + callback). AFK state
  sirf memory me rehta hai (v1.1.46), isliye restart ke baad list
  khaali hoti hai jab tak koi dobara AFK na ho.
- **Tests:** 1755 tests, sab pass (baseline 1733 tha, +22 naye
  tests).

## v1.1.57 — Child-bot /quote + /fact fallbacks, /dice N, /mystats, /uptime (2026-12-10)

Cycle 56 of the 30-min improvement loop.

- **📖 Child-bot /quote fallback** — /quote ab har child bot pe
  kaam karta hai: Quote Bot ka rotation (msg count se) pehle jaisa
  hi hai, par jis bot ke paas na quote list hai na /quote command,
  use ab random built-in quote milta hai — "Ye command nahi hai"
  nahi. Template /quote command text aur custom /quote ab bhi
  pehle jeet te hain. /help me listed hai. Koi naya field nahi.
- **🧠 Child-bot /fact fallback** — /fact bhi ab har child bot pe
  kaam karta hai, /quote wale pattern par: Fact Bot ka rotation
  pehle jaisa, baaki bots ko random built-in fact. Template /fact
  command text aur custom /fact ab bhi pehle jeet te hain. /help
  me listed hai. Koi naya field nahi.
- **🎲 Child-bot /dice N** — `/dice 3` likho to 3 dice ek saath
  girte hain (1–6, total ke saath); `/dice 1`–`/dice 5` tak.
  Bare /dice ab bhi v1.1.52 wala real Telegram dice animation
  bhejta hai, aur galat arg ("/dice abc", "/dice 9") pe bhi
  animation hi milta hai — kabhi error nahi. Game Bot ka /dice
  rotation ab bhi pehle jeet ta hai. /help me listed hai, kabhi
  counted nahi hota.
- **📊 Child-bot /mystats** — Apni personal stats card: `/mystats`
  likho, bot naam + message count + current/best streak + pehli
  baar mile ki date batata hai. Sirf wahi fields dikhti hain jo
  asal me hain — naya user sirf "Messages: 0" dekhta hai, koi
  invented streak/date nahi. Child-bot user records me coins ka
  field hai hi nahi, isliye coins line nahi hai. Sirf first names
  — owner ko apni ID bhi dikhti hai (/whois pattern). DM + group.
  Menu + /help me listed hai, custom /mystats banane se reserved
  hai, kabhi counted nahi hota.
- **⏱️ Child-bot /uptime** — `/uptime` likho: bot kitne time se
  on hai (process start se — redeploy pe restart hota hai),
  current VERSION aur bot ke known users + groups ki ginti.
  DM + group. Menu + /help me listed hai, custom /uptime banane
  se reserved hai, kabhi counted nahi hota.
- **Note:** Brief ke (a) 🎵 Music Bot template aur (d) inline-button
  /poll pehle se hain — Music Bot template v1.1.15 me aaya tha
  (key "music"), aur /poll v1.1.50 se real Telegram poll hai —
  isliye backup replacements use hue: /fact (a ke liye) aur
  /dice N (d ke liye).
- **Tests:** 1733 tests, sab pass (baseline 1721 tha, +12 naye
  tests).

## v1.1.56 — Gaming Bot template, child-bot /random, /rank, /top, Owner Panel "Saare streaks" (2026-12-10)

Cycle 55 of the 30-min improvement loop.

- **🎮 Gaming Bot template (47th)** — New Bot picker me 47th
  template: Hinglish welcome, /game (Guess the Number — /random
  100 se shuru hota hai), /tip (gaming tip), /about aur /help —
  fixed texts, baaki simple templates ki tarah. Keywords: game,
  gaming, khel, gamer.
- **🔢 Child-bot /random** — Random number: `/random` = 1–100,
  `/random 20` = 1–20, `/random 5 20` = 5–20. Seedable helper
  (random_in_range) — tests deterministic hain. Non-numbers,
  ulta range (20 5), 1,000,000 se badi range aur absurd values
  pe friendly error. /roll (1–6 dice) se alag command hai. Menu +
  /help me listed hai, custom /random banane se reserved hai,
  kabhi counted nahi hota.
- **🏆 Child-bot /rank** — Apni rank by message count: `/rank`
  likho, bot naam + Rank #N + message count batata hai. Ties
  share karte hain rank (pehle se zyada messages wale users
  gin kar). Counts wahi bot-wide user_msgs hain jo /whois
  dikhata hai — storage me per-chat user counts hain hi nahi,
  isliye group me bhi rank bot-wide hoti hai (koi naya field
  nahi banaya). Abhi koi message nahi bheja to polite line.
  Menu + /help me listed hai, custom /rank banane se reserved
  hai, kabhi counted nahi hota.
- **🥇 Child-bot /top** — Top 10 users by message count (wahi
  bot-wide user_msgs, /rank wali source): 🥇🥈🥉 medals, naam +
  count, 10 se zyada users ho to "…aur N users" line. Sirf
  first names dikhte hain — owner ko bina-naam wale user ki ID
  bhi dikhti hai (/whois pattern), baaki sab ko kabhi ID nahi
  dikhti. Koi user na ho to empty line. Menu + /help me listed
  hai, custom /top banane se reserved hai, kabhi counted nahi
  hota.
- **🔥 Owner Panel "Saare streaks"** — Owner Panel me naya
  read-only overview: saare bots ke live user streaks ek jagah
  — bot naam, user naam, current streak (🔥 N din) + best jab
  alag ho. Current streak se sort (sabse bada pehle), max 30
  rows + "…aur N streaks" line. Streak 0 ya damaged value wale
  users list me nahi aate. Koi streak na ho to "Abhi koi streak
  nahi hai 🙂". Wahi screen pattern jo "Saare scheduled
  broadcasts" use karta hai (button + screen + dispatch).
- **Tests:** 1721 tests, sab pass (baseline 1700 tha, +21 naye
  tests).

## v1.1.55 — Cooking Bot template, child-bot /giveaway, /streak, /suggest, Owner Panel "Saare scheduled broadcasts" (2026-12-10)

Cycle 53 of the 30-min improvement loop.

- **🍳 Cooking Bot template (46th)** — New Bot picker me 46th
  template: Hinglish welcome, /recipe (Masala Maggi recipe),
  /tip (khana-pakane ki tip), /about aur /help — fixed texts,
  baaki simple templates ki tarah. Keywords: recipe, khana,
  pakana, maggi.
- **🎁 Child-bot /giveaway + /draw** — Group-only, owner-only:
  `/giveaway <prize>` se group me giveaway khulta hai (✅ Join
  button ke saath); har user ek hi entry le sakta hai. Owner
  `/draw` likh kar random winner nikaalta hai aur giveaway band
  ho jata hai. Ek time pe ek group me ek hi giveaway; naya
  shuru karne se pehle /draw se purana khatam karna hota hai.
  Koi entry na aaye to "koi winner nahi" line milti hai. Menu +
  /help me /giveaway listed hai (/draw owner-only hai, isliye
  bahar), custom /giveaway aur /draw banane se reserved hain,
  kabhi counted nahi hote.
- **🔥 Child-bot /streak** — Har user ki consecutive-day
  messaging streak (IST dates): aaj dobara message = no change,
  kal = +1, gap = reset 1. `/streak` batata hai current streak +
  best streak (🔥 N din, best M din). DM + group dono me, menu +
  /help me listed hai, custom /streak banane se reserved hai,
  kabhi counted nahi hota.
- **💡 Child-bot /suggest** — User `/suggest <idea>` likhe, bot
  idea owner ke DM me forward karta hai (naam + id + text, max
  300 chars). /report se alag hai — reports problems hain,
  suggestions ideas hain — aur forwarded message me "Suggestion"
  likha hota hai, taaki owner dono ko alag pehchan sake. Menu +
  /help me listed hai, custom /suggest banane se reserved hai,
  kabhi counted nahi hota, kabhi store nahi hota.
- **🔔 Owner Panel "Saare scheduled broadcasts"** — Owner Panel
  me naya overview: saare bots ke pending scheduled broadcasts
  ek jagah — bot naam, text preview, scheduled IST time. Har
  entry ke saath ❌ Cancel button (wahi cancel path jo per-bot
  Broadcast screen use karta hai). Koi pending na ho to "Koi
  scheduled broadcast nahi hai."

## v1.1.54 — Child-bot /slots, /couple, /whois, /calc, Broadcast scheduling (2026-12-10)

Cycle 52 of the 30-min improvement loop.

- **🎰 Child-bot /slots** — Har bot ke liye slot machine:
  `/slots` likho, bot 3 random reels (🍒🍋⭐💎🔔🍇) ghumata hai —
  teenon ek jaise = JACKPOT, koi do ek jaise = chhota win, warna
  try-again line. Koi coins/betting nahi, sirf fun. DM + group
  dono me, menu + /help me listed hai, custom /slots banane se
  reserved hai. Kabhi counted nahi hota (cmd_counts me nahi gina
  jata) aur AI ko trigger nahi karta.
- **💑 Child-bot /couple** — Couple of the day, group-only:
  `/couple` likho, bot group ke dekhe hue members me se aaj ka
  couple chunta hai — IST date se deterministic (poora din wahi
  pair, agle din naya). Kam se kam 2 members ko pehle bot se
  baat karni hogi, warna polite line. Sirf first names dikhte
  hain. DM me group-only line milti hai. Menu + /help me listed
  hai, custom /couple banane se reserved hai, kabhi counted
  nahi hota.
- **👤 Child-bot /whois** — User details: `/whois` (khud), kisi
  ke message par reply karke `/whois`, `/whois @username` ya
  `/whois <id>` — naam, pehli baar kab mila (IST date), aur is
  bot ko kitne messages bheje. Bot owner ko ID aur blocked
  status bhi dikhta hai; baaki sab ko kabhi ID nahi dikhti.
  DM + group dono me, menu + /help me listed hai, custom /whois
  banane se reserved hai, kabhi counted nahi hota.
- **🧮 Child-bot /calc** — Safe arithmetic: `/calc 2+3*4` likho,
  bot `= 14` deta hai. Sirf ast parsing (eval/exec kabhi nahi)
  — + - * / % ** ( ) aur decimals allowed; naam, calls ya
  attributes reject hote hain, divide-by-zero aur 100+ chars
  wale expressions pe friendly error. DM + group dono me, menu
  + /help me listed hai, custom /calc banane se reserved hai,
  kabhi counted nahi hota.
- **⏰ Broadcast scheduling** — My Bots → bot detail → Broadcast
  pe naya "⏰ Schedule karo" option: target chuno (All / Active
  / DM only / Groups only), phir `YYYY-MM-DD HH:MM | message`
  likho (wahi date/time format jo Schedules use karte hain) —
  broadcast us IST time pe khud-bakhud bhej diya jata hai (60s
  loop, daily schedules wali jagah). Max 3 pending per bot;
  pending broadcasts list se cancel kiye ja sakte hain, aur
  bhej diya gaya broadcast normal broadcast history me aata hai.
- **Tests:** 1667 tests, sab pass (baseline 1633 tha, +34 naye
  tests).

## v1.1.53 — Meme Bot template, child-bot /trivia, Stats "Is hafte ke blocks", per-bot Night mode, My Bots bulk On/Off (2026-12-10)

Cycle 51 of the 30-min improvement loop.

- **😂 Meme Bot template (45th)** — New Bot picker me 45th
  template: fixed-reply bot, AI chat OFF — Friendship Bot
  (v1.1.52) ki shape pe. Welcome text, `/meme` command jo 5 fixed
  meme texts me se rotate karta hai (msg_count se — pehli meme
  wahi hai jo welcome me likha hai), `/about`, aur keywords
  meme / hasi / funny / hansi with short Hinglish replies. Kisi
  aur template pe switch karne se meme_lines list clear ho
  jati hai (baaki templates ki tarah).
- **🧠 Child-bot /trivia** — Har bot ke liye rotating trivia:
  `/trivia` likho, bot 6 general-knowledge Q+A pairs me se ek
  bhejta hai — sawal aur jawab ek hi message me (msg_count se
  rotate, jaise `/friend` / `/meme`). Koi argument nahi chahiye.
  DM + group dono me, menu + /help me listed hai, custom /trivia
  banane se reserved hai. Kabhi counted nahi hota (cmd_counts me
  nahi gina jata) aur AI ko trigger nahi karta.
- **📊 Stats — "Is hafte ke blocks" (calendar week)** — Har bot
  ab `weekly_blocks` {week_start (Monday, IST), count} rakhta
  hai — sirf successful `/block` pe count hota hai (router me
  append wali jagah), naye hafte ke pehle block pe 1 se roll
  karta hai. Stats screen, stats export aur child `/stats`
  teeno me "Is hafte ke blocks: N" line ab isi counter se aati
  hai — "Is hafte naye users" (v1.1.52) wali pattern pe. Purane
  bots ke liye backfill (is hafte, count 0), export/import
  round-trip, aur Stats reset isko reset nahi karta (weekly
  counts wali precedent). Refused block (pehle se blocked,
  non-owner, khud ko block) kabhi count nahi hota.
- **🌙 Per-bot Night mode (23:00–07:00 IST)** — My Bots → bot
  detail me naya toggle "🌙 Night mode" (default OFF): ON ho to
  raat 11 baje se subah 7 baje tak child bot non-owner ke
  messages ka jawab hi nahi deta — commands, keywords aur AI
  chat, kuch nahi (silent ignore, quiet hours ki tarah — koi
  counting, user record ya alert bhi nahi). Owner ke messages
  raat me bhi normal kaam karte hain. Settings export me bhi
  "Night mode: ON (23:00–07:00 IST) / OFF" line aati hai.
- **🔀 My Bots bulk On/Off** — My Bots screen pe naye buttons
  "🟢 Saare bots ON" aur "🔴 Saare bots OFF": ek tap me user ke
  saare child bots ek saath start/stop hote hain (Owner Panel
  wale "Sab bots On/Off" (v1.1.27) ki per-user copy — sirf usi
  user ke bots badalte hain, doosre user ke kabhi nahi). Sirf
  doosri state wale bots badalte hain, aur kitne switch hue wo
  result message me bataya jata hai. Bot ON karne se koi naya
  bot nahi banta, isliye max-3-bots rule kabhi nahi toot-ta.
- **Tests:** 1633 tests, sab pass (baseline 1606 tha, +27 naye
  tests).

## v1.1.52 — Friendship Bot template, child-bot /8ball, Stats "Is hafte naye users" (calendar week), per-bot Daily summary, child-bot /dice real animation (2026-12-10)

Cycle 50 of the 30-min improvement loop.

- **🎉 Friendship Bot template (44th)** — New Bot picker me 44th
  template: fixed-reply bot, AI chat OFF — Anime Bot (v1.1.50)
  ki shape pe. Welcome text, `/friend` command jo 5 fixed
  friendship lines me se rotate karta hai (msg_count se — pehli
  line wahi hai jo welcome me likha hai), `/about`, aur keywords
  dosti / friend / yaar / dost with short Hinglish replies. Kisi
  aur template pe switch karne se friendship_lines list clear ho
  jati hai (baaki templates ki tarah).
- **🎱 Child-bot /8ball** — Har bot ke liye magic 8-ball:
  `/8ball <sawaal>` likho, bot 8 fixed Hinglish jawabon me se ek
  random deta hai (jaise "Bilkul! ✅", "Haan, pakka 🙂",
  "Mushkil lag raha hai 🤔"). Bina sawaal ke short usage hint.
  DM + group dono me, menu + /help me listed hai, custom /8ball
  banane se reserved hai. Kabhi counted nahi hota (cmd_counts me
  nahi gina jata) aur AI ko trigger nahi karta.
- **📊 Stats — "Is hafte naye users" (calendar week)** — Har bot
  ab `weekly_new_users` {week_start (Monday, IST), count} rakhta
  hai — sirf pehli sighting pe count hota hai (daily_new_users
  wali jagah, child `_route` me), naye hafte ki pehli sighting
  pe 1 se roll karta hai. Stats screen aur stats export dono me
  "Is hafte naye users: N" line ab isi counter se aati hai —
  pehle wali rolling-7-day sum (v1.1.31) ki jagah, kyunki "Is
  hafte" baaki jagah (weekly_msgs) bhi Mon–Sun calendar week hai.
  Purane bots ke liye backfill (is hafte, count 0), export/import
  round-trip, aur Stats reset isko reset nahi karta (daily_msgs /
  weekly counts wali precedent).
- **🔔 Per-bot Daily summary** — My Bots → bot detail me naya
  toggle "📬 Daily summary" (default OFF): ON ho to roz subah
  09:00 IST pe child bot khud apne owner ko DM karta hai — kal
  ke numbers (messages, naye users, AI replies, top command).
  Wahi 60s schedule loop use karta hai (koi naya loop nahi),
  roz ek hi baar bhejta hai (last_summary_date guard, sirf
  successful send pe stamp), send fail ho to agle tick pe retry,
  OFF ho to kabhi nahi bhejta, aur sirf owner ko bhejta hai.
  Koi AI call nahi — sirf stored stats. Kal ke AI replies ke
  liye `prev_day_ai_replies` field bhi add hua (prev_day_msgs
  wali pattern pe, rollover pe stamp hota hai).
- **🎲 Child-bot /dice real animation (fallback)** — Brief wali
  (e) "Feedbacks saaf karo" pehle se bani hui thi (v1.1.37:
  button + Confirm + clear), isliye dobara nahi banayi — uski
  jagah `/dice` fallback aaya: jis bot ke paas na dice list ho,
  na `/dice` template command, na custom `/dice` — usme `/dice`
  likhne pe ab "Ye command nahi hai" ki jagah ek REAL Telegram
  dice animation aata hai (`client.send_dice`) + rolled value
  wali line. Game Bot ki rotating faces, template `/dice` text
  aur custom `/dice` — teeno waise hi kaam karte hain (unhe
  priority milti hai). DM + group, AI OFF, `/help` me listed,
  cmd_counts me kabhi nahi gina jata.
- **Tests:** 1606 tests, sab pass (baseline 1571 tha, +35 naye
  tests).

## v1.1.51 — Exam Bot template, child-bot /rps, child-bot /block + /unblock, per-bot Export data (no keys), Stats "Is hafte ke commands" (2026-12-10)

Cycle 48 of the 30-min improvement loop.

- **📝 Exam Bot template (43rd)** — New Bot picker me 43rd
  template: fixed-reply bot, AI chat OFF — Anime Bot (v1.1.50)
  ki shape pe. Welcome text, `/exam` command (revision guide),
  `/tip` (active recall tip), `/timetable` (sample study
  timetable), aur keywords exam / padhai / revision / timetable
  with short Hinglish replies. Kisi aur template pe switch karne
  se commands replace ho jate hain (baaki templates ki tarah).
- **🎮 Child-bot /rps** — Har bot ke liye rock-paper-scissors:
  `/rps <stone|paper|scissors>` likho, bot random move khelta hai
  aur dono moves + win/lose/draw Hinglish me batata hai. Hindi
  moves (patthar / kaagaz / kainchi) aur shorthands (r / p / s)
  bhi chalte hain. Bina arg ya galat arg pe short usage reply.
  DM + group dono me, menu + /help me listed hai, custom /rps
  banane se reserved hai. Counted command hai (jaise /coin).
- **🚫 Child-bot /block + /unblock** — Sirf bot ke owner ke
  liye, child bot ke andar se: `/block <user id ya @username>`
  ya kisi ke message par reply karke `/block` — user
  `blocked_users` list me add ho jata hai, aur child handler
  uske har message ko ek short "blocked" notice ke saath ignore
  karta hai (/start bhi). `/unblock` se wapas hatao. Owner khud
  ko block nahi kar sakta, aur owner kabhi blocked nahi hota.
  Master Panel wali `blocked_ids` list bhi waise hi kaam karti
  hai — dono lists block karti hain. Dono commands public menu
  aur /help se bahar hain (owner-only), custom /block ya /unblock
  banane se reserved hain.
- **📤 My Bots → per-bot "Export data"** — Bot detail screen me
  naya button: sirf us bot ka data `.json` file ke roop me owner
  ko DM karta hai (naam, welcome, commands, custom commands,
  keywords, schedules, notes, blocked users, stats counters).
  File ek allowlist se banti hai — isme koi token ya AI key nahi
  hoti, isliye forward karna safe hai (full "Is bot ko export
  karo" file me token + keys hote hain, ye usse alag hai).
- **📊 Stats — "Is hafte ke commands"** — Har bot ab
  `cmd_history` {YYYY-MM-DD: count} rakhta hai (aakhri 8 din,
  `record_daily_cmd` wali jagah maintain hota hai — `daily_cmds`
  ke saath, same point). Stats screen, child `/stats` aur stats
  export — teeno me "Is hafte ke commands: N" line hai (aakhri 7
  din, aaj samet). Damaged history 0 padhti hai, kabhi crash
  nahi karti.

## v1.1.50 — Anime Bot template, Stats "Aaj ke commands", Owner Panel "Saare notes", child-bot /poll, child-bot /coin (2026-12-10)

Cycle 47 of the 30-min improvement loop.

- **🎌 Anime Bot template (42nd)** — New Bot picker me 42nd
  template: fixed-reply bot, AI chat OFF — Job Bot (v1.1.49)
  ki shape pe. Welcome text, `/anime` command jo 5 fixed anime
  picks me se rotate karta hai (msg_count se — pehli pick wahi hai
  jo welcome me likha hai: Death Note), `/about`, aur keywords
  anime / manga / otaku / naruto with short Hinglish replies. Kisi
  aur template pe switch karne se anime_lines list clear ho jati hai
  (baaki rotation lists ki tarah). SUBSTITUTION: briefed Study Bot
  template pehle se tha (v1.1.13 — "📚 Study Bot", /tip, keywords
  padhai / study / motivation / exam / timetable), isliye uski
  jagah Anime Bot banaya — anime / manga pehle kisi template me
  cover nahi tha.
- **📊 Stats — "Aaj ke commands"** — Har bot ab `daily_cmds`
  {date, count} rakhta hai: sirf tabhi badhta hai jab koi command
  asal me serve hoke reply de (record_bot_message me cmd_count
  wali jagah — /id, /time, /remind, /stats, /report jaise
  utilities kabhi count nahi hote, daily_msgs wala rollover).
  Stats screen, child `/stats` aur stats export — teeno me "Aaj ke
  commands: N" line hai. Stats reset karne pe ye zero nahi hota
  (daily buckets apne aap roll karte hain, daily_msgs ki tarah).
  SUBSTITUTION: briefed "Sabse active user" line pehle se thi
  (most_active_user_text, v1.1.29).
- **📝 Owner Panel → "Saare notes"** — Read-only overview: har
  bot ki saved group notes ek line me (bot naam, note naam, text
  40 chars tak) — bot ke existing `notes` dict se padha jata hai,
  koi naya storage nahi. Bot naam + note naam se sorted, max
  30 rows + "…aur N notes". Koi note na ho to "Abhi koi note
  nahi hai 🙂". Saare broadcasts (v1.1.49) wala pattern hai —
  button + screen + dispatch, teeno ke flow tests hain.
  SUBSTITUTION: briefed "Saare schedules" overview pehle se tha
  (all_schedules_text, v1.1.29 — Owner Panel me wired).
- **🗳️ Child-bot /poll** — Group-only: `/poll Sawal | Option1 |
  Option2` (2–10 options, sawal 300 chars tak, har option 100
  chars tak) ek ASLI Telegram poll bhejta hai (send_poll).
  Galat format pe saaf usage error milta hai. Bare `/poll` (koi
  args nahi) Poll Bot template ki fixed text pe fall through karta
  hai — template tootta nahi; jiss bot me /poll command hi nahi
  hai, use usage text milta hai. /poll counted command hai
  (jaise /pin), menu + /help me listed hai, aur custom /poll
  banane se reserved hai.
- **🪙 Child-bot /coin** — Har bot ke liye coin flip: `/coin`
  likho, "🪙 Heads aaya!" ya "🪙 Tails aaya!" milega — /roll
  jaisa utility command, DM + group dono me. Menu + /help me
  listed hai, custom /coin banane se reserved hai. SUBSTITUTION:
  briefed /id pehle se tha (v1.1.18 — built-in child command).

## v1.1.49 — Job Bot template, Owner Panel "Saare broadcasts", Stats "Sabse popular command", schedule time edit guards, bot rename (2026-12-10)

Cycle 45 of the 30-min improvement loop.

- **💼 Job Bot template (41st)** — New Bot picker me 41st
  template: fixed-reply bot, AI chat OFF — Car Bot (v1.1.48)
  ki shape pe. Welcome text, `/job` command jo 5 fixed job
  tips me se rotate karta hai (msg_count se — pehli tip wahi hai
  jo welcome me likha hai: interview ki taiyaari), `/about`, aur keywords
  naukri / job / career / interview with short Hinglish replies. Kisi
  aur template pe switch karne se job_tips list clear ho jati hai
  (baaki rotation lists ki tarah). Koi pehle ka template naukri /
  career cover nahi karta — ye dobara nahi banaya.
- **📣 Owner Panel → "Saare broadcasts"** — Read-only overview:
  har bot ka LATEST broadcast ek line me (bot naam, IST time,
  target, sent count) — bot ki existing broadcast history se
  padha jata hai, koi naya storage nahi. Bot naam se sorted, max
  30 rows + "…aur N broadcasts". Koi broadcast na ho to "Abhi
  koi broadcast nahi hua 🙂". Saare reminders (v1.1.47) wala
  pattern hai. Drive-by fix: v1.1.47 ka "⏰ Saare reminders"
  button bina dispatch ke ship hua tha — tap karne pe kuch nahi
  hota tha; is cycle me uska dispatch bhi add hua (aur dono
  buttons ke flow tests hain).
- **📊 Stats — "Sabse popular command"** — Har bot ab
  `command_uses` {/cmd: count} rakhta hai: sirf tabhi badhta
  hai jab bot ke `commands` me defined koi command asal me fire
  karke reply de. Built-ins (/start, /help, /about, /id, /afk,
  /pin, /purge, /report, /stats, ...) kabhi count nahi hote,
  unknown commands bhi nahi. Stats screen, child `/stats` aur
  stats export — teeno me "Sabse popular command: /cmd (×N)"
  line hai ("—" jab kuch fire na hua ho). Stats reset karne pe
  ye bhi zero ho jata hai (cmd_counts ki tarah). Export/import
  round-trip hota hai, purane bots ke liye {} backfill hota hai.
- **⏰ Schedule time edit — guards pinned** — "⏰ Time badlo"
  button + flow v1.1.28 se live hai (strict HH:MM validation,
  galat time pe purana time rehta hai, sirf time badalta hai);
  is cycle me uska behaviour regression tests se pin kiya gaya:
  time badalne pe skip_next flag, sent_count, last_sent aur
  last_sent_at — chaaro untouched rehte hain. Koi code change
  nahi — feature pehle se tha, tests naye hain.
- **✏️ Bot rename — "Naam badlo"** — My Bots → bot detail pe
  naya button: owner 1–64 chars ka naya naam bhejta hai, jo
  `bot["name"]` me save hota hai — to naya naam My Bots list,
  bot detail, exports aur captions — har jagah dikhta hai.
  Token, username aur bot id kabhi nahi badalte. Purana
  display-name Rename (v1.1.7, 1–40 chars) abhi bhi hai; naya
  naam set karte hi uska override clear ho jata hai, warna
  purana display naam naya naam ko dhak deta. Naam na ho to
  "Bot" fallback rehta hai (pehle jaisa). Export/import
  round-trip hota hai.

## v1.1.48 — Car Bot template, schedule "Agli baar skip karo", groups export, Stats "Aaj AI replies", /report menu sync (2026-12-10)

Cycle 44 of the 30-min improvement loop.

- **🚗 Car Bot template (40th)** — New Bot picker me 40th
  template: fixed-reply bot, AI chat OFF — Love Bot (v1.1.47)
  ki shape pe. Welcome text, `/car` command jo 5 fixed car
  tips me se rotate karta hai (msg_count se — pehli tip wahi hai
  jo welcome me likha hai: seat belt lagao), `/about`, aur keywords
  gaadi / car / bike / petrol with short Hinglish replies. Kisi
  aur template pe switch karne se car_tips list clear ho jati hai
  (baaki rotation lists ki tarah). Koi pehle ka template gaadi /
  driving cover nahi karta — ye dobara nahi banaya.
- **⏰ Schedule "Agli baar skip karo"** — Schedules screen pe har
  schedule ke liye naya toggle button: ek baar set karne se 60s loop
  us schedule ki agli due firing skip kar deta hai — kuch nahi
  bhejta, sent_count nahi badhta, aur flag clear ho jata hai, to
  uske baad wali firing normal bhejti hai. Schedule list me "⏭️
  Agli baar skip" badge dikhta hai. Dobara tap karne se skip cancel
  ho jata hai. "Abhi bhejo" (manual send) flag ko ignore karta hai
  aur clear bhi nahi karta — loop hi ek baar ka skip consume karta
  hai. Schedule duplicate karne pe skip_next copy nahi hota (copy
  False se shuru hoti hai). Purane schedules ke liye skip_next
  False backfill hota hai.
- **📤 Per-bot groups export** — My Bots → Groups screen pe naya
  "📤 Groups export karo" button: `<botname>-groups.txt` bhejta
  hai, ek line per group, id ke hisaab se sorted. Groups ka koi
  stored naam nahi hota (isliye lines "— — id" hain — users export
  wala "—" fallback). Groups na hon to polite message, koi file
  nahi. Users export (v1.1.13) wala pattern hai.
- **📊 Stats — "Aaj AI replies"** — Child bot ki aaj ki AI replies
  (IST) ab alag se gini jati hain: `daily_ai_replies`
  {date, count}, daily_msgs wali rollover ke saath. Sirf tabhi
  count hoti hai jab child AI-chat reply asal me bheja jaye —
  wahi point jahan all-time `ai_replies` count hoti hai (keywords,
  commands, AI-off fallback, AI errors aur no-key paths kabhi count
  nahi hote). Stats screen, child `/stats` aur stats export — teeno
  me "Aaj AI replies: N" line hai. Stats reset karne pe ye bhi 0 ho
  jata hai (ai_replies ki tarah). Export/import round-trip hota hai.
- **🔔 /report Telegram menu sync me** — Cycle 43 ka khula item band:
  `/report` auto `/help` listing me v1.1.43 se tha, par child bot ke
  Telegram menu (menu sync) me nahi tha. Ab `CHILD_MENU_COMMANDS`
  me hai ("Problem report karo"), to menu sync karne pe /report menu
  me dikhta hai. Koi template nahi badla; two-phase New Bot flow,
  Edit flow, auto-backup/export/import sab pehle jaise hain.

## v1.1.47 — Love Bot template, /stats gaps fix, child-bot /report, group notes export, Owner Panel Saare reminders (2026-12-10)

Cycle 43 of the 30-min improvement loop.

- **❤️ Love Bot template (39th)** — New Bot picker me 39th
  template: fixed-reply bot, AI chat OFF — Festival Bot (v1.1.42)
  ki shape pe. Welcome text, `/love` command jo 5 fixed romantic
  lines me se rotate karta hai (msg_count se — pehli line wahi hai
  jo welcome me likha hai: pyaar ek ehsaas), `/about`, aur keywords
  love / pyaar / mohabbat / dil with short Hinglish replies. Kisi
  aur template pe switch karne se love_lines list clear ho jati
  hai (baaki rotation lists ki tarah). Koi pehle ka template love /
  romance cover nahi karta — ye dobara nahi banaya.
- **📊 /stats gaps fix (cycle 38 ke log me khula chhoda tha)** —
  Child-bot `/stats` text me ab \"Aaj: N msgs\" line hai (aaj ke
  messages, IST — wahi daily_msgs_today jo Stats screen pehle se
  dikhata tha). \"AI replies: N\" line pehle se thi (v1.1.44) — use
  dobara nahi banaya, test se pin kiya hai. Non-owner ko ab polite
  notice milta hai — \"📊 /stats sirf bot ke owner ke liye hai 🙂\"
  — generic \"Ye command nahi hai\" ki jagah. Aur `/stats` ab
  cmd_counts me count nahi hota (`/feedback`, `/id`, `/time` ki
  tarah) — sirf message count badhta hai. Owner ka `/stats`
  behaviour same hai.
- **📣 Child-bot /report <text>** — DM + group dono me chalta hai:
  `/report <kya problem hai>` (max 300 chars, khaali pe usage
  hint) owner ko DM karta hai — user ka naam + id + chat context
  (group me group ka naam/id, DM me \"DM\"). AI OFF ho tab bhi
  chalta hai. `/feedback` ka mirror hai, par report bot ke
  feedbacks me store nahi hota aur feedback_count bhi nahi badhta
  — sirf ek DM. cmd_counts me count nahi hota, auto `/help` me
  list hota hai, aur `/report` reserved hai (owner is naam se
  custom command nahi bana sakta).
- **📤 Per-bot group notes export** — My Bots → bot detail me
  \"📝 Group notes\" button: bot ke `/savenote` notes ki list
  (naam ke hisaab se sorted, text 40 chars pe truncated) + \"📤
  Notes export karo\" button — `<botname>-notes.txt` bhejta hai,
  ek line per note (\"name: text\", sorted, full text). Notes na hon
  to polite message, koi file nahi. Keywords/custom-commands
  export (v1.1.32) wala pattern hai.
- **📋 Owner Panel → \"⏰ Saare reminders\"** — Saare child bots ke
  active `/remind` reminders ki read-only overview: bot ka naam +
  user ka naam/id + kitne min baaki + text (40 chars pe truncated).
  Bot ke naam phir due time ke hisaab se sorted, max 30 rows +
  \"…aur N reminders\", khaali state bhi hai. Reminders wahi
  `bot[\"reminders\"]` se padhe jate hain jo `/remind` store karta
  hai (v1.1.45) — min baaki due_iso se nikale jate hain, koi naya
  storage field nahi. Sirf Back button; edit `/reminders` se hota
  hai.
- **🔒 Naye commands reserved hain** — `/report` ab reserved
  built-in hai (owner is naam se custom command nahi bana sakta),
  aur `/help` me list hota hai. Koi template nahi badla; two-phase
  New Bot flow, Edit flow, auto-backup/export/import sab pehle
  jaise hain.

## v1.1.46 — Child-bot /afk, /pin /unpin /purge, group notes, Stats Aaj ke naye users/groups (2026-12-10)

Cycle 42 of the 30-min improvement loop.

- **😴 Child-bot /afk** — `/afk [reason]` (jaise `/afk khaana kha
  raha) — group + DM dono me chalta hai. Jab tak AFK ho, group me
  koi tumhe reply kare ya @mention kare to bot ek baar per asker
  batata hai: "😴 Rahul abhi AFK hai — khaana kha raha 🙂".
  `/afk off` se AFK band hota hai; aur tumhara agla khud ka
  message bhi AFK clear kar deta hai — bot batata hai tum kitni
  der door the aur kis-kis ne tumhe poocha tha ("👋 Wapas aa gaye!
  Tum 1 ghante 5 min AFK the. Asha, Neha ne tumhe yaad kiya. 🙂").
  AFK status sirf memory me rehta hai (restart pe clear, kabhi
  data.json me save nahi hota).
- **📌 Child-bot /pin aur /unpin** — Sirf group me, sirf group
  admin ke liye. `/pin` kisi message pe reply karke pin karta hai;
  `/unpin` replied message ka pin hatata hai, aur bina reply ke
  sabse recent pinned message ka pin hatata hai. Bot khud bhi
  group admin hona chahiye (Pin Messages right ke saath) — right
  na ho ya user admin na ho to imaandaar error milta hai, kuch
  pin/unpin nahi hota.
- **🧹 Child-bot /purge <N>** — Sirf group me, sirf group admin
  ke liye. Group ke aakhri N messages delete karta hai (N 1–50;
  50 se zyada likho to 50 pe clamp ho jata hai; 0, negative ya
  non-numeric pe usage hint). `/purge` command message khud bhi
  delete hota hai jab possible ho. Bot ko Delete Messages right
  chahiye — na ho to imaandaar error aur kuch delete nahi hota.
  Jo messages Telegram delete karne se mana kare (bahut purane),
  wo chupchaap skip ho jate hain.
- **📝 Child-bot group notes** — Group me notes save karo:
  `/savenote <naam> <text>` (sirf bot owner ya group admin),
  `/note <naam>` (koi bhi — note ka text milta hai), `/notes`
  (saved notes ki list), `/delnote <naam>` (sirf owner/admin).
  Naam lowercase, ek word, max 20 chars; text max 500 chars;
  max 50 notes per bot. Notes bot ke data me save hote hain —
  export/import ke saath round-trip karte hain (purane bots ke
  liye backfill `{}`).
- **📊 Stats — "Aaj ke naye users" aur "Aaj ke naye groups"** —
  Child-bot `/stats` screen aur stats export dono me do nayi
  lines: "Aaj ke naye users: N" (aaj pehli baar dikhe users,
  `daily_new_users` se) aur "Aaj ke naye groups: N" (aaj pehli
  baar dikhe groups, v1.1.45 wali `group_first_seen` map se — koi
  naya storage field nahi). Ye "Is hafte naye users/groups" wali
  week lines se alag hain (aaj vs pichle 7 din).
- **🔒 Naye commands reserved hain** — `/afk`, `/pin`, `/unpin`,
  `/purge`, `/savenote`, `/note`, `/notes`, `/delnote` ab
  reserved built-ins hain (owner in naamon se custom command
  nahi bana sakta — warna wo kabhi fire nahi hota), aur `/help`
  me list hote hain. Koi template nahi badla; two-phase New Bot
  flow, Edit flow, auto-backup/export/import sab pehle jaise hain.

## v1.1.45 — Fitness Bot template, Countdown Bot template, broadcast preview (users + groups), Stats Is hafte naye groups, child-bot /remind (2026-12-10)

Cycle 41 of the 30-min improvement loop.

- **💪 Fitness Bot template (37th)** — New Bot picker me 37th
  template: fixed-reply bot, AI chat OFF — Nature Bot (v1.1.44)
  ki shape pe. Welcome text, `/workout` command jo 5 fixed
  fitness tips me se rotate karta hai (msg_count se — pehli tip
  wahi hai jo welcome me likha hai: paani — 8 glass), ek fixed
  `/tip` command (diet tip), `/about`, aur keywords exercise /
  yoga / fitness / diet / workout with short Hinglish replies.
  Kisi aur template pe switch karne se fitness_tips list clear
  ho jati hai (baaki rotation lists ki tarah). NOTE: Health Bot
  (v1.1.26) pehle se sehat tips deta hai (`/workout`, keywords
  sehat / health / exercise / yoga) — use dobara nahi banaya;
  Fitness Bot uska same-kind addition hai (naye keywords
  fitness / diet / workout, naya `/tip`, nayi FITNESS_TIPS
  list). `/workout` shared rotating command hai — pehle
  health_tips, nahi mile to fitness_tips rotate hoti hai.
- **⏳ Countdown Bot template (38th)** — New Bot picker me 38th
  template: fixed-reply bot, AI chat OFF. Welcome text, fixed
  `/countdown` command (static example text — koi real date math
  nahi, baaki simple templates ke fixed texts ki tarah; owner
  apne event ke hisaab se edit karta hai), `/about`, aur
  keywords countdown / event / party with short Hinglish replies.
- **📢 Broadcast preview — users + groups totals** — Owner Panel
  broadcast flow ka preview ab exact text ke saath target counts
  dikhata hai: "👥 Users: N" (jinhe broadcast jayega) aur
  "💬 Groups (bots me): M" (bots ke tracked groups — sirf
  jaankari, broadcast users ko hi jata hai). Teenon preview
  sites (typed text, template use, template save) ek hi shared
  builder use karte hain, isliye kabhi drift nahi hoga. Confirm
  buttons ab "✅ Bhejo" / "❌ Radd karo" hain (callbacks
  bc_send / bc_cancel same hain — sending code untouched, bina
  confirm ke kuch nahi bhejta). NOTE: preview + confirm step
  pehle se tha — is cycle me groups total, shared builder aur
  naye labels add hue. Child-bot `/broadcast` command abhi bhi
  bina preview ke turant bhejta hai — wo alag flow hai (child
  bot, Owner Panel nahi), is cycle me change nahi hua.
- **📊 Stats — "Is hafte naye groups: N"** — "Is hafte naye
  users" (v1.1.31) ka mirror, groups ke liye: bot ki
  `group_first_seen` map (group id → pehli baar dikhne ki IST
  date) se pichle 7 din me pehli baar dikhe groups gine jate
  hain. Counted group message pe stamp hota hai (wahi call
  point jahan users ka first sighting count hota hai) — quiet
  hours / banned-word / blocked / private-mode messages kabhi
  stamp nahi karte. Sirf last 30 din ki entries rakhi jati
  hain. Stats screen + stats export dono me line hai. Group
  hatane / saare groups saaf karne pe uski first-seen entry bhi
  jati hai (phir dikhe to nayi date se stamp hota hai).
  Backfill + export/import round-trip hai.
- **🔔 Child-bot /remind** — Child bot ki DM me `/remind
  <minutes> <text>` (jaise `/remind 30 paani peena`) — bot
  confirm karta hai ("⏰ Reminder set: ... — 30 min baad
  bhejunga 🙂") aur time aane pe wahi text DM karta hai.
  Minutes 1–1440 (galat range pe short error), ek user ke max
  5 active reminders per bot (zyada pe short error). `/reminders`
  user ke active reminders list karta hai — har ek ke saath
  "❌" cancel button (sirf jisne set kiya wahi cancel kar sakta
  hai). Delivery existing 60-second loop se hoti hai (koi naya
  thread / loop nahi); bot OFF ho to reminders fire nahi karte
  (schedules jaisa); client na ho ya send fail ho to agle tick
  pe retry hota hai; 24 ghante se zyada overdue reminders tick
  pe prune ho jate hain. Sirf DM me — group me short notice
  milta hai. `/remind` / `/reminders` counted commands nahi
  hain (`/id`, `/time` jaisi utilities) aur auto `/help` me
  listed hain. Backfill + export/import round-trip hai.

## v1.1.44 — Nature Bot template, group goodbye, Stats AI replies line, block Confirm + Blocked users list, broadcast to one group (2026-12-10)

Cycle 40 of the 30-min improvement loop.

- **🌿 Nature Bot template (36th)** — New Bot picker me 36th
  template: fixed-reply bot, AI chat OFF — Pet Bot (v1.1.43)
  ki shape pe. Welcome text, `/nature` command jo 5 fixed
  nature facts me se rotate karta hai (msg_count se, `/pet`
  ke pattern pe — pehla fact wahi hai jo welcome me likha hai:
  ped — 4 logon jitni oxygen), `/about`, aur keywords nature /
  prakriti / ped / paudha / jungle with short Hinglish replies.
  Kisi aur template pe switch karne se nature_facts list clear
  ho jati hai (baaki rotation lists ki tarah). NOTE: brief ne
  News Bot manga tha, lekin wo template pehle se hai (v1.1.6:
  `/news`, keywords news / khabar / headline / taaza) — use
  dobara nahi banaya; Nature Bot uska same-kind substitute hai.
- **👋 Group goodbye** — My Bots → bot detail pe Group Welcome
  jaisa toggle + editable text: group se member jaane pe child
  bot goodbye text bhejta hai. Default text "👋 {name} group se
  chala gaya — alvida! Phir milenge 🙂" — {name} / {date} /
  {time} placeholders group welcome wale shared helper se.
  Toggle OFF, bot ka jaana, private chat, ya quiet hours ho to
  kuch nahi bhejta; goodbye kabhi msg stats me count nahi hota.
  Settings copy me bhi aata hai. Backfill + export/import
  round-trip hai.
- **📊 Stats — "AI replies: N" (child-bot /stats)** — Owner ke
  `/stats` text (`stats_text`) me ab AI replies ki line hai,
  Messages count ke bagal me. Counter (`ai_replies`) aur Stats
  screen + stats export wali line v1.1.23 se pehle se thi —
  sirf ye ek gap bacha tha (cycle 38 ke log me noted). Sirf
  successful AI reply count hota hai — keywords, commands,
  fallback aur AI errors kabhi nahi.
- **🚫 Block/Unblock Confirm + Blocked users list** — Per-bot
  block/unblock v1.1.10 se tha (blocked_ids, user detail toggle,
  owner kabhi block nahi hota); is cycle me do missing parts
  add hue: Block/Unblock tap pe Confirm screen ("Haan, block /
  unblock karo"), aur Users screen pe "🚫 Blocked users (N)"
  button jo blocked users ki list kholta hai — har row pe
  "Unblock karo" button (wahi Confirm step). Blocked user ko
  sirf ek polite notice milta hai ("Is bot par aapko rok diya
  gaya hai 🙂") — koi command, keyword ya AI reply nahi, aur
  kuch count nahi hota. Brief me "no reply" likha tha, lekin
  v1.1.10 ka deliberate behaviour polite notice hai — use
  change nahi kiya. Backfill + export/import round-trip hai.
- **📩 Broadcast — "Sirf ek group ko bhejo"** — Per-bot
  broadcast picker me naya target: bot ke tracked groups ki
  list se ek group chuno, broadcast sirf us group ko jayega.
  Koi group na ho to "Is bot ka abhi koi group nahi hai 🙂"
  notice. Preview me "Sirf ek group (-100) — 1 group ko
  jayega", history me bhi group id ke saath. Send se pehle
  group dobara check hota hai — group hat gaya ho to kuch
  nahi bhejta. Purane targets (All users / Active / DM /
  Groups) jaise ke waise hain.

## v1.1.43 — Pet Bot template, Stats Sabse active group, schedule {name}/{date}/{time}, per-user owner notes, schedules export (2026-12-09)

Cycle 39 of the 30-min improvement loop.

- **🐾 Pet Bot template (35th)** — New Bot picker me 35th
  template: fixed-reply bot, AI chat OFF — Festival Bot
  (v1.1.42) ki shape pe. Welcome text, `/pet` command jo 5
  fixed animal facts me se rotate karta hai (msg_count se, `/wish`
  ke pattern pe — pehla fact wahi hai jo welcome me likha hai:
  kutta — wafadar dost, khushboo 10,000 guna behtar), `/about`,
  aur keywords pet / janwar / kutta / billi with short Hinglish
  replies. Kisi aur template pe switch karne se pet_facts list
  clear ho jati hai (baaki rotation lists ki tarah).
- **📊 Stats — Sabse active group: \<id\> (N msgs)** — Har counted
  group message ab apne group ke hisab se bhi tick hota hai
  (`per_group_msgs` {\"\<chat_id\>\" : count}) — `record_bot_message`
  me, msg_count wale counting point pe hi, isliye quiet-hours /
  banned-word / blocked / private-mode group messages kabhi count
  nahi hote. Stats screen pe "Sabse active user" line ke bagal
  me, aur stats export me bhi; khaali ho to "—", tie hone par
  pehle add hua group. Reset stats ise zero karta hai. Backfill +
  export/import round-trip hai. Note: brief ne is dict ko
  `bot["group_msgs"]` kaha tha, lekin wo key pehle se total group
  count hai (ek int, v1.1.26) — isliye dict ka naam
  `per_group_msgs` hai, purana int kabhi disturb nahi hota (v1.1.42
  wali monthly_msgs brief-vs-shape note jaisa precedent).
- **⏰ Schedule {name} / {date} / {time}** — Schedule message me
  ab ye teen placeholders likh sakte ho — wahi shared
  `fill_placeholders` helper jo keyword replies / welcome /
  group-welcome pehle se use karte hain, isliye behaviour ek jaisa
  hai. 60s loop aur "Abhi bhejo" dono har recipient ke liye send
  time pe fill karte hain: {name} = recipient ka stored naam
  ("dost" jab naam na ho — groups hamesha "dost", owner-target
  ko owner ka naam), {date} = aaj ki IST date, {time} = current
  IST time. Add-schedule aur edit-schedule screens pe hint line
  hai ("{name} {date} {time} use kar sakte ho"). Koi naya stored
  field nahi; preview screens raw text hi dikhate hain.
- **📝 Per-user owner note** — My Bots → Users → user detail pe
  "Note likho" button: 200 chars tak ki private note (khaali ya
  zyada lambi reject hoti hai), user ke naam ke neeche dikhti hai
  — sirf owner ko, user ko kabhi nahi. Note ho to "Note hatao"
  button bhi (ek tap, confirm nahi — owner-note clear jaisa).
  User hatane pe uski note bhi jati hai; "Saare users saaf karo"
  saari notes saaf karta hai. Backfill + export/import round-trip
  hai.
- **📤 Per-bot schedules export** — Schedules screen pe "Schedules
  export karo" button: `\<botname\>-schedules.txt` bhejta hai, ek
  line per schedule — "HH:MM [Repeat] [Target] — message" (message
  40 chars tak), Schedules screen wali sorted-by-time order me.
  Koi schedule na ho to "Abhi koi schedule nahi hai 🙂", file
  nahi bhejta. Keywords/commands/banned-words export wali pattern
  ka mirror hai.

## v1.1.42 — Festival Bot template, Stats Is saal + Is mahine naye users, Owner Panel Saare users, per-bot user search (2026-12-09)

Cycle 38 of the 30-min improvement loop.

- **🎉 Festival Bot template (34th)** — New Bot picker me 34th
  template: fixed-reply bot, AI chat OFF — GK Bot (v1.1.41) ki
  shape pe. Welcome text, `/wish` command jo 5 fixed festival
  wishes me se rotate karta hai (msg_count se, `/gk` ke pattern
  pe — pehli wish wahi hai jo welcome me likhi hai: Diwali ki
  shubhkamnayein — roshni), `/about`, aur keywords tyohar /
  festival / diwali / eid / holi / christmas / rakhi with short
  Hinglish replies. Kisi aur template pe switch karne se
  festival_wishes list clear ho jati hai (baaki rotation lists ki
  tarah). Note: Birthday Bot (v1.1.27) pehle se birthday wishes
  cover karta hai (/birthday + wish list) — ye uska rebuild nahi
  hai: Festival Bot tyoharon ki shubhkamnayein deta hai, /wish
  naya command hai.
- **📊 Stats — Is saal: N msgs** — Is calendar year (IST) ke
  messages: stored this-month count (`monthly_msgs`, v1.1.24) +
  last-month count (`prev_month_msgs`), har ek sirf tab jab uska
  month is saal me ho (January me sirf January count hota hai).
  Stats screen pe \"Is mahine\" line ke bagal me, aur stats export
  me bhi; khaali ho to \"Is saal: 0 msgs\" (kabhi \"—\" nahi). Koi
  naya stored field nahi — pure helper hai. Note: brief ne
  monthly_msgs ko YYYY-MM-keyed dict mana tha, lekin stored shape
  ek hi {\"month\", \"count\"} + prev_month_msgs hai — isliye year
  total wahi do stored months ka sum hai (busiest_msg_month,
  v1.1.40, wala trust-the-stored-month rule).
- **📊 Stats — Is mahine naye users: N** — Briefed child-bot
  /stats ka substitute (1): wo /stats pehle se tha (owner-only
  child command + RESERVED_COMMANDS), isliye rebuild nahi hua —
  uski jagah ye feature aaya. Har pehli sighting
  (`record_daily_new_user`, daily_new_users ke saath) ab
  `monthly_new_users` {\"YYYY-MM\": count} bhi tick karti hai
  (last 12 months kept); Stats screen + stats export pe \"Is
  hafte naye users\" ke bagal me. Backfill + export/import
  round-trip hai.
- **👥 Owner Panel → Saare users** — Read-only overview: har
  child bot ke known users — bot name + user name + id, bot name
  phir user name ke hisab se sorted, 30 rows cap + \"…aur N
  users\" line, koi user na ho to \"Abhi koi user nahi hai 🙂\".
  Back only — editing My Bots → Users me hi rehti hai. \"Saare
  groups\" (v1.1.41) wali overview pattern ka mirror hai. Note:
  purana \"👥 Users\" panel screen master bot ke users dikhata hai
  (store.data[\"users\"]) — ye usse alag, child-bot users ki list
  hai.
- **🔍 Per-bot user search** — My Bots → Users screen pe \"User
  dhoondo\" button → naam (ya naam ka hissa, case-insensitive) ya
  numeric id bhejo → pehle 10 matches buttons ki tarah, tap
  karke wahi purani user-detail screen khulti hai. Koi match na
  ho to \"Koi user nahi mila 🙂\" aur Users screen wapas; khaali
  input reject hota hai. Search stored data kabhi nahi badalti.

## v1.1.41 — GK Bot template, Stats sabse shaant hour, ek group hatao, rozana report, Owner Panel Saare groups (2026-12-09)

Cycle 37 of the 30-min improvement loop.

- **🧠 GK Bot template (33rd)** — New Bot picker me 33rd
  template: fixed-reply bot, AI chat OFF — English Bot (v1.1.40) ki
  shape pe. Welcome text, `/gk` command jo 5 fixed GK sawal-jawab
  lines me se rotate karta hai (msg_count se, `/word` ke pattern
  pe — pehla sawal wahi hai jo welcome me likha hai: Bharat ki
  rajdhani — New Delhi), `/about`, aur keywords gk / general
  knowledge / sawal / jawab with short Hinglish replies. Kisi aur
  template pe switch karne se gk_lines list clear ho jati hai
  (baaki rotation lists ki tarah). Note: Fact Bot (v1.1.22) pehle
  se facts cover karta hai (/fact + facts list) — ye uska rebuild
  nahi hai: GK Bot sawal puchhta hai aur uska jawab deta hai,
  /gk naya command hai.
- **📊 Stats — Sabse shaant hour** — Wahi 24 IST hour buckets
  (`hour_counts`, v1.1.17) jisse "Sabse active hour" / "Peak hour"
  aate hain — ab unka ulta end bhi: sabse KAM messages wala hour
  (zero wale hours count nahi hote — khaali hour "shaant" nahi,
  khaali hai), tie hone par pehla hour. Stats screen + stats
  export pe "Sabse shaant hour: HH:00–HH:59 (N msgs)", kuch count
  na hua ho to "—" (line hamesha dikhti hai, "Sabse busy din" ki
  tarah). Koi naya stored field nahi — pure helper hai.
- **🗑️ Ek group hatao** — My Bots → Groups screen pe har tracked
  group ke saath ab uska apna "Hatao" button hai → Confirm/Cancel
  → sirf wahi group id list se hat jata hai, "Group hata diya 🙂"
  report karta hai; baaki groups, doosre bots, users, stats aur
  schedules untouched. Group agle counted group message pe phir
  se track ho jata hai — ye sirf list bhulta hai, bot group se
  nahi nikalta (clear-all, v1.1.40, waise hi kaam karta hai).
  Khaali list pe koi Hatao button nahi dikhta.
- **📬 Rozana report** — My Bots → bot detail → "Rozana report:
  ON/OFF" (default OFF). ON hone par bot ON rehte hue 60s loop
  roz 21:00 IST pe owner ko usi child bot ke DM se ek report
  bhejta hai: "📬 Aaj ki report — <bot name> / Aaj messages: N /
  Naye users: N / Top command: /x (N) ya —" — wahi counting
  points jo Stats screen use karta hai (daily_msgs /
  daily_new_users / cmd_counts). Ek din me ek hi report: guard
  (`daily_report_last_sent`, YYYY-MM-DD IST) sirf successful send
  pe stamp hota hai — send fail ho to agle tick pe dobara try
  hota hai, aur 21:00 ke baad ON hua bot usi din report pa leta
  hai. Bot OFF ho to chup-chaap skip; owner ne block kar rakha ho
  to send fail hota hai aur loop kabhi crash nahi karta. Ye
  `maybe_send_user_message` se nahi jata — wo helper owner ko
  refuse karta hai by design — balki schedule loop ke direct
  child-client DM send se jata hai (wahi path jo "Sirf owner"
  schedule target use karta hai, v1.1.37). Backfill False/None +
  export/import round-trip hai.
- **👥 Owner Panel → Saare groups** — Read-only overview: har
  child bot ki tracked groups — bot name + group id, bot name
  phir group id ke hisab se sorted, 30 rows cap + "…aur N
  groups" line, koi group na ho to "Abhi koi group nahi hai 🙂".
  Back only — editing My Bots → Groups me hi rehti hai. "Saare
  schedules" / "Saare keywords" wali overview pattern ka mirror
  hai.

## v1.1.40 — English Bot template, Stats sabse busy mahina, schedule aakhiri tareekh, saare groups saaf karo, welcome preview (2026-12-09)

Cycle 36 of the 30-min improvement loop.

- **🇬🇧 English Bot template (32nd)** — New Bot picker me 32nd
  template: fixed-reply bot, AI chat OFF — Sports Bot (v1.1.39) ki
  shape pe. Welcome text, `/word` command jo 5 fixed English
  words (Hindi meaning ke saath) me se rotate karta hai (msg_count
  se, `/match` ke pattern pe — pehla word wahi hai jo welcome me
  likha hai: Apple — Seb), `/about`, aur keywords english /
  grammar / vocabulary / word / shabd with short Hinglish replies.
  Kisi aur template pe switch karne se english_words list clear
  ho jati hai (baaki rotation lists ki tarah). Note: briefed Study
  Bot pehle se hai (v1.1.13 — /tip, keywords padhai/study/
  motivation/exam/timetable) — ye uska rebuild nahi hai: English
  learning kisi template me nahi tha aur /word naya command hai.
- **📊 Stats — Sabse busy mahina** — Is mahine vs pichle mahine
  (`monthly_msgs` / `prev_month_msgs`, v1.1.24) me se zyada
  messages wala mahina: Stats screen + stats export pe "Sabse busy
  mahina: Dec 2026 (45 msgs)", dono mahine khaali hon to "—", tie
  hone par pehle wala (pichla) mahina. Koi naya stored field nahi —
  pure helper hai. Note: briefed "Sabse zyada messages wala din"
  pehle se hai (v1.1.22 — best_msg_day, "Sabse zyada: N msgs (DD
  Mon)") — ye uska rebuild nahi hai; busiest month alag stat hai.
  IST-boundary test hai: damaged monthly_msgs ke saath IST
  midnight ke aas-paas ka time sahi mahina deta hai.
- **⏰ Schedule aakhiri tareekh** — Har schedule ke paas ab
  `end_date` hai (YYYY-MM-DD, default None) — v1.1.39 ki shuru
  tareekh ka mirror: Schedules screen me "📅 Aakhiri tareekh"
  button se set/clear karo (galat date reject hoti hai, mode me
  rehkar dobara try kar sakte ho). End date beet jane par 60s loop
  us schedule ko dobara nahi bhejta; "Abhi bhejo" tareekh ko ignore
  karta hai (start date / repeat ki tarah). "Agli baar" preview
  end date ke baad ka din kabhi nahi dikhata (end date beet gayi
  to "Agli baar: —"). List me "Aakhiri tareekh: 20 Dec 2026"
  dikhta hai — label jaan-bujh kar poora rakha hai, kyunki
  "Aakhri:" pehle se last-sent line hai (v1.1.38) — Settings
  export me "[Aakhiri: 20 Dec 2026]" aata hai. Duplicate karne se
  end date copy hoti hai (last_sent_at / sent_count phir bhi fresh
  start karte hain). Backfill None + export/import round-trip hai;
  kharab value None padhi jati hai.
- **🧹 Saare groups saaf karo** — My Bots → Groups screen pe naya
  button (groups hon tabhi dikhta hai) → Confirm/Cancel → bot ki
  tracked groups list saaf ho jati hai, "N groups saaf kar diye
  🙂" report karta hai; khaali list pe polite "Pehle se koi group
  nahi hai 🙂". Sirf us bot ki list saaf hoti hai — doosre bots,
  users, stats aur schedules untouched. Groups agle counted group
  message pe phir se track ho jate hain — ye sirf list bhulta hai,
  bot groups se nahi nikalta. Note: briefed "Saare schedules saaf
  karo" pehle se hai (v1.1.29 — "Saare schedules hatao" button +
  Confirm) — ye uska rebuild nahi hai; groups clear usi shape ka
  agla list-clear hai.
- **👋 Welcome preview bhejo** — My Bots → bot detail → "Welcome
  preview bhejo": bot ka current welcome message owner ko usi
  child bot ke DM se bhejta hai, taaki owner dekh sake naye user
  ko /start pe kya dikhega. Owner-only hai. Welcome khaali ho to
  polite notice milta hai, kuch nahi bheja jata; bot OFF ho to
  "pehle bot On karo"; owner ne child bot ko block kar rakha ho to
  polite "blocked hai" notice. Ye `maybe_send_user_message` se
  nahi jata — wo helper owner ko refuse karta hai by design — balki
  schedule loop ke direct child-client DM send se jata hai (wahi
  path jo "Sirf owner" schedule target use karta hai, v1.1.33);
  master bot se kabhi nahi bheja jata.

## v1.1.39 — Sports Bot template, per-bot AI chhote jawab toggle, is bot ko export karo, schedule shuru tareekh, Owner Panel Storage info (2026-12-09)

Cycle 35 of the 30-min improvement loop.

- **⚽ Sports Bot template (31st)** — New Bot picker me 31st
  template: fixed-reply bot, AI chat OFF — Bhakti Bot (v1.1.38) ki
  shape pe. Welcome text, `/match` command jo 5 fixed sports lines
  me se rotate karta hai (msg_count se, `/bhajan` ke pattern pe —
  pehli line wahi hai jo welcome me likhi hai: warm-up tip),
  `/about`, aur keywords cricket / football / khel / match with
  short Hinglish replies. Kisi aur template pe switch karne se
  sports_lines list clear ho jati hai (baaki rotation lists ki
  tarah). Note: Cricket Bot (v1.1.29) pehle se cricket cover karta
  hai (keywords cricket/score/match/khel + /cricket) — ye uska
  rebuild nahi hai: football kisi template me nahi tha aur /match
  naya command hai jo cricket + football dono mix karta hai;
  shared keywords theek hain kyunki template per-bot choice hai.
- **✂️ Per-bot AI chhote jawab toggle** — My Bots → bot detail →
  "Chhote jawab: ON/OFF" (default OFF). ON hone par child AI
  system prompt me "Jawab hamesha chhota rakho (1-2 lines me)."
  jud jata hai, to child AI ke jawab chhote rehte hain. Prompt
  ek hi jagah banta hai (`child_ai_system_prompt`) — wahi
  lang/tone instructions ke saath judta hai, custom system prompt
  ke saath bhi kaam karta hai, aur OFF hone par prompt bilkul
  pehle jaisa rehta hai. Toggle save hota hai, Settings export me
  "Chhote jawab: ON/OFF" dikhta hai, Settings copy me copy hota
  hai, backfill False + export/import round-trip hai. Master ki AI
  key kabhi child bot ke liye use nahi hoti — ye sirf prompt text
  hai, key nahi.
- **📦 Is bot ko export karo** — My Bots → bot detail → "Is bot
  ko export karo": sirf us bot ki JSON file bhejta hai
  (`<name>-bot.json`), caption me bot naam + file size (KB).
  File ka shape wahi hai jo `/import` pehle se accept karta hai
  (`{"bots": {id: bot}, "users": {owner: ...}}`) — import me koi
  change nahi karna pada, round-trip test se verify kiya. Sirf
  bot ka owner export kar sakta hai. Caption me wahi warning hai
  jo /export me hai (token + AI keys hain) plus ye sach: import
  karne par saara data replace ho jayega (import merge nahi karta).
- **⏰ Schedule shuru tareekh** — Har schedule ke paas ab
  `start_date` hai (YYYY-MM-DD, default None): Schedules screen
  me "📅 Shuru tareekh" button se set/clear karo (galat date
  reject hoti hai, mode me rehkar dobara try kar sakte ho).
  Start date future me ho to 60s loop us schedule ko us din tak
  nahi bhejta; "Abhi bhejo" tareekh ko ignore karta hai (repeat
  ki tarah). "Agli baar" preview bhi start date se pehle ka din
  kabhi nahi dikhata. List me "Shuru: 15 Dec 2026" dikhta hai,
  Settings export me "[Shuru: 15 Dec 2026]" aata hai. Duplicate
  karne se start date copy hoti hai (last_sent_at / sent_count
  phir bhi fresh start karte hain). Backfill None + export/import
  round-trip hai; kharab value None padhi jati hai, to purane
  schedules bilkul waise hi chalte hain jaise pehle.
- **💾 Owner Panel — Storage info** — Owner Panel me naya
  read-only screen: data.json file ka size (KB), total child
  bots, saare bots ke total known users, saare bots ke total
  schedules. File kabhi save hui hi nahi (ya delete ho gayi) to
  size "—" dikhta hai, crash nahi hota. Sirf padhta hai — kuch
  change nahi karta, Back only.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 items me se
  1 pehle se bana hua nikla — code me grep karke verify kiya,
  isliye wo dobara nahi banaya gaya (uska substitute upar likha
  hai): Stats "Aaj ke messages" — Stats screen pe "Aaj: N msgs"
  (v1.1.10, `daily_msgs_today`) aur stats export me "Messages
  today: N" (v1.1.14) dono pehle se hain — wahi line, wahi screen,
  wahi file jo brief ne maanga tha; substitute: schedule shuru
  tareekh. Baaki 4 items genuinely naye the. 19 purane
  template-count tests (`len(TEMPLATES) == 30`), 5 picker-count
  tests aur 7 positional assertions (movie/tech/finance/horoscope/
  shopping/weather/bhakti) ko 31 pe update kiya gaya — naya
  template add karne par ye har cycle me karna padta hai. Ek
  purana clone test bhi update kiya gaya (source bot me `ai_short`
  field add — naya clone field hone ki wajah se).
- **Tests:** 1197 tests, sab pass (do baar run karke verify kiya;
  baseline 1167 tha, +30 naye tests).

## v1.1.38 — Bhakti Bot template, Stats pehla active din, Owner Panel saare AI models, schedule last sent time, schedule repeat Ek baar (2026-12-09)

Cycle 34 of the 30-min improvement loop.

- **🙏 Bhakti Bot template (30th)** — New Bot picker me 30th
  template: fixed-reply bot, AI chat OFF — Weather Bot (v1.1.37) ki
  shape pe. Welcome text, `/bhajan` command jo 5 fixed bhajan lines
  me se rotate karta hai (msg_count se, `/weather` ke pattern pe —
  pehli line wahi hai jo welcome me likhi hai: Ganesh vandana),
  `/about`, aur keywords bhakti / bhajan / aarti / mandir / prarthna
  with short Hinglish replies. Kisi aur template pe switch karne se
  bhajan_lines list clear ho jati hai (baaki rotation lists ki tarah).
- **📊 Stats — Pehla active din** — Stats screen + stats export me
  nayi line: "Pehla active din: 05 Dec 2026" — `msg_history` ki
  sabse purani date jis din kam se kam 1 message aaya ho (saal ke
  saath, kyunki pehla din mahino pehle ka ho sakta hai). Koi history
  nahi hai to "—". Pure helper hai — koi naya stored field nahi.
- **🧠 Owner Panel — Saare AI models** — Owner Panel me naya
  read-only overview: har child bot ka naam + uska AI model pick
  (label, ya "Auto (default)" jab bot ne koi model pick nahi kiya
  aur master ka default use karta hai) + AI ON/OFF. "Saare AI keys"
  (v1.1.36) wali cap/sort pattern: naam se sorted, 50 rows + "…aur
  N bots". Stored state se hi banta hai — na koi network call, na
  is screen se edit (edit My Bots → AI Model me hi hota hai). Koi
  key value yahan kabhi nahi dikhti — sirf public model label.
- **⏰ Schedule "last sent" time** — Har schedule ke paas
  `last_sent_at` hai (IST string, default None): 60s loop aur "Abhi
  bhejo" dono har completed send pe isme waqt stamp karte hain.
  Schedules screen ki list me har schedule ke saath "Aakhri: 09 Dec
  2026, 09:30 AM IST" dikhta hai — kabhi bheja hi nahi to "Aakhri:
  kabhi nahi". Duplicate karne se copy None se shuru hoti hai.
  Note: ye `last_sent` se alag hai — `last_sent` sirf YYYY-MM-DD
  wala send-once-a-day guard hai, jabki `last_sent_at` asli waqt
  hai. Backfill + export/import round-trip hai.
- **⏰ Schedule repeat "Ek baar"** — Per-schedule repeat picker me
  6th option: "Ek baar" — schedule apne HH:MM pe agle due din sirf
  ek baar bhejta hai, phir 60s loop use auto-pause kar deta hai
  (enabled=False), to wo kabhi dobara nahi bhejta. "Abhi bhejo" se
  manual send karne se one shot consume nahi hota — wo preview hai,
  jaise har repeat ke liye: last_sent_at stamp ho jata hai, par
  schedule enabled rehta hai aur loop apne time pe bhejta hai.
  Repeat change karne se time, message, last_sent aur pause state
  kabhi nahi badalte.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 items me se
  4 pehle se bane hue nikle — code me grep karke verify kiya, isliye
  wo dobara nahi banaye gaye (har ek ka substitute upar likha hai):
  (a) Gaming Bot — 🎲 Game Bot template (v1.1.16) pehle se gaming
  theme cover karta hai (keywords game/khelo + /dice), aur 🎲 Dice
  Bot bhi hai — Gaming Bot near-duplicate hota; substitute: Bhakti
  Bot. (b) Stats "Sabse zyada use hua keyword" — `top_keyword` /
  `top_keyword_text` pehle se hain (v1.1.24, wahi keyword_hits, wahi
  Stats screen + export); substitute: Pehla active din. (c) Owner
  Panel "Saare schedules" — `all_schedules_text` pehle se hai
  (v1.1.29, wahi bot + time + repeat + target + state shape);
  substitute: Saare AI models. (e) Schedule pause/resume toggle —
  `toggle_bot_schedule` (v1.1.23) + loop me paused skip +
  "Abhi bhejo" paused ko bhi bhejta hai + "⏸️ Paused" badge +
  duplicate flag copy karta hai + backfill True — sab pehle se hai;
  substitute: repeat "Ek baar". (d) `last_sent_at` genuinely naya
  tha (existing `last_sent` sirf date guard hai) aur brief ke mutabik
  banaya gaya. 18 purane template-count tests (`len(TEMPLATES) ==
  29`) aur 6 positional assertions (movie/tech/finance/horoscope/
  shopping/weather) + 4 picker-count tests ko 30 pe update kiya gaya
  — naya template add karne par ye har cycle me karna padta hai.
- **Tests:** 1167 tests, sab pass (do baar run karke verify kiya;
  baseline 1135 tha, +32 naye tests).

## v1.1.37 — Weather Bot template, per-bot feedbacks saaf karo, Stats aaj ka sabse active user, schedule send count, schedule target Sirf owner (2026-12-09)

Cycle 33 of the 30-min improvement loop.

- **🌤️ Weather Bot template (29th)** — New Bot picker me 29th
  template: fixed-reply bot, AI chat OFF — Shopping Bot (v1.1.36) ki
  shape pe. Welcome text, `/weather` command jo 5 fixed weather tips
  me se rotate karta hai (msg_count se, `/offer` ke pattern pe —
  pehli tip wahi hai jo welcome me likhi hai: halki baarish, chhata
  saath rakho), `/about`, aur keywords mausam / weather / baarish /
  garmi / thand with short Hinglish replies. Kisi aur template pe
  switch karne se weather_tips list clear ho jati hai (baaki rotation
  lists ki tarah).
- **🧹 Per-bot "Saare feedbacks saaf karo"** — Per-bot Feedbacks
  screen me naya button (sirf jab feedbacks hain): Confirm screen ke
  baad bot ke saare feedbacks delete ho jate hain AUR Stats ka
  Feedback count 0 ho jata hai — "N feedbacks saaf kar diye 🙂".
  Koi feedback nahi hai to polite "Pehle se koi feedback nahi hai 🙂";
  doosre bots ke feedbacks kabhi touch nahi hote. "Saare users saaf
  karo" (v1.1.19) ke exact Confirm pattern pe.
- **📊 Stats — Aaj ka sabse active user** — Stats screen + stats
  export me nayi line: "Aaj ka sabse active user: <name> (N msgs)"
  — naya field `daily_user_msgs` ({date IST, {user_id: count}}),
  `record_bot_message` me `user_msgs` wali jagah pe tick hota hai, to
  quiet-hours / banned-word / blocked / private-mode messages kabhi
  count nahi hote. Tie ho to sabse pehle message karne wala jeet ta
  hai (all-time "Sabse active user", v1.1.29, wala hi rule). Aaj koi
  message nahi aaya to "—". Stats reset karne se ye bhi zero ho jata
  hai. Backfill + export/import round-trip hai.
- **⏰ Schedule send count** — Har schedule ke paas `sent_count`
  (default 0) hai: 60s loop aur "Abhi bhejo" dono har successful send
  pe +1 karte hain. Schedules screen ki list me har schedule ke saath
  "×N baar" dikhta hai. Duplicate karne se copy ka count 0 se shuru
  hota hai. Backfill + export/import round-trip hai.
- **🔔 Schedule target "Sirf owner"** — Per-schedule target picker me
  4th option: "Sirf owner" — schedule ka message sirf bot ke owner ko
  jata hai, child bot ke apne DM se (60s loop aur "Abhi bhejo" dono
  `schedule_recipients` se, to dono kabhi disagree nahi kar sakte).
  Preview me "Sirf owner (1)", list me "🎯 Sirf owner". Duplicate
  target copy karta hai; naye schedules ab bhi "all" default karte
  hain; kharab/missing target ab bhi "users" pe backfill hota hai —
  v1.1.31 wala safety rule: pehle se bana schedule kabhi chup-chaap
  kisi nayi jagah post karna shuru nahi karta. Note:
  `maybe_send_user_message` owner ko refuse karta hai by design
  (v1.1.11), isliye owner target us helper se nahi, schedule loop
  wale direct child-client DM send se jata hai.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 items me se
  koi bhi pehle se bana hua nahi tha — code me grep karke verify kiya
  (koi Weather template nahi — sirf News template ke text me "Mausam:"
  word hai; "Saare users/keywords/banned words/custom commands saaf
  karo" hain par feedbacks saaf karo nahi; koi `daily_user_msgs`
  nahi; koi schedule `sent_count` nahi — sirf ek docstring me local
  variable ka zikr; koi "Sirf owner" target nahi — sirf "Ye sirf
  owner ke liye hai" owner-gate notice). Koi substitute nahi chahiye
  tha. 17 purane template-count tests (`len(TEMPLATES) == 28`) aur 5
  positional assertions (movie/tech/finance/horoscope/shopping) + 3
  picker-count tests ko 29 pe update kiya gaya — naya template add
  karne par ye har cycle me karna padta hai.
- **Tests:** 1135 tests, sab pass (do baar run karke verify kiya;
  baseline 1098 tha, +37 naye tests).

## v1.1.36 — Shopping Bot template, Stats lagatar active din, feedback ka jawab, Owner Panel saare AI keys, per-bot settings export (2026-12-09)

Cycle 32 of the 30-min improvement loop.

- **🛍️ Shopping Bot template (28th)** — New Bot picker me 28th
  template: fixed-reply bot, AI chat OFF — Finance Bot (v1.1.33) ki
  shape pe. Welcome text, `/offer` command jo 5 fixed offers me se
  rotate karta hai (msg_count se, `/joke` ke pattern pe — pehli offer
  wahi hai jo welcome me likhi hai: Kurta sirf ₹499), `/about`, aur
  keywords shopping / kharidari / offer / discount / price with short
  Hinglish replies. Kisi aur template pe switch karne se offers list
  clear ho jati hai (baaki rotation lists ki tarah).
- **📊 Stats — Lagatar active din** — Stats screen + stats export me
  nayi line: "Lagatar active din: N din" — `msg_history` se bane
  consecutive active din (aaj, ya kal se jab aaj abhi koi message
  nahi aaya). Sirf computed hai, koi naya field nahi. "Sabse zyada"
  (best day, v1.1.22) aur "Pichle 7 din (total)" sum se alag hai —
  ye consecutive din ginta hai, sabse bada din ya total nahi. IST
  midnight boundary ka dhyaan rakha gaya hai (UTC date nahi, IST
  date se ginta hai).
- **💬 Feedback ka jawab** — Per-bot Feedbacks screen me har feedback
  ke saath "💬 Jawab do" button: owner jawab likhta hai (max 300
  chars), preview + Confirm/Cancel, phir jawab us user ko child bot
  ke apne client se DM jata hai (per-user DM, v1.1.11 wala send path).
  Blocked user ko polite "blocked hai" notice, kuch nahi bheja jata;
  khaali jawab ignore hota hai, bahut lamba reject hota hai. Feedbacks
  list waise hi rehti hai.
- **🔑 Owner Panel → Saare AI keys** — Read-only overview: har child
  bot ek line — name + "✅ OpenRouter set (…XXXX)" (sirf last 4 chars)
  ya "❌ nahi hai". Bot name se sorted, cap 50 + "…aur N bots" line;
  "Saare keywords" / "Saare banned words" (v1.1.34/35) ke exact
  pattern pe. Full key kabhi dikhayi ya log nahi hoti; master ki keys
  kabhi read nahi hoti — sirf har bot ki apni `ai_keys`.
- **📤 Per-bot Settings export karo** — My Bots → bot detail me naya
  button: `{bot-name}-settings.txt` bhejta hai — welcome text +
  enabled, keywords (hit counts ke saath), custom commands, AI
  settings (enabled / model / lang / tone / length / creativity +
  har provider ki key status), cooldown, quiet hours, banned words,
  group toggles (AI in groups, mention-only, flood, private mode),
  about / help / rules texts, schedules (HH:MM + repeat + target).
  File hamesha bhejta hai, chahe sab defaults hon. Koi secret nahi —
  AI key sirf "Set / Not set" dikhti hai, kabhi value nahi.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 items me se
  koi bhi pehle se bana hua nahi tha — code me grep karke verify kiya
  (koi Shopping template / "offer" rotation nahi, koi "Lagatar" streak
  nahi, per-bot Feedbacks view (v1.1.33) aur uska export (v1.1.35)
  hain par "Jawab do" nahi, "Saare keywords/custom commands/banned
  words" overviews hain par "Saare AI keys" nahi, aur stats/keywords/
  commands/banned-words/feedbacks exports hain par settings export
  nahi). Koi substitute nahi chahiye tha. 16 purane template-count
  tests (`len(TEMPLATES) == 27`) aur 4 positional assertions
  (movie/tech/finance/horoscope) + 2 picker-count tests ko 28 pe
  update kiya gaya — naya template add karne par ye har cycle me
  karna padta hai.
- **Tests:** 1098 tests, sab pass (do baar run karke verify kiya;
  baseline 1065 tha, +33 naye tests).

## v1.1.35 — Owner Panel saare banned words, banned words export, Horoscope Bot template, Stats sabse shaant din, per-bot feedbacks export (2026-12-09)

Cycle 31 of the 30-min improvement loop.

- **🚫 Owner Panel → Saare banned words** — Read-only overview: har
  child bot ke banned words ek hi screen pe — bot name + word. Cap
  30 rows + "…aur N banned words" line; bot name, phir word se
  sorted. "Saare keywords" / "Saare custom commands" (v1.1.34) ke
  exact pattern pe; editing My Bots → Banned words me hi hoti hai.
- **📤 Banned words export karo** — Banned words screen me naya
  button: `{bot-name}-banned-words.txt` bhejta hai, ek word per line,
  sorted. Koi banned word nahi hai to polite message, koi file nahi.
  Keywords / custom-commands export (v1.1.32) ke exact pattern pe.
- **🔮 Horoscope Bot template (27th)** — New Bot picker me 27th
  template: fixed-reply bot, AI chat OFF — Finance Bot (v1.1.33) ki
  shape pe. Welcome text, `/horoscope` command (aaj ka rashifal +
  lucky number), `/about`, aur keywords rashi / horoscope / bhavishya
  / kismat / lucky with short Hinglish replies.
- **📊 Stats — Sabse shaant din** — Stats screen + stats export me
  nayi line: pichle 7 din ka sabse KAM-message wala din — "Sabse
  shaant din: 3 msgs (07 Dec)". Sirf `msg_history` se banta hai, koi
  naya field nahi. "Sabse zyada" (best day, v1.1.22) ka mirror image
  hai — lowest count vs highest — aur "Pichle 7 din (total)" sum aur
  "Pichle 7 din:" daily breakdown se bhi alag hai. Tie ho to sabse
  pehli date.
- **📤 Feedbacks export karo** — Per-bot Feedbacks screen me naya
  button: `{bot-name}-feedbacks.txt` bhejta hai, ek feedback per
  line — "name (time): text", newest first (screen wali order), par
  FULL text (screen 80 chars pe truncate karta hai). Koi feedback
  nahi hai to polite message, koi file nahi.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 me se 3
  item pehle se bane hue the — Study Bot template (v1.1.13,
  `TEMPLATES["study"]`: "📚 Study Bot", `/tip`, keywords padhai /
  study / motivation / exam / timetable — brief ka exact spec);
  Stats busiest day (v1.1.22, `best_msg_day` + "Sabse zyada" line —
  brief wala "Sabse active din: date (N msgs)" shape pehle se Stats
  screen aur export dono me); aur per-bot users export (v1.1.13,
  "📤 Users export karo" / `buserexp:` → `{name}-users.txt`, "name —
  id" per line, cap 200). Inki jagah Horoscope Bot template, sabse
  shaant din aur feedbacks export banaye gaye (upar). 15 purane
  template-count tests (`len(TEMPLATES) == 26`) aur 3 positional
  assertions (movie/tech/finance) ko 27 pe update kiya gaya — naya
  template add karne par ye har cycle me karna padta hai.
- **Tests:** 1065 tests, sab pass (do baar run karke verify kiya;
  baseline 1042 tha, +23 naye tests).

## v1.1.34 — Schedule repeat Yearly, saare banned words saaf karo, saare custom commands saaf karo, Owner Panel saare keywords + saare custom commands, /rules reserved (2026-12-09)

Cycle 30 of the 30-min improvement loop.

- **⏰ Schedule repeat "Yearly"** — Repeat picker me paanchva
  option: saal me ek baar, sirf 1 January (IST) ko — Monthly ka
  saal-bhar wala analogue (Monthly sirf mahine ki 1 tareekh ko
  bhejta hai, Yearly sirf 1 January ko). `next_schedule_run` ka
  lookahead 32 din se 366 din hua, to "Agli baar" preview agle
  1 January tak pahunch jata hai. Send-once-a-day guard waise hi
  kaam karta hai — 1 January ko ek hi baar bhejega. Koi naya field
  nahi; purane schedules waise hi chalte hain.
- **🧹 Saare banned words saaf karo** — Banned words screen me naya
  button (sirf jab words hon): Confirm screen poochta hai, phir us
  bot ke SAARE banned words delete ho jate hain — doosre bots ke
  words ko kuch nahi hota. Keywords saaf karne (v1.1.31) aur
  schedules hatane (v1.1.33) ke exact pattern pe. Cancel wapas
  Banned words screen pe le jata hai.
- **🧹 Saare custom commands saaf karo** — Custom commands screen
  me naya button (sirf jab commands hon): Confirm screen poochta
  hai, phir us bot ke SAARE custom commands delete ho jate hain —
  template ke commands (jaise `/tip`, `/start`) waise hi rahenge,
  aur doosre bots ko kuch nahi hoga. Wahi Confirm/Cancel pattern.
- **🔑 Owner Panel → Saare keywords** — Read-only overview: har
  child bot ke keywords ek hi screen pe — bot name + `keyword →
  reply` preview (reply 40 chars tak). Cap 30 rows + "…aur N
  keywords" line; bot name, phir keyword se sorted. "Saare
  schedules" (v1.1.29) ke exact pattern pe; editing My Bots →
  Keywords me hi hoti hai.
- **📝 Owner Panel → Saare custom commands** — Read-only overview:
  har child bot ke custom commands ek hi screen pe — bot name +
  `/cmd → reply` preview (40 chars tak). Cap 30 rows + "…aur N
  commands" line. Sirf owner-added custom commands dikhte hain —
  template commands nahi. Wahi pattern.
- **🔒 /rules ab reserved hai** — Chhota hardening fix: `/rules`
  pehle se har child bot pe chalta tha (custom rules text, warna
  default group rules — v1.1.14) aur menu me bhi tha, lekin
  reserved list me nahi tha, to owner ek custom `/rules` bana
  sakta tha jo kabhi fire hi nahi hota (built-in pehle chalta
  hai). Ab `/rules` reserved hai — `/time` (v1.1.33) ki tarah.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 me se 3
  item pehle se bane hue the — Music Bot template (v1.1.15,
  `TEMPLATES["music"]`: "🎵 Music Bot", `/song` command, keywords
  `gaana`/`music`/`song`); child-bot `/rules` (v1.1.14, custom text
  + default rules, DM + group, menu me pehle se — sirf reserved
  list me kami thi, upar fix kiya); aur Stats last-7-days daily
  breakdown (v1.1.20, "Pichle 7 din:" block — ek line per din,
  "Is hafte" aur "Pichle 7 din (total)" dono se alag). Inki jagah
  Yearly repeat, banned-words clear-all aur Owner Panel custom
  commands overview banaye gaye (upar).

## v1.1.33 — Finance Bot template, Stats pichle 7 din total, per-bot feedbacks, saare schedules hatao, child-bot /time (2026-12-09)

Cycle 29 of the 30-min improvement loop.

- **💰 Finance Bot template** — New Bot picker me chhabbisvaan
  template: paise bachane aur budget wale tips wala bot (Hinglish).
  Welcome text, `/tip` (money-saving tip), `/about`, `/help` aur
  keywords `paise`, `bachat`, `budget`, `kharcha` — baaki 25
  templates ke exact pattern pe. Koi rotation list nahi, to
  `apply_template` me koi naya clear rule nahi chahiye.
- **📊 Stats — Pichle 7 din (total)** — Stats screen aur stats
  export file me nayi line: `msg_history` ke aakhri 7 din ka sum.
  Ye "Is hafte" se alag hai — "Is hafte" Monday–Sunday calendar
  week ka counter hai, ye rolling 7-din ka total hai. Koi naya
  field nahi — purane bots 0 padhte hain.
- **💬 Per-bot Feedbacks dekho** — My Bots → bot detail me naya
  button: us bot ke apne feedbacks, newest first, cap 10 (user
  name + time + text). Read-only. (Owner Panel ka "All feedbacks"
  screen — sab bots ke feedbacks, newest first — v1.1.15 se pehle
  se maujood hai, isliye brief ka wo item duplicate nikla aur
  ye per-bot view uski jagah banaya gaya.)
- **🗑️ Saare schedules hatao** — Schedules screen me naya button
  (sirf jab schedules hon): Confirm screen poochta hai, phir us
  bot ke SAARE schedules delete ho jate hain — doosre bots ke
  schedules ko kuch nahi hota. Confirm/Cancel dono hain; Cancel
  wapas Schedules screen pe le jata hai.
- **🕐 Child-bot /time** — Har child bot `/time` pe current IST
  date + time batata hai (`📅 09 Dec 2026` / `🕐 05:52 PM IST`),
  DM aur group dono me. `/id` ki tarah ye counted command nahi
  hai (sirf msg_count badhta hai), custom command `/time` ko
  shadow nahi kar sakta (reserved), aur Telegram commands menu
  me bhi dikhta hai (menu sync list me jud gaya).
- **Is cycle me kya pehle se maujood mila:** brief ke 5 me se 1
  item pehle se bana hua tha — Owner Panel → "💬 Feedbacks"
  screen (v1.1.15, `panel_feedbacks`): sab bots ke feedbacks,
  newest first, cap 20, har line me bot name + user name +
  feedback text — isliye uska duplicate nahi banaya gaya;
  uski jagah per-bot feedbacks view banaya gaya (upar).

## v1.1.32 — /motivate rotation, schedule list sorted by time, keywords export, custom-commands export, Stats total keyword replies (2026-12-09)

Cycle 28 of the 30-min improvement loop.

- **💪 /motivate rotation** — Motivation template pehle se tha, lekin
  uska `/motivate` ek hi fixed text tha. Ab `/motivate` 5 fixed
  motivational lines me se ek dikhata hai — har /motivate pe agli
  line (message count se rotate, Movie Bot ke /movie aur Tech Bot ke
  /tech ki tarah). Naye Motivation Bot ko `motivation_lines` list
  milti hai; doosra template lagane pe list clear ho jati hai, to
  /motivate galat bot pe kabhi rotate nahi karta. Purane bots ke
  liye backfill `[]` hota hai (unka fixed /motivate text waise hi
  chalta hai); export/import me round-trip karta hai.
- **⏰ Schedule list time ke hisaab se sorted** — Schedules screen
  ab sabse pehle time pe dikhata hai (09:30, 12:00, 18:00 — add karne
  ke order pe nahi). Text list aur uske neeche wale buttons ek hi
  order share karte hain, aur har button abhi bhi usi schedule ko
  point karta hai (callback me stored index rehta hai — Pause,
  Abhi bhejo, Edit, Copy, Repeat, Target sab waise hi kaam karte
  hain). Galat time wala schedule list me sabse aakhir me aata hai.
  Owner Panel ka "Saare schedules" overview bhi time, phir bot name
  se sorted hai.
- **📤 Keywords export karo** — Keywords screen me naya button:
  bot ke saare keywords `.txt` file ke roop me bhejta hai — ek line
  per keyword, `keyword → reply` (alphabetical order, Keywords
  screen jaisa hi; multi-reply keyword ki replies ` | ` se judi
  hoti hain). Koi keyword pehle se na ho to polite "Pehle se koi
  keyword nahi hai 🙂" milta hai aur koi file nahi bhejta.
- **📤 Commands export karo** — Custom commands screen me naya
  button: bot ke saare custom commands `.txt` file ke roop me bhejta
  hai — ek line per command, `/cmd → reply` (alphabetical order).
  Koi custom command pehle se na ho to polite "Abhi koi custom
  command nahi hai 🙂" milta hai aur koi file nahi bhejta.
- **📊 Stats — Total keyword replies** — Stats screen aur stats
  export file me nayi line: "Keyword replies: N" — `keyword_hits`
  ka sum (har keyword kitni baar chala). "Top keyword" sirf sabse
  busy keyword batata tha; ye total batata hai. Koi naya field nahi
  — purane bots 0 padhte hain.
- **Is cycle me kya pehle se maujood mila:** brief ke 5 me se 3 items
  pehle se bane hue the — Motivation template (fixed /motivate ke
  saath), "Weekend" schedule repeat (picker + loop + next-run) aur
  About text editor (My Bots → About + `/about` + /start About
  button) — isliye inke duplicate nahi banaye gaye. "AI Hindi only"
  toggle bhi duplicate nikla: v1.1.7 ka AI language picker pehle se
  Hindi deta hai jo system prompt me Hindi instruction jodta hai
  (tone + custom prompt ke saath) — doosra toggle do controls ek hi
  kaam ke liye ban jata, isliye nahi banaya. Backup list ka "Stats
  top command" bhi pehle se maujood tha (`cmd_counts` + Stats
  "Top commands").

## v1.1.31 — Tech Bot template, schedule repeat "Monthly", Stats new users this week, schedule target picker, per-bot clear-all keywords (2026-12-09)

Cycle 27 of the 30-min improvement loop.

- **💻 New template: Tech Bot** — New Bot picker me pachchisvaan
  template. Tech tips wala welcome, keywords (`tech`, `computer`,
  `mobile`, `laptop` — har ek pe chhoti Hinglish reply) aur `/tech`
  command jo 5 fixed tech tips me se ek dikhata hai — har /tech pe
  agli tip (message count se rotate, Movie Bot ke /movie ki tarah).
  AI chat OFF rehta hai — ye template Movie/Cricket/Travel/Birthday/
  Health/Riddle/Story/Recipe/Fact/Quote/Joke/Shayari/Study/Music/Game/
  News/Dice/Poll template ki tarah fixed replies se chalta hai.
  Doosra template lagane pe tech tips clear ho jate hain, to /tech
  galat bot pe kabhi nahi chalta. Purane bots ke liye backfill `[]`
  hota hai; export/import me round-trip karta hai.
- **⏰ Schedule repeat "Monthly"** — Repeat picker me chaautha option:
  Monthly schedule sirf mahine ki 1 tareekh ko bhejta hai (IST).
  60s loop usi din bhejta hai, send-once/day guard waise hi kaam
  karta hai (1st ko dobara nahi bhejta), paused schedule abhi bhi
  skip hota hai. Next-run preview Monthly bhi samajhta hai — 1st
  nikal chuka ho to agle mahine ki 1st dikhata hai, 1st ko time se
  pehle ho to aaj ki 1st. List me "Monthly" dikhta hai. Backfill
  "daily" waise hi hai; export/import me round-trip karta hai.
- **📅 Stats — Is hafte naye users** — Stats screen aur stats export
  file me nayi line: "Is hafte naye users: N" — `new_users_history`
  (pichle 7 din ke date → count) ka sum. Ye count usi first-sighting
  point pe tick hota hai jahan `daily_new_users` tick hota hai, to
  quiet-hours / banned-word / blocked / private-mode pehli messages
  kabhi count nahi hote. History kabhi invent nahi hoti (`{}` backfill),
  sirf aakhri 7 dates rakhi jati hain. Stats reset isko clear NAHI
  karta (`msg_history` wali precedent, v1.1.20).
- **📣 Schedule target picker** — Har schedule ke paas ab ek target
  hota hai: All (default — bot ke users + tracked groups), Users only
  (sirf bot ke users), Groups only (sirf tracked groups, `bot["groups"]`).
  Picker Schedule list me har schedule ke neeche hota hai. 60s loop
  aur "Abhi bhejo" dono ek hi shared helper (`schedule_recipients`)
  se recipients nikalte hain, to dono raaste kabhi alag nahi ho sakte.
  List me har schedule ke neeche "🎯 All: N recipients" dikhta hai
  aur "Abhi bhejo" preview me bhi target + count dikhta hai.
  Schedule duplicate target bhi copy karta hai; naye schedules ka
  target "all" hota hai; purane schedules "users" backfill hote hain
  (v1.1.31 se pehle schedules sirf users ko jate the — backfill wahi
  behaviour rakhta hai, groups me achanak bhejna shuru nahi karta).
- **🧹 Saare keywords saaf karo** — Keywords screen me naya button:
  pehle Confirm/Cancel screen dikhta hai (kitne keywords hain, ye
  bhi batata hai), Haan dabane par saare keywords AUR unke hit
  counts (`keyword_hits`) ek saath saaf ho jate hain — "N keywords
  saaf kar diye 🙂" dikhta hai. Koi keyword pehle se na ho to polite
  "Pehle se koi keyword nahi hai 🙂" milta hai aur kuch saaf nahi
  hota. Stats, commands aur users waise hi rehte hain.

## v1.1.30 — Movie Bot template, per-bot user block (pinned), Stats busiest weekday, schedule duplicate, schedule next-run preview (2026-12-09)

Cycle 26 of the 30-min improvement loop.

- **🎬 New template: Movie Bot** — New Bot picker me chaubeesvaan
  template. Filmy facts/recommendations wala welcome, keywords
  (`movie`, `film`, `cinema` — har ek pe chhoti Hinglish reply) aur
  `/movie` command jo 5 fixed movie facts/recommendations me se ek
  dikhata hai — har /movie pe agli baat (message count se rotate,
  Cricket Bot ke /cricket ki tarah). AI chat OFF rehta hai — ye
  template Cricket/Travel/Birthday/Health/Riddle/Story/Recipe/Fact/
  Quote/Joke/Shayari/Study/Music/Game/News/Dice/Poll template ki
  tarah fixed replies se chalta hai. Doosra template lagane pe movie
  facts clear ho jate hain, to /movie galat bot pe kabhi nahi chalta.
  Purane bots ke liye backfill `[]` hota hai; export/import me
  round-trip karta hai.
- **🚫 Per-bot user block (pinned, koi naya field nahi)** — Cycle 26
  ke brief me block feature dobara manga gaya tha, par ye v1.1.10 se
  pehle se live hai (`blocked_ids` + My Bots → Users → user detail
  me Block/Unblock toggle button + blocked user ko sirf ek polite
  notice) — doosra `blocked_users` list banane se duplicate storage
  hota, isliye kuch naya add nahi kiya. Is cycle me usi existing
  implementation ko regression tests se pin kiya gaya hai: detail
  view Block/Unblock label toggle, owner ko kabhi block nahi kar
  sakte, block sirf usi child bot pe lagta hai (doosre bot aur
  master/Owner Panel pe koi asar nahi), aur damaged `blocked_ids`
  repair ho jati hai.
- **📊 Stats — Sabse busy din** — Stats screen aur stats export
  file me nayi line: "Sabse busy din: Monday (N msgs)" — 7 weekday
  buckets (Mon–Sun, IST) jo har counted message pe tick hote hain,
  bilkul `hour_counts` ki tarah (quiet-hours / banned-word / blocked
  messages kabhi count nahi hote). Tie ho to hafte ka pehla din
  jeetta hai; abhi koi message na ho to "—" dikhta hai. Stats reset
  karne pe buckets bhi zero ho jate hain; damaged value `[0]*7` se
  repair hoti hai.
- **📋 Schedule duplicate** — My Bots → Schedule list me har
  schedule ke paas ab "📋 Copy karo" button hai: wahi HH:MM, repeat,
  message aur pause state ek nayi entry ban jati hai (nayi id,
  `last_sent` khaali — copy aaj se hi sendable hai). Copy edit
  (message/time/repeat) aur "Abhi bhejo" se bhej bhi sakti hai,
  jaise koi bhi schedule. Cap 3 hai — teeno bhare hon to polite
  error milta hai ("pehle ek schedule hatao 🙂") aur kuch copy nahi
  hota.
- **⏰ Schedule "next run" preview** — Schedule list me har schedule
  ke neeche ab "Agli baar: Monday 09:30" dikhta hai — uske HH:MM +
  repeat (Daily / Weekdays / Weekend) se agla occurrence IST me
  nikala jata hai. Aaj ka time nikal chuka ho to kal, Weekdays wala
  weekend skip karta hai, Weekend wala Mon–Fri skip karta hai.
  Paused schedule pe time ki jagah "⏸️ paused" dikhta hai; time
  invalid ho to "Agli baar: —".

## v1.1.29 — Cricket Bot template, AI key delete (Confirm), custom command reply edit, Stats AI success + most active user, Owner Panel all-schedules overview (2026-12-09)

Cycle 25 of the 30-min improvement loop.

- **🏏 New template: Cricket Bot** — New Bot picker me teeesvaan
  template. Cricket facts/tips wala welcome, keywords (`cricket`,
  `score`, `match`, `khel` — har ek pe chhoti Hinglish reply) aur
  `/cricket` command jo 5 fixed cricket facts/tips me se ek dikhata
  hai — har /cricket pe agla fact (message count se rotate, Travel
  Bot ke /trip ki tarah). AI chat OFF rehta hai — ye template
  Travel/Birthday/Health/Riddle/Story/Recipe/Fact/Quote/Joke/
  Shayari/Study/Music/Game/News/Dice/Poll template ki tarah fixed
  replies se chalta hai. Doosra template lagane pe cricket facts
  clear ho jate hain, to /cricket galat bot pe kabhi nahi chalta.
  Purane bots ke liye backfill `[]` hota hai; export/import me
  round-trip karta hai.
- **🗑️ Per-bot AI key delete (Confirm ke saath)** — My Bots → bot
  detail → AI Key screen me "🗑️ Key hatao" button: pehle Confirm/
  Cancel screen dikhta hai, Haan dabane par hi key hat-ti hai —
  Cancel par key aur AI chat dono waise hi rehte hain. Key hat-te
  hi bot ki AI chat OFF ho jati hai (bina key ke AI ka koi matlab
  nahi, aur master ki key kabhi child bot me nahi lagti); manage
  screen ki status line "Not set" dikhane lagti hai. Koi key set
  nahi hai to button "Pehle se koi key nahi hai 🙂" dikhata hai aur
  kuch nahi karta. Poori key kabhi dikhayi ya log nahi hoti —
  sirf aakhri 4 characters, jaise pehle.
- **✏️ Custom command reply edit** — My Bots → Commands me har
  custom command ke paas ab ✏️ button hai: "Reply badlo" flow me
  nayi reply (≤300 chars, khaali reject) bhejo — sirf reply
  badalti hai, command ka naam aur reserved status waise hi rehte
  hain, to child bot nayi reply serve karta hai aur command /help
  me dikhta hi rehta hai. Keyword reply edit (v1.1.21) wahi
  pattern hai.
- **📊 Stats — AI success rate + sabse active user** — Stats
  screen aur stats export file me do nayi computed lines, koi naya
  stored field nahi: "AI success: N%" (`ai_replies / (ai_replies +
  ai_errors)`, round; dono 0 hon to "—") aur "Sabse active user:
  <naam> (N msgs)" (`user_msgs` ka top entry; tie me pehle add
  hua user; khaali ho to "—"). Export/import round-trip bilkul
  waise hi hai.
- **⏰ Owner Panel → Saare schedules** — Owner Panel me naya
  button: read-only screen jo har child bot ke schedules dikhati
  hai — bot ka display name, time (HH:MM), repeat label, ▶️
  Active / ⏸️ Paused, message 40 chars tak. Cap 30 rows + "…aur N
  schedules" line; kahin koi schedule nahi ho to empty state.
  Back only — is screen se edit nahi hota (editing My Bots →
  Schedule me hi rehti hai).

## v1.1.28 — Travel Bot template, hour-bucket merge, schedule time edit, per-bot groups list, Owner Panel Bots health check (2026-12-09)

Cycle 24 of the 30-min improvement loop.

- **✈️ New template: Travel Bot** — New Bot picker me baaisvaan
  template. Trip ki tips wala welcome, keywords (`travel`, `trip`,
  `ghumo`, `yatra` — har ek pe chhoti Hinglish reply) aur `/trip`
  command jo 5 fixed travel tips me se ek dikhata hai — har /trip
  pe agli tip (message count se rotate, Birthday Bot ke /birthday
  ki tarah). AI chat OFF rehta hai — ye template Birthday/Health/
  Riddle/Story/Recipe/Fact/Quote/Joke/Shayari/Study/Music/Game/
  News/Dice/Poll template ki tarah fixed replies se chalta hai.
  Doosra template lagane pe travel tips clear ho jate hain, to
  /trip galat bot pe kabhi nahi chalta. Purane bots ke liye
  backfill `[]` hota hai; export/import me round-trip karta hai.
- **🔧 Hour buckets merge — ek hi field** — v1.1.17 ke
  `hour_counts` ("Sabse active hour") aur v1.1.27 ke `hour_msgs`
  ("Peak hour") dono wahi hours, wahi counting point pe gin rahe
  the — cycle 23 ne ise merge candidate kaha tha. Ab sirf
  `hour_counts` hai: dono Stats lines aur export usi ko padhte
  hain, to dono lines kabhi disagree nahi kar sakti. Purane bot
  files me bacha `hour_msgs` load hote hi element-wise max se
  `hour_counts` me mil jata hai (koi counted message nahi khota)
  aur phir field hat jata hai; kharab `hour_msgs` bas hat jata
  hai. Export/import me `hour_counts` round-trip karta hai.
  DELIBERATE CHANGE: Reset stats ab `hour_counts` ko bhi 0 kar
  deta hai (pehle nahi karta tha) — ek hi canonical field hai, to
  reset dono hour lines ko ek saath saaf karta hai.
- **⏰ Schedule time edit** — My Bots → Schedule me har schedule
  ke paas ab "⏰ Time badlo" button hai. Naya time HH:MM format me
  likho (wahi strict validation jo add flow me hai — "9:30",
  "25:00", "09:60" reject hote hain, polite message ke saath).
  Sirf time badalta hai — message, last_sent, enabled aur repeat
  waise hi rehte hain, to send-once-a-day guard (last_sent)
  jaisa-ka-taisa rehta hai. Galat time pe retry ka mauka milta
  hai; save hote hi list dobara dikhti hai.
- **👥 Per-bot groups list** — My Bots → Groups: read-only screen
  jo bot ke tracked groups dikhati hai (v1.1.27 se har counted
  group message pe record hote hain) — count + har group id,
  newest-first order me, khaali ho to "Abhi koi group nahi hai 🙂".
  Back only — koi network call nahi, koi naya stored field nahi.
- **🏥 Owner Panel → Bots health check** — Owner Panel me naya
  button: har child bot ki ek line — 🟢 ON / 🔴 OFF, users count,
  messages count, last-message time (ya "—"). Sirf stored state
  padhta hai — koi network call nahi, kuch start/stop nahi hota.
  All Bots overview ki tarah 50 bots tak + "…aur N bots" line.

## v1.1.27 — Birthday Bot template, Stats peak hour, per-bot broadcast DM/Groups targets, Owner Panel Sab bots On/Off, {date} {time} placeholders (2026-12-09)

Cycle 23 of the 30-min improvement loop.

- **🎂 New template: Birthday Bot** — New Bot picker me ikkeesvaan
  template. Janmdin ki shubhkamnayein wala welcome, keywords
  (`birthday`, `janmdin` — har ek pe chhoti Hinglish reply) aur
  `/birthday` command jo 5 fixed birthday wishes me se ek dikhata
  hai — har /birthday pe agli wish (message count se rotate, Health
  Bot ke /workout ki tarah). AI chat OFF rehta hai — ye template
  Health/Riddle/Story/Recipe/Fact/Quote/Joke/Shayari/Study/Music/
  Game/News/Dice/Poll template ki tarah fixed replies se chalta hai.
  Doosra template lagane pe birthday wishes clear ho jate hain, to
  /birthday galat bot pe kabhi nahi chalta. Purane bots ke liye
  backfill `[]` hota hai; export/import me round-trip karta hai.
- **🕐 Stats — peak hour** — Stats screen pe nayi line "Peak hour:
  HH:00–HH+1:00 (N msgs)": din ka sabse active IST hour, us hour
  ke message count ke saath. Har counted message apne IST hour
  bucket me gina jata hai — wahi point jahan msg_count badhta hai,
  to quiet-hours, banned-word, blocked aur private-mode messages
  kabhi nahi gine jate. Ties pe pehle wala hour jeetta hai; koi
  message na ho to line dikhti hi nahi. Ye line stats export file
  me bhi aati hai, aur Reset stats buckets ko 0 kar deta hai.
  Purane bots ke liye backfill `[0] * 24` hota hai; export/import
  me round-trip karta hai. (v1.1.17 ke "Sabse active hour" se alag
  field hai — usme count nahi dikhta tha.)
- **📣 Per-bot broadcast target: DM only / Groups only** — My Bots →
  Broadcast ka target picker ab 4 choices deta hai: All users,
  Active users (last 7 days), DM only aur Groups only. DM only
  sirf known users (positive ids) ko bhejta hai; Groups only sirf
  un group chats ko jahan bot ko add kiya gaya hai — group chat
  ids ab har counted group message pe record hote hain (user list
  se alag, kyunki group ids negative hote hain). Preview me target
  label + sahi count ("2 users" / "2 groups") dikhta hai, aur
  per-bot broadcast history me target label bhi record hota hai
  ("DM only: 2 users"). Purane bots ke liye groups backfill `[]`
  hota hai; export/import me round-trip karta hai.
- **🔀 Owner Panel → Sab bots On / Sab bots Off** — Owner Panel me
  "Restart all bots" ke paas do naye buttons: "🟢 Sab bots On" aur
  "🔴 Sab bots Off". Sirf wahi bots badalte hain jo doosri state me
  hain — pehle se ON bots restart nahi hote, pehle se OFF bots ko
  chhooa nahi jata. Har change wahi per-bot start/stop path use
  karta hai jo single toggle use karta hai, aur master bot ko kabhi
  nahi chhoota. Result message batata hai kitne bots badle
  ("2 bots On kar diye ✅") ya "koi bot Off nahi tha 🙂" jab kuch
  karne ko na ho; fail hone pe count bhi dikhta hai.
- **🗓️ {date} aur {time} placeholders (IST)** — Keyword replies,
  welcome text aur group-welcome text me ab `{name}` ke saath
  `{date}` (jaise "09 Dec 2026") aur `{time}` (jaise "02:51 PM")
  bhi likh sakte ho — IST date/time, ek hi shared helper se bhare
  jate hain, to teeno jagah ek jaisa behave karte hain. Naam na
  mile to "dost" aata hai, aur `{xyz}` jaise unknown placeholders
  jaise-ke-taise rehte hain. Add-keyword, welcome editor aur
  group-welcome editor screens pe inki hint bhi hai.

## v1.1.26 — Health Bot template, commands menu sync, keyword {name} placeholder, Owner Panel recent AI errors, Stats DM/group split (2026-12-09)

Cycle 22 of the 30-min improvement loop.

- **🏋️ New template: Health Bot** — New Bot picker me beesvaan
  template. Sehat aur fitness tips wala welcome, keywords (`sehat`,
  `health`, `exercise`, `yoga` — har ek pe chhoti Hinglish reply)
  aur `/workout` command jo 5 fixed health tips me se ek dikhata
  hai — har /workout pe agli tip (message count se rotate, Riddle
  Bot ke /riddle ki tarah). AI chat OFF rehta hai — ye template
  Riddle/Story/Recipe/Fact/Quote/Joke/Shayari/Study/Music/Game/News/
  Dice/Poll template ki tarah fixed replies se chalta hai. Doosra
  template lagane pe health tips clear ho jate hain, to /workout
  galat bot pe kabhi nahi chalta. Purane bots ke liye backfill `[]`
  hota hai; export/import me round-trip karta hai.
- **📋 Child-bot commands menu sync** — My Bots → bot detail me
  "Commands menu sync karo" button: bot ke apne live client se
  Telegram ka commands menu set karta hai — /start, /help, /about,
  /feedback, /rules, /id plus bot ke template aur custom commands
  (description ke liye reply ki pehli line, max 32 chars). Success
  pe "Menu sync ho gaya ✅", fail hone pe asli Telegram error
  dikhta hai; OFF bot pe "pehle On karo" milta hai. Best-effort hai
  — kabhi crash nahi karta, aur bot ki config, stats ya keys ko
  nahi chhoota.
- **👋 Keyword replies me {name} placeholder** — Keyword reply me
  `{name}` likho to bot sender ka first name daal kar jawab dega
  ("Hiee {name}! 🙂" → "Hiee Rahul! 🙂"). Single aur multi-reply
  (" // " wale) dono me kaam karta hai; naam na mile to "dost"
  aata hai. `{name}` ke bina wale replies bilkul waise hi rehte
  hain, aur `{xyz}` jaise unknown placeholders jaise-ke-taise
  rehte hain. Add-keyword screen pe iski ek-line hint bhi hai.
- **⚠️ Owner Panel → Recent AI errors** — Owner Panel me naya
  read-only screen: pichle 5 failed child-bot AI-chat calls,
  newest first — IST time, bot ka naam aur chhoti error (max 80
  chars). Error tabhi record hota hai jab AI call sach me fail
  hoti hai (wahi point jahan AI errors gine jate hain); success,
  no-key aur fallback paths kabhi record nahi hote. Poori error
  kabhi store ya log nahi hoti, aur keys kabhi isme nahi aati.
  Khaali hone pe "Abhi koi AI error nahi hai 🙂" dikhta hai.
  Purane stores ke liye backfill `[]` hota hai; export/import me
  round-trip karta hai.
- **📊 Stats — DM vs group split** — Stats screen pe nayi line
  "DM: N • Group: N": har counted message DM hai ya group, wahi
  point pe gina jata hai jahan msg_count badhta hai — quiet-hours,
  banned-word, blocked aur private-mode messages kabhi nahi gine
  jate. Ye line stats export file me bhi aati hai, aur Reset stats
  dono ko 0 kar deta hai. Purane bots ke liye backfill 0 hota hai;
  export/import me round-trip karta hai.

## v1.1.25 — Riddle Bot template, Stats AI errors, schedule repeat picker, schedule message edit, child-bot typing indicator (2026-12-09)

Cycle 21 of the 30-min improvement loop.

- **🧩 New template: Riddle Bot** — New Bot picker me unneesvaan
  template. Paheliyan sunane wala welcome, keywords (`riddle`,
  `paheli`, `dimagi` — har ek pe chhoti Hinglish reply) aur `/riddle`
  command jo 5 fixed paheliyon me se ek dikhata hai — har /riddle pe
  agli paheli (message count se rotate, Story Bot ke /story ki
  tarah). AI chat OFF rehta hai — ye template Story/Recipe/Fact/
  Quote/Joke/Shayari/Study/Music/Game/News/Dice/Poll template ki
  tarah fixed replies se chalta hai. Doosra template lagane pe
  riddles clear ho jate hain, to /riddle galat bot pe kabhi nahi
  chalta. Purane bots ke liye backfill `[]` hota hai; export/import
  me round-trip karta hai.
- **📊 Stats — AI errors** — Stats screen pe nayi line
  "AI errors: N": sirf tab gina jata hai jab child bot ki AI-chat
  call sach me fail hoti hai aur fallback reply bheja jata hai.
  Keywords, commands, AI-off fallback, no-key path aur successful
  AI replies kabhi nahi gine jate. Ye line stats export file me bhi
  aati hai, aur Reset stats ise 0 kar deta hai. Purane bots ke liye
  backfill 0 hota hai; export/import me round-trip karta hai.
- **⏰ Schedule repeat picker** — My Bots → Schedule me har schedule
  ke saath ab Daily / Weekdays / Weekend picker hai (current choice
  pe ✅): "Weekdays" wala schedule sirf Mon–Fri (IST) bhejta hai,
  "Weekend" wala sirf Sat–Sun, "Daily" roz — jo pehle ka default
  tha. Send-once-per-day logic waisa hi hai; paused schedules ab bhi
  skip hote hain, aur "Abhi bhejo" repeat ko ignore karta hai (jaise
  wo enabled/last_sent ko ignore karta hai). Naye schedules Daily se
  shuru hote hain; purane schedules ke liye backfill `daily` hota
  hai; export/import me round-trip karta hai.
- **✏️ Schedule message edit** — My Bots → Schedule me har schedule
  ke saath ab "✏️ Message badlo" button hai: naya message ≤ 300
  chars (khaali ya bahut lamba reject hota hai — wahi validation jo
  schedule add me hai). Sirf message text badalta hai — time,
  last_sent, enabled aur repeat waise hi rehte hain. Save karne pe
  list dobara render hoti hai.
- **💬 Child-bot typing indicator** — Child bot ab AI-chat reply se
  pehle "typing..." dikhata hai (DM aur group AI-chat paths dono
  me): user ko dikhta hai ki bot jawab likh raha hai. Keywords,
  custom commands, AI-off fallback aur error-fallback replies pe
  typing nahi aata. Typing best-effort hai — fail ho jaye to bhi
  reply kabhi nahi rukta.

## v1.1.24 — Story Bot template, Stats messages this month, schedule "Abhi bhejo", owner broadcast templates, Stats top keyword (2026-12-09)

Cycle 20 of the 30-min improvement loop.

- **📜 New template: Story Bot** — New Bot picker me athaarahvaan
  template. Chhoti kahaniyan sunane wala welcome, keywords (`story`,
  `kahani` — har ek pe chhoti Hinglish reply) aur `/story` command
  jo 5 fixed stories me se ek dikhata hai — har /story pe agli
  kahani (message count se rotate, Recipe Bot ke /recipe ki tarah).
  AI chat OFF rehta hai — ye template Recipe/Fact/Quote/Joke/
  Shayari/Study/Music/Game/News/Dice/Poll template ki tarah fixed
  replies se chalta hai. Doosra template lagane pe stories clear ho
  jate hain, to /story galat bot pe kabhi nahi chalta. Purane bots
  ke liye backfill `[]` hota hai; export/import me round-trip karta
  hai.
- **📅 Stats — messages this month** — Stats screen pe nayi lines
  "Is mahine: N msgs" aur "Pichle mahine: N msgs" (IST month):
  har counted message `monthly_msgs` ({YYYY-MM, count}) me gina
  jata hai — usi point pe jahan `msg_count` gina jata hai, to
  quiet-hours / banned-word / blocked messages kabhi nahi gine
  jate. Naye mahine ke pehle message pe purana count
  `prev_month_msgs` me save ho jata hai aur naya mahina 1 se shuru
  hota hai. Reset stats monthly counts ko nahi chhoota (daily_msgs
  wali precedent). Dono lines stats export file me bhi aati hain.
  Purane bots ke liye backfill 0 hota hai; export/import me
  round-trip karta hai.
- **⏰ Schedule "Abhi bhejo"** — My Bots → Schedule me har schedule
  ke saath ab "📤 Abhi bhejo" button bhi hai: tap karne pe preview
  dikhta hai (schedule ka message + kitne users ko jayega), phir
  Confirm karne pe message abhi us bot ke known users ko bhej diya
  jata hai ("N users ko bhej diya ✅"). Paused schedule bhi manually
  bheja ja sakta hai — preview me ye saaf likha hota hai — aur
  manual send schedule ki next due time ya `last_sent` (send-once-
  per-day record) ko nahi chhoota, to 60-second loop use apne usual
  time pe phir bhi bhejega. Bot OFF ho to kuch nahi bhejta.
- **📝 Owner broadcast templates** — Owner Panel → Broadcast me ab
  "📝 Templates" section hai: broadcast preview pe "📝 Template
  save karo" dabane se current draft template ban jata hai (max 3
  templates, har ek ≤ 500 chars, duplicate reject hota hai).
  Templates screen pe har template ke saath "▶️ Use karo" (us
  template ka text broadcast draft me load ho jata hai — phir wahi
  confirm/preview flow, typed broadcast jaisa) aur "❌ Delete"
  button hain. Templates `data["broadcast_templates"]` me rehte
  hain; purane stores ke liye backfill `[]` hota hai; export/import
  me round-trip karte hain.
- **📊 Stats — top keyword** — Stats screen pe nayi line
  "Top keyword: \<keyword> (×N)": existing `keyword_hits` se
  sabse zyada baar fire hua keyword (koi naya stored field nahi);
  tie ho to pehle add hua keyword jeetta hai; koi hit na ho to "—".
  Ye line stats export file me bhi aati hai.

## v1.1.23 — Recipe Bot template, schedule pause/resume, owner broadcast "one bot" target, Stats AI replies, per-bot user detail (2026-12-09)

Cycle 19 of the 30-min improvement loop.

- **🍳 New template: Recipe Bot** — New Bot picker me satrahvaan
  template. Khana aur recipes wala welcome, keywords (`recipe`,
  `khana`, `banana`, `swad` — har ek pe chhoti Hinglish reply) aur
  `/recipe` command jo 5 fixed recipes me se ek dikhata hai — har
  /recipe pe agli recipe (message count se rotate, Fact Bot ke
  /fact ki tarah). AI chat OFF rehta hai — ye template Fact/Quote/
  Joke/Shayari/Study/Music/Game/News/Dice/Poll template ki tarah
  fixed replies se chalta hai. Doosra template lagane pe recipes
  clear ho jate hain, to /recipe galat bot pe kabhi nahi chalta.
  Purane bots ke liye backfill `[]` hota hai; export/import me
  round-trip karta hai.
- **⏰ Schedule pause/resume** — My Bots → Schedule me har schedule
  ke saath ab ⏸️ Pause / ▶️ Resume button bhi hai: paused schedule
  60-second loop se kabhi nahi bhejta (uski `last_sent` waise hi
  rehti hai, to resume karne pe wo aaj ke liye dobara nahi bhejta
  — kal apne time pe phir chalega). Naye schedules active bante
  hain; schedule list me har schedule ke saath uski state dikhti
  hai (▶️ active / ⏸️ paused). Purane schedules ke liye backfill
  enabled hota hai; export/import me flag round-trip karta hai.
- **📣 Owner broadcast — "Ek bot ke users"** — Owner Panel →
  Broadcast target picker me ab chautha option hai: ek bot chuno
  (picker me har bot ke saath uske users ki ginti), to broadcast
  sirf us bot ke known users ko jata hai. Preview me bot ka naam
  + users ki ginti dikhti hai; bot ke koi user na hon to "Koi user
  nahi hai 🙂" milta hai aur kuch nahi bhejta. Teen purane targets
  (All users / Bot owners only / Users with no bots) waise hi
  rehte hain.
- **📊 Stats — AI replies count** — Stats screen pe nayi line
  "AI replies: N": sirf wo AI-chat replies gine jate hain jo child
  bot ne successful AI call ke baad asal me bheje — keyword,
  command, fallback reply ya AI error kabhi nahi gina jata. Ye line
  stats export file me bhi aati hai. Per-bot reset stats bhi ab
  `ai_replies` ko 0 kar deta hai. Purane bots ke liye backfill 0
  hota hai; export/import me round-trip karta hai.
- **👤 Per-bot user detail screen** — My Bots → Users me kisi user
  ki row tap karne pe ab uski detail screen dikhti hai: naam,
  Telegram id, messages ki ginti (`user_msgs` se), last seen IST
  date (`last_seen` se — kabhi stamp na hua ho to "—") aur blocked
  status (🚫 Blocked / ✅ Allowed). Buttons wahi purane hain:
  Block/Unblock, Message bhejo, User hatao, Back to Users. Users
  list khud waise hi rehti hai — rows pehle jaisi hi tappable hain.

## v1.1.22 — Fact Bot template, Stats best day, Stats active users (7 din), per-bot AI key test, clone settings (2026-12-09)

Cycle 18 of the 30-min improvement loop.

- **🧠 New template: Fact Bot** — New Bot picker me solahvaan
  template. Rochak tathya wala welcome, keywords (`fact`, `tathya`,
  `rochak` — har ek pe chhoti Hinglish reply) aur `/fact` command jo
  5 fixed facts me se ek dikhata hai — har /fact pe agla fact
  (message count se rotate, Quote Bot ke /quote ki tarah). AI chat
  OFF rehta hai — ye template Joke/Shayari/Study/Music/Game/News/
  Dice/Poll/Quote template ki tarah fixed replies se chalta hai.
  Doosra template lagane pe facts clear ho jate hain, to /fact
  galat bot pe kabhi nahi chalta. Purane bots ke liye backfill `[]`
  hota hai; export/import me round-trip karta hai.
- **📊 Stats — Best day (Sabse zyada)** — Stats screen pe nayi line
  "Sabse zyada: N msgs (DD Mon)": pichle 7 din ki history
  (`msg_history`) me jis din sabse zyada messages aaye; tie ho to
  pehli (earliest) date. Koi history na ho to "—". Koi naya stored
  field nahi hai; ye line stats export file me bhi aati hai.
- **📊 Stats — Active users (7 din)** — Stats screen pe nayi line
  "Active users (7 din): N": jin users ki `last_seen` IST date
  aaj samet pichle 7 din me hai (broadcast wale active-users target
  jaisa hi hisaab); bina `last_seen` wale users active nahi gine
  jate. Koi naya stored field nahi hai; ye line stats export file
  me bhi aati hai.
- **🔑 Per-bot AI key test** — My Bots → bot → 🔑 AI Key screen pe
  ab "🔑 Key test karo" button hai: bot ki APNI stored key se ek
  chhoti AI call karke batata hai — "✅ Key kaam kar rahi hai" ya
  "❌ Key kaam nahi kar rahi: <asli error>". Key set nahi hai (ya
  format galat hai) to koi call hoti hi nahi — "❌ Key set nahi hai
  — pehle key add karo". Rate limit (429) ko galat key nahi bataya
  jata — wo alag se "⏳ Rate limit hai" kehta hai. Master ki key
  kabhi use nahi hoti; poori key kabhi dikhayi ya log nahi hoti —
  screen pe sirf aakhri 4 characters dikhte hain, jaise pehle.
- **📋 Clone settings from another bot** — My Bots → bot →
  "📋 Settings copy karo": apne kisi DOOSRE bot ko source chuno
  (picker me sirf apne baaki bots; koi aur bot na ho to "Koi aur
  bot nahi hai 🙂"), Confirm karo — welcome, keywords, AI settings,
  group welcome, rules, cooldown, quiet hours, banned words aur
  baaki settings copy ho jati hain ("Settings copy ho gayi ✅").
  Copy NAHI hote: token, username, stats, schedules, AI key,
  favourite, owner note. /start ka text copied welcome jaisa ho
  jata hai; copy ke baad data save + auto-backup hota hai.

## v1.1.21 — Quote Bot template, keyword reply edit, favourite bot, Stats average/day, per-bot private mode (2026-12-09)

Cycle 17 of the 30-min improvement loop.

- **📖 New template: Quote Bot** — New Bot picker me pandrahvaan
  template. Anmol vichaar wala welcome, keywords (`quote`, `anmol`,
  `vichaar`, `suvichar` — har ek pe chhoti Hinglish reply) aur
  `/quote` command jo 5 fixed quotes me se ek dikhata hai — har
  /quote pe agla quote (message count se rotate, Joke Bot ke /joke
  ki tarah). AI chat OFF rehta hai — ye template Joke/Shayari/
  Study/Music/Game/News/Dice/Poll template ki tarah fixed replies
  se chalta hai. Doosra template lagane pe quotes clear ho jate
  hain, to /quote galat bot pe kabhi nahi chalta.
- **✏️ Keyword reply edit** — My Bots → Keywords me har keyword pe
  ab ✏️ edit button bhi hai: tap karo, nayi reply bhejo (max 300
  chars) — keyword wahi rehta hai aur uska hit count (×N) bhi
  waise hi rehta hai; sirf reply badalti hai. ❌ delete button
  pehle jaisa hi hai — delete karne pe keyword ke saath uska hit
  count bhi delete hota hai.
- **⭐ Favourite bot** — My Bots → bot → Favourite toggle (default
  OFF): ON karne pe bot My Bots list me sabse upar aata hai, ⭐
  mark ke saath. Purane bots ke liye backfill False hota hai;
  export/import me round-trip karta hai.
- **📊 Stats — Average messages/day** — Stats screen pe nayi line
  "Aust: N/day (pichle 7 din)": pichle 7 din ki history
  (`msg_history`) ka total / usme maujood dinon ki ginti — koi
  history na ho to "—". Koi naya stored field nahi hai; ye line
  stats export file me bhi aati hai.
- **🔒 Per-bot private mode** — My Bots → bot → Private mode toggle
  (default OFF, AI in Groups ke paas): ON karne pe child bot sirf
  apne owner ko jawab deta hai — koi aur user (DM ya group) kuch
  bhi bheje to use sirf ek polite notice milta hai ("Ye bot
  private hai 🙂") aur kuch nahi: na reply, na AI call, na
  counting, na user record, na alert, na keyword/command
  processing. Owner kabhi block nahi hota. Purane bots ke liye
  backfill False hota hai; export/import me round-trip karta hai.

## v1.1.20 — Stats 7-din history, keyword hit counts, welcome buttons, group anti-flood, AI key masked status (2026-12-09)

Cycle 16 of the 30-min improvement loop.

- **📊 Stats — Pichle 7 din message history** — Stats screen pe nayi
  "Pichle 7 din:" list: pichle 7 dates (IST) me har din kitne messages
  aaye (nayi date pehle). Har counted incoming message apne din ka
  count `msg_history` me badhata hai (msg_count wale point pe —
  quiet-hours / banned-word / blocked messages count nahi karte).
  Sirf aakhri 7 dates rakhi jati hain. Purane bots ke liye backfill
  `{}` hota hai — history kabhi invent nahi ki jati; export/import
  me round-trip karta hai (import pe bhi 7 entries pe cap).
- **📈 Keyword hit counts** — Har keyword ab apna hit count rakhta
  hai (`keyword_hits`): jab bhi koi keyword match kare, uska count
  badhta hai. Keywords manager screen pe har keyword ke saath uska
  count dikhta hai ("×N"). Keyword delete karne pe uska hit count
  bhi saath me delete ho jata hai. Purane bots ke liye backfill `{}`
  hota hai; export/import me round-trip karta hai.
- **🎛️ Per-bot welcome buttons** — My Bots → bot → Welcome editor se
  ab max 2 welcome buttons add kar sakte ho (`text | url` format —
  text 1–30 chars, URL http:// ya https:// se shuru, max 200 chars),
  har button ke saath index delete button. Buttons child bot ke
  private /start pe About/Help/Feedback quick buttons ke NEECHE
  dikhte hain (quick buttons replace nahi hote), aur group welcome
  ON ho to group welcome message pe bhi. Koi button na ho to sab
  pehle jaisa hi rehta hai. Purane bots ke liye backfill `[]` hota
  hai; export/import me round-trip karta hai.
- **🛡️ Per-bot group anti-flood** — My Bots → bot → Group Flood
  (Off / 5 / min / 10 / min, default Off): ON karne pe group me ek
  user 60 second me limit se zyada AI-chat ya keyword messages
  bheje to extra messages ignore ho jate hain — na reply, na AI
  call, na counting, na user record. Commands (/start, /help,
  custom commands, /feedback, /id, /rules, /about) hamesha chalte
  hain; DM pe kabhi nahi lagta. Timestamps sirf memory me rehte
  hain (restart pe reset). Purane bots ke liye backfill "off" hota
  hai; export/import me round-trip karta hai.
- **🔑 Per-bot AI key masked status** — My Bots → bot → AI Key screen
  pe ab key ki status bina key dikhaye dikhti hai: key set ho to
  "✅ Key set hai (…XXXX)" (sirf aakhri 4 characters), key na ho to
  "❌ Key set nahi hai — AI chat band rahega, key add karo". Poori
  key kahin bhi display ya log nahi hoti; key set/change ka flow
  pehle jaisa hi hai.

## v1.1.19 — Poll Bot template, Aakhri message stat, first-DM greeting, AI sirf mention pe, users saaf karo (2026-12-09)

Cycle 15 of the 30-min improvement loop.

- **🗳️ New template: Poll Bot** — New Bot picker me chaudahvaan
  template. Vote karne wala welcome, keywords (`poll`, `vote`,
  `chunav` — har ek pe chhoti Hinglish reply) aur `/poll` command
  jo aaj ka poll dikhata hai (fixed reply, "Chai ya Coffee?").
  AI chat OFF rehta hai — ye template Motivation/Shayari/Study/
  Joke/Music/Game/News/Dice template ki tarah fixed replies se
  chalta hai.
- **🕐 Stats — Aakhri message: HH:MM, DD Mon** — Stats screen pe
  nayi line: bot ko aakhri counted message kab (IST) mila. Har
  counted incoming message apna IST time `last_msg_at` me stamp
  karta hai (msg_count wale point pe — quiet-hours / banned-word /
  blocked messages stamp nahi karte). Abhi tak koi message na aaya
  ho to "—" dikhta hai. Stats export file me bhi ye line aati hai.
  Purane bots ke liye backfill None hota hai; export/import me
  round-trip karta hai.
- **👋 New-user first-message greeting** — My Bots → bot → First
  greeting (default ON): jab koi naya user pehli baar child bot ko
  DM kare, bot normal reply se pehle ek extra message bhejta hai —
  bot ka welcome text + "/help se commands dekho 🙂" hint. Sirf
  pehli baar, sirf DM me — group me kabhi nahi, bot ke owner ko
  kabhi nahi, quiet hours me kabhi nahi, aur dobara kabhi nahi.
  Toggle OFF karne pe pehli baar bhi sirf normal reply milta hai.
- **🎛️ Per-bot "AI only when mentioned" in groups** — My Bots →
  bot → AI sirf mention pe (default OFF): ON karne pe group me AI
  chat sirf tab jawab degi jab message me bot ka @username ho ya
  message bot ke apne message ka reply ho. Keywords, commands aur
  DM AI chat pehle jaise hi chalte rehte hain; AI in Groups OFF ho
  to wahi jeetta hai (group AI bilkul band).
- **🧹 Per-bot clear user list** — My Bots → bot → Users → "Saare
  users saaf karo": Confirm/Cancel screen ke baad user list, Top
  users count aur aaj ke naye users ka count (0) saaf ho jata hai —
  "N users saaf kar diye" report milti hai. Stats (messages,
  commands) waise hi rehte hain.

## v1.1.18 — Dice Bot template, Kal (yesterday) stat, child-bot /id, /start quick buttons, Owner Panel activity feed (2026-12-09)

Cycle 14 of the 30-min improvement loop.

- **🎲 New template: Dice Bot** — New Bot picker me teerahvaan
  template. Kismat aazmane wala welcome, keywords (`dice`, `pasha`,
  `number`, `luck` — har ek pe chhoti Hinglish reply) aur `/roll`
  command jo har baar random 1–6 dice result deta hai (🎲 Dice gira
  — N!). AI chat OFF rehta hai — ye template Joke/Music/News/Game
  template ki tarah fixed replies se chalta hai. `/roll` ab har bot
  ke liye built-in hai (isliye custom command ke roop me reserved
  hai — `/start`, `/help` ki tarah overwrite nahi ho sakta).
- **📅 Stats — Kal: N msgs** — Stats screen pe "Aaj: N msgs" ke
  saath ab "Kal: N msgs" bhi dikhta hai: IST date badalte hi pichle
  din ka count `prev_day_msgs` me save ho jata hai. Purane bots ke
  liye backfill 0 hota hai; export/import me round-trip karta hai.
- **🆔 Child-bot /id command** — Koi bhi user child bot me `/id`
  likhe to use apni Telegram ID (+ first name) milti hai, jaise
  "Tumhari ID: 123456789". AI chat OFF ho tab bhi kaam karta hai,
  `/help` me listed hai, aur `/feedback` ki tarah kabhi command
  count me nahi gina jata. Owners ise custom command se overwrite
  nahi kar sakte — `id` reserved list me hai.
- **🔘 /start quick buttons** — Child bot ka private `/start` reply
  ab teen quick buttons ke saath aata hai — ℹ️ About, ❓ Help,
  💬 Feedback — jo pehle se maujood /about, /help aur /feedback
  behaviour pe le jate hain (Feedback button /feedback likhne ka
  prompt deta hai). Owner ke stored URL buttons bhi saath me rehte
  hain. Group me /start aur group welcome messages button-free
  rehte hain — buttons sirf private /start pe aate hain.
- **📜 Owner Panel → Activity feed** — Owner Panel me naya button:
  haal ki events ki list (newest first, max 20) — naya user pehli
  baar child bot me aaye, /feedback mile, per-bot broadcast bheja
  jaye, ya owner broadcast bheja jaye. Har line me time (IST) +
  bot + event. Read-only screen hai (Back only); khaali ho to
  "Abhi koi activity nahi hai." dikhta hai. Export/import me
  round-trip karta hai; purane stores ke liye backfill khaali list
  hoti hai.

## v1.1.17 — News Bot template, busiest-hour stat, custom AI system prompt, broadcast active-users target, auto-backup interval (2026-12-09)

Cycle 13 of the 30-min improvement loop.

- **📰 New template: News Bot** — New Bot picker me baarahvaan
  template. Taaza khabar wala welcome, keywords (`news`, `khabar`,
  `headline`, `taaza` — har ek pe chhoti Hinglish reply) aur `/news`
  command jo aaj ki headlines deta hai (fixed reply). AI chat OFF
  rehta hai — ye template Motivation/Shayari/Study/Joke/Music/Game
  template ki tarah fixed replies se chalta hai.
- **🕐 Per-bot busiest-hour stat** — Stats screen pe nayi line
  \\\"Sabse active hour: HH:00–HH:59\\\": bot ko sabse zyada messages
  kis IST ghante me mile. Har counted incoming message apne IST hour
  bucket me judta hai (`hour_counts`, 24 buckets 0–23 IST, msg_count
  wale point pe — quiet-hours / banned-word / blocked messages count
  nahi hote). Tie ho to sabse pehla ghanta dikhta hai; abhi tak koi
  message na aaya ho to line dikhti hi nahi. Stats export file me bhi
  ye line aati hai. Purane bots ke liye backfill hota hai;
  export/import me `hour_counts` round-trip karta hai.
- **✍️ Per-bot custom AI system prompt** — My Bots → bot → AI Prompt:
  apna system prompt likho (max 500 chars) aur child bot ki AI usi
  andaaz me jawab degi. `reset` likhne se default prompt wapas aata
  hai. Jab custom prompt set hai, child-bot AI call use hi base prompt
  maanti hai — tone aur language wale instructions phir bhi lagte
  rehte hain; jab khaali hai, behaviour bilkul pehle jaisa hai.
  Sirf prompt text badalta hai — key path wahi rehta hai (per-bot
  keys only), aur master ki apni AI calls pe iska koi asar nahi.
- **📣 Per-bot broadcast target: active users** — My Bots → bot →
  Broadcast ab pehle target poochta hai: All users ya Active users
  (last 7 days). Har user ki `last_seen` (IST date) har incoming
  message pe update hoti hai; preview me target + count dikhta hai
  aur send sirf chune hue users ko jata hai. Active set khaali ho to
  \\\"Koi user nahi hai 🙂\\\" aur kuch nahi bheja jata. Bina
  `last_seen` wale users (purane bots) active nahi maane jate.
- **💾 Owner Panel → Auto-backup interval picker** — Owner Panel me
  naya button: Off / 6 ghante / 12 ghante / 24 ghante (default).
  Auto-backup ab is interval pe bheja jata hai (Off = kabhi
  auto-backup nahi; **💾 Backup now** hamesha kaam karta hai).
  Setting export/import me round-trip karti hai; purane stores ke
  liye default 24 ghante backfill hota hai.

## v1.1.16 — Game Bot template, weekly messages stat, per-bot broadcast history, daily AI limit, remove user (2026-12-09)

Cycle 12 of the 30-min improvement loop.

- **🎲 New template: Game Bot** — New Bot picker me gyaarahvaan
  template. Games wala welcome, keywords (`game`, `khelo`, `dice`,
  `coin` — har ek pe chhoti Hinglish reply) aur `/dice` command jo
  fixed dice faces me se rotate karke ek naya roll deta hai (message
  count se rotate — lagatar `/dice` pe alag number, deterministic,
  random nahi). AI chat OFF rehta hai — ye template
  Motivation/Shayari/Study/Joke/Music template ki tarah fixed replies
  se chalta hai.
- **📅 Per-bot weekly messages stat** — Stats screen pe nayi line
  \\\"Is hafte: N msgs\\\": is hafte (IST, Monday–Sunday) bot ko kitne
  messages mile. Har counted incoming message judta hai —
  `weekly_msgs` (`{week_start: Monday YYYY-MM-DD, count}`, naye hafte
  ke pehle message pe rollover). Quiet-hours / banned-word / blocked
  messages count nahi hote (msg_count ki tarah). Purane bots ke liye
  backfill hota hai; export/import me `weekly_msgs` round-trip karta
  hai.
- **📣 Per-bot broadcast history** — My Bots → bot → Broadcast screen
  ke neeche ab \\\"Pichle broadcasts\\\" dikhta hai: last 5 broadcasts
  (IST time + kitne users ko gaya), newest first; kabhi broadcast na
  hua ho to empty state. Har per-bot broadcast (My Bots → Broadcast →
  Confirm, aur child bot pe owner ka `/broadcast` command) record
  hota hai — `broadcast_history` (`{time IST, sent}`, max 5). Purane
  bots ke liye `[]` backfill; export/import me round-trip karta hai.
  (Owner Panel ki broadcast history alag hai — wo master ke
  broadcasts ki hai.)
- **⏳ Per-bot daily AI limit per user** — My Bots → bot → Daily AI
  limit: Off (default) / 10 / 25 / 50 AI replies per user per IST day.
  Limit poori hone pe user ko ek polite notice milta hai (\\\"Aaj ke
  liye AI replies khatam ho gaye 🙂 kal phir se try karo\\\") aur koi AI
  call nahi hoti. Keywords, custom commands, /start, /help pe limit
  kabhi nahi lagti — sirf AI-chat replies pe. Per-user per-day counts
  sirf memory me rehte hain (restart pe reset — data.json me kabhi
  save nahi hote). Limit badalne pe turant lagu hoti hai.
- **🗑️ Per-bot remove user** — My Bots → Users → user → \\\"User
  hatao\\\" (Confirm/Cancel ke saath). Confirm pe user bot ki user
  list, Top-users count (`user_msgs`) aur block list (`blocked_ids`)
  se hat jata hai — stats totals (messages etc.) waise hi rehte hain.
  Bot ke owner ko kabhi nahi hata sakte. Hatane ke baad user list
  wapas dikhti hai, confirmation line ke saath.

## v1.1.15 — Music Bot template, Top users leaderboard, feedback inbox, AI creativity, restart all bots (2026-12-09)

Cycle 11 of the 30-min improvement loop.

- **🎵 New template: Music Bot** — New Bot picker me dasvaan
  template. Gaane wala welcome, keywords (`gaana`, `music`, `song` —
  har ek pe chhoti Hinglish reply) aur `/song` command (fixed reply —
  aaj ka gaana). AI chat OFF rehta hai — ye template
  Motivation/Shayari/Study/Joke template ki tarah fixed replies se
  chalta hai. `/song` kisi aur template ke command se collide nahi
  karta.
- **📊 Per-bot Top users leaderboard** — Stats screen pe nayi
  section \"Top users\": top 5 users by message count, naam user list
  se (na ho to id). Har counted incoming message user ke count me
  judta hai — `user_msgs` (`{user_id: count}`, max 200 users, sabse
  purana drop). Quiet-hours / banned-word / blocked messages count
  nahi hote (msg_count ki tarah). Purane bots ke liye `{}` backfill
  hota hai; export/import me `user_msgs` round-trip karta hai.
- **📬 Feedback inbox** — Owner Panel → \"💬 Feedbacks\": sab bots
  ke recent feedbacks ek jagah, newest first (max 20 lines — bot
  naam + user naam + chhoti text). Har bot apne last 10 feedbacks
  `feedbacks` me rakhta hai (`{user, name, text, time IST}`, newest
  first). `/feedback` ka purana behaviour same hai — owner DM forward
  + `feedback_count` — ab inbox me bhi record hota hai. Koi feedback
  na ho to empty state dikhta hai.
- **🌡️ Per-bot AI creativity picker** — My Bots → bot → AI
  Creativity: Low (temperature 0.3) / Balanced (0.7, default) /
  Creative (1.0). Child bot ki AI call me ye temperature jata hai —
  master ki apni AI calls 0.7 pe hi rehti hain, aur child bots hamesha
  ki tarah sirf owner ki apni per-bot key use karte hain. Manage
  screen pe abhi ki creativity dikhti hai. Galat stored value
  Balanced pe reset hoti hai; export/import me `ai_creativity`
  round-trip karta hai.
- **🔄 Owner Panel → Restart all bots** — Ek button se saare ON child
  bots restart hote hain (existing per-bot restart helper se — stop
  phir start). OFF bots chhoote nahi jate, stats/users/settings kabhi
  reset nahi hote. Report milti hai: \"N bots restarted, M failed\" —
  aur koi bot ON na ho to \"Koi bot ON nahi hai\" message. Sirf owner
  ke liye hai.

## v1.1.14 — Joke Bot template, custom /rules, group welcome, stats export, new users today (2026-12-09)

Cycle 10 of the 30-min improvement loop.

- **😂 New template: Joke Bot** — New Bot picker me nauvaan
  template. Hasi-mazaak wala welcome, keywords (`joke`, `hasna`,
  `mazaak` — har ek pe chhoti Hinglish joke reply) aur `/joke`
  command jo fixed joke list me se rotate karke ek naya joke deta
  hai (message count se rotate — lagatar `/joke` pe alag joke).
  AI chat OFF rehta hai — ye template Motivation/Shayari/Study
  template ki tarah fixed replies se chalta hai.
- **📜 Custom /rules text editor** — My Bots → bot → Rules: apne
  group rules likho (max 300 chars; khaali/Reset = default rules).
  Child bot pe `/rules` ab HAR bot ke liye kaam karta hai (custom
  text jab set ho, warna default rules). Default rules wahi text hai
  jo Welcome template hamesha se `/rules` pe deta tha, isliye
  Welcome bots ka behaviour bilkul same rehta hai. Custom rules set
  ho to `/help` me `/rules` dikhta hai.
- **👋 Group welcome message** — My Bots → bot → Group Welcome
  toggle (default OFF) + text editor (max 300 chars, `{name}` =
  naye member ka first name). ON ho to group me naya member join
  karte hi bot group-welcome text bhejta hai — normal welcome ki
  jagah, ek hi greeting. Private chat me kabhi nahi bhejta, bot ke
  khud join karne pe nahi bhejta, quiet hours me nahi bhejta, aur
  msg stats me count nahi hota. Custom text na ho to default group
  welcome use hota hai.
- **📊 Per-bot stats export** — My Bots → bot → Stats screen pe
  naya "📊 Stats export karo" button: bot owner ko master bot se
  ek text file bhejta hai (`<botname>-stats.txt`) — totals
  (messages, commands, users), aaj ke messages, aaj ke naye users
  aur top 5 commands with counts. Abhi kuch nahi hua ho to bhi
  file zeros ke saath bhejti hai — kabhi error nahi.
- **📅 Stats — new users today** — Stats screen pe nayi line
  "Aaj naye users: N". Bot pehli baar dikhne wale user ko hi
  count karta hai (returning users double-count nahi hote), IST
  date badalte hi count reset ho jata hai (messages-today wala
  pattern). Purane bots ke liye aaj ki date + 0 backfill hota hai;
  export/import me `daily_new_users` round-trip karta hai.

## v1.1.13 — Study Bot template, per-bot AI tone, banned-words filter, users export, bot open link (2026-12-09)

Cycle 9 of the 30-min improvement loop.

- **📚 New template: Study Bot** — New Bot picker me aathvaan
  template. Padhai wala welcome, keywords (`padhai`, `study`,
  `motivation`, `exam`, `timetable` — har ek pe chhoti Hinglish
  padhai tip) aur `/tip` command (fixed Pomodoro tip reply). AI chat
  OFF rehta hai — ye template Motivation/Shayari template ki tarah
  fixed replies se chalta hai.
- **🎭 Per-bot AI tone picker** — My Bots → bot → AI Tone: Friendly
  (default) / Funny / Formal. Child bot ki AI system prompt me tone
  ki instruction jud jati hai — Friendly = pehle jaisa behaviour,
  Funny = halke jokes aur cheeky andaaz, Formal = polite aur
  professional. Manage screen pe abhi ki tone dikhti hai. Purane bots
  ke liye Friendly backfill hota hai; export/import me `ai_tone`
  round-trip karta hai.
- **🚫 Per-bot banned-words filter** — My Bots → bot → Banned words:
  ek word add karo (lowercase store hota hai, 1–30 chars, max 10 per
  bot), list + index delete. Jab user apne message me banned word
  likhe (poora word, case-insensitive — keywords jaisi matching), bot
  sirf ek polite notice deta hai ("Ye shabd yahan allowed nahi hai
  🙂") — na keyword reply, na AI chat, na counting, na user record,
  na new-user alert. Commands pe iska koi asar nahi hota (quiet hours
  window me to message bilkul ignore hi hota hai). Purane bots ke liye
  khaali list backfill hoti hai; export/import me `banned_words`
  round-trip karta hai.
- **📤 Per-bot users export** — My Bots → bot → Users screen pe naya
  "📤 Users export karo" button: bot owner ko master bot se ek text
  file bhejta hai (`<botname>-users.txt`), ek user per line
  "name — id" (max 200 users — user list pehle se hi capped hai). Koi
  user nahi ho to "Abhi koi user nahi hai" reply aata hai.
- **🤖 Bot kholo link** — Bot detail (manage) screen pe naya "🤖 Bot
  kholo" button: `https://t.me/<bot username>` ka inline URL button
  (callback nahi) — tap karte hi bot khul jata hai. Username creation
  ke time getMe se store hota hai; agar username pata nahi ho to
  button dikhta hi nahi (is ke liye koi naya network call nahi hai).

## v1.1.12 — Shayari Bot template, per-bot quiet hours, keyword multi-reply, Owner Panel Top bots, per-bot owner note (2026-12-09)

Cycle 8 of the 30-min improvement loop.

- **🎭 New template: Shayari Bot** — New Bot picker me saatvaan
  template. Shayari wala welcome, keywords (`shayari`, `dard`,
  `mohabbat`, `dosti` — har ek pe chhoti Hinglish shayari) aur
  `/shayari` command (fixed shayari reply). AI chat OFF rehta hai —
  ye template Motivation template ki tarah fixed replies se chalta hai.
- **🌙 Per-bot quiet hours** — My Bots → bot → Quiet Hours: Off
  (default) / 22:00–08:00 / 23:00–07:00 (IST). Quiet window me child
  bot AI-chat messages aur keyword replies ko bilkul ignore karta hai
  — na reply, na AI call, na counting (user record aur new-user alert
  bhi nahi). Commands (/start, /help, custom commands, /feedback) us
  time bhi chalte hain. Purane bots ke liye Off backfill hota hai;
  export/import me `quiet_hours` round-trip karta hai.
- **🎲 Keyword multi-reply** — Keywords manager me reply me
  ` // ` se max 3 alternatives likho (jaise `hi // hello //
  namaste`) — bot har match pe ek random reply dega. Single reply
  (bina separator) bilkul pehle jaisa kaam karta hai. Reply raw
  string ki tarah store hota hai (koi schema change nahi); add-keyword
  screen pe hint line bhi hai.
- **🏆 Owner Panel → Top bots** — Owner Panel me naya button: top 5
  child bots by messages (naam + messages + users), ties naam se
  tootti hain. Read-only screen hai, sirf Back button; koi bot nahi
  ho to empty state dikhta hai.
- **📝 Per-bot owner note** — My Bots → bot → Note: owner apne liye
  ek chhoti note save kar sakta hai (max 200 chars, khaali bhejne se
  ya Clear button se note hat jati hai). Note bot detail screen pe
  naam ke neeche dikhti hai — users ko kabhi nahi. Purane bots ke
  liye khaali backfill hota hai; export/import me `owner_note`
  round-trip karta hai.

## v1.1.11 — Usage summary, Motivation Bot template, AI reply length, AI in groups, DM to one user (2026-12-09)

Cycle 7 of the 30-min improvement loop.

- **📊 Owner Panel → Usage summary** — Owner Panel me naya button:
  sab child bots ke totals ek screen pe — total bots, total users
  (per-bot user lists ka sum), total messages, total feedbacks aur
  broadcasts sent (owner broadcast history). Read-only screen hai,
  sirf Back button.
- **💪 New template: Motivation Bot** — New Bot picker me chhatha
  template. Motivational welcome, keywords (`motivate`, `inspire`,
  `sad`, `tired` — har ek pe chhota encouraging Hinglish reply) aur
  `/motivate` command (fixed motivational reply). AI chat OFF rehta
  hai — ye template fixed replies se chalta hai.
- **✂️ Per-bot AI reply length** — My Bots → bot → AI Length: Short
  (150 tokens) / Medium (400, default) / Long (800). Child bot ki AI
  call me ye `max_tokens` use hota hai — Short = chhote jawab, Long =
  lambe jawab. Manage screen pe abhi ki choice dikhti hai. Purane
  bots ke liye Medium (400) backfill hota hai; export/import me
  `ai_max_tokens` round-trip karta hai.
- **👥 Per-bot AI in groups** — My Bots → bot → "AI in Groups: ON/OFF"
  toggle (default ON — pehle jaisa behaviour). OFF ho to group-chat
  messages pe child bot koi AI chat reply nahi deta (message simply
  ignore hota hai — na reply, na AI call, na cooldown notice);
  keywords aur commands group me phir bhi chalte hain, aur DM AI chat
  bilkul unaffected rehta hai. Purane bots ke liye ON backfill hota hai.
- **📩 Per-bot DM to one user** — My Bots → bot → Users → kisi user pe
  tap karo → "✉️ Message bhejo". Owner message likhta hai (max 300
  chars), preview me target user ka naam dikhta hai, Confirm pe child
  bot user ko DM bhejta hai (dedicated send — broadcast path nahi).
  Success pe "Message bhej diya ✅", fail ho to asli send error
  dikhta hai. Blocked user ko message nahi bheja ja sakta ("blocked
  hai"), aur bot ke apne owner ko is tarah message nahi bheja ja sakta.

## v1.1.10 — Custom /help text, per-bot restart, per-bot block/unblock, child-bot /feedback, messages today (2026-12-09)

Cycle 6 of the 30-min improvement loop.

- **📝 Custom /help text editor** — My Bots → bot → Help text. Owner
  apna /help text set kar sakta hai (max 500 chars); child bot ka /help
  phir wahi custom text deta hai, warna pehle jaisi auto-built command
  list. Khaali bhejdo ya Reset dabao to default wapas. Manage screen pe
  "Help text: Set ✅ / Default" dikhta hai.
- **🔄 Per-bot restart** — My Bots → bot → Restart → Confirm screen
  ("Haan, restart karo" / Back). Confirm pe sirf wahi child bot band
  hoke dobara start hota hai — dusre bots aur master bot ko kuch nahi
  hota, stats/users waise hi rehte hain. Success pe "Bot restart ho
  gaya ✅", start fail ho to asli error dikhta hai. OFF bot pe restart
  batata hai pehle On karo.
- **🔇 Per-bot block/unblock user** — My Bots → bot → Users → kisi user
  pe tap karo → Block/Unblock button. Blocked user ko us bot pe har
  message pe sirf ek polite notice milta hai ("Is bot par aapko rok
  diya gaya hai 🙂") — koi command, keyword ya AI reply nahi, aur na
  user record hota hai na counts badhte hain. User row pe 🚫 dikhta hai.
  Bot ka owner kabhi block nahi ho sakta. Unblock pe sab normal.
- **⭐ Child-bot /feedback command** — koi bhi user child bot me
  `/feedback <text>` bhej sakta hai (text zaroori, max 300 chars;
  khaali pe usage hint). Bot feedback owner ko DM karta hai (naam + id
  + bot naam), user ko "Shukriya! Feedback bhej diya ✅" milta hai, aur
  `feedback_count` badhta hai (Stats screen pe dikhta hai). AI OFF ho
  tab bhi chalta hai, aur /feedback `cmd_counts` me nahi gina jata.
- **📅 Stats — messages today** — har bot ke liye `daily_msgs`
  (IST date + count): har message pe count badhta hai, IST date badalte
  hi agle message pe count 1 se restart hota hai. Stats screen pe
  "Aaj: N msgs" dikhta hai. Purane bots ke liye aaj ki date + count 0
  backfill hota hai. Export/import me `help_text`, `blocked_ids`,
  `feedback_count` aur `daily_msgs` round-trip karte hain.

## v1.1.9 — Top-commands analytics, new-user alert, reset stats, welcome on/off, broadcast history (2026-12-09)

Cycle 5 of the 30-min improvement loop.

- **📊 Per-bot top-commands analytics** — har command jo child bot serve
  karta hai (`/start`, `/help`, `/about`, custom commands — sab) ab
  `cmd_counts` me gina jata hai. My Bots → bot → Stats me top 5 commands
  (command + count) dikhte hain, count ke hisaab se sorted. Purane bots
  ke liye khaali dict backfill hota hai.
- **🔔 Per-bot new-user alert** — My Bots → bot → "🔔 New user alert:
  ON/OFF" toggle (default ON). Jab koi naya user child bot ko pehli baar
  message karta hai, to master bot owner ko DM bhejta hai: naye user ka
  naam + id + kaunsa bot. Dusri baar message pe alert nahi, toggle OFF
  pe nahi, aur bot ke apne owner ke message pe bhi nahi. Alert
  best-effort hai — send fail ho to bot kaam karta rehta hai.
- **🧹 Per-bot reset stats** — My Bots → bot → Reset stats → Confirm
  screen ("Haan, reset karo" / Back). Confirm pe sirf counters zero
  hote hain (messages, commands, top commands) — users, keywords,
  commands aur baaki sab waise hi rehte hain. Cancel pe kuch nahi badalta.
- **🔔 Per-bot welcome on/off toggle** — My Bots → bot → "🔔 Welcome:
  ON/OFF". OFF ho to child bot ka /start (aur group welcome) owner ke
  custom welcome ki jagah built-in default greeting deta hai ("Namaste!
  Main {name} hoon 🙂 /help likho."). Custom text save rehta hai — ON
  karte hi wapas. Welcome editor screen me abhi ka ON/OFF status dikhta hai.
- **📜 Owner Panel → Broadcast history** — Owner Panel me naya button:
  owner ke aakhri 5 broadcasts (newest pehle) — time (IST), target label,
  sent count. Abhi tak koi broadcast na ho to "Koi broadcast abhi tak
  nahi hua." Read-only screen hai, sirf Back button.

## v1.1.8 — Custom commands, AI fallback reply, per-user cooldown, custom /about, All Bots overview (2026-12-09)

Cycle 4 of the 30-min improvement loop.

- **📝 Custom commands editor** — My Bots → bot → Commands: `/command |
  reply` format me apna command + fixed reply add karo (max 10 per bot,
  reply ≤ 300 chars). Command "/" se shuru ho, 2–32 chars, sirf chhote
  akshar/digits/underscore; /start, /help, /about, /stats aur /broadcast
  reserved hain (overwrite nahi hote). Child bot user ke bheje command pe
  ye fixed reply deta hai — AI chat se pehle, keywords ke baad. List +
  ek-ek karke delete; bot detail screen me count dikhta hai, /help me bhi
  list hote hain.
- **💬 Custom AI fallback reply** — My Bots → bot → Fallback: apna text
  set karo (max 300 chars, khaali/default button se default wapas). Jab
  bot ki AI OFF ho ya AI call fail ho jaye, to yehi reply milega — pehle
  wala hardcoded polite fallback ab sirf default hai. `ai_fallback`
  save hota hai, export/import me bhi rehta hai.
- **⏱️ Per-user cooldown picker** — My Bots → bot → Cooldown: Off / 10s /
  30s / 60s chuno. AI-chat messages pe per-user gap lagta hai — gap ke
  beech me message aaye to sirf ek chhota "Thoda ruk jao 🙂" notice
  milta hai, AI call nahi hoti. Commands aur keywords pe cooldown nahi
  lagta; har user ka apna timer hota hai. Timestamps sirf memory me hain
  (persist nahi hote), isliye restart pe reset ho jate hain.
- **ℹ️ Custom /about text** — My Bots → bot → About: apna about text set
  karo (max 300 chars, khaali/default button se default wapas). Ab
  **har** bot pe /about chalta hai (pehle sirf File Store template me
  tha) — custom text ho to wahi, nahi to default "Ye bot Bot Creater se
  bana hai 🤖". Custom about set ho to /about /help me bhi dikhta hai.
- **📋 Owner Panel → All Bots overview** — Owner Panel → All Bots →
  "Overview — sab bots ek saath": har child bot ek hi screen pe — naam,
  🟢/🔴 status, user count, message count. Read-only summary hai, sirf
  Back button. Existing Owner Panel buttons same hain.

## v1.1.7 — Per-bot AI on/off, display-name rename, AI language, per-bot broadcast, Backup now (2026-12-09)

Cycle 3 of the 30-min improvement loop.

- **🤖 Per-bot AI on/off toggle** — My Bots → bot → "🤖 AI: ON/OFF": ek tap
  me us bot ki AI chat band/kholo. OFF ho to keywords aur commands pehle
  jaise chalte hain, sirf AI chat skip hota hai aur ek chhota polite
  fallback milta hai ("Is bot ki AI abhi OFF hai 🙂"). `ai_enabled`
  save hota hai, export/import me bhi rehta hai.
- **📣 Per-bot broadcast** — My Bots → bot → Broadcast: ek message likho
  (max 500 chars) → preview me recipient count (bot ke known users) +
  Confirm/Cancel → confirm pe har user ko jata hai, sent count ke saath.
  Fail hone wale users silently skip hote hain. Bot ke koi users na hon to
  kuch nahi bhejta, bas bata deta hai. Master broadcast se alag hai — ye
  sirf us bot ke users ko jata hai.
- **🏷️ Per-bot display-name rename** — My Bots → bot → Rename: naya display
  naam likho (1–40 chars). My Bots list aur bot detail header me wahi naam
  dikhta hai (na ho to Telegram naam). Telegram naam/username kabhi nahi
  badalta. Rename save hota hai, export/import me bhi rehta hai.
- **🌐 Per-bot AI reply language** — My Bots → bot → AI Language: Hinglish
  (default), Hindi ya English chuno. Child bot ki AI usi language me jawab
  deti hai — language instruction us bot ke system prompt me jud jata hai
  (`child_ai_system_prompt`). Hinglish pe kuch nahi judta — pehle jaisa
  behaviour. Language save hoti hai, export/import me bhi rehti hai.
- **💾 Backup now** — Owner Panel me naya button: dabate hi current
  data.json turant owner ko bhej deta hai (auto-backup wala hi format,
  `maybe_auto_backup(..., force=True)` — 10-min throttle bypass hota hai).
  "✅ Backup bhej diya" confirm milta hai.

## v1.1.6 — Quiz + FAQ templates, per-bot AI model picker, scheduled messages, per-bot users, export/import (2026-12-09)

Cycle 2 of the 30-min improvement loop.

- **❓ Quiz Bot + 🙋 FAQ / Support Bot templates** — New Bot → template
  picker me do naye starters: Quiz Bot (`/quiz` sample sawal, `/score`,
  quiz/score keywords) aur FAQ/Support Bot (`/faq`, `/contact`,
  price/timing/support keywords).
- **🤖 Per-bot AI Model picker** — My Bots → bot → AI Model: pehle provider
  chuno, phir uske free models me se ek chuno (ya 🔀 Auto — master ka
  default model). Bot ki apni pick uske provider me **pehle** try hoti hai,
  phir master ka default model, phir baaki list. Child ki AI ab bhi sirf
  uske owner ki apni per-bot key se chalti hai — master ki key kabhi nahi
  lagti. Key na ho to model pick ka koi matlab nahi (AI OFF rehta hai).
- **⏰ Scheduled messages** — My Bots → bot → Schedule: `HH:MM | message`
  format me add karo (max 3 per bot, message ≤ 300 chars, time strict
  HH:MM, IST). Bot roz us time pe ye message apne users ko bhejega (daily
  repeat). List + ek-ek karke delete. Background task har 60s check karta
  hai; ek schedule ek din me ek hi baar bhejta hai (no double-send).
- **👥 Per-bot Users** — My Bots → bot → Users: bot ke known users ki list
  (total + pehle 10, naam + id). Har incoming child-bot message pe user
  upsert hota hai (`{id, name}`, max 200, sabse purana drop hota hai).
  Read-only view hai — block/delete yahan nahi (owner block Owner Panel me
  hai). Purane bots ke plain-id entries apne aap dict shape me migrate ho
  jate hain; `/broadcast` aur schedules isi list ko use karte hain.
- **💾 Export/Import improvements** — export me har bot ke keywords,
  welcome text, `ai_model` aur schedules hamesha hote hain (purane bots ke
  liye backfill bhi), aur import unhe wapas restore karta hai (round-trip
  test hai). `/export` ka caption ab file size (KB) + bot count dikhata hai.
- **Drive-by fix:** My Bots → Delete ka confirm screen v1.1.5 me main menu
  dikhata tha (uski branch keywords screen ke `return` ke baad unreachable
  dead code thi — `if screen == ...` line kho gayi thi), isliye Delete
  kabhi confirm hi nahi ho pata tha. Ab confirm screen phir se dikhta hai
  (regression test hai).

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
- **📜 Broadcast history** — owner ke aakhri 5 broadcasts (time in IST,
  target, sent count), newest pehle. Read-only hai.
- **📜 Logs** — master-bot ke recent events/errors (last 20).
- **🛠️ Maintenance** — New Bot creation ON/OFF. Band ho to users ko
  "paused" message milta hai; owner phir bhi bana sakta hai.

Har panel screen pe **⬅️ Back** button hai.

## v1.1.4 — Sanji ke live-test bugs A–E (2026-12-09)

Sanji ne live test me 5 bugs report kiye (03:42–03:44 IST) — sab fix,
har ek ka regression test hai:

- **(A) Edit New Bot page kholta tha** — Edit screen `finish_kb`
  ("✅ Finish — ab token do") reuse karti thi, jo New Bot token flow me
  le jata tha. Ab Edit ka apna keyboard hai (**✅ Done — wapas jao**,
  `edit_done` → manage screen), aur `finish` callback Edit mode me
  kabhi token flow me nahi jata (guard bhi hai).
- **(B) Child-bot AI master ki key use karta tha** — STANDING RULE ab:
  **master ki keys kabhi child bot ke liye nahi.** Har child bot ki AI
  sirf uske **owner ki apni OpenRouter key** se chalti hai
  (`bot["ai_keys"]`, My Bots → bot → **🔑 AI Key** se set/change/remove;
  sirf Set/Not set dikhta hai, value kabhi nahi). Key na ho to agent
  AI chat ON karne se mana karta hai aur bot **AI OFF** banke banta hai,
  saaf message ke saath (free key: openrouter.ai/keys). Master ki keys
  sirf master ke apne agent + Owner Panel ke liye hain.
- **(C) AI Finish se pehle hi banana start kar deti thi** — ab flow
  **two-phase** hai: Phase 1 me description messages **sirf details
  collect** karte hain (koi draft, koi command, koi agent loop nahi —
  deterministic summary reply, taaki AI rate-limited ho tab bhi kaam
  kare); **Finish** dabate hi Phase 2 me agent collected spec se
  commands banata hai (batches + /complete), phir token → verify →
  confirm → start.
- **(D) Ek message → do replies** — in-process causes fix: master +
  child handlers **exactly once** register hote hain (idempotency guard),
  `start_child` per-bot lock se serialize hota hai (do concurrent
  starts bhi ek hi live client chhodte hain), master start pe pending
  updates drop karta hai (Pyrogram me `drop_pending_updates` nahi hai —
  MTProto equivalent: current pts pe `GetState` + `GetDifference`, phir
  dispatcher queue drain), aur `/export` + `/import` commands `_texts`
  filter se exclude hain (warna command handler + text handler dono
  reply karte). NOTE: Railway redeploy ke dauraan purana + naya
  deployment kuch der dono poll kar sakte hain — wo environmental hai,
  khud khatam hota hai (2026-12-09 03:45 pe sirf ek ACTIVE deployment
  tha, overlap khatam).
- **(E) Data save** — har mutation turant disk pe save hoti hai
  (`Store.save` audit); create/delete/key-change ke baad **auto-backup**:
  `data.json` owner ko document ke roop me (max 10 min me ek baar);
  owner **`/export`** (data.json bhejta hai) + **`/import`** (data.json
  file pe reply karke restore; pehle wala data `data.json.bak-<time>`
  me save hota hai, phir child bots restart hote hain). ⚠️ Backup/export
  me bot tokens + AI keys hain — kabhi forward mat karo.

## v1.1.5 — Welcome editor, per-bot stats, keywords manager, broadcast targeting, block/unblock (2026-12-09)

Cycle 1 of the 30-min improvement loop. (v1.1.4 ke live-test bugfixes A–E
bhi isi release me hain — wo kabhi commit/push nahi hue the.)

- **✏️ Welcome editor** — My Bots → bot → Welcome: abhi ka welcome dikhta
  hai, naya bhejo (max 400 chars) — `/start` ka text bhi saath me badal
  jata hai, aur group welcome bhi wahi use karta hai.
- **📊 Per-bot Stats** — My Bots → bot → Stats: messages served, commands
  served (naye counters, har incoming message/command pe badhte hain),
  started-at (IST), ON/OFF, users, AI chat.
- **🔑 Keywords manager** — My Bots → bot → Keywords: keyword → reply
  pairs add karo (`keyword | reply` format, max 10 per bot, keyword ≤ 50
  chars, reply ≤ 300 chars), list dekho, ek-ek karke delete karo. Child
  bot keyword pehle check karta hai (AI chat se pehle, case-insensitive,
  whole-word match — "hi" "bhi" me fire nahi karta).
- **📣 Broadcast targeting** — Owner Panel → Broadcast: pehle target chuno —
  👥 All users / 🤖 Bot owners only / 🆕 Users with no bots — phir message
  likho, preview me target + count dikhta hai, sirf chune hue users ko jata
  hai, sent count bhi usi target ka hota hai.
- **🚫 Block / ✅ Unblock** — Owner Panel → Users → user: block karo to wo
  user master bot kuch bhi use nahi kar sakta — /start, message aur buttons
  pe sirf "aapko rok diya gaya hai" milta hai. Owner kabhi block nahi ho
  sakta. Unblock karte hi access wapas.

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
- **Agent loop aur child-bot AI chat dono** isi chain se chalte hain.
  v1.1.4 se: **agent loop** (master ka build agent) master ki keys se
  chalta hai, par **child-bot AI chat** sirf us bot ke owner ki apni
  per-bot key se chalti hai — master ki key kabhi child me nahi lagti.
  Total failure pe LAST asli error user ko dikhta hai — fake success nahi.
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
   File Store / Quiz / FAQ-Support) ya **Custom** se AI ko batao kaisa bot chahiye.
2. **Pehle sirf details do** — naam, kaam, commands batao. Is step me
   kuch banta nahi, sirf details collect hoti hain (summary dikhta hai).
3. **Finish** dabao — tab AI **agent ki tarah** banana start karti hai:
   commands **batches me** banati hai (pehle aadhe, phir baaki), har step
   pe progress batati hai, aur jab kaam poora ho jaye to **/complete**
   bhejti hai — tab loop ruk jata hai. Loop max **8 steps** tak chalta
   hai, kabhi infinite nahi.
4. BotFather token bhejo → token `getMe` se check hota hai
   → **Confirm** → tumhara bot turant live ✅
5. **🤖 My Bots** me bot chuno: **On/Off, Edit, ✏️ Welcome, 📊 Stats,
   🔑 Keywords, 🤖 AI Model, ⏰ Schedule, 👥 Users, API Key badlo, 🔑 AI Key, Logs, Delete**. Edit pe AI ko bot ki **poori details
   pehle** milti hain, phir tum bologe "ye change karo" aur AI agent ki
   tarah edit karegi — ho jaye to **Done** dabao. Stats me top 5 commands
   bhi dikhte hain; Welcome aur New user alert ke ON/OFF toggle aur
   🧹 Reset stats bhi yahin hain.
6. Har user **max 3 bots** bana sakta hai. Har screen pe **⬅️ Back** button hai.

## Child bot kya-kya karta hai (v1)

- Custom commands + text replies (`/start`, `/help`, apne commands)
- AI chat toggle (ON = anjaan messages ka AI jawab, Hinglish me) —
  **AI ke liye bot owner ki apni OpenRouter key chahiye** (My Bots →
  🔑 AI Key; bina key ke AI OFF rehta hai, master ki key kabhi nahi lagti)
- Welcome message (DM + naye group members) — ON/OFF toggle bhi hai;
  OFF ho to default greeting milta hai
- Replies pe inline URL buttons
- Keyword auto-replies (whole-word match)
- Owner-only `/broadcast` (child bot ke users ko)
- Owner-only `/stats` (users, messages)
- Naya user pehle baar message kare to owner ko alert DM (toggleable)
- Templates: 🤖 AI Chat Bot, 👋 Welcome Bot, 📁 File Store Bot,
  ❓ Quiz Bot, 🙋 FAQ / Support Bot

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

1. **v1.1.5 ka push + Railway redeploy** — v1.1.1 LIVE hai (Railway service
   `bot-maker`, deployment ACTIVE); v1.1.4 ke bugfixes + v1.1.5 features abhi
   local hi hain, deploy parent karega. Groq/Gemini keys optional hain — agar set karni hon to Railway
   vars me daalni hongi (parent karega, key values yahan nahi hain).
2. **Live test** — Sanji se: `/start` → New Bot flow → AI se baat → Finish.

## Tests

```bash
./venv/bin/python test_bot_maker.py
```

**1326 tests, sab pass** (do baar run karke verify kiya). Cover karte hain:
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
Chulbuli ke exact lists, agent loop chain se end-to-end bot banata hai),
**v1.1.4 regression** (Edit flow kabhi New Bot/token flow me nahi jata +
Done wapas le jata hai; description messages zero commands banate hain,
Finish hi build start karta hai; child AI chain master ki key kabhi use
nahi karta — per-bot key hi chalti hai, bina key ke AI OFF; master + child
handlers exactly once, do concurrent starts ek hi live client chhodte
hain, pending updates drop hote hain, `/export`/`/import` `_texts` se
exclude hain; har mutation disk pe save hoti hai, export/import round-trip
+ backup file, auto-backup 10-min throttle),
**v1.1.5** (welcome editor: welcome + /start sync, empty/too-long reject;
per-bot stats: message/command counters + IST started-at; keywords manager:
add/delete/max-10, keyword AI chat se pehle jeetta hai; broadcast targeting:
all/owners/no-bots split + targeted send sirf owners ko; block/unblock:
flag persist karta hai, owner kabhi block nahi hota, blocked user ko
/start, text aur buttons pe sirf polite notice milta hai),
**v1.1.6** (quiz + FAQ templates; per-bot AI model picker: bot ki pick
pehle, phir master default, master key kabhi use nahi hoti; scheduled
messages: strict HH:MM, max 3, tick ek din me ek hi baar bhejta hai, bina
live client ke mark nahi hota; per-bot users: upsert + naam refresh + 200
cap + legacy int migration, child route se record hota hai; export/import:
keywords/welcome/ai_model/schedules round-trip, caption me KB + bot count;
Delete confirm screen phir se dikhta hai),
**v1.1.7** (per-bot AI on/off: OFF pe keywords/commands chalte hain, AI
skip + polite fallback; display-name rename: 1–40 chars, My Bots list +
detail header me dikhta hai; AI language: Hinglish/Hindi/English, system
prompt me instruction judta hai, Hinglish pe kuch nahi judta; per-bot
broadcast: preview + count + Confirm, failures skip, no-users pe kuch nahi
bhejta; Backup now: force backup, non-owner blocked, throttle bypass),
**v1.1.8** (custom commands: add/list/delete, max-10, name validation +
reserved built-ins, /help me list hote hain, AI chat se pehle serve hote
hain; AI fallback reply: AI OFF ya AI error pe custom text, khaali pe
default; per-user cooldown: Off/10s/30s/60s, sirf AI chat pe, blocked
message window extend nahi karta, per-user timer, in-memory only; custom
/about: har bot pe /about, custom text ya default, /help me tabhi jab set
ho; All Bots overview: read-only summary — naam, status, users, messages,
owner-only + sirf Back button; export/import: chaaro naye fields
round-trip, purane bots ke liye backfill defaults),
**v1.1.9** (top-commands analytics: har served command `cmd_counts` me
gina jata hai — /start, /help, /about, custom, mention/case-insensitive —
Stats screen me top 5; new-user alert: pehli baar message pe owner ko DM
(naam + id + bot), dusri baar / toggle OFF / bot owner pe nahi, send fail
kabhi crash nahi karta, child-route end-to-end test hai; reset stats:
Confirm/Cancel screen, sirf counters zero hote hain, users/keywords
bache rehte hain, cancel pe kuch nahi badalta; welcome on/off: OFF pe
/start aur group welcome default greeting dete hain, ON pe custom wapas,
editor screen me status dikhta hai; broadcast history: owner broadcast
record hota hai (IST time + target + sent), max 5, newest pehle, khaali
pe "Koi broadcast abhi tak nahi hua", owner-only + sirf Back; export/
import: cmd_counts, new_user_alert, welcome_enabled round-trip + purane
bots ke liye backfill defaults),
**v1.1.10** (custom /help text: set/reset/max-500, custom text /help pe
jeetta hai, auto-help me /feedback list hota hai; per-bot restart:
Confirm/Cancel screen, sirf wahi bot restart hota hai, stats/users
bache rehte hain, start fail pe asli error, OFF bot pe OFF message,
dusra user restart nahi kar sakta; per-bot block/unblock: Users screen
se user tap → Block/Unblock toggle, blocked user ko sirf ek polite
notice milta hai — na user record, na counts, na alert — owner kabhi
block nahi hota, user row pe 🚫; child-bot /feedback: routing + owner
DM (naam + id + text) + feedback_count, send fail pe bhi count badhta
hai, AI OFF pe bhi chalta hai, cmd_counts me nahi gina jata; messages
today: IST date roll-forward, Stats screen pe "Aaj: N msgs" + Feedback
count, purane bots ke liye backfill; export/import: chaaro naye fields
round-trip + purane bots ke liye backfill defaults).

## Notes / limits (v1)

- Child bots ek hi process me chalte hain (in-memory sessions) — ek service
  pe sab. Heavy load ya bahut saare bots ke liye alag hosting sochni padegi.
- Logs **basic** hain: start/stop, errors, broadcast counts, last 20 entries.
  Live log streaming nahi hai.
- File Store template ek **starter** hai — asli file-save backend v1 me nahi hai.
- Child bot tokens `data.json` me save hote hain (bot chalane ke liye zaroori);
  kabhi log/print nahi hote. User BotFather `/revoke` se kabhi bhi band kar
  sakta hai.
- **Data backup (v1.1.4):** Railway Free pe koi volume nahi hai, isliye
  `data.json` container filesystem me hai — redeploy wipe kar sakta hai.
  Isliye har mutation turant save hoti hai, create/delete/key-change pe
  auto-backup owner ko jata hai (10 min throttle), aur owner `/export` +
  `/import` se manual backup/restore kar sakta hai. Backup/export file me
  tokens + AI keys hain — kabhi forward mat karo.
- **Per-bot AI keys (v1.1.4):** child bot ki AI sirf uske owner ki apni
  OpenRouter key se chalti hai — master ki key kabhi child me nahi lagti.
- Free-plan AI models kabhi 429 (rate limit) de sakte hain — tab chain agle
  model/provider pe fall through karta hai (429 wala model 60s skip hota
  hai); sab fail hon to asli error user ko dikhta hai.
- **AI live status (2026-12-09 ~03:45 IST, Railway logs):** v1.1.2
  deployment pe 144 AI lines me **zero** calls succeed hui — sab OpenRouter
  free models 429 de rahe the (Groq gpt-oss-120b 429, gpt-oss-20b 400/429).
  v1.1.3 ki refreshed model list se abhi tak koi successful AI call log
  nahi hui — live AI test baaki hai.
