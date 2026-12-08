"""Bot Creater v1.1.2 — Telegram master bot that lets users create their own
bots by chatting with AI. No code, no hosting needed from the user.

Architecture (single process, one Railway service later):
  * Master bot: one Pyrogram Client, token from env MASTER_BOT_TOKEN.
  * Child bots: dynamic Pyrogram Clients with in-memory sessions, one per
    child token, started/stopped on demand from the master.
  * Data: local JSON store (path via env BOTMAKER_DATA_FILE), no database.
  * Owner Panel: owner-only (/panel + main-menu button) — dashboard, users,
    all bots, AI settings, broadcast, logs, maintenance.

Secrets live ONLY in env vars — never in code, tests, docs or data files.
Child bot tokens are stored in data.json (needed to run them) and are NEVER
logged or printed; users can revoke them any time via @BotFather /revoke.

Run:  MASTER_BOT_TOKEN=... OPENROUTER_API_KEY=... API_ID=... API_HASH=... \
      python bot.py
"""

import asyncio
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from pyrogram import Client, filters, idle
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

VERSION = "1.1.3"
MAX_BOTS_PER_USER = 3
MAX_AGENT_STEPS = 8
MAX_LOG_ENTRIES = 20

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
        """Fill in settings/master_log for stores created before v1.1."""
        settings = data.setdefault("settings", {})
        settings.setdefault("maintenance", False)
        settings.setdefault("ai_provider", "openrouter")
        settings.setdefault("ai_model", "auto")
        settings.setdefault("ai_prompt_default", DEFAULT_AI_PROMPT)
        data.setdefault("master_log", [])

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
            "msg_count": 0,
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


def dashboard_stats(store: Store) -> dict:
    """Owner Panel dashboard counts."""
    bots = store.data.get("bots", {})
    return {
        "total_users": len(store.data.get("users", {})),
        "total_bots": len(bots),
        "active_bots": sum(1 for b in bots.values() if b.get("on")),
        "total_messages": sum(b.get("msg_count", 0) for b in bots.values()),
    }


def broadcast_recipients(store: Store) -> list:
    """All master-bot user ids (everyone who owns at least one bot)."""
    return [int(uid) for uid in store.data.get("users", {}).keys()
            if str(uid).lstrip("-").isdigit()]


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


def _ai_post(provider: str, model: str, messages: list):
    """One synchronous chat-completions call. Returns reply text or None.
    Sets _AI_LAST_POST_ERROR. The key is never logged."""
    global _AI_LAST_POST_ERROR
    cfg = AI_PROVIDERS.get(provider)
    if not cfg:
        return None
    key = _ai_key_for(provider)
    if not key:
        _AI_LAST_POST_ERROR = "no key"
        return None
    body = json.dumps({
        "model": model,
        "messages": messages,
        "max_tokens": 800,
        "temperature": 0.7,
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


def help_text(bot: dict) -> str:
    lines = [f"{bot.get('name', 'Bot')} — commands:"]
    for cmd in sorted((bot.get("commands") or {}).keys()):
        lines.append(cmd)
    if bot.get("ai_chat"):
        lines.append("\nBas mujhse baat bhi kar sakte ho 🙂")
    return "\n".join(lines)


def stats_text(bot: dict) -> str:
    return (
        f"📊 {bot.get('name')} stats\n"
        f"Users: {len(bot.get('users', []))}\n"
        f"Messages: {bot.get('msg_count', 0)}\n"
        f"Commands: {len(bot.get('commands', {}))}\n"
        f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}\n"
        f"Status: {'ON' if bot.get('on') else 'OFF'}"
    )


def route_child_message(bot: dict, text: str, user_id: int) -> dict:
    """Route one incoming message for a child bot.
    Returns {"text": str|None, "buttons": [...], "ai": bool}.
    ai=True means: no fixed reply — answer with the bot's AI chat."""
    text = (text or "").strip()
    commands = bot.get("commands") or {}
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        if cmd == "/help":
            return {"text": help_text(bot), "buttons": None, "ai": False}
        if cmd == "/stats" and user_id == bot.get("owner_id"):
            return {"text": stats_text(bot), "buttons": None, "ai": False}
        if cmd in commands:
            cfg = commands[cmd] or {}
            return {"text": cfg.get("text") or bot.get("welcome", ""),
                    "buttons": cfg.get("buttons") or None, "ai": False}
        return {"text": "Ye command nahi hai 🙂 /help likho",
                "buttons": None, "ai": False}
    lowered = text.lower()
    for word, reply in (bot.get("keywords") or {}).items():
        # Whole-word match, so "hi" does not fire inside "bhi".
        if re.search(r"\b" + re.escape(word.lower()) + r"\b", lowered):
            return {"text": reply, "buttons": None, "ai": False}
    if bot.get("ai_chat"):
        return {"text": None, "buttons": None, "ai": True}
    return {"text": "Samajh nahi aaya 🙂 /help likho",
            "buttons": None, "ai": False}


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
    rows = [[_btn(f"{'🟢' if b.get('on') else '🔴'} {b.get('name')} (@{b.get('username')})",
                  f"bot:{b['id']}")] for b in bots]
    rows.append([_back_btn()])
    return InlineKeyboardMarkup(rows)


def manage_kb(bot):
    toggle = "⏸️ Off karo" if bot.get("on") else "▶️ On karo"
    return InlineKeyboardMarkup([
        [_btn(toggle, f"toggle:{bot['id']}"), _btn("✏️ Edit", f"edit:{bot['id']}")],
        [_btn("🔑 API Key badlo", f"key:{bot['id']}"), _btn("📜 Logs", f"logs:{bot['id']}")],
        [_btn("🗑️ Delete", f"del:{bot['id']}")],
        [_back_btn()],
    ])


def finish_kb():
    return InlineKeyboardMarkup([
        [_btn("✅ Finish — ab token do", "finish")],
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

def panel_kb():
    return InlineKeyboardMarkup([
        [_btn("📊 Dashboard", "panel_dashboard"), _btn("👥 Users", "panel_users")],
        [_btn("🤖 All Bots", "panel_bots"), _btn("🧠 AI Settings", "panel_ai")],
        [_btn("📣 Broadcast", "panel_broadcast"), _btn("📜 Logs", "panel_logs")],
        [_btn("🛠️ Maintenance", "panel_maint")],
        [_back_btn()],
    ])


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
    return InlineKeyboardMarkup([
        [_btn("✅ Haan, sabko bhejo", "bc_send")],
        [_btn("❌ Cancel", "bc_cancel")],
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
            "2. **Finish** dabao, phir BotFather se mila token bhejo.\n"
            "3. Token check hote hi bot live ho jayega ✅\n\n"
            "**My Bots** me apne bots On/Off, Edit, API Key, Logs aur Delete kar sakte ho.\n"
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
        return (f"🤖 **{bot['name']}** (@{bot['username']})\n"
                f"Status: {'🟢 ON' if bot.get('on') else '🔴 OFF'}\n"
                f"AI chat: {'ON' if bot.get('ai_chat') else 'OFF'}\n"
                f"Users: {len(bot.get('users', []))} | "
                f"Messages: {bot.get('msg_count', 0)}",
                manage_kb(bot))
    if screen == "logs":
        bot = store.get_bot(kw.get("bot_id", ""))
        if not bot:
            return "Bot nahi mila.", InlineKeyboardMarkup([[_back_btn()]])
        entries = bot.get("log", [])[-10:]
        text = f"📜 **{bot['name']} — Logs**\n\n"
        text += "\n".join(f"{e['ts']} — {e['event']}" for e in entries) or "Koi log nahi hai."
        return text, InlineKeyboardMarkup([[_back_btn()]])
    if screen == "delete_confirm":
        bot = store.get_bot(kw.get("bot_id", ""))
        name = bot["name"] if bot else "?"
        return (f"🗑️ **{name}** delete kar dun?\nYe wapas nahi aayega.",
                delete_confirm_kb(kw.get("bot_id", "")))
    # -- Owner Panel screens --------------------------------------------
    if screen == "panel":
        return ("👑 **Owner Panel**\n\nBot Creater ka full control:",
                panel_kb())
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
        text = f"👤 **User {uid}**\n\n"
        if not bots:
            text += "Koi bot nahi hai."
        for b in bots:
            text += (f"{'🟢' if b.get('on') else '🔴'} {b.get('name')} "
                     f"(@{b.get('username')}) — {b.get('msg_count', 0)} msgs\n")
        rows = [[_btn(f"{'🟢' if b.get('on') else '🔴'} {b.get('name')}",
                      f"panel_bot:{b['id']}")] for b in bots]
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
        rows.append([_back_btn()])
        return ("🤖 **All Bots** — bot chuno:", InlineKeyboardMarkup(rows))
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
        n = len(broadcast_recipients(store))
        return (f"📣 **Broadcast**\n\n"
                f"{n} users ko jayega.\n"
                "Broadcast likhne ke liye neeche dabao:",
                InlineKeyboardMarkup([
                    [_btn("✉️ Broadcast likho", "panel_bc_write")],
                    [_back_btn()],
                ]))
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
            "mode": "idle",  # idle | desc | token | edit | newkey |
                             # panel_broadcast | panel_prompt
            "bot_id": None,
            "template": None,
            "pending_token": None,
            "pending_name": None,
            "pending_username": None,
            "pending_broadcast": None,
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


async def _child_ai_reply(bot: dict, user_text: str, store: Store):
    """AI chat reply for a child bot, via the provider/model chain.
    Returns text or None."""
    content, _err = await ai_chain_reply(
        [
            {"role": "system", "content": bot.get("ai_prompt", "")},
            {"role": "user", "content": user_text},
        ],
        store, user_text=user_text,
    )
    return content


def _register_child_handlers(client: Client, bot_id: str):
    store = get_store()

    @client.on_message(filters.new_chat_members)
    async def _welcome(_c, msg: Message):
        bot = store.get_bot(bot_id)
        if not bot or not bot.get("on"):
            return
        for member in msg.new_chat_members or []:
            if member.is_bot:
                continue
            try:
                await msg.reply_text(
                    bot.get("welcome", "Welcome! 🎉")
                    .replace("{name}", member.first_name or "dost")
                )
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
        if user.id not in bot.get("users", []):
            bot.setdefault("users", []).append(user.id)
        bot["msg_count"] = bot.get("msg_count", 0) + 1
        store.set_bot(bot)

        text = msg.text or msg.caption or ""
        # Owner-only broadcast: /broadcast <text> (or reply to a message).
        if text.startswith("/broadcast") and user.id == bot.get("owner_id"):
            body = text[len("/broadcast"):].strip() or (
                (msg.reply_to_message.text or "") if msg.reply_to_message else ""
            )
            if not body:
                await msg.reply_text("Usage: /broadcast <message>")
                return
            sent = 0
            for uid in list(bot.get("users", [])):
                try:
                    await _c.send_message(uid, body)
                    sent += 1
                except Exception:
                    continue
            log_event(store, bot_id, f"broadcast: {sent} users ko bheja")
            await msg.reply_text(f"📣 Broadcast ho gaya — {sent} users ko bheja.")
            return

        routed = route_child_message(bot, text, user.id)
        if routed.get("ai"):
            reply = await _child_ai_reply(bot, text, store)
            if reply:
                await msg.reply_text(reply)
            else:
                await msg.reply_text("AI abhi busy hai, thodi der me try karo 🙂")
            return
        if routed.get("text"):
            await msg.reply_text(
                routed["text"],
                reply_markup=markup_from_buttons(routed.get("buttons")),
            )


async def start_child(bot: dict):
    """Start (or restart) a child bot client. Returns True on success.
    Must be awaited — Pyrogram's start() returns a coroutine when the
    event loop is already running (inside handlers)."""
    await stop_child(bot["id"])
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
        CHILD_CLIENTS[bot["id"]] = client
        log_event(get_store(), bot["id"], "started")
        log.info("child bot @%s started", bot.get("username"))
        return True
    except Exception as exc:
        log_event(get_store(), bot["id"], f"start error: {type(exc).__name__}")
        log.warning("child bot @%s start failed: %s", bot.get("username"), exc)
        return False


async def stop_child(bot_id: str) -> bool:
    client = CHILD_CLIENTS.pop(bot_id, None)
    if not client:
        return False
    try:
        await client.stop()
    except Exception:
        pass
    return True


# --------------------------------------------------------------------------
# Master-bot handlers
# --------------------------------------------------------------------------

async def _run_agent_for_user(client_msg, store: Store, sess: dict,
                              bot_id: str, instruction: str,
                              context_extra: str = ""):
    """Run one agent-loop turn for the master user, with progress messages.
    Runs fully on the main event loop: only the blocking OpenRouter HTTP
    call goes through asyncio.to_thread, one call at a time. Progress edits
    are plain awaits — never run_coroutine_threadsafe and never to_thread
    around the loop (that is what crashed live with a cross-loop error:
    Pyrogram's sync edit_text binds to the worker thread's loop).
    On an AI error the user sees the REAL error, not a fake success."""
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
    await progress_msg.edit_text(
        f"🤖 {done}\n\n{summary}\n\n"
        "Aur kuch chahiye to likho, warna **Finish** dabao."
    )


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
    store = get_store()

    @app.on_message(filters.command("start") & filters.private)
    async def _start(_c, msg: Message):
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

    @app.on_callback_query()
    async def _callbacks(_c, query: CallbackQuery):
        user_id = query.from_user.id
        sess = get_session(user_id)
        nav = sess["nav"]
        data = query.data or ""
        await query.answer()
        try:
            # Owner Panel: everything under "panel*" and the broadcast
            # confirm buttons is owner-only.
            if (data.startswith("panel") or data in ("bc_send", "bc_cancel")) \
                    and not is_owner(user_id):
                await query.answer("Ye sirf owner ke liye hai 🙂",
                                   show_alert=True)
                return
            if data == "back":
                if sess.get("mode") == "desc":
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
            if data == "panel_bc_write":
                sess["mode"] = "panel_broadcast"
                await query.message.edit_text(
                    "✉️ **Broadcast** — jo message sab users ko bhejna hai, "
                    "wo likho:",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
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
                recipients = broadcast_recipients(store)
                sent = 0
                for uid in recipients:
                    try:
                        await _c.send_message(uid, body)
                        sent += 1
                    except Exception:
                        continue
                sess["pending_broadcast"] = None
                sess["mode"] = "idle"
                log_master_event(
                    store,
                    f"broadcast: {sent}/{len(recipients)} users ko bheja")
                nav.reset()
                nav.push("panel")
                await query.message.edit_text(
                    f"📣 Broadcast ho gaya — {sent}/{len(recipients)} "
                    "users ko bheja.",
                    reply_markup=panel_kb(),
                )
                return
            if data == "bc_cancel":
                sess["pending_broadcast"] = None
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
                tpl = TEMPLATES.get(key)
                label = tpl["label"] if tpl else key
                await query.message.edit_text(
                    f"Template chuna: **{label}** ✅\n\n"
                    "Ab AI ko batao apne bot ke baare me — naam, kaam, kaisi "
                    "baat-cheet chahiye. Jaise hi ho jaye, **Finish** dabana.",
                    reply_markup=finish_kb(),
                )
                return
            if data == "custom":
                sess["template"] = None
                sess["mode"] = "desc"
                await query.message.edit_text(
                    "✨ **Custom bot** — AI ko batao kaisa bot chahiye:\n"
                    "naam, kaam, commands, kaisi baat-cheet.\n"
                    "Ho jaye to **Finish** dabana.",
                    reply_markup=finish_kb(),
                )
                return
            if data == "finish":
                sess["mode"] = "token"
                await query.message.edit_text(
                    "✅ Description done!\n\n"
                    "Ab **BotFather** se mile hue bot ka **API token** bhejo "
                    "(BotFather pe /newbot se banta hai).\n"
                    "Token sirf bot chalane ke liye save hoga, kabhi dikhaya nahi jayega.",
                    reply_markup=InlineKeyboardMarkup([[_back_btn()]]),
                )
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
                ok = await start_child(bot)
                log_master_event(
                    store, f"naya bot: @{bot['username']} (owner {user_id})")
                sess["mode"] = "idle"
                sess["pending_token"] = None
                sess["bot_id"] = None
                nav.reset()
                await query.message.edit_text(
                    f"🎉 **Bot live ho gaya!**\n\n"
                    f"@{bot['username']} — {'chal raha hai ✅' if ok else 'start nahi ho paya, My Bots se On karo'}\n"
                    "My Bots se kabhi bhi Edit / Off / Delete kar sakte ho.",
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
                    "Ab batao — kya sahi karna hai, kya change karna hai?",
                    reply_markup=finish_kb(),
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
                     & ~filters.command(["start", "panel"]))
    async def _texts(_c, msg: Message):
        user_id = msg.from_user.id
        sess = get_session(user_id)
        mode = sess.get("mode")
        text = (msg.text or "").strip()
        if not text:
            return
        if mode == "panel_broadcast":
            if not is_owner(user_id):
                sess["mode"] = "idle"
                await msg.reply_text("Ye sirf owner ke liye hai 🙂")
                return
            sess["pending_broadcast"] = text
            sess["mode"] = "idle"
            recipients = broadcast_recipients(store)
            await msg.reply_text(
                f"📣 **Broadcast preview** ({len(recipients)} users):\n\n"
                f"{text[:500]}\n\nBhejun?",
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
        if mode == "desc":
            # Build into a temp bot config so the agent has somewhere to work.
            bot_id = sess.get("bot_id")
            if not bot_id:
                # Draft bot (not counted in the max-3 until confirmed).
                draft, _err = store.create_bot(
                    user_id, "DRAFT", "Draft Bot", "draft"
                )
                if draft is None:
                    await msg.reply_text(
                        "Max 3 bots ho gaye hain. Pehle koi bot delete karo."
                    )
                    return
                # Drafts don't count: remove from the user's list until confirm.
                store.data["users"][str(user_id)]["bots"].remove(draft["id"])
                store.save()
                bot_id = draft["id"]
                sess["bot_id"] = bot_id
                if sess.get("template"):
                    apply_template(store.get_bot(bot_id), sess["template"])
                    store.save()
            sess["desc"] = (sess.get("desc", "") + "\n" + text).strip()
            await _run_agent_for_user(msg, store, sess, bot_id, text)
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
            sess["mode"] = "idle"
            if bot.get("on"):
                await start_child(bot)
            await msg.reply_text(
                f"✅ API key badal gayi — @{username} restart ho gaya.",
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
    log.info("master bot started (v%s)", VERSION)
    log_master_event(store, "master bot started")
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
