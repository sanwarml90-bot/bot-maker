"""Bot Creater v1.1.18 — Telegram master bot that lets users create their own
bots by chatting with AI. No code, no hosting needed from the user.

Architecture (single process, one Railway service later):
  * Master bot: one Pyrogram Client, token from env MASTER_BOT_TOKEN.
  * Child bots: dynamic Pyrogram Clients with in-memory sessions, one per
    child token, started/stopped on demand from the master.
  * Data: local JSON store (path via env BOTMAKER_DATA_FILE), no database.
  * Owner Panel: owner-only (/panel + main-menu button) — dashboard, users,
    all bots, AI settings, broadcast, logs, maintenance, activity feed.

Secrets live ONLY in env vars — never in code, tests, docs or data files.
Child bot tokens are stored in data.json (needed to run them) and are NEVER
logged or printed; users can revoke them any time via @BotFather /revoke.

Run:  MASTER_BOT_TOKEN=... OPENROUTER_API_KEY=... API_ID=... API_HASH=... \
      python bot.py
"""

import asyncio
import ast
import copy
import io
import json
import logging
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from pyrogram import Client, filters, idle
from pyrogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

VERSION = "1.1.55"
MAX_BOTS_PER_USER = 3
MAX_AGENT_STEPS = 8
MAX_LOG_ENTRIES = 20
# v1.1.5 limits: welcome text, keyword auto-replies per bot.
MAX_WELCOME_LEN = 400
MAX_KEYWORDS_PER_BOT = 10
MAX_KEYWORD_LEN = 50
MAX_KEYWORD_REPLY_LEN = 300
# v1.1.6 limits: scheduled messages per bot, stored users per bot.
MAX_SCHEDULES_PER_BOT = 3
MAX_SCHEDULE_TEXT_LEN = 300
# (v1.1.54) Scheduled broadcasts per bot — same cap as daily
# schedules, so one bot can never queue an unbounded backlog.
MAX_SCHEDULED_BROADCASTS_PER_BOT = 3
CALC_MAX_LEN = 100
# v1.1.25: schedule repeat options (IST weekday of the due day).
# "daily" = every day (default, pre-v1.1.25 behaviour),
# "weekdays" = Mon–Fri only, "weekend" = Sat–Sun only.
# v1.1.31: "monthly" = the 1st of the month (IST) only.
# v1.1.34: "yearly" = 1 January (IST) only — the once-a-year
# analogue of monthly (no extra stored field needed).
# v1.1.38: "once" = sirf ek baar — fires at its HH:MM on the next
# due day, then auto-pauses (enabled=False) in the 60s loop, so it
# never sends again. A manual "Abhi bhejo" does NOT consume the
# one shot — it is a preview, like for every other repeat.
SCHEDULE_REPEAT_OPTIONS = {
    "daily": "Daily",
    "weekdays": "Weekdays",
    "weekend": "Weekend",
    "monthly": "Monthly",
    "yearly": "Yearly",
    "once": "Ek baar",
}
# v1.1.31: per-schedule send target — who gets the scheduled
# message. "all" = the bot's known users AND its tracked groups
# (default, so an old schedule keeps reaching its users and now
# also its groups), "users" = users only, "groups" = tracked
# groups only (bot["groups"], recorded on counted group messages).
# v1.1.37: "owner" = only the bot's owner, via the child bot's own
# DM — the owner never gets group posts from it, and no other
# user ever gets this schedule.
SCHEDULE_TARGET_OPTIONS = {
    "all": "All",
    "users": "Users only",
    "groups": "Groups only",
    "owner": "Sirf owner",
}
MAX_BOT_USERS = 200
# v1.1.7 limits: per-bot broadcast message, display name.
MAX_BOT_BROADCAST_LEN = 500
MAX_DISPLAY_NAME_LEN = 40
# v1.1.49 limits: bot rename (My Bots -> Naam badlo) — the bot's
# own stored name, 1-64 chars (longer than the display-name
# rename's 40, since this IS the bot's name everywhere).
MAX_BOT_NAME_LEN = 64
# v1.1.8 limits: custom commands, AI fallback reply, /about text.
MAX_CUSTOM_COMMANDS_PER_BOT = 10
MAX_CUSTOM_COMMAND_REPLY_LEN = 300
MAX_AI_FALLBACK_LEN = 300
MAX_ABOUT_LEN = 300
# v1.1.45 limits: child-bot /remind — minutes range, reminder text,
# active reminders per user per bot, and how long an overdue
# reminder stays before the 60s tick prunes it as expired.
MAX_REMINDERS_PER_USER = 5
REMINDER_MIN_MINUTES = 1
REMINDER_MAX_MINUTES = 1440
MAX_REMINDER_TEXT_LEN = 300
REMINDER_EXPIRY_HOURS = 24
MAX_REMINDERS_PER_BOT = 100
# v1.1.46 limits: child-bot /afk reason, /purge count, group notes
# (name length, text length, notes kept per bot).
MAX_AFK_REASON_LEN = 100
MAX_PURGE_COUNT = 50
MAX_NOTE_NAME_LEN = 20
MAX_NOTE_TEXT_LEN = 500
MAX_NOTES_PER_BOT = 50
# v1.1.24 limits: owner broadcast templates kept, max chars each.
MAX_BROADCAST_TEMPLATES = 3
MAX_BROADCAST_TEMPLATE_LEN = 500
# v1.1.9 limits: owner broadcast history entries kept.
MAX_BROADCAST_HISTORY = 5
MAX_TOP_COMMANDS_SHOWN = 5
# v1.1.10 limits: custom /help text, /feedback text per child bot.
MAX_HELP_LEN = 500
MAX_FEEDBACK_LEN = 300
# v1.1.47: same 300-char cap for /report as /feedback.
MAX_REPORT_LEN = 300
# (v1.1.55) Same 300-char cap for /suggest as /report — a
# suggestion is an idea for the owner, not a problem report.
MAX_SUGGEST_LEN = 300
# v1.1.11 limits: per-bot DM to one user (My Bots -> Users -> user).
MAX_USER_MESSAGE_LEN = 300
# v1.1.12 limits: per-bot owner note (My Bots -> Note), free text.
MAX_OWNER_NOTE_LEN = 200
# v1.1.43: per-user owner note (My Bots -> Users -> user) — same cap.
MAX_USER_NOTE_LEN = 200
# v1.1.13 limits: per-bot banned words (My Bots -> Banned words).
MAX_BANNED_WORDS_PER_BOT = 10
MAX_BANNED_WORD_LEN = 30
# v1.1.15 limits: feedbacks kept per bot + shown in the Owner
# Panel inbox, top users shown on the Stats screen.
MAX_FEEDBACKS_PER_BOT = 10
MAX_FEEDBACKS_SHOWN = 20
MAX_TOP_USERS_SHOWN = 5
# v1.1.15: per-bot AI creativity (temperature). Balanced = default
# (existing behaviour — the child AI call already used 0.7).
AI_CREATIVITY_OPTIONS = {"low": 0.3, "balanced": 0.7, "creative": 1.0}
AI_CREATIVITY_LABELS = {"low": "Low", "balanced": "Balanced",
                        "creative": "Creative"}
# -> Rules / Group Welcome), both max 300 chars like /about.
MAX_RULES_LEN = 300
MAX_GROUP_WELCOME_LEN = 300
# v1.1.44: max length for the per-bot group goodbye text — same
# 300 chars as the group welcome, same placeholder style.
MAX_GROUP_GOODBYE_LEN = 300
# v1.1.14: default group rules — the same text the Welcome template
# has always served for /rules, so existing Welcome bots behave
# exactly as before while every other bot gains /rules too.
DEFAULT_RULES_TEXT = (
    "📜 Group Rules:\n"
    "1. Respect sabki karo\n"
    "2. Spam mat karo\n"
    "3. Link share karne se pehle admin se poocho"
)
# v1.1.14: default group welcome (used when Group Welcome is ON but
# no custom text is set). {name} is replaced by the new member's
# first name, like the normal welcome text.
DEFAULT_GROUP_WELCOME_TEXT = (
    "Welcome {name}! 🎉 Group me swagat hai — "
    "rules ke liye /rules likho 🙂"
)
# v1.1.44: default group goodbye (used when Group Goodbye is ON
# but no custom text is set). {name} is replaced by the leaving
# member's first name, like the group welcome text.
DEFAULT_GROUP_GOODBYE_TEXT = (
    "👋 {name} group se chala gaya — alvida! Phir milenge 🙂"
)
# v1.1.16: fixed dice faces for the Game Bot template — /dice
# rotates through these (by message count), like /joke rotates
# through JOKES.
DICES = [
    "🎲 Dice gira — 1!",
    "🎲 Dice gira — 2!",
    "🎲 Dice gira — 3!",
    "🎲 Dice gira — 4!",
    "🎲 Dice gira — 5!",
    "🎲 Dice gira — 6!",
]
# v1.1.16: per-bot daily AI limit per user (replies per IST day).
# 0 = Off (default — existing behaviour, no limit).
DAILY_AI_LIMIT_OPTIONS = {0: "Off", 10: "10 / din", 25: "25 / din",
                          50: "50 / din"}
DAILY_AI_LIMIT_LABELS = {0: "Off", 10: "10 / din", 25: "25 / din",
                         50: "50 / din"}
# v1.1.16: polite notice a child-bot user gets when their per-day
# AI reply limit is used up (keywords/commands are never limited).
AI_DAILY_LIMIT_NOTICE = (
    "Aaj ke liye AI replies khatam ho gaye 🙂 kal phir se try karo"
)
# v1.1.16: per-bot broadcast history entries kept (same cap as the
# owner broadcast history, MAX_BROADCAST_HISTORY).
MAX_BOT_BROADCAST_HISTORY = 5
# v1.1.20: per-bot group anti-flood — max chat messages per user
# per 60 seconds in a group. "off" = no limit (default — existing
# behaviour); "5"/"10" cap AI-chat + keyword messages only.
GROUP_FLOOD_OPTIONS = {"off": "Off", "5": "5 / min", "10": "10 / min"}
GROUP_FLOOD_WINDOW_SEC = 60
# v1.1.20: per-bot welcome buttons (max 2 — shown on private /start
# below the quick buttons, and on the group welcome) and the 7-day
# message history kept for the Stats screen.
MAX_WELCOME_BUTTONS = 2
MAX_WELCOME_BUTTON_TEXT_LEN = 30
MAX_WELCOME_BUTTON_URL_LEN = 200
MAX_MSG_HISTORY_DAYS = 7
# v1.1.18: Owner Panel activity-feed entries kept (newest first).
MAX_ACTIVITY_ENTRIES = 20
# v1.1.26: Owner Panel recent-AI-errors entries kept (newest first)
# and the max length of the stored error text — the full error is
# never stored or logged, only the short first 80 chars.
MAX_RECENT_AI_ERRORS = 5
MAX_AI_ERROR_TEXT_LEN = 80
# v1.1.18: prompt the child Feedback quick button sends the user —
# tells them to type /feedback <text>.
CHILD_FEEDBACK_PROMPT = (
    "💬 Feedback bhejne ke liye likho:\n"
    "/feedback <apni baat> — jaise: /feedback bot bahut achha hai 🙂"
)
# v1.1.17: per-bot custom AI system prompt (My Bots -> AI Prompt).
# Empty / Reset = the built-in default prompt (ai_prompt).
MAX_AI_SYSTEM_PROMPT_LEN = 500
# v1.1.17: auto-backup interval picker (Owner Panel). 0 = Off (never
# auto-backup; "Backup now" still works anytime), default 24 hours.
AUTO_BACKUP_HOURS_OPTIONS = {0: "Off", 6: "6 ghante", 12: "12 ghante",
                             24: "24 ghante"}
DEFAULT_AUTO_BACKUP_HOURS = 24
# v1.1.17: per-bot broadcast "active users" window (days, by last_seen).
ACTIVE_USER_DAYS = 7
# v1.1.14: fixed jokes for the Joke Bot template — /joke rotates
# through these (by message count), so every /joke feels fresh
# without any AI call.
JOKES = [
    "😂 Teacher: Tum late kyun aaye?\nStudent: Sir, aapne hi kaha tha — 'time pe aana seekho', to main time seekhne gaya tha!",
    "😂 Ek aadmi doctor ke paas gaya: 'Doctor sahab, mujhe bhoolne ki bimari hai.'\nDoctor: 'Kab se hai?'\nAadmi: 'Kya kab se hai?'",
    "😂 Pati: Aaj khana bahut tasty bana hai!\nPatni: Sach me?\nPati: Haan... aaj tumne banaya hi nahi, bahar se aaya hai!",
    "😂 Ladka: Papa, exam me fail ho gaya.\nPapa: Koi baat nahi beta, fail hona bhi ek kala hai.\nLadka: To main kalakar hoon!",
    "😂 Wifi ka password kya hai?\n'12345678'\nArre, ye to bahut easy hai!\nHaan, isiliye to sabko pata hai!",
]
# v1.1.13: polite notice a child-bot user gets when their message
# contains a banned word (whole-word, case-insensitive match).
BANNED_WORD_NOTICE = "Ye shabd yahan allowed nahi hai 🙂"
# v1.1.12: per-bot quiet hours (IST). "off" = no quiet window (default);
# "22-08" = 22:00-08:00, "23-07" = 23:00-07:00. During the window the
# child bot ignores AI-chat messages and keyword replies.
QUIET_HOURS_OPTIONS = {
    "off": "Off",
    "22-08": "22:00–08:00",
    "23-07": "23:00–07:00",
}
# v1.1.11: per-bot AI reply length (max_tokens). Medium = default.
AI_LENGTH_OPTIONS = {"short": 150, "medium": 400, "long": 800}
AI_LENGTH_LABELS = {"short": "Short", "medium": "Medium", "long": "Long"}
# v1.1.10: reply a user gets after /feedback is accepted.
FEEDBACK_THANKS = "Shukriya! Feedback bhej diya ✅"
# v1.1.47: reply a user gets after /report is accepted (same
# shape as FEEDBACK_THANKS). A report is never stored or counted.
REPORT_THANKS = "Shukriya! Report bhej diya ✅"
# (v1.1.55) Reply a user gets after /suggest is accepted — same
# shape as REPORT_THANKS. A suggestion is never stored or
# counted, and it is forwarded with the word "Suggestion" so
# the owner can tell it apart from a /report.
SUGGEST_THANKS = "Shukriya! Suggestion bhej diya ✅"
# v1.1.47: polite notice a NON-owner gets on /stats (cycle-38
# log left this gap: they used to get "Ye command nahi hai").
STATS_OWNER_ONLY_NOTICE = "📊 /stats sirf bot ke owner ke liye hai 🙂"
# v1.1.10: polite notice a user blocked on ONE child bot gets instead
# of any reply from that bot (master-level BLOCKED_MSG se alag hai).
BOT_BLOCKED_MSG = "Is bot par aapko rok diya gaya hai 🙂"
# v1.1.21: polite notice a NON-owner gets from a bot whose private
# mode is ON — one notice per message, nothing else (no reply, no AI
# call, no counting, no user record, no alert). The owner is never
# blocked by it.
PRIVATE_MODE_NOTICE = "Ye bot private hai 🙂"
# v1.1.21: fixed quotes for the Quote Bot template — /quote rotates
# through these (by message count), like /joke rotates through JOKES.
QUOTES = [
    "📖 \"Mehnat hi safalta ki kunji hai — jo aaj mehnat karta hai, kal wo hi chamakta hai.\"",
    "📖 \"Waqt sabse bada ustaad hai — jo waqt ki kadar karta hai, waqt uski kadar karta hai.\"",
    "📖 \"Sapne wo nahi jo neend me aaye — sapne wo hain jo neend uda de.\"",
    "📖 \"Haar tab nahi hoti jab tum gir jate ho — haar tab hoti hai jab tum uthna chhod dete ho.\"",
    "📖 \"Chhoti soch se bade sapne kabhi poore nahi hote — soch badi rakho, kadam chhote rakho.\"",
]
# v1.1.22: fixed facts for the Fact Bot template — /fact rotates
# through these (by message count), like /quote rotates through QUOTES.
FACTS = [
    "🧠 Rochak tathya: Madhumakkhi (honey bee) ek din me 5,000 tak phoolon par ja sakti hai — aur uske pankh ek second me 200 baar phadphadate hain!",
    "🧠 Rochak tathya: Octopus ke 3 dil hote hain — aur uska khoon neela hota hai, kyunki usme copper-based hemocyanin hota hai!",
    "🧠 Rochak tathya: Bharat me duniya ka sabse bada dak (postal) network hai — 1.5 lakh se zyada post offices!",
    "🧠 Rochak tathya: Chandrama (Moon) har saal Dharti se 3.8 cm door ja raha hai — bahut dheere, par har saal!",
    "🧠 Rochak tathya: Aapki naak 1 trillion alag-alag khushbu pehchan sakti hai — insaan ki soonghne ki shakti bahut tez hoti hai!",
]
# v1.1.23: fixed recipes for the Recipe Bot template — /recipe
# rotates through these (by message count), like /fact rotates
# through FACTS.
RECIPES = [
    "🍳 Masala Maggi: Pani ubalo, Maggi + masala daalo, 2 min pakao — upar se kata pyaaz aur hari mirch daalo. Taiyaar! 😋",
    "🍳 Aloo Paratha: Uble aloo me namak-mirch milao, aate me bharo, tave pe sekho — makkhan ke saath khao! 😋",
    "🍳 Poha: Poha dho kar 5 min rakh do, kadhai me rai-jeera ka tadka, pyaaz-mirch, haldi — upar se nimbu nichodo. Bas! 😋",
    "🍳 Egg Bhurji: Ande phodo, pyaaz-tamatar-mirch ke saath kadhai me bhuno — bread ke saath khao! 😋",
    "🍳 Dal Tadka: Arhar dal ubalo, ghee me lehsun-lal mirch ka tadka lagao — chawal ke saath khao! 😋",
]
# v1.1.24: fixed stories for the Story Bot template — /story
# rotates through these (by message count), like /recipe rotates
# through RECIPES.
STORIES = [
    "📜 Ek baar ek chhota sa gaon tha, jahan ek buddha ped khada tha. Log kehte the — jo bhi us ped ke neeche baithkar sach bolta hai, uski manokamna poori hoti hai. Ek din ek ladka sach bolkar wahan se muskurata hua gaya... aur gaon bhar me ye kahani mashhoor ho gayi. 🙂",
    "📜 Ek chhoti chidiya roz subah gaana gati thi. Ek din toofan aaya, ped gir gaya — par chidiya ne haar nahi mani. Usne naye ped par ghonsla banaya aur phir se gaana shuru kar diya. Sabak: mushkil aaye to rukna nahi, phir se shuru karo! 🙂",
    "📜 Raja ke darbar me ek buddha aaya aur bola — 'Mujhe sabse keemti cheez chahiye.' Raja ne sona-chandi diya, par buddha muskuraya: 'Sabse keemti cheez waqt hai, jo kabhi wapas nahi aata.' Raja ne us din se waqt ki kadar karna seekh liya. 🙂",
    "📜 Do dost — ek ameer, ek gareeb. Ameer dost ne ek din gareeb dost ki madad chhupkar ki, kyunki asli dosti dikhawa nahi, dil se hoti hai. Gareeb dost ko jab sach pata chala, uski aankhon me aansu the — dosti hi sabse badi daulat hai. 🙂",
    "📜 Ek kisan ke paas ek jadui beej tha. Usne use boya, roz paani diya — par saal bhar kuch nahi uga. Kisan ne haar nahi mani. Agle saal ek din achanak ek bada ped nikla, jis par sunehri phal lage the. Sabak: sabr ka phal hamesha meetha hota hai! 🙂",
]
# v1.1.25: fixed riddles for the Riddle Bot template — /riddle
# rotates through these (by message count), like /story rotates
# through STORIES.
RIDDLES = [
    "🧩 Paheli: Main bina pairon ke chalti hoon, bina munh ke bolti hoon — batao main kaun? Jawab: Chhaya (shadow)! 🙂",
    "🧩 Paheli: Jitna nikaalo, utna hi badhta hai — batao ye kya hai? Jawab: Gaddha (hole)! 🙂",
    "🧩 Paheli: Mere paas chabiyan hain par koi taala nahi khulta — batao main kaun? Jawab: Keyboard! 🙂",
    "🧩 Paheli: Main hamesha aata hoon, par kabhi rukta nahi — batao main kaun? Jawab: Waqt (time)! 🙂",
    "🧩 Paheli: Khaali pet khata hoon, peeta hoon to mar jata hoon — batao main kaun? Jawab: Aag (fire)! 🙂",
]
# v1.1.26: fixed health tips for the Health Bot template — /workout
# rotates through these (by message count), like /riddle rotates
# through RIDDLES.
HEALTH_TIPS = [
    "🏋️ Health tip: Roz 30 minute tez chalo — dil strong rehta hai, wazan control me rehta hai, aur neend bhi achhi aati hai! 🙂",
    "🏋️ Health tip: Subah khaali pet 2 glass gunguna paani piyo — pet saaf rehta hai aur din bhar energy rehti hai! 🙂",
    "🏋️ Health tip: Har ghante 5 minute khade ho kar stretch karo — baithne se kamar dard nahi hoga, khoon ka daur bhi sahi rahega! 🙂",
    "🏋️ Health tip: Raat ko sone se 1 ghanta pehle phone band karo — neend gehri aayegi, subah fresh uthoge! 🙂",
    "🏋️ Health tip: Roz ek katori daal + ek sabzi + ek roti ka santulan rakho — protein aur fibre dono milenge, sehat bani rahegi! 🙂",
]
# v1.1.27: fixed birthday wishes for the Birthday Bot template —
# /birthday rotates through these (by message count), like
# /workout rotates through HEALTH_TIPS.
BIRTHDAY_WISHES = [
    "🎂 Janmdin mubarak! 🎉 Tumhare is khaas din pe dher saari khushiyan, sehat aur safalta mile — cake khao, muskurate raho! 🎂",
    "🎂 Happy Birthday! 🎉 Aaj ka din sirf tumhara hai — jo chaaho wo mile, har sapna poora ho! 🎁",
    "🎂 Janmdin ki bahut-bahut shubhkamnayein! 🎉 Naya saal nayi khushiyan laye, har din cake jaisa meetha ho! 🍰",
    "🎂 Birthday mubarak ho! 🎉 Aaj haso, khelo, cake khao — aur yaad rakho, tum sabse khaas ho! 🎈",
    "🎂 Janmdin mubarak! 🎉 Upar wala tumhe lambi umar, achhi sehat aur dher saara pyaar de! 🎂",
]
# v1.1.28: fixed travel tips for the Travel Bot template —
# /trip rotates through these (by message count), like
# /birthday rotates through BIRTHDAY_WISHES.
TRAVEL_TIPS = [
    "✈️ Travel tip: Trip se pehle apne saare documents — ID, tickets, hotel booking — ek folder me rakh lo, aur ek photocopy alag bag me bhi rakhna. Safe raho! 🙂",
    "✈️ Travel tip: Nayi jagah pe local khana zaroor try karo — street food se lekar wahan ki famous dish tak, swad hi asli trip hota hai! 😋",
    "✈️ Travel tip: Safar me hamesha ek power bank, paani ki bottle aur thoda cash saath rakho — network ya ATM na mile to bhi kaam chal jaye! 🙂",
    "✈️ Travel tip: Subah jaldi nikalna — bheed kam milti hai, photos achhe aate hain, aur din bhar ghumne ka time zyada milta hai! 🌞",
    "✈️ Travel tip: Trip ka budget pehle se tay kar lo — khana, rehne aur ghumne ke liye alag-alag kharcha likh lo, to trip ke end me surprise nahi hoga! 🙂",
]
# v1.1.29: fixed cricket facts/tips for the Cricket Bot
# template — /cricket rotates through these (by message count),
# like /trip rotates through TRAVEL_TIPS.
CRICKET_FACTS = [
    "🏏 Cricket fact: Cricket ki shuruaat 16th century me England me hui thi — pehle ye sirf bachchon ka khel tha, aaj duniya ka doosra sabse popular khel hai! 🏏",
    "🏏 Cricket tip: Batting me footwork sabse zaroori hai — ball ko dekh kar pair aage-peeche karo, to shot timing apne aap behtar ho jayegi! 💪",
    "🏏 Cricket fact: Ek ODI match me sabse zyada run 400+ bhi ban chuke hain — aur T20 me to 200+ run aam baat hai! Sixer maarna bhi ek kala hai! 😎",
    "🏏 Cricket tip: Fielding me catch pakadne ke liye haath naram rakho — ball ko haath me aane do, phir dheere se band karo. Dropped catch match badal deta hai! 🙂",
    "🏏 Cricket fact: Sachin Tendulkar ne international cricket me 100 centuries banayi hain — ye record aaj tak koi nahi tod paya! 🏆",
]
# v1.1.30: fixed movie facts/recommendations for the Movie Bot
# template — /movie rotates through these (by message count),
# like /cricket rotates through CRICKET_FACTS.
MOVIE_FACTS = [
    "🎬 Movie fact: Bollywood ki pehli talkie film 'Alam Ara' thi — 1931 me release hui thi, usi ke saath Indian cinema me awaaz aa gayi thi! 🎥",
    "🎬 Movie tip: Film dekhne se pehle uska genre jaan lo — comedy mood me hai to light film chuno, thriller raat ko aur mazedaar lagta hai! 🍿",
    "🎬 Movie fact: Duniya me sabse zyada films har saal India me banti hain — Bollywood, Tollywood aur dusri industries mil kar saal me 1500+ films banati hain! 🎞️",
    "🎬 Movie tip: Achhi film ke baad uska music aur behind-the-scenes bhi dekho — film ki kahani aur bhi gehra lagne lagti hai! 🎵",
    "🎬 Movie fact: 'Sholay' (1975) Indian cinema ki sabse iconic films me se ek hai — iske dialogues aaj bhi har koi bol sakta hai! 😎",
]
# v1.1.31: fixed tech tips for the Tech Bot template — /tech
# rotates through these (by message count), like /movie rotates
# through MOVIE_FACTS.
TECH_TIPS = [
    "💻 Tech tip: Apne phone aur laptop ka software hamesha update rakho — updates me security fixes hote hain jo tumhara data safe rakhte hain! 🔒",
    "💻 Tech tip: Password har jagah alag rakho aur mushkil banao — ek hi password sab jagah use karna sabse badi galti hai! 🔑",
    "💻 Tech tip: Phone slow lag raha hai to pehle storage check karo — bhar gaya storage phone ko bahut slow kar deta hai, purani files delete karo! 📱",
    "💻 Tech tip: Public Wi-Fi pe kabhi banking ya important login mat karo — free Wi-Fi pe tumhara data chori ho sakta hai! ⚠️",
    "💻 Tech tip: Laptop ki battery zyada chalani hai to screen brightness kam rakho aur background me chal rahe heavy apps band karo! 🔋",
]
# v1.1.32: fixed motivational lines for the Motivation Bot
# template — /motivate rotates through these (by message count),
# like /tech rotates through TECH_TIPS. The template itself has
# existed since early on, but /motivate was one fixed text; now
# every /motivate shows the next line.
MOTIVATION_LINES = [
    "💪 Yaad rakho: chhote kadam bhi aage badhte hain.\nAaj ek chhota sa kaam poora karo — kal khud pe garv hoga! 🙂",
    "🔥 Haar tab hoti hai jab tum ruk jate ho — chalte raho, manjil khud paas aa jayegi. Tum me wo baat hai! 💪",
    "🌟 Sapne bade rakho, mehnat usse badi — jo aaj mushkil lag raha hai, wahi kal tumhari kahani banega! 🙂",
    "💛 Thak gaye ho? Rukna mat, bas saans lo — ek chhota break lo, phir dobara shuru karo. Tum kar sakte ho! 🌈",
    "🚀 Aaj ka ek chhota kadam kal ki badi jeet hai — shuruaat kar di, to aadhi jeet already tumhari hai! 🎉",
]
# v1.1.36: fixed offers for the Shopping Bot template — /offer
# rotates through these (by message count), like /joke rotates
# through JOKES. OFFERS[0] is the same offer the welcome text
# mentions (Kurta ₹499), so the first /offer matches the greeting.
OFFERS = [
    "🛍️ Aaj ki offer: Kurta sirf ₹499! Limited stock — jaldi karo 🙂",
    "🛍️ Aaj ki offer: Sneakers pe 40% OFF — sirf ₹1,199! Offer aaj raat tak.",
    "🛍️ Aaj ki offer: 2 T-shirts lo, 1 FREE — combo sirf ₹799! 🙂",
    "🛍️ Aaj ki offer: Watches pe flat 50% OFF — starting ₹999!",
    "🛍️ Aaj ki offer: Jeans sirf ₹699 + FREE delivery — aaj hi order karo! 🛒",
]
# v1.1.37: fixed weather tips for the Weather Bot template —
# /weather rotates through these (by message count), like /offer
# rotates through OFFERS. WEATHER_TIPS[0] is the same tip the
# welcome text mentions (halki baarish + chhata), so the first
# /weather matches the greeting.
WEATHER_TIPS = [
    "🌤️ Aaj ka mausam: halki baarish ho sakti hai — chhata saath rakho ☔",
    "☀️ Aaj garmi rahegi — paani zyada piyo aur dhoop me topi pehno 🙂",
    "❄️ Aaj thand badhegi — garam kapde pehno aur adrak wali chai piyo ☕",
    "🌬️ Aaj hawa tez chalegi — kapde sukhane ke liye achha din hai 🙂",
    "🌦️ Mausam badal raha hai — subah thand, dopahar garmi; halki jacket saath rakho!",
]
# v1.1.38: fixed bhajan lines for the Bhakti Bot template —
# /bhajan rotates through these (by message count), like /weather
# rotates through WEATHER_TIPS. BHAJAN_LINES[0] is the same line
# the welcome text mentions (Ganesh vandana), so the first
# /bhajan matches the greeting.
BHAJAN_LINES = [
    "🙏 Ganpati Bappa Morya! 🙏\nVakratunda Mahakaya, Surya Koti Samaprabha — Ganesh ji ki kripa sab par bani rahe! 🌺",
    "🙏 Om Namah Shivaya! 🕉️\nHar Har Mahadev — Bholenath ki kripa se aaj ka din shubh ho! 🌿",
    "🙏 Jai Shri Krishna! 🦚\nRadhe Radhe — Kanha ji ki bansuri ki dhun man ko shanti de! 💛",
    "🙏 Jai Mata Di! 🌺\nMaa Durga ki kripa se ghar me sukh-shanti bani rahe! 🔱",
    "🙏 Ram Ram! 🏹\nJai Shri Ram — Maryada Purushottam ki kripa sab par bani rahe! 🙏",
]
# v1.1.39: fixed sports lines for the Sports Bot template —
# /match rotates through these (by message count), like /bhajan
# rotates through BHAJAN_LINES. SPORTS_LINES[0] is the same line
# the welcome text mentions (warm-up tip), so the first /match
# matches the greeting. NOTE: the Cricket Bot template (v1.1.29)
# already covers cricket alone (keywords cricket/score/match/khel
# + /cricket) — this Sports Bot is NOT a rebuild of it: it adds
# football (no template covered football) and the /match command,
# mixing cricket + football lines; the shared keywords are fine
# because templates are a per-bot choice.
SPORTS_LINES = [
    "⚽ Khel se pehle warm-up zaroor karo — 10 minute ki stretching chot se bachati hai! 💪",
    "🏏 Cricket fact: Ek ODI match me sabse zyada team total 498 runs hai — England ne Netherlands ke khilaf banaya tha!",
    "⚽ Football fact: Duniya ka sabse purana football club Sheffield FC hai — 1857 me bana tha! 🏆",
    "🏏 Cricket tip: Ballebaaz ki nazar hamesha ball par honi chahiye — aakhri moment tak ball ko dekho! 👀",
    "⚽ Roz 30 minute khelna sehat ke liye best hai — dimaag bhi fresh rehta hai! 🏃",
]
# v1.1.40: fixed English words for the English Bot template —
# /word rotates through these (by message count), like /match
# rotates through SPORTS_LINES. ENGLISH_WORDS[0] is the same word
# the welcome text mentions (Apple — Seb), so the first /word
# matches the greeting. NOTE: the Study Bot template (v1.1.13)
# already covers study/padhai/exam keywords + /tip — this English
# Bot is NOT a rebuild of it: it teaches one English word a day
# with its Hindi meaning (no template covered English learning)
# and /word is a new command.
ENGLISH_WORDS = [
    "🇬🇧 Word: Apple — Seb 🍎\n\"Apple\" matlab Seb — roz ek seb khana sehat ke liye achha hota hai!",
    "🇬🇧 Word: Book — Kitaab 📚\n\"Book\" matlab Kitaab — roz 10 page kitaab padho, English strong hogi!",
    "🇬🇧 Word: Happy — Khush 😊\n\"Happy\" matlab Khush — aaj khush raho, kal bhi khush raho!",
    "🇬🇧 Word: Water — Paani 💧\n\"Water\" matlab Paani — din me 8 glass paani piyo!",
    "🇬🇧 Word: Friend — Dost 🤝\n\"Friend\" matlab Dost — achha dost zindagi ki sabse badi daulat hai!",
]
# v1.1.41: fixed GK question+answer lines for the GK Bot
# template — /gk rotates through these (by message count), like
# /word rotates through ENGLISH_WORDS. GK_LINES[0] is the same
# question the welcome text mentions (Bharat ki rajdhani), so
# the first /gk matches the greeting. NOTE: the Fact Bot
# template (v1.1.22) already covers facts (/fact + facts list)
# — this GK Bot is NOT a rebuild of it: it asks a question and
# gives its answer (sawal + jawab), /gk is a new command, and
# the keywords are gk / general knowledge / sawal / jawab.
GK_LINES = [
    "🧠 GK Sawal: Bharat ki rajdhani kya hai?\nJawab: New Delhi 🇮🇳",
    "🧠 GK Sawal: Bharat ka rashtriya pashu kaun sa hai?\nJawab: Bengal Tiger 🐅",
    "🧠 GK Sawal: Taj Mahal kahan hai?\nJawab: Agra, Uttar Pradesh 🕌",
    "🧠 GK Sawal: Bharat ka sabse bada rajya kaun sa hai?\nJawab: Rajasthan (kshetrafal ke hisab se) 🗺️",
    "🧠 GK Sawal: Computer ka janak kise kaha jata hai?\nJawab: Charles Babbage 💻",
]
# v1.1.42: fixed festival wishes for the Festival Bot template
# — /wish rotates through these (by message count), like /gk
# rotates through GK_LINES. FESTIVAL_WISHES[0] is the same wish
# the welcome text mentions (Diwali — roshni), so the first /wish
# matches the greeting. NOTE: the Birthday Bot template (v1.1.27)
# already covers birthday wishes (/birthday + wish list) — this
# Festival Bot is NOT a rebuild of it: it covers festival
# greetings (Diwali / Eid / Holi / Christmas / Rakhi), /wish is
# a new command, and the keywords are festival words.
FESTIVAL_WISHES = [
    "🎉 Diwali ki shubhkamnayein! 🪔 Ghar me sukh, shanti aur roshni bani rahe — Happy Diwali! ✨",
    "🌙 Eid Mubarak! Allah aapko sehat, khushi aur barkat de — Eid ki dher saari shubhkamnayein! 🤲",
    "🎨 Holi ki shubhkamnayein! Rangon ka tyohar aapki zindagi me khushiyan bhare — Happy Holi! 🌈",
    "🎄 Merry Christmas! Santa aapke liye khushiyan aur tohfe laye — Christmas ki shubhkamnayein! 🎅",
    "🎀 Raksha Bandhan ki shubhkamnayein! Bhai-behen ka pyaar hamesha bana rahe — Happy Rakhi! 🤗",
]
# v1.1.43: fixed animal facts for the Pet Bot template — /pet
# rotates through these (by message count), like /wish rotates
# through FESTIVAL_WISHES. PET_FACTS[0] is the same fact the
# welcome text mentions (kutta — wafadar dost), so the first /pet
# matches the greeting. NOTE: this is NOT a rebuild of any earlier
# template — no earlier template covers pet/animal facts (/pet is
# a new command, and pet / janwar / kutta / billi are new keywords).
PET_FACTS = [
    "🐶 Kutta duniya ka sabse wafadar dost hai — woh apne malik ki khushboo 10,000 guna behtar soongh sakta hai! 👃",
    "🐱 Billi din me 16 ghante tak soti hai — aur woh apni moonchhon se ye naap leti hai ki kisi jagah se guzar sakti hai ya nahi! 😴",
    "🐘 Haathi apne pairon se zameen ke halke kampan mehsus kar sakta hai — kilometres door se bhi! 👣",
    "🐬 Dolphin apna naam rakhti hai — har dolphin ki ek khaas seeti hoti hai jisse use bulaya jata hai! 🌊",
    "🦉 Ullu apna sir 270 degree tak ghuma sakta hai — isiliye use raat ka raja kehte hain! 🌙",
]
# v1.1.44: fixed nature facts for the Nature Bot template — /nature
# rotates through these (by message count), like /pet rotates
# through PET_FACTS. NATURE_FACTS[0] is the same fact the welcome
# text mentions (ped — 4 logon jitni oxygen), so the first /nature
# matches the greeting. NOTE: this is the SUBSTITUTE for the
# briefed News Bot template — the News Bot ALREADY EXISTS (v1.1.6:
# "news" key, /news command, keywords news / khabar / headline /
# taaza, pinned by tests), so it was NOT rebuilt; this Nature Bot
# is the same-kind replacement (new command /nature, new keywords
# nature / prakriti / ped / paudha / jungle — no earlier template
# covers nature facts).
NATURE_FACTS = [
    "🌳 Ped ek din me utni oxygen deta hai jitni 4 logon ko chahiye hoti hai — ped lagao, saans bachao! 🌿",
    "🌸 Phool sirf khubsurti ke liye nahi khilte — woh madhumakhiyon ko bula kar prakriti ka kaam karte hain! 🐝",
    "🌧️ Baarish ki khushboo ka naam hai Petrichor — sookhi mitti par pehli boond girte hi ye mehak uthti hai! 💧",
    "🦋 Titli ke pankhon par rang nahi hota — chhote-chhote kanon se roshni aise murti hai ki rang dikhta hai! ✨",
    "🌊 Samundar duniya ki aadhi se zyada oxygen banata hai — pedon se bhi zyada! 🐠",
]
# v1.1.45: fixed fitness tips for the Fitness Bot template —
# /workout rotates through these (by message count), like /nature
# rotates through NATURE_FACTS. FITNESS_TIPS[0] is the same tip
# the welcome text mentions (paani — 8 glass), so the first
# /workout matches the greeting. NOTE: the Health Bot template
# (v1.1.26) already covers sehat tips (/workout + keywords sehat
# / health / exercise / yoga) — this Fitness Bot is NOT a rebuild
# of it: it covers workouts + diet (new keywords fitness / diet /
# workout, new /tip command, new FITNESS_TIPS list). /workout is
# the shared rotating command — it reads health_tips first and
# falls back to fitness_tips (see route_child_message), so a
# Fitness bot rotates its own list and a Health bot keeps its own.
FITNESS_TIPS = [
    "💪 Fitness tip: Roz 8 glass paani piyo — paani muscles ko fresh rakhta hai aur thakan door karta hai! 🥤",
    "🏃 Fitness tip: Roz 30 minute tez chalo — dil mazboot hota hai aur wazan bhi control me rehta hai! 👟",
    "🧘 Fitness tip: Subah 10 minute stretching karo — body flexible rehti hai aur dard kam hota hai! 🤸",
    "🥗 Fitness tip: Khane me hari sabzi aur daal zaroor rakho — protein se muscles bante hain! 🍲",
    "😴 Fitness tip: Roz 7–8 ghante ki neend lo — neend me hi muscles recover hote hain! 🛌",
]
# v1.1.47: fixed romantic lines for the Love Bot template —
# /love rotates through these (by message count), like /workout
# rotates through FITNESS_TIPS. LOVE_LINES[0] is the same line
# the welcome text mentions (pyaar ek ehsaas), so the first /love
# matches the greeting. NOTE: no earlier template covers love /
# romance (/love is a new command, and love / pyaar / mohabbat /
# dil are new keywords) — this is NOT a rebuild of anything.
LOVE_LINES = [
    "❤️ Pyaar ek ehsaas hai — jo dil se dil tak pahunchta hai! 💕",
    "💌 Dil ka raasta seedha hota hai — bas sachha hona chahiye! 💖",
    "🌹 Gulab ki tarah pyaar bhi khilta hai — dheere dheere, par poora! 🌹",
    "💞 Pyaar me jeet haar nahi hoti — bas dil ki baat hoti hai! ✨",
    "💘 Aaj ka din pyaar bhara ho — kisi ko muskura do! 😊",
]
# v1.1.48: fixed car tips for the Car Bot template —
# /car rotates through these (by message count), like /love
# rotates through LOVE_LINES. CAR_TIPS[0] is the same tip the
# welcome text mentions (seat belt), so the first /car matches
# the greeting. NOTE: no earlier template covers cars / driving
# (/car is a new command, and gaadi / car / bike / petrol are
# new keywords) — this is NOT a rebuild of anything.
CAR_TIPS = [
    "🚗 Gaadi ka pehla niyam: Seat belt hamesha lagao — chhoti si aadat, badi suraksha! 🛡️",
    "⛽ Petrol bachana hai? Halke accelerator se chalao — tez-tez brake se petrol zyada kharch hota hai! 💰",
    "🛠️ Gaadi ki servicing time pe karwao — engine lamba chalega aur kharcha kam aayega! 🔧",
    "🛞 Tyre ka hawa (pressure) har hafte check karo — sahi pressure se mileage badhta hai! 📈",
    "🌧️ Baarish me gaadi dheere chalao — geeli sadak pe brake zyada doori leti hai! ⚠️",
]
# v1.1.49: fixed job tips for the Job Bot template —
# /job rotates through these (by message count), like /car
# rotates through CAR_TIPS. JOB_TIPS[0] is the same tip the
# welcome text mentions (interview), so the first /job matches
# the greeting. NOTE: no earlier template covers jobs / career /
# interviews (/job is a new command, and naukri / job / career /
# interview are new keywords) — this is NOT a rebuild of anything.
JOB_TIPS = [
    "💼 Interview ka pehla niyam: Company ke baare me pehle se padh kar jao — taiyaari hi confidence hai! 🎯",
    "📝 CV ek page me rakho — sirf kaam ki baatein likho, lambi kahani nahi! ✍️",
    "🗣️ Interview me sach bolo — jo nahi aata, seedha 'seekh lunga' kaho, jhooth mat bolo! 🙂",
    "⏰ Interview ke liye 10 minute pehle pahuncho — late pahunchna pehli galti hoti hai! ⏱️",
    "🤝 Interview ke baad 'Dhanyavaad' bolna mat bhoolo — chhoti si baat, bada asar! ✨",
]
# v1.1.50: Anime Bot's fixed pick list — /anime rotates through
# ANIME_LINES. ANIME_LINES[0] is the same pick the welcome text
# mentions (Death Note), so the first /anime matches the greeting.
# NOTE: no earlier template covers anime / manga / otaku (/anime is
# a new command, and anime / manga / otaku / naruto are new
# keywords) — this is NOT a rebuild of anything.
ANIME_LINES = [
    "🎌 Anime dekhna shuru karna hai? Death Note se shuru karo — dimag hila dene wala thriller hai! 🧠",
    "⚔️ Action pasand hai? Demon Slayer dekho — animation itna sundar hai, aankhein nahi hatengi! 🔥",
    "😂 Comedy chahiye? One Punch Man — Saitama ek mukke me sab khatam! 💪",
    "🌸 Emotional story? Your Name (Kimi no Na wa) — aankhon me aansu aa jayenge! 💧",
    "🗡️ Lambi series chahiye? Naruto — 720 episodes ka safar, ninja ki kahani! 🍥",
]
# v1.1.52: Friendship Bot's fixed line list — /friend rotates
# through FRIENDSHIP_LINES. FRIENDSHIP_LINES[0] is the same line
# the welcome text mentions, so the first /friend matches the
# greeting. NOTE: no earlier template covers friendship / dosti /
# yaar (/friend is a new command, and dosti / friend / yaar / dost
# are new keywords) — this is NOT a rebuild of anything.
FRIENDSHIP_LINES = [
    "🤝 Dosti wo daulat hai jo kabhi kam nahi hoti — dost ho to har raasta aasan lagta hai! 🙂",
    "💛 Sachha dost wahi jo mushkil me saath khada ho — baaki sab to bheed hai! 🤗",
    "😄 Yaar, hasi to dosti ki pehchan hai — ek joke sunao, mood ban jayega! 🎉",
    "🌟 Dost wo sitara hai jo andhere me bhi raasta dikhata hai — tumhare dost tumhare saath hain! ✨",
    "☕ Dosti aur chai — dono jitni purani, utni hi behtareen! Ek cup chai, dost ke saath! 🙂",
]
# v1.1.53: Meme Bot's fixed meme list — /meme rotates through
# MEME_LINES. MEME_LINES[0] is the same meme the welcome text
# mentions, so the first /meme matches the greeting. NOTE: no
# earlier template covers meme / hasi / funny (/meme is a new
# command, and meme / hasi / funny / hansi are new keywords) —
# this is NOT a rebuild of anything.
MEME_LINES = [
    "😂 Jab teacher kahe \"kal test hai\" aur tumne kuch padha hi nahi ho — wahi moment! 📚",
    "🤣 Dost: \"Bhai, paise udhaar de\" — Main: \"Mere paas to khud ke liye bhi nahi hai!\" 💸",
    "😄 Jab WiFi band ho jaye aur ghar wale kahein \"padhai karo\" — zindagi ka sabse bada dukh! 📶",
    "😜 Exam me jo sawal aaye, wo to kabhi padha hi nahi — baki sab yaad tha! 📝",
    "🙃 Mummy: \"Beta, ek kaam kar do\" — Main: \"Abhi aaya\" — 3 ghante baad bhi wahi \"abhi\"! 🏠",
]
DEFAULT_ABOUT_TEXT = "Ye bot Bot Creater se bana hai 🤖"
# v1.1.8: per-user AI-chat cooldown (seconds). 0 = Off.
COOLDOWN_OPTIONS = (0, 10, 30, 60)
COOLDOWN_LABELS = {0: "Off", 10: "10 sec", 30: "30 sec", 60: "60 sec"}
COOLDOWN_NOTICE = (
    "Thoda ruk jao 🙂 Thodi der me dobara try karo."
)
# v1.1.7: per-bot AI reply language. Hinglish = default (existing
# behaviour — DEFAULT_AI_PROMPT already says Hinglish). Hindi/English
# append a language instruction to the child bot's system prompt.
AI_LANGS = {
    "hinglish": "Hinglish",
    "hindi": "Hindi",
    "english": "English",
}
AI_LANG_INSTRUCTION = {
    "hinglish": "",
    "hindi": "Reply in Hindi (Devanagari script).",
    "english": "Reply in English.",
}
# v1.1.13: per-bot AI tone. Friendly = default (existing behaviour —
# the default prompt already says friendly). Funny/Formal append a
# tone instruction to the child bot's system prompt.
AI_TONES = {
    "friendly": "Friendly",
    "funny": "Funny",
    "formal": "Formal",
}
AI_TONE_INSTRUCTION = {
    "friendly": "",
    "funny": "Be playful and funny — use light jokes and a cheeky, humorous tone.",
    "formal": "Be polite and formal — use respectful, professional language.",
}
# v1.1.7: polite fallback when a child bot's AI is switched OFF —
# keywords/commands still work, only AI chat is skipped.
AI_OFF_FALLBACK = (
    "Is bot ki AI abhi OFF hai 🙂 Owner se kaho My Bots se AI ON kare."
)
# All schedule times are IST (the users' timezone).
IST = timezone(timedelta(hours=5, minutes=30))

# Owner Panel: owner-only. Env override, default Sanji.
OWNER_ID = int(os.environ.get("OWNER_ID", "7966027018"))

# Default AI prompt for new child bots (owner can change/reset in the panel).
DEFAULT_AI_PROMPT = (
    "You are a friendly Telegram bot. Reply in short, simple "
    "Hinglish (Hindi in Roman letters), 1-2 lines."
)

# AI providers — Chulbuli's EXACT setup (ported v1.1.2, verified from
# ~/workspace/bot-copy-3in1/chulbuli-bot/bot.py). Providers in order:
# openrouter, groq, gemini. The selected provider is tried first, then
# the others that have a usable key; providers WITHOUT a key are skipped
# entirely (no HTTP call). A key with the WRONG format for its provider
# is ignored (never sent) — it was almost certainly pasted under the
# wrong provider. Keys come from env vars ONLY.
AI_PROVIDERS = {
    "openrouter": {
        "label": "OpenRouter",
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "OPENROUTER_API_KEY",
        # Models filled below from AI_MODELS (same list, same order).
        "models": None,
    },
    "groq": {
        "label": "Groq",
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        # Free chat models, verified 2026-11-13 (Groq rate-limits page +
        # Sept 29, 2026 /models test). Llama 3.1/3.3 are Enterprise-only
        # since 2026-08-16; Whisper/prompt-guard/safeguard are not chat
        # models, so they are NOT listed.
        "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b",
                   "qwen/qwen3.8-27b", "allam-2-7b"],
    },
    "gemini": {
        "label": "Gemini",
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key_env": "GEMINI_API_KEY",
        # Free chat models, verified 2026-11-13 (Google pricing page).
        # 2.5-flash + 2.0-flash are GONE from the free lists, 2.5-pro is
        # deprecated + closed to new projects — all removed.
        "models": ["gemini-3.8-flash", "gemini-4-hydrogen",
                   "gemini-3.6-flash", "gemini-3-flash-preview",
                   "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
                   "gemini-2.5-flash-lite"],
    },
}
AI_PROVIDER_ORDER = ["openrouter", "groq", "gemini"]
_AI_KEY_PREFIXES = {"openrouter": "sk-or-", "groq": "gsk_", "gemini": "AIza"}

# OpenRouter free models, pinned to the LIVE public list of 2026-12-09
# (GET https://openrouter.ai/api/v1/models — only 12 :free ids existed
# that day; tool-call + pointer ids skipped). Big chat models first.
# "openrouter/free" is NOT in that live list — dropped as a model id;
# the default is "auto" (plain list order) instead. The old v1.1.2 list
# (Chulbuli's exact list) had 5 ids that are now GONE and 404:
# ernie-5.5-flash, dots-3-note, north-mini-code, flint-v1.0 (v1.1 ne
# replace kar diya), openrouter/free. Free ids rotate, so if a picked
# model starts 404ing, re-check the public list and refresh this.
AI_MODELS = [
    {"id": "google/gemma-4-31b-it:free", "label": "Gemma 4 31B"},
    {"id": "google/gemma-4-26b-a4b-it:free", "label": "Gemma 4 26B"},
    {"id": "nvidia/nemotron-3-ultra-550b-a55b:free",
     "label": "Nemotron 3 Ultra 550B"},
    {"id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
     "label": "Nemotron 3 Nano"},
    {"id": "nvidia/nemotron-3.5-lightning:free",
     "label": "Nemotron 3.5 Lightning"},
    {"id": "nvidia/nemotron-3.5-super-vl:free",
     "label": "Nemotron 3.5 Super VL"},
    {"id": "particle-ai/particle-1:free", "label": "Particle 1"},
    {"id": "recursive/flint-v1.1:free", "label": "Flint v1.1"},
    {"id": "meta/muse-ember-1.1:free", "label": "Muse Ember 1.1"},
    {"id": "liquid/lfm-3-1.7b:free", "label": "LFM 3 1.7B"},
]
AI_PROVIDERS["openrouter"]["models"] = [m["id"] for m in AI_MODELS]

# Default model id (env-overridable). "auto" = plain list order; the
# OPENROUTER_MODEL env var still accepts any id the owner sets.
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "auto")


def _all_model_ids() -> set:
    """Every model id across all providers (for validation)."""
    ids = set()
    for cfg in AI_PROVIDERS.values():
        ids.update(cfg["models"] or [])
    return ids
TELEGRAM_API = "https://api.telegram.org"

logging.basicConfig(
    level=logging.INFO,
    format="[botmaker] %(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("botmaker")


def _data_file_default() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")


DATA_FILE = os.environ.get("BOTMAKER_DATA_FILE") or _data_file_default()


# --------------------------------------------------------------------------
# JSON store
# --------------------------------------------------------------------------

class Store:
    """Thread-safe JSON store. Shape:
    {"bots": {bot_id: bot_config}, "users": {str(user_id): {"bots": [bot_id]}},
     "settings": {"maintenance": bool, "ai_model": str,
                  "ai_prompt_default": str},
     "master_log": [{"ts": str, "event": str}]}
    """

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.data = self._load()

    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and "bots" in data and "users" in data:
                self._ensure_defaults(data)
                return data
        except FileNotFoundError:
            pass
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("store load failed (%s), starting fresh", exc)
        data = {"bots": {}, "users": {}}
        self._ensure_defaults(data)
        return data

    @staticmethod
    def _ensure_defaults(data: dict) -> None:
        """Fill in settings/master_log for stores created before v1.1,
        and backfill per-bot fields added later (v1.1.6: ai_model,
        schedules) so old bots behave like new ones."""
        settings = data.setdefault("settings", {})
        settings.setdefault("maintenance", False)
        settings.setdefault("ai_provider", "openrouter")
        settings.setdefault("ai_model", "auto")
        settings.setdefault("ai_prompt_default", DEFAULT_AI_PROMPT)
        # v1.1.17: auto-backup interval (hours) — 24 by default, so
        # stores created before v1.1.17 behave like new ones.
        settings.setdefault("auto_backup_hours",
                            DEFAULT_AUTO_BACKUP_HOURS)
        data.setdefault("master_log", [])
        # v1.1.9: owner broadcast history (newest last in storage,
        # shown newest first) — capped at MAX_BROADCAST_HISTORY.
        data.setdefault("broadcast_history", [])
        # v1.1.24: owner broadcast templates (list of message
        # strings, max MAX_BROADCAST_TEMPLATES) — a damaged value
        # is reset to empty, so stores created before v1.1.24
        # behave like new ones.
        templates = data.get("broadcast_templates")
        if not isinstance(templates, list):
            data["broadcast_templates"] = []
        else:
            data["broadcast_templates"] = [
                t for t in templates
                if isinstance(t, str) and t.strip()
                and len(t) <= MAX_BROADCAST_TEMPLATE_LEN
            ][:MAX_BROADCAST_TEMPLATES]
        # v1.1.18: Owner Panel activity feed (newest first, capped at
        # MAX_ACTIVITY_ENTRIES) — a damaged value is reset to empty,
        # so stores created before v1.1.18 behave like new ones.
        if not isinstance(data.get("activity"), list):
            data["activity"] = []
        # v1.1.26: Owner Panel recent AI errors (newest first, capped
        # at MAX_RECENT_AI_ERRORS) — a damaged value is reset to
        # empty, so stores created before v1.1.26 behave like new
        # ones. Only dicts with a string time/bot/error survive.
        errors = data.get("recent_ai_errors")
        if not isinstance(errors, list):
            data["recent_ai_errors"] = []
        else:
            data["recent_ai_errors"] = [
                e for e in errors if isinstance(e, dict)
                and isinstance(e.get("time"), str)
                and isinstance(e.get("bot"), str)
                and isinstance(e.get("error"), str)
            ][:MAX_RECENT_AI_ERRORS]
        for bot in data.get("bots", {}).values():
            if isinstance(bot, dict):
                _normalize_bot_fields(bot)

    def save(self) -> None:
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)

    # -- bots ---------------------------------------------------------------
    def get_bot(self, bot_id: str):
        return self.data["bots"].get(bot_id)

    def user_bots(self, owner_id: int) -> list:
        ids = (self.data["users"].get(str(owner_id)) or {}).get("bots", [])
        return [self.data["bots"][i] for i in ids if i in self.data["bots"]]

    def create_bot(self, owner_id: int, token: str, name: str,
                   username: str):
        """Create a bot for a user. Enforces max 3 bots per user.
        Returns (bot_dict, None) on success or (None, error_string)."""
        existing = self.user_bots(owner_id)
        if len(existing) >= MAX_BOTS_PER_USER:
            return None, (
                f"Max {MAX_BOTS_PER_USER} bots allowed. Pehle koi bot "
                "delete karo, phir naya banao."
            )
        bot_id = (str(int(time.time() * 1000))[-10:] + str(owner_id)[-4:]
                  + os.urandom(2).hex())  # unique even in the same ms
        bot = {
            "id": bot_id,
            "owner_id": owner_id,
            "name": name,
            "username": username,
            "token": token,  # needed to run the child bot; NEVER log it
            # Per-bot AI keys (v1.1.4): the bot OWNER's own keys, e.g.
            # {"openrouter": "sk-or-..."}. The MASTER's env keys are NEVER
            # used for a child bot — a child with AI needs its owner's key.
            "ai_keys": {},
            # Per-bot AI model pick (v1.1.6): a model id, or None = use
            # the master's current default model.
            "ai_model": None,
            # Per-bot AI replies on/off (v1.1.7): False = keywords and
            # commands still work, AI chat is skipped with a polite
            # fallback. Default True.
            "ai_enabled": True,
            # Per-bot display name (v1.1.7): shown in My Bots + the bot
            # detail header instead of the Telegram name. None = use
            # the Telegram name.
            "display_name": None,
            # Per-bot AI reply language (v1.1.7): "hinglish" (default),
            # "hindi" or "english" — appended to the child AI prompt.
            "ai_lang": "hinglish",
            # Custom commands (v1.1.8): {"/cmd": "fixed reply text"} —
            # owner-added, served before AI chat. Built-in /start and
            # /help can never be overwritten by these.
            "custom_commands": {},
            # Custom AI fallback reply (v1.1.8): text used when this
            # bot's AI is OFF or the AI call errors. None = the
            # default polite fallback (AI_OFF_FALLBACK).
            "ai_fallback": None,
            # Per-user AI-chat cooldown, seconds (v1.1.8): 0 = Off,
            # else 10/30/60. In-memory per-user timestamps only.
            "cooldown_sec": 0,
            # Custom /about text (v1.1.8): None = the default
            # "Ye bot Bot Creater se bana hai 🤖".
            "about_text": None,
            # Per-command counts (v1.1.9): {"/start": 3, ...} — every
            # command the child bot serves is counted here, for the
            # top-commands section of the per-bot Stats screen.
            "cmd_counts": {},
            # Per-custom-command counts (v1.1.49): {"/job": 3, ...}
            # — only a command defined in bot["commands"] that
            # actually fires is counted here (built-ins like /start
            # /help /id never count), for the "Sabse popular
            # command" line on the Stats screen.
            "command_uses": {},
            # New-user alert (v1.1.9): when True, the owner gets a DM
            # the first time a new user messages this child bot.
            "new_user_alert": True,
            # Welcome on/off (v1.1.9): when False, /start (and the
            # group welcome) use the built-in default greeting instead
            # of the owner's custom welcome text.
            "welcome_enabled": True,
            # Custom /help text (v1.1.10): None = the auto-built
            # command list. Set from My Bots -> Help text (max 500).
            "help_text": None,
            # Per-bot blocked users (v1.1.10): [user_id, ...] — a
            # blocked user gets one polite notice per message and no
            # other handling. The bot's owner can never be blocked.
            "blocked_ids": [],
            # Per-bot blocked users, owner-side (v1.1.51): the same
            # [user_id, ...] shape as blocked_ids, but filled by the
            # child bot's own /block command (the owner blocks from
            # inside the child bot). is_bot_user_blocked reads both
            # lists, so either route blocks the same way.
            "blocked_users": [],
            # Per-bot AI reply length (v1.1.11): max_tokens for the
            # child AI call — 150 (Short), 400 (Medium, default),
            # 800 (Long). Picked in My Bots -> AI Length.
            "ai_max_tokens": 400,
            # Per-bot AI in groups (v1.1.11): False = group-chat
            # messages get NO AI chat reply (keywords/commands still
            # work; DM AI chat is unaffected). Default True.
            "ai_in_groups": True,
            # Per-bot quiet hours (v1.1.12): "off" (default), "22-08"
            # or "23-07" (IST) — in the window the bot ignores AI
            # chat + keyword replies (commands still work).
            "quiet_hours": "off",
            # Per-bot owner note (v1.1.12): short free text the owner
            # keeps for themselves, shown on the bot detail screen.
            "owner_note": "",
            # Per-bot AI tone (v1.1.13): "friendly" (default), "funny"
            # or "formal" — appended to the child AI system prompt.
            "ai_tone": "friendly",
            # Per-bot banned words (v1.1.13): [word, ...] — a
            # non-command message containing one (whole-word,
            # case-insensitive) gets one polite notice and no other
            # handling. Commands are never affected.
            "banned_words": [],
            # /feedback count (v1.1.10): how many feedbacks users
            # sent to this bot (shown on the Stats screen).
            "feedback_count": 0,
            # Per-user message counts (v1.1.15): {str(user_id):
            # count} — the Top users leaderboard on the Stats
            # screen. Capped at MAX_BOT_USERS (oldest dropped),
            # like bot["users"].
            "user_msgs": {},
            # Feedback inbox (v1.1.15): the last 10 feedbacks,
            # newest first — {user, name, text, time IST}.
            "feedbacks": [],
            # Per-bot AI creativity (v1.1.15): "low" / "balanced"
            # (default) / "creative" — temperature 0.3 / 0.7 / 1.0
            # for the child AI call. The master's own AI calls
            # stay at 0.7.
            "ai_creativity": "balanced",
            # Messages today (v1.1.10): {"date": YYYY-MM-DD (IST),
            # "count": N} — rolls forward on the next message after
            # the IST date changes.
            "daily_msgs": {
                "date": datetime.now(IST).strftime("%Y-%m-%d"),
                "count": 0,
            },
            # AI replies today (v1.1.48): {"date": YYYY-MM-DD (IST),
            # "count": N} — same shape and rollover as daily_msgs,
            # counted only when a child AI-chat reply is actually
            # sent (record_daily_ai_reply, same point as
            # record_ai_reply_count).
            "daily_ai_replies": {
                "date": datetime.now(IST).strftime("%Y-%m-%d"),
                "count": 0,
            },
            # Commands today (v1.1.50): {"date": YYYY-MM-DD (IST),
            # "count": N} — same shape and rollover as daily_msgs,
            # counted only when a command is actually served
            # (record_daily_cmd, same point as cmd_count).
            "daily_cmds": {
                "date": datetime.now(IST).strftime("%Y-%m-%d"),
                "count": 0,
            },
            # Command history (v1.1.51): {"YYYY-MM-DD": count} for
            # the last 8 days — the "Is hafte ke commands" stat
            # sums the last 7. Maintained by record_daily_cmd at
            # the same point as daily_cmds.
            "cmd_history": {},
            # Messages yesterday (v1.1.18): the previous IST day's
            # count, stored when daily_msgs rolls over (see
            # record_daily_msg) — shown as "Kal: N msgs" on Stats.
            "prev_day_msgs": 0,
            # New users today (v1.1.14): {"date": YYYY-MM-DD (IST),
            # "count": N} — counts a user only the FIRST time this
            # bot sees them (same rollover pattern as daily_msgs).
            "daily_new_users": {
                "date": datetime.now(IST).strftime("%Y-%m-%d"),
                "count": 0,
            },
            # Custom /rules text (v1.1.14): None = the default group
            # rules (DEFAULT_RULES_TEXT). Set from My Bots -> Rules.
            "rules_text": None,
            # Group welcome (v1.1.14): OFF by default — when ON, a
            # new member joining a group gets group_welcome_text
            # (None = DEFAULT_GROUP_WELCOME_TEXT) instead of the
            # normal welcome. {name} is the member's first name.
            "group_welcome_enabled": False,
            "group_welcome_text": None,
            # Group goodbye (v1.1.44): OFF by default — when ON, a
            # member leaving a group gets group_goodbye_text
            # (None = DEFAULT_GROUP_GOODBYE_TEXT). {name} is the
            # leaving member's first name. Mirrors group welcome.
            "group_goodbye_enabled": False,
            "group_goodbye_text": None,
            # Fixed jokes (v1.1.14): the Joke template's list — /joke
            # rotates through these. [] for every other bot.
            "jokes": [],
            # Fixed dice faces (v1.1.16): the Game template's list
            # — /dice rotates through these. [] for every other bot.
            "dice": [],
            # Fixed quotes (v1.1.21): the Quote template's list —
            # /quote rotates through these. [] for every other bot.
            "quotes": [],
            # Fixed facts (v1.1.22): the Fact template's list —
            # /fact rotates through these. [] for every other bot.
            "facts": [],
            # Fixed recipes (v1.1.23): the Recipe template's list
            # — /recipe rotates through these. [] for every other bot.
            "recipes": [],
            # Fixed stories (v1.1.24): the Story template's list —
            # /story rotates through these. [] for every other bot.
            "stories": [],
            # Fixed riddles (v1.1.25): the Riddle template's list
            # — /riddle rotates through these. [] for every other bot.
            "riddles": [],
            # Messages this month (v1.1.24): {"month": YYYY-MM (IST),
            # "count": N} — rolls forward on the first message of a
            # new IST month, same counting point as daily_msgs
            # (quiet-hours / banned-word / blocked messages never
            # count).
            "monthly_msgs": {
                "month": datetime.now(IST).strftime("%Y-%m"),
                "count": 0,
            },
            # Messages last month (v1.1.24): the previous IST month's
            # count, stored when monthly_msgs rolls over (see
            # record_monthly_msg) — shown as "Pichle mahine: N msgs"
            # on Stats.
            "prev_month_msgs": 0,
            # Favourite (v1.1.21): the owner can star a bot — it
            # shows first in My Bots (marked ⭐). Default False.
            "favourite": False,
            # Private mode (v1.1.21): ON means the child bot replies
            # ONLY to its own owner — anyone else gets one polite
            # notice per message and nothing else. Default False.
            "private_mode": False,
            # Messages this week (v1.1.16): {"week_start": Monday
            # YYYY-MM-DD (IST), "count": N} — rolls forward on the
            # first message of a new week, same counting point as
            # daily_msgs (quiet-hours / banned-word / blocked
            # messages never count).
            "weekly_msgs": {
                "week_start": monday_ist_str(),
                "count": 0,
            },
            # Per-bot broadcast history (v1.1.16): the last 5
            # broadcasts this bot sent — {time IST, sent count}.
            "broadcast_history": [],
            # Per-bot daily AI limit per user (v1.1.16): 0 = Off
            # (default), else 10/25/50 AI replies per user per IST
            # day. Keywords/commands are never limited; the
            # per-user per-day counts live in memory only
            # (_AI_DAILY_COUNTS) and reset on restart.
            "daily_ai_limit": 0,
            # Message hour buckets (v1.1.17, merged v1.1.28): 24
            # buckets (0–23 IST) for the "Sabse active hour" AND
            # "Peak hour" stats — counted at the same point as
            # msg_count, so quiet-hours / banned-word / blocked
            # messages never count. (v1.1.27's separate hour_msgs
            # buckets were merged into this one field in v1.1.28.)
            "hour_counts": [0] * 24,
            # Message weekday buckets (v1.1.30): 7 buckets
            # (Mon=0 .. Sun=6 IST) for the "Sabse busy din" stat
            # — counted at the same point as msg_count, so
            # quiet-hours / banned-word / blocked messages never
            # count.
            "weekday_msgs": [0] * 7,
            # Custom AI system prompt (v1.1.17): None = the built-in
            # default (ai_prompt). When set, the child AI call uses
            # this as the base prompt instead; tone + language
            # instructions are still appended. Never affects the
            # master's own AI calls.
            "ai_system_prompt": None,
            # Scheduled messages (v1.1.6): [{"id", "time" HH:MM IST,
            # "text", "last_sent" YYYY-MM-DD}].
            "schedules": [],
            "on": True,
            "welcome": f"Namaste! Main {name} hoon 🙂 /help likho.",
            "ai_chat": False,
            "ai_prompt": self.get_ai_prompt_default(),
            "commands": {
                "/start": {"text": "", "buttons": []},
                "/help": {"text": "", "buttons": []},
            },
            "keywords": {},
            "users": [],
            # Group chats this bot has been added to (v1.1.27):
            # [chat_id, ...] — negative Telegram ids, capped like
            # users. Recorded on counted group messages only, so
            # quiet-hours / banned-word / blocked messages never
            # add a group. Read by the "Groups only" broadcast
            # target.
            "groups": [],
            "msg_count": 0,
            "cmd_count": 0,  # v1.1.5: commands served (for per-bot stats)
            # Successful AI-chat replies served (v1.1.23): only a
            # reply the child bot actually sent after a successful
            # AI call counts — keywords, commands, fallbacks and
            # AI errors never count.
            "ai_replies": 0,
            # Failed AI-chat calls (v1.1.25): only a child-bot AI
            # call that actually errored and got the fallback reply
            # counts — keywords, commands, AI-off fallback, no-key
            # paths and successful AI replies never count.
            "ai_errors": 0,
            "log": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        bot["commands"]["/start"]["text"] = bot["welcome"]
        self.data["bots"][bot_id] = bot
        self.data["users"].setdefault(str(owner_id), {"bots": []})
        self.data["users"][str(owner_id)]["bots"].append(bot_id)
        self.save()
        return bot, None

    def delete_bot(self, bot_id: str) -> bool:
        bot = self.data["bots"].pop(bot_id, None)
        if not bot:
            return False
        user = self.data["users"].get(str(bot["owner_id"]))
        if user and bot_id in user.get("bots", []):
            user["bots"].remove(bot_id)
        self.save()
        return True

    def cleanup_drafts(self) -> int:
        """Delete abandoned draft bots (token == 'DRAFT', not in any user's
        list) — e.g. when a user backs out of the New Bot flow. Returns
        how many were removed."""
        in_use = set()
        for user in self.data["users"].values():
            in_use.update(user.get("bots", []))
        removed = 0
        for bot_id in list(self.data["bots"]):
            bot = self.data["bots"][bot_id]
            if bot.get("token") == "DRAFT" and bot_id not in in_use:
                del self.data["bots"][bot_id]
                removed += 1
        if removed:
            self.save()
        return removed

    def set_bot(self, bot: dict) -> None:
        self.data["bots"][bot["id"]] = bot
        self.save()

    # -- settings (Owner Panel) ---------------------------------------
    def get_setting(self, key, default=None):
        return self.data.get("settings", {}).get(key, default)

    def set_setting(self, key, value) -> None:
        self.data.setdefault("settings", {})[key] = value
        self.save()

    def get_ai_provider(self) -> str:
        p = self.get_setting("ai_provider", "openrouter") or "openrouter"
        return p if p in AI_PROVIDERS else "openrouter"

    def set_ai_provider(self, provider: str) -> bool:
        """Set the AI provider (must be openrouter/groq/gemini)."""
        if provider not in AI_PROVIDERS:
            return False
        self.set_setting("ai_provider", provider)
        return True

    def get_ai_model(self) -> str:
        """Picked model id, or "auto" (plain list order — Chulbuli's
        default). A model saved from an older picker may no longer be
        served; fall back to "auto" instead of 404ing forever."""
        saved = self.get_setting("ai_model", "auto") or "auto"
        if saved != "auto" and saved not in _all_model_ids():
            return "auto"
        return saved

    def set_ai_model(self, model_id: str) -> bool:
        """Set the AI model: "auto" (list order) or a model id from ANY
        provider's list. Returns False if unknown."""
        if model_id != "auto" and model_id not in _all_model_ids():
            return False
        self.set_setting("ai_model", model_id)
        return True

    def get_ai_prompt_default(self) -> str:
        return self.get_setting("ai_prompt_default", DEFAULT_AI_PROMPT)

    def set_ai_prompt_default(self, text: str) -> None:
        self.set_setting("ai_prompt_default", text[:1000])

    def reset_ai_prompt_default(self) -> None:
        self.set_setting("ai_prompt_default", DEFAULT_AI_PROMPT)


def log_event(store: Store, bot_id: str, event: str) -> None:
    """Append a basic event-log entry (last MAX_LOG_ENTRIES kept)."""
    bot = store.get_bot(bot_id)
    if not bot:
        return
    bot.setdefault("log", []).append({
        "ts": datetime.now(timezone.utc).strftime("%d %b %H:%M"),
        "event": event,
    })
    bot["log"] = bot["log"][-MAX_LOG_ENTRIES:]
    store.save()


# --------------------------------------------------------------------------
# Owner Panel helpers (pure — no network, easy to test)
# --------------------------------------------------------------------------

def log_master_event(store: Store, event: str) -> None:
    """Append a master-bot event (last MAX_LOG_ENTRIES kept)."""
    entries = store.data.setdefault("master_log", [])
    entries.append({
        "ts": datetime.now(timezone.utc).strftime("%d %b %H:%M"),
        "event": event,
    })
    store.data["master_log"] = entries[-MAX_LOG_ENTRIES:]
    store.save()


# --------------------------------------------------------------------------
# Data backup / export / import (v1.1.4, Bug E). The store has NO volume
# on Railway Free, so data.json lives in the container filesystem and a
# redeploy can wipe it. Every mutation saves to disk immediately (see
# Store.save callers), important changes auto-backup data.json to the
# owner, and the owner can /export + /import by hand.
# WARNING: data.json contains child bot tokens + per-bot AI keys. A
# backup/export must NEVER be forwarded to anyone except the owner, and
# its contents must never be logged or printed.
# --------------------------------------------------------------------------

AUTO_BACKUP_MIN_INTERVAL_SECS = 600  # at most one auto-backup per 10 min


def _normalize_bot_fields(bot: dict) -> None:
    """Backfill per-bot fields added after the bot was created, so old
    bots export/import exactly like new ones (v1.1.6): keywords,
    welcome, ai_model and schedules are always present. (v1.1.7):
    ai_enabled, display_name and ai_lang too — an unknown ai_lang is
    reset to Hinglish. (v1.1.8): custom_commands, ai_fallback,
    cooldown_sec and about_text too — an unknown cooldown is reset
    to Off. (v1.1.9): cmd_counts, new_user_alert and welcome_enabled
    too — a non-dict cmd_counts is reset to empty."""
    bot.setdefault("keywords", {})
    bot.setdefault("welcome",
                   f"Namaste! Main {bot.get('name', 'Bot')} hoon 🙂 "
                   "/help likho.")
    bot.setdefault("ai_model", None)
    bot.setdefault("schedules", [])
    bot.setdefault("users", [])
    # (v1.1.54) Per-group members (for /couple) and scheduled
    # broadcasts (My Bots -> Broadcast -> Schedule karo) are
    # always present — an old bot reads as empty, never crashes.
    bot.setdefault("group_users", {})
    bot.setdefault("scheduled_broadcasts", [])
    bot.setdefault("ai_enabled", True)
    bot.setdefault("display_name", None)
    # (v1.1.49): a bot without a stored name (old import) reads
    # as "Bot" — the same fallback bot_display_name() uses, so
    # the name never renders empty in My Bots / exports.
    if not isinstance(bot.get("name"), str) or not bot["name"].strip():
        bot["name"] = "Bot"
    lang = (bot.get("ai_lang") or "hinglish").strip().lower()
    bot["ai_lang"] = lang if lang in AI_LANGS else "hinglish"
    bot.setdefault("custom_commands", {})
    bot.setdefault("ai_fallback", None)
    cooldown = bot.get("cooldown_sec", 0)
    bot["cooldown_sec"] = cooldown if cooldown in COOLDOWN_OPTIONS else 0
    bot.setdefault("about_text", None)
    # (v1.1.9): per-command counts, new-user alert, welcome toggle.
    # A damaged cmd_counts (e.g. not a dict after a bad import) is
    # reset to empty rather than crashing the stats screen.
    if not isinstance(bot.get("cmd_counts"), dict):
        bot["cmd_counts"] = {}
    bot.setdefault("cmd_counts", {})
    # (v1.1.49): per-custom-command counts — same shape as
    # cmd_counts above; a damaged value resets to empty rather
    # than crashing the Stats screen.
    if not isinstance(bot.get("command_uses"), dict):
        bot["command_uses"] = {}
    bot.setdefault("command_uses", {})
    bot.setdefault("new_user_alert", True)
    bot.setdefault("welcome_enabled", True)
    # (v1.1.10): custom /help text, per-bot blocked users, feedback
    # count and messages-today. A damaged blocked_ids (not a list of
    # ints) or feedback_count (not an int) is reset, never trusted;
    # a daily_msgs without a valid date/count is backfilled to today
    # with count 0, so pre-v1.1.10 bots behave like new ones.
    bot.setdefault("help_text", None)
    # (v1.1.11): per-bot AI reply length + AI in groups. A damaged
    # ai_max_tokens (not one of 150/400/800) is reset to the Medium
    # default 400, so pre-v1.1.11 bots behave like new ones.
    tokens = bot.get("ai_max_tokens")
    bot["ai_max_tokens"] = (tokens if tokens in (150, 400, 800) else 400)
    bot.setdefault("ai_in_groups", True)
    # (v1.1.12): per-bot quiet hours + owner note. An unknown quiet
    # hours value is reset to Off, so pre-v1.1.12 bots behave like
    # new ones; a non-string owner note is reset to empty.
    qh = bot.get("quiet_hours")
    bot["quiet_hours"] = (qh if qh in QUIET_HOURS_OPTIONS else "off")
    note = bot.get("owner_note")
    bot["owner_note"] = (note if isinstance(note, str) else "")
    # (v1.1.13): per-bot AI tone + banned words. An unknown tone is
    # reset to Friendly, so pre-v1.1.13 bots behave like new ones;
    # a damaged banned_words (not a list of short strings) is reset
    # to empty rather than crashing the route check.
    tone = (bot.get("ai_tone") or "friendly").strip().lower()
    bot["ai_tone"] = tone if tone in AI_TONES else "friendly"
    banned = bot.get("banned_words")
    if not isinstance(banned, list):
        bot["banned_words"] = []
    else:
        bot["banned_words"] = [
            w.strip().lower() for w in banned
            if isinstance(w, str) and w.strip()
            and len(w.strip()) <= MAX_BANNED_WORD_LEN
        ]
    blocked = bot.get("blocked_ids")
    if not isinstance(blocked, list):
        bot["blocked_ids"] = []
    else:
        bot["blocked_ids"] = [u for u in blocked if isinstance(u, int)]
    # (v1.1.51) Owner-side block list (child /block): same shape
    # and same damage rule as blocked_ids — a non-list resets to
    # [], non-int entries are dropped, never trusted blindly.
    blocked_users = bot.get("blocked_users")
    if not isinstance(blocked_users, list):
        bot["blocked_users"] = []
    else:
        bot["blocked_users"] = [u for u in blocked_users
                                if isinstance(u, int)]
    if not isinstance(bot.get("feedback_count"), int):
        bot["feedback_count"] = 0
    daily = bot.get("daily_msgs")
    if (not isinstance(daily, dict)
            or not isinstance(daily.get("date"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$", daily["date"])
            or not isinstance(daily.get("count"), int)):
        bot["daily_msgs"] = {
            "date": datetime.now(IST).strftime("%Y-%m-%d"),
            "count": 0,
        }
    # (v1.1.48): AI replies today — same shape as daily_msgs.
    # A damaged daily_ai_replies (same shape check) is backfilled
    # to today with count 0, so pre-v1.1.48 bots behave like new
    # ones.
    dair = bot.get("daily_ai_replies")
    if (not isinstance(dair, dict)
            or not isinstance(dair.get("date"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$", dair["date"])
            or not isinstance(dair.get("count"), int)):
        bot["daily_ai_replies"] = {
            "date": datetime.now(IST).strftime("%Y-%m-%d"),
            "count": 0,
        }
    # (v1.1.50): Commands today — same shape as daily_msgs. A
    # damaged daily_cmds (same shape check) is backfilled to today
    # with count 0, so pre-v1.1.50 bots behave like new ones.
    dcmd = bot.get("daily_cmds")
    if (not isinstance(dcmd, dict)
            or not isinstance(dcmd.get("date"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$", dcmd["date"])
            or not isinstance(dcmd.get("count"), int)):
        bot["daily_cmds"] = {
            "date": datetime.now(IST).strftime("%Y-%m-%d"),
            "count": 0,
        }
    # (v1.1.51): Command history — {"YYYY-MM-DD": count} for the
    # last 8 days. A damaged cmd_history (not a dict, bad dates or
    # non-int counts) is cleaned to only valid entries, so
    # pre-v1.1.51 bots behave like new ones.
    chist = bot.get("cmd_history")
    if not isinstance(chist, dict):
        bot["cmd_history"] = {}
    else:
        clean = {d: n for d, n in chist.items()
                 if isinstance(d, str)
                 and re.match(r"^\d{4}-\d{2}-\d{2}$", d)
                 and isinstance(n, int)}
        if len(clean) > 8:
            clean = dict(sorted(clean.items())[-8:])
        bot["cmd_history"] = clean
    # (v1.1.18): messages yesterday — a damaged value (not an int)
    # is reset to 0, so pre-v1.1.18 bots behave like new ones.
    if not isinstance(bot.get("prev_day_msgs"), int):
        bot["prev_day_msgs"] = 0
    # (v1.1.52): AI replies yesterday — same shape as prev_day_msgs,
    # stamped when daily_ai_replies rolls over (see
    # record_daily_ai_reply); a damaged value is reset to 0, so
    # pre-v1.1.52 bots behave like new ones.
    if not isinstance(bot.get("prev_day_ai_replies"), int):
        bot["prev_day_ai_replies"] = 0
    # (v1.1.14): custom /rules text, group welcome (toggle + text),
    # new-users-today and the fixed joke list. A damaged
    # daily_new_users (same shape as daily_msgs) is backfilled to
    # today with count 0, so pre-v1.1.14 bots behave like new ones;
    # a non-list jokes is reset to empty, and only non-empty strings
    # survive in it.
    bot.setdefault("rules_text", None)
    bot.setdefault("group_welcome_enabled", False)
    bot.setdefault("group_welcome_text", None)
    # (v1.1.44): group goodbye (toggle + text) — pre-v1.1.44 bots
    # read as OFF with the default goodbye text.
    bot.setdefault("group_goodbye_enabled", False)
    bot.setdefault("group_goodbye_text", None)
    new_users = bot.get("daily_new_users")
    if (not isinstance(new_users, dict)
            or not isinstance(new_users.get("date"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$", new_users["date"])
            or not isinstance(new_users.get("count"), int)):
        bot["daily_new_users"] = {
            "date": datetime.now(IST).strftime("%Y-%m-%d"),
            "count": 0,
        }
    jokes = bot.get("jokes")
    if not isinstance(jokes, list):
        bot["jokes"] = []
    else:
        bot["jokes"] = [j for j in jokes
                        if isinstance(j, str) and j.strip()]
    # (v1.1.15): per-user message counts, the feedback inbox and
    # AI creativity. A damaged user_msgs (not a dict of str->int)
    # or feedbacks (not a list of dicts) is reset to empty; an
    # unknown creativity is reset to Balanced, so pre-v1.1.15 bots
    # behave like new ones.
    msgs = bot.get("user_msgs")
    if not isinstance(msgs, dict):
        bot["user_msgs"] = {}
    else:
        bot["user_msgs"] = {
            str(k): v for k, v in msgs.items()
            if isinstance(v, int)
        }
    # (v1.1.37): per-user message counts for TODAY only — same
    # date shape as daily_msgs, but with a counts dict. A damaged
    # value is reset to empty, so pre-v1.1.37 bots behave like new
    # ones (the "Aaj ka sabse active user" line reads "—").
    dum = bot.get("daily_user_msgs")
    if (not isinstance(dum, dict)
            or not isinstance(dum.get("date"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$", dum["date"])
            or not isinstance(dum.get("counts"), dict)):
        bot["daily_user_msgs"] = {}
    else:
        bot["daily_user_msgs"] = {
            "date": dum["date"],
            "counts": {str(k): v for k, v in dum["counts"].items()
                       if isinstance(v, int)},
        }
    fbs = bot.get("feedbacks")
    if not isinstance(fbs, list):
        bot["feedbacks"] = []
    else:
        bot["feedbacks"] = [f for f in fbs
                            if isinstance(f, dict)][:MAX_FEEDBACKS_PER_BOT]
    creat = (bot.get("ai_creativity") or "balanced").strip().lower()
    bot["ai_creativity"] = (
        creat if creat in AI_CREATIVITY_OPTIONS else "balanced")
    # (v1.1.16): weekly messages, per-bot broadcast history, daily
    # AI limit and the fixed dice list. A damaged weekly_msgs (same
    # shape as daily_msgs, but week_start is a Monday) is backfilled
    # to this week with count 0; a damaged broadcast_history or
    # dice list is reset to empty; an unknown daily AI limit is
    # reset to Off — so pre-v1.1.16 bots behave like new ones.
    weekly = bot.get("weekly_msgs")
    if (not isinstance(weekly, dict)
            or not isinstance(weekly.get("week_start"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$",
                            weekly["week_start"])
            or not isinstance(weekly.get("count"), int)):
        bot["weekly_msgs"] = {
            "week_start": monday_ist_str(),
            "count": 0,
        }
    # (v1.1.52): new users this week — same shape as weekly_msgs
    # (week_start is a Monday). A damaged weekly_new_users is
    # backfilled to this week with count 0, so pre-v1.1.52 bots
    # behave like new ones.
    wnu = bot.get("weekly_new_users")
    if (not isinstance(wnu, dict)
            or not isinstance(wnu.get("week_start"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$",
                            wnu["week_start"])
            or not isinstance(wnu.get("count"), int)):
        bot["weekly_new_users"] = {
            "week_start": monday_ist_str(),
            "count": 0,
        }
    # (v1.1.53): blocks this week — same shape as weekly_new_users
    # (week_start is a Monday). A damaged weekly_blocks is
    # backfilled to this week with count 0, so pre-v1.1.53 bots
    # behave like new ones.
    wbl = bot.get("weekly_blocks")
    if (not isinstance(wbl, dict)
            or not isinstance(wbl.get("week_start"), str)
            or not re.match(r"^\d{4}-\d{2}-\d{2}$",
                            wbl["week_start"])
            or not isinstance(wbl.get("count"), int)):
        bot["weekly_blocks"] = {
            "week_start": monday_ist_str(),
            "count": 0,
        }
    history = bot.get("broadcast_history")
    if not isinstance(history, list):
        bot["broadcast_history"] = []
    else:
        bot["broadcast_history"] = [
            h for h in history if isinstance(h, dict)
        ][-MAX_BOT_BROADCAST_HISTORY:]
    limit = bot.get("daily_ai_limit")
    bot["daily_ai_limit"] = (
        limit if limit in DAILY_AI_LIMIT_OPTIONS else 0)
    dice = bot.get("dice")
    if not isinstance(dice, list):
        bot["dice"] = []
    else:
        bot["dice"] = [d for d in dice
                       if isinstance(d, str) and d.strip()]
    # (v1.1.17): message hour buckets, custom AI system prompt and
    # per-user last_seen. A damaged hour_counts (not 24 ints) is
    # reset to all zeros; a non-string ai_system_prompt is reset to
    # None (default); a last_seen that is not a YYYY-MM-DD date is
    # dropped, so the user reads as not active — pre-v1.1.17 bots
    # behave like new ones.
    counts = bot.get("hour_counts")
    if (not isinstance(counts, list) or len(counts) != 24
            or not all(isinstance(n, int) for n in counts)):
        bot["hour_counts"] = [0] * 24
    # (v1.1.30): message weekday buckets — a damaged
    # weekday_msgs (not 7 ints) is reset to all zeros, so
    # pre-v1.1.30 bots behave like new ones.
    days = bot.get("weekday_msgs")
    if (not isinstance(days, list) or len(days) != 7
            or not all(isinstance(n, int) for n in days)):
        bot["weekday_msgs"] = [0] * 7
    prompt = bot.get("ai_system_prompt")
    bot["ai_system_prompt"] = (
        prompt if isinstance(prompt, str) else None)
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and "last_seen" in u:
            seen = u.get("last_seen")
            if (not isinstance(seen, str)
                    or not re.match(r"^\d{4}-\d{2}-\d{2}$", seen)):
                del u["last_seen"]
        # (v1.1.54) A damaged first_seen (not a YYYY-MM-DD date)
        # is dropped too, so the user reads as "first seen
        # unknown" in /whois — never a crash, never fake data.
        if isinstance(u, dict) and "first_seen" in u:
            seen = u.get("first_seen")
            if (not isinstance(seen, str)
                    or not re.match(r"^\d{4}-\d{2}-\d{2}$", seen)):
                del u["first_seen"]
        # (v1.1.55) Damaged streak fields are dropped too — a
        # bad streak_current/best (not a non-negative int) or a
        # bad streak_last_date (not a YYYY-MM-DD date) reads as
        # "no streak yet" in /streak, and the next counted
        # message restarts it at 1. Never a crash, never fake
        # data.
        if isinstance(u, dict):
            for _key in ("streak_current", "streak_best"):
                if _key in u and (not isinstance(u[_key], int)
                                  or u[_key] < 0):
                    del u[_key]
            if "streak_last_date" in u:
                _d = u.get("streak_last_date")
                if (not isinstance(_d, str)
                        or not re.match(r"^\d{4}-\d{2}-\d{2}$", _d)):
                    del u["streak_last_date"]
    # (v1.1.54) Per-group members: a damaged group_users (not a
    # dict of str -> list of ints) is reset to {} — /couple then
    # reads as "no members yet", never crashes. Damaged member
    # lists are cleaned in place.
    groups_seen = bot.get("group_users")
    if not isinstance(groups_seen, dict):
        bot["group_users"] = {}
    else:
        for key in list(groups_seen):
            members = groups_seen[key]
            if (not isinstance(key, str)
                    or not isinstance(members, list)):
                del groups_seen[key]
            else:
                groups_seen[key] = [u for u in members
                                    if isinstance(u, int)]
    # (v1.1.54) Scheduled broadcasts: a damaged value (not a list
    # of dicts with a send_at) is reset to [] — the queue is
    # rebuilt by the owner, never invented. A damaged send_at
    # entry is dropped (it can never fire anyway).
    entries = bot.get("scheduled_broadcasts")
    if not isinstance(entries, list):
        bot["scheduled_broadcasts"] = []
    else:
        bot["scheduled_broadcasts"] = [
            e for e in entries
            if isinstance(e, dict)
            and isinstance(e.get("send_at"), str)
            and parse_broadcast_send_at(e.get("send_at")) is not None
        ]
    # (v1.1.19): last-message timestamp, first-DM greeting and AI
    # mention-only. A damaged last_msg_at (not an ISO datetime
    # string) is reset to None; a damaged first_greeting /
    # ai_mention_only (not a bool) is reset to its default — so
    # pre-v1.1.19 bots behave like new ones (greeting ON,
    # mention-only OFF).
    last = bot.get("last_msg_at")
    if last is not None:
        try:
            datetime.fromisoformat(str(last))
        except Exception:
            bot["last_msg_at"] = None
    else:
        bot["last_msg_at"] = None
    if not isinstance(bot.get("first_greeting"), bool):
        bot["first_greeting"] = True
    if not isinstance(bot.get("ai_mention_only"), bool):
        bot["ai_mention_only"] = False
    # (v1.1.20): 7-day message history, keyword hit counts, welcome
    # buttons and group anti-flood. Damaged values are reset to
    # their defaults — old bots behave like new ones. msg_history
    # is NEVER invented ({}), so a pre-v1.1.20 bot shows no fake
    # history; an over-long history is trimmed to the last 7 dates
    # and an over-long welcome-buttons list to the first 2 valid
    # buttons; an unknown flood value reads as Off.
    hist = bot.get("msg_history")
    if not isinstance(hist, dict):
        bot["msg_history"] = {}
    else:
        clean = {d: n for d, n in hist.items()
                 if isinstance(d, str)
                 and re.match(r"^\d{4}-\d{2}-\d{2}$", d)
                 and isinstance(n, int)}
        if len(clean) > MAX_MSG_HISTORY_DAYS:
            clean = dict(sorted(clean.items())[-MAX_MSG_HISTORY_DAYS:])
        bot["msg_history"] = clean
    # (v1.1.31): 7-day new-users history — same shape as
    # msg_history, last 7 dates kept, never invented ({}), so a
    # pre-v1.1.31 bot shows no fake history; an over-long history
    # is trimmed to the last 7 dates.
    whist = bot.get("new_users_history")
    if not isinstance(whist, dict):
        bot["new_users_history"] = {}
    else:
        clean = {d: n for d, n in whist.items()
                 if isinstance(d, str)
                 and re.match(r"^\d{4}-\d{2}-\d{2}$", d)
                 and isinstance(n, int)}
        if len(clean) > MAX_MSG_HISTORY_DAYS:
            clean = dict(sorted(clean.items())[-MAX_MSG_HISTORY_DAYS:])
        bot["new_users_history"] = clean
    # (v1.1.42): monthly new-users history — {"YYYY-MM": count},
    # last 12 months kept, never invented ({}), so a pre-v1.1.42
    # bot shows no fake history; an over-long history is trimmed
    # to the last 12 months.
    mhist = bot.get("monthly_new_users")
    if not isinstance(mhist, dict):
        bot["monthly_new_users"] = {}
    else:
        clean = {m: n for m, n in mhist.items()
                 if isinstance(m, str)
                 and re.match(r"^\d{4}-(0[1-9]|1[0-2])$", m)
                 and isinstance(n, int)}
        if len(clean) > 12:
            clean = dict(sorted(clean.items())[-12:])
        bot["monthly_new_users"] = clean
    hits = bot.get("keyword_hits")
    if not isinstance(hits, dict):
        bot["keyword_hits"] = {}
    else:
        bot["keyword_hits"] = {
            k: v for k, v in hits.items()
            if isinstance(k, str) and isinstance(v, int)
        }
    btns = bot.get("welcome_buttons")
    if not isinstance(btns, list):
        bot["welcome_buttons"] = []
    else:
        bot["welcome_buttons"] = [
            {"text": str(b.get("text", "")).strip(),
             "url": str(b.get("url", "")).strip()}
            for b in btns if isinstance(b, dict)
            and str(b.get("text", "")).strip()
            and len(str(b.get("text", "")).strip())
            <= MAX_WELCOME_BUTTON_TEXT_LEN
            and (str(b.get("url", "")).strip().startswith("http://")
                 or str(b.get("url", "")).strip().startswith("https://"))
            and len(str(b.get("url", "")).strip())
            <= MAX_WELCOME_BUTTON_URL_LEN
        ][:MAX_WELCOME_BUTTONS]
    flood = bot.get("group_flood")
    bot["group_flood"] = (
        flood if flood in GROUP_FLOOD_OPTIONS else "off")
    # (v1.1.21): fixed quote list, favourite flag and private mode.
    # A damaged quotes list is reset to empty (only non-empty
    # strings survive); a non-bool favourite / private_mode reads
    # as False — pre-v1.1.21 bots behave like new ones.
    quotes = bot.get("quotes")
    if not isinstance(quotes, list):
        bot["quotes"] = []
    else:
        bot["quotes"] = [q for q in quotes
                         if isinstance(q, str) and q.strip()]
    if not isinstance(bot.get("favourite"), bool):
        bot["favourite"] = False
    if not isinstance(bot.get("private_mode"), bool):
        bot["private_mode"] = False
    # (v1.1.22): fixed fact list — same shape as quotes, so a
    # damaged facts list is reset to empty (only non-empty strings
    # survive) and pre-v1.1.22 bots behave like new ones.
    facts = bot.get("facts")
    if not isinstance(facts, list):
        bot["facts"] = []
    else:
        bot["facts"] = [f for f in facts
                        if isinstance(f, str) and f.strip()]
    # (v1.1.23): successful AI-chat replies count, the fixed recipe
    # list and per-schedule enabled flags. A damaged ai_replies is
    # reset to 0; a damaged recipes list to empty; a schedule whose
    # enabled flag is not a bool reads as enabled — so pre-v1.1.23
    # bots behave like new ones (their schedules keep sending).
    if not isinstance(bot.get("ai_replies"), int):
        bot["ai_replies"] = 0
    # (v1.1.25): failed AI-chat calls count — a damaged ai_errors
    # is reset to 0, so pre-v1.1.25 bots behave like new ones.
    if not isinstance(bot.get("ai_errors"), int):
        bot["ai_errors"] = 0
    recipes = bot.get("recipes")
    if not isinstance(recipes, list):
        bot["recipes"] = []
    else:
        bot["recipes"] = [r for r in recipes
                          if isinstance(r, str) and r.strip()]
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) \
                and not isinstance(sched.get("enabled"), bool):
            sched["enabled"] = True
    # (v1.1.25): a schedule whose repeat is not one of daily /
    # weekdays / weekend reads as daily — so pre-v1.1.25 schedules
    # keep sending every day, exactly as before.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) \
                and sched.get("repeat") not in SCHEDULE_REPEAT_OPTIONS:
            sched["repeat"] = "daily"
    # (v1.1.31): a schedule whose target is not one of all /
    # users / groups reads as users — pre-v1.1.31 schedules sent
    # to users only, so backfilling to "users" keeps them sending
    # exactly as before (backfilling to "all" would silently start
    # posting into tracked groups too). New schedules default to
    # "all" explicitly in add_bot_schedule. (v1.1.37) "owner" joins
    # the options — a damaged target still reads as "users", so a
    # pre-existing schedule NEVER silently starts posting
    # somewhere new.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) \
                and sched.get("target") not in SCHEDULE_TARGET_OPTIONS:
            sched["target"] = "users"
    # (v1.1.37): a schedule whose sent_count is not an int reads
    # as 0 — pre-v1.1.37 schedules start counting from their next
    # send, never from a damaged value.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) \
                and not isinstance(sched.get("sent_count"), int):
            sched["sent_count"] = 0
    # (v1.1.38): a schedule whose last_sent_at is not a non-empty
    # string reads as None — pre-v1.1.38 schedules never sent
    # under this field, so they read as "kabhi nahi" until their
    # next send (loop or "Abhi bhejo") stamps the IST time.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) \
                and not (isinstance(sched.get("last_sent_at"), str)
                         and sched["last_sent_at"].strip()):
            sched["last_sent_at"] = None
    # (v1.1.48): a schedule whose skip_next is not a bool reads
    # as False — pre-v1.1.48 schedules never skip a firing, so
    # they keep sending exactly as before.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) \
                and not isinstance(sched.get("skip_next"), bool):
            sched["skip_next"] = False
    # (v1.1.24): fixed story list, messages this month and last
    # month's count. A damaged stories list is reset to empty (only
    # non-empty strings survive); a damaged monthly_msgs (same shape
    # as daily_msgs, but month is YYYY-MM) is backfilled to this
    # month with count 0; a damaged prev_month_msgs is reset to 0 —
    # so pre-v1.1.24 bots behave like new ones.
    stories = bot.get("stories")
    if not isinstance(stories, list):
        bot["stories"] = []
    else:
        bot["stories"] = [s for s in stories
                          if isinstance(s, str) and s.strip()]
    # (v1.1.25): fixed riddle list — same shape as stories, so a
    # damaged riddles list is reset to empty (only non-empty strings
    # survive) and pre-v1.1.25 bots behave like new ones.
    riddles = bot.get("riddles")
    if not isinstance(riddles, list):
        bot["riddles"] = []
    else:
        bot["riddles"] = [r for r in riddles
                          if isinstance(r, str) and r.strip()]
    # (v1.1.26): fixed health-tip list — same shape as riddles, so a
    # damaged health_tips list is reset to empty (only non-empty
    # strings survive) and pre-v1.1.26 bots behave like new ones.
    tips = bot.get("health_tips")
    if not isinstance(tips, list):
        bot["health_tips"] = []
    else:
        bot["health_tips"] = [t for t in tips
                              if isinstance(t, str) and t.strip()]
    # (v1.1.26): DM vs group message split — a damaged dm_msgs /
    # group_msgs is reset to 0, so pre-v1.1.26 bots behave like new
    # ones (their old messages stay in msg_count only, never split).
    if not isinstance(bot.get("dm_msgs"), int):
        bot["dm_msgs"] = 0
    if not isinstance(bot.get("group_msgs"), int):
        bot["group_msgs"] = 0
    # (v1.1.28): the v1.1.27 hour_msgs buckets are MERGED into
    # hour_counts — the two lists tracked the same hours at the
    # same counting point. A valid hour_msgs list is folded in
    # element-wise (max per bucket, so no counted message is ever
    # lost), then the field is dropped; a damaged or missing
    # hour_msgs is just dropped. After this, hour_counts is the
    # single source of truth for both hour stats.
    old_msgs = bot.pop("hour_msgs", None)
    if (isinstance(old_msgs, list) and len(old_msgs) == 24
            and all(isinstance(n, int) for n in old_msgs)):
        counts = bot.get("hour_counts")
        if (isinstance(counts, list) and len(counts) == 24
                and all(isinstance(n, int) for n in counts)):
            bot["hour_counts"] = [max(a, b) for a, b in
                                  zip(counts, old_msgs)]
    # (v1.1.28): fixed travel-tip list for the Travel Bot
    # template. A damaged travel_tips is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.28 bots behave
    # like new ones.
    tips = bot.get("travel_tips")
    if not isinstance(tips, list):
        bot["travel_tips"] = []
    else:
        bot["travel_tips"] = [t for t in tips
                              if isinstance(t, str) and t.strip()]
    # (v1.1.29): fixed cricket-fact list for the Cricket Bot
    # template. A damaged cricket_facts is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.29 bots behave
    # like new ones.
    facts = bot.get("cricket_facts")
    if not isinstance(facts, list):
        bot["cricket_facts"] = []
    else:
        bot["cricket_facts"] = [f for f in facts
                                if isinstance(f, str) and f.strip()]
    # (v1.1.30): fixed movie-fact list for the Movie Bot
    # template. A damaged movie_facts is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.30 bots behave
    # like new ones.
    facts = bot.get("movie_facts")
    if not isinstance(facts, list):
        bot["movie_facts"] = []
    else:
        bot["movie_facts"] = [f for f in facts
                              if isinstance(f, str) and f.strip()]
    # (v1.1.31): fixed tech-tip list for the Tech Bot template.
    # A damaged tech_tips is reset to empty (only non-empty
    # strings survive) — so pre-v1.1.31 bots behave like new ones.
    tips = bot.get("tech_tips")
    if not isinstance(tips, list):
        bot["tech_tips"] = []
    else:
        bot["tech_tips"] = [t for t in tips
                            if isinstance(t, str) and t.strip()]
    # (v1.1.32): fixed motivational-line list for the Motivation
    # Bot template. A damaged motivation_lines is reset to empty
    # (only non-empty strings survive) — so pre-v1.1.32 bots
    # behave like new ones (their fixed /motivate text still
    # answers, the rotation just has no list to rotate).
    lines = bot.get("motivation_lines")
    if not isinstance(lines, list):
        bot["motivation_lines"] = []
    else:
        bot["motivation_lines"] = [ln for ln in lines
                                   if isinstance(ln, str) and ln.strip()]
    # (v1.1.36): fixed offer list for the Shopping Bot template.
    # A damaged offers is reset to empty (only non-empty strings
    # survive) — so pre-v1.1.36 bots behave like new ones (their
    # fixed /offer text still answers, the rotation just has no
    # list to rotate).
    offers = bot.get("offers")
    if not isinstance(offers, list):
        bot["offers"] = []
    else:
        bot["offers"] = [o for o in offers
                         if isinstance(o, str) and o.strip()]
    # (v1.1.37): fixed weather-tip list for the Weather Bot
    # template. A damaged weather_tips is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.37 bots behave
    # like new ones (their fixed /weather text still answers,
    # the rotation just has no list to rotate).
    tips = bot.get("weather_tips")
    if not isinstance(tips, list):
        bot["weather_tips"] = []
    else:
        bot["weather_tips"] = [t for t in tips
                               if isinstance(t, str) and t.strip()]
    # (v1.1.38): fixed bhajan list for the Bhakti Bot template.
    # A damaged bhajan_lines is reset to empty (only non-empty
    # strings survive) — so pre-v1.1.38 bots behave like new ones
    # (their fixed /bhajan text still answers, the rotation just
    # has no list to rotate).
    lines = bot.get("bhajan_lines")
    if not isinstance(lines, list):
        bot["bhajan_lines"] = []
    else:
        bot["bhajan_lines"] = [ln for ln in lines
                               if isinstance(ln, str) and ln.strip()]
    # (v1.1.39): fixed sports list for the Sports Bot template.
    # A damaged sports_lines is reset to empty (only non-empty
    # strings survive) — so pre-v1.1.39 bots behave like new ones
    # (their fixed /match text still answers, the rotation just
    # has no list to rotate).
    slines = bot.get("sports_lines")
    if not isinstance(slines, list):
        bot["sports_lines"] = []
    else:
        bot["sports_lines"] = [ln for ln in slines
                               if isinstance(ln, str) and ln.strip()]
    # (v1.1.40): fixed English-word list for the English Bot
    # template. A damaged english_words is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.40 bots behave like
    # new ones (their fixed /word text still answers, the rotation
    # just has no list to rotate).
    words = bot.get("english_words")
    if not isinstance(words, list):
        bot["english_words"] = []
    else:
        bot["english_words"] = [w for w in words
                                if isinstance(w, str) and w.strip()]
    # (v1.1.41): fixed GK list for the GK Bot template. A damaged
    # gk_lines is reset to empty (only non-empty strings survive)
    # — so pre-v1.1.41 bots behave like new ones (their fixed /gk
    # text still answers, the rotation just has no list to rotate).
    glines = bot.get("gk_lines")
    if not isinstance(glines, list):
        bot["gk_lines"] = []
    else:
        bot["gk_lines"] = [ln for ln in glines
                           if isinstance(ln, str) and ln.strip()]
    # (v1.1.42): fixed festival-wish list for the Festival Bot
    # template. A damaged festival_wishes is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.42 bots behave like
    # new ones (their fixed /wish text still answers, the rotation
    # just has no list to rotate).
    fwishes = bot.get("festival_wishes")
    if not isinstance(fwishes, list):
        bot["festival_wishes"] = []
    else:
        bot["festival_wishes"] = [w for w in fwishes
                                 if isinstance(w, str) and w.strip()]
    # (v1.1.43): fixed pet-fact list for the Pet Bot template. A
    # damaged pet_facts is reset to empty (only non-empty strings
    # survive) — so pre-v1.1.43 bots behave like new ones (their
    # fixed /pet text still answers, the rotation just has no list
    # to rotate).
    pfacts = bot.get("pet_facts")
    if not isinstance(pfacts, list):
        bot["pet_facts"] = []
    else:
        bot["pet_facts"] = [f for f in pfacts
                            if isinstance(f, str) and f.strip()]
    # (v1.1.44): fixed nature-fact list for the Nature Bot
    # template. A damaged nature_facts is reset to empty (only
    # non-empty strings survive) — so pre-v1.1.44 bots behave like
    # new ones (their fixed /nature text still answers, the
    # rotation just has no list to rotate).
    nfacts = bot.get("nature_facts")
    if not isinstance(nfacts, list):
        bot["nature_facts"] = []
    else:
        bot["nature_facts"] = [f for f in nfacts
                               if isinstance(f, str) and f.strip()]
    # (v1.1.45): fixed fitness-tip list for the Fitness Bot
    # template — same shape as nature_facts above.
    ftips = bot.get("fitness_tips")
    if not isinstance(ftips, list):
        bot["fitness_tips"] = []
    else:
        bot["fitness_tips"] = [t for t in ftips
                               if isinstance(t, str) and t.strip()]
    # (v1.1.47): fixed romantic-line list for the Love Bot
    # template — same shape as fitness_tips above.
    llines = bot.get("love_lines")
    if not isinstance(llines, list):
        bot["love_lines"] = []
    else:
        bot["love_lines"] = [ln for ln in llines
                             if isinstance(ln, str) and ln.strip()]
    # (v1.1.48): fixed car-tip list for the Car Bot template —
    # same shape as love_lines above.
    ctips = bot.get("car_tips")
    if not isinstance(ctips, list):
        bot["car_tips"] = []
    else:
        bot["car_tips"] = [t for t in ctips
                           if isinstance(t, str) and t.strip()]
    # (v1.1.49): fixed job-tip list for the Job Bot template —
    # same shape as car_tips above.
    jtips = bot.get("job_tips")
    if not isinstance(jtips, list):
        bot["job_tips"] = []
    else:
        bot["job_tips"] = [t for t in jtips
                           if isinstance(t, str) and t.strip()]
    # (v1.1.50): fixed anime-pick list for the Anime Bot template
    # — same shape as job_tips above.
    atips = bot.get("anime_lines")
    if not isinstance(atips, list):
        bot["anime_lines"] = []
    else:
        bot["anime_lines"] = [t for t in atips
                              if isinstance(t, str) and t.strip()]
    # (v1.1.52): fixed friendship-line list for the Friendship Bot
    # template — same shape as anime_lines above.
    flines = bot.get("friendship_lines")
    if not isinstance(flines, list):
        bot["friendship_lines"] = []
    else:
        bot["friendship_lines"] = [t for t in flines
                                   if isinstance(t, str) and t.strip()]
    # (v1.1.53): fixed meme list for the Meme Bot template — same
    # shape as friendship_lines above.
    mlines = bot.get("meme_lines")
    if not isinstance(mlines, list):
        bot["meme_lines"] = []
    else:
        bot["meme_lines"] = [t for t in mlines
                             if isinstance(t, str) and t.strip()]
    # (v1.1.45): group first-seen dates — bot["group_first_seen"]
    # is {"<group_id>": "YYYY-MM-DD"} for GROUP chats only (the
    # "Is hafte naye groups" stat). Keys are strings (JSON-safe,
    # same as per_group_msgs below); a damaged dict is reset to
    # empty (only negative-int keys with valid dates survive, and
    # entries older than 30 days are dropped — the map never
    # grows stale); pre-v1.1.45 bots start empty (their old
    # groups stay in bot["groups"] only, never dated).
    gfs = bot.get("group_first_seen")
    if not isinstance(gfs, dict):
        bot["group_first_seen"] = {}
    else:
        cutoff = (datetime.strptime(today_ist_str(), "%Y-%m-%d").date()
                  - timedelta(days=30)).isoformat()
        clean_gfs = {}
        for gid, d in gfs.items():
            try:
                gid_int = int(gid)
            except (TypeError, ValueError):
                continue
            if gid_int < 0 and isinstance(d, str) \
                    and re.match(r"^\d{4}-\d{2}-\d{2}$", d) \
                    and d >= cutoff:
                clean_gfs[str(gid_int)] = d
        bot["group_first_seen"] = clean_gfs
    # (v1.1.46): group notes — bot["notes"] is {"name": text} for
    # the /savenote /note /notes /delnote group commands. A damaged
    # dict is reset to empty (only lowercase single-word names up
    # to MAX_NOTE_NAME_LEN with non-empty text up to
    # MAX_NOTE_TEXT_LEN survive, capped at MAX_NOTES_PER_BOT);
    # pre-v1.1.46 bots start empty. Export/import round-trips the
    # whole bot dict, so notes travel with the rest of the data.
    gn = bot.get("notes")
    if not isinstance(gn, dict):
        bot["notes"] = {}
    else:
        clean_notes = {}
        for name, ntext in gn.items():
            if not isinstance(name, str):
                continue
            nn = name.strip().lower()
            if not nn or len(nn) > MAX_NOTE_NAME_LEN \
                    or not re.fullmatch(r"[a-z0-9_]+", nn):
                continue
            if isinstance(ntext, str) and ntext.strip() \
                    and len(ntext.strip()) <= MAX_NOTE_TEXT_LEN:
                clean_notes[nn] = ntext.strip()
            if len(clean_notes) >= MAX_NOTES_PER_BOT:
                break
        bot["notes"] = clean_notes
    # (v1.1.45): child-bot reminders — bot["reminders"] is a list
    # of {"user_id": int, "text": str, "due_iso": str (UTC),
    # "id": str}. A damaged list is reset to empty; damaged
    # entries are dropped (bad user id, empty text, unparseable
    # due date, missing id); the list is capped at
    # MAX_REMINDERS_PER_BOT (oldest first out). Pre-v1.1.45 bots
    # start empty.
    rems = bot.get("reminders")
    if not isinstance(rems, list):
        bot["reminders"] = []
    else:
        clean_rems = []
        for r in rems:
            if not isinstance(r, dict):
                continue
            if not isinstance(r.get("user_id"), int):
                continue
            if not isinstance(r.get("text"), str) \
                    or not r["text"].strip():
                continue
            if not isinstance(r.get("due_iso"), str):
                continue
            try:
                datetime.fromisoformat(r["due_iso"])
            except ValueError:
                continue
            if not isinstance(r.get("id"), str) or not r["id"]:
                continue
            clean_rems.append({
                "user_id": r["user_id"],
                "text": r["text"][:MAX_REMINDER_TEXT_LEN],
                "due_iso": r["due_iso"],
                "id": r["id"],
            })
        bot["reminders"] = clean_rems[-MAX_REMINDERS_PER_BOT:]
    # (v1.1.43): per-group message counts — bot["per_group_msgs"]
    # is {"<chat_id>": count} for GROUP messages only (the
    # "Sabse active group" stat). NOTE: bot["group_msgs"] is
    # already the total group count (an int, v1.1.26) — this dict
    # is a different field on purpose, so the old int is never
    # disturbed. A damaged dict is reset to empty (only
    # negative-int keys with non-negative int counts survive);
    # pre-v1.1.43 bots start empty (their old group messages stay
    # in group_msgs only, never split per group).
    pgm = bot.get("per_group_msgs")
    if not isinstance(pgm, dict):
        bot["per_group_msgs"] = {}
    else:
        clean = {}
        for gid, n in pgm.items():
            try:
                gid_int = int(gid)
            except (TypeError, ValueError):
                continue
            if gid_int < 0 and isinstance(n, int) and n >= 0:
                clean[str(gid_int)] = n
        bot["per_group_msgs"] = clean
    # (v1.1.43): per-user owner notes — bot["user_notes"] is
    # {"<user_id>": text ≤ 200 chars}, owner-only (never shown to
    # the user). A damaged dict is reset to empty (only non-empty
    # strings ≤ 200 chars survive); pre-v1.1.43 bots start empty.
    notes = bot.get("user_notes")
    if not isinstance(notes, dict):
        bot["user_notes"] = {}
    else:
        clean_notes = {}
        for uid, note in notes.items():
            try:
                uid_int = int(uid)
            except (TypeError, ValueError):
                continue
            if (isinstance(note, str) and note.strip()
                    and len(note.strip()) <= MAX_USER_NOTE_LEN):
                clean_notes[str(uid_int)] = note.strip()
        bot["user_notes"] = clean_notes
    # (v1.1.41): per-bot daily report to the owner ("Rozana
    # report"). A non-bool daily_report reads as False (OFF) —
    # pre-v1.1.41 bots keep exactly their old behaviour (no daily
    # DM). A damaged daily_report_last_sent reads as None (never
    # sent) — so a bad stamp never blocks the first report.
    if not isinstance(bot.get("daily_report"), bool):
        bot["daily_report"] = False
    last = bot.get("daily_report_last_sent")
    if last is not None and (not isinstance(last, str)
                             or not re.match(r"^\d{4}-\d{2}-\d{2}$",
                                            last)):
        bot["daily_report_last_sent"] = None
    # (v1.1.52): per-bot daily 09:00 summary to the owner ("Daily
    # summary"). A non-bool daily_summary reads as False (OFF) —
    # pre-v1.1.52 bots keep exactly their old behaviour (no daily
    # DM). A damaged last_summary_date reads as None (never
    # sent) — so a bad stamp never blocks the first summary.
    if not isinstance(bot.get("daily_summary"), bool):
        bot["daily_summary"] = False
    # (v1.1.53): per-bot Night mode (23:00–07:00 IST). A non-bool
    # night_mode reads as False (OFF) — pre-v1.1.53 bots keep
    # exactly their old behaviour (always replies).
    if not isinstance(bot.get("night_mode"), bool):
        bot["night_mode"] = False
    last_sum = bot.get("last_summary_date")
    if last_sum is not None and (not isinstance(last_sum, str)
                                 or not re.match(
                                     r"^\d{4}-\d{2}-\d{2}$", last_sum)):
        bot["last_summary_date"] = None
    # (v1.1.39): per-bot AI short-replies toggle. A non-bool
    # ai_short reads as False (OFF) — pre-v1.1.39 bots keep their
    # existing reply length, exactly as before.
    if not isinstance(bot.get("ai_short"), bool):
        bot["ai_short"] = False
    # (v1.1.39): per-schedule start date (YYYY-MM-DD or None).
    # A damaged start_date reads as None (no start date) — so
    # pre-v1.1.39 schedules keep sending exactly as before.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict):
            start = sched.get("start_date")
            if start is not None and parse_schedule_date(start) is None:
                sched["start_date"] = None
    # (v1.1.40): per-schedule end date (YYYY-MM-DD or None).
    # A damaged end_date reads as None (no end date) — so
    # pre-v1.1.40 schedules keep sending exactly as before.
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict):
            end = sched.get("end_date")
            if end is not None and parse_schedule_date(end) is None:
                sched["end_date"] = None
    # (v1.1.27): known group chats and the fixed birthday-wish
    # list. A damaged groups is reset to empty (only int ids
    # survive, capped); a damaged birthday_wishes is reset to
    # empty (only non-empty strings survive) — so pre-v1.1.27
    # bots behave like new ones.
    groups = bot.get("groups")
    if not isinstance(groups, list):
        bot["groups"] = []
    else:
        bot["groups"] = [g for g in groups
                         if isinstance(g, int)][:MAX_BOT_USERS]
    wishes = bot.get("birthday_wishes")
    if not isinstance(wishes, list):
        bot["birthday_wishes"] = []
    else:
        bot["birthday_wishes"] = [w for w in wishes
                                  if isinstance(w, str) and w.strip()]
    monthly = bot.get("monthly_msgs")
    if (not isinstance(monthly, dict)
            or not isinstance(monthly.get("month"), str)
            or not re.match(r"^\d{4}-\d{2}$", monthly["month"])
            or not isinstance(monthly.get("count"), int)):
        bot["monthly_msgs"] = {
            "month": datetime.now(IST).strftime("%Y-%m"),
            "count": 0,
        }
    if not isinstance(bot.get("prev_month_msgs"), int):
        bot["prev_month_msgs"] = 0


def export_data_bytes(store: Store) -> bytes:
    """The whole store as data.json bytes (for /export + auto-backup).
    Every bot carries its keywords, welcome text, ai_model and
    schedules (v1.1.6) — normalized on a copy, so an export always
    round-trips those fields even for bots created before v1.1.6."""
    data = json.loads(json.dumps(store.data, ensure_ascii=False))
    for bot in data.get("bots", {}).values():
        if isinstance(bot, dict):
            _normalize_bot_fields(bot)
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def export_caption(store: Store) -> str:
    """Caption for /export (v1.1.6): file size (KB) + bot count, so the
    owner sees at a glance what the backup holds. The size is the
    actual data.json file's size when it exists."""
    try:
        size = os.path.getsize(store.path)
    except OSError:
        size = len(export_data_bytes(store))
    return (
        "💾 Bot Creater backup — data.json "
        f"({size / 1024:.1f} KB, {len(store.data.get('bots', {}))} bots)\n"
        "⚠️ Isme bot tokens + AI keys hain — "
        "kisi ko forward mat karo."
    )


def export_single_bot_bytes(store: Store, bot: dict) -> bytes:
    """One bot as a data.json-shaped file (v1.1.39): {"bots":
    {bot_id: bot}, "users": {owner_id: {"bots": [bot_id]}}} — the
    exact shape import_data_bytes accepts (bots dict + users
    dict, every bot with id + token), so the file imports with NO
    import change. The bot is normalized on a copy, so an export
    always round-trips its fields even for bots created before a
    field existed. Only this bot is in the file — nothing else
    from the store. WARNING: the file still holds this bot's token
    + AI keys, like the full /export — the caption says so."""
    data = {"bots": {}, "users": {}}
    copy = json.loads(json.dumps(bot, ensure_ascii=False))
    _normalize_bot_fields(copy)
    data["bots"][copy["id"]] = copy
    owner = copy.get("owner_id")
    if owner is not None:
        data["users"][str(owner)] = {"bots": [copy["id"]]}
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def export_single_bot_caption(bot: dict, size_bytes: int) -> str:
    """Caption for a single-bot export (v1.1.39): bot name + file
    size (KB), the token/key warning (same as /export), and the
    honest note that importing the file REPLACES all data — the
    import path restores the whole store, it never merges."""
    return (
        f"📦 **{bot.get('name')} — Bot export** "
        f"({size_bytes / 1024:.1f} KB)\n"
        "⚠️ Isme bot token + AI keys hain — "
        "kisi ko forward mat karo.\n"
        "Import karne par saara data replace ho jayega."
    )


def export_bot_data_bytes(bot: dict) -> bytes:
    """One bot's DATA as JSON (v1.1.51): name, welcome, commands,
    custom commands, keywords, schedules, group notes and stats
    counters — built from an explicit allowlist, so NO token and
    NO AI key can ever land in the file (unlike the v1.1.39 full
    bot export, which keeps the token + keys for /import). Safe
    to forward. Pure — the bot record is never mutated."""
    data = {
        "name": bot.get("name"),
        "username": bot.get("username"),
        "welcome": bot.get("welcome"),
        "commands": bot.get("commands") or {},
        "custom_commands": bot.get("custom_commands") or {},
        "keywords": bot.get("keywords") or {},
        "schedules": bot.get("schedules") or [],
        "notes": bot.get("notes") or {},
        "blocked_users": [u for u in (bot.get("blocked_users") or [])
                          if isinstance(u, int)],
        "stats": {
            "msg_count": bot.get("msg_count", 0)
            if isinstance(bot.get("msg_count"), int) else 0,
            "cmd_count": bot.get("cmd_count", 0)
            if isinstance(bot.get("cmd_count"), int) else 0,
            "users": len(bot.get("users") or []),
            "ai_replies": ai_replies_total(bot),
            "feedback_count": bot.get("feedback_count", 0)
            if isinstance(bot.get("feedback_count"), int) else 0,
            "aaj_ke_commands": daily_cmds_today(bot),
            "is_hafte_ke_commands": weekly_cmds(bot),
        },
    }
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def export_bot_data_caption(bot: dict, size_bytes: int) -> str:
    """Caption for a bot-data export (v1.1.51): bot name + file
    size (KB), and the honest note that this file has NO token
    and NO AI keys — it is data only, it cannot re-create the
    bot on import (use the full "Is bot ko export karo" file
    for that)."""
    return (
        f"📤 **{bot.get('name')} — Bot data** "
        f"({size_bytes / 1024:.1f} KB)\n"
        "Isme koi token ya AI key nahi hai — sirf bot ka data "
        "(commands, keywords, schedules, stats)."
    )


def import_data_bytes(store: Store, raw: bytes) -> tuple:
    """Validate + restore data.json bytes into the store. The CURRENT
    data is first copied to data.json.bak-<timestamp> next to the store
    file. Returns (ok, message). On failure nothing changes."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return False, "File JSON nahi hai — sahi data.json bhejo."
    if not isinstance(data, dict) \
            or not isinstance(data.get("bots"), dict) \
            or not isinstance(data.get("users"), dict):
        return False, (
            "Galat format — ye Bot Creater ka data.json nahi lagta "
            "(bots + users chahiye)."
        )
    for bid, b in data["bots"].items():
        if not isinstance(b, dict) or not b.get("id") or not b.get("token"):
            return False, f"Bot {bid} ka data adhura hai (id/token nahi)."
        _normalize_bot_fields(b)
    backup_path = (store.path + ".bak-"
                   + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"))
    try:
        if os.path.exists(store.path):
            import shutil
            shutil.copyfile(store.path, backup_path)
    except OSError as exc:
        log.warning("import backup copy failed: %s", exc)
    store.data = data
    store._ensure_defaults(store.data)
    store.save()
    return True, (
        f"Import ho gaya — {len(data['bots'])} bots, "
        f"{len(data['users'])} users."
    )


def get_auto_backup_hours(store: Store) -> int:
    """The auto-backup interval in hours (v1.1.17): Off (0) / 6 /
    12 / 24 (default). An unknown stored value reads as the 24h
    default — never trusted blindly."""
    hours = store.get_setting("auto_backup_hours",
                              DEFAULT_AUTO_BACKUP_HOURS)
    if hours not in AUTO_BACKUP_HOURS_OPTIONS:
        return DEFAULT_AUTO_BACKUP_HOURS
    return hours


def auto_backup_hours_label(store: Store) -> str:
    """The current auto-backup interval label (24 ghante by default)."""
    return AUTO_BACKUP_HOURS_OPTIONS.get(
        get_auto_backup_hours(store), "24 ghante")


def set_auto_backup_hours(store: Store, hours) -> tuple:
    """Set the auto-backup interval (0/6/12/24 hours). 0 = Off —
    never auto-backup (manual "Backup now" still works anytime).
    Returns (ok, message)."""
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        return False, (
            "Ye interval nahi hai — Off, 6, 12 ya 24 ghante chuno.")
    if hours not in AUTO_BACKUP_HOURS_OPTIONS:
        return False, (
            "Ye interval nahi hai — Off, 6, 12 ya 24 ghante chuno.")
    store.set_setting("auto_backup_hours", hours)
    return True, (
        f"Auto-backup set ho gaya ✅ "
        f"({AUTO_BACKUP_HOURS_OPTIONS[hours]})"
        if hours else "Auto-backup band ho gaya ✅ (Off)"
    )


def auto_backup_due(store: Store, now: float = None) -> bool:
    """True when the auto-backup interval allows another backup.
    (v1.1.17) The Owner Panel interval picker sets the cadence —
    Off (0) never auto-backs up, otherwise at least that many hours
    (and never sooner than the 10-minute throttle) since the last
    backup. The 24h default means at most one auto-backup a day."""
    hours = get_auto_backup_hours(store)
    if not hours:
        return False
    last = store.get_setting("last_auto_backup_ts", 0) or 0
    interval = max(AUTO_BACKUP_MIN_INTERVAL_SECS, hours * 3600)
    return (now if now is not None else time.time()) - last >= interval


async def maybe_auto_backup(client, store: Store, reason: str = "",
                            force: bool = False) -> bool:
    """Send data.json to the OWNER as a document after an important
    change (create/delete/key change), at most once per 10 minutes.
    force=True skips the throttle — the manual "Backup now" button
    (v1.1.7) uses it. Best-effort — never raises, never logs file
    contents. Returns True when a backup was actually sent."""
    if not force and not auto_backup_due(store):
        return False
    try:
        await client.send_document(
            OWNER_ID, store.path,
            caption=(
                "💾 Bot Creater backup — data.json\n"
                f"({reason or 'auto backup'})\n"
                "⚠️ Isme bot tokens + AI keys hain — "
                "kisi ko forward mat karo."
            ),
        )
        store.set_setting("last_auto_backup_ts", time.time())
        log.info("auto backup sent (%s)", reason or "auto backup")
        return True
    except Exception as exc:
        log.warning("auto backup failed: %s", exc)
        return False


def dashboard_stats(store: Store) -> dict:
    """Owner Panel dashboard counts."""
    bots = store.data.get("bots", {})
    return {
        "total_users": len(store.data.get("users", {})),
        "total_bots": len(bots),
        "active_bots": sum(1 for b in bots.values() if b.get("on")),
        "total_messages": sum(b.get("msg_count", 0) for b in bots.values()),
    }


def broadcast_recipients(store: Store, target: str = "all",
                         bot_id: str = None) -> list:
    """Master-bot user ids for a broadcast target (v1.1.5).
    "all" = everyone, "owners" = users with at least one bot,
    "no_bots" = users whose bot list is empty (e.g. deleted them all).
    (v1.1.23) "one_bot" = the known users of ONE child bot (bot_id
    required — without it, or for an unknown bot, nobody). Unknown
    target falls back to "all"."""
    if target == "one_bot":
        bot = store.get_bot(bot_id) if bot_id else None
        return bot_user_ids(bot) if bot else []
    users = store.data.get("users", {})
    out = []
    for uid, rec in users.items():
        if not str(uid).lstrip("-").isdigit():
            continue
        has_bots = bool((rec or {}).get("bots"))
        if target == "owners" and not has_bots:
            continue
        if target == "no_bots" and has_bots:
            continue
        out.append(int(uid))
    return out


BROADCAST_TARGETS = {
    "all": "👥 All users",
    "owners": "🤖 Bot owners only",
    "no_bots": "🆕 Users with no bots",
    "one_bot": "🤖 Ek bot ke users",
}


def owner_broadcast_group_total(store: Store, bot_id: str = None) -> int:
    """Total tracked groups for an owner broadcast preview
    (v1.1.45): every child bot's bot["groups"] added up — or just
    the one picked bot's groups when bot_id is given (the
    "one_bot" target). The broadcast itself goes to USERS only;
    the groups total is context (how many group chats this owner's
    bots are in), never recipients. Pure."""
    total = 0
    bots = store.data.get("bots", {}).values()
    for b in bots:
        if not isinstance(b, dict):
            continue
        if bot_id is not None and b.get("id") != bot_id:
            continue
        total += len(bot_group_ids(b))
    return total


def owner_broadcast_preview_text(store: Store, target: str,
                                 bot_id: str, body: str) -> str:
    """The Owner Panel broadcast preview (v1.1.45): the exact text
    plus the target counts — users who will get it AND groups
    (context only, the broadcast goes to users). One shared
    builder for all three preview sites (typed text, template
    use, template save), so they can never drift apart. Pure —
    the caller still sends it (edit or reply)."""
    recipients = broadcast_recipients(store, target, bot_id=bot_id)
    if target == "one_bot":
        bot = store.get_bot(bot_id) if bot_id else None
        label = (f"Ek bot ke users ({bot.get('name')} — "
                 f"{len(recipients)} users)") if bot \
            else "Ek bot ke users"
    else:
        label = BROADCAST_TARGETS.get(target, "All users")
    groups = owner_broadcast_group_total(store, bot_id=bot_id)
    return (
        f"📣 **Broadcast preview** ({label})\n\n"
        f"{(body or '')[:500]}\n\n"
        f"👥 Users: {len(recipients)}\n"
        f"💬 Groups (bots me): {groups}\n\n"
        "Bhejun?"
    )


# Per-bot broadcast target labels (v1.1.17 "all"/"active",
# v1.1.27 "dm"/"groups", v1.1.44 "one_group") — one place for
# the picker, the preview and the history entry, so they can
# never drift apart.
BBC_TARGET_LABELS = {
    "all": "All users",
    "active": "Active users (last 7 days)",
    "dm": "DM only",
    "groups": "Groups only",
    "one_group": "Sirf ek group",
}


def bot_broadcast_recipients(bot: dict, target: str = "all",
                             group_id=None) -> list:
    """Recipient ids for a per-bot broadcast target (v1.1.17/27):
    "all" = every known user, "active" = users seen in the last 7
    days, "dm" = known users only (positive ids — group chats are
    negative, so they never sneak in), "groups" = the bot's known
    group chats (bot["groups"], recorded on counted group
    messages). (v1.1.44) "one_group" = just the one tracked group
    given by group_id — any other group_id (unknown, not tracked,
    damaged) reads as no recipients, never "all". Unknown target
    falls back to "all". Pure."""
    if target == "active":
        return bot_active_user_ids(bot)
    if target == "dm":
        return [uid for uid in bot_user_ids(bot) if uid > 0]
    if target == "groups":
        return bot_group_ids(bot)
    if target == "one_group":
        # (v1.1.44) Only the one picked group — and only when it
        # is actually tracked by this bot. Anything else reads as
        # no recipients (the caller shows the polite line).
        try:
            gid = int(group_id)
        except (TypeError, ValueError):
            return []
        return [gid] if gid in bot_group_ids(bot) else []
    return bot_user_ids(bot)


def is_user_blocked(store: Store, user_id: int) -> bool:
    """True when the owner blocked this user (v1.1.5). The owner can
    never be blocked. Bots created before v1.1.5 have no flag."""
    if is_owner(user_id):
        return False
    rec = store.data.get("users", {}).get(str(user_id)) or {}
    return bool(rec.get("blocked"))


def set_user_blocked(store: Store, user_id: int, blocked: bool) -> bool:
    """Block/unblock a user (v1.1.5). Returns False when the user does
    not exist or is the owner (owner can never be blocked)."""
    if is_owner(user_id):
        return False
    rec = store.data.get("users", {}).get(str(user_id))
    if rec is None:
        return False
    rec["blocked"] = bool(blocked)
    store.save()
    return True


# Polite message a blocked user gets instead of any bot function.
BLOCKED_MSG = (
    "🚫 Aapko Bot Creater se rok diya gaya hai — "
    "owner se contact karo 🙂"
)


def is_owner(user_id: int) -> bool:
    return int(user_id) == OWNER_ID


def is_newbot_allowed(store: Store, user_id: int) -> bool:
    """False when maintenance is ON and the user is not the owner."""
    if store.get_setting("maintenance", False) and not is_owner(user_id):
        return False
    return True


def ai_key_status(provider: str = "openrouter") -> str:
    """API key status for a provider — Set/Not set ONLY, never the value."""
    return "Set ✅" if _ai_key_for(provider) else "Not set ❌"


# --------------------------------------------------------------------------
# Per-bot AI keys (v1.1.4, Bug B) — STANDING RULE: the master's keys are
# NEVER used for a child bot. A child bot that needs AI (agent build or
# AI chat) uses ONLY its owner's own key, stored per-bot in
# bot["ai_keys"]. If the owner never gives one, the child is built with
# AI OFF and told how to add the key later (My Bots -> AI Key).
# --------------------------------------------------------------------------

def bot_ai_key(bot: dict, provider: str = "openrouter") -> str:
    """Usable per-bot API key for a provider. A key with the wrong format
    is ignored — never sent. The value is NEVER logged or echoed back.
    Bots created before v1.1.4 have no ai_keys field at all."""
    keys = bot.get("ai_keys") or {}
    prefix = _AI_KEY_PREFIXES.get(provider, "")
    key = (keys.get(provider) or "").strip()
    if key and (not prefix or key.startswith(prefix)):
        return key
    return ""


def bot_ai_key_status(bot: dict, provider: str = "openrouter") -> str:
    """Per-bot key status — Set/Not set ONLY, never the value."""
    return "Set ✅" if bot_ai_key(bot, provider) else "Not set ❌"


def set_bot_ai_key(store: Store, bot: dict, provider: str,
                   key: str) -> tuple:
    """Save (or remove, with an empty key) a per-bot AI key. The key is
    validated by format only and is NEVER echoed back. Saves to disk.
    Returns (ok, message)."""
    if provider not in AI_PROVIDERS:
        return False, "Unknown provider."
    key = (key or "").strip()
    if not key:
        (bot.get("ai_keys") or {}).pop(provider, None)
        store.set_bot(bot)
        return True, "AI key hata di gayi."
    prefix = _AI_KEY_PREFIXES.get(provider, "")
    if prefix and not key.startswith(prefix):
        return False, (
            f"Key ka format galat hai — {AI_PROVIDERS[provider]['label']} "
            f"key '{prefix}...' se shuru hoti hai."
        )
    bot.setdefault("ai_keys", {})[provider] = key
    store.set_bot(bot)
    return True, "AI key save ho gayi ✅"


def remove_bot_ai_key(store: Store, bot: dict,
                      provider: str = "openrouter") -> tuple:
    """Remove one per-bot AI key (v1.1.29): the stored key for this
    provider is dropped and the bot's AI chat is switched OFF —
    without a key the AI has no meaning, and the master's key is
    NEVER used for a child bot. Returns (ok, message): when no
    usable key is set, nothing is changed. The key value is never
    returned, logged or displayed — only the masked status line
    (bot_ai_key_masked / bot_ai_key_status) shows the change."""
    if provider not in AI_PROVIDERS:
        return False, "Unknown provider."
    if not bot_ai_key(bot, provider):
        return False, "Pehle se koi key nahi hai 🙂"
    (bot.get("ai_keys") or {}).pop(provider, None)
    bot["ai_chat"] = False
    store.set_bot(bot)
    return True, "AI key hata di gayi ✅ AI chat OFF ho gaya."


def ensure_ai_key_or_disable(store: Store, bot: dict) -> bool:
    """If the bot wants AI chat but has no per-bot OpenRouter key, turn
    AI OFF (a child must never silently run on the master's key).
    Returns True when AI was disabled for this reason."""
    if bot.get("ai_chat") and not bot_ai_key(bot):
        bot["ai_chat"] = False
        store.set_bot(bot)
        return True
    return False


AI_KEY_HOWTO = (
    "AI ke liye tumhari apni OpenRouter key chahiye (free key: "
    "openrouter.ai/keys se milti hai).\n"
    "My Bots → apna bot → 🔑 AI Key se daalo — key kabhi dikhayi nahi jayegi."
)


# --------------------------------------------------------------------------
# Templates (one-tap starters)
# --------------------------------------------------------------------------

TEMPLATES = {
    "ai_chat": {
        "label": "🤖 AI Chat Bot",
        "desc": "AI se baat karne wala bot",
        "patch": {
            "ai_chat": True,
            "ai_prompt": (
                "You are a sweet, funny desi friend chatting on Telegram. "
                "Reply in short casual Hinglish (Hindi in Roman letters), "
                "1-2 lines, friendly and playful."
            ),
            "welcome": "Hiee! Main tumhara AI dost hoon 💕 Kuch bhi pooch lo!",
            "commands": {
                "/start": {"text": "Hiee! Main tumhara AI dost hoon 💕 Kuch bhi pooch lo!", "buttons": []},
                "/help": {"text": "Bas mujhse baat karo, main AI se jawab dunga 🙂", "buttons": []},
            },
            "keywords": {"hi": "Hiee! Kaise ho? 🙂", "hello": "Helloo! 👋"},
        },
    },
    "welcome": {
        "label": "👋 Welcome Bot",
        "desc": "Group me naye members ka welcome",
        "patch": {
            "ai_chat": False,
            "welcome": "Welcome! 🎉 Group ke rules padh lo: /rules",
            "commands": {
                "/start": {"text": "Namaste! Main welcome bot hoon 👋", "buttons": []},
                "/help": {"text": "Commands: /rules — group rules", "buttons": []},
                "/rules": {"text": "📜 Group Rules:\n1. Respect sabki karo\n2. Spam mat karo\n3. Link share karne se pehle admin se poocho", "buttons": []},
            },
            "keywords": {},
        },
    },
    "filestore": {
        "label": "📁 File Store Bot",
        "desc": "Files store karne wala starter bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste! Main file store bot hoon 📁 /help likho.",
            "commands": {
                "/start": {"text": "Namaste! Main file store bot hoon 📁 /help likho.", "buttons": []},
                "/help": {"text": "Commands:\n/files — saved files ki list\n/about — bot ke baare me", "buttons": []},
                "/files": {"text": "Abhi koi file save nahi hai. (File save feature v2 me aayega.)", "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖", "buttons": []},
            },
            "keywords": {},
        },
    },
    "quiz": {
        "label": "❓ Quiz Bot",
        "desc": "Quiz/trivia khelne wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste! Main quiz bot hoon ❓ /quiz likho aur kheliye!",
            "commands": {
                "/start": {"text": "Namaste! Main quiz bot hoon ❓ /quiz likho aur kheliye!", "buttons": []},
                "/help": {"text": "Commands:\n/quiz — naya sawal\n/score — apna score dekho", "buttons": []},
                "/quiz": {"text": "❓ Quiz time!\n\nQ1: Bharat ki rajdhani kya hai?\nA) Mumbai  B) Delhi  C) Kolkata\n\nJawab likho: 'Q1 Delhi' 🙂", "buttons": []},
                "/score": {"text": "🏆 Tumhara score: 0\nRoz /quiz khelo aur score badhao!", "buttons": []},
            },
            "keywords": {
                "quiz": "Quiz khelne ke liye /quiz likho ❓",
                "score": "Apna score dekhne ke liye /score likho 🏆",
            },
        },
    },
    "faq": {
        "label": "🙋 FAQ / Support Bot",
        "desc": "Sawalon ke jawab + support wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste! Main support bot hoon 🙋 Sawal ho to /faq likho ya seedha likho.",
            "commands": {
                "/start": {"text": "Namaste! Main support bot hoon 🙋 Sawal ho to /faq likho ya seedha likho.", "buttons": []},
                "/help": {"text": "Commands:\n/faq — aksar puche jaane wale sawal\n/contact — support se contact karo", "buttons": []},
                "/faq": {"text": "❓ FAQs:\n• Price kya hai? — 'price' likho\n• Timing kya hai? — 'timing' likho\n• Support chahiye? — /contact likho", "buttons": []},
                "/contact": {"text": "📞 Support se contact karne ke liye yahan apna sawal likho, ya group admin se baat karo. Jaldi jawab milega 🙂", "buttons": []},
            },
            "keywords": {
                "price": "Hamare plans aur price /faq me dekho 🙂",
                "timing": "Support timing: subah 9 baje se raat 9 baje tak 🙂",
                "support": "Support ke liye /contact likho 📞",
            },
        },
    },
    "motivation": {
        "label": "💪 Motivation Bot",
        "desc": "Motivation aur positivity wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 💪 Main tumhara motivation bot hoon — jab bhi low feel karo, /motivate likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 💪 Main tumhara motivation bot hoon — jab bhi low feel karo, /motivate likho!", "buttons": []},
                "/help": {"text": "Commands:\n/motivate — aaj ki motivation\n/about — bot ke baare me", "buttons": []},
                "/motivate": {"text": MOTIVATION_LINES[0], "buttons": []},
            },
            "keywords": {
                "motivate": "💪 Chalo, ek chhota kadam aaj hi lete hain — tum kar sakte ho!",
                "inspire": "✨ Sapne wo nahi jo neend me aaye — sapne wo hain jo neend uda de. Aage badho!",
                "sad": "💛 Sad feel hona normal hai, dost. Ek gehri saans lo — kal naya din hai, aur tum strong ho 🙂",
                "tired": "😴 Thak gaye ho? Thoda rest lo, paani piyo — phir dobara shuru karo. Haar mat maano 💪",
            },
            "motivation_lines": MOTIVATION_LINES,
        },
    },
    "shayari": {
        "label": "🎭 Shayari Bot",
        "desc": "Shayari aur dard-e-dil wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎭 Main tumhara shayari bot hoon — /shayari likho aur dil ki baat suno!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎭 Main tumhara shayari bot hoon — /shayari likho aur dil ki baat suno!", "buttons": []},
                "/help": {"text": "Commands:\n/shayari — aaj ki shayari\n\nKeywords: shayari, dard, mohabbat, dosti", "buttons": []},
                "/shayari": {"text": "🎭 Shayari:\n\n\"Dil ke kone me chhupa hai ek afsana,\nMohabbat me dooba hai ye zamana.\"\n\nAur sunna ho to 'shayari' likho 🙂", "buttons": []},
            },
            "keywords": {
                "shayari": "🎭 \"Zindagi ek shayari hai, har pal ek misra —\njo samajh gaya, wo jee gaya apna kissa.\" 🙂",
                "dard": "💔 \"Dard bhi ek shayari hai, jo dil se nikalti hai —\njo seh gaya, wo hi to sach me jeeta hai.\"",
                "mohabbat": "❤️ \"Mohabbat wo khamoshi hai jo dil sunta hai,\njo samajh gaya, wo hi to apna hota hai.\" 🙂",
                "dosti": "🤝 \"Dosti wo daulat hai jo kabhi kam nahi hoti,\ndost ho to har raasta aasan lagta hai.\" 🙂",
            },
        },
    },
    "study": {
        "label": "📚 Study Bot",
        "desc": "Padhai aur exam motivation wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 📚 Main tumhara study bot hoon — padhai, exam aur motivation ke liye /tip likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 📚 Main tumhara study bot hoon — padhai, exam aur motivation ke liye /tip likho!", "buttons": []},
                "/help": {"text": "Commands:\n/tip — aaj ki padhai tip\n\nKeywords: padhai, study, motivation, exam, timetable", "buttons": []},
                "/tip": {"text": "📚 Padhai tip:\n\n25 minute padho, 5 minute break lo (Pomodoro) — chhote sessions me focus zyada rehta hai. Aaj ek chapter ka ek hissa poora karo! 🙂", "buttons": []},
            },
            "keywords": {
                "padhai": "📚 Padhai ka best time wahi hai jab tum shuru karte ho — abhi ek page padh lo! 🙂",
                "study": "📚 Study tip: pehle tough topic karo, phir easy — dimaag fresh rehta hai 🙂",
                "motivation": "💪 Yaad rakho: roz thoda-thoda padhna hi toppers ki aadat hai. Tum bhi kar sakte ho!",
                "exam": "📝 Exam ke liye: revision > naya padhna. Purane notes dobara padho aur ek mock test lo 🙂",
                "timetable": "⏰ Timetable tip: har din ke 3 fixed study slots banao — subah, dopahar, shaam — aur unhe nibhao 🙂",
            },
        },
    },
    "joke": {
        "label": "😂 Joke Bot",
        "desc": "Jokes aur hasi-mazaak wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 😂 Main tumhara joke bot hoon — hasna ho to /joke likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 😂 Main tumhara joke bot hoon — hasna ho to /joke likho!", "buttons": []},
                "/help": {"text": "Commands:\n/joke — ek naya joke\n\nKeywords: joke, hasna, mazaak", "buttons": []},
                "/joke": {"text": JOKES[0], "buttons": []},
            },
            "keywords": {
                "joke": "😂 Ek joke suno: /joke likho, hasi aa jayegi!",
                "hasna": "😂 Hasna sehat ke liye achha hai — /joke likho aur haso!",
                "mazaak": "😄 Mazaak ka mood hai? /joke likho, ek dum fresh joke milega!",
            },
            "jokes": JOKES,
        },
    },
    "music": {
        "label": "🎵 Music Bot",
        "desc": "Gaane aur music wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎵 Main tumhara music bot hoon — gaana sunna ho to /song likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎵 Main tumhara music bot hoon — gaana sunna ho to /song likho!", "buttons": []},
                "/help": {"text": "Commands:\n/song — aaj ka gaana\n\nKeywords: gaana, music, song", "buttons": []},
                "/song": {"text": "🎵 Aaj ka gaana:\n\n\"Tum Hi Ho\" — Arijit Singh 🎶\n\nAur chahiye to 'gaana' likho 🙂", "buttons": []},
            },
            "keywords": {
                "gaana": "🎵 Gaana sunna hai? /song likho — aaj ka gaana suno!",
                "music": "🎶 Music ka mood hai? /song likho, ek achha gaana milega!",
                "song": "🎵 Song sunna hai to /song likho 🙂",
            },
        },
    },
    "game": {
        "label": "🎲 Game Bot",
        "desc": "Games aur dice wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎲 Main tumhara game bot hoon — khelna ho to /dice likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎲 Main tumhara game bot hoon — khelna ho to /dice likho!", "buttons": []},
                "/help": {"text": "Commands:\n/dice — dice roll karo\n\nKeywords: game, khelo, dice, coin", "buttons": []},
                "/dice": {"text": DICES[0], "buttons": []},
            },
            "keywords": {
                "game": "🎲 Game khelna hai? /dice likho — dice roll karo!",
                "khelo": "🎲 Chalo khelte hain! /dice likho aur apni kismat aazmao!",
                "dice": "🎲 Dice roll karna hai? /dice likho 🙂",
                "coin": "🪙 Coin toss? Abhi sirf dice hai — /dice likho!",
            },
            "dice": DICES,
        },
    },
    "news": {
        "label": "📰 News Bot",
        "desc": "Taaza khabar aur headlines wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 📰 Main tumhara news bot hoon — taaza khabar ke liye /news likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 📰 Main tumhara news bot hoon — taaza khabar ke liye /news likho!", "buttons": []},
                "/help": {"text": "Commands:\n/news — aaj ki taaza khabar\n\nKeywords: news, khabar, headline, taaza", "buttons": []},
                "/news": {"text": "📰 Aaj ki taaza khabar:\n\n• Mausam: halki baarish ki sambhavna hai, chhata saath rakho ☔\n• Cricket: India ne match jeeta! 🏏\n• Technology: naya smartphone launch hua 📱\n\nAur khabar chahiye to 'news' likho 🙂", "buttons": []},
            },
            "keywords": {
                "news": "📰 Taaza khabar ke liye /news likho!",
                "khabar": "📰 Khabar sunni hai? /news likho — aaj ki headlines milegi!",
                "headline": "📰 Aaj ki headlines dekhni hain? /news likho!",
                "taaza": "📰 Taaza khabar ke liye /news likho 🙂",
            },
        },
    },
    "dicebot": {
        "label": "🎲 Dice Bot",
        "desc": "Dice roll aur kismat aazmane wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎲 Main tumhara dice bot hoon — kismat aazmani ho to /roll likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎲 Main tumhara dice bot hoon — kismat aazmani ho to /roll likho!", "buttons": []},
                "/help": {"text": "Commands:\n/roll — dice roll karo (1–6)\n\nKeywords: dice, pasha, number, luck", "buttons": []},
                "/roll": {"text": "🎲 Dice roll karna hai? /roll likho 🙂", "buttons": []},
            },
            "keywords": {
                "dice": "🎲 Dice roll karna hai? /roll likho — kismat aazmao!",
                "pasha": "🎲 Pasha phenkna hai? /roll likho 🙂",
                "number": "🔢 Apna lucky number dekhna hai? /roll likho — dice batayega!",
                "luck": "🍀 Kismat aazmani hai? /roll likho, dice girao!",
            },
        },
    },
    "poll": {
        "label": "🗳️ Poll Bot",
        "desc": "Poll aur voting wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🗳️ Main tumhara poll bot hoon — vote karna ho to /poll likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🗳️ Main tumhara poll bot hoon — vote karna ho to /poll likho!", "buttons": []},
                "/help": {"text": "Commands:\n/poll — naya poll banao\n\nKeywords: poll, vote, chunav", "buttons": []},
                "/poll": {"text": "🗳️ Aaj ka poll:\n\nQ: Chai ya Coffee?\n1️⃣ Chai ☕\n2️⃣ Coffee ☕\n\nApna vote likho: 'Chai' ya 'Coffee' 🙂", "buttons": []},
            },
            "keywords": {
                "poll": "🗳️ Poll me vote karna hai? /poll likho — aaj ka sawal dekho!",
                "vote": "🗳️ Vote dena hai? /poll likho 🙂",
                "chunav": "🗳️ Chunav ka sawal hai? /poll likho — vote karo!",
            },
        },
    },
    "quote": {
        "label": "📖 Quote Bot",
        "desc": "Anmol vichaar aur quotes wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 📖 Main tumhara quote bot hoon — anmol vichaar sunna ho to /quote likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 📖 Main tumhara quote bot hoon — anmol vichaar sunna ho to /quote likho!", "buttons": []},
                "/help": {"text": "Commands:\n/quote — aaj ka anmol vichaar\n\nKeywords: quote, anmol, vichaar, suvichar", "buttons": []},
                "/quote": {"text": QUOTES[0], "buttons": []},
            },
            "keywords": {
                "quote": "📖 Anmol vichaar sunna hai? /quote likho 🙂",
                "anmol": "📖 Anmol vichaar ke liye /quote likho — aaj ka vichaar suno!",
                "vichaar": "📖 Ek achha vichaar sunna hai? /quote likho 🙂",
                "suvichar": "📖 Suvichar sunna hai to /quote likho — dil ko chhoo jayega!",
            },
            "quotes": QUOTES,
        },
    },
    "fact": {
        "label": "🧠 Fact Bot",
        "desc": "Rochak tathya aur facts wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🧠 Main tumhara fact bot hoon — rochak tathya sunna ho to /fact likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🧠 Main tumhara fact bot hoon — rochak tathya sunna ho to /fact likho!", "buttons": []},
                "/help": {"text": "Commands:\n/fact — aaj ka rochak tathya\n\nKeywords: fact, tathya, rochak", "buttons": []},
                "/fact": {"text": FACTS[0], "buttons": []},
            },
            "keywords": {
                "fact": "🧠 Rochak tathya sunna hai? /fact likho 🙂",
                "tathya": "🧠 Tathya sunna hai to /fact likho — rochak baat suno!",
                "rochak": "🧠 Rochak tathya ke liye /fact likho 🙂",
            },
            "facts": FACTS,
        },
    },
    "recipe": {
        "label": "🍳 Recipe Bot",
        "desc": "Khana aur recipes wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🍳 Main tumhara recipe bot hoon — khana banana ho to /recipe likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🍳 Main tumhara recipe bot hoon — khana banana ho to /recipe likho!", "buttons": []},
                "/help": {"text": "Commands:\n/recipe — aaj ki recipe\n\nKeywords: recipe, khana, banana, swad", "buttons": []},
                "/recipe": {"text": RECIPES[0], "buttons": []},
            },
            "keywords": {
                "recipe": "🍳 Recipe chahiye? /recipe likho — aaj ki recipe milegi!",
                "khana": "🍳 Khana banana hai? /recipe likho — ek simple recipe milegi!",
                "banana": "🍳 Kya banana hai? /recipe likho — aaj ki recipe dekho!",
                "swad": "😋 Swad chahiye? /recipe likho — tasty recipe milegi!",
            },
            "recipes": RECIPES,
        },
    },
    "story": {
        "label": "📜 Story Bot",
        "desc": "Chhoti kahaniyan sunane wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 📜 Main tumhara story bot hoon — kahani sunna ho to /story likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 📜 Main tumhara story bot hoon — kahani sunna ho to /story likho!", "buttons": []},
                "/help": {"text": "Commands:\n/story — aaj ki kahani\n\nKeywords: story, kahani", "buttons": []},
                "/story": {"text": STORIES[0], "buttons": []},
            },
            "keywords": {
                "story": "📜 Kahani sunna hai? /story likho — aaj ki kahani milegi!",
                "kahani": "📜 Kahani sunna hai? /story likho — ek chhoti si kahani suno!",
            },
            "stories": STORIES,
        },
    },
    "riddle": {
        "label": "🧩 Riddle Bot",
        "desc": "Paheliyan aur dimagi sawal wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🧩 Main tumhara riddle bot hoon — paheli sunna ho to /riddle likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🧩 Main tumhara riddle bot hoon — paheli sunna ho to /riddle likho!", "buttons": []},
                "/help": {"text": "Commands:\n/riddle — aaj ki paheli\n\nKeywords: riddle, paheli, dimagi", "buttons": []},
                "/riddle": {"text": RIDDLES[0], "buttons": []},
            },
            "keywords": {
                "riddle": "🧩 Paheli sunna hai? /riddle likho — dimagi sawal milega!",
                "paheli": "🧩 Paheli sunna hai? /riddle likho — ek dimagi paheli suno!",
                "dimagi": "🧩 Dimagi kasrat karni hai? /riddle likho — paheli milegi!",
            },
            "riddles": RIDDLES,
        },
    },
    "health": {
        "label": "🏋️ Health Bot",
        "desc": "Sehat aur fitness tips wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🏋️ Main tumhara health bot hoon — sehat ki tip chahiye to /workout likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🏋️ Main tumhara health bot hoon — sehat ki tip chahiye to /workout likho!", "buttons": []},
                "/help": {"text": "Commands:\n/workout — aaj ki health tip\n\nKeywords: sehat, health, exercise, yoga", "buttons": []},
                "/workout": {"text": HEALTH_TIPS[0], "buttons": []},
            },
            "keywords": {
                "sehat": "🏋️ Sehat ke liye /workout likho — aaj ki health tip milegi!",
                "health": "🏋️ Health tip chahiye? /workout likho 🙂",
                "exercise": "🏋️ Exercise ki tip chahiye? /workout likho — roz ki ek tip milegi!",
                "yoga": "🧘 Yoga se tan-man dono fit rehte hain — /workout likho, aaj ki tip suno!",
            },
            "health_tips": HEALTH_TIPS,
        },
    },
    "birthday": {
        "label": "🎂 Birthday Bot",
        "desc": "Janmdin ki shubhkamnayein wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎂 Main tumhara birthday bot hoon — janmdin ki shubhkamnayein chahiye to /birthday likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎂 Main tumhara birthday bot hoon — janmdin ki shubhkamnayein chahiye to /birthday likho!", "buttons": []},
                "/help": {"text": "Commands:\n/birthday — janmdin ki shubhkamnayein\n\nKeywords: birthday, janmdin", "buttons": []},
                "/birthday": {"text": BIRTHDAY_WISHES[0], "buttons": []},
            },
            "keywords": {
                "birthday": "🎂 Janmdin mubarak! /birthday likho — ek pyari si shubhkamnayein milegi!",
                "janmdin": "🎂 Janmdin ki shubhkamnayein chahiye? /birthday likho — aaj ka din khaas banao! 🎉",
            },
            "birthday_wishes": BIRTHDAY_WISHES,
        },
    },
    "travel": {
        "label": "✈️ Travel Bot",
        "desc": "Travel tips aur trip planning wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! ✈️ Main tumhara travel bot hoon — trip ki tip chahiye to /trip likho!",
            "commands": {
                "/start": {"text": "Namaste dost! ✈️ Main tumhara travel bot hoon — trip ki tip chahiye to /trip likho!", "buttons": []},
                "/help": {"text": "Commands:\n/trip — aaj ki travel tip\n\nKeywords: travel, trip, ghumo, yatra", "buttons": []},
                "/trip": {"text": TRAVEL_TIPS[0], "buttons": []},
            },
            "keywords": {
                "travel": "✈️ Travel tip chahiye? /trip likho — aaj ki tip milegi!",
                "trip": "✈️ Trip ki tip chahiye? /trip likho — ghumne ki taiyaari karo!",
                "ghumo": "✈️ Ghumne ka plan hai? /trip likho — ek travel tip milegi!",
                "yatra": "✈️ Yatra ki tip chahiye? /trip likho — safar ki taiyaari karo!",
            },
            "travel_tips": TRAVEL_TIPS,
        },
    },
    "cricket": {
        "label": "🏏 Cricket Bot",
        "desc": "Cricket facts aur tips wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🏏 Main tumhara cricket bot hoon — cricket ka fact ya tip chahiye to /cricket likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🏏 Main tumhara cricket bot hoon — cricket ka fact ya tip chahiye to /cricket likho!", "buttons": []},
                "/help": {"text": "Commands:\n/cricket — aaj ka cricket fact\n\nKeywords: cricket, score, match, khel", "buttons": []},
                "/cricket": {"text": CRICKET_FACTS[0], "buttons": []},
            },
            "keywords": {
                "cricket": "🏏 Cricket ka fact chahiye? /cricket likho — aaj ka fact milega!",
                "score": "🏏 Score ki baat hai? /cricket likho — ek cricket fact milega!",
                "match": "🏏 Match dekh rahe ho? /cricket likho — cricket ki ek baat jaan lo!",
                "khel": "🏏 Khel ki baat hai? /cricket likho — ek cricket fact milega!",
            },
            "cricket_facts": CRICKET_FACTS,
        },
    },
    "movie": {
        "label": "🎬 Movie Bot",
        "desc": "Filmy facts aur movie recommendations wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎬 Main tumhara movie bot hoon — film ki baat karni ho to /movie likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎬 Main tumhara movie bot hoon — film ki baat karni ho to /movie likho!", "buttons": []},
                "/help": {"text": "Commands:\n/movie — aaj ki movie baat\n\nKeywords: movie, film, cinema", "buttons": []},
                "/movie": {"text": MOVIE_FACTS[0], "buttons": []},
            },
            "keywords": {
                "movie": "🎬 Movie ki baat hai? /movie likho — ek filmy baat milegi!",
                "film": "🎬 Film dekhni hai? /movie likho — aaj ki movie baat suno!",
                "cinema": "🎬 Cinema ki baat hai? /movie likho — ek movie fact milega!",
            },
            "movie_facts": MOVIE_FACTS,
        },
    },
    "tech": {
        "label": "💻 Tech Bot",
        "desc": "Tech tips aur computer/mobile wali baat-cheet wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 💻 Main tumhara tech bot hoon — computer, mobile ya laptop ki baat karni ho to /tech likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 💻 Main tumhara tech bot hoon — computer, mobile ya laptop ki baat karni ho to /tech likho!", "buttons": []},
                "/help": {"text": "Commands:\n/tech — aaj ki tech tip\n\nKeywords: tech, computer, mobile, laptop", "buttons": []},
                "/tech": {"text": TECH_TIPS[0], "buttons": []},
            },
            "keywords": {
                "tech": "💻 Tech ki baat hai? /tech likho — ek tech tip milegi!",
                "computer": "💻 Computer ki baat hai? /tech likho — aaj ki tech tip suno!",
                "mobile": "📱 Mobile ki baat hai? /tech likho — ek tech tip milegi!",
                "laptop": "💻 Laptop ki baat hai? /tech likho — aaj ki tech tip suno!",
            },
            "tech_tips": TECH_TIPS,
        },
    },
    # v1.1.33: Finance Bot — paise bachane aur budget wale tips.
    # Same shape as the other templates: welcome, /start /help
    # /tip /about commands, money keywords. No rotation list, so
    # apply_template needs no new clear rule.
    "finance": {
        "label": "💰 Finance Bot",
        "desc": "Paise bachane aur budget wale tips wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 💰 Main tumhara finance bot hoon — paise bachane aur budget ke tips ke liye /tip likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 💰 Main tumhara finance bot hoon — paise bachane aur budget ke tips ke liye /tip likho!", "buttons": []},
                "/help": {"text": "Commands:\n/tip — aaj ki money-saving tip\n/about — bot ke baare me\n\nKeywords: paise, bachat, budget, kharcha", "buttons": []},
                "/tip": {"text": "💰 Money-saving tip:\n\nHar kharche se pehle ek baar socho — 'ye zaroorat hai ya shauk?' Zaroorat pe kharch karo, shauk ke liye budget banao 🙂\n\nAur tip chahiye to 'paise' likho!", "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Paise bachao, smart raho!", "buttons": []},
            },
            "keywords": {
                "paise": "💰 Paise bachane ke liye /tip likho — aaj ki money-saving tip milegi!",
                "bachat": "💰 Bachat ki baat hai? /tip likho — ek kaam ki tip milegi!",
                "budget": "💰 Budget banana hai? /tip likho — paise sambhalne ki tip milegi!",
                "kharcha": "💰 Kharcha zyada ho raha hai? /tip likho — bachane ka tareeqa jaano!",
            },
        },
    },
    # (v1.1.35) Horoscope Bot — 27th template, same fixed-reply
    # shape as the Finance Bot (v1.1.33): AI chat OFF, one fixed
    # /horoscope text, /about, rashi keywords. No rotation list, so
    # apply_template needs no new clear rule. NOTE on the brief:
    # the briefed Study Bot template already existed (v1.1.13 —
    # TEMPLATES["study"]: "📚 Study Bot", /tip, keywords padhai /
    # study / motivation / exam / timetable), so it was NOT rebuilt;
    # this Horoscope Bot replaces it (same fixed-reply family).
    "horoscope": {
        "label": "🔮 Horoscope Bot",
        "desc": "Rashifal aur daily horoscope wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🔮 Main tumhara horoscope bot hoon — aaj ka rashifal jaanne ke liye /horoscope likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🔮 Main tumhara horoscope bot hoon — aaj ka rashifal jaanne ke liye /horoscope likho!", "buttons": []},
                "/help": {"text": "Commands:\n/horoscope — aaj ka rashifal\n/about — bot ke baare me\n\nKeywords: rashi, horoscope, bhavishya, kismat, lucky", "buttons": []},
                "/horoscope": {"text": "🔮 Aaj ka rashifal:\n\nAaj ka din tumhare liye shubh hai — mehnat ka phal milega, aur kisi purane dost se achhi khabar aa sakti hai. Lucky number: 7 🙂\n\nApni rashi ka haal jaanne ke liye 'rashi' likho!", "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Sitaare tumhare saath hain!", "buttons": []},
            },
            "keywords": {
                "rashi": "🔮 Apni rashi ka haal jaanne ke liye /horoscope likho — aaj ka rashifal milega!",
                "horoscope": "🔮 Horoscope dekhna hai? /horoscope likho, aaj ka rashifal milega!",
                "bhavishya": "🔮 Bhavishya jaanna hai? /horoscope likho — sitaare kya kehte hain, dekho!",
                "kismat": "🍀 Kismat aaj tumhare saath hai — /horoscope likho aur aaj ka rashifal dekho!",
                "lucky": "🍀 Lucky number aaj 7 hai — poora rashifal dekhne ke liye /horoscope likho!",
            },
        },
    },
    # (v1.1.36) Shopping Bot — 28th template, same fixed-reply
    # shape as the Finance Bot (v1.1.33): AI chat OFF, one fixed
    # /offer text, /about, shopping keywords. /offer rotates
    # through the fixed OFFERS list by msg_count (see
    # route_child_message), so OFFERS[0] is the /offer command
    # text AND the offer the welcome mentions (Kurta ₹499).
    "shopping": {
        "label": "🛍️ Shopping Bot",
        "desc": "Offers aur shopping deals wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🛍️ Main tumhara shopping bot hoon — aaj ki offer: Kurta sirf ₹499! Aur offers ke liye /offer likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🛍️ Main tumhara shopping bot hoon — aaj ki offer: Kurta sirf ₹499! Aur offers ke liye /offer likho!", "buttons": []},
                "/help": {"text": "Commands:\n/offer — aaj ki offer\n/about — bot ke baare me\n\nKeywords: shopping, kharidari, offer, discount, price", "buttons": []},
                "/offer": {"text": OFFERS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Shopping karo, bachat karo!", "buttons": []},
            },
            "keywords": {
                "shopping": "🛍️ Shopping karni hai? /offer likho — aaj ki best offer milegi!",
                "kharidari": "🛍️ Kharidari ka mood hai? /offer likho — aaj ki offer dekho!",
                "offer": "🛍️ Offer chahiye? /offer likho — aaj ki deal milegi!",
                "discount": "🛍️ Discount ki baat hai? /offer likho — aaj ki sabse badi deal dekho!",
                "price": "🛍️ Price jaanna hai? /offer likho — aaj ki offer ka price milega!",
            },
            "offers": OFFERS,
        },
    },
    # (v1.1.37) Weather Bot — 29th template, same fixed-reply
    # shape as the Shopping Bot (v1.1.36): AI chat OFF, one fixed
    # /weather text, /about, mausam keywords. /weather rotates
    # through the fixed WEATHER_TIPS list by msg_count (see
    # route_child_message), so WEATHER_TIPS[0] is the /weather
    # command text AND the tip the welcome mentions (halki
    # baarish + chhata).
    "weather": {
        "label": "🌤️ Weather Bot",
        "desc": "Mausam aur weather tips wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🌤️ Main tumhara weather bot hoon — aaj halki baarish ho sakti hai, chhata saath rakho! Aur tips ke liye /weather likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🌤️ Main tumhara weather bot hoon — aaj halki baarish ho sakti hai, chhata saath rakho! Aur tips ke liye /weather likho!", "buttons": []},
                "/help": {"text": "Commands:\n/weather — aaj ka mausam\n/about — bot ke baare me\n\nKeywords: mausam, weather, baarish, garmi, thand", "buttons": []},
                "/weather": {"text": WEATHER_TIPS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Mausam ki jaankari, har roz!", "buttons": []},
            },
            "keywords": {
                "mausam": "🌤️ Mausam jaanna hai? /weather likho — aaj ka mausam aur tips milegi!",
                "weather": "🌤️ Weather dekhna hai? /weather likho — aaj ka mausam milega!",
                "baarish": "☔ Baarish ki baat hai? /weather likho — aaj baarish hogi ya nahi, dekho!",
                "garmi": "☀️ Garmi lag rahi hai? /weather likho — aaj ka mausam aur garmi se bachne ki tip milegi!",
                "thand": "❄️ Thand lag rahi hai? /weather likho — aaj ka mausam aur thand se bachne ki tip milegi!",
            },
            "weather_tips": WEATHER_TIPS,
        },
    },
    # (v1.1.38) Bhakti Bot — 30th template, same fixed-reply
    # shape as the Weather Bot (v1.1.37): AI chat OFF, one fixed
    # /bhajan text, /about, bhakti keywords. /bhajan rotates
    # through the fixed BHAJAN_LINES list by msg_count (see
    # route_child_message), so BHAJAN_LINES[0] is the /bhajan
    # command text AND the line the welcome mentions (Ganesh
    # vandana). NOTE on the brief: the briefed Gaming Bot template
    # was NOT built — the 🎲 Game Bot template (v1.1.16) already
    # covers the gaming theme with keywords game/khelo (+ /dice),
    # and a 🎲 Dice Bot exists too, so a Gaming Bot would have
    # been a near-duplicate; this Bhakti Bot replaces it.
    "bhakti": {
        "label": "🙏 Bhakti Bot",
        "desc": "Bhajan aur bhakti wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🙏 Main tumhara bhakti bot hoon — Ganpati Bappa Morya! Vakratunda Mahakaya, Surya Koti Samaprabha — Ganesh ji ki kripa sab par bani rahe! Aur bhajan ke liye /bhajan likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🙏 Main tumhara bhakti bot hoon — Ganpati Bappa Morya! Vakratunda Mahakaya, Surya Koti Samaprabha — Ganesh ji ki kripa sab par bani rahe! Aur bhajan ke liye /bhajan likho!", "buttons": []},
                "/help": {"text": "Commands:\n/bhajan — aaj ka bhajan\n/about — bot ke baare me\n\nKeywords: bhakti, bhajan, aarti, mandir, prarthna", "buttons": []},
                "/bhajan": {"text": BHAJAN_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Bhakti aur shanti, har roz!", "buttons": []},
            },
            "keywords": {
                "bhakti": "🙏 Bhakti ki baat hai? /bhajan likho — aaj ka bhajan milega!",
                "bhajan": "🙏 Bhajan sunna hai? /bhajan likho — aaj ka bhajan milega!",
                "aarti": "🪔 Aarti ki baat hai? /bhajan likho — aaj ka bhajan aur shanti milegi!",
                "mandir": "🛕 Mandir jaana hai? /bhajan likho — pehle aaj ka bhajan sun lo!",
                "prarthna": "🙏 Prarthna karni hai? /bhajan likho — aaj ka bhajan milega!",
            },
            "bhajan_lines": BHAJAN_LINES,
        },
    },
    # (v1.1.39) Sports Bot — 31st template, same fixed-reply
    # shape as the Bhakti Bot (v1.1.38): AI chat OFF, one fixed
    # /match text, /about, cricket + football keywords. /match
    # rotates through the fixed SPORTS_LINES list by msg_count
    # (see route_child_message), so SPORTS_LINES[0] is the /match
    # command text AND the line the welcome mentions (warm-up tip).
    # Cricket Bot (v1.1.29) already exists with keywords
    # cricket/score/match/khel + /cricket — this is a different
    # template, not a rebuild: football is new (no template
    # covered it) and /match is a new command mixing both games.
    "sports": {
        "label": "⚽ Sports Bot",
        "desc": "Cricket aur football wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! ⚽ Main tumhara sports bot hoon — cricket aur football ki duniya me swagat hai! Khel se pehle warm-up zaroor karo — 10 minute ki stretching chot se bachati hai! Aur sports lines ke liye /match likho!",
            "commands": {
                "/start": {"text": "Namaste dost! ⚽ Main tumhara sports bot hoon — cricket aur football ki duniya me swagat hai! Khel se pehle warm-up zaroor karo — 10 minute ki stretching chot se bachati hai! Aur sports lines ke liye /match likho!", "buttons": []},
                "/help": {"text": "Commands:\n/match — aaj ka sports line\n/about — bot ke baare me\n\nKeywords: cricket, football, khel, match", "buttons": []},
                "/match": {"text": SPORTS_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Khel aur sports, har roz!", "buttons": []},
            },
            "keywords": {
                "cricket": "🏏 Cricket ki baat hai? /match likho — aaj ka sports line milega!",
                "football": "⚽ Football ki baat hai? /match likho — aaj ka sports line milega!",
                "khel": "🏃 Khelna hai? /match likho — aaj ka sports line milega!",
                "match": "⚽ Match ki baat hai? /match likho — aaj ka sports line milega!",
            },
            "sports_lines": SPORTS_LINES,
        },
    },
    # (v1.1.40) English Bot — 32nd template, same fixed-reply
    # shape as the Sports Bot (v1.1.39): AI chat OFF, one fixed
    # /word text, /about, English-learning keywords. /word
    # rotates through the fixed ENGLISH_WORDS list by msg_count
    # (see route_child_message), so ENGLISH_WORDS[0] is the /word
    # command text AND the word the welcome mentions (Apple — Seb).
    # Study Bot (v1.1.13) already exists with keywords
    # padhai/study/motivation/exam/timetable + /tip — this is a
    # different template, not a rebuild: English learning (one
    # word + Hindi meaning a day) was covered by no template and
    # /word is a new command.
    "english": {
        "label": "🇬🇧 English Bot",
        "desc": "Roz ek English word sikho",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🇬🇧 Main tumhara English bot hoon — roz ek naya English word seekho, Hindi meaning ke saath! Aaj ka word: Apple — Seb 🍎 Aur naya word seekhne ke liye /word likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🇬🇧 Main tumhara English bot hoon — roz ek naya English word seekho, Hindi meaning ke saath! Aaj ka word: Apple — Seb 🍎 Aur naya word seekhne ke liye /word likho!", "buttons": []},
                "/help": {"text": "Commands:\n/word — aaj ka English word\n/about — bot ke baare me\n\nKeywords: english, grammar, vocabulary, word, shabd", "buttons": []},
                "/word": {"text": ENGLISH_WORDS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Roz ek naya English word seekho!", "buttons": []},
            },
            "keywords": {
                "english": "🇬🇧 English seekhni hai? /word likho — aaj ka English word milega!",
                "grammar": "📖 Grammar ki baat hai? /word likho — aaj ka English word seekho!",
                "vocabulary": "📝 Vocabulary badhani hai? /word likho — aaj ka English word milega!",
                "word": "🇬🇧 Naya word seekhna hai? /word likho — aaj ka English word milega!",
                "shabd": "🇬🇧 Shabd seekhna hai? /word likho — aaj ka English word milega!",
            },
            "english_words": ENGLISH_WORDS,
        },
    },
    # (v1.1.41) GK Bot — 33rd template, same fixed-reply shape
    # as the English Bot (v1.1.40): AI chat OFF, one fixed /gk
    # text, /about, GK keywords. /gk rotates through the fixed
    # GK_LINES list by msg_count (see route_child_message), so
    # GK_LINES[0] is the /gk command text AND the question the
    # welcome mentions (Bharat ki rajdhani — New Delhi).
    "gk": {
        "label": "🧠 GK Bot",
        "desc": "Roz GK sawal-jawab sikho",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🧠 Main tumhara GK bot hoon — roz naye general knowledge sawal-jawab seekho! Pehla sawal: Bharat ki rajdhani kya hai? Jawab: New Delhi 🇮🇳 Agla sawal chahiye to /gk likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🧠 Main tumhara GK bot hoon — roz naye general knowledge sawal-jawab seekho! Pehla sawal: Bharat ki rajdhani kya hai? Jawab: New Delhi 🇮🇳 Agla sawal chahiye to /gk likho!", "buttons": []},
                "/help": {"text": "Commands:\n/gk — aaj ka GK sawal\n/about — bot ke baare me\n\nKeywords: gk, general knowledge, sawal, jawab", "buttons": []},
                "/gk": {"text": GK_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Roz naye GK sawal-jawab seekho!", "buttons": []},
            },
            "keywords": {
                "gk": "🧠 GK ki baat hai? /gk likho — aaj ka GK sawal milega!",
                "general knowledge": "🧠 General knowledge seekhni hai? /gk likho — aaj ka GK sawal milega!",
                "sawal": "🧠 Sawal chahiye? /gk likho — aaj ka GK sawal milega!",
                "jawab": "🧠 Jawab chahiye? /gk likho — aaj ka GK sawal milega!",
            },
            "gk_lines": GK_LINES,
        },
    },
    # (v1.1.42) Festival Bot — 34th template, same fixed-reply shape
    # as the GK Bot (v1.1.41): AI chat OFF, one fixed /wish text,
    # /about, festival keywords. /wish rotates through the fixed
    # FESTIVAL_WISHES list by msg_count (see route_child_message),
    # so FESTIVAL_WISHES[0] is the /wish command text AND the wish
    # the welcome mentions (Diwali — roshni).
    "festival": {
        "label": "🎉 Festival Bot",
        "desc": "Tyoharon ki shubhkamnayein",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎉 Main tumhara Festival bot hoon — Diwali, Eid, Holi, Christmas, Rakhi — har tyohar ki shubhkamnayein yahin milegi! Pehli shubhkamna: Diwali ki shubhkamnayein! 🪔 Ghar me sukh, shanti aur roshni bani rahe — Happy Diwali! ✨ Agli shubhkamna ke liye /wish likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎉 Main tumhara Festival bot hoon — Diwali, Eid, Holi, Christmas, Rakhi — har tyohar ki shubhkamnayein yahin milegi! Pehli shubhkamna: Diwali ki shubhkamnayein! 🪔 Ghar me sukh, shanti aur roshni bani rahe — Happy Diwali! ✨ Agli shubhkamna ke liye /wish likho!", "buttons": []},
                "/help": {"text": "Commands:\n/wish — tyohar ki shubhkamna\n/about — bot ke baare me\n\nKeywords: tyohar, festival, diwali, eid, holi, christmas, rakhi", "buttons": []},
                "/wish": {"text": FESTIVAL_WISHES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Har tyohar ki shubhkamnayein yahin milegi!", "buttons": []},
            },
            "keywords": {
                "tyohar": "🎉 Tyohar ki baat hai? /wish likho — shubhkamna milegi!",
                "festival": "🎉 Festival ki baat hai? /wish likho — shubhkamna milegi!",
                "diwali": "🪔 Diwali ki shubhkamnayein! /wish likho — aur shubhkamnayein milegi!",
                "eid": "🌙 Eid Mubarak! /wish likho — aur shubhkamnayein milegi!",
                "holi": "🎨 Holi ki shubhkamnayein! /wish likho — aur shubhkamnayein milegi!",
                "christmas": "🎄 Merry Christmas! /wish likho — aur shubhkamnayein milegi!",
                "rakhi": "🎀 Raksha Bandhan ki shubhkamnayein! /wish likho — aur shubhkamnayein milegi!",
            },
            "festival_wishes": FESTIVAL_WISHES,
        },
    },
    # (v1.1.43) Pet Bot — 35th template, same fixed-reply shape
    # as the Festival Bot (v1.1.42): AI chat OFF, one fixed /pet
    # text, /about, pet keywords. /pet rotates through the fixed
    # PET_FACTS list by msg_count (see route_child_message),
    # so PET_FACTS[0] is the /pet command text AND the fact
    # the welcome mentions (kutta — wafadar dost).
    "pet": {
        "label": "🐾 Pet Bot",
        "desc": "Janwaron ke mazedaar facts",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🐾 Main tumhara Pet bot hoon — kutte, billi, haathi, dolphin, ullu — har janwar ke mazedaar facts yahin milege! Pehla fact: 🐶 Kutta duniya ka sabse wafadar dost hai — woh apne malik ki khushboo 10,000 guna behtar soongh sakta hai! 👃 Agla fact chahiye to /pet likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🐾 Main tumhara Pet bot hoon — kutte, billi, haathi, dolphin, ullu — har janwar ke mazedaar facts yahin milege! Pehla fact: 🐶 Kutta duniya ka sabse wafadar dost hai — woh apne malik ki khushboo 10,000 guna behtar soongh sakta hai! 👃 Agla fact chahiye to /pet likho!", "buttons": []},
                "/help": {"text": "Commands:\n/pet — janwar ka fact\n/about — bot ke baare me\n\nKeywords: pet, janwar, kutta, billi", "buttons": []},
                "/pet": {"text": PET_FACTS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Har janwar ke mazedaar facts yahin milege!", "buttons": []},
            },
            "keywords": {
                "pet": "🐾 Pet ki baat hai? /pet likho — janwar ka mazedaar fact milega!",
                "janwar": "🐾 Janwar ke baare me jaanna hai? /pet likho — mazedaar fact milega!",
                "kutta": "🐶 Kutta sabse wafadar dost hai! /pet likho — aur facts milege!",
                "billi": "🐱 Billi din me 16 ghante soti hai! /pet likho — aur facts milege!",
            },
            "pet_facts": PET_FACTS,
        },
    },
    # (v1.1.44) Nature Bot — 36th template, same fixed-reply shape
    # as the Pet Bot (v1.1.43): AI chat OFF, one fixed /nature
    # text, /about, nature keywords. /nature rotates through the
    # fixed NATURE_FACTS list by msg_count (see
    # route_child_message), so NATURE_FACTS[0] is the /nature
    # command text AND the fact the welcome mentions (ped — 4
    # logon jitni oxygen). SUBSTITUTE for the briefed News Bot:
    # that template already exists (v1.1.6, "news" key) and was
    # NOT rebuilt — see the NATURE_FACTS note above.
    "nature": {
        "label": "🌿 Nature Bot",
        "desc": "Prakriti ke mazedaar facts",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🌿 Main tumhara Nature bot hoon — ped, phool, baarish, titli, samundar — prakriti ke mazedaar facts yahin milege! Pehla fact: 🌳 Ped ek din me utni oxygen deta hai jitni 4 logon ko chahiye hoti hai — ped lagao, saans bachao! 🌿 Agla fact chahiye to /nature likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🌿 Main tumhara Nature bot hoon — ped, phool, baarish, titli, samundar — prakriti ke mazedaar facts yahin milege! Pehla fact: 🌳 Ped ek din me utni oxygen deta hai jitni 4 logon ko chahiye hoti hai — ped lagao, saans bachao! 🌿 Agla fact chahiye to /nature likho!", "buttons": []},
                "/help": {"text": "Commands:\n/nature — prakriti ka fact\n/about — bot ke baare me\n\nKeywords: nature, prakriti, ped, paudha, jungle", "buttons": []},
                "/nature": {"text": NATURE_FACTS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Prakriti ke mazedaar facts yahin milege!", "buttons": []},
            },
            "keywords": {
                "nature": "🌿 Nature ki baat hai? /nature likho — prakriti ka mazedaar fact milega!",
                "prakriti": "🌿 Prakriti ke baare me jaanna hai? /nature likho — mazedaar fact milega!",
                "ped": "🌳 Ped ek din me 4 logon jitni oxygen deta hai! /nature likho — aur facts milege!",
                "paudha": "🌱 Paudha lagana sabse achha kaam hai! /nature likho — aur facts milege!",
                "jungle": "🌲 Jungle prakriti ka ghar hai! /nature likho — mazedaar fact milega!",
            },
            "nature_facts": NATURE_FACTS,
        },
    },
    # (v1.1.45) Fitness Bot — 37th template, same fixed-reply shape
    # as the Nature Bot (v1.1.44): AI chat OFF, one fixed /workout
    # text, a fixed /tip text, /about, fitness keywords. /workout
    # rotates through the fixed FITNESS_TIPS list by msg_count (the
    # shared /workout branch falls back to fitness_tips when the
    # bot has no health_tips — see route_child_message), so
    # FITNESS_TIPS[0] is the /workout command text AND the tip the
    # welcome mentions (paani — 8 glass). NOTE: the Health Bot
    # (v1.1.26) already covers sehat tips — this is NOT a rebuild
    # of it (new keywords fitness / diet / workout, new /tip
    # command, new FITNESS_TIPS list).
    "fitness": {
        "label": "💪 Fitness Bot",
        "desc": "Workout aur diet tips",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 💪 Main tumhara Fitness bot hoon — workout, exercise, yoga aur diet — fit rehne ke saare tips yahin milege! Pehli tip: 💪 Fitness tip: Roz 8 glass paani piyo — paani muscles ko fresh rakhta hai aur thakan door karta hai! 🥤 Agli tip chahiye to /workout likho, aur diet tip ke liye /tip likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 💪 Main tumhara Fitness bot hoon — workout, exercise, yoga aur diet — fit rehne ke saare tips yahin milege! Pehli tip: 💪 Fitness tip: Roz 8 glass paani piyo — paani muscles ko fresh rakhta hai aur thakan door karta hai! 🥤 Agli tip chahiye to /workout likho, aur diet tip ke liye /tip likho!", "buttons": []},
                "/help": {"text": "Commands:\n/workout — fitness tip\n/tip — diet tip\n/about — bot ke baare me\n\nKeywords: exercise, yoga, fitness, diet, workout", "buttons": []},
                "/workout": {"text": FITNESS_TIPS[0], "buttons": []},
                "/tip": {"text": "🥗 Diet tip:\n\nHar meal me ek protein cheez rakho — daal, dahi, paneer ya ande. Protein se muscles bante hain aur bhookh bhi der tak nahi lagti 🙂\n\nAur fitness tip chahiye to /workout likho!", "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Fit rehne ke workout aur diet tips yahin milege!", "buttons": []},
            },
            "keywords": {
                "exercise": "💪 Exercise ki tip chahiye? /workout likho — roz ki ek tip milegi!",
                "yoga": "🧘 Yoga se tan-man dono fit rehte hain — /workout likho, aaj ki tip suno!",
                "fitness": "💪 Fitness ki baat hai? /workout likho — aaj ki fitness tip milegi!",
                "diet": "🥗 Diet ki tip chahiye? /tip likho — khane ki sahi tip milegi!",
                "workout": "🏋️ Workout ki tip chahiye? /workout likho — aaj ki tip milegi!",
            },
            "fitness_tips": FITNESS_TIPS,
        },
    },
    # (v1.1.45) Countdown Bot — 38th template, same fixed-reply
    # shape as the other simple templates: AI chat OFF, one fixed
    # /countdown text, /about, countdown keywords. NO real date
    # math — the countdown text is a static example, like the
    # other templates' fixed texts (the owner edits it for their
    # own event). /countdown is served from the commands dict,
    # not a rotating built-in.
    "countdown": {
        "label": "⏳ Countdown Bot",
        "desc": "Event ka countdown",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! ⏳ Main tumhara Countdown bot hoon — kisi bhi event, party ya khaas din ka countdown yahin milega! Pehla countdown: 🎉 Diwali me sirf 10 din baaki hain — taiyaari shuru karo! 🪔 Apne event ka countdown dekhne ke liye /countdown likho!",
            "commands": {
                "/start": {"text": "Namaste dost! ⏳ Main tumhara Countdown bot hoon — kisi bhi event, party ya khaas din ka countdown yahin milega! Pehla countdown: 🎉 Diwali me sirf 10 din baaki hain — taiyaari shuru karo! 🪔 Apne event ka countdown dekhne ke liye /countdown likho!", "buttons": []},
                "/help": {"text": "Commands:\n/countdown — event ka countdown\n/about — bot ke baare me\n\nKeywords: countdown, event, party", "buttons": []},
                "/countdown": {"text": "⏳ Countdown:\n\n🎉 Diwali me sirf 10 din baaki hain!\n\nApne event ka countdown chahiye to 'countdown' likho 🙂", "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Kisi bhi event ka countdown yahin milega!", "buttons": []},
            },
            "keywords": {
                "countdown": "⏳ Countdown dekhna hai? /countdown likho — event ka countdown milega!",
                "event": "🎉 Event ka countdown chahiye? /countdown likho!",
                "party": "🎊 Party ka countdown chahiye? /countdown likho — kitne din baaki hain, pata chalega!",
            },
        },
    },
    # (v1.1.47) Love Bot — 39th template, same fixed-reply shape
    # as the Festival Bot (v1.1.42): AI chat OFF, /love rotates
    # through the fixed LOVE_LINES list by msg_count (see
    # route_child_message), so LOVE_LINES[0] is the /love command
    # text AND the line the welcome mentions (pyaar ek ehsaas).
    "love": {
        "label": "❤️ Love Bot",
        "desc": "Pyaar bhari romantic lines",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! ❤️ Main tumhara Love bot hoon — pyaar, mohabbat aur dil ki baatein yahin milegi! Pehli line: ❤️ Pyaar ek ehsaas hai — jo dil se dil tak pahunchta hai! 💕 Agli line ke liye /love likho!",
            "commands": {
                "/start": {"text": "Namaste dost! ❤️ Main tumhara Love bot hoon — pyaar, mohabbat aur dil ki baatein yahin milegi! Pehli line: ❤️ Pyaar ek ehsaas hai — jo dil se dil tak pahunchta hai! 💕 Agli line ke liye /love likho!", "buttons": []},
                "/help": {"text": "Commands:\n/love — romantic line\n/about — bot ke baare me\n\nKeywords: love, pyaar, mohabbat, dil", "buttons": []},
                "/love": {"text": LOVE_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Pyaar bhari romantic lines yahin milegi!", "buttons": []},
            },
            "keywords": {
                "love": "❤️ Love ki baat hai? /love likho — ek pyaari si line milegi!",
                "pyaar": "❤️ Pyaar ki baat hai? /love likho — ek pyaari si line milegi!",
                "mohabbat": "💕 Mohabbat ki baat hai? /love likho — ek pyaari si line milegi!",
                "dil": "💖 Dil ki baat hai? /love likho — ek pyaari si line milegi!",
            },
            "love_lines": LOVE_LINES,
        },
    },
    # (v1.1.48) Car Bot — 40th template, same fixed-reply shape
    # as the Love Bot (v1.1.47): AI chat OFF, /car rotates
    # through the fixed CAR_TIPS list by msg_count (see
    # route_child_message), so CAR_TIPS[0] is the /car command
    # text AND the tip the welcome mentions (seat belt).
    "car": {
        "label": "🚗 Car Bot",
        "desc": "Gaadi ke tips aur facts",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🚗 Main tumhara Car bot hoon — gaadi, bike aur safar ke tips yahin milenge! Pehla tip: 🚗 Gaadi ka pehla niyam: Seat belt hamesha lagao — chhoti si aadat, badi suraksha! 🛡️ Agla tip ke liye /car likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🚗 Main tumhara Car bot hoon — gaadi, bike aur safar ke tips yahin milenge! Pehla tip: 🚗 Gaadi ka pehla niyam: Seat belt hamesha lagao — chhoti si aadat, badi suraksha! 🛡️ Agla tip ke liye /car likho!", "buttons": []},
                "/help": {"text": "Commands:\n/car — gaadi ka tip\n/about — bot ke baare me\n\nKeywords: gaadi, car, bike, petrol", "buttons": []},
                "/car": {"text": CAR_TIPS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Gaadi ke tips yahin milenge!", "buttons": []},
            },
            "keywords": {
                "gaadi": "🚗 Gaadi ki baat hai? /car likho — ek kaam ka tip milega!",
                "car": "🚗 Car ki baat hai? /car likho — ek kaam ka tip milega!",
                "bike": "🏍️ Bike ki baat hai? /car likho — gaadi-bike ke tips milenge!",
                "petrol": "⛽ Petrol ki baat hai? /car likho — petrol bachane ka tip milega!",
            },
            "car_tips": CAR_TIPS,
        },
    },
    # (v1.1.49) Job Bot — 41st template, same fixed-reply shape
    # as the Car Bot (v1.1.48): AI chat OFF, /job rotates
    # through the fixed JOB_TIPS list by msg_count (see
    # route_child_message), so JOB_TIPS[0] is the /job command
    # text AND the tip the welcome mentions (interview).
    "job": {
        "label": "💼 Job Bot",
        "desc": "Naukri aur interview tips",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 💼 Main tumhara Job bot hoon — naukri, career aur interview ke tips yahin milenge! Pehla tip: 💼 Interview ka pehla niyam: Company ke baare me pehle se padh kar jao — taiyaari hi confidence hai! 🎯 Agla tip ke liye /job likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 💼 Main tumhara Job bot hoon — naukri, career aur interview ke tips yahin milenge! Pehla tip: 💼 Interview ka pehla niyam: Company ke baare me pehle se padh kar jao — taiyaari hi confidence hai! 🎯 Agla tip ke liye /job likho!", "buttons": []},
                "/help": {"text": "Commands:\n/job — naukri ka tip\n/about — bot ke baare me\n\nKeywords: naukri, job, career, interview", "buttons": []},
                "/job": {"text": JOB_TIPS[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Naukri aur interview ke tips yahin milenge!", "buttons": []},
            },
            "keywords": {
                "naukri": "💼 Naukri ki baat hai? /job likho — ek kaam ka tip milega!",
                "job": "💼 Job ki baat hai? /job likho — ek kaam ka tip milega!",
                "career": "📈 Career ki baat hai? /job likho — career ke tips milenge!",
                "interview": "🎯 Interview ki baat hai? /job likho — interview ka tip milega!",
            },
            "job_tips": JOB_TIPS,
        },
    },
    # (v1.1.50) Anime Bot — 42nd template, same fixed-reply shape
    # as the Job Bot (v1.1.49): AI chat OFF, /anime rotates
    # through the fixed ANIME_LINES list by msg_count (see
    # route_child_message), so ANIME_LINES[0] is the /anime command
    # text AND the pick the welcome mentions (Death Note).
    "anime": {
        "label": "🎌 Anime Bot",
        "desc": "Anime recommendations aur picks",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎌 Main tumhara Anime bot hoon — best anime recommendations yahin milenge! Pehli pick: 🎌 Death Note — dimag hila dene wala thriller! 🧠 Agli pick ke liye /anime likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎌 Main tumhara Anime bot hoon — best anime recommendations yahin milenge! Pehli pick: 🎌 Death Note — dimag hila dene wala thriller! 🧠 Agli pick ke liye /anime likho!", "buttons": []},
                "/help": {"text": "Commands:\n/anime — anime ki pick\n/about — bot ke baare me\n\nKeywords: anime, manga, otaku, naruto", "buttons": []},
                "/anime": {"text": ANIME_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Anime ki duniya me swagat hai!", "buttons": []},
            },
            "keywords": {
                "anime": "🎌 Anime ki baat hai? /anime likho — ek badhiya pick milega!",
                "manga": "📖 Manga padhna hai? /anime likho — anime pick milega!",
                "otaku": "🎌 Otaku dost! /anime likho — aaj ki pick dekho!",
                "naruto": "🍥 Naruto ki baat hai? /anime likho — aur picks dekho!",
            },
            "anime_lines": ANIME_LINES,
        },
    },
    "exam": {
        "label": "📝 Exam Bot",
        "desc": "Exam countdown, revision tips aur timetable wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 📝 Main tumhara exam bot hoon — revision, timetable aur study tips ke liye /exam likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 📝 Main tumhara exam bot hoon — revision, timetable aur study tips ke liye /exam likho!", "buttons": []},
                "/help": {"text": "Commands:\n/exam — exam revision guide\n/tip — aaj ki padhai tip\n/timetable — sample study timetable\n\nKeywords: exam, padhai, revision, timetable", "buttons": []},
                "/exam": {"text": "📝 Exam ki taiyaari:\n\n• Revision > naya padhna — purane notes dobara padho\n• Har subject ke important topics ki ek list banao\n• Roz ek mock test / purana paper solve karo\n• Raat ko jaldi so jao — neend me yaadein pakki hoti hain 🙂\n\nAll the best! 💪", "buttons": []},
                "/tip": {"text": "📚 Padhai tip:\n\nEk topic padho, phir bina dekhe khud se likh kar samjhao — jo likh nahi paye, wahi dobara padho. Active recall hi asli revision hai 🙂", "buttons": []},
                "/timetable": {"text": "⏰ Sample study timetable:\n\n🌅 Subah 6–8: tough subject (fresh dimaag)\n☀️ Dopahar 12–2: revision + notes\n🌆 Shaam 5–7: naya topic + practice questions\n🌙 Raat 9–10: din bhar ka quick revision\n\n3 fixed slots nibhao — consistency hi topper banati hai 🙂", "buttons": []},
            },
            "keywords": {
                "exam": "📝 Exam ki taiyaari karni hai? /exam likho — revision guide milega!",
                "padhai": "📚 Padhai ka best time wahi hai jab tum shuru karte ho — /tip likho, aaj ki tip lo! 🙂",
                "revision": "📝 Revision ke liye /exam likho — purane notes dobara padhne ka plan milega!",
                "timetable": "⏰ Timetable chahiye? /timetable likho — sample study timetable dekho!",
            },
        },
    },
    "friendship": {
        "label": "🎉 Friendship Bot",
        "desc": "Dosti, yaari aur friendship lines wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🎉 Main tumhara friendship bot hoon — dosti ki baat ho to /friend likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🎉 Main tumhara friendship bot hoon — dosti ki baat ho to /friend likho!", "buttons": []},
                "/help": {"text": "Commands:\n/friend — dosti ki line\n/about — bot ke baare me\n\nKeywords: dosti, friend, yaar, dost", "buttons": []},
                "/friend": {"text": FRIENDSHIP_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Dosti hi sabse badi daulat hai!", "buttons": []},
            },
            "keywords": {
                "dosti": "🤝 Dosti ki baat hai? /friend likho — ek pyaari si line milegi!",
                "friend": "💛 Friend! /friend likho — dosti ki line suno 🙂",
                "yaar": "😄 Yaar! Dosti ki line chahiye to /friend likho 🎉",
                "dost": "🤗 Dost! /friend likho — aaj ki friendship line dekho 🙂",
            },
            "friendship_lines": FRIENDSHIP_LINES,
        },
    },
    # (v1.1.53) Meme Bot — 45th template, same fixed-reply shape
    # as the Friendship Bot (v1.1.52): AI chat OFF, /meme rotates
    # through the fixed MEME_LINES list by msg_count (see
    # route_child_message), so MEME_LINES[0] is the /meme command
    # text AND the meme the welcome mentions.
    "meme": {
        "label": "😂 Meme Bot",
        "desc": "Meme aur hasi-mazaak wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 😂 Main tumhara meme bot hoon — hasna ho to /meme likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 😂 Main tumhara meme bot hoon — hasna ho to /meme likho!", "buttons": []},
                "/help": {"text": "Commands:\n/meme — ek funny meme\n/about — bot ke baare me\n\nKeywords: meme, hasi, funny, hansi", "buttons": []},
                "/meme": {"text": MEME_LINES[0], "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Hasi hi sabse badi dawa hai!", "buttons": []},
            },
            "keywords": {
                "meme": "😂 Meme chahiye? /meme likho — ek funny meme milega!",
                "hasi": "😄 Hasi chahiye? /meme likho — hasi ka dose milega!",
                "funny": "🤣 Funny meme ke liye /meme likho 🙂",
                "hansi": "😂 Hansi aa jayegi — /meme likho, meme dekho!",
            },
            "meme_lines": MEME_LINES,
        },
    },
    # (v1.1.55) Cooking Bot — 46th template. Same shape as Meme
    # Bot: fixed /recipe + /tip command texts, no rotating list,
    # so no new bot field and no router change.
    "cooking": {
        "label": "🍳 Cooking Bot",
        "desc": "Recipes aur khana-pakane ke tips wala bot",
        "patch": {
            "ai_chat": False,
            "welcome": "Namaste dost! 🍳 Main tumhara cooking bot hoon — recipe chahiye to /recipe likho!",
            "commands": {
                "/start": {"text": "Namaste dost! 🍳 Main tumhara cooking bot hoon — recipe chahiye to /recipe likho!", "buttons": []},
                "/help": {"text": "Commands:\n/recipe — ek tasty recipe\n/tip — khana-pakane ki tip\n/about — bot ke baare me\n\nKeywords: recipe, khana, pakana, maggi", "buttons": []},
                "/recipe": {"text": "🍳 Aaj ki recipe — Masala Maggi:\n1. Pani ubalo, maggi + masala daalo\n2. Kati hui sabzi aur ek anda mila do\n3. 2 minute pakao — garma-garam serve karo! 😋", "buttons": []},
                "/tip": {"text": "💡 Cooking tip: Sabzi kaatne se pehle chhuri ko thoda geela kar lo — pyaaz ki jalan kam hogi!", "buttons": []},
                "/about": {"text": "Ye bot Bot Creater se bana hai 🤖 Swad hi sabse bada pyaar hai!", "buttons": []},
            },
            "keywords": {
                "recipe": "🍳 Recipe chahiye? /recipe likho — ek tasty recipe milegi!",
                "khana": "😋 Khana banane ka mood hai? /recipe likho!",
                "pakana": "🍳 Pakana hai? /recipe likho, recipe milegi!",
                "maggi": "🍜 Maggi ki recipe ke liye /recipe likho!",
            },
        },
    },
}


def apply_template(bot: dict, key: str) -> bool:
    """Apply a one-tap template onto a bot config. Returns False if unknown."""
    tpl = TEMPLATES.get(key)
    if not tpl:
        return False
    patch = tpl["patch"]
    for field in ("ai_chat", "ai_prompt", "welcome"):
        if field in patch:
            bot[field] = patch[field]
    bot["commands"] = {k: dict(v) for k, v in patch.get("commands", {}).items()}
    bot["keywords"] = dict(patch.get("keywords", {}))
    # v1.1.14: the Joke template ships its fixed joke list — any
    # other template clears it, so /joke never answers on a bot that
    # was re-templated away from Joke Bot.
    bot["jokes"] = list(patch.get("jokes", []))
    # v1.1.16: same for the Game template's fixed dice faces — any
    # other template clears them, so /dice never answers on a bot
    # that was re-templated away from Game Bot.
    bot["dice"] = list(patch.get("dice", []))
    # v1.1.21: same for the Quote template's fixed quote list — any
    # other template clears it, so /quote never answers on a bot
    # that was re-templated away from Quote Bot.
    bot["quotes"] = list(patch.get("quotes", []))
    # v1.1.22: same for the Fact template's fixed fact list — any
    # other template clears it, so /fact never answers on a bot
    # that was re-templated away from Fact Bot.
    bot["facts"] = list(patch.get("facts", []))
    # v1.1.23: same for the Recipe template's fixed recipe list —
    # any other template clears it, so /recipe never answers on a
    # bot that was re-templated away from Recipe Bot.
    bot["recipes"] = list(patch.get("recipes", []))
    # v1.1.24: same for the Story template's fixed story list —
    # any other template clears it, so /story never answers on a
    # bot that was re-templated away from Story Bot.
    bot["stories"] = list(patch.get("stories", []))
    # v1.1.25: same for the Riddle template's fixed riddle list —
    # any other template clears it, so /riddle never answers on a
    # bot that was re-templated away from Riddle Bot.
    bot["riddles"] = list(patch.get("riddles", []))
    # v1.1.26: same for the Health template's fixed health-tip list —
    # any other template clears it, so /workout never answers on a
    # bot that was re-templated away from Health Bot.
    bot["health_tips"] = list(patch.get("health_tips", []))
    # v1.1.27: same for the Birthday template's fixed wish list —
    # any other template clears it, so /birthday never answers on a
    # bot that was re-templated away from Birthday Bot.
    bot["birthday_wishes"] = list(patch.get("birthday_wishes", []))
    # v1.1.28: same for the Travel template's fixed tip list — any
    # other template clears it, so /trip never answers on a bot
    # that was re-templated away from Travel Bot.
    bot["travel_tips"] = list(patch.get("travel_tips", []))
    # v1.1.29: same for the Cricket template's fixed fact list —
    # any other template clears it, so /cricket never answers on
    # a bot that was re-templated away from Cricket Bot.
    bot["cricket_facts"] = list(patch.get("cricket_facts", []))
    # v1.1.30: same for the Movie template's fixed fact list — any
    # other template clears it, so /movie never answers on a bot
    # that was re-templated away from Movie Bot.
    bot["movie_facts"] = list(patch.get("movie_facts", []))
    # v1.1.31: same for the Tech template's fixed tip list — any
    # other template clears it, so /tech never answers on a bot
    # that was re-templated away from Tech Bot.
    bot["tech_tips"] = list(patch.get("tech_tips", []))
    # v1.1.32: same for the Motivation template's fixed line list
    # — any other template clears it, so /motivate never rotates
    # on a bot that was re-templated away from Motivation Bot.
    bot["motivation_lines"] = list(patch.get("motivation_lines", []))
    # v1.1.36: same for the Shopping template's fixed offer list —
    # any other template clears it, so /offer never rotates on a
    # bot that was re-templated away from Shopping Bot.
    bot["offers"] = list(patch.get("offers", []))
    # v1.1.37: same for the Weather template's fixed tip list —
    # any other template clears it, so /weather never rotates on
    # a bot that was re-templated away from Weather Bot.
    bot["weather_tips"] = list(patch.get("weather_tips", []))
    # v1.1.38: same for the Bhakti template's fixed bhajan list —
    # any other template clears it, so /bhajan never rotates on a
    # bot that was re-templated away from Bhakti Bot.
    bot["bhajan_lines"] = list(patch.get("bhajan_lines", []))
    # v1.1.39: same for the Sports template's fixed sports list — any
    # other template clears it, so /match never rotates on a bot
    # that was re-templated away from Sports Bot.
    bot["sports_lines"] = list(patch.get("sports_lines", []))
    # v1.1.40: same for the English template's fixed word list —
    # any other template clears it, so /word never rotates on a
    # bot that was re-templated away from English Bot.
    bot["english_words"] = list(patch.get("english_words", []))
    # v1.1.41: same for the GK template's fixed GK list — any
    # other template clears it, so /gk never rotates on a bot
    # that was re-templated away from GK Bot.
    bot["gk_lines"] = list(patch.get("gk_lines", []))
    # v1.1.42: same for the Festival template's fixed wish list —
    # any other template clears it, so /wish never rotates on a
    # bot that was re-templated away from Festival Bot.
    bot["festival_wishes"] = list(patch.get("festival_wishes", []))
    # v1.1.43: same for the Pet template's fixed fact list — any
    # other template clears it, so /pet never rotates on a bot
    # that was re-templated away from Pet Bot.
    bot["pet_facts"] = list(patch.get("pet_facts", []))
    # v1.1.44: same for the Nature template's fixed fact list — any
    # other template clears it, so /nature never rotates on a bot
    # that was re-templated away from Nature Bot.
    bot["nature_facts"] = list(patch.get("nature_facts", []))
    # v1.1.45: same for the Fitness template's fixed tip list — any
    # other template clears it, so /workout never rotates the
    # fitness list on a bot that was re-templated away from
    # Fitness Bot. (The /workout branch reads health_tips first,
    # fitness_tips second — clearing both on re-template keeps a
    # bot on exactly one list.)
    bot["fitness_tips"] = list(patch.get("fitness_tips", []))
    # v1.1.47: same for the Love template's fixed romantic-line
    # list — any other template clears it, so /love never rotates
    # on a bot that was re-templated away from Love Bot.
    bot["love_lines"] = list(patch.get("love_lines", []))
    # v1.1.48: same for the Car template's fixed car-tip list —
    # any other template clears it, so /car never rotates on a
    # bot that was re-templated away from Car Bot.
    bot["car_tips"] = list(patch.get("car_tips", []))
    # v1.1.49: same for the Job template's fixed job-tip list —
    # any other template clears it, so /job never rotates on a
    # bot that was re-templated away from Job Bot.
    bot["job_tips"] = list(patch.get("job_tips", []))
    # v1.1.50: same for the Anime template's fixed pick list —
    # any other template clears it, so /anime never rotates on a
    # bot that was re-templated away from Anime Bot.
    bot["anime_lines"] = list(patch.get("anime_lines", []))
    # v1.1.52: same for the Friendship template's fixed line list
    # — any other template clears it, so /friend never rotates
    # on a bot that was re-templated away from Friendship Bot.
    bot["friendship_lines"] = list(patch.get("friendship_lines", []))
    # v1.1.53: same for the Meme template's fixed meme list — any
    # other template clears it, so /meme never rotates on a bot
    # that was re-templated away from Meme Bot.
    bot["meme_lines"] = list(patch.get("meme_lines", []))
    bot["commands"].setdefault("/start", {"text": bot["welcome"], "buttons": []})
    return True


# --------------------------------------------------------------------------
# BotFather token verification (never logs the token)
# --------------------------------------------------------------------------

def verify_bot_token(token: str, urlopen=None):
    """Check a BotFather token with Telegram getMe.
    Returns (ok, name, username, error). The token is never logged."""
    opener = urlopen or urllib.request.urlopen
    try:
        req = urllib.request.Request(
            f"{TELEGRAM_API}/bot{token}/getMe", method="GET"
        )
        with opener(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        result = data.get("result") or {}
        if data.get("ok") and result.get("is_bot"):
            return True, result.get("first_name", "Bot"), result.get("username", ""), ""
        return False, "", "", "Ye token kisi bot ka nahi lagta."
    except urllib.error.HTTPError:
        return False, "", "", "Token galat hai ya BotFather ne reject kar diya."
    except Exception:
        return False, "", "", "Network error — dobara try karo."


# --------------------------------------------------------------------------
# AI — Chulbuli's provider/model chain (ported v1.1.2). One sync post
# serves all providers (they all speak the OpenAI shape). Keys from env
# vars ONLY, never logged. The chain tries the picked provider's models
# in order, then the next provider that has a usable key; a bad reply
# falls through to the next model, never accepted. On total failure the
# LAST real error is returned honestly — no fake success.
# --------------------------------------------------------------------------

_AI_LAST_429: dict = {}
_AI_COOLDOWN_SECS = 60
_AI_LAST_POST_ERROR = ""


def _ai_raw_key(provider: str) -> str:
    """Whatever key is set for a provider (env var), stripped — used only
    to tell 'wrong format' apart from 'no key'."""
    cfg = AI_PROVIDERS.get(provider)
    if not cfg:
        return ""
    return os.environ.get(cfg["key_env"], "").strip()


def _ai_key_for(provider: str) -> str:
    """Usable API key for a provider (env var). A key with the wrong
    format for this provider is ignored — never sent. The value is
    NEVER logged or echoed back."""
    cfg = AI_PROVIDERS.get(provider)
    if not cfg:
        return ""
    prefix = _AI_KEY_PREFIXES.get(provider, "")
    key = os.environ.get(cfg["key_env"], "").strip()
    if key and (not prefix or key.startswith(prefix)):
        return key
    return ""


def ai_provider_order(store: Store) -> list:
    """Providers to try, in order: the picked one first, then the others
    that have a usable key. Providers without a key are skipped entirely
    (no HTTP call, no wasted time)."""
    selected = store.get_ai_provider()
    order = [selected]
    for p in AI_PROVIDER_ORDER:
        if p != selected and _ai_key_for(p):
            order.append(p)
    return order


def ai_model_order(provider: str, store: Store) -> list:
    """Model try-order for a provider: the owner's pick first when it
    belongs to THAT provider's list, else the provider's plain list.
    "auto" means the plain list order."""
    models = list(AI_PROVIDERS[provider]["models"])
    chosen = store.get_ai_model()
    if chosen != "auto" and chosen in models:
        return [chosen] + [m for m in models if m != chosen]
    return models


def _ai_post_with_key(provider: str, model: str, messages: list, key: str,
                      max_tokens: int = 800, temperature: float = 0.7):
    """One synchronous chat-completions call with an EXPLICIT key.
    Returns reply text or None. Sets _AI_LAST_POST_ERROR. The key is
    never logged. The caller decides whose key this is — the master's
    env key (_ai_post) or a child bot owner's per-bot key
    (child_ai_chain_reply)."""
    global _AI_LAST_POST_ERROR
    cfg = AI_PROVIDERS.get(provider)
    if not cfg:
        return None
    if not key:
        _AI_LAST_POST_ERROR = "no key"
        return None
    body = json.dumps({
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        # Groq sits behind Cloudflare, which 403s (error code 1010)
        # requests carrying urllib's default "Python-urllib/3.x"
        # signature BEFORE the key is even read — identify the client
        # honestly instead.
        "User-Agent": f"BotCreater/{VERSION}",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://t.me/BotCreater"
        headers["X-Title"] = "Bot Creater"
    req = urllib.request.Request(
        cfg["url"], data=body, method="POST", headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        content = content.strip()
        return content or None
    except Exception as exc:
        s = str(exc)
        # The error BODY tells a real key rejection apart from a
        # network/edge block. Cloudflare "error code: 1010" means the
        # request never reached the provider at all — a FAKE key gets the
        # same 1010, so the key was never checked and is NOT the problem.
        err_body = ""
        if hasattr(exc, "read"):
            try:
                err_body = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                err_body = ""
        if "429" in s:
            # Remember the rate-limit so the next call skips this model
            # instead of burning another call on it.
            _AI_LAST_429[model] = time.time()
            _AI_LAST_POST_ERROR = "429 (free limit)"
        elif "401" in s:
            _AI_LAST_POST_ERROR = "401 (galat key?)"
        elif "403" in s:
            if "1010" in err_body:
                _AI_LAST_POST_ERROR = "403 Cloudflare-1010 (key check nahi hui)"
            else:
                _AI_LAST_POST_ERROR = "403"
        elif "timed out" in s.lower() or "timeout" in s.lower():
            _AI_LAST_POST_ERROR = "timeout"
        else:
            _AI_LAST_POST_ERROR = "error"
        log.warning("AI call failed (%s/%s): %r", provider, model, exc)
        return None


def _ai_post(provider: str, model: str, messages: list):
    """One synchronous chat-completions call with the MASTER's env key.
    Master-only — never use this for a child bot (see
    child_ai_chain_reply)."""
    return _ai_post_with_key(provider, model, messages,
                             _ai_key_for(provider))


# Model-refusal phrases: when a model refuses, it answers "I'm sorry,
# but I can't help with that" — that is NOT a reply, and it must fall
# through to the next model, never reach the chat. Matched
# case-insensitively, as substrings.
_AI_REFUSAL_PATTERNS = (
    "i'm sorry, but i can't",
    "i'm sorry, but i cannot",
    "i can't help with that",
    "i can't help you",
    "i cannot help with",
    "i cannot help you",
    "i'm sorry, i can't",
    "sorry, i can't help",
    "i'm unable to",
    "i can't assist",
    "i am unable to help",
    "i'm not able to",
    "as an ai language model",
)


def _is_ai_refusal(text: str) -> bool:
    """True when the text is an AI-model refusal."""
    if not text:
        return False
    return any(p in text.strip().lower() for p in _AI_REFUSAL_PATTERNS)


def _ai_reply_ok(out, user_text: str = "") -> bool:
    """Quality gate for a chat reply — a tiny model "succeeds" with
    nonsense, so the first non-empty reply is NOT good enough. Rejects:
    empty/too-short, over-400-char replies, model refusals, the
    confused-rambling pattern ("I'm getting confused", "what were we
    talking about", "Mmm, okay" starts), echoing the user's own message
    back, and a reply that is one line repeated over and over. A
    rejected reply falls through to the next model instead of answering
    with nonsense."""
    if not out:
        return False
    text = out.strip()
    if len(text) < 5:
        return False
    if len(text) > 400:
        return False
    low = text.lower()
    if _is_ai_refusal(text):
        return False
    if any(p in low for p in ("i'm getting confused", "i am getting confused",
                              "what were we talking about", "i lost track",
                              "samajh me nahi aa raha", "i don't know what we were")):
        return False
    if low.startswith(("mmm", "mmm,", "okay, wait", "wait no")):
        return False
    user = (user_text or "").strip()
    if user and low == user.lower():
        return False
    # Echo: the reply is mostly the user's own long message quoted back.
    # Short generic phrases are natural to reuse, so only long user texts
    # are checked, and only when they make up most of the reply.
    if len(user) >= 20 and user.lower() in low \
            and len(user) / max(len(text), 1) > 0.5:
        return False
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) > 1 and len(set(lines)) == 1:
        return False
    return True


def _ai_agent_reply_ok(reply) -> bool:
    """Quality gate for an agent-loop reply: it must be a JSON action
    batch (or a plain reply ending in /complete), not a refusal, not
    confused rambling, not empty. A rejected reply falls through to the
    next model instead of burning an agent step."""
    if not reply:
        return False
    text = reply.strip()
    if not text:
        return False
    if _is_ai_refusal(text):
        return False
    low = text.lower()
    if any(p in low for p in ("i'm getting confused", "i am getting confused",
                              "what were we talking about", "i lost track",
                              "samajh me nahi aa raha", "i don't know what we were")):
        return False
    if _extract_json(text) is not None:
        return True
    if "/complete" in text:
        return True
    return False


async def ai_chain_reply(messages, store: Store, user_text: str = "",
                         agent: bool = False):
    """Try the AI chain: picked provider's models in order, then the next
    provider that has a key. Returns (content, None) on success or
    (None, error_string) on total failure — the LAST real error, never a
    fake success. agent=True uses the agent quality gate (JSON replies);
    otherwise the chat quality gate. Never raises."""
    failed: dict = {}
    if not any(_ai_key_for(p) for p in AI_PROVIDER_ORDER):
        wrong = [f"{AI_PROVIDERS[p]['label']}: key ka format galat hai"
                 for p in AI_PROVIDER_ORDER if _ai_raw_key(p)]
        err = "koi AI key nahi hai — Owner Panel → 🧠 AI Settings se key daalo"
        if wrong:
            err += " | " + " | ".join(wrong)
        return None, err
    for provider in ai_provider_order(store):
        for model in ai_model_order(provider, store):
            if time.time() - _AI_LAST_429.get(model, 0) < _AI_COOLDOWN_SECS:
                log.info("AI model skipped (429 cooldown): %s", model)
                failed.setdefault(provider, "sab 429 cooldown")
                continue
            try:
                out = await asyncio.to_thread(_ai_post, provider, model, messages)
            except Exception:
                failed[provider] = "thread fail"
                out = None
            ok = _ai_agent_reply_ok(out) if agent else _ai_reply_ok(out, user_text)
            if ok:
                return out.strip(), None
            if out:
                log.info("AI reply rejected (%s/%s)", provider, model)
                failed[provider] = "reply reject hua (quality gate)"
            elif out is None:
                failed[provider] = _AI_LAST_POST_ERROR or "fail"
    err = " | ".join(
        f"{AI_PROVIDERS[p]['label']}: {e}" for p, e in failed.items()
    ) or "AI fail — wajah pata nahi"
    # A provider with a stored key in the WRONG format never even got
    # tried — say so, so the owner knows the key is the problem.
    wrong = [f"{AI_PROVIDERS[p]['label']}: key ka format galat hai"
             for p in AI_PROVIDER_ORDER
             if p not in failed and _ai_raw_key(p) and not _ai_key_for(p)]
    if wrong:
        err += " | " + " | ".join(wrong)
    return None, err


def get_bot_ai_model(bot: dict, store=None):
    """A child bot's own picked model id, or None when it has no pick —
    then the master's current default model is used instead. A saved id
    that is no longer served free is treated as no pick."""
    picked = (bot.get("ai_model") or "").strip()
    if picked and picked in _all_model_ids():
        return picked
    return None


def _bot_model_label(model_id: str) -> str:
    """Short label for a model id (which provider it belongs to)."""
    for provider, cfg in AI_PROVIDERS.items():
        if model_id in (cfg["models"] or []):
            return _model_label(provider, model_id)
    return model_id.split("/")[-1].replace(":free", "")


def set_bot_ai_model(store: Store, bot: dict, model_id: str) -> tuple:
    """Set a child bot's own AI model. "auto" clears the pick (the bot
    then uses the master's current default model). Returns (ok, msg)."""
    model_id = (model_id or "").strip()
    if model_id == "auto":
        bot.pop("ai_model", None)
        store.set_bot(bot)
        return True, (
            "AI model reset — ab master ka default model chalega."
        )
    if model_id not in _all_model_ids():
        return False, "Ye model nahi mila — list se chuno."
    bot["ai_model"] = model_id
    store.set_bot(bot)
    return True, f"AI model set ho gaya ✅ ({_bot_model_label(model_id)})"


def child_model_order(provider: str, bot: dict, store=None) -> list:
    """Model try-order for a CHILD bot in one provider: the bot's own
    pick first (when it belongs to this provider), else the master's
    current default model first (when it belongs to this provider),
    else the provider's plain list order."""
    models = list(AI_PROVIDERS[provider]["models"])
    picked = get_bot_ai_model(bot, store)
    if picked and picked in models:
        return [picked] + [m for m in models if m != picked]
    if store is not None:
        chosen = store.get_ai_model()
        if chosen != "auto" and chosen in models:
            return [chosen] + [m for m in models if m != chosen]
    return models


async def child_ai_chain_reply(bot: dict, messages, user_text: str = "",
                               store=None):
    """AI chain for a CHILD bot — uses ONLY that bot owner's own per-bot
    keys (bot["ai_keys"]). The master's env keys are NEVER read here, so
    a child can never silently run on the master's key. The bot's own
    picked model (if any) is tried FIRST in its provider, then the
    master's default model, then the rest of the provider's list.
    Providers in order openrouter -> groq -> gemini, plain list order
    per provider (the Owner Panel's picked model is the MASTER's, not
    the child's). Returns (content, None) on success or
    (None, error_string)."""
    failed: dict = {}
    usable = [p for p in AI_PROVIDER_ORDER if bot_ai_key(bot, p)]
    if not usable:
        return None, (
            "is bot ki koi AI key nahi hai — owner ko apni key deni hogi "
            "(My Bots → bot → 🔑 AI Key, free key: openrouter.ai/keys)"
        )
    for provider in usable:
        key = bot_ai_key(bot, provider)
        for model in child_model_order(provider, bot, store):
            if time.time() - _AI_LAST_429.get(model, 0) < _AI_COOLDOWN_SECS:
                failed.setdefault(provider, "sab 429 cooldown")
                continue
            try:
                out = await asyncio.to_thread(
                    _ai_post_with_key, provider, model, messages, key,
                    max_tokens=bot_ai_max_tokens(bot),
                    temperature=bot_ai_temperature(bot))
            except Exception:
                failed[provider] = "thread fail"
                out = None
            if _ai_reply_ok(out, user_text):
                return out.strip(), None
            if out:
                log.info("child AI reply rejected (%s/%s)", provider, model)
                failed[provider] = "reply reject hua (quality gate)"
            elif out is None:
                failed[provider] = _AI_LAST_POST_ERROR or "fail"
    err = " | ".join(
        f"{AI_PROVIDERS[p]['label']}: {e}" for p, e in failed.items()
    ) or "AI fail — wajah pata nahi"
    return None, err


# --------------------------------------------------------------------------
# AI agent loop — builds in batches until the AI says /complete
# --------------------------------------------------------------------------

AGENT_SYSTEM = (
    "You are the Bot Creater agent. You build Telegram bots step by step, "
    "like an agent (Replit/Muse style): plan, build a batch of commands, "
    "wait for the result, build the next batch, until the bot is complete.\n"
    "Reply ONLY with a JSON object, no other text:\n"
    '{"actions": [...], "complete": false, "note": "short Hinglish progress"}\n'
    "When the bot is fully built, reply:\n"
    '{"actions": [], "complete": true, "note": "ho gaya! ..."}\n'
    "You may also end a plain reply with /complete to signal done.\n"
    "Actions (one object each):\n"
    '  {"action": "create_command", "command": "/hello", "text": "reply text", '
    '"buttons": [{"text": "Visit", "url": "https://example.com"}]}\n'
    '  {"action": "delete_command", "command": "/hello"}\n'
    '  {"action": "set_welcome", "text": "..."}\n'
    '  {"action": "set_ai_chat", "on": true}\n'
    '  {"action": "set_ai_prompt", "text": "..."}\n'
    '  {"action": "add_keyword", "word": "hi", "reply": "..."}\n'
    '  {"action": "delete_keyword", "word": "hi"}\n'
    "Rules: command names must start with / and be one word (a-z, 0-9, _). "
    "Build in batches: first half of the commands, then the rest. "
    "Keep every reply text short (under 300 chars). "
    "Never ask the user for the bot token — that step comes later. "
    "User speaks Hinglish; your 'note' must be short Hinglish."
)

AGENT_ACTIONS = {
    "create_command", "delete_command", "set_welcome", "set_ai_chat",
    "set_ai_prompt", "add_keyword", "delete_keyword",
}

_CMD_RE = re.compile(r"^/[a-z0-9_]{1,31}$")


def _extract_json(text: str):
    """Find the first balanced {...} object in text and json-parse it.
    Brace-matching that respects strings — safe for nested action objects.
    Returns the parsed dict or None."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        return None
    return None


def parse_agent_reply(text: str):
    """Parse an agent reply into (actions, complete, note).
    Accepts a JSON object (optionally inside ``` fences) or a plain reply
    ending with the /complete marker. Never raises."""
    text = (text or "").strip()
    complete = "/complete" in text
    note = ""
    actions = []
    obj = _extract_json(text)
    if isinstance(obj, dict):
        if obj.get("complete") is True:
            complete = True
        note = str(obj.get("note") or "")[:200]
        raw_actions = obj.get("actions") or []
        if isinstance(raw_actions, list):
            for item in raw_actions:
                if isinstance(item, dict) and item.get("action") in AGENT_ACTIONS:
                    actions.append(item)
                elif isinstance(item, dict) and item.get("action") == "complete":
                    complete = True
    if not note:
        note = text.replace("/complete", "").strip()[:200]
    return actions, complete, note


def _valid_buttons(buttons):
    """Validate/normalise a buttons list: [[{text, url}, ...], ...]."""
    if not isinstance(buttons, list):
        return []
    out = []
    for row in buttons:
        if isinstance(row, dict):
            row = [row]
        if not isinstance(row, list):
            continue
        clean_row = []
        for btn in row[:3]:
            if not isinstance(btn, dict):
                continue
            text = str(btn.get("text", ""))[:40].strip()
            url = str(btn.get("url", "")).strip()
            if text and (url.startswith("http://") or url.startswith("https://")):
                clean_row.append({"text": text, "url": url})
        if clean_row:
            out.append(clean_row)
    return out[:5]


def apply_agent_action(store: Store, bot_id: str, action: dict) -> str:
    """Apply one agent action to a bot config. Returns a result string.
    Raises ValueError on a bad action (fed back to the AI)."""
    bot = store.get_bot(bot_id)
    if not bot:
        raise ValueError("bot nahi mila")
    kind = action.get("action")
    if kind == "create_command":
        cmd = str(action.get("command", "")).strip().lower()
        text = str(action.get("text", "")).strip()
        if not _CMD_RE.match(cmd):
            raise ValueError(f"command {cmd!r} galat hai — /name jaisa hona chahiye")
        if not text:
            raise ValueError(f"{cmd} ka reply text khaali hai")
        bot["commands"][cmd] = {
            "text": text[:1000],
            "buttons": _valid_buttons(action.get("buttons")),
        }
        store.set_bot(bot)
        return f"{cmd} ban gaya ✅"
    if kind == "delete_command":
        cmd = str(action.get("command", "")).strip().lower()
        if cmd in ("/start", "/help"):
            raise ValueError(f"{cmd} delete nahi kar sakte")
        if bot["commands"].pop(cmd, None) is None:
            raise ValueError(f"{cmd} mila nahi")
        store.set_bot(bot)
        return f"{cmd} delete ho gaya"
    if kind == "set_welcome":
        text = str(action.get("text", "")).strip()
        if not text:
            raise ValueError("welcome text khaali hai")
        bot["welcome"] = text[:1000]
        bot["commands"]["/start"] = {
            "text": text[:1000],
            "buttons": bot["commands"].get("/start", {}).get("buttons", []),
        }
        store.set_bot(bot)
        return "welcome set ho gaya ✅"
    if kind == "set_ai_chat":
        if action.get("on") and not bot_ai_key(bot):
            # Bug B: a child bot's AI runs ONLY on its owner's own key.
            # Never silently switch it on against the master's key.
            bot["ai_chat"] = False
            store.set_bot(bot)
            return (
                "AI chat OFF rakha hai — is bot ki AI ke liye owner ki "
                "apni OpenRouter key chahiye (My Bots → 🔑 AI Key, "
                "free key: openrouter.ai/keys)"
            )
        bot["ai_chat"] = bool(action.get("on"))
        store.set_bot(bot)
        return "AI chat " + ("ON ✅" if bot["ai_chat"] else "OFF")
    if kind == "set_ai_prompt":
        text = str(action.get("text", "")).strip()
        if not text:
            raise ValueError("AI prompt khaali hai")
        bot["ai_prompt"] = text[:1000]
        store.set_bot(bot)
        return "AI prompt set ho gaya ✅"
    if kind == "add_keyword":
        word = str(action.get("word", "")).strip().lower()
        reply = str(action.get("reply", "")).strip()
        if not word or not reply:
            raise ValueError("keyword ya reply khaali hai")
        bot["keywords"][word] = reply[:500]
        store.set_bot(bot)
        return f"keyword '{word}' add ho gaya ✅"
    if kind == "delete_keyword":
        word = str(action.get("word", "")).strip().lower()
        if bot["keywords"].pop(word, None) is None:
            raise ValueError(f"keyword '{word}' mila nahi")
        # (v1.1.20) The hit count for this keyword goes too.
        hits = bot.get("keyword_hits")
        if isinstance(hits, dict):
            hits.pop(word, None)
        store.set_bot(bot)
        return f"keyword '{word}' delete ho gaya"
    raise ValueError(f"unknown action: {kind}")


def bot_summary(bot: dict) -> str:
    """Full current details of a bot — sent to the AI as context (Edit mode)."""
    lines = [
        f"Bot: {bot.get('name')} (@{bot.get('username')})",
        f"Status: {'ON' if bot.get('on') else 'OFF'}",
        f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}",
        f"AI prompt: {bot.get('ai_prompt', '')[:200]}",
        f"Welcome: {bot.get('welcome', '')[:200]}",
        "Commands:",
    ]
    for cmd, cfg in (bot.get("commands") or {}).items():
        lines.append(f"  {cmd}: {(cfg or {}).get('text', '')[:120]}")
    lines.append("Keywords:")
    for word, reply in (bot.get("keywords") or {}).items():
        lines.append(f"  '{word}' -> {reply[:120]}")
    lines.append(
        f"AI model: {bot.get('ai_model') or 'master default'}")
    lines.append(
        f"Schedules: {len(bot.get('schedules') or [])}")
    lines.append(
        f"Stats: {len(bot.get('users', []))} users, "
        f"{bot.get('msg_count', 0)} messages"
    )
    return "\n".join(lines)


async def run_agent_loop(store: Store, bot_id: str, instruction: str,
                         ai_call, on_progress=None, max_steps=MAX_AGENT_STEPS,
                         context_extra: str = ""):
    """Run the agent loop for one user instruction. ASYNC — must run on the
    main event loop, never inside asyncio.to_thread (a progress edit made
    from a worker thread crashes Pyrogram with a cross-loop error).
    ai_call(messages) is async and returns (content_or_None, error_or_None).
    on_progress(text) is awaited after every step (a sync callable is also
    tolerated). Returns {"steps": n, "completed": bool, "applied": [],
    "error": str|None}. The loop NEVER runs forever: it stops at max_steps,
    on /complete, or on the first AI error — an error is reported, never
    disguised as a completion."""
    bot = store.get_bot(bot_id)
    if not bot:
        return {"steps": 0, "completed": False, "applied": [],
                "error": "bot nahi mila"}
    context = context_extra or bot_summary(bot)
    messages = [
        {"role": "system", "content": AGENT_SYSTEM},
        {"role": "user", "content": (
            f"Bot ki current details:\n{context}\n\n"
            f"User ki instruction: {instruction}\n"
            "Bot ko is hisaab se banao, batches me. "
            "Jab poora ho jaye to complete bhej do."
        )},
    ]
    applied_all = []
    completed = False
    steps = 0
    error = None
    for step in range(1, max_steps + 1):
        steps = step
        try:
            reply, err = await ai_call(messages)
        except Exception as exc:
            reply, err = None, f"AI error: {exc}"
        if err or reply is None:
            error = err or "AI se jawab nahi aaya."
            log.error("agent loop stopped at step %d: %s", step, error)
            break
        actions, done, note = parse_agent_reply(reply)
        results = []
        for action in actions:
            try:
                results.append(apply_agent_action(store, bot_id, action))
            except ValueError as exc:
                results.append(f"error: {exc}")
        applied_all.extend(results)
        if on_progress:
            progress = note or (results[0] if results else "kaam chal raha hai...")
            res = on_progress(f"Step {step}: {progress}")
            if asyncio.iscoroutine(res):
                await res
        messages.append({"role": "assistant", "content": reply})
        messages.append({"role": "user", "content": (
            "Step results: " + ("; ".join(results) if results else "kuch nahi badla")
            + ". Agar kaam poora ho gaya to complete bhej do, "
              "warna agla batch banao."
        )})
        if done:
            completed = True
            break
    return {"steps": steps, "completed": completed, "applied": applied_all,
            "error": error}


# --------------------------------------------------------------------------
# Child-bot message routing (pure — no network, easy to test)
# --------------------------------------------------------------------------

def markup_from_buttons(buttons):
    """Stored buttons [[{text, url}]] -> InlineKeyboardMarkup or None."""
    rows = _valid_buttons(buttons)
    if not rows:
        return None
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(b["text"], url=b["url"]) for b in row]
        for row in rows
    ])


def child_start_markup(buttons, welcome_buttons=None):
    """The child bot's /start keyboard (v1.1.18): the owner's stored
    URL buttons (if any) plus one row of quick buttons — About, Help
    and Feedback — as callback buttons. Private /start only; group
    welcomes never get buttons. (v1.1.20) The owner's welcome
    buttons go BELOW the quick row, never replacing it — a bot
    without them behaves exactly as before."""
    rows = []
    base = markup_from_buttons(buttons)
    if base is not None:
        rows = [list(row) for row in base.inline_keyboard]
    rows.append([
        InlineKeyboardButton("ℹ️ About", callback_data="child_about"),
        InlineKeyboardButton("❓ Help", callback_data="child_help"),
        InlineKeyboardButton("💬 Feedback",
                             callback_data="child_feedback"),
    ])
    extra = markup_from_buttons(welcome_buttons)
    if extra is not None:
        rows += [list(row) for row in extra.inline_keyboard]
    return InlineKeyboardMarkup(rows)


def child_quick_button_reply(bot: dict, data: str):
    """The reply text for a child /start quick button (v1.1.18):
    About -> the bot's /about text, Help -> its /help text, Feedback
    -> a prompt to type /feedback <text>. None for anything else.
    Pure — the async handler just sends what this returns."""
    if data == "child_about":
        return bot_about_text(bot)
    if data == "child_help":
        return help_text(bot)
    if data == "child_feedback":
        return CHILD_FEEDBACK_PROMPT
    return None


def help_text(bot: dict) -> str:
    # v1.1.10: the owner's custom /help text wins when set — the
    # auto-built list is only the default.
    custom = (bot.get("help_text") or "").strip()
    if custom:
        return custom
    # v1.1.8: custom commands are listed too, and /about appears when
    # the owner set a custom about text (or the template has /about).
    # v1.1.10: /feedback is a built-in child command for every bot,
    # so it is listed too.
    cmds = set((bot.get("commands") or {}).keys())
    cmds |= set((bot.get("custom_commands") or {}).keys())
    cmds.add("/feedback")
    # v1.1.18: /id is a built-in child command for every bot (own
    # Telegram id), so it is listed too.
    cmds.add("/id")
    # v1.1.45: /remind + /reminders are built-in child commands
    # for every bot (DM reminders), so they are listed too.
    cmds.add("/remind")
    cmds.add("/reminders")
    # v1.1.46: /afk, /pin, /unpin, /purge and the group notes are
    # built-in child commands for every bot, so they are listed too.
    cmds.update(["/afk", "/pin", "/unpin", "/purge",
                 "/savenote", "/note", "/notes", "/delnote"])
    # v1.1.47: /report is a built-in child command for every bot
    # (report a problem to the owner), so it is listed too.
    cmds.add("/report")
    # v1.1.50: /coin + /poll are built-in child commands for every
    # bot, so they are listed too.
    cmds.add("/coin")
    cmds.add("/poll")
    # v1.1.51: /rps is a built-in child command for every bot, so
    # it is listed too. /block + /unblock are owner-only and stay
    # out of the public list (no owner section in /help).
    cmds.add("/rps")
    # v1.1.52: /8ball is a built-in child command for every bot,
    # so it is listed too. /dice sends a real dice animation
    # when the bot has no dice list and no /dice command of its
    # own (see the router), so it is listed too.
    cmds.add("/8ball")
    cmds.add("/dice")
    # v1.1.53: /trivia is a built-in child command for every bot,
    # so it is listed too — a rotating trivia Q+A, like /8ball.
    cmds.add("/trivia")
    # (v1.1.54) /slots, /couple, /whois and /calc are built-in
    # child commands for every bot, so they are listed too.
    cmds.update(["/slots", "/couple", "/whois", "/calc"])
    # (v1.1.55) /giveaway, /streak and /suggest are built-in child
    # commands for every bot, so they are listed too. /draw stays
    # out — it is owner-only, like /stats and /block.
    cmds.update(["/giveaway", "/streak", "/suggest"])
    if (bot.get("about_text") or "").strip():
        cmds.add("/about")
    # v1.1.14: /rules appears when the owner set a custom rules text
    # (the Welcome template lists it via its commands dict already).
    if (bot.get("rules_text") or "").strip():
        cmds.add("/rules")
    lines = [f"{bot.get('name', 'Bot')} — commands:"]
    for cmd in sorted(cmds):
        lines.append(cmd)
    if bot.get("ai_chat"):
        lines.append("\nBas mujhse baat bhi kar sakte ho 🙂")
    return "\n".join(lines)


def stats_text(bot: dict) -> str:
    return (
        f"📊 {bot.get('name')} stats\n"
        f"Users: {len(bot.get('users', []))}\n"
        f"Messages: {bot.get('msg_count', 0)}\n"
        # (v1.1.47) Messages today (IST) — the same daily_msgs_today
        # the Stats screen already showed; this closes the last
        # "messages today" gap the cycle-38 log recorded (the
        # "AI replies" line below was already added in v1.1.44).
        f"Aaj: {daily_msgs_today(bot)} msgs\n"
        # (v1.1.44) AI replies — the same ai_replies_total the
        # Stats screen (bot_detail_stats_text) and the stats
        # export already showed since v1.1.23; this closes the
        # known gap the cycle-38 log recorded (stats_text had no
        # "AI replies" line). Counted only on a successful AI
        # reply actually sent (record_ai_reply_count) — keywords,
        # commands, fallbacks and AI errors never count.
        f"AI replies: {ai_replies_total(bot)}\n"
        # (v1.1.48) AI replies today (IST) — the same
        # daily_ai_replies_today the Stats screen shows; counted
        # at the exact same point as ai_replies above.
        f"Aaj AI replies: {daily_ai_replies_today(bot)}\n"
        # (v1.1.49) Most-used custom command — the same
        # top_command_use_text the Stats screen shows; only a
        # command defined in bot["commands"] that actually fired
        # counts (built-ins never count).
        f"Sabse popular command: {top_command_use_text(bot)}\n"
        # (v1.1.50) Commands served today (IST) — the same
        # daily_cmds_today the Stats screen and the stats export
        # show; counted at the exact same point as cmd_count.
        f"Aaj ke commands: {daily_cmds_today(bot)}\n"
        # (v1.1.51) Commands served in the last 7 days incl. today
        # (IST) — the same weekly_cmds the Stats screen and the
        # stats export show; summed from cmd_history.
        f"Is hafte ke commands: {weekly_cmds(bot)}\n"
        # (v1.1.53) Blocks served this week (Mon–Sun, IST) — the
        # same weekly_blocks_today the Stats screen and the stats
        # export show; counted on every successful /block.
        f"Is hafte ke blocks: {weekly_blocks_today(bot)}\n"
        f"Commands: {len(bot.get('commands', {}))}\n"
        f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}\n"
        # (v1.1.46) Today's new users + new groups (IST) — the same
        # values as the stats export; the weekly "Is hafte naye
        # users/groups" lines live on the Stats screen, not here.
        f"Aaj ke naye users: {daily_new_users_today(bot)}\n"
        f"Aaj ke naye groups: {new_groups_today(bot)}\n"
        f"Status: {'ON' if bot.get('on') else 'OFF'}"
    )


# --------------------------------------------------------------------------
# v1.1.5 — per-bot welcome editor, per-bot stats, keyword manager.
# Pure helpers (no network) so they are easy to test. None of these
# touch AI keys — welcome/keywords/stats are plain bot config.
# --------------------------------------------------------------------------

def set_bot_welcome(store: Store, bot: dict, text: str) -> tuple:
    """Set a bot's welcome message (max MAX_WELCOME_LEN chars).
    /start's text mirrors the welcome, so both are updated together.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        return False, "Welcome text khaali hai — kuch likho 🙂"
    if len(text) > MAX_WELCOME_LEN:
        return False, (
            f"Welcome bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_WELCOME_LEN} chars."
        )
    bot["welcome"] = text
    bot.setdefault("commands", {}).setdefault(
        "/start", {"text": "", "buttons": []})["text"] = text
    store.set_bot(bot)
    return True, "Welcome message set ho gaya ✅"


# --------------------------------------------------------------------------
# v1.1.7 — per-bot AI on/off, display-name rename, AI reply language,
# per-bot broadcast. Pure helpers (no network) so they are easy to test.
# --------------------------------------------------------------------------

def bot_display_name(bot: dict) -> str:
    """The name shown for a bot in My Bots + the detail header: the
    owner's display name when set, else the bot's Telegram name.
    (v1.1.49) An empty stored name reads as "Bot" too — a bot
    without any name never renders empty."""
    return ((bot.get("display_name") or "").strip()
            or (bot.get("name") or "").strip() or "Bot")


def set_bot_display_name(store: Store, bot: dict, name: str) -> tuple:
    """Rename a bot's display name (1-MAX_DISPLAY_NAME_LEN chars,
    whitespace stripped). The Telegram name/username never change —
    only what My Bots shows. Returns (ok, message)."""
    name = (name or "").strip()
    if not name:
        return False, "Naam khaali hai — kuch likho 🙂"
    if len(name) > MAX_DISPLAY_NAME_LEN:
        return False, (
            f"Naam bahut lamba hai ({len(name)} chars) — "
            f"max {MAX_DISPLAY_NAME_LEN} chars."
        )
    bot["display_name"] = name
    store.set_bot(bot)
    return True, f"Naam badal gaya ✅ Ab bot '{name}' dikhega."


def set_bot_name(store: Store, bot: dict, name: str) -> tuple:
    """Rename the bot's own stored name (1-MAX_BOT_NAME_LEN chars,
    whitespace stripped) — v1.1.49, My Bots -> Naam badlo. The
    token, username and bot id are NEVER touched — only
    bot["name"] changes, so the new name shows everywhere the
    bot name is displayed (My Bots list, bot detail, exports and
    captions all read bot["name"] or bot_display_name()). A
    display-name override from the older Rename flow (v1.1.7)
    would keep shadowing the new name in bot_display_name(),
    so it is cleared here — the renamed name is the one shown.
    Returns (ok, message)."""
    name = (name or "").strip()
    if not name:
        return False, "Naam khaali hai — kuch likho 🙂"
    if len(name) > MAX_BOT_NAME_LEN:
        return False, (
            f"Naam bahut lamba hai ({len(name)} chars) — "
            f"max {MAX_BOT_NAME_LEN} chars."
        )
    bot["name"] = name
    bot["display_name"] = None
    store.set_bot(bot)
    return True, f"Naam badal gaya ✅ Ab bot '{name}' dikhega."


def is_bot_ai_enabled(bot: dict) -> bool:
    """True unless the owner switched this bot's AI OFF. Bots created
    before v1.1.7 have no field — they read as ON."""
    return bot.get("ai_enabled", True) is not False


def set_bot_ai_enabled(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's AI replies on/off and save. OFF only skips
    AI chat — keywords and commands keep working (route_child_message)."""
    bot["ai_enabled"] = bool(on)
    store.set_bot(bot)


def set_bot_ai_lang(store: Store, bot: dict, lang: str) -> tuple:
    """Set a child bot's AI reply language (hinglish/hindi/english).
    Returns (ok, message)."""
    lang = (lang or "").strip().lower()
    if lang not in AI_LANGS:
        return False, "Ye language nahi hai — Hinglish, Hindi ya English chuno."
    bot["ai_lang"] = lang
    store.set_bot(bot)
    return True, f"AI language set ho gayi ✅ ({AI_LANGS[lang]})"


def ai_lang_instruction(bot: dict) -> str:
    """The language instruction appended to a child bot's system
    prompt. Hinglish (default) needs none — the default prompt
    already says Hinglish."""
    lang = (bot.get("ai_lang") or "hinglish").strip().lower()
    return AI_LANG_INSTRUCTION.get(lang, "")


# --------------------------------------------------------------------------
# v1.1.13 — per-bot AI tone, per-bot banned words, per-bot users export,
# per-bot share/open link. Pure helpers (no network) except the one
# async document send, which is best-effort like the v1.1.9 new-user
# alert. None of these touch AI keys.
# --------------------------------------------------------------------------

def ai_tone_label(bot: dict) -> str:
    """The current AI tone choice label (Friendly by default)."""
    return AI_TONES.get(
        (bot.get("ai_tone") or "friendly").strip().lower(), "Friendly")


def set_bot_ai_tone(store: Store, bot: dict, tone: str) -> tuple:
    """Set a child bot's AI reply tone (friendly/funny/formal).
    Returns (ok, message)."""
    tone = (tone or "").strip().lower()
    if tone not in AI_TONES:
        return False, "Ye tone nahi hai — Friendly, Funny ya Formal chuno."
    bot["ai_tone"] = tone
    store.set_bot(bot)
    return True, f"AI tone set ho gayi ✅ ({AI_TONES[tone]})"


def ai_tone_instruction(bot: dict) -> str:
    """The tone instruction appended to a child bot's system prompt.
    Friendly (default) needs none — the default prompt already says
    friendly."""
    tone = (bot.get("ai_tone") or "friendly").strip().lower()
    return AI_TONE_INSTRUCTION.get(tone, "")


# (v1.1.39) Per-bot AI short-replies toggle: when ON, the child
# bot's AI replies stay short (1-2 lines). Pure helpers — the
# prompt builder (child_ai_system_prompt) is the ONE place that
# reads this, so every child AI call gets the instruction.
AI_SHORT_INSTRUCTION = "Jawab hamesha chhota rakho (1-2 lines me)."


def is_ai_short(bot: dict) -> bool:
    """True when this bot's AI short-replies toggle is ON. A
    missing/damaged value reads as OFF — pre-v1.1.39 bots keep
    their existing reply length, exactly as before."""
    return bot.get("ai_short") is True


def set_bot_ai_short(store: Store, bot: dict, on: bool) -> None:
    """Flip the per-bot AI short-replies toggle. Saves + auto-backs
    up via set_bot, like the other AI toggles."""
    bot["ai_short"] = bool(on)
    store.set_bot(bot)


def ai_short_instruction(bot: dict) -> str:
    """The short-reply instruction for a child bot's system prompt:
    the 1-2-line instruction when the toggle is ON, else \"\" (the
    prompt is byte-identical to before when OFF)."""
    return AI_SHORT_INSTRUCTION if is_ai_short(bot) else ""


# --------------------------------------------------------------------------
# v1.1.14 — custom /rules text, group welcome (toggle + text), Joke Bot
# template support, per-bot stats export, new-users-today. Pure helpers
# (no network) so they are easy to test. None of these touch AI keys.
# --------------------------------------------------------------------------

def set_bot_rules_text(store: Store, bot: dict, text: str) -> tuple:
    """Set a bot's custom /rules text (max MAX_RULES_LEN chars).
    Empty text resets to the default group rules. Same shape as
    set_bot_about_text. Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        bot["rules_text"] = None
        store.set_bot(bot)
        return True, "Rules reset ho gaye ✅ (default rules use honge)"
    if len(text) > MAX_RULES_LEN:
        return False, (
            f"Rules bahut lambe hain ({len(text)} chars) — "
            f"max {MAX_RULES_LEN} chars."
        )
    bot["rules_text"] = text
    store.set_bot(bot)
    return True, "Rules set ho gaye ✅"


def bot_rules_text(bot: dict) -> str:
    """The /rules reply for any child bot: the owner's custom text
    when set, else the default group rules. Matches the text the
    Welcome template has always served, so its bots behave exactly
    as before."""
    return (bot.get("rules_text") or "").strip() or DEFAULT_RULES_TEXT


def is_group_welcome_enabled(bot: dict) -> bool:
    """True when the owner switched this bot's group welcome ON.
    Bots created before v1.1.14 have no field — they read as OFF."""
    return bot.get("group_welcome_enabled", False) is True


def set_group_welcome_enabled(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's group welcome on/off and save. OFF means
    a new group member gets the normal welcome (or the default
    greeting); the custom group text stays saved."""
    bot["group_welcome_enabled"] = bool(on)
    store.set_bot(bot)


def set_bot_group_welcome_text(store: Store, bot: dict,
                               text: str) -> tuple:
    """Set a bot's group welcome text (max MAX_GROUP_WELCOME_LEN
    chars). Empty text resets to the default group welcome.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        bot["group_welcome_text"] = None
        store.set_bot(bot)
        return True, "Group welcome reset ho gaya ✅ (default text use hoga)"
    if len(text) > MAX_GROUP_WELCOME_LEN:
        return False, (
            f"Group welcome bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_GROUP_WELCOME_LEN} chars."
        )
    bot["group_welcome_text"] = text
    store.set_bot(bot)
    return True, "Group welcome set ho gaya ✅"


def group_welcome_text(bot: dict) -> str:
    """The group welcome text for a child bot: the owner's custom
    text when set, else the default group welcome. {name} is left
    in place — the caller replaces it with the member's name."""
    return ((bot.get("group_welcome_text") or "").strip()
            or DEFAULT_GROUP_WELCOME_TEXT)


def group_welcome_reply(bot: dict, is_group: bool, member_is_bot: bool,
                        name: str = "", now=None):
    """The group-welcome reply for one new member, or None when
    nothing should be sent: group welcome OFF, not a group chat,
    the joining member is a bot (incl. this bot itself), or quiet
    hours are active. {name} is replaced by the member's first
    name; (v1.1.27) {date} and {time} are replaced by the current
    IST date/time too — all through fill_placeholders. Pure — the
    caller sends it. Never counts toward msg stats."""
    if not is_group_welcome_enabled(bot):
        return None
    if not is_group or member_is_bot:
        return None
    if is_quiet_hours_active(bot, now=now):
        return None
    return fill_placeholders(group_welcome_text(bot), name=name,
                             now=now)


# --------------------------------------------------------------------------
# v1.1.44 — per-bot group goodbye (mirrors the v1.1.14 group
# welcome): an ON/OFF toggle + editable text on the bot detail
# screen. When a member leaves a group the bot is in, the child
# bot sends the goodbye text. {name} is the leaving member's
# first name; {date} / {time} work too (same shared helper).
# Toggle OFF, not a group chat, a bot leaving, or quiet hours =
# nothing sent. Never counts toward msg stats.
# --------------------------------------------------------------------------

def is_group_goodbye_enabled(bot: dict) -> bool:
    """True when the owner switched this bot's group goodbye ON.
    Bots created before v1.1.44 have no field — they read as OFF."""
    return bot.get("group_goodbye_enabled", False) is True


def set_group_goodbye_enabled(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's group goodbye on/off and save. OFF
    means a leaving member gets nothing; the custom goodbye text
    stays saved."""
    bot["group_goodbye_enabled"] = bool(on)
    store.set_bot(bot)


def set_bot_group_goodbye_text(store: Store, bot: dict,
                               text: str) -> tuple:
    """Set a bot's group goodbye text (max MAX_GROUP_GOODBYE_LEN
    chars). Empty text resets to the default group goodbye.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        bot["group_goodbye_text"] = None
        store.set_bot(bot)
        return True, "Group goodbye reset ho gaya ✅ (default text use hoga)"
    if len(text) > MAX_GROUP_GOODBYE_LEN:
        return False, (
            f"Group goodbye bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_GROUP_GOODBYE_LEN} chars."
        )
    bot["group_goodbye_text"] = text
    store.set_bot(bot)
    return True, "Group goodbye set ho gaya ✅"


def group_goodbye_text(bot: dict) -> str:
    """The group goodbye text for a child bot: the owner's custom
    text when set, else the default group goodbye. {name} is left
    in place — the caller replaces it with the member's name."""
    return ((bot.get("group_goodbye_text") or "").strip()
            or DEFAULT_GROUP_GOODBYE_TEXT)


def group_goodbye_reply(bot: dict, is_group: bool, member_is_bot: bool,
                        name: str = "", now=None):
    """The group-goodbye reply for one leaving member, or None
    when nothing should be sent: group goodbye OFF, not a group
    chat, the leaving member is a bot (incl. this bot itself), or
    quiet hours are active. {name} is replaced by the member's
    first name; (v1.1.27-style) {date} and {time} are replaced by
    the current IST date/time too — all through fill_placeholders.
    Pure — the caller sends it. Never counts toward msg stats."""
    if not is_group_goodbye_enabled(bot):
        return None
    if not is_group or member_is_bot:
        return None
    if is_quiet_hours_active(bot, now=now):
        return None
    return fill_placeholders(group_goodbye_text(bot), name=name,
                             now=now)


def daily_new_users_today(bot: dict, now=None) -> int:
    """New users this bot saw TODAY (IST). A stored count from
    another date reads as 0 — it rolls forward on the next first
    sighting. Same shape as daily_msgs_today."""
    daily = bot.get("daily_new_users")
    if not isinstance(daily, dict):
        return 0
    if daily.get("date") != today_ist_str(now):
        return 0
    count = daily.get("count")
    return count if isinstance(count, int) else 0


def record_daily_new_user(bot: dict, now=None) -> None:
    """Count one FIRST sighting of a user for today (IST): same date
    bumps the count, a new date resets it to 1. Only the caller
    knows it is a first sighting — it passes is_new. Pure — the
    caller saves the bot. (v1.1.31) The same first sighting also
    ticks the 7-day new-users history (record_new_users_history)
    — same counting point, so quiet-hours / banned-word / blocked
    / private-mode first messages never count (they return before
    the caller reaches here)."""
    today = today_ist_str(now)
    daily = bot.get("daily_new_users")
    if not isinstance(daily, dict) or daily.get("date") != today:
        bot["daily_new_users"] = {"date": today, "count": 1}
    else:
        count = daily.get("count")
        bot["daily_new_users"] = {
            "date": today,
            "count": (count if isinstance(count, int) else 0) + 1,
        }
    record_new_users_history(bot, now=now)
    record_monthly_new_user(bot, now=now)


def monthly_new_users_count(bot: dict, now=None) -> int:
    """New users this bot saw THIS MONTH (IST). (v1.1.42) The
    current month's count from bot["monthly_new_users"]
    {"YYYY-MM": count}. A bot with no history reads as 0. Pure —
    computed, no new counting anywhere."""
    hist = bot.get("monthly_new_users")
    if not isinstance(hist, dict):
        return 0
    n = hist.get(month_ist_str(now))
    return n if isinstance(n, int) else 0


def record_monthly_new_user(bot: dict, now=None) -> None:
    """Count one FIRST sighting of a user for this month (IST) in
    bot["monthly_new_users"]: {"YYYY-MM": count}, keeping only
    the last 12 months. Called only from record_daily_new_user —
    the same first sighting, so the monthly count and the today
    count can never disagree. Pure — the caller saves the bot."""
    month = month_ist_str(now)
    hist = bot.get("monthly_new_users")
    if not isinstance(hist, dict):
        hist = bot["monthly_new_users"] = {}
    hist = {m: n for m, n in hist.items()
            if isinstance(m, str)
            and re.match(r"^\d{4}-(0[1-9]|1[0-2])$", m)
            and isinstance(n, int)}
    hist[month] = hist.get(month, 0) + 1
    if len(hist) > 12:
        hist = dict(sorted(hist.items())[-12:])
    bot["monthly_new_users"] = hist


def record_new_users_history(bot: dict, now=None) -> None:
    """Count one FIRST sighting of a user for today (IST) in
    bot["new_users_history"]: {"YYYY-MM-DD": count}, keeping only
    the last 7 dates. Same date bumps the count, a new date starts
    at 1. Called only from record_daily_new_user — the same first
    sighting, so the history and the today count can never
    disagree. Pure — the caller saves the bot."""
    today = today_ist_str(now)
    hist = bot.get("new_users_history")
    if not isinstance(hist, dict):
        hist = bot["new_users_history"] = {}
    hist = {d: n for d, n in hist.items()
            if isinstance(d, str)
            and re.match(r"^\d{4}-\d{2}-\d{2}$", d)
            and isinstance(n, int)}
    hist[today] = hist.get(today, 0) + 1
    if len(hist) > MAX_MSG_HISTORY_DAYS:
        hist = dict(sorted(hist.items())[-MAX_MSG_HISTORY_DAYS:])
    bot["new_users_history"] = hist


def new_users_week_total(bot: dict) -> int:
    """New users this bot saw in the last 7 stored days (v1.1.31):
    the sum of bot["new_users_history"] — a bot with no history
    reads as 0. Pure — computed, no new counting anywhere."""
    hist = bot.get("new_users_history") or {}
    if not isinstance(hist, dict):
        return 0
    return sum(n for n in hist.values() if isinstance(n, int))


def new_users_yesterday(bot: dict, now=None) -> int:
    """New users this bot saw YESTERDAY (IST) (v1.1.52): the
    count stored in bot["new_users_history"] for yesterday's
    date — the same first-sighting history the week total sums.
    A bot with no history for yesterday reads as 0. Pure."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    yesterday = (now.astimezone(IST) - timedelta(days=1)) \
        .strftime("%Y-%m-%d")
    hist = bot.get("new_users_history") or {}
    if not isinstance(hist, dict):
        return 0
    n = hist.get(yesterday)
    return n if isinstance(n, int) else 0


def record_group_first_seen(bot: dict, chat_id: int, now=None) -> None:
    """Stamp the FIRST sighting of a group chat (v1.1.45) in
    bot["group_first_seen"]: {"<group_id>": "YYYY-MM-DD"} (IST
    date, string keys like per_group_msgs — JSON-safe). Only the
    first sighting stamps — a group already in the map keeps its
    original date. Entries older than 30 days are pruned on
    every call, so the map never grows stale. Called from the
    child _route at the same point as record_bot_group — only
    counted group messages reach there, so quiet-hours /
    banned-word / blocked / private-mode group messages never
    stamp it. Pure — the caller saves the bot."""
    if not isinstance(chat_id, int) or chat_id >= 0:
        return
    hist = bot.get("group_first_seen")
    if not isinstance(hist, dict):
        hist = bot["group_first_seen"] = {}
    today = today_ist_str(now)
    cutoff = (datetime.strptime(today, "%Y-%m-%d").date()
              - timedelta(days=30)).isoformat()
    clean = {k: v for k, v in hist.items()
             if isinstance(v, str)
             and re.match(r"^\d{4}-\d{2}-\d{2}$", v)
             and v >= cutoff}
    key = str(chat_id)
    if key not in clean:
        clean[key] = today
    bot["group_first_seen"] = clean


def new_groups_week_total(bot: dict, now=None) -> int:
    """Groups first seen in the last 7 days (v1.1.45): the count
    of bot["group_first_seen"] entries whose IST date is today
    or one of the 6 days before it — the mirror of
    new_users_week_total, but for groups (a date map, not a
    count map, so each group counts once). A bot with no history
    reads as 0. Pure — computed, no new counting anywhere."""
    hist = bot.get("group_first_seen") or {}
    if not isinstance(hist, dict):
        return 0
    today = datetime.strptime(today_ist_str(now), "%Y-%m-%d").date()
    n = 0
    for d in hist.values():
        if not isinstance(d, str):
            continue
        try:
            seen = datetime.strptime(d, "%Y-%m-%d").date()
        except ValueError:
            continue
        delta = (today - seen).days
        if 0 <= delta < 7:
            n += 1
    return n


def new_groups_today(bot: dict, now=None) -> int:
    """Groups first seen TODAY (IST, v1.1.46): the count of
    bot["group_first_seen"] entries dated today — the mirror of
    daily_new_users_today, but for groups (a date map, not a count
    map, so each group counts once). Reuses the v1.1.45 map — no new
    storage field. A bot with no history reads as 0. Pure —
    computed, no new counting anywhere."""
    hist = bot.get("group_first_seen") or {}
    if not isinstance(hist, dict):
        return 0
    today = today_ist_str(now)
    n = 0
    for d in hist.values():
        if isinstance(d, str) and d == today:
            n += 1
    return n


def msgs_last_7d_total(bot: dict) -> int:
    """Messages this bot got in the last 7 stored days (v1.1.33):
    the sum of bot["msg_history"] — the rolling 7-day total, NOT
    the calendar-week counter ("Is hafte" is Monday–Sunday from
    weekly_msgs). A bot with no history reads as 0. Pure —
    computed, no new data field."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return 0
    return sum(n for n in hist.values() if isinstance(n, int))


def build_stats_export_text(bot: dict) -> str:
    """The bot's stats as a plain-text file body (v1.1.14): totals
    (messages, commands, users), messages today, new users today,
    top 5 commands with counts. Zeros when nothing happened yet —
    the file is always sent, never an error."""
    lines = [
        f"{bot.get('name')} — Stats",
        "",
        f"Total messages: {bot.get('msg_count', 0)}",
        f"DM: {dm_msgs_total(bot)} • Group: {group_msgs_total(bot)}",
        f"Total commands: {bot.get('cmd_count', 0)}",
        f"AI replies: {ai_replies_total(bot)}",
        # (v1.1.48) AI replies today (IST) — same value as the
        # Stats screen and the child /stats.
        f"Aaj AI replies: {daily_ai_replies_today(bot)}",
        f"AI errors: {ai_errors_total(bot)}",
        # (v1.1.29) AI success rate + most active user — same
        # values as the Stats screen.
        f"AI success: {ai_success_rate_text(bot)}",
        f"Sabse active user: {most_active_user_text(bot)}",
        # (v1.1.43) Sabse active group — same value as the Stats
        # screen.
        f"Sabse active group: {most_active_group_text(bot)}",
        # (v1.1.37) Today's most active user — same value as the
        # Stats screen.
        f"Aaj ka sabse active user: {daily_top_user_text(bot)}",
        f"Total users: {len(bot.get('users', []))}",
        f"Messages today: {daily_msgs_today(bot)}",
        # (v1.1.33) Rolling last-7-days total from msg_history —
        # same value as the Stats screen.
        f"Pichle 7 din (total): {msgs_last_7d_total(bot)} msgs",
        # (v1.1.24) Messages this month + last month (IST), and the
        # most-hit keyword — same values as the Stats screen.
        f"Is mahine: {monthly_msgs_count(bot)} msgs",
        f"Pichle mahine: {prev_month_msgs(bot)} msgs",
        # (v1.1.42) Messages this calendar year (IST) — same value
        # as the Stats screen.
        f"Is saal: {yearly_msgs_count(bot)} msgs",
        f"Top keyword: {top_keyword_text(bot)}",
        # (v1.1.49) Most-used custom command — same value as the
        # Stats screen and the child /stats.
        f"Sabse popular command: {top_command_use_text(bot)}",
        # (v1.1.50) Commands served today (IST) — same value as
        # the Stats screen and the child /stats.
        f"Aaj ke commands: {daily_cmds_today(bot)}",
        # (v1.1.51) Commands served in the last 7 days incl. today
        # (IST) — same value as the Stats screen and the child
        # /stats (weekly_cmds, from cmd_history).
        f"Is hafte ke commands: {weekly_cmds(bot)}",
        # (v1.1.32) Total keyword replies — same value as the Stats
        # screen (sum of keyword_hits).
        f"Keyword replies: {keyword_replies_total(bot)}",
        f"New users today: {daily_new_users_today(bot)}",
        # (v1.1.46) Today's new users + new groups (IST) — same
        # values as the child-bot /stats screen, distinct from the
        # "Is hafte naye users/groups" week lines below.
        f"Aaj ke naye users: {daily_new_users_today(bot)}",
        f"Aaj ke naye groups: {new_groups_today(bot)}",
        # (v1.1.52) New users this week (Mon–Sun, IST) — same
        # value as the Stats screen (the weekly_new_users
        # counter, replacing the v1.1.31 rolling-7-day sum).
        f"Is hafte naye users: {weekly_new_users_today(bot)}",
        # (v1.1.45) New groups this week — same value as the Stats
        # screen (groups first seen in the last 7 days).
        f"Is hafte naye groups: {new_groups_week_total(bot)}",
        # (v1.1.53) Blocks this week (Mon–Sun, IST) — same value
        # as the Stats screen and the child /stats (the
        # weekly_blocks counter, counted on /block).
        f"Is hafte ke blocks: {weekly_blocks_today(bot)}",
        # (v1.1.42) New users this month — same value as the Stats
        # screen (the current month's monthly_new_users count).
        f"Is mahine naye users: {monthly_new_users_count(bot)}",
        f"Aakhri message: {last_msg_text(bot)}",
        # (v1.1.21) Average messages/day over the days in the
        # 7-day history — "—" when nothing has been counted yet.
        f"Aust (pichle 7 din): {avg_msgs_per_day_text(bot)}",
        # (v1.1.22) Best day + active users (7 din) — same values
        # as the Stats screen, "—" when there is no history yet.
        f"Sabse zyada: {best_msg_day_text(bot)}",
        # (v1.1.35) Quietest day — the LOWEST-count day in the
        # same 7-day history (opposite of "Sabse zyada", different
        # from the "Pichle 7 din (total)" sum above).
        f"Sabse shaant din: {quietest_msg_day_text(bot)}",
        # (v1.1.36) Lagatar active din — consecutive active days
        # from the same history, same value as the Stats screen.
        f"Lagatar active din: {active_streak_text(bot)}",
        # (v1.1.38) Pehla active din — the earliest day in the
        # same history, same value as the Stats screen.
        f"Pehla active din: {first_active_day_text(bot)}",
        # (v1.1.40) Sabse busy mahina — this month vs last month,
        # same value as the Stats screen ("—" when neither month
        # has a message yet).
        f"Sabse busy mahina: {busiest_msg_month_text(bot)}",
        f"Active users (7 din): {active_users_7d_count(bot)}",
    ]
    # (v1.1.17) Busiest hour, same as the Stats screen (only when
    # at least one message has been counted).
    bh = busiest_hour(bot)
    if bh is not None:
        lines.append(f"Sabse active hour: {bh:02d}:00–{bh:02d}:59")
    # (v1.1.27) Peak hour with its count, same as the Stats screen.
    # (v1.1.28) Both hour lines now read the one hour_counts list.
    peak = peak_hour_text(bot)
    if peak:
        lines.append(peak)
    # (v1.1.41) Quietest hour, same as the Stats screen — always
    # shown ("—" when nothing counted yet), right next to the
    # "Sabse active hour" line above.
    lines.append(f"Sabse shaant hour: {quietest_hour_text(bot)}")
    # (v1.1.30) Busiest weekday, same as the Stats screen — always
    # shown, "—" when no message has been counted yet.
    lines.append(f"Sabse busy din: {busiest_weekday_text(bot)}")
    lines += ["", "Top commands:"]
    top = top_commands(bot)
    if top:
        lines += [f"{cmd} — {n}" for cmd, n in top]
    else:
        lines.append("abhi koi nahi")
    return "\n".join(lines)


def build_settings_export_text(bot: dict) -> str:
    """The bot's settings as a plain-text file body (v1.1.36): a
    readable summary — welcome text + enabled, keywords (with hit
    counts), custom commands, AI settings (enabled / model / lang /
    tone / length / creativity), cooldown, quiet hours, banned
    words, group toggles (AI in groups, mention-only, flood,
    private mode), about / help / rules texts, schedules (HH:MM +
    repeat + target). The file is ALWAYS sent, even when the bot
    is mostly defaults — the caller never shows a polite message
    instead. NO secrets in the file: the AI key appears only as
    "Set ✅ / Not set ❌" per provider (bot_ai_key_status), never
    its value — the bot token is not in here at all."""
    lines = [
        f"{bot.get('name')} — Settings",
        "",
        "Welcome:",
        f"  {(bot.get('welcome') or '').strip() or '(khaali)'}",
        f"  Enabled: {'ON' if is_welcome_enabled(bot) else 'OFF'}",
        "",
        "Keywords:",
    ]
    kws = bot.get("keywords") or {}
    hits = bot.get("keyword_hits") or {}
    if kws:
        for word in sorted(kws):
            n = hits.get(word) if isinstance(hits, dict) else 0
            n = n if isinstance(n, int) else 0
            lines.append(f"  {word} → {kws[word]} (×{n})")
    else:
        lines.append("  koi nahi")
    lines.append("")
    lines.append("Custom commands:")
    cmds = bot.get("custom_commands") or {}
    if cmds:
        for name in sorted(cmds):
            lines.append(f"  {name} → {cmds[name]}")
    else:
        lines.append("  koi nahi")
    lines.append("")
    model = get_bot_ai_model(bot)
    model_label = _bot_model_label(model) if model else "Auto (default)"
    lang = AI_LANGS.get(
        (bot.get("ai_lang") or "hinglish").strip().lower(), "Hinglish")
    lines += [
        "AI settings:",
        f"  AI chat: {'ON' if is_bot_ai_enabled(bot) else 'OFF'}",
        f"  Model: {model_label}",
        f"  Language: {lang}",
        f"  Tone: {ai_tone_label(bot)}",
        f"  Length: {ai_length_label(bot)}",
        f"  Creativity: {ai_creativity_label(bot)}",
        # (v1.1.39) Short-replies toggle — same line style as the
        # other AI settings above.
        f"  Chhote jawab: {'ON' if is_ai_short(bot) else 'OFF'}",
    ]
    for p in AI_PROVIDER_ORDER:
        lines.append(
            f"  {AI_PROVIDERS[p]['label']} key: "
            f"{bot_ai_key_status(bot, p)}")
    lines += [
        "",
        f"Cooldown: {cooldown_label(bot)}",
        f"Quiet hours: {quiet_hours_label(bot)}",
        # (v1.1.53) Night mode (23:00–07:00 IST) — same line style
        # as Quiet hours above.
        f"Night mode: {'ON (23:00–07:00 IST)' if is_night_mode(bot) else 'OFF'}",
        "",
        "Banned words:",
    ]
    words = bot.get("banned_words") or []
    if words:
        lines.append("  " + ", ".join(sorted(words)))
    else:
        lines.append("  koi nahi")
    lines += [
        "",
        "Group settings:",
        f"  AI in groups: "
        f"{'ON' if is_ai_in_groups_enabled(bot) else 'OFF'}",
        f"  AI sirf mention pe: "
        f"{'ON' if is_ai_mention_only(bot) else 'OFF'}",
        f"  Group flood: {group_flood_label(bot)}",
        f"  Private mode: {'ON' if is_private_mode(bot) else 'OFF'}",
        "",
        "Texts:",
        f"  About: {(bot.get('about_text') or '').strip() or '(default)'}",
        f"  Help: {(bot.get('help_text') or '').strip() or '(default)'}",
        f"  Rules: {(bot.get('rules_text') or '').strip() or '(default)'}",
        "",
        "Schedules:",
    ]
    scheds = bot.get("schedules") or []
    if scheds:
        for s in scheds:
            if not isinstance(s, dict):
                continue
            state = ("Active" if s.get("enabled", True) is not False
                     else "Paused")
            start = schedule_start_date_text(s)
            start_suffix = f" [Shuru: {start}]" if start else ""
            end = schedule_end_date_text(s)
            end_suffix = f" [Aakhiri: {end}]" if end else ""
            lines.append(
                f"  {s.get('time', '?')} "
                f"({schedule_repeat_label(s)}, "
                f"{schedule_target_label(s)}) [{state}]"
                f"{start_suffix}{end_suffix}: "
                f"{(s.get('text') or '').strip()}")
    else:
        lines.append("  koi nahi")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# v1.1.15 — Music Bot template, per-user message counts (Top users),
# feedback inbox, per-bot AI creativity, restart all bots. Pure
# helpers (no network) except restart_all_child_bots, which only
# calls the existing per-bot restart (stop/start) helpers. None of
# these touch AI keys — the creativity temperature goes through the
# existing per-bot-key child AI path.
# --------------------------------------------------------------------------

def record_user_msg(bot: dict, user_id: int) -> None:
    """Count one incoming message for one user of a child bot:
    bot["user_msgs"] is {str(user_id): count}. The dict is capped
    at MAX_BOT_USERS (oldest first-seen user dropped), the same cap
    as bot["users"]. Pure — the caller saves the bot."""
    msgs = bot.setdefault("user_msgs", {})
    if not isinstance(msgs, dict):
        msgs = bot["user_msgs"] = {}
    key = str(user_id)
    count = msgs.get(key)
    msgs[key] = (count + 1) if isinstance(count, int) else 1
    while len(msgs) > MAX_BOT_USERS:
        msgs.pop(next(iter(msgs)))


def top_users(bot: dict, limit: int = MAX_TOP_USERS_SHOWN) -> list:
    """The bot's most active users (v1.1.15): [(display, count)]
    sorted by count desc, then display name asc (so ties are
    deterministic). The display is the name from bot["users"] when
    known, else the user id. Bots created before v1.1.15 have no
    user_msgs — they read as []."""
    msgs = bot.get("user_msgs") or {}
    if not isinstance(msgs, dict):
        return []
    names = {}
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and isinstance(u.get("id"), int):
            names[str(u["id"])] = (u.get("name") or "").strip() or str(u["id"])
    ranked = sorted(
        ((uid, n) for uid, n in msgs.items()
         if isinstance(uid, str) and isinstance(n, int)),
        key=lambda item: (-item[1], names.get(item[0], item[0])),
    )
    return [(names.get(uid, uid), n) for uid, n in ranked[:limit]]


def record_feedback(bot: dict, user_id: int, name: str = "",
                    text: str = "") -> None:
    """Store one /feedback in the bot's inbox (v1.1.15): newest
    first, last MAX_FEEDBACKS_PER_BOT kept. The entry is
    {user, name, text, time IST} — the owner DM forward and the
    feedback_count still happen in maybe_send_feedback. Pure —
    the caller saves the bot."""
    entries = bot.setdefault("feedbacks", [])
    if not isinstance(entries, list):
        entries = bot["feedbacks"] = []
    entries.insert(0, {
        "user": user_id,
        "name": (name or "—").strip() or "—",
        "text": (text or "").strip(),
        "time": datetime.now(IST).strftime("%d %b %H:%M"),
    })
    bot["feedbacks"] = entries[:MAX_FEEDBACKS_PER_BOT]


def _feedback_sort_key(entry: dict):
    """Sort key for one feedback entry: its IST time parsed with
    the current year, so the inbox lists newest first across bots.
    An unparsable time sorts last (oldest), never crashes."""
    try:
        return datetime.strptime(
            f"{datetime.now(IST).year} {entry.get('time', '')}",
            "%Y %d %b %H:%M").replace(tzinfo=IST)
    except Exception:
        return datetime.min.replace(tzinfo=IST)


def feedbacks_text(store: Store) -> str:
    """Owner Panel feedback inbox (v1.1.15): recent feedbacks
    across ALL child bots, newest first, cap MAX_FEEDBACKS_SHOWN
    shown. Each line: bot name + user name + short text."""
    entries = []
    for bot in store.data.get("bots", {}).values():
        for fb in (bot.get("feedbacks") or [])[:MAX_FEEDBACKS_PER_BOT]:
            if isinstance(fb, dict):
                entries.append((bot.get("name", "Bot"), fb))
    lines = ["💬 **Feedbacks**\n"]
    if not entries:
        lines.append("Abhi koi feedback nahi hai.")
        return "\n".join(lines)
    entries.sort(key=lambda item: _feedback_sort_key(item[1]),
                 reverse=True)
    for bot_name, fb in entries[:MAX_FEEDBACKS_SHOWN]:
        user = (fb.get("name") or "—").strip() or "—"
        text = (fb.get("text") or "").strip()
        if len(text) > 60:
            text = text[:60] + "…"
        lines.append(f"• {bot_name} — {user}: {text}")
    return "\n".join(lines)


def bot_feedbacks_text(bot: dict) -> str:
    """One bot's own feedback inbox (v1.1.33): the bot's feedbacks,
    newest first (they are stored newest first), cap
    MAX_FEEDBACKS_PER_BOT shown. Each line: user name + time +
    text. Read-only — the Owner Panel screen already shows ALL
    bots' feedbacks; this is the per-bot view from My Bots."""
    entries = [fb for fb in (bot.get("feedbacks") or [])
               if isinstance(fb, dict)]
    lines = [f"💬 **{bot.get('name')} — Feedbacks**\n"]
    if not entries:
        lines.append("Abhi koi feedback nahi hai.")
        return "\n".join(lines)
    for fb in entries[:MAX_FEEDBACKS_PER_BOT]:
        user = (fb.get("name") or "—").strip() or "—"
        text = (fb.get("text") or "").strip()
        if len(text) > 80:
            text = text[:80] + "…"
        when = (fb.get("time") or "").strip()
        if when:
            lines.append(f"• {user} ({when}): {text}")
        else:
            lines.append(f"• {user}: {text}")
    return "\n".join(lines)


def build_feedbacks_export_text(bot: dict) -> str:
    """The bot's feedbacks as a plain-text file body (v1.1.35): one
    feedback per line, "name (time): text" — newest first, the same
    order as the Feedbacks screen, but with the FULL text (the
    screen truncates to 80 chars). Empty when the bot has no
    feedbacks (the caller shows the polite message instead of
    sending an empty file)."""
    entries = [fb for fb in (bot.get("feedbacks") or [])
               if isinstance(fb, dict)]
    lines = []
    for fb in entries[:MAX_FEEDBACKS_PER_BOT]:
        user = (fb.get("name") or "—").strip() or "—"
        text = (fb.get("text") or "").strip()
        when = (fb.get("time") or "").strip()
        if when:
            lines.append(f"{user} ({when}): {text}")
        else:
            lines.append(f"{user}: {text}")
    return "\n".join(lines)


def group_notes_text(bot: dict) -> str:
    """One bot's group notes (v1.1.47): the /savenote notes, sorted
    by name, each line "name: text" truncated to 40 chars — the
    same order as the notes export. Read-only; notes are made in
    groups (/savenote), not here."""
    notes = bot.get("notes") or {}
    if not isinstance(notes, dict):
        notes = {}
    lines = [f"📝 **{bot.get('name')} — Group notes**\n",
             f"Total notes: {len(notes)}\n"]
    if not notes:
        lines.append("Abhi koi note nahi hai.")
        return "\n".join(lines)
    for name in sorted(notes):
        text = (notes[name] or "").strip()
        if isinstance(notes[name], str) and len(text) > 40:
            text = text[:40] + "…"
        lines.append(f"• {name}: {text}")
    return "\n".join(lines)


def build_notes_export_text(bot: dict) -> str:
    """The bot's group notes as a plain-text file body (v1.1.47):
    one note per line, "name: text" — sorted by name, the same
    order as the Group notes screen, but with the FULL text (the
    screen truncates to 40 chars). Empty when the bot has no
    notes (the caller shows the polite message instead of sending
    an empty file). Mirrors build_keywords_export_text (v1.1.32).
    """
    notes = bot.get("notes") or {}
    if not isinstance(notes, dict) or not notes:
        return ""
    lines = []
    for name in sorted(notes):
        if not isinstance(name, str):
            continue
        lines.append(f"{name}: {(notes[name] or '').strip()}")
    return "\n".join(lines)


def group_notes_kb(bot):
    """Group notes screen keyboard (v1.1.47): export the bot's
    notes as a .txt file, plus Back — the same shape as
    bot_feedbacks_kb (v1.1.35)."""
    rows = [[_btn("📤 Notes export karo", f"notesexp:{bot['id']}")]]
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bot_feedbacks_kb(bot):
    """Feedbacks screen keyboard (v1.1.35): export the bot's
    feedbacks as a .txt file, plus Back. (v1.1.36) Each feedback
    also gets a "Jawab do" button — index-based callback, same
    order as bot_feedbacks_text (newest first), so the button
    always addresses the feedback shown on its line."""
    rows = [[_btn("📤 Feedbacks export karo", f"fbexp:{bot['id']}")]]
    entries = [fb for fb in (bot.get("feedbacks") or [])
               if isinstance(fb, dict)][:MAX_FEEDBACKS_PER_BOT]
    # (v1.1.37) Clear-all, only when there is something to clear —
    # the Confirm step lives in the callback handler below, the
    # same pattern as "Saare users saaf karo" (v1.1.19).
    if entries:
        rows.append([_btn("🧹 Saare feedbacks saaf karo",
                          f"fbclear:{bot['id']}")])
    for idx, fb in enumerate(entries):
        name = ((fb.get("name") or "—").strip() or "—")[:12]
        rows.append([_btn(f"💬 Jawab do: {name}",
                          f"fbans:{bot['id']}:{idx}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def fbans_confirm_kb():
    """Feedback-reply confirm (v1.1.36) — mirrors the per-user DM
    confirm (busermsg_confirm_kb), with its own callbacks."""
    return InlineKeyboardMarkup([
        [_btn("✅ Haan, bhejo", "fbans_send")],
        [_btn("❌ Cancel", "fbans_cancel")],
    ])


def bot_ai_temperature(bot: dict) -> float:
    """Temperature for this bot's child AI calls (v1.1.15): Low
    0.3 / Balanced 0.7 (default) / Creative 1.0. Anything else
    (incl. a pre-v1.1.15 bot with no field) reads as Balanced —
    never trusted blindly."""
    key = (bot.get("ai_creativity") or "balanced").strip().lower()
    return AI_CREATIVITY_OPTIONS.get(key, 0.7)


def ai_creativity_label(bot: dict) -> str:
    """The current AI creativity choice label (Balanced by default)."""
    key = (bot.get("ai_creativity") or "balanced").strip().lower()
    return AI_CREATIVITY_LABELS.get(key, "Balanced")


def set_bot_ai_creativity(store: Store, bot: dict, key: str) -> tuple:
    """Set a child bot's AI creativity (low/balanced/creative).
    Returns (ok, message)."""
    key = (key or "").strip().lower()
    if key not in AI_CREATIVITY_OPTIONS:
        return False, "Ye creativity nahi hai — Low, Balanced ya Creative chuno."
    bot["ai_creativity"] = key
    store.set_bot(bot)
    return True, (
        f"AI creativity set ho gayi ✅ ({AI_CREATIVITY_LABELS[key]})"
    )


async def restart_all_child_bots(store: Store) -> tuple:
    """Restart every child bot that is currently ON (v1.1.15),
    via the existing per-bot restart helper (stop then start).
    OFF bots are left untouched, and stats/users/settings are
    never reset — a restart only stops/starts the client.
    Returns (restarted, failed). Never raises."""
    restarted = 0
    failed = 0
    for bot in list(store.data.get("bots", {}).values()):
        if not bot.get("on"):
            continue
        try:
            ok, _info = await restart_child_bot(store, bot)
        except Exception:
            ok = False
        if ok:
            restarted += 1
        else:
            failed += 1
    return restarted, failed


async def set_all_child_bots(store: Store, on: bool) -> tuple:
    """Turn ALL child bots ON or OFF at once (v1.1.27, Owner Panel
    "Sab bots On" / "Sab bots Off"). Only bots in the other state
    change — already-ON bots are never restarted, already-OFF bots
    never touched. Each change reuses the per-bot start/stop path
    (start_child / stop_child, the same calls the per-bot toggle
    uses), and the master bot itself is never touched. Returns
    (changed, failed). Never raises."""
    changed = 0
    failed = 0
    for bot in list(store.data.get("bots", {}).values()):
        if bool(bot.get("on")) == bool(on):
            continue
        bot["on"] = bool(on)
        store.set_bot(bot)
        try:
            if on:
                ok = await start_child(bot)
            else:
                ok = await stop_child(bot["id"])
        except Exception:
            ok = False
        if ok:
            changed += 1
        else:
            failed += 1
    return changed, failed


async def set_user_child_bots(store: Store, owner_id: int,
                              on: bool) -> tuple:
    """Turn ONE user's child bots ON or OFF at once (v1.1.53, My
    Bots "Saare bots ON" / "Saare bots OFF"). Same shape as
    set_all_child_bots, but only bots owned by `owner_id` change
    — another user's bots are never touched. Only bots in the
    other state change; each change reuses the per-bot start/stop
    path, and the master bot itself is never touched. Turning bots
    ON creates no new bot, so the max-3-bots rule can never be
    broken by this. Returns (changed, failed). Never raises."""
    changed = 0
    failed = 0
    for bot in list(store.data.get("bots", {}).values()):
        if bot.get("owner_id") != owner_id:
            continue
        if bool(bot.get("on")) == bool(on):
            continue
        bot["on"] = bool(on)
        store.set_bot(bot)
        try:
            if on:
                ok = await start_child(bot)
            else:
                ok = await stop_child(bot["id"])
        except Exception:
            ok = False
        if ok:
            changed += 1
        else:
            failed += 1
    return changed, failed


# --------------------------------------------------------------------------
# v1.1.16 — Game Bot template, weekly messages stat, per-bot
# broadcast history, per-bot daily AI limit per user, per-bot remove
# user. Pure helpers (no network). The daily AI limit counts live in
# memory only (_AI_DAILY_COUNTS) and reset on restart — they are
# never written to data.json. None of these touch AI keys.
# --------------------------------------------------------------------------

def monday_ist_str(now=None) -> str:
    """The Monday (YYYY-MM-DD, IST) of the week `now` falls in.
    `now` may be a datetime (naive = UTC, like today_ist_str) or
    None (= now, IST)."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    dt = now.astimezone(IST)
    return (dt - timedelta(days=dt.weekday())).strftime("%Y-%m-%d")


def weekly_msgs_count(bot: dict, now=None) -> int:
    """Messages this bot got THIS WEEK (IST, Monday–Sunday). A
    stored count from another week reads as 0 — it rolls forward
    on the next message. Same shape as daily_msgs_today."""
    weekly = bot.get("weekly_msgs")
    if not isinstance(weekly, dict):
        return 0
    if weekly.get("week_start") != monday_ist_str(now):
        return 0
    count = weekly.get("count")
    return count if isinstance(count, int) else 0


def record_weekly_msg(bot: dict, now=None) -> None:
    """Count one message for this week (IST): same week bumps the
    count, a new week resets it to 1 with the new Monday. Pure —
    the caller saves the bot."""
    monday = monday_ist_str(now)
    weekly = bot.get("weekly_msgs")
    if not isinstance(weekly, dict) or weekly.get("week_start") != monday:
        bot["weekly_msgs"] = {"week_start": monday, "count": 1}
        return
    count = weekly.get("count")
    bot["weekly_msgs"] = {
        "week_start": monday,
        "count": (count if isinstance(count, int) else 0) + 1,
    }


def weekly_new_users_today(bot: dict, now=None) -> int:
    """New users this bot saw THIS WEEK (IST, Monday–Sunday)
    (v1.1.52). A stored count from another week reads as 0 — it
    rolls forward on the next first sighting. Same shape as
    weekly_msgs_count."""
    weekly = bot.get("weekly_new_users")
    if not isinstance(weekly, dict):
        return 0
    if weekly.get("week_start") != monday_ist_str(now):
        return 0
    count = weekly.get("count")
    return count if isinstance(count, int) else 0


def record_weekly_new_user(bot: dict, now=None) -> None:
    """Count one FIRST sighting of a user for this week (IST)
    (v1.1.52): same week bumps the count, a new week resets it
    to 1 with the new Monday. Only the caller knows it is a
    first sighting — it is called at the exact same point as
    record_daily_new_user in the child _route, so quiet-hours /
    banned-word / blocked / private-mode first messages never
    count (they return before the caller reaches here). Pure —
    the caller saves the bot."""
    monday = monday_ist_str(now)
    weekly = bot.get("weekly_new_users")
    if not isinstance(weekly, dict) or weekly.get("week_start") != monday:
        bot["weekly_new_users"] = {"week_start": monday, "count": 1}
        return
    count = weekly.get("count")
    bot["weekly_new_users"] = {
        "week_start": monday,
        "count": (count if isinstance(count, int) else 0) + 1,
    }


def weekly_blocks_today(bot: dict, now=None) -> int:
    """Blocks this bot served THIS WEEK (IST, Monday–Sunday)
    (v1.1.53). A stored count from another week reads as 0 — it
    rolls forward on the next block. Same shape as
    weekly_new_users_today. `now` may be a datetime, an epoch
    float (the router's `now`), or None (= now, IST)."""
    if isinstance(now, (int, float)):
        now = datetime.fromtimestamp(now, IST)
    weekly = bot.get("weekly_blocks")
    if not isinstance(weekly, dict):
        return 0
    if weekly.get("week_start") != monday_ist_str(now):
        return 0
    count = weekly.get("count")
    return count if isinstance(count, int) else 0


def record_weekly_block(bot: dict, now=None) -> None:
    """Count one block for this week (IST) (v1.1.53): same week
    bumps the count, a new week resets it to 1 with the new
    Monday. Only the caller knows a block happened — it is
    called at the exact same point as the /block append in the
    router, so a block that was refused (already blocked, owner
    self-block, non-owner) never counts. Pure — the caller saves
    the bot."""
    if isinstance(now, (int, float)):
        now = datetime.fromtimestamp(now, IST)
    monday = monday_ist_str(now)
    weekly = bot.get("weekly_blocks")
    if not isinstance(weekly, dict) or weekly.get("week_start") != monday:
        bot["weekly_blocks"] = {"week_start": monday, "count": 1}
        return
    count = weekly.get("count")
    bot["weekly_blocks"] = {
        "week_start": monday,
        "count": (count if isinstance(count, int) else 0) + 1,
    }


def record_hour_msg(bot: dict, now=None) -> None:
    """Count one message in its IST hour bucket (v1.1.17):
    bot["hour_counts"] is 24 buckets (0–23 IST). Pure — the caller
    saves the bot."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    hour = now.astimezone(IST).hour
    counts = bot.get("hour_counts")
    if (not isinstance(counts, list) or len(counts) != 24
            or not all(isinstance(n, int) for n in counts)):
        counts = bot["hour_counts"] = [0] * 24
    counts[hour] += 1


# Weekday names (Mon=0 .. Sun=6, as datetime.weekday returns).
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday",
                 "Friday", "Saturday", "Sunday"]


def record_weekday_msg(bot: dict, now=None) -> None:
    """Count one message in its IST weekday bucket (v1.1.30):
    bot["weekday_msgs"] is 7 buckets (Mon=0 .. Sun=6 IST). Pure —
    the caller saves the bot."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    weekday = now.astimezone(IST).weekday()
    days = bot.get("weekday_msgs")
    if (not isinstance(days, list) or len(days) != 7
            or not all(isinstance(n, int) for n in days)):
        days = bot["weekday_msgs"] = [0] * 7
    days[weekday] += 1


def busiest_weekday(bot: dict):
    """The bot's busiest weekday (v1.1.30): (weekday 0–6 Mon–Sun,
    count) for the IST weekday with the most counted messages,
    ties → earliest day of the week. None when no message has
    been counted yet — pre-v1.1.30 bots read as None."""
    days = bot.get("weekday_msgs")
    if (not isinstance(days, list) or len(days) != 7
            or not any(isinstance(n, int) and n > 0 for n in days)):
        return None
    best = 0
    for d in range(1, 7):
        cur = days[d] if isinstance(days[d], int) else 0
        top = days[best] if isinstance(days[best], int) else 0
        if cur > top:
            best = d
    return best, days[best] if isinstance(days[best], int) else 0


def busiest_weekday_text(bot: dict) -> str:
    """The "Sabse busy din" value for the Stats screen / export
    (v1.1.30): "Monday (N msgs)", or "—" when no message has
    been counted yet."""
    busy = busiest_weekday(bot)
    if busy is None:
        return "—"
    day, count = busy
    return f"{WEEKDAY_NAMES[day]} ({count} msgs)"


def busiest_hour(bot: dict):
    """The bot's busiest hour (v1.1.17): the IST hour (0–23) with
    the most counted messages, ties → earliest hour. None when no
    message has been counted yet — pre-v1.1.17 bots read as None."""
    counts = bot.get("hour_counts")
    if (not isinstance(counts, list) or len(counts) != 24
            or not any(isinstance(n, int) and n > 0 for n in counts)):
        return None
    best = 0
    for h in range(1, 24):
        cur = counts[h] if isinstance(counts[h], int) else 0
        top = counts[best] if isinstance(counts[best], int) else 0
        if cur > top:
            best = h
    return best


def peak_hour(bot: dict):
    """The bot's peak hour (v1.1.27, merged v1.1.28): (hour 0–23,
    count) for the IST hour with the most counted messages, ties
    → earliest hour. None when no message has been counted yet —
    pre-v1.1.27 bots read as None. (v1.1.28) This now reads the
    SAME hour_counts buckets as busiest_hour — v1.1.27's separate
    hour_msgs list was merged into hour_counts, so the two lines
    can never disagree."""
    counts = bot.get("hour_counts")
    if (not isinstance(counts, list) or len(counts) != 24
            or not any(isinstance(n, int) and n > 0 for n in counts)):
        return None
    best = 0
    for h in range(1, 24):
        cur = counts[h] if isinstance(counts[h], int) else 0
        top = counts[best] if isinstance(counts[best], int) else 0
        if cur > top:
            best = h
    return best, counts[best] if isinstance(counts[best], int) else 0


def peak_hour_text(bot: dict) -> str:
    """The "Peak hour" line for the Stats screen / export (v1.1.27,
    merged v1.1.28 — reads hour_counts now):
    "Peak hour: HH:00–HH+1:00 (N msgs)", or "" when no message has
    been counted yet — a fresh bot shows no line at all."""
    peak = peak_hour(bot)
    if peak is None:
        return ""
    hour, count = peak
    return (f"Peak hour: {hour:02d}:00–{hour + 1:02d}:00 "
            f"({count} msgs)")


def quietest_hour(bot: dict):
    """The bot's quietest hour (v1.1.41): (hour 0–23, count) for
    the IST hour with the FEWEST counted messages above zero,
    ties → earliest hour. None when no message has been counted
    yet — pre-v1.1.17 bots read as None. The mirror of
    peak_hour (v1.1.27) on the SAME hour_counts buckets: a zero
    bucket is never the answer (an hour with no message at all
    is not "quiet", it is empty), so an all-zero list reads as
    None. Pure — no new stored field."""
    counts = bot.get("hour_counts")
    if (not isinstance(counts, list) or len(counts) != 24
            or not any(isinstance(n, int) and n > 0 for n in counts)):
        return None
    best = None
    for h in range(24):
        cur = counts[h] if isinstance(counts[h], int) else 0
        if cur <= 0:
            continue
        if best is None:
            best = h
            continue
        top = counts[best] if isinstance(counts[best], int) else 0
        if cur < top:
            best = h
    if best is None:
        return None
    return best, counts[best] if isinstance(counts[best], int) else 0


def quietest_hour_text(bot: dict) -> str:
    """The "Sabse shaant hour" value for the Stats screen / export
    (v1.1.41): "HH:00–HH:59 (N msgs)", or "—" when no message has
    been counted yet — always shown (same "—" style as "Sabse
    busy din"), so a fresh bot shows the line with a dash instead
    of hiding it. Pinned apart from "Sabse active hour" (the
    busiest hour) and "Peak hour" (same value, different label)."""
    quiet = quietest_hour(bot)
    if quiet is None:
        return "—"
    hour, count = quiet
    return f"{hour:02d}:00–{hour:02d}:59 ({count} msgs)"


def record_bot_broadcast(bot: dict, sent: int, target: str = None,
                         now=None) -> None:
    """Record one per-bot broadcast in bot["broadcast_history"]:
    IST time + sent count. (v1.1.27) The chosen target label is
    recorded too ("All users" when the caller passes none — the
    /broadcast command always sends to all users). Only the 5 most
    recent are kept. Pure — the caller saves the bot."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    entries = bot.setdefault("broadcast_history", [])
    if not isinstance(entries, list):
        entries = bot["broadcast_history"] = []
    entries.append({
        "time": now.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
        "sent": int(sent),
        "target": target or "All users",
    })
    bot["broadcast_history"] = entries[-MAX_BOT_BROADCAST_HISTORY:]


def bot_broadcast_history_text(bot: dict) -> str:
    """This bot's broadcast history (v1.1.16): the last 5 per-bot
    broadcasts, newest first — time (IST) + target + sent count.
    Entries recorded before v1.1.27 have no target and read as
    "All users". Empty state when the bot never broadcast."""
    history = bot.get("broadcast_history") or []
    if not history:
        return "📣 Pichle broadcasts: abhi koi nahi."
    lines = ["📣 Pichle broadcasts:"]
    for entry in reversed(history):
        lines.append(
            f"• {entry.get('time', '?')} — "
            f"{entry.get('target', 'All users')}: "
            f"{entry.get('sent', 0)} users")
    return "\n".join(lines)


def daily_ai_limit_label(bot: dict) -> str:
    """The current daily AI limit choice label (Off by default)."""
    return DAILY_AI_LIMIT_LABELS.get(bot.get("daily_ai_limit"), "Off")


def set_bot_ai_daily_limit(store: Store, bot: dict, limit) -> tuple:
    """Set a child bot's daily AI limit per user (0/10/25/50).
    0 = Off. Returns (ok, message). Takes effect immediately —
    the in-memory counts are keyed per day, so a change applies
    to the very next AI reply."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return False, "Ye limit nahi hai — Off, 10, 25 ya 50 chuno."
    if limit not in DAILY_AI_LIMIT_OPTIONS:
        return False, "Ye limit nahi hai — Off, 10, 25 ya 50 chuno."
    bot["daily_ai_limit"] = limit
    store.set_bot(bot)
    return True, (
        f"Daily AI limit set ho gayi ✅ ({DAILY_AI_LIMIT_LABELS[limit]})"
        if limit else "Daily AI limit band ho gayi ✅ (Off)"
    )


# Per-user per-day AI reply counts: {(bot_id, user_id, date IST):
# count}. MEMORY ONLY — never persisted to data.json, so a restart
# resets every count (like the cooldown timestamps).
_AI_DAILY_COUNTS = {}


def ai_daily_count(bot_id: str, user_id: int, now=None) -> int:
    """How many AI replies this user got from this bot today (IST).
    Reads the in-memory counts only — a bot with no counts reads 0."""
    key = (bot_id, int(user_id), today_ist_str(now))
    count = _AI_DAILY_COUNTS.get(key)
    return count if isinstance(count, int) else 0


def record_ai_reply(bot_id: str, user_id: int, now=None) -> None:
    """Count one AI reply for this user today (IST), in memory
    only. The caller sends the reply — this just ticks the count."""
    key = (bot_id, int(user_id), today_ist_str(now))
    _AI_DAILY_COUNTS[key] = _AI_DAILY_COUNTS.get(key, 0) + 1


def ai_replies_total(bot: dict) -> int:
    """Successful AI-chat replies served, all time (v1.1.23).
    A damaged stored value reads as 0 — never trusted blindly."""
    count = bot.get("ai_replies")
    return count if isinstance(count, int) else 0


def record_ai_reply_count(bot: dict) -> None:
    """Count one successful AI-chat reply (v1.1.23): the child bot
    actually sent it after a successful AI call. The caller saves
    the bot — this only ticks the counter, like record_bot_message
    ticks msg_count. A damaged stored value restarts at 1."""
    bot["ai_replies"] = ai_replies_total(bot) + 1


def ai_errors_total(bot: dict) -> int:
    """Failed AI-chat calls, all time (v1.1.25): only a child-bot
    AI call that actually errored and got the fallback reply
    counts — keywords, commands, AI-off fallback, no-key paths
    and successful AI replies never count. A damaged stored
    value reads as 0 — never trusted blindly."""
    count = bot.get("ai_errors")
    return count if isinstance(count, int) else 0


def record_ai_error_count(bot: dict) -> None:
    """Count one failed AI-chat call (v1.1.25): the child bot's AI
    call errored and the fallback reply was sent. The caller saves
    the bot — this only ticks the counter, like record_ai_reply_count
    ticks ai_replies. A damaged stored value restarts at 1."""
    bot["ai_errors"] = ai_errors_total(bot) + 1


def ai_success_rate_text(bot: dict) -> str:
    """The AI success rate (v1.1.29): ai_replies /
    (ai_replies + ai_errors) as a rounded percent. "—" when no AI
    call has been counted yet (both are 0). Pure — computed, no
    new stored field, so export/import round-trip is untouched."""
    replies = ai_replies_total(bot)
    errors = ai_errors_total(bot)
    total = replies + errors
    if total == 0:
        return "—"
    return f"{round(replies / total * 100)}%"


def most_active_user_text(bot: dict) -> str:
    """The bot's single most active user (v1.1.29): the top entry
    of bot["user_msgs"] by count; ties go to the earliest-added
    user (dict order — a strict > keeps the first max). The name
    comes from bot["users"] when known, else the user id. "—"
    when nobody has messaged yet. Pure — computed, no new stored
    field. (The Top users list below still sorts by count, then
    name — this one-line "sabse active" is the tie-by-first-seen
    winner instead.)"""
    msgs = bot.get("user_msgs") or {}
    if not isinstance(msgs, dict):
        return "—"
    best_uid = None
    best_n = 0
    for uid, n in msgs.items():
        if isinstance(uid, str) and isinstance(n, int) and n > best_n:
            best_uid, best_n = uid, n
    if best_uid is None:
        return "—"
    name = best_uid
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and str(u.get("id")) == best_uid:
            name = (u.get("name") or "").strip() or best_uid
            break
    return f"{name} ({best_n} msgs)"


def most_active_group_text(bot: dict) -> str:
    """The bot's single most active group (v1.1.43): the top entry
    of bot["per_group_msgs"] by count; ties go to the earliest-
    added group (dict order — a strict > keeps the first max),
    the same tie rule as most_active_user_text. Groups have no
    stored name, so the id is shown: "<id> (N msgs)". "—" when
    no group message has been counted yet. Pure — computed, no
    new stored field."""
    counts = bot.get("per_group_msgs") or {}
    if not isinstance(counts, dict):
        return "—"
    best_gid = None
    best_n = 0
    for gid, n in counts.items():
        if isinstance(gid, str) and isinstance(n, int) and n > best_n:
            best_gid, best_n = gid, n
    if best_gid is None:
        return "—"
    return f"{best_gid} ({best_n} msgs)"


def ai_daily_limit_reached(bot: dict, user_id: int, now=None) -> bool:
    """True when this user already used up today's AI replies on
    this bot. Off (0) or an unknown stored value never limits —
    existing behaviour. Keywords, custom commands, /start and
    /help never reach this check (only AI-chat replies do)."""
    limit = bot.get("daily_ai_limit")
    if limit not in DAILY_AI_LIMIT_OPTIONS or not limit:
        return False
    return ai_daily_count(bot.get("id"), user_id, now=now) >= limit


def remove_bot_user(store: Store, bot: dict, user_id: int) -> tuple:
    """Remove one user from a child bot (v1.1.16): the users list,
    the Top-users count (user_msgs) and blocked_ids (when present).
    Stats totals (msg_count etc.) are NOT changed. The bot owner
    can never be removed. Returns (ok, message)."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return False, "User nahi mila."
    if user_id == bot.get("owner_id"):
        return False, "Bot ke owner ko nahi hata sakte 🙂"
    users = bot.get("users", []) or []
    found = any(
        (u.get("id") if isinstance(u, dict) else u) == user_id
        for u in users)
    if not found:
        return False, "Ye user is bot me nahi hai."
    bot["users"] = [
        u for u in users
        if (u.get("id") if isinstance(u, dict) else u) != user_id
    ]
    msgs = bot.get("user_msgs") or {}
    if isinstance(msgs, dict):
        msgs.pop(str(user_id), None)
    # (v1.1.43) The removed user's owner note goes too — the note
    # belongs to the user, and a removed user has no detail screen
    # to show it on.
    notes = bot.get("user_notes") or {}
    if isinstance(notes, dict):
        notes.pop(str(user_id), None)
    blocked = bot.get("blocked_ids") or []
    if user_id in blocked:
        bot["blocked_ids"] = [u for u in blocked if u != user_id]
    store.set_bot(bot)
    return True, f"User hata diya ✅ (`{user_id}`)"


# --------------------------------------------------------------------------
# v1.1.11 — per-bot AI reply length, AI in groups, usage summary,
# per-bot DM to one user. Pure helpers (no network) except the one
# async sender, which is best-effort like the v1.1.9 new-user alert.
# None of these touch AI keys.
# --------------------------------------------------------------------------

def bot_ai_max_tokens(bot: dict) -> int:
    """max_tokens for this bot's child AI calls (v1.1.11): 150/400/800.
    Anything else (incl. a pre-v1.1.11 bot with no field) reads as the
    Medium default 400 — never trusted blindly."""
    tokens = bot.get("ai_max_tokens")
    return tokens if tokens in (150, 400, 800) else 400


def ai_length_label(bot: dict) -> str:
    """The current AI Length choice label (Short/Medium/Long)."""
    tokens = bot_ai_max_tokens(bot)
    for key, value in AI_LENGTH_OPTIONS.items():
        if value == tokens:
            return AI_LENGTH_LABELS[key]
    return "Medium"


def set_bot_ai_length(store: Store, bot: dict, key: str) -> tuple:
    """Set a child bot's AI reply length (short/medium/long).
    Returns (ok, message)."""
    key = (key or "").strip().lower()
    if key not in AI_LENGTH_OPTIONS:
        return False, "Ye length nahi hai — Short, Medium ya Long chuno."
    bot["ai_max_tokens"] = AI_LENGTH_OPTIONS[key]
    store.set_bot(bot)
    return True, (
        f"AI length set ho gayi ✅ ({AI_LENGTH_LABELS[key]})"
    )


def is_ai_in_groups_enabled(bot: dict) -> bool:
    """True unless the owner switched AI in groups OFF for this bot.
    Bots created before v1.1.11 have no field — they read as ON
    (existing behaviour: groups got AI replies)."""
    return bot.get("ai_in_groups", True) is not False


def set_ai_in_groups(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's AI chat in groups on/off and save. OFF
    only skips AI chat in group chats — keywords, commands and DM
    AI chat keep working (route_child_message)."""
    bot["ai_in_groups"] = bool(on)
    store.set_bot(bot)


# --------------------------------------------------------------------------
# v1.1.12 — per-bot quiet hours, keyword multi-reply, per-bot owner
# note, Owner Panel Top bots. Pure helpers (no network) so they are
# easy to test. None of these touch AI keys.
# --------------------------------------------------------------------------

def quiet_hours_label(bot: dict) -> str:
    """The current quiet-hours choice label (Off by default)."""
    return QUIET_HOURS_OPTIONS.get(bot.get("quiet_hours"), "Off")


def is_quiet_hours_active(bot: dict, now=None) -> bool:
    """True when the bot is inside its quiet-hours window (IST).
    `now` may be a datetime (any tz, read as IST), an epoch float, or
    None (= now, IST). "off" (and any unknown value) is never quiet.
    Windows cross midnight: 22-08 = hour >= 22 or hour < 8."""
    key = bot.get("quiet_hours") or "off"
    if key == "off":
        return False
    if key == "22-08":
        start, end = 22, 8
    elif key == "23-07":
        start, end = 23, 7
    else:
        return False
    if now is None:
        hour = datetime.now(IST).hour
    elif isinstance(now, datetime):
        hour = now.astimezone(IST).hour
    else:
        hour = datetime.fromtimestamp(now, IST).hour
    if start > end:
        return hour >= start or hour < end
    return start <= hour < end


def set_bot_quiet_hours(store: Store, bot: dict, key: str) -> tuple:
    """Set a child bot's quiet hours (off / 22-08 / 23-07).
    Returns (ok, message)."""
    key = (key or "").strip()
    if key not in QUIET_HOURS_OPTIONS:
        return False, "Ye quiet hours nahi hai — Off, 22:00–08:00 ya 23:00–07:00 chuno."
    bot["quiet_hours"] = key
    store.set_bot(bot)
    return True, (
        f"Quiet hours set ho gaye ✅ ({QUIET_HOURS_OPTIONS[key]})"
        if key != "off" else "Quiet hours band ho gaye ✅ (Off)"
    )


# --------------------------------------------------------------------------
# v1.1.53 — per-bot Night mode (23:00–07:00 IST). Pure helpers (no
# network) — same shape as the daily-summary toggle (v1.1.52):
# a bool flag on the bot, a getter, a setter, and an "active
# right now" check the router + child _route both use. No AI
# keys are involved anywhere here.
# --------------------------------------------------------------------------

def is_night_mode(bot: dict) -> bool:
    """True when Night mode is switched ON for this bot (v1.1.53).
    A missing or non-bool value reads as False (OFF) — pre-v1.1.53
    bots keep exactly their old behaviour (always replies)."""
    return bot.get("night_mode") is True


def set_night_mode(store: Store, bot: dict, on: bool) -> None:
    """Switch Night mode ON/OFF for one bot (v1.1.53)."""
    bot["night_mode"] = bool(on)
    store.set_bot(bot)


def is_night_mode_active(bot: dict, now=None) -> bool:
    """True when Night mode is ON *and* the clock is inside the
    night window 23:00–07:00 IST (v1.1.53). `now` may be a
    datetime (any tz, read as IST), an epoch float (the router's
    `now`), or None (= now, IST). The window crosses midnight:
    hour >= 23 or hour < 7."""
    if not is_night_mode(bot):
        return False
    if now is None:
        hour = datetime.now(IST).hour
    elif isinstance(now, datetime):
        hour = now.astimezone(IST).hour
    elif isinstance(now, (int, float)):
        hour = datetime.fromtimestamp(now, IST).hour
    else:
        return False
    return hour >= 23 or hour < 7


def fill_name_placeholder(text: str, name: str = "") -> str:
    """Replace the {name} placeholder in a reply with the sender's
    first name (v1.1.26). An empty/blank name reads as "dost", so a
    reply never shows a bare "{name}". Replies without {name} come
    back exactly as-is, and unknown placeholders (like {xyz}) are
    left untouched — only {name} is ever replaced."""
    display = (name or "").strip() or "dost"
    return (text or "").replace("{name}", display)


def fill_placeholders(text: str, name: str = "", now=None) -> str:
    """Replace the placeholders in a reply with live values
    (v1.1.27) — THE one shared helper for keyword replies, the
    welcome text and the group-welcome text, so all three behave
    the same: {name} = the sender's first name ("dost" when
    empty), {date} = today's IST date ("09 Dec 2026"), {time} =
    the current IST time ("02:51 PM"). `now` may be a datetime
    (naive = UTC), an epoch float, or None (= now, IST) — the same
    conventions as record_last_msg. Unknown placeholders (like
    {xyz}) are left untouched, and text without any placeholder
    comes back exactly as-is."""
    display = (name or "").strip() or "dost"
    if now is None:
        dt = datetime.now(IST)
    elif isinstance(now, datetime):
        dt = now if now.tzinfo is not None \
            else now.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(IST)
    else:
        dt = datetime.fromtimestamp(now, IST)
    out = (text or "").replace("{name}", display)
    out = out.replace("{date}", dt.strftime("%d %b %Y"))
    out = out.replace("{time}", dt.strftime("%I:%M %p"))
    return out


def pick_keyword_reply(reply: str) -> str:
    """Pick one reply from a keyword reply string. Up to 3
    alternatives separated by " // " — one is chosen at random per
    match. A plain reply (no separator) comes back exactly as-is;
    empty alternatives are ignored."""
    parts = [p.strip() for p in (reply or "").split(" // ")]
    parts = [p for p in parts if p]
    if not parts:
        return reply or ""
    return random.choice(parts)


def set_bot_owner_note(store: Store, bot: dict, text: str) -> tuple:
    """Save a short free-text note for a bot (max MAX_OWNER_NOTE_LEN
    chars). Empty text clears the note. Returns (ok, message)."""
    text = (text or "").strip()
    if len(text) > MAX_OWNER_NOTE_LEN:
        return False, (
            f"Note bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_OWNER_NOTE_LEN} chars."
        )
    bot["owner_note"] = text
    store.set_bot(bot)
    if not text:
        return True, "Note clear kar diya ✅"
    return True, "Note save ho gaya ✅"


def top_bots_text(store: Store) -> str:
    """Owner Panel Top bots (v1.1.12): the top 5 child bots by
    msg_count — name, messages, users. Ties break by name, so the
    order is deterministic."""
    bots = list(store.data.get("bots", {}).values())
    ranked = sorted(
        bots,
        key=lambda b: (-(b.get("msg_count", 0) or 0),
                       (b.get("name") or "")),
    )[:5]
    lines = ["🏆 **Top bots**\n"]
    if not ranked:
        lines.append("Abhi koi bot nahi hai.")
        return "\n".join(lines)
    for i, b in enumerate(ranked, 1):
        lines.append(
            f"{i}. {b.get('name')} (@{b.get('username')})\n"
            f"   Messages: {b.get('msg_count', 0)} | "
            f"Users: {len(b.get('users', []))}")
    return "\n".join(lines)


def _msg_is_group(msg) -> bool:
    """True when a child-bot message came from a group/supergroup
    (v1.1.11). Works with a real Pyrogram ChatType enum and with a
    plain "group"/"supergroup" string; a message with no chat info
    (tests, old fakes) reads as a DM, never a group."""
    ctype = getattr(getattr(msg, "chat", None), "type", None)
    if ctype is None:
        return False
    name = getattr(ctype, "name", None) or str(ctype)
    return name.strip().lower() in ("group", "supergroup")


def usage_summary_text(store: Store) -> str:
    """Owner Panel usage summary (v1.1.11): totals across ALL child
    bots — bots, users (sum of per-bot user lists), messages,
    feedbacks, and owner broadcasts recorded (broadcast_history)."""
    bots = list(store.data.get("bots", {}).values())
    total_users = sum(len(b.get("users", []) or []) for b in bots)
    total_msgs = sum(b.get("msg_count", 0) or 0 for b in bots)
    total_fb = sum(
        b.get("feedback_count", 0)
        if isinstance(b.get("feedback_count"), int) else 0
        for b in bots)
    total_bc = len(store.data.get("broadcast_history", []) or [])
    return (
        "📊 **Usage summary**\n\n"
        f"Total bots: {len(bots)}\n"
        f"Total users: {total_users}\n"
        f"Total messages: {total_msgs}\n"
        f"Total feedbacks: {total_fb}\n"
        f"Broadcasts sent: {total_bc}"
    )


def storage_info_text(store: Store) -> str:
    """Owner Panel storage info (v1.1.39): read-only — the data.json
    file size, total child bots, total known users across bots and
    total schedules across bots. The file size uses os.path.getsize
    with a missing-file guard: a store that was never saved yet
    (or whose file was deleted) shows "—" instead of crashing.
    Pure read — nothing is written or changed."""
    try:
        size_kb = os.path.getsize(store.path) / 1024
        size_text = f"{size_kb:.1f} KB"
    except OSError:
        size_text = "—"
    bots = list(store.data.get("bots", {}).values())
    total_users = sum(len(b.get("users", []) or []) for b in bots)
    total_scheds = sum(
        len(b.get("schedules", []) or []) for b in bots)
    return (
        "💾 **Storage info**\n\n"
        f"Data file: {size_text}\n"
        f"Total bots: {len(bots)}\n"
        f"Total users: {total_users}\n"
        f"Total schedules: {total_scheds}"
    )


async def maybe_send_user_message(client, bot: dict, user_id: int,
                                  text: str) -> tuple:
    """Send ONE DM from a child bot to one of its users (v1.1.11) —
    the dedicated send for My Bots -> Users -> user -> Message bhejo,
    NOT the broadcast path. Returns (True, "") on success or
    (False, reason) — the real send error, trimmed. Refuses the
    bot's own owner and blocked users, and never raises."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return False, "user id galat hai"
    if user_id == bot.get("owner_id"):
        return False, "owner ko is tarah message nahi bhej sakte 🙂"
    if is_bot_user_blocked(bot, user_id):
        return False, "ye user blocked hai"
    if client is None:
        return False, "bot abhi start nahi hai — pehle bot On karo"
    try:
        await client.send_message(user_id, text)
        return True, ""
    except Exception as exc:
        return False, (str(exc) or type(exc).__name__)[:100]


async def send_welcome_preview(client, bot: dict) -> tuple:
    """Send this bot's current welcome message to its OWNER, from
    the child bot itself (v1.1.40 — "Welcome preview bhejo" on the
    bot detail screen). The owner sees exactly what a new user
    sees on /start. Returns (True, "") on success or (False,
    reason) — the real send error, trimmed. NOTE: this does NOT
    go through maybe_send_user_message (v1.1.11) — that helper
    refuses the owner by design, and the preview's whole point is
    sending TO the owner. It uses the schedule loop's direct
    child-client DM send to the owner id instead (the same path
    the "Sirf owner" schedule target uses, v1.1.33) — the child
    bot's own client, never the master bot. A blocked owner
    (the owner blocked the child bot) reads as a polite
    "blocked hai" reason; an empty welcome is refused before
    any send, so nothing is ever sent silently. Never raises."""
    text = (bot.get("welcome") or "").strip()
    if not text:
        return False, "Welcome text khaali hai — pehle Welcome set karo 🙂"
    owner_id = bot.get("owner_id")
    try:
        owner_id = int(owner_id)
    except (TypeError, ValueError):
        return False, "owner nahi mila"
    if client is None:
        return False, "bot abhi start nahi hai — pehle bot On karo"
    try:
        await client.send_message(owner_id, text)
        return True, ""
    except Exception as exc:
        err = (str(exc) or type(exc).__name__)[:100]
        if "block" in err.lower():
            return False, ("Bot blocked hai — aapne is bot ko block "
                           "kar rakha hai 🙂")
        return False, err


def set_bot_ai_system_prompt(store: Store, bot: dict,
                             text: str) -> tuple:
    """Set a child bot's custom AI system prompt (v1.1.17, max
    MAX_AI_SYSTEM_PROMPT_LEN chars). Empty text resets to the
    built-in default prompt. Returns (ok, message). Only the prompt
    text changes — the key path (per-bot keys only) is untouched,
    and the master's own AI calls never read this field."""
    text = (text or "").strip()
    if not text:
        bot["ai_system_prompt"] = None
        store.set_bot(bot)
        return True, "AI prompt reset ho gaya ✅ (default prompt wapas)"
    if len(text) > MAX_AI_SYSTEM_PROMPT_LEN:
        return False, (
            f"AI prompt bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_AI_SYSTEM_PROMPT_LEN} chars."
        )
    bot["ai_system_prompt"] = text
    store.set_bot(bot)
    return True, "AI prompt set ho gaya ✅"


def bot_ai_system_prompt_state(bot: dict) -> str:
    """'Custom ✅' when a per-bot AI system prompt is set, else
    'Default' (the built-in prompt)."""
    return ("Custom ✅"
            if (bot.get("ai_system_prompt") or "").strip()
            else "Default")


def child_ai_system_prompt(bot: dict) -> str:
    """A child bot's full system prompt: its own ai_prompt plus the
    per-bot language instruction (v1.1.7) and tone instruction
    (v1.1.13). (v1.1.17) A custom per-bot ai_system_prompt replaces
    the built-in default as the base — the tone and language
    instructions are still appended. (v1.1.39) The short-reply
    instruction joins them when the bot's ai_short toggle is ON.
    Empty = exactly as before. This is the ONE place the child AI
    prompt is built — _child_ai_reply is its only caller, so the
    short-reply instruction reaches every child AI call."""
    custom = (bot.get("ai_system_prompt") or "").strip()
    prompt = custom or (bot.get("ai_prompt") or "").strip()
    parts = [prompt]
    for instr in (ai_lang_instruction(bot), ai_tone_instruction(bot),
                  ai_short_instruction(bot)):
        if instr:
            parts.append(instr)
    return "\n".join(parts).strip()


async def send_bot_broadcast(client, bot: dict, body: str,
                             recipients=None) -> int:
    """Send one message to a child bot's users (v1.1.6 list).
    recipients=None sends to every known user; pass a list (e.g.
    bot_active_user_ids) to target a subset (v1.1.17). Failures
    are skipped silently and the sent count is returned. Pure send
    loop — the caller logs it."""
    if recipients is None:
        recipients = bot_user_ids(bot)
    sent = 0
    for uid in recipients:
        try:
            await client.send_message(uid, body)
            sent += 1
        except Exception:
            continue
    return sent


def dm_msgs_total(bot: dict) -> int:
    """Messages this bot got in DMs, all time (v1.1.26). A damaged
    stored value reads as 0 — never trusted blindly."""
    count = bot.get("dm_msgs")
    return count if isinstance(count, int) else 0


def group_msgs_total(bot: dict) -> int:
    """Messages this bot got in groups, all time (v1.1.26). A
    damaged stored value reads as 0 — never trusted blindly."""
    count = bot.get("group_msgs")
    return count if isinstance(count, int) else 0


def record_group_chat_msg(bot: dict, chat_id: int) -> None:
    """Tick one counted GROUP message for its chat id (v1.1.43):
    bot["per_group_msgs"] is {"<chat_id>": count} — the "Sabse
    active group" stat. Only negative int ids count (real group
    chats); anything else is ignored. Pure — the caller saves
    the bot."""
    if not isinstance(chat_id, int) or chat_id >= 0:
        return
    counts = bot.get("per_group_msgs")
    if not isinstance(counts, dict):
        counts = bot["per_group_msgs"] = {}
    key = str(chat_id)
    n = counts.get(key)
    counts[key] = (n + 1) if isinstance(n, int) else 1


def record_bot_message(bot: dict, text: str, now=None,
                       user_id: int = None, is_group: bool = False,
                       chat_id: int = None) -> None:
    """Count one incoming message for a child bot: every message bumps
    msg_count; a message starting with '/' also bumps cmd_count
    (commands served). (v1.1.9) The exact command is also counted in
    bot["cmd_counts"] ({"command": n}) — /start, /help, /about and
    custom commands all count, with any @botname mention stripped.
    (v1.1.10) /feedback is a message, not a counted command — it bumps
    msg_count only, never cmd_count/cmd_counts. (v1.1.18) /id is the
    same — a message, never a counted command. (v1.1.33) /time is
    the same too. Every message also
    rolls bot["daily_msgs"] forward (count for today, IST).
    (v1.1.15) When user_id is given, the message is also counted in
    bot["user_msgs"] (the Top users leaderboard) — at this same
    point, so quiet-hours / banned-word / blocked messages (which
    return before this call) never count anywhere.
    (v1.1.16) Every message also rolls bot["weekly_msgs"] forward
    (count for this week, IST, Monday–Sunday).
    (v1.1.17) Every message also ticks bot["hour_counts"] (its IST
    hour bucket) — the "Sabse active hour" AND "Peak hour" stats.
    (v1.1.28) The v1.1.27 second bucket list hour_msgs was merged
    into hour_counts — one tick now feeds both lines. Same point,
    so quiet-hours / banned-word / blocked messages never count.
    (v1.1.30) Every message also ticks bot["weekday_msgs"] (its IST
    weekday bucket) — the "Sabse busy din" stat. Same point, so
    quiet-hours / banned-word / blocked messages never count.
    (v1.1.19) Every message also stamps bot["last_msg_at"] (IST) —
    the "Aakhri message" stat. Same point, so quiet-hours /
    banned-word / blocked messages never stamp it.
    (v1.1.24) Every message also rolls bot["monthly_msgs"] forward
    (count for this month, IST). Same point, so quiet-hours /
    banned-word / blocked messages never count.
    (v1.1.26) Every message also ticks bot["dm_msgs"] (DM) or
    bot["group_msgs"] (group) — the DM vs group split. Same point,
    so quiet-hours / banned-word / blocked messages never count.
    (v1.1.37) Every message also ticks bot["daily_user_msgs"]
    (today's per-user counts) at this same point — so the "Aaj
    ka sabse active user" stat never counts a message that was
    ignored for every other stat either.
    (v1.1.43) A GROUP message also ticks bot["per_group_msgs"]
    for its chat id (chat_id param) — the "Sabse active group"
    stat. Same point, so quiet-hours / banned-word / blocked /
    private-mode group messages never count.
    Pure counter — the caller saves the bot."""
    bot["msg_count"] = bot.get("msg_count", 0) + 1
    if is_group:
        bot["group_msgs"] = group_msgs_total(bot) + 1
        # (v1.1.43) Per-group counts, same point — only when the
        # chat id is known (a real group chat id).
        if chat_id is not None:
            record_group_chat_msg(bot, chat_id)
    else:
        bot["dm_msgs"] = dm_msgs_total(bot) + 1
    record_daily_msg(bot, now=now)
    record_weekly_msg(bot, now=now)
    record_hour_msg(bot, now=now)
    record_weekday_msg(bot, now=now)
    record_last_msg(bot, now=now)
    # (v1.1.24) Every message also rolls bot["monthly_msgs"]
    # forward (count for this month, IST). Same point, so
    # quiet-hours / banned-word / blocked messages never count.
    record_monthly_msg(bot, now=now)
    # (v1.1.20) Every message also rolls bot["msg_history"]
    # forward (count for today, IST, last 7 dates kept). Same
    # point, so quiet-hours / banned-word / blocked messages
    # never count.
    record_msg_history(bot, now=now)
    if user_id is not None:
        record_user_msg(bot, user_id)
        # (v1.1.37) Today's per-user counts, same point.
        record_daily_user_msg(bot, user_id, now=now)
    stripped = (text or "").strip()
    if stripped.startswith("/"):
        cmd = stripped.split()[0].split("@")[0].lower()
        if cmd == "/feedback":
            return
        # (v1.1.18) /id is a message, not a counted command — it bumps
        # msg_count only, never cmd_count/cmd_counts, like /feedback.
        if cmd == "/id":
            return
        # (v1.1.33) /time is the same kind of utility as /id — a
        # message, not a counted command.
        if cmd == "/time":
            return
        # (v1.1.45) /remind + /reminders are the same kind of
        # utility — a message, never a counted command.
        if cmd in ("/remind", "/reminders"):
            return
        # (v1.1.47) /stats + /report are the same kind of
        # utility — a message, never a counted command (the
        # cycle-38 log gap: /stats used to count).
        if cmd in ("/stats", "/report"):
            return
        # (v1.1.52) /8ball + /dice are the same kind of utility —
        # a message, never a counted command. /8ball is one random
        # fixed answer; /dice is a real dice animation (or the
        # Game Bot's rotating faces) — neither is a served
        # command, so cmd_count / cmd_counts / daily_cmds never
        # tick for them.
        # (v1.1.53) /trivia is the same kind of utility — a
        # rotating Q+A, never a counted command.
        # (v1.1.54) /slots, /couple, /whois and /calc are the same
        # kind of utility — a message, never a counted command.
        # (v1.1.55) /giveaway, /draw, /streak and /suggest are
        # the same kind of utility — a message, never a counted
        # command.
        if cmd in ("/8ball", "/dice", "/trivia",
                   "/slots", "/couple", "/whois", "/calc",
                   "/giveaway", "/draw", "/streak", "/suggest"):
            return
        bot["cmd_count"] = bot.get("cmd_count", 0) + 1
        counts = bot.setdefault("cmd_counts", {})
        if isinstance(counts, dict):
            counts[cmd] = counts.get(cmd, 0) + 1
        # (v1.1.50) Count today's commands too — the "Aaj ke
        # commands" stat, same point as cmd_count above, so it
        # can never disagree with it. Utilities (/id, /time, ...)
        # return above and never reach here, like cmd_count.
        record_daily_cmd(bot, now=now)


def record_last_msg(bot: dict, now=None) -> None:
    """Stamp the IST time of this counted message (v1.1.19):
    bot["last_msg_at"] is an ISO datetime string in IST. `now` may
    be a datetime (naive = UTC), an epoch float, or None (= now,
    IST) — the same conventions as record_hour_msg. Pure — the
    caller saves the bot."""
    if now is None:
        dt = datetime.now(IST)
    elif isinstance(now, datetime):
        dt = now if now.tzinfo is not None \
            else now.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(IST)
    else:
        dt = datetime.fromtimestamp(now, IST)
    bot["last_msg_at"] = dt.isoformat()


def last_msg_text(bot: dict) -> str:
    """The bot's last counted message as "HH:MM, DD Mon" (IST), or
    "—" when no message has been counted yet. A damaged stored
    value reads as "—", never crashes."""
    raw = bot.get("last_msg_at")
    if not isinstance(raw, str) or not raw.strip():
        return "—"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%H:%M, %d %b")


def top_commands(bot: dict, limit: int = MAX_TOP_COMMANDS_SHOWN) -> list:
    """The bot's most-used commands (v1.1.9): [(command, count)] sorted
    by count desc, then command asc (so ties are deterministic).
    Bots created before v1.1.9 have no cmd_counts — they read as []."""
    counts = bot.get("cmd_counts") or {}
    if not isinstance(counts, dict):
        return []
    ranked = sorted(
        ((cmd, n) for cmd, n in counts.items()
         if isinstance(cmd, str) and isinstance(n, int)),
        key=lambda item: (-item[1], item[0]),
    )
    return ranked[:limit]


# (v1.1.49) Commands that are never a "custom command" for the
# popular-command stat — they are built-ins, even when a template
# also stores /start / /help / /about in bot["commands"]. Every
# other built-in (/id, /afk, /pin, /report, /stats, ...) returns
# from route_child_message before the commands lookup, so it can
# never reach record_command_use at all — these three are the
# only built-ins that CAN appear in bot["commands"].
BUILTIN_COMMANDS = ("/start", "/help", "/about")


def record_command_use(bot: dict, cmd: str) -> None:
    """Count one firing of a CUSTOM command (v1.1.49) in
    bot["command_uses"] {"/cmd": count}. Only a command defined
    in bot["commands"] counts — and never a built-in, never an
    unknown command. Owner-added custom commands live in
    bot["custom_commands"], NOT bot["commands"], so they are not
    counted either (the brief defines custom as "defined in
    bot['commands']"). Pure — the caller saves the bot (the
    child _route saves after routing, like keyword hits)."""
    cmd = (cmd or "").strip().lower()
    if not cmd or cmd in BUILTIN_COMMANDS:
        return
    commands = bot.get("commands") or {}
    if not isinstance(commands, dict) or cmd not in commands:
        return
    uses = bot.get("command_uses")
    if not isinstance(uses, dict):
        uses = bot["command_uses"] = {}
    n = uses.get(cmd)
    uses[cmd] = (n + 1) if isinstance(n, int) else 1


def top_command_use(bot: dict):
    """The bot's most-used custom command (v1.1.49): (command,
    count), most fires first, ties go to the alphabetically
    first command (same deterministic order as top_commands).
    None when no custom command has fired yet — old bots read
    as None too."""
    uses = bot.get("command_uses") or {}
    if not isinstance(uses, dict):
        return None
    ranked = sorted(
        ((cmd, n) for cmd, n in uses.items()
         if isinstance(cmd, str) and isinstance(n, int) and n > 0),
        key=lambda item: (-item[1], item[0]),
    )
    return ranked[0] if ranked else None


def top_command_use_text(bot: dict) -> str:
    """The most-used custom command as "/cmd (×N)" for the Stats
    screen, the child /stats and the stats export (v1.1.49) —
    "—" when no custom command has fired yet."""
    top = top_command_use(bot)
    return f"{top[0]} (×{top[1]})" if top else "—"


def bot_detail_stats_text(bot: dict) -> str:
    """Per-bot stats for My Bots → Stats (v1.1.5): messages served,
    commands served, started-at in IST, ON/OFF. Bots created before
    v1.1.5 have no cmd_count — it reads as 0. (v1.1.9) The top 5 most
    used commands are listed too, from bot["cmd_counts"]."""
    from datetime import timedelta
    ist = timezone(timedelta(hours=5, minutes=30))
    started = "?"
    try:
        created = datetime.fromisoformat(
            bot.get("created_at", "")).astimezone(ist)
        started = created.strftime("%d %b %Y, %I:%M %p IST")
    except Exception:
        pass
    # (v1.1.17) The busiest hour line appears only once a message
    # has been counted — a fresh bot shows no line at all.
    bh = busiest_hour(bot)
    busiest_line = (
        f"Sabse active hour: {bh:02d}:00–{bh:02d}:59\n"
        if bh is not None else "")
    # (v1.1.27) The peak hour line (with its message count) appears
    # only once a message has been counted — same rule as above.
    # (v1.1.28) It now reads hour_counts, merged with busiest_hour.
    peak = peak_hour_text(bot)
    peak_line = f"{peak}\n" if peak else ""
    # (v1.1.41) The quietest hour line — always shown, "—" when no
    # message has been counted yet (same "—" style as "Sabse busy
    # din" below). It reads the same hour_counts as the two lines
    # above, but it is the OPPOSITE end: the lowest count above
    # zero, not the highest.
    quiet_hour_line = f"Sabse shaant hour: {quietest_hour_text(bot)}\n"
    # (v1.1.30) The busiest weekday line — always shown, "—" when
    # no message has been counted yet (same "—" style as the AI
    # success / most-active-user lines below).
    busy_day_line = f"Sabse busy din: {busiest_weekday_text(bot)}\n"
    # (v1.1.20) The last-7-days list appears only once a message
    # has been counted — a fresh bot shows no lines at all.
    hist = msg_history_lines(bot)
    history_block = (
        "Pichle 7 din:\n"
        + "\n".join(f"{d}: {n} msgs" for d, n in hist) + "\n"
        if hist else "")
    text = (
        f"📊 **{bot.get('name')} — Stats**\n\n"
        f"Messages served: {bot.get('msg_count', 0)}\n"
        f"DM: {dm_msgs_total(bot)} • Group: {group_msgs_total(bot)}\n"
        f"Aaj: {daily_msgs_today(bot)} msgs\n"
        f"Kal: {daily_msgs_yesterday(bot)} msgs\n"
        f"Is hafte: {weekly_msgs_count(bot)} msgs\n"
        # (v1.1.33) Rolling last-7-days total from msg_history —
        # different from "Is hafte" (Mon–Sun calendar week).
        f"Pichle 7 din (total): {msgs_last_7d_total(bot)} msgs\n"
        # (v1.1.24) Messages this month + last month (IST).
        f"Is mahine: {monthly_msgs_count(bot)} msgs\n"
        f"Pichle mahine: {prev_month_msgs(bot)} msgs\n"
        # (v1.1.42) Messages this calendar year (IST) — the two
        # stored months (this + last) when they fall in this year.
        f"Is saal: {yearly_msgs_count(bot)} msgs\n"
        f"Aaj naye users: {daily_new_users_today(bot)}\n"
        # (v1.1.52) New users this week (Mon–Sun, IST) — the
        # weekly_new_users counter, same value as the stats
        # export. It replaces the v1.1.31 rolling-7-day sum here:
        # "Is hafte" elsewhere (weekly_msgs) is the calendar
        # week too, so the line can never disagree with it.
        f"Is hafte naye users: {weekly_new_users_today(bot)}\n"
        # (v1.1.45) New groups this week — groups first seen in
        # the last 7 days, same value as the stats export.
        f"Is hafte naye groups: {new_groups_week_total(bot)}\n"
        # (v1.1.53) Blocks this week (Mon–Sun, IST) — the
        # weekly_blocks counter, same value as the stats export
        # and the child /stats. Only a successful /block counts
        # (refused blocks never tick it).
        f"Is hafte ke blocks: {weekly_blocks_today(bot)}\n"
        # (v1.1.42) New users this month — the current month's
        # count from monthly_new_users, same value as the export.
        f"Is mahine naye users: {monthly_new_users_count(bot)}\n"
        f"Aakhri message: {last_msg_text(bot)}\n"
        f"{history_block}"
        f"Aust: {avg_msgs_per_day_text(bot)} (pichle 7 din)\n"
        f"Sabse zyada: {best_msg_day_text(bot)}\n"
        # (v1.1.35) Quietest day — same value as the stats export.
        f"Sabse shaant din: {quietest_msg_day_text(bot)}\n"
        # (v1.1.36) Lagatar active din — consecutive active days
        # from msg_history, same value as the stats export.
        f"Lagatar active din: {active_streak_text(bot)}\n"
        # (v1.1.38) Pehla active din — the earliest day in the
        # same history, same value as the stats export.
        f"Pehla active din: {first_active_day_text(bot)}\n"
        # (v1.1.40) Sabse busy mahina — this month vs last month
        # (monthly_msgs / prev_month_msgs), same value as the
        # stats export. NOT the best day (that is "Sabse zyada").
        f"Sabse busy mahina: {busiest_msg_month_text(bot)}\n"
        f"Active users (7 din): {active_users_7d_count(bot)}\n"
        f"{busiest_line}"
        f"{peak_line}"
        f"{quiet_hour_line}"
        f"{busy_day_line}"
        f"Commands served: {bot.get('cmd_count', 0)}\n"
        f"AI replies: {ai_replies_total(bot)}\n"
        # (v1.1.48) AI replies today (IST) — the same value as the
        # stats export and the child /stats, counted only when a
        # child AI-chat reply is actually sent.
        f"Aaj AI replies: {daily_ai_replies_today(bot)}\n"
        f"AI errors: {ai_errors_total(bot)}\n"
        # (v1.1.29) AI success rate + most active user — computed,
        # "—" when there is nothing to count yet.
        f"AI success: {ai_success_rate_text(bot)}\n"
        f"Sabse active user: {most_active_user_text(bot)}\n"
        # (v1.1.43) Sabse active group — same value as the stats
        # export file, "—" when no group message counted yet.
        f"Sabse active group: {most_active_group_text(bot)}\n"
        # (v1.1.37) Today's most active user — same value as the
        # stats export file, "—" when nobody messaged today.
        f"Aaj ka sabse active user: {daily_top_user_text(bot)}\n"
        # (v1.1.24) Most-hit keyword, "—" when nothing fired yet.
        f"Top keyword: {top_keyword_text(bot)}\n"
        # (v1.1.49) Most-used custom command — same value as the
        # child /stats and the stats export, "—" when no custom
        # command has fired yet.
        f"Sabse popular command: {top_command_use_text(bot)}\n"
        # (v1.1.50) Commands served today (IST) — the same value
        # as the child /stats and the stats export.
        f"Aaj ke commands: {daily_cmds_today(bot)}\n"
        # (v1.1.51) Commands served in the last 7 days incl. today
        # (IST) — the same value as the child /stats and the stats
        # export (weekly_cmds, from cmd_history).
        f"Is hafte ke commands: {weekly_cmds(bot)}\n"
        # (v1.1.32) Total keyword replies — the sum of every
        # keyword's hits, same value as the stats export file.
        f"Keyword replies: {keyword_replies_total(bot)}\n"
        f"Feedback: {bot.get('feedback_count', 0) if isinstance(bot.get('feedback_count'), int) else 0}\n"
        f"Users: {len(bot.get('users', []))}\n"
        f"Started: {started}\n"
        f"Status: {'🟢 ON' if bot.get('on') else '🔴 OFF'}\n"
        f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}"
    )
    top = top_commands(bot)
    if top:
        text += "\n\nTop commands:\n" + "\n".join(
            f"• {cmd} — {n}" for cmd, n in top)
    else:
        text += "\n\nTop commands: abhi koi nahi"
    # (v1.1.15) Top users — top 5 by per-user message count, name
    # from the user list when known, else the id.
    top_u = top_users(bot)
    if top_u:
        text += "\n\nTop users:\n" + "\n".join(
            f"• {name} — {n}" for name, n in top_u)
    else:
        text += "\n\nTop users: abhi koi nahi"
    return text


def add_bot_keyword(store: Store, bot: dict, keyword: str,
                    reply: str) -> tuple:
    """Add a keyword → reply pair (v1.1.5). Max MAX_KEYWORDS_PER_BOT
    per bot, keyword ≤ MAX_KEYWORD_LEN, reply ≤ MAX_KEYWORD_REPLY_LEN.
    Matching is case-insensitive (route_child_message lowercases),
    so a duplicate in another case is rejected. Returns (ok, message)."""
    keyword = (keyword or "").strip()
    reply = (reply or "").strip()
    if not keyword:
        return False, "Keyword khaali hai."
    if len(keyword) > MAX_KEYWORD_LEN:
        return False, (
            f"Keyword bahut lamba hai ({len(keyword)} chars) — "
            f"max {MAX_KEYWORD_LEN} chars."
        )
    if not reply:
        return False, "Reply khaali hai."
    if len(reply) > MAX_KEYWORD_REPLY_LEN:
        return False, (
            f"Reply bahut lamba hai ({len(reply)} chars) — "
            f"max {MAX_KEYWORD_REPLY_LEN} chars."
        )
    kws = bot.setdefault("keywords", {})
    if keyword.lower() in {k.lower() for k in kws}:
        return False, f"'{keyword}' pehle se hai — pehle delete karo."
    if len(kws) >= MAX_KEYWORDS_PER_BOT:
        return False, (
            f"Max {MAX_KEYWORDS_PER_BOT} keywords allowed — "
            "pehle koi delete karo."
        )
    kws[keyword] = reply
    store.set_bot(bot)
    return True, f"Keyword '{keyword}' add ho gaya ✅"


def delete_bot_keyword(store: Store, bot: dict, keyword: str) -> bool:
    """Delete one keyword (case-insensitive match). Its hit count
    goes with it (v1.1.20) — a deleted keyword leaves no stale
    count behind. Returns False when the keyword is not on this
    bot."""
    kws = bot.get("keywords") or {}
    for key in list(kws):
        if key.lower() == (keyword or "").strip().lower():
            del kws[key]
            # (v1.1.20) The hit count for this keyword goes too.
            hits = bot.get("keyword_hits")
            if isinstance(hits, dict):
                hits.pop(key, None)
            store.set_bot(bot)
            return True
    return False


def clear_bot_keywords(store: Store, bot: dict) -> int:
    """Clear a child bot's WHOLE keyword list (v1.1.31): every
    keyword AND its hit count (bot["keyword_hits"]) go — the
    same "delete takes its hits" rule as delete_bot_keyword,
    for all of them at once. Nothing else is touched. Returns
    how many keywords were cleared. Saves."""
    kws = bot.get("keywords") or {}
    n = len(kws)
    bot["keywords"] = {}
    bot["keyword_hits"] = {}
    store.set_bot(bot)
    return n


def add_bot_banned_word(store: Store, bot: dict, word: str) -> tuple:
    """Add one banned word (v1.1.13). Stored lowercase; max
    MAX_BANNED_WORDS_PER_BOT per bot, word 1–MAX_BANNED_WORD_LEN
    chars. A duplicate in another case is rejected. Returns
    (ok, message)."""
    word = (word or "").strip().lower()
    if not word:
        return False, "Word khaali hai."
    if len(word) > MAX_BANNED_WORD_LEN:
        return False, (
            f"Word bahut lamba hai ({len(word)} chars) — "
            f"max {MAX_BANNED_WORD_LEN} chars."
        )
    banned = bot.setdefault("banned_words", [])
    if word in {w.lower() for w in banned if isinstance(w, str)}:
        return False, f"'{word}' pehle se banned hai — pehle delete karo."
    if len(banned) >= MAX_BANNED_WORDS_PER_BOT:
        return False, (
            f"Max {MAX_BANNED_WORDS_PER_BOT} banned words allowed — "
            "pehle koi delete karo."
        )
    banned.append(word)
    store.set_bot(bot)
    return True, f"Banned word '{word}' add ho gaya ✅"


def delete_bot_banned_word(store: Store, bot: dict, word: str) -> bool:
    """Delete one banned word (case-insensitive match). Returns False
    when the word is not on this bot."""
    banned = bot.get("banned_words") or []
    for w in list(banned):
        if isinstance(w, str) and w.lower() == (word or "").strip().lower():
            banned.remove(w)
            store.set_bot(bot)
            return True
    return False


def clear_bot_banned_words(store: Store, bot: dict) -> int:
    """Clear a child bot's WHOLE banned-words list (v1.1.34): every
    word goes, this bot only — other bots are untouched, and
    nothing else on this bot changes. Same shape as
    clear_bot_keywords (v1.1.31). Returns how many words were
    cleared (0 when there were none). Saves. The caller logs
    the event."""
    banned = bot.get("banned_words") or []
    n = len(banned) if isinstance(banned, list) else 0
    bot["banned_words"] = []
    store.set_bot(bot)
    return n


def find_banned_word(bot: dict, text: str):
    """The first banned word in `text`, or None. Whole-word,
    case-insensitive — the same matching style as keywords, so "bad"
    does not fire inside "badminton"."""
    lowered = (text or "").lower()
    for word in bot.get("banned_words") or []:
        if not isinstance(word, str) or not word:
            continue
        if re.search(r"\b" + re.escape(word.lower()) + r"\b", lowered):
            return word
    return None


# --------------------------------------------------------------------------
# v1.1.6 — per-bot AI model picker, scheduled messages, per-bot users.
# Pure helpers (no network) so they are easy to test.
# --------------------------------------------------------------------------

def bot_user_ids(bot: dict) -> list:
    """User ids of a child bot's known users. Handles both shapes:
    new entries are {"id", "name"} dicts (v1.1.6), old ones plain ints."""
    ids = []
    for u in bot.get("users", []) or []:
        uid = u.get("id") if isinstance(u, dict) else u
        if isinstance(uid, int):
            ids.append(uid)
    return ids


def advance_user_streak(user: dict, today: str) -> None:
    """Advance one user's consecutive-day messaging streak
    (v1.1.55): the per-user /streak counter, keyed on IST dates.
    Same day as the last counted message = no change; yesterday
    = +1; any gap = reset to 1. Best streak only ever grows.
    `today` is a "YYYY-MM-DD" string (the caller passes
    today_ist_str) so the date math is seedable/testable. Damaged
    or missing fields read as a fresh streak of 1. Pure — the
    caller saves the bot."""
    if not isinstance(user, dict):
        return
    if not isinstance(today, str) \
            or not re.match(r"^\d{4}-\d{2}-\d{2}$", today):
        return
    last = user.get("streak_last_date")
    current = user.get("streak_current")
    best = user.get("streak_best")
    if not isinstance(current, int) or current < 1:
        current = 0
    if not isinstance(best, int) or best < 0:
        best = 0
    if last == today:
        # Already counted today — never double-count.
        if current < 1:
            current = 1
    else:
        try:
            last_date = datetime.strptime(last, "%Y-%m-%d").date() \
                if isinstance(last, str) else None
            today_date = datetime.strptime(today, "%Y-%m-%d").date()
        except ValueError:
            last_date = None
            today_date = None
        if (last_date is not None and today_date is not None
                and (today_date - last_date).days == 1):
            current += 1
        else:
            current = 1
    if current > best:
        best = current
    user["streak_current"] = current
    user["streak_best"] = best
    user["streak_last_date"] = today


def user_streak_text(user) -> str:
    """One user's streak as shown by /streak (v1.1.55): current
    + best, in IST days. A user the bot never recorded reads as
    0 din — the live handler upserts before routing, so this
    only fires for direct route calls. Pure."""
    if not isinstance(user, dict):
        return "🔥 Streak: 0 din\n🏆 Best: 0 din"
    current = user.get("streak_current")
    best = user.get("streak_best")
    if not isinstance(current, int) or current < 0:
        current = 0
    if not isinstance(best, int) or best < 0:
        best = 0
    return (f"🔥 Streak: {current} din\n"
            f"🏆 Best: {best} din")


def streak_reply_text(bot: dict, user_id: int) -> str:
    """The /streak reply (v1.1.55): the caller's streak from
    bot["users"] via user_streak_text. Pure."""
    entry = None
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and u.get("id") == user_id:
            entry = u
            break
    return user_streak_text(entry)


def record_bot_user(bot: dict, user_id: int, name: str = "",
                    now=None) -> None:
    """Upsert one user into a child bot's known users: {id, name}.
    A re-visit refreshes the stored name; the list is capped at
    MAX_BOT_USERS (oldest dropped). Legacy plain-int entries are
    migrated to dicts in place. (v1.1.17) Every upsert also stamps
    last_seen (today's IST date) — the per-bot broadcast "active
    users" target reads it. Users without a last_seen (legacy
    entries, or bots loaded before v1.1.17) count as not active.
    (v1.1.54) The first upsert also stamps first_seen (today's IST
    date, never refreshed) — /whois reads it.
    Pure — the caller saves the bot."""
    # (v1.1.54) Every upsert also stamps first_seen (today's IST
    # date) — but only the FIRST time the user is seen: a re-visit
    # refreshes last_seen and the name, never first_seen, so
    # /whois can show when the bot first met this user. Users
    # without a first_seen (legacy entries, or bots loaded before
    # v1.1.54) read as unknown there.
    users = bot.setdefault("users", [])
    for i, u in enumerate(users):
        if isinstance(u, int):
            users[i] = {"id": u, "name": ""}
    name = (name or "")[:100]
    today = today_ist_str(now)
    for u in users:
        if isinstance(u, dict) and u.get("id") == user_id:
            if name:
                u["name"] = name
            u["last_seen"] = today
            if not isinstance(u.get("first_seen"), str):
                u["first_seen"] = today
            # (v1.1.55) Every counted message advances this
            # user's /streak — same day = no change, yesterday
            # = +1, gap = reset to 1 (see advance_user_streak).
            advance_user_streak(u, today)
            return
    new_user = {"id": user_id, "name": name, "last_seen": today,
                "first_seen": today}
    # (v1.1.55) A first sighting starts the streak at 1.
    advance_user_streak(new_user, today)
    users.append(new_user)
    if len(users) > MAX_BOT_USERS:
        del users[:len(users) - MAX_BOT_USERS]


def bot_active_user_ids(bot: dict, now=None,
                        days: int = ACTIVE_USER_DAYS) -> list:
    """User ids active in the last `days` days (v1.1.17): a user's
    last_seen (IST date, stamped on every counted message) within
    the window counts. Users without a last_seen, or with a
    last_seen older than the window, never count. Pure."""
    today = datetime.strptime(today_ist_str(now), "%Y-%m-%d").date()
    out = []
    for u in bot.get("users", []) or []:
        if not isinstance(u, dict):
            continue
        uid = u.get("id")
        seen = u.get("last_seen")
        if not isinstance(uid, int) or not isinstance(seen, str):
            continue
        try:
            seen_date = datetime.strptime(seen, "%Y-%m-%d").date()
        except ValueError:
            continue
        delta = (today - seen_date).days
        if 0 <= delta < days:
            out.append(uid)
    return out


def bot_group_ids(bot: dict) -> list:
    """Group chat ids this bot has been added to (v1.1.27): the
    negative Telegram ids in bot["groups"]. Handles a legacy plain
    list the same way bot_user_ids handles legacy user entries —
    only ints survive. Groups are recorded by record_bot_group,
    never by the user list (user ids are always positive)."""
    ids = []
    for g in bot.get("groups", []) or []:
        if isinstance(g, int):
            ids.append(g)
    return ids


def record_bot_group(bot: dict, chat_id: int) -> None:
    """Record one group chat id in bot["groups"] (v1.1.27): the
    group a counted message came from. A group already known is
    left in place (first-seen order kept); the list is capped at
    MAX_BOT_USERS (oldest dropped). Non-int or non-negative ids
    are ignored — only real group chats (negative ids) belong here.
    Pure — the caller saves the bot."""
    if not isinstance(chat_id, int) or chat_id >= 0:
        return
    groups = bot.setdefault("groups", [])
    if chat_id in groups:
        return
    groups.append(chat_id)
    if len(groups) > MAX_BOT_USERS:
        del groups[:len(groups) - MAX_BOT_USERS]


def record_group_user(bot: dict, chat_id: int, user_id: int) -> None:
    """Record one user seen in one group (v1.1.54):
    bot["group_users"] is {"<chat_id>": [user_id, ...]} — the
    members /couple picks from, per group. Only negative int
    chat ids (real group chats) and positive int user ids count;
    a user already known in that group stays in place (first-seen
    order kept). Each group's list is capped at MAX_BOT_USERS
    (oldest dropped) and the dict at MAX_BOT_USERS groups.
    Pure — the caller saves the bot."""
    if (not isinstance(chat_id, int) or chat_id >= 0
            or not isinstance(user_id, int) or user_id <= 0):
        return
    groups = bot.get("group_users")
    if not isinstance(groups, dict):
        groups = bot["group_users"] = {}
    key = str(chat_id)
    members = groups.get(key)
    if not isinstance(members, list):
        members = groups[key] = []
    members[:] = [u for u in members if isinstance(u, int)]
    if user_id in members:
        return
    members.append(user_id)
    if len(members) > MAX_BOT_USERS:
        del members[:len(members) - MAX_BOT_USERS]
    if len(groups) > MAX_BOT_USERS:
        for old_key in list(groups)[:len(groups) - MAX_BOT_USERS]:
            del groups[old_key]


def group_users_for(bot: dict, chat_id) -> list:
    """User ids this bot has seen in one group (v1.1.54): the
    bot["group_users"] list for that chat id, first-seen order.
    A missing / damaged entry reads as [] — never crashes."""
    if not isinstance(chat_id, int):
        return []
    groups = bot.get("group_users")
    if not isinstance(groups, dict):
        return []
    members = groups.get(str(chat_id))
    if not isinstance(members, list):
        return []
    return [u for u in members if isinstance(u, int)]


def pick_couple_pair(user_ids, seed_str):
    """The couple of the day, deterministically (v1.1.54): two
    distinct user ids sampled from the (sorted, de-duplicated)
    candidates with a random.Random seeded on `seed_str` — the
    same seed always picks the same pair, a different seed (a
    different group or day) picks a different one. Returns None
    when fewer than 2 distinct candidates exist. Pure."""
    ids = sorted({u for u in (user_ids or []) if isinstance(u, int)})
    if len(ids) < 2:
        return None
    return tuple(random.Random(str(seed_str)).sample(ids, 2))


def clear_bot_groups(store: Store, bot: dict) -> int:
    """Clear a child bot's WHOLE tracked-groups list (v1.1.40):
    every group id goes, this bot only — other bots are
    untouched, and nothing else on this bot changes (users,
    stats, schedules all stay). Groups are re-tracked the next
    time the bot gets a counted group message, so this only
    forgets the list, never the bot's group membership. Same
    shape as clear_bot_feedbacks (v1.1.37). Returns how many
    groups were cleared (0 when there were none). Saves. The
    caller logs the event. NOTE on the brief: the briefed
    "Saare schedules saaf karo" already existed as
    clear_all_bot_schedules + the "🗑️ Saare schedules hatao"
    button (v1.1.29) — same screen, same Confirm step, same
    report — so it was NOT rebuilt; clearing the tracked groups
    replaces it, the same clear-all shape on the next list."""
    groups = bot.get("groups", []) or []
    n = len(groups) if isinstance(groups, list) else 0
    bot["groups"] = []
    # (v1.1.45) The first-seen dates go with the list — the groups
    # re-track (and re-stamp) on the next counted group message.
    bot["group_first_seen"] = {}
    store.set_bot(bot)
    return n


def remove_bot_group(store: Store, bot: dict, group_id: int) -> bool:
    """Remove ONE tracked group id from bot["groups"] (v1.1.41):
    only that id goes — other groups on this bot are untouched,
    other bots are untouched, and nothing else on this bot
    changes (users, stats, schedules all stay). The group is
    re-tracked the next time the bot gets a counted group message
    there, so this only forgets the list entry, never the bot's
    group membership — same as clear_bot_groups (v1.1.40) but for
    one group. Returns True when the id was on the list (and
    saved), False when it was not there. The caller logs the
    event."""
    try:
        group_id = int(group_id)
    except (TypeError, ValueError):
        return False
    groups = bot.get("groups", []) or []
    if not isinstance(groups, list) or group_id not in groups:
        return False
    bot["groups"] = [g for g in groups if g != group_id]
    # (v1.1.45) The removed group's first-seen date goes too — it
    # re-stamps if the group is re-tracked later.
    gfs = bot.get("group_first_seen")
    if isinstance(gfs, dict):
        gfs.pop(str(group_id), None)
    store.set_bot(bot)
    return True


def bot_users_text(bot: dict, limit: int = 10) -> str:
    """Read-only user list for My Bots → Users: total + first ~10
    with name and id."""
    users = bot.get("users", []) or []
    lines = [
        f"👥 **{bot.get('name')} — Users**\n",
        f"Total users: {len(users)}\n",
    ]
    for u in users[:limit]:
        # v1.1.10: a blocked user shows 🚫 on their row.
        uid = u.get("id") if isinstance(u, dict) else u
        mark = "🚫 " if is_bot_user_blocked(bot, uid) else ""
        if isinstance(u, dict):
            name = (u.get("name") or "—").strip() or "—"
            lines.append(f"• {mark}{name} — `{u.get('id')}`")
        else:
            lines.append(f"• {mark}`{u}`")
    if len(users) > limit:
        lines.append(f"\n...aur {len(users) - limit} users")
    # v1.1.44: blocked count at a glance (the rows already carry
    # 🚫 marks) — the full list lives on the Blocked users screen.
    blocked_n = len([u for u in (bot.get("blocked_ids") or [])
                     if isinstance(u, int)])
    if blocked_n:
        lines.append(f"\n🚫 Blocked users: {blocked_n}")
    return "\n".join(lines)


def _bot_user_display_name(bot: dict, user_id: int) -> str:
    """One user's stored name for a list row, "—" when unknown
    (v1.1.44 — shared by the blocked-users list + keyboard)."""
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and u.get("id") == user_id:
            return (u.get("name") or "—").strip() or "—"
    return "—"


def blocked_users_text(bot: dict) -> str:
    """Blocked-users list for My Bots → Users → Blocked users
    (v1.1.44): every blocked user with name + id, most recently
    blocked first (blocked_ids keeps block order). Empty state
    when nobody is blocked."""
    blocked = [u for u in (bot.get("blocked_ids") or [])
               if isinstance(u, int)]
    lines = [
        f"🚫 **{bot.get('name')} — Blocked users**\n",
        f"Total blocked: {len(blocked)}\n",
    ]
    if not blocked:
        lines.append("Koi blocked user nahi hai 🙂")
        return "\n".join(lines)
    for uid in reversed(blocked):
        lines.append(f"• {_bot_user_display_name(bot, uid)} — `{uid}`")
    return "\n".join(lines)


def blocked_users_kb(bot):
    """Blocked users screen keyboard (v1.1.44): one Unblock button
    per blocked user — each opens the same Block/Unblock confirm
    as the user detail screen — plus Back."""
    rows = []
    blocked = [u for u in (bot.get("blocked_ids") or [])
               if isinstance(u, int)]
    for uid in reversed(blocked):
        rows.append([_btn(
            f"✅ {_bot_user_display_name(bot, uid)[:25]} unblock karo",
            f"bublock:{bot['id']}:{uid}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bot_groups_kb(bot):
    """Groups screen keyboard (v1.1.40): clear-all when there is
    something to clear, plus Back. The Confirm step lives in the
    callback handler below — the same pattern as "Saare feedbacks
    saaf karo" (v1.1.37). (v1.1.41) Each tracked group also gets
    its own "Hatao" button — one group at a time, with its own
    Confirm step (delgrp_confirm screen). Group ids are negative,
    so the callback is "grpdel:<bot_id>:<gid>" and the handler
    splits on the last ":" — the same rsplit pattern as the
    per-user "buser:" callbacks."""
    rows = []
    if bot_group_ids(bot):
        rows.append([_btn("🧹 Saare groups saaf karo",
                          f"grpclear:{bot['id']}")])
        for gid in reversed(bot_group_ids(bot)):
            rows.append([_btn(f"🗑️ {gid} hatao",
                              f"grpdel:{bot['id']}:{gid}")])
    # v1.1.48: export the bot's group list as a text file —
    # mirrors the users export (v1.1.13).
    rows.append([_btn("📤 Groups export karo", f"bgrpexp:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bot_groups_text(bot: dict) -> str:
    """Read-only group list for My Bots → Groups (v1.1.28):
    total + each known group chat id, newest first (the stored
    list keeps first-seen order, so it is reversed here — the
    same newest-first style as broadcast history). Group ids are
    negative Telegram ids, recorded on counted group messages
    since v1.1.27. No network calls, no new stored field."""
    groups = bot_group_ids(bot)
    lines = [
        f"👥 **{bot.get('name')} — Groups**\n",
        f"Total groups: {len(groups)}\n",
    ]
    if not groups:
        lines.append("Abhi koi group nahi hai 🙂")
        return "\n".join(lines)
    for gid in reversed(groups):
        lines.append(f"• Group • `{gid}`")
    return "\n".join(lines)


def bot_user_detail(bot: dict, user_id: int):
    """One user's detail for My Bots → Users → user (v1.1.23):
    name, Telegram id, messages count (bot["user_msgs"]), last seen
    IST date (the user's last_seen stamp, None when never stamped),
    blocked status. Returns None when the user is not on this bot.
    A legacy plain-int entry reads as name "—", no last seen."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return None
    name = "—"
    last_seen = None
    found = False
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and u.get("id") == user_id:
            name = (u.get("name") or "—").strip() or "—"
            seen = u.get("last_seen")
            last_seen = (seen if isinstance(seen, str) and seen.strip()
                         else None)
            found = True
            break
        if u == user_id:
            found = True
            break
    if not found:
        return None
    msgs = bot.get("user_msgs") or {}
    count = msgs.get(str(user_id)) if isinstance(msgs, dict) else None
    return {
        "name": name,
        "id": user_id,
        "messages": count if isinstance(count, int) else 0,
        "last_seen": last_seen,
        "blocked": is_bot_user_blocked(bot, user_id),
        # (v1.1.43) The owner's private note for this user ("" when
        # none) — shown on the user-detail screen, never to the user.
        "note": bot_user_note(bot, user_id),
    }


def bot_user_note(bot: dict, user_id: int) -> str:
    """The owner's private note for one user (v1.1.43): the text
    from bot["user_notes"] ({"<user_id>": text}), "" when none.
    A damaged stored value reads as "" — never crashes. Pure."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return ""
    notes = bot.get("user_notes") or {}
    if not isinstance(notes, dict):
        return ""
    note = notes.get(str(user_id))
    return note if isinstance(note, str) else ""


def set_bot_user_note(store: Store, bot: dict, user_id: int,
                      text: str) -> tuple:
    """Save the owner's private note for one user (v1.1.43):
    max MAX_USER_NOTE_LEN chars, empty rejected (clearing is a
    separate button — "🗑️ Note hatao"). The user must be on this
    bot. Returns (ok, message)."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return False, "User nahi mila."
    found = any(
        (u.get("id") if isinstance(u, dict) else u) == user_id
        for u in (bot.get("users", []) or []))
    if not found:
        return False, "User nahi mila."
    text = (text or "").strip()
    if not text:
        return False, "Note khaali hai — kuch likho 🙂"
    if len(text) > MAX_USER_NOTE_LEN:
        return False, (
            f"Note bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_USER_NOTE_LEN} chars."
        )
    notes = bot.get("user_notes")
    if not isinstance(notes, dict):
        notes = bot["user_notes"] = {}
    notes[str(user_id)] = text
    store.set_bot(bot)
    return True, "Note save ho gaya ✅"


def clear_bot_user_note(store: Store, bot: dict,
                        user_id: int) -> tuple:
    """Clear the owner's private note for one user (v1.1.43): no
    confirm step — one tap, like clearing the bot owner note.
    Returns (ok, message); no note reads as already clear."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return False, "User nahi mila."
    notes = bot.get("user_notes")
    if isinstance(notes, dict):
        notes.pop(str(user_id), None)
    store.set_bot(bot)
    return True, "Note hata diya ✅"


def search_bot_users(bot: dict, query: str, limit: int = 10) -> list:
    """Find a bot's known users by name substring (case-insensitive)
    or numeric id (v1.1.42): returns up to `limit` matches as
    (id, name) in the stored first-seen order of bot["users"], so
    the answer is deterministic. A numeric query matches the id
    exactly; any other query matches the name substring. An empty
    query matches nothing. Pure — never changes stored data."""
    q = (query or "").strip()
    if not q:
        return []
    try:
        by_id = int(q)
    except (TypeError, ValueError):
        by_id = None
    out = []
    for u in bot.get("users", []) or []:
        if isinstance(u, dict):
            uid = u.get("id")
            name = (u.get("name") or "—").strip() or "—"
        else:
            uid = u
            name = "—"
        if by_id is not None:
            hit = (uid == by_id)
        else:
            hit = q.lower() in str(name).lower()
        if hit:
            out.append((uid, name))
        if len(out) >= limit:
            break
    return out


def bot_users_export_text(bot: dict) -> str:
    """The bot's known users as a plain-text file body (v1.1.13):
    one user per line, "name — id". Capped at MAX_BOT_USERS (the
    user list is already capped at that size on record)."""
    lines = []
    for u in (bot.get("users", []) or [])[:MAX_BOT_USERS]:
        if isinstance(u, dict):
            name = (u.get("name") or "—").strip() or "—"
            lines.append(f"{name} — {u.get('id')}")
        else:
            lines.append(f"— — {u}")
    return "\n".join(lines)


def bot_groups_export_text(bot: dict) -> str:
    """The bot's known groups as a plain-text file body (v1.1.48):
    one group per line, "— — id" — groups have no stored name
    (see most_active_group_text), so the id is shown, sorted by
    id. Capped at MAX_BOT_USERS (the groups list is already
    capped at that size on record). Mirrors bot_users_export_text
    (v1.1.13)."""
    return "\n".join(
        f"— — {gid}" for gid in sorted(bot_group_ids(bot)))


def _export_reply_text(reply) -> str:
    """One reply as export text (v1.1.32): a plain string as-is,
    a list of replies joined with " | " (multi-reply keywords),
    anything else stringified — never crashes the export."""
    if isinstance(reply, list):
        parts = [str(r).strip() for r in reply
                 if isinstance(r, str) and r.strip()]
        return " | ".join(parts) if parts else str(reply)
    if isinstance(reply, str):
        return reply
    return str(reply)


def build_keywords_export_text(bot: dict) -> str:
    """The bot's keywords as a plain-text file body (v1.1.32):
    one keyword per line, "keyword → reply" — sorted like the
    Keywords screen, multi-replies joined with " | ". Empty when
    the bot has no keywords (the caller shows the polite message
    instead of sending an empty file)."""
    kws = bot.get("keywords") or {}
    if not isinstance(kws, dict):
        return ""
    lines = []
    for word in sorted(kws):
        lines.append(f"{word} → {_export_reply_text(kws[word])}")
    return "\n".join(lines)


def build_schedules_export_text(bot: dict) -> str:
    """The bot's schedules as a plain-text file body (v1.1.43):
    one schedule per line, "HH:MM [Repeat] [Target] — message"
    with the message truncated to 40 chars — in the same
    sorted-by-time order as the Schedules screen
    (sorted_schedule_indices). Empty when the bot has no
    schedules (the caller shows the polite message instead of
    sending an empty file). The raw message is shown as stored —
    placeholders are NOT filled here (they are filled per
    recipient at send time)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(scheds, list) or not scheds:
        return ""
    lines = []
    for i in sorted_schedule_indices(bot):
        sched = scheds[i]
        if not isinstance(sched, dict):
            continue
        lines.append(
            f"{sched.get('time', '?')} "
            f"[{schedule_repeat_label(sched)}] "
            f"[{schedule_target_label(sched)}] — "
            f"{(sched.get('text') or '')[:40]}")
    return "\n".join(lines)


def build_custom_commands_export_text(bot: dict) -> str:
    """The bot's custom commands as a plain-text file body
    (v1.1.32): one command per line, "/cmd → reply" — sorted
    like the Custom commands screen. Empty when the bot has no
    custom commands (the caller shows the polite message instead
    of sending an empty file)."""
    cmds = bot.get("custom_commands") or {}
    if not isinstance(cmds, dict):
        return ""
    lines = []
    for name in sorted(cmds):
        lines.append(f"{name} → {_export_reply_text(cmds[name])}")
    return "\n".join(lines)


def build_banned_words_export_text(bot: dict) -> str:
    """The bot's banned words as a plain-text file body (v1.1.35):
    one word per line, sorted like the Banned words screen.
    Empty when the bot has no banned words (the caller shows the
    polite message instead of sending an empty file)."""
    words = bot.get("banned_words") or []
    if not isinstance(words, list):
        return ""
    return "\n".join(sorted(w for w in words if isinstance(w, str)))


_SCHEDULE_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


def parse_schedule_time(text: str):
    """Strict HH:MM (24h, IST) validation. Returns the normalized
    "HH:MM" or None — "9:30", "25:00" and "09:60" are all invalid."""
    text = (text or "").strip()
    if _SCHEDULE_TIME_RE.match(text):
        return text
    return None


def add_bot_schedule(store: Store, bot: dict, time_str: str,
                     text: str) -> tuple:
    """Add a daily scheduled message (v1.1.6). Max
    MAX_SCHEDULES_PER_BOT per bot, message ≤ MAX_SCHEDULE_TEXT_LEN.
    Returns (ok, message)."""
    when = parse_schedule_time(time_str)
    if not when:
        return False, (
            "Time galat hai — HH:MM format me likho (jaise 09:30). "
            "Ghanta 00–23, minute 00–59."
        )
    text = (text or "").strip()
    if not text:
        return False, "Message khaali hai — kuch likho 🙂"
    if len(text) > MAX_SCHEDULE_TEXT_LEN:
        return False, (
            f"Message bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_SCHEDULE_TEXT_LEN} chars."
        )
    scheds = bot.setdefault("schedules", [])
    if len(scheds) >= MAX_SCHEDULES_PER_BOT:
        return False, (
            f"Max {MAX_SCHEDULES_PER_BOT} schedules allowed — "
            "pehle koi delete karo."
        )
    sched_id = (str(int(time.time() * 1000))[-8:]
                + os.urandom(2).hex())
    # v1.1.23: a new schedule starts enabled (active) — the owner
    # can pause it from the Schedules screen.
    # v1.1.25: a new schedule repeats daily — the owner can switch
    # it to weekdays/weekend from the Schedules screen.
    # v1.1.31: a new schedule targets everyone (users + groups) —
    # the owner can narrow it from the Schedules screen.
    # v1.1.37: a new schedule has never sent (sent_count 0).
    # v1.1.38: a new schedule has no last-send time either
    # (last_sent_at None — "Aakhri: kabhi nahi" until it sends).
    # v1.1.39: a new schedule has no start date either
    # (start_date None — it sends from today, as before).
    # v1.1.40: a new schedule has no end date either
    # (end_date None — it sends until the owner stops it).
    # v1.1.48: a new schedule never skips (skip_next False —
    # the owner sets "Agli baar skip karo" from the Schedules
    # screen when they want one firing skipped).
    scheds.append({"id": sched_id, "time": when, "text": text,
                   "last_sent": "", "enabled": True, "repeat": "daily",
                   "target": "all", "sent_count": 0,
                   "last_sent_at": None, "start_date": None,
                   "end_date": None, "skip_next": False})
    store.set_bot(bot)
    return True, f"Schedule add ho gaya ✅ — roz {when} (IST) pe bhejega."


def delete_bot_schedule(store: Store, bot: dict, schedule_id: str) -> bool:
    """Delete one schedule by id. Returns False when not found."""
    scheds = bot.get("schedules", []) or []
    for i, s in enumerate(scheds):
        if isinstance(s, dict) and s.get("id") == schedule_id:
            del scheds[i]
            store.set_bot(bot)
            return True
    return False


def clear_all_bot_schedules(store: Store, bot: dict) -> int:
    """Delete ALL schedules of this bot only (v1.1.33). Returns how
    many were removed (0 when there were none). Other bots are
    untouched, and nothing else on this bot changes. The caller
    logs the event."""
    scheds = bot.get("schedules") or []
    count = len(scheds) if isinstance(scheds, list) else 0
    bot["schedules"] = []
    store.set_bot(bot)
    return count


def duplicate_bot_schedule(store: Store, bot: dict, index: int) -> tuple:
    """Copy one schedule (v1.1.30): same HH:MM, repeat, target
    (v1.1.31), message and enabled flag, as a new entry with a
    fresh id. last_sent is
    NOT copied — the copy is sendable from today, like a new
    schedule. (v1.1.37) sent_count is NOT copied either — the copy
    starts at 0, like a new schedule. (v1.1.38) last_sent_at is
    NOT copied either — the copy starts at None ("Aakhri: kabhi
    nahi"), like a new schedule. (v1.1.48) skip_next is NOT copied
    either — the copy starts at False, like a new schedule, so a
    one-time skip on the original never silently skips the copy.
    (v1.1.39) start_date IS copied
    — a copy of a future-dated schedule should start on the same
    date, not silently from today (the owner can clear it from
    the Schedules screen). (v1.1.40) end_date IS copied too — a
    copy of a schedule that ends on a date should end on the same
    date (the owner can clear it from the Schedules screen). The
    copy is editable
    (message/time/repeat) and sendable ("Abhi bhejo") like any
    schedule. Max MAX_SCHEDULES_PER_BOT per bot; at the cap the
    owner is asked to delete one first. Returns (ok, message)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    if len(scheds) >= MAX_SCHEDULES_PER_BOT:
        return False, (
            "pehle ek schedule hatao 🙂 — max "
            f"{MAX_SCHEDULES_PER_BOT} schedules allowed."
        )
    sched_id = (str(int(time.time() * 1000))[-8:]
                + os.urandom(2).hex())
    repeat = sched.get("repeat")
    if repeat not in SCHEDULE_REPEAT_OPTIONS:
        repeat = "daily"
    target = sched.get("target")
    if target not in SCHEDULE_TARGET_OPTIONS:
        target = "users"
    when = parse_schedule_time(sched.get("time") or "") or "09:30"
    scheds.append({"id": sched_id, "time": when,
                   "text": sched.get("text", ""),
                   "last_sent": "",
                   "enabled": sched.get("enabled", True) is not False,
                   "repeat": repeat, "target": target,
                   "sent_count": 0, "last_sent_at": None,
                   "start_date": schedule_start_date(sched),
                   "end_date": schedule_end_date(sched),
                   "skip_next": False})
    store.set_bot(bot)
    return True, (
        f"Schedule copy ho gaya ✅ — {when} (IST) ka duplicate "
        "ban gaya.")


def schedule_sent_count(sched: dict) -> int:
    """How many times this schedule has sent (v1.1.37): the stored
    sent_count, or 0 when missing/damaged (pre-v1.1.37 schedules)
    — never trusted blindly."""
    count = (sched or {}).get("sent_count")
    return count if isinstance(count, int) else 0


def schedule_last_sent_at(sched: dict):
    """When this schedule last sent (v1.1.38): the stored IST
    string, or None when it never sent (pre-v1.1.38 schedules) or
    the value is damaged — never trusted blindly. Different from
    last_sent, which is only a YYYY-MM-DD send-once-a-day guard."""
    value = (sched or {}).get("last_sent_at")
    if isinstance(value, str) and value.strip():
        return value
    return None


def schedule_last_sent_text(sched: dict) -> str:
    """The "last sent" line for one schedule in the Schedule list
    (v1.1.38): "Aakhri: 09 Dec 2026, 08:21 PM IST" — or "Aakhri:
    kabhi nahi" when it never sent yet."""
    stamp = schedule_last_sent_at(sched)
    return f"Aakhri: {stamp}" if stamp else "Aakhri: kabhi nahi"


def schedule_state_label(sched: dict) -> str:
    """▶️ active / ⏸️ paused for one schedule (v1.1.23). A schedule
    without an enabled flag (pre-v1.1.23) reads as active."""
    return ("▶️ active" if (sched or {}).get("enabled", True) is not False
            else "⏸️ paused")


def toggle_bot_schedule(store: Store, bot: dict, index: int) -> tuple:
    """Flip one schedule's enabled flag by index (v1.1.23): a paused
    schedule is never sent by the 60s loop; resuming re-arms it
    (last_sent is untouched, so a schedule paused past its time
    still waits for tomorrow — it never double-sends).
    Returns (ok, message)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    enabled = sched.get("enabled", True) is not False
    sched["enabled"] = not enabled
    store.set_bot(bot)
    when = sched.get("time", "?")
    if sched["enabled"]:
        return True, (
            f"Schedule resume ho gaya ✅ — roz {when} (IST) pe bhejega.")
    return True, (
        f"Schedule pause ho gaya ⏸️ — {when} (IST) pe nahi bhejega.")


def toggle_skip_next(store: Store, bot: dict, index: int) -> tuple:
    """Flip one schedule's skip_next flag by index (v1.1.48): when
    set, the 60s loop skips the schedule's NEXT due firing — it
    sends nothing, does not count it, and clears the flag, so the
    firing after that sends normally. A manual "Abhi bhejo" never
    touches the flag. Returns (ok, message)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    skip = sched.get("skip_next") is True
    sched["skip_next"] = not skip
    store.set_bot(bot)
    when = sched.get("time", "?")
    if sched["skip_next"]:
        return True, (
            f"Agli baar skip set ho gaya ⏭️ — {when} (IST) pe ek "
            "baar nahi bhejega, uske baad phir normal.")
    return True, (
        f"Skip hata diya ✅ — {when} (IST) pe phir normal bhejega.")


def schedule_repeat_label(sched: dict) -> str:
    """The repeat label for one schedule (v1.1.25): Daily (default),
    Weekdays, Weekend, Monthly (v1.1.31) or Yearly (v1.1.34). A
    schedule without a repeat flag (pre-v1.1.25) or with a damaged
    value reads as Daily."""
    key = (sched or {}).get("repeat")
    return SCHEDULE_REPEAT_OPTIONS.get(key, "Daily")


def parse_schedule_date(text: str):
    """Parse a YYYY-MM-DD date (v1.1.39): returns the canonical
    "YYYY-MM-DD" string, or None when the text is not a real
    calendar date (wrong shape, 2026-02-30, empty). Strict — no
    fuzzy parsing, so a typo can never silently shift a schedule."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except (ValueError, TypeError):
        return None
    return parsed.strftime("%Y-%m-%d")


def schedule_start_date(sched: dict):
    """A schedule's start date (v1.1.39): the stored YYYY-MM-DD
    string, or None when unset/damaged — never trusted blindly."""
    value = (sched or {}).get("start_date")
    if isinstance(value, str):
        return parse_schedule_date(value)
    return None


def schedule_start_due(sched: dict, now_ist) -> bool:
    """True when this schedule's start date allows today (v1.1.39):
    no start date (or a damaged one) = due as before; otherwise
    due only once today has reached the start date (IST). A future
    start date blocks the 60s loop — "Abhi bhejo" ignores it, like
    it ignores the repeat picker. `now_ist` is an IST datetime."""
    start = schedule_start_date(sched)
    if start is None:
        return True
    return now_ist.strftime("%Y-%m-%d") >= start


def schedule_start_date_text(sched: dict) -> str:
    """The start-date display for one schedule (v1.1.39): "15 Dec
    2026" when a start date is set, else "" (the caller shows
    nothing at all)."""
    start = schedule_start_date(sched)
    if start is None:
        return ""
    return datetime.strptime(start, "%Y-%m-%d").strftime("%d %b %Y")


def set_bot_schedule_start_date(store: Store, bot: dict, index: int,
                                text: str) -> tuple:
    """Set (or clear) one schedule's start date (v1.1.39): text is a
    YYYY-MM-DD date, or "clear" / "hato" to remove the start date.
    Only the start date changes — time, message, last_sent,
    enabled, repeat and target stay untouched. Returns (ok, msg)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    raw = (text or "").strip()
    if raw.lower() in ("", "clear", "hato", "hatao"):
        sched["start_date"] = None
        store.set_bot(bot)
        return True, "Shuru tareekh hata di ✅ — schedule waise hi chalega."
    parsed = parse_schedule_date(raw)
    if parsed is None:
        return False, (
            "Tareekh galat hai — YYYY-MM-DD format me likho "
            "(jaise 2026-12-15), ya hatane ke liye 'clear' likho.")
    sched["start_date"] = parsed
    store.set_bot(bot)
    return True, (
        f"Shuru tareekh set ho gayi ✅ — "
        f"{schedule_start_date_text(sched)} se bhejega.")


def schedule_end_date(sched: dict):
    """A schedule's end date (v1.1.40): the stored YYYY-MM-DD
    string, or None when unset/damaged — never trusted blindly.
    The mirror of schedule_start_date (v1.1.39)."""
    value = (sched or {}).get("end_date")
    if isinstance(value, str):
        return parse_schedule_date(value)
    return None


def schedule_end_due(sched: dict, now_ist) -> bool:
    """True when this schedule's end date still allows today
    (v1.1.40): no end date (or a damaged one) = due as before;
    otherwise due only while today has not passed the end date
    (IST). A past end date blocks the 60s loop — "Abhi bhejo"
    ignores it, like it ignores the start date and the repeat
    picker. `now_ist` is an IST datetime."""
    end = schedule_end_date(sched)
    if end is None:
        return True
    return now_ist.strftime("%Y-%m-%d") <= end


def schedule_end_date_text(sched: dict) -> str:
    """The end-date display for one schedule (v1.1.40): "20 Dec
    2026" when an end date is set, else "" (the caller shows
    nothing at all). The mirror of schedule_start_date_text."""
    end = schedule_end_date(sched)
    if end is None:
        return ""
    return datetime.strptime(end, "%Y-%m-%d").strftime("%d %b %Y")


def set_bot_schedule_end_date(store: Store, bot: dict, index: int,
                              text: str) -> tuple:
    """Set (or clear) one schedule's end date (v1.1.40): text is a
    YYYY-MM-DD date, or "clear" / "hato" to remove the end date.
    Only the end date changes — time, message, last_sent,
    enabled, repeat, target and start_date stay untouched.
    Returns (ok, msg)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    raw = (text or "").strip()
    if raw.lower() in ("", "clear", "hato", "hatao"):
        sched["end_date"] = None
        store.set_bot(bot)
        return True, "Aakhiri tareekh hata di ✅ — schedule waise hi chalega."
    parsed = parse_schedule_date(raw)
    if parsed is None:
        return False, (
            "Tareekh galat hai — YYYY-MM-DD format me likho "
            "(jaise 2026-12-20), ya hatane ke liye 'clear' likho.")
    sched["end_date"] = parsed
    store.set_bot(bot)
    return True, (
        f"Aakhiri tareekh set ho gayi ✅ — "
        f"{schedule_end_date_text(sched)} tak bhejega.")


def schedule_repeat_due(sched: dict, now_ist) -> bool:
    """True when this schedule's repeat allows today (v1.1.25):
    "daily" fires every day, "weekdays" Mon–Fri IST only,
    "weekend" Sat–Sun IST only. (v1.1.31) "monthly" fires only on
    the 1st of the month (IST). (v1.1.34) "yearly" fires only on
    1 January (IST) — the once-a-year analogue of monthly. The
    send-once-a-day guard (last_sent) stops a second send that
    day, exactly like the other repeats.
    `now_ist` is an IST datetime.
    A missing/damaged repeat reads as daily — never blocks."""
    key = (sched or {}).get("repeat")
    if key not in SCHEDULE_REPEAT_OPTIONS:
        return True
    if key == "daily":
        return True
    # (v1.1.38) "once" is due on any day until it fires — the
    # send-once-a-day guard (last_sent) stops a second send that
    # day, and the loop auto-pauses it right after sending, so it
    # can never fire twice.
    if key == "once":
        return True
    # (v1.1.31) "monthly" fires only on the 1st of the month
    # (IST) — the send-once-a-day guard (last_sent) stops a
    # second send that day, exactly like the other repeats.
    if key == "monthly":
        return now_ist.day == 1
    # (v1.1.34) "yearly" fires only on 1 January (IST).
    if key == "yearly":
        return now_ist.month == 1 and now_ist.day == 1
    weekday = now_ist.weekday()  # Mon=0 .. Sun=6
    if key == "weekdays":
        return weekday < 5
    return weekday >= 5


def next_schedule_run(sched: dict, now=None):
    """The next IST datetime this schedule will fire (v1.1.30):
    the schedule's HH:MM on the next day its repeat allows
    (daily = every day, weekdays = Mon–Fri, weekend = Sat–Sun,
    monthly = the 1st of the month — v1.1.31, yearly = 1 January
    — v1.1.34, once = any day — v1.1.38, until it fires and
    auto-pauses). (v1.1.39) A future start date pushes the first
    candidate to that date — the schedule never shows a next run
    before it starts. (v1.1.40) An end date caps the lookahead —
    the preview never shows a date after the schedule ends, and
    a schedule whose end date already passed has no next run
    (None).
    A time already passed today rolls to tomorrow; a damaged
    repeat reads as daily (same rule as schedule_repeat_due).
    None when the time itself is invalid. Pure — no mutation.
    `now` is a datetime (naive = UTC); default is the current time."""
    when = parse_schedule_time((sched or {}).get("time") or "")
    if not when:
        return None
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    cand = now_ist.replace(hour=int(when[:2]), minute=int(when[3:]),
                           second=0, microsecond=0)
    if cand <= now_ist:
        cand += timedelta(days=1)
    # (v1.1.39) A start date in the future pushes the first
    # candidate to that date (at the schedule's time) — the repeat
    # loop below still applies, so a "weekdays" schedule starting
    # on a Saturday lands on the next Monday.
    start = schedule_start_date(sched)
    if start is not None:
        start_d = datetime.strptime(start, "%Y-%m-%d").date()
        if cand.date() < start_d:
            cand = cand.replace(year=start_d.year, month=start_d.month,
                                day=start_d.day)
    # (v1.1.40) An end date caps the lookahead — the preview never
    # shows a date after the schedule ends. A schedule whose end
    # date already passed has no next run at all. NOTE: the label
    # for the last-sent line is also "Aakhri:" (v1.1.38) — the
    # end-date line in schedule_line_text says "Aakhiri tareekh:"
    # instead, so the two lines can never be confused.
    end = schedule_end_date(sched)
    end_d = None
    if end is not None:
        end_d = datetime.strptime(end, "%Y-%m-%d").date()
        if cand.date() > end_d:
            return None
    # At most 366 more days: daily/weekdays/weekend always allow
    # a day inside a week, a monthly schedule may need up to 31
    # days to reach the next 1st, and a yearly schedule may need
    # up to 365 days to reach the next 1 January (the +1 above
    # already moved past today). The loop exits on the first due
    # day either way.
    for _ in range(366):
        if end_d is not None and cand.date() > end_d:
            return None
        if schedule_repeat_due(sched, cand):
            return cand
        cand += timedelta(days=1)
    return None


def schedule_next_run_text(sched: dict, now=None) -> str:
    """The "next run" line for one schedule in the Schedule list
    (v1.1.30): "Agli baar: Monday 09:30" — the next occurrence in
    IST from its HH:MM + repeat. A paused schedule shows
    "⏸️ paused" instead of a time; an invalid time shows
    "Agli baar: —"."""
    if (sched or {}).get("enabled", True) is False:
        return "⏸️ paused"
    nxt = next_schedule_run(sched, now=now)
    if nxt is None:
        return "Agli baar: —"
    return (f"Agli baar: {WEEKDAY_NAMES[nxt.weekday()]} "
            f"{nxt.strftime('%H:%M')}")


def schedule_line_text(sched: dict, now=None, bot: dict = None) -> str:
    """One schedule's line in the Schedule list (v1.1.30): time,
    message, state + repeat, then the next-run preview on its own
    line — "Agli baar: <day> <HH:MM>" or "⏸️ paused" for a paused
    schedule. (v1.1.31) When the bot is passed, a target line is
    added too — "🎯 <target>: N recipients" — so the owner sees
    who the schedule reaches. (v1.1.38) An "Aakhri: <time> /
    kabhi nahi" line is added too — when this schedule last sent
    (loop or "Abhi bhejo"). (v1.1.39) A "Shuru: <date>" line is
    added too when a start date is set — otherwise nothing.
    (v1.1.40) An "Aakhiri tareekh: <date>" line is added too when
    an end date is set — otherwise nothing (labelled in full so
    it never collides with the "Aakhri:" last-sent line).
    (v1.1.48) A "⏭️ Agli baar skip" badge line is added too when
    skip_next is set — otherwise nothing."""
    text = (f"• `{(sched or {}).get('time')}` — "
            f"{((sched or {}).get('text') or '')[:80]} "
            f"({schedule_state_label(sched)} · "
            f"{schedule_repeat_label(sched)}) "
            f"×{schedule_sent_count(sched)} baar\n"
            f"   {schedule_next_run_text(sched, now=now)}\n"
            f"   {schedule_last_sent_text(sched)}")
    # (v1.1.48) The skip badge — the owner sees at a glance that
    # the next firing will be skipped once, then send normally.
    if (sched or {}).get("skip_next") is True:
        text += "\n   ⏭️ Agli baar skip"
    start_text = schedule_start_date_text(sched)
    if start_text:
        text += f"\n   Shuru: {start_text}"
    # (v1.1.40) An "Aakhiri tareekh: <date>" line is added too
    # when an end date is set — otherwise nothing. The label is
    # deliberately NOT plain "Aakhri:" (that is already the
    # last-sent line above, v1.1.38), so the two lines can never
    # be confused.
    end_text = schedule_end_date_text(sched)
    if end_text:
        text += f"\n   Aakhiri tareekh: {end_text}"
    if bot is not None:
        n = len(schedule_recipients(bot, sched))
        text += (f"\n   🎯 {schedule_target_label(sched)}: "
                 f"{n} recipients")
    return text


def schedule_sort_key(sched: dict) -> str:
    """Sort key for one schedule (v1.1.32): its HH:MM, or "99:99"
    when the time is missing/invalid — so a damaged time sorts
    last instead of breaking the list. Pure."""
    return parse_schedule_time((sched or {}).get("time") or "") or "99:99"


def sorted_schedule_indices(bot: dict) -> list:
    """Stored indices of a bot's schedules, earliest time first
    (v1.1.32): the Schedules screen text AND keyboard share this
    order, so the list the owner reads matches the buttons below
    it. Ties keep their stored order (sorted is stable), and the
    returned indices are STORED indices — every callback still
    addresses the same schedule it always did. Pure."""
    scheds = bot.get("schedules", []) or []
    order = [i for i, s in enumerate(scheds) if isinstance(s, dict)]
    return sorted(order, key=lambda i: schedule_sort_key(scheds[i]))


def set_bot_schedule_repeat(store: Store, bot: dict, index: int,
                            repeat: str) -> tuple:
    """Set one schedule's repeat (v1.1.25): daily / weekdays /
    weekend / monthly (v1.1.31) / yearly (v1.1.34) / once
    (v1.1.38, "Ek baar" — fires once, then auto-pauses). The time,
    text, last_sent and enabled flag are untouched — only the
    repeat changes. Returns (ok, message)."""
    repeat = (repeat or "").strip().lower()
    if repeat not in SCHEDULE_REPEAT_OPTIONS:
        return False, ("Ye repeat nahi hai — Daily, Weekdays, "
                    "Weekend, Monthly, Yearly ya Ek baar chuno.")
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    sched["repeat"] = repeat
    store.set_bot(bot)
    return True, (
        f"Schedule repeat set ho gaya ✅ — "
        f"{sched.get('time', '?')} (IST) ab "
        f"{SCHEDULE_REPEAT_OPTIONS[repeat]} bhejega.")


def schedule_target_label(sched: dict) -> str:
    """The target label for one schedule (v1.1.31): All (default),
    Users only, Groups only, or Sirf owner (v1.1.37). A schedule
    without a target flag (pre-v1.1.31) or with a damaged value
    reads as Users only — the pre-v1.1.31 behaviour (schedules
    sent to users only)."""
    key = (sched or {}).get("target")
    return SCHEDULE_TARGET_OPTIONS.get(key, "Users only")


def schedule_recipients(bot: dict, sched: dict) -> list:
    """Recipient ids for one schedule's target (v1.1.31) — the ONE
    helper both the 60s loop and "Abhi bhejo" use, so they can
    never disagree: "all" = the bot's known users AND its tracked
    groups, "users" = users only, "groups" = tracked groups only,
    "owner" = only the bot's owner (v1.1.37). An unknown/damaged
    target reads as "users" — the pre-v1.1.31 behaviour (schedules
    sent to users only). Pure."""
    target = (sched or {}).get("target")
    if target == "users":
        return bot_user_ids(bot)
    if target == "groups":
        return bot_group_ids(bot)
    if target == "all":
        return bot_user_ids(bot) + bot_group_ids(bot)
    if target == "owner":
        # (v1.1.37) "Sirf owner" — only the bot's owner, via the
        # child bot's own DM (client.send_message, the same send
        # the loop and "Abhi bhejo" use below). maybe_send_user_
        # message refuses the owner by design (v1.1.11), so the
        # owner target goes through schedule_recipients, not
        # that helper — otherwise it would silently never send.
        owner_id = bot.get("owner_id")
        return [owner_id] if isinstance(owner_id, int) else []
    return bot_user_ids(bot)


def schedule_recipient_name(bot: dict, uid) -> str:
    """The {name} for one schedule recipient (v1.1.43): the
    recipient's stored name from bot["users"], or "dost" when
    unknown. Groups (negative ids) have no stored name, so they
    always read as "dost" — unless the id is somehow in the user
    list, which never happens (user ids are positive). The owner
    target reads the owner's stored name the same way (the owner
    is in bot["users"] once they have messaged the child bot).
    Pure."""
    if not isinstance(uid, int) or uid < 0:
        return "dost"
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and u.get("id") == uid:
            return (u.get("name") or "").strip() or "dost"
    return "dost"


def schedule_send_text(bot: dict, sched: dict, uid,
                       now=None) -> str:
    """One schedule's message filled in for ONE recipient
    (v1.1.43): {name} / {date} / {time} through the shared
    fill_placeholders helper — the same helper keyword replies,
    the welcome text and the group-welcome text already use, so
    all three placeholders behave the same everywhere. A message
    without placeholders comes back exactly as-is. Pure."""
    return fill_placeholders(
        (sched or {}).get("text", ""),
        name=schedule_recipient_name(bot, uid), now=now)


def set_bot_schedule_target(store: Store, bot: dict, index: int,
                            target: str) -> tuple:
    """Set one schedule's target (v1.1.31): all / users / groups.
    (v1.1.37) "owner" (Sirf owner) joins the picker. The time,
    text, last_sent, enabled flag and repeat are untouched —
    only the target changes. Returns (ok, message)."""
    target = (target or "").strip().lower()
    if target not in SCHEDULE_TARGET_OPTIONS:
        return False, ("Ye target nahi hai — All, Users only, "
                       "Groups only ya Sirf owner chuno.")
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    sched["target"] = target
    store.set_bot(bot)
    return True, (
        f"Schedule target set ho gaya ✅ — "
        f"{sched.get('time', '?')} (IST) ab "
        f"{SCHEDULE_TARGET_OPTIONS[target]} ko bhejega.")


def edit_bot_schedule_text(store: Store, bot: dict, index: int,
                           text: str) -> tuple:
    """Change ONE schedule's message text (v1.1.25): ≤
    MAX_SCHEDULE_TEXT_LEN chars, empty rejected — the same
    validation as schedule add. Only the text changes — time,
    last_sent, enabled and repeat are untouched.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        return False, "Message khaali hai — kuch likho 🙂"
    if len(text) > MAX_SCHEDULE_TEXT_LEN:
        return False, (
            f"Message bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_SCHEDULE_TEXT_LEN} chars."
        )
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    sched["text"] = text
    store.set_bot(bot)
    return True, "Schedule message badal gaya ✅"


def edit_bot_schedule_time(store: Store, bot: dict, index: int,
                             time_str: str) -> tuple:
    """Change ONE schedule's HH:MM time (v1.1.28): the same strict
    two-digit HH:MM IST validation as the add flow — "9:30",
    "25:00" and "09:60" are all rejected with a polite message.
    Only the time changes — message, last_sent, enabled and
    repeat are untouched, so the send-once-a-day guard (last_sent)
    stays exactly as-is. Returns (ok, message)."""
    when = parse_schedule_time(time_str)
    if not when:
        return False, (
            "Time galat hai — HH:MM format me likho (jaise 09:30). "
            "Ghanta 00–23, minute 00–59."
        )
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, "Schedule nahi mila."
    sched["time"] = when
    store.set_bot(bot)
    return True, (
        f"Schedule time badal gaya ✅ — ab roz {when} (IST) pe bhejega.")


def due_schedules(store: Store, now=None) -> list:
    """Which (bot, schedule) pairs are due right now: the schedule's
    HH:MM matches the current IST minute AND it has not already been
    sent today (last_sent != today's date), so a tick can never
    double-send within a day. OFF bots are skipped. Pure — no mutation.
    `now` is a datetime (naive = UTC); default is the current time."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    today = now_ist.strftime("%Y-%m-%d")
    hhmm = now_ist.strftime("%H:%M")
    due = []
    for bot in store.data.get("bots", {}).values():
        if not bot.get("on"):
            continue
        for sched in bot.get("schedules", []) or []:
            if not isinstance(sched, dict):
                continue
            # (v1.1.23) A paused schedule is never due — the owner
            # resumes it from the Schedules screen.
            if sched.get("enabled", True) is False:
                continue
            # (v1.1.25) The repeat picker: a "weekdays" schedule
            # never fires on Sat/Sun, a "weekend" one never on
            # Mon–Fri — "daily" fires every day, as before.
            if not schedule_repeat_due(sched, now_ist):
                continue
            # (v1.1.39) The start date: a schedule whose start date
            # is still in the future (IST) never fires yet — the
            # owner set it to start later, so the loop waits.
            if not schedule_start_due(sched, now_ist):
                continue
            # (v1.1.40) The end date: a schedule whose end date is
            # already in the past (IST) never fires again — the
            # owner set it to stop then, so the loop stops.
            if not schedule_end_due(sched, now_ist):
                continue
            if sched.get("time") == hhmm \
                    and sched.get("last_sent") != today:
                due.append((bot, sched))
    return due


def mark_schedule_sent(store: Store, bot: dict, schedule_id: str,
                       date_str: str) -> bool:
    """Mark one schedule sent on a date (YYYY-MM-DD). Returns False
    when the schedule is not on this bot."""
    for sched in bot.get("schedules", []) or []:
        if isinstance(sched, dict) and sched.get("id") == schedule_id:
            sched["last_sent"] = date_str
            store.set_bot(bot)
            return True
    return False


async def run_schedule_tick(store: Store, now=None) -> int:
    """One scheduler tick: send every due schedule to that bot's known
    users via the child client, then mark it sent for today. A bot
    whose client is not running is skipped (not marked) so the message
    is retried on a later tick. Returns how many schedules were sent."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.astimezone(IST).strftime("%Y-%m-%d")
    sent = 0
    for bot, sched in due_schedules(store, now):
        # (v1.1.48) "Agli baar skip karo": the owner asked to skip
        # this firing — clear the flag, mark it sent for today so
        # it does not fire again today, send NOTHING and do not
        # count it (sent_count and last_sent_at untouched — nothing
        # was sent). The next due firing sends normally.
        if sched.get("skip_next") is True:
            sched["skip_next"] = False
            mark_schedule_sent(store, bot, sched["id"], today)
            log_event(store, bot["id"],
                      f"schedule skip kiya ({sched['time']}) — "
                      "agli baar skip")
            continue
        client = CHILD_CLIENTS.get(bot["id"])
        if client is None:
            continue
        # (v1.1.31) The schedule's target decides the recipients
        # (users / groups / both) — the same helper "Abhi bhejo"
        # uses, so the two paths can never disagree.
        # (v1.1.43) {name} / {date} / {time} are filled per
        # recipient at send time (schedule_send_text).
        for uid in schedule_recipients(bot, sched):
            try:
                await client.send_message(
                    uid, schedule_send_text(bot, sched, uid, now=now))
            except Exception:
                continue
        # (v1.1.37) Count this send — the per-schedule sent count,
        # shown on the Schedules screen ("×N baar"). Bumped before
        # mark_schedule_sent, so the one save persists both.
        sched["sent_count"] = schedule_sent_count(sched) + 1
        # (v1.1.38) Stamp when it sent (IST) — shown on the
        # Schedules screen ("Aakhri: <time>"). An "Ek baar" (once)
        # schedule auto-pauses right after this send, so it never
        # fires again — also saved by mark_schedule_sent below.
        sched["last_sent_at"] = now_ist_str(now)
        if sched.get("repeat") == "once":
            sched["enabled"] = False
        mark_schedule_sent(store, bot, sched["id"], today)
        log_event(store, bot["id"],
                  f"scheduled msg bheja ({sched['time']})")
        sent += 1
    return sent


# --------------------------------------------------------------------------
# v1.1.54 — scheduled broadcasts: My Bots -> Broadcast -> "⏰ Schedule
# karo" queues a broadcast for a later IST date+time instead of
# sending it now. The 60s loop (schedule_loop) sends due ones —
# the same loop as daily schedules, no new thread. Pure helpers
# (no network) except run_scheduled_broadcast_tick, which only
# calls the existing send_bot_broadcast. None of these touch AI
# keys.
# --------------------------------------------------------------------------

def parse_broadcast_send_at(text: str):
    """Parse a scheduled-broadcast send time (v1.1.54): \"YYYY-MM-DD
    HH:MM\" (IST) — the date half reuses parse_schedule_date, the
    time half reuses parse_schedule_time, so the format is the one
    owners already know from schedules. Returns the canonical
    \"YYYY-MM-DD HH:MM\" string, or None when either half is not a
    real date/time. Pure."""
    raw = (text or "").strip()
    parts = raw.split()
    if len(parts) != 2:
        return None
    date = parse_schedule_date(parts[0])
    when = parse_schedule_time(parts[1])
    if date is None or when is None:
        return None
    return f"{date} {when}"


def scheduled_broadcasts(bot: dict) -> list:
    """This bot's scheduled broadcasts (v1.1.54): the
    bot["scheduled_broadcasts"] list, damaged entries dropped.
    A bot without one reads as []. Pure — no mutation."""
    entries = bot.get("scheduled_broadcasts")
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict)]


def add_scheduled_broadcast(store: Store, bot: dict, text: str,
                            target: str, send_at: str,
                            group_id=None, now=None) -> tuple:
    """Queue one broadcast for later (v1.1.54). Max
    MAX_SCHEDULED_BROADCASTS_PER_BOT per bot, text <=
    MAX_BOT_BROADCAST_LEN chars, target one of the BBC targets
    (\"one_group\" is NOT schedulable — it needs a group picked on
    the spot, so it reads as \"all\" here), send_at a \"YYYY-MM-DD
    HH:MM\" (IST) in the future. Returns (ok, message)."""
    when = parse_broadcast_send_at(send_at)
    if when is None:
        return False, (
            "Time galat hai — YYYY-MM-DD HH:MM format me likho "
            "(jaise 2026-12-11 10:00).")
    if now is None:
        now_ist = datetime.now(IST)
    elif isinstance(now, datetime):
        now_ist = (now if now.tzinfo is not None
                   else now.replace(tzinfo=timezone.utc)).astimezone(IST)
    else:
        now_ist = datetime.fromtimestamp(now, IST)
    try:
        due_dt = datetime.strptime(when, "%Y-%m-%d %H:%M").replace(
            tzinfo=IST)
    except ValueError:
        return False, "Time galat hai — dobara check karo 🙂"
    if due_dt <= now_ist:
        return False, (
            "Ye time to beet gaya — aage ka time likho 🙂")
    text = (text or "").strip()
    if not text:
        return False, "Message khaali hai — kuch likho 🙂"
    if len(text) > MAX_BOT_BROADCAST_LEN:
        return False, (
            f"Message bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_BOT_BROADCAST_LEN} chars.")
    if target not in BBC_TARGET_LABELS or target == "one_group":
        target = "all"
    entries = bot.setdefault("scheduled_broadcasts", [])
    if not isinstance(entries, list):
        entries = bot["scheduled_broadcasts"] = []
    pending = [e for e in entries
               if isinstance(e, dict) and not e.get("sent")]
    if len(pending) >= MAX_SCHEDULED_BROADCASTS_PER_BOT:
        return False, (
            f"Max {MAX_SCHEDULED_BROADCASTS_PER_BOT} scheduled "
            "broadcasts allowed — pehle koi cancel karo.")
    entry_id = (str(int(time.time() * 1000))[-8:]
                + os.urandom(2).hex())
    entries.append({"id": entry_id, "text": text, "target": target,
                    "group_id": group_id, "send_at": when,
                    "sent": False, "sent_count": 0,
                    "sent_at": None})
    store.set_bot(bot)
    return True, (f"Scheduled broadcast set ho gaya ✅ — "
                  f"{when} (IST) pe bhejega.")


def cancel_scheduled_broadcast(store: Store, bot: dict,
                               entry_id: str) -> bool:
    """Cancel one PENDING scheduled broadcast (v1.1.54): only an
    unsent entry can be cancelled — a sent one is history, not a
    queue item. Returns False when the id is not a pending entry."""
    entries = bot.get("scheduled_broadcasts")
    if not isinstance(entries, list):
        return False
    for i, e in enumerate(entries):
        if (isinstance(e, dict) and e.get("id") == entry_id
                and not e.get("sent")):
            del entries[i]
            store.set_bot(bot)
            return True
    return False


def scheduled_broadcasts_text(bot: dict) -> str:
    """The scheduled-broadcasts listing for the Broadcast screen
    (v1.1.54): one line per pending entry (time, target, text
    preview), then the sent ones, or the empty line. Pure."""
    entries = scheduled_broadcasts(bot)
    if not entries:
        return "⏰ Abhi koi scheduled broadcast nahi hai."
    lines = []
    for e in entries:
        label = BBC_TARGET_LABELS.get(e.get("target"), "All users")
        state = "✅ Bhej diya" if e.get("sent") else "⏰ Pending"
        sent = f" — {e.get('sent_count', 0)} ko bheja" \
            if e.get("sent") else ""
        lines.append(
            f"• {e.get('send_at', '?')} ({label}) [{state}]{sent}: "
            f"{(e.get('text') or '')[:60]}")
    return "\n".join(lines)


def due_scheduled_broadcasts(store: Store, now=None) -> list:
    """Which (bot, entry) pairs are due right now (v1.1.54): the
    entry is not sent yet and its IST send_at has arrived. OFF
    bots are skipped (not marked) so the broadcast retries on a
    later tick once the bot is back ON. Pure — no mutation.
    `now` is a datetime (naive = UTC); default is now."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    due = []
    for bot in store.data.get("bots", {}).values():
        if not bot.get("on"):
            continue
        for entry in scheduled_broadcasts(bot):
            if entry.get("sent"):
                continue
            try:
                due_dt = datetime.strptime(
                    entry.get("send_at", ""), "%Y-%m-%d %H:%M"
                ).replace(tzinfo=IST)
            except (ValueError, TypeError):
                continue
            if due_dt <= now_ist:
                due.append((bot, entry))
    return due


async def run_scheduled_broadcast_tick(store: Store, now=None) -> int:
    """One scheduled-broadcast tick (v1.1.54): send every due
    scheduled broadcast to that bot's chosen target via the child
    client, then mark it sent (with the sent count + IST stamp)
    and record it in the bot's broadcast history. A bot whose
    client is not running is skipped (not marked) so the message
    is retried on a later tick. Returns how many were sent."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    sent_total = 0
    for bot, entry in due_scheduled_broadcasts(store, now):
        client = CHILD_CLIENTS.get(bot["id"])
        if client is None:
            continue
        target = entry.get("target") or "all"
        recipients = bot_broadcast_recipients(
            bot, target, group_id=entry.get("group_id"))
        sent = await send_bot_broadcast(
            client, bot, entry.get("text") or "", recipients=recipients)
        entry["sent"] = True
        entry["sent_count"] = sent
        entry["sent_at"] = now_ist_str(now)
        label = BBC_TARGET_LABELS.get(target, "All users")
        record_bot_broadcast(bot, sent, target=label)
        store.set_bot(bot)
        log_event(store, bot["id"],
                  f"scheduled broadcast bheja "
                  f"({entry.get('send_at', '?')}) — {sent} ko")
        sent_total += 1
    return sent_total


# --------------------------------------------------------------------------
# v1.1.41 — daily report to the owner ("Rozana report"): one DM a day
# at 21:00 IST from the child bot itself, with today's counts.
# --------------------------------------------------------------------------

# The daily report goes out at 21:00 IST (the first 60s-loop tick
# at or after 21:00 sends it).
DAILY_REPORT_HOUR = 21


def is_daily_report(bot: dict) -> bool:
    """True when this bot's daily 21:00 report to its owner is ON
    (v1.1.41). Default OFF — a missing / non-bool value reads as
    OFF, so pre-v1.1.41 bots never start DMing their owner."""
    return bot.get("daily_report") is True


def set_daily_report(store: Store, bot: dict, on: bool) -> None:
    """Turn the daily owner report ON/OFF (v1.1.41). Only the flag
    changes — the last-sent stamp is untouched, so turning it back
    ON after 21:00 the same day still sends that day's report."""
    bot["daily_report"] = bool(on)
    store.set_bot(bot)


def daily_report_text(bot: dict, now=None) -> str:
    """The daily report DM body (v1.1.41): today's message count,
    today's new users, and the top command — the same counting
    points as the Stats screen (daily_msgs / daily_new_users /
    cmd_counts), so the report can never disagree with Stats.
    "Top command: —" when no command has been counted yet."""
    top = top_commands(bot, limit=1)
    top_line = (f"{top[0][0]} ({top[0][1]})" if top else "—")
    return (
        f"📬 Aaj ki report — {bot.get('name')}\n"
        f"Aaj messages: {daily_msgs_today(bot, now=now)}\n"
        f"Naye users: {daily_new_users_today(bot, now=now)}\n"
        f"Top command: {top_line}"
    )


def due_daily_reports(store: Store, now=None) -> list:
    """Which bots owe their owner today's report right now: the
    bot is ON, its daily report is ON, it has not already been
    sent today (daily_report_last_sent != today's date), and it
    is 21:00 IST or later. The "or later" is deliberate: the
    60s loop ticks once a minute, so a send that FAILED at 21:00
    retries on the next tick the same day (the guard is stamped
    only on a successful send — see run_daily_report_tick), and
    a bot that came ON after 21:00 still gets today's report
    instead of waiting a whole day. Pure — no mutation."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    if now_ist.hour < DAILY_REPORT_HOUR:
        return []
    today = now_ist.strftime("%Y-%m-%d")
    due = []
    for bot in store.data.get("bots", {}).values():
        if not isinstance(bot, dict):
            continue
        if not bot.get("on"):
            continue
        if not is_daily_report(bot):
            continue
        if bot.get("daily_report_last_sent") == today:
            continue
        due.append(bot)
    return due


async def run_daily_report_tick(store: Store, now=None) -> int:
    """One daily-report tick: send every due report to that bot's
    owner via the child bot's own client (direct DM send — the
    same path the "Sirf owner" schedule target uses, v1.1.37 —
    NOT maybe_send_user_message, which refuses the owner by
    design), then stamp it sent for today. A bot whose client is
    not running is skipped (not stamped) so the report is
    retried on a later tick the same day. A failed send is also
    left unstamped, so the next tick retries it — only a
    successful send stamps the guard, so the owner gets at most
    one report a day. An owner who blocked the child bot just
    fails the send (swallowed, never crashes the loop). Returns
    how many reports were sent."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.astimezone(IST).strftime("%Y-%m-%d")
    sent = 0
    for bot in due_daily_reports(store, now):
        client = CHILD_CLIENTS.get(bot["id"])
        if client is None:
            continue
        owner_id = bot.get("owner_id")
        if not isinstance(owner_id, int):
            continue
        try:
            await client.send_message(
                owner_id, daily_report_text(bot, now=now))
        except Exception:
            continue
        bot["daily_report_last_sent"] = today
        store.set_bot(bot)
        log_event(store, bot["id"], "rozana report bheji")
        sent += 1
    return sent


# --------------------------------------------------------------------------
# v1.1.52 — per-bot daily summary to the owner ("Daily summary"):
# one DM a day at 09:00 IST from the child bot itself, with
# YESTERDAY's numbers. Mirrors the v1.1.41 daily report (21:00)
# — same shape, same retry/stamp rules, different hour + fields.
# No AI call anywhere here — only stored stats.
# --------------------------------------------------------------------------

# The daily summary goes out at 09:00 IST (the first 60s-loop tick
# at or after 09:00 sends it).
DAILY_SUMMARY_HOUR = 9


def is_daily_summary(bot: dict) -> bool:
    """True when this bot's daily 09:00 summary to its owner is ON
    (v1.1.52). Default OFF — a missing / non-bool value reads as
    OFF, so pre-v1.1.52 bots never start DMing their owner."""
    return bot.get("daily_summary") is True


def set_daily_summary(store: Store, bot: dict, on: bool) -> None:
    """Turn the daily owner summary ON/OFF (v1.1.52). Only the flag
    changes — the last-sent stamp is untouched, so turning it back
    ON after 09:00 the same day still sends that day's summary."""
    bot["daily_summary"] = bool(on)
    store.set_bot(bot)


def daily_summary_text(bot: dict, now=None) -> str:
    """The daily summary DM body (v1.1.52): yesterday's message
    count (prev_day_msgs), yesterday's new users (the
    new_users_history entry for yesterday), yesterday's AI
    replies (prev_day_ai_replies), and the top command — the same
    counting points as the Stats screen, so the summary can never
    disagree with Stats. "Top command: —" when no command has
    been counted yet."""
    top = top_commands(bot, limit=1)
    top_line = (f"{top[0][0]} ({top[0][1]})" if top else "—")
    return (
        f"📬 Kal ki summary — {bot.get('name')}\n"
        f"Kal messages: {daily_msgs_yesterday(bot)}\n"
        f"Kal naye users: {new_users_yesterday(bot, now=now)}\n"
        f"Kal AI replies: {daily_ai_replies_yesterday(bot)}\n"
        f"Top command: {top_line}"
    )


def due_daily_summaries(store: Store, now=None) -> list:
    """Which bots owe their owner today's summary right now: the
    bot is ON, its daily summary is ON, it has not already been
    sent today (last_summary_date != today's date), and it is
    09:00 IST or later. The "or later" is deliberate — same
    reasoning as due_daily_reports: the 60s loop ticks once a
    minute, so a send that FAILED at 09:00 retries on the next
    tick the same day (the guard is stamped only on a successful
    send — see run_daily_summary_tick), and a bot that came ON
    after 09:00 still gets today's summary instead of waiting a
    whole day. Pure — no mutation."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_ist = now.astimezone(IST)
    if now_ist.hour < DAILY_SUMMARY_HOUR:
        return []
    today = now_ist.strftime("%Y-%m-%d")
    due = []
    for bot in store.data.get("bots", {}).values():
        if not isinstance(bot, dict):
            continue
        if not bot.get("on"):
            continue
        if not is_daily_summary(bot):
            continue
        if bot.get("last_summary_date") == today:
            continue
        due.append(bot)
    return due


async def run_daily_summary_tick(store: Store, now=None) -> int:
    """One daily-summary tick: send every due summary to that
    bot's owner via the child bot's own client (direct DM send —
    the same path run_daily_report_tick uses, NOT
    maybe_send_user_message, which refuses the owner by design),
    then stamp it sent for today. A bot whose client is not
    running is skipped (not stamped) so the summary is retried
    on a later tick the same day. A failed send is also left
    unstamped, so the next tick retries it — only a successful
    send stamps the guard, so the owner gets at most one summary
    a day. An owner who blocked the child bot just fails the send
    (swallowed, never crashes the loop). Returns how many
    summaries were sent."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.astimezone(IST).strftime("%Y-%m-%d")
    sent = 0
    for bot in due_daily_summaries(store, now):
        client = CHILD_CLIENTS.get(bot["id"])
        if client is None:
            continue
        owner_id = bot.get("owner_id")
        if not isinstance(owner_id, int):
            continue
        try:
            await client.send_message(
                owner_id, daily_summary_text(bot, now=now))
        except Exception:
            continue
        bot["last_summary_date"] = today
        store.set_bot(bot)
        log_event(store, bot["id"], "daily summary bheji")
        sent += 1
    return sent


# --------------------------------------------------------------------------
# v1.1.45 — child-bot /remind: a user in a DM asks the child bot to
# remind them later. Reminders live on the bot (bot["reminders"]) and
# are delivered by the existing 60s loop (run_reminder_tick, called
# from schedule_loop) — no new thread, no new loop.
# --------------------------------------------------------------------------

def _as_utc_dt(now=None):
    """A `now` arg as an aware UTC datetime (v1.1.45): None = right
    now, a naive datetime reads as UTC, an epoch float reads as
    UTC. Same convention as run_schedule_tick. Pure."""
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now if now.tzinfo is not None \
            else now.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(now, timezone.utc)


def _reminder_due_dt(rem: dict):
    """One reminder's due time as an aware UTC datetime, or None
    when the stored due_iso is missing/damaged (v1.1.45). A naive
    stored value reads as UTC. Pure."""
    if not isinstance(rem, dict):
        return None
    raw = rem.get("due_iso")
    if not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None \
        else dt.replace(tzinfo=timezone.utc)


POLL_USAGE_TEXT = (
    "🗳️ Poll banane ke liye:\n"
    "/poll Sawal | Option1 | Option2\n"
    "(2–10 options, sawal 300 chars tak, har option 100 chars tak)"
)
POLL_GROUP_ONLY_TEXT = "🗳️ Poll sirf group me banta hai 🙂"


def parse_poll_text(text: str) -> tuple:
    """Parse a /poll command (v1.1.50): /poll Sawal | Option1 |
    Option2 [| ...] — 2–10 options, question ≤300 chars, each
    option ≤100 chars, nothing empty. The @botname mention (if
    any) is stripped like parse_remind_text does. Returns (ok,
    question, options, error): on success error is ""; on
    failure question is "" and options is []. Pure — no network,
    no state."""
    body = (text or "").strip()
    if body.lower().startswith("/poll"):
        body = body[len("/poll"):].strip()
    if body.startswith("@"):
        # "/poll@BotName Sawal | ..." — drop the mention token.
        rest = body.split(None, 1)
        body = rest[1].strip() if len(rest) > 1 else ""
    parts = [p.strip() for p in body.split("|")]
    if len(parts) < 3:  # question + at least 2 options
        return False, "", [], POLL_USAGE_TEXT
    question, options = parts[0], parts[1:]
    if not question:
        return False, "", [], POLL_USAGE_TEXT
    if len(question) > 300:
        return False, "", [], (
            "🗳️ Sawal 300 chars se zyada lamba hai — "
            "chhota sawal likho 🙂")
    if len(options) > 10:
        return False, "", [], (
            "🗳️ Zyada se zyada 10 options ho sakte hain 🙂")
    for opt in options:
        if not opt:
            return False, "", [], POLL_USAGE_TEXT
        if len(opt) > 100:
            return False, "", [], (
                "🗳️ Har option 100 chars tak ka ho — "
                "lamba option chhota karo 🙂")
    return True, question, options, ""


# (v1.1.51) /rps — rock-paper-scissors vs the bot. The three
# moves with their display labels, and every accepted spelling:
# English (stone/paper/scissors + r/p/s) and Hindi
# (patthar/kaagaz/kainchi). Pure — no network, no state.
RPS_MOVES = {
    "stone": "🪨 Stone",
    "paper": "📄 Paper",
    "scissors": "✂️ Scissors",
}
RPS_ALIASES = {
    "stone": "stone", "patthar": "stone", "r": "stone",
    "paper": "paper", "kaagaz": "paper", "p": "paper",
    "scissors": "scissors", "kainchi": "scissors", "s": "scissors",
}
RPS_USAGE_TEXT = (
    "Usage: /rps <stone|paper|scissors>\n"
    "Jaise: /rps stone 🙂 (patthar / kaagaz / kainchi bhi chalega)"
)
# (v1.1.52) /8ball — magic 8-ball answers for every bot. One
# picked at random; the list is fixed Hinglish, never AI, never
# counted. EIGHTBALL_USAGE_TEXT is the reply when no question
# was given.
EIGHTBALL_ANSWERS = [
    "Bilkul! ✅",
    "Haan, pakka 🙂",
    "Lagta to hai 👍",
    "Mushkil lag raha hai 🤔",
    "Abhi nahi bata sakta 🙃",
    "Bilkul nahi 🙅",
    "Kismat tumhare saath hai 🍀",
    "Dobara puchho, phir bataunga 😄",
]
EIGHTBALL_USAGE_TEXT = "/8ball <sawaal> likho 🙂"
# (v1.1.53) /trivia — general-knowledge trivia for every bot.
# (question, answer) pairs; the router rotates through them by
# msg_count (deterministic, like /friend through
# FRIENDSHIP_LINES), so consecutive /trivias differ. The reply
# carries the question AND its answer in one message — no
# argument needed, never counted, never AI.
TRIVIA = [
    ("Bharat ki rajdhani kaun si hai?",
     "New Delhi 🇮🇳"),
    ("Duniya ka sabse bada samundar kaun sa hai?",
     "Pacific Ocean 🌊"),
    ("Kitne rang hote hain indradhanush me?",
     "7 rang 🌈"),
    ("Taj Mahal kis shahar me hai?",
     "Agra 🕌"),
    ("Cricket me ek over me kitni gend hoti hain?",
     "6 gend 🏏"),
    ("Suraj kis disha se ugta hai?",
     "Purab (East) ☀️"),
]
# (v1.1.54) /slots — slot-machine reels for every bot. Three
# random symbols; jackpot when all three match, small win when
# any two match. Never counted, never AI — like /coin.
SLOT_SYMBOLS = ["🍒", "🍋", "⭐", "💎", "🔔", "🍇"]
# (v1.1.54) /calc — safe arithmetic for every bot. Usage hint
# when no expression was given; the evaluator itself (ast only,
# no eval/exec) lives below with the other pure helpers.
CALC_USAGE_TEXT = "/calc <hisab> likho 🙂\nJaise: /calc 2+3*4"


def trivia_reply_text(idx: int) -> str:
    """The /trivia reply (v1.1.53): the idx-th Q+A pair as one
    message — question first, answer right below it. Pure."""
    q, a = TRIVIA[idx % len(TRIVIA)]
    return f"🧠 Trivia: {q}\n\n✅ Jawab: {a}"
# stone beats scissors, scissors beats paper, paper beats stone.
_RPS_BEATS = {"stone": "scissors", "scissors": "paper",
              "paper": "stone"}


def rps_result(user_move: str, bot_move: str) -> str:
    """Rock-paper-scissors outcome (v1.1.51): "win", "lose" or
    "draw" from the USER's side. Unknown moves read as a draw —
    the router only ever passes validated moves, so this is a
    safety net, never the normal path. Pure."""
    if user_move == bot_move:
        return "draw"
    if _RPS_BEATS.get(user_move) == bot_move:
        return "win"
    if _RPS_BEATS.get(bot_move) == user_move:
        return "lose"
    return "draw"


def rps_reply_text(user_move: str, bot_move: str) -> str:
    """The /rps reply (v1.1.51): both moves + win/lose/draw in
    Hinglish. Pure — the router picks the bot's move."""
    result = rps_result(user_move, bot_move)
    line = (f"Tum: {RPS_MOVES.get(user_move, user_move)}\n"
            f"Bot: {RPS_MOVES.get(bot_move, bot_move)}\n")
    if result == "win":
        return line + "🎉 Tum jeet gaye!"
    if result == "lose":
        return line + "😅 Bot jeet gaya — phir try karo!"
    return line + "🤝 Draw ho gaya!"


def spin_slots(rng=None) -> tuple:
    """Spin the slot machine (v1.1.54): three random symbols from
    SLOT_SYMBOLS. `rng` is a random.Random (or the random module)
    — pass a seeded one in tests for a deterministic spin. Pure."""
    r = rng if rng is not None else random
    return tuple(r.choice(SLOT_SYMBOLS) for _ in range(3))


def slots_result_text(symbols) -> str:
    """The /slots reply (v1.1.54): the three reels + the outcome —
    jackpot when all three match, a small win when any two match,
    else a try-again line. No coins, no betting — just fun. Pure."""
    reels = tuple(symbols) if symbols is not None else ()
    if len(reels) != 3:
        reels = ("🍒", "🍒", "🍒")
    line = "🎰 " + " | ".join(reels)
    a, b, c = reels
    if a == b == c:
        return line + "\n🎉 JACKPOT! Teenon ek jaise — kya kismat hai! 🍀"
    if a == b or b == c or a == c:
        return line + "\n😊 Do ek jaise — chhota win! Phir try karo 🎰"
    return line + "\n🙃 Is baar nahi — phir se ghumao! 🎰"


def couple_reply_text(bot: dict, chat_id, date_str: str) -> str:
    """The /couple reply (v1.1.54): today's couple for one group —
    the deterministic pair from pick_couple_pair, seeded on
    "<chat_id>:<IST date>", so the same group sees the same pair
    all day and a different pair tomorrow. Names come from
    bot["users"]; an unknown name reads as its user id. Fewer
    than 2 known group members gets the polite ask-first line.
    Pure."""
    ids = group_users_for(bot, chat_id)
    pair = pick_couple_pair(ids, f"{chat_id}:{date_str}")
    if pair is None:
        return ("💑 Aaj ka couple chunne ke liye group me kam se "
                "kam 2 members ko pehle mujhse baat karni hogi 🙂")
    names = {}
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and isinstance(u.get("id"), int):
            names[str(u["id"])] = (u.get("name") or "").strip() or str(u["id"])
    n1 = names.get(str(pair[0]), str(pair[0]))
    n2 = names.get(str(pair[1]), str(pair[1]))
    try:
        pretty = datetime.strptime(str(date_str), "%Y-%m-%d").strftime("%d %b %Y")
    except (ValueError, TypeError):
        pretty = str(date_str)
    return (f"💑 Aaj ka couple ({pretty}):\n"
            f"{n1} ❤️ {n2}\n\nMubarak ho! 🎉")


def _giveaways(bot: dict) -> dict:
    """bot["giveaways"] as a dict {str(chat_id): giveaway} —
    damaged values read as {} (never crash, never invent a
    giveaway). A giveaway is {"prize": str, "entries": [user_id],
    "started_by": owner_id}. Pure."""
    g = bot.get("giveaways")
    if not isinstance(g, dict):
        return {}
    out = {}
    for key, val in g.items():
        if isinstance(key, str) and isinstance(val, dict):
            out[key] = val
    return out


def giveaway_text(bot: dict, chat_id) -> str:
    """The giveaway announcement text (v1.1.55): prize + entry
    count. No active giveaway in this chat reads as the polite
    "no giveaway" line. Pure."""
    g = _giveaways(bot).get(str(chat_id))
    if not isinstance(g, dict):
        return "🎁 Abhi is group me koi giveaway nahi chal raha 🙂"
    prize = (g.get("prize") or "").strip() or "Surprise"
    n = len([e for e in g.get("entries") or [] if isinstance(e, int)])
    return (f"🎁 **Giveaway — {prize}**\n\n"
            f"Join karne ke liye neeche ✅ Join dabao!\n"
            f"Entries: {n}\n\n"
            "Winner nikaalne ke liye owner /draw likhe.")


def giveaway_markup(chat_id):
    """The giveaway Join keyboard (v1.1.55): one ✅ Join button —
    the callback is "giveaway_join:<chat_id>", handled in the
    child callback handler. Pure."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Join",
                             callback_data=f"giveaway_join:{chat_id}"),
    ]])


def start_giveaway(bot: dict, chat_id, prize: str,
                   user_id: int) -> tuple:
    """Open a giveaway in one group (v1.1.55): the prize is
    required, and only ONE active giveaway per group at a time —
    a second start is refused with a hint to /draw first.
    Returns (ok, text): the announcement text on success. The
    router sends it with giveaway_markup. Pure — the caller
    saves the bot."""
    prize = (prize or "").strip()
    if not prize:
        return False, ("🎁 Giveaway ke liye prize likho — "
                       "/giveaway <prize>\n"
                       "Jaise: /giveaway Free Recharge")
    giveaways = bot.setdefault("giveaways", {})
    if not isinstance(giveaways, dict):
        giveaways = bot["giveaways"] = {}
    if str(chat_id) in giveaways:
        return False, ("🎁 Is group me ek giveaway pehle se chal "
                       "raha hai 🙂 — pehle /draw se winner "
                       "nikalo, phir naya giveaway shuru karo.")
    giveaways[str(chat_id)] = {"prize": prize[:200],
                              "entries": [],
                              "started_by": user_id}
    return True, giveaway_text(bot, chat_id)


def join_giveaway(bot: dict, chat_id, user_id: int) -> tuple:
    """One Join tap (v1.1.55): one entry per user — a second tap
    is a polite "already joined", never a double entry. No
    active giveaway in this chat is a polite no-giveaway line.
    Returns (ok, message) for the callback answer. Pure — the
    caller saves the bot."""
    giveaways = _giveaways(bot)
    g = giveaways.get(str(chat_id))
    if not isinstance(g, dict):
        return False, "Abhi koi giveaway nahi chal raha 🙂"
    entries = g.setdefault("entries", [])
    if not isinstance(entries, list):
        entries = g["entries"] = []
    if user_id in entries:
        return False, "Tum pehle se joined ho 🙂 Good luck!"
    entries.append(user_id)
    # Persist through the live dict when the bot holds one.
    live = bot.get("giveaways")
    if isinstance(live, dict):
        live[str(chat_id)] = g
    return True, (f"✅ Joined! Total entries: {len(entries)}")


def draw_giveaway(bot: dict, chat_id, rng=None) -> tuple:
    """Pick the giveaway winner (v1.1.55): a random entry wins,
    the giveaway closes (deleted from bot["giveaways"]) and the
    announcement text is returned. No giveaway = polite line;
    zero entries = "koi entry nahi" line (the giveaway still
    closes — an empty giveaway is over). `rng` is a
    random.Random (or the random module) so tests can seed it.
    Returns (ok, text). Pure — the caller saves the bot."""
    giveaways = _giveaways(bot)
    g = giveaways.get(str(chat_id))
    if not isinstance(g, dict):
        return False, ("🎁 Is group me koi giveaway nahi chal "
                       "raha — pehle /giveaway se shuru karo.")
    prize = (g.get("prize") or "").strip() or "Surprise"
    entries = [e for e in g.get("entries") or []
               if isinstance(e, int)]
    live = bot.get("giveaways")
    if isinstance(live, dict):
        live.pop(str(chat_id), None)
    if not entries:
        return False, (f"🎁 Giveaway ({prize}) khatam — koi entry "
                       "nahi aayi, isliye koi winner nahi 🙂")
    picker = rng if rng is not None else random
    winner = picker.choice(entries)
    return True, (f"🎉 **Giveaway Winner — {prize}**\n\n"
                  f"Winner: `{winner}`\n"
                  f"Total entries: {len(entries)}\n\n"
                  "Mubarak ho! 🏆 Owner se prize le lo 🙂")


def whois_reply_text(bot: dict, target_id, requester_id) -> str:
    """The /whois reply (v1.1.54): the target's first name, first
    seen (IST date, \"—\" when unknown — pre-v1.1.54 users have no
    first_seen), and message count with this bot (user_msgs).
    The bot owner ALSO sees the Telegram id and the blocked
    status; anyone else never sees an id. An unknown target (the
    bot never met them) gets the polite line. Pure."""
    entry = None
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and u.get("id") == target_id:
            entry = u
            break
    if entry is None:
        return "Is user se main abhi tak mila nahi 🙂"
    name = (entry.get("name") or "").strip() or "—"
    first = entry.get("first_seen")
    if isinstance(first, str):
        try:
            first_text = datetime.strptime(
                first, "%Y-%m-%d").strftime("%d %b %Y")
        except ValueError:
            first_text = "—"
    else:
        first_text = "—"
    count = (bot.get("user_msgs") or {}).get(str(target_id), 0)
    if not isinstance(count, int):
        count = 0
    lines = [f"👤 {name}",
             f"Pehli baar: {first_text}",
             f"Messages: {count}"]
    if requester_id == bot.get("owner_id"):
        lines.append(f"ID: {target_id}")
        lines.append("Blocked: Haan 🚫"
                     if is_bot_user_blocked(bot, target_id)
                     else "Blocked: Nahi ✅")
    return "\n".join(lines)


def _calc_node(node):
    """Evaluate one ast node for /calc (v1.1.54): only + - * / %
    **, unary +/-, and int/float constants are allowed — names,
    calls, attributes, subscripts and everything else raise
    ValueError, so no eval/exec is ever needed. Pure."""
    if isinstance(node, ast.Expression):
        return _calc_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(
                node.value, (int, float)):
            raise ValueError("bad node")
        return node.value
    if isinstance(node, ast.BinOp):
        left = _calc_node(node.left)
        right = _calc_node(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Mod):
            return left % right
        if isinstance(node.op, ast.Pow):
            # Absurd powers (10**10000) would blow up memory/time
            # and the int-to-string digit cap — refuse them.
            if abs(right) > 1000 or abs(left) > 1000000:
                raise OverflowError("pow too big")
            return left ** right
        raise ValueError("bad op")
    if isinstance(node, ast.UnaryOp):
        value = _calc_node(node.operand)
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return +value
        raise ValueError("bad op")
    raise ValueError("bad node")


def calc_eval(expr: str) -> tuple:
    """Evaluate a /calc expression safely (v1.1.54): ast parsing
    ONLY, no eval/exec. Returns (True, number) or (False,
    error-key): \"empty\", \"too_long\" (> CALC_MAX_LEN chars),
    \"zero\" (division by zero) or \"bad\" (anything unparseable or
    not plain arithmetic). Pure."""
    expr = (expr or "").strip()
    if not expr:
        return False, "empty"
    if len(expr) > CALC_MAX_LEN:
        return False, "too_long"
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError, MemoryError):
        return False, "bad"
    try:
        value = _calc_node(tree)
    except ZeroDivisionError:
        return False, "zero"
    except (OverflowError, ValueError, TypeError,
            RecursionError):
        return False, "bad"
    if isinstance(value, complex):
        return False, "bad"
    return True, value


def _calc_format(value) -> str:
    """Format a /calc result (v1.1.54): ints as-is, integral floats
    as ints, other floats rounded to 6 decimals. Pure."""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(round(value, 6))
    return str(value)


def calc_reply_text(expr: str) -> str:
    """The /calc reply (v1.1.54): \"expr = result\", or a friendly
    error — too long, divide by zero, or not plain arithmetic.
    Pure."""
    ok, value = calc_eval(expr)
    if not ok:
        if value == "too_long":
            return ("🧮 Expression bahut lamba hai — "
                    f"max {CALC_MAX_LEN} chars 🙂")
        if value == "zero":
            return "🧮 Zero se divide nahi hota 🙂"
        return ("🧮 Samajh nahi aaya — sirf + - * / % ** ( ) aur "
                "numbers likho.\nJaise: /calc 2+3*4")
    try:
        result = _calc_format(value)
    except (ValueError, OverflowError):
        return "🧮 Jawab bahut bada hai 🙂"
    return f"🧮 {(expr or '').strip()} = {result}"


def parse_block_target(text: str, reply_to_user_id=None,
                       resolved_username_id=None) -> tuple:
    """Parse a /block or /unblock target (v1.1.51): reply to a
    user's message (reply_to_user_id wins), a numeric user id,
    or an @username already resolved to an id by the child
    handler (resolved_username_id — the router is pure, it never
    calls Telegram itself). Returns (user_id_or_None, error):
    on failure user_id is None and error is the reply text.
    Pure — no network, no state."""
    if reply_to_user_id is not None:
        try:
            return int(reply_to_user_id), ""
        except (TypeError, ValueError):
            pass
    parts = (text or "").strip().split()
    cmd_word = parts[0].split("@")[0].lower() if parts else "/block"
    if len(parts) < 2:
        return None, (
            f"Usage: {cmd_word} <user id ya @username>\n"
            f"Ya kisi ke message par reply karke {cmd_word} likho 🙂")
    arg = parts[1].strip()
    if arg.startswith("@"):
        if resolved_username_id is not None:
            try:
                return int(resolved_username_id), ""
            except (TypeError, ValueError):
                pass
        return None, (
            "Username se block nahi ho paya — uske message par "
            "reply karke /block likho, ya user ID bhejo 🙂")
    try:
        return int(arg), ""
    except ValueError:
        return None, (
            f"User ID number me likho — jaise {cmd_word} 123456789 🙂")


def parse_remind_text(text: str) -> tuple:
    """Parse "/remind <minutes> <text>" (v1.1.45): minutes must be
    an int in REMINDER_MIN_MINUTES–REMINDER_MAX_MINUTES, text
    1–MAX_REMINDER_TEXT_LEN chars. The @botname mention (if any)
    is part of the first token, so it never leaks into the
    reminder. Returns (ok, minutes_or_None, text_or_error) —
    the same (ok, ...) shape as parse_feedback_text. Pure."""
    parts = (text or "").strip().split(None, 2)
    if len(parts) < 3 \
            or parts[0].split("@")[0].lower() != "/remind":
        return False, None, (
            "Usage: /remind <minutes> <text>\n"
            "Jaise: /remind 30 paani peena")
    try:
        minutes = int(parts[1])
    except ValueError:
        return False, None, (
            "Minutes number me likho — jaise /remind 30 paani "
            "peena 🙂")
    if minutes < REMINDER_MIN_MINUTES \
            or minutes > REMINDER_MAX_MINUTES:
        return False, None, (
            f"Minutes {REMINDER_MIN_MINUTES}–{REMINDER_MAX_MINUTES} "
            "ke beech likho 🙂")
    rtext = parts[2].strip()
    if not rtext:
        return False, None, (
            "Reminder text khaali hai — /remind 30 paani peena 🙂")
    if len(rtext) > MAX_REMINDER_TEXT_LEN:
        return False, None, (
            f"Reminder text bahut lamba hai ({len(rtext)} chars) — "
            f"max {MAX_REMINDER_TEXT_LEN} chars.")
    return True, minutes, rtext


def prune_bot_reminders(bot: dict, now=None) -> int:
    """Drop damaged + expired reminders (v1.1.45): an entry is
    expired when its due time is more than REMINDER_EXPIRY_HOURS
    in the past — a day-late reminder is useless, and an OFF
    bot's reminders must not pile up. Damaged entries (bad user
    id, empty text, unparseable due, missing id) go too. Returns
    how many were dropped. Pure — the caller saves the bot."""
    now_dt = _as_utc_dt(now)
    expiry = now_dt - timedelta(hours=REMINDER_EXPIRY_HOURS)
    rems = bot.get("reminders") or []
    if not isinstance(rems, list):
        bot["reminders"] = []
        return 0
    kept = []
    for r in rems:
        if not isinstance(r, dict):
            continue
        if not isinstance(r.get("user_id"), int):
            continue
        if not isinstance(r.get("text"), str) or not r["text"].strip():
            continue
        due = _reminder_due_dt(r)
        if due is None or due < expiry:
            continue
        if not isinstance(r.get("id"), str) or not r["id"]:
            continue
        kept.append(r)
    dropped = len(rems) - len(kept)
    if dropped:
        bot["reminders"] = kept
    return dropped


def add_bot_reminder(bot: dict, user_id: int, minutes: int,
                     text: str, now=None) -> tuple:
    """Add one reminder for a user (v1.1.45): at most
    MAX_REMINDERS_PER_USER active ones per user per bot — expired
    ones are pruned first, so a user with 5 stale reminders can
    still add a new one. Stores {"user_id", "text", "due_iso"
    (UTC ISO), "id"} on bot["reminders"] (capped at
    MAX_REMINDERS_PER_BOT overall, oldest first out). Pure — the
    caller saves the bot (the child _route saves after routing).
    Returns (ok, message)."""
    now_dt = _as_utc_dt(now)
    prune_bot_reminders(bot, now=now_dt)
    mine = [r for r in (bot.get("reminders") or [])
            if isinstance(r, dict) and r.get("user_id") == user_id]
    if len(mine) >= MAX_REMINDERS_PER_USER:
        return False, (
            f"Max {MAX_REMINDERS_PER_USER} reminders ek saath — "
            "pehle koi cancel karo (/reminders)")
    ids = {r.get("id") for r in (bot.get("reminders") or [])
           if isinstance(r, dict)}
    rid = "%08x" % random.getrandbits(32)
    while rid in ids:
        rid = "%08x" % random.getrandbits(32)
    rems = bot.setdefault("reminders", [])
    rems.append({
        "user_id": user_id,
        "text": (text or "").strip()[:MAX_REMINDER_TEXT_LEN],
        "due_iso": (now_dt + timedelta(minutes=minutes)).isoformat(),
        "id": rid,
    })
    if len(rems) > MAX_REMINDERS_PER_BOT:
        del rems[:len(rems) - MAX_REMINDERS_PER_BOT]
    return True, (
        f"⏰ Reminder set: {(text or '').strip()} — {minutes} min "
        "baad bhejunga 🙂")


def list_user_reminders(bot: dict, user_id: int,
                        now=None) -> list:
    """The user's ACTIVE reminders (v1.1.45): due in the future
    (or due right now — the tick has not fired yet), soonest
    first. Expired ones are pruned first. Pure — the caller
    saves the bot when anything was pruned."""
    now_dt = _as_utc_dt(now)
    prune_bot_reminders(bot, now=now_dt)
    mine = [r for r in (bot.get("reminders") or [])
            if isinstance(r, dict) and r.get("user_id") == user_id
            and _reminder_due_dt(r) is not None]
    mine.sort(key=_reminder_due_dt)
    return mine


def reminders_list_text(bot: dict, user_id: int, now=None) -> str:
    """The /reminders reply text (v1.1.45): each active reminder
    with minutes left, soonest first; "Koi reminder nahi hai 🙂"
    when there are none. Pure."""
    rems = list_user_reminders(bot, user_id, now=now)
    if not rems:
        return "Koi reminder nahi hai 🙂"
    now_dt = _as_utc_dt(now)
    lines = ["⏰ Tumhare reminders:"]
    for i, r in enumerate(rems, 1):
        due = _reminder_due_dt(r)
        mins = max(0, int((due - now_dt).total_seconds() // 60)) \
            if due is not None else 0
        lines.append(f"{i}. {r['text']} — {mins} min me")
    return "\n".join(lines)


def reminders_markup(bot: dict, user_id: int, now=None):
    """Cancel buttons for /reminders (v1.1.45): one "❌ <text>"
    button per active reminder, callback "remindcancel:<id>"
    (well under the 64-byte callback limit). None when there are
    no active reminders. Pure."""
    rems = list_user_reminders(bot, user_id, now=now)
    if not rems:
        return None
    rows = [[InlineKeyboardButton(
        f"❌ {(r.get('text') or '')[:20]}",
        callback_data=f"remindcancel:{r['id']}")] for r in rems]
    return InlineKeyboardMarkup(rows)


def cancel_bot_reminder(store: Store, bot: dict, user_id: int,
                        rid: str) -> tuple:
    """Cancel one reminder (v1.1.45): only the user who set it can
    cancel it (the callback handler passes query.from_user.id),
    so one user can never cancel another's reminder. Returns
    (ok, message). Saves."""
    rems = bot.get("reminders") or []
    for r in rems:
        if isinstance(r, dict) and r.get("id") == rid \
                and r.get("user_id") == user_id:
            bot["reminders"] = [x for x in rems if x is not r]
            store.set_bot(bot)
            return True, "Reminder hata diya ✅"
    return False, "Reminder nahi mila 🙂"


async def run_reminder_tick(store: Store, now=None) -> int:
    """One reminder tick (v1.1.45): send every due reminder via
    the child bot's own client (a DM to the user who set it),
    then drop it. Runs inside the existing 60s loop — no new
    thread, no new loop. An OFF bot's reminders never fire (same
    as schedules); a bot whose client is not running is skipped
    (not dropped) so the reminder is retried on a later tick. A
    failed send is also kept, so the next tick retries it.
    Expired + damaged entries are pruned on every tick, OFF bots
    included. Returns how many reminders were sent."""
    now_dt = _as_utc_dt(now)
    sent = 0
    for bot in store.data.get("bots", {}).values():
        if not isinstance(bot, dict):
            continue
        changed = prune_bot_reminders(bot, now=now_dt) > 0
        if not bot.get("on"):
            if changed:
                store.set_bot(bot)
            continue
        client = CHILD_CLIENTS.get(bot["id"])
        if client is None:
            if changed:
                store.set_bot(bot)
            continue
        due = [r for r in (bot.get("reminders") or [])
               if isinstance(r, dict)
               and _reminder_due_dt(r) is not None
               and _reminder_due_dt(r) <= now_dt]
        for r in due:
            try:
                await client.send_message(
                    r["user_id"], f"⏰ Reminder: {r['text']}")
            except Exception:
                continue
            bot["reminders"] = [x for x in (bot.get("reminders") or [])
                                if x is not r]
            changed = True
            sent += 1
        if changed:
            store.set_bot(bot)
    return sent


async def send_schedule_now(client, store: Store, bot: dict,
                            index: int) -> tuple:
    """Send one schedule's message RIGHT NOW (v1.1.24 — "Abhi bhejo"
    on the Schedules screen): the same send path as the 60s loop,
    to the bot's known users, failures skipped silently. A PAUSED
    schedule can still be sent manually — the owner asked for it.
    The schedule's next due time and its send-once-per-day record
    (last_sent) are NEVER touched, so the loop still sends it at
    its usual time. (v1.1.38) The last-sent stamp IS set, like the
    loop — an "Abhi bhejo" is a completed send too — but an "Ek
    baar" (once) schedule is NOT auto-paused by a manual send:
    the one shot is only consumed by the loop at its usual time.
    Returns (ok, sent_count, message)."""
    scheds = bot.get("schedules", []) or []
    if not isinstance(index, int) or not 0 <= index < len(scheds):
        return False, 0, "Schedule nahi mila."
    sched = scheds[index]
    if not isinstance(sched, dict):
        return False, 0, "Schedule nahi mila."
    if client is None:
        return False, 0, (
            "Bot abhi OFF hai — schedule nahi bheja 🙂 "
            "Bot ON karo, phir dobara try karo.")
    sent = 0
    # (v1.1.31) The schedule's target decides the recipients —
    # the same helper the 60s loop uses. (v1.1.43) {name} /
    # {date} / {time} are filled per recipient at send time, the
    # same as the loop — so a manual send and a loop send of the
    # same schedule never differ.
    for uid in schedule_recipients(bot, sched):
        try:
            await client.send_message(
                uid, schedule_send_text(bot, sched, uid))
            sent += 1
        except Exception:
            continue
    # (v1.1.37) Count this send too — "Abhi bhejo" counts like
    # the 60s loop, so the "×N baar" line counts both paths.
    sched["sent_count"] = schedule_sent_count(sched) + 1
    # (v1.1.38) Stamp when it sent (IST) — a manual send is a
    # completed send too, so "Aakhri:" updates here as well.
    sched["last_sent_at"] = now_ist_str()
    store.set_bot(bot)
    log_event(store, bot["id"],
              f"schedule abhi bheja ({sched.get('time', '?')}) — "
              f"{sent} users")
    return True, sent, f"{sent} users ko bhej diya ✅"


async def schedule_loop(store: Store, interval: int = 60):
    """Background task (started in amain): tick every `interval`
    seconds forever. Never raises — a failed tick is logged and the
    loop keeps going."""
    while True:
        try:
            await run_schedule_tick(store)
        except Exception as exc:
            log.warning("schedule tick failed: %s", exc)
        # (v1.1.54) Scheduled broadcasts ride the same 60s loop —
        # their own try/except, same as the daily report.
        try:
            await run_scheduled_broadcast_tick(store)
        except Exception as exc:
            log.warning("scheduled broadcast tick failed: %s", exc)
        # (v1.1.41) The daily 21:00 owner report rides the same
        # 60s loop — its own try/except, so a report failure can
        # never stop the schedules (and vice versa).
        try:
            await run_daily_report_tick(store)
        except Exception as exc:
            log.warning("daily report tick failed: %s", exc)
        # (v1.1.52) The daily 09:00 owner summary rides the same
        # 60s loop too — its own try/except, same as the report.
        try:
            await run_daily_summary_tick(store)
        except Exception as exc:
            log.warning("daily summary tick failed: %s", exc)
        # (v1.1.45) Child-bot reminders ride the same 60s loop —
        # their own try/except, same as the daily report.
        try:
            await run_reminder_tick(store)
        except Exception as exc:
            log.warning("reminder tick failed: %s", exc)
        await asyncio.sleep(interval)


# --------------------------------------------------------------------------
# v1.1.8 — custom commands, AI fallback reply, per-user cooldown,
# custom /about text, Owner Panel All Bots overview. Pure helpers
# (no network) so they are easy to test. None of these touch AI keys.
# --------------------------------------------------------------------------

_CUSTOM_CMD_RE = re.compile(r"^/[a-z0-9_]{1,31}$")
# Built-ins a custom command must never shadow: /start + /help (spec),
# plus /about (served from about_text for every bot), /stats (owner-only)
# and /broadcast (owner-only) — a custom one would silently never fire.
# (v1.1.18) /id (every user's own id, works even with AI off) and
# /roll (the Dice Bot's random 1–6 roll, served for every bot) are
# built-ins too, so they are reserved for the same reason.
# (v1.1.33) /time (current IST date + time, served for every bot)
# is a built-in too.
# (v1.1.34) /rules (every bot's rules text, custom when set else
# the default group rules, v1.1.14) is a built-in too — it was
# already served before custom-command lookup, so reserving it
# stops an owner adding a custom /rules that silently never fires.
# (v1.1.45) /remind + /reminders (DM reminders, served for every
# bot) are built-ins too, for the same reason.
# (v1.1.46) /afk, /pin, /unpin, /purge and the group notes
# (/savenote /note /notes /delnote) are built-ins too, for the
# same reason — a custom command with one of these names would
# silently never fire.
RESERVED_COMMANDS = ("/start", "/help", "/about", "/stats", "/broadcast",
                     "/id", "/roll", "/time", "/rules",
                     "/remind", "/reminders",
                     "/afk", "/pin", "/unpin", "/purge",
                     "/savenote", "/note", "/notes", "/delnote",
                     "/report", "/coin", "/poll",
                     # (v1.1.51) /rps + /block + /unblock are
                     # built-ins too, for the same reason — a custom
                     # command with one of these names would
                     # silently never fire.
                     "/rps", "/block", "/unblock",
                     # (v1.1.52) /8ball is a built-in too, for the
                     # same reason — a custom /8ball would silently
                     # never fire. /dice is NOT reserved: a bot
                     # with no dice list and no /dice command still
                     # lets an owner-added custom /dice fire (the
                     # real-dice animation is only the last
                     # fallback — see the router).
                     "/8ball",
                     # (v1.1.53) /trivia is a built-in too, for the
                     # same reason — a custom /trivia would silently
                     # never fire.
                     "/trivia",
                     # (v1.1.54) /slots, /couple, /whois and /calc
                     # are built-ins too, for the same reason — a
                     # custom command with one of these names would
                     # silently never fire.
                     "/slots", "/couple", "/whois", "/calc",
                     # (v1.1.55) /giveaway, /draw, /streak and
                     # /suggest are built-ins too, for the same
                     # reason — a custom command with one of these
                     # names would silently never fire.
                     "/giveaway", "/draw", "/streak", "/suggest")


def validate_custom_command_name(name: str):
    """Validate a custom command name: "/" + 1-31 lowercase letters,
    digits or underscores (2-32 chars total), not a reserved built-in.
    Returns the normalized name or None."""
    name = (name or "").strip()
    if not _CUSTOM_CMD_RE.match(name):
        return None
    if name in RESERVED_COMMANDS:
        return None
    return name


def add_bot_custom_command(store: Store, bot: dict, name: str,
                           reply: str) -> tuple:
    """Add a custom command -> fixed reply (v1.1.8). Max
    MAX_CUSTOM_COMMANDS_PER_BOT per bot, reply
    <= MAX_CUSTOM_COMMAND_REPLY_LEN chars. Returns (ok, message)."""
    name = validate_custom_command_name(name)
    if not name:
        return False, (
            "Command galat hai — '/' se shuru ho, 2–32 chars, sirf "
            "chhote akshar/digits/underscore. /start, /help, /about, "
            "/stats, /broadcast, /id aur /roll reserved hain."
        )
    reply = (reply or "").strip()
    if not reply:
        return False, "Reply khaali hai."
    if len(reply) > MAX_CUSTOM_COMMAND_REPLY_LEN:
        return False, (
            f"Reply bahut lamba hai ({len(reply)} chars) — "
            f"max {MAX_CUSTOM_COMMAND_REPLY_LEN} chars."
        )
    cmds = bot.setdefault("custom_commands", {})
    if name in cmds:
        return False, f"'{name}' pehle se hai — pehle delete karo."
    if len(cmds) >= MAX_CUSTOM_COMMANDS_PER_BOT:
        return False, (
            f"Max {MAX_CUSTOM_COMMANDS_PER_BOT} custom commands allowed — "
            "pehle koi delete karo."
        )
    cmds[name] = reply
    store.set_bot(bot)
    return True, f"Command '{name}' add ho gaya ✅"


def delete_bot_custom_command(store: Store, bot: dict, name: str) -> bool:
    """Delete one custom command by name. Returns False when not found."""
    cmds = bot.get("custom_commands") or {}
    if (name or "").strip() in cmds:
        del cmds[(name or "").strip()]
        store.set_bot(bot)
        return True
    return False


def clear_bot_custom_commands(store: Store, bot: dict) -> int:
    """Clear a child bot's WHOLE custom-commands list (v1.1.34):
    every custom command goes, this bot only — other bots are
    untouched, and nothing else on this bot changes (template
    commands, keywords, stats, users all stay). Same shape as
    clear_all_bot_schedules (v1.1.33). Returns how many commands
    were cleared (0 when there were none). Saves. The caller
    logs the event."""
    cmds = bot.get("custom_commands") or {}
    n = len(cmds) if isinstance(cmds, dict) else 0
    bot["custom_commands"] = {}
    store.set_bot(bot)
    return n


def edit_bot_custom_command_reply(store: Store, bot: dict, name: str,
                                  reply: str) -> tuple:
    """Change one custom command's reply (v1.1.29): the command name
    and its reserved status stay exactly as stored — only the reply
    text changes, so the child bot serves the new reply and the
    command still shows in /help. Same shape as
    edit_bot_keyword_reply (v1.1.21): reply ≤
    MAX_CUSTOM_COMMAND_REPLY_LEN chars (300), empty rejected.
    Returns (ok, message)."""
    reply = (reply or "").strip()
    if not reply:
        return False, "Reply khaali hai."
    if len(reply) > MAX_CUSTOM_COMMAND_REPLY_LEN:
        return False, (
            f"Reply bahut lambi hai ({len(reply)} chars) — "
            f"max {MAX_CUSTOM_COMMAND_REPLY_LEN} chars."
        )
    cmds = bot.get("custom_commands") or {}
    name = (name or "").strip()
    if name not in cmds:
        return False, "Command nahi mila."
    cmds[name] = reply
    store.set_bot(bot)
    return True, f"Command '{name}' ki reply badal gayi ✅"


def set_bot_ai_fallback(store: Store, bot: dict, text: str) -> tuple:
    """Set a bot's custom AI fallback reply (max MAX_AI_FALLBACK_LEN
    chars). Empty text resets to the default polite fallback.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        bot["ai_fallback"] = None
        store.set_bot(bot)
        return True, "Fallback reset ho gaya ✅ (default reply use hoga)"
    if len(text) > MAX_AI_FALLBACK_LEN:
        return False, (
            f"Fallback bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_AI_FALLBACK_LEN} chars."
        )
    bot["ai_fallback"] = text
    store.set_bot(bot)
    return True, "Fallback reply set ho gaya ✅"


def bot_ai_fallback_text(bot: dict) -> str:
    """The fallback a child bot sends when its AI is OFF or the AI call
    errors: the owner's custom text when set, else the default."""
    return (bot.get("ai_fallback") or "").strip() or AI_OFF_FALLBACK


def set_bot_cooldown(store: Store, bot: dict, seconds: int) -> tuple:
    """Set a bot's per-user AI-chat cooldown: Off / 10s / 30s / 60s.
    Returns (ok, message)."""
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return False, "Cooldown galat hai — Off, 10s, 30s ya 60s chuno."
    if seconds not in COOLDOWN_OPTIONS:
        return False, "Cooldown galat hai — Off, 10s, 30s ya 60s chuno."
    bot["cooldown_sec"] = seconds
    store.set_bot(bot)
    label = COOLDOWN_LABELS[seconds]
    return True, (f"Cooldown set ho gaya ✅ ({label})"
                  if seconds else "Cooldown band ho gaya ✅ (Off)")


def cooldown_label(bot: dict) -> str:
    """Human label for a bot's cooldown setting (Off by default)."""
    return COOLDOWN_LABELS.get(bot.get("cooldown_sec") or 0, "Off")


_COOLDOWN_LAST = {}  # (bot_id, user_id) -> last AI-chat time (in-memory)


def cooldown_blocked(bot: dict, user_id: int, now: float = None) -> bool:
    """True when this user is still inside the bot's AI-chat cooldown.
    A blocked check does NOT move the timestamp, so the window is not
    extended by spamming; an allowed check records `now` (default:
    time.time()). Cooldown 0 (Off) never blocks. Pure + in-memory —
    nothing is persisted."""
    secs = int(bot.get("cooldown_sec") or 0)
    if secs <= 0:
        return False
    now = time.time() if now is None else now
    key = (bot.get("id"), user_id)
    last = _COOLDOWN_LAST.get(key)
    if last is not None and now - last < secs:
        return True
    _COOLDOWN_LAST[key] = now
    return False


def set_bot_about_text(store: Store, bot: dict, text: str) -> tuple:
    """Set a bot's custom /about text (max MAX_ABOUT_LEN chars).
    Empty text resets to the default about line.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        bot["about_text"] = None
        store.set_bot(bot)
        return True, "About reset ho gaya ✅ (default text use hoga)"
    if len(text) > MAX_ABOUT_LEN:
        return False, (
            f"About bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_ABOUT_LEN} chars."
        )
    bot["about_text"] = text
    store.set_bot(bot)
    return True, "About text set ho gaya ✅"


def bot_about_text(bot: dict) -> str:
    """The /about reply for any child bot: the owner's custom text
    when set, else the default line."""
    return (bot.get("about_text") or "").strip() or DEFAULT_ABOUT_TEXT


def all_bots_overview_text(store: Store) -> str:
    """Owner Panel All Bots overview (v1.1.8): read-only summary of
    every child bot — name, ON/OFF, user count, message count."""
    bots = list(store.data.get("bots", {}).values())
    lines = [f"🤖 **All Bots — Overview**\n",
             f"Total bots: {len(bots)}\n"]
    for b in bots[:50]:
        lines.append(
            f"{'🟢' if b.get('on') else '🔴'} {b.get('name')} "
            f"(@{b.get('username')})\n"
            f"   Users: {len(b.get('users', []))} | "
            f"Messages: {b.get('msg_count', 0)}")
    if len(bots) > 50:
        lines.append(f"\n...aur {len(bots) - 50} bots")
    if not bots:
        lines.append("Abhi koi bot nahi hai.")
    return "\n".join(lines)


def all_schedules_text(store: Store) -> str:
    """Owner Panel all-schedules overview (v1.1.29): read-only list
    of every child bot's schedules — bot display name, time
    (HH:MM), repeat label, ▶️ active / ⏸️ paused, message
    truncated to 40 chars. Capped at 30 rows with an "…aur N
    schedules" line. Stored state only — no network calls, no
    editing from this screen (editing stays in My Bots →
    Schedule). Empty when no schedule exists anywhere."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for sched in b.get("schedules", []) or []:
            if isinstance(sched, dict):
                rows.append((b, sched))
    # (v1.1.32) Earliest time first (then bot name) — same order
    # as the per-bot Schedules screen.
    rows.sort(key=lambda bs: (schedule_sort_key(bs[1]),
                              bot_display_name(bs[0])))
    lines = [f"⏰ **Saare schedules**\n",
             f"Total schedules: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi schedule nahi hai 🙂")
        return "\n".join(lines)
    for b, sched in rows[:30]:
        enabled = sched.get("enabled", True) is not False
        state = "▶️ Active" if enabled else "⏸️ Paused"
        msg = (sched.get("text") or "")[:40]
        lines.append(
            f"• {bot_display_name(b)} — {sched.get('time', '?')} "
            f"({schedule_repeat_label(sched)}) {state}\n"
            f"  {msg}")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} schedules")
    return "\n".join(lines)


def all_reminders_text(store: Store, now=None) -> str:
    """Owner Panel all-reminders overview (v1.1.47): read-only list
    of every child bot's ACTIVE /remind reminders — bot display
    name, user name + id, minutes left, text truncated to 40
    chars. Capped at 30 rows with an "…aur N reminders" line,
    same cap pattern as all_schedules_text (v1.1.29). Stored state
    only — no network calls, no editing from this screen (editing
    stays in the child bot: /reminders). Reminders are read from
    bot["reminders"] exactly as /remind stored them (v1.1.45):
    {"user_id", "text", "due_iso", "id"} — minutes left is computed
    from due_iso, no new storage field. A reminder counts as active
    while its due time is not yet expired (the same
    REMINDER_EXPIRY_HOURS window prune_bot_reminders uses, so this
    can never disagree with the child bot's own /reminders list).
    Empty when no active reminder exists anywhere."""
    now_dt = _as_utc_dt(now)
    expiry = now_dt - timedelta(hours=REMINDER_EXPIRY_HOURS)
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        names = {}
        for u in b.get("users", []) or []:
            if isinstance(u, dict) and isinstance(u.get("id"), int):
                names[u["id"]] = (u.get("name") or "—").strip() or "—"
            elif isinstance(u, int):
                names[u] = "—"
        for rem in b.get("reminders", []) or []:
            if not isinstance(rem, dict):
                continue
            due = _reminder_due_dt(rem)
            if due is None or due < expiry:
                continue
            rows.append((b, rem, due,
                         names.get(rem.get("user_id"), "—")))
    rows.sort(key=lambda brdn: (bot_display_name(brdn[0]), brdn[2]))
    lines = [f"⏰ **Saare reminders**\n",
             f"Total reminders: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi reminder nahi hai 🙂")
        return "\n".join(lines)
    for b, rem, due, uname in rows[:30]:
        remaining = int((due - now_dt).total_seconds() // 60)
        when = "abhi" if remaining <= 0 else f"{remaining} min"
        text = (rem.get("text") or "")[:40]
        lines.append(
            f"• {bot_display_name(b)} — {uname} (`{rem.get('user_id')}`) "
            f"{when}\n"
            f"  {text}")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} reminders")
    return "\n".join(lines)


def all_broadcasts_text(store: Store) -> str:
    """Owner Panel all-broadcasts overview (v1.1.49): read-only
    list of the LATEST per-bot broadcast for every child bot —
    bot display name + IST time + target + sent count, read from
    each bot's existing broadcast_history exactly as
    record_bot_broadcast stored it (v1.1.16/v1.1.27: {"time",
    "sent", "target"} — no new storage field, no new counting).
    One row per bot that ever broadcast, sorted by bot name;
    capped at 30 rows with an "…aur N broadcasts" line, same cap
    pattern as all_reminders_text (v1.1.47). Stored state only —
    no network calls, no editing from this screen (broadcasting
    stays in My Bots -> Broadcast). Empty when no bot ever
    broadcast."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        history = b.get("broadcast_history") or []
        if not isinstance(history, list) or not history:
            continue
        latest = history[-1]
        if not isinstance(latest, dict):
            continue
        rows.append((b, latest))
    rows.sort(key=lambda bb: bot_display_name(bb[0]))
    lines = [f"📣 **Saare broadcasts**\n",
             f"Total broadcasts: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi broadcast nahi hua 🙂")
        return "\n".join(lines)
    for b, entry in rows[:30]:
        lines.append(
            f"• {bot_display_name(b)} — {entry.get('time', '?')} — "
            f"{entry.get('target', 'All users')}: "
            f"{entry.get('sent', 0)} users")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} broadcasts")
    return "\n".join(lines)


def all_pending_scheduled_broadcasts(store: Store) -> list:
    """Every child bot's PENDING scheduled broadcasts (v1.1.55):
    [(bot, entry)] sorted by bot display name, then scheduled
    IST time. The shared source for the overview text and its
    Cancel keyboard, so the two can never disagree. Pure."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for e in scheduled_broadcasts(b):
            if isinstance(e, dict) and not e.get("sent"):
                rows.append((b, e))
    rows.sort(key=lambda be: (bot_display_name(be[0]),
                              be[1].get("send_at", "")))
    return rows


def all_scheduled_broadcasts_text(store: Store) -> str:
    """Owner Panel all-scheduled-broadcasts overview (v1.1.55):
    every child bot's pending scheduled broadcasts — bot display
    name, text preview truncated to 40 chars, scheduled IST time.
    Capped at 30 rows with an "…aur N" line, same cap pattern as
    all_schedules_text (v1.1.29). Stored state only — no network
    calls. Cancelling happens from this screen's Cancel buttons
    (panelsbc_del:), which reuse cancel_scheduled_broadcast.
    Empty state: "Koi scheduled broadcast nahi hai." Pure."""
    rows = all_pending_scheduled_broadcasts(store)
    lines = [f"⏰ **Saare scheduled broadcasts**\n",
             f"Total pending: {len(rows)}\n"]
    if not rows:
        lines.append("Koi scheduled broadcast nahi hai.")
        return "\n".join(lines)
    for b, e in rows[:30]:
        lines.append(
            f"• {bot_display_name(b)} — {e.get('send_at', '?')}:\n"
            f"  {(e.get('text') or '')[:40]}")
    if len(rows) > 30:
        lines.append(
            f"\n…aur {len(rows) - 30} scheduled broadcasts")
    return "\n".join(lines)


def all_scheduled_broadcasts_kb(store: Store):
    """Cancel keyboard for the all-scheduled-broadcasts overview
    (v1.1.55): one Cancel button per pending entry — the callback
    is "panelsbc_del:<bot_id>:<entry_id>", the same cancel path
    the per-bot broadcast screen uses (cancel_scheduled_broadcast,
    via the bbcsched_del: handler's shape). Capped at 30 buttons
    (the text cap), plus Back. Pure."""
    rows = []
    for b, e in all_pending_scheduled_broadcasts(store)[:30]:
        label = (f"❌ {bot_display_name(b)} — "
                 f"{e.get('send_at', '?')}")
        rows.append([_btn(
            label[:60],
            f"panelsbc_del:{b['id']}:{e.get('id', '')}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def all_notes_text(store: Store) -> str:
    """Owner Panel all-notes overview (v1.1.50): read-only list
    of every child bot's saved group notes — bot display name,
    note name, text truncated to 40 chars. Capped at 30 rows with
    an "…aur N notes" line, same cap pattern as
    all_schedules_text (v1.1.29). Stored state only — no network
    calls, no editing from this screen (editing stays in the
    child bot: /savenote / /delnote). Empty when no note exists
    anywhere."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        notes = b.get("notes")
        if not isinstance(notes, dict):
            continue
        for name, text in notes.items():
            if isinstance(name, str):
                rows.append((b, name, text))
    rows.sort(key=lambda bnt: (bot_display_name(bnt[0]), bnt[1]))
    lines = [f"📝 **Saare notes**\n",
             f"Total notes: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi note nahi hai 🙂")
        return "\n".join(lines)
    for b, name, text in rows[:30]:
        lines.append(
            f"• {bot_display_name(b)} — `{name}` → "
            f"{(text or '')[:40]}")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} notes")
    return "\n".join(lines)


def all_groups_text(store: Store) -> str:
    """Owner Panel all-groups overview (v1.1.41): read-only list
    of every child bot's tracked groups — bot display name +
    group id. Capped at 30 rows with an "…aur N groups" line,
    same cap pattern as all_schedules_text (v1.1.29). Stored
    state only — no network calls, no editing from this screen
    (editing stays in My Bots → Groups). Empty when no bot
    tracks any group."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for gid in bot_group_ids(b):
            rows.append((b, gid))
    # Bot name first, then group id — same stable order as the
    # per-bot Groups screen is newest-first per bot, but this
    # overview sorts across bots, like all_keywords_text does.
    rows.sort(key=lambda bg: (bot_display_name(bg[0]), bg[1]))
    lines = [f"👥 **Saare groups**\n",
             f"Total groups: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi group nahi hai 🙂")
        return "\n".join(lines)
    for b, gid in rows[:30]:
        lines.append(f"• {bot_display_name(b)} — `{gid}`")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} groups")
    return "\n".join(lines)


def all_users_text(store: Store) -> str:
    """Owner Panel all-users overview (v1.1.42): read-only list
    of every known user across all child bots — bot display name,
    user name + id. Capped at 30 rows with an "…aur N users"
    line, same cap pattern as all_groups_text (v1.1.41). Stored
    state only — no network calls, no editing from this screen
    (editing stays in My Bots → Users). Empty when no bot knows
    any user. NOTE: this is the child-bot users overview — the
    older "👥 Users" panel screen lists the MASTER bot's users
    (store.data["users"]) instead, a different list."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for u in b.get("users", []) or []:
            if isinstance(u, dict):
                uid = u.get("id")
                name = (u.get("name") or "—").strip() or "—"
            else:
                uid = u
                name = "—"
            rows.append((b, name, uid))
    # Bot name first, then user name — same stable order as the
    # per-bot Users screen is first-seen per bot, but this
    # overview sorts across bots, like all_groups_text does.
    rows.sort(key=lambda bnu: (bot_display_name(bnu[0]),
                               str(bnu[1]).lower(), str(bnu[2])))
    lines = [f"👥 **Saare users**\n",
             f"Total users: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi user nahi hai 🙂")
        return "\n".join(lines)
    for b, name, uid in rows[:30]:
        lines.append(f"• {bot_display_name(b)} — {name} (`{uid}`)")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} users")
    return "\n".join(lines)


def all_keywords_text(store: Store) -> str:
    """Owner Panel all-keywords overview (v1.1.34): read-only list
    of every child bot's keywords — bot display name, "keyword →
    reply" preview (reply truncated to 40 chars). Capped at 30
    rows with an "…aur N keywords" line, same cap pattern as
    all_schedules_text (v1.1.29). Stored state only — no network
    calls, no editing from this screen (editing stays in My Bots
    → Keywords). Empty when no keyword exists anywhere."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for word, reply in (b.get("keywords") or {}).items():
            if isinstance(word, str):
                rows.append((b, word, reply))
    # Bot name first, then keyword — same stable order as the
    # per-bot Keywords screen (sorted keywords per bot).
    rows.sort(key=lambda bwr: (bot_display_name(bwr[0]), bwr[1]))
    lines = [f"🔑 **Saare keywords**\n",
             f"Total keywords: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi keyword nahi hai 🙂")
        return "\n".join(lines)
    for b, word, reply in rows[:30]:
        lines.append(
            f"• {bot_display_name(b)} — `{word}` → "
            f"{(reply or '')[:40]}")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} keywords")
    return "\n".join(lines)


def all_custom_commands_text(store: Store) -> str:
    """Owner Panel all-custom-commands overview (v1.1.34): read-only
    list of every child bot's custom commands — bot display name,
    "/cmd → reply" preview (reply truncated to 40 chars). Capped
    at 30 rows with an "…aur N commands" line, same cap pattern
    as all_schedules_text (v1.1.29). Stored state only — no
    network calls, no editing from this screen (editing stays in
    My Bots → Commands). Template commands are NOT listed here —
    only owner-added custom commands. Empty when none exist."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for name, reply in (b.get("custom_commands") or {}).items():
            if isinstance(name, str):
                rows.append((b, name, reply))
    rows.sort(key=lambda bnr: (bot_display_name(bnr[0]), bnr[1]))
    lines = [f"📝 **Saare custom commands**\n",
             f"Total custom commands: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi custom command nahi hai 🙂")
        return "\n".join(lines)
    for b, name, reply in rows[:30]:
        lines.append(
            f"• {bot_display_name(b)} — `{name}` → "
            f"{(reply or '')[:40]}")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} commands")
    return "\n".join(lines)


def all_banned_words_text(store: Store) -> str:
    """Owner Panel all-banned-words overview (v1.1.35): read-only
    list of every child bot's banned words — bot display name +
    word. Capped at 30 rows with an "…aur N banned words" line,
    same cap pattern as all_keywords_text (v1.1.34). Stored state
    only — no network calls, no editing from this screen (editing
    stays in My Bots → Banned words). Empty when no banned word
    exists anywhere."""
    rows = []
    for b in store.data.get("bots", {}).values():
        if not isinstance(b, dict):
            continue
        for word in (b.get("banned_words") or []):
            if isinstance(word, str):
                rows.append((b, word))
    # Bot name first, then word — same stable order as the
    # per-bot Banned words screen (sorted words per bot).
    rows.sort(key=lambda bw: (bot_display_name(bw[0]), bw[1]))
    lines = [f"🚫 **Saare banned words**\n",
             f"Total banned words: {len(rows)}\n"]
    if not rows:
        lines.append("Abhi koi banned word nahi hai 🙂")
        return "\n".join(lines)
    for b, word in rows[:30]:
        lines.append(f"• {bot_display_name(b)} — `{word}`")
    if len(rows) > 30:
        lines.append(f"\n…aur {len(rows) - 30} banned words")
    return "\n".join(lines)


def all_ai_keys_text(store: Store) -> str:
    """Owner Panel all-AI-keys overview (v1.1.36): read-only list
    of every child bot's AI key status — bot display name + which
    provider's key is set (first provider in AI_PROVIDER_ORDER
    with a usable key) with only its LAST 4 chars, or "❌ nahi
    hai" when no provider key is set. Capped at 50 rows with an
    "…aur N bots" line, same cap pattern as bots_health_text
    (v1.1.28). Stored state only — no network calls, no editing
    from this screen (editing stays in My Bots → AI Key). The full
    key is NEVER displayed or logged — bot_ai_key_masked is the
    only key display, and only its last-4 part is used here. The
    MASTER's keys are never read here — bot_ai_key reads
    bot["ai_keys"] only."""
    bots = [b for b in store.data.get("bots", {}).values()
            if isinstance(b, dict)]
    bots.sort(key=lambda b: bot_display_name(b))
    lines = [f"🔑 **Saare AI keys**\n",
             f"Total bots: {len(bots)}\n"]
    if not bots:
        lines.append("Abhi koi bot nahi hai.")
        return "\n".join(lines)
    for b in bots[:50]:
        provider = next(
            (p for p in AI_PROVIDER_ORDER if bot_ai_key(b, p)), None)
        if provider:
            key = bot_ai_key(b, provider)
            lines.append(
                f"• {bot_display_name(b)} — ✅ "
                f"{AI_PROVIDERS[provider]['label']} set (…{key[-4:]})")
        else:
            lines.append(f"• {bot_display_name(b)} — ❌ nahi hai")
    if len(bots) > 50:
        lines.append(f"\n…aur {len(bots) - 50} bots")
    return "\n".join(lines)


def all_ai_models_text(store: Store) -> str:
    """Owner Panel all-AI-models overview (v1.1.38): read-only list
    of every child bot's AI model pick — bot display name + picked
    model label, or "Auto (default)" when the bot has no pick and
    uses the master's default model, + AI ON/OFF. Capped at 50
    rows with an "…aur N bots" line, same cap pattern as
    all_ai_keys_text (v1.1.36). Stored state only — no network
    calls, no editing from this screen (editing stays in My Bots
    → AI Model). NOTE on the brief: the briefed "Saare schedules"
    overview already existed (all_schedules_text, v1.1.29 — same
    bot + time + repeat + target + state shape), so it was NOT
    rebuilt; this AI-models overview replaces it. No keys are
    shown here — only the public model label, never a key value."""
    bots = [b for b in store.data.get("bots", {}).values()
            if isinstance(b, dict)]
    bots.sort(key=lambda b: bot_display_name(b))
    lines = [f"🧠 **Saare AI models**\n",
             f"Total bots: {len(bots)}\n"]
    if not bots:
        lines.append("Abhi koi bot nahi hai.")
        return "\n".join(lines)
    for b in bots[:50]:
        model = get_bot_ai_model(b)
        label = _bot_model_label(model) if model else "Auto (default)"
        ai = "ON" if is_bot_ai_enabled(b) else "OFF"
        lines.append(f"• {bot_display_name(b)} — {label} (AI {ai})")
    if len(bots) > 50:
        lines.append(f"\n…aur {len(bots) - 50} bots")
    return "\n".join(lines)


def bots_health_text(store: Store) -> str:
    """Owner Panel Bots health check (v1.1.28): read-only health
    line per child bot — 🟢 ON / 🔴 OFF, users, messages, last
    message time (or "—"). Stored state only — no network calls,
    nothing is started or stopped. Same 50-bot cap pattern as the
    All Bots overview."""
    bots = list(store.data.get("bots", {}).values())
    lines = [f"🏥 **Bots health check**\n",
             f"Total bots: {len(bots)}\n"]
    for b in bots[:50]:
        lines.append(
            f"{'🟢' if b.get('on') else '🔴'} {b.get('name')} "
            f"(@{b.get('username')})\n"
            f"   Users: {len(b.get('users', []))} | "
            f"Messages: {b.get('msg_count', 0)} | "
            f"Last msg: {last_msg_text(b)}")
    if len(bots) > 50:
        lines.append(f"\n...aur {len(bots) - 50} bots")
    if not bots:
        lines.append("Abhi koi bot nahi hai.")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# v1.1.9 — per-bot top-commands analytics (see record_bot_message /
# top_commands above), per-bot new-user alert, per-bot reset stats,
# per-bot welcome on/off toggle, Owner Panel broadcast history.
# Pure helpers (no network, except the alert send) so they are easy to
# test. None of these touch AI keys.
# --------------------------------------------------------------------------

def default_welcome_text(bot: dict) -> str:
    """The built-in default greeting for a child bot — the same text a
    new bot is created with. Used for /start (and the group welcome)
    when the owner's custom welcome is switched OFF."""
    return (f"Namaste! Main {bot.get('name', 'Bot')} hoon 🙂 "
            "/help likho.")


def is_welcome_enabled(bot: dict) -> bool:
    """True unless the owner switched this bot's custom welcome OFF.
    Bots created before v1.1.9 have no field — they read as ON."""
    return bot.get("welcome_enabled", True) is not False


def set_welcome_enabled(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's custom welcome on/off and save. OFF means
    /start and the group welcome use the built-in default greeting;
    the custom text stays saved and comes back when switched ON."""
    bot["welcome_enabled"] = bool(on)
    store.set_bot(bot)


def is_new_user_alert_enabled(bot: dict) -> bool:
    """True unless the owner switched this bot's new-user alert OFF.
    Bots created before v1.1.9 have no field — they read as ON."""
    return bot.get("new_user_alert", True) is not False


def set_new_user_alert(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's new-user alert on/off and save."""
    bot["new_user_alert"] = bool(on)
    store.set_bot(bot)


async def maybe_send_new_user_alert(client, bot: dict, user_id: int,
                                    name: str = "", is_new: bool = False,
                                    ) -> bool:
    """DM the OWNER (OWNER_ID) when a user messages a child bot for the
    FIRST time (v1.1.9): new user's name + id + which bot. The caller
    passes the client to send from — in production the master bot's
    client, so the DM comes from the master bot (the owner always
    talks to it). Returns False (and never raises) when there is
    nothing to alert about: not a first message, alert switched OFF,
    or the bot's own owner messaging their own bot. A failed send
    (e.g. the owner never started the bot that would send it) is also
    swallowed — the alert is best-effort, never a crash."""
    if not is_new:
        return False
    if not is_new_user_alert_enabled(bot):
        return False
    if user_id == bot.get("owner_id"):
        return False
    if client is None:
        return False
    text = (
        f"🔔 Naya user — {bot.get('name')} (@{bot.get('username')})\n"
        f"{(name or '—').strip() or '—'} (`{user_id}`) ne pehli baar "
        "message kiya."
    )
    try:
        await client.send_message(OWNER_ID, text)
        return True
    except Exception:
        return False


def reset_bot_stats(store: Store, bot: dict) -> str:
    """Reset a child bot's stats only (v1.1.9): msg_count, cmd_count
    and cmd_counts go back to 0/empty. (v1.1.23) The AI-replies
    count goes back to 0 too. (v1.1.48) Today's AI replies go back
    to 0 too — same as ai_replies, so "Aaj AI replies" reads 0
    after a reset. (v1.1.25) The AI-errors count goes
    back to 0 too. (v1.1.26) The DM/group split goes back to 0 too.
    (v1.1.28) The hour buckets go back to all zeros too — and
    since the v1.1.27 hour_msgs buckets were MERGED into
    hour_counts, resetting the one canonical field resets BOTH
    hour lines ("Sabse active hour" and "Peak hour") at once, so
    they can never disagree after a reset. (v1.1.30) The weekday
    buckets go back to all zeros too — same reason, so the
    "Sabse busy din" line resets with the rest of Stats.
    (v1.1.24) Monthly counts are NOT reset — same precedent as daily_msgs
    (daily/weekly/monthly buckets roll on their own). (v1.1.37)
    The daily per-user counts (daily_user_msgs) ARE reset — the
    briefed behaviour: a reset zeroes today's leaderboard, so the
    "Aaj ka sabse active user" line reads "—" right after. Users,
    keywords, commands, schedules and everything else are
    untouched. Saves and returns the confirmation text."""
    bot["msg_count"] = 0
    bot["cmd_count"] = 0
    bot["cmd_counts"] = {}
    # (v1.1.49) The per-custom-command counts go back to empty
    # too — mirrors cmd_counts above, so the "Sabse popular
    # command" line reads "—" right after a reset.
    bot["command_uses"] = {}
    bot["ai_replies"] = 0
    # (v1.1.48) Today's AI replies go back to 0 too — mirrors
    # ai_replies above: a reset zeroes today's AI count, so the
    # "Aaj AI replies" line reads 0 right after.
    bot["daily_ai_replies"] = {
        "date": datetime.now(IST).strftime("%Y-%m-%d"),
        "count": 0,
    }
    bot["ai_errors"] = 0
    bot["dm_msgs"] = 0
    bot["group_msgs"] = 0
    # (v1.1.43) The per-group counts go back to empty too, so the
    # "Sabse active group" line reads "—" after a reset.
    bot["per_group_msgs"] = {}
    # (v1.1.28) The hour buckets go back to all zeros too.
    # (v1.1.17's hour_counts was NOT reset before — same precedent
    # as daily_msgs — but the v1.1.28 merge makes it the single
    # canonical field, so it IS reset now, and both hour lines
    # agree. Deliberate change, documented in the v1.1.28 notes.)
    bot["hour_counts"] = [0] * 24
    # (v1.1.30) The weekday buckets go back to all zeros too, so
    # the "Sabse busy din" line resets with the rest of Stats.
    bot["weekday_msgs"] = [0] * 7
    # (v1.1.37) Today's per-user counts go back to empty too, so
    # the "Aaj ka sabse active user" line reads "—" after a reset.
    bot["daily_user_msgs"] = {}
    store.set_bot(bot)
    return "Stats reset kar diye ✅"


def record_broadcast_history(store: Store, target_label: str,
                             sent: int, now=None) -> None:
    """Record one owner broadcast (v1.1.9) in
    data["broadcast_history"]: IST time, target label, sent count.
    Only the 5 most recent are kept. Pure storage — the caller saves
    via the store."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    history = store.data.setdefault("broadcast_history", [])
    history.append({
        "ts": now.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
        "target": str(target_label),
        "sent": int(sent),
    })
    del history[:-MAX_BROADCAST_HISTORY]
    store.save()


def broadcast_history_text(store: Store) -> str:
    """Owner Panel broadcast history (v1.1.9): the last 5 owner
    broadcasts, newest first — time (IST), target, sent count."""
    history = store.data.get("broadcast_history", []) or []
    lines = ["📜 **Broadcast history**\n"]
    if not history:
        lines.append("Koi broadcast abhi tak nahi hua.")
        return "\n".join(lines)
    for entry in reversed(history):
        lines.append(
            f"• {entry.get('ts', '?')} — {entry.get('target', '?')}: "
            f"{entry.get('sent', 0)} users")
    return "\n".join(lines)


def broadcast_templates(store: Store) -> list:
    """The owner's saved broadcast templates (v1.1.24):
    data["broadcast_templates"] — a list of message strings, at most
    MAX_BROADCAST_TEMPLATES. A damaged value reads as [] — old
    stores read as [] too."""
    templates = store.data.get("broadcast_templates")
    if not isinstance(templates, list):
        return []
    return [t for t in templates
            if isinstance(t, str) and t.strip()
            and len(t) <= MAX_BROADCAST_TEMPLATE_LEN
            ][:MAX_BROADCAST_TEMPLATES]


def add_broadcast_template(store: Store, text: str) -> tuple:
    """Save one broadcast draft as a template (v1.1.24): max
    MAX_BROADCAST_TEMPLATES templates, each ≤
    MAX_BROADCAST_TEMPLATE_LEN chars, exact duplicates rejected.
    Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        return False, "Template khaali hai — kuch likho 🙂"
    if len(text) > MAX_BROADCAST_TEMPLATE_LEN:
        return False, (
            f"Template bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_BROADCAST_TEMPLATE_LEN} chars."
        )
    templates = broadcast_templates(store)
    if text in templates:
        return False, "Ye template pehle se save hai 🙂"
    if len(templates) >= MAX_BROADCAST_TEMPLATES:
        return False, (
            f"Max {MAX_BROADCAST_TEMPLATES} templates allowed — "
            "pehle koi delete karo.")
    templates.append(text)
    store.data["broadcast_templates"] = templates
    store.save()
    return True, (
        f"Template save ho gaya ✅ "
        f"({len(templates)}/{MAX_BROADCAST_TEMPLATES})")


def delete_broadcast_template(store: Store, index: int) -> bool:
    """Delete one broadcast template by index (v1.1.24). Returns
    False when the index does not exist."""
    templates = broadcast_templates(store)
    if not isinstance(index, int) or not 0 <= index < len(templates):
        return False
    del templates[index]
    store.data["broadcast_templates"] = templates
    store.save()
    return True


def record_activity(store: Store, bot_name: str, text: str,
                    now=None) -> None:
    """Record one event in the Owner Panel activity feed (v1.1.18):
    {time IST, bot, text}, newest first, capped at
    MAX_ACTIVITY_ENTRIES. Pure storage — the caller saves via the
    store. A damaged activity list is reset to empty first."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    entries = store.data.get("activity")
    if not isinstance(entries, list):
        entries = store.data["activity"] = []
    entries.insert(0, {
        "time": now.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
        "bot": str(bot_name or "—"),
        "text": str(text),
    })
    del entries[MAX_ACTIVITY_ENTRIES:]
    store.save()


def activity_feed_text(store: Store) -> str:
    """Owner Panel activity feed (v1.1.18): the last 20 recorded
    events, newest first — time (IST) + bot + text per line.
    Empty state when nothing has been recorded yet."""
    entries = store.data.get("activity") or []
    lines = ["📜 **Activity**\n"]
    if not entries:
        lines.append("Abhi koi activity nahi hai.")
        return "\n".join(lines)
    for entry in entries:
        lines.append(
            f"• {entry.get('time', '?')} — {entry.get('bot', '?')}: "
            f"{entry.get('text', '')}")
    return "\n".join(lines)


def record_ai_error(store: Store, bot: dict, error: str,
                    now=None) -> None:
    """Record one failed child-bot AI-chat call in the Owner Panel
    recent-errors list (v1.1.26): {time IST, bot, error short},
    newest first, capped at MAX_RECENT_AI_ERRORS. The error text is
    truncated to MAX_AI_ERROR_TEXT_LEN chars — the full error (which
    could contain request details) is never stored or logged, and
    keys are never in it (the chain only returns short error
    strings). Pure storage — the caller saves via the store. A
    damaged list is reset to empty first."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    entries = store.data.get("recent_ai_errors")
    if not isinstance(entries, list):
        entries = store.data["recent_ai_errors"] = []
    entries.insert(0, {
        "time": now.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
        "bot": str((bot or {}).get("name") or "—"),
        "error": str(error or "AI error")[:MAX_AI_ERROR_TEXT_LEN],
    })
    del entries[MAX_RECENT_AI_ERRORS:]
    store.save()


def recent_ai_errors_text(store: Store) -> str:
    """Owner Panel recent AI errors (v1.1.26): the last 5 failed
    child-bot AI-chat calls, newest first — time (IST) + bot +
    short error per line. Empty state when nothing failed yet."""
    entries = store.data.get("recent_ai_errors") or []
    lines = ["⚠️ **Recent AI errors**\n"]
    if not entries:
        lines.append("Abhi koi AI error nahi hai 🙂")
        return "\n".join(lines)
    for entry in entries:
        lines.append(
            f"• {entry.get('time', '?')} — {entry.get('bot', '?')}: "
            f"{entry.get('error', '')}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# v1.1.10 — custom /help text, per-bot restart, per-bot block/unblock,
# child-bot /feedback, messages-today stats. Pure helpers (no network)
# except the two async senders, which are best-effort like the v1.1.9
# new-user alert. None of these touch AI keys.
# --------------------------------------------------------------------------

def today_ist_str(now=None) -> str:
    """Today's date as "YYYY-MM-DD" in IST. `now` may be a datetime
    (naive = UTC, like record_broadcast_history), an epoch float
    (v1.1.54 — the child router passes one), or None (= now, IST).
    """
    if now is None:
        now = datetime.now(IST)
    elif isinstance(now, datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
    else:
        now = datetime.fromtimestamp(now, IST)
    return now.astimezone(IST).strftime("%Y-%m-%d")


def now_ist_str(now=None) -> str:
    """The current moment as an IST string (v1.1.38): "09 Dec 2026,
    08:21 PM IST" — the same shape as the Stats "Started" line.
    `now` may be a datetime (naive = UTC) for tests. Used for a
    schedule's last_sent_at stamp."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")


def daily_msgs_today(bot: dict, now=None) -> int:
    """Messages this bot got TODAY (IST). A stored count from another
    date reads as 0 — it rolls forward on the next message."""
    daily = bot.get("daily_msgs")
    if not isinstance(daily, dict):
        return 0
    if daily.get("date") != today_ist_str(now):
        return 0
    count = daily.get("count")
    return count if isinstance(count, int) else 0


def daily_msgs_yesterday(bot: dict) -> int:
    """Messages this bot got YESTERDAY (IST). Stored when daily_msgs
    rolls over (see record_daily_msg); a bot that never rolled over
    reads as 0. Pure — no date math here, the rollover did it."""
    prev = bot.get("prev_day_msgs")
    return prev if isinstance(prev, int) else 0


def record_daily_msg(bot: dict, now=None) -> None:
    """Count one message for today (IST): same date bumps the count,
    a new date resets it to 1. (v1.1.18) On a new date the OLD day's
    count is first stored in bot["prev_day_msgs"], so the Stats
    screen can show "Kal: N msgs". Pure — the caller saves the bot."""
    today = today_ist_str(now)
    daily = bot.get("daily_msgs")
    if not isinstance(daily, dict) or daily.get("date") != today:
        if isinstance(daily, dict):
            old = daily.get("count")
            if isinstance(old, int):
                bot["prev_day_msgs"] = old
        bot["daily_msgs"] = {"date": today, "count": 1}
        return
    count = daily.get("count")
    bot["daily_msgs"] = {
        "date": today,
        "count": (count if isinstance(count, int) else 0) + 1,
    }


def daily_ai_replies_today(bot: dict, now=None) -> int:
    """AI-chat replies this bot sent TODAY (IST) (v1.1.48). A stored
    count from another date reads as 0 — it rolls forward on the
    next counted AI reply. Same shape as daily_msgs_today."""
    daily = bot.get("daily_ai_replies")
    if not isinstance(daily, dict):
        return 0
    if daily.get("date") != today_ist_str(now):
        return 0
    count = daily.get("count")
    return count if isinstance(count, int) else 0


def record_daily_ai_reply(bot: dict, now=None) -> None:
    """Count one AI-chat reply for today (IST) (v1.1.48): same date
    bumps the count, a new date resets it to 1 — the same rollover
    as record_daily_msg. (v1.1.52) On a new date the OLD day's
    count is first stored in bot["prev_day_ai_replies"], so the
    daily summary can report \"Kal AI replies\" — the same pattern
    as prev_day_msgs. Pure — the caller saves the bot."""
    today = today_ist_str(now)
    daily = bot.get("daily_ai_replies")
    if not isinstance(daily, dict) or daily.get("date") != today:
        if isinstance(daily, dict):
            old = daily.get("count")
            if isinstance(old, int):
                bot["prev_day_ai_replies"] = old
        bot["daily_ai_replies"] = {"date": today, "count": 1}
        return
    count = daily.get("count")
    bot["daily_ai_replies"] = {
        "date": today,
        "count": (count if isinstance(count, int) else 0) + 1,
    }


def daily_ai_replies_yesterday(bot: dict) -> int:
    """AI-chat replies this bot sent YESTERDAY (IST) (v1.1.52).
    Stored when daily_ai_replies rolls over (see
    record_daily_ai_reply); a bot that never rolled over reads
    as 0. Pure — no date math here, the rollover did it."""
    prev = bot.get("prev_day_ai_replies")
    return prev if isinstance(prev, int) else 0


def daily_cmds_today(bot: dict, now=None) -> int:
    """Commands this bot served TODAY (IST) (v1.1.50). A stored
    count from another date reads as 0 — it rolls forward on the
    next counted command. Same shape as daily_msgs_today."""
    daily = bot.get("daily_cmds")
    if not isinstance(daily, dict):
        return 0
    if daily.get("date") != today_ist_str(now):
        return 0
    count = daily.get("count")
    return count if isinstance(count, int) else 0


def record_daily_cmd(bot: dict, now=None) -> None:
    """Count one served command for today (IST) (v1.1.50): same
    date bumps the count, a new date resets it to 1 — the same
    rollover as record_daily_msg, but with no yesterday storage
    (only today's count is shown). Pure — the caller saves the
    bot. Not reset by Stats reset (daily buckets roll on their
    own, like daily_msgs — see reset_bot_stats).
    (v1.1.51) Also rolls bot["cmd_history"] forward — the same
    date bumps today's count, a new date starts at 1, keeping
    only the last 8 dates (like record_msg_history) — the "Is
    hafte ke commands" stat sums the last 7 of these."""
    today = today_ist_str(now)
    daily = bot.get("daily_cmds")
    if not isinstance(daily, dict) or daily.get("date") != today:
        bot["daily_cmds"] = {"date": today, "count": 1}
    else:
        count = daily.get("count")
        bot["daily_cmds"] = {
            "date": today,
            "count": (count if isinstance(count, int) else 0) + 1,
        }
    hist = bot.get("cmd_history")
    if not isinstance(hist, dict):
        hist = bot["cmd_history"] = {}
    hist = {d: n for d, n in hist.items()
            if isinstance(d, str)
            and re.match(r"^\d{4}-\d{2}-\d{2}$", d)
            and isinstance(n, int)}
    hist[today] = hist.get(today, 0) + 1
    if len(hist) > 8:
        hist = dict(sorted(hist.items())[-8:])
    bot["cmd_history"] = hist


def weekly_cmds(bot: dict, now=None) -> int:
    """Commands this bot served in the last 7 days incl. today
    (IST) (v1.1.51): the sum of bot["cmd_history"] for today and
    the 6 days before it. A damaged cmd_history (not a dict, bad
    dates or non-int counts) reads as 0, never crashes. Pure —
    computed, no new stored field beyond cmd_history itself."""
    hist = bot.get("cmd_history")
    if not isinstance(hist, dict):
        return 0
    try:
        today = datetime.strptime(
            today_ist_str(now), "%Y-%m-%d").date()
    except ValueError:
        return 0
    days = {(today - timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(7)}
    total = 0
    for d, n in hist.items():
        if d in days and isinstance(n, int):
            total += n
    return total


def record_daily_user_msg(bot: dict, user_id: int, now=None) -> None:
    """Count one message for one user TODAY (IST) (v1.1.37):
    bot["daily_user_msgs"] is {"date": YYYY-MM-DD, "counts":
    {str(user_id): n}} — same date bumps that user's count, a
    new date resets it to just this user. Ties in the Stats
    "Aaj ka sabse active user" line go to the earliest-added
    user (dict order). Pure — the caller saves the bot."""
    today = today_ist_str(now)
    dum = bot.get("daily_user_msgs")
    if (not isinstance(dum, dict) or dum.get("date") != today
            or not isinstance(dum.get("counts"), dict)):
        bot["daily_user_msgs"] = {
            "date": today, "counts": {str(user_id): 1},
        }
        return
    counts = dum["counts"]
    key = str(user_id)
    count = counts.get(key)
    counts[key] = (count + 1) if isinstance(count, int) else 1


def daily_top_user_text(bot: dict, now=None) -> str:
    """Today's single most active user (v1.1.37): the top entry
    of bot["daily_user_msgs"]["counts"] for TODAY (IST); ties go
    to the earliest-added user (dict order — a strict > keeps
    the first max), the same rule as most_active_user_text. The
    name comes from bot["users"] when known, else the user id.
    "—" when nobody has messaged today (or the stored value is
    from another day / damaged). Pure — computed, no new stored
    field beyond daily_user_msgs itself."""
    dum = bot.get("daily_user_msgs")
    if not isinstance(dum, dict):
        return "—"
    if dum.get("date") != today_ist_str(now):
        return "—"
    counts = dum.get("counts")
    if not isinstance(counts, dict):
        return "—"
    best_uid = None
    best_n = 0
    for uid, n in counts.items():
        if isinstance(uid, str) and isinstance(n, int) and n > best_n:
            best_uid, best_n = uid, n
    if best_uid is None:
        return "—"
    name = best_uid
    for u in bot.get("users", []) or []:
        if isinstance(u, dict) and str(u.get("id")) == best_uid:
            name = (u.get("name") or "").strip() or best_uid
            break
    return f"{name} ({best_n} msgs)"


def month_ist_str(now=None) -> str:
    """This month as "YYYY-MM" in IST. `now` may be a datetime
    (naive = UTC, like today_ist_str) for tests."""
    if now is None:
        now = datetime.now(IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(IST).strftime("%Y-%m")


def monthly_msgs_count(bot: dict, now=None) -> int:
    """Messages this bot got THIS MONTH (IST). A stored count from
    another month reads as 0 — it rolls forward on the next
    message. Same shape as daily_msgs_today."""
    monthly = bot.get("monthly_msgs")
    if not isinstance(monthly, dict):
        return 0
    if monthly.get("month") != month_ist_str(now):
        return 0
    count = monthly.get("count")
    return count if isinstance(count, int) else 0


def prev_month_msgs(bot: dict) -> int:
    """Messages this bot got LAST MONTH (IST). Stored when
    monthly_msgs rolls over (see record_monthly_msg); a bot that
    never rolled over reads as 0. Pure — no date math here, the
    rollover did it."""
    prev = bot.get("prev_month_msgs")
    return prev if isinstance(prev, int) else 0


def record_monthly_msg(bot: dict, now=None) -> None:
    """Count one message for this month (IST): same month bumps the
    count, a new month resets it to 1. (v1.1.24) On a new month the
    OLD month's count is first stored in bot["prev_month_msgs"],
    so the Stats screen can show "Pichle mahine: N msgs". Pure —
    the caller saves the bot."""
    month = month_ist_str(now)
    monthly = bot.get("monthly_msgs")
    if not isinstance(monthly, dict) or monthly.get("month") != month:
        if isinstance(monthly, dict):
            old = monthly.get("count")
            if isinstance(old, int):
                bot["prev_month_msgs"] = old
        bot["monthly_msgs"] = {"month": month, "count": 1}
        return
    count = monthly.get("count")
    bot["monthly_msgs"] = {
        "month": month,
        "count": (count if isinstance(count, int) else 0) + 1,
    }


def yearly_msgs_count(bot: dict, now=None) -> int:
    """Messages this bot got THIS CALENDAR YEAR (IST). (v1.1.42)
    NOTE on the brief: the brief described monthly_msgs as a
    YYYY-MM-keyed dict, but the stored shape is a single
    {"month": "YYYY-MM", "count": N} (this month, v1.1.24) plus
    prev_month_msgs (last month) — so the year total is the sum
    of those two stored months, each counted only when its month
    falls in the current IST year. The stored month is trusted
    (like busiest_msg_month does), so a bot whose stored month is
    last month still counts it — December with no message yet is
    0 anyway. A bot in January reads only January; a bot with
    nothing stored reads 0. Pure — computed, no new stored field.
    """
    monthly = bot.get("monthly_msgs")
    if (isinstance(monthly, dict)
            and isinstance(monthly.get("month"), str)
            and re.match(r"^\d{4}-\d{2}$", monthly["month"])):
        cur_month = monthly["month"]
        cur_count = monthly.get("count")
        cur_count = cur_count if isinstance(cur_count, int) else 0
    else:
        cur_month = month_ist_str(now)
        cur_count = 0
    year = month_ist_str(now)[:4]
    total = 0
    if cur_month.startswith(year):
        total += cur_count
    y, m = int(cur_month[:4]), int(cur_month[5:7])
    prev_month = f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"
    if prev_month.startswith(year):
        prev = bot.get("prev_month_msgs")
        total += prev if isinstance(prev, int) else 0
    return total


def set_bot_help_text(store: Store, bot: dict, text: str) -> tuple:
    """Set a bot's custom /help text (max MAX_HELP_LEN chars). Empty
    text resets to the built-in auto-built help. Returns (ok, message)."""
    text = (text or "").strip()
    if not text:
        bot["help_text"] = None
        store.set_bot(bot)
        return True, "Help text reset ho gaya ✅ (default /help wapas)"
    if len(text) > MAX_HELP_LEN:
        return False, (
            f"Help text bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_HELP_LEN} chars."
        )
    bot["help_text"] = text
    store.set_bot(bot)
    return True, "Help text set ho gaya ✅"


def is_bot_user_blocked(bot: dict, user_id: int) -> bool:
    """True when this user is blocked on THIS child bot (v1.1.10).
    The bot's owner is never blocked. Bots created before v1.1.10
    have no blocked_ids — they read as unblocked. (v1.1.51) The
    child bot's own /block command fills bot["blocked_users"]
    instead — both lists block the same way, so either route
    works; a damaged entry in either list never crashes."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False
    if uid == bot.get("owner_id"):
        return False
    for key in ("blocked_ids", "blocked_users"):
        blocked = bot.get(key) or []
        if not isinstance(blocked, list):
            continue
        try:
            if uid in blocked:
                return True
        except TypeError:
            continue
    return False


def set_bot_user_blocked(store: Store, bot: dict, user_id: int,
                         blocked: bool) -> bool:
    """Block/unblock a user on one child bot (v1.1.10). Returns False
    when the user is the bot's owner (owner can never be blocked)."""
    user_id = int(user_id)
    if user_id == bot.get("owner_id"):
        return False
    ids = bot.setdefault("blocked_ids", [])
    if not isinstance(ids, list):
        ids = bot["blocked_ids"] = []
    ids = [u for u in ids if isinstance(u, int)]
    bot["blocked_ids"] = ids
    if blocked:
        if user_id not in ids:
            ids.append(user_id)
    elif user_id in ids:
        ids.remove(user_id)
    store.set_bot(bot)
    return True


def parse_feedback_text(text: str) -> tuple:
    """Parse "/feedback <text>" (v1.1.10): text required, max
    MAX_FEEDBACK_LEN chars. The @botname mention (if any) is part of
    the first token, so it never leaks into the feedback. Returns
    (ok, feedback_or_error)."""
    parts = (text or "").strip().split(None, 1)
    body = parts[1].strip() if len(parts) > 1 else ""
    if not body:
        return False, (
            "Feedback likho — /feedback <apni baat>\n"
            "Jaise: /feedback Bot bahut achha hai 🙂"
        )
    if len(body) > MAX_FEEDBACK_LEN:
        return False, (
            f"Feedback bahut lamba hai ({len(body)} chars) — "
            f"max {MAX_FEEDBACK_LEN} chars."
        )
    return True, body


async def maybe_send_feedback(client, store: Store, bot: dict,
                              user_id: int, name: str = "",
                              text: str = "") -> bool:
    """Forward one /feedback to the bot's OWNER as a DM (v1.1.10) and
    count it in bot["feedback_count"] (shown on the Stats screen).
    Best-effort like the new-user alert: a failed send is swallowed
    and the count still goes up. Returns True when the DM was sent.
    Never raises."""
    count = bot.get("feedback_count")
    bot["feedback_count"] = (count + 1) if isinstance(count, int) else 1
    # (v1.1.15) Also store it in the bot's feedback inbox (newest
    # first, last 10 kept) — the Owner Panel reads it from there.
    record_feedback(bot, user_id, name, text)
    # (v1.1.18) Record it in the Owner Panel activity feed too.
    record_activity(store, bot.get("name"),
                    f"Feedback: {(name or '—').strip() or '—'} "
                    f"({user_id})")
    store.set_bot(bot)
    owner_id = bot.get("owner_id")
    if client is None or not owner_id:
        return False
    dm = (
        f"⭐ Feedback — {bot.get('name')} (@{bot.get('username')})\n"
        f"{(name or '—').strip() or '—'} (`{user_id}`):\n{text}"
    )
    try:
        await client.send_message(owner_id, dm)
        return True
    except Exception:
        return False


def parse_report_text(text: str) -> tuple:
    """Parse "/report <text>" (v1.1.47): text required, max
    MAX_REPORT_LEN chars — the same shape as parse_feedback_text.
    The @botname mention (if any) is part of the first token, so
    it never leaks into the report. Returns (ok, report_or_error).
    """
    parts = (text or "").strip().split(None, 1)
    body = parts[1].strip() if len(parts) > 1 else ""
    if not body:
        return False, (
            "Report likho — /report <kya problem hai>\n"
            "Jaise: /report Bot jawab nahi de raha"
        )
    if len(body) > MAX_REPORT_LEN:
        return False, (
            f"Report bahut lamba hai ({len(body)} chars) — "
            f"max {MAX_REPORT_LEN} chars."
        )
    return True, body


async def maybe_send_report(client, store: Store, bot: dict,
                            user_id: int, name: str = "",
                            text: str = "", is_group: bool = False,
                            chat_id: int = None,
                            chat_title: str = "") -> bool:
    """Forward one /report to the bot's OWNER as a DM (v1.1.47):
    user name + id + chat context (group name/id when in a group,
    "DM" otherwise). Mirrors maybe_send_feedback, but a report is
    NEVER stored in bot["feedbacks"] and NEVER increments
    feedback_count — it is a one-off DM only. Best-effort like the
    feedback sender: a failed send is swallowed. Returns True when
    the DM was sent. Never raises."""
    owner_id = bot.get("owner_id")
    if client is None or not owner_id:
        return False
    if is_group:
        title = (chat_title or "").strip() or "Group"
        where = f"Group: {title} (`{chat_id}`)" if chat_id is not None \
            else f"Group: {title}"
    else:
        where = "DM"
    dm = (
        f"🚨 Report — {bot.get('name')} (@{bot.get('username')})\n"
        f"{(name or '—').strip() or '—'} (`{user_id}`) — {where}:\n{text}"
    )
    try:
        await client.send_message(owner_id, dm)
        return True
    except Exception:
        return False


def parse_suggest_text(text: str) -> tuple:
    """Parse "/suggest <text>" (v1.1.55): text required, max
    MAX_SUGGEST_LEN chars — the same shape as parse_report_text,
    but a suggestion is an IDEA for the owner, not a problem
    report. The @botname mention (if any) is part of the first
    token, so it never leaks into the suggestion. Returns
    (ok, suggestion_or_error)."""
    parts = (text or "").strip().split(None, 1)
    body = parts[1].strip() if len(parts) > 1 else ""
    if not body:
        return False, (
            "Suggestion likho — /suggest <tumhara idea>\n"
            "Jaise: /suggest Group me daily quiz bhi rakho"
        )
    if len(body) > MAX_SUGGEST_LEN:
        return False, (
            f"Suggestion bahut lambi hai ({len(body)} chars) — "
            f"max {MAX_SUGGEST_LEN} chars."
        )
    return True, body


async def maybe_send_suggestion(client, store: Store, bot: dict,
                                user_id: int, name: str = "",
                                text: str = "", is_group: bool = False,
                                chat_id: int = None,
                                chat_title: str = "") -> bool:
    """Forward one /suggest to the bot's OWNER as a DM (v1.1.55):
    user name + id + chat context, exactly like
    maybe_send_report — but the DM says "Suggestion", never
    "Report", so the owner can tell an idea apart from a
    problem. A suggestion is NEVER stored and NEVER counted.
    Best-effort: a failed send is swallowed. Returns True when
    the DM was sent. Never raises."""
    owner_id = bot.get("owner_id")
    if client is None or not owner_id:
        return False
    if is_group:
        title = (chat_title or "").strip() or "Group"
        where = f"Group: {title} (`{chat_id}`)" if chat_id is not None \
            else f"Group: {title}"
    else:
        where = "DM"
    dm = (
        f"💡 Suggestion — {bot.get('name')} (@{bot.get('username')})\n"
        f"{(name or '—').strip() or '—'} (`{user_id}`) — {where}:\n{text}"
    )
    try:
        await client.send_message(owner_id, dm)
        return True
    except Exception:
        return False


async def restart_child_bot(store: Store, bot: dict) -> tuple:
    """Stop then start ONE child bot (v1.1.10). Other child bots and
    the master bot are untouched, and stats/users are kept — a
    restart never resets anything. Returns (ok, message): the real
    start error (from the bot log, as start_child records it) when
    the start fails."""
    if not bot.get("on"):
        return False, "Bot abhi OFF hai — pehle On karo, phir restart."
    await stop_child(bot["id"])
    ok = await start_child(bot)
    if ok:
        log_event(store, bot["id"], "restart kiya")
        return True, "Bot restart ho gaya ✅"
    err = ""
    for entry in reversed(bot.get("log", []) or []):
        event = str(entry.get("event", ""))
        if event.startswith("start error:"):
            err = event[len("start error:"):].strip()
            break
    if err:
        return False, f"Restart nahi ho paya — {err}"
    return False, "Restart nahi ho paya — dobara try karo."


# --------------------------------------------------------------------------
# v1.1.26 — child-bot commands menu sync (My Bots -> bot detail ->
# "Commands menu sync karo"). Pure helpers (no network) except
# sync_child_commands_menu, which only calls the child client's
# set_bot_commands — the same client start_child already runs.
# No AI keys are involved anywhere here.
# --------------------------------------------------------------------------

# The commands every child bot always shows in its Telegram menu.
CHILD_MENU_COMMANDS = (
    ("/start", "Bot start karo"),
    ("/help", "Madad aur commands"),
    ("/about", "Bot ke baare me"),
    ("/feedback", "Feedback bhejo"),
    ("/rules", "Group rules"),
    ("/id", "Apni ID dekho"),
    # (v1.1.33) /time — current IST date + time, DM + group.
    ("/time", "Aaj ki date aur time"),
    # (v1.1.48) /report — report a problem to the bot owner.
    # Added to the auto /help listing in v1.1.43 but NOT to this
    # menu — the cycle-43 log left it as an open item, closed here.
    ("/report", "Problem report karo"),
    # (v1.1.50) /coin — coin flip, DM + group.
    ("/coin", "Coin uchhalo"),
    # (v1.1.50) /poll — real Telegram poll, group-only.
    ("/poll", "Poll banao"),
    # (v1.1.51) /rps — rock-paper-scissors vs the bot, DM + group.
    ("/rps", "Stone-Paper-Scissors khelo"),
    # (v1.1.52) /8ball — magic 8-ball, DM + group.
    ("/8ball", "Sawaal puchho"),
    # (v1.1.53) /trivia — rotating trivia Q+A, DM + group.
    ("/trivia", "Trivia sawal-jawab"),
    # (v1.1.54) /slots — slot machine, DM + group.
    ("/slots", "Slot machine ghumao"),
    # (v1.1.54) /couple — couple of the day, group-only.
    ("/couple", "Aaj ka couple dekho"),
    # (v1.1.54) /whois — user details, DM + group.
    ("/whois", "User ki details dekho"),
    # (v1.1.54) /calc — safe arithmetic, DM + group.
    ("/calc", "Hisab karo"),
    # (v1.1.55) /suggest — suggestion bhejo, DM + group.
    ("/suggest", "Suggestion bhejo"),
    # (v1.1.55) /streak — apni messaging streak dekho, DM + group.
    ("/streak", "Apni streak dekho"),
    # (v1.1.55) /giveaway — group giveaway, owner-only start.
    ("/giveaway", "Giveaway shuru karo"),
)


def _menu_command_description(text: str) -> str:
    """A short menu description for a template/custom command: the
    first line of its reply text, truncated to 32 chars (Telegram
    allows 256, but the menu stays readable when short)."""
    first = (text or "").strip().split("\n")[0].strip()
    if not first:
        return "Bot command"
    return first[:32] if len(first) > 32 else first


def build_child_menu_commands(bot: dict) -> list:
    """The full commands-menu list for one child bot (v1.1.26):
    the base commands first, then the bot's template commands
    (bot["commands"]) and owner-added custom commands — each once,
    base names never duplicated or overwritten. Returns a list of
    (command, description) pairs, in menu order."""
    menu = list(CHILD_MENU_COMMANDS)
    seen = {cmd for cmd, _ in menu}
    for source in (bot.get("commands") or {},
                   bot.get("custom_commands") or {}):
        if not isinstance(source, dict):
            continue
        for cmd in sorted(source.keys()):
            if cmd in seen:
                continue
            seen.add(cmd)
            cfg = source[cmd]
            reply = (cfg.get("text") if isinstance(cfg, dict)
                     else cfg) or ""
            menu.append((cmd, _menu_command_description(str(reply))))
    return menu


async def sync_child_commands_menu(client, store: Store,
                                   bot: dict) -> tuple:
    """Push this bot's commands menu to Telegram via its OWN live
    client (v1.1.26): setMyCommands with the base commands plus
    its template + custom commands. Returns (ok, message): the real
    Telegram error when the call fails. Best-effort — it never
    raises, and it never touches the bot's config, stats or keys.
    An OFF bot reports "pehle On karo"; a bot with no live client
    asks for a restart first."""
    if not bot.get("on"):
        return False, "Bot abhi OFF hai — pehle On karo 🙂"
    if client is None:
        return False, (
            "Bot ka client nahi mila — Restart karke dobara try karo 🙂"
        )
    try:
        commands = [BotCommand(command=cmd, description=desc)
                    for cmd, desc in build_child_menu_commands(bot)]
        await client.set_bot_commands(commands)
    except Exception as exc:
        return False, f"Menu sync nahi ho paya — {exc}"
    log_event(store, bot["id"], "commands menu sync kiya")
    return True, "Menu sync ho gaya ✅"


# --------------------------------------------------------------------------
# v1.1.46 — child-bot /afk, group notes (/savenote /note /notes
# /delnote), /pin /unpin /purge (group admin actions), /stats
# "Aaj ke naye users/groups". AFK state lives ONLY in memory
# (a restart clears it, it never lands in data.json); notes live
# on the bot record (export/import round-trips them, backfilled
# in _normalize_bot_fields). None of these touch AI keys.
# --------------------------------------------------------------------------

_AFK = {}  # bot_id -> {user_id: AFK entry} (memory only, v1.1.46)


def afk_duration_text(seconds: float) -> str:
    """An AFK stretch as short Hinglish: "45 sec", "5 min",
    "2 ghante 10 min", "1 din 3 ghante". Pure."""
    secs = max(0, int(seconds or 0))
    if secs < 60:
        return f"{secs} sec"
    mins, _s = divmod(secs, 60)
    if mins < 60:
        return f"{mins} min"
    hours, mins = divmod(mins, 60)
    if hours < 24:
        return f"{hours} ghante" + (f" {mins} min" if mins else "")
    days, hours = divmod(hours, 24)
    return f"{days} din" + (f" {hours} ghante" if hours else "")


def set_afk(bot_id: str, user_id: int, reason: str = "",
            username: str = "", name: str = "", now=None) -> str:
    """Mark a user AFK for one child bot (v1.1.46): in-memory only —
    a restart clears it, and it never lands in data.json. Setting
    AFK again refreshes the reason; who already asked stays. The
    @username (when known) is kept so @mentions can be matched.
    Returns the confirmation reply. Pure (no network)."""
    entries = _AFK.setdefault(bot_id, {})
    old = entries.get(user_id) or {}
    asked = old.get("asked") or []
    reason = (reason or "").strip()[:MAX_AFK_REASON_LEN]
    entries[user_id] = {
        "since": _as_utc_dt(now),
        "reason": reason,
        "username": (username or "").strip().lower(),
        "name": (name or "").strip(),
        "asked": asked,
    }
    if reason:
        return f"😴 AFK ho gaye — {reason}"
    return "😴 AFK ho gaye — koi poochhega to bata dunga 🙂"


def is_afk(bot_id: str, user_id: int) -> bool:
    """True when this user is AFK on this bot (v1.1.46). Pure."""
    return user_id in (_AFK.get(bot_id) or {})


def clear_afk(bot_id: str, user_id: int, now=None):
    """Clear a user's AFK status (v1.1.46): the welcome-back reply
    with how long they were away and who asked about them, or None
    when they were not AFK. Pure."""
    entries = _AFK.get(bot_id) or {}
    entry = entries.pop(user_id, None)
    if entry is None:
        return None
    if not entries:
        _AFK.pop(bot_id, None)
    since = entry.get("since")
    dur = ""
    if isinstance(since, datetime):
        dur = afk_duration_text(
            (_as_utc_dt(now) - since).total_seconds())
    asked = []
    for item in (entry.get("asked") or []):
        if isinstance(item, (list, tuple)) and len(item) == 2 \
                and isinstance(item[1], str) and item[1].strip():
            asked.append(item[1].strip())
    text = "👋 Wapas aa gaye!"
    if dur:
        text += f" Tum {dur} AFK the."
    if len(asked) == 1:
        text += f" {asked[0]} ne tumhe poocha tha."
    elif len(asked) > 1:
        text += f" {', '.join(asked)} ne tumhe yaad kiya."
    return text + " 🙂"


def afk_mention_reply(bot_id: str, target_id: int, asker_id: int,
                      asker_name: str = "", now=None):
    """The once-per-asker AFK notice (v1.1.46): the first time this
    asker mentions/replies to an AFK user, the reply text ("😴 X
    abhi AFK hai — reason"); the same asker asking again gets None,
    and asking about yourself gets None. Pure."""
    if asker_id == target_id:
        return None
    entry = (_AFK.get(bot_id) or {}).get(target_id)
    if entry is None:
        return None
    asked = entry.setdefault("asked", [])
    for item in asked:
        if isinstance(item, (list, tuple)) and len(item) == 2 \
                and item[0] == asker_id:
            return None
    asked.append([asker_id, (asker_name or "").strip() or "Kisi ne"])
    name = (entry.get("name") or "").strip() or "Ye user"
    reason = (entry.get("reason") or "").strip()
    if reason:
        return f"😴 {name} abhi AFK hai — {reason} 🙂"
    return f"😴 {name} abhi AFK hai 🙂"


def afk_username_map(bot_id: str) -> dict:
    """{lowercase @username: user_id} for this bot's AFK users
    (v1.1.46) — so a group @mention can find its AFK target. Pure."""
    out = {}
    for uid, entry in (_AFK.get(bot_id) or {}).items():
        uname = (entry.get("username") or "").strip().lower()
        if uname:
            out[uname] = uid
    return out


def _afk_mention_target_ids(bot_id: str, msg, sender_id: int) -> list:
    """User ids of AFK users this group message mentions or replies
    to (v1.1.46): a reply to their message, an @username in the
    text, or a TEXT_MENTION entity. The sender themself never
    counts. Pure (reads only the in-memory AFK map)."""
    targets = []
    reply_to = getattr(msg, "reply_to_message", None)
    ru = getattr(reply_to, "from_user", None) if reply_to else None
    rid = getattr(ru, "id", None) if ru is not None else None
    if isinstance(rid, int) and rid != sender_id and is_afk(bot_id, rid):
        targets.append(rid)
    text = (getattr(msg, "text", None)
            or getattr(msg, "caption", None) or "")
    if isinstance(text, str) and text:
        by_name = afk_username_map(bot_id)
        for m in re.finditer(r"@([A-Za-z0-9_]{5,32})", text):
            uid = by_name.get(m.group(1).lower())
            if uid is not None and uid != sender_id \
                    and uid not in targets:
                targets.append(uid)
    for ent in (getattr(msg, "entities", None) or []):
        etype = getattr(ent, "type", None)
        tname = (getattr(etype, "name", None)
                 or str(etype or "")).lower()
        if not tname.endswith("text_mention"):
            continue
        uid = getattr(getattr(ent, "user", None), "id", None)
        if isinstance(uid, int) and uid != sender_id \
                and uid not in targets and is_afk(bot_id, uid):
            targets.append(uid)
    return targets


def validate_note_name(name) -> str:
    """A group-note name, normalized: lowercase, one word
    (letters/digits/underscore), max MAX_NOTE_NAME_LEN chars.
    None when the name is unusable. Pure."""
    name = (name or "").strip().lower()
    if not name or len(name) > MAX_NOTE_NAME_LEN:
        return None
    if not re.fullmatch(r"[a-z0-9_]+", name):
        return None
    return name


def save_group_note(bot: dict, name: str, text: str,
                    can_manage: bool) -> tuple:
    """Save one group note (v1.1.46): bot["notes"][name] = text.
    Only the bot owner or a group admin may save (the caller
    passes can_manage). Returns (ok, message). Pure — the caller
    saves the bot (the child _route saves after routing)."""
    if not can_manage:
        return False, ("Sirf group admin ya bot owner note save kar "
                       "sakta hai 🙂")
    nn = validate_note_name(name)
    if nn is None:
        return False, ("Note ka naam ek word me likho (a-z, 0-9, _) — "
                       f"max {MAX_NOTE_NAME_LEN} chars 🙂")
    text = (text or "").strip()
    if not text:
        return False, "Note ka text khaali hai — kuch likho 🙂"
    if len(text) > MAX_NOTE_TEXT_LEN:
        return False, (f"Note bahut lamba hai ({len(text)} chars) — "
                       f"max {MAX_NOTE_TEXT_LEN} chars.")
    notes = bot.get("notes")
    if not isinstance(notes, dict):
        notes = bot["notes"] = {}
    if nn not in notes and len(notes) >= MAX_NOTES_PER_BOT:
        return False, (f"Max {MAX_NOTES_PER_BOT} notes — pehle koi "
                       "delete karo (/delnote)")
    notes[nn] = text
    return True, f"📌 Note save ho gaya: {nn}"


def get_group_note(bot: dict, name: str):
    """One saved group note's text, or None (v1.1.46). Pure."""
    nn = validate_note_name(name)
    if nn is None:
        return None
    notes = bot.get("notes") or {}
    if not isinstance(notes, dict):
        return None
    text = notes.get(nn)
    return text if isinstance(text, str) else None


def list_group_note_names(bot: dict) -> list:
    """Saved group-note names, sorted (v1.1.46). Pure."""
    notes = bot.get("notes") or {}
    if not isinstance(notes, dict):
        return []
    return sorted(n for n in notes if isinstance(n, str))


def delete_group_note(bot: dict, name: str, can_manage: bool) -> tuple:
    """Delete one group note (v1.1.46): owner/admin only, same gate
    as saving. Returns (ok, message). Pure — the caller saves."""
    if not can_manage:
        return False, ("Sirf group admin ya bot owner note delete kar "
                       "sakta hai 🙂")
    nn = validate_note_name(name)
    if nn is None:
        return False, ("Note ka naam ek word me likho (a-z, 0-9, _) — "
                       f"max {MAX_NOTE_NAME_LEN} chars 🙂")
    notes = bot.get("notes") or {}
    if not isinstance(notes, dict) or nn not in notes:
        return False, "Aisa koi note nahi hai 🙂 /notes se list dekho"
    del notes[nn]
    return True, f"Note delete ho gaya ✅ ({nn})"


def parse_purge_count(text: str) -> tuple:
    """Parse "/purge <N>" (v1.1.46): N must be an int, 1 or more —
    above MAX_PURGE_COUNT it clamps to MAX_PURGE_COUNT instead of
    erroring. 0, negative or non-numeric N is a short usage hint.
    Returns (ok, count_or_None, error_or_None). Pure."""
    parts = (text or "").strip().split()
    if not parts or parts[0].split("@")[0].lower() != "/purge":
        return False, None, "Usage: /purge <1-50>"
    if len(parts) < 2:
        return False, None, ("Usage: /purge <1-50>\n"
                             "Jaise: /purge 10")
    try:
        n = int(parts[1])
    except ValueError:
        return False, None, "Number me likho — jaise /purge 10 🙂"
    if n < 1:
        return False, None, "1 se 50 ke beech likho 🙂"
    if n > MAX_PURGE_COUNT:
        n = MAX_PURGE_COUNT
    return True, n, None


async def _child_chat_member_status(client, chat_id, user_id):
    """(is_admin, can_pin, can_delete) for one user in a chat, or
    None when the check itself fails (network error, user not in
    the chat, no client). The creator counts as admin with every
    right; an administrator's rights come from their privileges
    (a missing privileges block reads as no rights). Never raises."""
    if client is None or chat_id is None or user_id is None:
        return None
    try:
        member = await client.get_chat_member(chat_id, user_id)
    except Exception:
        return None
    status = getattr(member, "status", None)
    name = (getattr(status, "name", None) or str(status) or "").lower()
    if name == "creator":
        return (True, True, True)
    if name != "administrator":
        return (False, False, False)
    priv = getattr(member, "privileges", None)
    can_pin = bool(getattr(priv, "can_pin_messages", False)) \
        if priv is not None else False
    can_del = bool(getattr(priv, "can_delete_messages", False)) \
        if priv is not None else False
    return (True, can_pin, can_del)


async def perform_child_admin_action(client, bot: dict, chat_id,
                                     user_id: int, action: dict,
                                     reply_to_msg_id=None,
                                     msg_id=None) -> str:
    """Run one group admin action for a child bot (v1.1.46): /pin,
    /unpin or /purge. The user must be a group admin and the bot
    itself must be an admin with the right the action needs (Pin
    Messages for pin/unpin, Delete Messages for purge) — otherwise
    an honest error and nothing happens. /pin needs a replied-to
    message; /unpin with no reply unpins the most recent pinned
    message; /purge deletes the last N messages (1–50, clamped),
    the /purge command message included when possible, skipping
    per-message failures silently (old messages Telegram refuses).
    Returns the reply text (always a string). Never raises."""
    if client is None or chat_id is None:
        return "Bot abhi ready nahi hai — thodi der baad try karo 🙂"
    kind = (action or {}).get("action")
    if kind not in ("pin", "unpin", "purge"):
        return "Ye command samajh nahi aaya 🙂"
    if kind == "pin" and not reply_to_msg_id:
        return "Kisi message pe reply karke /pin likho 🙂"
    # The user must be a group admin (creator or administrator).
    user_st = await _child_chat_member_status(client, chat_id, user_id)
    if user_st is None:
        return "Admin status check nahi ho paya — phir try karo 🙂"
    if not user_st[0]:
        return "Sirf group admin ye command chala sakta hai 🙂"
    # The bot itself must be an admin with the right for the action.
    try:
        me = await client.get_me()
        bot_id = getattr(me, "id", None)
    except Exception:
        return "Bot ka status check nahi ho paya — phir try karo 🙂"
    bot_st = await _child_chat_member_status(client, chat_id, bot_id)
    if bot_st is None:
        return "Bot ka admin status check nahi ho paya — phir try karo 🙂"
    if not bot_st[0]:
        return ("Mujhe admin banao pehle 🙂 (group settings me bot ko "
                "admin banao)")
    if kind in ("pin", "unpin") and not bot_st[1]:
        return ("Mujhe pin karne ka right nahi hai — admin settings me "
                "\"Pin Messages\" ON karo 🙂")
    if kind == "purge" and not bot_st[2]:
        return ("Mujhe messages delete karne ka right nahi hai — admin "
                "settings me \"Delete Messages\" ON karo 🙂")
    if kind == "pin":
        try:
            await client.pin_chat_message(
                chat_id, reply_to_msg_id, disable_notification=True)
        except Exception as exc:
            return f"Pin nahi ho paya — {exc} 🙂"
        return "📌 Pin ho gaya ✅"
    if kind == "unpin":
        try:
            if reply_to_msg_id:
                await client.unpin_chat_message(chat_id, reply_to_msg_id)
            else:
                await client.unpin_chat_message(chat_id)
        except Exception:
            return ("Pin hataya nahi ja saka — shayad kuch pin hi "
                    "nahi hai 🙂")
        return "📌 Pin hat gaya ✅"
    # /purge: the last N messages, the /purge command included.
    count = (action or {}).get("count") or 0
    ids = []
    try:
        async for m in client.get_chat_history(chat_id, limit=count):
            mid = getattr(m, "id", None)
            if isinstance(mid, int):
                ids.append(mid)
    except Exception:
        return "Messages nahi mil paaye — phir try karo 🙂"
    if msg_id:
        ids.append(msg_id)
    ids = list(dict.fromkeys(ids))
    if not ids:
        return "Delete karne ke liye koi message nahi mila 🙂"
    deleted = 0
    try:
        deleted = await client.delete_messages(chat_id, ids)
    except Exception:
        # Bulk delete failed — try one by one, skipping the ones
        # Telegram refuses (too old, already gone) silently.
        deleted = 0
        for mid in ids:
            try:
                await client.delete_messages(chat_id, mid)
                deleted += 1
            except Exception:
                continue
    if not deleted:
        return ("Kuch delete nahi hua — shayad messages bahut purane "
                "hain ya mujhe right nahi hai 🙂")
    word = "message" if deleted == 1 else "messages"
    return f"🧹 {deleted} {word} delete ho gaye ✅"


async def perform_child_poll(client, chat_id, question: str,
                             options: list) -> str:
    """Send one real Telegram poll for a child bot (v1.1.50):
    client.send_poll(chat_id, question, options) — the router
    already validated the question/options (2–10 options, lengths
    capped), so this only does the network call. Returns the reply
    text (always a string). Never raises."""
    if client is None or chat_id is None:
        return "Bot abhi ready nahi hai — thodi der baad try karo 🙂"
    try:
        await client.send_poll(chat_id, question, options)
    except Exception as exc:
        return f"Poll nahi ban paya — {exc} 🙂"
    return "🗳️ Poll bhej diya! ✅"


async def perform_child_dice(client, chat_id) -> str:
    """Send one real Telegram dice animation for a child bot
    (v1.1.52): client.send_dice(chat_id) — the router only marks
    the command (see the "dice" key), this does the network call.
    Returns the reply text (always a string — the rolled value
    when Telegram returned it, so the user sees the number too).
    Never raises."""
    if client is None or chat_id is None:
        return "Bot abhi ready nahi hai — thodi der baad try karo 🙂"
    try:
        sent = await client.send_dice(chat_id)
    except Exception as exc:
        return f"Dice nahi gira paya — {exc} 🙂"
    value = getattr(getattr(sent, "dice", None), "value", None)
    if isinstance(value, int):
        return f"🎲 Dice gira — {value}!"
    return "🎲 Dice gira!"


def route_child_message(bot: dict, text: str, user_id: int,
                        now: float = None, is_group: bool = False,
                        user_name: str = "",
                        is_reply_to_bot: bool = False,
                        user_username: str = "",
                        is_group_admin: bool = False,
                        reply_to_user_id=None,
                        block_target_id=None,
                        chat_id=None,
                        mention_target_id=None) -> dict:
    """Route one incoming message for a child bot.
    Returns {"text": str|None, "buttons": [...], "ai": bool}.
    ai=True means: no fixed reply — answer with the bot's AI chat.
    (v1.1.11) is_group=True when the message came from a group chat:
    with AI in groups OFF, group AI chat is simply ignored (text None,
    ai False) — keywords and commands still work, DM AI chat is
    unaffected. (v1.1.12) quiet hours: inside the bot's quiet window
    (IST) keyword replies AND AI chat are both ignored — commands
    still work, and the child handler skips counting entirely.
    (v1.1.13) banned words: a non-command message containing a banned
    word (whole-word, case-insensitive) gets one polite notice and no
    keyword/command/AI processing — commands are never affected, and
    the child handler skips counting/user record/alert for it too.
    (v1.1.14) /rules works for every bot (custom text when set, else
    the default group rules — the Welcome template's /rules text);
    /joke rotates through the bot's fixed joke list by message count
    (a bot without a joke list falls through to its /joke command
    text, then to custom commands). (v1.1.16) /dice rotates through
    the bot's fixed dice faces the same way (a bot without a dice
    list falls through to its /dice command text). (v1.1.21) /quote
    rotates through the bot's fixed quote list the same way (a bot
    without a quote list falls through to its /quote command text).
    (v1.1.25) /riddle rotates through the bot's fixed riddle list
    the same way (a bot without a riddle list falls through to its
    /riddle command text). (v1.1.26) /workout rotates through the
    bot's fixed health-tip list the same way (a bot without a tip
    list falls through to its /workout command text), and a {name}
    placeholder in a keyword reply is replaced by the sender's
    first name at reply time. (v1.1.27) /birthday rotates through
    the bot's fixed wish list the same way (a bot without a wish
    list falls through to its /birthday command text), and keyword
    replies, the /start welcome text and the group-welcome text
    all support {name} {date} {time} (IST) through the one shared
    fill_placeholders helper.
    (v1.1.18) /id
    replies with the user's own Telegram id (+ first name when the
    caller passes user_name) for every bot, even with AI off, and is
    never counted as a command; /roll replies with a random 1–6 dice
    result for every bot (the Dice Bot template's command); /time
    (v1.1.33) replies with the current IST date + time for every
    bot, DM + group, and is never counted as a command, like /id;
    (v1.1.50) /coin replies with a random Heads/Tails flip for
    every bot, like /roll; /poll (group-only) builds a real
    Telegram poll from "/poll Sawal | Option1 | Option2" — bare
    /poll falls through to the bot's own /poll command (the Poll
    Bot template's fixed text), and a bot without one gets the
    usage text instead;
    (v1.1.51) /rps <stone|paper|scissors> plays rock-paper-
    scissors vs the bot (Hindi moves + r/p/s accepted), DM +
    group; /block + /unblock are owner-only — the owner blocks
    or unblocks a user by reply, numeric id, or an @username
    the handler resolved (block_target_id); a blocked user is
    ignored by the child handler (see is_bot_user_blocked) and
    the owner can never be blocked;
    /start carries "start": True so the handler can add the
    About/Help/Feedback quick buttons in a private chat.
    (v1.1.19) ai_mention_only: in a group, AI chat replies only
    when the message @-mentions the bot's @username or is a reply
    to one of the bot's own messages (the handler passes
    is_reply_to_bot); keywords/commands still work, DM AI is
    unaffected, and ai_in_groups OFF still wins."""
    text = (text or "").strip()
    commands = bot.get("commands") or {}
    # (v1.1.53) Night mode — 23:00–07:00 IST the bot does not
    # reply to non-owner messages at all: no command, keyword or
    # AI handling, and text None means "send nothing". The owner
    # still works. The child _route gates the same way before
    # counting/recording, so this branch is the testable pure
    # half (direct route calls).
    if (user_id != bot.get("owner_id")
            and is_night_mode_active(bot, now=now)):
        return {"text": None, "buttons": None, "ai": False}
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        if cmd == "/help":
            return {"text": help_text(bot), "buttons": None, "ai": False}
        if cmd == "/stats":
            # (v1.1.47) Owner-only, but a non-owner now gets a
            # polite owner-only notice instead of falling through
            # to "Ye command nahi hai" (cycle-38 log gap).
            if user_id == bot.get("owner_id"):
                return {"text": stats_text(bot), "buttons": None,
                        "ai": False}
            return {"text": STATS_OWNER_ONLY_NOTICE, "buttons": None,
                    "ai": False}
        if cmd == "/about":
            # v1.1.8: /about works for EVERY bot (custom text when
            # set, else the default line) — not just File Store bots.
            return {"text": bot_about_text(bot),
                    "buttons": None, "ai": False}
        if cmd == "/rules":
            # v1.1.14: /rules works for EVERY bot (custom text when
            # set, else the default group rules) — the Welcome
            # template's /rules text IS the default, so its bots
            # behave exactly as before.
            return {"text": bot_rules_text(bot),
                    "buttons": None, "ai": False}
        if cmd == "/feedback":
            # v1.1.10: /feedback <text> — any user, works even when
            # the bot's AI is OFF (this branch runs before AI chat).
            # The "feedback" key carries the text for the child
            # handler, which DMs it to the owner; "text" is the
            # thanks reply the user sees.
            ok, res = parse_feedback_text(text)
            if not ok:
                return {"text": res, "buttons": None, "ai": False}
            return {"text": FEEDBACK_THANKS, "buttons": None,
                    "ai": False, "feedback": res}
        if cmd == "/report":
            # v1.1.47: /report <text> — any user, works even when
            # the bot's AI is OFF (this branch runs before AI chat).
            # Mirrors /feedback, but a report is NOT stored in
            # bot["feedbacks"] and does NOT increment
            # feedback_count — the "report" key carries the text
            # for the child handler, which DMs it to the owner;
            # "text" is the thanks reply the user sees.
            ok, res = parse_report_text(text)
            if not ok:
                return {"text": res, "buttons": None, "ai": False}
            return {"text": REPORT_THANKS, "buttons": None,
                    "ai": False, "report": res}
        if cmd == "/suggest":
            # (v1.1.55) /suggest <text> — an IDEA for the bot
            # owner, not a problem. Mirrors /report exactly, but
            # the forwarded DM says "Suggestion" and the thanks
            # reply is different, so the owner can tell the two
            # apart. Works even when the bot's AI is OFF (this
            # branch runs before AI chat).
            ok, res = parse_suggest_text(text)
            if not ok:
                return {"text": res, "buttons": None, "ai": False}
            return {"text": SUGGEST_THANKS, "buttons": None,
                    "ai": False, "suggestion": res}
        if cmd == "/start":
            # v1.1.9: welcome OFF means the built-in default greeting,
            # not the owner's custom welcome text. Buttons (if any)
            # still come from the /start command config.
            cfg = commands.get("/start") or {}
            if is_welcome_enabled(bot):
                text = cfg.get("text") or bot.get("welcome", "")
            else:
                text = default_welcome_text(bot)
            # (v1.1.27) The welcome text supports {name} {date}
            # {time} — filled here through the shared helper, so
            # /start behaves like keyword replies.
            text = fill_placeholders(text, name=user_name, now=now)
            # (v1.1.18) "start": True tells the handler this is a
            # /start reply, so it can add the About/Help/Feedback
            # quick buttons in a private chat (never in a group).
            return {"text": text,
                    "buttons": cfg.get("buttons") or None, "ai": False,
                    "start": True}
        if cmd == "/id":
            # v1.1.18: /id works for EVERY bot, even when AI chat is
            # OFF — the user's own Telegram id (+ first name when
            # the caller passed it). Never a counted command.
            reply = f"🆔 Tumhari ID: {user_id}"
            name = (user_name or "").strip()
            if name:
                reply += f"\nNaam: {name}"
            return {"text": reply, "buttons": None, "ai": False}
        if cmd == "/roll":
            # v1.1.18: the Dice Bot's /roll — a random 1–6 dice result
            # for every bot (same face style as the Game Bot's /dice).
            # It runs before the command lookup, so it always rolls.
            return {"text": f"🎲 Dice gira — {random.randint(1, 6)}!",
                    "buttons": None, "ai": False}
        if cmd == "/coin":
            # v1.1.50: /coin — a coin flip for every bot, like
            # /roll. Runs before the command lookup, so a custom
            # /coin can never shadow it — see RESERVED_COMMANDS.
            return {"text": f"🪙 {random.choice(['Heads', 'Tails'])}"
                            " aaya!",
                    "buttons": None, "ai": False}
        if cmd == "/8ball":
            # v1.1.52: /8ball <question> — a magic 8-ball answer
            # for every bot, like /coin. Runs before the command
            # lookup, so a custom /8ball can never shadow it —
            # see RESERVED_COMMANDS. Never a counted command
            # (see record_bot_message) and never AI — the answer
            # is one random fixed Hinglish line. A bare /8ball
            # (no question) gets the usage hint instead.
            parts = (text or "").strip().split(None, 1)
            if len(parts) < 2 or not parts[1].strip():
                return {"text": EIGHTBALL_USAGE_TEXT,
                        "buttons": None, "ai": False}
            return {"text": random.choice(EIGHTBALL_ANSWERS),
                    "buttons": None, "ai": False}
        if cmd == "/trivia":
            # v1.1.53: /trivia — a rotating general-knowledge
            # question WITH its answer, for every bot, like
            # /8ball. Runs before the command lookup, so a custom
            # /trivia can never shadow it — see RESERVED_COMMANDS.
            # Never a counted command (see record_bot_message)
            # and never AI — the pair rotates by msg_count, so
            # consecutive /trivias differ. No argument needed.
            idx = bot.get("msg_count", 0) % len(TRIVIA)
            return {"text": trivia_reply_text(idx),
                    "buttons": None, "ai": False}
        if cmd == "/slots":
            # (v1.1.54) /slots — a slot machine for every bot, like
            # /coin. Runs before the command lookup, so a custom
            # /slots can never shadow it — see RESERVED_COMMANDS.
            # Never a counted command (see record_bot_message) and
            # never AI — three random reels, jackpot on three of a
            # kind, small win on any pair. No argument needed.
            return {"text": slots_result_text(spin_slots()),
                    "buttons": None, "ai": False}
        if cmd == "/couple":
            # (v1.1.54) /couple — couple of the day, group-only,
            # for every bot, like /trivia. Runs before the command
            # lookup, so a custom /couple can never shadow it —
            # see RESERVED_COMMANDS. Never a counted command and
            # never AI — the pair is deterministic per group per
            # IST day (see couple_reply_text). A DM gets the
            # group-only line.
            if not is_group:
                return {"text": "💑 /couple sirf group me chalta "
                                "hai 🙂 — group me likho, main aaj "
                                "ka couple bataunga!",
                        "buttons": None, "ai": False}
            return {"text": couple_reply_text(
                        bot, chat_id, today_ist_str(now)),
                    "buttons": None, "ai": False}
        if cmd == "/giveaway":
            # (v1.1.55) /giveaway <prize> — group-only, owner-only.
            # Opens one giveaway per group (see start_giveaway);
            # the Join button rides as a routed "markup" (the
            # same key /reminders uses), so the handler sends it
            # with the announcement. Never a counted command and
            # never AI.
            if not is_group:
                return {"text": "🎁 /giveaway sirf group me chalta "
                                "hai 🙂 — group me likho, main "
                                "giveaway shuru karunga!",
                        "buttons": None, "ai": False}
            if user_id != bot.get("owner_id"):
                return {"text": "Ye command sirf bot ke owner ke "
                                "liye hai 🙂",
                        "buttons": None, "ai": False}
            parts = (text or "").strip().split(None, 1)
            prize = parts[1].strip() if len(parts) > 1 else ""
            ok, res = start_giveaway(bot, chat_id, prize, user_id)
            if not ok:
                return {"text": res, "buttons": None, "ai": False}
            return {"text": res, "buttons": None, "ai": False,
                    "markup": giveaway_markup(chat_id)}
        if cmd == "/draw":
            # (v1.1.55) /draw — group-only, owner-only. Picks a
            # random winner from the group's active giveaway and
            # closes it (see draw_giveaway). Never a counted
            # command and never AI.
            if not is_group:
                return {"text": "🎁 /draw sirf group me chalta "
                                "hai 🙂 — group me likho!",
                        "buttons": None, "ai": False}
            if user_id != bot.get("owner_id"):
                return {"text": "Ye command sirf bot ke owner ke "
                                "liye hai 🙂",
                        "buttons": None, "ai": False}
            ok, res = draw_giveaway(bot, chat_id)
            return {"text": res, "buttons": None, "ai": False}
        if cmd == "/streak":
            # (v1.1.55) /streak — DM + group. The streak advanced
            # at record time (record_bot_user → advance_user_streak),
            # so this only reads it — current + best, in IST days.
            # Never a counted command and never AI.
            return {"text": streak_reply_text(bot, user_id),
                    "buttons": None, "ai": False}
        if cmd == "/whois":
            # (v1.1.54) /whois — user details for every bot, DM +
            # group, like /id. Runs before the command lookup, so
            # a custom /whois can never shadow it — see
            # RESERVED_COMMANDS. Never a counted command and never
            # AI. Target: a reply to a user's message wins (unless
            # it is a reply to the bot itself — that reads as
            # self), else an @username the handler resolved
            # (mention_target_id) or a numeric id, else self. An
            # @username that did not resolve is an error, never a
            # silent self-lookup.
            target = None
            if reply_to_user_id is not None and not is_reply_to_bot:
                target = reply_to_user_id
            else:
                parts = (text or "").strip().split()
                if len(parts) >= 2:
                    arg = parts[1].strip()
                    if arg.startswith("@"):
                        if mention_target_id is None:
                            return {"text": "Ye user nahi mila 🙂",
                                    "buttons": None, "ai": False}
                        target = mention_target_id
                    elif arg.lstrip("-").isdigit():
                        target = int(arg)
            if target is None:
                target = user_id
            return {"text": whois_reply_text(bot, target, user_id),
                    "buttons": None, "ai": False}
        if cmd == "/calc":
            # (v1.1.54) /calc <expression> — safe arithmetic for
            # every bot, DM + group, like /coin. Runs before the
            # command lookup, so a custom /calc can never shadow
            # it — see RESERVED_COMMANDS. Never a counted command
            # and never AI — ast parsing only, no eval/exec (see
            # calc_eval). A bare /calc gets the usage hint.
            parts = (text or "").strip().split(None, 1)
            if len(parts) < 2 or not parts[1].strip():
                return {"text": CALC_USAGE_TEXT,
                        "buttons": None, "ai": False}
            return {"text": calc_reply_text(parts[1]),
                    "buttons": None, "ai": False}
        if cmd == "/rps":
            # v1.1.51: /rps <stone|paper|scissors> — rock-paper-
            # scissors vs the bot, DM + group. Runs before the
            # command lookup, so a custom /rps can never shadow
            # it — see RESERVED_COMMANDS. It IS a counted
            # command (like /coin), not a utility. Hindi moves
            # (patthar/kaagaz/kainchi) and r/p/s work too.
            parts = text.split()
            arg = parts[1].lower() if len(parts) > 1 else ""
            move = RPS_ALIASES.get(arg)
            if move is None:
                return {"text": RPS_USAGE_TEXT,
                        "buttons": None, "ai": False}
            bot_move = random.choice(list(RPS_MOVES))
            return {"text": rps_reply_text(move, bot_move),
                    "buttons": None, "ai": False}
        if cmd in ("/block", "/unblock"):
            # v1.1.51: /block + /unblock — owner-only, inside the
            # child bot. The target comes from a reply, a numeric
            # id, or an @username the handler already resolved
            # (block_target_id). Blocked users are ignored by the
            # child handler (is_bot_user_blocked reads
            # blocked_users); the owner can never be blocked.
            # The router mutates bot["blocked_users"] — the child
            # _route saves the bot after routing.
            if user_id != bot.get("owner_id"):
                return {"text": "Ye command sirf bot ke owner ke "
                                "liye hai 🙂",
                        "buttons": None, "ai": False}
            target, err = parse_block_target(
                text, reply_to_user_id=reply_to_user_id,
                resolved_username_id=block_target_id)
            if target is None:
                return {"text": err, "buttons": None, "ai": False}
            if target == bot.get("owner_id"):
                return {"text": "Khud ko block nahi kar sakte 🙂",
                        "buttons": None, "ai": False}
            blocked = bot.get("blocked_users")
            if not isinstance(blocked, list):
                blocked = bot["blocked_users"] = []
            blocked = [u for u in blocked if isinstance(u, int)]
            bot["blocked_users"] = blocked
            if cmd == "/block":
                if target in blocked:
                    return {"text": "Ye user pehle se blocked hai 🙂",
                            "buttons": None, "ai": False}
                blocked.append(target)
                # (v1.1.53) A successful block counts in this
                # week's blocks — the "Is hafte ke blocks" stat.
                record_weekly_block(bot, now=now)
                return {"text": f"🚫 User {target} block ho gaya.",
                        "buttons": None, "ai": False}
            if target not in blocked:
                return {"text": "Ye user blocked hi nahi hai 🙂",
                        "buttons": None, "ai": False}
            blocked.remove(target)
            return {"text": f"✅ User {target} unblock ho gaya.",
                    "buttons": None, "ai": False}
        if cmd == "/time":
            # v1.1.33: /time works for EVERY bot, DM + group — the
            # current IST date + time (the same {date} / {time}
            # shapes as keyword replies, via fill_placeholders).
            # It runs before the command lookup, so a custom /time
            # can never shadow it — see RESERVED_COMMANDS.
            return {"text": fill_placeholders(
                        "📅 {date}\n🕐 {time} IST", now=now),
                    "buttons": None, "ai": False}
        if cmd == "/poll":
            # v1.1.50: /poll Sawal | Option1 | Option2 — a REAL
            # Telegram poll, group-only. Bare "/poll" (no args)
            # falls through to the bot's own /poll command (the
            # Poll Bot template's fixed text) — a bot without one
            # gets the usage text instead. A /poll WITH args is
            # handled here and never reaches the template command.
            # The router only parses; the handler sends the poll
            # (see perform_child_poll). It IS a counted command
            # (unlike /id / /time) — a poll that sends counts in
            # record_bot_message like /pin does.
            args = text[len(text.split()[0]):].strip()
            if not args:
                if "/poll" not in commands:
                    return {"text": POLL_USAGE_TEXT,
                            "buttons": None, "ai": False}
                # Has its own /poll command — fall through to it.
            elif not is_group:
                return {"text": POLL_GROUP_ONLY_TEXT,
                        "buttons": None, "ai": False}
            else:
                ok, question, options, err = parse_poll_text(text)
                if not ok:
                    return {"text": err, "buttons": None, "ai": False}
                return {"poll": {"question": question,
                                 "options": options},
                        "text": "🗳️ Poll bhej diya! ✅",
                        "buttons": None, "ai": False}
        if cmd == "/remind":
            # v1.1.45: /remind <minutes> <text> — DM only, the
            # reminder fires from the existing 60s loop. In a
            # group it is refused with a short notice (groups
            # never get reminders). Never a counted command (see
            # record_bot_message) — a utility like /id and /time.
            # The add mutates bot["reminders"]; the child _route
            # saves the bot after routing, like keyword hits.
            if is_group:
                return {"text": "⏰ Reminder sirf DM me set hota "
                                "hai 🙂 Bot ko DM me /remind likho.",
                        "buttons": None, "ai": False}
            ok, minutes, res = parse_remind_text(text)
            if not ok:
                return {"text": res, "buttons": None, "ai": False}
            ok, msg = add_bot_reminder(bot, user_id, minutes, res)
            return {"text": msg, "buttons": None, "ai": False}
        if cmd == "/reminders":
            # v1.1.45: list the user's active reminders with a
            # cancel button each (the "markup" key carries the
            # callback keyboard — the child _route prefers it over
            # the URL buttons). DM only — in a group there is
            # nothing to list (reminders are DM-only). Never a
            # counted command, like /remind.
            if is_group:
                return {"text": "⏰ Reminders sirf DM me hote hain 🙂",
                        "buttons": None, "ai": False}
            return {"text": reminders_list_text(bot, user_id),
                    "buttons": None, "ai": False,
                    "markup": reminders_markup(bot, user_id)}
        if cmd == "/afk":
            # v1.1.46: /afk [reason] — group + DM. "/afk off" clears
            # it (a polite line when the user was not AFK); anything
            # else sets it with the reason (capped). The AFK map is
            # in-memory only (set_afk) — never in data.json. The
            # welcome-back clear on the user's next own message
            # lives in the child _route, not here.
            parts = (text or "").strip().split(None, 1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg.lower() == "off":
                back = clear_afk(bot.get("id"), user_id, now=now)
                if back is None:
                    return {"text": "Tum AFK pe the hi nahi 🙂",
                            "buttons": None, "ai": False}
                return {"text": "AFK band ho gaya ✅ " + back,
                        "buttons": None, "ai": False}
            return {"text": set_afk(
                        bot.get("id"), user_id, reason=arg,
                        username=user_username, name=user_name, now=now),
                    "buttons": None, "ai": False}
        if cmd in ("/pin", "/unpin", "/purge"):
            # v1.1.46: group admin actions. The pure router only
            # gates group-only + parses the count — the network
            # (admin checks, pin/unpin/delete) runs in the child
            # _route via the "admin_action" key below.
            if not is_group:
                return {"text": "Ye command sirf group me chalta hai 🙂",
                        "buttons": None, "ai": False}
            if cmd == "/purge":
                ok, count, err = parse_purge_count(text)
                if not ok:
                    return {"text": err, "buttons": None, "ai": False}
                return {"text": None, "buttons": None, "ai": False,
                        "admin_action": {"action": "purge",
                                         "count": count}}
            return {"text": None, "buttons": None, "ai": False,
                    "admin_action": {"action": cmd[1:]}}
        if cmd in ("/savenote", "/note", "/notes", "/delnote"):
            # v1.1.46: group notes — group only, stored on the bot
            # record. Saving/deleting needs the bot owner or a group
            # admin (is_group_admin comes from the child _route,
            # which checks get_chat_member for these two commands).
            if not is_group:
                return {"text": "Notes sirf group me chalte hain 🙂",
                        "buttons": None, "ai": False}
            can_manage = (user_id == bot.get("owner_id")
                          or is_group_admin)
            if cmd == "/savenote":
                parts = (text or "").strip().split(None, 2)
                if len(parts) < 3:
                    return {"text": "Usage: /savenote <naam> <text>\n"
                                    "Jaise: /savenote rules Group ke "
                                    "rules...",
                            "buttons": None, "ai": False}
                ok, res = save_group_note(bot, parts[1], parts[2],
                                          can_manage)
                return {"text": res, "buttons": None, "ai": False}
            if cmd == "/note":
                parts = (text or "").strip().split()
                if len(parts) < 2:
                    return {"text": "Usage: /note <naam>\n"
                                    "Jaise: /note rules",
                            "buttons": None, "ai": False}
                note = get_group_note(bot, parts[1])
                if note is None:
                    return {"text": "Aisa koi note nahi hai 🙂 "
                                    "/notes se list dekho",
                            "buttons": None, "ai": False}
                return {"text": note, "buttons": None, "ai": False}
            if cmd == "/notes":
                names = list_group_note_names(bot)
                if not names:
                    return {"text": "Abhi koi note nahi hai 🙂",
                            "buttons": None, "ai": False}
                lines = ["📌 Saved notes:"] + \
                    [f"• {n}" for n in names]
                return {"text": "\n".join(lines),
                        "buttons": None, "ai": False}
            parts = (text or "").strip().split()
            if len(parts) < 2:
                return {"text": "Usage: /delnote <naam>\n"
                                "Jaise: /delnote rules",
                        "buttons": None, "ai": False}
            ok, res = delete_group_note(bot, parts[1], can_manage)
            return {"text": res, "buttons": None, "ai": False}
        if cmd == "/joke":
            # v1.1.14: Joke Bot's /joke rotates through the bot's
            # fixed joke list (by message count — every /joke is a
            # message, so consecutive /jokes differ). A bot with no
            # joke list falls through to its /joke command text.
            jokes = [j for j in (bot.get("jokes") or [])
                     if isinstance(j, str) and j.strip()]
            if jokes:
                idx = bot.get("msg_count", 0) % len(jokes)
                record_command_use(bot, cmd)
                return {"text": jokes[idx],
                        "buttons": None, "ai": False}
        if cmd == "/dice":
            # v1.1.16: Game Bot's /dice rotates through the bot's
            # fixed dice faces (by message count — every /dice is a
            # message, so consecutive /dices differ). A bot with no
            # dice list falls through to its /dice command text.
            faces = [d for d in (bot.get("dice") or [])
                     if isinstance(d, str) and d.strip()]
            if faces:
                idx = bot.get("msg_count", 0) % len(faces)
                record_command_use(bot, cmd)
                return {"text": faces[idx],
                        "buttons": None, "ai": False}
        if cmd == "/quote":
            # v1.1.21: Quote Bot's /quote rotates through the bot's
            # fixed quote list (by message count — every /quote is
            # a message, so consecutive /quotes differ). A bot with
            # no quote list falls through to its /quote command text.
            quotes = [q for q in (bot.get("quotes") or [])
                      if isinstance(q, str) and q.strip()]
            if quotes:
                idx = bot.get("msg_count", 0) % len(quotes)
                record_command_use(bot, cmd)
                return {"text": quotes[idx],
                        "buttons": None, "ai": False}
        if cmd == "/fact":
            # v1.1.22: Fact Bot's /fact rotates through the bot's
            # fixed fact list (by message count — every /fact is a
            # message, so consecutive /facts differ). A bot with no
            # fact list falls through to its /fact command text.
            facts = [f for f in (bot.get("facts") or [])
                     if isinstance(f, str) and f.strip()]
            if facts:
                idx = bot.get("msg_count", 0) % len(facts)
                record_command_use(bot, cmd)
                return {"text": facts[idx],
                        "buttons": None, "ai": False}
        if cmd == "/recipe":
            # v1.1.23: Recipe Bot's /recipe rotates through the
            # bot's fixed recipe list (by message count — every
            # /recipe is a message, so consecutive /recipes
            # differ). A bot with no recipe list falls through to
            # its /recipe command text.
            recipes = [r for r in (bot.get("recipes") or [])
                       if isinstance(r, str) and r.strip()]
            if recipes:
                idx = bot.get("msg_count", 0) % len(recipes)
                record_command_use(bot, cmd)
                return {"text": recipes[idx],
                        "buttons": None, "ai": False}
        if cmd == "/story":
            # v1.1.24: Story Bot's /story rotates through the
            # bot's fixed story list (by message count — every
            # /story is a message, so consecutive /stories
            # differ). A bot with no story list falls through to
            # its /story command text.
            stories = [s for s in (bot.get("stories") or [])
                       if isinstance(s, str) and s.strip()]
            if stories:
                idx = bot.get("msg_count", 0) % len(stories)
                record_command_use(bot, cmd)
                return {"text": stories[idx],
                        "buttons": None, "ai": False}
        if cmd == "/riddle":
            # v1.1.25: Riddle Bot's /riddle rotates through the
            # bot's fixed riddle list (by message count — every
            # /riddle is a message, so consecutive /riddles
            # differ). A bot with no riddle list falls through to
            # its /riddle command text.
            riddles = [r for r in (bot.get("riddles") or [])
                       if isinstance(r, str) and r.strip()]
            if riddles:
                idx = bot.get("msg_count", 0) % len(riddles)
                record_command_use(bot, cmd)
                return {"text": riddles[idx],
                        "buttons": None, "ai": False}
        if cmd == "/workout":
            # v1.1.26: Health Bot's /workout rotates through the
            # bot's fixed health-tip list (by message count — every
            # /workout is a message, so consecutive /workouts
            # differ). A bot with no tip list falls through to its
            # /workout command text.
            # (v1.1.45) Fitness Bot shares /workout: a bot with no
            # health_tips rotates its fitness_tips instead — a
            # Fitness bot rotates FITNESS_TIPS, a Health bot keeps
            # HEALTH_TIPS (apply_template clears the other list,
            # so a bot never has both).
            tips = [t for t in (bot.get("health_tips") or [])
                    if isinstance(t, str) and t.strip()]
            if not tips:
                tips = [t for t in (bot.get("fitness_tips") or [])
                        if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/birthday":
            # v1.1.27: Birthday Bot's /birthday rotates through the
            # bot's fixed wish list (by message count — every
            # /birthday is a message, so consecutive /birthdays
            # differ). A bot with no wish list falls through to its
            # /birthday command text.
            wishes = [w for w in (bot.get("birthday_wishes") or [])
                      if isinstance(w, str) and w.strip()]
            if wishes:
                idx = bot.get("msg_count", 0) % len(wishes)
                record_command_use(bot, cmd)
                return {"text": wishes[idx],
                        "buttons": None, "ai": False}
        if cmd == "/trip":
            # v1.1.28: Travel Bot's /trip rotates through the
            # bot's fixed travel-tip list (by message count — every
            # /trip is a message, so consecutive /trips differ).
            # A bot with no tip list falls through to its /trip
            # command text.
            tips = [t for t in (bot.get("travel_tips") or [])
                    if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/cricket":
            # v1.1.29: Cricket Bot's /cricket rotates through the
            # bot's fixed cricket-fact list (by message count —
            # every /cricket is a message, so consecutive
            # /crickets differ). A bot with no fact list falls
            # through to its /cricket command text.
            facts = [f for f in (bot.get("cricket_facts") or [])
                     if isinstance(f, str) and f.strip()]
            if facts:
                idx = bot.get("msg_count", 0) % len(facts)
                record_command_use(bot, cmd)
                return {"text": facts[idx],
                        "buttons": None, "ai": False}
        if cmd == "/movie":
            # v1.1.30: Movie Bot's /movie rotates through the
            # bot's fixed movie-fact list (by message count —
            # every /movie is a message, so consecutive /movies
            # differ). A bot with no fact list falls through to
            # its /movie command text.
            facts = [f for f in (bot.get("movie_facts") or [])
                     if isinstance(f, str) and f.strip()]
            if facts:
                idx = bot.get("msg_count", 0) % len(facts)
                record_command_use(bot, cmd)
                return {"text": facts[idx],
                        "buttons": None, "ai": False}
        if cmd == "/tech":
            # v1.1.31: Tech Bot's /tech rotates through the
            # bot's fixed tech-tip list (by message count —
            # every /tech is a message, so consecutive /techs
            # differ). A bot with no tip list falls through to
            # its /tech command text.
            tips = [t for t in (bot.get("tech_tips") or [])
                    if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/motivate":
            # v1.1.32: Motivation Bot's /motivate rotates through
            # the bot's fixed motivational-line list (by message
            # count — every /motivate is a message, so consecutive
            # /motivates differ). A bot with no line list falls
            # through to its /motivate command text.
            lines = [ln for ln in (bot.get("motivation_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd == "/offer":
            # v1.1.36: Shopping Bot's /offer rotates through the
            # bot's fixed offer list (by message count — every
            # /offer is a message, so consecutive /offers differ).
            # A bot with no offer list falls through to its /offer
            # command text.
            offers = [o for o in (bot.get("offers") or [])
                      if isinstance(o, str) and o.strip()]
            if offers:
                idx = bot.get("msg_count", 0) % len(offers)
                record_command_use(bot, cmd)
                return {"text": offers[idx],
                        "buttons": None, "ai": False}
        if cmd == "/weather":
            # v1.1.37: Weather Bot's /weather rotates through the
            # bot's fixed weather-tip list (by message count —
            # every /weather is a message, so consecutive
            # /weathers differ). A bot with no tip list falls
            # through to its /weather command text.
            tips = [t for t in (bot.get("weather_tips") or [])
                    if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/bhajan":
            # v1.1.38: Bhakti Bot's /bhajan rotates through the
            # bot's fixed bhajan list (by message count — every
            # /bhajan is a message, so consecutive /bhajans
            # differ). A bot with no bhajan list falls through
            # to its /bhajan command text.
            lines = [ln for ln in (bot.get("bhajan_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd == "/match":
            # v1.1.39: Sports Bot's /match rotates through the
            # bot's fixed sports list (by message count — every
            # /match is a message, so consecutive /matches
            # differ). A bot with no sports list falls through
            # to its /match command text.
            lines = [ln for ln in (bot.get("sports_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd == "/word":
            # v1.1.40: English Bot's /word rotates through the
            # bot's fixed English-word list (by message count —
            # every /word is a message, so consecutive /words
            # differ). A bot with no word list falls through
            # to its /word command text.
            words = [w for w in (bot.get("english_words") or [])
                     if isinstance(w, str) and w.strip()]
            if words:
                idx = bot.get("msg_count", 0) % len(words)
                record_command_use(bot, cmd)
                return {"text": words[idx],
                        "buttons": None, "ai": False}
        if cmd == "/gk":
            # v1.1.41: GK Bot's /gk rotates through the bot's
            # fixed GK list (by message count — every /gk is a
            # message, so consecutive /gks differ). A bot with
            # no GK list falls through to its /gk command text.
            lines = [ln for ln in (bot.get("gk_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd == "/wish":
            # v1.1.42: Festival Bot's /wish rotates through the
            # bot's fixed festival-wish list (by message count —
            # every /wish is a message, so consecutive /wishes
            # differ). A bot with no wish list falls through to
            # its /wish command text.
            wishes = [w for w in (bot.get("festival_wishes") or [])
                      if isinstance(w, str) and w.strip()]
            if wishes:
                idx = bot.get("msg_count", 0) % len(wishes)
                record_command_use(bot, cmd)
                return {"text": wishes[idx],
                        "buttons": None, "ai": False}
        if cmd == "/pet":
            # v1.1.43: Pet Bot's /pet rotates through the bot's
            # fixed pet-fact list (by message count — every /pet
            # is a message, so consecutive /pets differ). A bot
            # with no fact list falls through to its /pet
            # command text.
            facts = [f for f in (bot.get("pet_facts") or [])
                     if isinstance(f, str) and f.strip()]
            if facts:
                idx = bot.get("msg_count", 0) % len(facts)
                record_command_use(bot, cmd)
                return {"text": facts[idx],
                        "buttons": None, "ai": False}
        if cmd == "/nature":
            # v1.1.44: Nature Bot's /nature rotates through the
            # bot's fixed nature-fact list (by message count —
            # every /nature is a message, so consecutive /natures
            # differ). A bot with no fact list falls through to
            # its /nature command text.
            facts = [f for f in (bot.get("nature_facts") or [])
                     if isinstance(f, str) and f.strip()]
            if facts:
                idx = bot.get("msg_count", 0) % len(facts)
                record_command_use(bot, cmd)
                return {"text": facts[idx],
                        "buttons": None, "ai": False}
        if cmd == "/love":
            # v1.1.47: Love Bot's /love rotates through the bot's
            # fixed romantic-line list (by message count — every
            # /love is a message, so consecutive /loves differ).
            # A bot with no line list falls through to its /love
            # command text.
            lines = [ln for ln in (bot.get("love_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd == "/car":
            # v1.1.48: Car Bot's /car rotates through the bot's
            # fixed car-tip list (by message count — every /car
            # is a message, so consecutive /cars differ). A bot
            # with no tip list falls through to its /car
            # command text.
            tips = [t for t in (bot.get("car_tips") or [])
                    if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/job":
            # v1.1.49: Job Bot's /job rotates through the bot's
            # fixed job-tip list (by message count — every /job
            # is a message, so consecutive /jobs differ). A bot
            # with no tip list falls through to its /job
            # command text.
            tips = [t for t in (bot.get("job_tips") or [])
                    if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/anime":
            # v1.1.50: Anime Bot's /anime rotates through the bot's
            # fixed anime-pick list (by message count — every
            # /anime is a message, so consecutive /animes differ).
            # A bot with no pick list falls through to its /anime
            # command text.
            tips = [t for t in (bot.get("anime_lines") or [])
                    if isinstance(t, str) and t.strip()]
            if tips:
                idx = bot.get("msg_count", 0) % len(tips)
                record_command_use(bot, cmd)
                return {"text": tips[idx],
                        "buttons": None, "ai": False}
        if cmd == "/friend":
            # v1.1.52: Friendship Bot's /friend rotates through the
            # bot's fixed friendship-line list (by message count —
            # every /friend is a message, so consecutive /friends
            # differ). A bot with no line list falls through to
            # its /friend command text.
            lines = [ln for ln in (bot.get("friendship_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd == "/meme":
            # v1.1.53: Meme Bot's /meme rotates through the bot's
            # fixed meme list (by message count — every /meme is
            # a message, so consecutive /memes differ). A bot
            # with no meme list falls through to its /meme
            # command text.
            lines = [ln for ln in (bot.get("meme_lines") or [])
                     if isinstance(ln, str) and ln.strip()]
            if lines:
                idx = bot.get("msg_count", 0) % len(lines)
                record_command_use(bot, cmd)
                return {"text": lines[idx],
                        "buttons": None, "ai": False}
        if cmd in commands:
            cfg = commands[cmd] or {}
            # (v1.1.49) A command defined in bot["commands"]
            # that actually fires — built-ins never reach here
            # (/start / /help / /about return above), and the
            # helper itself skips them too.
            record_command_use(bot, cmd)
            return {"text": cfg.get("text") or bot.get("welcome", ""),
                    "buttons": cfg.get("buttons") or None, "ai": False}
        # v1.1.8: owner-added custom commands — fixed reply, served
        # before AI chat (keywords never match "/" text anyway).
        custom = bot.get("custom_commands") or {}
        if cmd in custom:
            return {"text": custom[cmd], "buttons": None, "ai": False}
        if cmd == "/dice":
            # v1.1.52 (fallback for the already-built per-bot
            # "Feedbacks saaf karo", v1.1.37): a REAL Telegram
            # dice animation instead of a text reply — but ONLY
            # when nothing else answered /dice above: no dice
            # list, no /dice template command, no owner-added
            # custom /dice. The handler sends the animation via
            # perform_child_dice (see the "dice" key below) —
            # this branch only marks it. DM + group, AI OFF,
            # never counted (see record_bot_message).
            return {"text": None, "buttons": None, "ai": False,
                    "dice": True}
        return {"text": "Ye command nahi hai 🙂 /help likho",
                "buttons": None, "ai": False}
    # v1.1.12: quiet hours — AI chat AND keyword replies are ignored
    # (no reply, no AI call). Commands above already answered.
    if is_quiet_hours_active(bot, now=now):
        return {"text": None, "buttons": None, "ai": False}
    # v1.1.13: banned words — one polite notice, no keyword/AI
    # processing. Commands above already answered, so they are
    # never affected by a banned word.
    if find_banned_word(bot, text):
        return {"text": BANNED_WORD_NOTICE, "buttons": None, "ai": False}
    lowered = text.lower()
    for word, reply in (bot.get("keywords") or {}).items():
        # Whole-word match, so "hi" does not fire inside "bhi".
        if re.search(r"\b" + re.escape(word.lower()) + r"\b", lowered):
            # (v1.1.20) Count the hit on the stored keyword, so the
            # Keywords screen can show how often each keyword fired.
            record_keyword_hit(bot, word)
            # v1.1.12: "a // b // c" replies — one picked at random.
            # (v1.1.26) {name} in the picked reply is replaced by
            # the sender's first name (route caller passes it).
            # (v1.1.27) {date} and {time} are replaced too — all
            # three through the one shared fill_placeholders.
            return {"text": fill_placeholders(
                        pick_keyword_reply(reply), name=user_name,
                        now=now),
                    "buttons": None, "ai": False}
    if bot.get("ai_chat"):
        # v1.1.7: AI switched OFF for this bot — keywords above still
        # matched, but AI chat is skipped with a polite fallback.
        # v1.1.8: the fallback is the owner's custom text when set.
        if not is_bot_ai_enabled(bot):
            return {"text": bot_ai_fallback_text(bot),
                    "buttons": None, "ai": False}
        # v1.1.11: AI in groups OFF — a group AI-chat message is
        # simply ignored (no reply at all, no AI call, no cooldown
        # notice). Keywords/commands above already answered.
        if is_group and not is_ai_in_groups_enabled(bot):
            return {"text": None, "buttons": None, "ai": False}
        # (v1.1.19) AI only when mentioned — in a group, AI chat
        # replies only when the message @-mentions the bot or is a
        # reply to one of the bot's own messages. Keywords/commands
        # above already answered; DM AI is unaffected; ai_in_groups
        # OFF (above) still wins.
        if is_group and is_ai_mention_only(bot):
            username = (bot.get("username") or "").strip().lower()
            mentioned = bool(username) and f"@{username}" in lowered
            if not mentioned and not is_reply_to_bot:
                return {"text": None, "buttons": None, "ai": False}
        # v1.1.8: per-user cooldown for AI chat only — too-fast
        # messages get one short notice and no AI call.
        if cooldown_blocked(bot, user_id, now=now):
            return {"text": COOLDOWN_NOTICE, "buttons": None, "ai": False}
        return {"text": None, "buttons": None, "ai": True}
    return {"text": "Samajh nahi aaya 🙂 /help likho",
            "buttons": None, "ai": False}


# --------------------------------------------------------------------------
# v1.1.19 — Poll Bot template, per-bot last-message timestamp,
# new-user first-message greeting, per-bot "AI only when
# mentioned" in groups, per-bot clear user list. Pure helpers (no
# network). None of these touch AI keys.
# --------------------------------------------------------------------------

def is_first_greeting_enabled(bot: dict) -> bool:
    """True unless the owner switched the first-DM greeting OFF for
    this bot. Bots created before v1.1.19 have no field — they read
    as ON (a new user gets the greeting)."""
    return bot.get("first_greeting", True) is not False


def set_first_greeting(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's first-DM greeting on/off and save. OFF
    means a first-time DM user just gets the normal routed reply —
    no extra greeting message."""
    bot["first_greeting"] = bool(on)
    store.set_bot(bot)


def first_greeting_text(bot: dict, name: str = "") -> str:
    """The greeting a first-time DM user gets (v1.1.19): the bot's
    welcome text — the built-in default when the owner's custom
    welcome is switched OFF, exactly like /start — plus a short
    /help hint. Sent as ONE extra message before the normal reply.
    (v1.1.27) The welcome text supports {name} {date} {time} —
    filled here through the shared helper (name defaults to
    "dost", exactly like the keyword path)."""
    if is_welcome_enabled(bot):
        welcome = (bot.get("welcome") or "").strip() \
            or default_welcome_text(bot)
    else:
        welcome = default_welcome_text(bot)
    return (f"{fill_placeholders(welcome, name=name)}"
            "\n\n/help se commands dekho 🙂")


def is_ai_mention_only(bot: dict) -> bool:
    """True only when the owner switched "AI only when mentioned"
    ON for this bot. Bots created before v1.1.19 have no field —
    they read as OFF (groups get AI replies as before)."""
    return bot.get("ai_mention_only", False) is True


def set_ai_mention_only(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's AI-mention-only mode on/off and save.
    ON only gates AI chat in group chats — keywords, commands and
    DM AI chat keep working (route_child_message)."""
    bot["ai_mention_only"] = bool(on)
    store.set_bot(bot)


def clear_bot_users(store: Store, bot: dict) -> int:
    """Clear a child bot's whole user list (v1.1.19): bot["users"],
    the Top-users counts (bot["user_msgs"]) and today's new-user
    count (bot["daily_new_users"] resets to 0 for today). Stats
    totals (msg_count, cmd_count, cmd_counts) and everything else
    are untouched. Returns how many users were cleared. Saves."""
    users = bot.get("users", []) or []
    n = len(users)
    bot["users"] = []
    bot["user_msgs"] = {}
    # (v1.1.43) Clearing all users clears their owner notes too —
    # the notes belong to the removed users.
    bot["user_notes"] = {}
    bot["daily_new_users"] = {
        "date": today_ist_str(),
        "count": 0,
    }
    store.set_bot(bot)
    return n


def clear_bot_feedbacks(store: Store, bot: dict) -> int:
    """Clear a child bot's whole feedback inbox (v1.1.37):
    bot["feedbacks"] AND the Stats count (bot["feedback_count"]
    → 0) go; everything else is untouched — other bots' inbox
    is never touched. Returns how many feedbacks were cleared.
    Saves."""
    entries = bot.get("feedbacks", []) or []
    n = len(entries) if isinstance(entries, list) else 0
    bot["feedbacks"] = []
    bot["feedback_count"] = 0
    store.set_bot(bot)
    return n


# --------------------------------------------------------------------------
# v1.1.20 — Stats last-7-days history, keyword hit counts, per-bot
# welcome buttons, per-bot group anti-flood, per-bot AI key masked
# status. Pure helpers (no network) except the store saves. The
# masked key display shows the last 4 chars ONLY — the full key is
# never returned, logged or echoed anywhere.
# --------------------------------------------------------------------------

def record_msg_history(bot: dict, now=None) -> None:
    """Count one message for today (IST) in bot["msg_history"]:
    {"YYYY-MM-DD": count}, keeping only the last 7 dates. Same
    date bumps the count, a new date starts at 1. Pure — the
    caller saves the bot."""
    today = today_ist_str(now)
    hist = bot.get("msg_history")
    if not isinstance(hist, dict):
        hist = bot["msg_history"] = {}
    hist = {d: n for d, n in hist.items()
            if isinstance(d, str)
            and re.match(r"^\d{4}-\d{2}-\d{2}$", d)
            and isinstance(n, int)}
    hist[today] = hist.get(today, 0) + 1
    if len(hist) > MAX_MSG_HISTORY_DAYS:
        hist = dict(sorted(hist.items())[-MAX_MSG_HISTORY_DAYS:])
    bot["msg_history"] = hist


def msg_history_lines(bot: dict) -> list:
    """The bot's last-7-days message history (v1.1.20): [(date,
    count)] newest first, only dates with at least one counted
    message. A bot with no history reads as []."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return []
    items = [(d, n) for d, n in hist.items()
             if isinstance(d, str) and isinstance(n, int) and n > 0]
    items.sort(reverse=True)
    return items[:MAX_MSG_HISTORY_DAYS]


def record_keyword_hit(bot: dict, keyword: str) -> None:
    """Count one keyword match (v1.1.20): bot["keyword_hits"] is
    {stored keyword: count}. The caller (route_child_message)
    passes the keyword exactly as stored, so the count lines up
    with the Keywords screen. Pure — the caller saves the bot."""
    hits = bot.setdefault("keyword_hits", {})
    if not isinstance(hits, dict):
        hits = bot["keyword_hits"] = {}
    count = hits.get(keyword)
    hits[keyword] = (count + 1) if isinstance(count, int) else 1


def keyword_hit_count(bot: dict, keyword: str) -> int:
    """How many times one keyword fired for this bot (v1.1.20).
    A keyword with no hits reads as 0 — old bots read as 0 too."""
    hits = bot.get("keyword_hits") or {}
    if not isinstance(hits, dict):
        return 0
    count = hits.get(keyword)
    return count if isinstance(count, int) else 0


def top_keyword(bot: dict):
    """The bot's most-hit keyword (v1.1.24): (keyword, count) from
    the existing bot["keyword_hits"] — no new stored field. Ties go
    to the earliest-added keyword (dict order — max returns the
    first maximal item). None when no keyword ever fired."""
    hits = bot.get("keyword_hits") or {}
    if not isinstance(hits, dict):
        return None
    valid = [(k, n) for k, n in hits.items()
             if isinstance(k, str) and isinstance(n, int) and n > 0]
    if not valid:
        return None
    return max(valid, key=lambda kv: kv[1])


def top_keyword_text(bot: dict) -> str:
    """The top keyword as "keyword (×N)" for the Stats screen and
    the stats export file (v1.1.24) — "—" when nothing fired yet."""
    top = top_keyword(bot)
    return f"{top[0]} (×{top[1]})" if top else "—"


def keyword_replies_total(bot: dict) -> int:
    """Total keyword replies served by this bot (v1.1.32): the sum
    of bot["keyword_hits"] — every keyword firing counts once, so
    it is the total, while top_keyword is only the single busiest
    one. A missing or damaged keyword_hits reads as 0 — old bots
    read as 0 too. Pure — no new stored field."""
    hits = bot.get("keyword_hits") or {}
    if not isinstance(hits, dict):
        return 0
    return sum(n for n in hits.values() if isinstance(n, int) and n > 0)


def welcome_buttons(bot: dict) -> list:
    """This bot's welcome buttons (v1.1.20): [{text, url}] — at
    most 2, text 1–30 chars, url http(s) and ≤ 200 chars. A damaged
    or over-long entry is dropped, never trusted — old bots read
    as []."""
    btns = bot.get("welcome_buttons")
    if not isinstance(btns, list):
        return []
    out = []
    for b in btns:
        if not isinstance(b, dict):
            continue
        text = str(b.get("text", "")).strip()
        url = str(b.get("url", "")).strip()
        if (text and len(text) <= MAX_WELCOME_BUTTON_TEXT_LEN
                and (url.startswith("http://")
                     or url.startswith("https://"))
                and len(url) <= MAX_WELCOME_BUTTON_URL_LEN):
            out.append({"text": text, "url": url})
    return out[:MAX_WELCOME_BUTTONS]


def add_welcome_button(store: Store, bot: dict, text: str,
                       url: str) -> tuple:
    """Add one welcome button (v1.1.20): text 1–30 chars, url must
    start with http:// or https:// and be ≤ 200 chars, max 2
    buttons per bot. Returns (ok, message)."""
    text = (text or "").strip()
    url = (url or "").strip()
    if not text:
        return False, "Button ka text khaali hai."
    if len(text) > MAX_WELCOME_BUTTON_TEXT_LEN:
        return False, (
            f"Button text bahut lamba hai ({len(text)} chars) — "
            f"max {MAX_WELCOME_BUTTON_TEXT_LEN} chars."
        )
    if not (url.startswith("http://") or url.startswith("https://")):
        return False, (
            "URL http:// ya https:// se shuru hona chahiye — "
            "jaise: https://t.me/username"
        )
    if len(url) > MAX_WELCOME_BUTTON_URL_LEN:
        return False, (
            f"URL bahut lambi hai ({len(url)} chars) — "
            f"max {MAX_WELCOME_BUTTON_URL_LEN} chars."
        )
    btns = welcome_buttons(bot)
    if len(btns) >= MAX_WELCOME_BUTTONS:
        return False, (
            f"Max {MAX_WELCOME_BUTTONS} welcome buttons — "
            "pehle koi delete karo."
        )
    btns.append({"text": text, "url": url})
    bot["welcome_buttons"] = btns
    store.set_bot(bot)
    return True, f"Button '{text}' add ho gaya ✅"


def delete_welcome_button(store: Store, bot: dict, index: int) -> bool:
    """Delete one welcome button by index (v1.1.20). Returns False
    when the index does not exist."""
    btns = welcome_buttons(bot)
    try:
        index = int(index)
    except (TypeError, ValueError):
        return False
    if 0 <= index < len(btns):
        del btns[index]
        bot["welcome_buttons"] = btns
        store.set_bot(bot)
        return True
    return False


def welcome_buttons_markup(bot: dict):
    """The bot's welcome buttons as an InlineKeyboardMarkup, or
    None when it has none — so a bot without buttons behaves
    exactly as before (v1.1.20)."""
    return markup_from_buttons(welcome_buttons(bot))


def group_flood_label(bot: dict) -> str:
    """The current group anti-flood choice label (Off by default)."""
    value = bot.get("group_flood", "off")
    return GROUP_FLOOD_OPTIONS.get(value, "Off")


def set_bot_group_flood(store: Store, bot: dict, value) -> tuple:
    """Set a child bot's group anti-flood limit (v1.1.20): "off" /
    "5" / "10" messages per user per 60 seconds in a group.
    Returns (ok, message)."""
    value = str(value or "off").strip().lower()
    if value not in GROUP_FLOOD_OPTIONS:
        return False, "Ye flood limit nahi hai — Off, 5 ya 10 chuno."
    bot["group_flood"] = value
    store.set_bot(bot)
    return True, (
        f"Group flood set ho gaya ✅ ({GROUP_FLOOD_OPTIONS[value]})")


# Per-(bot, user) flood timestamps: {(bot_id, user_id): [epoch]}.
# MEMORY ONLY — never persisted to data.json, so a restart resets
# every window (like the cooldown timestamps).
_GROUP_FLOOD = {}


def group_flood_applies(bot: dict, text: str) -> bool:
    """True when a non-command group message would get a keyword
    reply or an AI-chat reply (v1.1.20): the flood limit only
    applies to those — the AI-off fallback and the default
    "Samajh nahi aaya" reply are never flood-limited, and neither
    are commands (the caller checks those separately)."""
    lowered = (text or "").strip().lower()
    for word in (bot.get("keywords") or {}):
        if re.search(r"\b" + re.escape(str(word).lower()) + r"\b",
                     lowered):
            return True
    if not bot.get("ai_chat") or not is_bot_ai_enabled(bot):
        return False
    if not is_ai_in_groups_enabled(bot):
        return False
    return True


def group_flood_allowed(bot: dict, user_id: int, now: float = None) -> bool:
    """True when this user may send one more group chat message
    right now (v1.1.20): at most N messages per rolling 60-second
    window, N = the bot's group_flood ("5"/"10"). "off" (or an
    unknown value) never limits. An allowed message records its
    timestamp; a blocked one records nothing. `now` is epoch
    seconds (tests) or None (= time.time())."""
    raw = bot.get("group_flood", "off")
    if raw not in GROUP_FLOOD_OPTIONS or raw == "off":
        return True
    limit = int(raw)
    if now is None:
        now = time.time()
    key = (bot.get("id"), int(user_id))
    stamps = [t for t in _GROUP_FLOOD.get(key, [])
              if now - t < GROUP_FLOOD_WINDOW_SEC]
    if len(stamps) >= limit:
        _GROUP_FLOOD[key] = stamps
        return False
    stamps.append(now)
    _GROUP_FLOOD[key] = stamps
    return True


def bot_ai_key_masked(bot: dict, provider: str = "openrouter") -> str:
    """Per-bot AI key status for the AI Key screen (v1.1.20): when a
    usable key is set, only its LAST 4 characters are shown — the
    full key is never returned, logged or displayed. When no key
    is set, the screen says so plainly (AI chat stays off)."""
    key = bot_ai_key(bot, provider)
    if not key:
        return ("❌ Key set nahi hai — AI chat band rahega, "
                "key add karo")
    return f"✅ Key set hai (…{key[-4:]})"


def aikey_kb(bot):
    """AI Key screen keyboard (v1.1.22): test the stored key with
    one tiny AI call, remove it, or go back."""
    return InlineKeyboardMarkup([
        [_btn("🔑 Key test karo", f"aikey_test:{bot['id']}")],
        # v1.1.29: "🗑️ Key hatao" opens a Confirm/Cancel screen
        # (aikey_rm) instead of deleting at once.
        [_btn("🗑️ Key hatao", f"aikey_rm:{bot['id']}")],
        [_back_btn()],
    ])


async def test_bot_ai_key(bot: dict, store=None, _post=None) -> tuple:
    """Test a child bot's OWN per-bot AI key with ONE tiny AI call
    (v1.1.22). Only the bot's stored key is ever sent — the master's
    env keys are NEVER read here (bot_ai_key reads bot["ai_keys"]
    only, and the call goes through _ai_post_with_key with that
    explicit key). Returns (ok, message): success, a short real
    error, or "key not set" — and NO call at all when no usable key
    is stored (a wrong-format key reads as not set, same as the
    masked status). The key value is never returned, logged or
    displayed. _post injects the HTTP call for tests (same
    signature as _ai_post_with_key)."""
    global _AI_LAST_POST_ERROR
    provider = next(
        (p for p in AI_PROVIDER_ORDER if bot_ai_key(bot, p)), None)
    if not provider:
        return False, "❌ Key set nahi hai — pehle key add karo"
    key = bot_ai_key(bot, provider)
    # Skip models in a 429 cooldown — a rate-limited model cannot
    # tell us whether the key works.
    models = [m for m in child_model_order(provider, bot, store)
              if time.time() - _AI_LAST_429.get(m, 0)
              >= _AI_COOLDOWN_SECS]
    if not models:
        return False, (
            "⏳ Abhi rate limit hai — thodi der me dobara try karo")
    post = _post or _ai_post_with_key
    _AI_LAST_POST_ERROR = ""
    try:
        out = await asyncio.to_thread(
            post, provider, models[0],
            [{"role": "user", "content": "hi"}],
            key, max_tokens=10, temperature=0.7)
    except Exception:
        out = None
    if out and str(out).strip():
        return True, "✅ Key kaam kar rahi hai"
    err = (_AI_LAST_POST_ERROR or "fail").strip()
    if err.startswith("429"):
        # A 429 means the key was accepted but the free limit hit —
        # that is not a bad key, so say so plainly instead.
        return False, (
            "⏳ Rate limit hai (429) — key check nahi hui, "
            "thodi der me dobara try karo")
    if len(err) > 120:
        err = err[:117] + "..."
    return False, f"❌ Key kaam nahi kar rahi: {err}"


# --------------------------------------------------------------------------
# v1.1.21 — Quote Bot template, keyword reply edit, favourite bot,
# Stats average messages/day, per-bot private mode. Pure helpers (no
# network) except the store saves. None of these touch AI keys.
# --------------------------------------------------------------------------

def is_bot_favourite(bot: dict) -> bool:
    """True only when the owner starred this bot (v1.1.21). Bots
    created before v1.1.21 have no field — they read as not
    favourite (My Bots keeps its old order for them)."""
    return bot.get("favourite", False) is True


def set_bot_favourite(store: Store, bot: dict, on: bool) -> None:
    """Star/unstar a child bot and save. Favourites sort first in
    My Bots (mybots_kb) — nothing else about the bot changes."""
    bot["favourite"] = bool(on)
    store.set_bot(bot)


def is_private_mode(bot: dict) -> bool:
    """True only when the owner switched this bot's private mode ON
    (v1.1.21). Bots created before v1.1.21 have no field — they
    read as public (everyone can talk to them, as before)."""
    return bot.get("private_mode", False) is True


def set_private_mode(store: Store, bot: dict, on: bool) -> None:
    """Switch a child bot's private mode on/off and save. ON means
    the bot replies only to its own owner — the child handler
    (_route) enforces it before any counting, user record, alert
    or reply, so a non-owner gets just the polite notice."""
    bot["private_mode"] = bool(on)
    store.set_bot(bot)


def avg_msgs_per_day(bot: dict):
    """Average messages/day (v1.1.21): total counted messages in
    bot["msg_history"] divided by the number of days present in
    that dict (days with at least one message). None when there is
    no history — a fresh bot has no average yet. Pure."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return None
    days = [n for n in hist.values()
            if isinstance(n, int) and n > 0]
    if not days:
        return None
    return sum(days) / len(days)


def avg_msgs_per_day_text(bot: dict) -> str:
    """The average messages/day as shown on Stats + the stats
    export (v1.1.21): "3.5/day", a whole number without the ".0"
    ("3/day"), or "—" when there is no history yet."""
    avg = avg_msgs_per_day(bot)
    if avg is None:
        return "—"
    return f"{avg:.1f}".rstrip("0").rstrip(".") + "/day"


# --------------------------------------------------------------------------
# v1.1.22 — Stats best day + active users (7 din), Fact Bot template,
# per-bot AI key test, clone settings from another bot. Pure helpers
# (no network) except test_bot_ai_key, which makes ONE tiny AI call
# with the bot's OWN per-bot key. None of these touch the master's keys.
# --------------------------------------------------------------------------

def best_msg_day(bot: dict):
    """The best day in bot["msg_history"] (v1.1.22): (date, count)
    with the highest count, or None when there is no history.
    Ties go to the EARLIEST date, so the answer is deterministic.
    Pure — computed from the existing history, no new stored field."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return None
    items = [(d, n) for d, n in hist.items()
             if isinstance(d, str) and isinstance(n, int) and n > 0]
    if not items:
        return None
    return sorted(items, key=lambda item: (-item[1], item[0]))[0]


def best_msg_day_text(bot: dict) -> str:
    """The best day as shown on Stats + the stats export (v1.1.22):
    "7 msgs (06 Dec)", or "—" when there is no history yet."""
    best = best_msg_day(bot)
    if not best:
        return "—"
    date_str, count = best
    try:
        label = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d %b")
    except ValueError:
        label = date_str
    return f"{count} msgs ({label})"


def first_active_day(bot: dict):
    """The bot's FIRST active day (v1.1.38): the earliest (date,
    count) with count > 0 in bot["msg_history"], or None when
    there is no history. NOTE on the brief: the briefed "Sabse
    zyada use hua keyword" already existed as Top keyword
    (top_keyword / top_keyword_text, v1.1.24 — same keyword_hits,
    same Stats screen + export), so it was NOT rebuilt; this
    first-active-day replaces it — a different corner of the same
    history (the earliest date, not the busiest keyword). Pure —
    computed from the existing history, no new stored field."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return None
    items = [(d, n) for d, n in hist.items()
             if isinstance(d, str) and isinstance(n, int) and n > 0]
    if not items:
        return None
    return sorted(items, key=lambda item: item[0])[0]


def first_active_day_text(bot: dict) -> str:
    """The first active day as shown on Stats + the stats export
    (v1.1.38): "05 Dec 2026" — the year is kept, since the first
    day can be months back — or "—" when there is no history yet."""
    first = first_active_day(bot)
    if not first:
        return "—"
    date_str, _count = first
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").strftime(
            "%d %b %Y")
    except ValueError:
        return date_str


def busiest_msg_month(bot: dict, now=None):
    """The bot's BUSIEST month (v1.1.40): the (month, count) with
    the highest message count among the two months the bot knows
    — this month (bot["monthly_msgs"], v1.1.24) and last month
    (bot["prev_month_msgs"]). Ties go to the EARLIER month, so
    the answer is deterministic — the same rule as best_msg_day
    (v1.1.22). None when both counts are 0 (or nothing is stored
    yet). NOTE on the brief: the briefed "Sabse zyada messages
    wala din" already existed as best_msg_day (v1.1.22 — same
    msg_history, same Stats screen + export), so it was NOT
    rebuilt; this busiest MONTH replaces it — a different corner
    of the stats (monthly_msgs / prev_month_msgs, not the 7-day
    history). Pure — computed from the existing fields, no new
    stored field. `now` is only used when monthly_msgs is damaged
    or missing (then this IST month reads as the current month
    with 0 messages); normally the stored month is trusted."""
    monthly = bot.get("monthly_msgs")
    if (isinstance(monthly, dict)
            and isinstance(monthly.get("month"), str)
            and re.match(r"^\d{4}-\d{2}$", monthly["month"])):
        cur_month = monthly["month"]
        cur_count = monthly.get("count")
        cur_count = cur_count if isinstance(cur_count, int) else 0
    else:
        cur_month = month_ist_str(now)
        cur_count = 0
    year, month = int(cur_month[:4]), int(cur_month[5:7])
    if month == 1:
        prev_month = f"{year - 1}-12"
    else:
        prev_month = f"{year}-{month - 1:02d}"
    prev_count = prev_month_msgs(bot)
    best = sorted([(prev_month, prev_count), (cur_month, cur_count)],
                  key=lambda item: (-item[1], item[0]))[0]
    if best[1] <= 0:
        return None
    return best


def busiest_msg_month_text(bot: dict, now=None) -> str:
    """The busiest month as shown on Stats + the stats export
    (v1.1.40): "Dec 2026 (45 msgs)" — the year is kept, since
    the busiest month can be last month — or "—" when neither
    month has a message yet."""
    best = busiest_msg_month(bot, now=now)
    if not best:
        return "—"
    month_str, count = best
    try:
        label = datetime.strptime(month_str, "%Y-%m").strftime(
            "%b %Y")
    except ValueError:
        label = month_str
    return f"{label} ({count} msgs)"


def quietest_msg_day(bot: dict):
    """The quietest day in bot["msg_history"] (v1.1.35): (date,
    count) with the LOWEST count above zero, or None when there is
    no history. Ties go to the EARLIEST date, so the answer is
    deterministic — the mirror of best_msg_day (v1.1.22), which
    picks the highest count. NOTE on the brief: the briefed
    "busiest day in last 7 days" already existed as "Sabse zyada"
    (best_msg_day, v1.1.22 — same msg_history, same Stats screen
    + export), so it was NOT rebuilt; this quietest day replaces
    it — the opposite end of the same history, genuinely
    different from the best day, the "Pichle 7 din (total)" sum
    and the "Pichle 7 din:" daily breakdown. Pure — computed
    from the existing history, no new stored field."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return None
    items = [(d, n) for d, n in hist.items()
             if isinstance(d, str) and isinstance(n, int) and n > 0]
    if not items:
        return None
    return sorted(items, key=lambda item: (item[1], item[0]))[0]


def quietest_msg_day_text(bot: dict) -> str:
    """The quietest day as shown on Stats + the stats export
    (v1.1.35): "3 msgs (07 Dec)", or "—" when there is no history
    yet — same shape as best_msg_day_text, the opposite end of the
    same 7-day history."""
    quiet = quietest_msg_day(bot)
    if not quiet:
        return "—"
    date_str, count = quiet
    try:
        label = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d %b")
    except ValueError:
        label = date_str
    return f"{count} msgs ({label})"


def active_streak(bot: dict, now=None) -> int:
    """Lagatar active din (v1.1.36): consecutive days ending today
    (or yesterday when today has no message yet) with count > 0 in
    bot["msg_history"]. A gap day breaks the streak. Pure —
    computed from the existing history, no new stored field. The
    history only keeps 7 dates, so a longer real streak reads as
    at most 7 — same cap as every other msg_history stat."""
    hist = bot.get("msg_history") or {}
    if not isinstance(hist, dict):
        return 0
    today_str = today_ist_str(now)
    try:
        day = datetime.strptime(today_str, "%Y-%m-%d").date()
    except ValueError:
        return 0
    counts = {}
    for d, n in hist.items():
        if isinstance(d, str) and isinstance(n, int):
            try:
                counts[datetime.strptime(d, "%Y-%m-%d").date()] = n
            except ValueError:
                continue
    # Today has no message yet → the streak is judged from
    # yesterday (a bot that was active yesterday is still on a
    # streak this morning).
    if counts.get(day, 0) <= 0:
        day = day - timedelta(days=1)
    streak = 0
    while counts.get(day, 0) > 0:
        streak += 1
        day = day - timedelta(days=1)
    return streak


def active_streak_text(bot: dict, now=None) -> str:
    """The streak as shown on Stats + the stats export (v1.1.36):
    "3 din" — "0 din" when there is no history yet. Pinned apart
    from "Sabse zyada" (best day) and the 7-day total: this one
    counts CONSECUTIVE days, not the biggest day or the sum."""
    return f"{active_streak(bot, now=now)} din"


def active_users_7d_count(bot: dict, now=None) -> int:
    """How many of this bot's users were active in the last 7 days
    (v1.1.22): reuses bot_active_user_ids (v1.1.17) — a user's
    last_seen IST date within the window (today included) counts;
    users without a last_seen stamp count as not active. Pure —
    computed from the existing user list, no new stored field."""
    return len(bot_active_user_ids(bot, now=now))


# Settings fields copied by "Settings copy karo" (v1.1.22): only
# behaviour/config — never identity, stats, schedules, keys or
# favourites. See copy_bot_settings for the never-copied list.
CLONE_SETTINGS_FIELDS = (
    "welcome", "welcome_enabled", "welcome_buttons",
    "group_welcome_enabled", "group_welcome_text",
    "group_goodbye_enabled", "group_goodbye_text",
    "keywords", "keyword_hits", "custom_commands",
    "ai_enabled", "ai_model", "ai_lang", "ai_tone",
    "ai_max_tokens", "ai_creativity", "ai_system_prompt",
    "ai_fallback", "ai_short", "about_text", "help_text", "rules_text",
    "cooldown_sec", "quiet_hours", "banned_words",
    "ai_in_groups", "ai_mention_only", "group_flood",
    "private_mode", "first_greeting", "new_user_alert",
    "daily_ai_limit",
)


def copy_bot_settings(store: Store, target: dict, source: dict) -> str:
    """Copy ONLY the settings in CLONE_SETTINGS_FIELDS from one of
    the owner's bots to another (v1.1.22). NEVER copied: token,
    username, owner, stats (msg_count, cmd_count, users, user
    lists, msg_history, hour counts...), schedules, AI key,
    favourite, owner_note. Values are deep-copied, so a later edit
    to one bot never leaks into the other. A field the source does
    not have is left alone on the target. The /start text mirrors
    the copied welcome, like set_bot_welcome does. Saves and
    returns the confirmation text with the source bot's name."""
    for field in CLONE_SETTINGS_FIELDS:
        if field in source:
            target[field] = copy.deepcopy(source[field])
    if "welcome" in source:
        target.setdefault("commands", {}).setdefault(
            "/start", {"text": "", "buttons": []})["text"] = (
                target.get("welcome") or "")
    store.set_bot(target)
    return (f"Settings copy ho gayi ✅ "
            f"({bot_display_name(source)} se)")


def edit_bot_keyword_reply(store: Store, bot: dict, keyword: str,
                           reply: str) -> tuple:
    """Change one keyword's reply (v1.1.21): the keyword itself
    stays exactly as stored and its hit count (keyword_hits) is
    preserved — only the reply text changes. Case-insensitive
    match, so "Price" edits the stored "price". Returns
    (ok, message)."""
    reply = (reply or "").strip()
    if not reply:
        return False, "Reply khaali hai."
    if len(reply) > MAX_KEYWORD_REPLY_LEN:
        return False, (
            f"Reply bahut lambi hai ({len(reply)} chars) — "
            f"max {MAX_KEYWORD_REPLY_LEN} chars."
        )
    kws = bot.get("keywords") or {}
    for key in list(kws):
        if key.lower() == (keyword or "").strip().lower():
            kws[key] = reply
            store.set_bot(bot)
            return True, f"Keyword '{key}' ki reply badal gayi ✅"
    return False, "Keyword nahi mila."


# --------------------------------------------------------------------------
# Master-bot navigation (pure state machine — Back works on every screen)
# --------------------------------------------------------------------------

MAIN_TEXT = (
    "🤖 **Bot Creater**\n\n"
    "Apna khud ka Telegram bot banao — bina code, bina hosting.\n"
    "AI se baat karo, bot ready!"
)


class NavStack:
    """Per-user screen stack. Back always goes to the previous screen."""

    def __init__(self):
        self.stack = [("main", {})]

    def push(self, screen: str, **kw):
        self.stack.append((screen, kw))

    def current(self):
        return self.stack[-1]

    def back(self):
        if len(self.stack) > 1:
            self.stack.pop()
        return self.stack[-1]

    def reset(self):
        self.stack = [("main", {})]


def _btn(text, data):
    return InlineKeyboardButton(text, callback_data=data)


def _back_btn():
    return _btn("⬅️ Back", "back")


def main_menu_kb(user_id=None):
    rows = [
        [_btn("🆕 New Bot", "newbot")],
        [_btn("🤖 My Bots", "mybots")],
        [_btn("❓ Help", "help")],
    ]
    if user_id is not None and is_owner(user_id):
        rows.append([_btn("👑 Owner Panel", "panel")])
    return InlineKeyboardMarkup(rows)


def newbot_kb():
    rows = [[_btn(t["label"] + " — " + t["desc"], f"tpl:{key}")]
            for key, t in TEMPLATES.items()]
    rows.append([_btn("✨ Custom — AI se banao", "custom")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def mybots_kb(bots):
    # (v1.1.21) Favourites sort first (⭐ marked), the rest keep
    # their stored order — a stable sort, so nothing else moves.
    ordered = sorted(bots, key=lambda b: not is_bot_favourite(b))
    rows = [[_btn(f"{'⭐ ' if is_bot_favourite(b) else ''}"
                  f"{'🟢' if b.get('on') else '🔴'} "
                  f"{bot_display_name(b)} (@{b.get('username')})",
                  f"bot:{b['id']}")] for b in ordered]
    # v1.1.53: bulk On/Off — start/stop ALL of my bots at once
    # (only this user's bots; another user's bots never change).
    rows.append([_btn("🟢 Saare bots ON", "mybots_all_on"),
                 _btn("🔴 Saare bots OFF", "mybots_all_off")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def manage_kb(bot):
    toggle = "⏸️ Off karo" if bot.get("on") else "▶️ On karo"
    ai_toggle = ("🤖 AI: ON ✅" if is_bot_ai_enabled(bot)
                 else "🤖 AI: OFF ⛔")
    # v1.1.9: welcome + new-user-alert toggles show their state.
    welcome_toggle = ("🔔 Welcome: ON ✅" if is_welcome_enabled(bot)
                      else "🔔 Welcome: OFF ⛔")
    alert_toggle = ("🔔 New user alert: ON ✅"
                    if is_new_user_alert_enabled(bot)
                    else "🔔 New user alert: OFF ⛔")
    # v1.1.11: AI reply length + AI in groups toggle.
    aigroups_toggle = ("👥 AI in Groups: ON ✅"
                       if is_ai_in_groups_enabled(bot)
                       else "👥 AI in Groups: OFF ⛔")
    # v1.1.19: AI only-when-mentioned in groups + first-DM greeting.
    mention_toggle = ("🎛️ AI sirf mention pe: ON ✅"
                      if is_ai_mention_only(bot)
                      else "🎛️ AI sirf mention pe: OFF ⛔")
    greet_toggle = ("👋 First greeting: ON ✅"
                    if is_first_greeting_enabled(bot)
                    else "👋 First greeting: OFF ⛔")
    # v1.1.21: favourite star + private mode toggle (private sits
    # next to the AI-in-groups row — it gates who the bot answers).
    fav_toggle = ("⭐ Favourite: ON ✅"
                  if is_bot_favourite(bot)
                  else "⭐ Favourite: OFF")
    private_toggle = ("🔒 Private mode: ON ✅"
                      if is_private_mode(bot)
                      else "🔒 Private mode: OFF ⛔")
    # v1.1.14: group welcome toggle shows its state.
    gwelcome_toggle = ("👋 Group Welcome: ON ✅"
                       if is_group_welcome_enabled(bot)
                       else "👋 Group Welcome: OFF ⛔")
    # v1.1.44: group goodbye toggle shows its state (same style).
    gbye_toggle = ("👋 Group Goodbye: ON ✅"
                   if is_group_goodbye_enabled(bot)
                   else "👋 Group Goodbye: OFF ⛔")
    rows = [
        [_btn(toggle, f"toggle:{bot['id']}"), _btn("✏️ Edit", f"edit:{bot['id']}")],
        [_btn("✏️ Welcome", f"welcome:{bot['id']}"), _btn("📊 Stats", f"bstats:{bot['id']}")],
        # v1.1.40: send the bot's current welcome text to the owner
        # from the child bot itself, so the owner sees what a new
        # user sees on /start.
        [_btn("👋 Welcome preview bhejo", f"welprev:{bot['id']}")],
        # v1.1.41: daily 21:00 IST report to the owner (toggle).
        [_btn(f"📬 Rozana report: {'ON ✅' if is_daily_report(bot) else 'OFF'}",
              f"dailyrep:{bot['id']}")],
        # v1.1.52: daily 09:00 IST summary to the owner (toggle).
        [_btn(f"📬 Daily summary: {'ON ✅' if is_daily_summary(bot) else 'OFF'}",
              f"dailysum:{bot['id']}")],
        [_btn("🔑 Keywords", f"kw:{bot['id']}"), _btn("📜 Logs", f"logs:{bot['id']}")],
        [_btn("🤖 AI Model", f"aimodel:{bot['id']}"), _btn("⏰ Schedule", f"sched:{bot['id']}")],
        [_btn(ai_toggle, f"aitoggle:{bot['id']}"), _btn("🌐 AI Language", f"ailang:{bot['id']}")],
        [_btn(f"✂️ AI Length: {ai_length_label(bot)}", f"ailen:{bot['id']}"),
         _btn(aigroups_toggle, f"aigroups:{bot['id']}")],
        # v1.1.39: AI short-replies toggle (1-2 line replies).
        [_btn(f"✂️ Chhote jawab: {'ON ✅' if is_ai_short(bot) else 'OFF'}",
              f"aishort:{bot['id']}")],
        # v1.1.21: favourite star + private mode toggle.
        [_btn(fav_toggle, f"fav:{bot['id']}"),
         _btn(private_toggle, f"priv:{bot['id']}")],
        [_btn(mention_toggle, f"aimention:{bot['id']}"),
         _btn(greet_toggle, f"firstgreet:{bot['id']}")],
        # v1.1.20: group anti-flood picker.
        [_btn(f"🛡️ Group Flood: {group_flood_label(bot)}",
              f"flood:{bot['id']}")],
        [_btn("📣 Broadcast", f"bbc:{bot['id']}"), _btn("🏷️ Rename", f"rename:{bot['id']}")],
        # v1.1.49: rename the bot's own stored name (1-64 chars) —
        # shown everywhere, unlike the display-name Rename above.
        [_btn("✏️ Naam badlo", f"botname:{bot['id']}")],
        [_btn("👥 Users", f"busers:{bot['id']}"), _btn(alert_toggle, f"newalert:{bot['id']}")],
        # v1.1.28: read-only list of the groups this bot is in.
        [_btn("👥 Groups", f"bgroups:{bot['id']}")],
        # v1.1.33: read-only list of this bot's own feedbacks
        # (Owner Panel already shows ALL bots' feedbacks).
        [_btn("💬 Feedbacks", f"bfeedback:{bot['id']}")],
        # v1.1.47: read-only list of this bot's group notes +
        # export (notes are made in groups via /savenote).
        [_btn("📝 Group notes", f"gnotes:{bot['id']}")],
        [_btn(welcome_toggle, f"welcometoggle:{bot['id']}"), _btn("🧹 Reset stats", f"resetstats:{bot['id']}")],
        [_btn("📝 Commands", f"cmds:{bot['id']}"), _btn("💬 Fallback", f"fallback:{bot['id']}")],
        [_btn("⏱️ Cooldown", f"cooldown:{bot['id']}"), _btn("ℹ️ About", f"about:{bot['id']}")],
        [_btn("📝 Help text", f"helptext:{bot['id']}"), _btn("🔄 Restart", f"restart:{bot['id']}")],
        # v1.1.26: sync this bot's Telegram commands menu.
        [_btn("📋 Commands menu sync karo", f"syncmenu:{bot['id']}")],
        [_btn(f"🌙 Quiet Hours: {quiet_hours_label(bot)}", f"quiet:{bot['id']}"),
         _btn("📝 Note", f"note:{bot['id']}")],
        # v1.1.53: night mode toggle — 23:00–07:00 IST the bot
        # ignores non-owner messages (owner still works).
        [_btn(f"🌙 Night mode: {'ON ✅' if is_night_mode(bot) else 'OFF'}",
              f"nightmode:{bot['id']}")],
        # v1.1.13: AI tone picker + banned-words manager.
        [_btn(f"🎭 AI Tone: {ai_tone_label(bot)}", f"aitone:{bot['id']}"),
         _btn("🚫 Banned words", f"banned:{bot['id']}")],
        # v1.1.15: AI creativity picker.
        [_btn(f"🌡️ AI Creativity: {ai_creativity_label(bot)}",
              f"aicreat:{bot['id']}")],
        # v1.1.16: daily AI limit picker.
        [_btn(f"⏳ Daily AI limit: {daily_ai_limit_label(bot)}",
              f"ailimit:{bot['id']}")],
        # v1.1.17: custom AI system prompt.
        [_btn(f"✍️ AI Prompt: {bot_ai_system_prompt_state(bot)}",
              f"aiprompt:{bot['id']}")],
        # v1.1.14: group welcome toggle + text editor, rules editor.
        [_btn(gwelcome_toggle, f"gwelcome:{bot['id']}"),
         _btn("👋 Group welcome text", f"gwtext:{bot['id']}")],
        # v1.1.44: group goodbye toggle + text editor (same shape).
        [_btn(gbye_toggle, f"gbye:{bot['id']}"),
         _btn("👋 Group goodbye text", f"gbyetext:{bot['id']}")],
        [_btn("📜 Rules", f"rules:{bot['id']}")],
        [_btn("🔑 API Key badlo", f"key:{bot['id']}")],
        [_btn(f"🔑 AI Key ({bot_ai_key_status(bot)})", f"aikey:{bot['id']}")],
        # v1.1.22: copy this bot's settings from another of my bots.
        [_btn("📋 Settings copy karo", f"cloneset:{bot['id']}")],
        # v1.1.36: export this bot's settings as a .txt file.
        [_btn("📤 Settings export karo", f"setexp:{bot['id']}")],
        # v1.1.39: export ONLY this bot as a JSON file (same shape
        # /import accepts — importing it replaces all data).
        [_btn("📦 Is bot ko export karo", f"botexp:{bot['id']}")],
        # v1.1.51: export this bot's DATA as a JSON file — no token
        # and no AI keys (safe to forward), unlike the full export
        # above.
        [_btn("📤 Export data", f"bdataexp:{bot['id']}")],
        [_btn("🗑️ Delete", f"del:{bot['id']}")],
    ]
    # v1.1.13: open-bot link — a URL button (not a callback) to the
    # bot's t.me link, shown only when the username is known (it is
    # stored at creation from getMe). No username = no button.
    username = (bot.get("username") or "").strip()
    if username:
        rows.append([InlineKeyboardButton(
            "🤖 Bot kholo", url=f"https://t.me/{username}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bot_users_kb(bot):
    """Users screen keyboard (v1.1.10): one button per listed user
    (same first 10 as the text list), tap to open that user's
    block/unblock screen. Blocked users show 🚫."""
    rows = []
    users = bot.get("users", []) or []
    for u in users[:10]:
        if isinstance(u, dict):
            uid = u.get("id")
            name = (u.get("name") or "—").strip() or "—"
        else:
            uid = u
            name = "—"
        mark = "🚫 " if is_bot_user_blocked(bot, uid) else ""
        rows.append([_btn(f"{mark}{name[:25]} ({uid})",
                          f"buser:{bot['id']}:{uid}")])
    # v1.1.44: the blocked-users list (only when someone is
    # blocked — the button count is the blocked count).
    blocked_n = len([u for u in (bot.get("blocked_ids") or [])
                     if isinstance(u, int)])
    if blocked_n:
        rows.append([_btn(f"🚫 Blocked users ({blocked_n})",
                          f"bblocked:{bot['id']}")])
    # v1.1.13: export the bot's user list as a text file.
    rows.append([_btn("📤 Users export karo", f"buserexp:{bot['id']}")])
    # v1.1.42: search this bot's users by name or id.
    rows.append([_btn("🔍 User dhoondo", f"busearch:{bot['id']}")])
    # v1.1.19: clear the whole user list (confirm screen first).
    rows.append([_btn("🧹 Saare users saaf karo",
                      f"bclearusers:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bstats_kb(bot):
    """Stats screen keyboard (v1.1.14): export the bot's stats as a
    text file, plus Back."""
    return InlineKeyboardMarkup([
        [_btn("📊 Stats export karo", f"bstatsexp:{bot['id']}")],
        [_back_btn()],
    ])


def botuser_kb(bot, user_id):
    """One user's block/unblock screen keyboard (v1.1.10): a single
    Block/Unblock toggle (never shown for the bot's owner — the
    owner can never be blocked), plus Back. (v1.1.11) Message bhejo:
    the owner can DM this user from the child bot (blocked users and
    the owner get a polite refusal instead)."""
    rows = []
    if int(user_id) != bot.get("owner_id"):
        label = ("✅ Unblock karo" if is_bot_user_blocked(bot, user_id)
                 else "🚫 Block karo")
        rows.append([_btn(label, f"buserblock:{bot['id']}:{user_id}")])
        rows.append([_btn("✉️ Message bhejo",
                          f"busermsg:{bot['id']}:{user_id}")])
        # v1.1.16: remove this user from the bot entirely (users
        # list + Top-users count + block list; stats untouched).
        rows.append([_btn("🗑️ User hatao",
                          f"buserdel:{bot['id']}:{user_id}")])
        # (v1.1.43) Owner note for this user — write one, and
        # remove it (one tap, no confirm) when one exists.
        rows.append([_btn("📝 Note likho",
                          f"bunote:{bot['id']}:{user_id}")])
        if bot_user_note(bot, user_id):
            rows.append([_btn("🗑️ Note hatao",
                              f"bunotedel:{bot['id']}:{user_id}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def quiet_kb(bot):
    """Quiet hours picker keyboard (v1.1.12): Off / 22:00-08:00 /
    23:00-07:00 (IST), current value marked."""
    cur = bot.get("quiet_hours") or "off"
    rows = []
    for key, label in QUIET_HOURS_OPTIONS.items():
        mark = "✅ " if key == cur else ""
        rows.append([_btn(mark + label, f"quiet_set:{key}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def ailen_kb(bot):
    """AI Length picker keyboard (v1.1.11): Short / Medium / Long,
    current value marked."""
    cur = bot_ai_max_tokens(bot)
    rows = []
    for key, tokens in AI_LENGTH_OPTIONS.items():
        mark = "✅ " if tokens == cur else ""
        rows.append([_btn(f"{mark}{AI_LENGTH_LABELS[key]} ({tokens} tokens)",
                          f"ailen_set:{key}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def busermsg_confirm_kb():
    """Per-user DM confirm (v1.1.11) — mirrors the per-bot broadcast
    confirm, with its own callbacks."""
    return InlineKeyboardMarkup([
        [_btn("✅ Haan, bhejo", "busermsg_send")],
        [_btn("❌ Cancel", "busermsg_cancel")],
    ])


def ailang_kb(bot):
    """AI Language screen keyboard (v1.1.7): 3 choices, current marked."""
    cur = (bot.get("ai_lang") or "hinglish").strip().lower()
    rows = []
    for key, label in AI_LANGS.items():
        mark = "✅ " if key == cur else ""
        rows.append([_btn(mark + label, f"ailang_set:{key}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def aitone_kb(bot):
    """AI Tone screen keyboard (v1.1.13): 3 choices, current marked."""
    cur = (bot.get("ai_tone") or "friendly").strip().lower()
    rows = []
    for key, label in AI_TONES.items():
        mark = "✅ " if key == cur else ""
        rows.append([_btn(mark + label, f"aitone_set:{key}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def aicreat_kb(bot):
    """AI Creativity picker keyboard (v1.1.15): Low / Balanced /
    Creative, current value marked."""
    cur = (bot.get("ai_creativity") or "balanced").strip().lower()
    rows = []
    for key, label in AI_CREATIVITY_LABELS.items():
        mark = "✅ " if key == cur else ""
        rows.append([_btn(mark + label, f"aicreat_set:{key}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def ailimit_kb(bot):
    """Daily AI limit picker keyboard (v1.1.16): Off / 10 / 25 / 50
    replies per user per IST day, current value marked."""
    cur = bot.get("daily_ai_limit") or 0
    rows = []
    for limit, label in DAILY_AI_LIMIT_OPTIONS.items():
        mark = "✅ " if limit == cur else ""
        rows.append([_btn(f"{mark}{label} replies",
                          f"ailimit_set:{limit}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def banned_words_text(bot):
    """The Banned words screen message (v1.1.34): count + one line
    per word. Extracted from show_screen so the clear-all confirm
    handler can re-render the same text (same precedent as
    keywords_text, v1.1.31). Behaviour identical."""
    words = bot.get("banned_words") or []
    text = (f"🚫 **{bot['name']} — Banned words**\n\n"
            f"{len(words)}/{MAX_BANNED_WORDS_PER_BOT} words\n\n")
    if not words:
        text += ("Abhi koi banned word nahi hai. Add karo — jab user "
                 "apne message me ye word likhega (poora word, "
                 "case-insensitive), bot sirf ek polite notice dega "
                 "aur kuch nahi karega. Commands pe iska koi asar "
                 "nahi hota.")
    for word in sorted(words):
        text += f"• `{word}`\n"
    return text


def banned_kb(bot):
    """Banned words screen keyboard (v1.1.13): one delete button per
    word (index-based, so long words stay under the 64-byte callback
    limit), plus Add. (v1.1.34) Clear all at once (confirm screen
    first) — only when there is something to clear."""
    rows = []
    for i, word in enumerate(sorted((bot.get("banned_words") or []))):
        rows.append([_btn(f"❌ {str(word)[:30]}",
                          f"banneddel:{bot['id']}:{i}")])
    rows.append([_btn("➕ Add banned word", f"bannedadd:{bot['id']}")])
    if bot.get("banned_words"):
        rows.append([_btn("🧹 Saare banned words saaf karo",
                          f"bannedclear:{bot['id']}")])
    # (v1.1.35) Export the banned words as a .txt file.
    rows.append([_btn("📤 Banned words export karo",
                      f"banexp:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bbc_confirm_kb():
    """Per-bot broadcast confirm (v1.1.7) — mirrors the master
    broadcast_confirm_kb, with its own callbacks."""
    return InlineKeyboardMarkup([
        [_btn("✅ Haan, sabko bhejo", "bbc_send")],
        [_btn("❌ Cancel", "bbc_cancel")],
    ])


def customcmds_text(bot):
    """The Custom commands screen message (v1.1.34): count + one
    line per command. Extracted from show_screen so the clear-all
    confirm handler can re-render the same text (same precedent
    as keywords_text, v1.1.31). Behaviour identical."""
    cmds = bot.get("custom_commands") or {}
    text = (f"📝 **{bot['name']} — Custom commands**\n\n"
            f"{len(cmds)}/{MAX_CUSTOM_COMMANDS_PER_BOT} commands\n\n")
    if not cmds:
        text += ("Abhi koi custom command nahi hai. Add karo — jab "
                 "user wo command likhega, bot ye fixed reply dega "
                 "(AI chat se pehle). /start aur /help kabhi overwrite "
                 "nahi hote.")
    for name in sorted(cmds):
        text += f"• `{name}` → {cmds[name][:80]}\n"
    return text


def customcmds_kb(bot):
    """Custom commands screen keyboard (v1.1.8): one delete button per
    command (index-based, so long replies stay under the 64-byte
    callback limit), plus Add. (v1.1.29) Each command also gets an
    ✏️ edit button — tap it to change just that command's reply
    (the name and reserved status stay untouched)."""
    rows = []
    for i, name in enumerate(sorted((bot.get("custom_commands") or {}).keys())):
        rows.append([_btn(f"✏️ {name[:25]}", f"cmdedit:{bot['id']}:{i}"),
                     _btn("❌", f"cmddel:{bot['id']}:{i}")])
    rows.append([_btn("➕ Add command", f"cmdadd:{bot['id']}")])
    # (v1.1.34) Clear all custom commands at once (confirm screen
    # first) — only when there is something to clear.
    if bot.get("custom_commands"):
        rows.append([_btn("🧹 Saare custom commands saaf karo",
                          f"cmdclear:{bot['id']}")])
    # (v1.1.32) Export the custom commands as a .txt file.
    rows.append([_btn("📤 Commands export karo",
                      f"cmdexp:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def cooldown_kb(bot):
    """Cooldown picker keyboard (v1.1.8): Off / 10s / 30s / 60s,
    current value marked."""
    cur = bot.get("cooldown_sec") or 0
    rows = []
    for secs in COOLDOWN_OPTIONS:
        mark = "✅ " if secs == cur else ""
        rows.append([_btn(mark + COOLDOWN_LABELS[secs],
                          f"cooldown_set:{secs}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def groupflood_kb(bot):
    """Group anti-flood picker keyboard (v1.1.20): Off / 5 / 10
    messages per user per 60 seconds, current value marked."""
    cur = bot.get("group_flood", "off")
    rows = []
    for value in GROUP_FLOOD_OPTIONS:
        mark = "✅ " if value == cur else ""
        rows.append([_btn(mark + GROUP_FLOOD_OPTIONS[value],
                          f"flood_set:{value}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def keywords_kb(bot):
    """Keywords screen keyboard (v1.1.5): one delete button per pair
    (index-based, so long keywords stay under the 64-byte callback
    limit), plus Add. (v1.1.21) Each keyword also gets an ✏️ edit
    button — tap it to change just that keyword's reply (the
    keyword itself and its hit count stay untouched)."""
    rows = []
    for i, word in enumerate(sorted((bot.get("keywords") or {}).keys())):
        rows.append([_btn(f"✏️ {word[:25]}", f"kwedit:{bot['id']}:{i}"),
                     _btn("❌", f"kwdel:{bot['id']}:{i}")])
    rows.append([_btn("➕ Add keyword", f"kwadd:{bot['id']}")])
    # (v1.1.31) Clear all keywords at once (confirm screen first).
    rows.append([_btn("🧹 Saare keywords saaf karo",
                      f"kwclear:{bot['id']}")])
    # (v1.1.32) Export the keywords as a .txt file.
    rows.append([_btn("📤 Keywords export karo",
                      f"kwexp:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def keywords_text(bot):
    """The Keywords screen message (v1.1.31): count + one line per
    keyword with its hit count. Extracted from show_screen so the
    clear-all confirm handler can re-render the same text."""
    kws = bot.get("keywords") or {}
    text = (f"🔑 **{bot['name']} — Keywords**\n\n"
            f"{len(kws)}/{MAX_KEYWORDS_PER_BOT} keywords\n\n")
    if not kws:
        text += ("Abhi koi keyword nahi hai. Add karo — jab user wo "
                 "word likhega, bot ye reply dega (AI chat se pehle).")
    for word in sorted(kws):
        # (v1.1.20) Each keyword shows its hit count (×N).
        text += (f"• `{word}` → {kws[word][:80]} "
                 f"(×{keyword_hit_count(bot, word)})\n")
    return text


def welcome_kb(bot):
    """Welcome editor keyboard (v1.1.20): one delete button per
    welcome button (index-based, so long texts stay under the
    64-byte callback limit), plus Add, plus Back."""
    rows = []
    for i, b in enumerate(welcome_buttons(bot)):
        rows.append([_btn(f"❌ {b['text'][:30]}",
                          f"wbtndel:{bot['id']}:{i}")])
    rows.append([_btn("➕ Button add karo", f"wbtnadd:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def welcome_editor_text(bot):
    """The Welcome editor message (v1.1.20): current ON/OFF state,
    the current welcome text, the current welcome buttons, and the
    prompt to send a new welcome. The "welcome:" callback and the
    button add/delete flows all render this same text."""
    state = ("ON ✅ — custom welcome /start pe milega"
             if is_welcome_enabled(bot)
             else "OFF ⛔ — /start pe default greeting milega")
    btns = welcome_buttons(bot)
    btn_lines = ""
    if btns:
        btn_lines = ("\n\nButtons "
                     f"({len(btns)}/{MAX_WELCOME_BUTTONS}):\n"
                     + "\n".join(
                         f"• {b['text']} → {b['url']}" for b in btns))
    return (
        f"✏️ **{bot['name']}** — Welcome message\n\n"
        f"Status: {state}\n\n"
        f"Abhi ka welcome:\n{bot.get('welcome', '')}"
        f"{btn_lines}\n\n"
        f"Naya welcome bhejo (max {MAX_WELCOME_LEN} chars). "
        "{name} likho to user ka naam, {date} se aaj ki date aur "
        "{time} se time (IST) aa jayega."
    )


def schedules_kb(bot):
    """Schedules screen keyboard (v1.1.6): one delete button per
    schedule (index-based, so long texts stay under the 64-byte
    callback limit), plus Add. (v1.1.23) Each schedule also gets a
    Pause/Resume toggle button showing its current state.
    (v1.1.24) Each schedule also gets an "Abhi bhejo" button that
    sends it right now (with a Confirm step). (v1.1.48) Each
    schedule also gets an "Agli baar skip karo" toggle button —
    the next due firing is skipped once, then it sends normally.
    (v1.1.32) Rows are
    shown earliest time first (sorted_schedule_indices) — the
    callback data still carries the STORED index, so every button
    keeps addressing the same schedule."""
    rows = []
    scheds = bot.get("schedules", []) or []
    for i in sorted_schedule_indices(bot):
        sched = scheds[i]
        if isinstance(sched, dict):
            rows.append([_btn(
                f"❌ {sched.get('time', '?')} — "
                f"{(sched.get('text') or '')[:25]}",
                f"scheddel:{bot['id']}:{i}")])
            enabled = sched.get("enabled", True) is not False
            rows.append([_btn(
                ("⏸️ Pause karo — " if enabled else "▶️ Resume karo — ")
                + str(sched.get("time", "?")),
                f"schedtog:{bot['id']}:{i}")])
            rows.append([_btn(
                "📤 Abhi bhejo — " + str(sched.get("time", "?")),
                f"schednow:{bot['id']}:{i}")])
            # (v1.1.48) Skip the next firing once — shows the set
            # state; tapping again cancels it (toggle).
            skip_set = sched.get("skip_next") is True
            rows.append([_btn(
                ("⏭️ Skip set hai — " if skip_set
                 else "⏭️ Agli baar skip karo — ")
                + str(sched.get("time", "?")),
                f"schedskip:{bot['id']}:{i}")])
            # (v1.1.25) Edit the message text, and pick the repeat:
            # Daily / Weekdays / Weekend / Monthly (current one
            # marked ✅). (v1.1.34) Yearly joins the picker — fires
            # only on 1 January (IST). (v1.1.38) "Ek baar" joins
            # the picker — fires once at its time, then auto-pauses.
            rows.append([_btn(
                "✏️ Message badlo — " + str(sched.get("time", "?")),
                f"schededit:{bot['id']}:{i}")])
            # (v1.1.28) Edit the time (HH:MM, IST) — only the time
            # changes, message / last_sent / pause / repeat stay.
            rows.append([_btn(
                "⏰ Time badlo — " + str(sched.get("time", "?")),
                f"schedtime:{bot['id']}:{i}")])
            # (v1.1.39) Set (or clear) the start date — the date
            # from which this schedule may send. Shows the set
            # date, or "set karo" when none is set.
            start_text = schedule_start_date_text(sched)
            rows.append([_btn(
                "📅 Shuru tareekh: "
                + (start_text if start_text else "set karo"),
                f"scheddate:{bot['id']}:{i}")])
            # (v1.1.40) Set (or clear) the end date — the last
            # date this schedule may send. Shows the set date,
            # or "set karo" when none is set. Same text flow as
            # the start date ("clear" removes it).
            end_text = schedule_end_date_text(sched)
            rows.append([_btn(
                "📅 Aakhiri tareekh: "
                + (end_text if end_text else "set karo"),
                f"schedend:{bot['id']}:{i}")])
            # (v1.1.30) Duplicate this schedule — same time,
            # repeat, message and pause state, as a new entry
            # (capped at MAX_SCHEDULES_PER_BOT).
            rows.append([_btn(
                "📋 Copy karo — " + str(sched.get("time", "?")),
                f"scheddup:{bot['id']}:{i}")])
            current = schedule_repeat_label(sched)
            rows.append([
                _btn(("✅ " if current == "Daily" else "")
                     + "Daily",
                     f"schedrep:{bot['id']}:{i}:daily"),
                _btn(("✅ " if current == "Weekdays" else "")
                     + "Weekdays",
                     f"schedrep:{bot['id']}:{i}:weekdays"),
                _btn(("✅ " if current == "Weekend" else "")
                     + "Weekend",
                     f"schedrep:{bot['id']}:{i}:weekend"),
                _btn(("✅ " if current == "Monthly" else "")
                     + "Monthly",
                     f"schedrep:{bot['id']}:{i}:monthly"),
                _btn(("✅ " if current == "Yearly" else "")
                     + "Yearly",
                     f"schedrep:{bot['id']}:{i}:yearly"),
                _btn(("✅ " if current == "Ek baar" else "")
                     + "Ek baar",
                     f"schedrep:{bot['id']}:{i}:once"),
            ])
            # (v1.1.31) Target picker: All (users + groups) /
            # Users only / Groups only (current one marked ✅).
            # (v1.1.37) "Sirf owner" joins the picker — only the
            # bot's owner gets this schedule, via the child bot's
            # own DM.
            target = schedule_target_label(sched)
            rows.append([
                _btn(("✅ " if target == "All" else "") + "All",
                     f"schedtgt:{bot['id']}:{i}:all"),
                _btn(("✅ " if target == "Users only" else "")
                     + "Users only",
                     f"schedtgt:{bot['id']}:{i}:users"),
                _btn(("✅ " if target == "Groups only" else "")
                     + "Groups only",
                     f"schedtgt:{bot['id']}:{i}:groups"),
                _btn(("✅ " if target == "Sirf owner" else "")
                     + "Sirf owner",
                     f"schedtgt:{bot['id']}:{i}:owner"),
            ])
    rows.append([_btn("➕ Add schedule", f"schedadd:{bot['id']}")])
    # (v1.1.43) Export the schedules as a text file — same shape
    # as the keywords/commands/banned-words exports.
    rows.append([_btn("📤 Schedules export karo",
                      f"schedexp:{bot['id']}")])
    # (v1.1.33) Clear-all, only when there is something to clear —
    # the Confirm step lives in the callback handler below.
    if scheds:
        rows.append([_btn("🗑️ Saare schedules hatao",
                          f"schedclear:{bot['id']}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def botmodel_providers_kb(bot):
    """AI Model screen keyboard (v1.1.6): provider picker, then the
    model list for that provider. Shows per-provider key status so the
    owner knows which providers this bot can actually use."""
    rows = []
    for p in AI_PROVIDER_ORDER:
        rows.append([_btn(
            f"{AI_PROVIDERS[p]['label']} ({bot_ai_key_status(bot, p)})",
            f"botmodel_prov:{p}")])
    rows.append([_btn("🔀 Auto — master ka default use karo",
                      "botmodel_auto")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def botmodel_list_kb(bot, provider: str):
    """Model list for one provider (v1.1.6): index-based callbacks, so
    long model ids stay under the 64-byte callback limit."""
    rows = []
    picked = get_bot_ai_model(bot)
    for i, model_id in enumerate(AI_PROVIDERS[provider]["models"]):
        mark = "✅ " if model_id == picked else ""
        rows.append([_btn(mark + _model_label(provider, model_id),
                          f"botmodel_set:{provider}:{i}")])
    rows.append([_btn("🔀 Auto — master ka default use karo",
                      "botmodel_auto")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def finish_kb():
    return InlineKeyboardMarkup([
        [_btn("✅ Finish — ab token do", "finish")],
        [_back_btn()],
    ])


def edit_kb():
    """Edit screen keyboard (v1.1.4, Bug A): the Edit flow ends with
    Done, which goes back to the manage screen. It must NEVER show the
    New Bot 'finish' button — that button routes into the token flow."""
    return InlineKeyboardMarkup([
        [_btn("✅ Done — wapas jao", "edit_done")],
        [_back_btn()],
    ])


def confirm_new_kb():
    return InlineKeyboardMarkup([
        [_btn("✅ Confirm — bot start karo", "confirm_new")],
        [_btn("❌ Cancel", "cancel_new")],
    ])


def delete_confirm_kb(bot_id):
    return InlineKeyboardMarkup([
        [_btn("🗑️ Haan, delete karo", f"del_yes:{bot_id}")],
        [_btn("⬅️ Back", "back")],
    ])


# -- Owner Panel keyboards ----------------------------------------------

def panel_kb(store=None):
    # v1.1.17: auto-backup interval button shows the current pick;
    # store=None (error fallbacks) reads as the 24h default.
    ab_label = (auto_backup_hours_label(store)
                if store is not None else "24 ghante")
    return InlineKeyboardMarkup([
        [_btn("📊 Dashboard", "panel_dashboard"), _btn("👥 Users", "panel_users")],
        [_btn("🤖 All Bots", "panel_bots"), _btn("🧠 AI Settings", "panel_ai")],
        [_btn("📣 Broadcast", "panel_broadcast"), _btn("📜 Logs", "panel_logs")],
        [_btn("📜 Broadcast history", "panel_bcast_history"),
         _btn("📜 Activity", "panel_activity")],
        [_btn("📊 Usage", "panel_usage")],
        # v1.1.39: read-only storage info (data.json size, totals).
        [_btn("💾 Storage info", "panel_storage")],
        [_btn("🏆 Top bots", "panel_topbots")],
        [_btn("💬 Feedbacks", "panel_feedbacks"),
         _btn("🔄 Restart all bots", "panel_restart_all")],
        # v1.1.27: turn every child bot ON or OFF at once.
        [_btn("🟢 Sab bots On", "panel_all_on"),
         _btn("🔴 Sab bots Off", "panel_all_off")],
        # v1.1.26: recent child-bot AI errors (read-only screen).
        [_btn("⚠️ Recent AI errors", "panel_ai_errors")],
        # v1.1.28: read-only health check for every child bot.
        [_btn("🏥 Bots health check", "panel_health")],
        # v1.1.29: read-only overview of every child bot's schedules.
        [_btn("⏰ Saare schedules", "panel_schedules")],
        # v1.1.47: read-only overview of every child bot's reminders.
        [_btn("⏰ Saare reminders", "panel_reminders")],
        # v1.1.49: read-only overview of every bot's latest broadcast.
        [_btn("📣 Saare broadcasts", "panel_broadcasts")],
        # (v1.1.55) Overview of every bot's pending scheduled
        # broadcasts, with a Cancel button per entry.
        [_btn("⏰ Saare scheduled broadcasts", "panel_sched_bc")],
        # v1.1.50: read-only overview of every child bot's notes.
        [_btn("📝 Saare notes", "panel_notes")],
        # v1.1.41: read-only overview of every child bot's groups.
        # v1.1.42: read-only overview of every child bot's users.
        [_btn("👥 Saare groups", "panel_groups"),
         _btn("👥 Saare users", "panel_all_users")],
        # v1.1.34: read-only overviews of every bot's keywords and
        # custom commands.
        [_btn("🔑 Saare keywords", "panel_keywords"),
         _btn("📝 Saare custom commands", "panel_customcmds")],
        # v1.1.35: read-only overview of every bot's banned words.
        [_btn("🚫 Saare banned words", "panel_bannedwords")],
        # v1.1.36: read-only overview of every bot's AI key status.
        [_btn("🔑 Saare AI keys", "panel_aikeys")],
        # v1.1.38: read-only overview of every bot's AI model pick.
        [_btn("🧠 Saare AI models", "panel_aimodels")],
        [_btn("💾 Backup now", "panel_backup_now"), _btn("🛠️ Maintenance", "panel_maint")],
        [_btn(f"⏰ Auto-backup: {ab_label}", "panel_autobackup")],
        [_back_btn()],
    ])


def autobackup_kb(store):
    """Auto-backup interval picker keyboard (v1.1.17): Off / 6h /
    12h / 24h, current value marked."""
    cur = get_auto_backup_hours(store)
    rows = []
    for hours, label in AUTO_BACKUP_HOURS_OPTIONS.items():
        mark = "✅ " if hours == cur else ""
        rows.append([_btn(mark + label,
                          f"panel_autobackup_set:{hours}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bbc_target_kb(bot):
    """Per-bot broadcast target choice (v1.1.17): All users, or only
    users active in the last 7 days — each with its live count.
    (v1.1.27) DM only (known users, positive ids) and Groups only
    (the bot's known group chats) join the picker. (v1.1.44)
    "Sirf ek group" joins too — the group is picked on the next
    screen (the button goes to bbc_grouppick:, not bbc_target:)."""
    all_n = len(bot_user_ids(bot))
    active_n = len(bot_active_user_ids(bot))
    dm_n = len(bot_broadcast_recipients(bot, "dm"))
    groups_n = len(bot_broadcast_recipients(bot, "groups"))
    return InlineKeyboardMarkup([
        [_btn(f"👥 All users ({all_n})",
              f"bbc_target:{bot['id']}:all")],
        [_btn(f"🟢 Active users — last 7 days ({active_n})",
              f"bbc_target:{bot['id']}:active")],
        [_btn(f"💬 DM only ({dm_n})",
              f"bbc_target:{bot['id']}:dm")],
        [_btn(f"👥 Groups only ({groups_n})",
              f"bbc_target:{bot['id']}:groups")],
        # (v1.1.44) Sirf ek group — the group is picked on the
        # next screen (bbc_grouppick:), not here.
        [_btn("🎯 Sirf ek group ko bhejo",
              f"bbc_grouppick:{bot['id']}")],
        # (v1.1.54) Schedule karo — queue this broadcast for a
        # later IST date+time instead of sending it now.
        [_btn("⏰ Schedule karo",
              f"bbc_sched:{bot['id']}")],
        [_back_btn()],
    ])


def bbc_sched_target_kb(bot):
    """Scheduled-broadcast target picker (v1.1.54): the same four
    targets as the immediate broadcast, minus \"Sirf ek group\"
    (a one-group broadcast needs a group picked on the spot, so
    it is not schedulable). Each button goes to the date+time
    prompt for that target."""
    all_n = len(bot_user_ids(bot))
    active_n = len(bot_active_user_ids(bot))
    dm_n = len(bot_broadcast_recipients(bot, "dm"))
    groups_n = len(bot_broadcast_recipients(bot, "groups"))
    return InlineKeyboardMarkup([
        [_btn(f"👥 All users ({all_n})",
              f"bbcsched_target:{bot['id']}:all")],
        [_btn(f"🟢 Active users — last 7 days ({active_n})",
              f"bbcsched_target:{bot['id']}:active")],
        [_btn(f"💬 DM only ({dm_n})",
              f"bbcsched_target:{bot['id']}:dm")],
        [_btn(f"👥 Groups only ({groups_n})",
              f"bbcsched_target:{bot['id']}:groups")],
        [_back_btn()],
    ])


def scheduled_broadcasts_screen(bot):
    """The scheduled-broadcasts screen (v1.1.54): text + keyboard
    for listing the bot's queued broadcasts, adding a new one,
    and cancelling a pending one. Shared by the bbc_sched: button
    and the cancel handler, so they can never drift apart."""
    pending = [e for e in scheduled_broadcasts(bot)
               if not e.get("sent")]
    text = (f"⏰ **{bot_display_name(bot)}** — Scheduled "
            "broadcasts\n\n"
            f"{scheduled_broadcasts_text(bot)}\n\n"
            f"Max {MAX_SCHEDULED_BROADCASTS_PER_BOT} pending — "
            "bhej diya gaya broadcast history me rehta hai.")
    rows = [[_btn("➕ Naya schedule karo",
                  f"bbcsched_add:{bot['id']}")]]
    for e in pending:
        rows.append([_btn(f"❌ Cancel — {e.get('send_at', '?')}",
                          f"bbcsched_del:{bot['id']}:{e.get('id', '')}")])
    rows.append([_back_btn()])
    return text, InlineKeyboardMarkup(rows)


def bbc_group_pick_kb(bot):
    """One-group broadcast picker keyboard (v1.1.44): one button
    per tracked group (newest first), plus Back."""
    rows = []
    for gid in reversed(bot_group_ids(bot)):
        rows.append([_btn(f"👥 Group {gid}",
                          f"bbc_group:{bot['id']}:{gid}")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def bbc_group_pick_screen(bot):
    """The one-group broadcast picker (v1.1.44): text + keyboard
    for choosing ONE tracked group, or the polite no-groups
    notice (with the manage keyboard) when there is none.
    Shared by the bbc_grouppick: button and the bbc_target:
    one_group redirect, so they can never drift apart."""
    if not bot_group_ids(bot):
        return ("📣 Is bot ka abhi koi group nahi hai 🙂 — "
                "broadcast karne ke liye pehle bot ko kisi "
                "group me add karo.", manage_kb(bot))
    return (f"📣 **{bot_display_name(bot)}** — Broadcast\n\n"
            "Kis group ko bhejna hai?\n\n"
            f"{bot_broadcast_history_text(bot)}",
            bbc_group_pick_kb(bot))


def _model_label(provider: str, model_id: str) -> str:
    """Short button label for a model id."""
    if provider == "openrouter":
        for m in AI_MODELS:
            if m["id"] == model_id:
                return m["label"]
    return model_id.split("/")[-1].replace(":free", "")


def panel_ai_kb(store: Store):
    provider = store.get_ai_provider()
    current = store.get_ai_model()
    rows = []
    rows.append([
        _btn(("✅ " if p == provider else "") + AI_PROVIDERS[p]["label"],
             f"panel_provider:{p}")
        for p in AI_PROVIDER_ORDER
    ])
    for model_id in AI_PROVIDERS[provider]["models"]:
        mark = "✅ " if model_id == current else ""
        rows.append([_btn(mark + _model_label(provider, model_id),
                          f"panel_model:{model_id}")])
    auto_mark = "✅ " if current == "auto" else ""
    rows.append([_btn(auto_mark + "🔀 Auto (list order)", "panel_model:auto")])
    rows.append([_btn("✏️ System prompt badlo", "panel_prompt_change")])
    rows.append([_btn("↩️ System prompt reset karo", "panel_prompt_reset")])
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def panel_maint_kb(maintenance_on: bool):
    label = "▶️ New Bot ON karo" if maintenance_on else "⏸️ New Bot band karo"
    return InlineKeyboardMarkup([
        [_btn(label, "panel_maint_toggle")],
        [_back_btn()],
    ])


def panel_bot_kb(bot):
    toggle = "⏸️ Force Stop" if bot.get("on") else "▶️ Force Start"
    return InlineKeyboardMarkup([
        [_btn(toggle, f"panel_bot_toggle:{bot['id']}")],
        [_btn("🗑️ Delete", f"panel_bot_del:{bot['id']}")],
        [_back_btn()],
    ])


def broadcast_confirm_kb():
    """Owner Panel broadcast confirm keyboard (v1.1.45): "Bhejo"
    sends (bc_send — the sending code is unchanged), "Radd karo"
    cancels (bc_cancel — sends nothing). The callbacks are the
    same as before, only the labels changed."""
    return InlineKeyboardMarkup([
        [_btn("✅ Bhejo", "bc_send")],
        # (v1.1.24) Save this draft as a broadcast template — the
        # preview stays, so the owner can still send it after saving.
        [_btn("📝 Template save karo", "bc_tpl_save")],
        [_btn("❌ Radd karo", "bc_cancel")],
    ])


def screen_for(store: Store, nav: NavStack, user_id: int):
    """Render the current screen: (text, keyboard)."""
    screen, kw = nav.current()
    if screen.startswith("panel") and not is_owner(user_id):
        return "🚫 Ye sirf owner ke liye hai 🙂", main_menu_kb(user_id)
    if screen == "main":
        return MAIN_TEXT, main_menu_kb(user_id)
    if screen == "help":
        return (
            "❓ **Kaise use karein**\n\n"
            "1. **New Bot** dabao — template chuno ya Custom se AI ko batao kaisa bot chahiye.\n"
            "2. **Pehle details do** — AI ko naam, kaam, commands batao. Is step me kuch banta nahi, sirf details collect hoti hain.\n"
            "3. **Finish** dabao — tab AI banana start karegi (commands batches me).\n"
            "4. BotFather token bhejo → check → **Confirm** → bot live ✅\n\n"
            "**My Bots** me apne bots On/Off, Edit, ✏️ Welcome, 📊 Stats, "
            "🔑 Keywords, 🤖 AI Model, ⏰ Schedule, 👥 Users (block/unblock), "
            "🤖 AI ON/OFF, 🌐 AI Language, 📣 Broadcast, 🏷️ Rename, "
            "🔔 Welcome ON/OFF, 🔔 New user alert, 🧹 Reset stats, "
            "📝 Commands, 💬 Fallback, ⏱️ Cooldown, ℹ️ About, "
            "📝 Help text, 🔄 Restart, ✂️ AI Length, "
            "👥 AI in Groups, 🌙 Quiet Hours, 📝 Note, "
            "🎭 AI Tone, 🚫 Banned words, 📤 Users export, "
            "🌡️ AI Creativity, ⏳ Daily AI limit, 🗑️ User hatao, "
            "📜 Rules, 👋 Group Welcome, 📊 Stats export, "
            "🤖 Bot kholo, ✍️ AI Prompt, 🎛️ AI sirf mention pe, "
            "👋 First greeting, 🛡️ Group Flood, 🧹 Users saaf karo, "
            "⭐ Favourite, 🔒 Private mode, ✏️ Keyword reply edit, "
            "📋 Settings copy karo, "
            "API Key, 🔑 AI Key (🔑 Key test ke saath), Logs aur Delete kar sakte ho.\n"
            "Har user max 3 bots bana sakta hai.",
            InlineKeyboardMarkup([[_back_btn()]]),
        )
    if screen == "newbot":
        return ("🆕 **New Bot**\n\nTemplate chuno ya Custom se AI ko batao:",
                newbot_kb())
    if screen == "mybots":
        bots = store.user_bots(user_id)
        if not bots:
            return ("🤖 **My Bots**\n\nAbhi koi bot nahi hai. New Bot se pehla bot banao!",
                    InlineKeyboardMarkup([[_back_btn()]]))
        return ("🤖 **My Bots** — bot chuno:", mybots_kb(bots))
    if screen == "manage":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        lang = AI_LANGS.get((bot.get("ai_lang") or "hinglish").strip().lower(),
                            "Hinglish")
        # v1.1.10: the /help text state (Set = custom, Default = auto).
        help_state = ("Set ✅" if (bot.get("help_text") or "").strip()
                      else "Default")
        return (f"🤖 **{bot_display_name(bot)}** (@{bot['username']})\n"
                f"Status: {'🟢 ON' if bot.get('on') else '🔴 OFF'}\n"
                + (f"📝 Note: {(bot.get('owner_note') or '').strip()}\n"
                   if (bot.get("owner_note") or "").strip() else "")
                + f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}\n"
                f"AI replies: {'ON ✅' if is_bot_ai_enabled(bot) else 'OFF ⛔'}"
                f" | Language: {lang}\n"
                f"AI length: {ai_length_label(bot)} | "
                f"AI in groups: {'ON ✅' if is_ai_in_groups_enabled(bot) else 'OFF ⛔'}\n"
                f"AI sirf mention pe: {'ON ✅' if is_ai_mention_only(bot) else 'OFF ⛔'} | "
                f"First greeting: {'ON ✅' if is_first_greeting_enabled(bot) else 'OFF ⛔'}\n"
                f"Group flood: {group_flood_label(bot)}\n"
                f"Quiet hours: {quiet_hours_label(bot)} (IST)\n"
                f"AI tone: {ai_tone_label(bot)} | "
                f"Banned words: {len(bot.get('banned_words') or [])}/"
                f"{MAX_BANNED_WORDS_PER_BOT}\n"
                f"AI creativity: {ai_creativity_label(bot)} | "
                f"Daily AI limit: {daily_ai_limit_label(bot)}\n"
                f"AI prompt: {bot_ai_system_prompt_state(bot)}\n"
                f"Group welcome: {'ON ✅' if is_group_welcome_enabled(bot) else 'OFF ⛔'} | "
                f"Rules: {'Set ✅' if (bot.get('rules_text') or '').strip() else 'Default'}\n"
                f"Group goodbye: {'ON ✅' if is_group_goodbye_enabled(bot) else 'OFF ⛔'}\n"
                f"AI key: {bot_ai_key_status(bot)}\n"
                f"Help text: {help_state}\n"
                f"Custom commands: {len(bot.get('custom_commands') or {})}/"
                f"{MAX_CUSTOM_COMMANDS_PER_BOT} | "
                f"Cooldown: {cooldown_label(bot)}\n"
                f"Users: {len(bot.get('users', []))} | "
                f"Messages: {bot.get('msg_count', 0)}\n"
                f"Favourite: {'⭐ Haan' if is_bot_favourite(bot) else '—'} | "
                f"Private mode: {'ON ✅' if is_private_mode(bot) else 'OFF ⛔'}",
                manage_kb(bot))
    if screen == "logs":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        entries = bot.get("log", [])[-10:]
        text = f"📜 **{bot['name']} — Logs**\n\n"
        text += "\n".join(f"{e['ts']} — {e['event']}" for e in entries) or "Koi log nahi hai."
        return text, InlineKeyboardMarkup([[_back_btn()]])
    if screen == "botstats":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return bot_detail_stats_text(bot), bstats_kb(bot)
    if screen == "keywords":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return keywords_text(bot), keywords_kb(bot)
    if screen == "botmodel":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        picked = get_bot_ai_model(bot)
        if picked:
            eff = _bot_model_label(picked) + " (is bot ki apni pick)"
        else:
            master = store.get_ai_model()
            eff = ("auto (list order)" if master == "auto"
                   else _bot_model_label(master)) + " (master ka default)"
        text = (f"🤖 **{bot['name']} — AI Model**\n\n"
                f"Abhi ka model: {eff}\n\n"
                "Provider chuno — uske free models dikhenge. "
                "Sirf wahi provider chalega jiski key is bot me hai "
                "(🔑 AI Key se key daalo).")
        return text, botmodel_providers_kb(bot)
    if screen == "botmodel_list":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        provider = kw.get("provider", "openrouter")
        if provider not in AI_PROVIDERS:
            provider = "openrouter"
        picked = get_bot_ai_model(bot)
        text = (f"🤖 **{bot['name']} — {AI_PROVIDERS[provider]['label']} models**\n\n"
                f"Abhi ka pick: {(_bot_model_label(picked) if picked else 'master default')}")
        return text, botmodel_list_kb(bot, provider)
    if screen == "ailang":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        cur = AI_LANGS.get((bot.get("ai_lang") or "hinglish").strip().lower(),
                           "Hinglish")
        return (f"🌐 **{bot_display_name(bot)} — AI Language**\n\n"
                f"Abhi ki language: {cur}\n\n"
                "Bot ki AI is language me jawab degi. "
                "Hinglish = pehle jaisa (default).",
                ailang_kb(bot))
    if screen == "ailength":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"✂️ **{bot_display_name(bot)} — AI Length**\n\n"
                f"Abhi ki length: {ai_length_label(bot)} "
                f"({bot_ai_max_tokens(bot)} tokens)\n\n"
                "Short = chhote jawab (150 tokens), Medium = normal "
                "(400 tokens, default), Long = lambe jawab (800 tokens). "
                "Ye sirf is bot ki AI chat pe lagega.",
                ailen_kb(bot))
    if screen == "aitone":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🎭 **{bot_display_name(bot)} — AI Tone**\n\n"
                f"Abhi ki tone: {ai_tone_label(bot)}\n\n"
                "Bot ki AI is tone me jawab degi. "
                "Friendly = pehle jaisa (default), Funny = halke jokes "
                "aur cheeky andaaz, Formal = polite aur professional.",
                aitone_kb(bot))
    if screen == "aicreativity":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🌡️ **{bot_display_name(bot)} — AI Creativity**\n\n"
                f"Abhi ki creativity: {ai_creativity_label(bot)}\n\n"
                "Low = safe aur predictable jawab (temperature 0.3), "
                "Balanced = normal (0.7, default), Creative = zyada "
                "imaginative aur alag jawab (1.0). "
                "Ye sirf is bot ki AI chat pe lagega.",
                aicreat_kb(bot))
    if screen == "ailimit":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"⏳ **{bot_display_name(bot)} — Daily AI limit**\n\n"
                f"Abhi ki limit: {daily_ai_limit_label(bot)}\n\n"
                "Har user ko roz (IST day) itne AI replies milenge — "
                "limit poori hone pe bot ek polite notice dega aur AI "
                "call nahi karega. Keywords, commands, /start aur "
                "/help pe limit kabhi nahi lagti. Off = pehle jaisa "
                "(koi limit nahi). Badlav turant lagu hota hai.",
                ailimit_kb(bot))
    if screen == "banned":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return banned_words_text(bot), banned_kb(bot)
    if screen == "quiet":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🌙 **{bot_display_name(bot)} — Quiet Hours**\n\n"
                f"Abhi: {quiet_hours_label(bot)} (IST)\n\n"
                "Quiet hours me bot AI chat aur keyword replies ko "
                "ignore karta hai — na reply, na AI call, na counting. "
                "Commands (/start, /help, custom commands, /feedback) "
                "us time bhi chalte hain. Off = pehle jaisa behaviour.",
                quiet_kb(bot))
    if screen == "schedules":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        scheds = bot.get("schedules", []) or []
        text = (f"⏰ **{bot['name']} — Scheduled messages**\n\n"
                f"{len(scheds)}/{MAX_SCHEDULES_PER_BOT} schedules "
                "(roz, IST time pe)\n\n")
        if not scheds:
            text += ("Abhi koi schedule nahi hai. Add karo — bot roz us "
                     "time pe ye message apne users ko bhejega.")
        # (v1.1.32) Earliest time first — same order as the
        # keyboard below, so each line sits above its buttons.
        for i in sorted_schedule_indices(bot):
            sched = scheds[i]
            if isinstance(sched, dict):
                # (v1.1.23) Each schedule shows its paused/active state.
                # (v1.1.25) And its repeat (Daily / Weekdays / Weekend).
                # (v1.1.31) Monthly, (v1.1.34) Yearly join the list.
                # (v1.1.30) And its next-run preview (or ⏸️ paused).
                # (v1.1.31) And its target + recipient count.
                text += schedule_line_text(sched, bot=bot) + "\n"
        return text, schedules_kb(bot)
    if screen == "botusers":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        # v1.1.10: tap a user to open their block/unblock screen.
        return bot_users_text(bot), bot_users_kb(bot)
    if screen == "botblocked":
        # v1.1.44: blocked-users list — each row unblocks (with
        # the same confirm as the user detail screen).
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return blocked_users_text(bot), blocked_users_kb(bot)
    if screen == "botgroups":
        # v1.1.28: read-only list of the groups this bot is in —
        # count + each group id, newest first. (v1.1.40) Clear-all
        # button when groups exist. (v1.1.41) Each group also gets
        # its own Hatao button (Confirm step). Back only otherwise.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return bot_groups_text(bot), bot_groups_kb(bot)
    if screen == "botfeedbacks":
        # v1.1.33: read-only list of this bot's own feedbacks,
        # newest first. (v1.1.35) Export button added.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return bot_feedbacks_text(bot), bot_feedbacks_kb(bot)
    if screen == "botnotes":
        # v1.1.47: read-only list of this bot's group notes,
        # sorted by name. Export button added.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return group_notes_text(bot), group_notes_kb(bot)
    if screen == "botuser":
        # v1.1.23: one user's detail screen — name, id, messages,
        # last seen (IST date), blocked status; the same Block/
        # Unblock, Message bhejo and Remove-user buttons as before.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        detail = bot_user_detail(bot, kw.get("user_id"))
        if detail is None:
            return "User nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        uid = detail["id"]
        name = detail["name"]
        blocked = detail["blocked"]
        # (v1.1.43) The owner's private note sits right under the
        # user's name — owner-only, never shown to the user.
        note = detail["note"]
        text = (f"👤 **{name}** (`{uid}`)\n"
                + (f"📝 Note: {note}\n" if note else "")
                + f"\nBot: {bot.get('name')}\n"
                f"Messages: {detail['messages']}\n"
                f"Last seen: {detail['last_seen'] or '—'}\n"
                f"Status: {'🚫 Blocked' if blocked else '✅ Allowed'}\n")
        if uid == bot.get("owner_id"):
            text += ("\nYe bot ka owner hai — owner ko block nahi kar "
                     "sakte 🙂")
        elif blocked:
            text += ("\nBlocked user ko is bot pe sirf ek polite notice "
                     "milega — koi command, keyword ya AI reply nahi.")
        else:
            text += ("\nBlock karne pe user ko is bot pe sirf ek polite "
                     "notice milega — koi command, keyword ya AI reply "
                     "nahi. Unblock karne pe sab wapas normal.")
        return text, botuser_kb(bot, uid)
    if screen == "botuserdel_confirm":
        # v1.1.16: confirm before removing one user from the bot.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        uid = kw.get("user_id")
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            return "User nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        if uid == bot.get("owner_id"):
            return ("Bot ke owner ko nahi hata sakte 🙂",
                    InlineKeyboardMarkup([[_back_btn()]]))
        name = "—"
        for u in bot.get("users", []) or []:
            if isinstance(u, dict) and u.get("id") == uid:
                name = (u.get("name") or "—").strip() or "—"
                break
            if u == uid:
                break
        return (f"🗑️ **{name}** (`{uid}`) ko is bot se hata dun?\n\n"
                "User list, Top users count aur block list se hat "
                "jayega. Stats (messages etc.) waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🗑️ Haan, hatao",
                          f"buserdel_yes:{kw.get('bot_id', '')}:{uid}")],
                    [_back_btn()],
                ]))
    if screen == "botuserblock_confirm":
        # v1.1.44: confirm before blocking / unblocking one user
        # (same shape as botuserdel_confirm above).
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        uid = kw.get("user_id")
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            return "User nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        if uid == bot.get("owner_id"):
            return ("Bot ke owner ko block nahi kar sakte 🙂",
                    InlineKeyboardMarkup([[_back_btn()]]))
        name = _bot_user_display_name(bot, uid)
        blocked = is_bot_user_blocked(bot, uid)
        verb = "unblock" if blocked else "block"
        emoji = "✅" if blocked else "🚫"
        return (f"{emoji} **{name}** (`{uid}`) ko {verb} kar dun?\n\n"
                + ("Unblock karne pe user ko bot ke saare replies "
                   "wapas milne lagenge."
                   if blocked else
                   "Block karne pe user ko sirf ek polite notice "
                   "milega — koi command, keyword ya AI reply nahi."),
                InlineKeyboardMarkup([
                    [_btn(f"{emoji} Haan, {verb} karo",
                          f"buserblock_yes:{kw.get('bot_id', '')}:{uid}")],
                    [_back_btn()],
                ]))
    if screen == "restart_confirm":
        # v1.1.10: confirm before restarting one child bot.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🔄 **{bot['name']}** — Restart kar dun?\n\n"
                "Bot band hoke dobara start hoga. Stats aur users "
                "waise hi rahenge, dusre bots aur master bot ko kuch "
                "nahi hoga.",
                InlineKeyboardMarkup([
                    [_btn("🔄 Haan, restart karo",
                          f"restart_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "customcmds":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return customcmds_text(bot), customcmds_kb(bot)
    if screen == "cooldown":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"⏱️ **{bot_display_name(bot)} — Cooldown**\n\n"
                f"Abhi ka cooldown: {cooldown_label(bot)}\n\n"
                "AI chat ke liye per-user gap: user dobara message kare "
                "to bot pehle ye gap poora hone ka wait karwayega — "
                "beech me sirf ek chhota 'ruk jao' notice milega, "
                "AI call nahi hogi. Commands aur keywords pe cooldown "
                "nahi lagta.",
                cooldown_kb(bot))
    if screen == "groupflood":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🛡️ **{bot_display_name(bot)} — Group Flood**\n\n"
                f"Abhi ki limit: {group_flood_label(bot)}\n\n"
                "Group me ek user 60 second me itne se zyada AI-chat "
                "ya keyword messages bheje to extra messages ignore ho "
                "jayenge — na reply, na AI call, na counting. Commands "
                "(/start, /help, custom commands, /feedback, /id, "
                "/rules, /about) hamesha chalte hain. DM pe kabhi nahi "
                "lagta. Off = pehle jaisa behaviour.",
                groupflood_kb(bot))
    if screen == "delete_confirm":
        bot = store.get_bot(kw.get("bot_id", ""))
        name = bot["name"] if bot else "?"
        return (f"🗑️ **{name}** delete kar dun?\nYe wapas nahi aayega.",
                delete_confirm_kb(kw.get("bot_id", "")))
    if screen == "resetstats_confirm":
        # v1.1.9: confirm before wiping a bot's stats — only the
        # counters go, users/keywords/commands stay untouched.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🧹 **{bot['name']}** — Stats reset kar dun?\n\n"
                f"Messages: {bot.get('msg_count', 0)}, Commands: "
                f"{bot.get('cmd_count', 0)} — ye zero ho jayenge.\n"
                "Users, keywords aur commands waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, reset karo",
                          f"resetstats_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "cloneset":
        # v1.1.22: pick one of MY OTHER bots as the settings source.
        target = store.get_bot(kw.get("bot_id", ""))
        if not target:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        others = [b for b in store.user_bots(user_id)
                  if b["id"] != target["id"]]
        if not others:
            return (f"📋 **{bot_display_name(target)}** — Settings copy\n\n"
                    "Koi aur bot nahi hai 🙂",
                    InlineKeyboardMarkup([[_back_btn()]]))
        rows = [[_btn(f"📋 {bot_display_name(b)} (@{b.get('username')})",
                       f"cloneset_pick:{target['id']}:{b['id']}")]
                for b in others]
        rows.append([_back_btn()])
        return (f"📋 **{bot_display_name(target)}** — Settings copy\n\n"
                "Kis bot ki settings copy karni hai?",
                InlineKeyboardMarkup(rows))
    if screen == "cloneset_confirm":
        # v1.1.22: confirm before overwriting the target's settings —
        # the never-copied list is named here so the owner knows.
        target = store.get_bot(kw.get("bot_id", ""))
        source = store.get_bot(kw.get("source_id", ""))
        if not target or not source:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"📋 **{bot_display_name(target)}** — Settings copy\n\n"
                f"'{bot_display_name(source)}' ki settings copy kar dun?\n\n"
                "Welcome, keywords, AI settings, group welcome, rules, "
                "cooldown, quiet hours, banned words aur baaki settings "
                "copy hongi.\n"
                "Token, username, stats, schedules, AI key aur favourite "
                "copy NAHI honge.",
                InlineKeyboardMarkup([
                    [_btn("📋 Haan, copy karo",
                          f"cloneset_do:{target['id']}:{source['id']}")],
                    [_back_btn()],
                ]))
    if screen == "clearusers_confirm":
        # v1.1.19: confirm before clearing a bot's whole user list —
        # users + Top-users counts go, today's new-user count resets
        # to 0; stats (messages etc.) stay untouched.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        n = len(bot.get("users", []) or [])
        return (f"🧹 **{bot['name']}** — Saare users saaf kar dun?\n\n"
                f"{n} users hain — user list, Top users count aur aaj "
                "ke naye users ka count (0 ho jayega) saaf ho jayega.\n"
                "Stats (messages etc.) waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, saaf karo",
                          f"bclearusers_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "clearkw_confirm":
        # v1.1.31: confirm before clearing a bot's whole keyword
        # list — keywords + their hit counts go; everything else
        # (stats, commands, users) stays untouched.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        n = len(bot.get("keywords", []) or [])
        return (f"🧹 **{bot['name']}** — Saare keywords saaf kar dun?\n\n"
                f"{n} keywords hain — keywords aur unke hit counts "
                "saaf ho jayenge.\n"
                "Stats, commands aur users waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, saaf karo",
                          f"kwclear_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "clearbanned_confirm":
        # v1.1.34: confirm before clearing a bot's whole banned
        # words list — the words go; everything else (stats,
        # commands, keywords, users) stays untouched.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        n = len(bot.get("banned_words") or [])
        return (f"🧹 **{bot['name']}** — Saare banned words saaf kar "
                "dun?\n\n"
                f"{n} banned words hain — ye saare delete ho jayenge.\n"
                "Stats, commands, keywords aur users waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, saaf karo",
                          f"bannedclear_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "clearfb_confirm":
        # v1.1.37: confirm before clearing a bot's whole feedback
        # inbox — the feedbacks AND the Stats feedback count go;
        # everything else (stats, commands, keywords, users) stays
        # untouched.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        n = len(bot.get("feedbacks") or [])
        return (f"🧹 **{bot['name']}** — Saare feedbacks saaf kar dun?\n\n"
                f"{n} feedbacks hain — ye saare delete ho jayenge aur "
                "Feedback count 0 ho jayega.\n"
                "Stats, commands, keywords aur users waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, saaf karo",
                          f"fbclear_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "cleargrp_confirm":
        # v1.1.40: confirm before clearing a bot's whole tracked
        # groups list — the group ids go; everything else (users,
        # stats, schedules, keywords) stays untouched. Groups are
        # re-tracked on the next counted group message, so this
        # only forgets the list.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        n = len(bot_group_ids(bot))
        return (f"🧹 **{bot['name']}** — Saare groups saaf kar dun?\n\n"
                f"{n} groups hain — ye saare list se hat jayenge. "
                "Bot groups se nahi niklega — agle group message "
                "pe group phir se list me aa jayega.\n"
                "Users, stats aur schedules waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, saaf karo",
                          f"grpclear_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    if screen == "delgrp_confirm":
        # v1.1.41: confirm before removing ONE tracked group — only
        # that group id goes; the other groups, users, stats and
        # schedules stay untouched. The group is re-tracked on the
        # next counted group message, so this only forgets the
        # list entry. Back = Cancel (no change).
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        try:
            gid = int(kw.get("group_id", 0))
        except (TypeError, ValueError):
            return "Group nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        if gid not in bot_group_ids(bot):
            return (f"🗑️ **{bot['name']}** — Group `{gid}` list me "
                    "nahi hai 🙂",
                    InlineKeyboardMarkup([[_back_btn()]]))
        return (f"🗑️ **{bot['name']}** — Group `{gid}` hata dun?\n\n"
                "Sirf ye group list se hat jayega — baaki groups, "
                "users, stats aur schedules waise hi rahenge. Bot "
                "group se nahi niklega — agle group message pe "
                "group phir se list me aa jayega.",
                InlineKeyboardMarkup([
                    [_btn("🗑️ Haan, hatao",
                          f"grpdel_yes:{kw.get('bot_id', '')}:{gid}")],
                    [_back_btn()],
                ]))
    if screen == "clearcmds_confirm":
        # v1.1.34: confirm before clearing a bot's whole custom
        # commands list — the commands go; template commands,
        # keywords, stats and users stay untouched.
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        n = len(bot.get("custom_commands") or {})
        return (f"🧹 **{bot['name']}** — Saare custom commands saaf "
                "kar dun?\n\n"
                f"{n} custom commands hain — ye saare delete ho "
                "jayenge (template ke commands — jaise /start, /help "
                "— waise hi rahenge).\n"
                "Stats, keywords aur users waise hi rahenge.",
                InlineKeyboardMarkup([
                    [_btn("🧹 Haan, saaf karo",
                          f"cmdclear_yes:{kw.get('bot_id', '')}")],
                    [_back_btn()],
                ]))
    # -- Owner Panel screens --------------------------------------------
    if screen == "panel":
        return ("👑 **Owner Panel**\n\nBot Creater ka full control:\n\n"
                "💾 Backup: /export se data.json lo, "
                "/import se wapas lao (reply to a data.json file), "
                "ya **💾 Backup now** dabao — turant backup bhej dunga.\n"
                f"⏰ Auto-backup: {auto_backup_hours_label(store)} "
                "(⏰ Auto-backup button se badlo).",
                panel_kb(store))
    if screen == "panel_autobackup":
        return (f"⏰ **Auto-backup**\n\n"
                f"Abhi ka interval: {auto_backup_hours_label(store)}\n\n"
                "Auto-backup kitne ghante me ek baar bheja jaye? "
                "Off = kabhi auto-backup nahi hoga — "
                "**💾 Backup now** hamesha kaam karega.",
                autobackup_kb(store))
    if screen == "panel_dashboard":
        s = dashboard_stats(store)
        return (f"📊 **Dashboard**\n\n"
                f"Total users: {s['total_users']}\n"
                f"Total bots: {s['total_bots']}\n"
                f"Active bots: {s['active_bots']}\n"
                f"Total messages: {s['total_messages']}",
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_users":
        users = store.data.get("users", {})
        if not users:
            return ("👥 **Users**\n\nAbhi koi user nahi hai.",
                    InlineKeyboardMarkup([[_back_btn()]]))
        rows = []
        for uid in sorted(users.keys())[:20]:
            n = len(users[uid].get("bots", []))
            rows.append([_btn(
                f"👤 {uid} — {n} bot{'s' if n != 1 else ''}",
                f"panel_user:{uid}")])
        rows.append([_back_btn()])
        return ("👥 **Users** — user chuno:", InlineKeyboardMarkup(rows))
    if screen == "panel_user":
        uid = str(kw.get("user_id", ""))
        bots = [store.get_bot(bid) for bid in
                (store.data.get("users", {}).get(uid) or {}).get("bots", [])]
        bots = [b for b in bots if b]
        blocked = is_user_blocked(store, int(uid)) if uid.lstrip("-").isdigit() else False
        text = f"👤 **User {uid}**"
        if blocked:
            text += " 🚫 **BLOCKED**"
        text += "\n\n"
        if not bots:
            text += "Koi bot nahi hai."
        for b in bots:
            text += (f"{'🟢' if b.get('on') else '🔴'} {b.get('name')} "
                     f"(@{b.get('username')}) — {b.get('msg_count', 0)} msgs\n")
        rows = [[_btn(f"{'🟢' if b.get('on') else '🔴'} {b.get('name')}",
                      f"panel_bot:{b['id']}")] for b in bots]
        if uid.lstrip("-").isdigit() and not is_owner(int(uid)):
            if blocked:
                rows.append([_btn("✅ Unblock karo", f"panel_unblock:{uid}")])
            else:
                rows.append([_btn("🚫 Block karo", f"panel_block:{uid}")])
        rows.append([_back_btn()])
        return text, InlineKeyboardMarkup(rows)
    if screen == "panel_bots":
        bots = list(store.data.get("bots", {}).values())
        if not bots:
            return ("🤖 **All Bots**\n\nAbhi koi bot nahi hai.",
                    InlineKeyboardMarkup([[_back_btn()]]))
        rows = []
        for b in bots[:20]:
            rows.append([_btn(
                f"{'🟢' if b.get('on') else '🔴'} {b.get('name')} "
                f"(@{b.get('username')}) — owner {b.get('owner_id')}",
                f"panel_bot:{b['id']}")])
        rows.append([_btn("📋 Overview — sab bots ek saath",
                          "panel_bots_overview")])
        rows.append([_back_btn()])
        return ("🤖 **All Bots** — bot chuno:", InlineKeyboardMarkup(rows))
    if screen == "panel_bots_overview":
        # v1.1.8: read-only summary of every child bot — name, ON/OFF,
        # user count, message count. Back button only.
        return (all_bots_overview_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_health":
        # v1.1.28: read-only health line per child bot — ON/OFF,
        # users, messages, last message time. Back only.
        return (bots_health_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_schedules":
        # v1.1.29: read-only overview of every child bot's
        # schedules — name, time, repeat, active/paused, message.
        # Back only; editing stays in My Bots → Schedule.
        return (all_schedules_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_reminders":
        # v1.1.47: read-only overview of every child bot's active
        # reminders — bot name, user name + id, minutes left,
        # message. Back only; editing stays in the child bot
        # (/reminders).
        return (all_reminders_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_broadcasts":
        # v1.1.49: read-only overview of every bot's latest
        # broadcast — bot name, IST time, target, sent count.
        # Back only; broadcasting stays in My Bots -> Broadcast.
        return (all_broadcasts_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_sched_bc":
        # (v1.1.55) Overview of every bot's pending scheduled
        # broadcasts — bot name, text preview, scheduled IST
        # time — with a Cancel button per entry (the keyboard
        # carries the cancels; the text is the same listing).
        # Cancelling reuses cancel_scheduled_broadcast, the
        # same path as the per-bot broadcast screen.
        return (all_scheduled_broadcasts_text(store),
                all_scheduled_broadcasts_kb(store))
    if screen == "panel_notes":
        # v1.1.50: read-only overview of every child bot's saved
        # notes — bot name, note name, text. Back only; editing
        # stays in the child bot (/savenote / /delnote).
        return (all_notes_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_groups":
        # v1.1.41: read-only overview of every child bot's tracked
        # groups — bot name + group id. Back only; editing stays
        # in My Bots → Groups.
        return (all_groups_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_all_users":
        # v1.1.42: read-only overview of every child bot's known
        # users — bot name + user name + id. Back only; editing
        # stays in My Bots → Users.
        return (all_users_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_keywords":
        # v1.1.34: read-only overview of every child bot's
        # keywords — name, "keyword → reply" preview. Back only;
        # editing stays in My Bots → Keywords.
        return (all_keywords_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_customcmds":
        # v1.1.34: read-only overview of every child bot's custom
        # commands — name, "/cmd → reply" preview. Back only;
        # editing stays in My Bots → Commands.
        return (all_custom_commands_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_bannedwords":
        # v1.1.35: read-only overview of every child bot's banned
        # words — name + word. Back only; editing stays in My Bots
        # → Banned words.
        return (all_banned_words_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_aikeys":
        # v1.1.36: read-only overview of every child bot's AI key
        # status — name + set (masked last-4) / not set. Back only;
        # editing stays in My Bots → AI Key. The full key is never
        # shown here.
        return (all_ai_keys_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_aimodels":
        # v1.1.38: read-only overview of every child bot's AI
        # model pick — name + model label (or Auto) + AI ON/OFF.
        # Back only; editing stays in My Bots → AI Model. No keys
        # are shown here — only the public model label.
        return (all_ai_models_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_bcast_history":
        # v1.1.9: last 5 owner broadcasts, newest first. Back only.
        return (broadcast_history_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_usage":
        # v1.1.11: read-only totals across ALL child bots. Back only.
        return (usage_summary_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_storage":
        # v1.1.39: read-only storage info — data.json size (or "—"
        # when the file is missing), total bots / users / schedules.
        # Back only; nothing here is editable.
        return (storage_info_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_topbots":
        # v1.1.12: read-only top 5 child bots by messages. Back only.
        return (top_bots_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_feedbacks":
        # v1.1.15: recent feedbacks across all bots, newest first.
        # Back only.
        return (feedbacks_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_activity":
        # v1.1.18: the activity feed — recent events across all bots,
        # newest first. Read-only: Back only.
        return (activity_feed_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_ai_errors":
        # v1.1.26: recent failed child-bot AI calls, newest first.
        # Read-only: Back only.
        return (recent_ai_errors_text(store),
                InlineKeyboardMarkup([[_back_btn()]]))
    if screen == "panel_bot":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        return (f"🤖 **{bot['name']}** (@{bot['username']})\n"
                f"Owner: {bot.get('owner_id')}\n"
                f"Status: {'🟢 ON' if bot.get('on') else '🔴 OFF'}\n"
                f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}\n"
                f"Users: {len(bot.get('users', []))} | "
                f"Messages: {bot.get('msg_count', 0)}",
                panel_bot_kb(bot))
    if screen == "panel_ai":
        prompt = store.get_ai_prompt_default()
        provider = store.get_ai_provider()
        model = store.get_ai_model()
        model_text = "auto (list order)" if model == "auto" else model
        text = (f"🧠 **AI Settings**\n\n"
                f"Provider: {AI_PROVIDERS[provider]['label']}\n"
                f"Model: {model_text}\n"
                f"OpenRouter API key: {ai_key_status('openrouter')}\n"
                f"Groq API key: {ai_key_status('groq')}\n"
                f"Gemini API key: {ai_key_status('gemini')}\n\n"
                f"System prompt (default):\n{prompt[:300]}")
        return text, panel_ai_kb(store)
    if screen == "panel_broadcast":
        counts = {t: len(broadcast_recipients(store, t))
                  for t in BROADCAST_TARGETS if t != "one_bot"}
        text = ("📣 **Broadcast**\n\nKisko bhejna hai? Pehle target chuno, "
                "phir message likho:\n\n")
        for t, label in BROADCAST_TARGETS.items():
            if t == "one_bot":
                # (v1.1.23) No count yet — the bot is picked next.
                text += f"{label}: bot chuno, uske users ko bhejo\n"
            else:
                text += f"{label}: {counts[t]} users\n"
        # (v1.1.24) Saved broadcast templates — max 3.
        n_tpl = len(broadcast_templates(store))
        text += (f"\n📝 Templates: {n_tpl}/"
                 f"{MAX_BROADCAST_TEMPLATES} save hain\n")
        rows = []
        for t, label in BROADCAST_TARGETS.items():
            if t == "one_bot":
                rows.append([_btn(label, f"panel_bc_target:{t}")])
            else:
                rows.append([_btn(f"{label} ({counts[t]})",
                                  f"panel_bc_target:{t}")])
        rows.append([_btn(f"📝 Templates ({n_tpl}/"
                         f"{MAX_BROADCAST_TEMPLATES})",
                         "panel_bc_templates")])
        rows.append([_back_btn()])
        return text, InlineKeyboardMarkup(rows)
    if screen == "panel_bc_templates":
        # (v1.1.24) Saved broadcast templates: each gets a "Use
        # karo" button (loads it into the broadcast draft) and a
        # delete button. Index-based callbacks, so long texts stay
        # under the 64-byte callback limit.
        templates = broadcast_templates(store)
        text = ("📝 **Broadcast templates**\n\n"
                f"{len(templates)}/{MAX_BROADCAST_TEMPLATES} save "
                "hain — max 500 chars each.\n\n")
        rows = []
        if not templates:
            text += ("Abhi koi template nahi hai 🙂\n"
                     "Broadcast likhne ke baad preview pe '📝 Template "
                     "save karo' dabao.")
        for i, tpl in enumerate(templates):
            preview = (tpl or "").replace("\n", " ")[:30]
            text += f"{i + 1}. {preview}\n"
            rows.append([_btn(f"▶️ Use karo — {preview}",
                              f"panel_bc_tpl_use:{i}")])
            rows.append([_btn(f"❌ Delete — {preview}",
                              f"panel_bc_tpl_del:{i}")])
        rows.append([_back_btn()])
        return text, InlineKeyboardMarkup(rows)
    if screen == "panel_bc_botpick":
        # (v1.1.23) Pick which child bot's users get the broadcast —
        # every bot in the store, name + user count each.
        bots = [b for b in store.data.get("bots", {}).values()
                if isinstance(b, dict)]
        bots.sort(key=lambda b: (b.get("name") or "").lower())
        if not bots:
            return ("📣 **Broadcast — Ek bot ke users**\n\n"
                    "Abhi koi bot nahi hai 🙂",
                    InlineKeyboardMarkup([[_back_btn()]]))
        text = ("📣 **Broadcast — Ek bot ke users**\n\n"
                "Kis bot ke users ko bhejna hai?\n\n")
        rows = []
        for b in bots:
            n = len(bot_user_ids(b))
            text += f"• {b.get('name')} — {n} users\n"
            rows.append([_btn(f"{b.get('name')} ({n} users)",
                              f"panel_bc_botpick:{b['id']}")])
        rows.append([_back_btn()])
        return text, InlineKeyboardMarkup(rows)
    if screen == "panel_logs":
        entries = store.data.get("master_log", [])[-10:]
        text = "📜 **Master Logs**\n\n"
        text += "\n".join(f"{e['ts']} — {e['event']}" for e in entries) \
            or "Koi log nahi hai."
        return text, InlineKeyboardMarkup([[_back_btn()]])
    if screen == "panel_maint":
        on = bool(store.get_setting("maintenance", False))
        text = ("🛠️ **Maintenance**\n\n"
                f"New Bot creation: {'⏸️ BAND (paused)' if on else '🟢 ON'}\n"
                "Band ho to users ko 'paused' message milega, "
                "owner phir bhi bana sakta hai.")
        return text, panel_maint_kb(on)
    if screen == "panel_del_confirm":
        bot = store.get_bot(kw.get("bot_id", ""))
        name = bot["name"] if bot else "?"
        return (f"🗑️ **{name}** delete kar dun? (Owner override)\n"
                "Ye wapas nahi aayega.",
                InlineKeyboardMarkup([
                    [_btn("🗑️ Haan, delete karo",
                          f"panel_del_yes:{kw.get('bot_id', '')}")],
                    [_btn("⬅️ Back", "back")],
                ]))
    return MAIN_TEXT, main_menu_kb(user_id)


# --------------------------------------------------------------------------
# Master-bot runtime state (in-memory per-user sessions)
# --------------------------------------------------------------------------

STORE = None  # lazy: get_store()
SESSIONS = {}  # user_id -> session dict
CHILD_CLIENTS = {}  # bot_id -> pyrogram Client
MASTER_CLIENT = None  # the master bot's client, set in
# register_master_handlers — child handlers use it to DM the owner
# (e.g. the v1.1.9 new-user alert), so the DM comes from the master
# bot, which the owner always talks to. None until the master
# registers (tests drive child handlers without it — then the child
# client is used instead).


def get_store() -> Store:
    global STORE
    if STORE is None:
        STORE = Store(DATA_FILE)
    return STORE


def get_session(user_id: int) -> dict:
    sess = SESSIONS.get(user_id)
    if not sess:
        sess = {
            "nav": NavStack(),
            "mode": "idle",  # idle | desc | building | token | edit |
                             # newkey | aikey | panel_broadcast | panel_prompt
                             # | welcome | kw_add | sched_add | sched_edit
                             # | rename | bbc_add (v1.1.7) | aiprompt (v1.1.17)
                             # | busermsg (v1.1.11) | fbans (v1.1.36)
            "bot_id": None,
            "sched_idx": None,  # v1.1.25: index of the schedule being
                                # edited (sched_edit mode)
            "template": None,
            "pending_token": None,
            "pending_name": None,
            "pending_username": None,
            "pending_broadcast": None,
            "pending_bbc": None,  # v1.1.7: per-bot broadcast text
            "bbc_target": "all",  # v1.1.17: per-bot broadcast target
                                  # (all/active) for the pending broadcast
            "bbc_group": None,  # v1.1.44: the picked group for the
                                # "one_group" broadcast target
            "pending_busermsg": None,  # v1.1.11: DM text for one user
            "busermsg_uid": None,  # v1.1.11: target user id for the DM
            "pending_fbans": None,  # v1.1.36: feedback-reply text
            "fbans_bot_id": None,  # v1.1.36: bot whose feedback is answered
            "fbans_idx": None,  # v1.1.36: index of that feedback
            "bc_target": "all",  # v1.1.5: broadcast target (all/owners/no_bots)
            "bc_bot_id": None,  # v1.1.23: the picked bot for the
                                 # "one_bot" broadcast target
            "desc": "",
        }
        SESSIONS[user_id] = sess
    return sess


async def show_screen(query: CallbackQuery, store: Store, sess: dict):
    text, kb = screen_for(store, sess["nav"], query.from_user.id)
    try:
        await query.message.edit_text(text, reply_markup=kb)
    except Exception:
        await query.message.reply_text(text, reply_markup=kb)


# --------------------------------------------------------------------------
# Child-bot clients (dynamic, in-memory sessions)
# --------------------------------------------------------------------------

def _api_config():
    api_id = os.environ.get("API_ID", "").strip()
    api_hash = os.environ.get("API_HASH", "").strip()
    if not api_id or not api_hash:
        raise RuntimeError("API_ID / API_HASH env vars chahiye.")
    return int(api_id), api_hash


async def send_typing_action(client, chat_id) -> None:
    """Show "typing..." in a chat before a child-bot AI call
    (v1.1.25): the user sees the bot is working on the reply.
    Best-effort — a missing client/chat id or a failed call is
    swallowed, so it never blocks or delays the reply. Only the
    AI-chat path calls this; keywords, commands, AI-off fallback
    and error-fallback replies never show typing."""
    if client is None or chat_id is None:
        return
    try:
        await client.send_chat_action(chat_id, "typing")
    except Exception:
        pass


async def _child_ai_reply(bot: dict, user_text: str, store: Store):
    """AI chat reply for a child bot, via the CHILD chain — the bot
    owner's own per-bot key ONLY (v1.1.4, Bug B). The master's env keys
    are never used here. Returns text or None (None also when the bot
    has no per-bot key — the caller tells the owner how to add one).
    (v1.1.26) When the chain actually fails (a real call error, not
    the no-key path — the caller never reaches here without a key),
    the short error is recorded in the Owner Panel recent-errors
    list, at the same failure point where the caller counts
    ai_errors. The error string is only available here — the chain
    returns it alongside the (None) content — so this is where it
    is captured, truncated to 80 chars, keys never in it."""
    content, _err = await child_ai_chain_reply(
        bot,
        [
            {"role": "system",
             "content": child_ai_system_prompt(bot)},
            {"role": "user", "content": user_text},
        ],
        user_text=user_text,
        store=store,
    )
    if content is None and _err:
        try:
            record_ai_error(store, bot, _err)
        except Exception:
            pass
    return content


async def drop_pending_updates(client) -> int:
    """Drop updates queued while the bot was down, so a restart does not
    replay them as duplicate replies (v1.1.4, Bug D). Pyrogram 2.0.106
    has NO drop_pending_updates option — the MTProto equivalent is:
    (1) GetState + GetDifference at the CURRENT pts, which tells the
    server we are caught up, so queued updates are never re-pushed;
    (2) drain the dispatcher's updates_queue, which holds updates that
    were already pushed before the call. Best-effort — never raises.
    Returns how many queued updates were drained."""
    drained = 0
    try:
        from pyrogram import raw
        state = await client.invoke(raw.functions.updates.GetState())
        await client.invoke(raw.functions.updates.GetDifference(
            pts=state.pts, date=state.date, qts=state.qts))
    except Exception as exc:
        log.warning("drop pending updates failed: %s", exc)
        return 0
    try:
        queue = client.dispatcher.updates_queue
        while not queue.empty():
            try:
                queue.get_nowait()
                drained += 1
            except asyncio.QueueEmpty:
                break
    except Exception as exc:
        log.warning("drain updates queue failed: %s", exc)
    if drained:
        log.info("dropped %d pending updates on start", drained)
    return drained


def _register_child_handlers(client: Client, bot_id: str):
    # Guard (Bug D): registering the same handlers twice on one client
    # makes every message match twice -> two replies.
    if getattr(client, "_botmaker_child_handlers", False):
        return
    client._botmaker_child_handlers = True
    store = get_store()

    @client.on_message(filters.new_chat_members)
    async def _welcome(_c, msg: Message):
        bot = store.get_bot(bot_id)
        if not bot or not bot.get("on"):
            return
        for member in msg.new_chat_members or []:
            if member.is_bot:
                continue
            # v1.1.14: group welcome ON owns group joins — the member
            # gets the group-welcome text (never in a private chat,
            # never during quiet hours, never counted in msg stats —
            # this handler never counts anything). While it is ON
            # there is NO fallback to the normal welcome: quiet hours
            # (or a private chat) means no greeting at all.
            if is_group_welcome_enabled(bot):
                gw = group_welcome_reply(bot, _msg_is_group(msg), False,
                                         member.first_name or "dost")
                if gw is not None:
                    try:
                        # (v1.1.20) The owner's welcome buttons ride
                        # along on the group welcome (none = as before).
                        await msg.reply_text(
                            gw,
                            reply_markup=welcome_buttons_markup(bot))
                    except Exception:
                        pass
                continue
            # v1.1.9: welcome OFF means the built-in default greeting,
            # not the owner's custom welcome text.
            welcome = (bot.get("welcome") if is_welcome_enabled(bot)
                       else default_welcome_text(bot)) or "Welcome! 🎉"
            try:
                await msg.reply_text(
                    # (v1.1.27) The welcome text supports {name}
                    # {date} {time} — same shared helper as keyword
                    # replies and the group welcome.
                    fill_placeholders(
                        welcome, name=member.first_name or "dost")
                )
            except Exception:
                pass

    @client.on_message(filters.left_chat_member)
    async def _goodbye(_c, msg: Message):
        # v1.1.44: group goodbye — mirrors _welcome above, but
        # there is no fallback: when Group Goodbye is OFF the
        # leaving member gets nothing at all. group_goodbye_reply
        # already refuses bots, non-group chats and quiet hours;
        # this handler never counts anything.
        bot = store.get_bot(bot_id)
        if not bot or not bot.get("on"):
            return
        member = getattr(msg, "left_chat_member", None)
        if member is None or member.is_bot:
            return
        gb = group_goodbye_reply(bot, _msg_is_group(msg), False,
                                 member.first_name or "dost")
        if gb is None:
            return
        try:
            await msg.reply_text(gb)
        except Exception:
            pass

    @client.on_callback_query()
    async def _quick_buttons(_c, query: CallbackQuery):
        # (v1.1.18) The /start quick buttons — About / Help /
        # Feedback. The reply text comes from the pure helper, so
        # the routing is unit-testable without the network.
        # (v1.1.45) The /reminders cancel buttons —
        # "remindcancel:<id>" — cancel only the tapping user's own
        # reminder, then refresh the list message in place.
        bot = store.get_bot(bot_id)
        if not bot or not bot.get("on"):
            return
        data = query.data or ""
        if data.startswith("remindcancel:"):
            rid = data[len("remindcancel:"):]
            user_id = getattr(getattr(query, "from_user", None),
                              "id", None)
            ok, msg = cancel_bot_reminder(store, bot, user_id, rid)
            try:
                await query.answer(msg)
            except Exception:
                pass
            try:
                await query.message.edit_text(
                    reminders_list_text(bot, user_id),
                    reply_markup=reminders_markup(bot, user_id))
            except Exception:
                pass
            return
        if data.startswith("giveaway_join:"):
            # (v1.1.55) The giveaway Join button — one entry per
            # user (see join_giveaway). The answer is the join
            # result, and the announcement message is edited in
            # place so the entry count stays live. When the
            # giveaway is gone (already drawn), the button is
            # dropped with the message.
            try:
                gid = int(data[len("giveaway_join:"):])
            except ValueError:
                return
            user_id = getattr(getattr(query, "from_user", None),
                              "id", None)
            if user_id is None:
                return
            ok, msg = join_giveaway(bot, gid, user_id)
            store.set_bot(bot)
            try:
                await query.answer(msg)
            except Exception:
                pass
            try:
                if str(gid) in _giveaways(bot):
                    await query.message.edit_text(
                        giveaway_text(bot, gid),
                        reply_markup=giveaway_markup(gid))
                else:
                    await query.message.edit_text(
                        giveaway_text(bot, gid))
            except Exception:
                pass
            return
        reply = child_quick_button_reply(bot, data)
        if reply is None:
            return
        try:
            await query.answer()
        except Exception:
            pass
        try:
            await query.message.reply_text(reply)
        except Exception:
            pass

    @client.on_message(filters.private | filters.group)
    async def _route(_c, msg: Message):
        bot = store.get_bot(bot_id)
        if not bot or not bot.get("on"):
            return
        user = msg.from_user
        if not user or user.is_bot:
            return
        # v1.1.21: private mode — the bot replies ONLY to its own
        # owner. Anyone else gets ONE polite notice per message and
        # nothing else: no user record, no counting, no alert, no
        # keyword/command/AI handling. The owner is never blocked.
        if is_private_mode(bot) and user.id != bot.get("owner_id"):
            try:
                await msg.reply_text(PRIVATE_MODE_NOTICE)
            except Exception:
                pass
            return
        # v1.1.10: a user blocked on THIS bot gets one polite notice
        # and nothing else — no user record, no counting, no alert,
        # no keyword/command/AI handling.
        if is_bot_user_blocked(bot, user.id):
            try:
                await msg.reply_text(BOT_BLOCKED_MSG)
            except Exception:
                pass
            return
        # v1.1.53: night mode — 23:00–07:00 IST the bot ignores
        # non-owner messages entirely: no user record, no counting,
        # no alert, no reply, no AI call. The owner still works.
        # (The router gates the same way for direct calls.)
        if (user.id != bot.get("owner_id")
                and is_night_mode_active(bot)):
            return
        # v1.1.9: is this the user's FIRST message to this bot? Check
        # BEFORE the upsert below — the new-user alert only fires once.
        is_new = user.id not in bot_user_ids(bot)
        text = msg.text or msg.caption or ""
        # v1.1.12: quiet hours — a non-command message inside the
        # window is ignored entirely: no user record, no counting,
        # no alert, no reply, no AI call. Commands still work.
        if not (text or "").strip().startswith("/") \
                and is_quiet_hours_active(bot):
            return
        # v1.1.13: banned words — a non-command message containing
        # one gets ONE polite notice and nothing else: no user
        # record, no counting, no alert, no keyword/command/AI
        # handling. Commands are never affected.
        if not (text or "").strip().startswith("/") \
                and find_banned_word(bot, text):
            try:
                await msg.reply_text(BANNED_WORD_NOTICE)
            except Exception:
                pass
            return
        # (v1.1.20) Group anti-flood — a keyword/AI-chat message
        # over the limit is ignored entirely: no user record, no
        # counting, no alert, no reply, no AI call. Commands still
        # work; DMs are never limited.
        if (_msg_is_group(msg)
                and not (text or "").strip().startswith("/")
                and group_flood_applies(bot, text)
                and not group_flood_allowed(bot, user.id)):
            return
        # (v1.1.46) AFK: the user's next own message clears their
        # AFK status — the welcome-back text goes out as an extra
        # message and the message itself is still routed normally
        # below. The /afk command itself never clears (the router
        # handles set/off), and messages ignored above (quiet
        # hours / banned words / blocked / flood) never reach here,
        # so they never clear AFK either.
        if is_afk(bot.get("id"), user.id) \
                and not (text or "").strip().lower().startswith("/afk"):
            back = clear_afk(bot.get("id"), user.id)
            if back is not None:
                try:
                    await msg.reply_text(back)
                except Exception:
                    pass
        # v1.1.6: record the user with name (upsert, capped at 200) —
        # My Bots → Users shows this list, schedules send to it.
        record_bot_user(bot, user.id, user.first_name or "")
        # (v1.1.27) In a group, record the group chat id too — the
        # "Groups only" broadcast target sends to it. Only counted
        # messages reach here, so quiet-hours / banned-word /
        # blocked messages never add a group.
        chat_id = None
        if _msg_is_group(msg):
            chat_id = getattr(getattr(msg, "chat", None), "id", None)
            if chat_id is not None:
                record_bot_group(bot, chat_id)
                # (v1.1.54) The same counted group message records
                # WHO sent it in this group — /couple picks its
                # pair from this per-group member list.
                record_group_user(bot, chat_id, user.id)
                # (v1.1.45) First sighting of this group — same
                # call point as the user equivalent above, so
                # only counted group messages stamp it.
                record_group_first_seen(bot, chat_id)
        # v1.1.14: a first sighting today — count it in
        # daily_new_users (returning users are never double-counted:
        # is_new was checked before this upsert, and quiet-hours /
        # banned-word messages return before reaching here).
        if is_new:
            record_daily_new_user(bot)
            # (v1.1.52) The same first sighting counts in
            # weekly_new_users — same point, so the week count
            # and the today count can never disagree.
            record_weekly_new_user(bot)
        # v1.1.5: count the message (and the command, if it is one).
        # v1.1.15: the user_id goes along, so the per-user count
        # (Top users) ticks at the same point as msg_count.
        # (v1.1.26) is_group goes along too, so the DM/group split
        # ticks at the same point as msg_count. (v1.1.43) chat_id
        # goes along too, so the per-group counts tick at the same
        # point (group messages only).
        record_bot_message(bot, text, user_id=user.id,
                           is_group=_msg_is_group(msg),
                           chat_id=chat_id)
        store.set_bot(bot)
        # v1.1.9: first-time user → DM the owner (best-effort, never
        # blocks the reply). The master bot's client sends it when
        # available, else this child bot's client.
        sender = MASTER_CLIENT if MASTER_CLIENT is not None else _c
        await maybe_send_new_user_alert(
            sender, bot, user.id, user.first_name or "", is_new)
        # (v1.1.18) A first sighting is also an activity-feed event —
        # recorded whether or not the owner alert is switched on.
        if is_new:
            record_activity(
                store, bot.get("name"),
                f"Naya user: {(user.first_name or '—').strip() or '—'} "
                f"({user.id})")

        # Owner-only broadcast: /broadcast <text> (or reply to a message).
        if text.startswith("/broadcast") and user.id == bot.get("owner_id"):
            body = text[len("/broadcast"):].strip() or (
                (msg.reply_to_message.text or "") if msg.reply_to_message else ""
            )
            if not body:
                await msg.reply_text("Usage: /broadcast <message>")
                return
            sent = 0
            for uid in bot_user_ids(bot):
                try:
                    await _c.send_message(uid, body)
                    sent += 1
                except Exception:
                    continue
            # v1.1.16: record it in this bot's broadcast history.
            record_bot_broadcast(bot, sent)
            # (v1.1.18) And in the Owner Panel activity feed.
            record_activity(store, bot.get("name"),
                            f"Broadcast: {sent} users ko bheja")
            log_event(store, bot_id, f"broadcast: {sent} users ko bheja")
            await msg.reply_text(f"📣 Broadcast ho gaya — {sent} users ko bheja.")
            return

        # (v1.1.19) Is this message a reply to one of this bot's own
        # messages? The @username match (case-insensitive) is how
        # the handler knows — no bot id rides on the message.
        reply_to = getattr(msg, "reply_to_message", None)
        reply_user = getattr(reply_to, "from_user", None) \
            if reply_to else None
        bot_username = (bot.get("username") or "").strip().lower()
        is_reply_to_bot = bool(
            bot_username and reply_user
            and (getattr(reply_user, "username", "") or "").lower()
            == bot_username)
        # (v1.1.46) Group-admin status for the note commands: only
        # /savenote and /delnote need it (the router gates them on
        # owner-or-admin), so only those two pay for a
        # get_chat_member call — every other message skips it.
        # /pin /unpin /purge check adminship inside
        # perform_child_admin_action instead.
        is_group_admin = False
        if _msg_is_group(msg) and chat_id is not None:
            first = ((text or "").strip().split() or [""])[0] \
                .split("@")[0].lower()
            if first in ("/savenote", "/delnote"):
                st = await _child_chat_member_status(
                    _c, chat_id, user.id)
                is_group_admin = bool(st and st[0])
        # (v1.1.51) /block + /unblock target: a reply to a user's
        # message gives their id directly; an @username arg is
        # resolved here via the child client (the pure router
        # never calls Telegram). A failed lookup leaves the id
        # unset and the router replies with the hint. Only these
        # two commands pay for the lookup.
        # (v1.1.54) /whois pays for the same @username lookup —
        # its resolved id rides as mention_target_id.
        block_target_id = None
        mention_target_id = None
        first_word = ((text or "").strip().split() or [""])[0] \
            .split("@")[0].lower()
        if first_word in ("/block", "/unblock", "/whois"):
            parts = (text or "").strip().split()
            if len(parts) >= 2 and parts[1].startswith("@"):
                try:
                    target_user = await _c.get_users(parts[1])
                    resolved = getattr(target_user, "id", None)
                except Exception:
                    resolved = None
                if first_word == "/whois":
                    mention_target_id = resolved
                else:
                    block_target_id = resolved
        routed = route_child_message(bot, text, user.id,
                                     is_group=_msg_is_group(msg),
                                     user_name=user.first_name or "",
                                     is_reply_to_bot=is_reply_to_bot,
                                     user_username=(getattr(
                                         user, "username", "") or ""),
                                     is_group_admin=is_group_admin,
                                     reply_to_user_id=(
                                         reply_user.id
                                         if reply_user else None),
                                     block_target_id=block_target_id,
                                     chat_id=chat_id,
                                     mention_target_id=mention_target_id)
        # (v1.1.20) route_child_message may have ticked a keyword
        # hit count — save it (the pre-route save above ran before
        # routing, so this is what persists the hit).
        store.set_bot(bot)
        # (v1.1.46) Group admin actions (/pin /unpin /purge): the
        # router returned an "admin_action" — run it now (admin
        # checks + the Telegram call) and reply with the result.
        # Nothing else runs for these commands.
        if routed.get("admin_action") is not None:
            reply_to_id = getattr(
                getattr(msg, "reply_to_message", None), "id", None)
            result = await perform_child_admin_action(
                _c, bot, chat_id, user.id, routed["admin_action"],
                reply_to_msg_id=reply_to_id,
                msg_id=getattr(msg, "id", None))
            try:
                await msg.reply_text(result)
            except Exception:
                pass
            return
        # (v1.1.50) Real polls (/poll): the router returned a
        # "poll" spec — send it now via the child client and reply
        # with the result. Nothing else runs for these commands.
        if routed.get("poll") is not None:
            poll = routed["poll"] or {}
            result = await perform_child_poll(
                _c, chat_id, poll.get("question", ""),
                poll.get("options") or [])
            try:
                await msg.reply_text(result)
            except Exception:
                pass
            return
        # (v1.1.52) Real dice (/dice): the router returned a
        # "dice" mark — send the animation now via the child
        # client and reply with the rolled value. Nothing else
        # runs for these commands.
        if routed.get("dice"):
            result = await perform_child_dice(_c, chat_id)
            try:
                await msg.reply_text(result)
            except Exception:
                pass
            return
        # (v1.1.19) First-time DM greeting: a brand-new user in a DM
        # gets the bot's welcome text + a /help hint as ONE extra
        # message before the normal reply — never in a group, never
        # for the bot's owner, never during quiet hours, and only on
        # the very first sighting (is_new was fixed before the
        # upsert, so it can never fire twice). Best-effort: a failed
        # send never blocks the normal reply below.
        if (is_new and not _msg_is_group(msg)
                and user.id != bot.get("owner_id")
                and is_first_greeting_enabled(bot)
                and not is_quiet_hours_active(bot)):
            try:
                await msg.reply_text(
                    first_greeting_text(bot, name=user.first_name or "")
                )
            except Exception:
                pass
        # v1.1.10: /feedback — forward it to the bot's owner (the
        # master bot's client sends it when available, else this
        # child bot's client) and count it. The thanks reply comes
        # from the routed text below, as usual.
        if routed.get("feedback") is not None:
            sender = MASTER_CLIENT if MASTER_CLIENT is not None else _c
            await maybe_send_feedback(
                sender, store, bot, user.id,
                user.first_name or "", routed["feedback"])
        # v1.1.47: /report — forward it to the bot's owner with
        # chat context (group name/id, or DM). Never stored or
        # counted, unlike /feedback. The thanks reply comes from
        # the routed text below, as usual.
        if routed.get("report") is not None:
            sender = MASTER_CLIENT if MASTER_CLIENT is not None else _c
            chat_title = getattr(
                getattr(msg, "chat", None), "title", None) or ""
            await maybe_send_report(
                sender, store, bot, user.id,
                user.first_name or "", routed["report"],
                is_group=_msg_is_group(msg), chat_id=chat_id,
                chat_title=chat_title)
        # (v1.1.55) /suggest — forward it to the bot's owner with
        # chat context, exactly like /report above. The DM says
        # "Suggestion" (see maybe_send_suggestion), so the owner
        # can tell an idea apart from a problem report. Never
        # stored or counted. The thanks reply comes from the
        # routed text below, as usual.
        if routed.get("suggestion") is not None:
            sender = MASTER_CLIENT if MASTER_CLIENT is not None else _c
            chat_title = getattr(
                getattr(msg, "chat", None), "title", None) or ""
            await maybe_send_suggestion(
                sender, store, bot, user.id,
                user.first_name or "", routed["suggestion"],
                is_group=_msg_is_group(msg), chat_id=chat_id,
                chat_title=chat_title)
        # (v1.1.46) AFK mention: a non-command group message that
        # replies to or @-mentions an AFK user gets one short notice
        # per asker (afk_mention_reply) — best-effort, never blocks
        # the normal reply below. Commands never trigger it, and
        # the sender themself never counts.
        if _msg_is_group(msg) \
                and not (text or "").strip().startswith("/"):
            for target_id in _afk_mention_target_ids(
                    bot.get("id"), msg, user.id):
                notice = afk_mention_reply(
                    bot.get("id"), target_id, user.id,
                    user.first_name or "")
                if notice is not None:
                    try:
                        await msg.reply_text(notice)
                    except Exception:
                        pass
        if routed.get("ai"):
            if not bot_ai_key(bot):
                # Bug B: AI needs the OWNER's own key — never fall back
                # to the master's. The owner gets the how-to, anyone
                # else just a short "not available".
                if user.id == bot.get("owner_id"):
                    await msg.reply_text(
                        "🤖 Is bot me AI ON hai, par AI key nahi hai.\n\n"
                        + AI_KEY_HOWTO
                    )
                else:
                    await msg.reply_text(
                        "AI abhi available nahi hai 🙂")
                return
            # v1.1.16: per-bot daily AI limit per user — when the
            # user already used up today's AI replies, one polite
            # notice and NO AI call. Keywords/commands never reach
            # here, so they are never limited. A limit change takes
            # effect immediately (the in-memory counts are keyed
            # per day, so the very next AI reply re-checks).
            if ai_daily_limit_reached(bot, user.id):
                await msg.reply_text(AI_DAILY_LIMIT_NOTICE)
                return
            # (v1.1.25) Typing indicator before the AI call — DM
            # and group AI-chat paths only. The chat id is the
            # group id in a group, the user's id in a DM (a test
            # fake without a chat falls back to the user id).
            chat_id = getattr(getattr(msg, "chat", None), "id", None)
            await send_typing_action(_c, chat_id or user.id)
            reply = await _child_ai_reply(bot, text, store)
            record_ai_reply(bot["id"], user.id)
            if reply:
                await msg.reply_text(reply)
                # (v1.1.23) Count a successful AI-chat reply — a
                # keyword / command / fallback reply or an AI error
                # never counts (those paths never reach here).
                record_ai_reply_count(bot)
                # (v1.1.48) Count today's AI reply too — the exact
                # same point, so the "Aaj AI replies" stat can
                # never disagree with the all-time count.
                record_daily_ai_reply(bot)
                store.set_bot(bot)
            else:
                # v1.1.8: AI call failed — the owner's custom fallback
                # when set, else the default polite line.
                # (v1.1.25) Count the failed AI call — only this
                # path (a real AI call that errored, fallback sent)
                # counts as an AI error.
                record_ai_error_count(bot)
                store.set_bot(bot)
                await msg.reply_text(bot_ai_fallback_text(bot))
            return
        if routed.get("text"):
            # (v1.1.18) A private /start gets the About/Help/Feedback
            # quick buttons; a group /start keeps only the owner's
            # stored URL buttons (group welcomes stay button-free).
            # (v1.1.20) The owner's welcome buttons go below the
            # quick buttons on a private /start, never replacing them.
            # (v1.1.45) A routed "markup" (callback keyboard, e.g.
            # /reminders cancel buttons) wins over both — only
            # /reminders returns one.
            markup = routed.get("markup")
            if markup is None:
                if routed.get("start") and not _msg_is_group(msg):
                    markup = child_start_markup(
                        routed.get("buttons"),
                        welcome_buttons=welcome_buttons(bot))
                else:
                    markup = markup_from_buttons(routed.get("buttons"))
            await msg.reply_text(
                routed["text"],
                reply_markup=markup,
            )


_CHILD_LOCKS = {}  # bot_id -> asyncio.Lock (Bug D: serialize start/stop)


def _child_lock(bot_id: str) -> asyncio.Lock:
    """One lock per child bot, so two concurrent start/stop calls for
    the same bot can never interleave and leave two live clients."""
    lock = _CHILD_LOCKS.get(bot_id)
    if lock is None:
        lock = asyncio.Lock()
        _CHILD_LOCKS[bot_id] = lock
    return lock


async def _stop_child_now(bot_id: str) -> bool:
    """Stop the live client for a bot (no locking — callers hold the
    bot's lock, or no start can be racing)."""
    client = CHILD_CLIENTS.pop(bot_id, None)
    if not client:
        return False
    try:
        await client.stop()
    except Exception:
        pass
    return True


async def start_child(bot: dict):
    """Start (or restart) a child bot client. Returns True on success.
    Must be awaited — Pyrogram's start() returns a coroutine when the
    event loop is already running (inside handlers). The per-bot lock
    (Bug D) makes two concurrent starts serialize: the second stops the
    first's client before creating its own, so exactly ONE live client
    ever exists per token — two live clients = two replies to every
    message."""
    async with _child_lock(bot["id"]):
        await _stop_child_now(bot["id"])
        if not bot.get("on"):
            return False
        try:
            api_id, api_hash = _api_config()
            client = Client(
                f"botmaker_child_{bot['id']}",
                api_id=api_id, api_hash=api_hash,
                bot_token=bot["token"], in_memory=True,
            )
            _register_child_handlers(client, bot["id"])
            await client.start()
            await drop_pending_updates(client)
            CHILD_CLIENTS[bot["id"]] = client
            log_event(get_store(), bot["id"], "started")
            log.info("child bot @%s started", bot.get("username"))
            return True
        except Exception as exc:
            log_event(get_store(), bot["id"],
                      f"start error: {type(exc).__name__}")
            log.warning("child bot @%s start failed: %s",
                        bot.get("username"), exc)
            return False


async def stop_child(bot_id: str) -> bool:
    """Stop a child bot client (serialized with start_child per bot)."""
    async with _child_lock(bot_id):
        return await _stop_child_now(bot_id)


# --------------------------------------------------------------------------
# Master-bot handlers
# --------------------------------------------------------------------------

async def _run_agent_for_user(client_msg, store: Store, sess: dict,
                              bot_id: str, instruction: str,
                              context_extra: str = "",
                              closing: str = None):
    """Run one agent-loop turn for the master user, with progress messages.
    Runs fully on the main event loop: only the blocking OpenRouter HTTP
    call goes through asyncio.to_thread, one call at a time. Progress edits
    are plain awaits — never run_coroutine_threadsafe and never to_thread
    around the loop (that is what crashed live with a cross-loop error:
    Pyrogram's sync edit_text binds to the worker thread's loop).
    On an AI error the user sees the REAL error, not a fake success.
    closing: text appended after the summary — None (default) means the
    Edit-mode line ('...warna ✅ Done dabao'), '' means no closing line
    (the Finish/build flow shows the token prompt next instead)."""
    progress_msg = await client_msg.reply_text("🤖 AI kaam kar rahi hai...")

    async def on_progress(text: str):
        try:
            await progress_msg.edit_text(f"🤖 {text}")
        except Exception:
            pass

    async def ai_call(messages):
        return await ai_chain_reply(messages, store, agent=True)

    result = await run_agent_loop(
        store, bot_id, instruction, ai_call, on_progress,
        MAX_AGENT_STEPS, context_extra,
    )
    if result.get("error"):
        await progress_msg.edit_text(
            f"⚠️ AI se jawab nahi aaya: {result['error']}\n\n"
            "Dobara try karo, ya Owner Panel → AI Settings me model badlo."
        )
        return
    done = "✅ Bot ready!" if result["completed"] else (
        "⏱️ AI ne 8 steps me poora nahi kiya — aur batao kya baki hai, "
        "main aage badha dungi."
    )
    applied = result.get("applied") or []
    summary = "\n".join(f"• {a}" for a in applied[-6:]) or "• kuch nahi badla"
    if closing is None:
        # Edit mode: the flow ends with the Done button, never Finish.
        closing = "Aur kuch chahiye to likho, warna ✅ Done dabao."
    text = f"🤖 {done}\n\n{summary}"
    if closing:
        text += f"\n\n{closing}"
    await progress_msg.edit_text(text)


def _master_client():
    api_id, api_hash = _api_config()
    token = os.environ.get("MASTER_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("MASTER_BOT_TOKEN env var chahiye.")
    return Client(
        "botmaker_master", api_id=api_id, api_hash=api_hash,
        bot_token=token, in_memory=True,
    )


def register_master_handlers(app: Client):
    # Guard (Bug D): registering the same handlers twice on one client
    # makes every message/command match twice -> two replies.
    if getattr(app, "_botmaker_handlers_registered", False):
        return
    app._botmaker_handlers_registered = True
    global MASTER_CLIENT
    # v1.1.9: child handlers DM the owner through this client (the
    # new-user alert), so the DM comes from the master bot.
    MASTER_CLIENT = app
    store = get_store()

    @app.on_message(filters.command("start") & filters.private)
    async def _start(_c, msg: Message):
        if is_user_blocked(get_store(), msg.from_user.id):
            await msg.reply_text(BLOCKED_MSG)
            return
        sess = get_session(msg.from_user.id)
        sess["nav"].reset()
        sess["mode"] = "idle"
        sess["bot_id"] = None
        await msg.reply_text(MAIN_TEXT,
                             reply_markup=main_menu_kb(msg.from_user.id))

    @app.on_message(filters.command("panel") & filters.private)
    async def _panel(_c, msg: Message):
        if not is_owner(msg.from_user.id):
            await msg.reply_text("Ye sirf owner ke liye hai 🙂")
            return
        sess = get_session(msg.from_user.id)
        sess["nav"].reset()
        sess["nav"].push("panel")
        sess["mode"] = "idle"
        text, kb = screen_for(store, sess["nav"], msg.from_user.id)
        await msg.reply_text(text, reply_markup=kb)

    @app.on_message(filters.command("export") & filters.private)
    async def _export(_c, msg: Message):
        """Owner-only: send the current data.json (Bug E). The file
        contains bot tokens + per-bot AI keys — never forward it."""
        if not is_owner(msg.from_user.id):
            await msg.reply_text("Ye sirf owner ke liye hai 🙂")
            return
        await msg.reply_document(
            store.path,
            caption=export_caption(store),
        )

    @app.on_message(filters.command("import") & filters.private)
    async def _import(_c, msg: Message):
        """Owner-only: reply to a data.json document with /import to
        restore it (Bug E). The current data is backed up first, then
        child bots are restarted from the restored data."""
        if not is_owner(msg.from_user.id):
            await msg.reply_text("Ye sirf owner ke liye hai 🙂")
            return
        replied = msg.reply_to_message
        if not replied or not getattr(replied, "document", None):
            await msg.reply_text(
                "Usage: data.json file pe **reply** karke /import likho."
            )
            return
        try:
            path = await replied.download()
            with open(path, "rb") as fh:
                raw = fh.read()
        except Exception as exc:
            await msg.reply_text(f"❌ File download nahi hui: {exc}")
            return
        ok, info = import_data_bytes(store, raw)
        if not ok:
            await msg.reply_text(f"❌ Import nahi hua: {info}")
            return
        # Restart child bots from the restored data.
        for bot_id in list(CHILD_CLIENTS):
            await stop_child(bot_id)
        started = 0
        for bot in list(store.data["bots"].values()):
            if bot.get("on") and bot.get("token") \
                    and bot["token"] != "DRAFT":
                if await start_child(bot):
                    started += 1
        log_master_event(store, f"data import: {info}")
        await msg.reply_text(
            f"✅ {info}\n{started} child bots restart ho gaye.\n"
            "Pehle wala data data.json.bak-<time> me save hai."
        )

    @app.on_callback_query()
    async def _callbacks(_c, query: CallbackQuery):
        user_id = query.from_user.id
        sess = get_session(user_id)
        nav = sess["nav"]
        data = query.data or ""
        await query.answer()
        try:
            # v1.1.5: blocked users cannot use the master bot at all
            # (buttons included). The owner can never be blocked.
            if is_user_blocked(store, user_id):
                await query.answer(BLOCKED_MSG, show_alert=True)
                return
            # Owner Panel: everything under "panel*" and the broadcast
            # confirm buttons is owner-only.
            if (data.startswith("panel")
                    or data in ("bc_send", "bc_cancel",
                               "bc_tpl_save")) \
                    and not is_owner(user_id):
                await query.answer("Ye sirf owner ke liye hai 🙂",
                                   show_alert=True)
                return
            if data == "back":
                if sess.get("mode") == "building":
                    # A build is running — Back would strand it mid-run.
                    await query.answer(
                        "🤖 AI abhi bot bana rahi hai, thoda ruko 🙂",
                        show_alert=True)
                    return
                if sess.get("mode") in ("desc", "token"):
                    # Abandoned draft (token step se wapas) — clean it up
                    # so it never becomes a phantom bot.
                    store.cleanup_drafts()
                    sess["bot_id"] = None
                nav.back()
                sess["mode"] = "idle"
                await show_screen(query, store, sess)
                return
            if data == "newbot":
                if not is_newbot_allowed(store, user_id):
                    await query.message.edit_text(
                        "⏸️ New bot creation abhi band hai (maintenance). "
                        "Thodi der me try karo 🙂",
                        reply_markup=main_menu_kb(user_id),
                    )
                    return
                nav.push("newbot")
                sess["mode"] = "idle"
                await show_screen(query, store, sess)
                return
            if data == "mybots":
                nav.push("mybots")
                await show_screen(query, store, sess)
                return
            if data == "help":
                nav.push("help")
                await show_screen(query, store, sess)
                return
            # -- Owner Panel --------------------------------------------
            if data == "panel":
                nav.push("panel")
                await show_screen(query, store, sess)
                return
            if data == "panel_dashboard":
                nav.push("panel_dashboard")
                await show_screen(query, store, sess)
                return
            if data == "panel_users":
                nav.push("panel_users")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_user:"):
                nav.push("panel_user", user_id=data[len("panel_user:"):])
                await show_screen(query, store, sess)
                return
            if data == "panel_bots":
                nav.push("panel_bots")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_bot:"):
                nav.push("panel_bot", bot_id=data[len("panel_bot:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_bot_toggle:"):
                bot = store.get_bot(data[len("panel_bot_toggle:"):])
                if bot:
                    bot["on"] = not bot.get("on")
                    store.set_bot(bot)
                    if bot["on"]:
                        await start_child(bot)
                    else:
                        await stop_child(bot["id"])
                    log_master_event(
                        store,
                        f"owner override: @{bot.get('username')} "
                        f"{'ON' if bot.get('on') else 'OFF'}")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_bot_del:"):
                nav.push("panel_del_confirm",
                         bot_id=data[len("panel_bot_del:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_del_yes:"):
                bot_id = data[len("panel_del_yes:"):]
                bot = store.get_bot(bot_id)
                if bot:
                    await stop_child(bot_id)
                    store.delete_bot(bot_id)
                    log_master_event(
                        store,
                        f"owner ne delete kiya: @{bot.get('username')}")
                    await maybe_auto_backup(
                        _c, store, f"owner delete @{bot['username']}")
                nav.reset()
                nav.push("panel_bots")
                await show_screen(query, store, sess)
                return
            if data == "panel_ai":
                nav.push("panel_ai")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_provider:"):
                prov = data[len("panel_provider:"):]
                if store.set_ai_provider(prov):
                    log_master_event(store, f"AI provider badla: {prov}")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_model:"):
                model_id = data[len("panel_model:"):]
                if store.set_ai_model(model_id):
                    log_master_event(store, f"AI model badla: {model_id}")
                await show_screen(query, store, sess)
                return
            if data == "panel_prompt_change":
                sess["mode"] = "panel_prompt"
                await query.message.edit_text(
                    "✏️ **System prompt** — naya default AI prompt bhejo "
                    "(child bots ke AI chat ke liye use hoga):",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data == "panel_prompt_reset":
                store.reset_ai_prompt_default()
                log_master_event(store, "AI system prompt reset kiya")
                await show_screen(query, store, sess)
                return
            if data == "panel_broadcast":
                nav.push("panel_broadcast")
                await show_screen(query, store, sess)
                return
            if data == "panel_backup_now":
                # v1.1.7: manual backup — same data.json send as the
                # auto-backup path, but forced (no 10-min throttle).
                sent = await maybe_auto_backup(
                    _c, store, "manual backup", force=True)
                if sent:
                    log_master_event(store, "manual backup bheja")
                    await query.message.edit_text(
                        "✅ Backup bhej diya 💾 data.json owner ko send ho gaya.",
                        reply_markup=panel_kb(store),
                    )
                else:
                    await query.message.edit_text(
                        "❌ Backup nahi bheja ja saka — dobara try karo.",
                        reply_markup=panel_kb(store),
                    )
                return
            if data == "panel_autobackup":
                nav.push("panel_autobackup")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_autobackup_set:"):
                raw = data[len("panel_autobackup_set:"):]
                ok, _info = set_auto_backup_hours(store, raw)
                if ok:
                    log_master_event(
                        store, f"auto-backup interval: {raw}h")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_bc_target:"):
                target = data[len("panel_bc_target:"):]
                if target == "one_bot":
                    # (v1.1.23) Pick the bot first — its users are
                    # the recipients. No message prompt yet.
                    nav.push("panel_bc_botpick")
                    await show_screen(query, store, sess)
                    return
                if target not in BROADCAST_TARGETS:
                    target = "all"
                sess["bc_target"] = target
                sess["bc_bot_id"] = None
                sess["mode"] = "panel_broadcast"
                n = len(broadcast_recipients(store, target))
                await query.message.edit_text(
                    f"✉️ **Broadcast — {BROADCAST_TARGETS[target]}**\n\n"
                    f"{n} users ko jayega.\n"
                    "Jo message bhejna hai, wo likho:",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("panel_bc_botpick:"):
                # (v1.1.23) A bot was picked for the one-bot
                # broadcast target — empty user list means nothing
                # to send, so stop here with the polite line.
                bot_id = data[len("panel_bc_botpick:"):]
                bot = store.get_bot(bot_id)
                if not bot:
                    return
                users = bot_user_ids(bot)
                if not users:
                    await query.message.edit_text(
                        "Koi user nahi hai 🙂 — is bot ke abhi koi "
                        "user nahi hai.",
                        reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                    )
                    return
                sess["bc_target"] = "one_bot"
                sess["bc_bot_id"] = bot_id
                sess["mode"] = "panel_broadcast"
                await query.message.edit_text(
                    f"✉️ **Broadcast — 🤖 Ek bot ke users "
                    f"({bot.get('name')} — {len(users)} users)**\n\n"
                    f"{len(users)} users ko jayega.\n"
                    "Jo message bhejna hai, wo likho:",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            # -- v1.1.24: broadcast templates ----------------------
            if data == "panel_bc_templates":
                nav.push("panel_bc_templates")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_bc_tpl_del:"):
                idx = data[len("panel_bc_tpl_del:"):]
                if idx.isdigit():
                    delete_broadcast_template(store, int(idx))
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_bc_tpl_use:"):
                idx = data[len("panel_bc_tpl_use:"):]
                if idx.isdigit():
                    templates = broadcast_templates(store)
                    i = int(idx)
                    if 0 <= i < len(templates):
                        # Same confirm/preview flow as a typed
                        # broadcast: the template text becomes the
                        # pending draft, target stays as picked
                        # (default "all").
                        body = templates[i]
                        sess["pending_broadcast"] = body
                        sess["mode"] = "idle"
                        target = sess.get("bc_target") or "all"
                        bot_id = sess.get("bc_bot_id")
                        recipients = broadcast_recipients(
                            store, target, bot_id=bot_id)
                        if target == "one_bot":
                            if not recipients:
                                sess["pending_broadcast"] = None
                                sess["bc_target"] = "all"
                                sess["bc_bot_id"] = None
                                await query.message.edit_text(
                                    "Koi user nahi hai 🙂",
                                    reply_markup=panel_kb(),
                                )
                                return
                        await query.message.edit_text(
                            owner_broadcast_preview_text(
                                store, target, bot_id, body),
                            reply_markup=broadcast_confirm_kb(),
                        )
                return
            if data.startswith("panel_block:"):
                uid = data[len("panel_block:"):]
                if uid.lstrip("-").isdigit() \
                        and set_user_blocked(store, int(uid), True):
                    log_master_event(store, f"user block kiya: {uid}")
                await show_screen(query, store, sess)
                return
            if data.startswith("panel_unblock:"):
                uid = data[len("panel_unblock:"):]
                if uid.lstrip("-").isdigit() \
                        and set_user_blocked(store, int(uid), False):
                    log_master_event(store, f"user unblock kiya: {uid}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.24: save the pending broadcast draft as a
            # template — the preview stays, so the owner can still
            # send it right after saving.
            if data == "bc_tpl_save":
                body = (sess.get("pending_broadcast") or "").strip()
                if not body:
                    await query.message.edit_text(
                        "Broadcast text nahi mila — dobara likho.",
                        reply_markup=panel_kb(),
                    )
                    return
                ok, info = add_broadcast_template(store, body)
                target = sess.get("bc_target") or "all"
                bot_id = sess.get("bc_bot_id")
                await query.message.edit_text(
                    f"{'✅' if ok else '❌'} {info}\n\n"
                    + owner_broadcast_preview_text(
                        store, target, bot_id, body),
                    reply_markup=broadcast_confirm_kb(),
                )
                return
            if data == "bc_send":
                body = (sess.get("pending_broadcast") or "").strip()
                if not body:
                    await query.message.edit_text(
                        "Broadcast text nahi mila — dobara likho.",
                        reply_markup=panel_kb(),
                    )
                    return
                target = sess.get("bc_target") or "all"
                bot_id = sess.get("bc_bot_id")
                recipients = broadcast_recipients(store, target,
                                                  bot_id=bot_id)
                label = BROADCAST_TARGETS.get(target, "All users")
                if target == "one_bot":
                    # (v1.1.23) Empty by now (users cleared between
                    # preview and send) — nothing sent, no history.
                    bot = store.get_bot(bot_id) if bot_id else None
                    if bot:
                        label = f"Ek bot ke users ({bot.get('name')})"
                    if not recipients:
                        sess["pending_broadcast"] = None
                        sess["bc_target"] = "all"
                        sess["bc_bot_id"] = None
                        sess["mode"] = "idle"
                        await query.message.edit_text(
                            "Koi user nahi hai 🙂",
                            reply_markup=panel_kb(),
                        )
                        return
                sent = 0
                for uid in recipients:
                    try:
                        await _c.send_message(uid, body)
                        sent += 1
                    except Exception:
                        continue
                sess["pending_broadcast"] = None
                sess["bc_target"] = "all"
                sess["bc_bot_id"] = None
                sess["mode"] = "idle"
                log_master_event(
                    store,
                    f"broadcast [{target}]: {sent}/{len(recipients)} "
                    "users ko bheja")
                # v1.1.9: keep the last 5 owner broadcasts for the
                # Owner Panel history screen.
                record_broadcast_history(
                    store, label,
                    sent)
                # (v1.1.18) And in the Owner Panel activity feed.
                record_activity(
                    store, "Bot Creater",
                    f"Broadcast [{label}]: "
                    f"{sent}/{len(recipients)} users ko bheja")
                nav.reset()
                nav.push("panel")
                await query.message.edit_text(
                    f"📣 Broadcast ho gaya "
                    f"({label}) — "
                    f"{sent}/{len(recipients)} users ko bheja.",
                    reply_markup=panel_kb(),
                )
                return
            if data == "bc_cancel":
                sess["pending_broadcast"] = None
                sess["bc_target"] = "all"
                sess["bc_bot_id"] = None
                sess["mode"] = "idle"
                await show_screen(query, store, sess)
                return
            if data == "panel_logs":
                nav.push("panel_logs")
                await show_screen(query, store, sess)
                return
            if data == "panel_maint":
                nav.push("panel_maint")
                await show_screen(query, store, sess)
                return
            if data == "panel_maint_toggle":
                on = not bool(store.get_setting("maintenance", False))
                store.set_setting("maintenance", on)
                log_master_event(
                    store,
                    f"maintenance {'ON (New Bot band)' if on else 'OFF'}")
                await show_screen(query, store, sess)
                return
            if data.startswith("tpl:"):
                key = data[4:]
                sess["template"] = key
                sess["mode"] = "desc"
                sess["desc"] = ""
                sess["bot_id"] = None
                tpl = TEMPLATES.get(key)
                label = tpl["label"] if tpl else key
                await query.message.edit_text(
                    f"Template chuna: **{label}** ✅\n\n"
                    "Ab AI ko batao apne bot ke baare me — naam, kaam, kaisi "
                    "baat-cheet chahiye.\n\n"
                    "⚠️ Abhi kuch banega nahi — pehle sirf details loonga. "
                    "Jaise hi ho jaye, **Finish** dabana, tab AI banana "
                    "start karegi.",
                    reply_markup=finish_kb(),
                )
                return
            if data == "custom":
                sess["template"] = None
                sess["mode"] = "desc"
                sess["desc"] = ""
                sess["bot_id"] = None
                await query.message.edit_text(
                    "✨ **Custom bot** — AI ko batao kaisa bot chahiye:\n"
                    "naam, kaam, commands, kaisi baat-cheet.\n\n"
                    "⚠️ Abhi kuch banega nahi — pehle sirf details loonga. "
                    "Ho jaye to **Finish** dabana, tab AI banana start karegi.",
                    reply_markup=finish_kb(),
                )
                return
            if data == "finish":
                # Bug A guard: Finish is ONLY the New Bot flow. If the
                # user is somehow in Edit mode, Finish must never route
                # into the new-bot token flow — it ends the edit.
                if sess.get("mode") == "edit":
                    sess["mode"] = "idle"
                    sess["bot_id"] = None
                    await show_screen(query, store, sess)
                    return
                if sess.get("mode") != "desc":
                    return
                desc = (sess.get("desc") or "").strip()
                if not desc:
                    await query.message.edit_text(
                        "Pehle AI ko batao kaisa bot chahiye — naam, kaam, "
                        "commands.\nPhir **Finish** dabana, tab AI banana "
                        "start karegi.",
                        reply_markup=finish_kb(),
                    )
                    return
                # Phase 2 (Bug C): ONLY NOW does the AI start building —
                # from the collected spec, in batches, until /complete.
                sess["mode"] = "building"
                draft = None
                if sess.get("bot_id"):
                    cand = store.get_bot(sess["bot_id"])
                    if cand and cand.get("token") == "DRAFT":
                        draft = cand
                if draft is None:
                    draft, err = store.create_bot(
                        user_id, "DRAFT", "Draft Bot", "draft"
                    )
                    if draft is None:
                        sess["mode"] = "idle"
                        await query.message.edit_text(
                            f"❌ {err}", reply_markup=main_menu_kb(user_id)
                        )
                        return
                    # Drafts don't count: remove from the user's list
                    # until confirm.
                    store.data["users"][str(user_id)]["bots"].remove(
                        draft["id"])
                    store.save()
                    sess["bot_id"] = draft["id"]
                ai_note = False
                if sess.get("template"):
                    apply_template(store.get_bot(draft["id"]),
                                   sess["template"])
                    store.save()
                # Bug B: template/agent AI needs the owner's own key —
                # without it the bot is built with AI OFF.
                if ensure_ai_key_or_disable(
                        store, store.get_bot(draft["id"])):
                    ai_note = True
                await query.message.edit_text(
                    "🤖 AI bot bana rahi hai — details se commands ban "
                    "rahi hain, thoda ruko..."
                )
                await _run_agent_for_user(
                    query.message, store, sess, draft["id"], desc,
                    closing="",
                )
                if ensure_ai_key_or_disable(
                        store, store.get_bot(draft["id"])):
                    ai_note = True
                sess["mode"] = "token"
                token_text = (
                    "✅ Bot ban gaya!\n\n"
                    "Ab **BotFather** se mile hue bot ka **API token** bhejo "
                    "(BotFather pe /newbot se banta hai).\n"
                    "Token sirf bot chalane ke liye save hoga, kabhi dikhaya nahi jayega."
                )
                if ai_note:
                    token_text += "\n\nℹ️ " + AI_KEY_HOWTO + \
                        "\nTab tak bot me AI OFF rahega."
                await query.message.edit_text(
                    token_text,
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data == "edit_done":
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            if data == "confirm_new":
                pending = (sess.get("pending_token") or "").strip()
                if not pending:
                    await query.message.edit_text(
                        "Token nahi mila — dobara New Bot se shuru karo.",
                        reply_markup=main_menu_kb(user_id),
                    )
                    return
                if not is_newbot_allowed(store, user_id):
                    await query.message.edit_text(
                        "⏸️ New bot creation abhi band hai (maintenance).",
                        reply_markup=main_menu_kb(user_id),
                    )
                    return
                # Reuse the draft the agent already built into, if there is one.
                draft = None
                if sess.get("bot_id"):
                    cand = store.get_bot(sess["bot_id"])
                    if (cand and cand.get("token") == "DRAFT"
                            and cand.get("owner_id") == user_id):
                        draft = cand
                if draft is not None:
                    draft["token"] = pending
                    draft["name"] = sess.get("pending_name") or draft["name"]
                    draft["username"] = sess.get("pending_username") or ""
                    draft["on"] = True
                    store.data["users"].setdefault(str(user_id), {"bots": []})
                    if draft["id"] not in store.data["users"][str(user_id)]["bots"]:
                        store.data["users"][str(user_id)]["bots"].append(draft["id"])
                    store.set_bot(draft)
                    bot = draft
                    err = None
                else:
                    bot, err = store.create_bot(
                        user_id, pending,
                        sess.get("pending_name") or "My Bot",
                        sess.get("pending_username") or "",
                    )
                    if bot and sess.get("template"):
                        apply_template(bot, sess["template"])
                        store.set_bot(bot)
                if err:
                    await query.message.edit_text(
                        f"❌ {err}", reply_markup=main_menu_kb(user_id)
                    )
                    return
                # Bug B: without the owner's own key the bot goes live
                # with AI OFF (never on the master's key).
                ai_note = bool(
                    bot and ensure_ai_key_or_disable(store, bot))
                ok = await start_child(bot)
                log_master_event(
                    store, f"naya bot: @{bot['username']} (owner {user_id})")
                await maybe_auto_backup(
                    _c, store, f"naya bot @{bot['username']}")
                sess["mode"] = "idle"
                sess["pending_token"] = None
                sess["bot_id"] = None
                nav.reset()
                live_text = (
                    f"🎉 **Bot live ho gaya!**\n\n"
                    f"@{bot['username']} — {'chal raha hai ✅' if ok else 'start nahi ho paya, My Bots se On karo'}\n"
                    "My Bots se kabhi bhi Edit / Off / Delete kar sakte ho."
                )
                if ai_note:
                    live_text += "\n\nℹ️ " + AI_KEY_HOWTO + \
                        "\nTab tak bot me AI OFF rahega."
                await query.message.edit_text(
                    live_text,
                    reply_markup=main_menu_kb(user_id),
                )
                return
            if data == "cancel_new":
                sess["mode"] = "idle"
                sess["pending_token"] = None
                sess["bot_id"] = None
                store.cleanup_drafts()
                nav.reset()
                await show_screen(query, store, sess)
                return
            if data.startswith("bot:"):
                nav.push("manage", bot_id=data[4:])
                await show_screen(query, store, sess)
                return
            if data.startswith("toggle:"):
                bot = store.get_bot(data[7:])
                if bot and bot["owner_id"] == user_id:
                    bot["on"] = not bot.get("on")
                    store.set_bot(bot)
                    if bot["on"]:
                        await start_child(bot)
                    else:
                        await stop_child(bot["id"])
                        log_event(store, bot["id"], "stopped by owner")
                await show_screen(query, store, sess)
                return
            if data.startswith("edit:"):
                bot_id = data[5:]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "edit"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    f"✏️ **Edit: {bot['name']}**\n\n"
                    "AI ko bot ki poori details bhej di hain ✅\n"
                    "Ab batao — kya sahi karna hai, kya change karna hai?\n"
                    "Ho jaye to **Done** dabana.",
                    reply_markup=edit_kb(),
                )
                return
            if data.startswith("aikey:"):
                bot_id = data[len("aikey:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "aikey"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    f"🔑 **{bot['name']}** — AI Key\n\n"
                    f"{bot_ai_key_masked(bot)}\n\n"
                    "Apni **OpenRouter API key** bhejo (free key: "
                    "openrouter.ai/keys).\n"
                    "Ye key SIRF is bot ki AI ke liye use hogi — "
                    "master ki key kabhi is bot me nahi lagti.\n"
                    "Key save hogi, kabhi poori dikhayi nahi jayegi — "
                    "sirf aakhri 4 characters dikhte hain.",
                    reply_markup=aikey_kb(bot),
                )
                return
            if data.startswith("aikey_test:"):
                # v1.1.22: one tiny AI call with ONLY this bot's own
                # per-bot key — never the master's key.
                bot_id = data[len("aikey_test:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                ok, info = await test_bot_ai_key(bot, store)
                await query.message.edit_text(
                    f"🔑 **{bot['name']}** — AI Key test\n\n"
                    f"{bot_ai_key_masked(bot)}\n\n"
                    f"{info}",
                    reply_markup=aikey_kb(bot),
                )
                return
            if data.startswith("aikey_rm:"):
                # v1.1.29: deleting a key needs a Confirm step —
                # the key is gone for good and AI chat goes OFF.
                # No key set: say so and do nothing.
                bot_id = data[len("aikey_rm:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                if not bot_ai_key(bot):
                    await query.message.edit_text(
                        f"🔑 **{bot['name']}** — AI Key\n\n"
                        f"{bot_ai_key_masked(bot)}\n\n"
                        "Pehle se koi key nahi hai 🙂",
                        reply_markup=aikey_kb(bot),
                    )
                    return
                await query.message.edit_text(
                    f"🗑️ **{bot['name']}** — AI Key hatao?\n\n"
                    f"{bot_ai_key_masked(bot)}\n\n"
                    "Key hatate hi is bot ki **AI chat OFF** ho "
                    "jayegi — key dobara add karne par hi AI "
                    "wapas chalegi.\n\n"
                    "Pakka hata dun?",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("✅ Haan, key hatao",
                              f"aikey_rm_yes:{bot['id']}")],
                        [_btn("❌ Cancel",
                              f"aikey_rm_no:{bot['id']}")],
                    ]),
                )
                return
            if data.startswith("aikey_rm_yes:"):
                bot_id = data[len("aikey_rm_yes:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    ok, info = remove_bot_ai_key(store, bot)
                    if ok:
                        await maybe_auto_backup(
                            _c, store,
                            f"AI key hatayi @{bot['username']}")
                        log_event(store, bot["id"], "AI key hatayi")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            if data.startswith("aikey_rm_no:"):
                # Cancel — back to the AI Key screen (mode stays
                # "aikey", nothing was deleted).
                bot_id = data[len("aikey_rm_no:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                await query.message.edit_text(
                    f"🔑 **{bot['name']}** — AI Key\n\n"
                    f"{bot_ai_key_masked(bot)}\n\n"
                    "Apni **OpenRouter API key** bhejo (free key: "
                    "openrouter.ai/keys).\n"
                    "Ye key SIRF is bot ki AI ke liye use hogi — "
                    "master ki key kabhi is bot me nahi lagti.\n"
                    "Key save hogi, kabhi poori dikhayi nahi jayegi — "
                    "sirf aakhri 4 characters dikhte hain.",
                    reply_markup=aikey_kb(bot),
                )
                return
            # -- v1.1.22: clone settings from another of my bots ------
            if data.startswith("cloneset:"):
                bot_id = data[len("cloneset:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                nav.push("cloneset", bot_id=bot_id)
                await show_screen(query, store, sess)
                return
            if data.startswith("cloneset_pick:"):
                rest = data[len("cloneset_pick:"):]
                target_id, _, source_id = rest.partition(":")
                target = store.get_bot(target_id)
                source = store.get_bot(source_id)
                if (not target or not source
                        or target["owner_id"] != user_id
                        or source["owner_id"] != user_id
                        or target_id == source_id):
                    return
                nav.push("cloneset_confirm", bot_id=target_id,
                         source_id=source_id)
                await show_screen(query, store, sess)
                return
            if data.startswith("cloneset_do:"):
                rest = data[len("cloneset_do:"):]
                target_id, _, source_id = rest.partition(":")
                target = store.get_bot(target_id)
                source = store.get_bot(source_id)
                if (not target or not source
                        or target["owner_id"] != user_id
                        or source["owner_id"] != user_id
                        or target_id == source_id):
                    return
                info = copy_bot_settings(store, target, source)
                log_event(store, target["id"],
                          f"Settings copy ki @{source['username']}")
                await maybe_auto_backup(
                    _c, store, f"Settings copy @{target['username']}")
                await query.message.edit_text(
                    f"📋 **{bot_display_name(target)}**\n\n{info}",
                    reply_markup=manage_kb(target),
                )
                return
            # -- v1.1.5: per-bot Welcome / Stats / Keywords ------------
            if data.startswith("welcome:"):
                bot_id = data[len("welcome:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "welcome"
                sess["bot_id"] = bot_id
                # (v1.1.20) The editor shows the current welcome
                # buttons too, with add/delete on the same screen.
                await query.message.edit_text(
                    welcome_editor_text(bot),
                    reply_markup=welcome_kb(bot),
                )
                return
            # -- v1.1.40: welcome preview — send the bot's current
            # welcome text to the OWNER from the child bot itself.
            if data.startswith("welprev:"):
                bot_id = data[len("welprev:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                client = CHILD_CLIENTS.get(bot["id"])
                ok, err = await send_welcome_preview(client, bot)
                if ok:
                    log_event(store, bot["id"],
                              "welcome preview bheja (owner ko)")
                    await query.message.edit_text(
                        "✅ Welcome preview bhej diya — apne bot ke "
                        "DM me dekho 🙂",
                        reply_markup=manage_kb(bot),
                    )
                else:
                    await query.message.edit_text(
                        f"❌ Preview nahi bheja ja saka — {err}",
                        reply_markup=manage_kb(bot),
                    )
                return
            if data.startswith("wbtnadd:"):
                bot_id = data[len("wbtnadd:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "wbtn_add"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    "🔘 **Welcome button add karo**\n\n"
                    "Is format me bhejo:\n"
                    "`text | url`\n\n"
                    "Jaise: `Channel join karo | https://t.me/xyz`\n"
                    f"Text 1–{MAX_WELCOME_BUTTON_TEXT_LEN} chars, URL "
                    "http:// ya https:// se shuru ho "
                    f"(max {MAX_WELCOME_BUTTON_URL_LEN} chars). "
                    f"Max {MAX_WELCOME_BUTTONS} buttons per bot — ye "
                    "buttons private /start pe (quick buttons ke neeche) "
                    "aur group welcome pe dikhenge.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("wbtndel:"):
                parts = data[len("wbtndel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        idx = int(parts[1])
                        btns = welcome_buttons(bot)
                        if 0 <= idx < len(btns):
                            log_event(
                                store, bot["id"],
                                f"welcome button delete: {btns[idx]['text']}")
                            delete_welcome_button(store, bot, idx)
                # Back in the editor (mode "welcome") with the
                # updated list — the owner can add another button.
                sess["mode"] = "welcome"
                bot = store.get_bot(parts[0]) if len(parts) == 2 else None
                if bot:
                    sess["bot_id"] = bot["id"]
                    await query.message.edit_text(
                        welcome_editor_text(bot),
                        reply_markup=welcome_kb(bot),
                    )
                else:
                    await show_screen(query, store, sess)
                return
            if data.startswith("bstats:"):
                nav.push("botstats", bot_id=data[len("bstats:"):])
                await show_screen(query, store, sess)
                return
            # -- v1.1.9: welcome toggle / new-user alert / reset stats --
            if data.startswith("welcometoggle:"):
                bot_id = data[len("welcometoggle:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_welcome_enabled(store, bot,
                                        not is_welcome_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "Welcome " + ("ON" if is_welcome_enabled(bot)
                                      else "OFF") + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("newalert:"):
                bot_id = data[len("newalert:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_new_user_alert(
                        store, bot, not is_new_user_alert_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "New user alert "
                        + ("ON" if is_new_user_alert_enabled(bot)
                           else "OFF") + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("resetstats:"):
                nav.push("resetstats_confirm",
                         bot_id=data[len("resetstats:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("resetstats_yes:"):
                bot_id = data[len("resetstats_yes:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    info = reset_bot_stats(store, bot)
                    log_event(store, bot["id"], "stats reset kiye")
                    await query.message.edit_text(
                        f"✅ {info}",
                        reply_markup=manage_kb(bot),
                    )
                else:
                    await show_screen(query, store, sess)
                return
            if data.startswith("kw:"):
                nav.push("keywords", bot_id=data[3:])
                await show_screen(query, store, sess)
                return
            if data.startswith("kwadd:"):
                bot_id = data[len("kwadd:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "kw_add"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    "🔑 **Keyword add karo**\n\n"
                    "Is format me bhejo:\n"
                    "`keyword | reply`\n\n"
                    f"Jaise: `price | Hamare plans /help me dekho 🙂`\n"
                    "Tip: reply me ` // ` se alag-alag replies likho "
                    "(max 3) — bot har baar ek random reply dega. "
                    "Jaise: `hi | Hiee! 🙂 // Helloo! 👋 // Namaste 🙏`\n"
                    "Tip: reply me {name} likho to sender ka naam aa "
                    "jayega — jaise: `hi | Hiee {name}! 🙂`\n"
                    "Tip: {date} se aaj ki date aur {time} se time aa "
                    "jayega (IST) — jaise: `hi | Aaj {date}, {time} hai 🙂`\n"
                    f"Max {MAX_KEYWORDS_PER_BOT} keywords per bot, "
                    f"keyword ≤ {MAX_KEYWORD_LEN} chars, "
                    f"reply ≤ {MAX_KEYWORD_REPLY_LEN} chars.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("kwdel:"):
                parts = data[len("kwdel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        words = sorted((bot.get("keywords") or {}).keys())
                        idx = int(parts[1])
                        if 0 <= idx < len(words):
                            delete_bot_keyword(store, bot, words[idx])
                            log_event(store, bot["id"],
                                      f"keyword delete: {words[idx]}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.21: keyword reply edit ("Reply badlo") --------
            if data.startswith("kwedit:"):
                parts = data[len("kwedit:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        words = sorted((bot.get("keywords") or {}).keys())
                        idx = int(parts[1])
                        if 0 <= idx < len(words):
                            word = words[idx]
                            sess["mode"] = "kw_edit_reply"
                            sess["bot_id"] = bot["id"]
                            sess["kw_word"] = word
                            await query.message.edit_text(
                                f"✏️ **Keyword `{word}` — Reply badlo**\n\n"
                                f"Abhi ki reply:\n"
                                f"{(bot.get('keywords') or {}).get(word, '')}\n\n"
                                f"Nayi reply bhejo (max "
                                f"{MAX_KEYWORD_REPLY_LEN} chars). "
                                "Keyword aur uska hit count waise hi "
                                "rahenge.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                            return
                await show_screen(query, store, sess)
                return
            # -- v1.1.31: clear all keywords (confirm first) -----
            if data.startswith("kwclear:"):
                bot_id = data[len("kwclear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    if not (bot.get("keywords") or {}):
                        await query.message.edit_text(
                            "Pehle se koi keyword nahi hai 🙂",
                            reply_markup=keywords_kb(bot),
                        )
                        return
                    nav.push("clearkw_confirm", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("kwclear_yes:"):
                bot_id = data[len("kwclear_yes:"):]
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id:
                    n = clear_bot_keywords(store, bot)
                    if n:
                        info = f"🧹 {n} keywords saaf kar diye 🙂"
                        log_event(store, bot["id"],
                                  f"keywords saaf kiye ({n})")
                    else:
                        info = "Pehle se koi keyword nahi hai 🙂"
                # Back to the Keywords screen (pop past the confirm
                # screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "keywords":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{keywords_text(bot)}"
                        if info else keywords_text(bot),
                        reply_markup=keywords_kb(bot),
                    )
                return
            # -- v1.1.6: per-bot AI model picker -----------------------
            if data.startswith("aimodel:"):
                bot_id = data[len("aimodel:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["bot_id"] = bot_id
                nav.push("botmodel", bot_id=bot_id)
                await show_screen(query, store, sess)
                return
            if data.startswith("botmodel_prov:"):
                provider = data[len("botmodel_prov:"):]
                if provider not in AI_PROVIDERS:
                    provider = "openrouter"
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                nav.push("botmodel_list", bot_id=bot_id,
                         provider=provider)
                await show_screen(query, store, sess)
                return
            if data.startswith("botmodel_set:"):
                parts = data[len("botmodel_set:"):].rsplit(":", 1)
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if len(parts) == 2 and parts[1].isdigit() \
                        and bot and bot["owner_id"] == user_id:
                    provider = parts[0]
                    idx = int(parts[1])
                    models = AI_PROVIDERS.get(provider, {}).get("models") \
                        or []
                    if provider in AI_PROVIDERS and 0 <= idx < len(models):
                        ok, info = set_bot_ai_model(
                            store, bot, models[idx])
                        if ok:
                            log_event(store, bot["id"],
                                      f"AI model badla: {models[idx]}")
                await show_screen(query, store, sess)
                return
            if data == "botmodel_auto":
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    set_bot_ai_model(store, bot, "auto")
                    log_event(store, bot["id"],
                              "AI model reset (master default)")
                await show_screen(query, store, sess)
                return
            # -- v1.1.6: scheduled messages + per-bot users -----------
            if data.startswith("sched:"):
                nav.push("schedules", bot_id=data[len("sched:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("schedadd:"):
                bot_id = data[len("schedadd:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "sched_add"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    "⏰ **Schedule add karo**\n\n"
                    "Is format me bhejo:\n"
                    "`HH:MM | message`\n\n"
                    f"Jaise: `09:30 | Good morning dost! 🌞`\n"
                    f"Bot roz {MAX_SCHEDULE_TEXT_LEN} chars tak ka ye "
                    "message us time (IST) pe apne users ko bhejega.\n"
                    f"Max {MAX_SCHEDULES_PER_BOT} schedules per bot.\n\n"
                    "💡 {name} {date} {time} use kar sakte ho — har "
                    "user ko uska naam, aaj ki date aur time milega.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("scheddel:"):
                parts = data[len("scheddel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        scheds = bot.get("schedules", []) or []
                        idx = int(parts[1])
                        if 0 <= idx < len(scheds):
                            sched = scheds[idx]
                            if delete_bot_schedule(
                                    store, bot, sched.get("id", "")):
                                log_event(
                                    store, bot["id"],
                                    f"schedule delete: {sched.get('time')}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.33: clear ALL schedules (Confirm step) -------
            if data.startswith("schedclear:"):
                bot_id = data[len("schedclear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    n = len(bot.get("schedules", []) or [])
                    if n:
                        await query.message.edit_text(
                            f"⚠️ **Saare schedules hatao?**\n\n"
                            f"{bot['name']} ke {n} schedules delete ho "
                            "jayenge — ye wapas nahi aayenge.\n\n"
                            "Pakka hatao?",
                            reply_markup=InlineKeyboardMarkup([
                                [_btn("✅ Haan, sab hatao",
                                      f"schedclearok:{bot['id']}")],
                                [_btn("❌ Cancel",
                                      f"sched:{bot['id']}")],
                            ]),
                        )
                    else:
                        await show_screen(query, store, sess)
                return
            if data.startswith("schedclearok:"):
                bot_id = data[len("schedclearok:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    n = clear_all_bot_schedules(store, bot)
                    log_event(store, bot["id"],
                              f"saare schedules hataye ({n})")
                    await query.message.edit_text(
                        f"✅ {n} schedules hata diye.",
                        reply_markup=InlineKeyboardMarkup([
                            [_btn("⬅️ Schedules",
                                  f"sched:{bot['id']}")],
                        ]),
                    )
                return
            # -- v1.1.30: duplicate one schedule -----------------
            if data.startswith("scheddup:"):
                parts = data[len("scheddup:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        ok, info = duplicate_bot_schedule(
                            store, bot, int(parts[1]))
                        if ok:
                            log_event(store, bot["id"],
                                      f"schedule duplicate: {info}")
                            await show_screen(query, store, sess)
                        else:
                            # At the cap: show the polite error
                            # instead of silently re-rendering.
                            await query.message.edit_text(
                                f"❌ {info}",
                                reply_markup=InlineKeyboardMarkup([
                                    [_btn("⬅️ Schedules",
                                          f"sched:{bot['id']}")],
                                ]),
                            )
                        return
                await show_screen(query, store, sess)
                return
            # -- v1.1.23: pause/resume one schedule ---------------
            if data.startswith("schedtog:"):
                parts = data[len("schedtog:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        ok, info = toggle_bot_schedule(
                            store, bot, int(parts[1]))
                        if ok:
                            log_event(store, bot["id"],
                                      f"schedule toggle: {info}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.48: skip-next toggle for one schedule --------
            if data.startswith("schedskip:"):
                parts = data[len("schedskip:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        ok, info = toggle_skip_next(
                            store, bot, int(parts[1]))
                        if ok:
                            log_event(store, bot["id"],
                                      f"schedule skip toggle: {info}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.25: schedule repeat picker -----------------
            if data.startswith("schedrep:"):
                parts = data[len("schedrep:"):].rsplit(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        ok, info = set_bot_schedule_repeat(
                            store, bot, int(parts[1]), parts[2])
                        if ok:
                            log_event(store, bot["id"],
                                      f"schedule repeat: {info}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.31: schedule target picker -----------------
            if data.startswith("schedtgt:"):
                parts = data[len("schedtgt:"):].rsplit(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        ok, info = set_bot_schedule_target(
                            store, bot, int(parts[1]), parts[2])
                        if ok:
                            log_event(store, bot["id"],
                                      f"schedule target: {info}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.25: schedule message edit ------------------
            if data.startswith("schededit:"):
                parts = data[len("schededit:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        scheds = bot.get("schedules", []) or []
                        idx = int(parts[1])
                        if 0 <= idx < len(scheds):
                            sched = scheds[idx]
                            sess["mode"] = "sched_edit"
                            sess["bot_id"] = bot["id"]
                            sess["sched_idx"] = idx
                            await query.message.edit_text(
                                f"✏️ **Schedule {sched.get('time', '?')} "
                                f"— Message badlo**\n\n"
                                f"Abhi ka message:\n"
                                f"{(sched.get('text') or '')[:300]}\n\n"
                                f"Naya message bhejo (max "
                                f"{MAX_SCHEDULE_TEXT_LEN} chars). "
                                "Time, repeat aur pause state waise hi "
                                "rahenge.\n\n"
                                "💡 {name} {date} {time} use kar sakte "
                                "ho — har user ko uska naam, aaj ki "
                                "date aur time milega.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                            return
                await show_screen(query, store, sess)
                return
            # -- v1.1.28: schedule time edit -----------------------
            if data.startswith("schedtime:"):
                parts = data[len("schedtime:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        scheds = bot.get("schedules", []) or []
                        idx = int(parts[1])
                        if 0 <= idx < len(scheds):
                            sched = scheds[idx]
                            sess["mode"] = "sched_time"
                            sess["bot_id"] = bot["id"]
                            sess["sched_idx"] = idx
                            await query.message.edit_text(
                                f"⏰ **Schedule time badlo**\n\n"
                                f"Abhi ka time: "
                                f"`{sched.get('time', '?')}` (IST)\n"
                                f"Message: "
                                f"{(sched.get('text') or '')[:120]}\n\n"
                                "Naya time bhejo — HH:MM format me "
                                "(jaise 09:30). Message, repeat aur "
                                "pause state waise hi rahenge.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                            return
                await show_screen(query, store, sess)
                return
            # -- v1.1.39: schedule start date -----------------------
            if data.startswith("scheddate:"):
                parts = data[len("scheddate:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        scheds = bot.get("schedules", []) or []
                        idx = int(parts[1])
                        if 0 <= idx < len(scheds):
                            sched = scheds[idx]
                            sess["mode"] = "sched_date"
                            sess["bot_id"] = bot["id"]
                            sess["sched_idx"] = idx
                            current = schedule_start_date_text(sched)
                            await query.message.edit_text(
                                f"📅 **Schedule shuru tareekh**\n\n"
                                f"Abhi ki tareekh: "
                                f"{current or 'koi nahi (aaj se chalega)'}\n"
                                f"Message: "
                                f"{(sched.get('text') or '')[:120]}\n\n"
                                "Nayi tareekh bhejo — YYYY-MM-DD format "
                                "me (jaise 2026-12-15). Us din se pehle "
                                "schedule nahi bhejega; 'clear' likho "
                                "to tareekh hat jayegi. Message, time, "
                                "repeat aur pause state waise hi rahenge.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                            return
                await show_screen(query, store, sess)
                return
            # -- v1.1.40: schedule end date -------------------------
            if data.startswith("schedend:"):
                parts = data[len("schedend:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        scheds = bot.get("schedules", []) or []
                        idx = int(parts[1])
                        if 0 <= idx < len(scheds):
                            sched = scheds[idx]
                            sess["mode"] = "sched_end"
                            sess["bot_id"] = bot["id"]
                            sess["sched_idx"] = idx
                            current = schedule_end_date_text(sched)
                            await query.message.edit_text(
                                f"📅 **Schedule aakhiri tareekh**\n\n"
                                f"Abhi ki tareekh: "
                                f"{current or 'koi nahi (jab tak chalega)'}\n"
                                f"Message: "
                                f"{(sched.get('text') or '')[:120]}\n\n"
                                "Nayi tareekh bhejo — YYYY-MM-DD format "
                                "me (jaise 2026-12-20). Us din ke baad "
                                "schedule nahi bhejega; 'clear' likho "
                                "to tareekh hat jayegi. Message, time, "
                                "repeat aur pause state waise hi rahenge.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                            return
                await show_screen(query, store, sess)
                return
            # -- v1.1.24: "Abhi bhejo" — send one schedule now -----
            if data.startswith("schednow:"):
                parts = data[len("schednow:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        scheds = bot.get("schedules", []) or []
                        idx = int(parts[1])
                        if 0 <= idx < len(scheds):
                            sched = scheds[idx]
                            # (v1.1.31) The preview shows the
                            # schedule's target + recipient count —
                            # the same recipients "Abhi bhejo"
                            # sends to (schedule_recipients).
                            recipients = schedule_recipients(bot, sched)
                            n = len(recipients)
                            # (v1.1.37) The owner target previews as
                            # "Sirf owner (1)" — one recipient, the
                            # owner, never a user/group count.
                            if sched.get("target") == "owner":
                                dest = "Sirf owner (1)"
                            else:
                                unit = ("groups"
                                        if sched.get("target") == "groups"
                                        else "users")
                                dest = f"{n} {unit}"
                            paused = (sched.get("enabled", True)
                                      is False)
                            note = ("\n⚠️ Ye schedule paused hai — "
                                    "phir bhi abhi bheja ja sakta "
                                    "hai." if paused else "")
                            await query.message.edit_text(
                                f"📤 **Abhi bhejo — "
                                f"{sched.get('time', '?')}**\n\n"
                                f"{(sched.get('text') or '')[:300]}"
                                f"\n\n{dest} ko jayega "
                                f"(Target: "
                                f"{schedule_target_label(sched)})."
                                f"{note}\n"
                                "Next due time nahi badlega.\n\n"
                                "Bhejun?",
                                reply_markup=InlineKeyboardMarkup([
                                    [_btn("✅ Haan, abhi bhejo",
                                          f"schednowsend:{bot['id']}:"
                                          f"{idx}")],
                                    [_btn("❌ Cancel",
                                          f"schednowcancel:{bot['id']}")],
                                ]),
                            )
                return
            if data.startswith("schednowsend:"):
                parts = data[len("schednowsend:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        client = CHILD_CLIENTS.get(bot["id"])
                        ok, _sent, info = await send_schedule_now(
                            client, store, bot, int(parts[1]))
                        await query.message.edit_text(
                            (f"📤 {info}" if ok else f"❌ {info}"),
                            reply_markup=InlineKeyboardMarkup([
                                [_btn("⬅️ Schedules",
                                      f"sched:{bot['id']}")],
                            ]),
                        )
                return
            if data.startswith("schednowcancel:"):
                # Back to the Schedules screen (nav top is already
                # "schedules" — the preview only edited the text).
                await show_screen(query, store, sess)
                return
            if data.startswith("busers:"):
                nav.push("botusers", bot_id=data[len("busers:"):])
                await show_screen(query, store, sess)
                return
            # -- v1.1.42: per-bot user search ----------------------
            if data.startswith("busearch:"):
                bot_id = data[len("busearch:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "user_search"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    f"🔍 **{bot['name']} — User dhoondo**\n\n"
                    "Naam (ya naam ka hissa) ya user id bhejo — "
                    "jaise `Rahul` ya `123456789`.\n\n"
                    "Pehle 10 matches dikhenge — tap karke user "
                    "detail kholo.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            # -- v1.1.28: per-bot groups list ----------------------
            if data.startswith("bgroups:"):
                nav.push("botgroups", bot_id=data[len("bgroups:"):])
                await show_screen(query, store, sess)
                return
            # -- v1.1.33: per-bot feedbacks list -------------------
            if data.startswith("bfeedback:"):
                nav.push("botfeedbacks",
                         bot_id=data[len("bfeedback:"):])
                await show_screen(query, store, sess)
                return
            # -- v1.1.47: per-bot group notes list -----------------
            if data.startswith("gnotes:"):
                nav.push("botnotes",
                         bot_id=data[len("gnotes:"):])
                await show_screen(query, store, sess)
                return
            # -- v1.1.13: per-bot users export (text file) -----------
            if data.startswith("buserexp:"):
                bot_id = data[len("buserexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                users = bot.get("users", []) or []
                if not users:
                    await query.message.edit_text(
                        "Abhi koi user nahi hai 🙂",
                        reply_markup=bot_users_kb(bot),
                    )
                    return
                body = bot_users_export_text(bot)
                filename = f"{bot.get('name')}-users.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Users** "
                            f"({len(users)} users)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"users export bheja ({len(users)} users)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=bot_users_kb(bot),
                    )
                return
            # -- v1.1.48: per-bot groups export (text file) ---------
            if data.startswith("bgrpexp:"):
                bot_id = data[len("bgrpexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                groups = bot_group_ids(bot)
                if not groups:
                    await query.message.edit_text(
                        "Abhi koi group nahi hai 🙂",
                        reply_markup=bot_groups_kb(bot),
                    )
                    return
                body = bot_groups_export_text(bot)
                filename = f"{bot.get('name')}-groups.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Groups** "
                            f"({len(groups)} groups)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"groups export bheja ({len(groups)} groups)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=bot_groups_kb(bot),
                    )
                return
            # -- v1.1.36: per-bot settings export (text file) ------
            if data.startswith("setexp:"):
                bot_id = data[len("setexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                # Never an error when the bot is mostly defaults —
                # the file goes out with the defaults listed (same
                # "always send" rule as the stats export, v1.1.14).
                body = build_settings_export_text(bot)
                filename = f"{bot.get('name')}-settings.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=f"📤 **{bot.get('name')} — Settings**",
                    )
                    log_event(store, bot["id"], "settings export bheja")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=manage_kb(bot),
                    )
                return
            # -- v1.1.39: export ONLY this bot as a JSON file -------
            if data.startswith("botexp:"):
                bot_id = data[len("botexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                # The file holds ONLY this bot, in the exact shape
                # /import accepts (bots dict + users dict) — no
                # import change was needed. Always sent, even for
                # a fresh bot with no users yet.
                raw = export_single_bot_bytes(store, bot)
                filename = f"{bot.get('name')}-bot.json"
                try:
                    await query.message.reply_document(
                        io.BytesIO(raw),
                        file_name=filename,
                        caption=export_single_bot_caption(
                            bot, len(raw)),
                    )
                    log_event(store, bot["id"], "bot export bheja")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=manage_kb(bot),
                    )
                return
            # -- v1.1.51: export ONLY this bot's DATA as JSON -----
            if data.startswith("bdataexp:"):
                bot_id = data[len("bdataexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                # Data only — built from an allowlist, so no token
                # and no AI key can ever be in the file. Always
                # sent, even for a fresh bot with no users yet.
                raw = export_bot_data_bytes(bot)
                filename = f"{bot.get('name')}-data.json"
                try:
                    await query.message.reply_document(
                        io.BytesIO(raw),
                        file_name=filename,
                        caption=export_bot_data_caption(
                            bot, len(raw)),
                    )
                    log_event(store, bot["id"], "bot data export bheja")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=manage_kb(bot),
                    )
                return
            # -- v1.1.14: per-bot stats export (text file) -----------
            if data.startswith("bstatsexp:"):
                bot_id = data[len("bstatsexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                # Never an error when nothing happened yet — the file
                # goes out with zeros (no "no users" early return).
                body = build_stats_export_text(bot)
                filename = f"{bot.get('name')}-stats.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=f"📊 **{bot.get('name')} — Stats**",
                    )
                    log_event(store, bot["id"], "stats export bheja")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=bstats_kb(bot),
                    )
                return
            # -- v1.1.32: per-bot keywords export (text file) --------
            if data.startswith("kwexp:"):
                bot_id = data[len("kwexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                kws = bot.get("keywords", {}) or {}
                if not kws:
                    await query.message.edit_text(
                        "Pehle se koi keyword nahi hai 🙂",
                        reply_markup=keywords_kb(bot),
                    )
                    return
                body = build_keywords_export_text(bot)
                filename = f"{bot.get('name')}-keywords.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Keywords** "
                            f"({len(kws)} keywords)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"keywords export bheja ({len(kws)} keywords)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=keywords_kb(bot),
                    )
                return
            # -- v1.1.43: per-bot schedules export (text file) -----
            if data.startswith("schedexp:"):
                bot_id = data[len("schedexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                scheds = bot.get("schedules", []) or []
                if not scheds:
                    await query.message.edit_text(
                        "Abhi koi schedule nahi hai 🙂",
                        reply_markup=schedules_kb(bot),
                    )
                    return
                body = build_schedules_export_text(bot)
                filename = f"{bot.get('name')}-schedules.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Schedules** "
                            f"({len(scheds)} schedules)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"schedules export bheja "
                              f"({len(scheds)} schedules)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=schedules_kb(bot),
                    )
                return
            # -- v1.1.32: per-bot custom-commands export (text file) -
            if data.startswith("cmdexp:"):
                bot_id = data[len("cmdexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                cmds = bot.get("custom_commands", {}) or {}
                if not cmds:
                    await query.message.edit_text(
                        "Abhi koi custom command nahi hai 🙂",
                        reply_markup=customcmds_kb(bot),
                    )
                    return
                body = build_custom_commands_export_text(bot)
                filename = f"{bot.get('name')}-commands.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Custom commands** "
                            f"({len(cmds)} commands)"
                        ),
                    )
                    log_event(store, bot["id"],
                              "custom commands export bheja "
                              f"({len(cmds)} commands)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=customcmds_kb(bot),
                    )
                return
            # -- v1.1.35: per-bot banned-words export (text file) ---
            if data.startswith("banexp:"):
                bot_id = data[len("banexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                words = bot.get("banned_words", []) or []
                if not words:
                    await query.message.edit_text(
                        "Abhi koi banned word nahi hai 🙂",
                        reply_markup=banned_kb(bot),
                    )
                    return
                body = build_banned_words_export_text(bot)
                filename = f"{bot.get('name')}-banned-words.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Banned words** "
                            f"({len(words)} words)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"banned words export bheja ({len(words)} words)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=banned_kb(bot),
                    )
                return
            # -- v1.1.35: per-bot feedbacks export (text file) ------
            # NOTE on the brief: the briefed per-bot users export
            # already existed (v1.1.13, "📤 Users export karo" /
            # buserexp: → {name}-users.txt, "name — id" per line,
            # cap MAX_BOT_USERS), so it was NOT rebuilt; this
            # feedbacks export replaces it (same export family).
            if data.startswith("fbexp:"):
                bot_id = data[len("fbexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                entries = [fb for fb in (bot.get("feedbacks") or [])
                           if isinstance(fb, dict)]
                if not entries:
                    await query.message.edit_text(
                        "Abhi koi feedback nahi hai 🙂",
                        reply_markup=bot_feedbacks_kb(bot),
                    )
                    return
                body = build_feedbacks_export_text(bot)
                filename = f"{bot.get('name')}-feedbacks.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Feedbacks** "
                            f"({len(entries)} feedbacks)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"feedbacks export bheja ({len(entries)} feedbacks)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=bot_feedbacks_kb(bot),
                    )
                return
            # -- v1.1.47: per-bot group notes export (text file) ----
            if data.startswith("notesexp:"):
                bot_id = data[len("notesexp:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                notes = bot.get("notes", {}) or {}
                if not isinstance(notes, dict) or not notes:
                    await query.message.edit_text(
                        "Abhi koi note nahi hai 🙂",
                        reply_markup=group_notes_kb(bot),
                    )
                    return
                body = build_notes_export_text(bot)
                filename = f"{bot.get('name')}-notes.txt"
                try:
                    await query.message.reply_document(
                        io.BytesIO(body.encode("utf-8")),
                        file_name=filename,
                        caption=(
                            f"📤 **{bot.get('name')} — Group notes** "
                            f"({len(notes)} notes)"
                        ),
                    )
                    log_event(store, bot["id"],
                              f"notes export bheja ({len(notes)} notes)")
                except Exception as exc:
                    await query.message.edit_text(
                        f"❌ Export nahi ho paya — {exc}",
                        reply_markup=group_notes_kb(bot),
                    )
                return
            # -- v1.1.37: clear the whole feedback inbox (confirm screen)
            if data.startswith("fbclear:"):
                bot_id = data[len("fbclear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    nav.push("clearfb_confirm", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("fbclear_yes:"):
                bot_id = data[len("fbclear_yes:"):]
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id:
                    n = clear_bot_feedbacks(store, bot)
                    info = (f"🧹 {n} feedbacks saaf kar diye 🙂"
                            if n else
                            "Pehle se koi feedback nahi hai 🙂")
                    log_event(store, bot["id"],
                              f"feedbacks saaf kiye ({n})")
                # Back to the feedbacks screen (pop past the confirm
                # screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "botfeedbacks":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{bot_feedbacks_text(bot)}"
                        if info else bot_feedbacks_text(bot),
                        reply_markup=bot_feedbacks_kb(bot),
                    )
                return
            # -- v1.1.40: clear ALL tracked groups (Confirm step) --
            if data.startswith("grpclear:"):
                bot_id = data[len("grpclear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    nav.push("cleargrp_confirm", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("grpclear_yes:"):
                bot_id = data[len("grpclear_yes:"):]
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id:
                    n = clear_bot_groups(store, bot)
                    info = (f"🧹 {n} groups saaf kar diye 🙂"
                            if n else
                            "Pehle se koi group nahi hai 🙂")
                    log_event(store, bot["id"],
                              f"groups saaf kiye ({n})")
                # Back to the groups screen (pop past the confirm
                # screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "botgroups":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{bot_groups_text(bot)}"
                        if info else bot_groups_text(bot),
                        reply_markup=bot_groups_kb(bot),
                    )
                return
            # -- v1.1.41: remove ONE tracked group (Confirm step) --
            if data.startswith("grpdel:"):
                parts = data[len("grpdel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        nav.push("delgrp_confirm", bot_id=parts[0],
                                 group_id=int(parts[1]))
                        await show_screen(query, store, sess)
                return
            if data.startswith("grpdel_yes:"):
                parts = data[len("grpdel_yes:"):].rsplit(":", 1)
                bot_id = parts[0] if parts else ""
                gid = None
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    gid = int(parts[1])
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id and gid is not None:
                    if remove_bot_group(store, bot, gid):
                        info = "Group hata diya 🙂"
                        log_event(store, bot["id"],
                                  f"group hataya ({gid})")
                    else:
                        info = "Group list me nahi hai 🙂"
                # Back to the groups screen (pop past the confirm
                # screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "botgroups":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{bot_groups_text(bot)}"
                        if info else bot_groups_text(bot),
                        reply_markup=bot_groups_kb(bot),
                    )
                return
            # -- v1.1.10: per-bot user block/unblock -----------------
            if data.startswith("buser:"):
                parts = data[len("buser:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        nav.push("botuser", bot_id=parts[0],
                                 user_id=int(parts[1]))
                        await show_screen(query, store, sess)
                return
            if data.startswith("buserblock:"):
                parts = data[len("buserblock:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    # v1.1.44: Block/Unblock now asks first — the
                    # toggle itself runs on buserblock_yes: below.
                    if bot and bot["owner_id"] == user_id \
                            and uid != bot.get("owner_id"):
                        nav.push("botuserblock_confirm", bot_id=parts[0],
                                 user_id=uid)
                        await show_screen(query, store, sess)
                return
            if data.startswith("buserblock_yes:"):
                parts = data[len("buserblock_yes:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    if bot and bot["owner_id"] == user_id:
                        blocked = is_bot_user_blocked(bot, uid)
                        if set_bot_user_blocked(store, bot, uid,
                                                not blocked):
                            log_event(
                                store, bot["id"],
                                "user "
                                + ("block" if not blocked else "unblock")
                                + f": {uid}")
                    # Back to the screen the confirm came from
                    # (user detail or Blocked users list).
                    nav.back()
                    await show_screen(query, store, sess)
                return
            # -- v1.1.44: blocked-users list + unblock from it -----
            if data.startswith("bblocked:"):
                bot_id = data[len("bblocked:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    nav.push("botblocked", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("bublock:"):
                parts = data[len("bublock:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    # Only a currently-blocked user gets the confirm
                    # (a tap after an unblock elsewhere does nothing).
                    if bot and bot["owner_id"] == user_id \
                            and uid != bot.get("owner_id") \
                            and is_bot_user_blocked(bot, uid):
                        nav.push("botuserblock_confirm", bot_id=parts[0],
                                 user_id=uid)
                        await show_screen(query, store, sess)
                return
            # -- v1.1.16: per-bot remove user (confirm screen) -----
            if data.startswith("buserdel:"):
                parts = data[len("buserdel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    if bot and bot["owner_id"] == user_id \
                            and uid != bot.get("owner_id"):
                        nav.push("botuserdel_confirm", bot_id=parts[0],
                                 user_id=uid)
                        await show_screen(query, store, sess)
                return
            if data.startswith("buserdel_yes:"):
                parts = data[len("buserdel_yes:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    info = ""
                    if bot and bot["owner_id"] == user_id:
                        ok, info = remove_bot_user(store, bot, uid)
                        if ok:
                            log_event(store, bot["id"],
                                      f"user hatao: {uid}")
                    # Back to the user list (pop past the confirm +
                    # user screens), with a confirmation line on top.
                    while len(nav.stack) > 1 \
                            and nav.current()[0] != "botusers":
                        nav.back()
                    bot = store.get_bot(parts[0])
                    if bot:
                        await query.message.edit_text(
                            f"{info}\n\n{bot_users_text(bot)}"
                            if info else bot_users_text(bot),
                            reply_markup=bot_users_kb(bot),
                        )
                return
            # -- v1.1.19: clear the whole user list (confirm screen)
            if data.startswith("bclearusers:"):
                bot_id = data[len("bclearusers:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    nav.push("clearusers_confirm", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("bclearusers_yes:"):
                bot_id = data[len("bclearusers_yes:"):]
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id:
                    n = clear_bot_users(store, bot)
                    info = f"🧹 {n} users saaf kar diye ✅"
                    log_event(store, bot["id"],
                              f"users saaf kiye ({n})")
                # Back to the user list (pop past the confirm
                # screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "botusers":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{bot_users_text(bot)}"
                        if info else bot_users_text(bot),
                        reply_markup=bot_users_kb(bot),
                    )
                return
            # -- v1.1.11: DM one user from the child bot ------------
            # -- v1.1.43: owner note for one user ------------------
            if data.startswith("bunote:"):
                parts = data[len("bunote:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    if bot and bot["owner_id"] == user_id:
                        if uid == bot.get("owner_id"):
                            await query.message.edit_text(
                                "Owner ke liye note nahi likh sakte 🙂",
                                reply_markup=botuser_kb(bot, uid),
                            )
                            return
                        name = "—"
                        for u in bot.get("users", []) or []:
                            if isinstance(u, dict) and u.get("id") == uid:
                                name = (u.get("name") or "—").strip() or "—"
                                break
                        sess["mode"] = "user_note"
                        sess["bot_id"] = bot["id"]
                        sess["bunote_uid"] = uid
                        await query.message.edit_text(
                            f"📝 **{name}** (`{uid}`) ke liye note "
                            f"likho\n\n"
                            f"Bot: {bot.get('name')}\n\n"
                            f"Note likho (max {MAX_USER_NOTE_LEN} "
                            "chars). Note sirf tumhe dikhega — user "
                            "ko nahi.",
                            reply_markup=InlineKeyboardMarkup(
                                [[_back_btn()]]),
                        )
                return
            if data.startswith("bunotedel:"):
                parts = data[len("bunotedel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    if bot and bot["owner_id"] == user_id:
                        ok, info = clear_bot_user_note(store, bot, uid)
                        if ok:
                            log_event(store, bot["id"],
                                      f"user note hataya: {uid}")
                        await show_screen(query, store, sess)
                return
            if data.startswith("busermsg:"):
                parts = data[len("busermsg:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                    bot = store.get_bot(parts[0])
                    uid = int(parts[1])
                    if bot and bot["owner_id"] == user_id:
                        if uid == bot.get("owner_id"):
                            await query.message.edit_text(
                                "Owner ko is tarah message nahi bhej "
                                "sakte 🙂",
                                reply_markup=botuser_kb(bot, uid),
                            )
                            return
                        if is_bot_user_blocked(bot, uid):
                            await query.message.edit_text(
                                "🚫 Ye user blocked hai — pehle unblock "
                                "karo, phir message bhejo.",
                                reply_markup=botuser_kb(bot, uid),
                            )
                            return
                        name = "—"
                        for u in bot.get("users", []) or []:
                            if isinstance(u, dict) and u.get("id") == uid:
                                name = (u.get("name") or "—").strip() or "—"
                                break
                        sess["mode"] = "busermsg"
                        sess["bot_id"] = bot["id"]
                        sess["busermsg_uid"] = uid
                        await query.message.edit_text(
                            f"✉️ **{name}** (`{uid}`) ko message bhejo\n\n"
                            f"Bot: {bot.get('name')}\n\n"
                            f"Message likho (max {MAX_USER_MESSAGE_LEN} "
                            "chars). Ye is bot se user ko DM jayega.",
                            reply_markup=InlineKeyboardMarkup(
                                [[_back_btn()]]),
                        )
                return
            if data == "busermsg_send":
                body = (sess.get("pending_busermsg") or "").strip()
                bot_id = sess.get("bot_id")
                uid = sess.get("busermsg_uid")
                bot = store.get_bot(bot_id) if bot_id else None
                if not body or not bot or uid is None:
                    await query.message.edit_text(
                        "Message nahi mila — dobara try karo.",
                        reply_markup=main_menu_kb(user_id),
                    )
                    return
                if bot["owner_id"] != user_id:
                    return
                client = CHILD_CLIENTS.get(bot["id"])
                ok, err = await maybe_send_user_message(
                    client, bot, uid, body)
                sess["pending_busermsg"] = None
                sess["busermsg_uid"] = None
                sess["mode"] = "idle"
                sess["bot_id"] = None
                if ok:
                    log_event(store, bot["id"],
                              f"user ko DM bheja: {uid}")
                    await query.message.edit_text(
                        f"✅ Message bhej diya — `{uid}` ko.",
                        reply_markup=manage_kb(bot),
                    )
                else:
                    await query.message.edit_text(
                        f"❌ Message nahi bheja ja saka — {err}",
                        reply_markup=manage_kb(bot),
                    )
                return
            if data == "busermsg_cancel":
                sess["pending_busermsg"] = None
                sess["busermsg_uid"] = None
                sess["mode"] = "idle"
                await show_screen(query, store, sess)
                return
            # -- v1.1.36: reply to one feedback ----------------------
            if data.startswith("fbans:"):
                parts = data[len("fbans:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    idx = int(parts[1])
                    if bot and bot["owner_id"] == user_id:
                        entries = [fb for fb in
                                   (bot.get("feedbacks") or [])
                                   if isinstance(fb, dict)]
                        if 0 <= idx < len(entries):
                            fb = entries[idx]
                            uid = fb.get("user")
                            name = ((fb.get("name") or "—").strip()
                                    or "—")
                            if uid == bot.get("owner_id"):
                                await query.message.edit_text(
                                    "Owner ko is tarah message nahi "
                                    "bhej sakte 🙂",
                                    reply_markup=bot_feedbacks_kb(bot),
                                )
                                return
                            if isinstance(uid, int) and \
                                    is_bot_user_blocked(bot, uid):
                                await query.message.edit_text(
                                    "🚫 Ye user blocked hai — pehle "
                                    "unblock karo, phir jawab do.",
                                    reply_markup=bot_feedbacks_kb(bot),
                                )
                                return
                            sess["mode"] = "fbans"
                            sess["bot_id"] = bot["id"]
                            sess["fbans_bot_id"] = bot["id"]
                            sess["fbans_idx"] = idx
                            await query.message.edit_text(
                                f"💬 **{name}** (`{uid}`) ko jawab do\n\n"
                                f"Feedback: "
                                f"{(fb.get('text') or '').strip()[:200]}\n\n"
                                f"Jawab likho (max "
                                f"{MAX_USER_MESSAGE_LEN} chars). Ye is "
                                f"bot se user ko DM jayega.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                return
            if data == "fbans_send":
                body = (sess.get("pending_fbans") or "").strip()
                bot_id = sess.get("fbans_bot_id")
                idx = sess.get("fbans_idx")
                bot = store.get_bot(bot_id) if bot_id else None
                entries = ([fb for fb in (bot.get("feedbacks") or [])
                            if isinstance(fb, dict)]
                           if bot else [])
                if not body or not bot or idx is None or \
                        not (0 <= idx < len(entries)):
                    await query.message.edit_text(
                        "Jawab nahi mila — dobara try karo.",
                        reply_markup=main_menu_kb(user_id),
                    )
                    return
                if bot["owner_id"] != user_id:
                    return
                fb = entries[idx]
                uid = fb.get("user")
                name = ((fb.get("name") or "—").strip() or "—")
                client = CHILD_CLIENTS.get(bot["id"])
                ok, err = await maybe_send_user_message(
                    client, bot, uid, body)
                sess["pending_fbans"] = None
                sess["fbans_bot_id"] = None
                sess["fbans_idx"] = None
                sess["mode"] = "idle"
                sess["bot_id"] = None
                if ok:
                    log_event(store, bot["id"],
                              f"feedback ka jawab bheja: {uid}")
                    await query.message.edit_text(
                        f"✅ Jawab bhej diya — {name} ko.",
                        reply_markup=bot_feedbacks_kb(bot),
                    )
                else:
                    await query.message.edit_text(
                        f"❌ Jawab nahi bheja ja saka — {err}",
                        reply_markup=bot_feedbacks_kb(bot),
                    )
                return
            if data == "fbans_cancel":
                sess["pending_fbans"] = None
                sess["fbans_bot_id"] = None
                sess["fbans_idx"] = None
                sess["mode"] = "idle"
                await show_screen(query, store, sess)
                return
            # -- v1.1.8: custom commands / fallback / cooldown / about --
            if data.startswith("cmds:"):
                nav.push("customcmds", bot_id=data[len("cmds:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("cmdadd:"):
                bot_id = data[len("cmdadd:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "cmd_add"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    "📝 **Custom command add karo**\n\n"
                    "Is format me bhejo:\n"
                    "`/command | reply`\n\n"
                    f"Jaise: `/price | Hamare plans /help me dekho 🙂`\n"
                    f"Command '/' se shuru ho, 2–32 chars, sirf chhote "
                    f"akshar/digits/underscore. Max "
                    f"{MAX_CUSTOM_COMMANDS_PER_BOT} commands per bot, "
                    f"reply ≤ {MAX_CUSTOM_COMMAND_REPLY_LEN} chars.\n"
                    "/start, /help, /about, /stats aur /broadcast "
                    "reserved hain.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("cmddel:"):
                parts = data[len("cmddel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        names = sorted(
                            (bot.get("custom_commands") or {}).keys())
                        idx = int(parts[1])
                        if 0 <= idx < len(names):
                            delete_bot_custom_command(store, bot, names[idx])
                            log_event(store, bot["id"],
                                      f"custom command delete: {names[idx]}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.34: clear all custom commands (confirm first)
            if data.startswith("cmdclear:"):
                bot_id = data[len("cmdclear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    if not (bot.get("custom_commands") or {}):
                        await query.message.edit_text(
                            "Pehle se koi custom command nahi hai 🙂",
                            reply_markup=customcmds_kb(bot),
                        )
                        return
                    nav.push("clearcmds_confirm", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("cmdclear_yes:"):
                bot_id = data[len("cmdclear_yes:"):]
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id:
                    n = clear_bot_custom_commands(store, bot)
                    if n:
                        info = (f"🧹 {n} custom commands saaf kar diye "
                                "🙂")
                        log_event(store, bot["id"],
                                  f"custom commands saaf kiye ({n})")
                    else:
                        info = "Pehle se koi custom command nahi hai 🙂"
                # Back to the Custom commands screen (pop past the
                # confirm screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "customcmds":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{customcmds_text(bot)}"
                        if info else customcmds_text(bot),
                        reply_markup=customcmds_kb(bot),
                    )
                return
            # -- v1.1.29: custom command reply edit ("Reply badlo")
            if data.startswith("cmdedit:"):
                parts = data[len("cmdedit:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        names = sorted(
                            (bot.get("custom_commands") or {}).keys())
                        idx = int(parts[1])
                        if 0 <= idx < len(names):
                            name = names[idx]
                            sess["mode"] = "cmd_edit_reply"
                            sess["bot_id"] = bot["id"]
                            sess["cmd_name"] = name
                            await query.message.edit_text(
                                f"✏️ **Command `{name}` — Reply badlo**\n\n"
                                f"Abhi ki reply:\n"
                                f"{(bot.get('custom_commands') or {}).get(name, '')}\n\n"
                                f"Nayi reply bhejo (max "
                                f"{MAX_CUSTOM_COMMAND_REPLY_LEN} chars). "
                                "Command ka naam waise hi rahega.",
                                reply_markup=InlineKeyboardMarkup(
                                    [[_back_btn()]]),
                            )
                            return
                await show_screen(query, store, sess)
                return
            if data.startswith("fallback:"):
                bot_id = data[len("fallback:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "fallback"
                sess["bot_id"] = bot_id
                current = bot_ai_fallback_text(bot)
                custom = bool((bot.get("ai_fallback") or "").strip())
                await query.message.edit_text(
                    f"💬 **{bot['name']}** — Fallback reply\n\n"
                    f"Abhi ka fallback ({'custom' if custom else 'default'}):\n"
                    f"{current}\n\n"
                    f"Naya fallback bhejo (max {MAX_AI_FALLBACK_LEN} "
                    "chars). Ye reply tab milega jab bot ki AI OFF ho "
                    "ya AI call fail ho jaye.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("↩️ Default wapas lao",
                              f"fallback_reset:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("fallback_reset:"):
                bot_id = data[len("fallback_reset:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_ai_fallback(store, bot, "")
                    log_event(store, bot["id"], "fallback reset (default)")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            if data.startswith("cooldown:"):
                nav.push("cooldown", bot_id=data[len("cooldown:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("cooldown_set:"):
                secs = data[len("cooldown_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id and secs.isdigit():
                    ok, _info = set_bot_cooldown(store, bot, int(secs))
                    if ok:
                        log_event(store, bot["id"],
                                  f"cooldown: {COOLDOWN_LABELS[int(secs)]}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.11: AI reply length picker + AI in groups -----
            if data.startswith("ailen:"):
                nav.push("ailength", bot_id=data[len("ailen:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("ailen_set:"):
                key = data[len("ailen_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_ai_length(store, bot, key)
                    if ok:
                        log_event(store, bot["id"],
                                  f"AI length: {AI_LENGTH_LABELS[key]}")
                await show_screen(query, store, sess)
                return
            if data.startswith("aigroups:"):
                bot_id = data[len("aigroups:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_ai_in_groups(store, bot,
                                     not is_ai_in_groups_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "AI in groups "
                        + ("ON" if is_ai_in_groups_enabled(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.21: favourite star + private mode toggles -----
            if data.startswith("fav:"):
                bot_id = data[len("fav:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_favourite(store, bot,
                                      not is_bot_favourite(bot))
                    log_event(
                        store, bot["id"],
                        "Favourite "
                        + ("ON" if is_bot_favourite(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("priv:"):
                bot_id = data[len("priv:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_private_mode(store, bot,
                                     not is_private_mode(bot))
                    log_event(
                        store, bot["id"],
                        "Private mode "
                        + ("ON" if is_private_mode(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.20: per-bot group anti-flood picker ------------
            if data.startswith("flood:"):
                bot_id = data[len("flood:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["bot_id"] = bot_id
                nav.push("groupflood", bot_id=bot_id)
                await show_screen(query, store, sess)
                return
            if data.startswith("flood_set:"):
                value = data[len("flood_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_group_flood(store, bot, value)
                    if ok:
                        log_event(store, bot["id"],
                                  f"Group flood: "
                                  f"{group_flood_label(bot)}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.19: AI only-when-mentioned + first-DM greeting
            if data.startswith("aimention:"):
                bot_id = data[len("aimention:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_ai_mention_only(store, bot,
                                        not is_ai_mention_only(bot))
                    log_event(
                        store, bot["id"],
                        "AI sirf mention pe "
                        + ("ON" if is_ai_mention_only(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("firstgreet:"):
                bot_id = data[len("firstgreet:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_first_greeting(store, bot,
                                       not is_first_greeting_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "First greeting "
                        + ("ON" if is_first_greeting_enabled(bot)
                           else "OFF") + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.12: per-bot quiet hours + owner note -----------
            if data.startswith("quiet:"):
                nav.push("quiet", bot_id=data[len("quiet:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("quiet_set:"):
                key = data[len("quiet_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_quiet_hours(store, bot, key)
                    if ok:
                        log_event(store, bot["id"],
                                  f"Quiet hours: "
                                  f"{QUIET_HOURS_OPTIONS[key]}")
                await show_screen(query, store, sess)
                return
            if data.startswith("note:"):
                bot_id = data[len("note:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "note"
                sess["bot_id"] = bot_id
                current = (bot.get("owner_note") or "").strip()
                await query.message.edit_text(
                    f"📝 **{bot_display_name(bot)}** — Note\n\n"
                    f"Abhi ki note: {current or '(koi note nahi)'}\n\n"
                    f"Nayi note bhejo (max {MAX_OWNER_NOTE_LEN} chars). "
                    "Ye note sirf tumhe bot detail screen pe dikhegi — "
                    "users ko kabhi nahi.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("🗑️ Note clear karo",
                              f"note_clear:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("note_clear:"):
                bot_id = data[len("note_clear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_owner_note(store, bot, "")
                    log_event(store, bot["id"], "note clear ki")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            if data.startswith("about:"):
                bot_id = data[len("about:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "about"
                sess["bot_id"] = bot_id
                current = bot_about_text(bot)
                custom = bool((bot.get("about_text") or "").strip())
                await query.message.edit_text(
                    f"ℹ️ **{bot['name']}** — About text\n\n"
                    f"Abhi ka /about ({'custom' if custom else 'default'}):\n"
                    f"{current}\n\n"
                    f"Naya about text bhejo (max {MAX_ABOUT_LEN} chars). "
                    "Ye /about pe har user ko milega.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("↩️ Default wapas lao",
                              f"about_reset:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("about_reset:"):
                bot_id = data[len("about_reset:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_about_text(store, bot, "")
                    log_event(store, bot["id"], "about reset (default)")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            # -- v1.1.10: custom /help text editor ------------------
            if data.startswith("helptext:"):
                bot_id = data[len("helptext:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "helptext"
                sess["bot_id"] = bot_id
                custom = (bot.get("help_text") or "").strip()
                current = custom if custom else help_text(bot)
                await query.message.edit_text(
                    f"📝 **{bot['name']}** — Help text\n\n"
                    f"Abhi ka /help ({'custom' if custom else 'default'}):\n"
                    f"{current}\n\n"
                    f"Naya /help text bhejo (max {MAX_HELP_LEN} chars). "
                    "Reset dabao to default wapas aa jayega.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("↩️ Default wapas lao",
                              f"helptext_reset:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("helptext_reset:"):
                bot_id = data[len("helptext_reset:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_help_text(store, bot, "")
                    log_event(store, bot["id"], "help text reset (default)")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            # -- v1.1.14: custom /rules text editor ------------------
            if data.startswith("rules:"):
                bot_id = data[len("rules:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "rules"
                sess["bot_id"] = bot_id
                current = bot_rules_text(bot)
                custom = bool((bot.get("rules_text") or "").strip())
                await query.message.edit_text(
                    f"📜 **{bot['name']}** — Rules text\n\n"
                    f"Abhi ke /rules ({'custom' if custom else 'default'}):\n"
                    f"{current}\n\n"
                    f"Naye rules bhejo (max {MAX_RULES_LEN} chars). "
                    "Ye /rules pe har user ko milenge.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("↩️ Default wapas lao",
                              f"rules_reset:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("rules_reset:"):
                bot_id = data[len("rules_reset:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_rules_text(store, bot, "")
                    log_event(store, bot["id"], "rules reset (default)")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            # -- v1.1.14: group welcome toggle + text editor ---------
            if data.startswith("gwelcome:"):
                bot_id = data[len("gwelcome:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_group_welcome_enabled(
                        store, bot, not is_group_welcome_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "Group welcome "
                        + ("ON" if is_group_welcome_enabled(bot)
                           else "OFF") + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("gwtext:"):
                bot_id = data[len("gwtext:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "gwtext"
                sess["bot_id"] = bot_id
                current = group_welcome_text(bot)
                custom = bool((bot.get("group_welcome_text") or "").strip())
                await query.message.edit_text(
                    f"👋 **{bot['name']}** — Group welcome text\n\n"
                    f"Abhi ka group welcome "
                    f"({'custom' if custom else 'default'}):\n"
                    f"{current}\n\n"
                    f"Naya group welcome bhejo "
                    f"(max {MAX_GROUP_WELCOME_LEN} chars). "
                    "{name} likho to naye member ka naam, {date} se "
                    "aaj ki date aur {time} se time (IST) aa jayega. "
                    "Ye sirf group me naye member ke join pe bhejta "
                    "hai — Group Welcome ON hona chahiye.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("↩️ Default wapas lao",
                              f"gwtext_reset:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("gwtext_reset:"):
                bot_id = data[len("gwtext_reset:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_group_welcome_text(store, bot, "")
                    log_event(store, bot["id"],
                              "group welcome reset (default)")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            # -- v1.1.44: group goodbye toggle + text editor -------
            if data.startswith("gbye:"):
                bot_id = data[len("gbye:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_group_goodbye_enabled(
                        store, bot, not is_group_goodbye_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "Group goodbye "
                        + ("ON" if is_group_goodbye_enabled(bot)
                           else "OFF") + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("gbyetext:"):
                bot_id = data[len("gbyetext:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "gbyetext"
                sess["bot_id"] = bot_id
                current = group_goodbye_text(bot)
                custom = bool((bot.get("group_goodbye_text") or "").strip())
                await query.message.edit_text(
                    f"👋 **{bot['name']}** — Group goodbye text\n\n"
                    f"Abhi ka group goodbye "
                    f"({'custom' if custom else 'default'}):\n"
                    f"{current}\n\n"
                    f"Naya group goodbye bhejo "
                    f"(max {MAX_GROUP_GOODBYE_LEN} chars). "
                    "{name} likho to jaane wale member ka naam, {date} se "
                    "aaj ki date aur {time} se time (IST) aa jayega. "
                    "Ye sirf group se member ke jaane pe bhejta "
                    "hai — Group Goodbye ON hona chahiye.",
                    reply_markup=InlineKeyboardMarkup([
                        [_btn("↩️ Default wapas lao",
                              f"gbyetext_reset:{bot['id']}")],
                        [_back_btn()],
                    ]),
                )
                return
            if data.startswith("gbyetext_reset:"):
                bot_id = data[len("gbyetext_reset:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_group_goodbye_text(store, bot, "")
                    log_event(store, bot["id"],
                              "group goodbye reset (default)")
                sess["mode"] = "idle"
                sess["bot_id"] = None
                await show_screen(query, store, sess)
                return
            # -- v1.1.10: per-bot restart ---------------------------
            if data.startswith("restart:"):
                nav.push("restart_confirm",
                         bot_id=data[len("restart:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("restart_yes:"):
                bot_id = data[len("restart_yes:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    ok, info = await restart_child_bot(store, bot)
                    await query.message.edit_text(
                        f"{'✅ ' if ok else '❌ '}{info}",
                        reply_markup=manage_kb(bot),
                    )
                else:
                    await show_screen(query, store, sess)
                return
            # -- v1.1.26: sync this bot's Telegram commands menu --
            if data.startswith("syncmenu:"):
                bot_id = data[len("syncmenu:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    client = CHILD_CLIENTS.get(bot["id"])
                    ok, info = await sync_child_commands_menu(
                        client, store, bot)
                    await query.message.edit_text(
                        f"{'✅ ' if ok else '❌ '}{info}",
                        reply_markup=manage_kb(bot),
                    )
                else:
                    await show_screen(query, store, sess)
                return
            if data == "panel_bots_overview":
                nav.push("panel_bots_overview")
                await show_screen(query, store, sess)
                return
            if data == "panel_health":
                nav.push("panel_health")
                await show_screen(query, store, sess)
                return
            if data == "panel_schedules":
                nav.push("panel_schedules")
                await show_screen(query, store, sess)
                return
            if data == "panel_reminders":
                # (v1.1.49) The v1.1.47 "Saare reminders" button had
                # NO dispatch branch — tapping it fell through the
                # whole callback chain and did nothing. Same
                # one-line push as every other panel screen.
                nav.push("panel_reminders")
                await show_screen(query, store, sess)
                return
            if data == "panel_broadcasts":
                # (v1.1.49) "Saare broadcasts" — same push pattern
                # as panel_reminders above (with its dispatch, so
                # this button actually opens the screen).
                nav.push("panel_broadcasts")
                await show_screen(query, store, sess)
                return
            if data == "panel_sched_bc":
                # (v1.1.55) "Saare scheduled broadcasts" — same
                # push pattern as panel_broadcasts above (with
                # its dispatch, so this button actually opens
                # the screen).
                nav.push("panel_sched_bc")
                await show_screen(query, store, sess)
                return
            if data == "panel_notes":
                # (v1.1.50) "Saare notes" — same push pattern as
                # panel_broadcasts above (with its dispatch, so
                # this button actually opens the screen).
                nav.push("panel_notes")
                await show_screen(query, store, sess)
                return
            if data == "panel_groups":
                nav.push("panel_groups")
                await show_screen(query, store, sess)
                return
            if data == "panel_all_users":
                nav.push("panel_all_users")
                await show_screen(query, store, sess)
                return
            if data == "panel_keywords":
                nav.push("panel_keywords")
                await show_screen(query, store, sess)
                return
            if data == "panel_customcmds":
                nav.push("panel_customcmds")
                await show_screen(query, store, sess)
                return
            if data == "panel_bannedwords":
                nav.push("panel_bannedwords")
                await show_screen(query, store, sess)
                return
            if data == "panel_aikeys":
                nav.push("panel_aikeys")
                await show_screen(query, store, sess)
                return
            if data == "panel_aimodels":
                nav.push("panel_aimodels")
                await show_screen(query, store, sess)
                return
            if data == "panel_bcast_history":
                nav.push("panel_bcast_history")
                await show_screen(query, store, sess)
                return
            if data == "panel_usage":
                nav.push("panel_usage")
                await show_screen(query, store, sess)
                return
            if data == "panel_storage":
                nav.push("panel_storage")
                await show_screen(query, store, sess)
                return
            if data == "panel_topbots":
                nav.push("panel_topbots")
                await show_screen(query, store, sess)
                return
            if data == "panel_feedbacks":
                nav.push("panel_feedbacks")
                await show_screen(query, store, sess)
                return
            if data == "panel_activity":
                nav.push("panel_activity")
                await show_screen(query, store, sess)
                return
            if data == "panel_ai_errors":
                nav.push("panel_ai_errors")
                await show_screen(query, store, sess)
                return
            if data == "panel_restart_all":
                # v1.1.15: restart every ON child bot, OFF bots
                # untouched, stats/users/settings never reset.
                restarted, failed = await restart_all_child_bots(store)
                if restarted == 0 and failed == 0:
                    text = ("🔄 **Restart all bots**\n\n"
                            "Koi bot ON nahi hai — restart karne ko "
                            "kuch nahi 🙂")
                else:
                    text = (f"🔄 **Restart all bots**\n\n"
                            f"{restarted} bots restarted, "
                            f"{failed} failed.")
                log_master_event(
                    store,
                    f"restart all: {restarted} restarted, "
                    f"{failed} failed")
                await query.message.edit_text(
                    text, reply_markup=panel_kb())
                return
            if data in ("panel_all_on", "panel_all_off"):
                # v1.1.27: turn every child bot ON or OFF at once.
                # Only bots in the other state change; already-ON
                # bots are never restarted. Single tap, result
                # message — same style as "Restart all bots".
                turn_on = data == "panel_all_on"
                changed, failed = await set_all_child_bots(
                    store, turn_on)
                if changed == 0 and failed == 0:
                    text = (
                        "🟢 **Sab bots On**\n\nkoi bot Off nahi tha 🙂"
                        if turn_on else
                        "🔴 **Sab bots Off**\n\nkoi bot On nahi tha 🙂")
                else:
                    verb = "On kar diye" if turn_on else "Off kar diye"
                    text = (
                        f"{'🟢' if turn_on else '🔴'} "
                        f"**Sab bots {'On' if turn_on else 'Off'}**\n\n"
                        f"{changed} bots {verb} ✅")
                    if failed:
                        text += f" ({failed} failed)"
                log_master_event(
                    store,
                    f"{'all on' if turn_on else 'all off'}: "
                    f"{changed} changed, {failed} failed")
                await query.message.edit_text(
                    text, reply_markup=panel_kb())
                return
            # -- v1.1.53: My Bots bulk On/Off -----------------------
            if data in ("mybots_all_on", "mybots_all_off"):
                # Only THIS user's bots change (set_user_child_bots
                # filters by owner_id); already-in-state bots are
                # never restarted. Same result style as the Owner
                # Panel "Sab bots On/Off" above — and turning bots
                # ON creates no new bot, so the max-3-bots rule
                # can never be broken by this.
                if not store.user_bots(user_id):
                    await show_screen(query, store, sess)
                    return
                turn_on = data == "mybots_all_on"
                changed, failed = await set_user_child_bots(
                    store, user_id, turn_on)
                if changed == 0 and failed == 0:
                    text = (
                        "🟢 **Saare bots ON**\n\nkoi bot Off nahi tha 🙂"
                        if turn_on else
                        "🔴 **Saare bots OFF**\n\nkoi bot On nahi tha 🙂")
                else:
                    verb = "On kar diye" if turn_on else "Off kar diye"
                    text = (
                        f"{'🟢' if turn_on else '🔴'} "
                        f"**Saare bots {'ON' if turn_on else 'OFF'}**\n\n"
                        f"{changed} bots {verb} ✅")
                    if failed:
                        text += f" ({failed} failed)"
                log_master_event(
                    store,
                    f"my bots {'all on' if turn_on else 'all off'}: "
                    f"{changed} changed, {failed} failed")
                await query.message.edit_text(
                    text, reply_markup=mybots_kb(
                        store.user_bots(user_id)))
                return
            # -- v1.1.7: per-bot AI toggle / language / rename / broadcast
            if data.startswith("aitoggle:"):
                bot_id = data[len("aitoggle:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_ai_enabled(store, bot,
                                       not is_bot_ai_enabled(bot))
                    log_event(
                        store, bot["id"],
                        "AI " + ("ON" if is_bot_ai_enabled(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.39: per-bot AI short-replies toggle ------------
            if data.startswith("aishort:"):
                bot_id = data[len("aishort:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_bot_ai_short(store, bot, not is_ai_short(bot))
                    log_event(
                        store, bot["id"],
                        "Chhote jawab "
                        + ("ON" if is_ai_short(bot) else "OFF") + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.41: per-bot daily report toggle ---------------
            if data.startswith("dailyrep:"):
                bot_id = data[len("dailyrep:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_daily_report(store, bot, not is_daily_report(bot))
                    log_event(
                        store, bot["id"],
                        "Rozana report "
                        + ("ON" if is_daily_report(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.52: per-bot daily summary toggle -------------
            if data.startswith("dailysum:"):
                bot_id = data[len("dailysum:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_daily_summary(store, bot,
                                      not is_daily_summary(bot))
                    log_event(
                        store, bot["id"],
                        "Daily summary "
                        + ("ON" if is_daily_summary(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            # -- v1.1.53: per-bot night mode toggle ----------------
            if data.startswith("nightmode:"):
                bot_id = data[len("nightmode:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    set_night_mode(store, bot, not is_night_mode(bot))
                    log_event(
                        store, bot["id"],
                        "Night mode "
                        + ("ON" if is_night_mode(bot) else "OFF")
                        + " kiya")
                await show_screen(query, store, sess)
                return
            if data.startswith("ailang:"):
                nav.push("ailang", bot_id=data[len("ailang:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("ailang_set:"):
                lang = data[len("ailang_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_ai_lang(store, bot, lang)
                    if ok:
                        log_event(store, bot["id"],
                                  f"AI language: {lang}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.13: per-bot AI tone picker ----------------------
            if data.startswith("aitone:"):
                nav.push("aitone", bot_id=data[len("aitone:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("aitone_set:"):
                tone = data[len("aitone_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_ai_tone(store, bot, tone)
                    if ok:
                        log_event(store, bot["id"],
                                  f"AI tone: {tone}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.15: per-bot AI creativity picker ---------------
            if data.startswith("aicreat:"):
                nav.push("aicreativity", bot_id=data[len("aicreat:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("aicreat_set:"):
                key = data[len("aicreat_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_ai_creativity(store, bot, key)
                    if ok:
                        log_event(store, bot["id"],
                                  f"AI creativity: {key}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.16: per-bot daily AI limit picker --------------
            if data.startswith("ailimit:"):
                nav.push("ailimit", bot_id=data[len("ailimit:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("ailimit_set:"):
                raw = data[len("ailimit_set:"):]
                bot_id = (nav.current()[1].get("bot_id")
                          or sess.get("bot_id") or "")
                bot = store.get_bot(bot_id) if bot_id else None
                if bot and bot["owner_id"] == user_id:
                    ok, _info = set_bot_ai_daily_limit(store, bot, raw)
                    if ok:
                        log_event(store, bot["id"],
                                  f"daily AI limit: {raw}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.17: per-bot custom AI system prompt ------------
            if data.startswith("aiprompt:"):
                bot_id = data[len("aiprompt:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "aiprompt"
                sess["bot_id"] = bot_id
                current = (bot.get("ai_system_prompt") or "").strip()
                await query.message.edit_text(
                    "✍️ **AI Prompt** — is bot ki AI ka system prompt\n\n"
                    + (f"Abhi ka custom prompt:\n{current[:200]}\n\n"
                       if current else
                       "Abhi default prompt chal raha hai.\n\n")
                    + "Naya prompt bhejo "
                      f"(max {MAX_AI_SYSTEM_PROMPT_LEN} chars) — AI isi "
                      "andaaz me jawab degi. Tone aur language wale "
                      "settings phir bhi lagte rahenge.\n\n"
                      "Reset karne ke liye `reset` likho.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            # -- v1.1.13: per-bot banned words -----------------------
            if data.startswith("banned:"):
                nav.push("banned", bot_id=data[len("banned:"):])
                await show_screen(query, store, sess)
                return
            if data.startswith("bannedadd:"):
                bot_id = data[len("bannedadd:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "banned_add"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    "🚫 **Banned word add karo**\n\n"
                    "Ek word bhejo (sirf word, koi reply nahi).\n\n"
                    f"Jaise: `spam`\n"
                    "Jab user apne message me ye word likhega (poora "
                    "word, case-insensitive), bot sirf ek polite notice "
                    "dega — na keyword reply, na AI chat, na counting. "
                    "Commands pe iska koi asar nahi hota.\n"
                    f"Max {MAX_BANNED_WORDS_PER_BOT} words per bot, "
                    f"word ≤ {MAX_BANNED_WORD_LEN} chars.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("banneddel:"):
                parts = data[len("banneddel:"):].rsplit(":", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    bot = store.get_bot(parts[0])
                    if bot and bot["owner_id"] == user_id:
                        words = sorted(bot.get("banned_words") or [])
                        idx = int(parts[1])
                        if 0 <= idx < len(words):
                            delete_bot_banned_word(store, bot, words[idx])
                            log_event(store, bot["id"],
                                      f"banned word delete: {words[idx]}")
                await show_screen(query, store, sess)
                return
            # -- v1.1.34: clear all banned words (confirm first) --
            if data.startswith("bannedclear:"):
                bot_id = data[len("bannedclear:"):]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    if not (bot.get("banned_words") or []):
                        await query.message.edit_text(
                            "Pehle se koi banned word nahi hai 🙂",
                            reply_markup=banned_kb(bot),
                        )
                        return
                    nav.push("clearbanned_confirm", bot_id=bot_id)
                    await show_screen(query, store, sess)
                return
            if data.startswith("bannedclear_yes:"):
                bot_id = data[len("bannedclear_yes:"):]
                bot = store.get_bot(bot_id)
                info = ""
                if bot and bot["owner_id"] == user_id:
                    n = clear_bot_banned_words(store, bot)
                    if n:
                        info = f"🧹 {n} banned words saaf kar diye 🙂"
                        log_event(store, bot["id"],
                                  f"banned words saaf kiye ({n})")
                    else:
                        info = "Pehle se koi banned word nahi hai 🙂"
                # Back to the Banned words screen (pop past the
                # confirm screen), with a confirmation line on top.
                while len(nav.stack) > 1 \
                        and nav.current()[0] != "banned":
                    nav.back()
                bot = store.get_bot(bot_id)
                if bot:
                    await query.message.edit_text(
                        f"{info}\n\n{banned_words_text(bot)}"
                        if info else banned_words_text(bot),
                        reply_markup=banned_kb(bot),
                    )
                return
            if data.startswith("rename:"):
                bot_id = data[len("rename:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "rename"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    f"🏷️ **{bot_display_name(bot)}** — Rename\n\n"
                    f"Abhi ka naam: {bot_display_name(bot)}\n\n"
                    f"Naya display naam bhejo (1–{MAX_DISPLAY_NAME_LEN} "
                    "chars). Ye naam My Bots list aur bot detail me "
                    "dikhega.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("botname:"):
                bot_id = data[len("botname:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "botname"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    f"✏️ **{bot_display_name(bot)}** — Naam badlo\n\n"
                    f"Abhi ka naam: {bot_display_name(bot)}\n\n"
                    f"Naya naam bhejo (1–{MAX_BOT_NAME_LEN} "
                    "chars). Ye naam My Bots list, bot detail aur "
                    "exports me dikhega. Token, username aur bot "
                    "id nahi badlenge.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("bbc:"):
                bot_id = data[len("bbc:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                # (v1.1.27) A bot with known groups but no users
                # can still broadcast to its groups.
                if (not bot_user_ids(bot)
                        and not bot_group_ids(bot)):
                    await query.message.edit_text(
                        "📣 Is bot ke abhi koi users nahi hain — "
                        "broadcast karne ke liye pehle koi user bot se "
                        "baat kare.",
                        reply_markup=manage_kb(bot),
                    )
                    return
                # v1.1.17: target choice first — All users, or only
                # users active in the last 7 days. (v1.1.27) DM
                # only and Groups only join the picker.
                await query.message.edit_text(
                    f"📣 **{bot_display_name(bot)}** — Broadcast\n\n"
                    "Kis ko bhejna hai?\n\n"
                    f"{bot_broadcast_history_text(bot)}",
                    reply_markup=bbc_target_kb(bot),
                )
                return
            if data.startswith("bbc_target:"):
                rest = data[len("bbc_target:"):]
                bot_id, _, target = rest.rpartition(":")
                bot = store.get_bot(bot_id) if bot_id else None
                if not bot or bot["owner_id"] != user_id:
                    return
                if target not in BBC_TARGET_LABELS:
                    target = "all"
                # (v1.1.44) "Sirf ek group" needs a group picked
                # first — same picker as the bbc_grouppick: button
                # (a crafted bbc_target:one_group lands here too).
                if target == "one_group":
                    text, kb = bbc_group_pick_screen(bot)
                    await query.message.edit_text(text, reply_markup=kb)
                    return
                recipients = bot_broadcast_recipients(bot, target)
                if not recipients:
                    await query.message.edit_text(
                        "📣 Koi user nahi hai 🙂",
                        reply_markup=manage_kb(bot),
                    )
                    return
                sess["mode"] = "bbc_add"
                sess["bot_id"] = bot_id
                sess["bbc_target"] = target
                sess["bbc_group"] = None  # (v1.1.44) stale pick never leaks
                label = BBC_TARGET_LABELS[target]
                # (v1.1.27) Groups get "groups" here, users "users".
                unit = "groups" if target == "groups" else "users"
                await query.message.edit_text(
                    f"📣 **{bot_display_name(bot)}** — Broadcast ({label})\n\n"
                    f"{len(recipients)} {unit} ko jayega.\n"
                    f"Jo message bhejna hai, wo likho "
                    f"(max {MAX_BOT_BROADCAST_LEN} chars):\n\n"
                    f"{bot_broadcast_history_text(bot)}",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            # -- v1.1.44: broadcast to ONE group ---------------------
            if data.startswith("bbc_grouppick:"):
                bot_id = data[len("bbc_grouppick:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                text, kb = bbc_group_pick_screen(bot)
                await query.message.edit_text(text, reply_markup=kb)
                return
            if data.startswith("bbc_group:"):
                rest = data[len("bbc_group:"):]
                bot_id, _, gid = rest.rpartition(":")
                bot = store.get_bot(bot_id) if bot_id else None
                if not bot or bot["owner_id"] != user_id:
                    return
                try:
                    gid = int(gid)
                except (TypeError, ValueError):
                    return
                if gid not in bot_group_ids(bot):
                    await query.message.edit_text(
                        "📣 Ye group ab is bot me nahi hai 🙂",
                        reply_markup=manage_kb(bot),
                    )
                    return
                sess["mode"] = "bbc_add"
                sess["bot_id"] = bot_id
                sess["bbc_target"] = "one_group"
                sess["bbc_group"] = gid
                await query.message.edit_text(
                    f"📣 **{bot_display_name(bot)}** — Broadcast "
                    f"(Sirf ek group)\n\n"
                    f"1 group (`{gid}`) ko jayega.\n"
                    f"Jo message bhejna hai, wo likho "
                    f"(max {MAX_BOT_BROADCAST_LEN} chars):\n\n"
                    f"{bot_broadcast_history_text(bot)}",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data == "bbc_send":
                body = (sess.get("pending_bbc") or "").strip()
                bot_id = sess.get("bot_id")
                bot = store.get_bot(bot_id) if bot_id else None
                if not body or not bot:
                    await query.message.edit_text(
                        "Broadcast text nahi mila — dobara try karo.",
                        reply_markup=main_menu_kb(user_id),
                    )
                    return
                if bot["owner_id"] != user_id:
                    return
                # v1.1.17: send only to the chosen target set.
                # (v1.1.27) The history entry records the target
                # label too, so the owner can see what went where.
                # (v1.1.44) one_group sends only to the picked
                # group (sess["bbc_group"]) — re-checked here, so
                # a group that vanished mid-flow sends nothing.
                target = sess.get("bbc_target") or "all"
                recipients = bot_broadcast_recipients(
                    bot, target, group_id=sess.get("bbc_group"))
                sent = await send_bot_broadcast(
                    _c, bot, body, recipients=recipients)
                # v1.1.16: record it in this bot's broadcast history.
                label = BBC_TARGET_LABELS.get(target, "All users")
                if target == "one_group" and sess.get("bbc_group"):
                    label = f"Sirf ek group ({sess['bbc_group']})"
                record_bot_broadcast(bot, sent, target=label)
                store.set_bot(bot)
                sess["pending_bbc"] = None
                sess["bbc_target"] = "all"
                sess["bbc_group"] = None
                sess["mode"] = "idle"
                sess["bot_id"] = None
                unit = ("group" if target == "one_group"
                        else "groups" if target == "groups" else "users")
                log_event(
                    store, bot["id"],
                    f"broadcast: {sent}/{len(recipients)} "
                    f"{unit} ko bheja")
                await query.message.edit_text(
                    f"📣 Broadcast ho gaya — "
                    f"{sent}/{len(recipients)} "
                    f"{unit} ko bheja.",
                    reply_markup=manage_kb(bot),
                )
                return
            if data == "bbc_cancel":
                sess["pending_bbc"] = None
                sess["bbc_target"] = "all"
                sess["bbc_group"] = None
                sess["mode"] = "idle"
                await show_screen(query, store, sess)
                return
            # -- (v1.1.54) scheduled broadcasts --------------------
            if data.startswith("bbc_sched:"):
                bot_id = data[len("bbc_sched:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                text, kb = scheduled_broadcasts_screen(bot)
                await query.message.edit_text(text, reply_markup=kb)
                return
            if data.startswith("bbcsched_add:"):
                bot_id = data[len("bbcsched_add:"):]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                await query.message.edit_text(
                    f"⏰ **{bot_display_name(bot)}** — Schedule karo\n\n"
                    "Kisko bhejna hai? Pehle target chuno, phir "
                    "date + time + message likhna:",
                    reply_markup=bbc_sched_target_kb(bot),
                )
                return
            if data.startswith("bbcsched_target:"):
                rest = data[len("bbcsched_target:"):]
                bot_id, _, target = rest.rpartition(":")
                bot = store.get_bot(bot_id) if bot_id else None
                if not bot or bot["owner_id"] != user_id:
                    return
                if (target not in BBC_TARGET_LABELS
                        or target == "one_group"):
                    target = "all"
                recipients = bot_broadcast_recipients(bot, target)
                if not recipients:
                    await query.message.edit_text(
                        "📣 Koi user nahi hai 🙂",
                        reply_markup=manage_kb(bot),
                    )
                    return
                sess["mode"] = "bbc_sched_add"
                sess["bot_id"] = bot_id
                sess["bbc_sched_target"] = target
                label = BBC_TARGET_LABELS[target]
                unit = "groups" if target == "groups" else "users"
                await query.message.edit_text(
                    f"⏰ **{bot_display_name(bot)}** — Schedule karo "
                    f"({label})\n\n"
                    f"{len(recipients)} {unit} ko jayega.\n"
                    "Is format me bhejo:\n"
                    "`YYYY-MM-DD HH:MM | message`\n\n"
                    f"Jaise: `2026-12-11 10:00 | Good morning! 🌞`\n"
                    f"Max {MAX_BOT_BROADCAST_LEN} chars. "
                    "Time IST me hota hai.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("bbcsched_del:"):
                rest = data[len("bbcsched_del:"):]
                bot_id, _, entry_id = rest.rpartition(":")
                bot = store.get_bot(bot_id) if bot_id else None
                if not bot or bot["owner_id"] != user_id:
                    return
                ok = cancel_scheduled_broadcast(store, bot, entry_id)
                if ok:
                    log_event(
                        store, bot["id"],
                        "scheduled broadcast cancel kiya "
                        f"({entry_id})")
                text, kb = scheduled_broadcasts_screen(bot)
                await query.message.edit_text(
                    ("✅ Scheduled broadcast cancel ho gaya.\n\n"
                     if ok else
                     "❌ Ye scheduled broadcast nahi mila.\n\n")
                    + text,
                    reply_markup=kb,
                )
                return
            if data.startswith("panelsbc_del:"):
                # (v1.1.55) Cancel one pending scheduled broadcast
                # from the Owner Panel overview — the same
                # cancel_scheduled_broadcast path as bbcsched_del:
                # above, then the overview refreshes in place.
                rest = data[len("panelsbc_del:"):]
                bot_id, _, entry_id = rest.rpartition(":")
                bot = store.get_bot(bot_id) if bot_id else None
                if not bot or bot["owner_id"] != user_id:
                    return
                ok = cancel_scheduled_broadcast(store, bot, entry_id)
                if ok:
                    log_event(
                        store, bot["id"],
                        "scheduled broadcast cancel kiya "
                        f"({entry_id})")
                await query.message.edit_text(
                    ("✅ Scheduled broadcast cancel ho gaya.\n\n"
                     if ok else
                     "❌ Ye scheduled broadcast nahi mila.\n\n")
                    + all_scheduled_broadcasts_text(store),
                    reply_markup=all_scheduled_broadcasts_kb(store),
                )
                return
            if data.startswith("key:"):
                bot_id = data[4:]
                bot = store.get_bot(bot_id)
                if not bot or bot["owner_id"] != user_id:
                    return
                sess["mode"] = "newkey"
                sess["bot_id"] = bot_id
                await query.message.edit_text(
                    f"🔑 **{bot['name']}** ka naya BotFather token bhejo:",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            if data.startswith("logs:"):
                nav.push("logs", bot_id=data[5:])
                await show_screen(query, store, sess)
                return
            if data.startswith("del:"):
                nav.push("delete_confirm", bot_id=data[4:])
                await show_screen(query, store, sess)
                return
            if data.startswith("del_yes:"):
                bot_id = data[8:]
                bot = store.get_bot(bot_id)
                if bot and bot["owner_id"] == user_id:
                    await stop_child(bot_id)
                    store.delete_bot(bot_id)
                    await maybe_auto_backup(
                        _c, store, f"bot delete @{bot['username']}")
                sess["mode"] = "idle"
                nav.reset()
                nav.push("mybots")
                await show_screen(query, store, sess)
                return
        except Exception as exc:
            log.warning("callback %r failed: %s", data, exc)
            try:
                await query.message.reply_text(
                    "Kuch gadbad ho gayi, dobara try karo 🙂"
                )
            except Exception:
                pass

    @app.on_message(filters.private & filters.text
                     & ~filters.command(["start", "panel",
                                         "export", "import"]))
    async def _texts(_c, msg: Message):
        user_id = msg.from_user.id
        sess = get_session(user_id)
        mode = sess.get("mode")
        text = (msg.text or "").strip()
        if not text:
            return
        # v1.1.5: blocked users get the polite notice for any message.
        if is_user_blocked(store, user_id):
            await msg.reply_text(BLOCKED_MSG)
            return
        if mode == "panel_broadcast":
            if not is_owner(user_id):
                sess["mode"] = "idle"
                await msg.reply_text("Ye sirf owner ke liye hai 🙂")
                return
            sess["pending_broadcast"] = text
            sess["mode"] = "idle"
            target = sess.get("bc_target") or "all"
            bot_id = sess.get("bc_bot_id")
            recipients = broadcast_recipients(store, target,
                                              bot_id=bot_id)
            if target == "one_bot" and not recipients:
                # (v1.1.23) The picked bot's users — empty means
                # nothing to send, so stop before the preview.
                sess["pending_broadcast"] = None
                sess["bc_target"] = "all"
                sess["bc_bot_id"] = None
                await msg.reply_text("Koi user nahi hai 🙂")
                return
            await msg.reply_text(
                owner_broadcast_preview_text(
                    store, target, bot_id, text),
                reply_markup=broadcast_confirm_kb(),
            )
            return
        if mode == "panel_prompt":
            if not is_owner(user_id):
                sess["mode"] = "idle"
                await msg.reply_text("Ye sirf owner ke liye hai 🙂")
                return
            store.set_ai_prompt_default(text)
            sess["mode"] = "idle"
            log_master_event(store, "AI system prompt badla")
            await msg.reply_text(
                "✅ System prompt badal gaya.",
                reply_markup=panel_ai_kb(store),
            )
            return
        if mode == "welcome":
            # v1.1.5: per-bot welcome editor (My Bots -> Welcome).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_welcome(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "welcome message badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaya welcome:\n{text[:400]}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "wbtn_add":
            # v1.1.20: add a welcome button ("text | url").
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if "|" not in text:
                await msg.reply_text(
                    "Format: `text | url`\n"
                    "Jaise: `Channel join karo | https://t.me/xyz`",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            btn_text, btn_url = text.split("|", 1)
            ok, info = add_welcome_button(store, bot, btn_text, btn_url)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"welcome button add: {btn_text.strip()}")
            # Back in the editor with the updated list — the owner
            # can add the second button or type a new welcome.
            sess["mode"] = "welcome"
            await msg.reply_text(
                f"✅ {info}\n\n{welcome_editor_text(bot)}",
                reply_markup=welcome_kb(bot),
            )
            return
        if mode == "rename":
            # v1.1.7: per-bot display-name rename (My Bots -> Rename).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_display_name(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], f"rename: {bot['display_name']}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "botname":
            # v1.1.49: rename the bot's own stored name (My Bots
            # -> Naam badlo). Token, username and bot id never
            # change — only bot["name"] (and the old display-name
            # override is cleared, so the new name shows).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_name(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"bot naam badla: {bot['name']}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "note":
            # v1.1.12: per-bot owner note (My Bots -> Note).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_owner_note(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "note save ki")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "user_note":
            # v1.1.43: owner note for one user — save it, then show
            # the user-detail screen again with the note visible.
            bot_id = sess.get("bot_id")
            uid = sess.get("bunote_uid")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot or uid is None:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_user_note(store, bot, uid, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], f"user note save ki: {uid}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["bunote_uid"] = None
            detail = bot_user_detail(bot, uid)
            name = detail["name"] if detail else "—"
            await msg.reply_text(
                f"✅ {info}\n\n👤 **{name}** (`{uid}`)\n"
                f"📝 Note: {bot_user_note(bot, uid)}",
                reply_markup=botuser_kb(bot, uid),
            )
            return
        if mode == "aiprompt":
            # v1.1.17: per-bot custom AI system prompt.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if text.strip().lower() == "reset":
                ok, info = set_bot_ai_system_prompt(store, bot, "")
            else:
                ok, info = set_bot_ai_system_prompt(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "AI prompt save kiya")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "bbc_add":
            # v1.1.7: per-bot broadcast text -> preview + confirm.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if len(text) > MAX_BOT_BROADCAST_LEN:
                await msg.reply_text(
                    f"❌ Message bahut lamba hai ({len(text)} chars) — "
                    f"max {MAX_BOT_BROADCAST_LEN} chars.\n"
                    "Dobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            # v1.1.17: preview shows the chosen target + count; an
            # empty target set sends nothing.
            target = sess.get("bbc_target") or "all"
            recipients = bot_broadcast_recipients(
                bot, target, group_id=sess.get("bbc_group"))
            if not recipients:
                await msg.reply_text(
                    "📣 Koi user nahi hai 🙂",
                    reply_markup=manage_kb(bot),
                )
                sess["mode"] = "idle"
                sess["bot_id"] = None
                sess["bbc_target"] = "all"
                sess["bbc_group"] = None
                return
            label = BBC_TARGET_LABELS.get(target, "All users")
            if target == "one_group" and sess.get("bbc_group"):
                label = f"Sirf ek group ({sess['bbc_group']})"
            sess["pending_bbc"] = text
            sess["mode"] = "idle"
            # (v1.1.27) Groups get "groups" here, users "users".
            # (v1.1.44) One group gets "group" (singular).
            unit = ("group" if target == "one_group"
                    else "groups" if target == "groups" else "users")
            await msg.reply_text(
                f"📣 **Broadcast preview** "
                f"({label} — {len(recipients)} {unit} ko jayega):\n\n"
                f"{text}\n\nBhejun?",
                reply_markup=bbc_confirm_kb(),
            )
            return
        if mode == "bbc_sched_add":
            # (v1.1.54) Scheduled broadcast: "YYYY-MM-DD HH:MM |
            # message" -> queue it for the 60s loop. The target
            # was picked on the previous screen (sess
            # bbc_sched_target); the date/time halves reuse the
            # schedule parsing (parse_broadcast_send_at).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if "|" not in text:
                await msg.reply_text(
                    "Format: `YYYY-MM-DD HH:MM | message`\n"
                    "Jaise: `2026-12-11 10:00 | Good morning! 🌞`",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            when, body = text.split("|", 1)
            target = sess.get("bbc_sched_target") or "all"
            ok, info = add_scheduled_broadcast(
                store, bot, body, target, when)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"scheduled broadcast add: {when.strip()}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["bbc_sched_target"] = None
            listing, kb = scheduled_broadcasts_screen(bot)
            await msg.reply_text(
                f"✅ {info}\n\n{listing}",
                reply_markup=kb,
            )
            return
        if mode == "busermsg":
            # v1.1.11: DM text for one user -> preview + confirm.
            bot_id = sess.get("bot_id")
            uid = sess.get("busermsg_uid")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot or uid is None:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if uid == bot.get("owner_id"):
                await msg.reply_text(
                    "Owner ko is tarah message nahi bhej sakte 🙂")
                sess["mode"] = "idle"
                return
            if is_bot_user_blocked(bot, uid):
                await msg.reply_text(
                    "🚫 Ye user blocked hai — pehle unblock karo.",
                    reply_markup=manage_kb(bot),
                )
                sess["mode"] = "idle"
                sess["bot_id"] = None
                return
            if len(text) > MAX_USER_MESSAGE_LEN:
                await msg.reply_text(
                    f"❌ Message bahut lamba hai ({len(text)} chars) — "
                    f"max {MAX_USER_MESSAGE_LEN} chars.\n"
                    "Dobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            name = "—"
            for u in bot.get("users", []) or []:
                if isinstance(u, dict) and u.get("id") == uid:
                    name = (u.get("name") or "—").strip() or "—"
                    break
            sess["pending_busermsg"] = text
            sess["mode"] = "idle"
            await msg.reply_text(
                f"✉️ **Message preview** — {name} (`{uid}`) ko jayega:\n\n"
                f"{text}\n\nBhejun?",
                reply_markup=busermsg_confirm_kb(),
            )
            return
        if mode == "fbans":
            # v1.1.36: feedback reply text -> preview + confirm.
            bot_id = sess.get("fbans_bot_id")
            idx = sess.get("fbans_idx")
            bot = store.get_bot(bot_id) if bot_id else None
            entries = ([fb for fb in (bot.get("feedbacks") or [])
                        if isinstance(fb, dict)] if bot else [])
            if not bot or idx is None or not (0 <= idx < len(entries)):
                await msg.reply_text("Feedback nahi mila.")
                sess["mode"] = "idle"
                return
            fb = entries[idx]
            uid = fb.get("user")
            if uid == bot.get("owner_id"):
                await msg.reply_text(
                    "Owner ko is tarah message nahi bhej sakte 🙂")
                sess["mode"] = "idle"
                return
            if isinstance(uid, int) and is_bot_user_blocked(bot, uid):
                await msg.reply_text(
                    "🚫 Ye user blocked hai — pehle unblock karo.",
                    reply_markup=manage_kb(bot),
                )
                sess["mode"] = "idle"
                sess["bot_id"] = None
                return
            # Empty text never reaches here — _texts returns early
            # on blank input, so the mode stays "fbans" and nothing
            # is sent (the empty-reply rejection).
            if len(text) > MAX_USER_MESSAGE_LEN:
                await msg.reply_text(
                    f"❌ Jawab bahut lamba hai ({len(text)} chars) — "
                    f"max {MAX_USER_MESSAGE_LEN} chars.\n"
                    "Dobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            name = ((fb.get("name") or "—").strip() or "—")
            sess["pending_fbans"] = text
            sess["mode"] = "idle"
            await msg.reply_text(
                f"💬 **Jawab preview** — {name} (`{uid}`) ko jayega:\n\n"
                f"{text}\n\nBhejun?",
                reply_markup=fbans_confirm_kb(),
            )
            return
        if mode == "kw_add":
            # v1.1.5: add a keyword -> reply pair ("keyword | reply").
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if "|" not in text:
                await msg.reply_text(
                    "Format: `keyword | reply`\nJaise: `price | Plans /help me dekho 🙂`",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            keyword, reply = text.split("|", 1)
            ok, info = add_bot_keyword(store, bot, keyword, reply)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], f"keyword add: {keyword.strip()}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            kws = bot.get("keywords") or {}
            listing = "\n".join(
                f"• `{w}` → {kws[w][:80]}" for w in sorted(kws)
            ) or "Koi keyword nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n🔑 **{bot['name']} — Keywords** "
                f"({len(kws)}/{MAX_KEYWORDS_PER_BOT}):\n{listing}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "user_search":
            # v1.1.42: per-bot user search — name substring
            # (case-insensitive) or numeric id, up to 10 matches
            # as buttons into the existing user-detail screen.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if not text:
                await msg.reply_text(
                    "Kuch likho 🙂 Naam ya user id bhejo.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            matches = search_bot_users(bot, text)
            if not matches:
                sess["mode"] = "idle"
                await msg.reply_text(
                    "Koi user nahi mila 🙂",
                    reply_markup=bot_users_kb(bot),
                )
                return
            sess["mode"] = "idle"
            rows = [[_btn(f"{name[:25]} ({uid})",
                          f"buser:{bot['id']}:{uid}")]
                    for uid, name in matches]
            rows.append([_back_btn()])
            await msg.reply_text(
                f"🔍 **{bot['name']} — {len(matches)} user mile:**",
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return
        if mode == "kw_edit_reply":
            # v1.1.21: change ONE keyword's reply ("Reply badlo").
            # The keyword itself and its hit count stay untouched.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            word = sess.get("kw_word")
            if not bot or not word:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = edit_bot_keyword_reply(store, bot, word, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"keyword reply badli: {word}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["kw_word"] = None
            kws = bot.get("keywords") or {}
            listing = "\n".join(
                f"• `{w}` → {kws[w][:80]} "
                f"(×{keyword_hit_count(bot, w)})"
                for w in sorted(kws)
            ) or "Koi keyword nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n🔑 **{bot['name']} — Keywords** "
                f"({len(kws)}/{MAX_KEYWORDS_PER_BOT}):\n{listing}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "cmd_edit_reply":
            # v1.1.29: change ONE custom command's reply ("Reply
            # badlo"). The command name stays untouched — only the
            # reply changes, so /help still lists the command and
            # the child bot serves the new reply.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            name = sess.get("cmd_name")
            if not bot or not name:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = edit_bot_custom_command_reply(
                store, bot, name, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"custom command reply badli: {name}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["cmd_name"] = None
            cmds = bot.get("custom_commands") or {}
            listing = "\n".join(
                f"• `{n}` → {cmds[n][:80]}" for n in sorted(cmds)
            ) or "Koi custom command nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n📝 **{bot['name']} — Custom commands** "
                f"({len(cmds)}/{MAX_CUSTOM_COMMANDS_PER_BOT}):\n{listing}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "banned_add":
            # v1.1.13: add one banned word (plain word, no reply).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = add_bot_banned_word(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"banned word add: {text.strip().lower()}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            words = bot.get("banned_words") or []
            listing = "\n".join(
                f"• `{w}`" for w in sorted(words)
            ) or "Koi banned word nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n🚫 **{bot['name']} — Banned words** "
                f"({len(words)}/{MAX_BANNED_WORDS_PER_BOT}):\n{listing}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "sched_add":
            # v1.1.6: add a scheduled message ("HH:MM | message").
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if "|" not in text:
                await msg.reply_text(
                    "Format: `HH:MM | message`\n"
                    "Jaise: `09:30 | Good morning dost! 🌞`",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            when, body = text.split("|", 1)
            ok, info = add_bot_schedule(store, bot, when, body)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"schedule add: {parse_schedule_time(when)}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            scheds = bot.get("schedules", []) or []
            listing = "\n".join(
                f"• `{s.get('time')}` — {(s.get('text') or '')[:80]} "
                f"({schedule_state_label(s)})"
                for s in scheds if isinstance(s, dict)
            ) or "Koi schedule nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n⏰ **{bot['name']} — Schedules** "
                f"({len(scheds)}/{MAX_SCHEDULES_PER_BOT}):\n{listing}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "sched_edit":
            # v1.1.25: change ONE schedule's message text. Only the
            # text changes — time, last_sent, enabled and repeat
            # stay untouched. The list re-renders after save.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            idx = sess.get("sched_idx")
            if not bot or not isinstance(idx, int):
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = edit_bot_schedule_text(store, bot, idx, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            scheds = bot.get("schedules", []) or []
            when = (scheds[idx].get("time", "?")
                    if 0 <= idx < len(scheds)
                    and isinstance(scheds[idx], dict) else "?")
            log_event(store, bot["id"],
                      f"schedule message badla: {when}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["sched_idx"] = None
            listing = "\n".join(
                f"• `{s.get('time')}` — {(s.get('text') or '')[:80]} "
                f"({schedule_state_label(s)} · "
                f"{schedule_repeat_label(s)})"
                for s in scheds if isinstance(s, dict)
            ) or "Koi schedule nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n⏰ **{bot['name']} — Schedules** "
                f"({len(scheds)}/{MAX_SCHEDULES_PER_BOT}):\n{listing}",
                reply_markup=schedules_kb(bot),
            )
            return
        if mode == "sched_time":
            # v1.1.28: change ONE schedule's HH:MM time. Only the
            # time changes — message, last_sent, enabled and
            # repeat stay untouched. Invalid time is rejected and
            # the mode stays, so the owner can retry. The list
            # re-renders after save.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            idx = sess.get("sched_idx")
            if not bot or not isinstance(idx, int):
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = edit_bot_schedule_time(store, bot, idx, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            scheds = bot.get("schedules", []) or []
            when = (scheds[idx].get("time", "?")
                    if 0 <= idx < len(scheds)
                    and isinstance(scheds[idx], dict) else "?")
            log_event(store, bot["id"],
                      f"schedule time badla: {when}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["sched_idx"] = None
            listing = "\n".join(
                f"• `{s.get('time')}` — {(s.get('text') or '')[:80]} "
                f"({schedule_state_label(s)} · "
                f"{schedule_repeat_label(s)})"
                for s in scheds if isinstance(s, dict)
            ) or "Koi schedule nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n⏰ **{bot['name']} — Schedules** "
                f"({len(scheds)}/{MAX_SCHEDULES_PER_BOT}):\n{listing}",
                reply_markup=schedules_kb(bot),
            )
            return
        if mode == "sched_date":
            # v1.1.39: set (or clear) ONE schedule's start date.
            # Only the start date changes — time, message,
            # last_sent, enabled and repeat stay untouched. An
            # invalid date is rejected and the mode stays, so the
            # owner can retry. The list re-renders after save.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            idx = sess.get("sched_idx")
            if not bot or not isinstance(idx, int):
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_schedule_start_date(store, bot, idx, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            scheds = bot.get("schedules", []) or []
            when = (scheds[idx].get("time", "?")
                    if 0 <= idx < len(scheds)
                    and isinstance(scheds[idx], dict) else "?")
            log_event(store, bot["id"],
                      f"schedule start date badla: {when}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["sched_idx"] = None
            listing = "\n".join(
                f"• `{s.get('time')}` — {(s.get('text') or '')[:80]} "
                f"({schedule_state_label(s)} · "
                f"{schedule_repeat_label(s)})"
                for s in scheds if isinstance(s, dict)
            ) or "Koi schedule nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n⏰ **{bot['name']} — Schedules** "
                f"({len(scheds)}/{MAX_SCHEDULES_PER_BOT}):\n{listing}",
                reply_markup=schedules_kb(bot),
            )
            return
        if mode == "sched_end":
            # v1.1.40: set (or clear) ONE schedule's end date.
            # Only the end date changes — time, message,
            # last_sent, enabled, repeat and start date stay
            # untouched. An invalid date is rejected and the mode
            # stays, so the owner can retry. The list re-renders
            # after save.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            idx = sess.get("sched_idx")
            if not bot or not isinstance(idx, int):
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_schedule_end_date(store, bot, idx, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            scheds = bot.get("schedules", []) or []
            when = (scheds[idx].get("time", "?")
                    if 0 <= idx < len(scheds)
                    and isinstance(scheds[idx], dict) else "?")
            log_event(store, bot["id"],
                      f"schedule end date badla: {when}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            sess["sched_idx"] = None
            listing = "\n".join(
                f"• `{s.get('time')}` — {(s.get('text') or '')[:80]} "
                f"({schedule_state_label(s)} · "
                f"{schedule_repeat_label(s)})"
                for s in scheds if isinstance(s, dict)
            ) or "Koi schedule nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n⏰ **{bot['name']} — Schedules** "
                f"({len(scheds)}/{MAX_SCHEDULES_PER_BOT}):\n{listing}",
                reply_markup=schedules_kb(bot),
            )
            return
        if mode == "cmd_add":
            # v1.1.8: add a custom command ("/command | reply").
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            if "|" not in text:
                await msg.reply_text(
                    "Format: `/command | reply`\n"
                    "Jaise: `/price | Hamare plans /help me dekho 🙂`",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            name, reply = text.split("|", 1)
            ok, info = add_bot_custom_command(store, bot, name, reply)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"],
                      f"custom command add: {name.strip()}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            cmds = bot.get("custom_commands") or {}
            listing = "\n".join(
                f"• `{n}` → {cmds[n][:80]}" for n in sorted(cmds)
            ) or "Koi custom command nahi hai."
            await msg.reply_text(
                f"✅ {info}\n\n📝 **{bot['name']} — Custom commands** "
                f"({len(cmds)}/{MAX_CUSTOM_COMMANDS_PER_BOT}):\n{listing}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "fallback":
            # v1.1.8: custom AI fallback reply for one bot.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_ai_fallback(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "fallback reply badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaya fallback:\n{bot_ai_fallback_text(bot)}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "about":
            # v1.1.8: custom /about text for one bot.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_about_text(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "about text badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaya /about:\n{bot_about_text(bot)}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "helptext":
            # v1.1.10: custom /help text for one bot (empty resets,
            # but _texts never delivers an empty message — the Reset
            # button covers that path).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_help_text(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "help text badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaya /help:\n{help_text(bot)}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "rules":
            # v1.1.14: custom /rules text for one bot.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_rules_text(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "rules text badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaye /rules:\n{bot_rules_text(bot)}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "gwtext":
            # v1.1.14: group welcome text for one bot.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_group_welcome_text(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "group welcome text badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaya group welcome:\n"
                f"{group_welcome_text(bot)}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "gbyetext":
            # v1.1.44: group goodbye text for one bot (same shape
            # as the gwtext mode above).
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_group_goodbye_text(store, bot, text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nDobara bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            log_event(store, bot["id"], "group goodbye text badla")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                f"✅ {info}\n\nNaya group goodbye:\n"
                f"{group_goodbye_text(bot)}",
                reply_markup=manage_kb(bot),
            )
            return
        if mode == "building":
            await msg.reply_text(
                "🤖 AI abhi bot bana rahi hai, thoda ruko 🙂")
            return
        if mode == "desc":
            # Phase 1 (Bug C): collect ONLY. No draft bot, no agent loop,
            # no commands — the AI only takes the details here. The build
            # starts ONLY when the user taps Finish. Deterministic reply
            # (no AI call): the summary shows what was noted, and it works
            # even when AI is rate-limited (live: all free models 429).
            sess["desc"] = (sess.get("desc", "") + "\n" + text).strip()
            await msg.reply_text(
                f"📝 **Details note kar li:**\n\n{sess['desc'][:1000]}\n\n"
                "Aur kuch add karna hai to likho, ya **Finish** dabao — "
                "Finish dabate hi AI banana start karegi.",
                reply_markup=finish_kb(),
            )
            return
        if mode == "token":
            ok, name, username, err = await asyncio.to_thread(
                verify_bot_token, text
            )
            if not ok:
                await msg.reply_text(
                    f"❌ {err}\nSahi token bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            sess["pending_token"] = text
            sess["pending_name"] = name
            sess["pending_username"] = username
            await msg.reply_text(
                f"✅ Token check ho gaya!\n\nBot: **{name}** (@{username})\n"
                "Confirm karo to bot abhi live ho jayega.",
                reply_markup=confirm_new_kb(),
            )
            return
        if mode == "edit":
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila — My Bots se dobara Edit karo.")
                sess["mode"] = "idle"
                return
            context = bot_summary(bot)
            await _run_agent_for_user(
                msg, store, sess, bot_id, text, context_extra=context
            )
            if bot.get("on"):
                await start_child(bot)  # restart so the child picks up the edits
            return
        if mode == "newkey":
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, name, username, err = await asyncio.to_thread(
                verify_bot_token, text
            )
            if not ok:
                await msg.reply_text(f"❌ {err}\nSahi token bhejo.")
                return
            bot["token"] = text
            bot["name"] = name
            bot["username"] = username
            store.set_bot(bot)
            await maybe_auto_backup(
                _c, store, f"API key badli @{username}")
            sess["mode"] = "idle"
            if bot.get("on"):
                await start_child(bot)
            await msg.reply_text(
                f"✅ API key badal gayi — @{username} restart ho gaya.",
                reply_markup=main_menu_kb(user_id),
            )
            return
        if mode == "aikey":
            # Bug B: the bot owner's OWN OpenRouter key for their bot's AI.
            bot_id = sess.get("bot_id")
            bot = store.get_bot(bot_id) if bot_id else None
            if not bot:
                await msg.reply_text("Bot nahi mila.")
                sess["mode"] = "idle"
                return
            ok, info = set_bot_ai_key(store, bot, "openrouter", text)
            if not ok:
                await msg.reply_text(
                    f"❌ {info}\nSahi key bhejo ya Back dabao.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
                return
            await maybe_auto_backup(
                _c, store, f"AI key set @{bot['username']}")
            sess["mode"] = "idle"
            sess["bot_id"] = None
            await msg.reply_text(
                "✅ AI key save ho gayi (Set ✅).\n"
                "Key kabhi dikhayi nahi jayegi.\n\n"
                "AI chat ON karne ke liye bot ko **Edit** karo aur AI on "
                "karne ko bolo — ya AI Chat template wala bot banao.",
                reply_markup=main_menu_kb(user_id),
            )
            return
        # Idle: point the user at the menu.
        await msg.reply_text(
            "Menu se chuno 🙂", reply_markup=main_menu_kb(user_id)
        )


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

async def amain():
    store = get_store()
    if not any(_ai_key_for(p) for p in AI_PROVIDER_ORDER):
        log.warning("koi AI key nahi hai — AI features kaam nahi karengi.")
    app = _master_client()
    register_master_handlers(app)
    await app.start()
    # Bug D: drop updates queued while the bot was down, so a restart
    # does not replay them as duplicate replies.
    await drop_pending_updates(app)
    log.info("master bot started (v%s)", VERSION)
    log_master_event(store, "master bot started")
    # v1.1.6: background scheduler — every 60s, send due scheduled
    # messages to each child bot's users. Never blocks startup.
    asyncio.create_task(schedule_loop(store))
    # Restart child bots that were ON.
    for bot in list(store.data["bots"].values()):
        if bot.get("on") and bot.get("token") and bot["token"] != "DRAFT":
            await start_child(bot)
    log.info("child bots running: %d", len(CHILD_CLIENTS))
    await idle()
    for bot_id in list(CHILD_CLIENTS):
        await stop_child(bot_id)
    await app.stop()


def main():
    asyncio.run(amain())


if __name__ == "__main__":
    main()
