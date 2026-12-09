"""Tests for Bot Creater v1.1.14. Run: python test_bot_maker.py (exit code 0 = pass).

Covers: JSON store save/load, max-3-bots enforcement, child command routing,
agent-loop completion marker + step cap, token verification (mocked getMe),
Back-button navigation state, templates, log cap, draft cleanup,
Owner Panel (owner gating, dashboard counts, maintenance toggle,
broadcast recipients, AI model picker, key status, prompt reset).
No network, no real tokens, no Telegram calls.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
import random
import re
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bot as bm


def _make_store():
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.unlink(path)
    return bm.Store(path), path


def _make_bot(store, owner=111):
    bot, err = store.create_bot(owner, "TOKEN-x", "Test Bot", "testbot")
    assert err is None, err
    return bot


class TestStore(unittest.TestCase):
    def test_save_load_roundtrip(self):
        store, path = _make_store()
        bot = _make_bot(store)
        bot["commands"]["/hello"] = {"text": "Hello!", "buttons": []}
        store.set_bot(bot)
        loaded = bm.Store(path)
        got = loaded.get_bot(bot["id"])
        self.assertEqual(got["name"], "Test Bot")
        self.assertEqual(got["commands"]["/hello"]["text"], "Hello!")
        self.assertEqual(loaded.user_bots(111)[0]["id"], bot["id"])

    def test_max_three_bots_enforced(self):
        store, _ = _make_store()
        for i in range(3):
            b, err = store.create_bot(222, f"T{i}", f"Bot{i}", f"bot{i}")
            self.assertIsNone(err)
        b4, err = store.create_bot(222, "T3", "Bot3", "bot3")
        self.assertIsNone(b4)
        self.assertIn("Max 3", err)
        self.assertEqual(len(store.user_bots(222)), 3)

    def test_delete_removes_from_user_list(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        self.assertTrue(store.delete_bot(bot["id"]))
        self.assertEqual(store.user_bots(111), [])
        self.assertIsNone(store.get_bot(bot["id"]))
        self.assertFalse(store.delete_bot("nope"))

    def test_log_event_caps_at_20(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        for i in range(25):
            bm.log_event(store, bot["id"], f"event {i}")
        got = store.get_bot(bot["id"])
        self.assertEqual(len(got["log"]), 20)
        self.assertEqual(got["log"][-1]["event"], "event 24")
        self.assertEqual(got["log"][0]["event"], "event 5")

    def test_cleanup_drafts(self):
        store, _ = _make_store()
        draft, _ = store.create_bot(333, "DRAFT", "Draft", "draft")
        store.data["users"]["333"]["bots"].remove(draft["id"])
        store.save()
        self.assertEqual(store.cleanup_drafts(), 1)
        self.assertIsNone(store.get_bot(draft["id"]))
        self.assertEqual(store.cleanup_drafts(), 0)


class TestRouting(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["welcome"] = "Welcome dost!"
        self.bot["commands"]["/hello"] = {"text": "Hello dost!", "buttons": []}
        self.bot["commands"]["/start"]["text"] = "Welcome dost!"
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)

    def test_start_returns_welcome(self):
        r = bm.route_child_message(self.bot, "/start", 999)
        self.assertEqual(r["text"], "Welcome dost!")

    def test_custom_command(self):
        r = bm.route_child_message(self.bot, "/hello", 999)
        self.assertEqual(r["text"], "Hello dost!")

    def test_command_with_bot_mention(self):
        r = bm.route_child_message(self.bot, "/hello@testbot", 999)
        self.assertEqual(r["text"], "Hello dost!")

    def test_unknown_command(self):
        r = bm.route_child_message(self.bot, "/nope", 999)
        self.assertIn("/help", r["text"])

    def test_help_lists_commands(self):
        r = bm.route_child_message(self.bot, "/help", 999)
        self.assertIn("/hello", r["text"])
        self.assertIn("/start", r["text"])

    def test_keyword_reply(self):
        r = bm.route_child_message(self.bot, "hi there", 999)
        self.assertEqual(r["text"], "Hiee! 🙂")

    def test_ai_chat_on_routes_to_ai(self):
        self.bot["ai_chat"] = True
        r = bm.route_child_message(self.bot, "kuch bhi", 999)
        self.assertTrue(r["ai"])
        self.assertIsNone(r["text"])

    def test_ai_chat_off_default_reply(self):
        self.bot["ai_chat"] = False
        r = bm.route_child_message(self.bot, "kuch bhi", 999)
        self.assertFalse(r["ai"])
        self.assertIn("/help", r["text"])

    def test_stats_owner_only(self):
        r = bm.route_child_message(self.bot, "/stats", 111)
        self.assertIn("Users:", r["text"])
        r2 = bm.route_child_message(self.bot, "/stats", 999)
        self.assertIn("/help", r2["text"])


class TestAgentLoop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_batches_then_complete(self):
        calls = {"n": 0}

        async def fake_ai(messages):
            calls["n"] += 1
            if calls["n"] == 1:
                return json.dumps({
                    "actions": [
                        {"action": "create_command", "command": "/hello",
                         "text": "Hello dost!"},
                        {"action": "create_command", "command": "/bye",
                         "text": "Bye!"},
                    ],
                    "complete": False,
                    "note": "2 commands ban gaye",
                }), None
            return json.dumps({
                "actions": [{"action": "set_welcome", "text": "Welcome dost!"}],
                "complete": True,
                "note": "ho gaya!",
            }), None

        progress = []

        async def record(text):
            progress.append(text)

        result = await bm.run_agent_loop(
            self.store, self.bot["id"], "ek hello bot banao",
            fake_ai, on_progress=record,
        )
        self.assertTrue(result["completed"])
        self.assertEqual(result["steps"], 2)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["commands"]["/hello"]["text"], "Hello dost!")
        self.assertEqual(got["commands"]["/bye"]["text"], "Bye!")
        self.assertEqual(got["welcome"], "Welcome dost!")
        self.assertEqual(len(progress), 2)
        self.assertIn("2 commands", progress[0])

    async def test_step_cap_stops_runaway_loop(self):
        async def stubborn_ai(messages):
            return json.dumps({
                "actions": [{"action": "add_keyword", "word": "x",
                             "reply": "y"}],
                "complete": False,
                "note": "aur...",
            }), None

        result = await bm.run_agent_loop(
            self.store, self.bot["id"], "kabhi khatam mat karo",
            stubborn_ai,
        )
        self.assertFalse(result["completed"])
        self.assertEqual(result["steps"], bm.MAX_AGENT_STEPS)
        self.assertIsNone(result["error"])

    async def test_plain_complete_marker(self):
        async def marker_ai(messages):
            return "Sab kuch ban gaya, ab aage badho /complete", None

        result = await bm.run_agent_loop(
            self.store, self.bot["id"], "banao", marker_ai
        )
        self.assertTrue(result["completed"])
        self.assertEqual(result["steps"], 1)

    async def test_bad_action_reported_not_crash(self):
        async def bad_ai(messages):
            return json.dumps({
                "actions": [{"action": "create_command", "command": "nope",
                             "text": "x"}],
                "complete": True, "note": "done",
            }), None

        result = await bm.run_agent_loop(
            self.store, self.bot["id"], "banao", bad_ai
        )
        self.assertTrue(result["completed"])
        self.assertTrue(any("error" in a for a in result["applied"]))

    async def test_loop_progress_runs_on_main_loop(self):
        """Regression for the live crash: progress edits must run on the
        main event loop. The v1.1 loop ran inside asyncio.to_thread, so
        Pyrogram's edit_text bound to a worker thread's loop and raised
        'attached to a different loop' on the first progress edit."""
        main_loop = asyncio.get_running_loop()
        loops_seen = []
        calls = {"n": 0}

        async def fake_ai(messages):
            # Mimic the real handler: the blocking HTTP call runs in a
            # worker thread, one call at a time.
            await asyncio.to_thread(lambda: None)
            calls["n"] += 1
            if calls["n"] == 1:
                return json.dumps({
                    "actions": [{"action": "create_command",
                                 "command": "/hello", "text": "Hello!"}],
                    "complete": False, "note": "ek command bana",
                }), None
            return json.dumps({
                "actions": [], "complete": True, "note": "ho gaya!",
            }), None

        async def record(text):
            loops_seen.append(asyncio.get_running_loop() is main_loop)

        result = await bm.run_agent_loop(
            self.store, self.bot["id"], "banao",
            fake_ai, on_progress=record,
        )
        self.assertTrue(result["completed"])
        self.assertEqual(result["steps"], 2)
        self.assertEqual(len(loops_seen), 2)
        self.assertTrue(all(loops_seen))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["commands"]["/hello"]["text"], "Hello!")

    async def test_ai_error_stops_loop_honestly(self):
        async def failing_ai(messages):
            return None, "AI error 429"

        result = await bm.run_agent_loop(
            self.store, self.bot["id"], "banao", failing_ai,
        )
        self.assertFalse(result["completed"])
        self.assertEqual(result["steps"], 1)
        self.assertEqual(result["error"], "AI error 429")
        self.assertEqual(result["applied"], [])

    async def test_agent_error_message_shown_to_user(self):
        """An AI error must reach the user as a real error, never as a
        fake 'Bot ready' — the old ai_call appended /complete to errors."""

        class _FakeProgress:
            def __init__(self):
                self.edited = []

            async def edit_text(self, text, **_kw):
                self.edited.append(text)

        class _FakeClientMsg:
            def __init__(self):
                self.progress = _FakeProgress()
                self.replied = []

            async def reply_text(self, text, **_kw):
                self.replied.append(text)
                return self.progress

        def _failing_post(provider, model, messages):
            bm._AI_LAST_POST_ERROR = "AI error 429"
            return None

        old_key = os.environ.get("OPENROUTER_API_KEY")
        old_post = bm._ai_post
        os.environ["OPENROUTER_API_KEY"] = "sk-or-testkey123"
        bm._ai_post = _failing_post
        try:
            msg = _FakeClientMsg()
            await bm._run_agent_for_user(
                msg, self.store, {}, self.bot["id"], "banao")
        finally:
            bm._ai_post = old_post
            if old_key is None:
                os.environ.pop("OPENROUTER_API_KEY", None)
            else:
                os.environ["OPENROUTER_API_KEY"] = old_key
        shown = msg.progress.edited
        self.assertTrue(any("AI error 429" in t for t in shown))
        self.assertFalse(any("Bot ready" in t
                             for t in shown + msg.replied))

    def test_fenced_json_with_nested_objects(self):
        text = (
            "```json\n"
            '{"actions": [{"action": "create_command", "command": "/hi", '
            '"text": "Hi!", "buttons": [{"text": "Visit", '
            '"url": "https://example.com"}]}], "complete": false, '
            '"note": "ek command bana"}'
            "\n```"
        )
        actions, complete, note = bm.parse_agent_reply(text)
        self.assertFalse(complete)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["command"], "/hi")
        self.assertEqual(
            actions[0]["buttons"][0]["url"], "https://example.com")
        self.assertIn("ek command", note)

    def test_malformed_reply_tolerated(self):
        actions, complete, note = bm.parse_agent_reply("ye toota hua {{{ json")
        self.assertEqual(actions, [])
        self.assertFalse(complete)

    def test_apply_rejects_bad_command_and_bad_url(self):
        with self.assertRaises(ValueError):
            bm.apply_agent_action(self.store, self.bot["id"], {
                "action": "create_command", "command": "/BAD NAME",
                "text": "x"})
        res = bm.apply_agent_action(self.store, self.bot["id"], {
            "action": "create_command", "command": "/link", "text": "x",
            "buttons": [[{"text": "Bad", "url": "javascript:alert(1)"}]]})
        self.assertIn("ban gaya", res)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["commands"]["/link"]["buttons"], [])

    def test_bot_summary_has_full_details_for_edit(self):
        self.bot["commands"]["/hello"] = {"text": "Hello!", "buttons": []}
        summary = bm.bot_summary(self.bot)
        self.assertIn("/hello", summary)
        self.assertIn("Hello!", summary)
        self.assertIn("AI chat", summary)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestTokenVerify(unittest.TestCase):
    def test_valid_token(self):
        def fake_urlopen(req, timeout=15):
            return FakeResponse({"ok": True, "result": {
                "id": 123, "is_bot": True,
                "first_name": "My Bot", "username": "mybot"}})

        ok, name, username, err = bm.verify_bot_token(
            "123:ABC", urlopen=fake_urlopen)
        self.assertTrue(ok)
        self.assertEqual(name, "My Bot")
        self.assertEqual(username, "mybot")
        self.assertEqual(err, "")

    def test_invalid_token_http_error(self):
        def fake_urlopen(req, timeout=15):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized",
                                       {}, None)

        ok, name, username, err = bm.verify_bot_token(
            "bad-token", urlopen=fake_urlopen)
        self.assertFalse(ok)
        self.assertIn("Token", err)

    def test_non_bot_result_rejected(self):
        def fake_urlopen(req, timeout=15):
            return FakeResponse({"ok": True, "result": {
                "id": 1, "is_bot": False, "first_name": "Human"}})

        ok, _, _, _ = bm.verify_bot_token("123:ABC", urlopen=fake_urlopen)
        self.assertFalse(ok)


class TestNavigation(unittest.TestCase):
    def test_back_button_stack(self):
        nav = bm.NavStack()
        self.assertEqual(nav.current(), ("main", {}))
        nav.push("mybots")
        nav.push("manage", bot_id="abc")
        self.assertEqual(nav.current(), ("manage", {"bot_id": "abc"}))
        self.assertEqual(nav.back(), ("mybots", {}))
        self.assertEqual(nav.back(), ("main", {}))
        self.assertEqual(nav.back(), ("main", {}))  # stays at root

    def test_screens_render_and_back(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        nav = bm.NavStack()
        nav.push("mybots")
        text, kb = bm.screen_for(store, nav, 111)
        self.assertIn("My Bots", text)
        nav.push("manage", bot_id=bot["id"])
        text, kb = bm.screen_for(store, nav, 111)
        self.assertIn("Test Bot", text)
        self.assertIn("ON", text)
        nav.back()
        text, _ = bm.screen_for(store, nav, 111)
        self.assertIn("My Bots", text)

    def test_main_menu_has_buttons(self):
        kb = bm.main_menu_kb()
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn("🆕 New Bot", labels)
        self.assertIn("🤖 My Bots", labels)

    def test_manage_keyboard_has_back(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        kb = bm.manage_kb(bot)
        callbacks = [b.callback_data for row in kb.inline_keyboard
                     for b in row]
        self.assertIn("back", callbacks)
        self.assertIn(f"toggle:{bot['id']}", callbacks)
        self.assertIn(f"edit:{bot['id']}", callbacks)
        self.assertIn(f"logs:{bot['id']}", callbacks)
        self.assertIn(f"del:{bot['id']}", callbacks)


class TestTemplates(unittest.TestCase):
    def test_ai_chat_template(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        self.assertTrue(bm.apply_template(bot, "ai_chat"))
        self.assertTrue(bot["ai_chat"])
        self.assertIn("AI dost", bot["welcome"])
        self.assertIn("/start", bot["commands"])

    def test_welcome_template(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        self.assertTrue(bm.apply_template(bot, "welcome"))
        self.assertIn("/rules", bot["commands"])

    def test_filestore_template(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        self.assertTrue(bm.apply_template(bot, "filestore"))
        self.assertIn("/files", bot["commands"])

    def test_unknown_template(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        self.assertFalse(bm.apply_template(bot, "nope"))


class TestNoSecretsInCode(unittest.TestCase):
    def test_no_hardcoded_keys(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "bot.py")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        # A real key has many chars AFTER the prefix; the bare prefix
        # strings are only format checks (_AI_KEY_PREFIXES) and are fine.
        self.assertIsNone(re.search(r"sk-or-[A-Za-z0-9]{8,}", src))
        self.assertIsNone(re.search(r"gsk_[A-Za-z0-9]{8,}", src))
        self.assertIsNone(re.search(r"AIza[A-Za-z0-9_\-]{10,}", src))
        self.assertNotIn("123456:ABC", src)


class TestOwnerPanel(unittest.TestCase):
    OWNER = 7966027018  # default OWNER_ID in bot.py

    def setUp(self):
        self.store, _ = _make_store()

    def _callbacks(self, kb):
        return [b.callback_data for row in kb.inline_keyboard for b in row]

    def test_is_owner(self):
        self.assertTrue(bm.is_owner(self.OWNER))
        self.assertFalse(bm.is_owner(111))
        self.assertFalse(bm.is_owner(0))

    def test_main_menu_panel_button_owner_only(self):
        self.assertIn("panel", self._callbacks(bm.main_menu_kb(self.OWNER)))
        self.assertNotIn("panel", self._callbacks(bm.main_menu_kb(111)))
        self.assertNotIn("panel", self._callbacks(bm.main_menu_kb()))

    def test_panel_screens_block_non_owner(self):
        nav = bm.NavStack()
        nav.push("panel")
        text, _ = bm.screen_for(self.store, nav, 111)
        self.assertIn("owner", text.lower())
        text, kb = bm.screen_for(self.store, nav, self.OWNER)
        self.assertIn("Owner Panel", text)
        self.assertIn("panel_dashboard", self._callbacks(kb))
        nav.push("panel_dashboard")
        text, _ = bm.screen_for(self.store, nav, 111)
        self.assertIn("owner", text.lower())

    def test_dashboard_counts(self):
        b1 = _make_bot(self.store, owner=111)
        b2 = _make_bot(self.store, owner=222)
        _make_bot(self.store, owner=222)
        b2["on"] = False
        b1["msg_count"] = 10
        b2["msg_count"] = 5
        self.store.set_bot(b2)
        s = bm.dashboard_stats(self.store)
        self.assertEqual(s["total_users"], 2)
        self.assertEqual(s["total_bots"], 3)
        self.assertEqual(s["active_bots"], 2)
        self.assertEqual(s["total_messages"], 15)

    def test_dashboard_empty(self):
        self.assertEqual(bm.dashboard_stats(self.store), {
            "total_users": 0, "total_bots": 0,
            "active_bots": 0, "total_messages": 0})

    def test_maintenance_toggle_blocks_newbot(self):
        self.assertTrue(bm.is_newbot_allowed(self.store, 111))
        self.store.set_setting("maintenance", True)
        self.assertFalse(bm.is_newbot_allowed(self.store, 111))
        self.assertTrue(bm.is_newbot_allowed(self.store, self.OWNER))
        self.store.set_setting("maintenance", False)
        self.assertTrue(bm.is_newbot_allowed(self.store, 111))

    def test_broadcast_recipients(self):
        self.assertEqual(bm.broadcast_recipients(self.store), [])
        _make_bot(self.store, owner=111)
        _make_bot(self.store, owner=222)
        self.assertEqual(
            sorted(bm.broadcast_recipients(self.store)), [111, 222])

    def test_master_log_caps_at_20(self):
        for i in range(25):
            bm.log_master_event(self.store, f"event {i}")
        entries = self.store.data["master_log"]
        self.assertEqual(len(entries), 20)
        self.assertEqual(entries[0]["event"], "event 5")
        self.assertEqual(entries[-1]["event"], "event 24")

    def test_ai_model_picker(self):
        # Default is "auto" (plain list order, Chulbuli-style).
        self.assertEqual(self.store.get_ai_model(), "auto")
        model_id = bm.AI_MODELS[1]["id"]
        self.assertTrue(self.store.set_ai_model(model_id))
        self.assertEqual(self.store.get_ai_model(), model_id)
        self.assertFalse(self.store.set_ai_model("no-such-model"))
        self.assertEqual(self.store.get_ai_model(), model_id)
        # "auto" is a valid pick too.
        self.assertTrue(self.store.set_ai_model("auto"))
        self.assertEqual(self.store.get_ai_model(), "auto")

    def test_default_model_is_in_picker(self):
        # The configured default is "auto" (plain list order) — it must
        # be a valid pick, and the Owner Panel shows it as Auto.
        self.assertEqual(bm.OPENROUTER_MODEL, "auto")
        self.assertTrue(self.store.set_ai_model("auto"))
        self.assertEqual(self.store.get_ai_model(), "auto")

    def test_no_dead_model_ids_in_openrouter_list(self):
        # Ids that left the 2026-12-09 live free list must not appear
        # anywhere in the OpenRouter list or picker — they 404 now.
        dead = {
            "baidu/ernie-5.5-flash-preview:free",
            "dots-studio/dots-3-note-preview:free",
            "cohere/north-mini-code:free",
            "recursive/flint-v1.0:free",
            "openrouter/free",
        }
        ids = [m["id"] for m in bm.AI_MODELS]
        self.assertFalse(dead & set(ids))
        self.assertFalse(dead & set(bm.AI_PROVIDERS["openrouter"]["models"]))
        self.assertEqual(len(ids), 10)

    def test_stale_saved_model_falls_back_to_default(self):
        # A model saved from the old picker (no longer served free)
        # must not 404 forever — it falls back to "auto" (list order).
        # "openrouter/free" was the v1.1.2 default and is gone from the
        # live list now, so it is the perfect stale example.
        self.store.set_setting("ai_model", "openrouter/free")
        self.assertEqual(self.store.get_ai_model(), "auto")

    def test_ai_model_and_settings_persist_across_reload(self):
        self.store.set_ai_model(bm.AI_MODELS[2]["id"])
        self.store.set_setting("maintenance", True)
        reloaded = bm.Store(self.store.path)
        self.assertEqual(reloaded.get_ai_model(), bm.AI_MODELS[2]["id"])
        self.assertTrue(reloaded.get_setting("maintenance"))

    def test_ai_key_status(self):
        old = {k: os.environ.get(k) for k in
               ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")}
        try:
            # Valid-format fake keys (never real keys) show as Set,
            # and the value itself never appears in the output.
            os.environ["OPENROUTER_API_KEY"] = "sk-or-testkey123"
            self.assertIn("Set", bm.ai_key_status())
            self.assertNotIn("sk-or-testkey123", bm.ai_key_status())
            os.environ["GROQ_API_KEY"] = "gsk_testkey123"
            self.assertIn("Set", bm.ai_key_status("groq"))
            os.environ["GEMINI_API_KEY"] = "AIzaTestKey1234567890"
            self.assertIn("Set", bm.ai_key_status("gemini"))
            # A key in the WRONG format is ignored → Not set.
            os.environ["OPENROUTER_API_KEY"] = "sk-test"
            self.assertIn("Not set", bm.ai_key_status())
            os.environ["OPENROUTER_API_KEY"] = ""
            self.assertIn("Not set", bm.ai_key_status())
            os.environ.pop("OPENROUTER_API_KEY", None)
            self.assertIn("Not set", bm.ai_key_status())
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_ai_prompt_default_change_reset(self):
        self.assertEqual(self.store.get_ai_prompt_default(),
                         bm.DEFAULT_AI_PROMPT)
        self.store.set_ai_prompt_default("Custom prompt yahan.")
        self.assertEqual(self.store.get_ai_prompt_default(),
                         "Custom prompt yahan.")
        self.store.reset_ai_prompt_default()
        self.assertEqual(self.store.get_ai_prompt_default(),
                         bm.DEFAULT_AI_PROMPT)

    def test_panel_ai_screen_shows_model_and_key(self):
        nav = bm.NavStack()
        nav.push("panel_ai")
        text, kb = bm.screen_for(self.store, nav, self.OWNER)
        self.assertIn(self.store.get_ai_model(), text)
        self.assertIn("API key:", text)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("System prompt" in l for l in labels))
        self.assertIn("back", self._callbacks(kb))

    def test_panel_bot_screen_owner_override_buttons(self):
        bot = _make_bot(self.store, owner=222)
        nav = bm.NavStack()
        nav.push("panel_bot", bot_id=bot["id"])
        text, kb = bm.screen_for(self.store, nav, self.OWNER)
        self.assertIn("Test Bot", text)
        callbacks = self._callbacks(kb)
        self.assertIn(f"panel_bot_toggle:{bot['id']}", callbacks)
        self.assertIn(f"panel_bot_del:{bot['id']}", callbacks)
        self.assertIn("back", callbacks)

    def test_panel_users_and_bots_screens(self):
        _make_bot(self.store, owner=111)
        nav = bm.NavStack()
        nav.push("panel_users")
        _, kb = bm.screen_for(self.store, nav, self.OWNER)
        self.assertIn("panel_user:111", self._callbacks(kb))
        nav.push("panel_bots")
        _, kb = bm.screen_for(self.store, nav, self.OWNER)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Test Bot" in l for l in labels))

    def test_panel_kb_has_back_on_every_screen(self):
        # Every panel screen renders a Back button.
        nav = bm.NavStack()
        for screen in ("panel", "panel_dashboard", "panel_users",
                       "panel_bots", "panel_ai", "panel_broadcast",
                       "panel_logs", "panel_maint"):
            nav.reset()
            nav.push(screen)
            _, kb = bm.screen_for(self.store, nav, self.OWNER)
            self.assertIn("back", self._callbacks(kb), screen)


class TestAIChain(unittest.IsolatedAsyncioTestCase):
    """Chulbuli's provider/model chain (ported v1.1.2): model fallback,
    provider fallback, keyless providers skipped, quality gate, exact
    picker lists. The HTTP layer is faked by patching bm._ai_post."""

    _KEY_ENV = ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")

    def setUp(self):
        self.store, _ = _make_store()
        self._old_env = {k: os.environ.get(k) for k in self._KEY_ENV}
        self._old_post = bm._ai_post
        bm._AI_LAST_429.clear()
        bm._AI_LAST_POST_ERROR = ""

    def tearDown(self):
        bm._ai_post = self._old_post
        bm._AI_LAST_429.clear()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _set_keys(self, **keys):
        for k in self._KEY_ENV:
            os.environ.pop(k, None)
        os.environ.update(keys)

    def _msgs(self):
        return [{"role": "user", "content": "hi"}]

    async def test_chain_order_model_fallback(self):
        """404 on the first model falls through to the second and wins."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        calls = []

        def fake_post(provider, model, messages):
            calls.append((provider, model))
            if model == "google/gemma-4-31b-it:free":
                bm._AI_LAST_POST_ERROR = "AI error 404"
                return None
            return "hello dost, kya haal hai?"

        bm._ai_post = fake_post
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertIsNone(err)
        self.assertEqual(content, "hello dost, kya haal hai?")
        self.assertEqual(calls[0],
                         ("openrouter", "google/gemma-4-31b-it:free"))
        self.assertEqual(calls[1],
                         ("openrouter", "google/gemma-4-26b-a4b-it:free"))

    async def test_provider_fallback_openrouter_to_groq(self):
        """OpenRouter all-models-fail falls through to Groq and wins."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123",
                       GROQ_API_KEY="gsk_testkey123")
        calls = []

        def fake_post(provider, model, messages):
            calls.append((provider, model))
            if provider == "openrouter":
                bm._AI_LAST_POST_ERROR = "AI error 429"
                return None
            return "groq se jawab, sab badhiya!"

        bm._ai_post = fake_post
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertIsNone(err)
        self.assertEqual(content, "groq se jawab, sab badhiya!")
        providers = [p for p, _ in calls]
        # All 10 live OpenRouter models fail first, then Groq wins.
        self.assertEqual(providers[:10], ["openrouter"] * 10)
        self.assertEqual(calls[10], ("groq", "openai/gpt-oss-120b"))

    async def test_keyless_providers_never_called(self):
        """Only OpenRouter has a key — Groq/Gemini are never called."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        calls = []
        bm._ai_post = lambda p, m, msgs: calls.append((p, m)) or "hi dost!"
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertEqual(content, "hi dost!")
        self.assertIsNone(err)
        self.assertTrue(calls)
        self.assertTrue(all(p == "openrouter" for p, _ in calls))

    async def test_no_keys_at_all_honest_error_no_calls(self):
        """No key anywhere: honest error, zero HTTP calls."""
        self._set_keys()
        calls = []
        bm._ai_post = lambda p, m, msgs: calls.append((p, m)) or "x"
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertIsNone(content)
        self.assertIn("koi AI key nahi hai", err)
        self.assertEqual(calls, [])

    async def test_wrong_format_key_ignored(self):
        """A key in the wrong format is ignored — never sent, no calls."""
        self._set_keys(OPENROUTER_API_KEY="sk-test")
        calls = []
        bm._ai_post = lambda p, m, msgs: calls.append((p, m)) or "x"
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertIsNone(content)
        self.assertIn("key ka format galat hai", err)
        self.assertEqual(calls, [])

    async def test_bad_replies_rejected_next_model_tried(self):
        """Empty + confused-rambling replies are rejected; the next model
        is tried and its good reply is accepted."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        calls = []
        replies = [
            None,  # empty (real _ai_post returns None for empty content)
            "Mmm, okay, wait no — I'm getting confused now, what were "
            "we talking about?",
            "hello dost! sab badhiya, tum batao?",
        ]

        def fake_post(provider, model, messages):
            calls.append((provider, model))
            if replies[0] is None:
                bm._AI_LAST_POST_ERROR = "error"
            return replies.pop(0)

        bm._ai_post = fake_post
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertIsNone(err)
        self.assertEqual(content, "hello dost! sab badhiya, tum batao?")
        self.assertEqual(len(calls), 3)

    async def test_refusal_falls_through(self):
        """A model refusal is rejected and the next model is tried."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        replies = ["I'm sorry, but I can't help with that.",
                   "arre haan, batao kya chahiye?"]

        def fake_post(provider, model, messages):
            return replies.pop(0)

        bm._ai_post = fake_post
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertEqual(content, "arre haan, batao kya chahiye?")
        self.assertIsNone(err)

    async def test_picker_lists_match_live_free_list(self):
        """Provider/model lists: Groq + Gemini stay Chulbuli's exact
        lists; OpenRouter is the 2026-12-09 live free list (10 ids)."""
        self.assertEqual(bm.AI_PROVIDER_ORDER,
                         ["openrouter", "groq", "gemini"])
        self.assertEqual(bm.AI_PROVIDERS["openrouter"]["models"], [
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "nvidia/nemotron-3.5-lightning:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "particle-ai/particle-1:free",
            "recursive/flint-v1.1:free",
            "meta/muse-ember-1.1:free",
            "liquid/lfm-3-1.7b:free",
        ])
        self.assertEqual(bm.AI_PROVIDERS["groq"]["models"], [
            "openai/gpt-oss-120b", "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b", "allam-2-7b",
        ])
        self.assertEqual(bm.AI_PROVIDERS["gemini"]["models"], [
            "gemini-3.8-flash", "gemini-4-hydrogen",
            "gemini-3.6-flash", "gemini-3-flash-preview",
            "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
            "gemini-2.5-flash-lite",
        ])
        # The openrouter picker shows the same ids, in the same order.
        self.assertEqual([m["id"] for m in bm.AI_MODELS],
                         bm.AI_PROVIDERS["openrouter"]["models"])

    async def test_provider_picker_drives_chain(self):
        """Picked provider goes first; picked model goes first within it."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123",
                       GROQ_API_KEY="gsk_testkey123")
        self.assertTrue(self.store.set_ai_provider("groq"))
        calls = []
        bm._ai_post = lambda p, m, msgs: calls.append((p, m)) or "hi dost!"
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertEqual(content, "hi dost!")
        self.assertEqual(calls[0], ("groq", "openai/gpt-oss-120b"))
        self.assertFalse(self.store.set_ai_provider("nope"))
        # Picked model first within its provider.
        self.assertTrue(self.store.set_ai_model("openai/gpt-oss-20b"))
        calls.clear()
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertEqual(calls[0], ("groq", "openai/gpt-oss-20b"))

    async def test_429_cooldown_skips_model(self):
        """A model that 429'd is skipped for 60s instead of retried."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        bm._AI_LAST_429["google/gemma-4-31b-it:free"] = time.time()
        calls = []
        bm._ai_post = lambda p, m, msgs: calls.append((p, m)) or "hi dost!"
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertEqual(content, "hi dost!")
        self.assertNotIn(("openrouter", "google/gemma-4-31b-it:free"), calls)
        self.assertEqual(calls[0],
                         ("openrouter", "google/gemma-4-26b-a4b-it:free"))

    async def test_agent_gate_rejects_plain_reply_tries_next(self):
        """Agent chain: a plain non-JSON reply (no /complete) is rejected
        and the next model is tried; a valid JSON batch is accepted."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        calls = []
        replies = [
            "haan, main tumhara bot bana dunga, bas batao kaisa chahiye",
            json.dumps({"actions": [{"action": "set_welcome",
                                     "text": "Welcome dost!"}],
                        "complete": True, "note": "ho gaya!"}),
        ]

        def fake_post(provider, model, messages):
            calls.append((provider, model))
            return replies.pop(0)

        bm._ai_post = fake_post
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               agent=True)
        self.assertIsNone(err)
        self.assertIn("set_welcome", content)
        self.assertEqual(len(calls), 2)

    async def test_total_failure_returns_last_real_error(self):
        """Every model fails: the last real error is returned honestly,
        never a fake success."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")

        def _all_fail(provider, model, messages):
            bm._AI_LAST_POST_ERROR = "429 (free limit)"
            return None

        bm._ai_post = _all_fail
        content, err = await bm.ai_chain_reply(self._msgs(), self.store,
                                               user_text="hi")
        self.assertIsNone(content)
        self.assertIn("OpenRouter", err)
        self.assertIn("429", err)

    async def test_agent_loop_via_chain_builds_bot(self):
        """End to end: _run_agent_for_user uses the chain; a valid JSON
        batch builds the command and the user sees progress + Bot ready."""
        self._set_keys(OPENROUTER_API_KEY="sk-or-testkey123")
        replies = [
            json.dumps({"actions": [{"action": "create_command",
                                     "command": "/hello",
                                     "text": "Hello dost!"}],
                        "complete": False, "note": "ek command bana"}),
            json.dumps({"actions": [], "complete": True,
                        "note": "ho gaya!"}),
        ]
        bm._ai_post = lambda p, m, msgs: replies.pop(0)

        class _FakeProgress:
            def __init__(self):
                self.edited = []

            async def edit_text(self, text, **_kw):
                self.edited.append(text)

        class _FakeClientMsg:
            def __init__(self):
                self.progress = _FakeProgress()

            async def reply_text(self, text, **_kw):
                return self.progress

        bot = _make_bot(self.store)
        msg = _FakeClientMsg()
        await bm._run_agent_for_user(msg, self.store, {}, bot["id"],
                                     "ek hello bot banao")
        got = self.store.get_bot(bot["id"])
        self.assertEqual(got["commands"]["/hello"]["text"], "Hello dost!")
        shown = msg.progress.edited
        self.assertTrue(any("Bot ready" in t for t in shown))
        self.assertTrue(any("Step 1" in t for t in shown))

    def test_panel_model_callback_data_under_64_bytes(self):
        """Telegram caps callback_data at 64 bytes — the longest model
        id must still fit with the panel_model: prefix."""
        for cfg in bm.AI_PROVIDERS.values():
            for model_id in cfg["models"]:
                data = f"panel_model:{model_id}"
                self.assertLess(len(data.encode("utf-8")), 64, data)
        for p in bm.AI_PROVIDER_ORDER:
            self.assertLess(len(f"panel_provider:{p}".encode("utf-8")), 64)


class TestAsyncLifecycle(unittest.TestCase):
    def test_child_lifecycle_must_be_awaited(self):
        # Regression: Pyrogram 2.0.106 start()/stop() return a coroutine
        # when the loop is running — calling them without await silently
        # does nothing, so the child bots would never start.
        import asyncio
        self.assertTrue(asyncio.iscoroutinefunction(bm.start_child))
        self.assertTrue(asyncio.iscoroutinefunction(bm.stop_child))
        self.assertTrue(asyncio.iscoroutinefunction(bm.amain))


# --------------------------------------------------------------------------
# v1.1.4 regression tests (live bugs reported 2026-12-09 03:42-03:44 IST)
# --------------------------------------------------------------------------

from types import SimpleNamespace

from pyrogram import Client


class _FakeUser:
    def __init__(self, user_id):
        self.id = user_id


class _FakeMessage:
    """Stands in for a pyrogram Message when driving handlers directly."""

    def __init__(self, user_id=111, text=""):
        self.from_user = _FakeUser(user_id)
        self.text = text
        self.replied = []    # [(text, reply_markup)]
        self.edited = []     # [(text, reply_markup)]
        self.documents = []  # [(path, caption)]
        self.reply_to_message = None
        self.document = None

    async def reply_text(self, text, reply_markup=None, **_kw):
        self.replied.append((text, reply_markup))
        return self

    async def edit_text(self, text, reply_markup=None, **_kw):
        self.edited.append((text, reply_markup))
        return self

    async def reply_document(self, path, caption=None, **_kw):
        self.documents.append((path, caption))
        return self


class _FakeQuery:
    def __init__(self, user_id, data, message=None):
        self.from_user = _FakeUser(user_id)
        self.data = data
        self.message = message or _FakeMessage(user_id)
        self.answered = []

    async def answer(self, text=None, show_alert=False, **_kw):
        self.answered.append((text, show_alert))


def _kb_callbacks(kb):
    if kb is None:
        return []
    return [b.callback_data for row in kb.inline_keyboard for b in row]


class _MasterHarness:
    """Drives register_master_handlers with fake Telegram objects, so a
    whole button/text flow can be tested without the network."""

    def __init__(self, store, user_id=111):
        self.store = store
        self.user_id = user_id
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        bm.STORE = store
        bm.SESSIONS = {}
        self.app = Client("test-master", api_id=123, api_hash="abc",
                          bot_token="1:abc", in_memory=True)

    async def __aenter__(self):
        bm.register_master_handlers(self.app)
        await asyncio.sleep(0.1)  # let Dispatcher.add_handler tasks run
        self.cbs = {}
        for handlers in self.app.dispatcher.groups.values():
            for h in handlers:
                self.cbs[h.callback.__name__] = h.callback
        return self

    async def __aexit__(self, *exc):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        return False

    def sess(self):
        return bm.get_session(self.user_id)

    async def callback(self, data, message=None):
        q = _FakeQuery(self.user_id, data, message)
        await self.cbs["_callbacks"](None, q)
        return q

    async def text(self, text):
        msg = _FakeMessage(self.user_id, text=text)
        await self.cbs["_texts"](None, msg)
        return msg


class TestV114EditFlow(unittest.IsolatedAsyncioTestCase):
    """Bug A: Edit must open the Edit flow, never the New Bot flow."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["on"] = False  # so edit-mode never tries start_child
        self.store.set_bot(self.bot)

    async def test_edit_opens_edit_screen_not_newbot(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"edit:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "edit")
            text, kb = q.message.edited[-1]
            self.assertIn("Edit:", text)
            callbacks = _kb_callbacks(kb)
            self.assertIn("edit_done", callbacks)
            self.assertNotIn("finish", callbacks)
            self.assertNotIn("token", text.lower())

    async def test_finish_in_edit_mode_never_asks_for_token(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"edit:{self.bot['id']}")
            q = await h.callback("finish")
            self.assertEqual(h.sess()["mode"], "idle")
            texts = [t for t, _ in q.message.edited]
            self.assertFalse(any("API token" in t for t in texts))
            # Back on the manage screen, not in a token flow.
            self.assertIn("Test Bot", texts[-1])

    async def test_edit_done_returns_to_manage(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"edit:{self.bot['id']}")
            q = await h.callback("edit_done")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIsNone(h.sess()["bot_id"])
            self.assertIn("Test Bot", q.message.edited[-1][0])

    async def test_edit_text_uses_done_not_finish(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"edit:{self.bot['id']}")

            async def fake_chain(messages, store, user_text="", agent=False):
                return json.dumps({
                    "actions": [{"action": "create_command",
                                 "command": "/hello", "text": "Hello!"}],
                    "complete": True, "note": "ho gaya!",
                }), None

            old = bm.ai_chain_reply
            bm.ai_chain_reply = fake_chain
            try:
                msg = await h.text("ek /hello command add karo")
            finally:
                bm.ai_chain_reply = old
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["commands"]["/hello"]["text"], "Hello!")
            shown = [t for t, _ in msg.edited] + [t for t, _ in msg.replied]
            self.assertTrue(any("Done" in t for t in shown))
            self.assertFalse(any("Finish" in t for t in shown))


class TestV114TwoPhaseFlow(unittest.IsolatedAsyncioTestCase):
    """Bug C: details first, build ONLY after Finish."""

    def setUp(self):
        self.store, _ = _make_store()

    async def test_desc_messages_create_zero_commands(self):
        async with _MasterHarness(self.store) as h:
            await h.callback("custom")
            self.assertEqual(h.sess()["mode"], "desc")
            m1 = await h.text("mera bot ek hello bot hai")
            m2 = await h.text("usme /joke command bhi ho")
            # No draft bot exists yet — nothing was built.
            self.assertEqual(self.store.data["bots"], {})
            self.assertIn("hello bot", h.sess()["desc"])
            self.assertIn("/joke", h.sess()["desc"])
            for m in (m1, m2):
                texts = [t for t, _ in m.replied]
                self.assertTrue(
                    any("Details note kar li" in t for t in texts))
                callbacks = []
                for _, kb in m.replied:
                    callbacks += _kb_callbacks(kb)
                self.assertIn("finish", callbacks)

    async def test_finish_builds_from_collected_spec(self):
        async with _MasterHarness(self.store) as h:
            await h.callback("custom")
            await h.text("ek hello bot banao")
            await h.text("usme /joke command ho")

            async def fake_chain(messages, store, user_text="", agent=False):
                return json.dumps({
                    "actions": [
                        {"action": "create_command", "command": "/hello",
                         "text": "Hello dost!"},
                        {"action": "create_command", "command": "/joke",
                         "text": "Ek joke suno!"},
                    ],
                    "complete": True, "note": "ho gaya!",
                }), None

            old = bm.ai_chain_reply
            bm.ai_chain_reply = fake_chain
            try:
                q = await h.callback("finish")
            finally:
                bm.ai_chain_reply = old
            self.assertEqual(h.sess()["mode"], "token")
            bots = list(self.store.data["bots"].values())
            self.assertEqual(len(bots), 1)
            self.assertEqual(bots[0]["commands"]["/hello"]["text"],
                             "Hello dost!")
            self.assertEqual(bots[0]["commands"]["/joke"]["text"],
                             "Ek joke suno!")
            # The token prompt follows the build.
            self.assertIn("API token", q.message.edited[-1][0])
            shown = [t for t, _ in q.message.edited]
            self.assertTrue(any("Bot ready" in t for t in shown))

    async def test_finish_with_empty_desc_builds_nothing(self):
        async with _MasterHarness(self.store) as h:
            await h.callback("custom")
            q = await h.callback("finish")
            self.assertEqual(h.sess()["mode"], "desc")
            self.assertEqual(self.store.data["bots"], {})
            self.assertIn("Pehle AI ko batao", q.message.edited[-1][0])

    async def test_ai_template_without_key_builds_ai_off(self):
        async with _MasterHarness(self.store) as h:
            await h.callback("tpl:ai_chat")
            await h.text("mera bot ek ai dost hai")

            async def fake_chain(messages, store, user_text="", agent=False):
                return json.dumps({"actions": [], "complete": True,
                                   "note": "ho gaya!"}), None

            old = bm.ai_chain_reply
            bm.ai_chain_reply = fake_chain
            try:
                q = await h.callback("finish")
            finally:
                bm.ai_chain_reply = old
            bots = list(self.store.data["bots"].values())
            self.assertEqual(len(bots), 1)
            self.assertFalse(bots[0]["ai_chat"])
            self.assertIn("openrouter.ai/keys", q.message.edited[-1][0])


class TestV114PerBotAIKey(unittest.TestCase):
    """Bug B: child AI uses ONLY the owner's own per-bot key."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_bot_ai_key_format(self):
        self.assertEqual(bm.bot_ai_key(self.bot), "")
        self.bot["ai_keys"] = {"openrouter": "sk-or-abc123"}
        self.assertEqual(bm.bot_ai_key(self.bot), "sk-or-abc123")
        self.bot["ai_keys"] = {"openrouter": "sk-wrong"}
        self.assertEqual(bm.bot_ai_key(self.bot), "")
        self.assertIn("Not set", bm.bot_ai_key_status(self.bot))
        self.bot["ai_keys"] = {"openrouter": "sk-or-abc123"}
        self.assertIn("Set", bm.bot_ai_key_status(self.bot))
        self.assertNotIn("sk-or-abc123", bm.bot_ai_key_status(self.bot))

    def test_set_bot_ai_key_saves_and_never_echoes(self):
        ok, info = bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                                     "sk-or-testkey123")
        self.assertTrue(ok)
        self.assertNotIn("sk-or-testkey123", info)
        reloaded = bm.Store(self.path)
        self.assertEqual(
            reloaded.get_bot(self.bot["id"])["ai_keys"]["openrouter"],
            "sk-or-testkey123")
        ok, info = bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                                     "not-a-key")
        self.assertFalse(ok)
        self.assertIn("format", info)
        ok, _ = bm.set_bot_ai_key(self.store, self.bot, "openrouter", "")
        self.assertTrue(ok)
        self.assertEqual(bm.bot_ai_key(self.bot), "")

    def test_apply_agent_set_ai_chat_needs_own_key(self):
        res = bm.apply_agent_action(self.store, self.bot["id"], {
            "action": "set_ai_chat", "on": True})
        self.assertIn("key", res)
        self.assertFalse(self.store.get_bot(self.bot["id"])["ai_chat"])
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testkey123")
        res = bm.apply_agent_action(self.store, self.bot["id"], {
            "action": "set_ai_chat", "on": True})
        self.assertIn("ON", res)
        self.assertTrue(self.store.get_bot(self.bot["id"])["ai_chat"])

    def test_manage_keyboard_has_ai_key_button(self):
        kb = bm.manage_kb(self.bot)
        callbacks = [b.callback_data for row in kb.inline_keyboard
                     for b in row]
        self.assertIn(f"aikey:{self.bot['id']}", callbacks)
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _ = bm.screen_for(self.store, nav, 111)
        self.assertIn("AI key: Not set", text)
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testkey123")
        text, _ = bm.screen_for(self.store, nav, 111)
        self.assertIn("AI key: Set", text)


class TestV114ChildAIChain(unittest.IsolatedAsyncioTestCase):
    """Bug B: the child chain never touches the master's keys."""

    _KEY_ENV = ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self._old_env = {k: os.environ.get(k) for k in self._KEY_ENV}
        self._old_post = bm._ai_post
        self._old_post_with_key = bm._ai_post_with_key
        bm._AI_LAST_429.clear()

    def tearDown(self):
        bm._ai_post = self._old_post
        bm._ai_post_with_key = self._old_post_with_key
        bm._AI_LAST_429.clear()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _msgs(self):
        return [{"role": "user", "content": "hi"}]

    async def test_no_per_bot_key_master_key_not_used(self):
        # The master HAS valid keys — the child chain must still not
        # call anything and must ask for the owner's key.
        os.environ["OPENROUTER_API_KEY"] = "sk-or-masterkey123"
        os.environ["GROQ_API_KEY"] = "gsk_masterkey123"
        calls = []
        bm._ai_post_with_key = lambda p, m, msgs, k, max_tokens=800, temperature=0.7: \
            calls.append((p, m, k)) or "x"
        bm._ai_post = lambda p, m, msgs: \
            calls.append(("MASTER", p, m)) or "x"
        content, err = await bm.child_ai_chain_reply(
            self.bot, self._msgs(), user_text="hi")
        self.assertIsNone(content)
        self.assertIn("AI key", err)
        self.assertEqual(calls, [])

    async def test_per_bot_key_used_not_master_key(self):
        os.environ["OPENROUTER_API_KEY"] = "sk-or-masterkey123"
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-ownerkey456")
        calls = []

        def fake_post_with_key(provider, model, messages, key,
                               max_tokens=800, temperature=0.7):
            calls.append((provider, model, key))
            return "hello dost, kya haal hai?"

        def fail_master_post(provider, model, messages):
            raise AssertionError(
                "master _ai_post must not be called for a child")

        bm._ai_post_with_key = fake_post_with_key
        bm._ai_post = fail_master_post
        content, err = await bm.child_ai_chain_reply(
            self.bot, self._msgs(), user_text="hi")
        self.assertIsNone(err)
        self.assertEqual(content, "hello dost, kya haal hai?")
        self.assertTrue(calls)
        self.assertTrue(all(k == "sk-or-ownerkey456"
                            for _, _, k in calls))
        self.assertNotIn("sk-or-masterkey123",
                         [k for _, _, k in calls])


class TestV114DuplicateReplies(unittest.IsolatedAsyncioTestCase):
    """Bug D: one message -> one reply. Handlers once, one live client
    per token, pending updates dropped on start."""

    def setUp(self):
        self.store, _ = _make_store()
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        bm.STORE = self.store
        bm.SESSIONS = {}

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions

    @staticmethod
    def _handler_count(app):
        return sum(len(v) for v in app.dispatcher.groups.values())

    async def test_master_handlers_registered_once(self):
        app = Client("t-master", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm.register_master_handlers(app)
        await asyncio.sleep(0.1)
        first = self._handler_count(app)
        self.assertGreater(first, 0)
        bm.register_master_handlers(app)
        await asyncio.sleep(0.1)
        self.assertEqual(self._handler_count(app), first)

    async def test_child_handlers_registered_once(self):
        app = Client("t-child", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, "b1")
        await asyncio.sleep(0.1)
        first = self._handler_count(app)
        self.assertEqual(first, 4)  # welcome + goodbye + route + quick buttons
        bm._register_child_handlers(app, "b1")
        await asyncio.sleep(0.1)
        self.assertEqual(self._handler_count(app), first)

    async def test_two_concurrent_starts_leave_one_live_client(self):
        old_client = bm.Client
        old_env = {k: os.environ.get(k) for k in ("API_ID", "API_HASH")}
        os.environ["API_ID"] = "123"
        os.environ["API_HASH"] = "abc"
        created = []

        class _FakeChildClient:
            def __init__(self, *a, **kw):
                self.started = False
                self.stopped = False
                created.append(self)

            def on_message(self, *a, **kw):
                def deco(fn):
                    return fn
                return deco

            def on_callback_query(self, *a, **kw):
                def deco(fn):
                    return fn
                return deco

            async def start(self):
                await asyncio.sleep(0)  # yield: force the race open
                self.started = True

            async def stop(self):
                self.stopped = True
                self.started = False

            async def invoke(self, *a, **kw):
                class _State:
                    pts = 1
                    date = 0
                    qts = 0
                return _State()

            @property
            def dispatcher(self):
                class _D:
                    pass
                d = _D()
                d.updates_queue = asyncio.Queue()
                return d

        bm.Client = _FakeChildClient
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()
        bot = _make_bot(self.store)
        try:
            await asyncio.gather(
                bm.start_child(bot), bm.start_child(bot))
            running = [c for c in created if c.started and not c.stopped]
            self.assertEqual(len(running), 1)
            self.assertEqual(len(bm.CHILD_CLIENTS), 1)
            self.assertIs(bm.CHILD_CLIENTS[bot["id"]], running[0])
        finally:
            bm.Client = old_client
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    async def test_drop_pending_updates_drains_queue(self):
        class _FakeDropClient:
            def __init__(self):
                self.invoked = []
                self.queue = asyncio.Queue()

            async def invoke(self, call):
                self.invoked.append(call)

                class _State:
                    pts = 42
                    date = 123
                    qts = 7
                return _State()

            @property
            def dispatcher(self):
                class _D:
                    pass
                d = _D()
                d.updates_queue = self.queue
                return d

        client = _FakeDropClient()
        for i in range(3):
            client.queue.put_nowait((f"update-{i}", {}, {}))
        drained = await bm.drop_pending_updates(client)
        self.assertEqual(drained, 3)
        self.assertTrue(client.queue.empty())
        kinds = [type(c).__name__ for c in client.invoked]
        self.assertIn("GetState", kinds)
        self.assertIn("GetDifference", kinds)
        diff = [c for c in client.invoked
                if type(c).__name__ == "GetDifference"][0]
        self.assertEqual(diff.pts, 42)
        self.assertEqual(diff.qts, 7)

    async def test_drop_pending_updates_never_raises(self):
        class _FailingClient:
            async def invoke(self, *a, **kw):
                raise RuntimeError("no network")

            @property
            def dispatcher(self):
                raise RuntimeError("no dispatcher")

        drained = await bm.drop_pending_updates(_FailingClient())
        self.assertEqual(drained, 0)

    async def test_texts_filter_excludes_commands(self):
        """The _texts handler must not match /export, /import, /start or
        /panel — otherwise the command handler AND _texts both reply."""
        from pyrogram.enums import ChatType
        async with _MasterHarness(self.store) as h:
            handler = None
            for handlers in h.app.dispatcher.groups.values():
                for hh in handlers:
                    if hh.callback.__name__ == "_texts":
                        handler = hh
            self.assertIsNotNone(handler)
            client = SimpleNamespace(
                me=SimpleNamespace(username="BotCreater"))

            def msg(text):
                return SimpleNamespace(
                    text=text, caption=None,
                    from_user=SimpleNamespace(id=111),
                    chat=SimpleNamespace(id=111, type=ChatType.PRIVATE))

            for cmd in ("/export", "/import", "/start", "/panel"):
                self.assertFalse(await handler.filters(client, msg(cmd)),
                                 cmd)
            self.assertTrue(await handler.filters(client, msg("hello")))
            self.assertTrue(await handler.filters(client, msg("/hello")))


class TestV114DataSave(unittest.TestCase):
    """Bug E: every mutation saves; export/import round-trips; backups."""

    def test_mutation_persists_to_disk(self):
        store, path = _make_store()
        bot = _make_bot(store)
        # A key change is a mutation — it must land on disk immediately.
        ok, _ = bm.set_bot_ai_key(store, bot, "openrouter",
                                  "sk-or-testkey123")
        self.assertTrue(ok)
        reloaded = bm.Store(path)
        self.assertEqual(
            reloaded.get_bot(bot["id"])["ai_keys"]["openrouter"],
            "sk-or-testkey123")
        # A toggle is a mutation too.
        bot2 = reloaded.get_bot(bot["id"])
        bot2["on"] = False
        reloaded.set_bot(bot2)
        self.assertFalse(bm.Store(path).get_bot(bot["id"])["on"])

    def test_export_import_roundtrip(self):
        store, _ = _make_store()
        b1 = _make_bot(store, owner=111)
        b1["commands"]["/hello"] = {"text": "Hi!", "buttons": []}
        bm.set_bot_ai_key(store, b1, "openrouter", "sk-or-testkey123")
        _make_bot(store, owner=222)
        raw = bm.export_data_bytes(store)
        store2, path2 = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        self.assertEqual(len(store2.data["bots"]), 2)
        got = store2.get_bot(b1["id"])
        self.assertEqual(got["commands"]["/hello"]["text"], "Hi!")
        self.assertEqual(got["ai_keys"]["openrouter"], "sk-or-testkey123")
        # And the reloaded file on disk has it too.
        self.assertEqual(
            bm.Store(path2).get_bot(b1["id"])["name"], "Test Bot")

    def test_import_rejects_bad_data_unchanged(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        ok, _ = bm.import_data_bytes(store, b"not json at all")
        self.assertFalse(ok)
        self.assertIsNotNone(store.get_bot(bot["id"]))
        ok, _ = bm.import_data_bytes(store, json.dumps(
            {"bots": [], "users": {}}).encode())
        self.assertFalse(ok)
        self.assertIsNotNone(store.get_bot(bot["id"]))

    def test_import_backs_up_current_data(self):
        store, path = _make_store()
        bot = _make_bot(store)
        other, _ = _make_store()
        _make_bot(other, owner=999)
        raw = bm.export_data_bytes(other)
        ok, _ = bm.import_data_bytes(store, raw)
        self.assertTrue(ok)
        backups = [f for f in os.listdir(os.path.dirname(path))
                   if f.startswith(os.path.basename(path) + ".bak-")]
        self.assertEqual(len(backups), 1)
        with open(os.path.join(os.path.dirname(path), backups[0]),
                  encoding="utf-8") as fh:
            old = json.load(fh)
        self.assertIn(bot["id"], old["bots"])

    def test_auto_backup_throttle(self):
        store, _ = _make_store()

        class _FakeClient:
            def __init__(self):
                self.sent = []

            async def send_document(self, chat_id, path, caption=None,
                                    **_kw):
                self.sent.append((chat_id, path, caption))

        async def run():
            client = _FakeClient()
            sent1 = await bm.maybe_auto_backup(client, store, "test")
            sent2 = await bm.maybe_auto_backup(client, store, "test")
            self.assertTrue(sent1)
            self.assertFalse(sent2)
            self.assertEqual(len(client.sent), 1)
            chat_id, path, caption = client.sent[0]
            self.assertEqual(chat_id, bm.OWNER_ID)
            self.assertEqual(path, store.path)
            # 25 hours later it is due again (default 24h interval).
            store.set_setting("last_auto_backup_ts",
                              time.time() - 25 * 3600)
            sent3 = await bm.maybe_auto_backup(client, store, "test")
            self.assertTrue(sent3)
            self.assertEqual(len(client.sent), 2)

        asyncio.run(run())


# --------------------------------------------------------------------------
# v1.1.5 tests: per-bot welcome editor, per-bot stats, keyword manager,
# broadcast targeting, owner block/unblock.
# --------------------------------------------------------------------------


class _FakeClient:
    """Stands in for a pyrogram Client when a handler must send."""

    def __init__(self):
        self.sent = []  # [(user_id, text)]
        self.actions = []  # [(chat_id, action)] — send_chat_action calls

    async def send_message(self, user_id, text, **_kw):
        self.sent.append((user_id, text))
        return None

    async def send_chat_action(self, chat_id, action, **_kw):
        # (v1.1.25) Typing indicator stub for the child AI-chat path.
        self.actions.append((chat_id, action))
        return None


class TestV115Welcome(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_set_welcome_updates_welcome_and_start(self):
        ok, msg = bm.set_bot_welcome(self.store, self.bot, "Naya welcome!")
        self.assertTrue(ok)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["welcome"], "Naya welcome!")
        # /start mirrors the welcome, so the child bot greets with it.
        self.assertEqual(got["commands"]["/start"]["text"], "Naya welcome!")
        r = bm.route_child_message(got, "/start", 999)
        self.assertEqual(r["text"], "Naya welcome!")

    def test_set_welcome_rejects_empty_and_too_long(self):
        ok, _ = bm.set_bot_welcome(self.store, self.bot, "   ")
        self.assertFalse(ok)
        ok, msg = bm.set_bot_welcome(
            self.store, self.bot, "x" * (bm.MAX_WELCOME_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_WELCOME_LEN), msg)
        # The old welcome is untouched after a rejected edit.
        self.assertNotEqual(
            self.store.get_bot(self.bot["id"])["welcome"],
            "x" * (bm.MAX_WELCOME_LEN + 1))

    def test_manage_keyboard_has_new_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"welcome:{self.bot['id']}", cbs)
        self.assertIn(f"bstats:{self.bot['id']}", cbs)
        self.assertIn(f"kw:{self.bot['id']}", cbs)
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"logs:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)


class TestV115WelcomeFlow(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Welcome: button, type the text, it sticks."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_welcome_button_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"welcome:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "welcome")
            self.assertIn("Welcome", q.message.edited[-1][0])
            msg = await h.text("Swagat hai dost! 🎉")
            self.assertTrue(any("Welcome message set" in t
                                for t, _ in msg.replied))
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["welcome"], "Swagat hai dost! 🎉")
            self.assertEqual(h.sess()["mode"], "idle")


class TestV115Stats(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_starts_with_zero_counters(self):
        self.assertEqual(self.bot.get("msg_count"), 0)
        self.assertEqual(self.bot.get("cmd_count"), 0)

    def test_record_counts_messages_and_commands(self):
        bm.record_bot_message(self.bot, "hello")
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "/help@somebot")
        self.assertEqual(self.bot["msg_count"], 3)
        self.assertEqual(self.bot["cmd_count"], 2)

    def test_stats_text_shows_counts_started_and_status(self):
        self.bot["msg_count"] = 42
        self.bot["cmd_count"] = 7
        self.bot["users"] = [1, 2, 3]
        self.bot["on"] = True
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("42", text)
        self.assertIn("7", text)
        self.assertIn("3", text)
        self.assertIn("ON", text)
        # Started-at is shown in IST.
        self.assertIn("IST", text)
        self.assertIn("2026", text)

    def test_stats_text_off_bot(self):
        self.bot["on"] = False
        self.assertIn("OFF", bm.bot_detail_stats_text(self.bot))

    def test_botstats_screen_renders(self):
        nav = bm.NavStack()
        nav.push("botstats", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Stats", text)
        self.assertIn("Messages served", text)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("back", cbs)


class TestV115Keywords(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["keywords"] = {}

    def test_add_and_route_beats_ai_chat(self):
        ok, _ = bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        self.assertTrue(ok)
        # Keyword wins even when AI chat is ON.
        self.bot["ai_chat"] = True
        r = bm.route_child_message(self.bot, "what is the price?", 999)
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], "Plans dekho")

    def test_add_rejects_duplicate_case_insensitive(self):
        bm.add_bot_keyword(self.store, self.bot, "Price", "x")
        ok, msg = bm.add_bot_keyword(self.store, self.bot, "PRICE", "y")
        self.assertFalse(ok)
        self.assertIn("pehle se", msg)

    def test_add_rejects_bad_lengths_and_empty(self):
        ok, _ = bm.add_bot_keyword(self.store, self.bot, "", "reply")
        self.assertFalse(ok)
        ok, _ = bm.add_bot_keyword(self.store, self.bot, "k", "")
        self.assertFalse(ok)
        ok, _ = bm.add_bot_keyword(self.store, self.bot,
                                   "k" * (bm.MAX_KEYWORD_LEN + 1), "r")
        self.assertFalse(ok)
        ok, _ = bm.add_bot_keyword(self.store, self.bot, "k",
                                   "r" * (bm.MAX_KEYWORD_REPLY_LEN + 1))
        self.assertFalse(ok)

    def test_max_ten_keywords_enforced(self):
        for i in range(bm.MAX_KEYWORDS_PER_BOT):
            ok, _ = bm.add_bot_keyword(self.store, self.bot,
                                       f"kw{i}", f"reply {i}")
            self.assertTrue(ok)
        ok, msg = bm.add_bot_keyword(self.store, self.bot, "extra", "no")
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_KEYWORDS_PER_BOT), msg)

    def test_delete_keyword(self):
        bm.add_bot_keyword(self.store, self.bot, "Hi", "hello!")
        self.assertTrue(bm.delete_bot_keyword(self.store, self.bot, "hi"))
        self.assertEqual(self.bot["keywords"], {})
        self.assertFalse(bm.delete_bot_keyword(self.store, self.bot, "hi"))

    def test_keywords_screen_lists_pairs(self):
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        nav = bm.NavStack()
        nav.push("keywords", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("price", text)
        self.assertIn("Plans dekho", text)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"kwadd:{self.bot['id']}", cbs)
        self.assertIn(f"kwdel:{self.bot['id']}:0", cbs)
        self.assertIn("back", cbs)


class TestV115KeywordsFlow(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Keywords: add with 'keyword | reply', delete by button."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["keywords"] = {}
        self.store.set_bot(self.bot)

    async def test_add_and_delete_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"kw:{self.bot['id']}")
            q = await h.callback(f"kwadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "kw_add")
            self.assertIn("keyword | reply", q.message.edited[-1][0])
            msg = await h.text("price | Plans /help me dekho 🙂")
            self.assertTrue(any("add ho gaya" in t
                                for t, _ in msg.replied))
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["keywords"]["price"],
                             "Plans /help me dekho 🙂")
            # Delete via the keywords screen button (index 0).
            h.sess()["nav"].push("keywords", bot_id=self.bot["id"])
            await h.callback(f"kwdel:{self.bot['id']}:0")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["keywords"], {})

    async def test_add_without_pipe_is_rejected(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"kwadd:{self.bot['id']}")
            msg = await h.text("just a keyword no pipe")
            self.assertTrue(any("keyword | reply" in t
                                for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["keywords"], {})
            # Still in kw_add mode, so the user can retry.
            self.assertEqual(h.sess()["mode"], "kw_add")


class TestV115BroadcastTargeting(unittest.TestCase):
    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        # 111 + 222 own bots; 333's bot was deleted -> empty bot list.
        _make_bot(self.store, owner=111)
        _make_bot(self.store, owner=222)
        bot3 = _make_bot(self.store, owner=333)
        self.store.delete_bot(bot3["id"])

    def test_targets_split_users(self):
        self.assertEqual(
            sorted(bm.broadcast_recipients(self.store, "all")),
            [111, 222, 333])
        self.assertEqual(
            sorted(bm.broadcast_recipients(self.store, "owners")),
            [111, 222])
        self.assertEqual(
            bm.broadcast_recipients(self.store, "no_bots"), [333])

    def test_default_and_unknown_target_is_all(self):
        self.assertEqual(
            sorted(bm.broadcast_recipients(self.store)), [111, 222, 333])
        self.assertEqual(
            sorted(bm.broadcast_recipients(self.store, "bogus")),
            [111, 222, 333])

    def test_broadcast_screen_has_target_picker(self):
        nav = bm.NavStack()
        nav.push("panel_broadcast")
        text, kb = bm.screen_for(self.store, nav, self.OWNER)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("panel_bc_target:all", cbs)
        self.assertIn("panel_bc_target:owners", cbs)
        self.assertIn("panel_bc_target:no_bots", cbs)
        self.assertIn("back", cbs)
        self.assertIn("2 users", text)  # owners count shown


class TestV115BroadcastFlow(unittest.IsolatedAsyncioTestCase):
    """Owner picks 'owners' -> only bot owners receive the broadcast."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        _make_bot(self.store, owner=111)
        _make_bot(self.store, owner=222)
        bot3 = _make_bot(self.store, owner=333)
        self.store.delete_bot(bot3["id"])

    async def test_targeted_send_goes_only_to_owners(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_bc_target:owners")
            self.assertEqual(h.sess()["bc_target"], "owners")
            self.assertIn("2 users", q.message.edited[-1][0])
            preview = await h.text("Hello owners!")
            self.assertIn("2 users", preview.replied[-1][0])
            self.assertIn("Bot owners only", preview.replied[-1][0])
            fake = _FakeClient()
            q2 = _FakeQuery(self.OWNER, "bc_send")
            await h.cbs["_callbacks"](fake, q2)
            self.assertEqual(sorted(u for u, _ in fake.sent), [111, 222])
            self.assertEqual(h.sess()["bc_target"], "all")  # reset
            self.assertIn("2/2", q2.message.edited[-1][0])


class TestV115BlockUser(unittest.TestCase):
    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        _make_bot(self.store, owner=111)

    def test_block_unblock_flag(self):
        self.assertFalse(bm.is_user_blocked(self.store, 111))
        self.assertTrue(bm.set_user_blocked(self.store, 111, True))
        self.assertTrue(bm.is_user_blocked(self.store, 111))
        self.assertTrue(bm.set_user_blocked(self.store, 111, False))
        self.assertFalse(bm.is_user_blocked(self.store, 111))

    def test_block_persists_across_reload(self):
        bm.set_user_blocked(self.store, 111, True)
        reloaded = bm.Store(self.store.path)
        self.assertTrue(bm.is_user_blocked(reloaded, 111))

    def test_owner_can_never_be_blocked(self):
        self.assertFalse(bm.set_user_blocked(self.store, self.OWNER, True))
        self.assertFalse(bm.is_user_blocked(self.store, self.OWNER))

    def test_block_unknown_user_fails(self):
        self.assertFalse(bm.set_user_blocked(self.store, 999, True))

    def test_panel_user_screen_shows_block_button(self):
        nav = bm.NavStack()
        nav.push("panel_user", user_id="111")
        text, kb = bm.screen_for(self.store, nav, self.OWNER)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("panel_block:111", cbs)
        self.assertNotIn("BLOCKED", text)
        bm.set_user_blocked(self.store, 111, True)
        text, kb = bm.screen_for(self.store, nav, self.OWNER)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("BLOCKED", text)
        self.assertIn("panel_unblock:111", cbs)
        self.assertNotIn("panel_block:111", cbs)

    def test_panel_user_screen_no_block_button_for_owner(self):
        _make_bot(self.store, owner=self.OWNER)
        nav = bm.NavStack()
        nav.push("panel_user", user_id=str(self.OWNER))
        _, kb = bm.screen_for(self.store, nav, self.OWNER)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertNotIn(f"panel_block:{self.OWNER}", cbs)


class TestV115BlockFlow(unittest.IsolatedAsyncioTestCase):
    """A blocked user gets the polite notice on /start, text and buttons."""

    def setUp(self):
        self.store, _ = _make_store()
        _make_bot(self.store, owner=111)

    async def test_blocked_user_cannot_use_master(self):
        async with _MasterHarness(self.store) as h:
            bm.set_user_blocked(self.store, 111, True)
            # /start
            msg = _FakeMessage(111)
            await h.cbs["_start"](None, msg)
            self.assertTrue(any("rok diya gaya" in t
                                for t, _ in msg.replied))
            # Any text message.
            msg2 = await h.text("naya bot banao")
            self.assertTrue(any("rok diya gaya" in t
                                for t, _ in msg2.replied))
            # Any button.
            q = await h.callback("mybots")
            self.assertTrue(any("rok diya gaya" in (t or "")
                                for t, _ in q.answered))
            self.assertEqual(h.sess()["nav"].current(), ("main", {}))

    async def test_unblock_restores_access(self):
        async with _MasterHarness(self.store) as h:
            bm.set_user_blocked(self.store, 111, True)
            bm.set_user_blocked(self.store, 111, False)
            q = await h.callback("mybots")
            self.assertEqual(h.sess()["nav"].current()[0], "mybots")
            self.assertFalse(any("rok diya gaya" in (t or "")
                                 for t, _ in q.answered))

    async def test_owner_block_unblock_buttons(self):
        async with _MasterHarness(self.store,
                                  user_id=7966027018) as h:
            h.sess()["nav"].push("panel_users")
            h.sess()["nav"].push("panel_user", user_id="111")
            q = await h.callback("panel_block:111")
            self.assertTrue(bm.is_user_blocked(self.store, 111))
            self.assertIn("BLOCKED", q.message.edited[-1][0])
            q2 = await h.callback("panel_unblock:111")
            self.assertFalse(bm.is_user_blocked(self.store, 111))
            self.assertNotIn("BLOCKED", q2.message.edited[-1][0])


# --------------------------------------------------------------------------
# v1.1.6 tests: quiz + FAQ templates, per-bot AI model picker, scheduled
# messages, per-bot user list, export/import improvements, delete-confirm
# screen fix (drive-by: it rendered the main menu in v1.1.5).
# --------------------------------------------------------------------------


class TestV116Templates(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_quiz_template(self):
        self.assertTrue(bm.apply_template(self.bot, "quiz"))
        self.assertIn("/quiz", self.bot["commands"])
        self.assertIn("/score", self.bot["commands"])
        self.assertIn("Q1", self.bot["commands"]["/quiz"]["text"])
        self.assertIn("quiz", self.bot["keywords"])
        r = bm.route_child_message(self.bot, "/quiz", 999)
        self.assertIn("Quiz time", r["text"])
        r = bm.route_child_message(self.bot, "/score", 999)
        self.assertIn("score", r["text"])

    def test_faq_template(self):
        self.assertTrue(bm.apply_template(self.bot, "faq"))
        self.assertIn("/faq", self.bot["commands"])
        self.assertIn("/contact", self.bot["commands"])
        self.assertIn("price", self.bot["keywords"])
        self.assertIn("support", self.bot["keywords"])
        r = bm.route_child_message(self.bot, "/faq", 999)
        self.assertIn("FAQs", r["text"])
        r = bm.route_child_message(self.bot, "what is the price?", 999)
        self.assertIn("price", r["text"])

    def test_newbot_picker_lists_new_templates(self):
        kb = bm.newbot_kb()
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Quiz" in l for l in labels))
        self.assertTrue(any("FAQ" in l for l in labels))
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("tpl:quiz", cbs)
        self.assertIn("tpl:faq", cbs)
        # The old templates are still there.
        self.assertIn("tpl:ai_chat", cbs)
        self.assertIn("tpl:welcome", cbs)
        self.assertIn("tpl:filestore", cbs)


class TestV116BotAIModel(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_no_pick_means_master_default(self):
        self.assertIsNone(bm.get_bot_ai_model(self.bot))

    def test_set_valid_model_and_auto_clears(self):
        model_id = bm.AI_MODELS[1]["id"]
        ok, msg = bm.set_bot_ai_model(self.store, self.bot, model_id)
        self.assertTrue(ok)
        self.assertIn("set ho gaya", msg)
        self.assertEqual(bm.get_bot_ai_model(self.bot), model_id)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_model"], model_id)
        ok, _ = bm.set_bot_ai_model(self.store, self.bot, "auto")
        self.assertTrue(ok)
        self.assertIsNone(bm.get_bot_ai_model(self.bot))
        self.assertNotIn("ai_model",
                         self.store.get_bot(self.bot["id"]))

    def test_set_unknown_model_rejected(self):
        ok, _ = bm.set_bot_ai_model(self.store, self.bot, "no-such-model")
        self.assertFalse(ok)
        self.assertIsNone(bm.get_bot_ai_model(self.bot))

    def test_stale_pick_treated_as_no_pick(self):
        # A model that left the live free list must not be tried.
        self.bot["ai_model"] = "openrouter/free"
        self.assertIsNone(bm.get_bot_ai_model(self.bot))

    def test_child_model_order_bot_pick_first(self):
        bm.set_bot_ai_model(self.store, self.bot, "openai/gpt-oss-20b")
        order = bm.child_model_order("groq", self.bot, self.store)
        self.assertEqual(order[0], "openai/gpt-oss-20b")
        self.assertEqual(order[1:], ["openai/gpt-oss-120b",
                                     "qwen/qwen3.8-27b", "allam-2-7b"])

    def test_child_model_order_master_default_when_no_pick(self):
        self.assertTrue(self.store.set_ai_model("openai/gpt-oss-20b"))
        order = bm.child_model_order("groq", self.bot, self.store)
        self.assertEqual(order[0], "openai/gpt-oss-20b")
        # A pick for another provider does not leak into this one.
        order_or = bm.child_model_order("openrouter", self.bot, self.store)
        self.assertEqual(order_or[0], "google/gemma-4-31b-it:free")

    def test_pick_persists_across_reload(self):
        bm.set_bot_ai_model(self.store, self.bot, bm.AI_MODELS[2]["id"])
        reloaded = bm.Store(self.store.path)
        self.assertEqual(
            bm.get_bot_ai_model(reloaded.get_bot(self.bot["id"])),
            bm.AI_MODELS[2]["id"])

    def test_manage_keyboard_has_new_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"aimodel:{self.bot['id']}", cbs)
        self.assertIn(f"sched:{self.bot['id']}", cbs)
        self.assertIn(f"busers:{self.bot['id']}", cbs)
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)
        self.assertIn(f"kw:{self.bot['id']}", cbs)


class TestV116ChildAIModelChain(unittest.IsolatedAsyncioTestCase):
    """The child chain tries the bot's own model first — on the owner's
    own key only, never the master's."""

    _KEY_ENV = ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self._old_env = {k: os.environ.get(k) for k in self._KEY_ENV}
        self._old_post_with_key = bm._ai_post_with_key
        bm._AI_LAST_429.clear()
        # The master HAS valid keys — the child must still never use them.
        os.environ["OPENROUTER_API_KEY"] = "sk-or-masterkey123"
        os.environ["GROQ_API_KEY"] = "gsk_masterkey123"

    def tearDown(self):
        bm._ai_post_with_key = self._old_post_with_key
        bm._AI_LAST_429.clear()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _msgs(self):
        return [{"role": "user", "content": "hi"}]

    async def test_bot_pick_tried_first_on_owner_key(self):
        bm.set_bot_ai_key(self.store, self.bot, "groq", "gsk_ownerkey456")
        bm.set_bot_ai_model(self.store, self.bot, "qwen/qwen3.8-27b")
        calls = []

        def fake_post(provider, model, messages, key, max_tokens=800,
                      temperature=0.7):
            calls.append((provider, model, key))
            return "hello dost, kya haal hai?"

        bm._ai_post_with_key = fake_post
        content, err = await bm.child_ai_chain_reply(
            self.bot, self._msgs(), user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(content, "hello dost, kya haal hai?")
        self.assertEqual(
            calls[0], ("groq", "qwen/qwen3.8-27b", "gsk_ownerkey456"))

    async def test_master_default_first_when_no_pick(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-ownerkey456")
        self.assertTrue(self.store.set_ai_model(bm.AI_MODELS[1]["id"]))
        calls = []
        bm._ai_post_with_key = lambda p, m, msgs, k, max_tokens=800, temperature=0.7: \
            calls.append((p, m, k)) or "hi dost!"
        content, err = await bm.child_ai_chain_reply(
            self.bot, self._msgs(), user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(calls[0][1], bm.AI_MODELS[1]["id"])
        self.assertEqual(calls[0][2], "sk-or-ownerkey456")
        self.assertNotIn("sk-or-masterkey123",
                         [k for _, _, k in calls])


class TestV116ModelPickerFlow(unittest.IsolatedAsyncioTestCase):
    """My Bots -> AI Model: provider list, pick a model, Auto clears it."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_pick_model_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aimodel:{self.bot['id']}")
            self.assertIn("AI Model", q.message.edited[-1][0])
            self.assertIn("master ka default", q.message.edited[-1][0])
            q2 = await h.callback("botmodel_prov:openrouter")
            self.assertIn("OpenRouter", q2.message.edited[-1][0])
            cbs = _kb_callbacks(q2.message.edited[-1][1])
            self.assertIn("botmodel_set:openrouter:1", cbs)
            self.assertIn("botmodel_auto", cbs)
            self.assertIn("back", cbs)
            await h.callback("botmodel_set:openrouter:1")
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["ai_model"], bm.AI_MODELS[1]["id"])
            # Auto clears the pick back to the master default.
            await h.callback("botmodel_auto")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"]).get("ai_model"))

    async def test_other_users_cannot_pick_model(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"aimodel:{self.bot['id']}")
            self.assertEqual(q.message.edited, [])
            self.assertIsNone(bm.get_bot_ai_model(self.bot))


class TestV116Schedules(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_parse_schedule_time(self):
        self.assertEqual(bm.parse_schedule_time("09:30"), "09:30")
        self.assertEqual(bm.parse_schedule_time("00:00"), "00:00")
        self.assertEqual(bm.parse_schedule_time("23:59"), "23:59")
        for bad in ("9:30", "25:00", "09:60", "24:00", "ab:cd", "",
                    "09:30:00", "9:3"):
            self.assertIsNone(bm.parse_schedule_time(bad), bad)

    def test_add_and_delete_schedule(self):
        ok, msg = bm.add_bot_schedule(self.store, self.bot, "09:30",
                                      "Good morning!")
        self.assertTrue(ok)
        self.assertIn("09:30", msg)
        scheds = self.store.get_bot(self.bot["id"])["schedules"]
        self.assertEqual(len(scheds), 1)
        self.assertEqual(scheds[0]["time"], "09:30")
        self.assertEqual(scheds[0]["text"], "Good morning!")
        self.assertEqual(scheds[0]["last_sent"], "")
        self.assertTrue(bm.delete_bot_schedule(
            self.store, self.bot, scheds[0]["id"]))
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["schedules"], [])
        self.assertFalse(bm.delete_bot_schedule(
            self.store, self.bot, "nope"))

    def test_add_rejects_bad_time_long_text_empty(self):
        ok, msg = bm.add_bot_schedule(self.store, self.bot, "25:00", "hi")
        self.assertFalse(ok)
        self.assertIn("HH:MM", msg)
        ok, _ = bm.add_bot_schedule(self.store, self.bot, "09:30", "   ")
        self.assertFalse(ok)
        ok, msg = bm.add_bot_schedule(self.store, self.bot, "09:30",
                                      "x" * (bm.MAX_SCHEDULE_TEXT_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_SCHEDULE_TEXT_LEN), msg)

    def test_max_three_schedules(self):
        for i in range(bm.MAX_SCHEDULES_PER_BOT):
            ok, _ = bm.add_bot_schedule(self.store, self.bot,
                                        f"0{i}:00", f"msg {i}")
            self.assertTrue(ok)
        ok, msg = bm.add_bot_schedule(self.store, self.bot, "09:00",
                                      "extra")
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_SCHEDULES_PER_BOT), msg)

    def test_due_schedules(self):
        # 09:30 IST = 04:00 UTC.
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        due_at = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        due = bm.due_schedules(self.store, due_at)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0][0]["id"], self.bot["id"])
        self.assertEqual(due[0][1]["time"], "09:30")
        # One minute earlier: not due.
        self.assertEqual(bm.due_schedules(
            self.store,
            datetime(2026, 12, 9, 3, 59, tzinfo=timezone.utc)), [])
        # After it was sent today: not due again.
        bm.mark_schedule_sent(self.store, self.bot, due[0][1]["id"],
                              "2026-12-09")
        self.assertEqual(bm.due_schedules(self.store, due_at), [])
        # Next day at the same time: due again.
        self.assertEqual(len(bm.due_schedules(
            self.store,
            datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc))), 1)

    def test_due_skips_off_bots(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "hi")
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        self.assertEqual(bm.due_schedules(
            self.store,
            datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)), [])


class TestV116ScheduleTick(unittest.IsolatedAsyncioTestCase):
    """One tick sends due schedules once, marks them sent, never
    double-sends within a day."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    async def test_tick_sends_once_and_marks_sent(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)  # 09:30 IST
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(sorted(u for u, _ in sent_to), [555, 777])
        self.assertTrue(all(t == "Good morning!" for _, t in sent_to))
        # Same minute again: no double-send.
        n2 = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n2, 0)
        self.assertEqual(len(sent_to), 2)
        # Next day: sends again.
        n3 = await bm.run_schedule_tick(
            self.store, datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc))
        self.assertEqual(n3, 1)
        self.assertEqual(len(sent_to), 4)

    async def test_tick_skips_bot_without_live_client(self):
        # No client registered: nothing sent, not marked — retried later.
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 0)
        sched = self.store.get_bot(self.bot["id"])["schedules"][0]
        self.assertEqual(sched["last_sent"], "")


class TestV116ScheduleFlow(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Schedule: add with 'HH:MM | message', delete by button."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_add_schedule_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"sched:{self.bot['id']}")
            self.assertIn("Scheduled", q.message.edited[-1][0])
            q2 = await h.callback(f"schedadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "sched_add")
            self.assertIn("HH:MM | message", q2.message.edited[-1][0])
            msg = await h.text("09:30 | Good morning dost! 🌞")
            self.assertTrue(any("add ho gaya" in t
                                for t, _ in msg.replied))
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(len(got["schedules"]), 1)
            self.assertEqual(got["schedules"][0]["time"], "09:30")
            self.assertEqual(h.sess()["mode"], "idle")
            # Delete via the schedules screen button (index 0).
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            await h.callback(f"scheddel:{self.bot['id']}:0")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["schedules"], [])

    async def test_bad_time_rejected_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"schedadd:{self.bot['id']}")
            msg = await h.text("25:00 | hello")
            self.assertTrue(any("HH:MM" in t for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["schedules"], [])
            # Still in sched_add mode, so the user can retry.
            self.assertEqual(h.sess()["mode"], "sched_add")


class TestV116BotUsers(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_record_upserts_name(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_user(self.bot, 555, "Rahul Kumar")  # revisit
        self.store.set_bot(self.bot)
        users = self.store.get_bot(self.bot["id"])["users"]
        self.assertEqual(len(users), 2)
        self.assertEqual(users[0], {"id": 555, "name": "Rahul Kumar",
                                     "last_seen": bm.today_ist_str()})
        self.assertEqual(bm.bot_user_ids(self.bot), [555, 777])

    def test_record_caps_at_200_oldest_dropped(self):
        for i in range(205):
            bm.record_bot_user(self.bot, 1000 + i, f"User{i}")
        users = self.bot["users"]
        self.assertEqual(len(users), bm.MAX_BOT_USERS)
        self.assertEqual(users[0]["id"], 1005)
        self.assertEqual(users[-1]["id"], 1204)

    def test_legacy_int_entries_migrated(self):
        self.bot["users"] = [111, 222]
        bm.record_bot_user(self.bot, 333, "New")
        self.assertEqual(self.bot["users"],
                         [{"id": 111, "name": ""},
                          {"id": 222, "name": ""},
                          {"id": 333, "name": "New",
                           "last_seen": bm.today_ist_str()}])
        self.assertEqual(bm.bot_user_ids(self.bot), [111, 222, 333])

    def test_users_text_shows_first_ten_and_count(self):
        for i in range(12):
            bm.record_bot_user(self.bot, 100 + i, f"User{i}")
        text = bm.bot_users_text(self.bot)
        self.assertIn("Total users: 12", text)
        self.assertIn("User0", text)
        self.assertIn("`100`", text)
        self.assertIn("User9", text)
        self.assertNotIn("User10", text)
        self.assertIn("aur 2 users", text)


class TestV116UsersFlow(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Users: the recorded user list renders with names."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)

    async def test_users_button_shows_list(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"busers:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Total users: 2", text)
            self.assertIn("Rahul", text)
            self.assertIn("`555`", text)
            self.assertIn("Priya", text)


class TestV116ChildRouteRecordsUser(unittest.IsolatedAsyncioTestCase):
    """An incoming child-bot message records the user (name + id)."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        bm.STORE = self.store
        bm.SESSIONS = {}

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions

    async def test_incoming_message_upserts_user(self):
        app = Client("t-child-users", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        route = None
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    route = hh.callback
        self.assertIsNotNone(route)

        class _FakeChildUser:
            def __init__(self):
                self.id = 555
                self.first_name = "Rahul"
                self.is_bot = False

        class _FakeChildMsg:
            def __init__(self):
                self.from_user = _FakeChildUser()
                self.text = "hello"
                self.caption = None
                self.reply_to_message = None
                self.replied = []

            async def reply_text(self, text, **_kw):
                self.replied.append(text)

        msg = _FakeChildMsg()
        await route(None, msg)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])
        self.assertEqual(got["msg_count"], 1)
        self.assertTrue(any("/help" in t for t in msg.replied))


class TestV116ExportImport(unittest.TestCase):
    def test_roundtrip_keeps_new_fields(self):
        store, _ = _make_store()
        bot = _make_bot(store)
        bot["welcome"] = "Naya welcome!"
        bm.add_bot_keyword(store, bot, "price", "Plans dekho")
        bm.set_bot_ai_model(store, bot, bm.AI_MODELS[1]["id"])
        bm.add_bot_schedule(store, bot, "09:30", "Good morning!")
        bm.record_bot_user(bot, 555, "Rahul")
        store.set_bot(bot)
        raw = bm.export_data_bytes(store)
        # The exported bytes themselves carry the new fields.
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][bot["id"]]
        self.assertEqual(exp_bot["welcome"], "Naya welcome!")
        self.assertEqual(exp_bot["keywords"], {"price": "Plans dekho"})
        self.assertEqual(exp_bot["ai_model"], bm.AI_MODELS[1]["id"])
        self.assertEqual(len(exp_bot["schedules"]), 1)
        self.assertEqual(exp_bot["schedules"][0]["time"], "09:30")
        # Import into a fresh store restores them all.
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(bot["id"])
        self.assertEqual(got["welcome"], "Naya welcome!")
        self.assertEqual(got["keywords"], {"price": "Plans dekho"})
        self.assertEqual(got["ai_model"], bm.AI_MODELS[1]["id"])
        self.assertEqual(got["schedules"][0]["text"], "Good morning!")
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])

    def test_old_bot_backfilled_on_load(self):
        store, path = _make_store()
        bot = _make_bot(store)
        # Simulate a pre-v1.1.6 bot: strip the new fields from disk.
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][bot["id"]].pop("ai_model", None)
        data["bots"][bot["id"]].pop("schedules", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        reloaded = bm.Store(path)
        got = reloaded.get_bot(bot["id"])
        self.assertIn("ai_model", got)
        self.assertEqual(got["schedules"], [])

    def test_export_caption_shows_size_and_bot_count(self):
        store, _ = _make_store()
        _make_bot(store, owner=111)
        _make_bot(store, owner=222)
        caption = bm.export_caption(store)
        self.assertIn("KB", caption)
        self.assertIn("2 bots", caption)
        self.assertIn("data.json", caption)
        self.assertNotIn("sk-or-", caption)


class TestV116ExportFlow(unittest.IsolatedAsyncioTestCase):
    """Owner /export: the document caption shows size + bot count."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        _make_bot(self.store, owner=111)
        _make_bot(self.store, owner=222)

    async def test_export_caption_shows_size_and_count(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            msg = _FakeMessage(self.OWNER)
            await h.cbs["_export"](None, msg)
            self.assertEqual(len(msg.documents), 1)
            path, caption = msg.documents[0]
            self.assertEqual(path, self.store.path)
            self.assertIn("KB", caption)
            self.assertIn("2 bots", caption)


class TestV116DeleteConfirm(unittest.IsolatedAsyncioTestCase):
    """Drive-by fix: the Delete confirm screen rendered the main menu
    in v1.1.5 — its branch was unreachable dead code after the keywords
    screen's return (the `if screen == ...` line was lost)."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_delete_confirm_screen_renders(self):
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        nav.push("delete_confirm", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("delete kar dun", text)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"del_yes:{self.bot['id']}", cbs)
        self.assertIn("back", cbs)

    async def test_delete_flow_confirms_and_deletes(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"del:{self.bot['id']}")
            self.assertIn("delete kar dun", q.message.edited[-1][0])
            await h.callback(f"del_yes:{self.bot['id']}")
            self.assertIsNone(self.store.get_bot(self.bot["id"]))


# --------------------------------------------------------------------------
# v1.1.7 regression tests (30-min loop, cycle 3): per-bot AI on/off,
# display-name rename, AI reply language, per-bot broadcast, Backup now.
# --------------------------------------------------------------------------

class _FakeMasterClient:
    """Stands in for the master Pyrogram client when a callback needs to
    send a document/message (Backup now, per-bot broadcast)."""

    def __init__(self, fail_uids=()):
        self.documents = []  # [(user_id, path, caption)]
        self.sent = []       # [(user_id, text)]
        self.actions = []    # [(chat_id, action)] — send_chat_action calls
        self.fail_uids = set(fail_uids)

    async def send_document(self, uid, path, caption=None, **_kw):
        self.documents.append((uid, path, caption))

    async def send_message(self, uid, text, **_kw):
        if uid in self.fail_uids:
            raise RuntimeError("send fail")
        self.sent.append((uid, text))

    async def send_chat_action(self, chat_id, action, **_kw):
        # (v1.1.25) Typing indicator stub for the child AI-chat path.
        self.actions.append((chat_id, action))
        return None


class TestV117Helpers(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_ai_enabled_true_lang_hinglish_no_display_name(self):
        self.assertTrue(bm.is_bot_ai_enabled(self.bot))
        self.assertTrue(self.bot.get("ai_enabled"))
        self.assertEqual(self.bot.get("ai_lang"), "hinglish")
        self.assertIsNone(self.bot.get("display_name"))
        self.assertEqual(bm.bot_display_name(self.bot), "Test Bot")

    def test_set_ai_enabled_toggle_persists(self):
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        self.assertFalse(bm.is_bot_ai_enabled(
            self.store.get_bot(self.bot["id"])))
        bm.set_bot_ai_enabled(self.store, self.bot, True)
        self.assertTrue(bm.is_bot_ai_enabled(
            self.store.get_bot(self.bot["id"])))

    def test_set_display_name_trims_and_shows(self):
        ok, msg = bm.set_bot_display_name(self.store, self.bot,
                                          "  Mera Bot  ")
        self.assertTrue(ok, msg)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["display_name"], "Mera Bot")
        self.assertEqual(bm.bot_display_name(got), "Mera Bot")
        # The Telegram name itself never changes.
        self.assertEqual(got["name"], "Test Bot")

    def test_set_display_name_rejects_empty_and_too_long(self):
        for bad in ("", "   "):
            ok, msg = bm.set_bot_display_name(self.store, self.bot, bad)
            self.assertFalse(ok, bad)
            self.assertIn("khaali", msg)
        ok, msg = bm.set_bot_display_name(
            self.store, self.bot, "x" * (bm.MAX_DISPLAY_NAME_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_DISPLAY_NAME_LEN), msg)
        ok, _ = bm.set_bot_display_name(
            self.store, self.bot, "x" * bm.MAX_DISPLAY_NAME_LEN)
        self.assertTrue(ok)

    def test_set_ai_lang_valid_case_insensitive_and_invalid(self):
        for lang, label in (("hindi", "Hindi"), ("English", "English"),
                            ("HINGLISH", "Hinglish")):
            ok, msg = bm.set_bot_ai_lang(self.store, self.bot, lang)
            self.assertTrue(ok, msg)
            self.assertIn(label, msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_lang"], "hinglish")
        ok, msg = bm.set_bot_ai_lang(self.store, self.bot, "french")
        self.assertFalse(ok)
        self.assertIn("language", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_lang"], "hinglish")

    def test_ai_lang_instruction(self):
        self.assertEqual(bm.ai_lang_instruction(self.bot), "")
        self.bot["ai_lang"] = "hindi"
        self.assertIn("Reply in Hindi", bm.ai_lang_instruction(self.bot))
        self.bot["ai_lang"] = "english"
        self.assertIn("Reply in English", bm.ai_lang_instruction(self.bot))
        self.bot["ai_lang"] = "french"  # unknown -> no instruction
        self.assertEqual(bm.ai_lang_instruction(self.bot), "")

    def test_child_ai_system_prompt_appends_instruction(self):
        self.bot["ai_prompt"] = "You are a quiz bot."
        self.assertEqual(bm.child_ai_system_prompt(self.bot),
                         "You are a quiz bot.")
        self.bot["ai_lang"] = "hindi"
        prompt = bm.child_ai_system_prompt(self.bot)
        self.assertIn("You are a quiz bot.", prompt)
        self.assertIn("Reply in Hindi", prompt)
        self.bot["ai_lang"] = "english"
        self.assertIn("Reply in English",
                      bm.child_ai_system_prompt(self.bot))

    def test_route_ai_off_returns_fallback_not_ai(self):
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999)
        self.assertFalse(r["ai"])
        self.assertIn("OFF", r["text"])
        # Keywords still answer even when AI is off.
        r = bm.route_child_message(self.bot, "hi dost", 999)
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], "Hiee! 🙂")

    def test_route_ai_on_still_routes_to_ai(self):
        self.bot["ai_chat"] = True
        self.store.set_bot(self.bot)
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999)
        self.assertTrue(r["ai"])
        self.assertIsNone(r["text"])

    def test_normalize_backfills_v117_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("ai_enabled", None)
        b.pop("display_name", None)
        b.pop("ai_lang", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertTrue(got["ai_enabled"])
        self.assertIsNone(got["display_name"])
        self.assertEqual(got["ai_lang"], "hinglish")

    def test_normalize_resets_unknown_lang(self):
        self.bot["ai_lang"] = "french"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["ai_lang"], "hinglish")

    def test_export_import_roundtrip_new_fields(self):
        bm.set_bot_display_name(self.store, self.bot, "Mera Bot")
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        bm.set_bot_ai_lang(self.store, self.bot, "hindi")
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["display_name"], "Mera Bot")
        self.assertFalse(exp_bot["ai_enabled"])
        self.assertEqual(exp_bot["ai_lang"], "hindi")
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["display_name"], "Mera Bot")
        self.assertFalse(got["ai_enabled"])
        self.assertEqual(got["ai_lang"], "hindi")


class TestV117BroadcastHelper(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)

    async def test_send_bot_broadcast_counts_sent(self):
        client = _FakeMasterClient()
        n = await bm.send_bot_broadcast(client, self.bot, "Hello doston!")
        self.assertEqual(n, 2)
        self.assertEqual(sorted(u for u, _ in client.sent), [555, 777])
        self.assertTrue(all(t == "Hello doston!" for _, t in client.sent))

    async def test_send_bot_broadcast_skips_failures(self):
        client = _FakeMasterClient(fail_uids={777})
        n = await bm.send_bot_broadcast(client, self.bot, "hi")
        self.assertEqual(n, 1)
        self.assertEqual(client.sent, [(555, "hi")])

    async def test_send_bot_broadcast_no_users_zero(self):
        bot2 = _make_bot(self.store, owner=222)
        client = _FakeMasterClient()
        n = await bm.send_bot_broadcast(client, bot2, "hi")
        self.assertEqual(n, 0)
        self.assertEqual(client.sent, [])


class TestV117ChildAILanguage(unittest.IsolatedAsyncioTestCase):
    """_child_ai_reply passes the language instruction to the child
    chain — on the bot's own key only (unchanged from v1.1.6)."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_prompt"] = "You are a quiz bot."

    async def _capture_reply(self, lang):
        self.bot["ai_lang"] = lang
        captured = {}

        async def fake_chain(bot, messages, user_text="", store=None):
            captured["messages"] = messages
            return "namaste dost", None

        old = bm.child_ai_chain_reply
        bm.child_ai_chain_reply = fake_chain
        try:
            reply = await bm._child_ai_reply(self.bot, "hi", self.store)
        finally:
            bm.child_ai_chain_reply = old
        return reply, captured["messages"]

    async def test_hindi_instruction_reaches_chain(self):
        reply, messages = await self._capture_reply("hindi")
        self.assertEqual(reply, "namaste dost")
        system = messages[0]["content"]
        self.assertIn("You are a quiz bot.", system)
        self.assertIn("Reply in Hindi", system)

    async def test_hinglish_adds_no_instruction(self):
        reply, messages = await self._capture_reply("hinglish")
        self.assertEqual(reply, "namaste dost")
        self.assertEqual(messages[0]["content"], "You are a quiz bot.")

    async def test_english_instruction_reaches_chain(self):
        _reply, messages = await self._capture_reply("english")
        self.assertIn("Reply in English", messages[0]["content"])


class TestV117Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> AI toggle / Language / Rename / Broadcast, and
    Owner Panel -> Backup now, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def _record_two_users(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)

    async def _callback_with_client(self, h, client, data):
        q = _FakeQuery(h.user_id, data)
        await h.cbs["_callbacks"](client, q)
        return q

    def test_manage_keyboard_has_v117_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"aitoggle:{self.bot['id']}", cbs)
        self.assertIn(f"ailang:{self.bot['id']}", cbs)
        self.assertIn(f"bbc:{self.bot['id']}", cbs)
        self.assertIn(f"rename:{self.bot['id']}", cbs)
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"aimodel:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)
        # AI toggle label reflects the current state.
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("AI: ON" in t for t in labels))

    def test_mybots_list_shows_display_name(self):
        bm.set_bot_display_name(self.store, self.bot, "Mera Bot")
        nav = bm.NavStack()
        nav.push("mybots")
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("My Bots", text)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Mera Bot" in t for t in labels))
        self.assertTrue(any("@testbot" in t for t in labels))

    async def test_ai_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aitoggle:{self.bot['id']}")
            self.assertFalse(
                self.store.get_bot(self.bot["id"])["ai_enabled"])
            self.assertIn("AI replies: OFF", q.message.edited[-1][0])
            q2 = await h.callback(f"aitoggle:{self.bot['id']}")
            self.assertTrue(
                self.store.get_bot(self.bot["id"])["ai_enabled"])
            self.assertIn("AI replies: ON", q2.message.edited[-1][0])

    async def test_ai_toggle_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"aitoggle:{self.bot['id']}")
            self.assertTrue(
                self.store.get_bot(self.bot["id"])["ai_enabled"])

    async def test_ailang_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"ailang:{self.bot['id']}")
            self.assertIn("AI Language", q.message.edited[-1][0])
            self.assertIn("Hinglish", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("ailang_set:hindi", cbs)
            self.assertIn("ailang_set:english", cbs)
            await h.callback("ailang_set:hindi")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_lang"], "hindi")
            q2 = await h.callback("ailang_set:english")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_lang"], "english")
            self.assertIn("English", q2.message.edited[-1][0])
            # An unknown language never sticks.
            await h.callback("ailang_set:french")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_lang"], "english")

    async def test_rename_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"rename:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "rename")
            self.assertIn("Rename", q.message.edited[-1][0])
            msg = await h.text("  Mera Bot  ")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["display_name"],
                "Mera Bot")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertTrue(any("Naam badal gaya" in t
                                for t, _ in msg.replied))
            # The manage screen now shows the display name.
            nav = bm.NavStack()
            nav.push("manage", bot_id=self.bot["id"])
            text, _kb = bm.screen_for(self.store, nav, 111)
            self.assertIn("Mera Bot", text)

    async def test_rename_rejects_too_long_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"rename:{self.bot['id']}")
            msg = await h.text("x" * (bm.MAX_DISPLAY_NAME_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "rename")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"]).get("display_name"))

    async def test_rename_blank_text_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"rename:{self.bot['id']}")
            await h.text("   ")
            # Whitespace-only text is ignored by _texts, so the mode
            # stays and nothing was renamed.
            self.assertEqual(h.sess()["mode"], "rename")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"]).get("display_name"))

    async def test_bbc_flow(self):
        self._record_two_users()
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc:{self.bot['id']}")
            # v1.1.17: target choice first — All / Active users.
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"bbc_target:{self.bot['id']}:all", cbs)
            self.assertIn(f"bbc_target:{self.bot['id']}:active", cbs)
            q0 = await h.callback(f"bbc_target:{self.bot['id']}:all")
            self.assertEqual(h.sess()["mode"], "bbc_add")
            self.assertIn("2 users", q0.message.edited[-1][0])
            msg = await h.text("Hello doston! 🌞")
            self.assertTrue(any("Broadcast preview" in t
                                for t, _ in msg.replied))
            self.assertTrue(any("2 users" in t for t, _ in msg.replied))
            cbs = _kb_callbacks(msg.replied[-1][1])
            self.assertIn("bbc_send", cbs)
            self.assertIn("bbc_cancel", cbs)
            client = _FakeMasterClient()
            q2 = await self._callback_with_client(h, client, "bbc_send")
            self.assertEqual(
                sorted(u for u, _ in client.sent), [555, 777])
            self.assertTrue(all(t == "Hello doston! 🌞"
                                for _, t in client.sent))
            self.assertIn("Broadcast ho gaya — 2/2",
                          q2.message.edited[-1][0])
            self.assertIsNone(h.sess()["pending_bbc"])

    async def test_bbc_no_users_says_so(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIn("koi users nahi", q.message.edited[-1][0])

    async def test_bbc_too_long_rejected_stays_in_mode(self):
        self._record_two_users()
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bbc:{self.bot['id']}")
            await h.callback(f"bbc_target:{self.bot['id']}:all")
            msg = await h.text("x" * (bm.MAX_BOT_BROADCAST_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "bbc_add")
            self.assertIsNone(h.sess()["pending_bbc"])

    async def test_bbc_cancel_clears(self):
        self._record_two_users()
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"bbc:{self.bot['id']}")
            await h.callback(f"bbc_target:{self.bot['id']}:all")
            await h.text("Hello!")
            self.assertEqual(h.sess()["pending_bbc"], "Hello!")
            q = await h.callback("bbc_cancel")
            self.assertIsNone(h.sess()["pending_bbc"])
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIn("Test Bot", q.message.edited[-1][0])

    async def test_bbc_other_user_cannot(self):
        self._record_two_users()
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"bbc:{self.bot['id']}")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_panel_backup_now_sends_document(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            kb = bm.panel_kb()
            cbs = _kb_callbacks(kb)
            self.assertIn("panel_backup_now", cbs)
            client = _FakeMasterClient()
            q = await self._callback_with_client(
                h, client, "panel_backup_now")
            self.assertEqual(len(client.documents), 1)
            uid, path, caption = client.documents[0]
            self.assertEqual(uid, self.OWNER)
            self.assertEqual(path, self.store.path)
            self.assertIn("backup", caption.lower())
            self.assertIn("Backup bhej diya", q.message.edited[-1][0])

    async def test_panel_backup_now_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            client = _FakeMasterClient()
            q = await self._callback_with_client(
                h, client, "panel_backup_now")
            self.assertEqual(client.documents, [])
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))

    async def test_maybe_auto_backup_force_bypasses_throttle(self):
        client = _FakeMasterClient()
        self.store.set_setting("last_auto_backup_ts", time.time())
        self.assertFalse(
            await bm.maybe_auto_backup(client, self.store, "x"))
        self.assertEqual(client.documents, [])
        self.assertTrue(
            await bm.maybe_auto_backup(client, self.store, "x",
                                       force=True))
        self.assertEqual(len(client.documents), 1)
        self.assertEqual(client.documents[0][0], bm.OWNER_ID)


# --------------------------------------------------------------------------
# v1.1.8 regression tests — custom commands, AI fallback reply,
# per-user cooldown, custom /about text, Owner Panel All Bots overview.
# --------------------------------------------------------------------------

class TestV118Helpers(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v118_defaults(self):
        self.assertEqual(self.bot.get("custom_commands"), {})
        self.assertIsNone(self.bot.get("ai_fallback"))
        self.assertEqual(self.bot.get("cooldown_sec"), 0)
        self.assertIsNone(self.bot.get("about_text"))

    def test_add_custom_command_valid_and_persists(self):
        ok, msg = bm.add_bot_custom_command(
            self.store, self.bot, "/price", "Plans /help me dekho 🙂")
        self.assertTrue(ok, msg)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["custom_commands"]["/price"],
                         "Plans /help me dekho 🙂")

    def test_add_custom_command_rejects_bad_names(self):
        for bad in ("price", "/Price", "/UPPER", "/a-b", "/a b",
                    "/", "/x" * 32, "/start", "/help", "/about",
                    "/stats", "/broadcast"):
            ok, msg = bm.add_bot_custom_command(self.store, self.bot,
                                                bad, "reply")
            self.assertFalse(ok, bad)
            self.assertIn("Command", msg)
        # Boundary: 2 chars ok, 32 chars ok.
        ok, _ = bm.add_bot_custom_command(self.store, self.bot, "/ok", "r")
        self.assertTrue(ok)
        ok, _ = bm.add_bot_custom_command(
            self.store, self.bot, "/" + "a" * 31, "r")
        self.assertTrue(ok)

    def test_add_custom_command_rejects_empty_and_too_long_reply(self):
        ok, msg = bm.add_bot_custom_command(self.store, self.bot,
                                            "/price", "   ")
        self.assertFalse(ok)
        self.assertIn("khaali", msg)
        ok, msg = bm.add_bot_custom_command(
            self.store, self.bot, "/price",
            "x" * (bm.MAX_CUSTOM_COMMAND_REPLY_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_CUSTOM_COMMAND_REPLY_LEN), msg)

    def test_add_custom_command_duplicate_and_max(self):
        ok, _ = bm.add_bot_custom_command(self.store, self.bot,
                                          "/price", "plans")
        self.assertTrue(ok)
        ok, msg = bm.add_bot_custom_command(self.store, self.bot,
                                            "/price", "dobara")
        self.assertFalse(ok)
        self.assertIn("pehle se hai", msg)
        for i in range(bm.MAX_CUSTOM_COMMANDS_PER_BOT - 1):
            ok, _ = bm.add_bot_custom_command(
                self.store, self.bot, f"/c{i}", "r")
            self.assertTrue(ok)
        ok, msg = bm.add_bot_custom_command(self.store, self.bot,
                                            "/extra", "r")
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_CUSTOM_COMMANDS_PER_BOT), msg)

    def test_delete_custom_command(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price", "plans")
        self.assertTrue(bm.delete_bot_custom_command(
            self.store, self.bot, "/price"))
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["custom_commands"], {})
        self.assertFalse(bm.delete_bot_custom_command(
            self.store, self.bot, "/price"))
        self.assertFalse(bm.delete_bot_custom_command(
            self.store, self.bot, "/nope"))

    def test_set_ai_fallback_custom_default_and_too_long(self):
        self.assertEqual(bm.bot_ai_fallback_text(self.bot),
                         bm.AI_OFF_FALLBACK)
        ok, msg = bm.set_bot_ai_fallback(
            self.store, self.bot, "Main abhi rest pe hoon 🙂")
        self.assertTrue(ok, msg)
        self.assertEqual(bm.bot_ai_fallback_text(
            self.store.get_bot(self.bot["id"])),
            "Main abhi rest pe hoon 🙂")
        ok, msg = bm.set_bot_ai_fallback(
            self.store, self.bot, "x" * (bm.MAX_AI_FALLBACK_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_AI_FALLBACK_LEN), msg)
        # Empty resets to the default.
        ok, _ = bm.set_bot_ai_fallback(self.store, self.bot, "   ")
        self.assertTrue(ok)
        self.assertIsNone(
            self.store.get_bot(self.bot["id"])["ai_fallback"])
        self.assertEqual(bm.bot_ai_fallback_text(self.bot),
                         bm.AI_OFF_FALLBACK)

    def test_set_cooldown_valid_and_invalid(self):
        for secs, label in ((0, "Off"), (10, "10 sec"), (30, "30 sec"),
                            (60, "60 sec")):
            ok, msg = bm.set_bot_cooldown(self.store, self.bot, secs)
            self.assertTrue(ok, msg)
            self.assertIn(label, msg)
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["cooldown_sec"], secs)
            self.assertEqual(bm.cooldown_label(self.bot), label)
        for bad in (5, 45, 120, -10, "abc", None):
            ok, msg = bm.set_bot_cooldown(self.store, self.bot, bad)
            self.assertFalse(ok, bad)
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["cooldown_sec"], 60)

    def test_set_about_text_custom_default_and_too_long(self):
        self.assertEqual(bm.bot_about_text(self.bot),
                         bm.DEFAULT_ABOUT_TEXT)
        ok, msg = bm.set_bot_about_text(
            self.store, self.bot, "Main ek quiz bot hoon ❓")
        self.assertTrue(ok, msg)
        self.assertEqual(bm.bot_about_text(
            self.store.get_bot(self.bot["id"])),
            "Main ek quiz bot hoon ❓")
        ok, msg = bm.set_bot_about_text(
            self.store, self.bot, "x" * (bm.MAX_ABOUT_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_ABOUT_LEN), msg)
        # Empty resets to the default.
        ok, _ = bm.set_bot_about_text(self.store, self.bot, "   ")
        self.assertTrue(ok)
        self.assertIsNone(
            self.store.get_bot(self.bot["id"])["about_text"])
        self.assertEqual(bm.bot_about_text(self.bot),
                         bm.DEFAULT_ABOUT_TEXT)

    def test_normalize_backfills_v118_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        for field in ("custom_commands", "ai_fallback", "cooldown_sec",
                      "about_text"):
            b.pop(field, None)
        b["cooldown_sec"] = 45  # unknown value -> reset to Off
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["custom_commands"], {})
        self.assertIsNone(got["ai_fallback"])
        self.assertEqual(got["cooldown_sec"], 0)
        self.assertIsNone(got["about_text"])

    def test_export_import_roundtrip_new_fields(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price", "plans")
        bm.set_bot_ai_fallback(self.store, self.bot, "Rest pe hoon 🙂")
        bm.set_bot_cooldown(self.store, self.bot, 30)
        bm.set_bot_about_text(self.store, self.bot, "Quiz bot hoon ❓")
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["custom_commands"], {"/price": "plans"})
        self.assertEqual(exp_bot["ai_fallback"], "Rest pe hoon 🙂")
        self.assertEqual(exp_bot["cooldown_sec"], 30)
        self.assertEqual(exp_bot["about_text"], "Quiz bot hoon ❓")
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["custom_commands"], {"/price": "plans"})
        self.assertEqual(got["ai_fallback"], "Rest pe hoon 🙂")
        self.assertEqual(got["cooldown_sec"], 30)
        self.assertEqual(got["about_text"], "Quiz bot hoon ❓")

    def test_all_bots_overview_text(self):
        bot2 = _make_bot(self.store, owner=222)
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.bot["msg_count"] = 7
        bot2["on"] = False
        bot2["msg_count"] = 3
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        text = bm.all_bots_overview_text(self.store)
        self.assertIn("Total bots: 2", text)
        self.assertIn("Test Bot", text)
        self.assertIn("Users: 1", text)
        self.assertIn("Messages: 7", text)
        self.assertIn("Messages: 3", text)
        self.assertIn("🟢", text)
        self.assertIn("🔴", text)
        store3, _ = _make_store()
        self.assertIn("koi bot nahi",
                      bm.all_bots_overview_text(store3))


class TestV118Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["welcome"] = "Welcome dost!"
        self.bot["commands"]["/start"]["text"] = "Welcome dost!"
        self.bot["ai_chat"] = True
        self.store.set_bot(self.bot)
        bm._COOLDOWN_LAST.clear()

    def test_custom_command_served_with_mention_and_case(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price", "plans")
        for text in ("/price", "/price@testbot", "/PRICE", "/price extra"):
            r = bm.route_child_message(self.bot, text, 999)
            self.assertEqual(r["text"], "plans", text)
            self.assertFalse(r["ai"])

    def test_custom_command_cannot_shadow_start_or_help(self):
        self.assertFalse(bm.add_bot_custom_command(
            self.store, self.bot, "/start", "fake")[0])
        self.assertFalse(bm.add_bot_custom_command(
            self.store, self.bot, "/help", "fake")[0])
        r = bm.route_child_message(self.bot, "/start", 999)
        self.assertEqual(r["text"], "Welcome dost!")
        r = bm.route_child_message(self.bot, "/help", 999)
        self.assertIn("/start", r["text"])

    def test_custom_command_beats_ai_chat(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price", "plans")
        r = bm.route_child_message(self.bot, "/price", 999)
        self.assertFalse(r["ai"])
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999)
        self.assertTrue(r["ai"])

    def test_help_lists_custom_commands_and_about(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price", "plans")
        bm.set_bot_about_text(self.store, self.bot, "Quiz bot ❓")
        r = bm.route_child_message(self.bot, "/help", 999)
        self.assertIn("/price", r["text"])
        self.assertIn("/about", r["text"])
        # About not listed when unset and no template /about.
        bot2 = _make_bot(self.store, owner=222)
        r = bm.route_child_message(bot2, "/help", 999)
        self.assertNotIn("/about", r["text"])

    def test_about_served_for_every_bot_default_and_custom(self):
        # A plain bot has no /about command — still served, default.
        r = bm.route_child_message(self.bot, "/about", 999)
        self.assertEqual(r["text"], bm.DEFAULT_ABOUT_TEXT)
        bm.set_bot_about_text(self.store, self.bot, "Mera quiz bot ❓")
        r = bm.route_child_message(self.bot, "/about", 999)
        self.assertEqual(r["text"], "Mera quiz bot ❓")
        # Custom about beats the File Store template's /about text.
        tpl_bot = _make_bot(self.store, owner=333)
        bm.apply_template(tpl_bot, "filestore")
        r = bm.route_child_message(tpl_bot, "/about", 999)
        self.assertEqual(r["text"], bm.DEFAULT_ABOUT_TEXT)
        bm.set_bot_about_text(self.store, tpl_bot, "Files wala bot 📁")
        r = bm.route_child_message(tpl_bot, "/about", 999)
        self.assertEqual(r["text"], "Files wala bot 📁")

    def test_ai_off_uses_custom_fallback(self):
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        r = bm.route_child_message(self.bot, "kuch bhi", 999)
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], bm.AI_OFF_FALLBACK)
        bm.set_bot_ai_fallback(self.store, self.bot, "Rest pe hoon 🙂")
        r = bm.route_child_message(self.bot, "kuch bhi", 999)
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], "Rest pe hoon 🙂")

    def test_cooldown_blocks_ai_chat_only(self):
        bm.set_bot_cooldown(self.store, self.bot, 30)
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        # First AI message goes through and records the time.
        r = bm.route_child_message(self.bot, "hello ai", 999, now=1000)
        self.assertTrue(r["ai"])
        # Too fast: notice, no AI call.
        r = bm.route_child_message(self.bot, "dobara ai", 999, now=1010)
        self.assertFalse(r["ai"])
        self.assertIn("ruk jao", r["text"])
        # A blocked message does not extend the window.
        r = bm.route_child_message(self.bot, "phir ai", 999, now=1031)
        self.assertTrue(r["ai"])
        # Keywords and commands are never cooled down.
        r = bm.route_child_message(self.bot, "hi dost", 999, now=1032)
        self.assertEqual(r["text"], "Hiee! 🙂")
        r = bm.route_child_message(self.bot, "/start", 999, now=1033)
        self.assertEqual(r["text"], "Welcome dost!")
        # Another user is not affected by the first user's cooldown.
        r = bm.route_child_message(self.bot, "main naya hoon", 777,
                                   now=1034)
        self.assertTrue(r["ai"])

    def test_cooldown_off_never_blocks(self):
        r = bm.route_child_message(self.bot, "ek", 999, now=1000)
        self.assertTrue(r["ai"])
        r = bm.route_child_message(self.bot, "do", 999, now=1001)
        self.assertTrue(r["ai"])


class TestV118Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Commands / Fallback / Cooldown / About, and Owner
    Panel -> All Bots overview, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v118_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        for prefix in ("cmds:", "fallback:", "cooldown:", "about:"):
            self.assertIn(prefix + self.bot["id"], cbs)
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"kw:{self.bot['id']}", cbs)
        self.assertIn(f"aitoggle:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)

    def test_manage_screen_shows_custom_commands_and_cooldown(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price", "plans")
        bm.set_bot_cooldown(self.store, self.bot, 30)
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Custom commands: 1/10", text)
        self.assertIn("Cooldown: 30 sec", text)

    async def test_custom_commands_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"cmds:{self.bot['id']}")
            self.assertIn("Custom commands", q.message.edited[-1][0])
            self.assertIn("0/10", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"cmdadd:{self.bot['id']}", cbs)
            await h.callback(f"cmdadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "cmd_add")
            msg = await h.text("/price | Hamare plans /help me dekho 🙂")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["custom_commands"]["/price"],
                "Hamare plans /help me dekho 🙂")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertTrue(any("add ho gaya" in t
                                for t, _ in msg.replied))
            # List screen shows it, with a delete button.
            q2 = await h.callback(f"cmds:{self.bot['id']}")
            self.assertIn("/price", q2.message.edited[-1][0])
            self.assertIn("1/10", q2.message.edited[-1][0])
            cbs2 = _kb_callbacks(q2.message.edited[-1][1])
            self.assertIn(f"cmddel:{self.bot['id']}:0", cbs2)
            q3 = await h.callback(f"cmddel:{self.bot['id']}:0")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["custom_commands"], {})
            self.assertIn("0/10", q3.message.edited[-1][0])

    async def test_custom_command_bad_format_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"cmdadd:{self.bot['id']}")
            msg = await h.text("/price plans (no pipe)")
            self.assertTrue(any("Format" in t for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "cmd_add")
            msg2 = await h.text("/start | fake")
            self.assertTrue(any("reserved" in t or "galat" in t
                                for t, _ in msg2.replied))
            self.assertEqual(h.sess()["mode"], "cmd_add")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["custom_commands"], {})

    async def test_custom_command_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"cmdadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_fallback_flow_and_reset(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"fallback:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "fallback")
            self.assertIn("Fallback", q.message.edited[-1][0])
            self.assertIn("default", q.message.edited[-1][0])
            msg = await h.text("Main abhi rest pe hoon 🙂")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_fallback"],
                "Main abhi rest pe hoon 🙂")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertTrue(any("set ho gaya" in t
                                for t, _ in msg.replied))
            # The custom fallback is what an AI-off user now gets.
            self.bot["ai_chat"] = True
            bm.set_bot_ai_enabled(self.store, self.bot, False)
            r = bm.route_child_message(self.bot, "hi", 999)
            self.assertEqual(r["text"], "Main abhi rest pe hoon 🙂")
            # Reset button restores the default.
            await h.callback(f"fallback:{self.bot['id']}")
            q2 = await h.callback(f"fallback_reset:{self.bot['id']}")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["ai_fallback"])
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIn("Test Bot", q2.message.edited[-1][0])

    async def test_cooldown_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"cooldown:{self.bot['id']}")
            self.assertIn("Cooldown", q.message.edited[-1][0])
            self.assertIn("Off", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            for secs in ("0", "10", "30", "60"):
                self.assertIn(f"cooldown_set:{secs}", cbs)
            await h.callback("cooldown_set:30")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["cooldown_sec"], 30)
            q2 = await h.callback(f"cooldown:{self.bot['id']}")
            self.assertIn("30 sec", q2.message.edited[-1][0])
            # An invalid value never sticks.
            await h.callback("cooldown_set:45")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["cooldown_sec"], 30)
            await h.callback("cooldown_set:0")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["cooldown_sec"], 0)

    async def test_about_flow_and_reset(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"about:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "about")
            self.assertIn("About", q.message.edited[-1][0])
            self.assertIn(bm.DEFAULT_ABOUT_TEXT, q.message.edited[-1][0])
            msg = await h.text("Main ek quiz bot hoon ❓")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["about_text"],
                "Main ek quiz bot hoon ❓")
            self.assertEqual(h.sess()["mode"], "idle")
            r = bm.route_child_message(
                self.store.get_bot(self.bot["id"]), "/about", 999)
            self.assertEqual(r["text"], "Main ek quiz bot hoon ❓")
            # Reset button restores the default.
            await h.callback(f"about:{self.bot['id']}")
            await h.callback(f"about_reset:{self.bot['id']}")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["about_text"])
            r = bm.route_child_message(
                self.store.get_bot(self.bot["id"]), "/about", 999)
            self.assertEqual(r["text"], bm.DEFAULT_ABOUT_TEXT)

    async def test_panel_bots_overview_flow(self):
        bot2 = _make_bot(self.store, owner=222)
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.bot["msg_count"] = 7
        bot2["on"] = False
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_bots")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_bots_overview", cbs)
            q2 = await h.callback("panel_bots_overview")
            text = q2.message.edited[-1][0]
            self.assertIn("Overview", text)
            self.assertIn("Total bots: 2", text)
            self.assertIn("Test Bot", text)
            self.assertIn("Users: 1", text)
            self.assertIn("Messages: 7", text)
            self.assertIn("🟢", text)
            self.assertIn("🔴", text)
            # Read-only: only a Back button.
            cbs2 = _kb_callbacks(q2.message.edited[-1][1])
            self.assertEqual(cbs2, ["back"])

    async def test_panel_bots_overview_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_bots_overview")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))


# --------------------------------------------------------------------------
# v1.1.9 regression tests — per-bot top-commands analytics, new-user
# alert, reset stats, welcome on/off, Owner Panel broadcast history.
# --------------------------------------------------------------------------

class TestV119Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v119_defaults(self):
        self.assertEqual(self.bot.get("cmd_counts"), {})
        self.assertTrue(self.bot.get("new_user_alert"))
        self.assertTrue(self.bot.get("welcome_enabled"))

    def test_record_bot_message_counts_per_command(self):
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "/help@testbot")
        bm.record_bot_message(self.bot, "/PRICE")
        bm.record_bot_message(self.bot, "hello")
        bm.record_bot_message(self.bot, "/unknown cmd")
        self.assertEqual(self.bot["msg_count"], 6)
        self.assertEqual(self.bot["cmd_count"], 5)
        self.assertEqual(self.bot["cmd_counts"], {
            "/start": 2, "/help": 1, "/price": 1, "/unknown": 1})

    def test_top_commands_sorted_and_capped(self):
        self.bot["cmd_counts"] = {"/a": 2, "/b": 5, "/c": 5, "/d": 1,
                                  "/e": 3, "/f": 4, "/g": 0}
        self.assertEqual(bm.top_commands(self.bot),
                         [("/b", 5), ("/c", 5), ("/f", 4), ("/e", 3),
                          ("/a", 2)])
        self.assertEqual(len(bm.top_commands(self.bot, limit=2)), 2)
        self.assertEqual(bm.top_commands({}), [])
        self.assertEqual(bm.top_commands({"cmd_counts": "nope"}), [])

    def test_bot_detail_stats_shows_top_commands(self):
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "/help")
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Top commands:", text)
        self.assertIn("/start — 2", text)
        self.assertIn("/help — 1", text)
        # No commands yet: the empty line, not a crash.
        other = _make_bot(self.store, owner=222)
        self.assertIn("abhi koi nahi",
                      bm.bot_detail_stats_text(other))

    def test_normalize_backfills_v119_fields(self):
        old = {"id": "old1", "name": "Old", "token": "T",
               "cmd_counts": "broken"}
        bm._normalize_bot_fields(old)
        self.assertEqual(old["cmd_counts"], {})
        self.assertTrue(old["new_user_alert"])
        self.assertTrue(old["welcome_enabled"])
        # Explicit False values are kept, not overwritten.
        old2 = {"id": "old2", "name": "Old2", "token": "T",
                "new_user_alert": False, "welcome_enabled": False}
        bm._normalize_bot_fields(old2)
        self.assertFalse(old2["new_user_alert"])
        self.assertFalse(old2["welcome_enabled"])

    def test_export_import_roundtrip_new_fields(self):
        self.bot["cmd_counts"] = {"/start": 3, "/help": 1}
        bm.set_new_user_alert(self.store, self.bot, False)
        bm.set_welcome_enabled(self.store, self.bot, False)
        bm.record_broadcast_history(
            self.store, "👥 All users", 2,
            now=datetime(2026, 12, 9, 0, 21, tzinfo=timezone.utc))
        raw = bm.export_data_bytes(self.store)
        store2, _ = _make_store()
        ok, _info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["cmd_counts"], {"/start": 3, "/help": 1})
        self.assertFalse(got["new_user_alert"])
        self.assertFalse(got["welcome_enabled"])
        self.assertEqual(len(store2.data["broadcast_history"]), 1)
        self.assertEqual(store2.data["broadcast_history"][0]["sent"], 2)
        self.assertEqual(
            store2.data["broadcast_history"][0]["target"], "👥 All users")
        self.assertIn("05:51 AM IST",
                      store2.data["broadcast_history"][0]["ts"])

    def test_reset_bot_stats_clears_only_counts(self):
        self.bot["msg_count"] = 12
        self.bot["cmd_count"] = 7
        self.bot["cmd_counts"] = {"/start": 5, "/help": 2}
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.add_bot_keyword(self.store, self.bot, "price", "plans dekho")
        self.store.set_bot(self.bot)
        info = bm.reset_bot_stats(self.store, self.bot)
        self.assertIn("Stats reset kar diye", info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 0)
        self.assertEqual(got["cmd_count"], 0)
        self.assertEqual(got["cmd_counts"], {})
        # Users, keywords and everything else are untouched.
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])
        self.assertEqual(got["keywords"], {"price": "plans dekho"})
        self.assertTrue(got["welcome_enabled"])

    def test_welcome_toggle_helpers(self):
        self.assertTrue(bm.is_welcome_enabled(self.bot))
        self.assertEqual(bm.default_welcome_text(self.bot),
                         "Namaste! Main Test Bot hoon 🙂 /help likho.")
        bm.set_welcome_enabled(self.store, self.bot, False)
        self.assertFalse(bm.is_welcome_enabled(
            self.store.get_bot(self.bot["id"])))
        bm.set_welcome_enabled(self.store, self.bot, True)
        self.assertTrue(bm.is_welcome_enabled(
            self.store.get_bot(self.bot["id"])))

    def test_new_user_alert_toggle_helpers(self):
        self.assertTrue(bm.is_new_user_alert_enabled(self.bot))
        bm.set_new_user_alert(self.store, self.bot, False)
        self.assertFalse(bm.is_new_user_alert_enabled(
            self.store.get_bot(self.bot["id"])))
        bm.set_new_user_alert(self.store, self.bot, True)
        self.assertTrue(bm.is_new_user_alert_enabled(
            self.store.get_bot(self.bot["id"])))

    def test_broadcast_history_record_and_cap(self):
        self.assertIn("Koi broadcast abhi tak nahi",
                      bm.broadcast_history_text(self.store))
        for i in range(6):
            bm.record_broadcast_history(
                self.store, f"T{i}", i,
                now=datetime(2026, 12, 9, 0, 10 + i, tzinfo=timezone.utc))
        history = self.store.data["broadcast_history"]
        self.assertEqual(len(history), 5)  # capped at 5, oldest dropped
        self.assertEqual([h["target"] for h in history],
                         ["T1", "T2", "T3", "T4", "T5"])
        text = bm.broadcast_history_text(self.store)
        # Newest first.
        self.assertLess(text.index("T5"), text.index("T4"))
        self.assertNotIn("T0", text)
        self.assertIn("T5", text)
        self.assertIn("5 users", text)
        self.assertIn("05:45 AM IST", text)


class TestV119Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.set_bot_welcome(self.store, self.bot, "Mera swagat! 🙏")
        self.bot = self.store.get_bot(self.bot["id"])

    def test_start_uses_custom_welcome_when_on(self):
        r = bm.route_child_message(self.bot, "/start", 999)
        self.assertEqual(r["text"], "Mera swagat! 🙏")

    def test_start_uses_default_greeting_when_off(self):
        bm.set_welcome_enabled(self.store, self.bot, False)
        bot = self.store.get_bot(self.bot["id"])
        r = bm.route_child_message(bot, "/start", 999)
        self.assertEqual(r["text"], bm.default_welcome_text(bot))
        self.assertNotIn("Mera swagat", r["text"])
        # Switching back ON restores the custom welcome.
        bm.set_welcome_enabled(self.store, bot, True)
        r2 = bm.route_child_message(
            self.store.get_bot(bot["id"]), "/start", 999)
        self.assertEqual(r2["text"], "Mera swagat! 🙏")

    def test_welcome_off_does_not_break_other_commands(self):
        bm.set_welcome_enabled(self.store, self.bot, False)
        bot = self.store.get_bot(self.bot["id"])
        r = bm.route_child_message(bot, "/help", 999)
        self.assertIn("/start", r["text"])
        r2 = bm.route_child_message(bot, "/about", 999)
        self.assertEqual(r2["text"], bm.DEFAULT_ABOUT_TEXT)


class TestV119NewUserAlert(unittest.IsolatedAsyncioTestCase):
    """Per-bot new-user alert: the owner gets a DM on a user's FIRST
    message to a child bot — never on the second, never when OFF,
    never for the bot's own owner."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_alert_sent_on_first_message_only(self):
        client = _FakeMasterClient()
        sent = await bm.maybe_send_new_user_alert(
            client, self.bot, 555, "Rahul", True)
        self.assertTrue(sent)
        self.assertEqual(len(client.sent), 1)
        uid, text = client.sent[0]
        self.assertEqual(uid, self.OWNER)
        self.assertIn("Rahul", text)
        self.assertIn("555", text)
        self.assertIn("Test Bot", text)
        # Second message from the same user: no alert.
        sent2 = await bm.maybe_send_new_user_alert(
            client, self.bot, 555, "Rahul", False)
        self.assertFalse(sent2)
        self.assertEqual(len(client.sent), 1)

    async def test_no_alert_when_toggle_off(self):
        bm.set_new_user_alert(self.store, self.bot, False)
        client = _FakeMasterClient()
        sent = await bm.maybe_send_new_user_alert(
            client, self.store.get_bot(self.bot["id"]), 555, "Rahul", True)
        self.assertFalse(sent)
        self.assertEqual(client.sent, [])

    async def test_no_alert_for_bot_owner(self):
        client = _FakeMasterClient()
        sent = await bm.maybe_send_new_user_alert(
            client, self.bot, 111, "Owner", True)
        self.assertFalse(sent)
        self.assertEqual(client.sent, [])

    async def test_send_failure_never_raises(self):
        client = _FakeMasterClient(fail_uids={self.OWNER})
        sent = await bm.maybe_send_new_user_alert(
            client, self.bot, 555, "Rahul", True)
        self.assertFalse(sent)
        sent_none = await bm.maybe_send_new_user_alert(
            None, self.bot, 555, "Rahul", True)
        self.assertFalse(sent_none)

    async def test_child_route_alerts_first_message(self):
        """End-to-end through the real child _route handler: a new
        user's first message alerts the owner, the second does not,
        and the bot owner's own message does not."""
        old_store, old_sessions = bm.STORE, bm.SESSIONS
        old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        client = _FakeMasterClient()
        bm.MASTER_CLIENT = client
        try:
            app = Client("t-child-alert", api_id=123, api_hash="abc",
                         bot_token="1:abc", in_memory=True)
            bm._register_child_handlers(app, self.bot["id"])
            await asyncio.sleep(0.1)
            route = None
            for handlers in app.dispatcher.groups.values():
                for hh in handlers:
                    if hh.callback.__name__ == "_route":
                        route = hh.callback
            self.assertIsNotNone(route)

            class _FakeChildUser:
                def __init__(self, uid, name):
                    self.id = uid
                    self.first_name = name
                    self.is_bot = False

            class _FakeChildMsg:
                def __init__(self, uid, name, text):
                    self.from_user = _FakeChildUser(uid, name)
                    self.text = text
                    self.caption = None
                    self.reply_to_message = None
                    self.replied = []

                async def reply_text(self, text, **_kw):
                    self.replied.append(text)

            await route(None, _FakeChildMsg(555, "Rahul", "/start"))
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])
            self.assertEqual(got["msg_count"], 1)
            self.assertEqual(got["cmd_counts"], {"/start": 1})
            self.assertEqual(len(client.sent), 1)
            self.assertEqual(client.sent[0][0], self.OWNER)
            self.assertIn("Rahul", client.sent[0][1])
            self.assertIn("555", client.sent[0][1])
            # Second message: user recorded, counts up, no new alert.
            await route(None, _FakeChildMsg(555, "Rahul", "hello"))
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["msg_count"], 2)
            self.assertEqual(len(client.sent), 1)
            # The bot owner's own first message: no alert.
            await route(None, _FakeChildMsg(111, "Owner", "/start"))
            self.assertEqual(len(client.sent), 1)
            # Alert OFF: a brand-new user gets no alert either.
            bm.set_new_user_alert(
                self.store, self.store.get_bot(self.bot["id"]), False)
            await route(None, _FakeChildMsg(888, "Neha", "/start"))
            self.assertEqual(len(client.sent), 1)
            self.assertEqual(
                len(self.store.get_bot(self.bot["id"])["users"]), 3)
        finally:
            bm.STORE = old_store
            bm.SESSIONS = old_sessions
            bm.MASTER_CLIENT = old_master


class TestV119Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Welcome toggle / New user alert / Reset stats, and
    Owner Panel -> Broadcast history, driven through the master
    harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def _callback_with_client(self, h, client, data):
        q = _FakeQuery(h.user_id, data)
        await h.cbs["_callbacks"](client, q)
        return q

    def test_manage_keyboard_has_v119_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"welcometoggle:{self.bot['id']}", cbs)
        self.assertIn(f"newalert:{self.bot['id']}", cbs)
        self.assertIn(f"resetstats:{self.bot['id']}", cbs)
        self.assertTrue(any("Welcome: ON" in t for t in labels))
        self.assertTrue(any("New user alert: ON" in t for t in labels))
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"bstats:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)
        # Owner Panel has the history button.
        panel_cbs = [b.callback_data for row in bm.panel_kb().inline_keyboard
                     for b in row]
        self.assertIn("panel_bcast_history", panel_cbs)

    async def test_welcome_toggle_flow(self):
        bm.set_bot_welcome(self.store, self.bot, "Mera swagat! 🙏")
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"welcome:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "welcome")
            self.assertIn("ON ✅", q.message.edited[-1][0])
            self.assertIn("Mera swagat", q.message.edited[-1][0])
            # Toggle OFF from the manage screen (the welcome screen
            # does not push nav, so we are still on manage).
            q2 = await h.callback(f"welcometoggle:{self.bot['id']}")
            self.assertFalse(bm.is_welcome_enabled(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in q2.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("Welcome: OFF" in t for t in labels))
            r = bm.route_child_message(
                self.store.get_bot(self.bot["id"]), "/start", 999)
            self.assertEqual(r["text"], bm.default_welcome_text(self.bot))
            # Toggle back ON: custom welcome returns.
            await h.callback(f"welcometoggle:{self.bot['id']}")
            self.assertTrue(bm.is_welcome_enabled(
                self.store.get_bot(self.bot["id"])))
            r2 = bm.route_child_message(
                self.store.get_bot(self.bot["id"]), "/start", 999)
            self.assertEqual(r2["text"], "Mera swagat! 🙏")

    async def test_new_user_alert_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"newalert:{self.bot['id']}")
            self.assertFalse(bm.is_new_user_alert_enabled(
                self.store.get_bot(self.bot["id"])))
            q = await h.callback(f"newalert:{self.bot['id']}")
            self.assertTrue(bm.is_new_user_alert_enabled(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("New user alert: ON" in t for t in labels))

    async def test_new_user_alert_toggle_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"newalert:{self.bot['id']}")
            self.assertTrue(bm.is_new_user_alert_enabled(
                self.store.get_bot(self.bot["id"])))

    async def test_reset_stats_flow(self):
        self.bot["msg_count"] = 12
        self.bot["cmd_count"] = 7
        self.bot["cmd_counts"] = {"/start": 5, "/help": 2}
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.add_bot_keyword(self.store, self.bot, "price", "plans dekho")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"resetstats:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Stats reset kar dun", text)
            self.assertIn("Messages: 12", text)
            self.assertIn("Commands: 7", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"resetstats_yes:{self.bot['id']}", cbs)
            self.assertIn("back", cbs)
            q2 = await h.callback(f"resetstats_yes:{self.bot['id']}")
            self.assertIn("Stats reset kar diye",
                          q2.message.edited[-1][0])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["msg_count"], 0)
            self.assertEqual(got["cmd_count"], 0)
            self.assertEqual(got["cmd_counts"], {})
            # Users and keywords survived the reset.
            self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])
            self.assertEqual(got["keywords"], {"price": "plans dekho"})
            # The Stats screen now shows the empty top-commands line.
            q3 = await h.callback(f"bstats:{self.bot['id']}")
            self.assertIn("Messages served: 0", q3.message.edited[-1][0])
            self.assertIn("abhi koi nahi", q3.message.edited[-1][0])

    async def test_reset_stats_cancel_leaves_counts(self):
        self.bot["msg_count"] = 9
        self.bot["cmd_count"] = 4
        self.bot["cmd_counts"] = {"/start": 4}
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"resetstats:{self.bot['id']}")
            q = await h.callback("back")
            self.assertIn("Test Bot", q.message.edited[-1][0])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["msg_count"], 9)
            self.assertEqual(got["cmd_count"], 4)
            self.assertEqual(got["cmd_counts"], {"/start": 4})

    async def test_reset_stats_other_user_cannot(self):
        self.bot["msg_count"] = 9
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"resetstats_yes:{self.bot['id']}")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["msg_count"], 9)

    async def test_broadcast_history_flow(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_bcast_history")
            self.assertIn("Koi broadcast abhi tak nahi",
                          q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertEqual(cbs, ["back"])  # read-only: Back only
            bm.record_broadcast_history(
                self.store, "👥 All users", 3,
                now=datetime(2026, 12, 9, 0, 21, tzinfo=timezone.utc))
            bm.record_broadcast_history(
                self.store, "🤖 Bot owners only", 1,
                now=datetime(2026, 12, 9, 0, 30, tzinfo=timezone.utc))
            q2 = await h.callback("panel_bcast_history")
            text = q2.message.edited[-1][0]
            self.assertIn("Broadcast history", text)
            self.assertIn("👥 All users: 3 users", text)
            self.assertIn("🤖 Bot owners only: 1 users", text)
            # Newest first.
            self.assertLess(text.index("Bot owners only"),
                            text.index("All users"))
            self.assertIn("06:00 AM IST", text)

    async def test_broadcast_history_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_bcast_history")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))

    async def test_owner_broadcast_send_records_history(self):
        self.store.data["users"]["222"] = {"bots": []}
        self.store.save()
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            await h.callback("panel_broadcast")
            await h.callback("panel_bc_target:all")
            self.assertEqual(h.sess()["mode"], "panel_broadcast")
            msg = await h.text("Hello sabko! 🌞")
            self.assertTrue(any("Broadcast preview" in t
                                for t, _ in msg.replied))
            client = _FakeMasterClient()
            q = await self._callback_with_client(h, client, "bc_send")
            self.assertEqual(sorted(u for u, _ in client.sent), [111, 222])
            self.assertIn("Broadcast ho gaya", q.message.edited[-1][0])
            history = self.store.data["broadcast_history"]
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["target"], "👥 All users")
            self.assertEqual(history[0]["sent"], 2)
            # The history screen shows it.
            q2 = await h.callback("panel_bcast_history")
            self.assertIn("👥 All users: 2 users",
                          q2.message.edited[-1][0])


# --------------------------------------------------------------------------
# v1.1.10 — custom /help text, per-bot restart, per-bot block/unblock,
# child-bot /feedback, messages-today stats.
# --------------------------------------------------------------------------

class TestV1110Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1110_defaults(self):
        self.assertIsNone(self.bot.get("help_text"))
        self.assertEqual(self.bot.get("blocked_ids"), [])
        self.assertEqual(self.bot.get("feedback_count"), 0)
        daily = self.bot.get("daily_msgs")
        self.assertEqual(daily["date"],
                         datetime.now(bm.IST).strftime("%Y-%m-%d"))
        self.assertEqual(daily["count"], 0)

    def test_set_help_text_and_custom_help_wins(self):
        ok, info = bm.set_bot_help_text(
            self.store, self.bot, "Meri madad: /start dabao, bas 🙂")
        self.assertTrue(ok, info)
        self.assertIn("set ho gaya", info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["help_text"], "Meri madad: /start dabao, bas 🙂")
        self.assertEqual(bm.help_text(got),
                         "Meri madad: /start dabao, bas 🙂")
        # Routing uses the custom text too.
        r = bm.route_child_message(got, "/help", 999)
        self.assertEqual(r["text"], "Meri madad: /start dabao, bas 🙂")

    def test_set_help_text_too_long_rejected(self):
        ok, info = bm.set_bot_help_text(self.store, self.bot, "x" * 501)
        self.assertFalse(ok)
        self.assertIn("500", info)
        self.assertIsNone(self.store.get_bot(self.bot["id"])["help_text"])
        # Exactly 500 chars is fine.
        ok2, _ = bm.set_bot_help_text(self.store, self.bot, "y" * 500)
        self.assertTrue(ok2)

    def test_set_help_text_empty_resets_to_default(self):
        bm.set_bot_help_text(self.store, self.bot, "Custom help 🙂")
        ok, info = bm.set_bot_help_text(self.store, self.bot, "   ")
        self.assertTrue(ok, info)
        self.assertIn("reset", info)
        got = self.store.get_bot(self.bot["id"])
        self.assertIsNone(got["help_text"])
        self.assertIn("/start", bm.help_text(got))
        self.assertIn("/feedback", bm.help_text(got))

    def test_auto_help_lists_feedback(self):
        text = bm.help_text(self.bot)
        self.assertIn("/start", text)
        self.assertIn("/feedback", text)

    def test_daily_msgs_roll_forward(self):
        day1 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        day2 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=day1)
        bm.record_bot_message(self.bot, "hello", now=day1)
        self.assertEqual(self.bot["daily_msgs"],
                         {"date": "2026-12-09", "count": 2})
        self.assertEqual(bm.daily_msgs_today(self.bot, now=day1), 2)
        # Next IST day: count resets to 1, not 3.
        bm.record_bot_message(self.bot, "morning", now=day2)
        self.assertEqual(self.bot["daily_msgs"],
                         {"date": "2026-12-10", "count": 1})
        self.assertEqual(bm.daily_msgs_today(self.bot, now=day2), 1)
        # A stale date reads as 0.
        self.assertEqual(bm.daily_msgs_today(self.bot, now=day1), 0)

    def test_stats_text_shows_today_and_feedback(self):
        # "Today" is dynamic (was hardcoded 2026-12-09): the Stats
        # text reads the real clock, so the seeded messages must be
        # dated today or "Aaj" reads 0 once the date moves on.
        day = datetime.now(timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=day)
        bm.record_bot_message(self.bot, "/start", now=day)
        self.bot["feedback_count"] = 3
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Aaj: 2 msgs", text)
        self.assertIn("Feedback: 3", text)
        self.assertIn("Messages served: 2", text)

    def test_block_helpers_and_owner_never_blockable(self):
        self.assertFalse(bm.is_bot_user_blocked(self.bot, 555))
        self.assertTrue(
            bm.set_bot_user_blocked(self.store, self.bot, 555, True))
        self.assertTrue(bm.is_bot_user_blocked(
            self.store.get_bot(self.bot["id"]), 555))
        # The bot's own owner can never be blocked.
        self.assertFalse(
            bm.set_bot_user_blocked(self.store, self.bot, 111, True))
        self.assertFalse(bm.is_bot_user_blocked(self.bot, 111))
        # Unblock restores normal handling.
        self.assertTrue(
            bm.set_bot_user_blocked(self.store, self.bot, 555, False))
        self.assertFalse(bm.is_bot_user_blocked(
            self.store.get_bot(self.bot["id"]), 555))
        # Blocking twice does not duplicate the id.
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["blocked_ids"], [555])

    def test_users_text_shows_blocked_mark(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        text = bm.bot_users_text(self.store.get_bot(self.bot["id"]))
        self.assertIn("🚫 Rahul", text)
        self.assertNotIn("🚫 Neha", text)

    def test_parse_feedback_text(self):
        ok, body = bm.parse_feedback_text("/feedback Bot bahut achha hai 🙂")
        self.assertTrue(ok)
        self.assertEqual(body, "Bot bahut achha hai 🙂")
        # @botname mention never leaks into the feedback.
        ok2, body2 = bm.parse_feedback_text("/feedback@testbot shabaash")
        self.assertTrue(ok2)
        self.assertEqual(body2, "shabaash")
        # Empty: usage hint, not a crash.
        ok3, err3 = bm.parse_feedback_text("/feedback")
        self.assertFalse(ok3)
        self.assertIn("/feedback", err3)
        ok4, err4 = bm.parse_feedback_text("/feedback   ")
        self.assertFalse(ok4)
        # Too long: rejected with the limit.
        ok5, err5 = bm.parse_feedback_text("/feedback " + "z" * 301)
        self.assertFalse(ok5)
        self.assertIn("300", err5)
        ok6, _ = bm.parse_feedback_text("/feedback " + "z" * 300)
        self.assertTrue(ok6)

    def test_normalize_backfills_v1110_fields(self):
        old = {"id": "old1", "name": "Old", "token": "T",
               "blocked_ids": "broken", "feedback_count": "nope",
               "daily_msgs": {"date": "not-a-date", "count": "x"}}
        bm._normalize_bot_fields(old)
        self.assertIsNone(old["help_text"])
        self.assertEqual(old["blocked_ids"], [])
        self.assertEqual(old["feedback_count"], 0)
        self.assertEqual(old["daily_msgs"]["count"], 0)
        self.assertRegex(old["daily_msgs"]["date"], r"^\d{4}-\d{2}-\d{2}$")
        # Damaged blocked_ids entries (non-int) are dropped, ints kept.
        old2 = {"id": "old2", "name": "Old2", "token": "T",
                "blocked_ids": [555, "x", None], "feedback_count": 4,
                "daily_msgs": {"date": "2026-12-09", "count": 7}}
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["blocked_ids"], [555])
        self.assertEqual(old2["feedback_count"], 4)
        self.assertEqual(old2["daily_msgs"],
                         {"date": "2026-12-09", "count": 7})

    def test_export_import_roundtrip_new_fields(self):
        bm.set_bot_help_text(self.store, self.bot, "Meri madad 🙂")
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        self.bot["feedback_count"] = 5
        self.bot["daily_msgs"] = {"date": "2026-12-09", "count": 11}
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        store2, _ = _make_store()
        ok, _info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["help_text"], "Meri madad 🙂")
        self.assertEqual(got["blocked_ids"], [555])
        self.assertEqual(got["feedback_count"], 5)
        self.assertEqual(got["daily_msgs"],
                         {"date": "2026-12-09", "count": 11})

    def test_old_bot_backfilled_on_load(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        for field in ("help_text", "blocked_ids", "feedback_count",
                      "daily_msgs"):
            data["bots"][bot["id"]].pop(field, None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        reloaded = bm.Store(path)
        got = reloaded.get_bot(bot["id"])
        self.assertIsNone(got["help_text"])
        self.assertEqual(got["blocked_ids"], [])
        self.assertEqual(got["feedback_count"], 0)
        self.assertEqual(got["daily_msgs"]["count"], 0)
        self.assertEqual(got["daily_msgs"]["date"],
                         datetime.now(bm.IST).strftime("%Y-%m-%d"))


class TestV1110Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_feedback_routes_with_thanks_and_payload(self):
        r = bm.route_child_message(
            self.bot, "/feedback Bot bahut achha hai 🙂", 999)
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], bm.FEEDBACK_THANKS)
        self.assertEqual(r["feedback"], "Bot bahut achha hai 🙂")

    def test_feedback_empty_gives_usage_hint(self):
        r = bm.route_child_message(self.bot, "/feedback", 999)
        self.assertFalse(r["ai"])
        self.assertNotIn("feedback", r)
        self.assertIn("/feedback", r["text"])

    def test_feedback_too_long_rejected(self):
        r = bm.route_child_message(self.bot, "/feedback " + "z" * 301, 999)
        self.assertFalse(r["ai"])
        self.assertNotIn("feedback", r)
        self.assertIn("300", r["text"])

    def test_feedback_works_when_ai_off_and_on(self):
        self.bot["ai_chat"] = False
        r = bm.route_child_message(self.bot, "/feedback accha bot", 999)
        self.assertEqual(r.get("feedback"), "accha bot")
        self.bot["ai_chat"] = True
        r2 = bm.route_child_message(self.bot, "/feedback accha bot", 999)
        self.assertEqual(r2.get("feedback"), "accha bot")
        self.assertFalse(r2["ai"])

    def test_feedback_with_bot_mention(self):
        r = bm.route_child_message(
            self.bot, "/feedback@testbot shabaash", 999)
        self.assertEqual(r.get("feedback"), "shabaash")

    def test_feedback_not_counted_as_command(self):
        bm.record_bot_message(self.bot, "/feedback accha bot")
        bm.record_bot_message(self.bot, "/start")
        self.assertEqual(self.bot["msg_count"], 2)
        self.assertEqual(self.bot["cmd_count"], 1)
        self.assertEqual(self.bot["cmd_counts"], {"/start": 1})
        # ...but it IS counted in today's messages.
        self.assertEqual(bm.daily_msgs_today(self.bot), 2)

    def test_help_uses_custom_text_when_set(self):
        bm.set_bot_help_text(self.store, self.bot, "Custom help 🙂")
        r = bm.route_child_message(
            self.store.get_bot(self.bot["id"]), "/help", 999)
        self.assertEqual(r["text"], "Custom help 🙂")


class TestV1110Feedback(unittest.IsolatedAsyncioTestCase):
    """Child-bot /feedback: owner DM + count, best-effort send."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_maybe_send_feedback_dms_owner_and_counts(self):
        client = _FakeMasterClient()
        sent = await bm.maybe_send_feedback(
            client, self.store, self.bot, 555, "Rahul", "Bot bahut achha hai")
        self.assertTrue(sent)
        self.assertEqual(len(client.sent), 1)
        uid, text = client.sent[0]
        self.assertEqual(uid, 111)  # the bot's owner, not the master OWNER
        self.assertIn("Rahul", text)
        self.assertIn("555", text)
        self.assertIn("Bot bahut achha hai", text)
        self.assertIn("Test Bot", text)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["feedback_count"], 1)

    async def test_feedback_count_rises_even_when_send_fails(self):
        client = _FakeMasterClient(fail_uids={111})
        sent = await bm.maybe_send_feedback(
            client, self.store, self.bot, 555, "Rahul", "hello")
        self.assertFalse(sent)
        self.assertEqual(client.sent, [])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["feedback_count"], 1)
        sent_none = await bm.maybe_send_feedback(
            None, self.store, self.bot, 555, "Rahul", "hello")
        self.assertFalse(sent_none)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["feedback_count"], 2)


class TestV1110ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: /feedback and
    the per-bot block."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _route(self):
        app = Client("t-child-v1110", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text):
            self.from_user = TestV1110ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_feedback_flow_end_to_end(self):
        route = await self._route()
        # AI OFF: /feedback must still work.
        self.bot["ai_chat"] = False
        self.store.set_bot(self.bot)
        await route(None, self._FakeChildMsg(
            555, "Rahul", "/feedback Bot bahut achha hai 🙂"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["feedback_count"], 1)
        self.assertEqual(got["msg_count"], 1)
        # Not counted as a command...
        self.assertEqual(got["cmd_count"], 0)
        self.assertEqual(got["cmd_counts"], {})
        # ...but counted in today's messages.
        self.assertEqual(got["daily_msgs"]["count"], 1)
        # Owner got the feedback DM (from the master client), user got
        # thanks. Note: the first message also fires the v1.1.9
        # new-user alert to the master OWNER — filter by recipient.
        feedback_dms = [s for s in self.client.sent if s[0] == 111]
        self.assertEqual(len(feedback_dms), 1)
        self.assertIn("Rahul", feedback_dms[0][1])
        self.assertIn("555", feedback_dms[0][1])
        self.assertIn("Bot bahut achha hai", feedback_dms[0][1])
        alerts = [s for s in self.client.sent
                  if s[0] == TestV1110ChildRoute.OWNER]
        self.assertEqual(len(alerts), 1)
        # Second feedback: count 2, still no cmd_counts entry.
        await route(None, self._FakeChildMsg(555, "Rahul", "/feedback ek aur"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["feedback_count"], 2)
        self.assertEqual(got["cmd_counts"], {})
        feedback_dms = [s for s in self.client.sent if s[0] == 111]
        self.assertEqual(len(feedback_dms), 2)

    async def test_blocked_user_gets_only_notice(self):
        route = await self._route()
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        msg = self._FakeChildMsg(555, "Rahul", "/start")
        await route(None, msg)
        # Exactly one polite notice, nothing else.
        self.assertEqual(msg.replied, [bm.BOT_BLOCKED_MSG])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["users"], [])
        self.assertEqual(got["msg_count"], 0)
        self.assertEqual(got["cmd_counts"], {})
        self.assertEqual(got["daily_msgs"]["count"], 0)
        self.assertEqual(self.client.sent, [])  # no new-user alert
        # Unblock: the same message is handled normally again.
        bm.set_bot_user_blocked(self.store, self.bot, 555, False)
        msg2 = self._FakeChildMsg(555, "Rahul", "/start")
        await route(None, msg2)
        self.assertNotEqual(msg2.replied, [bm.BOT_BLOCKED_MSG])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 1)
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])

    async def test_blocked_owner_message_still_works(self):
        # The bot's owner can never be blocked, so their messages
        # always go through — even if someone tried to block them.
        route = await self._route()
        self.assertFalse(
            bm.set_bot_user_blocked(self.store, self.bot, 111, True))
        msg = self._FakeChildMsg(111, "Owner", "/start")
        await route(None, msg)
        self.assertNotEqual(msg.replied, [bm.BOT_BLOCKED_MSG])
        self.assertEqual(self.store.get_bot(self.bot["id"])["msg_count"], 1)


class TestV1110Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Help text editor, Restart, Users block/unblock,
    driven through the master harness."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v1110_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"helptext:{self.bot['id']}", cbs)
        self.assertIn(f"restart:{self.bot['id']}", cbs)
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"bstats:{self.bot['id']}", cbs)
        self.assertIn(f"busers:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)

    def test_manage_screen_shows_help_state(self):
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Help text: Default", text)
        bm.set_bot_help_text(self.store, self.bot, "Custom 🙂")
        text2, _kb2 = bm.screen_for(self.store, nav, 111)
        self.assertIn("Help text: Set ✅", text2)

    async def test_help_text_editor_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"helptext:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "helptext")
            self.assertIn("default", q.message.edited[-1][0])
            self.assertIn("/start", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"helptext_reset:{self.bot['id']}", cbs)
            msg = await h.text("Meri madad: /start dabao 🙂")
            self.assertIn("Help text set ho gaya",
                          [t for t, _ in msg.replied][0])
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["help_text"],
                "Meri madad: /start dabao 🙂")
            # The manage screen now shows Set.
            q2 = await h.callback(f"helptext:{self.bot['id']}")
            self.assertIn("custom", q2.message.edited[-1][0])
            self.assertIn("Meri madad", q2.message.edited[-1][0])
            # Reset restores the default.
            q3 = await h.callback(f"helptext_reset:{self.bot['id']}")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["help_text"])
            self.assertIn("Help text: Default", q3.message.edited[-1][0])

    async def test_help_text_too_long_rejected_in_flow(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"helptext:{self.bot['id']}")
            msg = await h.text("x" * 501)
            self.assertTrue(any("500" in t for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "helptext")  # retry allowed
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["help_text"])

    async def test_help_text_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"helptext:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["help_text"])

    async def test_restart_confirm_and_success(self):
        self.bot["msg_count"] = 9
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        calls = {"stop": [], "start": []}

        async def fake_stop(bot_id):
            calls["stop"].append(bot_id)
            return True

        async def fake_start(bot):
            calls["start"].append(bot["id"])
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            async with _MasterHarness(self.store) as h:
                h.sess()["nav"].push("manage", bot_id=self.bot["id"])
                q = await h.callback(f"restart:{self.bot['id']}")
                self.assertIn("Restart kar dun", q.message.edited[-1][0])
                cbs = _kb_callbacks(q.message.edited[-1][1])
                self.assertIn(f"restart_yes:{self.bot['id']}", cbs)
                q2 = await h.callback(f"restart_yes:{self.bot['id']}")
                self.assertIn("Bot restart ho gaya ✅",
                              q2.message.edited[-1][0])
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        # Only this bot was touched, stats/users kept.
        self.assertEqual(calls["stop"], [self.bot["id"]])
        self.assertEqual(calls["start"], [self.bot["id"]])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 9)
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])
        self.assertTrue(any(e["event"] == "restart kiya"
                            for e in got["log"]))

    async def test_restart_cancel_leaves_bot_alone(self):
        calls = {"stop": [], "start": []}

        async def fake_stop(bot_id):
            calls["stop"].append(bot_id)
            return True

        async def fake_start(bot):
            calls["start"].append(bot["id"])
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            async with _MasterHarness(self.store) as h:
                h.sess()["nav"].push("manage", bot_id=self.bot["id"])
                await h.callback(f"restart:{self.bot['id']}")
                q = await h.callback("back")
                self.assertIn("Test Bot", q.message.edited[-1][0])
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        self.assertEqual(calls["stop"], [])
        self.assertEqual(calls["start"], [])

    async def test_restart_failure_reports_real_error(self):
        async def fake_stop(bot_id):
            return True

        async def fake_start(bot):
            bm.log_event(self.store, bot["id"],
                         "start error: FakeConnectError")
            return False

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            async with _MasterHarness(self.store) as h:
                h.sess()["nav"].push("manage", bot_id=self.bot["id"])
                await h.callback(f"restart:{self.bot['id']}")
                q = await h.callback(f"restart_yes:{self.bot['id']}")
                self.assertIn("Restart nahi ho paya",
                              q.message.edited[-1][0])
                self.assertIn("FakeConnectError",
                              q.message.edited[-1][0])
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start

    async def test_restart_off_bot_reports_off(self):
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"restart:{self.bot['id']}")
            q = await h.callback(f"restart_yes:{self.bot['id']}")
            self.assertIn("OFF hai", q.message.edited[-1][0])

    async def test_restart_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"restart_yes:{self.bot['id']}")
            # No restart happened — the bot log has no restart entry.
            self.assertFalse(any(
                e["event"] == "restart kiya"
                for e in self.store.get_bot(self.bot["id"])["log"]))

    async def test_users_block_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"busers:{self.bot['id']}")
            text, kb = q.message.edited[-1]
            self.assertIn("Rahul", text)
            cbs = _kb_callbacks(kb)
            self.assertIn(f"buser:{self.bot['id']}:555", cbs)
            self.assertIn(f"buser:{self.bot['id']}:777", cbs)
            # Tap Rahul: block/unblock screen, Allowed state.
            q2 = await h.callback(f"buser:{self.bot['id']}:555")
            self.assertIn("Rahul", q2.message.edited[-1][0])
            self.assertIn("Allowed", q2.message.edited[-1][0])
            cbs2 = _kb_callbacks(q2.message.edited[-1][1])
            self.assertIn(f"buserblock:{self.bot['id']}:555", cbs2)
            # Block him — v1.1.44: Block/Unblock asks first.
            q3 = await h.callback(f"buserblock:{self.bot['id']}:555")
            self.assertIn("block kar dun?", q3.message.edited[-1][0])
            # Not blocked yet — the confirm step has not run.
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))
            cbs_confirm = _kb_callbacks(q3.message.edited[-1][1])
            self.assertIn(f"buserblock_yes:{self.bot['id']}:555",
                          cbs_confirm)
            q3b = await h.callback(
                f"buserblock_yes:{self.bot['id']}:555")
            self.assertIn("Blocked", q3b.message.edited[-1][0])
            self.assertTrue(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))
            cbs3 = _kb_callbacks(q3b.message.edited[-1][1])
            self.assertIn(f"buserblock:{self.bot['id']}:555", cbs3)
            # The Users list now shows 🚫 on his row.
            q4 = await h.callback("back")
            self.assertIn("🚫 Rahul", q4.message.edited[-1][0])
            self.assertNotIn("🚫 Neha", q4.message.edited[-1][0])
            # Unblock: back to Allowed (confirm step again).
            await h.callback(f"buser:{self.bot['id']}:555")
            q5 = await h.callback(f"buserblock:{self.bot['id']}:555")
            self.assertIn("unblock kar dun?", q5.message.edited[-1][0])
            self.assertTrue(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))
            q5b = await h.callback(
                f"buserblock_yes:{self.bot['id']}:555")
            self.assertIn("Allowed", q5b.message.edited[-1][0])
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))

    async def test_users_block_owner_has_no_button(self):
        bm.record_bot_user(self.bot, 111, "Owner")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            await h.callback(f"busers:{self.bot['id']}")
            q2 = await h.callback(f"buser:{self.bot['id']}:111")
            self.assertIn("owner hai", q2.message.edited[-1][0])
            cbs = _kb_callbacks(q2.message.edited[-1][1])
            self.assertNotIn(f"buserblock:{self.bot['id']}:111", cbs)
            self.assertEqual(cbs, ["back"])

    async def test_users_block_other_user_cannot(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"buserblock:{self.bot['id']}:555")
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))

    async def test_stats_screen_shows_today_line(self):
        # "Today" is dynamic (was hardcoded 2026-12-09): the Stats
        # screen reads the real clock, so the seeded messages must be
        # dated today or "Aaj" reads 0 once the date moves on.
        day = datetime.now(timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=day)
        bm.record_bot_message(self.bot, "/start", now=day)
        self.bot["feedback_count"] = 2
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bstats:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Aaj: 2 msgs", text)
            self.assertIn("Feedback: 2", text)


# --------------------------------------------------------------------------
# v1.1.11 — Owner Panel Usage summary, Motivation Bot template, per-bot
# AI reply length, per-bot AI in groups, per-bot DM to one user.
# --------------------------------------------------------------------------

class TestV1111Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1111_defaults(self):
        self.assertEqual(self.bot.get("ai_max_tokens"), 400)
        self.assertTrue(self.bot.get("ai_in_groups"))

    def test_usage_summary_totals_across_bots(self):
        bot2, err = self.store.create_bot(
            111, "TOKEN-y", "Second Bot", "secondbot")
        self.assertIsNone(err)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 556, "Meena")
        bm.record_bot_user(bot2, 777, "Amit")
        self.bot["msg_count"] = 10
        bot2["msg_count"] = 5
        self.bot["feedback_count"] = 2
        bot2["feedback_count"] = 1
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        bm.record_broadcast_history(self.store, "👥 All users", 3)
        text = bm.usage_summary_text(self.store)
        self.assertIn("Total bots: 2", text)
        self.assertIn("Total users: 3", text)
        self.assertIn("Total messages: 15", text)
        self.assertIn("Total feedbacks: 3", text)
        self.assertIn("Broadcasts sent: 1", text)

    def test_usage_summary_empty_store(self):
        store, _ = _make_store()
        text = bm.usage_summary_text(store)
        self.assertIn("Total bots: 0", text)
        self.assertIn("Total users: 0", text)
        self.assertIn("Total messages: 0", text)
        self.assertIn("Total feedbacks: 0", text)
        self.assertIn("Broadcasts sent: 0", text)

    def test_motivation_template_in_picker_and_builds(self):
        self.assertIn("motivation", bm.TEMPLATES)
        self.assertIn("💪", bm.TEMPLATES["motivation"]["label"])
        ok = bm.apply_template(self.bot, "motivation")
        self.assertTrue(ok)
        self.assertIn("motivation", self.bot["welcome"].lower())
        self.assertIn("/motivate", self.bot["commands"])
        self.assertIn("kadam",
                      self.bot["commands"]["/motivate"]["text"].lower())
        self.assertEqual(
            set(self.bot["keywords"]),
            {"motivate", "inspire", "sad", "tired"})
        # Unknown template still rejected.
        self.assertFalse(bm.apply_template(self.bot, "nope"))

    def test_set_ai_length_valid_invalid_and_label(self):
        for key, tokens, label in (("short", 150, "Short"),
                                   ("medium", 400, "Medium"),
                                   ("long", 800, "Long")):
            ok, msg = bm.set_bot_ai_length(self.store, self.bot, key)
            self.assertTrue(ok, msg)
            self.assertIn(label, msg)
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["ai_max_tokens"], tokens)
            self.assertEqual(bm.bot_ai_max_tokens(got), tokens)
            self.assertEqual(bm.ai_length_label(got), label)
        ok, msg = bm.set_bot_ai_length(self.store, self.bot, "huge")
        self.assertFalse(ok)
        self.assertIn("length", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_max_tokens"], 800)

    def test_bot_ai_max_tokens_falls_back_for_bad_values(self):
        for bad in (None, 0, 999, "400"):
            self.bot["ai_max_tokens"] = bad
            self.assertEqual(bm.bot_ai_max_tokens(self.bot), 400)
            self.assertEqual(bm.ai_length_label(self.bot), "Medium")

    def test_ai_in_groups_toggle_helpers(self):
        self.assertTrue(bm.is_ai_in_groups_enabled(self.bot))
        bm.set_ai_in_groups(self.store, self.bot, False)
        self.assertFalse(bm.is_ai_in_groups_enabled(
            self.store.get_bot(self.bot["id"])))
        bm.set_ai_in_groups(self.store, self.bot, True)
        self.assertTrue(bm.is_ai_in_groups_enabled(
            self.store.get_bot(self.bot["id"])))

    def test_normalize_backfills_v1111_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("ai_max_tokens", None)
        b.pop("ai_in_groups", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["ai_max_tokens"], 400)
        self.assertTrue(got["ai_in_groups"])
        # A damaged ai_max_tokens is reset to Medium, not trusted.
        self.bot["ai_max_tokens"] = 9999
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["ai_max_tokens"], 400)

    def test_export_import_roundtrip_new_fields(self):
        bm.set_bot_ai_length(self.store, self.bot, "long")
        bm.set_ai_in_groups(self.store, self.bot, False)
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["ai_max_tokens"], 800)
        self.assertFalse(exp_bot["ai_in_groups"])
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["ai_max_tokens"], 800)
        self.assertFalse(got["ai_in_groups"])

    def test_old_bot_backfilled_on_load(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("ai_max_tokens", None)
        b.pop("ai_in_groups", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["ai_max_tokens"], 400)
        self.assertTrue(got["ai_in_groups"])


class TestV1111Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)

    def test_group_ai_chat_ignored_when_toggle_off(self):
        bm.set_ai_in_groups(self.store, self.bot, False)
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999,
                                   is_group=True)
        self.assertFalse(r["ai"])
        self.assertIsNone(r["text"])

    def test_dm_ai_chat_still_works_when_toggle_off(self):
        bm.set_ai_in_groups(self.store, self.bot, False)
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999,
                                   is_group=False)
        self.assertTrue(r["ai"])
        self.assertIsNone(r["text"])

    def test_group_ai_chat_works_when_toggle_on(self):
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999,
                                   is_group=True)
        self.assertTrue(r["ai"])

    def test_group_keywords_and_commands_still_work_when_off(self):
        bm.set_ai_in_groups(self.store, self.bot, False)
        r = bm.route_child_message(self.bot, "hi dost", 999,
                                   is_group=True)
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], "Hiee! 🙂")
        r = bm.route_child_message(self.bot, "/help", 999, is_group=True)
        self.assertFalse(r["ai"])
        self.assertIn("/start", r["text"])

    def test_msg_is_group_handles_enum_string_and_missing(self):
        class _Chat:
            def __init__(self, ctype):
                self.type = ctype

        class _Msg:
            def __init__(self, chat):
                self.chat = chat

        class _FakeEnum:
            def __init__(self, name):
                self.name = name

        self.assertTrue(bm._msg_is_group(_Msg(_Chat("group"))))
        self.assertTrue(bm._msg_is_group(_Msg(_Chat("supergroup"))))
        self.assertTrue(bm._msg_is_group(_Msg(_Chat(_FakeEnum("GROUP")))))
        self.assertTrue(
            bm._msg_is_group(_Msg(_Chat(_FakeEnum("SUPERGROUP")))))
        self.assertFalse(bm._msg_is_group(_Msg(_Chat("private"))))
        self.assertFalse(bm._msg_is_group(_Msg(None)))
        self.assertFalse(bm._msg_is_group(_Msg(_Chat(None))))
        self.assertFalse(bm._msg_is_group(object()))


class TestV1111ChildAIChain(unittest.IsolatedAsyncioTestCase):
    """The child AI call receives the bot's picked max_tokens."""

    _KEY_ENV = ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self._old_env = {k: os.environ.get(k) for k in self._KEY_ENV}
        self._old_post_with_key = bm._ai_post_with_key
        bm._AI_LAST_429.clear()
        os.environ["OPENROUTER_API_KEY"] = "<redacted>"

    def tearDown(self):
        bm._ai_post_with_key = self._old_post_with_key
        bm._AI_LAST_429.clear()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    async def test_child_ai_call_uses_picked_max_tokens(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")
        bm.set_bot_ai_length(self.store, self.bot, "short")
        seen = []

        def fake_post(provider, model, messages, key, max_tokens=800,
                      temperature=0.7):
            seen.append(max_tokens)
            return "short jawab 🙂"

        bm._ai_post_with_key = fake_post
        content, err = await bm.child_ai_chain_reply(
            self.bot, [{"role": "user", "content": "hi"}],
            user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(content, "short jawab 🙂")
        self.assertEqual(seen, [150])
        # Long pick reaches the call too.
        bm.set_bot_ai_length(self.store, self.bot, "long")
        seen.clear()
        content, err = await bm.child_ai_chain_reply(
            self.bot, [{"role": "user", "content": "hi"}],
            user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(seen, [800])


class TestV1111ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: group AI chat
    is ignored when the toggle is OFF, DM AI chat is not."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _route(self):
        app = Client("t-child-v1111", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text, chat_type="private"):
            self.from_user = TestV1111ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.chat = TestV1111ChildRoute._FakeChildChat(chat_type)
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_group_ai_message_ignored_when_off(self):
        route = await self._route()
        bm.set_ai_in_groups(self.store, self.bot, False)
        # The bot has no AI key, so a DM would get the "not available"
        # notice — a group message must get NOTHING at all.
        msg = self._FakeChildMsg(555, "Rahul", "kuch bhi bolo",
                                 chat_type="group")
        await route(None, msg)
        self.assertEqual(msg.replied, [])
        # The message was still counted/recorded — only the AI reply
        # is skipped.
        self.assertEqual(self.store.get_bot(self.bot["id"])["msg_count"], 1)

    async def test_dm_ai_message_not_ignored_when_off(self):
        route = await self._route()
        bm.set_ai_in_groups(self.store, self.bot, False)
        # (v1.1.19) Pre-register the user, so the first-DM greeting
        # does not fire — this test is about DM AI, not the greeting.
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        msg = self._FakeChildMsg(555, "Rahul", "kuch bhi bolo",
                                 chat_type="private")
        await route(None, msg)
        self.assertEqual(len(msg.replied), 1)
        self.assertIn("AI", msg.replied[0])

    async def test_group_ai_message_works_when_on(self):
        route = await self._route()
        msg = self._FakeChildMsg(555, "Rahul", "kuch bhi bolo",
                                 chat_type="supergroup")
        await route(None, msg)
        self.assertEqual(len(msg.replied), 1)
        self.assertIn("AI", msg.replied[0])

    async def test_group_keyword_still_replies_when_off(self):
        route = await self._route()
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        bm.set_ai_in_groups(self.store, self.bot, False)
        msg = self._FakeChildMsg(555, "Rahul", "hi dost",
                                 chat_type="group")
        await route(None, msg)
        self.assertEqual(msg.replied, ["Hiee! 🙂"])


class TestV1111Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> AI Length, AI in Groups, Users -> Message bhejo, and
    Owner Panel -> Usage, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def _callback_with_client(self, h, client, data):
        q = _FakeQuery(h.user_id, data)
        await h.cbs["_callbacks"](client, q)
        return q

    def test_manage_keyboard_has_v1111_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"ailen:{self.bot['id']}", cbs)
        self.assertIn(f"aigroups:{self.bot['id']}", cbs)
        self.assertTrue(any("AI Length: Medium" in t for t in labels))
        self.assertTrue(any("AI in Groups: ON" in t for t in labels))
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"bstats:{self.bot['id']}", cbs)
        self.assertIn(f"del:{self.bot['id']}", cbs)
        # Owner Panel has the Usage button.
        panel_cbs = [b.callback_data for row in bm.panel_kb().inline_keyboard
                     for b in row]
        self.assertIn("panel_usage", panel_cbs)
        # New template is in the picker.
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:motivation", tpl_cbs)

    def test_manage_screen_shows_ai_length_and_groups(self):
        bm.set_bot_ai_length(self.store, self.bot, "long")
        bm.set_ai_in_groups(self.store, self.bot, False)
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("AI length: Long", text)
        self.assertIn("AI in groups: OFF", text)

    async def test_ai_length_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"ailen:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("AI Length", text)
            self.assertIn("Medium", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("ailen_set:short", cbs)
            self.assertIn("ailen_set:medium", cbs)
            self.assertIn("ailen_set:long", cbs)
            q2 = await h.callback("ailen_set:short")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_max_tokens"], 150)
            labels = [b.text for row in q2.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("Short" in t for t in labels))
            # Back on the manage screen the new length shows.
            q3 = await h.callback("back")
            self.assertIn("AI length: Short", q3.message.edited[-1][0])

    async def test_ai_length_picker_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback("ailen_set:long")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_max_tokens"], 400)

    async def test_ai_groups_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aigroups:{self.bot['id']}")
            self.assertFalse(bm.is_ai_in_groups_enabled(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("AI in Groups: OFF" in t for t in labels))
            q2 = await h.callback(f"aigroups:{self.bot['id']}")
            self.assertTrue(bm.is_ai_in_groups_enabled(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in q2.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("AI in Groups: ON" in t for t in labels))

    async def test_ai_groups_toggle_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"aigroups:{self.bot['id']}")
            self.assertTrue(bm.is_ai_in_groups_enabled(
                self.store.get_bot(self.bot["id"])))

    async def test_panel_usage_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.bot["msg_count"] = 7
        self.bot["feedback_count"] = 2
        self.store.set_bot(self.bot)
        bm.record_broadcast_history(self.store, "👥 All users", 3)
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_usage")
            text = q.message.edited[-1][0]
            self.assertIn("Usage summary", text)
            self.assertIn("Total bots: 1", text)
            self.assertIn("Total users: 1", text)
            self.assertIn("Total messages: 7", text)
            self.assertIn("Total feedbacks: 2", text)
            self.assertIn("Broadcasts sent: 1", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertEqual(cbs, ["back"])  # read-only: Back only

    async def test_panel_usage_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_usage")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))

    async def test_busermsg_flow_sends_dm(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        child = _FakeMasterClient()
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS[self.bot["id"]] = child
        try:
            async with _MasterHarness(self.store) as h:
                h.sess()["nav"].push("manage", bot_id=self.bot["id"])
                await h.callback(f"busers:{self.bot['id']}")
                q = await h.callback(
                    f"buser:{self.bot['id']}:555")
                cbs = _kb_callbacks(q.message.edited[-1][1])
                self.assertIn(f"busermsg:{self.bot['id']}:555", cbs)
                q2 = await h.callback(f"busermsg:{self.bot['id']}:555")
                self.assertEqual(h.sess()["mode"], "busermsg")
                self.assertIn("Rahul", q2.message.edited[-1][0])
                msg = await h.text("Hello Rahul, kaisa hai? 🙂")
                self.assertTrue(any("Message preview" in t
                                    for t, _ in msg.replied))
                self.assertTrue(any("Rahul" in t
                                    for t, _ in msg.replied))
                self.assertIn("busermsg_send", _kb_callbacks(
                    msg.replied[-1][1]))
                q3 = await h.callback("busermsg_send")
                self.assertIn("Message bhej diya",
                              q3.message.edited[-1][0])
                self.assertEqual(child.sent, [
                    (555, "Hello Rahul, kaisa hai? 🙂")])
                # The bot's own event log recorded the DM.
                got = self.store.get_bot(self.bot["id"])
                self.assertTrue(any("DM bheja" in e["event"]
                                    for e in got["log"]))
        finally:
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)

    async def test_busermsg_too_long_rejected_stays_in_mode(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            await h.callback(f"busermsg:{self.bot['id']}:555")
            self.assertEqual(h.sess()["mode"], "busermsg")
            msg = await h.text("x" * (bm.MAX_USER_MESSAGE_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "busermsg")

    async def test_busermsg_cancel_clears(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("botuser", bot_id=self.bot["id"],
                                 user_id=555)
            await h.callback(f"busermsg:{self.bot['id']}:555")
            await h.text("Hi Rahul!")
            q = await h.callback("busermsg_cancel")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIsNone(h.sess()["pending_busermsg"])
            self.assertIn("Rahul", q.message.edited[-1][0])

    async def test_busermsg_blocked_user_shows_blocked(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"busermsg:{self.bot['id']}:555")
            self.assertIn("blocked hai", q.message.edited[-1][0])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_busermsg_owner_has_no_button(self):
        bm.record_bot_user(self.bot, 111, "Owner")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"buser:{self.bot['id']}:111")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertNotIn(f"busermsg:{self.bot['id']}:111", cbs)

    async def test_busermsg_other_user_cannot(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        child = _FakeMasterClient()
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS[self.bot["id"]] = child
        try:
            async with _MasterHarness(self.store, user_id=999) as h:
                await h.callback(f"busermsg:{self.bot['id']}:555")
                self.assertEqual(h.sess()["mode"], "idle")
                msg = await h.text("Hi Rahul!")
                self.assertFalse(any("Message preview" in t
                                     for t, _ in msg.replied))
                self.assertEqual(child.sent, [])
        finally:
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)

    async def test_busermsg_send_failure_reports_real_error(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        child = _FakeMasterClient(fail_uids={555})
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS[self.bot["id"]] = child
        try:
            async with _MasterHarness(self.store) as h:
                await h.callback(f"busermsg:{self.bot['id']}:555")
                await h.text("Hi Rahul!")
                q = await h.callback("busermsg_send")
                self.assertIn("nahi bheja ja saka",
                              q.message.edited[-1][0])
                self.assertIn("send fail", q.message.edited[-1][0])
                self.assertEqual(child.sent, [])
        finally:
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)


class TestV1112Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1112_defaults(self):
        self.assertEqual(self.bot.get("quiet_hours"), "off")
        self.assertEqual(self.bot.get("owner_note"), "")

    def test_shayari_template_in_picker_and_builds(self):
        self.assertIn("shayari", bm.TEMPLATES)
        self.assertIn("🎭", bm.TEMPLATES["shayari"]["label"])
        ok = bm.apply_template(self.bot, "shayari")
        self.assertTrue(ok)
        self.assertIn("shayari", self.bot["welcome"].lower())
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("/shayari", self.bot["commands"])
        self.assertIn("shayari",
                      self.bot["commands"]["/shayari"]["text"].lower())
        self.assertEqual(
            set(self.bot["keywords"]),
            {"shayari", "dard", "mohabbat", "dosti"})

    def test_set_quiet_hours_valid_invalid_and_label(self):
        for key, label in (("off", "Off"),
                           ("22-08", "22:00–08:00"),
                           ("23-07", "23:00–07:00")):
            ok, msg = bm.set_bot_quiet_hours(self.store, self.bot, key)
            self.assertTrue(ok, msg)
            self.assertIn(label, msg)
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["quiet_hours"], key)
            self.assertEqual(bm.quiet_hours_label(got), label)
        ok, msg = bm.set_bot_quiet_hours(self.store, self.bot, "99-99")
        self.assertFalse(ok)
        self.assertIn("quiet hours", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["quiet_hours"], "23-07")

    def test_quiet_hours_active_windows(self):
        def at(hour):
            return datetime(2026, 12, 9, hour, 0, tzinfo=bm.IST)

        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        for hour in (22, 23, 0, 2, 7):
            self.assertTrue(bm.is_quiet_hours_active(self.bot, now=at(hour)),
                            f"22-08 should be quiet at {hour}:00")
        for hour in (8, 12, 21):
            self.assertFalse(bm.is_quiet_hours_active(self.bot, now=at(hour)),
                             f"22-08 should NOT be quiet at {hour}:00")
        bm.set_bot_quiet_hours(self.store, self.bot, "23-07")
        for hour in (23, 0, 3, 6):
            self.assertTrue(bm.is_quiet_hours_active(self.bot, now=at(hour)),
                            f"23-07 should be quiet at {hour}:00")
        for hour in (7, 12, 22):
            self.assertFalse(bm.is_quiet_hours_active(self.bot, now=at(hour)),
                             f"23-07 should NOT be quiet at {hour}:00")
        # Off is never quiet; an unknown value is never quiet either.
        bm.set_bot_quiet_hours(self.store, self.bot, "off")
        self.assertFalse(bm.is_quiet_hours_active(self.bot, now=at(2)))
        self.bot["quiet_hours"] = "99-99"
        self.assertFalse(bm.is_quiet_hours_active(self.bot, now=at(2)))
        # An epoch float works too (23:30 IST on 2026-12-09).
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        epoch = datetime(2026, 12, 9, 23, 30, tzinfo=bm.IST).timestamp()
        self.assertTrue(bm.is_quiet_hours_active(self.bot, now=epoch))
        epoch = datetime(2026, 12, 9, 12, 0, tzinfo=bm.IST).timestamp()
        self.assertFalse(bm.is_quiet_hours_active(self.bot, now=epoch))

    def test_pick_keyword_reply_single_unchanged(self):
        self.assertEqual(bm.pick_keyword_reply("Hiee! 🙂"), "Hiee! 🙂")
        self.assertEqual(bm.pick_keyword_reply(""), "")

    def test_pick_keyword_reply_multi_picks_from_set(self):
        random.seed(7)
        seen = {bm.pick_keyword_reply("hi // hello // namaste")
                for _ in range(30)}
        self.assertTrue(seen <= {"hi", "hello", "namaste"})
        self.assertGreaterEqual(len(seen), 2)
        # Empty alternatives are ignored, never returned.
        seen = {bm.pick_keyword_reply("a //  // b") for _ in range(20)}
        self.assertEqual(seen, {"a", "b"})
        # Whitespace around alternatives is stripped.
        self.assertIn(bm.pick_keyword_reply("  one  //  two  "),
                      {"one", "two"})

    def test_set_owner_note_valid_too_long_and_clear(self):
        ok, msg = bm.set_bot_owner_note(self.store, self.bot, "  test note  ")
        self.assertTrue(ok, msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["owner_note"], "test note")
        ok, msg = bm.set_bot_owner_note(
            self.store, self.bot, "x" * (bm.MAX_OWNER_NOTE_LEN + 1))
        self.assertFalse(ok)
        self.assertIn("lamba", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["owner_note"], "test note")
        # Empty clears the note.
        ok, msg = bm.set_bot_owner_note(self.store, self.bot, "   ")
        self.assertTrue(ok, msg)
        self.assertIn("clear", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["owner_note"], "")

    def test_top_bots_ranking_ties_and_empty(self):
        store, _ = _make_store()
        self.assertIn("koi bot nahi", bm.top_bots_text(store))
        bots = []
        for i, (name, msgs) in enumerate(
                (("Zebra", 5), ("Apple", 10), ("Mango", 10),
                 ("Kiwi", 0), ("Berry", 3), ("Plum", 7))):
            # Max 3 bots per user, so each test bot gets its own owner.
            b, err = store.create_bot(200 + i, f"T-{name}", name,
                                      name.lower())
            self.assertIsNone(err)
            b["msg_count"] = msgs
            store.set_bot(b)
            bots.append(b)
        text = bm.top_bots_text(store)
        # Top 5 only: Kiwi (0) is cut off.
        self.assertNotIn("Kiwi", text)
        # Ties (Apple/Mango, both 10) break by name; 7 before 5 before 3.
        order = [m.start() for m in
                 (re.search(n, text) for n in
                  ("Apple", "Mango", "Plum", "Zebra", "Berry"))]
        self.assertEqual(order, sorted(order))
        self.assertIn("Messages: 10", text)
        self.assertIn("Messages: 7", text)

    def test_normalize_backfills_v1112_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("quiet_hours", None)
        b.pop("owner_note", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["quiet_hours"], "off")
        self.assertEqual(got["owner_note"], "")
        # Damaged values are reset, not trusted.
        self.bot["quiet_hours"] = "99-99"
        self.bot["owner_note"] = 123
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["quiet_hours"], "off")
        self.assertEqual(self.bot["owner_note"], "")

    def test_export_import_roundtrip_new_fields(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        bm.set_bot_owner_note(self.store, self.bot, "test note")
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["quiet_hours"], "22-08")
        self.assertEqual(exp_bot["owner_note"], "test note")
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["quiet_hours"], "22-08")
        self.assertEqual(got["owner_note"], "test note")


class TestV1112Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂 // Helloo! 👋",
                                "hello": "Hello dost!"}
        self.store.set_bot(self.bot)

    def _at(self, hour):
        return datetime(2026, 12, 9, hour, 0, tzinfo=bm.IST)

    def test_quiet_keyword_ignored(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        r = bm.route_child_message(self.bot, "hi dost", 999,
                                   now=self._at(23))
        self.assertFalse(r["ai"])
        self.assertIsNone(r["text"])

    def test_quiet_ai_chat_ignored(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "23-07")
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999,
                                   now=self._at(3))
        self.assertFalse(r["ai"])
        self.assertIsNone(r["text"])

    def test_quiet_command_still_works(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        r = bm.route_child_message(self.bot, "/help", 999,
                                   now=self._at(23))
        self.assertFalse(r["ai"])
        self.assertIn("/start", r["text"])
        r = bm.route_child_message(self.bot, "/start", 999,
                                   now=self._at(23))
        self.assertFalse(r["ai"])
        self.assertTrue(r["text"])

    def test_outside_quiet_keyword_works(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        r = bm.route_child_message(self.bot, "hi dost", 999,
                                   now=self._at(12))
        self.assertFalse(r["ai"])
        self.assertIn(r["text"], {"Hiee! 🙂", "Helloo! 👋"})

    def test_quiet_off_never_blocks(self):
        r = bm.route_child_message(self.bot, "kuch bhi bolo", 999,
                                   now=self._at(23))
        self.assertTrue(r["ai"])
        self.assertIsNone(r["text"])

    def test_multi_reply_random_pick(self):
        seen = set()
        for _ in range(30):
            r = bm.route_child_message(self.bot, "hi dost", 999,
                                       now=self._at(12))
            seen.add(r["text"])
        self.assertTrue(seen <= {"Hiee! 🙂", "Helloo! 👋"})
        self.assertGreaterEqual(len(seen), 2)

    def test_single_reply_unchanged(self):
        r = bm.route_child_message(self.bot, "hello there", 999,
                                   now=self._at(12))
        self.assertEqual(r["text"], "Hello dost!")


class TestV1112ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: quiet-hours
    messages are ignored entirely (no reply, no counting, no user
    record, no new-user alert); commands still work."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        self._old_quiet = bm.is_quiet_hours_active
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master
        bm.is_quiet_hours_active = self._old_quiet

    async def _route(self):
        app = Client("t-child-v1112", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text, chat_type="private"):
            self.from_user = TestV1112ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.chat = TestV1112ChildRoute._FakeChildChat(chat_type)
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_quiet_keyword_ignored_no_count_no_record(self):
        route = await self._route()
        bm.is_quiet_hours_active = lambda bot, now=None: True
        msg = self._FakeChildMsg(555, "Rahul", "hi dost")
        await route(None, msg)
        self.assertEqual(msg.replied, [])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 0)
        self.assertEqual(got["users"], [])
        # No new-user alert DM to the owner either.
        self.assertEqual(self.client.sent, [])

    async def test_quiet_ai_message_ignored_no_count(self):
        route = await self._route()
        bm.is_quiet_hours_active = lambda bot, now=None: True
        msg = self._FakeChildMsg(555, "Rahul", "kuch bhi bolo")
        await route(None, msg)
        self.assertEqual(msg.replied, [])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 0)

    async def test_quiet_command_still_counted_and_answered(self):
        route = await self._route()
        bm.is_quiet_hours_active = lambda bot, now=None: True
        msg = self._FakeChildMsg(555, "Rahul", "/help")
        await route(None, msg)
        self.assertEqual(len(msg.replied), 1)
        self.assertIn("/start", msg.replied[0])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 1)

    async def test_not_quiet_message_counted_normally(self):
        route = await self._route()
        bm.is_quiet_hours_active = lambda bot, now=None: False
        # (v1.1.19) Pre-register the user, so the first-DM greeting
        # does not fire — this test is about counting, not the
        # greeting.
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        msg = self._FakeChildMsg(555, "Rahul", "hi dost")
        await route(None, msg)
        self.assertEqual(msg.replied, ["Hiee! 🙂"])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 1)


class TestV1112Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Quiet Hours, Note, keyword multi-reply hint, and
    Owner Panel -> Top bots, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v1112_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"quiet:{self.bot['id']}", cbs)
        self.assertIn(f"note:{self.bot['id']}", cbs)
        self.assertTrue(any("Quiet Hours: Off" in t for t in labels))
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"ailen:{self.bot['id']}", cbs)
        self.assertIn(f"aigroups:{self.bot['id']}", cbs)
        # Owner Panel has the Top bots button.
        panel_cbs = [b.callback_data for row in bm.panel_kb().inline_keyboard
                     for b in row]
        self.assertIn("panel_topbots", panel_cbs)
        # New template is in the picker.
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:shayari", tpl_cbs)

    def test_manage_screen_shows_quiet_and_note(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        bm.set_bot_owner_note(self.store, self.bot, "test note")
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Quiet hours: 22:00–08:00", text)
        self.assertIn("📝 Note: test note", text)
        # Without a note the line is absent, not empty.
        bm.set_bot_owner_note(self.store, self.bot, "")
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertNotIn("📝 Note:", text)

    async def test_quiet_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"quiet:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Quiet Hours", text)
            self.assertIn("Off", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("quiet_set:off", cbs)
            self.assertIn("quiet_set:22-08", cbs)
            self.assertIn("quiet_set:23-07", cbs)
            q2 = await h.callback("quiet_set:23-07")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["quiet_hours"],
                "23-07")
            labels = [b.text for row in q2.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("23:00" in t for t in labels))
            # Back on the manage screen the new value shows.
            q3 = await h.callback("back")
            self.assertIn("Quiet hours: 23:00–07:00",
                          q3.message.edited[-1][0])

    async def test_quiet_picker_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback("quiet_set:22-08")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["quiet_hours"], "off")

    async def test_note_flow_save_and_clear(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"note:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "note")
            self.assertIn("koi note nahi", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"note_clear:{self.bot['id']}", cbs)
            msg = await h.text("Mera test note 🙂")
            self.assertTrue(any("Note save ho gaya" in t
                                for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["owner_note"],
                "Mera test note 🙂")
            self.assertEqual(h.sess()["mode"], "idle")
            # The manage screen shows the saved note.
            nav = bm.NavStack()
            nav.push("manage", bot_id=self.bot["id"])
            text, _kb = bm.screen_for(self.store, nav, 111)
            self.assertIn("📝 Note: Mera test note 🙂", text)
            # Clear it via the button.
            await h.callback(f"note:{self.bot['id']}")
            await h.callback(f"note_clear:{self.bot['id']}")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["owner_note"], "")
            text, _kb = bm.screen_for(self.store, nav, 111)
            self.assertNotIn("📝 Note:", text)

    async def test_note_too_long_rejected_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"note:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "note")
            msg = await h.text("x" * (bm.MAX_OWNER_NOTE_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "note")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["owner_note"], "")

    async def test_note_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"note:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")
            msg = await h.text("Sneaky note")
            self.assertFalse(any("Note save" in t
                                 for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["owner_note"], "")

    async def test_kwadd_hint_mentions_multi_reply(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"kwadd:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn(" // ", text)
            self.assertIn("random", text)

    async def test_kwadd_multi_reply_stored_raw(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"kwadd:{self.bot['id']}")
            msg = await h.text("hi | Hiee! 🙂 // Helloo! 👋")
            self.assertTrue(any("add ho gaya" in t or "✅" in t
                                for t, _ in msg.replied))
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["keywords"]["hi"],
                             "Hiee! 🙂 // Helloo! 👋")

    async def test_panel_topbots_flow(self):
        bot2, err = self.store.create_bot(
            111, "TOKEN-y", "Second Bot", "secondbot")
        self.assertIsNone(err)
        self.bot["msg_count"] = 4
        bot2["msg_count"] = 9
        bm.record_bot_user(bot2, 777, "Amit")
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_topbots")
            text = q.message.edited[-1][0]
            self.assertIn("Top bots", text)
            self.assertIn("Second Bot", text)
            self.assertIn("Messages: 9", text)
            self.assertIn("Messages: 4", text)
            # Second Bot (9 msgs) ranks above Test Bot (4 msgs).
            self.assertLess(text.index("Second Bot"),
                            text.index("Test Bot"))
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertEqual(cbs, ["back"])  # read-only: Back only

    async def test_panel_topbots_empty(self):
        store, _ = _make_store()
        async with _MasterHarness(store, user_id=self.OWNER) as h:
            q = await h.callback("panel_topbots")
            self.assertIn("koi bot nahi", q.message.edited[-1][0])

    async def test_panel_topbots_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_topbots")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))


class TestV1113Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1113_defaults(self):
        self.assertEqual(self.bot.get("ai_tone"), "friendly")
        self.assertEqual(self.bot.get("banned_words"), [])

    def test_study_template_in_picker_and_builds(self):
        self.assertIn("study", bm.TEMPLATES)
        self.assertIn("📚", bm.TEMPLATES["study"]["label"])
        ok = bm.apply_template(self.bot, "study")
        self.assertTrue(ok)
        self.assertIn("study", self.bot["welcome"].lower())
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("/tip", self.bot["commands"])
        self.assertIn("tip", self.bot["commands"]["/tip"]["text"].lower())
        self.assertEqual(
            set(self.bot["keywords"]),
            {"padhai", "study", "motivation", "exam", "timetable"})

    def test_set_ai_tone_valid_invalid_and_label(self):
        for key, label in (("friendly", "Friendly"),
                           ("funny", "Funny"),
                           ("formal", "Formal")):
            ok, msg = bm.set_bot_ai_tone(self.store, self.bot, key)
            self.assertTrue(ok, msg)
            self.assertIn(label, msg)
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["ai_tone"], key)
            self.assertEqual(bm.ai_tone_label(got), label)
        ok, msg = bm.set_bot_ai_tone(self.store, self.bot, "silly")
        self.assertFalse(ok)
        self.assertIn("tone", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_tone"], "formal")

    def test_ai_tone_instruction_in_system_prompt(self):
        base = "You are a friendly Telegram bot."
        self.bot["ai_prompt"] = base
        # Friendly (default) adds nothing — prompt stays exactly as-is.
        self.assertEqual(bm.child_ai_system_prompt(self.bot), base)
        bm.set_bot_ai_tone(self.store, self.bot, "funny")
        prompt = bm.child_ai_system_prompt(self.bot)
        self.assertTrue(prompt.startswith(base))
        self.assertIn("funny", prompt.lower())
        bm.set_bot_ai_tone(self.store, self.bot, "formal")
        self.assertIn("formal",
                      bm.child_ai_system_prompt(self.bot).lower())
        # Language + tone combine (Hinglish adds no language line).
        bm.set_bot_ai_lang(self.store, self.bot, "english")
        prompt = bm.child_ai_system_prompt(self.bot)
        self.assertIn("English", prompt)
        self.assertIn("formal", prompt.lower())

    def test_add_banned_word_valid_duplicate_too_long_empty(self):
        ok, msg = bm.add_bot_banned_word(self.store, self.bot, "  SpAm  ")
        self.assertTrue(ok, msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["banned_words"], ["spam"])
        # Duplicate in another case is rejected.
        ok, msg = bm.add_bot_banned_word(self.store, self.bot, "SPAM")
        self.assertFalse(ok)
        self.assertIn("pehle se", msg)
        # Empty and too-long are rejected, list unchanged.
        self.assertFalse(bm.add_bot_banned_word(
            self.store, self.bot, "   ")[0])
        ok, msg = bm.add_bot_banned_word(
            self.store, self.bot, "x" * (bm.MAX_BANNED_WORD_LEN + 1))
        self.assertFalse(ok)
        self.assertIn("lamba", msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["banned_words"], ["spam"])

    def test_add_banned_word_max_enforced(self):
        for i in range(bm.MAX_BANNED_WORDS_PER_BOT):
            ok, msg = bm.add_bot_banned_word(
                self.store, self.bot, f"word{i}")
            self.assertTrue(ok, msg)
        ok, msg = bm.add_bot_banned_word(self.store, self.bot, "extra")
        self.assertFalse(ok)
        self.assertIn("Max", msg)
        self.assertEqual(
            len(self.store.get_bot(self.bot["id"])["banned_words"]),
            bm.MAX_BANNED_WORDS_PER_BOT)

    def test_delete_banned_word_case_insensitive(self):
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        self.assertTrue(
            bm.delete_bot_banned_word(self.store, self.bot, "SPAM"))
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["banned_words"], [])
        self.assertFalse(
            bm.delete_bot_banned_word(self.store, self.bot, "spam"))

    def test_find_banned_word_whole_word_case_insensitive(self):
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        self.assertEqual(bm.find_banned_word(self.bot, "that is BAD news"),
                         "bad")
        # Whole-word only: "bad" must not fire inside "badminton".
        self.assertIsNone(
            bm.find_banned_word(self.bot, "badminton is fun"))
        self.assertIsNone(bm.find_banned_word(self.bot, "all good here"))
        self.assertIsNone(bm.find_banned_word(self.bot, ""))

    def test_bot_users_export_text(self):
        self.assertEqual(bm.bot_users_export_text(self.bot), "")
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "")
        self.bot["users"].append(888)  # legacy plain-int entry
        self.store.set_bot(self.bot)
        text = bm.bot_users_export_text(self.bot)
        self.assertEqual(text.split("\n"),
                         ["Rahul — 555", "— — 777", "— — 888"])

    def test_normalize_backfills_v1113_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("ai_tone", None)
        b.pop("banned_words", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["ai_tone"], "friendly")
        self.assertEqual(got["banned_words"], [])
        # Damaged values are reset, not trusted.
        self.bot["ai_tone"] = "silly"
        self.bot["banned_words"] = "not-a-list"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["ai_tone"], "friendly")
        self.assertEqual(self.bot["banned_words"], [])
        self.bot["banned_words"] = ["ok", 123, "  ", "toolongword" * 5]
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["banned_words"], ["ok"])

    def test_export_import_roundtrip_new_fields(self):
        bm.set_bot_ai_tone(self.store, self.bot, "funny")
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["ai_tone"], "funny")
        self.assertEqual(exp_bot["banned_words"], ["spam", "bad"])
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["ai_tone"], "funny")
        self.assertEqual(got["banned_words"], ["spam", "bad"])


class TestV1113Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        self.store.set_bot(self.bot)

    def test_banned_word_gets_notice_not_keyword_or_ai(self):
        routed = bm.route_child_message(self.bot, "bad hi there", 555)
        self.assertEqual(routed["text"], bm.BANNED_WORD_NOTICE)
        self.assertFalse(routed["ai"])
        # Keyword still works when no banned word is present.
        routed = bm.route_child_message(self.bot, "hi there", 555)
        self.assertEqual(routed["text"], "Hiee! 🙂")
        self.assertFalse(routed["ai"])

    def test_banned_word_whole_word_only(self):
        routed = bm.route_child_message(self.bot, "badminton is fun", 555)
        self.assertTrue(routed["ai"])  # no notice, routes to AI chat
        self.assertIsNone(routed["text"])

    def test_banned_word_case_insensitive(self):
        routed = bm.route_child_message(self.bot, "BAD news", 555)
        self.assertEqual(routed["text"], bm.BANNED_WORD_NOTICE)

    def test_commands_unaffected_by_banned_word(self):
        routed = bm.route_child_message(self.bot, "/start bad", 555)
        self.assertNotEqual(routed["text"], bm.BANNED_WORD_NOTICE)
        self.assertIn("Namaste", routed["text"])
        routed = bm.route_child_message(self.bot, "/help bad", 555)
        self.assertNotEqual(routed["text"], bm.BANNED_WORD_NOTICE)

    def test_quiet_hours_still_wins_over_banned_word(self):
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        at_night = datetime(2026, 12, 9, 23, 0, tzinfo=bm.IST)
        routed = bm.route_child_message(self.bot, "bad news", 555,
                                        now=at_night)
        self.assertIsNone(routed["text"])
        self.assertFalse(routed["ai"])

    def test_no_banned_words_no_notice(self):
        self.bot["banned_words"] = []
        routed = bm.route_child_message(self.bot, "bad news", 555)
        self.assertTrue(routed["ai"])


class TestV1113ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: a banned-word
    message gets only the polite notice — no user record, no counting,
    no alert — while commands and normal messages still work."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _route(self):
        app = Client("t-child-v1113", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text):
            self.from_user = TestV1113ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_banned_message_gets_only_notice(self):
        route = await self._route()
        msg = self._FakeChildMsg(555, "Rahul", "this is bad news")
        await route(None, msg)
        self.assertEqual(msg.replied, [bm.BANNED_WORD_NOTICE])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["users"], [])
        self.assertEqual(got["msg_count"], 0)
        self.assertEqual(got["cmd_counts"], {})
        self.assertEqual(got["daily_msgs"]["count"], 0)
        self.assertEqual(self.client.sent, [])  # no new-user alert

    async def test_banned_command_still_works(self):
        route = await self._route()
        msg = self._FakeChildMsg(555, "Rahul", "/start bad")
        await route(None, msg)
        self.assertNotEqual(msg.replied, [bm.BANNED_WORD_NOTICE])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 1)
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])

    async def test_normal_message_after_banned_still_works(self):
        route = await self._route()
        await route(None, self._FakeChildMsg(555, "Rahul", "bad word here"))
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await route(None, msg)
        # Keyword reply (no AI key needed), user now recorded +
        # counted. (v1.1.19) The banned first message did NOT
        # consume the first sighting, so this first counted message
        # also gets the first-DM greeting, before the keyword reply.
        self.assertEqual(len(msg.replied), 2)
        self.assertIn("Namaste! Main Test Bot hoon", msg.replied[0])
        self.assertIn("/help se commands dekho", msg.replied[0])
        self.assertEqual(msg.replied[1], "Hiee! 🙂")
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 1)
        self.assertEqual(got["users"], [{"id": 555, "name": "Rahul", "last_seen": bm.today_ist_str()}])


class TestV1113Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> AI Tone picker, Banned words manager, Users export
    and the Bot kholo link, driven through the master harness."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v1113_buttons_and_open_link(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"aitone:{self.bot['id']}", cbs)
        self.assertIn(f"banned:{self.bot['id']}", cbs)
        self.assertTrue(any("AI Tone: Friendly" in t for t in labels))
        # The open-bot button is a URL button, not a callback.
        urls = [b.url for row in kb.inline_keyboard for b in row]
        self.assertIn("https://t.me/testbot", urls)
        self.assertTrue(any("Bot kholo" in t for t in labels))
        # Nothing old was lost.
        self.assertIn(f"toggle:{self.bot['id']}", cbs)
        self.assertIn(f"ailang:{self.bot['id']}", cbs)
        self.assertIn(f"quiet:{self.bot['id']}", cbs)
        # New template is in the picker.
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:study", tpl_cbs)
        # No username = no open-bot button at all.
        self.bot["username"] = ""
        kb2 = bm.manage_kb(self.bot)
        urls2 = [b.url for row in kb2.inline_keyboard for b in row]
        self.assertNotIn("https://t.me/testbot", urls2)
        self.assertFalse(any(u for u in urls2 if u))

    def test_manage_screen_shows_tone_and_banned_count(self):
        bm.set_bot_ai_tone(self.store, self.bot, "formal")
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("AI tone: Formal", text)
        self.assertIn("Banned words: 1/10", text)

    def test_users_kb_has_export_button(self):
        cbs = [b.callback_data for row in
               bm.bot_users_kb(self.bot).inline_keyboard for b in row]
        self.assertIn(f"buserexp:{self.bot['id']}", cbs)
        self.assertIn("back", cbs)

    async def test_aitone_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aitone:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("AI Tone", text)
            self.assertIn("Friendly", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("aitone_set:friendly", cbs)
            self.assertIn("aitone_set:funny", cbs)
            self.assertIn("aitone_set:formal", cbs)
            q2 = await h.callback("aitone_set:funny")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_tone"], "funny")
            # Back on the manage screen the new tone shows.
            q3 = await h.callback("back")
            self.assertIn("AI tone: Funny", q3.message.edited[-1][0])

    async def test_aitone_picker_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback("aitone_set:funny")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_tone"], "friendly")

    async def test_banned_words_flow_add_and_delete(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"banned:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Banned words", text)
            self.assertIn("0/10", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"bannedadd:{self.bot['id']}", cbs)
            q2 = await h.callback(f"bannedadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "banned_add")
            self.assertIn("word bhejo", q2.message.edited[-1][0].lower())
            msg = await h.text("SpAm")
            self.assertTrue(any("add ho gaya" in t
                                for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["banned_words"],
                ["spam"])
            self.assertEqual(h.sess()["mode"], "idle")
            # Delete it via the index button.
            q3 = await h.callback(f"banned:{self.bot['id']}")
            cbs = _kb_callbacks(q3.message.edited[-1][1])
            self.assertIn(f"banneddel:{self.bot['id']}:0", cbs)
            await h.callback(f"banneddel:{self.bot['id']}:0")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["banned_words"], [])

    async def test_banned_add_too_long_rejected_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bannedadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "banned_add")
            msg = await h.text("x" * (bm.MAX_BANNED_WORD_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "banned_add")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["banned_words"], [])

    async def test_banned_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"bannedadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")
            msg = await h.text("spam")
            self.assertFalse(any("add ho gaya" in t
                                 for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["banned_words"], [])

    async def test_users_export_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Amit")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            q = await h.callback(f"buserexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            doc, caption = q.message.documents[0]
            body = doc.read().decode("utf-8")
            self.assertEqual(body.split("\n"),
                             ["Rahul — 555", "Amit — 777"])
            self.assertIn("2 users", caption)

    async def test_users_export_empty(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            q = await h.callback(f"buserexp:{self.bot['id']}")
            self.assertEqual(q.message.documents, [])
            self.assertIn("Abhi koi user nahi hai",
                          q.message.edited[-1][0])

    async def test_users_export_other_user_cannot(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"buserexp:{self.bot['id']}")
            self.assertEqual(q.message.documents, [])
            self.assertEqual(q.message.edited, [])


# --------------------------------------------------------------------------
# v1.1.14 — Joke Bot template, custom /rules, group welcome, stats
# export, new users today.
# --------------------------------------------------------------------------

class TestV1114Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1114_defaults(self):
        self.assertIsNone(self.bot.get("rules_text"))
        self.assertEqual(self.bot.get("group_welcome_enabled"), False)
        self.assertIsNone(self.bot.get("group_welcome_text"))
        self.assertEqual(self.bot.get("jokes"), [])
        daily = self.bot.get("daily_new_users")
        self.assertEqual(daily["date"], bm.today_ist_str())
        self.assertEqual(daily["count"], 0)

    def test_joke_template_in_picker_and_builds(self):
        self.assertIn("joke", bm.TEMPLATES)
        self.assertIn("😂", bm.TEMPLATES["joke"]["label"])
        ok = bm.apply_template(self.bot, "joke")
        self.assertTrue(ok)
        self.assertIn("joke", self.bot["welcome"].lower())
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("/joke", self.bot["commands"])
        self.assertEqual(
            set(self.bot["keywords"]), {"joke", "hasna", "mazaak"})
        self.assertEqual(self.bot["jokes"], list(bm.JOKES))
        self.assertGreaterEqual(len(bm.JOKES), 3)
        # Re-templating away clears the joke list and the command.
        bm.apply_template(self.bot, "study")
        self.assertEqual(self.bot["jokes"], [])
        self.assertNotIn("/joke", self.bot["commands"])

    def test_default_rules_match_welcome_template(self):
        bm.apply_template(self.bot, "welcome")
        tpl_rules = self.bot["commands"]["/rules"]["text"]
        self.assertEqual(tpl_rules, bm.DEFAULT_RULES_TEXT)
        self.assertEqual(bm.bot_rules_text(self.bot), tpl_rules)

    def test_set_rules_text_valid_too_long_and_reset(self):
        ok, msg = bm.set_bot_rules_text(self.store, self.bot,
                                        "1. Be nice 🙂")
        self.assertTrue(ok, msg)
        self.assertEqual(self.store.get_bot(self.bot["id"])["rules_text"],
                         "1. Be nice 🙂")
        ok, msg = bm.set_bot_rules_text(self.store, self.bot,
                                        "x" * (bm.MAX_RULES_LEN + 1))
        self.assertFalse(ok)
        self.assertIn("lambe", msg)
        self.assertEqual(self.store.get_bot(self.bot["id"])["rules_text"],
                         "1. Be nice 🙂")
        ok, msg = bm.set_bot_rules_text(self.store, self.bot, "")
        self.assertTrue(ok, msg)
        self.assertIsNone(self.store.get_bot(self.bot["id"])["rules_text"])
        self.assertEqual(bm.bot_rules_text(self.bot),
                         bm.DEFAULT_RULES_TEXT)

    def test_group_welcome_toggle_and_text(self):
        self.assertFalse(bm.is_group_welcome_enabled(self.bot))
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        self.assertTrue(
            self.store.get_bot(self.bot["id"])["group_welcome_enabled"])
        ok, msg = bm.set_bot_group_welcome_text(
            self.store, self.bot, "Welcome {name}! 🎉")
        self.assertTrue(ok, msg)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["group_welcome_text"],
            "Welcome {name}! 🎉")
        ok, msg = bm.set_bot_group_welcome_text(
            self.store, self.bot, "x" * (bm.MAX_GROUP_WELCOME_LEN + 1))
        self.assertFalse(ok)
        self.assertIn("lamba", msg)
        ok, _ = bm.set_bot_group_welcome_text(self.store, self.bot, "")
        self.assertTrue(ok)
        self.assertIsNone(
            self.store.get_bot(self.bot["id"])["group_welcome_text"])
        self.assertEqual(bm.group_welcome_text(self.bot),
                         bm.DEFAULT_GROUP_WELCOME_TEXT)
        self.assertIn("{name}", bm.group_welcome_text(self.bot))
        bm.set_group_welcome_enabled(self.store, self.bot, False)
        self.assertFalse(bm.is_group_welcome_enabled(
            self.store.get_bot(self.bot["id"])))

    def test_group_welcome_reply_branches(self):
        # OFF by default → nothing, even in a group.
        self.assertIsNone(
            bm.group_welcome_reply(self.bot, True, False, "Rahul"))
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        # Private chat → nothing.
        self.assertIsNone(
            bm.group_welcome_reply(self.bot, False, False, "Rahul"))
        # The joining member is a bot → nothing.
        self.assertIsNone(
            bm.group_welcome_reply(self.bot, True, True, "SomeBot"))
        # Group + human → default text with the name in.
        text = bm.group_welcome_reply(self.bot, True, False, "Rahul")
        self.assertIn("Rahul", text)
        self.assertNotIn("{name}", text)
        # Custom text wins over the default.
        bm.set_bot_group_welcome_text(self.store, self.bot,
                                      "Hi {name}, welcome! 🎉")
        self.assertEqual(
            bm.group_welcome_reply(self.bot, True, False, "Amit"),
            "Hi Amit, welcome! 🎉")
        # Quiet hours → nothing (22-08 window, 23:00 IST).
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        night = datetime(2026, 12, 9, 23, 0, tzinfo=bm.IST)
        self.assertIsNone(
            bm.group_welcome_reply(self.bot, True, False, "Rahul",
                                   now=night))
        # Same bot outside the window → the welcome comes back.
        day = datetime(2026, 12, 9, 12, 0, tzinfo=bm.IST)
        self.assertIn("Amit", bm.group_welcome_reply(
            self.bot, True, False, "Amit", now=day))

    def test_daily_new_users_today_and_record(self):
        self.assertEqual(bm.daily_new_users_today(self.bot), 0)
        bm.record_daily_new_user(self.bot)
        self.assertEqual(bm.daily_new_users_today(self.bot), 1)
        bm.record_daily_new_user(self.bot)
        self.assertEqual(bm.daily_new_users_today(self.bot), 2)
        # Yesterday's count reads as 0 and rolls forward on record.
        self.bot["daily_new_users"] = {"date": "2026-01-01", "count": 7}
        self.assertEqual(bm.daily_new_users_today(self.bot), 0)
        bm.record_daily_new_user(self.bot)
        self.assertEqual(bm.daily_new_users_today(self.bot), 1)
        self.assertEqual(self.bot["daily_new_users"]["date"],
                         bm.today_ist_str())
        # Damaged values read as 0, never crash.
        self.bot["daily_new_users"] = {"date": "nope", "count": "x"}
        self.assertEqual(bm.daily_new_users_today(self.bot), 0)
        self.bot.pop("daily_new_users", None)
        self.assertEqual(bm.daily_new_users_today(self.bot), 0)

    def test_build_stats_export_text_empty_and_full(self):
        text = bm.build_stats_export_text(self.bot)
        self.assertIn("Total messages: 0", text)
        self.assertIn("Total commands: 0", text)
        self.assertIn("Total users: 0", text)
        self.assertIn("Messages today: 0", text)
        self.assertIn("New users today: 0", text)
        self.assertIn("abhi koi nahi", text)
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "/help")
        bm.record_bot_message(self.bot, "hi")
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_daily_new_user(self.bot)
        self.store.set_bot(self.bot)
        text = bm.build_stats_export_text(self.bot)
        self.assertIn("Total messages: 3", text)
        self.assertIn("Total commands: 2", text)
        self.assertIn("Total users: 1", text)
        self.assertIn("Messages today: 3", text)
        self.assertIn("New users today: 1", text)
        self.assertIn("/start — 1", text)
        self.assertIn("/help — 1", text)

    def test_normalize_backfills_v1114_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        for field in ("rules_text", "group_welcome_enabled",
                      "group_welcome_text", "daily_new_users", "jokes"):
            b.pop(field, None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertIsNone(got["rules_text"])
        self.assertFalse(got["group_welcome_enabled"])
        self.assertIsNone(got["group_welcome_text"])
        self.assertEqual(got["daily_new_users"]["count"], 0)
        self.assertEqual(got["daily_new_users"]["date"],
                         bm.today_ist_str())
        self.assertEqual(got["jokes"], [])
        # Damaged values are reset, not trusted.
        self.bot["daily_new_users"] = {"date": "bad", "count": "x"}
        self.bot["jokes"] = "not-a-list"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["daily_new_users"]["count"], 0)
        self.assertEqual(self.bot["daily_new_users"]["date"],
                         bm.today_ist_str())
        self.assertEqual(self.bot["jokes"], [])
        self.bot["jokes"] = ["ok joke", 123, "  ", ""]
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["jokes"], ["ok joke"])

    def test_export_import_roundtrip_new_fields(self):
        bm.apply_template(self.bot, "joke")
        bm.set_bot_rules_text(self.store, self.bot, "1. Be nice 🙂")
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        bm.set_bot_group_welcome_text(self.store, self.bot,
                                      "Hi {name}! 🎉")
        bm.record_daily_new_user(self.bot)
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["rules_text"], "1. Be nice 🙂")
        self.assertTrue(exp_bot["group_welcome_enabled"])
        self.assertEqual(exp_bot["group_welcome_text"], "Hi {name}! 🎉")
        self.assertEqual(exp_bot["daily_new_users"]["count"], 1)
        self.assertEqual(exp_bot["jokes"], list(bm.JOKES))
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["rules_text"], "1. Be nice 🙂")
        self.assertTrue(got["group_welcome_enabled"])
        self.assertEqual(got["group_welcome_text"], "Hi {name}! 🎉")
        self.assertEqual(got["daily_new_users"]["count"], 1)
        self.assertEqual(got["jokes"], list(bm.JOKES))


class TestV1114Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = False
        self.store.set_bot(self.bot)

    def test_rules_default_and_custom(self):
        routed = bm.route_child_message(self.bot, "/rules", 555)
        self.assertEqual(routed["text"], bm.DEFAULT_RULES_TEXT)
        self.assertFalse(routed["ai"])
        bm.set_bot_rules_text(self.store, self.bot, "1. Be nice 🙂")
        routed = bm.route_child_message(self.bot, "/rules", 555)
        self.assertEqual(routed["text"], "1. Be nice 🙂")
        # /rules with an @mention still works.
        routed = bm.route_child_message(self.bot, "/rules@testbot", 555)
        self.assertEqual(routed["text"], "1. Be nice 🙂")

    def test_rules_on_welcome_template_unchanged(self):
        bm.apply_template(self.bot, "welcome")
        routed = bm.route_child_message(self.bot, "/rules", 555)
        self.assertEqual(
            routed["text"], self.bot["commands"]["/rules"]["text"])
        self.assertEqual(routed["text"], bm.DEFAULT_RULES_TEXT)

    def test_joke_rotates_by_message_count(self):
        bm.apply_template(self.bot, "joke")
        n = len(bm.JOKES)
        for count in range(n + 1):
            self.bot["msg_count"] = count
            routed = bm.route_child_message(self.bot, "/joke", 555)
            self.assertEqual(routed["text"], bm.JOKES[count % n])
            self.assertFalse(routed["ai"])

    def test_joke_falls_back_without_joke_list(self):
        # A bot with a /joke command but no jokes list still answers.
        self.bot["commands"]["/joke"] = {"text": "Fixed joke 🙂",
                                         "buttons": []}
        routed = bm.route_child_message(self.bot, "/joke", 555)
        self.assertEqual(routed["text"], "Fixed joke 🙂")
        # An owner-added custom /joke works on a bot without jokes.
        self.bot["custom_commands"] = {"/joke": "Custom joke 😄"}
        del self.bot["commands"]["/joke"]
        routed = bm.route_child_message(self.bot, "/joke", 555)
        self.assertEqual(routed["text"], "Custom joke 😄")

    def test_help_lists_rules_when_custom(self):
        self.assertNotIn("/rules", bm.help_text(self.bot))
        bm.set_bot_rules_text(self.store, self.bot, "1. Be nice 🙂")
        self.assertIn("/rules", bm.help_text(self.bot))


class TestV1114ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route/_welcome handlers:
    new users today count once, group welcome replaces the normal
    welcome only in groups, and quiet hours silence it."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _handlers(self):
        app = Client("t-child-v1114", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        found = {}
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                found[hh.callback.__name__] = hh.callback
        self.assertIn("_route", found)
        self.assertIn("_welcome", found)
        return found

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text):
            self.from_user = TestV1114ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    class _FakeChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeMember:
        def __init__(self, uid, name, is_bot=False):
            self.id = uid
            self.first_name = name
            self.is_bot = is_bot

    class _FakeJoinMsg:
        def __init__(self, members, ctype="group"):
            self.new_chat_members = members
            self.chat = TestV1114ChildRoute._FakeChat(ctype)
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_new_users_today_counts_first_sighting_once(self):
        h = await self._handlers()
        route = h["_route"]
        await route(None, self._FakeChildMsg(555, "Rahul", "hi there"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["daily_new_users"]["count"], 1)
        # Same user again — no double count.
        await route(None, self._FakeChildMsg(555, "Rahul", "hi again"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["daily_new_users"]["count"], 1)
        self.assertEqual(got["msg_count"], 2)
        # Another new user → 2.
        await route(None, self._FakeChildMsg(777, "Amit", "hi there"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["daily_new_users"]["count"], 2)

    async def test_new_users_today_rolls_over_new_date(self):
        h = await self._handlers()
        route = h["_route"]
        # Yesterday: 5 new users, then a returning user messages today.
        self.bot["daily_new_users"] = {"date": "2026-01-01", "count": 5}
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        await route(None, self._FakeChildMsg(555, "Rahul", "hi there"))
        got = self.store.get_bot(self.bot["id"])
        # Returning user does not reset or bump the counter.
        self.assertEqual(got["daily_new_users"],
                         {"date": "2026-01-01", "count": 5})
        self.assertEqual(bm.daily_new_users_today(got), 0)
        # A genuinely new user today starts the count at 1.
        await route(None, self._FakeChildMsg(777, "Amit", "hi there"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["daily_new_users"]["count"], 1)
        self.assertEqual(got["daily_new_users"]["date"],
                         bm.today_ist_str())

    async def test_group_welcome_off_sends_normal_welcome(self):
        h = await self._handlers()
        msg = self._FakeJoinMsg(
            [self._FakeMember(555, "Rahul")], ctype="group")
        await h["_welcome"](None, msg)
        self.assertEqual(len(msg.replied), 1)
        self.assertIn("Namaste! Main Test Bot hoon", msg.replied[0])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 0)

    async def test_group_welcome_on_sends_group_text_in_group(self):
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        bm.set_bot_group_welcome_text(self.store, self.bot,
                                      "Hi {name}, welcome to the group! 🎉")
        h = await self._handlers()
        msg = self._FakeJoinMsg(
            [self._FakeMember(555, "Rahul")], ctype="group")
        await h["_welcome"](None, msg)
        self.assertEqual(msg.replied,
                         ["Hi Rahul, welcome to the group! 🎉"])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 0)

    async def test_group_welcome_on_skips_private_chat(self):
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        h = await self._handlers()
        msg = self._FakeJoinMsg(
            [self._FakeMember(555, "Rahul")], ctype="private")
        await h["_welcome"](None, msg)
        self.assertEqual(msg.replied, [])

    async def test_group_welcome_on_skips_during_quiet_hours(self):
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        h = await self._handlers()
        old = bm.is_quiet_hours_active
        bm.is_quiet_hours_active = lambda bot, now=None: True
        try:
            msg = self._FakeJoinMsg(
                [self._FakeMember(555, "Rahul")], ctype="group")
            await h["_welcome"](None, msg)
        finally:
            bm.is_quiet_hours_active = old
        self.assertEqual(msg.replied, [])

    async def test_group_welcome_skips_bot_joining(self):
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        h = await self._handlers()
        msg = self._FakeJoinMsg(
            [self._FakeMember(999, "SomeBot", is_bot=True)], ctype="group")
        await h["_welcome"](None, msg)
        self.assertEqual(msg.replied, [])


class TestV1114Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Rules editor, Group Welcome toggle/text, Stats
    export, driven through the master harness."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v1114_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"rules:{self.bot['id']}", cbs)
        self.assertIn(f"gwelcome:{self.bot['id']}", cbs)
        self.assertIn(f"gwtext:{self.bot['id']}", cbs)
        self.assertTrue(any("Group Welcome: OFF" in t for t in labels))
        self.assertTrue(any("Rules" in t for t in labels))
        # Stats screen has the export button.
        cbs2 = [b.callback_data for row in
                bm.bstats_kb(self.bot).inline_keyboard for b in row]
        self.assertIn(f"bstatsexp:{self.bot['id']}", cbs2)
        self.assertIn("back", cbs2)
        # New template is in the picker.
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:joke", tpl_cbs)
        # Nothing old was lost.
        self.assertIn(f"about:{self.bot['id']}", cbs)
        self.assertIn(f"quiet:{self.bot['id']}", cbs)

    def test_manage_screen_shows_group_welcome_and_rules_state(self):
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Group welcome: OFF", text)
        self.assertIn("Rules: Default", text)
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        bm.set_bot_rules_text(self.store, self.bot, "1. Be nice 🙂")
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Group welcome: ON", text)
        self.assertIn("Rules: Set", text)

    def test_stats_screen_shows_new_users_today(self):
        nav = bm.NavStack()
        nav.push("botstats", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Aaj naye users: 0", text)
        bm.record_daily_new_user(self.bot)
        self.store.set_bot(self.bot)
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Aaj naye users: 1", text)

    async def test_rules_flow_set_and_reset(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"rules:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "rules")
            self.assertIn("Rules", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"rules_reset:{self.bot['id']}", cbs)
            msg = await h.text("1. Be nice 🙂\n2. No spam")
            self.assertTrue(any("set ho gaye" in t for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["rules_text"],
                "1. Be nice 🙂\n2. No spam")
            self.assertEqual(h.sess()["mode"], "idle")
            # Reset via the button.
            await h.callback(f"rules:{self.bot['id']}")
            await h.callback(f"rules_reset:{self.bot['id']}")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["rules_text"])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_rules_too_long_rejected_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"rules:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "rules")
            msg = await h.text("x" * (bm.MAX_RULES_LEN + 1))
            self.assertTrue(any("bahut lambe" in t for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "rules")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["rules_text"])

    async def test_rules_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"rules:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_group_welcome_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"gwelcome:{self.bot['id']}")
            self.assertTrue(
                self.store.get_bot(self.bot["id"])["group_welcome_enabled"])
            self.assertIn("Group welcome: ON", q.message.edited[-1][0])
            await h.callback(f"gwelcome:{self.bot['id']}")
            self.assertFalse(
                self.store.get_bot(self.bot["id"])["group_welcome_enabled"])

    async def test_group_welcome_text_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"gwtext:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "gwtext")
            self.assertIn("Group welcome", q.message.edited[-1][0])
            msg = await h.text("Welcome {name}! 🎉")
            self.assertTrue(any("set ho gaya" in t for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["group_welcome_text"],
                "Welcome {name}! 🎉")
            self.assertEqual(h.sess()["mode"], "idle")
            await h.callback(f"gwtext:{self.bot['id']}")
            await h.callback(f"gwtext_reset:{self.bot['id']}")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["group_welcome_text"])

    async def test_group_welcome_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"gwelcome:{self.bot['id']}")
            self.assertFalse(
                self.store.get_bot(self.bot["id"])["group_welcome_enabled"])
            await h.callback(f"gwtext:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_stats_export_flow(self):
        bm.record_bot_message(self.bot, "/start")
        bm.record_bot_message(self.bot, "hi")
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_daily_new_user(self.bot)
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("botstats", bot_id=self.bot["id"])
            q = await h.callback(f"bstatsexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            doc, caption = q.message.documents[0]
            body = doc.read().decode("utf-8")
            self.assertIn("Total messages: 2", body)
            self.assertIn("Total commands: 1", body)
            self.assertIn("Total users: 1", body)
            self.assertIn("Messages today: 2", body)
            self.assertIn("New users today: 1", body)
            self.assertIn("/start — 1", body)
            self.assertIn("Stats", caption)

    async def test_stats_export_empty_still_sends_file(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("botstats", bot_id=self.bot["id"])
            q = await h.callback(f"bstatsexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            doc, caption = q.message.documents[0]
            body = doc.read().decode("utf-8")
            self.assertIn("Total messages: 0", body)
            self.assertIn("abhi koi nahi", body)

    async def test_stats_export_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"bstatsexp:{self.bot['id']}")
            self.assertEqual(q.message.documents, [])
            self.assertEqual(q.message.edited, [])


# --------------------------------------------------------------------------
# v1.1.15 — Music Bot template, per-user message counts (Top users),
# feedback inbox, per-bot AI creativity, Owner Panel restart all bots.
# --------------------------------------------------------------------------

class TestV1115Helpers(unittest.TestCase):
    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1115_defaults(self):
        self.assertEqual(self.bot.get("user_msgs"), {})
        self.assertEqual(self.bot.get("feedbacks"), [])
        self.assertEqual(self.bot.get("ai_creativity"), "balanced")

    def test_music_template_in_picker_and_builds(self):
        self.assertIn("music", bm.TEMPLATES)
        self.assertIn("🎵", bm.TEMPLATES["music"]["label"])
        ok = bm.apply_template(self.bot, "music")
        self.assertTrue(ok)
        self.assertIn("gaana", self.bot["welcome"].lower())
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("/song", self.bot["commands"])
        self.assertEqual(
            set(self.bot["keywords"]), {"gaana", "music", "song"})
        # /song collides with no other template's command.
        for key, tpl in bm.TEMPLATES.items():
            if key == "music":
                continue
            self.assertNotIn("/song", tpl["patch"].get("commands", {}))

    def test_record_user_msg_counts_and_caps_at_200(self):
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 777)
        self.assertEqual(self.bot["user_msgs"], {"555": 2, "777": 1})
        # 201 distinct users: oldest (first-seen) is dropped.
        for uid in range(1, 202):
            bm.record_user_msg(self.bot, uid)
        msgs = self.bot["user_msgs"]
        self.assertEqual(len(msgs), bm.MAX_BOT_USERS)
        self.assertNotIn("1", msgs)
        self.assertIn("201", msgs)
        self.assertEqual(msgs["201"], 1)

    def test_top_users_order_names_and_unknown_id(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        for _ in range(3):
            bm.record_user_msg(self.bot, 555)
        for _ in range(5):
            bm.record_user_msg(self.bot, 777)
        for _ in range(4):
            bm.record_user_msg(self.bot, 999)  # never in users list
        top = bm.top_users(self.bot)
        self.assertEqual(top, [("Neha", 5), ("999", 4), ("Rahul", 3)])
        # Limit + deterministic ties (same count -> name asc).
        bm.record_user_msg(self.bot, 555)  # Rahul now 4, ties with 999
        top = bm.top_users(self.bot)
        self.assertEqual(top[1], ("999", 4))
        self.assertEqual(top[2], ("Rahul", 4))
        self.assertEqual(bm.top_users(self.bot, limit=2),
                         [("Neha", 5), ("999", 4)])
        self.assertEqual(bm.top_users({"user_msgs": "nope"}), [])

    def test_stats_text_shows_top_users(self):
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Top users: abhi koi nahi", text)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 777)
        self.store.set_bot(self.bot)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Top users:", text)
        self.assertIn("Rahul — 2", text)
        self.assertIn("777 — 1", text)
        self.assertLess(text.index("Rahul — 2"), text.index("777 — 1"))

    def test_record_feedback_caps_at_10_newest_first(self):
        for i in range(12):
            bm.record_feedback(self.bot, 555, "Rahul", f"feedback {i}")
        entries = self.bot["feedbacks"]
        self.assertEqual(len(entries), bm.MAX_FEEDBACKS_PER_BOT)
        self.assertEqual(entries[0]["text"], "feedback 11")
        self.assertEqual(entries[-1]["text"], "feedback 2")
        self.assertEqual(entries[0]["user"], 555)
        self.assertEqual(entries[0]["name"], "Rahul")
        self.assertRegex(entries[0]["time"],
                         r"^\d{2} [A-Z][a-z]{2} \d{2}:\d{2}$")

    def test_feedbacks_text_empty_and_multi_bot(self):
        self.assertIn("koi feedback nahi",
                      bm.feedbacks_text(self.store))
        bot2, err = self.store.create_bot(
            111, "TOKEN-y", "Second Bot", "secondbot")
        self.assertIsNone(err)
        # Fixed times so cross-bot ordering is testable.
        self.bot["feedbacks"] = [{
            "user": 555, "name": "Rahul", "text": "pehla wala",
            "time": "09 Dec 08:00"}]
        bot2["feedbacks"] = [{
            "user": 777, "name": "Neha", "text": "dusra wala",
            "time": "09 Dec 09:00"}]
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        text = bm.feedbacks_text(self.store)
        self.assertIn("Test Bot — Rahul: pehla wala", text)
        self.assertIn("Second Bot — Neha: dusra wala", text)
        # Newest first across bots: 09:00 before 08:00.
        self.assertLess(text.index("dusra wala"), text.index("pehla wala"))
        # Long feedback text is shortened in the inbox line.
        bot2["feedbacks"] = [{
            "user": 777, "name": "Neha", "text": "x" * 100,
            "time": "09 Dec 09:00"}]
        self.store.set_bot(bot2)
        self.assertIn("…", bm.feedbacks_text(self.store))

    def test_creativity_labels_set_and_temperature(self):
        self.assertEqual(bm.ai_creativity_label(self.bot), "Balanced")
        self.assertEqual(bm.bot_ai_temperature(self.bot), 0.7)
        ok, msg = bm.set_bot_ai_creativity(self.store, self.bot, "low")
        self.assertTrue(ok, msg)
        self.assertEqual(self.store.get_bot(self.bot["id"])["ai_creativity"],
                         "low")
        self.assertEqual(bm.bot_ai_temperature(self.bot), 0.3)
        self.assertEqual(bm.ai_creativity_label(self.bot), "Low")
        ok, _ = bm.set_bot_ai_creativity(self.store, self.bot, "creative")
        self.assertTrue(ok)
        self.assertEqual(bm.bot_ai_temperature(self.bot), 1.0)
        self.assertEqual(bm.ai_creativity_label(self.bot), "Creative")
        ok, msg = bm.set_bot_ai_creativity(self.store, self.bot, "wild")
        self.assertFalse(ok)
        self.assertIn("creativity", msg)
        self.assertEqual(self.store.get_bot(self.bot["id"])["ai_creativity"],
                         "creative")
        # A damaged stored value reads as Balanced, never crashes.
        self.bot["ai_creativity"] = "wild"
        self.assertEqual(bm.bot_ai_temperature(self.bot), 0.7)
        self.assertEqual(bm.ai_creativity_label(self.bot), "Balanced")
        self.bot.pop("ai_creativity", None)
        self.assertEqual(bm.bot_ai_temperature(self.bot), 0.7)

    def test_normalize_backfills_v1115_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        for field in ("user_msgs", "feedbacks", "ai_creativity"):
            b.pop(field, None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["user_msgs"], {})
        self.assertEqual(got["feedbacks"], [])
        self.assertEqual(got["ai_creativity"], "balanced")
        # Damaged values are reset, not trusted.
        self.bot["user_msgs"] = "not-a-dict"
        self.bot["feedbacks"] = "not-a-list"
        self.bot["ai_creativity"] = "wild"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["user_msgs"], {})
        self.assertEqual(self.bot["feedbacks"], [])
        self.assertEqual(self.bot["ai_creativity"], "balanced")
        self.bot["user_msgs"] = {"555": 3, "777": "x", 888: 2}
        self.bot["feedbacks"] = [{"user": 1, "text": "ok"}, "junk"]
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["user_msgs"], {"555": 3, "888": 2})
        self.assertEqual(self.bot["feedbacks"],
                         [{"user": 1, "text": "ok"}])

    def test_export_import_roundtrip_new_fields(self):
        bm.set_bot_ai_creativity(self.store, self.bot, "creative")
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_feedback(self.bot, 555, "Rahul", "Bot badhiya hai 🙂")
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["ai_creativity"], "creative")
        self.assertEqual(exp_bot["user_msgs"], {"555": 2})
        self.assertEqual(len(exp_bot["feedbacks"]), 1)
        self.assertEqual(exp_bot["feedbacks"][0]["text"],
                         "Bot badhiya hai 🙂")
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["ai_creativity"], "creative")
        self.assertEqual(got["user_msgs"], {"555": 2})
        self.assertEqual(got["feedbacks"][0]["text"], "Bot badhiya hai 🙂")
        self.assertEqual(got["feedbacks"][0]["name"], "Rahul")


class TestV1115Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = False
        self.store.set_bot(self.bot)

    def test_music_song_command_and_keywords(self):
        bm.apply_template(self.bot, "music")
        routed = bm.route_child_message(self.bot, "/song", 555)
        self.assertIn("Aaj ka gaana", routed["text"])
        self.assertFalse(routed["ai"])
        # @mention still works.
        routed = bm.route_child_message(self.bot, "/song@testbot", 555)
        self.assertIn("Aaj ka gaana", routed["text"])
        # Keywords route to their short replies.
        routed = bm.route_child_message(self.bot, "gaana sunna hai", 555)
        self.assertIn("/song", routed["text"])
        routed = bm.route_child_message(self.bot, "I love music", 555)
        self.assertIn("/song", routed["text"])
        routed = bm.route_child_message(self.bot, "ek song sunao", 555)
        self.assertIn("/song", routed["text"])

    def test_feedback_routing_still_thanks(self):
        routed = bm.route_child_message(
            self.bot, "/feedback Bot badhiya hai 🙂", 555)
        self.assertEqual(routed["text"], bm.FEEDBACK_THANKS)
        self.assertEqual(routed["feedback"], "Bot badhiya hai 🙂")
        self.assertFalse(routed["ai"])


class TestV1115ChildAIChain(unittest.IsolatedAsyncioTestCase):
    """The child AI call receives the bot's picked temperature."""

    _KEY_ENV = ("OPENROUTER_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self._old_env = {k: os.environ.get(k) for k in self._KEY_ENV}
        self._old_post_with_key = bm._ai_post_with_key
        bm._AI_LAST_429.clear()
        os.environ["OPENROUTER_API_KEY"] = "<redacted>"

    def tearDown(self):
        bm._ai_post_with_key = self._old_post_with_key
        bm._AI_LAST_429.clear()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    async def test_child_ai_call_uses_picked_temperature(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")
        seen = []

        def fake_post(provider, model, messages, key, max_tokens=800,
                      temperature=0.7):
            seen.append(temperature)
            return "creative jawab 🙂"

        bm._ai_post_with_key = fake_post
        # Default (Balanced) -> 0.7.
        content, err = await bm.child_ai_chain_reply(
            self.bot, [{"role": "user", "content": "hi"}],
            user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(seen, [0.7])
        # Creative -> 1.0, Low -> 0.3.
        bm.set_bot_ai_creativity(self.store, self.bot, "creative")
        seen.clear()
        content, err = await bm.child_ai_chain_reply(
            self.bot, [{"role": "user", "content": "hi"}],
            user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(seen, [1.0])
        bm.set_bot_ai_creativity(self.store, self.bot, "low")
        seen.clear()
        content, err = await bm.child_ai_chain_reply(
            self.bot, [{"role": "user", "content": "hi"}],
            user_text="hi", store=self.store)
        self.assertIsNone(err)
        self.assertEqual(seen, [0.3])


class TestV1115ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: per-user
    message counts tick with msg_count, and /feedback lands in the
    inbox as well as the owner's DM."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _route(self):
        app = Client("t-child-v1115", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text):
            self.from_user = TestV1115ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_route_counts_per_user_msgs_with_msg_count(self):
        route = await self._route()
        await route(None, self._FakeChildMsg(555, "Rahul", "hi there"))
        await route(None, self._FakeChildMsg(555, "Rahul", "hi again"))
        await route(None, self._FakeChildMsg(777, "Neha", "hello"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 3)
        self.assertEqual(got["user_msgs"], {"555": 2, "777": 1})
        self.assertEqual(bm.top_users(got),
                         [("Rahul", 2), ("Neha", 1)])

    async def test_feedback_via_route_records_inbox_and_dms_owner(self):
        route = await self._route()
        msg = self._FakeChildMsg(555, "Rahul",
                                 "/feedback Bot bahut badhiya hai 🙂")
        await route(None, msg)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["feedback_count"], 1)
        self.assertEqual(len(got["feedbacks"]), 1)
        self.assertEqual(got["feedbacks"][0]["text"],
                         "Bot bahut badhiya hai 🙂")
        self.assertEqual(got["feedbacks"][0]["name"], "Rahul")
        # The owner DM still goes out (best-effort, as before) —
        # the new-user alert also fires for this first message, so
        # filter the sends to the bot's owner (111).
        feedback_dms = [s for s in self.client.sent if s[0] == 111]
        self.assertEqual(len(feedback_dms), 1)
        uid, text = feedback_dms[0]
        self.assertEqual(uid, 111)
        self.assertIn("Bot bahut badhiya hai", text)
        # The user still sees the thanks reply.
        self.assertIn(bm.FEEDBACK_THANKS, msg.replied)


class TestV1115Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> AI Creativity picker and Owner Panel -> Feedbacks /
    Restart all bots, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v1115_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"aicreat:{self.bot['id']}", cbs)
        self.assertTrue(any("AI Creativity: Balanced" in t for t in labels))
        # Nothing old was lost.
        self.assertIn(f"aitone:{self.bot['id']}", cbs)
        self.assertIn(f"restart:{self.bot['id']}", cbs)
        # Owner Panel has the Feedbacks + Restart all buttons.
        panel_cbs = [b.callback_data for row in bm.panel_kb().inline_keyboard
                     for b in row]
        self.assertIn("panel_feedbacks", panel_cbs)
        self.assertIn("panel_restart_all", panel_cbs)
        # New template is in the picker.
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:music", tpl_cbs)

    def test_manage_screen_shows_creativity(self):
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("AI creativity: Balanced", text)
        bm.set_bot_ai_creativity(self.store, self.bot, "creative")
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("AI creativity: Creative", text)

    async def test_creativity_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aicreat:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("AI Creativity", text)
            self.assertIn("Balanced", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("aicreat_set:low", cbs)
            self.assertIn("aicreat_set:balanced", cbs)
            self.assertIn("aicreat_set:creative", cbs)
            q2 = await h.callback("aicreat_set:creative")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_creativity"],
                "creative")
            labels = [b.text for row in q2.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("✅ Creative" in t for t in labels))
            # Back on the manage screen the new value shows.
            q3 = await h.callback("back")
            self.assertIn("AI creativity: Creative",
                          q3.message.edited[-1][0])

    async def test_creativity_picker_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback("aicreat_set:creative")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_creativity"],
                "balanced")

    async def test_panel_feedbacks_flow(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Bot badhiya hai 🙂")
        bot2, err = self.store.create_bot(
            111, "TOKEN-y", "Second Bot", "secondbot")
        self.assertIsNone(err)
        bm.record_feedback(bot2, 777, "Neha", "Maza aa gaya!")
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_feedbacks")
            text = q.message.edited[-1][0]
            self.assertIn("Feedbacks", text)
            self.assertIn("Test Bot — Rahul: Bot badhiya hai", text)
            self.assertIn("Second Bot — Neha: Maza aa gaya!", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertEqual(cbs, ["back"])  # read-only: Back only

    async def test_panel_feedbacks_empty(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_feedbacks")
            self.assertIn("koi feedback nahi", q.message.edited[-1][0])

    async def test_panel_feedbacks_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_feedbacks")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))

    async def test_panel_restart_all_flow(self):
        bot2, err = self.store.create_bot(
            111, "TOKEN-y", "Second Bot", "secondbot")
        self.assertIsNone(err)
        bot3, err = self.store.create_bot(
            111, "TOKEN-z", "Third Bot", "thirdbot")
        self.assertIsNone(err)
        bot3["on"] = False  # OFF bots are left untouched.
        for b in (self.bot, bot2, bot3):
            b["msg_count"] = 5
            self.store.set_bot(b)
        calls = {"stop": [], "start": []}

        async def fake_stop(bot_id):
            calls["stop"].append(bot_id)
            return True

        async def fake_start(bot):
            calls["start"].append(bot["id"])
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            async with _MasterHarness(self.store, user_id=self.OWNER) as h:
                q = await h.callback("panel_restart_all")
                self.assertIn("2 bots restarted, 0 failed",
                              q.message.edited[-1][0])
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        # Only the two ON bots were touched, in store order.
        self.assertEqual(calls["stop"],
                         [self.bot["id"], bot2["id"]])
        self.assertEqual(calls["start"],
                         [self.bot["id"], bot2["id"]])
        # Stats/users/settings untouched by the restart.
        for b in (self.bot, bot2, bot3):
            got = self.store.get_bot(b["id"])
            self.assertEqual(got["msg_count"], 5)
            self.assertEqual(got["ai_creativity"], "balanced")

    async def test_panel_restart_all_counts_failures(self):
        async def fake_stop(bot_id):
            return True

        async def fake_start(bot):
            bm.log_event(self.store, bot["id"],
                         "start error: FakeConnectError")
            return False

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            async with _MasterHarness(self.store, user_id=self.OWNER) as h:
                q = await h.callback("panel_restart_all")
                self.assertIn("0 bots restarted, 1 failed",
                              q.message.edited[-1][0])
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start

    async def test_panel_restart_all_nothing_on(self):
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_restart_all")
            self.assertIn("Koi bot ON nahi hai", q.message.edited[-1][0])

    async def test_panel_restart_all_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_restart_all")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))


# v1.1.16 — Game Bot template, weekly messages stat, per-bot
# broadcast history, per-bot daily AI limit per user, per-bot
# remove user.
class TestV1116Helpers(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm._AI_DAILY_COUNTS.clear()

    def tearDown(self):
        bm._AI_DAILY_COUNTS.clear()

    def test_new_bot_has_v1116_defaults(self):
        self.assertEqual(self.bot.get("dice"), [])
        self.assertEqual(self.bot.get("broadcast_history"), [])
        self.assertEqual(self.bot.get("daily_ai_limit"), 0)
        weekly = self.bot.get("weekly_msgs")
        self.assertEqual(weekly["week_start"], bm.monday_ist_str())
        self.assertEqual(weekly["count"], 0)

    def test_game_template_in_picker_and_builds(self):
        self.assertIn("game", bm.TEMPLATES)
        self.assertIn("🎲", bm.TEMPLATES["game"]["label"])
        ok = bm.apply_template(self.bot, "game")
        self.assertTrue(ok)
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("game bot", self.bot["welcome"])
        self.assertEqual(set(self.bot["keywords"]),
                         {"game", "khelo", "dice", "coin"})
        self.assertIn("/dice", self.bot["commands"])
        self.assertEqual(self.bot["dice"], bm.DICES)
        # Re-templating away clears the dice faces (like jokes).
        bm.apply_template(self.bot, "music")
        self.assertEqual(self.bot["dice"], [])

    def test_monday_ist_str(self):
        monday = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        sunday = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
        next_monday = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(bm.monday_ist_str(monday), "2026-12-07")
        self.assertEqual(bm.monday_ist_str(sunday), "2026-12-07")
        self.assertEqual(bm.monday_ist_str(next_monday), "2026-12-14")
        # Sunday 23:30 UTC is already Monday 05:00 IST.
        late_sunday = datetime(2026, 12, 13, 23, 30, tzinfo=timezone.utc)
        self.assertEqual(bm.monday_ist_str(late_sunday), "2026-12-14")

    def test_weekly_msgs_counts_and_rolls_over(self):
        monday = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        sunday = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
        next_monday = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
        bm.record_weekly_msg(self.bot, now=monday)
        bm.record_weekly_msg(self.bot, now=monday)
        self.assertEqual(self.bot["weekly_msgs"],
                         {"week_start": "2026-12-07", "count": 2})
        # Same week (Sunday) keeps counting.
        bm.record_weekly_msg(self.bot, now=sunday)
        self.assertEqual(bm.weekly_msgs_count(self.bot, now=sunday), 3)
        # Another week reads as 0 until its first message rolls over.
        self.assertEqual(bm.weekly_msgs_count(self.bot, now=next_monday),
                         0)
        bm.record_weekly_msg(self.bot, now=next_monday)
        self.assertEqual(self.bot["weekly_msgs"],
                         {"week_start": "2026-12-14", "count": 1})

    def test_record_bot_broadcast_caps_at_5(self):
        for sent in range(7):
            bm.record_bot_broadcast(self.bot, sent)
        history = self.bot["broadcast_history"]
        self.assertEqual(len(history), 5)
        self.assertEqual([h["sent"] for h in history], [2, 3, 4, 5, 6])
        self.assertIn("IST", history[-1]["time"])

    def test_bot_broadcast_history_text_empty_and_filled(self):
        self.assertIn("abhi koi nahi",
                      bm.bot_broadcast_history_text(self.bot))
        bm.record_bot_broadcast(self.bot, 3)
        bm.record_bot_broadcast(self.bot, 5)
        text = bm.bot_broadcast_history_text(self.bot)
        self.assertIn("Pichle broadcasts", text)
        self.assertIn("3 users", text)
        self.assertIn("5 users", text)
        # Newest first: the 5-user entry comes before the 3-user one.
        self.assertLess(text.index("5 users"), text.index("3 users"))

    def test_daily_ai_limit_labels_and_set(self):
        self.assertEqual(bm.daily_ai_limit_label(self.bot), "Off")
        ok, info = bm.set_bot_ai_daily_limit(self.store, self.bot, 25)
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["daily_ai_limit"], 25)
        self.assertEqual(bm.daily_ai_limit_label(self.bot), "25 / din")
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["daily_ai_limit"], 25)
        ok, _info = bm.set_bot_ai_daily_limit(self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(bm.daily_ai_limit_label(self.bot), "Off")
        ok, _info = bm.set_bot_ai_daily_limit(self.store, self.bot, 99)
        self.assertFalse(ok)
        self.assertEqual(self.bot["daily_ai_limit"], 0)
        ok, _info = bm.set_bot_ai_daily_limit(self.store, self.bot, "x")
        self.assertFalse(ok)

    def test_ai_daily_counts_in_memory_and_reset(self):
        # "Today" is dynamic (was hardcoded 2026-12-09): the first
        # replies are recorded with the real clock, so `today` must
        # be the real today or they land on a different day-key.
        today = datetime.now(timezone.utc)
        tomorrow = today + timedelta(days=1)
        self.assertEqual(bm.ai_daily_count(self.bot["id"], 555), 0)
        self.assertFalse(bm.ai_daily_limit_reached(self.bot, 555))
        bm.set_bot_ai_daily_limit(self.store, self.bot, 10)
        self.assertFalse(bm.ai_daily_limit_reached(self.bot, 555))
        bm.record_ai_reply(self.bot["id"], 555)
        bm.record_ai_reply(self.bot["id"], 555)
        self.assertEqual(bm.ai_daily_count(self.bot["id"], 555), 2)
        self.assertFalse(bm.ai_daily_limit_reached(self.bot, 555))
        # Another user is counted separately.
        self.assertEqual(bm.ai_daily_count(self.bot["id"], 777), 0)
        # The limit is reached at exactly the limit.
        for _ in range(8):
            bm.record_ai_reply(self.bot["id"], 555)
        self.assertEqual(bm.ai_daily_count(self.bot["id"], 555), 10)
        self.assertTrue(bm.ai_daily_limit_reached(self.bot, 555))
        self.assertFalse(bm.ai_daily_limit_reached(self.bot, 777))
        # Next day the count reads 0 (per-day key).
        bm.record_ai_reply(self.bot["id"], 555, now=today)
        self.assertEqual(
            bm.ai_daily_count(self.bot["id"], 555, now=today), 11)
        self.assertEqual(
            bm.ai_daily_count(self.bot["id"], 555, now=tomorrow), 0)
        self.assertFalse(
            bm.ai_daily_limit_reached(self.bot, 555, now=tomorrow))
        # Restart = fresh process = empty in-memory counts.
        bm._AI_DAILY_COUNTS.clear()
        self.assertEqual(bm.ai_daily_count(self.bot["id"], 555), 0)

    def test_remove_bot_user(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 777)
        bm.set_bot_user_blocked(self.store, self.bot, 777, True)
        self.bot["msg_count"] = 5
        self.store.set_bot(self.bot)
        ok, info = bm.remove_bot_user(self.store, self.bot, 555)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(bm.bot_user_ids(got), [777])
        self.assertEqual(got["user_msgs"], {"777": 1})
        self.assertEqual(got["blocked_ids"], [777])
        # Stats totals are NOT changed.
        self.assertEqual(got["msg_count"], 5)
        # A blocked user is removed from the block list too.
        ok, _info = bm.remove_bot_user(self.store, self.bot, 777)
        self.assertTrue(ok)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["blocked_ids"], [])
        self.assertEqual(got["users"], [])
        # Unknown user / owner cannot be removed.
        ok, _info = bm.remove_bot_user(self.store, self.bot, 999)
        self.assertFalse(ok)
        bm.record_bot_user(self.bot, 111, "Owner")
        ok, info = bm.remove_bot_user(self.store, self.bot, 111)
        self.assertFalse(ok)
        self.assertIn("owner", info.lower())
        self.assertIn(111, bm.bot_user_ids(
            self.store.get_bot(self.bot["id"])))

    def test_normalize_backfills_v1116_fields(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        for field in ("weekly_msgs", "broadcast_history",
                      "daily_ai_limit", "dice"):
            b.pop(field, None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["weekly_msgs"]["week_start"],
                         bm.monday_ist_str())
        self.assertEqual(got["weekly_msgs"]["count"], 0)
        self.assertEqual(got["broadcast_history"], [])
        self.assertEqual(got["daily_ai_limit"], 0)
        self.assertEqual(got["dice"], [])
        # Damaged values are reset, not trusted.
        self.bot["weekly_msgs"] = "junk"
        self.bot["broadcast_history"] = "junk"
        self.bot["daily_ai_limit"] = 99
        self.bot["dice"] = "junk"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["weekly_msgs"]["count"], 0)
        self.assertEqual(self.bot["broadcast_history"], [])
        self.assertEqual(self.bot["daily_ai_limit"], 0)
        self.assertEqual(self.bot["dice"], [])
        self.bot["weekly_msgs"] = {"week_start": "not-a-date",
                                   "count": 3}
        self.bot["broadcast_history"] = [{"time": "t", "sent": 1},
                                         "junk"]
        self.bot["dice"] = ["🎲 1", 42, "  "]
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["weekly_msgs"]["count"], 0)
        self.assertEqual(self.bot["broadcast_history"],
                         [{"time": "t", "sent": 1}])
        self.assertEqual(self.bot["dice"], ["🎲 1"])

    def test_export_import_roundtrip_new_fields(self):
        bm.apply_template(self.bot, "game")
        bm.record_weekly_msg(self.bot)
        bm.record_weekly_msg(self.bot)
        bm.record_bot_broadcast(self.bot, 4)
        bm.set_bot_ai_daily_limit(self.store, self.bot, 25)
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        exp_bot = exported["bots"][self.bot["id"]]
        self.assertEqual(exp_bot["weekly_msgs"]["count"], 2)
        self.assertEqual(exp_bot["weekly_msgs"]["week_start"],
                         bm.monday_ist_str())
        self.assertEqual(len(exp_bot["broadcast_history"]), 1)
        self.assertEqual(exp_bot["broadcast_history"][0]["sent"], 4)
        self.assertEqual(exp_bot["daily_ai_limit"], 25)
        self.assertEqual(exp_bot["dice"], bm.DICES)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["weekly_msgs"]["count"], 2)
        self.assertEqual(got["broadcast_history"][0]["sent"], 4)
        self.assertEqual(got["daily_ai_limit"], 25)
        self.assertEqual(got["dice"], bm.DICES)


class TestV1116Routing(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = False
        self.store.set_bot(self.bot)

    def test_dice_rotates_by_message_count(self):
        bm.apply_template(self.bot, "game")
        n = len(bm.DICES)
        for count in range(n + 1):
            self.bot["msg_count"] = count
            routed = bm.route_child_message(self.bot, "/dice", 555)
            self.assertEqual(routed["text"], bm.DICES[count % n])
            self.assertFalse(routed["ai"])

    def test_dice_falls_back_without_dice_list(self):
        # A bot with a /dice command but no dice list still answers.
        self.bot["commands"]["/dice"] = {"text": "Fixed dice 🙂",
                                         "buttons": []}
        routed = bm.route_child_message(self.bot, "/dice", 555)
        self.assertEqual(routed["text"], "Fixed dice 🙂")
        # An owner-added custom /dice works on a bot without dice.
        self.bot["custom_commands"] = {"/dice": "Custom dice 😄"}
        del self.bot["commands"]["/dice"]
        routed = bm.route_child_message(self.bot, "/dice", 555)
        self.assertEqual(routed["text"], "Custom dice 😄")

    def test_game_keywords(self):
        bm.apply_template(self.bot, "game")
        for word in ("game", "khelo", "dice", "coin"):
            routed = bm.route_child_message(self.bot, word, 555)
            self.assertFalse(routed["ai"])
            self.assertTrue(routed["text"])
        self.assertIn("/dice", bm.route_child_message(
            self.bot, "game", 555)["text"])

    def test_stats_text_shows_weekly_msgs(self):
        bm.record_weekly_msg(self.bot)
        bm.record_weekly_msg(self.bot)
        self.assertIn("Is hafte: 2 msgs",
                      bm.bot_detail_stats_text(self.bot))
        # A bot without the field (pre-v1.1.16) reads as 0.
        self.bot.pop("weekly_msgs", None)
        self.assertIn("Is hafte: 0 msgs",
                      bm.bot_detail_stats_text(self.bot))


class TestV1116ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: weekly
    messages tick with msg_count, /broadcast lands in the bot's
    history, and the daily AI limit blocks AI replies (only) once
    used up."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        self._old_ai_reply = bm._child_ai_reply
        bm.STORE = self.store
        bm.SESSIONS = {}
        bm._AI_DAILY_COUNTS.clear()
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master
        bm._child_ai_reply = self._old_ai_reply
        bm._AI_DAILY_COUNTS.clear()

    async def _route(self):
        app = Client("t-child-v1116", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text):
            self.from_user = TestV1116ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_route_counts_weekly_msgs_with_msg_count(self):
        route = await self._route()
        await route(None, self._FakeChildMsg(555, "Rahul", "hi there"))
        await route(None, self._FakeChildMsg(555, "Rahul", "hi again"))
        await route(None, self._FakeChildMsg(777, "Neha", "hello"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 3)
        self.assertEqual(got["weekly_msgs"]["count"], 3)
        self.assertEqual(got["weekly_msgs"]["week_start"],
                         bm.monday_ist_str())
        self.assertIn("Is hafte: 3 msgs",
                      bm.bot_detail_stats_text(got))

    async def test_owner_broadcast_records_bot_history(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        route = await self._route()
        msg = self._FakeChildMsg(111, "Owner", "/broadcast hello sabko")
        await route(self.client, msg)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(len(got["broadcast_history"]), 1)
        # The owner is recorded as a user too (record_bot_user runs
        # before the broadcast block), so both users get it.
        self.assertEqual(got["broadcast_history"][0]["sent"], 2)
        self.assertEqual(self.client.sent,
                         [(555, "hello sabko"), (111, "hello sabko")])
        self.assertIn("Broadcast ho gaya", msg.replied[-1])

    async def test_daily_ai_limit_blocks_only_ai_replies(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")
        bm.set_bot_ai_daily_limit(self.store, self.bot, 10)
        calls = []

        async def fake_ai(bot, user_text, store):
            calls.append(user_text)
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        for i in range(10):
            msg = self._FakeChildMsg(555, "Rahul", f"sawal {i}")
            await route(None, msg)
            self.assertIn("AI jawab 🙂", msg.replied)
        self.assertEqual(len(calls), 10)
        # 11th AI message: one polite notice, no AI call.
        msg = self._FakeChildMsg(555, "Rahul", "sawal 11")
        await route(None, msg)
        self.assertEqual(len(calls), 10)
        self.assertIn(bm.AI_DAILY_LIMIT_NOTICE, msg.replied)
        # Keywords still work past the limit — never limited.
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await route(None, msg)
        self.assertEqual(len(calls), 10)
        self.assertIn("Hiee! 🙂", msg.replied)
        # /start still works past the limit too.
        msg = self._FakeChildMsg(555, "Rahul", "/start")
        await route(None, msg)
        self.assertEqual(len(calls), 10)
        self.assertTrue(msg.replied)
        # Another user still has their own 10 replies.
        msg = self._FakeChildMsg(777, "Neha", "sawal 1")
        await route(None, msg)
        self.assertEqual(len(calls), 11)
        self.assertIn("AI jawab 🙂", msg.replied)

    async def test_daily_ai_limit_off_means_unlimited(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")
        calls = []

        async def fake_ai(bot, user_text, store):
            calls.append(user_text)
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        all_replied = []
        for i in range(12):
            msg = self._FakeChildMsg(555, "Rahul", f"sawal {i}")
            await route(None, msg)
            all_replied += msg.replied
        self.assertEqual(len(calls), 12)
        self.assertNotIn(bm.AI_DAILY_LIMIT_NOTICE, all_replied)


class TestV1116Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> Daily AI limit picker, Broadcast history and
    Users -> User hatao, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_manage_keyboard_has_v1116_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"ailimit:{self.bot['id']}", cbs)
        self.assertTrue(any("Daily AI limit: Off" in t for t in labels))
        # Nothing old was lost.
        self.assertIn(f"aicreat:{self.bot['id']}", cbs)
        self.assertIn(f"busers:{self.bot['id']}", cbs)
        # New template is in the picker.
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:game", tpl_cbs)
        # Remove-user button only for non-owners.
        user_kb = bm.botuser_kb(self.bot, 555)
        user_cbs = _kb_callbacks(user_kb)
        self.assertIn(f"buserdel:{self.bot['id']}:555", user_cbs)
        owner_kb = bm.botuser_kb(self.bot, 111)
        self.assertNotIn(f"buserdel:{self.bot['id']}:111",
                         _kb_callbacks(owner_kb))

    def test_manage_screen_shows_daily_ai_limit(self):
        nav = bm.NavStack()
        nav.push("manage", bot_id=self.bot["id"])
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Daily AI limit: Off", text)
        bm.set_bot_ai_daily_limit(self.store, self.bot, 25)
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Daily AI limit: 25 / din", text)

    async def test_ailimit_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"ailimit:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Daily AI limit", text)
            self.assertIn("Off", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("ailimit_set:0", cbs)
            self.assertIn("ailimit_set:10", cbs)
            self.assertIn("ailimit_set:25", cbs)
            self.assertIn("ailimit_set:50", cbs)
            q2 = await h.callback("ailimit_set:25")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["daily_ai_limit"],
                25)
            labels = [b.text for row in q2.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertTrue(any("✅ 25 / din" in t for t in labels))
            # Back on the manage screen the new value shows.
            q3 = await h.callback("back")
            self.assertIn("Daily AI limit: 25 / din",
                          q3.message.edited[-1][0])

    async def test_ailimit_picker_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback("ailimit_set:25")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["daily_ai_limit"],
                0)

    async def test_bbc_screen_shows_broadcast_history(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc:{self.bot['id']}")
            self.assertIn("Pichle broadcasts: abhi koi nahi",
                          q.message.edited[-1][0])
            bm.record_bot_broadcast(self.bot, 3)
            q2 = await h.callback(f"bbc:{self.bot['id']}")
            text = q2.message.edited[-1][0]
            self.assertIn("Pichle broadcasts:", text)
            self.assertIn("3 users", text)

    async def test_bbc_send_records_bot_history(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        self.store.set_bot(self.bot)
        old_send = bm.send_bot_broadcast

        async def fake_send(client, bot, body, recipients=None):
            return 2

        bm.send_bot_broadcast = fake_send
        try:
            async with _MasterHarness(self.store) as h:
                h.sess()["nav"].push("manage", bot_id=self.bot["id"])
                await h.callback(f"bbc:{self.bot['id']}")
                await h.callback(f"bbc_target:{self.bot['id']}:all")
                await h.text("hello sabko")
                q = await h.callback("bbc_send")
                self.assertIn("Broadcast ho gaya",
                              q.message.edited[-1][0])
        finally:
            bm.send_bot_broadcast = old_send
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(len(got["broadcast_history"]), 1)
        self.assertEqual(got["broadcast_history"][0]["sent"], 2)

    async def test_remove_user_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 777)
        bm.set_bot_user_blocked(self.store, self.bot, 777, True)
        self.bot["msg_count"] = 5
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"busers:{self.bot['id']}")
            self.assertIn("Rahul", q.message.edited[-1][0])
            q2 = await h.callback(f"buser:{self.bot['id']}:555")
            self.assertIn("Rahul", q2.message.edited[-1][0])
            cbs = _kb_callbacks(q2.message.edited[-1][1])
            self.assertIn(f"buserdel:{self.bot['id']}:555", cbs)
            q3 = await h.callback(f"buserdel:{self.bot['id']}:555")
            self.assertIn("hata dun", q3.message.edited[-1][0])
            q4 = await h.callback(f"buserdel_yes:{self.bot['id']}:555")
            text = q4.message.edited[-1][0]
            self.assertIn("User hata diya", text)
            self.assertNotIn("Rahul", text)
            self.assertIn("Neha", text)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(bm.bot_user_ids(got), [777])
        self.assertEqual(got["user_msgs"], {"777": 1})
        self.assertEqual(got["blocked_ids"], [777])
        self.assertEqual(got["msg_count"], 5)

    async def test_remove_user_other_user_cannot(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=999) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"buserdel_yes:{self.bot['id']}:555")
            self.assertIn(555, bm.bot_user_ids(
                self.store.get_bot(self.bot["id"])))


# --------------------------------------------------------------------------
# v1.1.17 tests — News Bot template, per-bot busiest-hour stat,
# per-bot custom AI system prompt, per-bot broadcast active-users
# target, Owner Panel auto-backup interval picker.
# --------------------------------------------------------------------------

class TestV1117Helpers(unittest.TestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    def test_new_bot_has_v1117_defaults(self):
        self.assertEqual(self.bot.get("hour_counts"), [0] * 24)
        self.assertIsNone(self.bot.get("ai_system_prompt"))
        self.assertEqual(bm.get_auto_backup_hours(self.store), 24)
        self.assertEqual(bm.auto_backup_hours_label(self.store),
                         "24 ghante")

    def test_news_template_in_picker_and_builds(self):
        self.assertIn("news", bm.TEMPLATES)
        self.assertIn("📰", bm.TEMPLATES["news"]["label"])
        ok = bm.apply_template(self.bot, "news")
        self.assertTrue(ok)
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("news bot", self.bot["welcome"])
        self.assertEqual(set(self.bot["keywords"]),
                         {"news", "khabar", "headline", "taaza"})
        self.assertIn("/news", self.bot["commands"])
        self.assertIn("taaza khabar", self.bot["commands"]["/news"]["text"])
        # The news template ships no jokes/dice lists.
        self.assertEqual(self.bot["jokes"], [])
        self.assertEqual(self.bot["dice"], [])

    def test_news_template_routing(self):
        bm.apply_template(self.bot, "news")
        r = bm.route_child_message(self.bot, "news", 999)
        self.assertIn("/news", r["text"])
        r = bm.route_child_message(self.bot, "/news", 999)
        self.assertIn("taaza khabar", r["text"])
        r = bm.route_child_message(self.bot, "khabar", 999)
        self.assertIn("/news", r["text"])

    def test_hour_counts_and_busiest_hour(self):
        # Fresh bot: no busiest hour, no line on the Stats screen.
        self.assertIsNone(bm.busiest_hour(self.bot))
        self.assertNotIn("Sabse active hour",
                         bm.bot_detail_stats_text(self.bot))
        # 04:30 UTC = 10:00 IST, 05:30 UTC = 11:00 IST.
        t10 = datetime(2026, 12, 9, 4, 30, tzinfo=timezone.utc)
        t11 = datetime(2026, 12, 9, 5, 30, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=t10)
        bm.record_bot_message(self.bot, "hi", now=t10)
        bm.record_bot_message(self.bot, "hi", now=t11)
        counts = self.bot["hour_counts"]
        self.assertEqual(counts[10], 2)
        self.assertEqual(counts[11], 1)
        self.assertEqual(sum(counts), 3)
        # Busiest hour is 10 (2 msgs) so far.
        self.assertEqual(bm.busiest_hour(self.bot), 10)
        # Two more at 11 make 11 the busiest (3 vs 2).
        bm.record_bot_message(self.bot, "hi", now=t11)
        bm.record_bot_message(self.bot, "hi", now=t11)
        self.assertEqual(bm.busiest_hour(self.bot), 11)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Sabse active hour: 11:00–11:59", text)
        self.assertIn("Sabse active hour: 11:00–11:59",
                      bm.build_stats_export_text(self.bot))

    def test_busiest_hour_ties_go_to_earliest(self):
        t10 = datetime(2026, 12, 9, 4, 30, tzinfo=timezone.utc)
        t11 = datetime(2026, 12, 9, 5, 30, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=t10)
        bm.record_bot_message(self.bot, "hi", now=t11)
        self.assertEqual(bm.busiest_hour(self.bot), 10)

    def test_set_bot_ai_system_prompt(self):
        self.assertEqual(bm.bot_ai_system_prompt_state(self.bot),
                         "Default")
        ok, info = bm.set_bot_ai_system_prompt(
            self.store, self.bot, "You are a strict news anchor.")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["ai_system_prompt"],
                         "You are a strict news anchor.")
        self.assertEqual(bm.bot_ai_system_prompt_state(self.bot),
                         "Custom ✅")
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_system_prompt"],
            "You are a strict news anchor.")
        # Too long is rejected and the old prompt survives.
        ok, _info = bm.set_bot_ai_system_prompt(
            self.store, self.bot, "x" * 501)
        self.assertFalse(ok)
        self.assertEqual(self.bot["ai_system_prompt"],
                         "You are a strict news anchor.")
        # Empty resets to the default.
        ok, _info = bm.set_bot_ai_system_prompt(self.store, self.bot, "  ")
        self.assertTrue(ok)
        self.assertIsNone(self.bot["ai_system_prompt"])
        self.assertEqual(bm.bot_ai_system_prompt_state(self.bot),
                         "Default")

    def test_child_ai_system_prompt_uses_custom(self):
        self.bot["ai_prompt"] = "You are a quiz bot."
        self.bot["ai_lang"] = "hindi"
        self.bot["ai_tone"] = "funny"
        # No custom prompt: the built-in prompt + instructions.
        system = bm.child_ai_system_prompt(self.bot)
        self.assertIn("You are a quiz bot.", system)
        self.assertIn("Reply in Hindi", system)
        self.assertIn("playful and funny", system)
        # Custom prompt replaces the base — instructions stay.
        bm.set_bot_ai_system_prompt(
            self.store, self.bot, "You are a strict news anchor.")
        system = bm.child_ai_system_prompt(self.bot)
        self.assertIn("You are a strict news anchor.", system)
        self.assertNotIn("You are a quiz bot.", system)
        self.assertIn("Reply in Hindi", system)
        self.assertIn("playful and funny", system)

    def test_last_seen_stamped_and_active_ids(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        today = bm.today_ist_str()
        self.assertEqual(self.bot["users"][0]["last_seen"], today)
        self.assertEqual(self.bot["users"][1]["last_seen"], today)
        self.assertEqual(sorted(bm.bot_active_user_ids(self.bot)),
                         [555, 777])
        # 6 days ago is still active, 7 days ago is not.
        six = (datetime.strptime(today, "%Y-%m-%d").date()
               - timedelta(days=6)).strftime("%Y-%m-%d")
        seven = (datetime.strptime(today, "%Y-%m-%d").date()
                 - timedelta(days=7)).strftime("%Y-%m-%d")
        self.bot["users"][1]["last_seen"] = six
        self.assertEqual(sorted(bm.bot_active_user_ids(self.bot)),
                         [555, 777])
        self.bot["users"][1]["last_seen"] = seven
        self.assertEqual(bm.bot_active_user_ids(self.bot), [555])
        # No last_seen at all counts as not active.
        self.bot["users"].append({"id": 999, "name": "Old"})
        self.assertEqual(bm.bot_active_user_ids(self.bot), [555])

    def test_auto_backup_hours_get_set(self):
        self.assertEqual(bm.get_auto_backup_hours(self.store), 24)
        ok, _info = bm.set_auto_backup_hours(self.store, 6)
        self.assertTrue(ok)
        self.assertEqual(bm.get_auto_backup_hours(self.store), 6)
        self.assertEqual(bm.auto_backup_hours_label(self.store),
                         "6 ghante")
        ok, _info = bm.set_auto_backup_hours(self.store, 0)
        self.assertTrue(ok)
        self.assertEqual(bm.auto_backup_hours_label(self.store), "Off")
        ok, _info = bm.set_auto_backup_hours(self.store, 12)
        self.assertTrue(ok)
        self.assertEqual(bm.get_auto_backup_hours(self.store), 12)
        # Unknown values never stick.
        ok, _info = bm.set_auto_backup_hours(self.store, 5)
        self.assertFalse(ok)
        self.assertEqual(bm.get_auto_backup_hours(self.store), 12)
        ok, _info = bm.set_auto_backup_hours(self.store, "x")
        self.assertFalse(ok)
        # A damaged stored value reads as the 24h default.
        self.store.set_setting("auto_backup_hours", 99)
        self.assertEqual(bm.get_auto_backup_hours(self.store), 24)

    def test_auto_backup_due_honours_interval(self):
        # Default 24h: 1 hour since the last backup is not due.
        self.store.set_setting("last_auto_backup_ts", time.time() - 3600)
        self.assertFalse(bm.auto_backup_due(self.store))
        # 25 hours later it is due.
        self.store.set_setting("last_auto_backup_ts",
                               time.time() - 25 * 3600)
        self.assertTrue(bm.auto_backup_due(self.store))
        # Off never auto-backs up, even a month later.
        bm.set_auto_backup_hours(self.store, 0)
        self.store.set_setting("last_auto_backup_ts",
                               time.time() - 30 * 24 * 3600)
        self.assertFalse(bm.auto_backup_due(self.store))
        # 6h interval: 5 hours is not due, 7 hours is.
        bm.set_auto_backup_hours(self.store, 6)
        self.store.set_setting("last_auto_backup_ts",
                               time.time() - 5 * 3600)
        self.assertFalse(bm.auto_backup_due(self.store))
        self.store.set_setting("last_auto_backup_ts",
                               time.time() - 7 * 3600)
        self.assertTrue(bm.auto_backup_due(self.store))

    def test_normalize_backfills_v1117_fields(self):
        self.bot.pop("hour_counts", None)
        self.bot.pop("ai_system_prompt", None)
        self.bot["users"] = [{"id": 555, "name": "Rahul",
                              "last_seen": "not-a-date"}]
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["hour_counts"], [0] * 24)
        self.assertIsNone(self.bot["ai_system_prompt"])
        self.assertNotIn("last_seen", self.bot["users"][0])
        # Damaged values are reset, never trusted.
        self.bot["hour_counts"] = [1, 2, 3]
        self.bot["ai_system_prompt"] = 12345
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(self.bot["hour_counts"], [0] * 24)
        self.assertIsNone(self.bot["ai_system_prompt"])

    def test_export_import_roundtrip_v1117(self):
        self.bot["hour_counts"][10] = 4
        self.bot["hour_counts"][15] = 2
        bm.set_bot_ai_system_prompt(
            self.store, self.bot, "You are a news anchor.")
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.set_auto_backup_hours(self.store, 6)
        raw = bm.export_data_bytes(self.store)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["hour_counts"][10], 4)
        self.assertEqual(got["hour_counts"][15], 2)
        self.assertEqual(bm.busiest_hour(got), 10)
        self.assertEqual(got["ai_system_prompt"],
                         "You are a news anchor.")
        self.assertEqual(got["users"][0]["last_seen"],
                         bm.today_ist_str())
        self.assertEqual(bm.get_auto_backup_hours(store2), 6)


class TestV1117BroadcastHelper(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)

    async def test_send_bot_broadcast_with_recipients_subset(self):
        client = _FakeMasterClient()
        n = await bm.send_bot_broadcast(
            client, self.bot, "hi", recipients=[555])
        self.assertEqual(n, 1)
        self.assertEqual(client.sent, [(555, "hi")])

    async def test_send_bot_broadcast_default_is_all(self):
        client = _FakeMasterClient()
        n = await bm.send_bot_broadcast(client, self.bot, "hi")
        self.assertEqual(n, 2)
        self.assertEqual(sorted(u for u, _ in client.sent), [555, 777])


class TestV1117Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots -> AI Prompt, per-bot broadcast active-users target,
    and Owner Panel -> Auto-backup picker, driven through the master
    harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def _callback_with_client(self, h, client, data):
        q = _FakeQuery(h.user_id, data)
        await h.cbs["_callbacks"](client, q)
        return q

    def test_manage_keyboard_has_aiprompt_button(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn(f"aiprompt:{self.bot['id']}", cbs)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("AI Prompt" in t for t in labels))

    def test_panel_keyboard_shows_autobackup_label(self):
        kb = bm.panel_kb(self.store)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Auto-backup: 24 ghante" in t for t in labels))
        cbs = _kb_callbacks(kb)
        self.assertIn("panel_autobackup", cbs)
        bm.set_auto_backup_hours(self.store, 6)
        kb2 = bm.panel_kb(self.store)
        labels2 = [b.text for row in kb2.inline_keyboard for b in row]
        self.assertTrue(any("Auto-backup: 6 ghante" in t for t in labels2))

    async def test_aiprompt_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aiprompt:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "aiprompt")
            self.assertIn("AI Prompt", q.message.edited[-1][0])
            msg = await h.text("You are a strict news anchor.")
            self.assertTrue(any("AI prompt set ho gaya" in t
                                for t, _ in msg.replied))
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_system_prompt"],
                "You are a strict news anchor.")
            self.assertEqual(h.sess()["mode"], "idle")
            # The manage screen now shows the custom state.
            nav = bm.NavStack()
            nav.push("manage", bot_id=self.bot["id"])
            text, _kb = bm.screen_for(self.store, nav, 111)
            self.assertIn("AI prompt: Custom ✅", text)
            # Reset brings the default back.
            await h.callback(f"aiprompt:{self.bot['id']}")
            msg2 = await h.text("reset")
            self.assertTrue(any("reset ho gaya" in t
                                for t, _ in msg2.replied))
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["ai_system_prompt"])

    async def test_aiprompt_too_long_rejected_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"aiprompt:{self.bot['id']}")
            msg = await h.text("x" * (bm.MAX_AI_SYSTEM_PROMPT_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "aiprompt")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])["ai_system_prompt"])

    async def test_aiprompt_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"aiprompt:{self.bot['id']}")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_bbc_active_target_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        # Priya was last seen 10 days ago — not active.
        old = (datetime.strptime(bm.today_ist_str(), "%Y-%m-%d").date()
               - timedelta(days=10)).strftime("%Y-%m-%d")
        self.bot["users"][1]["last_seen"] = old
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc:{self.bot['id']}")
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard for b in row]
            self.assertTrue(any("All users (2)" in t for t in labels))
            self.assertTrue(any("Active users" in t and "(1)" in t
                                for t in labels))
            q0 = await h.callback(f"bbc_target:{self.bot['id']}:active")
            self.assertEqual(h.sess()["mode"], "bbc_add")
            self.assertEqual(h.sess()["bbc_target"], "active")
            self.assertIn("1 users", q0.message.edited[-1][0])
            msg = await h.text("Hello active doston!")
            self.assertTrue(any("Broadcast preview" in t
                                for t, _ in msg.replied))
            self.assertTrue(any("Active users" in t
                                for t, _ in msg.replied))
            client = _FakeMasterClient()
            q2 = await self._callback_with_client(h, client, "bbc_send")
            # Only the active user (Rahul) got it.
            self.assertEqual(client.sent, [(555, "Hello active doston!")])
            self.assertIn("Broadcast ho gaya — 1/1",
                          q2.message.edited[-1][0])
            self.assertIsNone(h.sess()["pending_bbc"])
            self.assertEqual(h.sess()["bbc_target"], "all")

    async def test_bbc_active_empty_says_so(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        old = (datetime.strptime(bm.today_ist_str(), "%Y-%m-%d").date()
               - timedelta(days=10)).strftime("%Y-%m-%d")
        self.bot["users"][0]["last_seen"] = old
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"bbc:{self.bot['id']}")
            q = await h.callback(f"bbc_target:{self.bot['id']}:active")
            self.assertIn("Koi user nahi hai",
                          q.message.edited[-1][0])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_panel_autobackup_flow(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("panel")
            text, kb = bm.screen_for(self.store, h.sess()["nav"],
                                     self.OWNER)
            self.assertIn("Auto-backup: 24 ghante", text)
            q = await h.callback("panel_autobackup")
            self.assertIn("Auto-backup", q.message.edited[-1][0])
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_autobackup_set:0", cbs)
            self.assertIn("panel_autobackup_set:6", cbs)
            self.assertIn("panel_autobackup_set:12", cbs)
            self.assertIn("panel_autobackup_set:24", cbs)
            q2 = await h.callback("panel_autobackup_set:6")
            self.assertEqual(bm.get_auto_backup_hours(self.store), 6)
            self.assertIn("6 ghante", q2.message.edited[-1][0])
            q3 = await h.callback("panel_autobackup_set:0")
            self.assertEqual(bm.get_auto_backup_hours(self.store), 0)
            self.assertIn("Off", q3.message.edited[-1][0])
            # An unknown interval never sticks.
            await h.callback("panel_autobackup_set:5")
            self.assertEqual(bm.get_auto_backup_hours(self.store), 0)

    async def test_panel_autobackup_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_autobackup")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(bm.get_auto_backup_hours(self.store), 24)


class TestV1118(unittest.TestCase):
    """v1.1.18: Dice Bot template, Kal (yesterday) stat, child /id,
    /start quick buttons, Owner Panel activity feed."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Dice Bot template --------------------------------------
    def test_dice_template_in_picker_and_builds(self):
        self.assertIn("dicebot", bm.TEMPLATES)
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertIn("🎲", bm.TEMPLATES["dicebot"]["label"])
        ok = bm.apply_template(self.bot, "dicebot")
        self.assertTrue(ok)
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("dice bot", self.bot["welcome"])
        self.assertEqual(set(self.bot["keywords"]),
                         {"dice", "pasha", "number", "luck"})
        self.assertIn("/roll", self.bot["commands"])
        # The picker lists it (13th template).
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:dicebot", tpl_cbs)

    def test_roll_returns_random_one_to_six(self):
        bm.apply_template(self.bot, "dicebot")
        seen = set()
        for _ in range(30):
            routed = bm.route_child_message(self.bot, "/roll", 555)
            self.assertFalse(routed["ai"])
            m = re.match(r"^🎲 Dice gira — ([1-6])!$", routed["text"])
            self.assertIsNotNone(m, routed["text"])
            seen.add(int(m.group(1)))
        # 30 rolls should hit more than one face (random, not fixed).
        self.assertGreater(len(seen), 1)

    def test_roll_works_even_with_ai_chat_on(self):
        self.bot["ai_chat"] = True
        routed = bm.route_child_message(self.bot, "/roll", 555)
        self.assertFalse(routed["ai"])
        self.assertRegex(routed["text"], r"^🎲 Dice gira — [1-6]!$")

    def test_dice_keywords(self):
        bm.apply_template(self.bot, "dicebot")
        for word in ("dice", "pasha", "number", "luck"):
            routed = bm.route_child_message(self.bot, word, 555)
            self.assertFalse(routed["ai"])
            self.assertIn("/roll", routed["text"])

    # -- (b) Messages yesterday --------------------------------------
    def test_prev_day_msgs_rolls_over(self):
        day1 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        day2 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=day1)
        bm.record_bot_message(self.bot, "hello", now=day1)
        self.assertEqual(self.bot["prev_day_msgs"], 0)
        self.assertEqual(bm.daily_msgs_yesterday(self.bot), 0)
        # First message of the next IST day: yesterday keeps day 1's 2.
        bm.record_bot_message(self.bot, "morning", now=day2)
        self.assertEqual(self.bot["prev_day_msgs"], 2)
        self.assertEqual(bm.daily_msgs_yesterday(self.bot), 2)
        self.assertEqual(self.bot["daily_msgs"],
                         {"date": "2026-12-10", "count": 1})
        # Same day keeps counting; yesterday stays 2.
        bm.record_bot_message(self.bot, "aur", now=day2)
        self.assertEqual(self.bot["prev_day_msgs"], 2)
        self.assertEqual(bm.daily_msgs_today(self.bot, now=day2), 2)

    def test_stats_text_shows_yesterday_line(self):
        # Relative dates (not hardcoded): "today" must be the real
        # IST date, because the stats screen reads it with now=None.
        now = datetime.now(bm.IST)
        yesterday = now - timedelta(days=1)
        bm.record_bot_message(self.bot, "hi", now=yesterday)
        bm.record_bot_message(self.bot, "hello", now=yesterday)
        bm.record_bot_message(self.bot, "morning", now=now)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Kal: 2 msgs", text)
        self.assertIn("Aaj: 1 msgs", text)
        # A fresh bot shows Kal: 0.
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Kal: 0 msgs",
                      bm.bot_detail_stats_text(fresh))

    def test_old_bot_backfilled_prev_day_msgs(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("prev_day_msgs", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["prev_day_msgs"], 0)
        # A damaged value is reset, never trusted.
        b["prev_day_msgs"] = "kal"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["prev_day_msgs"], 0)

    def test_export_import_roundtrip_prev_day_msgs(self):
        day1 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        day2 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=day1)
        bm.record_bot_message(self.bot, "hello", now=day1)
        bm.record_bot_message(self.bot, "morning", now=day2)
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        self.assertEqual(exported["bots"][self.bot["id"]]["prev_day_msgs"], 2)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        self.assertEqual(
            store2.get_bot(self.bot["id"])["prev_day_msgs"], 2)

    # -- (c) Child-bot /id -------------------------------------------
    def test_id_returns_own_id_and_name(self):
        self.bot["ai_chat"] = True  # /id works even with AI on
        r = bm.route_child_message(self.bot, "/id", 555,
                                   user_name="Rahul")
        self.assertFalse(r["ai"])
        self.assertEqual(r["text"], "🆔 Tumhari ID: 555\nNaam: Rahul")
        # No name passed: just the id line.
        r = bm.route_child_message(self.bot, "/id", 555)
        self.assertEqual(r["text"], "🆔 Tumhari ID: 555")
        # Works with AI off too.
        self.bot["ai_chat"] = False
        r = bm.route_child_message(self.bot, "/id@testbot", 777,
                                   user_name="Neha")
        self.assertEqual(r["text"], "🆔 Tumhari ID: 777\nNaam: Neha")

    def test_id_listed_in_help(self):
        r = bm.route_child_message(self.bot, "/help", 999)
        self.assertIn("/id", r["text"])

    def test_id_not_counted_as_command(self):
        bm.record_bot_message(self.bot, "/id")
        bm.record_bot_message(self.bot, "/start")
        self.assertEqual(self.bot["msg_count"], 2)
        self.assertEqual(self.bot["cmd_count"], 1)
        self.assertEqual(self.bot["cmd_counts"], {"/start": 1})
        # ...but it IS counted in today's messages.
        self.assertEqual(bm.daily_msgs_today(self.bot), 2)

    def test_id_and_roll_are_reserved(self):
        self.assertFalse(bm.add_bot_custom_command(
            self.store, self.bot, "/id", "fake")[0])
        self.assertFalse(bm.add_bot_custom_command(
            self.store, self.bot, "/roll", "fake")[0])
        self.assertIn("/id", bm.RESERVED_COMMANDS)
        self.assertIn("/roll", bm.RESERVED_COMMANDS)

    # -- (d) /start quick buttons ------------------------------------
    def test_start_returns_start_flag(self):
        r = bm.route_child_message(self.bot, "/start", 999)
        self.assertTrue(r.get("start"))
        # Other commands do not carry the flag.
        r = bm.route_child_message(self.bot, "/help", 999)
        self.assertIsNone(r.get("start"))

    def test_child_start_markup_has_quick_buttons(self):
        kb = bm.child_start_markup(None)
        cbs = _kb_callbacks(kb)
        self.assertEqual(cbs, ["child_about", "child_help",
                               "child_feedback"])
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn("ℹ️ About", labels)
        self.assertIn("❓ Help", labels)
        self.assertIn("💬 Feedback", labels)
        # Stored URL buttons survive above the quick row.
        kb2 = bm.child_start_markup(
            [[{"text": "Site", "url": "https://example.com"}]])
        rows = kb2.inline_keyboard
        self.assertEqual(rows[0][0].url, "https://example.com")
        self.assertEqual(
            [b.callback_data for b in rows[1]],
            ["child_about", "child_help", "child_feedback"])

    def test_quick_button_replies(self):
        self.assertIn("Bot Creater",
                      bm.child_quick_button_reply(self.bot, "child_about"))
        help_reply = bm.child_quick_button_reply(self.bot, "child_help")
        self.assertIn("/start", help_reply)
        fb_reply = bm.child_quick_button_reply(self.bot, "child_feedback")
        self.assertIn("/feedback", fb_reply)
        self.assertIsNone(
            bm.child_quick_button_reply(self.bot, "child_nope"))

    # -- (e) Activity feed -------------------------------------------
    def test_activity_feed_caps_at_20_newest_first(self):
        for i in range(25):
            bm.record_activity(self.store, "Test Bot", f"event {i}")
        entries = self.store.data["activity"]
        self.assertEqual(len(entries), 20)
        self.assertEqual(entries[0]["text"], "event 24")
        self.assertEqual(entries[-1]["text"], "event 5")
        self.assertEqual(entries[0]["bot"], "Test Bot")
        self.assertRegex(entries[0]["time"],
                         r"^\d{2} \w{3} \d{4}, \d{2}:\d{2} [AP]M IST$")

    def test_activity_feed_text_empty_and_lines(self):
        self.assertIn("koi activity nahi",
                      bm.activity_feed_text(self.store))
        bm.record_activity(self.store, "Test Bot", "Naya user: Rahul (555)")
        text = bm.activity_feed_text(self.store)
        self.assertIn("Activity", text)
        self.assertIn("Test Bot: Naya user: Rahul (555)", text)

    def test_old_store_backfills_activity(self):
        store, path = _make_store()
        _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data.pop("activity", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertEqual(bm.Store(path).data["activity"], [])
        # A damaged value is reset, never trusted.
        data["activity"] = "kabhi"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.assertEqual(bm.Store(path).data["activity"], [])

    def test_export_import_roundtrip_activity(self):
        bm.record_activity(self.store, "Test Bot", "event pehla")
        bm.record_activity(self.store, "Test Bot", "event doosra")
        raw = bm.export_data_bytes(self.store)
        exported = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(exported["activity"]), 2)
        self.assertEqual(exported["activity"][0]["text"], "event doosra")
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        self.assertEqual(len(store2.data["activity"]), 2)
        self.assertEqual(store2.data["activity"][0]["text"],
                         "event doosra")


class TestV1118FeedbackActivity(unittest.IsolatedAsyncioTestCase):
    """v1.1.18: /feedback also lands in the activity feed."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_feedback_records_activity(self):
        client = _FakeMasterClient()
        sent = await bm.maybe_send_feedback(
            client, self.store, self.bot, 555, "Rahul", "Bot badhiya hai")
        self.assertTrue(sent)
        entries = self.store.data["activity"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["bot"], "Test Bot")
        self.assertIn("Feedback: Rahul (555)", entries[0]["text"])
        # Even when the DM fails, the event is still recorded.
        client2 = _FakeMasterClient(fail_uids={111})
        sent2 = await bm.maybe_send_feedback(
            client2, self.store, self.bot, 777, "Neha", "hello")
        self.assertFalse(sent2)
        self.assertEqual(len(self.store.data["activity"]), 2)
        self.assertIn("Feedback: Neha (777)",
                      self.store.data["activity"][0]["text"])


class TestV1118ActivityPanelFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.18: Owner Panel -> Activity screen (read-only, Back only)."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_panel_activity_flow(self):
        bm.record_activity(self.store, "Test Bot",
                           "Naya user: Rahul (555)")
        bm.record_activity(self.store, "Second Bot", "Broadcast: 3 users ko bheja")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_activity")
            text = q.message.edited[-1][0]
            self.assertIn("Activity", text)
            self.assertIn("Test Bot: Naya user: Rahul (555)", text)
            self.assertIn("Second Bot: Broadcast: 3 users ko bheja", text)
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertEqual(cbs, ["back"])  # read-only: Back only

    async def test_panel_activity_empty(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_activity")
            self.assertIn("koi activity nahi", q.message.edited[-1][0])

    async def test_panel_activity_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_activity")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(any("sirf owner" in (t or "")
                                for t, _ in q.answered))

    async def test_panel_kb_has_activity_button(self):
        panel_cbs = [b.callback_data for row in bm.panel_kb().inline_keyboard
                     for b in row]
        self.assertIn("panel_activity", panel_cbs)


class TestV1119(unittest.TestCase):
    """v1.1.19: Poll Bot template, last-message timestamp, first-DM
    greeting, AI only-when-mentioned in groups, clear user list."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Poll Bot template --------------------------------------
    def test_poll_template_in_picker_and_builds(self):
        self.assertIn("poll", bm.TEMPLATES)
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertIn("🗳️", bm.TEMPLATES["poll"]["label"])
        ok = bm.apply_template(self.bot, "poll")
        self.assertTrue(ok)
        self.assertFalse(self.bot["ai_chat"])
        self.assertIn("poll bot", self.bot["welcome"])
        self.assertEqual(set(self.bot["keywords"]),
                         {"poll", "vote", "chunav"})
        self.assertIn("/poll", self.bot["commands"])
        # The picker lists it (14th template).
        tpl_cbs = [b.callback_data for row in bm.newbot_kb().inline_keyboard
                   for b in row]
        self.assertIn("tpl:poll", tpl_cbs)

    def test_poll_keywords_and_command(self):
        bm.apply_template(self.bot, "poll")
        for word in ("poll", "vote", "chunav"):
            routed = bm.route_child_message(self.bot, word, 555)
            self.assertFalse(routed["ai"])
            self.assertIn("/poll", routed["text"])
        routed = bm.route_child_message(self.bot, "/poll", 555)
        self.assertFalse(routed["ai"])
        self.assertIn("Chai ya Coffee", routed["text"])

    # -- (b) Last-message timestamp ----------------------------------
    def test_last_msg_stamped_on_counted_message(self):
        now = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)
        self.assertIsNone(self.bot.get("last_msg_at"))
        self.assertEqual(bm.last_msg_text(self.bot), "—")
        bm.record_bot_message(self.bot, "hi", now=now)
        # 10:30 UTC = 16:00 IST.
        self.assertEqual(self.bot["last_msg_at"],
                         "2026-12-09T16:00:00+05:30")
        self.assertEqual(bm.last_msg_text(self.bot), "16:00, 09 Dec")
        # A second message moves the stamp.
        later = datetime(2026, 12, 9, 11, 5, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hello", now=later)
        self.assertEqual(bm.last_msg_text(self.bot), "16:35, 09 Dec")

    def test_last_msg_text_damaged_value(self):
        self.bot["last_msg_at"] = "not-a-date"
        self.assertEqual(bm.last_msg_text(self.bot), "—")
        self.bot["last_msg_at"] = 12345
        self.assertEqual(bm.last_msg_text(self.bot), "—")

    def test_stats_text_shows_last_msg_line(self):
        now = datetime.now(bm.IST)
        bm.record_bot_message(self.bot, "hi", now=now)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Aakhri message: "
                      + now.strftime("%H:%M, %d %b"), text)
        # A fresh bot shows "—".
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Aakhri message: —",
                      bm.bot_detail_stats_text(fresh))

    def test_stats_export_includes_last_msg(self):
        now = datetime.now(bm.IST)
        bm.record_bot_message(self.bot, "hi", now=now)
        body = bm.build_stats_export_text(self.bot)
        self.assertIn("Aakhri message: "
                      + now.strftime("%H:%M, %d %b"), body)
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Aakhri message: —",
                      bm.build_stats_export_text(fresh))

    def test_old_bot_backfilled_last_msg_at(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("last_msg_at", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertIsNone(got["last_msg_at"])
        # A damaged value is reset, never trusted.
        b["last_msg_at"] = "kal"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertIsNone(got["last_msg_at"])

    def test_export_import_roundtrips_v1119_fields(self):
        self.bot["first_greeting"] = False
        self.bot["ai_mention_only"] = True
        now = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=now)
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertFalse(got["first_greeting"])
        self.assertTrue(got["ai_mention_only"])
        self.assertEqual(got["last_msg_at"],
                         "2026-12-09T16:00:00+05:30")

    # -- (c) First-DM greeting helpers -------------------------------
    def test_first_greeting_defaults_on(self):
        self.assertTrue(bm.is_first_greeting_enabled(self.bot))
        self.bot.pop("first_greeting", None)
        self.assertTrue(bm.is_first_greeting_enabled(self.bot))

    def test_first_greeting_toggle(self):
        bm.set_first_greeting(self.store, self.bot, False)
        self.assertFalse(bm.is_first_greeting_enabled(self.bot))
        self.assertFalse(
            self.store.get_bot(self.bot["id"])["first_greeting"])
        bm.set_first_greeting(self.store, self.bot, True)
        self.assertTrue(bm.is_first_greeting_enabled(self.bot))

    def test_first_greeting_text_uses_welcome_and_hint(self):
        text = bm.first_greeting_text(self.bot)
        self.assertIn("Namaste! Main Test Bot hoon", text)
        self.assertIn("/help se commands dekho", text)
        # Welcome OFF → the built-in default, same as /start.
        bm.set_welcome_enabled(self.store, self.bot, False)
        self.bot["welcome"] = "CUSTOM WELCOME"
        text = bm.first_greeting_text(self.bot)
        self.assertIn("Namaste! Main Test Bot hoon", text)
        self.assertNotIn("CUSTOM WELCOME", text)

    # -- (d) AI only when mentioned in groups ------------------------
    def test_mention_only_defaults_off(self):
        self.assertFalse(bm.is_ai_mention_only(self.bot))
        self.bot.pop("ai_mention_only", None)
        self.assertFalse(bm.is_ai_mention_only(self.bot))

    def test_mention_only_toggle(self):
        bm.set_ai_mention_only(self.store, self.bot, True)
        self.assertTrue(bm.is_ai_mention_only(self.bot))
        self.assertTrue(
            self.store.get_bot(self.bot["id"])["ai_mention_only"])
        bm.set_ai_mention_only(self.store, self.bot, False)
        self.assertFalse(bm.is_ai_mention_only(self.bot))

    def test_mention_only_ignores_plain_group_chat(self):
        self.bot["ai_chat"] = True
        bm.set_ai_mention_only(self.store, self.bot, True)
        routed = bm.route_child_message(self.bot, "hello there", 555,
                                        is_group=True)
        self.assertFalse(routed["ai"])
        self.assertIsNone(routed["text"])

    def test_mention_only_answers_on_mention(self):
        self.bot["ai_chat"] = True
        bm.set_ai_mention_only(self.store, self.bot, True)
        routed = bm.route_child_message(self.bot, "@testbot hello", 555,
                                        is_group=True)
        self.assertTrue(routed["ai"])
        # Case-insensitive mention, and a mention mid-sentence.
        routed = bm.route_child_message(self.bot, "hi @TestBot, batao",
                                        555, is_group=True)
        self.assertTrue(routed["ai"])
        # A different bot's mention does not count.
        routed = bm.route_child_message(self.bot, "@otherbot hello", 555,
                                        is_group=True)
        self.assertFalse(routed["ai"])
        self.assertIsNone(routed["text"])

    def test_mention_only_answers_on_reply_to_bot(self):
        self.bot["ai_chat"] = True
        bm.set_ai_mention_only(self.store, self.bot, True)
        routed = bm.route_child_message(self.bot, "aur batao", 555,
                                        is_group=True,
                                        is_reply_to_bot=True)
        self.assertTrue(routed["ai"])

    def test_mention_only_dm_unaffected(self):
        self.bot["ai_chat"] = True
        bm.set_ai_mention_only(self.store, self.bot, True)
        routed = bm.route_child_message(self.bot, "hello", 555,
                                        is_group=False)
        self.assertTrue(routed["ai"])

    def test_mention_only_ai_in_groups_off_still_wins(self):
        self.bot["ai_chat"] = True
        bm.set_ai_mention_only(self.store, self.bot, True)
        bm.set_ai_in_groups(self.store, self.bot, False)
        routed = bm.route_child_message(self.bot, "@testbot hello", 555,
                                        is_group=True)
        self.assertFalse(routed["ai"])
        self.assertIsNone(routed["text"])

    def test_mention_only_keywords_and_commands_still_work_in_group(self):
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        bm.set_ai_mention_only(self.store, self.bot, True)
        routed = bm.route_child_message(self.bot, "hi", 555,
                                        is_group=True)
        self.assertEqual(routed["text"], "Hiee! 🙂")
        routed = bm.route_child_message(self.bot, "/help", 555,
                                        is_group=True)
        self.assertFalse(routed["ai"])
        self.assertIsNotNone(routed["text"])

    # -- (e) Clear user list -----------------------------------------
    def test_clear_bot_users(self):
        for uid in (555, 777, 999):
            bm.record_bot_user(self.bot, uid, f"User{uid}")
            bm.record_user_msg(self.bot, uid)
        bm.record_bot_message(self.bot, "hi")
        bm.record_bot_message(self.bot, "/start")
        bm.record_daily_new_user(self.bot)
        n = bm.clear_bot_users(self.store, self.bot)
        self.assertEqual(n, 3)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["users"], [])
        self.assertEqual(got["user_msgs"], {})
        self.assertEqual(got["daily_new_users"]["count"], 0)
        self.assertEqual(got["daily_new_users"]["date"],
                         bm.today_ist_str())
        # Stats untouched.
        self.assertEqual(got["msg_count"], 2)
        self.assertEqual(got["cmd_count"], 1)

    def test_clear_bot_users_empty(self):
        n = bm.clear_bot_users(self.store, self.bot)
        self.assertEqual(n, 0)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["users"], [])
        self.assertEqual(got["daily_new_users"]["count"], 0)

    def test_manage_keyboard_has_v1119_buttons(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"aimention:{self.bot['id']}", cbs)
        self.assertIn(f"firstgreet:{self.bot['id']}", cbs)
        self.assertTrue(any("AI sirf mention pe: OFF" in t
                            for t in labels))
        self.assertTrue(any("First greeting: ON" in t for t in labels))
        # Users screen has the clear-all button.
        ucbs = [b.callback_data
                for row in bm.bot_users_kb(self.bot).inline_keyboard
                for b in row]
        self.assertIn(f"bclearusers:{self.bot['id']}", ucbs)


class TestV1119ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: the
    first-DM greeting fires exactly once (as ONE extra message
    before the normal reply), in DMs only; mention-only AI replies
    in groups only on @mention or reply-to-bot."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _handlers(self):
        app = Client("t-child-v1119", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        found = {}
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                found[hh.callback.__name__] = hh.callback
        self.assertIn("_route", found)
        return found

    class _FakeChildUser:
        def __init__(self, uid, name, username=None):
            self.id = uid
            self.first_name = name
            self.username = username
            self.is_bot = False

    class _FakeChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeChildMsg:
        def __init__(self, uid, name, text, ctype=None, reply_to=None):
            self.from_user = TestV1119ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = reply_to
            self.replied = []
            if ctype is not None:
                self.chat = TestV1119ChildRoute._FakeChat(ctype)

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    class _FakeReplyMsg:
        """A message being replied to — the bot's own message."""
        def __init__(self, username):
            self.from_user = TestV1119ChildRoute._FakeChildUser(
                0, "Test Bot", username)
            self.text = "bot ka reply"

    # -- (c) First-DM greeting ---------------------------------------
    async def test_first_dm_gets_greeting_then_normal_reply(self):
        h = await self._handlers()
        route = h["_route"]
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await route(None, msg)
        # Exactly ONE extra message (the greeting) before the normal
        # keyword reply — the chosen behaviour for v1.1.19.
        self.assertEqual(len(msg.replied), 2)
        self.assertIn("Namaste! Main Test Bot hoon", msg.replied[0])
        self.assertIn("/help se commands dekho", msg.replied[0])
        self.assertEqual(msg.replied[1], "Hiee! 🙂")

    async def test_first_greeting_only_once(self):
        h = await self._handlers()
        route = h["_route"]
        await route(None, self._FakeChildMsg(555, "Rahul", "hi there"))
        msg2 = self._FakeChildMsg(555, "Rahul", "hi again")
        await route(None, msg2)
        self.assertEqual(msg2.replied, ["Hiee! 🙂"])

    async def test_first_greeting_skips_group(self):
        h = await self._handlers()
        route = h["_route"]
        msg = self._FakeChildMsg(555, "Rahul", "hi there", ctype="group")
        await route(None, msg)
        self.assertEqual(msg.replied, ["Hiee! 🙂"])

    async def test_first_greeting_skips_owner(self):
        h = await self._handlers()
        route = h["_route"]
        msg = self._FakeChildMsg(111, "Owner", "hi there")
        await route(None, msg)
        self.assertEqual(msg.replied, ["Hiee! 🙂"])

    async def test_first_greeting_off_skips(self):
        bm.set_first_greeting(self.store, self.bot, False)
        h = await self._handlers()
        route = h["_route"]
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await route(None, msg)
        self.assertEqual(msg.replied, ["Hiee! 🙂"])

    async def test_first_greeting_skips_during_quiet_hours(self):
        old = bm.is_quiet_hours_active
        bm.is_quiet_hours_active = lambda bot, now=None: True
        try:
            h = await self._handlers()
            route = h["_route"]
            # A command still routes during quiet hours — but the
            # greeting must not fire.
            msg = self._FakeChildMsg(555, "Rahul", "/start")
            await route(None, msg)
        finally:
            bm.is_quiet_hours_active = old
        self.assertEqual(len(msg.replied), 1)
        self.assertNotIn("/help se commands dekho", msg.replied[0])

    # -- (d) Mention-only via the real handler -----------------------
    async def test_mention_only_group_plain_text_gets_no_reply(self):
        bm.set_ai_mention_only(self.store, self.bot, True)
        h = await self._handlers()
        route = h["_route"]
        msg = self._FakeChildMsg(555, "Rahul", "hello dost",
                                 ctype="group")
        await route(None, msg)
        self.assertEqual(msg.replied, [])

    async def test_mention_only_group_mention_routes_to_ai(self):
        bm.set_ai_mention_only(self.store, self.bot, True)
        h = await self._handlers()
        route = h["_route"]
        # No AI key on the bot → the polite "not available" reply,
        # which still proves the message ROUTED to AI.
        msg = self._FakeChildMsg(555, "Rahul", "@testbot hello dost",
                                 ctype="group")
        await route(None, msg)
        self.assertEqual(msg.replied, ["AI abhi available nahi hai 🙂"])

    async def test_mention_only_group_reply_to_bot_routes_to_ai(self):
        bm.set_ai_mention_only(self.store, self.bot, True)
        h = await self._handlers()
        route = h["_route"]
        reply_to = self._FakeReplyMsg("testbot")
        msg = self._FakeChildMsg(555, "Rahul", "aur batao",
                                 ctype="group", reply_to=reply_to)
        await route(None, msg)
        self.assertEqual(msg.replied, ["AI abhi available nahi hai 🙂"])

    async def test_mention_only_group_reply_to_other_user_ignored(self):
        bm.set_ai_mention_only(self.store, self.bot, True)
        h = await self._handlers()
        route = h["_route"]
        reply_to = self._FakeReplyMsg("someotherbot")
        msg = self._FakeChildMsg(555, "Rahul", "aur batao",
                                 ctype="group", reply_to=reply_to)
        await route(None, msg)
        self.assertEqual(msg.replied, [])


class TestV1119Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots → AI-mention toggle, first-greeting toggle, clear
    users flow, driven through the master harness."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)

    async def test_mention_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"aimention:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("AI sirf mention pe: ON", text)
            self.assertTrue(bm.is_ai_mention_only(
                self.store.get_bot(self.bot["id"])))
            q = await h.callback(f"aimention:{self.bot['id']}")
            self.assertIn("AI sirf mention pe: OFF",
                          q.message.edited[-1][0])

    async def test_first_greeting_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"firstgreet:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("First greeting: OFF", text)
            self.assertFalse(bm.is_first_greeting_enabled(
                self.store.get_bot(self.bot["id"])))
            q = await h.callback(f"firstgreet:{self.bot['id']}")
            self.assertIn("First greeting: ON",
                          q.message.edited[-1][0])

    async def test_clear_users_flow(self):
        for uid in (555, 777):
            bm.record_bot_user(self.bot, uid, f"User{uid}")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"busers:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"bclearusers:{self.bot['id']}", cbs)
            q = await h.callback(f"bclearusers:{self.bot['id']}")
            text, kb = q.message.edited[-1]
            self.assertIn("Saare users saaf kar dun?", text)
            self.assertIn("2 users", text)
            cbs = _kb_callbacks(kb)
            self.assertIn(f"bclearusers_yes:{self.bot['id']}", cbs)
            q = await h.callback(f"bclearusers_yes:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("2 users saaf kar diye", text)
            self.assertIn("Total users: 0", text)
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["users"], [])
            self.assertEqual(got["daily_new_users"]["count"], 0)

    async def test_clear_users_flow_non_owner_blocked(self):
        for uid in (555,):
            bm.record_bot_user(self.bot, uid, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=999) as h:
            await h.callback(f"bclearusers_yes:{self.bot['id']}")
            got = self.store.get_bot(self.bot["id"])
            # Non-owner cannot clear — the list is untouched.
            self.assertEqual(len(got["users"]), 1)


# --------------------------------------------------------------------------
# v1.1.20
# --------------------------------------------------------------------------

class TestV1120(unittest.TestCase):
    """v1.1.20: Stats last-7-days history, keyword hit counts,
    per-bot welcome buttons, per-bot group anti-flood, per-bot AI
    key masked status."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Last-7-days message history ------------------------------
    def test_msg_history_counts_per_day_newest_first(self):
        d1 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        d2 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hello", now=d2)
        # 10:00 UTC = 15:30 IST, so both land on their UTC dates.
        self.assertEqual(self.bot["msg_history"],
                         {"2026-12-08": 2, "2026-12-09": 1})
        self.assertEqual(bm.msg_history_lines(self.bot),
                         [("2026-12-09", 1), ("2026-12-08", 2)])

    def test_msg_history_caps_at_seven_dates(self):
        base = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        for i in range(9):
            bm.record_bot_message(
                self.bot, "hi", now=base + timedelta(days=i))
        self.assertEqual(len(self.bot["msg_history"]), 7)
        # The two oldest dates (Dec 1–2) are dropped.
        self.assertNotIn("2026-12-01", self.bot["msg_history"])
        self.assertNotIn("2026-12-02", self.bot["msg_history"])
        self.assertEqual(self.bot["msg_history"]["2026-12-09"], 1)

    def test_msg_history_never_invented_for_old_bot(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("msg_history", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["msg_history"], {})
        # A damaged history is reset, never trusted.
        b["msg_history"] = {"not-a-date": 5, "2026-12-09": "three"}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["msg_history"], {})

    def test_stats_text_shows_7_day_history(self):
        d1 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        d2 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hello", now=d2)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Pichle 7 din:", text)
        self.assertIn("2026-12-09: 1 msgs", text)
        self.assertIn("2026-12-08: 2 msgs", text)
        # Newest first.
        self.assertLess(text.index("2026-12-09"),
                        text.index("2026-12-08"))
        # A fresh bot shows no history block at all.
        fresh = _make_bot(self.store, owner=222)
        self.assertNotIn("Pichle 7 din:",
                         bm.bot_detail_stats_text(fresh))

    def test_export_import_roundtrips_msg_history(self):
        d1 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hi", now=d1)
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_history"], {"2026-12-08": 2})

    # -- (b) Keyword hit counts ---------------------------------------
    def test_keyword_hit_increments_on_route(self):
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.assertEqual(bm.keyword_hit_count(self.bot, "hi"), 0)
        bm.route_child_message(self.bot, "hi there", 555)
        bm.route_child_message(self.bot, "HI!", 555)
        self.assertEqual(self.bot["keyword_hits"], {"hi": 2})
        self.assertEqual(bm.keyword_hit_count(self.bot, "hi"), 2)

    def test_keyword_hit_uses_stored_key_case(self):
        self.bot["keywords"] = {"Hi": "Hiee! 🙂"}
        bm.route_child_message(self.bot, "HI there", 555)
        self.assertEqual(self.bot["keyword_hits"], {"Hi": 1})

    def test_keyword_hit_not_counted_for_non_match(self):
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        bm.route_child_message(self.bot, "hello dost", 555)
        self.assertEqual(self.bot.get("keyword_hits", {}), {})

    def test_delete_keyword_deletes_hits(self):
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        bm.route_child_message(self.bot, "price kya hai", 555)
        bm.route_child_message(self.bot, "price?", 555)
        self.assertEqual(self.bot["keyword_hits"], {"price": 2})
        self.assertTrue(bm.delete_bot_keyword(self.store, self.bot,
                                              "PRICE"))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keywords"], {})
        self.assertEqual(got["keyword_hits"], {})

    def test_agent_delete_keyword_deletes_hits(self):
        self.bot["keywords"] = {"price": "Plans dekho"}
        bm.record_keyword_hit(self.bot, "price")
        bm.apply_agent_action(self.store, self.bot["id"],
                              {"action": "delete_keyword",
                               "word": "price"})
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keywords"], {})
        self.assertEqual(got.get("keyword_hits", {}), {})

    def test_export_import_roundtrips_keyword_hits(self):
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        bm.route_child_message(self.bot, "hi", 555)
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keyword_hits"], {"hi": 1})

    # -- (c) Per-bot welcome buttons ----------------------------------
    def test_add_welcome_button_validation(self):
        ok, info = bm.add_welcome_button(
            self.store, self.bot, "Channel",
            "https://t.me/xyz")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["welcome_buttons"],
                         [{"text": "Channel", "url": "https://t.me/xyz"}])
        # Bad URL scheme.
        ok, info = bm.add_welcome_button(
            self.store, self.bot, "Site", "ftp://example.com")
        self.assertFalse(ok)
        self.assertIn("http", info)
        # Text too long / empty.
        ok, _ = bm.add_welcome_button(
            self.store, self.bot, "x" * 31, "https://t.me/xyz")
        self.assertFalse(ok)
        ok, _ = bm.add_welcome_button(
            self.store, self.bot, "  ", "https://t.me/xyz")
        self.assertFalse(ok)
        # URL too long.
        ok, _ = bm.add_welcome_button(
            self.store, self.bot, "Site",
            "https://example.com/" + "x" * 200)
        self.assertFalse(ok)

    def test_add_welcome_button_max_two(self):
        for label in ("One", "Two"):
            ok, info = bm.add_welcome_button(
                self.store, self.bot, label, "https://t.me/xyz")
            self.assertTrue(ok, info)
        ok, info = bm.add_welcome_button(
            self.store, self.bot, "Three", "https://t.me/xyz")
        self.assertFalse(ok)
        self.assertIn("Max 2", info)
        self.assertEqual(len(self.bot["welcome_buttons"]), 2)

    def test_delete_welcome_button(self):
        for label in ("One", "Two"):
            bm.add_welcome_button(self.store, self.bot, label,
                                  "https://t.me/xyz")
        self.assertTrue(bm.delete_welcome_button(
            self.store, self.bot, 0))
        self.assertEqual(self.bot["welcome_buttons"],
                         [{"text": "Two", "url": "https://t.me/xyz"}])
        self.assertFalse(bm.delete_welcome_button(
            self.store, self.bot, 5))
        self.assertFalse(bm.delete_welcome_button(
            self.store, self.bot, -1))

    def test_welcome_buttons_backfill_and_roundtrip(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("welcome_buttons", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["welcome_buttons"], [])
        # A damaged entry is dropped, a valid one survives.
        b["welcome_buttons"] = [
            {"text": "OK", "url": "https://t.me/xyz"},
            {"text": "", "url": "https://t.me/bad"},
            {"text": "Bad", "url": "ftp://example.com"},
            "not-a-dict",
        ]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["welcome_buttons"],
                         [{"text": "OK", "url": "https://t.me/xyz"}])
        # Round-trip through export/import.
        bm.add_welcome_button(store, got, "Second",
                              "https://example.com")
        raw = bm.export_data_bytes(store)
        ok, info = bm.import_data_bytes(store, raw)
        self.assertTrue(ok, info)
        got = store.get_bot(bot["id"])
        self.assertEqual(got["welcome_buttons"], [
            {"text": "OK", "url": "https://t.me/xyz"},
            {"text": "Second", "url": "https://example.com"},
        ])

    def test_child_start_markup_welcome_buttons_below_quick(self):
        kb = bm.child_start_markup(
            None, welcome_buttons=[
                {"text": "Channel", "url": "https://t.me/xyz"}])
        rows = kb.inline_keyboard
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [b.callback_data for b in rows[0]],
            ["child_about", "child_help", "child_feedback"])
        self.assertEqual(rows[1][0].url, "https://t.me/xyz")
        self.assertEqual(rows[1][0].text, "Channel")
        # Stored URL buttons stay above the quick row, welcome
        # buttons stay below it.
        kb2 = bm.child_start_markup(
            [[{"text": "Site", "url": "https://example.com"}]],
            welcome_buttons=[{"text": "Channel",
                              "url": "https://t.me/xyz"}])
        rows = kb2.inline_keyboard
        self.assertEqual(rows[0][0].url, "https://example.com")
        self.assertEqual(
            [b.callback_data for b in rows[1]],
            ["child_about", "child_help", "child_feedback"])
        self.assertEqual(rows[2][0].url, "https://t.me/xyz")
        # No welcome buttons = exactly as before (2 rows max with a
        # stored button, 1 row without).
        self.assertEqual(
            len(bm.child_start_markup(None).inline_keyboard), 1)
        self.assertIsNone(bm.welcome_buttons_markup(self.bot))

    # -- (d) Per-bot group anti-flood ---------------------------------
    def test_group_flood_defaults_off(self):
        self.assertEqual(bm.group_flood_label(self.bot), "Off")
        self.assertTrue(bm.group_flood_allowed(self.bot, 555))
        self.bot.pop("group_flood", None)
        self.assertEqual(bm.group_flood_label(self.bot), "Off")

    def test_group_flood_set_and_label(self):
        ok, info = bm.set_bot_group_flood(self.store, self.bot, "5")
        self.assertTrue(ok, info)
        self.assertEqual(bm.group_flood_label(self.bot), "5 / min")
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["group_flood"], "5")
        ok, _ = bm.set_bot_group_flood(self.store, self.bot, "7")
        self.assertFalse(ok)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["group_flood"], "5")

    def test_group_flood_allowed_window(self):
        bm.set_bot_group_flood(self.store, self.bot, "5")
        base = time.time()
        for _ in range(5):
            self.assertTrue(
                bm.group_flood_allowed(self.bot, 555, now=base))
        # The 6th message inside 60s is blocked.
        self.assertFalse(
            bm.group_flood_allowed(self.bot, 555, now=base + 10))
        # After the window rolls past, it is allowed again.
        self.assertTrue(
            bm.group_flood_allowed(self.bot, 555, now=base + 61))
        # A different user is not affected by the first user's flood.
        for _ in range(5):
            self.assertTrue(
                bm.group_flood_allowed(self.bot, 777, now=base + 61))

    def test_group_flood_applies_only_to_keyword_and_ai(self):
        self.bot["ai_chat"] = False
        self.bot["keywords"] = {}
        self.assertFalse(bm.group_flood_applies(self.bot, "hello"))
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.assertTrue(bm.group_flood_applies(self.bot, "hi there"))
        self.assertFalse(bm.group_flood_applies(self.bot, "hello"))
        # AI chat on = any non-command group message applies.
        self.bot["keywords"] = {}
        self.bot["ai_chat"] = True
        self.assertTrue(bm.group_flood_applies(self.bot, "kuch bhi"))
        # AI in groups OFF = no AI-chat message to flood-limit.
        bm.set_ai_in_groups(self.store, self.bot, False)
        self.assertFalse(bm.group_flood_applies(self.bot, "kuch bhi"))

    def test_group_flood_backfill_and_roundtrip(self):
        store, path = _make_store()
        bot = _make_bot(store)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][bot["id"]]
        b.pop("group_flood", None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["group_flood"], "off")
        # A damaged value reads as Off.
        b["group_flood"] = "99"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(path).get_bot(bot["id"])
        self.assertEqual(got["group_flood"], "off")
        # Round-trip through export/import.
        bm.set_bot_group_flood(store, got, "10")
        raw = bm.export_data_bytes(store)
        ok, info = bm.import_data_bytes(store, raw)
        self.assertTrue(ok, info)
        self.assertEqual(store.get_bot(bot["id"])["group_flood"], "10")

    # -- (e) Per-bot AI key masked status -----------------------------
    def test_ai_key_masked_unset(self):
        self.assertEqual(
            bm.bot_ai_key_masked(self.bot),
            "❌ Key set nahi hai — AI chat band rahega, key add karo")

    def test_ai_key_masked_set_shows_last4_only(self):
        key = "sk-or-abcdef1234567890"
        ok, _ = bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                                  key)
        self.assertTrue(ok)
        masked = bm.bot_ai_key_masked(self.bot)
        self.assertEqual(masked, "✅ Key set hai (…7890)")
        self.assertNotIn(key, masked)
        self.assertNotIn("abcdef", masked)
        self.assertNotIn("sk-or-", masked)

    def test_ai_key_masked_wrong_format_reads_unset(self):
        # A stored key with the wrong format is unusable, so it
        # reads as not set — same as bot_ai_key_status.
        self.bot.setdefault("ai_keys", {})["openrouter"] = "badkey"
        self.assertEqual(
            bm.bot_ai_key_masked(self.bot),
            "❌ Key set nahi hai — AI chat band rahega, key add karo")

    def test_manage_keyboard_has_flood_button(self):
        kb = bm.manage_kb(self.bot)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn(f"flood:{self.bot['id']}", cbs)
        self.assertTrue(any("Group Flood: Off" in t for t in labels))
        bm.set_bot_group_flood(self.store, self.bot, "10")
        kb = bm.manage_kb(self.bot)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Group Flood: 10 / min" in t
                            for t in labels))


class TestV1120ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route/_welcome handlers:
    group anti-flood blocks the 6th chat message (never counted),
    commands still work, DMs are never limited; welcome buttons
    ride on private /start and on the group welcome."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client
        bm._GROUP_FLOOD.clear()

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _handlers(self):
        app = Client("t-child-v1120", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        found = {}
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                found[hh.callback.__name__] = hh.callback
        self.assertIn("_route", found)
        self.assertIn("_welcome", found)
        return found

    class _FakeChildUser:
        def __init__(self, uid, name, username=None):
            self.id = uid
            self.first_name = name
            self.username = username
            self.is_bot = False

    class _FakeChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeChildMsg:
        def __init__(self, uid, name, text, ctype=None, reply_to=None,
                     members=None):
            self.from_user = TestV1120ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = reply_to
            self.new_chat_members = members
            self.replied = []  # [(text, reply_markup)]
            if ctype is not None:
                self.chat = TestV1120ChildRoute._FakeChat(ctype)

        async def reply_text(self, text, reply_markup=None, **_kw):
            self.replied.append((text, reply_markup))

    # -- (d) Group anti-flood via the real handler -------------------
    async def test_group_flood_blocks_6th_message_not_counted(self):
        bm.set_bot_group_flood(self.store, self.bot, "5")
        h = await self._handlers()
        route = h["_route"]
        for i in range(5):
            msg = self._FakeChildMsg(555, "Rahul", "hi there",
                                     ctype="group")
            await route(None, msg)
            self.assertEqual([t for t, _ in msg.replied], ["Hiee! 🙂"])
        # The 6th chat message inside 60s: no reply at all.
        msg = self._FakeChildMsg(555, "Rahul", "hi again",
                                 ctype="group")
        await route(None, msg)
        self.assertEqual(msg.replied, [])
        # Never counted: 5 messages, not 6.
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 5)
        self.assertEqual(got["keyword_hits"], {"hi": 5})

    async def test_group_flood_commands_still_work(self):
        bm.set_bot_group_flood(self.store, self.bot, "5")
        h = await self._handlers()
        route = h["_route"]
        for _ in range(5):
            await route(None, self._FakeChildMsg(555, "Rahul", "hi",
                                                 ctype="group"))
        msg = self._FakeChildMsg(555, "Rahul", "/help", ctype="group")
        await route(None, msg)
        self.assertEqual(len(msg.replied), 1)
        self.assertIn("/start", msg.replied[0][0])
        # A command is counted (it is not a flood-limited message).
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 6)

    async def test_group_flood_dm_unaffected(self):
        bm.set_bot_group_flood(self.store, self.bot, "5")
        h = await self._handlers()
        route = h["_route"]
        # Warm-up DM first (triggers the first-DM greeting once).
        await route(None, self._FakeChildMsg(555, "Rahul", "hi there"))
        for _ in range(6):
            msg = self._FakeChildMsg(555, "Rahul", "hi there")
            await route(None, msg)
            self.assertEqual([t for t, _ in msg.replied], ["Hiee! 🙂"])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 7)

    async def test_group_flood_off_allows_everything(self):
        h = await self._handlers()
        route = h["_route"]
        for _ in range(7):
            msg = self._FakeChildMsg(555, "Rahul", "hi there",
                                     ctype="group")
            await route(None, msg)
            self.assertEqual([t for t, _ in msg.replied], ["Hiee! 🙂"])

    async def test_group_flood_other_user_unaffected(self):
        bm.set_bot_group_flood(self.store, self.bot, "5")
        h = await self._handlers()
        route = h["_route"]
        for _ in range(5):
            await route(None, self._FakeChildMsg(555, "Rahul", "hi",
                                                 ctype="group"))
        msg = self._FakeChildMsg(777, "Priya", "hi", ctype="group")
        await route(None, msg)
        self.assertEqual([t for t, _ in msg.replied], ["Hiee! 🙂"])

    # -- (c) Welcome buttons via the real handlers -------------------
    async def test_private_start_shows_welcome_buttons_below_quick(self):
        bm.add_welcome_button(self.store, self.bot, "Channel",
                              "https://t.me/xyz")
        h = await self._handlers()
        route = h["_route"]
        msg = self._FakeChildMsg(555, "Rahul", "/start")
        await route(None, msg)
        # First-DM greeting first, then the /start reply with markup.
        self.assertEqual(len(msg.replied), 2)
        text, markup = msg.replied[1]
        self.assertIn("Namaste! Main Test Bot hoon", text)
        rows = markup.inline_keyboard
        self.assertEqual(
            [b.callback_data for b in rows[0]],
            ["child_about", "child_help", "child_feedback"])
        self.assertEqual(rows[1][0].url, "https://t.me/xyz")
        self.assertEqual(rows[1][0].text, "Channel")

    async def test_group_welcome_carries_buttons(self):
        bm.add_welcome_button(self.store, self.bot, "Channel",
                              "https://t.me/xyz")
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        h = await self._handlers()
        welcome = h["_welcome"]
        member = self._FakeChildUser(555, "Rahul")
        msg = self._FakeChildMsg(0, "Bot", "", ctype="group",
                                 members=[member])
        await welcome(None, msg)
        self.assertEqual(len(msg.replied), 1)
        text, markup = msg.replied[0]
        self.assertIn("Welcome Rahul", text)
        self.assertEqual(markup.inline_keyboard[0][0].url,
                         "https://t.me/xyz")

    async def test_group_welcome_no_buttons_when_none(self):
        bm.set_group_welcome_enabled(self.store, self.bot, True)
        h = await self._handlers()
        welcome = h["_welcome"]
        member = self._FakeChildUser(555, "Rahul")
        msg = self._FakeChildMsg(0, "Bot", "", ctype="group",
                                 members=[member])
        await welcome(None, msg)
        self.assertEqual(len(msg.replied), 1)
        text, markup = msg.replied[0]
        self.assertIn("Welcome Rahul", text)
        self.assertIsNone(markup)


class TestV1120Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots → Group Flood picker, Welcome button add/delete,
    AI Key masked screen, Keywords ×N — driven through the master
    harness."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)

    async def test_flood_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"flood:{self.bot['id']}")
            text, kb = q.message.edited[-1]
            self.assertIn("Group Flood", text)
            self.assertIn("Abhi ki limit: Off", text)
            cbs = _kb_callbacks(kb)
            self.assertIn("flood_set:5", cbs)
            self.assertIn("flood_set:10", cbs)
            q = await h.callback("flood_set:5")
            text = q.message.edited[-1][0]
            self.assertIn("Abhi ki limit: 5 / min", text)
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["group_flood"], "5")
            q = await h.callback("flood_set:10")
            self.assertIn("Abhi ki limit: 10 / min",
                          q.message.edited[-1][0])
            # An unknown value is rejected, the stored value stays.
            q = await h.callback("flood_set:99")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["group_flood"], "10")

    async def test_welcome_button_add_flow(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"welcome:{self.bot['id']}")
            text, kb = q.message.edited[-1]
            self.assertIn("Welcome message", text)
            self.assertIn(f"wbtnadd:{self.bot['id']}", _kb_callbacks(kb))
            q = await h.callback(f"wbtnadd:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "wbtn_add")
            self.assertIn("text | url", q.message.edited[-1][0])
            msg = await h.text("Channel join karo | https://t.me/xyz")
            text, kb = msg.replied[-1]
            self.assertIn("Button 'Channel join karo' add ho gaya", text)
            self.assertIn("Channel join karo → https://t.me/xyz", text)
            self.assertEqual(h.sess()["mode"], "welcome")
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["welcome_buttons"], [
                {"text": "Channel join karo",
                 "url": "https://t.me/xyz"}])
            # Second button works, third is refused (max 2).
            await h.callback(f"wbtnadd:{self.bot['id']}")
            await h.text("Site | https://example.com")
            await h.callback(f"wbtnadd:{self.bot['id']}")
            msg = await h.text("Third | https://example.com")
            self.assertIn("Max 2", msg.replied[-1][0])
            # A bad format stays in add mode.
            msg = await h.text("no pipe here")
            self.assertIn("Format: `text | url`", msg.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "wbtn_add")

    async def test_welcome_button_delete_flow(self):
        bm.add_welcome_button(self.store, self.bot, "One",
                              "https://t.me/one")
        bm.add_welcome_button(self.store, self.bot, "Two",
                              "https://t.me/two")
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"welcome:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"wbtndel:{self.bot['id']}:0", cbs)
            self.assertIn(f"wbtndel:{self.bot['id']}:1", cbs)
            q = await h.callback(f"wbtndel:{self.bot['id']}:0")
            text = q.message.edited[-1][0]
            self.assertIn("Two → https://t.me/two", text)
            self.assertNotIn("One →", text)
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["welcome_buttons"], [
                {"text": "Two", "url": "https://t.me/two"}])

    async def test_welcome_editor_still_sets_welcome_text(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            await h.callback(f"welcome:{self.bot['id']}")
            msg = await h.text("Naya welcome dost! 🙂")
            self.assertIn("Welcome message set ho gaya",
                          msg.replied[-1][0])
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["welcome"],
                "Naya welcome dost! 🙂")

    async def test_aikey_screen_shows_masked_key(self):
        key = "sk-or-abcdef1234567890"
        bm.set_bot_ai_key(self.store, self.bot, "openrouter", key)
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"aikey:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("✅ Key set hai (…7890)", text)
            self.assertNotIn(key, text)
            self.assertNotIn("abcdef", text)
            self.assertNotIn("sk-or-", text)

    async def test_aikey_screen_shows_not_set(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"aikey:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("❌ Key set nahi hai", text)
            self.assertIn("AI chat band rahega", text)

    async def test_keywords_screen_shows_hit_counts(self):
        bm.route_child_message(self.bot, "hi there", 555)
        bm.route_child_message(self.bot, "hi!", 555)
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"kw:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("`hi` → Hiee! 🙂 (×2)", text)


# --------------------------------------------------------------------------
# v1.1.21 — Quote Bot template, keyword reply edit, favourite bot,
# Stats average messages/day, per-bot private mode.
# --------------------------------------------------------------------------

class TestV1121(unittest.TestCase):
    """v1.1.21: Quote Bot template (15th), ✏️ keyword reply edit,
    ⭐ favourite bot, 📊 Stats average/day, 🔒 per-bot private mode."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Quote Bot template ---------------------------------------
    def test_quote_template_is_15th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["quote"]
        self.assertEqual(tpl["label"], "📖 Quote Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"quote", "anmol", "vichaar", "suvichar"})
        self.assertIn("/quote", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["quotes"]), 5)

    def test_apply_quote_template(self):
        self.assertTrue(bm.apply_template(self.bot, "quote"))
        self.assertEqual(self.bot["quotes"], bm.QUOTES)
        self.assertEqual(self.bot["commands"]["/quote"]["text"],
                         bm.QUOTES[0])
        self.assertEqual(self.bot["keywords"]["anmol"],
                         "📖 Anmol vichaar ke liye /quote likho — aaj ka vichaar suno!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_quotes(self):
        bm.apply_template(self.bot, "quote")
        self.assertEqual(len(self.bot["quotes"]), 5)
        bm.apply_template(self.bot, "joke")
        self.assertEqual(self.bot["quotes"], [])
        self.assertEqual(len(self.bot["jokes"]), 5)

    def test_quote_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "quote")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/quote", 555)["text"],
            bm.QUOTES[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/quote", 555)["text"],
            bm.QUOTES[1])
        # Wraps around after the 5th quote.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/quote", 555)["text"],
            bm.QUOTES[0])

    def test_quote_falls_through_without_list(self):
        self.bot["commands"]["/quote"] = {
            "text": "Fixed quote yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/quote", 555)
        self.assertEqual(r["text"], "Fixed quote yahan")

    def test_quote_keywords_route(self):
        bm.apply_template(self.bot, "quote")
        r = bm.route_child_message(self.bot, "anmol vichaar sunao", 555)
        self.assertIn("/quote", r["text"])
        r = bm.route_child_message(self.bot, "suvichar", 555)
        self.assertIn("/quote", r["text"])

    # -- (b) Keyword reply edit ---------------------------------------
    def test_edit_keyword_reply_changes_only_reply(self):
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        bm.route_child_message(self.bot, "price kya hai", 555)
        self.assertEqual(self.bot["keyword_hits"], {"price": 1})
        ok, info = bm.edit_bot_keyword_reply(
            self.store, self.bot, "price", "Naye plans yahan dekho 🙂")
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keywords"],
                         {"price": "Naye plans yahan dekho 🙂"})
        # Keyword key + hit count untouched.
        self.assertEqual(list(got["keywords"]), ["price"])
        self.assertEqual(got["keyword_hits"], {"price": 1})

    def test_edit_keyword_reply_case_insensitive(self):
        bm.add_bot_keyword(self.store, self.bot, "Price", "Plans dekho")
        ok, info = bm.edit_bot_keyword_reply(
            self.store, self.bot, "PRICE", "Nayi reply")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["keywords"], {"Price": "Nayi reply"})

    def test_edit_keyword_reply_rejects_empty_and_long(self):
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        ok, _ = bm.edit_bot_keyword_reply(self.store, self.bot,
                                          "price", "   ")
        self.assertFalse(ok)
        ok, info = bm.edit_bot_keyword_reply(
            self.store, self.bot, "price", "x" * 301)
        self.assertFalse(ok)
        self.assertIn("300", info)
        self.assertEqual(self.bot["keywords"], {"price": "Plans dekho"})

    def test_edit_keyword_reply_unknown(self):
        ok, _ = bm.edit_bot_keyword_reply(
            self.store, self.bot, "nope", "reply")
        self.assertFalse(ok)

    # -- (c) Favourite bot --------------------------------------------
    def test_favourite_default_false_and_toggle(self):
        self.assertFalse(bm.is_bot_favourite(self.bot))
        bm.set_bot_favourite(self.store, self.bot, True)
        self.assertTrue(self.store.get_bot(self.bot["id"])["favourite"])
        bm.set_bot_favourite(self.store, self.bot, False)
        self.assertFalse(self.store.get_bot(self.bot["id"])["favourite"])

    def test_mybots_kb_favourites_first_with_star(self):
        other = _make_bot(self.store, owner=111)
        other["name"] = "Second Bot"
        self.store.set_bot(other)
        bm.set_bot_favourite(self.store, other, True)
        kb = bm.mybots_kb(self.store.user_bots(111))
        texts = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(texts[0].startswith("⭐"))
        self.assertIn("Second Bot", texts[0])
        self.assertNotIn("⭐", texts[1])
        self.assertIn("Test Bot", texts[1])

    def test_favourite_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("favourite", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertFalse(got["favourite"])
        # A damaged value reads as False, never trusted.
        b["favourite"] = "yes"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertFalse(got["favourite"])

    # -- (d) Stats average messages/day -------------------------------
    def test_avg_msgs_per_day(self):
        d1 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        d2 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hello", now=d2)
        self.assertEqual(bm.avg_msgs_per_day(self.bot), 1.5)
        self.assertEqual(bm.avg_msgs_per_day_text(self.bot), "1.5/day")
        # A whole-number average drops the ".0".
        self.bot["msg_history"] = {"2026-12-08": 3, "2026-12-09": 3}
        self.assertEqual(bm.avg_msgs_per_day_text(self.bot), "3/day")
        # Zero-count days are not days at all.
        self.bot["msg_history"] = {"2026-12-08": 0, "2026-12-09": 4}
        self.assertEqual(bm.avg_msgs_per_day(self.bot), 4.0)

    def test_avg_msgs_per_day_empty_history(self):
        self.assertIsNone(bm.avg_msgs_per_day(self.bot))
        self.assertEqual(bm.avg_msgs_per_day_text(self.bot), "—")

    def test_stats_text_shows_avg(self):
        d1 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        d2 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hello", now=d2)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Aust: 1.5/day (pichle 7 din)", text)
        # A fresh bot shows the dash, not a fake average.
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Aust: — (pichle 7 din)",
                      bm.bot_detail_stats_text(fresh))

    def test_stats_export_shows_avg(self):
        d1 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=d1)
        bm.record_bot_message(self.bot, "hi", now=d1)
        body = bm.build_stats_export_text(self.bot)
        self.assertIn("Aust (pichle 7 din): 2/day", body)
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Aust (pichle 7 din): —",
                      bm.build_stats_export_text(fresh))

    # -- (e) Private mode ----------------------------------------------
    def test_private_mode_default_false_and_toggle(self):
        self.assertFalse(bm.is_private_mode(self.bot))
        bm.set_private_mode(self.store, self.bot, True)
        self.assertTrue(self.store.get_bot(self.bot["id"])["private_mode"])
        bm.set_private_mode(self.store, self.bot, False)
        self.assertFalse(self.store.get_bot(self.bot["id"])["private_mode"])

    def test_private_mode_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("private_mode", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertFalse(got["private_mode"])

    def test_export_import_roundtrips_new_fields(self):
        bm.apply_template(self.bot, "quote")
        bm.set_bot_favourite(self.store, self.bot, True)
        bm.set_private_mode(self.store, self.bot, True)
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        bm.route_child_message(self.bot, "price?", 555)
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["quotes"], bm.QUOTES)
        self.assertTrue(got["favourite"])
        self.assertTrue(got["private_mode"])
        self.assertEqual(got["keyword_hits"], {"price": 1})


class TestV1121ChildRoute(unittest.IsolatedAsyncioTestCase):
    """End-to-end through the real child _route handler: private mode
    blocks every non-owner message (DM + group, commands included)
    with one polite notice and no counting/record/alert, while the
    owner keeps working normally."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master

    async def _handlers(self):
        app = Client("t-child-v1121", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        found = {}
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                found[hh.callback.__name__] = hh.callback
        self.assertIn("_route", found)
        return found

    class _FakeChildUser:
        def __init__(self, uid, name, username=None):
            self.id = uid
            self.first_name = name
            self.username = username
            self.is_bot = False

    class _FakeChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeChildMsg:
        def __init__(self, uid, name, text, ctype=None, reply_to=None,
                     members=None):
            self.from_user = TestV1121ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = reply_to
            self.new_chat_members = members
            self.replied = []  # [(text, reply_markup)]
            if ctype is not None:
                self.chat = TestV1121ChildRoute._FakeChat(ctype)

        async def reply_text(self, text, reply_markup=None, **_kw):
            self.replied.append((text, reply_markup))

    # -- (e) Private mode via the real handler ------------------------
    async def test_private_mode_non_owner_dm_gets_only_notice(self):
        bm.set_private_mode(self.store, self.bot, True)
        h = await self._handlers()
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await h["_route"](None, msg)
        self.assertEqual([t for t, _ in msg.replied],
                         [bm.PRIVATE_MODE_NOTICE])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 0)
        self.assertEqual(got["users"], [])
        self.assertEqual(self.client.sent, [])

    async def test_private_mode_non_owner_group_gets_only_notice(self):
        bm.set_private_mode(self.store, self.bot, True)
        h = await self._handlers()
        msg = self._FakeChildMsg(555, "Rahul", "hi there",
                                 ctype="group")
        await h["_route"](None, msg)
        self.assertEqual([t for t, _ in msg.replied],
                         [bm.PRIVATE_MODE_NOTICE])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 0)

    async def test_private_mode_non_owner_command_blocked(self):
        bm.set_private_mode(self.store, self.bot, True)
        h = await self._handlers()
        msg = self._FakeChildMsg(555, "Rahul", "/start")
        await h["_route"](None, msg)
        self.assertEqual([t for t, _ in msg.replied],
                         [bm.PRIVATE_MODE_NOTICE])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 0)

    async def test_private_mode_owner_still_works(self):
        bm.set_private_mode(self.store, self.bot, True)
        h = await self._handlers()
        # The owner (111) is never blocked — and never gets the
        # first-DM greeting either, so exactly one reply: the
        # keyword reply.
        msg = self._FakeChildMsg(111, "Sanji", "hi there")
        await h["_route"](None, msg)
        self.assertEqual([t for t, _ in msg.replied], ["Hiee! 🙂"])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 1)
        self.assertEqual(bm.bot_user_ids(got), [111])

    async def test_private_mode_off_non_owner_normal(self):
        h = await self._handlers()
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await h["_route"](None, msg)
        self.assertEqual([t for t, _ in msg.replied][1], "Hiee! 🙂")
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["msg_count"], 1)


class TestV1121Flows(unittest.IsolatedAsyncioTestCase):
    """My Bots → Keywords ✏️ reply edit, ⭐ Favourite + 🔒 Private
    toggles, favourites-first list — driven through the master
    harness."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["keywords"] = {"price": "Plans dekho"}
        self.store.set_bot(self.bot)

    async def test_kwedit_buttons_present(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"kw:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"kwedit:{self.bot['id']}:0", cbs)
            self.assertIn(f"kwdel:{self.bot['id']}:0", cbs)

    async def test_kwedit_flow_preserves_keyword_and_hits(self):
        bm.route_child_message(self.bot, "price kya hai", 555)
        self.assertEqual(self.bot["keyword_hits"], {"price": 1})
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            await h.callback(f"kw:{self.bot['id']}")
            q = await h.callback(f"kwedit:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "kw_edit_reply")
            text = q.message.edited[-1][0]
            self.assertIn("Reply badlo", text)
            self.assertIn("Plans dekho", text)
            msg = await h.text("Naye plans yahan dekho 🙂")
            shown = msg.replied[-1][0]
            self.assertIn("✅ Keyword 'price' ki reply badal gayi ✅",
                          shown)
            self.assertIn("Naye plans yahan dekho 🙂", shown)
            self.assertEqual(h.sess()["mode"], "idle")
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keywords"],
                         {"price": "Naye plans yahan dekho 🙂"})
        self.assertEqual(got["keyword_hits"], {"price": 1})

    async def test_kwedit_too_long_stays_in_mode(self):
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{self.bot['id']}")
            await h.callback(f"kw:{self.bot['id']}")
            await h.callback(f"kwedit:{self.bot['id']}:0")
            msg = await h.text("x" * 301)
            self.assertIn("300", msg.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "kw_edit_reply")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["keywords"],
                {"price": "Plans dekho"})

    async def test_fav_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"bot:{self.bot['id']}")
            self.assertIn("Favourite: —", q.message.edited[-1][0])
            self.assertIn(f"fav:{self.bot['id']}",
                          _kb_callbacks(q.message.edited[-1][1]))
            q = await h.callback(f"fav:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Favourite: ⭐ Haan", text)
            self.assertIn("⭐ Favourite: ON ✅",
                          [b.text for row in q.message.edited[-1][1].inline_keyboard for b in row])
            self.assertTrue(
                self.store.get_bot(self.bot["id"])["favourite"])
            q = await h.callback(f"fav:{self.bot['id']}")
            self.assertIn("Favourite: —", q.message.edited[-1][0])
            self.assertFalse(
                self.store.get_bot(self.bot["id"])["favourite"])

    async def test_priv_toggle_flow(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"bot:{self.bot['id']}")
            self.assertIn("Private mode: OFF ⛔", q.message.edited[-1][0])
            self.assertIn(f"priv:{self.bot['id']}",
                          _kb_callbacks(q.message.edited[-1][1]))
            q = await h.callback(f"priv:{self.bot['id']}")
            self.assertIn("Private mode: ON ✅", q.message.edited[-1][0])
            self.assertTrue(
                self.store.get_bot(self.bot["id"])["private_mode"])
            q = await h.callback(f"priv:{self.bot['id']}")
            self.assertIn("Private mode: OFF ⛔", q.message.edited[-1][0])
            self.assertFalse(
                self.store.get_bot(self.bot["id"])["private_mode"])

    async def test_mybots_list_favourite_first_flow(self):
        other = _make_bot(self.store, owner=111)
        other["name"] = "Second Bot"
        self.store.set_bot(other)
        async with _MasterHarness(self.store) as h:
            await h.callback(f"bot:{other['id']}")
            await h.callback(f"fav:{other['id']}")
            q = await h.callback("mybots")
            texts = [b.text for row in q.message.edited[-1][1].inline_keyboard for b in row]
            self.assertTrue(texts[0].startswith("⭐"))
            self.assertIn("Second Bot", texts[0])
            self.assertIn("Test Bot", texts[1])


class TestV1122(unittest.TestCase):
    """v1.1.22: 🧠 Fact Bot template (16th), 📊 Stats best day,
    📊 Stats active users (7 din), 🔑 per-bot AI key test,
    📋 clone settings from another bot."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Fact Bot template --------------------------------------
    def test_fact_template_is_16th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["fact"]
        self.assertEqual(tpl["label"], "🧠 Fact Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"fact", "tathya", "rochak"})
        self.assertIn("/fact", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["facts"]), 5)

    def test_apply_fact_template(self):
        self.assertTrue(bm.apply_template(self.bot, "fact"))
        self.assertEqual(self.bot["facts"], bm.FACTS)
        self.assertEqual(self.bot["commands"]["/fact"]["text"],
                         bm.FACTS[0])
        self.assertEqual(self.bot["keywords"]["tathya"],
                         "🧠 Tathya sunna hai to /fact likho — rochak baat suno!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_facts(self):
        bm.apply_template(self.bot, "fact")
        self.assertEqual(len(self.bot["facts"]), 5)
        bm.apply_template(self.bot, "quote")
        self.assertEqual(self.bot["facts"], [])
        self.assertEqual(len(self.bot["quotes"]), 5)

    def test_fact_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "fact")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/fact", 555)["text"],
            bm.FACTS[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/fact", 555)["text"],
            bm.FACTS[1])
        # Wraps around after the 5th fact.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/fact", 555)["text"],
            bm.FACTS[0])

    def test_fact_falls_through_without_list(self):
        self.bot["commands"]["/fact"] = {
            "text": "Fixed fact yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/fact", 555)
        self.assertEqual(r["text"], "Fixed fact yahan")

    def test_fact_keywords_route(self):
        bm.apply_template(self.bot, "fact")
        r = bm.route_child_message(self.bot, "koi rochak tathya sunao", 555)
        self.assertIn("/fact", r["text"])
        r = bm.route_child_message(self.bot, "fact", 555)
        self.assertIn("/fact", r["text"])

    def test_fact_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("facts", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["facts"], [])
        # A damaged facts value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["facts"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["facts"], [])

    def test_fact_export_import_roundtrip(self):
        bm.apply_template(self.bot, "fact")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["facts"], bm.FACTS)

    # -- (b) Stats best day -----------------------------------------
    def test_best_msg_day(self):
        self.bot["msg_history"] = {
            "2026-12-05": 3, "2026-12-06": 7, "2026-12-07": 7}
        # Tie between 06 and 07 Dec — the earliest date wins.
        self.assertEqual(bm.best_msg_day(self.bot), ("2026-12-06", 7))
        self.assertEqual(bm.best_msg_day_text(self.bot), "7 msgs (06 Dec)")

    def test_best_msg_day_empty_history(self):
        self.assertIsNone(bm.best_msg_day(self.bot))
        self.assertEqual(bm.best_msg_day_text(self.bot), "—")
        self.bot["msg_history"] = {"2026-12-05": 0}
        self.assertIsNone(bm.best_msg_day(self.bot))
        self.assertEqual(bm.best_msg_day_text(self.bot), "—")

    def test_stats_screen_and_export_show_best_day(self):
        self.bot["msg_history"] = {"2026-12-06": 7, "2026-12-07": 7}
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Sabse zyada: 7 msgs (06 Dec)", text)
        self.assertIn("Sabse zyada: 7 msgs (06 Dec)",
                      bm.build_stats_export_text(self.bot))
        # A fresh bot shows "—" on both.
        self.bot["msg_history"] = {}
        self.assertIn("Sabse zyada: —",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Sabse zyada: —",
                      bm.build_stats_export_text(self.bot))

    # -- (c) Stats active users (7 din) ------------------------------
    def test_active_users_7d_count(self):
        today = bm.today_ist_str()
        base = datetime.strptime(today, "%Y-%m-%d")
        six_ago = (base - timedelta(days=6)).strftime("%Y-%m-%d")
        seven_ago = (base - timedelta(days=7)).strftime("%Y-%m-%d")
        eight_ago = (base - timedelta(days=8)).strftime("%Y-%m-%d")
        self.bot["users"] = [
            {"id": 1, "name": "A", "last_seen": today},
            {"id": 2, "name": "B", "last_seen": six_ago},
            {"id": 3, "name": "C"},  # no stamp — not active
            {"id": 4, "name": "D", "last_seen": seven_ago},  # 8th day — no
            {"id": 5, "name": "E", "last_seen": eight_ago},
            6,  # legacy plain-int entry — not active
        ]
        # Today + 6 days ago = the 7-day window, inclusive of today.
        self.assertEqual(bm.active_users_7d_count(self.bot), 2)

    def test_stats_screen_and_export_show_active_users(self):
        today = bm.today_ist_str()
        self.bot["users"] = [{"id": 1, "name": "A", "last_seen": today}]
        self.assertIn("Active users (7 din): 1",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Active users (7 din): 1",
                      bm.build_stats_export_text(self.bot))

    # -- (e) Clone settings ------------------------------------------
    def _make_source(self):
        src = _make_bot(self.store)
        src["display_name"] = "Source Bot"
        src["welcome"] = "Source welcome"
        src["welcome_enabled"] = False
        src["welcome_buttons"] = [
            {"text": "Join", "url": "https://t.me/x"}]
        src["group_welcome_enabled"] = True
        src["group_welcome_text"] = "Group welcome!"
        src["keywords"] = {"price": "100"}
        src["keyword_hits"] = {"price": 5}
        src["custom_commands"] = {"/vip": "VIP reply"}
        src["ai_enabled"] = False
        src["ai_model"] = bm.AI_PROVIDERS["openrouter"]["models"][0]
        src["ai_lang"] = "hindi"
        src["ai_tone"] = "funny"
        src["ai_max_tokens"] = 800
        src["ai_creativity"] = "creative"
        src["ai_system_prompt"] = "Be nice"
        src["ai_fallback"] = "Fallback!"
        src["about_text"] = "About src"
        src["help_text"] = "Help src"
        src["rules_text"] = "Rules src"
        src["cooldown_sec"] = 30
        src["quiet_hours"] = "22-08"
        src["banned_words"] = ["spam"]
        src["ai_in_groups"] = False
        src["ai_mention_only"] = True
        src["group_flood"] = "5"
        src["private_mode"] = True
        src["first_greeting"] = False
        src["new_user_alert"] = False
        src["daily_ai_limit"] = 25
        src["ai_short"] = True
        # Never-copied: identity, stats, schedules, key, favourite, note.
        src["msg_count"] = 42
        src["cmd_count"] = 7
        src["users"] = [{"id": 9, "name": "U", "last_seen": "2026-12-09"}]
        src["schedules"] = [{"id": "s1", "time": "09:30", "text": "Hi",
                             "last_sent": ""}]
        src["ai_keys"] = {"openrouter": "sk-or-sourcekey1234"}
        src["favourite"] = True
        src["owner_note"] = "Source note"
        self.store.set_bot(src)
        return src

    def test_copy_bot_settings_copies_only_settings(self):
        src = self._make_source()
        self.bot["welcome"] = "Old welcome"
        self.bot["msg_count"] = 9
        self.bot["favourite"] = False
        self.bot["owner_note"] = "Target note"
        self.bot["ai_keys"] = {}
        info = bm.copy_bot_settings(self.store, self.bot, src)
        self.assertIn("Settings copy ho gayi ✅", info)
        self.assertIn("Source Bot", info)
        got = self.store.get_bot(self.bot["id"])
        for field in bm.CLONE_SETTINGS_FIELDS:
            self.assertEqual(got[field], src[field],
                             f"field {field} not copied")
        # /start mirrors the copied welcome.
        self.assertEqual(got["commands"]["/start"]["text"],
                         "Source welcome")
        # Never copied: token, username, stats, schedules, key,
        # favourite, owner note — the target keeps its own.
        self.assertEqual(got["token"], "TOKEN-x")
        self.assertEqual(got["username"], "testbot")
        self.assertEqual(got["msg_count"], 9)
        self.assertEqual(got["cmd_count"], 0)
        self.assertEqual(got["users"], [])
        self.assertEqual(got["schedules"], [])
        self.assertEqual(got["ai_keys"], {})
        self.assertFalse(got["favourite"])
        self.assertEqual(got["owner_note"], "Target note")
        # Deep-copied: later edits to the source never leak over.
        src["keywords"]["price"] = "changed"
        src["banned_words"].append("junk")
        self.assertEqual(got["keywords"], {"price": "100"})
        self.assertEqual(got["banned_words"], ["spam"])

    def test_copy_bot_settings_missing_source_field_left_alone(self):
        src = self._make_source()
        src.pop("private_mode", None)
        src.pop("keyword_hits", None)
        self.bot["private_mode"] = True
        self.bot["keyword_hits"] = {"old": 3}
        bm.copy_bot_settings(self.store, self.bot, src)
        got = self.store.get_bot(self.bot["id"])
        self.assertTrue(got["private_mode"])
        self.assertEqual(got["keyword_hits"], {"old": 3})

    def test_manage_kb_has_clone_button(self):
        callbacks = _kb_callbacks(bm.manage_kb(self.bot))
        self.assertIn(f"cloneset:{self.bot['id']}", callbacks)

    def test_cloneset_screen_no_other_bot(self):
        nav = bm.NavStack()
        nav.push("cloneset", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Koi aur bot nahi hai", text)

    def test_cloneset_screen_lists_other_bots(self):
        src = self._make_source()
        nav = bm.NavStack()
        nav.push("cloneset", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        callbacks = _kb_callbacks(kb)
        pick = [c for c in callbacks if c.startswith("cloneset_pick:")]
        self.assertEqual(len(pick), 1)
        self.assertTrue(pick[0].endswith(src["id"]))
        nav.push("cloneset_confirm", bot_id=self.bot["id"],
                 source_id=src["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("copy kar dun", text)
        self.assertIn("Token", text)  # never-copied list is named
        do = [c for c in _kb_callbacks(kb)
              if c.startswith("cloneset_do:")]
        self.assertEqual(len(do), 1)


class TestV1122KeyTest(unittest.IsolatedAsyncioTestCase):
    """(d) Per-bot AI key test — one tiny call, the bot's OWN key only."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)
        self._old_429 = dict(bm._AI_LAST_429)
        self._old_err = bm._AI_LAST_POST_ERROR

    def tearDown(self):
        bm._AI_LAST_429.clear()
        bm._AI_LAST_429.update(self._old_429)
        bm._AI_LAST_POST_ERROR = self._old_err

    def _fake_post_ok(self, calls):
        def fake(provider, model, messages, key, **kw):
            calls.append((provider, model, key, kw))
            return "hello"
        return fake

    async def test_no_key_makes_no_call(self):
        calls = []
        ok, info = await bm.test_bot_ai_key(
            self.bot, self.store, _post=self._fake_post_ok(calls))
        self.assertFalse(ok)
        self.assertEqual(info, "❌ Key set nahi hai — pehle key add karo")
        self.assertEqual(calls, [])

    async def test_wrong_format_key_makes_no_call(self):
        self.bot["ai_keys"] = {"openrouter": "badkey"}
        calls = []
        ok, info = await bm.test_bot_ai_key(
            self.bot, self.store, _post=self._fake_post_ok(calls))
        self.assertFalse(ok)
        self.assertEqual(info, "❌ Key set nahi hai — pehle key add karo")
        self.assertEqual(calls, [])

    async def test_success_uses_only_bot_key(self):
        ok, _info = bm.set_bot_ai_key(
            self.store, self.bot, "openrouter", "sk-or-testkey1234")
        self.assertTrue(ok)
        calls = []
        ok, info = await bm.test_bot_ai_key(
            self.bot, self.store, _post=self._fake_post_ok(calls))
        self.assertTrue(ok)
        self.assertEqual(info, "✅ Key kaam kar rahi hai")
        self.assertEqual(len(calls), 1)
        provider, _model, key, kw = calls[0]
        self.assertEqual(provider, "openrouter")
        # The bot's OWN key — and only that key — is sent.
        self.assertEqual(key, "sk-or-testkey1234")
        self.assertEqual(kw.get("max_tokens"), 10)

    async def test_failure_reports_real_error(self):
        bm.set_bot_ai_key(
            self.store, self.bot, "openrouter", "sk-or-testkey1234")

        def fake_fail(provider, model, messages, key, **kw):
            bm._AI_LAST_POST_ERROR = "401 (galat key?)"
            return None

        ok, info = await bm.test_bot_ai_key(
            self.bot, self.store, _post=fake_fail)
        self.assertFalse(ok)
        self.assertEqual(info, "❌ Key kaam nahi kar rahi: 401 (galat key?)")

    async def test_rate_limit_is_not_a_bad_key(self):
        bm.set_bot_ai_key(
            self.store, self.bot, "openrouter", "sk-or-testkey1234")

        def fake_429(provider, model, messages, key, **kw):
            bm._AI_LAST_POST_ERROR = "429 (free limit)"
            return None

        ok, info = await bm.test_bot_ai_key(
            self.bot, self.store, _post=fake_429)
        self.assertFalse(ok)
        self.assertIn("Rate limit", info)
        self.assertNotIn("kaam nahi kar rahi", info)

    async def test_all_models_in_cooldown_reports_wait(self):
        bm.set_bot_ai_key(
            self.store, self.bot, "openrouter", "sk-or-testkey1234")
        for m in bm.AI_PROVIDERS["openrouter"]["models"]:
            bm._AI_LAST_429[m] = time.time()
        calls = []
        ok, info = await bm.test_bot_ai_key(
            self.bot, self.store, _post=self._fake_post_ok(calls))
        self.assertFalse(ok)
        self.assertIn("rate limit", info.lower())
        self.assertEqual(calls, [])

    def test_aikey_kb_has_test_button(self):
        callbacks = _kb_callbacks(bm.aikey_kb(self.bot))
        self.assertIn(f"aikey_test:{self.bot['id']}", callbacks)
        self.assertIn(f"aikey_rm:{self.bot['id']}", callbacks)


class TestV1122Flows(unittest.IsolatedAsyncioTestCase):
    """(d)+(e) through the real master-bot callback handler."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    async def test_aikey_test_flow_success(self):
        bm.set_bot_ai_key(
            self.store, self.bot, "openrouter", "sk-or-testkey1234")
        with mock.patch.object(bm, "_ai_post_with_key",
                               return_value="hello") as fake:
            async with _MasterHarness(self.store) as h:
                q = await h.callback(f"aikey_test:{self.bot['id']}")
                text = q.message.edited[-1][0]
                self.assertIn("✅ Key kaam kar rahi hai", text)
                self.assertIn("…1234", text)  # masked status still shown
        # The call went out with the bot's OWN key only.
        self.assertEqual(fake.call_args.args[3], "sk-or-testkey1234")

    async def test_aikey_test_flow_no_key(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"aikey_test:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Key set nahi hai", text)

    async def test_cloneset_flow_copies_settings(self):
        src = _make_bot(self.store)
        src["display_name"] = "Source Bot"
        src["welcome"] = "Source welcome"
        src["keywords"] = {"price": "100"}
        src["ai_tone"] = "funny"
        src["msg_count"] = 42
        src["favourite"] = True
        self.store.set_bot(src)
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"cloneset:{self.bot['id']}")
            pick = [c for c in _kb_callbacks(q.message.edited[-1][1])
                    if c.startswith("cloneset_pick:")]
            self.assertEqual(len(pick), 1)
            q = await h.callback(pick[0])
            self.assertIn("copy kar dun", q.message.edited[-1][0])
            do = [c for c in _kb_callbacks(q.message.edited[-1][1])
                  if c.startswith("cloneset_do:")]
            self.assertEqual(len(do), 1)
            q = await h.callback(do[0])
            self.assertIn("Settings copy ho gayi ✅",
                          q.message.edited[-1][0])
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["welcome"], "Source welcome")
        self.assertEqual(got["keywords"], {"price": "100"})
        self.assertEqual(got["ai_tone"], "funny")
        # Stats + favourite untouched on the target.
        self.assertEqual(got["msg_count"], 0)
        self.assertFalse(got["favourite"])


# --------------------------------------------------------------------------
# v1.1.23 tests: 🍳 Recipe Bot template (17th), ⏰ schedule pause/resume,
# 📣 owner broadcast "one bot" target, 📊 Stats AI replies count,
# 👤 per-bot user detail screen.
# --------------------------------------------------------------------------


class TestV1123(unittest.TestCase):
    """v1.1.23: Recipe Bot template, schedule pause/resume, owner
    broadcast one-bot target, AI replies count, user detail screen."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Recipe Bot template --------------------------------------
    def test_recipe_template_is_17th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["recipe"]
        self.assertEqual(tpl["label"], "🍳 Recipe Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"recipe", "khana", "banana", "swad"})
        self.assertIn("/recipe", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["recipes"]), 5)

    def test_apply_recipe_template(self):
        self.assertTrue(bm.apply_template(self.bot, "recipe"))
        self.assertEqual(self.bot["recipes"], bm.RECIPES)
        self.assertEqual(self.bot["commands"]["/recipe"]["text"],
                         bm.RECIPES[0])
        self.assertEqual(self.bot["keywords"]["khana"],
                         "🍳 Khana banana hai? /recipe likho — ek simple recipe milegi!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_recipes(self):
        bm.apply_template(self.bot, "recipe")
        self.assertEqual(len(self.bot["recipes"]), 5)
        bm.apply_template(self.bot, "fact")
        self.assertEqual(self.bot["recipes"], [])
        self.assertEqual(len(self.bot["facts"]), 5)

    def test_recipe_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "recipe")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/recipe", 555)["text"],
            bm.RECIPES[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/recipe", 555)["text"],
            bm.RECIPES[1])
        # Wraps around after the 5th recipe.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/recipe", 555)["text"],
            bm.RECIPES[0])

    def test_recipe_falls_through_without_list(self):
        self.bot["commands"]["/recipe"] = {
            "text": "Fixed recipe yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/recipe", 555)
        self.assertEqual(r["text"], "Fixed recipe yahan")

    def test_recipe_keywords_route(self):
        bm.apply_template(self.bot, "recipe")
        r = bm.route_child_message(self.bot, "khana banana hai", 555)
        self.assertIn("/recipe", r["text"])
        r = bm.route_child_message(self.bot, "swad", 555)
        self.assertIn("/recipe", r["text"])

    def test_recipe_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("recipes", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["recipes"], [])
        # A damaged recipes value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["recipes"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["recipes"], [])

    def test_recipe_export_import_roundtrip(self):
        bm.apply_template(self.bot, "recipe")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["recipes"], bm.RECIPES)

    # -- (b) Schedule pause/resume ------------------------------------
    def test_new_schedule_starts_enabled(self):
        ok, _ = bm.add_bot_schedule(self.store, self.bot, "09:30",
                                    "Good morning!")
        self.assertTrue(ok)
        sched = self.store.get_bot(self.bot["id"])["schedules"][0]
        self.assertTrue(sched["enabled"])

    def test_toggle_schedule_pauses_and_resumes(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        ok, msg = bm.toggle_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertIn("pause", msg)
        self.assertFalse(
            self.store.get_bot(self.bot["id"])["schedules"][0]["enabled"])
        ok, msg = bm.toggle_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertIn("resume", msg)
        self.assertTrue(
            self.store.get_bot(self.bot["id"])["schedules"][0]["enabled"])
        # Out of range: nothing flips.
        ok, _ = bm.toggle_bot_schedule(self.store, self.bot, 5)
        self.assertFalse(ok)
        ok, _ = bm.toggle_bot_schedule(self.store, self.bot, -1)
        self.assertFalse(ok)

    def test_due_schedules_skip_paused(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        due_at = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(len(bm.due_schedules(self.store, due_at)), 1)
        bm.toggle_bot_schedule(self.store, self.bot, 0)
        self.assertEqual(bm.due_schedules(self.store, due_at), [])
        # Resuming re-arms it for the same minute.
        bm.toggle_bot_schedule(self.store, self.bot, 0)
        self.assertEqual(len(bm.due_schedules(self.store, due_at)), 1)

    def test_schedule_enabled_backfill(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b["schedules"][0].pop("enabled", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertTrue(got["schedules"][0]["enabled"])
        # A damaged (non-bool) flag reads as enabled; an explicit
        # False stays paused.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["schedules"][0]["enabled"] = "yes"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertTrue(got["schedules"][0]["enabled"])
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["schedules"][0]["enabled"] = False
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertFalse(got["schedules"][0]["enabled"])

    def test_schedule_export_import_roundtrip_keeps_flag(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam!")
        bm.toggle_bot_schedule(self.store, self.bot, 0)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        scheds = self.store.get_bot(self.bot["id"])["schedules"]
        self.assertFalse(scheds[0]["enabled"])
        self.assertTrue(scheds[1]["enabled"])

    def test_schedules_screen_and_kb_show_state(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam!")
        bm.toggle_bot_schedule(self.store, self.bot, 1)
        nav = bm.NavStack()
        nav.push("schedules", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("09:30", text)
        self.assertIn("▶️ active", text)
        self.assertIn("⏸️ paused", text)
        callbacks = _kb_callbacks(kb)
        self.assertIn(f"schedtog:{self.bot['id']}:0", callbacks)
        self.assertIn(f"schedtog:{self.bot['id']}:1", callbacks)
        self.assertIn(f"scheddel:{self.bot['id']}:0", callbacks)

    # -- (c) Owner broadcast one-bot target ---------------------------
    def test_broadcast_targets_include_one_bot(self):
        self.assertIn("one_bot", bm.BROADCAST_TARGETS)
        self.assertEqual(bm.BROADCAST_TARGETS["one_bot"],
                         "🤖 Ek bot ke users")
        # The three old targets are unchanged.
        self.assertEqual(set(bm.BROADCAST_TARGETS),
                         {"all", "owners", "no_bots", "one_bot"})

    def test_broadcast_recipients_one_bot(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)
        self.assertEqual(
            sorted(bm.broadcast_recipients(self.store, "one_bot",
                                           bot_id=self.bot["id"])),
            [555, 777])
        # No bot id, or an unknown bot id: nobody.
        self.assertEqual(
            bm.broadcast_recipients(self.store, "one_bot"), [])
        self.assertEqual(
            bm.broadcast_recipients(self.store, "one_bot",
                                    bot_id="nope"), [])
        # Old targets still work with the new signature.
        self.assertIn(111, bm.broadcast_recipients(self.store, "all"))

    def test_panel_broadcast_screen_lists_one_bot(self):
        nav = bm.NavStack()
        nav.push("panel_broadcast")
        text, kb = bm.screen_for(self.store, nav, 7966027018)
        cbs = _kb_callbacks(kb)
        self.assertIn("panel_bc_target:one_bot", cbs)
        self.assertIn("panel_bc_target:all", cbs)
        self.assertIn("Ek bot ke users", text)

    def test_botpick_screen_lists_bots_with_counts(self):
        other = _make_bot(self.store, owner=222)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)
        nav = bm.NavStack()
        nav.push("panel_bc_botpick")
        text, kb = bm.screen_for(self.store, nav, 7966027018)
        self.assertIn("Test Bot — 2 users", text)
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn("Test Bot (2 users)", labels)
        cbs = _kb_callbacks(kb)
        self.assertIn(f"panel_bc_botpick:{self.bot['id']}", cbs)
        self.assertIn(f"panel_bc_botpick:{other['id']}", cbs)

    def test_botpick_screen_no_bots(self):
        store, _ = _make_store()
        nav = bm.NavStack()
        nav.push("panel_bc_botpick")
        text, _kb = bm.screen_for(store, nav, 7966027018)
        self.assertIn("Abhi koi bot nahi hai", text)

    # -- (d) Stats AI replies count -----------------------------------
    def test_ai_replies_total_and_record(self):
        self.assertEqual(bm.ai_replies_total(self.bot), 0)
        bm.record_ai_reply_count(self.bot)
        bm.record_ai_reply_count(self.bot)
        self.assertEqual(bm.ai_replies_total(self.bot), 2)
        # A damaged value reads as 0 and restarts at 1.
        self.bot["ai_replies"] = "nope"
        self.assertEqual(bm.ai_replies_total(self.bot), 0)
        bm.record_ai_reply_count(self.bot)
        self.assertEqual(self.bot["ai_replies"], 1)

    def test_stats_screen_and_export_show_ai_replies(self):
        self.bot["ai_replies"] = 3
        self.assertIn("AI replies: 3",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("AI replies: 3",
                      bm.build_stats_export_text(self.bot))
        self.bot["ai_replies"] = 0
        self.assertIn("AI replies: 0",
                      bm.bot_detail_stats_text(self.bot))

    def test_reset_stats_zeroes_ai_replies(self):
        self.bot["ai_replies"] = 5
        self.bot["msg_count"] = 9
        self.bot["cmd_count"] = 2
        self.bot["cmd_counts"] = {"/start": 2}
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["ai_replies"], 0)
        self.assertEqual(got["msg_count"], 0)
        self.assertEqual(got["cmd_count"], 0)
        self.assertEqual(got["cmd_counts"], {})

    def test_ai_replies_backfill_and_roundtrip(self):
        self.bot["ai_replies"] = 7
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_replies"], 7)
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]].pop("ai_replies", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["ai_replies"], 0)

    # -- (e) Per-bot user detail screen -------------------------------
    def test_bot_user_detail(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        self.store.set_bot(self.bot)
        detail = bm.bot_user_detail(self.bot, 555)
        self.assertEqual(detail["name"], "Rahul")
        self.assertEqual(detail["id"], 555)
        self.assertEqual(detail["messages"], 3)
        self.assertEqual(detail["last_seen"], bm.today_ist_str())
        self.assertFalse(detail["blocked"])
        # No messages yet for the other user.
        self.assertEqual(bm.bot_user_detail(self.bot, 777)["messages"], 0)
        # A user with no last_seen stamp reads as None.
        self.bot["users"].append({"id": 999, "name": "NoStamp"})
        detail = bm.bot_user_detail(self.bot, 999)
        self.assertIsNone(detail["last_seen"])
        # Unknown user / bad id: None.
        self.assertIsNone(bm.bot_user_detail(self.bot, 12345))
        self.assertIsNone(bm.bot_user_detail(self.bot, "nope"))
        # Legacy plain-int entry: name "—", no last seen.
        self.bot["users"].append(4242)
        detail = bm.bot_user_detail(self.bot, 4242)
        self.assertEqual(detail["name"], "—")
        self.assertIsNone(detail["last_seen"])

    def test_botuser_screen_shows_detail(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        self.store.set_bot(self.bot)
        nav = bm.NavStack()
        nav.push("botuser", bot_id=self.bot["id"], user_id=555)
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Rahul", text)
        self.assertIn("`555`", text)
        self.assertIn("Messages: 2", text)
        self.assertIn(f"Last seen: {bm.today_ist_str()}", text)
        self.assertIn("✅ Allowed", text)
        cbs = _kb_callbacks(kb)
        self.assertIn(f"buserblock:{self.bot['id']}:555", cbs)
        self.assertIn(f"busermsg:{self.bot['id']}:555", cbs)
        self.assertIn(f"buserdel:{self.bot['id']}:555", cbs)
        # Blocked user shows the 🚫 state.
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        text, _kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("🚫 Blocked", text)
        # A user with no last_seen stamp shows "—".
        self.bot["users"].append({"id": 999, "name": "NoStamp"})
        self.store.set_bot(self.bot)
        nav2 = bm.NavStack()
        nav2.push("botuser", bot_id=self.bot["id"], user_id=999)
        text, _kb = bm.screen_for(self.store, nav2, 111)
        self.assertIn("Last seen: —", text)
        # Unknown user: polite "not found".
        nav3 = bm.NavStack()
        nav3.push("botuser", bot_id=self.bot["id"], user_id=12345)
        text, _kb = bm.screen_for(self.store, nav3, 111)
        self.assertIn("User nahi mila", text)

    def test_users_list_rows_still_tappable(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        cbs = _kb_callbacks(bm.bot_users_kb(self.bot))
        self.assertIn(f"buser:{self.bot['id']}:555", cbs)


class TestV1123ScheduleTick(unittest.IsolatedAsyncioTestCase):
    """A paused schedule is never sent by the 60s loop; resuming
    re-arms it."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    async def test_tick_skips_paused_schedule(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)  # 09:30 IST
        bm.toggle_bot_schedule(self.store, self.bot, 0)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 0)
        self.assertEqual(sent_to, [])
        sched = self.store.get_bot(self.bot["id"])["schedules"][0]
        self.assertEqual(sched["last_sent"], "")  # not marked — retried
        # Resume: the same tick sends it now.
        bm.toggle_bot_schedule(self.store, self.bot, 0)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(sent_to, [(555, "Good morning!")])


class TestV1123ScheduleFlow(unittest.IsolatedAsyncioTestCase):
    """Pause/Resume buttons on the Schedules screen flip the flag."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Good morning!")
        self.store.set_bot(self.bot)

    async def test_schedtog_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedtog:{self.bot['id']}:0")
            self.assertIn("⏸️ paused", q.message.edited[-1][0])
            self.assertFalse(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["enabled"])
            q = await h.callback(f"schedtog:{self.bot['id']}:0")
            self.assertIn("▶️ active", q.message.edited[-1][0])
            self.assertTrue(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["enabled"])


class TestV1123BroadcastFlow(unittest.IsolatedAsyncioTestCase):
    """Owner picks 'Ek bot ke users' -> only that bot's users get it."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)
        self.empty_bot = _make_bot(self.store, owner=222)

    async def test_one_bot_send_goes_only_to_bot_users(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_bc_target:one_bot")
            self.assertIn("Test Bot — 2 users", q.message.edited[-1][0])
            q = await h.callback(f"panel_bc_botpick:{self.bot['id']}")
            self.assertEqual(h.sess()["bc_target"], "one_bot")
            self.assertEqual(h.sess()["bc_bot_id"], self.bot["id"])
            self.assertIn("2 users ko jayega", q.message.edited[-1][0])
            preview = await h.text("Hello bot users!")
            self.assertIn("Ek bot ke users (Test Bot — 2 users)",
                          preview.replied[-1][0])
            self.assertIn("2 users", preview.replied[-1][0])
            fake = _FakeClient()
            q2 = _FakeQuery(self.OWNER, "bc_send")
            await h.cbs["_callbacks"](fake, q2)
            self.assertEqual(sorted(u for u, _ in fake.sent), [555, 777])
            self.assertEqual(h.sess()["bc_target"], "all")
            self.assertIsNone(h.sess()["bc_bot_id"])
            self.assertIn("2/2", q2.message.edited[-1][0])
            # History recorded with the bot name.
            history = self.store.data.get("broadcast_history", [])
            self.assertTrue(history)
            self.assertIn("Test Bot", history[-1]["target"])

    async def test_one_bot_empty_users_polite_line(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_bc_target:one_bot")
            q = await h.callback(
                f"panel_bc_botpick:{self.empty_bot['id']}")
            self.assertIn("Koi user nahi hai", q.message.edited[-1][0])
            self.assertEqual(h.sess()["bc_target"], "all")

    async def test_one_bot_send_guard_when_users_cleared(self):
        # Users vanished between preview and send: nothing sent.
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["bc_target"] = "one_bot"
            h.sess()["bc_bot_id"] = self.empty_bot["id"]
            h.sess()["pending_broadcast"] = "hi sabko"
            fake = _FakeClient()
            q = _FakeQuery(self.OWNER, "bc_send")
            await h.cbs["_callbacks"](fake, q)
            self.assertEqual(fake.sent, [])
            self.assertIn("Koi user nahi hai", q.message.edited[-1][0])


class TestV1123ChildRoute(unittest.IsolatedAsyncioTestCase):
    """A successful AI-chat reply counts once; keywords, commands,
    fallbacks and AI errors never count."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        self._old_ai_reply = bm._child_ai_reply
        bm.STORE = self.store
        bm.SESSIONS = {}
        bm._AI_DAILY_COUNTS.clear()
        self.client = _FakeMasterClient()
        bm.MASTER_CLIENT = self.client

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master
        bm._child_ai_reply = self._old_ai_reply
        bm._AI_DAILY_COUNTS.clear()

    async def _route(self):
        app = Client("t-child-v1123", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text):
            self.from_user = TestV1123ChildRoute._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    def _ai_count(self):
        return self.store.get_bot(self.bot["id"]).get("ai_replies", 0)

    async def test_successful_ai_reply_counts_once(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        msg = self._FakeChildMsg(555, "Rahul", "sawal 1")
        await route(None, msg)
        self.assertIn("AI jawab 🙂", msg.replied)
        self.assertEqual(self._ai_count(), 1)
        # A second AI reply counts again.
        msg = self._FakeChildMsg(555, "Rahul", "sawal 2")
        await route(None, msg)
        self.assertEqual(self._ai_count(), 2)

    async def test_keyword_command_and_fallback_never_count(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        # Keyword reply: no count.
        msg = self._FakeChildMsg(555, "Rahul", "hi there")
        await route(None, msg)
        self.assertIn("Hiee! 🙂", msg.replied)
        self.assertEqual(self._ai_count(), 0)
        # Command reply: no count.
        msg = self._FakeChildMsg(555, "Rahul", "/start")
        await route(None, msg)
        self.assertEqual(self._ai_count(), 0)
        # AI-off fallback reply: no count.
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        msg = self._FakeChildMsg(555, "Rahul", "koi sawal")
        await route(None, msg)
        self.assertIn(bm.AI_OFF_FALLBACK, msg.replied)
        self.assertEqual(self._ai_count(), 0)

    async def test_ai_error_never_counts(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return None  # AI call failed

        bm._child_ai_reply = fake_ai
        route = await self._route()
        msg = self._FakeChildMsg(555, "Rahul", "sawal 1")
        await route(None, msg)
        self.assertIn(bm.AI_OFF_FALLBACK, msg.replied)
        self.assertEqual(self._ai_count(), 0)

    async def test_no_key_never_counts(self):
        # No per-bot key: the owner gets the how-to, no AI call,
        # no count — the master's key is never used.
        route = await self._route()
        msg = self._FakeChildMsg(111, "Owner", "sawal 1")
        await route(None, msg)
        self.assertEqual(self._ai_count(), 0)
        self.assertTrue(any("AI key" in r for r in msg.replied))


# --------------------------------------------------------------------------
# v1.1.24 tests: 📜 Story Bot template (18th), 📅 Stats messages this
# month, ⏰ schedule "Abhi bhejo", 📝 owner broadcast templates,
# 📊 Stats top keyword.
# --------------------------------------------------------------------------


class TestV1124(unittest.TestCase):
    """v1.1.24: Story Bot template, monthly messages stat, schedule
    send-now, owner broadcast templates, top keyword stat."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Story Bot template --------------------------------------
    def test_story_template_is_18th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["story"]
        self.assertEqual(tpl["label"], "📜 Story Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"story", "kahani"})
        self.assertIn("/story", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["stories"]), 5)

    def test_apply_story_template(self):
        self.assertTrue(bm.apply_template(self.bot, "story"))
        self.assertEqual(self.bot["stories"], bm.STORIES)
        self.assertEqual(self.bot["commands"]["/story"]["text"],
                         bm.STORIES[0])
        self.assertEqual(self.bot["keywords"]["kahani"],
                         "📜 Kahani sunna hai? /story likho — ek chhoti si kahani suno!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_stories(self):
        bm.apply_template(self.bot, "story")
        self.assertEqual(len(self.bot["stories"]), 5)
        bm.apply_template(self.bot, "recipe")
        self.assertEqual(self.bot["stories"], [])
        self.assertEqual(len(self.bot["recipes"]), 5)

    def test_story_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "story")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/story", 555)["text"],
            bm.STORIES[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/story", 555)["text"],
            bm.STORIES[1])
        # Wraps around after the 5th story.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/story", 555)["text"],
            bm.STORIES[0])

    def test_story_falls_through_without_list(self):
        self.bot["commands"]["/story"] = {
            "text": "Fixed story yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/story", 555)
        self.assertEqual(r["text"], "Fixed story yahan")

    def test_story_keywords_route(self):
        bm.apply_template(self.bot, "story")
        r = bm.route_child_message(self.bot, "kahani sunao", 555)
        self.assertIn("/story", r["text"])
        r = bm.route_child_message(self.bot, "story", 555)
        self.assertIn("/story", r["text"])

    def test_story_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("stories", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["stories"], [])
        # A damaged stories value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["stories"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["stories"], [])

    def test_story_export_import_roundtrip(self):
        bm.apply_template(self.bot, "story")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["stories"], bm.STORIES)

    # -- (b) Messages this month --------------------------------------
    def test_record_monthly_msg_counts_and_rolls(self):
        dec = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        jan = datetime(2027, 1, 2, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=dec)
        bm.record_bot_message(self.bot, "hi", now=dec)
        self.assertEqual(bm.monthly_msgs_count(self.bot, now=dec), 2)
        self.assertEqual(bm.prev_month_msgs(self.bot), 0)
        # First message of the new month rolls over: old count
        # moves to prev_month_msgs, new month starts at 1.
        bm.record_bot_message(self.bot, "hi", now=jan)
        self.assertEqual(bm.monthly_msgs_count(self.bot, now=jan), 1)
        self.assertEqual(bm.prev_month_msgs(self.bot), 2)
        # A stored count from another month reads as 0.
        self.assertEqual(bm.monthly_msgs_count(self.bot, now=dec), 0)

    def test_stats_text_shows_monthly(self):
        dec = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=dec)
        bm.record_bot_message(self.bot, "hi", now=dec)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Is mahine: 2 msgs", text)
        self.assertIn("Pichle mahine: 0 msgs", text)

    def test_reset_stats_keeps_monthly(self):
        dec = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=dec)
        bm.record_bot_message(self.bot, "hi", now=dec)
        bm.reset_bot_stats(self.store, self.bot)
        self.assertEqual(self.bot["msg_count"], 0)
        # Monthly counts are NOT reset (same as daily_msgs).
        self.assertEqual(bm.monthly_msgs_count(self.bot, now=dec), 2)
        self.assertEqual(self.bot["monthly_msgs"]["count"], 2)

    def test_monthly_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("monthly_msgs", None)
        b.pop("prev_month_msgs", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["monthly_msgs"]["count"], 0)
        self.assertEqual(got["prev_month_msgs"], 0)
        # A damaged monthly_msgs is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["monthly_msgs"] = "nope"
        data["bots"][self.bot["id"]]["prev_month_msgs"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["monthly_msgs"]["count"], 0)
        self.assertEqual(got["prev_month_msgs"], 0)

    def test_monthly_export_import_roundtrip(self):
        dec = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=dec)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["monthly_msgs"]["count"], 1)
        self.assertEqual(got["monthly_msgs"]["month"], "2026-12")

    # -- (e) Top keyword ----------------------------------------------
    def test_top_keyword_none_when_no_hits(self):
        self.assertIsNone(bm.top_keyword(self.bot))
        self.assertEqual(bm.top_keyword_text(self.bot), "—")

    def test_top_keyword_most_hit_and_tie_goes_earliest(self):
        self.bot["keyword_hits"] = {"price": 3, "timing": 3, "hi": 1}
        # Tie at 3 — the earliest-added keyword wins.
        self.assertEqual(bm.top_keyword(self.bot), ("price", 3))
        self.bot["keyword_hits"] = {"timing": 5, "price": 3}
        self.assertEqual(bm.top_keyword(self.bot), ("timing", 5))

    def test_top_keyword_ignores_zero_and_damaged(self):
        self.bot["keyword_hits"] = {"price": 0, "timing": 2}
        self.assertEqual(bm.top_keyword(self.bot), ("timing", 2))
        self.bot["keyword_hits"] = "nope"
        self.assertIsNone(bm.top_keyword(self.bot))
        self.assertEqual(bm.top_keyword_text(self.bot), "—")

    def test_stats_text_and_export_show_top_keyword(self):
        self.bot["keyword_hits"] = {"price": 4, "timing": 2}
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Top keyword: price (×4)", text)
        body = bm.build_stats_export_text(self.bot)
        self.assertIn("Top keyword: price (×4)", body)
        # No hits — both show "—".
        self.bot["keyword_hits"] = {}
        self.assertIn("Top keyword: —",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Top keyword: —",
                      bm.build_stats_export_text(self.bot))

    # -- (d) Owner broadcast templates (pure helpers) ------------------
    def test_add_broadcast_template_ok_dup_max_long(self):
        ok, info = bm.add_broadcast_template(self.store, "Hello doston!")
        self.assertTrue(ok, info)
        self.assertEqual(bm.broadcast_templates(self.store),
                         ["Hello doston!"])
        # Exact duplicate rejected.
        ok, info = bm.add_broadcast_template(self.store, "Hello doston!")
        self.assertFalse(ok)
        self.assertIn("pehle se", info)
        bm.add_broadcast_template(self.store, "Dusra")
        bm.add_broadcast_template(self.store, "Teesra")
        # Max 3 — the 4th is rejected.
        ok, info = bm.add_broadcast_template(self.store, "Chautha")
        self.assertFalse(ok)
        self.assertIn("Max 3", info)
        # Over 500 chars rejected, empty rejected.
        ok, info = bm.add_broadcast_template(self.store, "x" * 501)
        self.assertFalse(ok)
        self.assertIn("500", info)
        ok, _ = bm.add_broadcast_template(self.store, "   ")
        self.assertFalse(ok)

    def test_delete_broadcast_template(self):
        bm.add_broadcast_template(self.store, "Ek")
        bm.add_broadcast_template(self.store, "Do")
        self.assertTrue(bm.delete_broadcast_template(self.store, 0))
        self.assertEqual(bm.broadcast_templates(self.store), ["Do"])
        self.assertFalse(bm.delete_broadcast_template(self.store, 5))
        self.assertFalse(bm.delete_broadcast_template(self.store, -1))

    def test_broadcast_templates_backfill_and_roundtrip(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data.pop("broadcast_templates", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path)
        self.assertEqual(bm.broadcast_templates(got), [])
        # A damaged value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["broadcast_templates"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path)
        self.assertEqual(bm.broadcast_templates(got), [])
        # Export/import round-trips the templates.
        bm.add_broadcast_template(self.store, "Hello!")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        self.assertEqual(bm.broadcast_templates(self.store), ["Hello!"])


class TestV1124ScheduleNow(unittest.IsolatedAsyncioTestCase):
    """v1.1.24 (c): schedule "Abhi bhejo" — send one schedule's
    message right now, without touching its due time or last_sent."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        ok, info = bm.add_bot_schedule(self.store, self.bot,
                                       "09:30", "Good morning!")
        assert ok, info
        self.store.set_bot(self.bot)

    async def test_send_schedule_now_sends_and_keeps_due(self):
        client = _FakeMasterClient()
        ok, sent, info = await bm.send_schedule_now(
            client, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 2)
        self.assertIn("2 users ko bhej diya", info)
        self.assertEqual(sorted(u for u, _ in client.sent), [555, 777])
        self.assertTrue(all(t == "Good morning!" for _, t in client.sent))
        # last_sent untouched, enabled untouched — the 60s loop
        # still sends it at its usual time.
        sched = self.bot["schedules"][0]
        self.assertEqual(sched["last_sent"], "")
        self.assertTrue(sched["enabled"])

    async def test_send_schedule_now_paused_still_sends(self):
        bm.toggle_bot_schedule(self.store, self.bot, 0)  # pause
        self.assertFalse(self.bot["schedules"][0]["enabled"])
        client = _FakeMasterClient()
        ok, sent, _ = await bm.send_schedule_now(
            client, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 2)
        # Still paused afterwards — manual send never resumes it.
        self.assertFalse(self.bot["schedules"][0]["enabled"])
        self.assertEqual(self.bot["schedules"][0]["last_sent"], "")

    async def test_send_schedule_now_no_client(self):
        ok, sent, info = await bm.send_schedule_now(
            None, self.store, self.bot, 0)
        self.assertFalse(ok)
        self.assertEqual(sent, 0)
        self.assertIn("OFF", info)

    async def test_send_schedule_now_bad_index(self):
        client = _FakeMasterClient()
        ok, sent, _ = await bm.send_schedule_now(
            client, self.store, self.bot, 9)
        self.assertFalse(ok)
        self.assertEqual(sent, 0)
        self.assertEqual(client.sent, [])

    async def test_send_schedule_now_skips_failures(self):
        client = _FakeMasterClient(fail_uids={777})
        ok, sent, _ = await bm.send_schedule_now(
            client, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 1)
        self.assertEqual(client.sent, [(555, "Good morning!")])


class TestV1124ScheduleNowFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.24 (c): the Schedules screen "Abhi bhejo" button +
    Confirm/Cancel preview, driven through the master harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)

    async def test_abhi_bhejo_button_preview_and_confirm(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback(f"sched:{self.bot['id']}")
            callbacks = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"schednow:{self.bot['id']}:0", callbacks)
            # Tap "Abhi bhejo" — preview with Confirm/Cancel.
            q2 = await h.callback(f"schednow:{self.bot['id']}:0")
            text, kb = q2.message.edited[-1]
            self.assertIn("Abhi bhejo", text)
            self.assertIn("Good morning!", text)
            self.assertIn("1 users ko jayega", text)
            self.assertIn("Next due time nahi badlega", text)
            cbs = _kb_callbacks(kb)
            self.assertIn(f"schednowsend:{self.bot['id']}:0", cbs)
            self.assertIn(f"schednowcancel:{self.bot['id']}", cbs)
            # Cancel goes back to the Schedules screen, nothing sent.
            q3 = await h.callback(f"schednowcancel:{self.bot['id']}")
            self.assertIn("Scheduled messages", q3.message.edited[-1][0])
            # Confirm sends via the child client and reports the count.
            fake = _FakeMasterClient()
            bm.CHILD_CLIENTS[self.bot["id"]] = fake
            try:
                await h.callback(f"schednow:{self.bot['id']}:0")
                q5 = await h.callback(f"schednowsend:{self.bot['id']}:0")
                self.assertIn("1 users ko bhej diya",
                              q5.message.edited[-1][0])
                self.assertEqual(fake.sent, [(555, "Good morning!")])
                # last_sent untouched — still due at its usual time.
                self.assertEqual(self.bot["schedules"][0]["last_sent"],
                                 "")
            finally:
                bm.CHILD_CLIENTS.pop(self.bot["id"], None)

    async def test_abhi_bhejo_paused_schedule_preview_says_so(self):
        bm.toggle_bot_schedule(self.store, self.bot, 0)  # pause
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback(f"schednow:{self.bot['id']}:0")
            text, _kb = q.message.edited[-1]
            self.assertIn("paused hai", text)
            self.assertIn("phir bhi abhi bheja ja sakta hai", text)


class TestV1124BroadcastTemplatesFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.24 (d): the Owner Panel Broadcast templates screen —
    list, Use karo, delete, and save-from-preview, via the harness."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        _make_bot(self.store, owner=111)
        _make_bot(self.store, owner=222)
        bm.add_broadcast_template(self.store, "Namaste doston!")

    async def test_templates_screen_and_use_loads_draft(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel_broadcast")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_bc_templates", cbs)
            self.assertIn("Templates: 1/3", q.message.edited[-1][0])
            q2 = await h.callback("panel_bc_templates")
            text, kb = q2.message.edited[-1]
            self.assertIn("Broadcast templates", text)
            self.assertIn("Namaste doston!", text)
            cbs2 = _kb_callbacks(kb)
            self.assertIn("panel_bc_tpl_use:0", cbs2)
            self.assertIn("panel_bc_tpl_del:0", cbs2)
            # Use karo — loads the draft + shows the typed-flow preview.
            q3 = await h.callback("panel_bc_tpl_use:0")
            text3, kb3 = q3.message.edited[-1]
            self.assertIn("Broadcast preview", text3)
            self.assertIn("Namaste doston!", text3)
            self.assertIn("bc_send", _kb_callbacks(kb3))
            self.assertEqual(h.sess()["pending_broadcast"],
                             "Namaste doston!")

    async def test_delete_template_from_screen(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            await h.callback("panel_bc_templates")
            q = await h.callback("panel_bc_tpl_del:0")
            self.assertEqual(bm.broadcast_templates(self.store), [])
            self.assertIn("koi template nahi",
                          q.message.edited[-1][0].lower())

    async def test_save_template_from_confirm(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            await h.callback("panel_bc_target:all")
            preview = await h.text("Naya announcement!")
            cbs = _kb_callbacks(preview.replied[-1][1])
            self.assertIn("bc_tpl_save", cbs)
            q = await h.callback("bc_tpl_save")
            text, kb = q.message.edited[-1]
            self.assertIn("Template save ho gaya", text)
            self.assertIn("Broadcast preview", text)
            self.assertIn("bc_send", _kb_callbacks(kb))
            self.assertIn("Naya announcement!",
                          bm.broadcast_templates(self.store))
            # Saving the same draft again is a duplicate.
            q2 = await h.callback("bc_tpl_save")
            self.assertIn("pehle se save hai", q2.message.edited[-1][0])


class TestV1125(unittest.TestCase):
    """v1.1.25: Riddle Bot template, Stats AI errors, schedule repeat
    picker, schedule message edit, child-bot typing indicator."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Riddle Bot template -------------------------------------
    def test_riddle_template_is_19th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["riddle"]
        self.assertEqual(tpl["label"], "🧩 Riddle Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"riddle", "paheli", "dimagi"})
        self.assertIn("/riddle", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["riddles"]), 5)

    def test_apply_riddle_template(self):
        self.assertTrue(bm.apply_template(self.bot, "riddle"))
        self.assertEqual(self.bot["riddles"], bm.RIDDLES)
        self.assertEqual(self.bot["commands"]["/riddle"]["text"],
                         bm.RIDDLES[0])
        self.assertEqual(self.bot["keywords"]["paheli"],
                         "🧩 Paheli sunna hai? /riddle likho — ek dimagi paheli suno!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_riddles(self):
        bm.apply_template(self.bot, "riddle")
        self.assertEqual(len(self.bot["riddles"]), 5)
        bm.apply_template(self.bot, "story")
        self.assertEqual(self.bot["riddles"], [])
        self.assertEqual(len(self.bot["stories"]), 5)

    def test_riddle_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "riddle")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/riddle", 555)["text"],
            bm.RIDDLES[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/riddle", 555)["text"],
            bm.RIDDLES[1])
        # Wraps around after the 5th riddle.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/riddle", 555)["text"],
            bm.RIDDLES[0])

    def test_riddle_falls_through_without_list(self):
        self.bot["commands"]["/riddle"] = {
            "text": "Fixed paheli yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/riddle", 555)
        self.assertEqual(r["text"], "Fixed paheli yahan")

    def test_riddle_keywords_route(self):
        bm.apply_template(self.bot, "riddle")
        r = bm.route_child_message(self.bot, "paheli sunao", 555)
        self.assertIn("/riddle", r["text"])
        r = bm.route_child_message(self.bot, "dimagi", 555)
        self.assertIn("/riddle", r["text"])

    def test_riddle_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("riddles", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["riddles"], [])
        # A damaged riddles value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["riddles"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["riddles"], [])

    def test_riddle_export_import_roundtrip(self):
        bm.apply_template(self.bot, "riddle")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["riddles"], bm.RIDDLES)

    # -- (b) Stats — AI errors count ---------------------------------
    def test_ai_errors_total_and_record(self):
        self.assertEqual(bm.ai_errors_total(self.bot), 0)
        bm.record_ai_error_count(self.bot)
        bm.record_ai_error_count(self.bot)
        self.assertEqual(bm.ai_errors_total(self.bot), 2)
        # A damaged stored value reads as 0, then restarts at 1.
        self.bot["ai_errors"] = "nope"
        self.assertEqual(bm.ai_errors_total(self.bot), 0)
        bm.record_ai_error_count(self.bot)
        self.assertEqual(self.bot["ai_errors"], 1)

    def test_stats_screen_and_export_show_ai_errors(self):
        self.bot["ai_replies"] = 3
        self.bot["ai_errors"] = 2
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("AI replies: 3", text)
        self.assertIn("AI errors: 2", text)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn("AI replies: 3", export)
        self.assertIn("AI errors: 2", export)

    def test_reset_stats_zeroes_ai_errors(self):
        self.bot["ai_replies"] = 5
        self.bot["ai_errors"] = 4
        self.bot["msg_count"] = 9
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["ai_errors"], 0)
        self.assertEqual(got["ai_replies"], 0)
        self.assertEqual(got["msg_count"], 0)

    def test_ai_errors_backfill_and_roundtrip(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("ai_errors", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["ai_errors"], 0)
        # Round-trip keeps a real count.
        self.bot["ai_errors"] = 7
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["ai_errors"], 7)

    # -- (c) Schedule repeat picker ----------------------------------
    def test_new_schedule_defaults_daily(self):
        ok, _ = bm.add_bot_schedule(self.store, self.bot,
                                    "09:30", "Good morning!")
        self.assertTrue(ok)
        sched = self.bot["schedules"][0]
        self.assertEqual(sched["repeat"], "daily")
        self.assertEqual(bm.schedule_repeat_label(sched), "Daily")

    def test_set_schedule_repeat_ok_and_bad(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        ok, info = bm.set_bot_schedule_repeat(
            self.store, self.bot, 0, "weekend")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["repeat"], "weekend")
        self.assertEqual(
            bm.schedule_repeat_label(self.bot["schedules"][0]),
            "Weekend")
        # Unknown repeat + bad index are rejected, value untouched.
        # ("monthly" was the invalid value here before v1.1.31 made
        # it a real repeat, "yearly" before v1.1.34 — "hourly" is
        # still invalid.)
        ok, _ = bm.set_bot_schedule_repeat(
            self.store, self.bot, 0, "hourly")
        self.assertFalse(ok)
        ok, _ = bm.set_bot_schedule_repeat(
            self.store, self.bot, 5, "weekdays")
        self.assertFalse(ok)
        self.assertEqual(self.bot["schedules"][0]["repeat"], "weekend")
        # Weekdays label too.
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        self.assertEqual(
            bm.schedule_repeat_label(self.bot["schedules"][0]),
            "Weekdays")

    def test_repeat_due_weekdays_and_weekend(self):
        # 2026-12-07 is a Monday, 2026-12-12 a Saturday, 2026-12-13
        # a Sunday. All at 09:30 IST (04:00 UTC).
        monday = datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc)
        saturday = datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc)
        sunday = datetime(2026, 12, 13, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(bm.schedule_repeat_due(
            {"repeat": "daily"}, monday.astimezone(bm.IST)))
        self.assertTrue(bm.schedule_repeat_due(
            {"repeat": "weekdays"}, monday.astimezone(bm.IST)))
        self.assertFalse(bm.schedule_repeat_due(
            {"repeat": "weekend"}, monday.astimezone(bm.IST)))
        self.assertFalse(bm.schedule_repeat_due(
            {"repeat": "weekdays"}, saturday.astimezone(bm.IST)))
        self.assertTrue(bm.schedule_repeat_due(
            {"repeat": "weekend"}, saturday.astimezone(bm.IST)))
        self.assertFalse(bm.schedule_repeat_due(
            {"repeat": "weekdays"}, sunday.astimezone(bm.IST)))
        self.assertTrue(bm.schedule_repeat_due(
            {"repeat": "weekend"}, sunday.astimezone(bm.IST)))
        # Missing / damaged repeat reads as daily — never blocks.
        # ("monthly" was the damaged value here before v1.1.31 made
        # it a real repeat, "yearly" before v1.1.34 — "hourly" is
        # still invalid.)
        self.assertTrue(bm.schedule_repeat_due(
            {}, monday.astimezone(bm.IST)))
        self.assertTrue(bm.schedule_repeat_due(
            {"repeat": "hourly"}, saturday.astimezone(bm.IST)))

    def test_due_schedules_honour_repeat(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Daily msg")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Weekday msg")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Weekend msg")
        bm.set_bot_schedule_repeat(self.store, self.bot, 1, "weekdays")
        bm.set_bot_schedule_repeat(self.store, self.bot, 2, "weekend")
        monday = datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc)
        saturday = datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc)
        due_mon = [s["text"] for _b, s in
                   bm.due_schedules(self.store, monday)]
        self.assertEqual(due_mon, ["Daily msg", "Weekday msg"])
        due_sat = [s["text"] for _b, s in
                   bm.due_schedules(self.store, saturday)]
        self.assertEqual(due_sat, ["Daily msg", "Weekend msg"])

    def test_schedule_repeat_backfill_and_roundtrip(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["repeat"], "weekdays")
        # A schedule without a repeat flag backfills to daily.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["schedules"][0].pop("repeat", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["repeat"], "daily")
        # A damaged repeat backfills to daily too. ("monthly"
        # was the damaged value here before v1.1.31 made it a real
        # repeat, "yearly" before v1.1.34 — "hourly" is still
        # invalid.)
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["schedules"][0]["repeat"] = "hourly"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["repeat"], "daily")

    def test_schedules_screen_and_kb_show_repeat_and_edit(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekend")
        nav = bm.NavStack()
        nav.push("schedules", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Weekend", text)
        self.assertIn("▶️ active", text)
        cbs = _kb_callbacks(kb)
        self.assertIn(f"schededit:{self.bot['id']}:0", cbs)
        self.assertIn(f"schedrep:{self.bot['id']}:0:daily", cbs)
        self.assertIn(f"schedrep:{self.bot['id']}:0:weekdays", cbs)
        self.assertIn(f"schedrep:{self.bot['id']}:0:weekend", cbs)

    # -- (d) Schedule message edit -----------------------------------
    def test_edit_schedule_text_ok_and_validation(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Purana")
        ok, info = bm.edit_bot_schedule_text(
            self.store, self.bot, 0, "Naya message!")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["text"], "Naya message!")
        # Empty + too-long are rejected, text untouched.
        ok, _ = bm.edit_bot_schedule_text(self.store, self.bot, 0, "   ")
        self.assertFalse(ok)
        ok, msg = bm.edit_bot_schedule_text(
            self.store, self.bot, 0, "x" * (bm.MAX_SCHEDULE_TEXT_LEN + 1))
        self.assertFalse(ok)
        self.assertIn(str(bm.MAX_SCHEDULE_TEXT_LEN), msg)
        ok, _ = bm.edit_bot_schedule_text(self.store, self.bot, 5, "Hi")
        self.assertFalse(ok)
        self.assertEqual(self.bot["schedules"][0]["text"], "Naya message!")

    def test_edit_keeps_time_last_sent_enabled_repeat(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Purana")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        bm.toggle_bot_schedule(self.store, self.bot, 0)  # pause
        self.bot["schedules"][0]["last_sent"] = "2026-12-09"
        ok, _ = bm.edit_bot_schedule_text(
            self.store, self.bot, 0, "Naya message!")
        self.assertTrue(ok)
        sched = self.bot["schedules"][0]
        self.assertEqual(sched["text"], "Naya message!")
        self.assertEqual(sched["time"], "09:30")
        self.assertEqual(sched["last_sent"], "2026-12-09")
        self.assertFalse(sched["enabled"])
        self.assertEqual(sched["repeat"], "weekdays")


class TestV1125ScheduleRepeatFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.25 (c): the repeat picker on the Schedules screen —
    tap Weekdays, it sticks and the screen shows it."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)

    async def test_repeat_picker_flow(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"sched:{self.bot['id']}")
            text, kb = q.message.edited[-1]
            self.assertIn("Daily", text)
            cbs = _kb_callbacks(kb)
            self.assertIn(f"schedrep:{self.bot['id']}:0:weekdays", cbs)
            # Tap Weekdays — saved, screen re-renders with it.
            q2 = await h.callback(f"schedrep:{self.bot['id']}:0:weekdays")
            text2, _kb2 = q2.message.edited[-1]
            self.assertIn("Weekdays", text2)
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["repeat"], "weekdays")
            # Tap Weekend — switches again, Daily back is possible.
            q3 = await h.callback(f"schedrep:{self.bot['id']}:0:weekend")
            self.assertIn("Weekend", q3.message.edited[-1][0])
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["repeat"], "weekend")


class TestV1125ScheduleEditFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.25 (d): the ✏️ button per schedule opens the edit flow —
    new text saves, only the text changes, list re-renders."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Purana message")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        self.store.set_bot(self.bot)

    async def test_schedule_edit_flow(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"sched:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"schededit:{self.bot['id']}:0", cbs)
            # Tap ✏️ — edit prompt shows the current message.
            q2 = await h.callback(f"schededit:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "sched_edit")
            self.assertEqual(h.sess()["sched_idx"], 0)
            self.assertIn("Purana message", q2.message.edited[-1][0])
            # Too-long text is rejected, mode stays for a retry.
            msg = await h.text("x" * (bm.MAX_SCHEDULE_TEXT_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "sched_edit")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["text"], "Purana message")
            # A good edit saves and the list re-renders.
            msg2 = await h.text("Naya subah wala message! 🌞")
            self.assertTrue(any("Schedule message badal gaya" in t
                                for t, _ in msg2.replied))
            self.assertEqual(h.sess()["mode"], "idle")
            sched = self.store.get_bot(self.bot["id"])["schedules"][0]
            self.assertEqual(sched["text"], "Naya subah wala message! 🌞")
            # Time, repeat and enabled are untouched.
            self.assertEqual(sched["time"], "09:30")
            self.assertEqual(sched["repeat"], "weekdays")
            self.assertTrue(sched["enabled"])
            self.assertEqual(sched["last_sent"], "")
            # The reply re-renders the list with the new text.
            self.assertTrue(any("Naya subah wala message!" in t
                                for t, _ in msg2.replied))


class TestV1125ChildTyping(unittest.IsolatedAsyncioTestCase):
    """v1.1.25 (e): the child bot shows typing before an AI-chat call
    (DM + group), never for keywords/commands/fallbacks, and a
    typing failure never blocks the reply. An AI error also counts
    in ai_errors (feature b, end-to-end here)."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        self._old_ai_reply = bm._child_ai_reply
        bm.STORE = self.store
        bm.SESSIONS = {}
        bm._AI_DAILY_COUNTS.clear()
        self.master = _FakeMasterClient()
        bm.MASTER_CLIENT = self.master
        self.client = _FakeClient()

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master
        bm._child_ai_reply = self._old_ai_reply
        bm._AI_DAILY_COUNTS.clear()

    async def _route(self):
        app = Client("t-child-v1125", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChat:
        def __init__(self, cid, ctype):
            self.id = cid
            self.type = ctype

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text, chat=None):
            self.from_user = TestV1125ChildTyping._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.chat = chat
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    def _ai_errors(self):
        return self.store.get_bot(self.bot["id"]).get("ai_errors", 0)

    async def test_typing_sent_before_successful_ai_reply(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(self.client, msg)
        self.assertIn("AI jawab 🙂", msg.replied)
        self.assertEqual(self.client.actions, [(555, "typing")])

    async def test_typing_sent_in_group_ai_chat(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return "Group AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal group",
            chat=self._FakeChat(-100123, "group"))
        await route(self.client, msg)
        self.assertIn("Group AI jawab 🙂", msg.replied)
        # Typing goes to the GROUP chat id, not the user id.
        self.assertEqual(self.client.actions, [(-100123, "typing")])

    async def test_typing_sent_and_error_counted_when_ai_fails(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return None  # AI call failed

        bm._child_ai_reply = fake_ai
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(self.client, msg)
        self.assertIn(bm.AI_OFF_FALLBACK, msg.replied)
        self.assertEqual(self.client.actions, [(555, "typing")])
        self.assertEqual(self._ai_errors(), 1)

    async def test_no_typing_for_keyword_command_ai_off_no_key(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai
        route = await self._route()
        # Keyword reply: no typing, no AI call.
        msg = self._FakeChildMsg(
            555, "Rahul", "hi there",
            chat=self._FakeChat(555, "private"))
        await route(self.client, msg)
        self.assertIn("Hiee! 🙂", msg.replied)
        self.assertEqual(self.client.actions, [])
        # Command reply: no typing.
        msg = self._FakeChildMsg(
            555, "Rahul", "/start",
            chat=self._FakeChat(555, "private"))
        await route(self.client, msg)
        self.assertEqual(self.client.actions, [])
        # AI-off fallback: no typing.
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        msg = self._FakeChildMsg(
            555, "Rahul", "koi sawal",
            chat=self._FakeChat(555, "private"))
        await route(self.client, msg)
        self.assertIn(bm.AI_OFF_FALLBACK, msg.replied)
        self.assertEqual(self.client.actions, [])
        # No per-bot key: no typing, no AI call, no error count.
        bm.set_bot_ai_enabled(self.store, self.bot, True)
        self.bot["ai_keys"] = {}
        self.store.set_bot(self.bot)
        msg = self._FakeChildMsg(
            111, "Owner", "sawal 1",
            chat=self._FakeChat(111, "private"))
        await route(self.client, msg)
        self.assertEqual(self.client.actions, [])
        self.assertEqual(self._ai_errors(), 0)

    async def test_typing_failure_never_blocks_reply(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_ai(bot, user_text, store):
            return "AI jawab 🙂"

        bm._child_ai_reply = fake_ai

        class _FailingClient(_FakeClient):
            async def send_chat_action(self, chat_id, action, **_kw):
                raise RuntimeError("typing failed")

        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(_FailingClient(), msg)
        self.assertIn("AI jawab 🙂", msg.replied)


class TestV1126(unittest.TestCase):
    """v1.1.26: Health Bot template, commands menu sync, keyword
    {name} placeholder, Owner Panel recent AI errors, Stats DM/group
    split."""

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Health Bot template -------------------------------------
    def test_health_template_is_20th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["health"]
        self.assertEqual(tpl["label"], "🏋️ Health Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"sehat", "health", "exercise", "yoga"})
        self.assertIn("/workout", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["health_tips"]), 5)

    def test_apply_health_template(self):
        self.assertTrue(bm.apply_template(self.bot, "health"))
        self.assertEqual(self.bot["health_tips"], bm.HEALTH_TIPS)
        self.assertEqual(self.bot["commands"]["/workout"]["text"],
                         bm.HEALTH_TIPS[0])
        self.assertEqual(self.bot["keywords"]["yoga"],
                         "🧘 Yoga se tan-man dono fit rehte hain — /workout likho, aaj ki tip suno!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_health_tips(self):
        bm.apply_template(self.bot, "health")
        self.assertEqual(len(self.bot["health_tips"]), 5)
        bm.apply_template(self.bot, "riddle")
        self.assertEqual(self.bot["health_tips"], [])
        self.assertEqual(len(self.bot["riddles"]), 5)

    def test_workout_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "health")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/workout", 555)["text"],
            bm.HEALTH_TIPS[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/workout", 555)["text"],
            bm.HEALTH_TIPS[1])
        # Wraps around after the 5th tip.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/workout", 555)["text"],
            bm.HEALTH_TIPS[0])

    def test_workout_falls_through_without_list(self):
        self.bot["commands"]["/workout"] = {
            "text": "Fixed tip yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/workout", 555)
        self.assertEqual(r["text"], "Fixed tip yahan")

    def test_health_keywords_route(self):
        bm.apply_template(self.bot, "health")
        r = bm.route_child_message(self.bot, "sehat kaise rakhe", 555)
        self.assertIn("/workout", r["text"])
        r = bm.route_child_message(self.bot, "yoga", 555)
        self.assertIn("/workout", r["text"])

    def test_health_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("health_tips", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["health_tips"], [])
        # A damaged health_tips value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["health_tips"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["health_tips"], [])

    def test_health_export_import_roundtrip(self):
        bm.apply_template(self.bot, "health")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["health_tips"], bm.HEALTH_TIPS)

    # -- (b) Commands menu sync --------------------------------------
    def test_build_child_menu_commands_base_only(self):
        menu = bm.build_child_menu_commands(self.bot)
        self.assertEqual([c for c, _ in menu],
                         ["/start", "/help", "/about", "/feedback",
                          "/rules", "/id", "/time"])
        descs = dict(menu)
        self.assertEqual(descs["/start"], "Bot start karo")
        self.assertEqual(descs["/id"], "Apni ID dekho")
        # (v1.1.33) /time is the 7th base menu command.
        self.assertEqual(descs["/time"], "Aaj ki date aur time")

    def test_build_child_menu_commands_adds_template_and_custom(self):
        bm.apply_template(self.bot, "health")
        bm.add_bot_custom_command(self.store, self.bot,
                                  "/mera", "Mera custom jawab")
        menu = bm.build_child_menu_commands(self.bot)
        cmds = [c for c, _ in menu]
        self.assertEqual(cmds[:7],
                         ["/start", "/help", "/about", "/feedback",
                          "/rules", "/id", "/time"])
        self.assertIn("/workout", cmds)
        self.assertIn("/mera", cmds)
        # Base commands are never duplicated by the template.
        self.assertEqual(len(cmds), len(set(cmds)))
        descs = dict(menu)
        self.assertEqual(descs["/mera"], "Mera custom jawab")

    def test_build_child_menu_commands_truncates_description(self):
        self.bot["custom_commands"] = {
            "/lamba": ("Pehli line bahut lambi hai jo menu me nahi "
                       "aani chahiye poori\nDoosri line")}
        menu = bm.build_child_menu_commands(self.bot)
        descs = dict(menu)
        self.assertEqual(len(descs["/lamba"]), 32)
        self.assertTrue(
            descs["/lamba"].startswith("Pehli line bahut lambi hai"))
        # An empty reply still gets a description.
        self.bot["custom_commands"] = {"/khaali": ""}
        descs = dict(bm.build_child_menu_commands(self.bot))
        self.assertEqual(descs["/khaali"], "Bot command")

    def test_manage_kb_has_sync_button(self):
        cbs = _kb_callbacks(bm.manage_kb(self.bot))
        self.assertIn(f"syncmenu:{self.bot['id']}", cbs)

    # -- (c) Keyword {name} placeholder ------------------------------
    def test_fill_name_placeholder(self):
        self.assertEqual(
            bm.fill_name_placeholder("Hiee {name}! 🙂", "Rahul"),
            "Hiee Rahul! 🙂")
        self.assertEqual(
            bm.fill_name_placeholder("Hiee {name}! 🙂", ""),
            "Hiee dost! 🙂")
        self.assertEqual(
            bm.fill_name_placeholder("Hiee {name}! 🙂", "  "),
            "Hiee dost! 🙂")
        # No placeholder: exactly as-is.
        self.assertEqual(
            bm.fill_name_placeholder("Bas aise hi 🙂", "Rahul"),
            "Bas aise hi 🙂")
        # Unknown placeholders are left as-is; only {name} changes.
        self.assertEqual(
            bm.fill_name_placeholder("{name} ko {xyz} do", "Rahul"),
            "Rahul ko {xyz} do")
        # Every {name} is replaced, not just the first.
        self.assertEqual(
            bm.fill_name_placeholder("{name} aur {name}", "Rahul"),
            "Rahul aur Rahul")

    def test_keyword_reply_substitutes_name(self):
        self.bot["keywords"] = {"hi": "Hiee {name}! Kaise ho? 🙂"}
        r = bm.route_child_message(self.bot, "hi there", 555,
                                   user_name="Rahul")
        self.assertEqual(r["text"], "Hiee Rahul! Kaise ho? 🙂")

    def test_keyword_multi_reply_substitutes_name(self):
        # Every alternative carries {name}, so the random pick
        # always substitutes — no flakiness.
        self.bot["keywords"] = {
            "hi": "Hiee {name}! 🙂 // Helloo {name}! 👋 // Namaste {name} 🙏"}
        for _ in range(10):
            r = bm.route_child_message(self.bot, "hi", 555,
                                       user_name="Rahul")
            self.assertIn("Rahul", r["text"])
            self.assertNotIn("{name}", r["text"])

    def test_keyword_reply_without_name_unchanged(self):
        self.bot["keywords"] = {"hi": "Hiee! Kaise ho? 🙂"}
        r = bm.route_child_message(self.bot, "hi", 555,
                                   user_name="Rahul")
        self.assertEqual(r["text"], "Hiee! Kaise ho? 🙂")

    def test_keyword_reply_unknown_placeholder_left_as_is(self):
        self.bot["keywords"] = {"hi": "Hiee {xyz}! 🙂"}
        r = bm.route_child_message(self.bot, "hi", 555,
                                   user_name="Rahul")
        self.assertEqual(r["text"], "Hiee {xyz}! 🙂")

    def test_keyword_reply_empty_name_reads_dost(self):
        self.bot["keywords"] = {"hi": "Hiee {name}! 🙂"}
        r = bm.route_child_message(self.bot, "hi", 555, user_name="")
        self.assertEqual(r["text"], "Hiee dost! 🙂")

    # -- (d) Recent AI errors ----------------------------------------
    def test_record_ai_error_caps_at_five_newest_first(self):
        for i in range(7):
            bm.record_ai_error(self.store, self.bot, f"error {i}")
        entries = self.store.data["recent_ai_errors"]
        self.assertEqual(len(entries), 5)
        self.assertEqual(entries[0]["error"], "error 6")
        self.assertEqual(entries[-1]["error"], "error 2")
        self.assertEqual(entries[0]["bot"], "Test Bot")
        self.assertIn("IST", entries[0]["time"])

    def test_record_ai_error_truncates_to_80(self):
        long_err = "x" * 200
        bm.record_ai_error(self.store, self.bot, long_err)
        entry = self.store.data["recent_ai_errors"][0]
        self.assertEqual(len(entry["error"]), 80)
        self.assertEqual(entry["error"], "x" * 80)

    def test_recent_ai_errors_text_empty_and_lines(self):
        self.assertIn("koi AI error nahi",
                      bm.recent_ai_errors_text(self.store))
        bm.record_ai_error(self.store, self.bot, "AI error 429")
        text = bm.recent_ai_errors_text(self.store)
        self.assertIn("Recent AI errors", text)
        self.assertIn("Test Bot", text)
        self.assertIn("AI error 429", text)

    def test_recent_ai_errors_backfill_and_roundtrip(self):
        # A damaged value is reset to empty on load.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["recent_ai_errors"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        loaded = bm.Store(self.path)
        self.assertEqual(loaded.data["recent_ai_errors"], [])
        # A real entry round-trips through export/import.
        bm.record_ai_error(self.store, self.bot, "AI error 429")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        entries = self.store.data["recent_ai_errors"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["error"], "AI error 429")

    # -- (e) Stats — DM vs group split -------------------------------
    def test_record_bot_message_dm_group_split(self):
        bm.record_bot_message(self.bot, "hi")
        bm.record_bot_message(self.bot, "hello", is_group=True)
        bm.record_bot_message(self.bot, "/start", is_group=True)
        self.assertEqual(self.bot["msg_count"], 3)
        self.assertEqual(self.bot["dm_msgs"], 1)
        self.assertEqual(self.bot["group_msgs"], 2)
        # A damaged stored value reads as 0, then restarts at 1.
        self.bot["dm_msgs"] = "nope"
        self.assertEqual(bm.dm_msgs_total(self.bot), 0)
        bm.record_bot_message(self.bot, "hi")
        self.assertEqual(self.bot["dm_msgs"], 1)
        self.bot["group_msgs"] = "nope"
        self.assertEqual(bm.group_msgs_total(self.bot), 0)
        bm.record_bot_message(self.bot, "hi", is_group=True)
        self.assertEqual(self.bot["group_msgs"], 1)

    def test_stats_screen_and_export_show_dm_group(self):
        self.bot["msg_count"] = 5
        self.bot["dm_msgs"] = 3
        self.bot["group_msgs"] = 2
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("DM: 3 • Group: 2", text)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn("DM: 3 • Group: 2", export)

    def test_reset_stats_zeroes_dm_group(self):
        self.bot["msg_count"] = 9
        self.bot["dm_msgs"] = 6
        self.bot["group_msgs"] = 3
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["dm_msgs"], 0)
        self.assertEqual(got["group_msgs"], 0)
        self.assertEqual(got["msg_count"], 0)

    def test_dm_group_backfill_and_roundtrip(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("dm_msgs", None)
        b.pop("group_msgs", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["dm_msgs"], 0)
        self.assertEqual(got["group_msgs"], 0)
        # Round-trip keeps real counts.
        self.bot["dm_msgs"] = 4
        self.bot["group_msgs"] = 7
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["dm_msgs"], 4)
        self.assertEqual(got["group_msgs"], 7)


class TestV1126Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.26 flows: the menu-sync button through the master
    harness, the Owner Panel recent-errors screen, and DM/group
    counting + recent-error recording through the child _route
    handler."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee {name}! 🙂"}
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        self._old_chain = bm.child_ai_chain_reply
        bm.STORE = self.store
        bm.SESSIONS = {}
        bm._AI_DAILY_COUNTS.clear()
        self.master = _FakeMasterClient()
        bm.MASTER_CLIENT = self.master

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master
        bm.child_ai_chain_reply = self._old_chain
        bm._AI_DAILY_COUNTS.clear()
        bm.CHILD_CLIENTS.pop(self.bot["id"], None)

    class _FakeSyncClient:
        """Stands in for a live child client: records set_bot_commands
        calls, or fails on demand with a real error."""

        def __init__(self, fail=False):
            self.commands = None
            self.fail = fail

        async def set_bot_commands(self, commands, **_kw):
            if self.fail:
                raise RuntimeError("Telegram boomerang")
            self.commands = list(commands)

    async def _route(self):
        app = Client("t-child-v1126", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChat:
        def __init__(self, cid, ctype):
            self.id = cid
            self.type = ctype

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text, chat=None):
            self.from_user = TestV1126Flows._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.chat = chat
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    def _bot(self):
        return self.store.get_bot(self.bot["id"])

    # -- (b) menu sync, helper level ---------------------------------
    async def test_sync_menu_ok_sends_base_and_custom(self):
        self.bot["on"] = True
        bm.add_bot_custom_command(self.store, self.bot,
                                  "/mera", "Mera custom jawab")
        fake = self._FakeSyncClient()
        ok, info = await bm.sync_child_commands_menu(
            fake, self.store, self.bot)
        self.assertTrue(ok, info)
        self.assertIn("Menu sync ho gaya", info)
        cmds = [c.command for c in fake.commands]
        self.assertEqual(cmds[:6],
                         ["/start", "/help", "/about", "/feedback",
                          "/rules", "/id"])
        self.assertIn("/mera", cmds)
        self.assertIn("commands menu sync kiya",
                      [e["event"] for e in self._bot()["log"]])

    async def test_sync_menu_off_bot_says_on_karo(self):
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        fake = self._FakeSyncClient()
        ok, info = await bm.sync_child_commands_menu(
            fake, self.store, self.bot)
        self.assertFalse(ok)
        self.assertIn("pehle On karo", info)
        self.assertIsNone(fake.commands)

    async def test_sync_menu_no_client_asks_for_restart(self):
        self.bot["on"] = True
        self.store.set_bot(self.bot)
        ok, info = await bm.sync_child_commands_menu(
            None, self.store, self.bot)
        self.assertFalse(ok)
        self.assertIn("Restart", info)

    async def test_sync_menu_failing_client_reports_real_error(self):
        self.bot["on"] = True
        self.store.set_bot(self.bot)
        fake = self._FakeSyncClient(fail=True)
        ok, info = await bm.sync_child_commands_menu(
            fake, self.store, self.bot)
        self.assertFalse(ok)
        self.assertIn("Telegram boomerang", info)

    # -- (b) menu sync, master-harness flow --------------------------
    async def test_syncmenu_button_reports_success(self):
        self.bot["on"] = True
        self.store.set_bot(self.bot)
        fake = self._FakeSyncClient()
        bm.CHILD_CLIENTS[self.bot["id"]] = fake
        async with _MasterHarness(self.store, user_id=111) as h:
            q = await h.callback(f"syncmenu:{self.bot['id']}")
            text, kb = q.message.edited[-1]
            self.assertIn("Menu sync ho gaya", text)
            self.assertIsNotNone(fake.commands)
            # Still on the manage screen after syncing.
            self.assertIn(f"syncmenu:{self.bot['id']}",
                          _kb_callbacks(kb))

    async def test_syncmenu_button_off_bot_says_on_karo(self):
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=111) as h:
            q = await h.callback(f"syncmenu:{self.bot['id']}")
            self.assertIn("pehle On karo", q.message.edited[-1][0])

    # -- (d) Owner Panel recent-errors screen ------------------------
    async def test_panel_ai_errors_button_and_screen(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_ai_errors", cbs)
            q2 = await h.callback("panel_ai_errors")
            text, _kb = q2.message.edited[-1]
            self.assertIn("Recent AI errors", text)
            self.assertIn("koi AI error nahi", text)
            # With a recorded error, the screen shows it.
            bm.record_ai_error(self.store, self.bot, "AI error 429")
            q3 = await h.callback("panel_ai_errors")
            text3, _kb3 = q3.message.edited[-1]
            self.assertIn("AI error 429", text3)
            self.assertIn("Test Bot", text3)

    # -- (e) DM/group split through the child route ------------------
    async def test_route_counts_dm_and_group(self):
        self.bot["ai_chat"] = False
        self.store.set_bot(self.bot)
        route = await self._route()
        dm = self._FakeChildMsg(
            555, "Rahul", "hello",
            chat=self._FakeChat(555, "private"))
        await route(self.master, dm)
        dm2 = self._FakeChildMsg(
            555, "Rahul", "hello again",
            chat=self._FakeChat(555, "private"))
        await route(self.master, dm2)
        grp = self._FakeChildMsg(
            555, "Rahul", "hello group",
            chat=self._FakeChat(-100123, "group"))
        await route(self.master, grp)
        bot = self._bot()
        self.assertEqual(bot["msg_count"], 3)
        self.assertEqual(bot["dm_msgs"], 2)
        self.assertEqual(bot["group_msgs"], 1)

    async def test_keyword_name_placeholder_end_to_end(self):
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "hi there",
            chat=self._FakeChat(555, "private"))
        await route(self.master, msg)
        self.assertIn("Hiee Rahul! 🙂", msg.replied)

    # -- (d) recent AI errors through the child route ----------------
    async def test_ai_failure_records_recent_error(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_chain(bot, messages, user_text="", store=None):
            return None, "AI error 429: rate limit, try again later"

        bm.child_ai_chain_reply = fake_chain
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(self.master, msg)
        self.assertIn(bm.AI_OFF_FALLBACK, msg.replied)
        self.assertEqual(self._bot()["ai_errors"], 1)
        entries = self.store.data["recent_ai_errors"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["bot"], "Test Bot")
        self.assertIn("429", entries[0]["error"])

    async def test_ai_failure_error_truncated_in_entry(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_chain(bot, messages, user_text="", store=None):
            return None, "E" * 200

        bm.child_ai_chain_reply = fake_chain
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(self.master, msg)
        entries = self.store.data["recent_ai_errors"]
        self.assertEqual(len(entries[0]["error"]), 80)

    async def test_ai_success_records_no_error(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testownerkey1")

        async def fake_chain(bot, messages, user_text="", store=None):
            return "AI jawab 🙂", None

        bm.child_ai_chain_reply = fake_chain
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(self.master, msg)
        self.assertIn("AI jawab 🙂", msg.replied)
        self.assertEqual(self._bot()["ai_errors"], 0)
        self.assertEqual(self.store.data["recent_ai_errors"], [])

    async def test_no_key_records_no_error(self):
        # No per-bot key: the route answers without any AI call, so
        # neither the error count nor the recent-errors list moves.
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "sawal 1",
            chat=self._FakeChat(555, "private"))
        await route(self.master, msg)
        self.assertEqual(self._bot()["ai_errors"], 0)
        self.assertEqual(self.store.data["recent_ai_errors"], [])


class TestV1127(unittest.TestCase):
    """v1.1.27: Birthday Bot template, Stats peak hour, per-bot
    broadcast DM/Groups targets, Owner Panel Sab bots On/Off,
    {date} {time} placeholders (IST)."""

    # Fixed instant: 09 Dec 2026, 09:21 UTC = 14:51 IST.
    NOW_UTC = datetime(2026, 12, 9, 9, 21, tzinfo=timezone.utc)
    NOW_EPOCH = NOW_UTC.timestamp()
    HOUR_20 = datetime(2026, 12, 9, 14, 30, tzinfo=timezone.utc)
    HOUR_09 = datetime(2026, 12, 9, 3, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Birthday Bot template -----------------------------------
    def test_birthday_template_is_21st(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["birthday"]
        self.assertEqual(tpl["label"], "🎂 Birthday Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"birthday", "janmdin"})
        self.assertIn("/birthday", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["birthday_wishes"]), 5)

    def test_apply_birthday_template(self):
        self.assertTrue(bm.apply_template(self.bot, "birthday"))
        self.assertEqual(self.bot["birthday_wishes"],
                         bm.BIRTHDAY_WISHES)
        self.assertEqual(self.bot["commands"]["/birthday"]["text"],
                         bm.BIRTHDAY_WISHES[0])
        self.assertEqual(
            self.bot["keywords"]["janmdin"],
            "🎂 Janmdin ki shubhkamnayein chahiye? /birthday likho — aaj ka din khaas banao! 🎉")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_birthday_wishes(self):
        bm.apply_template(self.bot, "birthday")
        self.assertEqual(len(self.bot["birthday_wishes"]), 5)
        bm.apply_template(self.bot, "health")
        self.assertEqual(self.bot["birthday_wishes"], [])
        self.assertEqual(len(self.bot["health_tips"]), 5)

    def test_birthday_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "birthday")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/birthday", 555)["text"],
            bm.BIRTHDAY_WISHES[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/birthday", 555)["text"],
            bm.BIRTHDAY_WISHES[1])
        # Wraps around after the 5th wish.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/birthday", 555)["text"],
            bm.BIRTHDAY_WISHES[0])

    def test_birthday_falls_through_without_list(self):
        self.bot["commands"]["/birthday"] = {
            "text": "Fixed wish yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/birthday", 555)
        self.assertEqual(r["text"], "Fixed wish yahan")

    def test_birthday_keywords_route(self):
        bm.apply_template(self.bot, "birthday")
        r = bm.route_child_message(self.bot, "birthday hai aaj", 555)
        self.assertIn("/birthday", r["text"])
        r = bm.route_child_message(self.bot, "janmdin", 555)
        self.assertIn("/birthday", r["text"])

    def test_birthday_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("birthday_wishes", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["birthday_wishes"], [])
        # A damaged birthday_wishes value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["birthday_wishes"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["birthday_wishes"], [])

    def test_birthday_export_import_roundtrip(self):
        bm.apply_template(self.bot, "birthday")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["birthday_wishes"], bm.BIRTHDAY_WISHES)

    # -- (b) Stats — peak hour (merged v1.1.28: hour_counts is now
    # the single source of truth for both hour lines) --------------
    def test_record_bot_message_ticks_hour_counts(self):
        for _ in range(3):
            bm.record_bot_message(self.bot, "hi", now=self.HOUR_20)
        bm.record_bot_message(self.bot, "hi", now=self.HOUR_09)
        self.assertEqual(self.bot["msg_count"], 4)
        self.assertEqual(self.bot["hour_counts"][20], 3)
        self.assertEqual(self.bot["hour_counts"][9], 1)
        self.assertEqual(sum(self.bot["hour_counts"]), 4)
        # Peak hour reads the same buckets as busiest hour now.
        self.assertEqual(bm.peak_hour(self.bot), (20, 3))
        self.assertEqual(bm.busiest_hour(self.bot), 20)
        self.assertEqual(bm.peak_hour_text(self.bot),
                         "Peak hour: 20:00–21:00 (3 msgs)")
        # The merged field is gone — no second bucket list.
        self.assertNotIn("hour_msgs", self.bot)

    def test_peak_hour_none_when_empty(self):
        self.assertIsNone(bm.peak_hour(self.bot))
        self.assertEqual(bm.peak_hour_text(self.bot), "")

    def test_peak_hour_ties_go_earliest(self):
        self.bot["hour_counts"][5] = 2
        self.bot["hour_counts"][9] = 2
        self.bot["hour_counts"][20] = 1
        self.assertEqual(bm.peak_hour(self.bot), (5, 2))
        self.assertEqual(bm.peak_hour_text(self.bot),
                         "Peak hour: 05:00–06:00 (2 msgs)")

    def test_peak_hour_last_hour_formats_24(self):
        self.bot["hour_counts"][23] = 4
        self.assertEqual(bm.peak_hour(self.bot), (23, 4))
        self.assertEqual(bm.peak_hour_text(self.bot),
                         "Peak hour: 23:00–24:00 (4 msgs)")

    def test_stats_screen_and_export_show_peak_hour(self):
        self.bot["hour_counts"][20] = 3
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Peak hour: 20:00–21:00 (3 msgs)", text)
        self.assertIn("Sabse active hour: 20:00–20:59", text)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn("Peak hour: 20:00–21:00 (3 msgs)", export)
        self.assertIn("Sabse active hour: 20:00–20:59", export)
        # A fresh bot shows no peak line anywhere.
        fresh = _make_bot(self.store, owner=222)
        self.assertNotIn("Peak hour",
                         bm.bot_detail_stats_text(fresh))
        self.assertNotIn("Peak hour",
                         bm.build_stats_export_text(fresh))

    def test_reset_stats_zeroes_hour_counts(self):
        self.bot["msg_count"] = 9
        self.bot["hour_counts"][20] = 5
        self.bot["hour_counts"][9] = 2
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["hour_counts"], [0] * 24)
        self.assertEqual(got["msg_count"], 0)
        # v1.1.28 DELIBERATE change: hour_counts IS reset now (it
        # was not before the merge) — the single canonical field
        # resets both hour lines at once, so they agree.
        self.assertNotIn("Peak hour",
                         bm.bot_detail_stats_text(got))
        self.assertNotIn("Sabse active hour",
                         bm.bot_detail_stats_text(got))

    def test_hour_msgs_migrated_into_hour_counts_on_load(self):
        # A v1.1.27 bot file still carrying hour_msgs: the old
        # buckets merge element-wise (max per bucket) into
        # hour_counts, and hour_msgs is dropped.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b["hour_counts"] = [0] * 24
        b["hour_counts"][20] = 2
        b["hour_counts"][9] = 7
        b["hour_msgs"] = [0] * 24
        b["hour_msgs"][20] = 5
        b["hour_msgs"][9] = 3
        b["hour_msgs"][5] = 1
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertNotIn("hour_msgs", got)
        self.assertEqual(got["hour_counts"][20], 5)
        self.assertEqual(got["hour_counts"][9], 7)
        self.assertEqual(got["hour_counts"][5], 1)
        self.assertEqual(bm.peak_hour(got), (9, 7))
        # A damaged hour_msgs is just dropped, hour_counts kept.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["hour_msgs"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertNotIn("hour_msgs", got)
        self.assertEqual(got["hour_counts"][9], 7)

    def test_hour_counts_roundtrip(self):
        self.bot["hour_counts"][20] = 4
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["hour_counts"][20], 4)
        self.assertNotIn("hour_msgs", got)

    def test_hour_counts_damaged_reset_on_record(self):
        self.bot["hour_counts"] = "nope"
        bm.record_bot_message(self.bot, "hi")
        self.assertEqual(sum(self.bot["hour_counts"]), 1)
        self.assertEqual(max(self.bot["hour_counts"]), 1)

    # -- (c) Broadcast DM / Groups targets ---------------------------
    def test_bot_broadcast_recipients_dm_and_groups(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100123)
        bm.record_bot_group(self.bot, -100456)
        self.store.set_bot(self.bot)
        self.assertEqual(bm.bot_broadcast_recipients(self.bot, "all"),
                         [555, 777])
        self.assertEqual(bm.bot_broadcast_recipients(self.bot, "dm"),
                         [555, 777])
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "groups"),
            [-100123, -100456])
        # An unknown target falls back to all users.
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "bogus"),
            [555, 777])

    def test_record_bot_group_ignores_positive_and_dedupes(self):
        bm.record_bot_group(self.bot, 555)
        self.assertEqual(bm.bot_group_ids(self.bot), [])
        bm.record_bot_group(self.bot, -1001)
        bm.record_bot_group(self.bot, -1001)
        self.assertEqual(bm.bot_group_ids(self.bot), [-1001])
        bm.record_bot_group(self.bot, -1002)
        self.assertEqual(bm.bot_group_ids(self.bot), [-1001, -1002])

    def test_bbc_target_kb_has_dm_and_groups(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100123)
        cbs = _kb_callbacks(bm.bbc_target_kb(self.bot))
        self.assertIn(f"bbc_target:{self.bot['id']}:all", cbs)
        self.assertIn(f"bbc_target:{self.bot['id']}:active", cbs)
        self.assertIn(f"bbc_target:{self.bot['id']}:dm", cbs)
        self.assertIn(f"bbc_target:{self.bot['id']}:groups", cbs)
        kb_text = [b.text for row in bm.bbc_target_kb(self.bot).inline_keyboard
                   for b in row]
        self.assertTrue(any("DM only (2)" in t for t in kb_text))
        self.assertTrue(any("Groups only (1)" in t for t in kb_text))

    def test_record_bot_broadcast_stores_target(self):
        bm.record_bot_broadcast(self.bot, 3, target="DM only")
        entry = self.bot["broadcast_history"][-1]
        self.assertEqual(entry["target"], "DM only")
        self.assertEqual(entry["sent"], 3)
        self.assertIn("DM only", bm.bot_broadcast_history_text(self.bot))
        # No target passed = the /broadcast command path = all users.
        bm.record_bot_broadcast(self.bot, 5)
        entry = self.bot["broadcast_history"][-1]
        self.assertEqual(entry["target"], "All users")
        # A legacy entry without a target key reads as "All users".
        self.bot["broadcast_history"].append(
            {"time": "09 Dec 2026, 02:51 PM IST", "sent": 2})
        text = bm.bot_broadcast_history_text(self.bot)
        self.assertIn("All users: 2 users", text)

    def test_groups_backfill_and_roundtrip(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("groups", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["groups"], [])
        # A damaged groups value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["groups"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["groups"], [])
        # Round-trip keeps real group ids.
        bm.record_bot_group(self.bot, -1001)
        bm.record_bot_group(self.bot, -1002)
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["groups"], [-1001, -1002])

    # -- (e) {date} {time} placeholders ------------------------------
    def test_fill_placeholders_all_three(self):
        self.assertEqual(
            bm.fill_placeholders(
                "Hi {name}, aaj {date} hai, time {time} 🙂",
                "Rahul", now=self.NOW_UTC),
            "Hi Rahul, aaj 09 Dec 2026 hai, time 02:51 PM 🙂")

    def test_fill_placeholders_epoch_float(self):
        self.assertEqual(
            bm.fill_placeholders(
                "Aaj {date}, {time}", "Rahul", now=self.NOW_EPOCH),
            "Aaj 09 Dec 2026, 02:51 PM")

    def test_fill_placeholders_empty_name_and_unknown(self):
        self.assertEqual(
            bm.fill_placeholders("{name} ko {xyz} do", "",
                                 now=self.NOW_UTC),
            "dost ko {xyz} do")
        self.assertEqual(
            bm.fill_placeholders("Bas aise hi 🙂", "Rahul",
                                 now=self.NOW_UTC),
            "Bas aise hi 🙂")

    def test_fill_name_placeholder_still_works(self):
        self.assertEqual(
            bm.fill_name_placeholder("Hiee {name}! 🙂", "Rahul"),
            "Hiee Rahul! 🙂")
        self.assertEqual(
            bm.fill_name_placeholder("{name} ko {xyz} do", "Rahul"),
            "Rahul ko {xyz} do")

    def test_keyword_reply_substitutes_date_and_time(self):
        self.bot["keywords"] = {
            "hi": "Hiee {name}! Aaj {date}, {time} 🙂"}
        r = bm.route_child_message(self.bot, "hi", 555,
                                   now=self.NOW_EPOCH, user_name="Rahul")
        self.assertEqual(
            r["text"], "Hiee Rahul! Aaj 09 Dec 2026, 02:51 PM 🙂")

    def test_start_welcome_substitutes_placeholders(self):
        self.bot["welcome"] = (
            "Namaste {name}! Aaj {date} hai, time {time} 🙂")
        self.bot["commands"]["/start"] = {
            "text": self.bot["welcome"], "buttons": []}
        r = bm.route_child_message(self.bot, "/start", 555,
                                   now=self.NOW_EPOCH, user_name="Rahul")
        self.assertEqual(
            r["text"],
            "Namaste Rahul! Aaj 09 Dec 2026 hai, time 02:51 PM 🙂")

    def test_group_welcome_substitutes_date_and_time(self):
        self.bot["group_welcome_enabled"] = True
        self.bot["group_welcome_text"] = (
            "Welcome {name}! 🎉 Aaj {date}, {time} — group me swagat hai!")
        r = bm.group_welcome_reply(self.bot, True, False, "Neha",
                                   now=self.NOW_UTC)
        self.assertEqual(
            r, "Welcome Neha! 🎉 Aaj 09 Dec 2026, 02:51 PM — group me swagat hai!")

    def test_first_greeting_substitutes_placeholders(self):
        self.bot["welcome"] = "Namaste {name}! Aaj {date}, {time} 🙂"
        text = bm.first_greeting_text(self.bot, name="Rahul")
        self.assertIn("Namaste Rahul!", text)
        self.assertNotIn("{name}", text)
        self.assertNotIn("{date}", text)
        self.assertNotIn("{time}", text)
        self.assertIn("/help se commands dekho", text)
        # No name passed = "dost", exactly like keywords.
        text2 = bm.first_greeting_text(self.bot)
        self.assertIn("Namaste dost!", text2)

    def test_welcome_editor_text_mentions_placeholders(self):
        text = bm.welcome_editor_text(self.bot)
        self.assertIn("{name}", text)
        self.assertIn("{date}", text)
        self.assertIn("{time}", text)


class TestV1127Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.27 flows: group recording + DM/Groups broadcast through
    the child route and master harness, Sab bots On/Off through the
    Owner Panel, and the placeholder hints on the editor screens."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.bot["ai_chat"] = False
        self.store.set_bot(self.bot)
        self._old_store = bm.STORE
        self._old_sessions = bm.SESSIONS
        self._old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        self.master = _FakeMasterClient()
        bm.MASTER_CLIENT = self.master

    def tearDown(self):
        bm.STORE = self._old_store
        bm.SESSIONS = self._old_sessions
        bm.MASTER_CLIENT = self._old_master
        bm.CHILD_CLIENTS.pop(self.bot["id"], None)

    async def _route(self):
        app = Client("t-child-v1127", api_id=123, api_hash="abc",
                     bot_token="1:abc", in_memory=True)
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_route":
                    return hh.callback
        self.fail("child _route handler not found")

    class _FakeChat:
        def __init__(self, cid, ctype):
            self.id = cid
            self.type = ctype

    class _FakeChildUser:
        def __init__(self, uid, name):
            self.id = uid
            self.first_name = name
            self.is_bot = False

    class _FakeChildMsg:
        def __init__(self, uid, name, text, chat=None):
            self.from_user = TestV1127Flows._FakeChildUser(uid, name)
            self.text = text
            self.caption = None
            self.reply_to_message = None
            self.chat = chat
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    def _bot(self):
        return self.store.get_bot(self.bot["id"])

    async def _callback_with_client(self, h, client, data):
        q = _FakeQuery(h.user_id, data)
        await h.cbs["_callbacks"](client, q)
        return q

    # -- (c) group recording through the child route -----------------
    async def test_route_records_group_chat(self):
        route = await self._route()
        grp = self._FakeChildMsg(
            555, "Rahul", "hello group",
            chat=self._FakeChat(-100123, "group"))
        await route(self.master, grp)
        self.assertEqual(self._bot()["groups"], [-100123])
        # A DM message records no group; a second group adds one.
        dm = self._FakeChildMsg(
            555, "Rahul", "hello dm",
            chat=self._FakeChat(555, "private"))
        await route(self.master, dm)
        self.assertEqual(self._bot()["groups"], [-100123])
        grp2 = self._FakeChildMsg(
            777, "Priya", "hello group 2",
            chat=self._FakeChat(-100456, "supergroup"))
        await route(self.master, grp2)
        self.assertEqual(self._bot()["groups"], [-100123, -100456])
        # Repeating the same group never duplicates it.
        await route(self.master, grp)
        self.assertEqual(self._bot()["groups"], [-100123, -100456])

    # -- (c) DM / Groups broadcast through the master harness -------
    async def test_bbc_dm_target_sends_only_to_users(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100123)
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"bbc_target:{self.bot['id']}:dm", cbs)
            self.assertIn(f"bbc_target:{self.bot['id']}:groups", cbs)
            q0 = await h.callback(f"bbc_target:{self.bot['id']}:dm")
            self.assertIn("DM only", q0.message.edited[-1][0])
            self.assertIn("2 users", q0.message.edited[-1][0])
            msg = await h.text("DM walo ko hi 🙂")
            self.assertTrue(any("DM only" in t for t, _ in msg.replied))
            client = _FakeMasterClient()
            q2 = await self._callback_with_client(h, client, "bbc_send")
            self.assertEqual(sorted(u for u, _ in client.sent),
                             [555, 777])
            self.assertIn("Broadcast ho gaya — 2/2",
                          q2.message.edited[-1][0])
            entry = self._bot()["broadcast_history"][-1]
            self.assertEqual(entry["target"], "DM only")
            self.assertEqual(entry["sent"], 2)

    async def test_bbc_groups_target_sends_only_to_groups(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100123)
        bm.record_bot_group(self.bot, -100456)
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"bbc:{self.bot['id']}")
            q0 = await h.callback(
                f"bbc_target:{self.bot['id']}:groups")
            self.assertIn("Groups only", q0.message.edited[-1][0])
            self.assertIn("2 groups", q0.message.edited[-1][0])
            msg = await h.text("Groups ko hi 🙂")
            self.assertTrue(any("Groups only" in t
                                for t, _ in msg.replied))
            self.assertTrue(any("2 groups" in t
                                for t, _ in msg.replied))
            client = _FakeMasterClient()
            q2 = await self._callback_with_client(h, client, "bbc_send")
            self.assertEqual(sorted(u for u, _ in client.sent),
                             [-100456, -100123])
            self.assertIn("Broadcast ho gaya — 2/2",
                          q2.message.edited[-1][0])
            self.assertIn("groups", q2.message.edited[-1][0])
            entry = self._bot()["broadcast_history"][-1]
            self.assertEqual(entry["target"], "Groups only")

    # -- (d) Sab bots On / Off ---------------------------------------
    async def test_set_all_on_only_starts_off_bots(self):
        bot2 = _make_bot(self.store, owner=111)
        self.bot["on"] = False
        bot2["on"] = True
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        calls = {"start": [], "stop": []}

        async def fake_start(bot):
            calls["start"].append(bot["id"])
            return True

        async def fake_stop(bot_id):
            calls["stop"].append(bot_id)
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            changed, failed = await bm.set_all_child_bots(
                self.store, True)
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        self.assertEqual((changed, failed), (1, 0))
        # Only the OFF bot was started; the ON bot never restarted.
        self.assertEqual(calls["start"], [self.bot["id"]])
        self.assertEqual(calls["stop"], [])
        self.assertTrue(self._bot()["on"])
        self.assertTrue(self.store.get_bot(bot2["id"])["on"])

    async def test_set_all_off_only_stops_on_bots(self):
        bot2 = _make_bot(self.store, owner=111)
        self.bot["on"] = True
        bot2["on"] = False
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)
        calls = {"start": [], "stop": []}

        async def fake_start(bot):
            calls["start"].append(bot["id"])
            return True

        async def fake_stop(bot_id):
            calls["stop"].append(bot_id)
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            changed, failed = await bm.set_all_child_bots(
                self.store, False)
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        self.assertEqual((changed, failed), (1, 0))
        self.assertEqual(calls["stop"], [self.bot["id"]])
        self.assertEqual(calls["start"], [])
        self.assertFalse(self._bot()["on"])
        self.assertFalse(self.store.get_bot(bot2["id"])["on"])

    async def test_set_all_nothing_to_change(self):
        self.bot["on"] = True
        self.store.set_bot(self.bot)
        calls = {"start": [], "stop": []}

        async def fake_start(bot):
            calls["start"].append(bot["id"])
            return True

        async def fake_stop(bot_id):
            calls["stop"].append(bot_id)
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            changed, failed = await bm.set_all_child_bots(
                self.store, True)
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        self.assertEqual((changed, failed), (0, 0))
        self.assertEqual(calls, {"start": [], "stop": []})

    async def test_set_all_failure_counted(self):
        bot2 = _make_bot(self.store, owner=111)
        self.bot["on"] = False
        bot2["on"] = False
        self.store.set_bot(self.bot)
        self.store.set_bot(bot2)

        async def fake_start(bot):
            return bot["id"] != self.bot["id"]

        async def fake_stop(bot_id):
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            changed, failed = await bm.set_all_child_bots(
                self.store, True)
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start
        self.assertEqual((changed, failed), (1, 1))

    async def test_panel_all_on_off_buttons_and_flow(self):
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        cbs = _kb_callbacks(bm.panel_kb())
        self.assertIn("panel_all_on", cbs)
        self.assertIn("panel_all_off", cbs)

        async def fake_start(bot):
            return True

        async def fake_stop(bot_id):
            return True

        old_stop, old_start = bm.stop_child, bm.start_child
        bm.stop_child, bm.start_child = fake_stop, fake_start
        try:
            async with _MasterHarness(self.store,
                                      user_id=self.OWNER) as h:
                q = await h.callback("panel")
                self.assertIn("panel_all_on",
                              _kb_callbacks(q.message.edited[-1][1]))
                q2 = await h.callback("panel_all_on")
                self.assertIn("1 bots On kar diye ✅",
                              q2.message.edited[-1][0])
                self.assertTrue(self._bot()["on"])
                # Nothing left to turn on — the empty message.
                q3 = await h.callback("panel_all_on")
                self.assertIn("koi bot Off nahi tha",
                              q3.message.edited[-1][0])
                q4 = await h.callback("panel_all_off")
                self.assertIn("1 bots Off kar diye ✅",
                              q4.message.edited[-1][0])
                self.assertFalse(self._bot()["on"])
                q5 = await h.callback("panel_all_off")
                self.assertIn("koi bot On nahi tha",
                              q5.message.edited[-1][0])
        finally:
            bm.stop_child, bm.start_child = old_stop, old_start

    async def test_panel_all_non_owner_blocked(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback("panel_all_on")
            self.assertEqual(q.message.edited, [])
            self.assertTrue(self._bot()["on"])

    # -- (e) placeholder hints on the editor screens -----------------
    async def test_kwadd_hint_mentions_date_and_time(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"kwadd:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("{name}", text)
            self.assertIn("{date}", text)
            self.assertIn("{time}", text)

    async def test_gwtext_hint_mentions_date_and_time(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"gwtext:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("{name}", text)
            self.assertIn("{date}", text)
            self.assertIn("{time}", text)

    async def test_keyword_date_time_end_to_end(self):
        self.bot["keywords"] = {
            "hi": "Hiee {name}! Aaj {date}, {time} 🙂"}
        self.store.set_bot(self.bot)
        route = await self._route()
        msg = self._FakeChildMsg(
            555, "Rahul", "hi there",
            chat=self._FakeChat(555, "private"))
        await route(self.master, msg)
        # Two replies: the first-DM greeting, then the keyword reply.
        self.assertTrue(any("Hiee Rahul!" in t for t in msg.replied))
        for t in msg.replied:
            self.assertNotIn("{name}", t)
            self.assertNotIn("{date}", t)
            self.assertNotIn("{time}", t)


class TestV1128(unittest.TestCase):
    """v1.1.28: Travel Bot template (22nd), hour-bucket merge
    (hour_msgs → hour_counts), schedule time edit, per-bot groups
    list, Owner Panel Bots health check."""

    NOW_UTC = datetime(2026, 12, 9, 9, 21, tzinfo=timezone.utc)
    HOUR_20 = datetime(2026, 12, 9, 14, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Travel Bot template -----------------------------------
    def test_travel_template_is_22nd(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["travel"]
        self.assertEqual(tpl["label"], "✈️ Travel Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"travel", "trip", "ghumo", "yatra"})
        self.assertIn("/trip", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["travel_tips"]), 5)

    def test_apply_travel_template(self):
        self.assertTrue(bm.apply_template(self.bot, "travel"))
        self.assertEqual(self.bot["travel_tips"], bm.TRAVEL_TIPS)
        self.assertEqual(self.bot["commands"]["/trip"]["text"],
                         bm.TRAVEL_TIPS[0])
        self.assertEqual(
            self.bot["keywords"]["ghumo"],
            "✈️ Ghumne ka plan hai? /trip likho — ek travel tip milegi!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_travel_tips(self):
        bm.apply_template(self.bot, "travel")
        self.assertEqual(len(self.bot["travel_tips"]), 5)
        bm.apply_template(self.bot, "birthday")
        self.assertEqual(self.bot["travel_tips"], [])
        self.assertEqual(len(self.bot["birthday_wishes"]), 5)

    def test_trip_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "travel")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/trip", 555)["text"],
            bm.TRAVEL_TIPS[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/trip", 555)["text"],
            bm.TRAVEL_TIPS[1])
        # Wraps around after the 5th tip.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/trip", 555)["text"],
            bm.TRAVEL_TIPS[0])

    def test_trip_falls_through_without_list(self):
        self.bot["commands"]["/trip"] = {
            "text": "Fixed tip yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/trip", 555)
        self.assertEqual(r["text"], "Fixed tip yahan")

    def test_trip_keywords_route(self):
        bm.apply_template(self.bot, "travel")
        r = bm.route_child_message(self.bot, "travel karna hai", 555)
        self.assertIn("/trip", r["text"])
        r = bm.route_child_message(self.bot, "yatra", 555)
        self.assertIn("/trip", r["text"])

    def test_travel_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("travel_tips", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["travel_tips"], [])
        # A damaged travel_tips value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["travel_tips"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["travel_tips"], [])

    def test_travel_export_import_roundtrip(self):
        bm.apply_template(self.bot, "travel")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["travel_tips"], bm.TRAVEL_TIPS)

    # -- (b) Hour merge — both lines read the one field ------------
    def test_both_hour_lines_agree_and_reset_together(self):
        for _ in range(3):
            bm.record_bot_message(self.bot, "hi", now=self.HOUR_20)
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Sabse active hour: 20:00–20:59", text)
        self.assertIn("Peak hour: 20:00–21:00 (3 msgs)", text)
        # One reset clears both lines at once.
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["hour_counts"], [0] * 24)
        self.assertNotIn("Sabse active hour",
                         bm.bot_detail_stats_text(got))
        self.assertNotIn("Peak hour",
                         bm.bot_detail_stats_text(got))

    # -- (c) Schedule time edit ------------------------------------
    def test_edit_schedule_time_ok_and_validation(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        ok, info = bm.edit_bot_schedule_time(
            self.store, self.bot, 0, "18:45")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["time"], "18:45")
        # Invalid times are rejected, time untouched.
        for bad in ("9:30", "25:00", "09:60", "ab:cd", "", "  "):
            ok, _ = bm.edit_bot_schedule_time(
                self.store, self.bot, 0, bad)
            self.assertFalse(ok, bad)
        self.assertEqual(self.bot["schedules"][0]["time"], "18:45")
        # Bad index rejected.
        ok, _ = bm.edit_bot_schedule_time(self.store, self.bot, 5, "10:00")
        self.assertFalse(ok)

    def test_edit_time_keeps_text_last_sent_enabled_repeat(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Purana")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        bm.toggle_bot_schedule(self.store, self.bot, 0)  # pause
        self.bot["schedules"][0]["last_sent"] = "2026-12-09"
        ok, _ = bm.edit_bot_schedule_time(self.store, self.bot, 0, "20:00")
        self.assertTrue(ok)
        sched = self.bot["schedules"][0]
        self.assertEqual(sched["time"], "20:00")
        self.assertEqual(sched["text"], "Purana")
        self.assertEqual(sched["last_sent"], "2026-12-09")
        self.assertFalse(sched["enabled"])
        self.assertEqual(sched["repeat"], "weekdays")

    def test_schedules_kb_has_time_button(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedtime:{self.bot['id']}:0", cbs)
        # The edit button is still there too.
        self.assertIn(f"schededit:{self.bot['id']}:0", cbs)

    # -- (d) Per-bot groups list ------------------------------------
    def test_bot_groups_text_empty(self):
        text = bm.bot_groups_text(self.bot)
        self.assertIn("Total groups: 0", text)
        self.assertIn("Abhi koi group nahi hai 🙂", text)

    def test_bot_groups_text_newest_first(self):
        bm.record_bot_group(self.bot, -1001)
        bm.record_bot_group(self.bot, -1002)
        bm.record_bot_group(self.bot, -1003)
        text = bm.bot_groups_text(self.bot)
        self.assertIn("Total groups: 3", text)
        # Newest first: -1003 before -1002 before -1001.
        self.assertLess(text.index("-1003"), text.index("-1002"))
        self.assertLess(text.index("-1002"), text.index("-1001"))

    def test_manage_kb_has_groups_button(self):
        cbs = _kb_callbacks(bm.manage_kb(self.bot))
        self.assertIn(f"bgroups:{self.bot['id']}", cbs)

    def test_botgroups_screen(self):
        bm.record_bot_group(self.bot, -100123)
        nav = bm.NavStack()
        nav.push("botgroups", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Total groups: 1", text)
        self.assertIn("-100123", text)
        # (v1.1.40) The clear-all button shows when groups exist
        # (Back only when the list is empty). (v1.1.41) Each group
        # also gets its own Hatao button, after clear-all.
        self.assertEqual(_kb_callbacks(kb),
                         [f"grpclear:{self.bot['id']}",
                          f"grpdel:{self.bot['id']}:-100123",
                          "back"])

    # -- (e) Owner Panel Bots health check --------------------------
    def test_bots_health_text(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_message(self.bot, "hi", now=self.HOUR_20)
        second = _make_bot(self.store, owner=111)
        second["name"] = "Dusra Bot"
        second["on"] = False
        self.store.set_bot(second)
        text = bm.bots_health_text(self.store)
        self.assertIn("Total bots: 2", text)
        self.assertIn("🟢 Test Bot", text)
        self.assertIn("Users: 1", text)
        self.assertIn("Messages: 1", text)
        self.assertIn("Last msg: 20:00, 09 Dec", text)
        self.assertIn("🔴 Dusra Bot", text)
        self.assertIn("Last msg: —", text)

    def test_bots_health_text_empty(self):
        store, _ = _make_store()
        text = bm.bots_health_text(store)
        self.assertIn("Total bots: 0", text)
        self.assertIn("Abhi koi bot nahi hai.", text)

    def test_bots_health_text_caps_at_50(self):
        for i in range(51):
            b = _make_bot(self.store, owner=1000 + i)
            b["name"] = f"Bot{i}"
            self.store.set_bot(b)
        text = bm.bots_health_text(self.store)
        self.assertIn("...aur 2 bots", text)
        self.assertNotIn("Bot50", text)

    def test_panel_kb_has_health_button(self):
        cbs = _kb_callbacks(bm.panel_kb(self.store))
        self.assertIn("panel_health", cbs)

    def test_panel_health_screen(self):
        nav = bm.NavStack()
        nav.push("panel_health")
        text, kb = bm.screen_for(self.store, nav, 7966027018)
        self.assertIn("Bots health check", text)
        self.assertIn("Test Bot", text)
        self.assertEqual(_kb_callbacks(kb), ["back"])


class TestV1128ScheduleTimeFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.28 (c): the ⏰ button per schedule opens the time edit —
    a bad time is rejected (mode stays), a good one saves, only the
    time changes, list re-renders."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Purana message")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        self.store.set_bot(self.bot)

    async def test_schedule_time_flow(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"sched:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"schedtime:{self.bot['id']}:0", cbs)
            # Tap ⏰ — time prompt shows the current time + message.
            q2 = await h.callback(f"schedtime:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "sched_time")
            self.assertEqual(h.sess()["sched_idx"], 0)
            self.assertIn("09:30", q2.message.edited[-1][0])
            self.assertIn("Purana message", q2.message.edited[-1][0])
            # A bad time is rejected, mode stays for a retry.
            msg = await h.text("25:00")
            self.assertTrue(any("Time galat hai" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "sched_time")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["time"], "09:30")
            # A good time saves and the list re-renders.
            msg2 = await h.text("18:45")
            self.assertTrue(any("Schedule time badal gaya" in t
                                for t, _ in msg2.replied))
            self.assertEqual(h.sess()["mode"], "idle")
            sched = self.store.get_bot(self.bot["id"])["schedules"][0]
            self.assertEqual(sched["time"], "18:45")
            self.assertEqual(sched["text"], "Purana message")
            self.assertEqual(sched["repeat"], "weekdays")


class TestV1128GroupsAndHealthFlow(unittest.IsolatedAsyncioTestCase):
    """v1.1.28 (d)+(e): the 👥 Groups button opens the read-only
    groups screen, and the Owner Panel 🏥 button opens the health
    check — both through the real callback dispatch."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.record_bot_group(self.bot, -100123)
        bm.record_bot_group(self.bot, -100456)
        self.store.set_bot(self.bot)

    async def test_groups_screen_flow(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"bot:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"bgroups:{self.bot['id']}", cbs)
            q2 = await h.callback(f"bgroups:{self.bot['id']}")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Total groups: 2", text2)
            self.assertIn("-100456", text2)
            self.assertIn("-100123", text2)

    async def test_health_screen_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_health", cbs)
            q2 = await h.callback("panel_health")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Bots health check", text2)
            self.assertIn("🟢 Test Bot", text2)


class TestV1129(unittest.TestCase):
    """v1.1.29: Cricket Bot template (23rd), per-bot AI key delete
    (Confirm step), custom command reply edit, Stats AI success
    rate + most active user, Owner Panel all-schedules overview."""

    NOW_UTC = datetime(2026, 12, 9, 9, 21, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Cricket Bot template ----------------------------------
    def test_cricket_template_is_23rd(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["cricket"]
        self.assertEqual(tpl["label"], "🏏 Cricket Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"cricket", "score", "match", "khel"})
        self.assertIn("/cricket", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["cricket_facts"]), 5)

    def test_apply_cricket_template(self):
        self.assertTrue(bm.apply_template(self.bot, "cricket"))
        self.assertEqual(self.bot["cricket_facts"], bm.CRICKET_FACTS)
        self.assertEqual(self.bot["commands"]["/cricket"]["text"],
                         bm.CRICKET_FACTS[0])
        self.assertEqual(
            self.bot["keywords"]["score"],
            "🏏 Score ki baat hai? /cricket likho — ek cricket fact milega!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_cricket_facts(self):
        bm.apply_template(self.bot, "cricket")
        self.assertEqual(len(self.bot["cricket_facts"]), 5)
        bm.apply_template(self.bot, "travel")
        self.assertEqual(self.bot["cricket_facts"], [])
        self.assertEqual(len(self.bot["travel_tips"]), 5)

    def test_cricket_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "cricket")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/cricket", 555)["text"],
            bm.CRICKET_FACTS[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/cricket", 555)["text"],
            bm.CRICKET_FACTS[1])
        # Wraps around after the 5th fact.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/cricket", 555)["text"],
            bm.CRICKET_FACTS[0])

    def test_cricket_falls_through_without_list(self):
        self.bot["commands"]["/cricket"] = {
            "text": "Fixed fact yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/cricket", 555)
        self.assertEqual(r["text"], "Fixed fact yahan")

    def test_cricket_keywords_route(self):
        bm.apply_template(self.bot, "cricket")
        r = bm.route_child_message(self.bot, "cricket khelna hai", 555)
        self.assertIn("/cricket", r["text"])
        r = bm.route_child_message(self.bot, "match", 555)
        self.assertIn("/cricket", r["text"])

    def test_cricket_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("cricket_facts", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["cricket_facts"], [])
        # A damaged cricket_facts value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["cricket_facts"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["cricket_facts"], [])

    def test_cricket_export_import_roundtrip(self):
        bm.apply_template(self.bot, "cricket")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["cricket_facts"], bm.CRICKET_FACTS)

    # -- (b) Per-bot AI key delete ---------------------------------
    def test_remove_bot_ai_key_ok(self):
        self.bot["ai_keys"] = {"openrouter": "sk-or-abc123"}
        self.bot["ai_chat"] = True
        ok, info = bm.remove_bot_ai_key(self.store, self.bot)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(bm.bot_ai_key(got), "")
        self.assertIn("Not set", bm.bot_ai_key_status(got))
        self.assertFalse(got["ai_chat"])
        # The key value is never in the returned message.
        self.assertNotIn("sk-or-abc123", info)

    def test_remove_bot_ai_key_when_none_set(self):
        ok, info = bm.remove_bot_ai_key(self.store, self.bot)
        self.assertFalse(ok)
        self.assertIn("Pehle se koi key nahi hai", info)

    def test_aikey_kb_has_delete_button(self):
        cbs = _kb_callbacks(bm.aikey_kb(self.bot))
        self.assertIn(f"aikey_rm:{self.bot['id']}", cbs)
        # The button label is the trash one, not the old ❌ label.
        labels = [b.text for row in bm.aikey_kb(self.bot).inline_keyboard
                  for b in row]
        self.assertIn("🗑️ Key hatao", labels)
        self.assertNotIn("❌ AI Key hatao", labels)

    # -- (c) Custom command reply edit ------------------------------
    def test_edit_custom_command_reply_ok(self):
        bm.add_bot_custom_command(self.store, self.bot,
                                  "/price", "Purani reply")
        ok, info = bm.edit_bot_custom_command_reply(
            self.store, self.bot, "/price", "Nayi reply 🙂")
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["custom_commands"]["/price"], "Nayi reply 🙂")
        # Served by the child bot, still listed in /help.
        r = bm.route_child_message(got, "/price", 555)
        self.assertEqual(r["text"], "Nayi reply 🙂")
        self.assertIn("/price", bm.help_text(got))

    def test_edit_custom_command_reply_validation(self):
        bm.add_bot_custom_command(self.store, self.bot,
                                  "/price", "Purani reply")
        # Empty rejected, reply untouched.
        ok, _ = bm.edit_bot_custom_command_reply(
            self.store, self.bot, "/price", "   ")
        self.assertFalse(ok)
        # Over 300 chars rejected, reply untouched.
        ok, _ = bm.edit_bot_custom_command_reply(
            self.store, self.bot, "/price", "x" * 301)
        self.assertFalse(ok)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["custom_commands"]["/price"],
            "Purani reply")
        # Unknown command rejected.
        ok, _ = bm.edit_bot_custom_command_reply(
            self.store, self.bot, "/nope", "reply")
        self.assertFalse(ok)

    def test_customcmds_kb_has_edit_button(self):
        bm.add_bot_custom_command(self.store, self.bot,
                                  "/price", "Plans dekho")
        cbs = _kb_callbacks(bm.customcmds_kb(self.bot))
        self.assertIn(f"cmdedit:{self.bot['id']}:0", cbs)
        # The delete button is still there too.
        self.assertIn(f"cmddel:{self.bot['id']}:0", cbs)

    # -- (d) Stats AI success rate + most active user --------------
    def test_ai_success_rate_text(self):
        self.assertEqual(bm.ai_success_rate_text(self.bot), "—")
        self.bot["ai_replies"] = 3
        self.bot["ai_errors"] = 1
        self.assertEqual(bm.ai_success_rate_text(self.bot), "75%")
        self.bot["ai_replies"] = 0
        self.bot["ai_errors"] = 2
        self.assertEqual(bm.ai_success_rate_text(self.bot), "0%")
        # Damaged values read as 0.
        self.bot["ai_replies"] = "nope"
        self.bot["ai_errors"] = None
        self.assertEqual(bm.ai_success_rate_text(self.bot), "—")

    def test_most_active_user_text(self):
        self.assertEqual(bm.most_active_user_text(self.bot), "—")
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Neha")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 777)
        self.assertEqual(bm.most_active_user_text(self.bot),
                         "Rahul (2 msgs)")
        # Tie goes to the earliest-added user (555 first).
        bm.record_user_msg(self.bot, 777)
        self.assertEqual(bm.most_active_user_text(self.bot),
                         "Rahul (2 msgs)")
        # Unknown id (not in the users list) shows the id.
        bm.record_user_msg(self.bot, 999)
        bm.record_user_msg(self.bot, 999)
        bm.record_user_msg(self.bot, 999)
        self.assertEqual(bm.most_active_user_text(self.bot),
                         "999 (3 msgs)")

    def test_stats_screen_and_export_show_new_lines(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_user_msg(self.bot, 555)
        bm.record_user_msg(self.bot, 555)
        self.bot["ai_replies"] = 4
        self.bot["ai_errors"] = 1
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("AI success: 80%", text)
        self.assertIn("Sabse active user: Rahul (2 msgs)", text)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn("AI success: 80%", export)
        self.assertIn("Sabse active user: Rahul (2 msgs)", export)
        # Fresh bot: both lines show "—".
        fresh = _make_bot(self.store, owner=222)
        fresh_text = bm.bot_detail_stats_text(fresh)
        self.assertIn("AI success: —", fresh_text)
        self.assertIn("Sabse active user: —", fresh_text)
        fresh_export = bm.build_stats_export_text(fresh)
        self.assertIn("AI success: —", fresh_export)
        self.assertIn("Sabse active user: —", fresh_export)

    # -- (e) Owner Panel all-schedules overview --------------------
    def test_all_schedules_text_empty(self):
        text = bm.all_schedules_text(self.store)
        self.assertIn("Total schedules: 0", text)
        self.assertIn("Abhi koi schedule nahi hai 🙂", text)

    def test_all_schedules_text_lists_all_bots(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30",
                            "Good morning dost! 🌞")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        second = _make_bot(self.store, owner=222)
        second["display_name"] = "Dusra Bot"
        self.store.set_bot(second)
        bm.add_bot_schedule(self.store, second, "20:00",
                            "Ye message bahut lamba hai, chalis chars se zyada lamba")
        bm.toggle_bot_schedule(self.store, second, 0)  # pause
        text = bm.all_schedules_text(self.store)
        self.assertIn("Total schedules: 2", text)
        self.assertIn("Test Bot — 09:30 (Weekdays) ▶️ Active", text)
        self.assertIn("Good morning dost! 🌞", text)
        self.assertIn("Dusra Bot — 20:00 (Daily) ⏸️ Paused", text)
        # Message truncated to 40 chars.
        self.assertIn("Ye message bahut lamba hai, chalis cha", text)
        self.assertNotIn("chars se zyada lamba", text)

    def test_all_schedules_text_caps_at_30(self):
        # MAX_SCHEDULES_PER_BOT is 3, so 11 bots x 3 = 33 rows.
        # (v1.1.32) Rows are sorted by time, then bot name — so the
        # first 30 are all 00:00 + all 01:00 + the first 8 of 02:00
        # (B0, B1, B10, B2, B3, B4, B5, B6 — display names sort
        # lexicographically). m9-2 is cut; m10-2 is shown.
        for b in range(11):
            bot = _make_bot(self.store, owner=2000 + b)
            bot["display_name"] = f"B{b}"
            self.store.set_bot(bot)
            for k in range(3):
                bm.add_bot_schedule(self.store, bot,
                                    f"{k:02d}:00", f"m{b}-{k}")
        text = bm.all_schedules_text(self.store)
        self.assertIn("Total schedules: 33", text)
        self.assertIn("…aur 3 schedules", text)
        self.assertIn("m10-2", text)
        self.assertNotIn("m9-2", text)
        self.assertNotIn("m7-2", text)
        self.assertLess(text.index("m0-0"), text.index("m0-2"))

    def test_panel_kb_has_schedules_button(self):
        cbs = _kb_callbacks(bm.panel_kb(self.store))
        self.assertIn("panel_schedules", cbs)

    def test_panel_schedules_screen(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        nav = bm.NavStack()
        nav.push("panel_schedules")
        text, kb = bm.screen_for(self.store, nav, 7966027018)
        self.assertIn("Saare schedules", text)
        self.assertIn("Test Bot — 09:30", text)
        self.assertEqual(_kb_callbacks(kb), ["back"])


class TestV1129Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.29 (b)+(c): the 🗑️ Key hatao button asks for confirm
    before deleting (Cancel keeps the key), and the ✏️ button per
    custom command edits just its reply — through the real master-bot
    callback dispatch."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    async def test_aikey_delete_confirm_flow(self):
        self.bot["ai_keys"] = {"openrouter": "sk-or-abc123"}
        self.bot["ai_chat"] = True
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store) as h:
            # Open the manage screen first, so the confirm returns
            # there (and its "AI key: Not set" line can be checked).
            await h.callback(f"bot:{self.bot['id']}")
            q = await h.callback(f"aikey:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"aikey_rm:{self.bot['id']}", cbs)
            # Tap 🗑️ — confirm screen, key still stored.
            q2 = await h.callback(f"aikey_rm:{self.bot['id']}")
            text2 = q2.message.edited[-1][0]
            self.assertIn("AI Key hatao?", text2)
            self.assertIn("…c123", text2)
            cbs2 = _kb_callbacks(q2.message.edited[-1][1])
            self.assertIn(f"aikey_rm_yes:{self.bot['id']}", cbs2)
            self.assertIn(f"aikey_rm_no:{self.bot['id']}", cbs2)
            self.assertEqual(
                self.store.get_bot(self.bot["id"])["ai_keys"],
                {"openrouter": "sk-or-abc123"})
            # Cancel keeps the key and AI chat.
            q3 = await h.callback(f"aikey_rm_no:{self.bot['id']}")
            self.assertIn("AI Key", q3.message.edited[-1][0])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["ai_keys"],
                             {"openrouter": "sk-or-abc123"})
            self.assertTrue(got["ai_chat"])
            # Confirm deletes the key, turns AI chat OFF, and the
            # manage screen shows the key as not set.
            await h.callback(f"aikey_rm:{self.bot['id']}")
            q4 = await h.callback(f"aikey_rm_yes:{self.bot['id']}")
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(bm.bot_ai_key(got), "")
            self.assertFalse(got["ai_chat"])
            self.assertIn("Not set",
                          q4.message.edited[-1][0])

    async def test_aikey_delete_no_key(self):
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"aikey:{self.bot['id']}")
            q2 = await h.callback(f"aikey_rm:{self.bot['id']}")
            self.assertIn("Pehle se koi key nahi hai",
                          q2.message.edited[-1][0])
            # Still on the AI Key screen, nothing deleted.
            self.assertEqual(
                self.store.get_bot(self.bot["id"]).get("ai_keys") or {},
                {})

    async def test_custom_command_edit_flow(self):
        bm.add_bot_custom_command(self.store, self.bot,
                                  "/price", "Purani reply")
        async with _MasterHarness(self.store) as h:
            q = await h.callback(f"cmds:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"cmdedit:{self.bot['id']}:0", cbs)
            # Tap ✏️ — prompt shows the current reply.
            q2 = await h.callback(f"cmdedit:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "cmd_edit_reply")
            self.assertEqual(h.sess()["cmd_name"], "/price")
            self.assertIn("Purani reply", q2.message.edited[-1][0])
            # An over-long reply is rejected, mode stays for a retry.
            # (Whitespace-only input never reaches the handler —
            # _texts ignores it, like every other mode.)
            msg = await h.text("x" * 301)
            self.assertTrue(any("Reply bahut lambi hai" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "cmd_edit_reply")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["custom_commands"]["/price"], "Purani reply")
            # A good reply saves and the list re-renders.
            msg2 = await h.text("Nayi reply 🙂")
            self.assertTrue(any("reply badal gayi" in t
                                for t, _ in msg2.replied))
            self.assertEqual(h.sess()["mode"], "idle")
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["custom_commands"]["/price"],
                             "Nayi reply 🙂")
            # The child bot serves the new reply.
            r = bm.route_child_message(got, "/price", 555)
            self.assertEqual(r["text"], "Nayi reply 🙂")

    async def test_panel_schedules_flow(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        async with _MasterHarness(self.store,
                                  user_id=7966027018) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_schedules", cbs)
            q2 = await h.callback("panel_schedules")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Saare schedules", text2)
            self.assertIn("Test Bot — 09:30", text2)
class TestV1130(unittest.TestCase):
    """v1.1.30: Movie Bot template (24th), per-bot user block
    (detail-view toggle — the v1.1.10 block, pinned here against
    the cycle-26 brief), Stats busiest weekday, schedule
    duplicate, schedule next-run preview."""

    # Wed 2026-12-09 16:21 IST = 10:51 UTC (cycle 26 run time).
    NOW_UTC = datetime(2026, 12, 9, 10, 51, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Movie Bot template ----------------------------------
    def test_movie_template_is_24th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        # "nature" is last now (v1.1.44), "pet" second-last,
        # "festival" third-last, "english" fourth-last,
        # "sports" fifth-last, "bhakti" sixth-last, "weather"
        # seventh-last, "shopping" eighth-last, "horoscope"
        # ninth-last, "finance" tenth-last — movie sits just
        # before tech.
        self.assertEqual(list(bm.TEMPLATES)[-13], "movie")
        tpl = bm.TEMPLATES["movie"]
        self.assertEqual(tpl["label"], "🎬 Movie Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"movie", "film", "cinema"})
        self.assertIn("/movie", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["movie_facts"]), 5)

    def test_apply_movie_template(self):
        self.assertTrue(bm.apply_template(self.bot, "movie"))
        self.assertEqual(self.bot["movie_facts"], bm.MOVIE_FACTS)
        self.assertEqual(self.bot["commands"]["/movie"]["text"],
                         bm.MOVIE_FACTS[0])
        self.assertEqual(
            self.bot["keywords"]["film"],
            "🎬 Film dekhni hai? /movie likho — aaj ki movie baat suno!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_movie_facts(self):
        bm.apply_template(self.bot, "movie")
        self.assertEqual(len(self.bot["movie_facts"]), 5)
        bm.apply_template(self.bot, "cricket")
        self.assertEqual(self.bot["movie_facts"], [])
        self.assertEqual(len(self.bot["cricket_facts"]), 5)

    def test_movie_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "movie")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/movie", 555)["text"],
            bm.MOVIE_FACTS[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/movie", 555)["text"],
            bm.MOVIE_FACTS[1])
        # Wraps around after the 5th fact.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/movie", 555)["text"],
            bm.MOVIE_FACTS[0])

    def test_movie_falls_through_without_list(self):
        self.bot["commands"]["/movie"] = {
            "text": "Fixed fact yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/movie", 555)
        self.assertEqual(r["text"], "Fixed fact yahan")

    def test_movie_keywords_route(self):
        bm.apply_template(self.bot, "movie")
        r = bm.route_child_message(self.bot, "movie dekhni hai", 555)
        self.assertIn("/movie", r["text"])
        r = bm.route_child_message(self.bot, "cinema", 555)
        self.assertIn("/movie", r["text"])

    def test_movie_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("movie_facts", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["movie_facts"], [])
        # A damaged movie_facts value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["movie_facts"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["movie_facts"], [])

    def test_movie_export_import_roundtrip(self):
        bm.apply_template(self.bot, "movie")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["movie_facts"], bm.MOVIE_FACTS)

    # -- (b) Per-bot user block (v1.1.10, pinned) ----------------
    # The block itself shipped in v1.1.10 (blocked_ids + detail-view
    # toggle + one polite notice); cycle 26 adds NO second list —
    # these tests pin the brief's behaviours against that existing
    # implementation, so a future refactor cannot silently drop them.
    def test_user_detail_kb_block_toggle(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        cbs = _kb_callbacks(bm.botuser_kb(self.bot, 555))
        self.assertIn(f"buserblock:{self.bot['id']}:555", cbs)
        labels = [b.text for row in bm.botuser_kb(self.bot, 555)
                  .inline_keyboard for b in row]
        self.assertIn("🚫 Block karo", labels)
        # Blocked: the same keyboard offers Unblock instead.
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        got = self.store.get_bot(self.bot["id"])
        labels2 = [b.text for row in bm.botuser_kb(got, 555)
                   .inline_keyboard for b in row]
        self.assertIn("✅ Unblock karo", labels2)
        self.assertNotIn("🚫 Block karo", labels2)
        # The bot's owner never gets a block button.
        owner_cbs = _kb_callbacks(bm.botuser_kb(self.bot, 111))
        self.assertNotIn(f"buserblock:{self.bot['id']}:111", owner_cbs)

    def test_user_detail_reports_blocked(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.assertFalse(bm.bot_user_detail(self.bot, 555)["blocked"])
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        got = self.store.get_bot(self.bot["id"])
        self.assertTrue(bm.bot_user_detail(got, 555)["blocked"])
        bm.set_bot_user_blocked(self.store, got, 555, False)
        got = self.store.get_bot(self.bot["id"])
        self.assertFalse(bm.bot_user_detail(got, 555)["blocked"])

    def test_block_is_per_bot_only(self):
        other = _make_bot(self.store, owner=111)
        self.assertTrue(
            bm.set_bot_user_blocked(self.store, self.bot, 555, True))
        self.assertTrue(bm.is_bot_user_blocked(self.bot, 555))
        # The same user is NOT blocked on the owner's other bot…
        self.assertFalse(bm.is_bot_user_blocked(other, 555))
        # …nor at the master level (Owner Panel unaffected).
        self.assertFalse(bm.is_user_blocked(self.store, 555))
        # The notice is the one short polite line, nothing else.
        self.assertEqual(bm.BOT_BLOCKED_MSG,
                         "Is bot par aapko rok diya gaya hai 🙂")

    def test_set_block_repairs_damaged_list(self):
        self.bot["blocked_ids"] = "nope"
        self.assertTrue(
            bm.set_bot_user_blocked(self.store, self.bot, 555, True))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["blocked_ids"], [555])

    # -- (c) Stats — busiest day of week --------------------------
    def test_weekday_msgs_tick_and_ist(self):
        # Wed 2026-12-09 03:00 UTC = 08:30 IST Wednesday.
        bm.record_bot_message(
            self.bot, "hi", now=datetime(2026, 12, 9, 3, 0,
                                         tzinfo=timezone.utc))
        self.assertEqual(self.bot["weekday_msgs"],
                         [0, 0, 1, 0, 0, 0, 0])
        # Sun 2026-12-06 23:30 UTC is already Mon 05:00 IST.
        bm.record_bot_message(
            self.bot, "hi", now=datetime(2026, 12, 6, 23, 30,
                                         tzinfo=timezone.utc))
        self.assertEqual(self.bot["weekday_msgs"],
                         [1, 0, 1, 0, 0, 0, 0])

    def test_busiest_weekday_tie_goes_to_earliest(self):
        self.bot["weekday_msgs"] = [0, 3, 0, 3, 0, 0, 0]
        self.assertEqual(bm.busiest_weekday(self.bot), (1, 3))
        self.assertEqual(bm.busiest_weekday_text(self.bot),
                         "Tuesday (3 msgs)")
        # Sunday-only beats nothing else — even as the last bucket.
        self.bot["weekday_msgs"] = [0, 0, 0, 0, 0, 0, 2]
        self.assertEqual(bm.busiest_weekday_text(self.bot),
                         "Sunday (2 msgs)")

    def test_busiest_weekday_empty_shows_dash(self):
        self.assertIsNone(bm.busiest_weekday(self.bot))
        self.assertEqual(bm.busiest_weekday_text(self.bot), "—")
        self.assertIn("Sabse busy din: —",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Sabse busy din: —",
                      bm.build_stats_export_text(self.bot))

    def test_stats_screen_and_export_show_busy_day(self):
        # Monday x2, Wednesday x1 (IST).
        for _ in range(2):
            bm.record_bot_message(
                self.bot, "hi", now=datetime(
                    2026, 12, 7, 3, 0, tzinfo=timezone.utc))
        bm.record_bot_message(
            self.bot, "hi", now=datetime(2026, 12, 9, 3, 0,
                                         tzinfo=timezone.utc))
        self.assertIn("Sabse busy din: Monday (2 msgs)",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Sabse busy din: Monday (2 msgs)",
                      bm.build_stats_export_text(self.bot))

    def test_weekday_msgs_damaged_sanitised(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["weekday_msgs"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["weekday_msgs"], [0] * 7)
        # Wrong length is reset too, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["weekday_msgs"] = [1, 2]
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["weekday_msgs"], [0] * 7)

    def test_new_bot_has_weekday_buckets(self):
        self.assertEqual(self.bot["weekday_msgs"], [0] * 7)

    def test_reset_stats_clears_weekday_msgs(self):
        bm.record_bot_message(
            self.bot, "hi", now=datetime(2026, 12, 7, 3, 0,
                                         tzinfo=timezone.utc))
        self.assertEqual(self.bot["weekday_msgs"][0], 1)
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["weekday_msgs"], [0] * 7)
        self.assertIn("Sabse busy din: —",
                      bm.bot_detail_stats_text(got))

    # -- (d) Schedule duplicate -----------------------------------
    def test_duplicate_schedule_keeps_fields(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "weekdays")
        bm.toggle_bot_schedule(self.store, self.bot, 0)  # pause it
        ok, info = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok, info)
        scheds = self.store.get_bot(self.bot["id"])["schedules"]
        self.assertEqual(len(scheds), 2)
        orig, copy = scheds
        self.assertNotEqual(orig["id"], copy["id"])
        self.assertEqual(copy["time"], "09:30")
        self.assertEqual(copy["text"], "Subah!")
        self.assertEqual(copy["repeat"], "weekdays")
        self.assertFalse(copy["enabled"])  # paused state copied
        self.assertEqual(copy["last_sent"], "")  # fresh, sendable

    def test_duplicate_schedule_cap_error(self):
        for i in range(3):
            bm.add_bot_schedule(self.store, self.bot,
                                f"0{i}:30", f"Msg {i}")
        ok, info = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertFalse(ok)
        self.assertIn("pehle ek schedule hatao 🙂", info)
        self.assertEqual(
            len(self.store.get_bot(self.bot["id"])["schedules"]), 3)

    def test_duplicate_schedule_bad_index(self):
        ok, info = bm.duplicate_bot_schedule(self.store, self.bot, 5)
        self.assertFalse(ok)
        self.assertIn("Schedule nahi mila", info)

    def test_duplicate_is_editable_and_sendable(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        ok, _ = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        # Editable like any schedule: message + pause toggle.
        ok, _ = bm.edit_bot_schedule_text(
            self.store, self.bot, 1, "Nayi subah 🙂")
        self.assertTrue(ok)
        ok, _ = bm.toggle_bot_schedule(self.store, self.bot, 1)
        self.assertTrue(ok)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][1]["text"], "Nayi subah 🙂")
        self.assertFalse(got["schedules"][1]["enabled"])
        # Sendable: resume it, and both entries are due at 09:30 IST
        # (04:00 UTC) on the day — last_sent "" on both.
        bm.toggle_bot_schedule(self.store, self.bot, 1)
        due = bm.due_schedules(
            self.store, now=datetime(2026, 12, 9, 4, 0))
        self.assertEqual(len(due), 2)

    def test_schedules_kb_has_duplicate_button(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"scheddup:{self.bot['id']}:0", cbs)

    # -- (e) Schedule "next run" preview --------------------------
    def test_next_run_daily_future_today(self):
        sched = {"time": "09:30", "repeat": "daily", "enabled": True}
        # Wed 2026-12-09 03:00 UTC = 08:30 IST — still before 09:30.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Wednesday 09:30")

    def test_next_run_daily_passed_today_rolls_to_tomorrow(self):
        sched = {"time": "09:30", "repeat": "daily", "enabled": True}
        # Wed 2026-12-09 05:00 UTC = 10:30 IST — 09:30 already passed.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Thursday 09:30")
        # Exactly now counts as passed too — rolls to tomorrow.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Thursday 09:30")

    def test_next_run_weekdays_skips_weekend(self):
        sched = {"time": "09:30", "repeat": "weekdays",
                 "enabled": True}
        # Fri 2026-12-11 05:00 UTC = 10:30 IST — passed, and Sat/Sun
        # are skipped: next run is Monday.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 11, 5, 0,
                                tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Monday 09:30")
        # Saturday morning, before the time: still Monday, not today.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 12, 3, 0,
                                tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Monday 09:30")

    def test_next_run_weekend_from_friday(self):
        sched = {"time": "09:30", "repeat": "weekend",
                 "enabled": True}
        # Fri 2026-12-11 03:00 UTC = 08:30 IST — next is Saturday.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 11, 3, 0,
                                tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Saturday 09:30")

    def test_next_run_invalid_time_is_none(self):
        sched = {"time": "25:00", "repeat": "daily", "enabled": True}
        self.assertIsNone(bm.next_schedule_run(sched, now=self.NOW_UTC))
        self.assertEqual(bm.schedule_next_run_text(sched, now=self.NOW_UTC),
                         "Agli baar: —")

    def test_next_run_text_paused(self):
        sched = {"time": "09:30", "repeat": "daily", "enabled": False}
        self.assertEqual(bm.schedule_next_run_text(sched, now=self.NOW_UTC),
                         "⏸️ paused")

    def test_schedule_line_shows_next_run(self):
        sched = {"time": "09:30", "text": "Subah!",
                 "repeat": "daily", "enabled": True}
        line = bm.schedule_line_text(
            sched, now=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc))
        self.assertIn("`09:30` — Subah!", line)
        self.assertIn("(▶️ active · Daily)", line)
        self.assertIn("Agli baar: Wednesday 09:30", line)
        paused = dict(sched, enabled=False)
        line2 = bm.schedule_line_text(paused, now=self.NOW_UTC)
        self.assertIn("⏸️ paused", line2)
        self.assertNotIn("Agli baar:", line2)
class TestV1130Flows(unittest.IsolatedAsyncioTestCase):
    """The 📋 duplicate button reaches its handler, and the
    Schedules screen shows the next-run preview."""

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        self.store.set_bot(self.bot)

    async def test_scheddup_flow(self):
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"scheddup:{self.bot['id']}:0")
            text = q.message.edited[-1][0]
            self.assertEqual(
                len(self.store.get_bot(self.bot["id"])["schedules"]),
                2)
            # The re-rendered list shows the copy + its next run.
            self.assertEqual(text.count("`09:30`"), 2)
            self.assertIn("Agli baar:", text)

    async def test_scheddup_flow_at_cap_shows_error(self):
        bm.add_bot_schedule(self.store, self.bot, "10:30", "Dopahar!")
        bm.add_bot_schedule(self.store, self.bot, "18:30", "Shaam!")
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"scheddup:{self.bot['id']}:0")
            self.assertIn("pehle ek schedule hatao 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(
                len(self.store.get_bot(self.bot["id"])["schedules"]),
                3)

    async def test_schedules_screen_shows_next_run_and_paused(self):
        bm.toggle_bot_schedule(self.store, self.bot, 0)  # pause it
        async with _MasterHarness(self.store) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"sched:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("⏸️ paused", text)
            self.assertNotIn("Agli baar:", text)


class TestV1131(unittest.TestCase):
    """v1.1.31: Tech Bot template (25th), schedule repeat "Monthly",
    Stats new users this week, schedule target picker, per-bot
    clear-all keywords."""

    # Wed 2026-12-09 16:21 IST = 10:51 UTC (cycle 27 run time).
    NOW_UTC = datetime(2026, 12, 9, 10, 51, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Tech Bot template -----------------------------------
    def test_tech_template_is_25th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        # "nature" is last now (v1.1.44) — tech sits just before
        # finance.
        self.assertEqual(list(bm.TEMPLATES)[-12], "tech")
        tpl = bm.TEMPLATES["tech"]
        self.assertEqual(tpl["label"], "💻 Tech Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"tech", "computer", "mobile", "laptop"})
        self.assertIn("/tech", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["tech_tips"]), 5)

    def test_apply_tech_template(self):
        self.assertTrue(bm.apply_template(self.bot, "tech"))
        self.assertEqual(self.bot["tech_tips"], bm.TECH_TIPS)
        self.assertEqual(self.bot["commands"]["/tech"]["text"],
                         bm.TECH_TIPS[0])
        self.assertEqual(
            self.bot["keywords"]["mobile"],
            "📱 Mobile ki baat hai? /tech likho — ek tech tip milegi!")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_tech_tips(self):
        bm.apply_template(self.bot, "tech")
        self.assertEqual(len(self.bot["tech_tips"]), 5)
        bm.apply_template(self.bot, "movie")
        self.assertEqual(self.bot["tech_tips"], [])
        self.assertEqual(len(self.bot["movie_facts"]), 5)

    def test_tech_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "tech")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/tech", 555)["text"],
            bm.TECH_TIPS[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/tech", 555)["text"],
            bm.TECH_TIPS[1])
        # Wraps around after the 5th tip.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/tech", 555)["text"],
            bm.TECH_TIPS[0])

    def test_tech_falls_through_without_list(self):
        self.bot["commands"]["/tech"] = {
            "text": "Fixed tip yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/tech", 555)
        self.assertEqual(r["text"], "Fixed tip yahan")

    def test_tech_keywords_route(self):
        bm.apply_template(self.bot, "tech")
        r = bm.route_child_message(self.bot, "tech batao", 555)
        self.assertIn("/tech", r["text"])
        r = bm.route_child_message(self.bot, "laptop slow hai", 555)
        self.assertIn("/tech", r["text"])

    def test_tech_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("tech_tips", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["tech_tips"], [])
        # A damaged tech_tips value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["tech_tips"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["tech_tips"], [])

    def test_tech_export_import_roundtrip(self):
        bm.apply_template(self.bot, "tech")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["tech_tips"], bm.TECH_TIPS)

    # -- (b) Schedule repeat "Monthly" ---------------------------
    def test_monthly_repeat_due_first_only(self):
        # 2026-12-01 is a Tuesday, 2026-12-02 a Wednesday,
        # 2026-12-09 a Wednesday. All at 09:30 IST (04:00 UTC).
        first = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)
        second = datetime(2026, 12, 2, 4, 0, tzinfo=timezone.utc)
        ninth = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(bm.schedule_repeat_due(
            {"repeat": "monthly"}, first.astimezone(bm.IST)))
        self.assertFalse(bm.schedule_repeat_due(
            {"repeat": "monthly"}, second.astimezone(bm.IST)))
        self.assertFalse(bm.schedule_repeat_due(
            {"repeat": "monthly"}, ninth.astimezone(bm.IST)))

    def test_monthly_repeat_label(self):
        self.assertEqual(
            bm.schedule_repeat_label({"repeat": "monthly"}), "Monthly")
        self.assertEqual(bm.schedule_repeat_label({}), "Daily")

    def test_set_repeat_monthly_ok(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        ok, info = bm.set_bot_schedule_repeat(
            self.store, self.bot, 0, "monthly")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["repeat"], "monthly")
        self.assertEqual(
            bm.schedule_repeat_label(self.bot["schedules"][0]),
            "Monthly")

    def test_next_run_monthly_from_mid_month(self):
        sched = {"time": "09:30", "repeat": "monthly", "enabled": True}
        # Wed 2026-12-09 03:00 UTC = 08:30 IST — the 1st is past,
        # so the next run is 1 Jan 2027 (a Friday).
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Friday 09:30")
        self.assertEqual(nxt.strftime("%Y-%m-%d"), "2027-01-01")

    def test_next_run_monthly_first_before_time(self):
        sched = {"time": "09:30", "repeat": "monthly", "enabled": True}
        # Tue 2026-12-01 03:00 UTC = 08:30 IST — still before 09:30.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Tuesday 09:30")

    def test_next_run_monthly_first_after_time(self):
        sched = {"time": "09:30", "repeat": "monthly", "enabled": True}
        # Tue 2026-12-01 05:00 UTC = 10:30 IST — 09:30 already
        # passed, so the next run is 1 Jan 2027.
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%A %H:%M"), "Friday 09:30")
        self.assertEqual(nxt.strftime("%Y-%m-%d"), "2027-01-01")

    def test_monthly_due_only_on_first(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Mahina!")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "monthly")
        first = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)
        ninth = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        due_first = [s["text"] for _b, s in
                     bm.due_schedules(self.store, first)]
        self.assertEqual(due_first, ["Mahina!"])
        due_ninth = [s["text"] for _b, s in
                     bm.due_schedules(self.store, ninth)]
        self.assertEqual(due_ninth, [])

    def test_monthly_in_repeat_picker_kb(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedrep:{self.bot['id']}:0:monthly", cbs)

    def test_schedule_line_shows_monthly(self):
        sched = {"time": "09:30", "text": "Mahina!",
                 "repeat": "monthly", "enabled": True}
        line = bm.schedule_line_text(
            sched, now=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc))
        self.assertIn("(▶️ active · Monthly)", line)
        self.assertIn("Agli baar: Friday 09:30", line)

    # -- (c) Stats — new users this week --------------------------
    def test_record_daily_new_user_ticks_week_history(self):
        bm.record_daily_new_user(self.bot, now=self.NOW_UTC)
        bm.record_daily_new_user(self.bot, now=self.NOW_UTC)
        self.assertEqual(self.bot["daily_new_users"],
                         {"date": "2026-12-09", "count": 2})
        self.assertEqual(self.bot["new_users_history"],
                         {"2026-12-09": 2})
        self.assertEqual(bm.new_users_week_total(self.bot), 2)

    def test_new_users_week_total_sums_stored_days(self):
        self.bot["new_users_history"] = {
            "2026-12-09": 2, "2026-12-08": 1, "2026-12-03": 4}
        self.assertEqual(bm.new_users_week_total(self.bot), 7)
        # A damaged history reads as 0, never crashes.
        self.bot["new_users_history"] = "nope"
        self.assertEqual(bm.new_users_week_total(self.bot), 0)

    def test_new_users_history_trims_to_7(self):
        self.bot["new_users_history"] = {
            f"2026-12-0{i}": 1 for i in range(1, 10)}
        bm.record_new_users_history(self.bot, now=self.NOW_UTC)
        hist = self.bot["new_users_history"]
        self.assertEqual(len(hist), 7)
        self.assertNotIn("2026-12-01", hist)
        self.assertNotIn("2026-12-02", hist)
        self.assertEqual(hist["2026-12-09"], 2)

    def test_stats_shows_new_users_week(self):
        self.bot["new_users_history"] = {
            "2026-12-09": 2, "2026-12-08": 1}
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Is hafte naye users: 3", text)

    def test_stats_export_includes_new_users_week(self):
        self.bot["new_users_history"] = {
            "2026-12-09": 2, "2026-12-08": 1}
        text = bm.build_stats_export_text(self.bot)
        self.assertIn("Is hafte naye users: 3", text)

    def test_reset_stats_keeps_week_history(self):
        self.bot["new_users_history"] = {"2026-12-09": 2}
        self.bot["msg_count"] = 5
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["msg_count"], 0)
        # Same precedent as msg_history (v1.1.20): reset never
        # clears the 7-day history.
        self.assertEqual(got["new_users_history"], {"2026-12-09": 2})

    def test_new_users_history_backfill_and_roundtrip(self):
        self.bot["new_users_history"] = {
            "2026-12-09": 2, "2026-12-08": 1}
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["new_users_history"],
                         {"2026-12-09": 2, "2026-12-08": 1})
        # A bot without the field backfills to {} (never invented).
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]].pop("new_users_history", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["new_users_history"], {})
        # A damaged history is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["new_users_history"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["new_users_history"], {})

    # -- (d) Schedule target picker ------------------------------
    def _bot_with_recipients(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100)
        self.store.set_bot(self.bot)
        return self.bot

    def test_schedule_recipients_targets(self):
        bot = self._bot_with_recipients()
        self.assertEqual(
            bm.schedule_recipients(bot, {"target": "all"}),
            [555, 777, -100])
        self.assertEqual(
            bm.schedule_recipients(bot, {"target": "users"}),
            [555, 777])
        self.assertEqual(
            bm.schedule_recipients(bot, {"target": "groups"}),
            [-100])
        # Unknown / missing target reads as "users" (pre-v1.1.31
        # behaviour — schedules sent to users only).
        self.assertEqual(
            bm.schedule_recipients(bot, {"target": "yearly"}),
            [555, 777])
        self.assertEqual(bm.schedule_recipients(bot, {}),
                         [555, 777])

    def test_schedule_target_label(self):
        self.assertEqual(
            bm.schedule_target_label({"target": "all"}), "All")
        self.assertEqual(
            bm.schedule_target_label({"target": "users"}),
            "Users only")
        self.assertEqual(
            bm.schedule_target_label({"target": "groups"}),
            "Groups only")
        self.assertEqual(bm.schedule_target_label({}), "Users only")
        self.assertEqual(
            bm.schedule_target_label({"target": "yearly"}), "Users only")

    def test_set_schedule_target_ok_and_bad(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        ok, info = bm.set_bot_schedule_target(
            self.store, self.bot, 0, "groups")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["target"], "groups")
        # Unknown target + bad index are rejected, value untouched.
        ok, _ = bm.set_bot_schedule_target(
            self.store, self.bot, 0, "yearly")
        self.assertFalse(ok)
        ok, _ = bm.set_bot_schedule_target(
            self.store, self.bot, 5, "users")
        self.assertFalse(ok)
        self.assertEqual(self.bot["schedules"][0]["target"], "groups")

    def test_duplicate_copies_target(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_target(self.store, self.bot, 0, "groups")
        ok, info = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok, info)
        scheds = self.store.get_bot(self.bot["id"])["schedules"]
        self.assertEqual(len(scheds), 2)
        self.assertEqual(scheds[1]["target"], "groups")
        self.assertNotEqual(scheds[1]["id"], scheds[0]["id"])
        self.assertEqual(scheds[1]["last_sent"], "")

    def test_add_schedule_defaults_target_all(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        self.assertEqual(self.bot["schedules"][0]["target"], "all")

    def test_target_backfill_and_roundtrip(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_target(self.store, self.bot, 0, "groups")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["target"], "groups")
        # A schedule without a target flag backfills to "users"
        # (pre-v1.1.31 behaviour — schedules sent to users only).
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["schedules"][0].pop("target", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["target"], "users")
        # A damaged target backfills to "users" too.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["schedules"][0]["target"] = "yearly"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["target"], "users")

    def test_schedules_kb_has_target_picker(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedtgt:{self.bot['id']}:0:all", cbs)
        self.assertIn(f"schedtgt:{self.bot['id']}:0:users", cbs)
        self.assertIn(f"schedtgt:{self.bot['id']}:0:groups", cbs)

    def test_schedule_line_shows_target_and_count(self):
        bot = self._bot_with_recipients()
        bm.add_bot_schedule(self.store, bot, "09:30", "Hi!")
        sched = bot["schedules"][0]
        line = bm.schedule_line_text(
            sched, now=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc),
            bot=bot)
        self.assertIn("🎯 All: 3 recipients", line)
        # Without the bot, no target line is added (old callers
        # keep the old shape).
        line2 = bm.schedule_line_text(sched, now=self.NOW_UTC)
        self.assertNotIn("🎯", line2)
        # Groups-only target shows its own count.
        bm.set_bot_schedule_target(self.store, bot, 0, "groups")
        line3 = bm.schedule_line_text(
            bot["schedules"][0],
            now=datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc),
            bot=bot)
        self.assertIn("🎯 Groups only: 1 recipients", line3)

    def test_schedules_screen_shows_target_line(self):
        self._bot_with_recipients()
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        nav = bm.NavStack()
        nav.push("schedules", bot_id=self.bot["id"])
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("🎯 All: 3 recipients", text)

    # -- (e) Clear-all keywords ----------------------------------
    def test_clear_bot_keywords_clears_both(self):
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        bm.record_keyword_hit(self.bot, "hi")
        bm.record_keyword_hit(self.bot, "hi")
        self.assertEqual(bm.keyword_hit_count(self.bot, "hi"), 2)
        n = bm.clear_bot_keywords(self.store, self.bot)
        self.assertEqual(n, 2)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keywords"], {})
        self.assertEqual(got["keyword_hits"], {})

    def test_clear_bot_keywords_empty_returns_zero(self):
        self.assertEqual(bm.clear_bot_keywords(self.store, self.bot), 0)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["keywords"], {})
        self.assertEqual(got["keyword_hits"], {})

    def test_keywords_kb_has_clear_button(self):
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        cbs = _kb_callbacks(bm.keywords_kb(self.bot))
        self.assertIn(f"kwclear:{self.bot['id']}", cbs)


class TestV1131Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.31 flows: the target picker button, the "Abhi bhejo"
    preview with target + count, the 60s loop / send-now honouring
    the target, and the clear-all keywords confirm flow."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    async def test_schedtgt_flow(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedtgt:{self.bot['id']}:0:groups")
            text = q.message.edited[-1][0]
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["target"], "groups")
            # The re-rendered list shows the picked target + count.
            self.assertIn("🎯 Groups only: 1 recipients", text)
            # The picked button carries the ✅ mark.
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("✅ Groups only", labels)

    async def test_schednow_preview_shows_target_and_count(self):
        bm.set_bot_schedule_target(self.store, self.bot, 0, "groups")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback(f"schednow:{self.bot['id']}:0")
            text = q.message.edited[-1][0]
            self.assertIn("Abhi bhejo", text)
            self.assertIn("Good morning!", text)
            self.assertIn("1 groups ko jayega (Target: Groups only)",
                          text)

    async def test_run_schedule_tick_honours_target(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        bm.set_bot_schedule_target(self.store, self.bot, 0, "groups")
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(sent_to, [(-100, "Good morning!")])
        # Next day, target "all": users + groups all get it.
        bm.set_bot_schedule_target(self.store, self.bot, 0, "all")
        n2 = await bm.run_schedule_tick(
            self.store, datetime(2026, 12, 10, 4, 0,
                                 tzinfo=timezone.utc))
        self.assertEqual(n2, 1)
        self.assertEqual(sent_to[1:], [(555, "Good morning!"),
                                       (777, "Good morning!"),
                                       (-100, "Good morning!")])

    async def test_send_schedule_now_honours_target(self):
        class _FakeChild:
            def __init__(self):
                self.sent = []

            async def send_message(self, uid, text, **_kw):
                self.sent.append((uid, text))

        bm.set_bot_schedule_target(self.store, self.bot, 0, "users")
        fake = _FakeChild()
        ok, sent, info = await bm.send_schedule_now(
            fake, self.store, self.bot, 0)
        self.assertTrue(ok, info)
        self.assertEqual(sent, 2)
        self.assertEqual(fake.sent, [(555, "Good morning!"),
                                     (777, "Good morning!")])
        bm.set_bot_schedule_target(self.store, self.bot, 0, "groups")
        fake2 = _FakeChild()
        ok, sent, info = await bm.send_schedule_now(
            fake2, self.store, self.bot, 0)
        self.assertTrue(ok, info)
        self.assertEqual(sent, 1)
        self.assertEqual(fake2.sent, [(-100, "Good morning!")])

    async def test_kwclear_flow_confirm_and_clear(self):
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        bm.record_keyword_hit(self.bot, "hi")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("keywords", bot_id=self.bot["id"])
            q = await h.callback(f"kwclear:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Saare keywords saaf kar dun?", text)
            self.assertIn("2 keywords hain", text)
            q2 = await h.callback(f"kwclear_yes:{self.bot['id']}")
            text2 = q2.message.edited[-1][0]
            self.assertIn("2 keywords saaf kar diye 🙂", text2)
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["keywords"], {})
            self.assertEqual(got["keyword_hits"], {})
            # The re-rendered Keywords screen shows the empty state.
            self.assertIn("0/10 keywords", text2)

    async def test_kwclear_flow_empty_shows_polite(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("keywords", bot_id=self.bot["id"])
            q = await h.callback(f"kwclear:{self.bot['id']}")
            self.assertIn("Pehle se koi keyword nahi hai 🙂",
                          q.message.edited[-1][0])
            # Nothing cleared — and no confirm screen was pushed.
            self.assertEqual(h.sess()["nav"].current()[0], "keywords")


class TestV1132(unittest.TestCase):
    """v1.1.32: /motivate rotation (Motivation template), schedule
    list sorted by time, keywords export, custom-commands export,
    Stats total keyword replies.

    NOTE on the brief: three of the five briefed items already
    existed in code and were verified, not built — the Motivation
    template itself (key "motivation", /motivate fixed text), the
    "Weekend" schedule repeat (key "weekend", picker + loop +
    next-run), and the About text editor (My Bots -> about: +
    set_bot_about_text + /about + child_about quick button). The
    parent brief's backup (1) (Stats top command) also already
    existed (cmd_counts + top_commands + Stats "Top commands").
    Replacements, per the brief's backup rule: /motivate rotation
    (the brief's (a) behaviour, missing from the existing template),
    schedule list sorted by time (backup (2)), custom-commands
    export and Stats total keyword replies (new picks, same
    export/stats patterns). The brief's (d) "AI Hindi only" toggle
    duplicates the v1.1.7 ai_lang picker (Hindi appends "Reply in
    Hindi (Devanagari script)." to the built prompt, composing with
    tone + custom prompt) — a second toggle would be two controls
    for the same behaviour, so it was NOT built."""

    # Wed 2026-12-09 17:21 IST = 11:51 UTC (cycle 28 run time).
    NOW_UTC = datetime(2026, 12, 9, 11, 51, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) /motivate rotation ------------------------------------
    def test_motivation_template_has_lines(self):
        # (v1.1.41) GK Bot added — the count is now 33.
        self.assertEqual(len(bm.TEMPLATES), 36)
        tpl = bm.TEMPLATES["motivation"]
        self.assertEqual(tpl["label"], "💪 Motivation Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"motivate", "inspire", "sad", "tired"})
        self.assertIn("/motivate", tpl["patch"]["commands"])
        self.assertEqual(len(tpl["patch"]["motivation_lines"]), 5)
        self.assertEqual(tpl["patch"]["commands"]["/motivate"]["text"],
                         bm.MOTIVATION_LINES[0])

    def test_apply_motivation_template(self):
        self.assertTrue(bm.apply_template(self.bot, "motivation"))
        self.assertEqual(self.bot["motivation_lines"],
                         bm.MOTIVATION_LINES)
        self.assertEqual(self.bot["commands"]["/motivate"]["text"],
                         bm.MOTIVATION_LINES[0])
        self.assertEqual(
            self.bot["keywords"]["tired"],
            "😴 Thak gaye ho? Thoda rest lo, paani piyo — phir dobara shuru karo. Haar mat maano 💪")
        self.assertFalse(self.bot["ai_chat"])

    def test_apply_other_template_clears_motivation_lines(self):
        bm.apply_template(self.bot, "motivation")
        self.assertEqual(len(self.bot["motivation_lines"]), 5)
        bm.apply_template(self.bot, "tech")
        self.assertEqual(self.bot["motivation_lines"], [])
        self.assertEqual(len(self.bot["tech_tips"]), 5)

    def test_motivate_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "motivation")
        self.bot["msg_count"] = 0
        self.assertEqual(
            bm.route_child_message(self.bot, "/motivate", 555)["text"],
            bm.MOTIVATION_LINES[0])
        self.bot["msg_count"] = 1
        self.assertEqual(
            bm.route_child_message(self.bot, "/motivate", 555)["text"],
            bm.MOTIVATION_LINES[1])
        # Wraps around after the 5th line.
        self.bot["msg_count"] = 5
        self.assertEqual(
            bm.route_child_message(self.bot, "/motivate", 555)["text"],
            bm.MOTIVATION_LINES[0])

    def test_motivate_falls_through_without_list(self):
        self.bot["commands"]["/motivate"] = {
            "text": "Fixed line yahan", "buttons": []}
        r = bm.route_child_message(self.bot, "/motivate", 555)
        self.assertEqual(r["text"], "Fixed line yahan")

    def test_motivate_backfill_old_bot(self):
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        b = data["bots"][self.bot["id"]]
        b.pop("motivation_lines", None)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["motivation_lines"], [])
        # A damaged motivation_lines value is reset, never trusted.
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["bots"][self.bot["id"]]["motivation_lines"] = "nope"
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = bm.Store(self.path).get_bot(self.bot["id"])
        self.assertEqual(got["motivation_lines"], [])

    def test_motivate_export_import_roundtrip(self):
        bm.apply_template(self.bot, "motivation")
        raw = bm.export_data_bytes(self.store)
        ok, info = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok, info)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["motivation_lines"], bm.MOTIVATION_LINES)

    # -- (b) Schedule list sorted by time --------------------------
    def _add_three_schedules(self):
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        bm.add_bot_schedule(self.store, self.bot, "12:00", "Dopahar")
        return self.store.get_bot(self.bot["id"])

    def test_sorted_schedule_indices_orders_by_time(self):
        bot = self._add_three_schedules()
        self.assertEqual([s["time"] for s in bot["schedules"]],
                         ["18:00", "09:30", "12:00"])
        self.assertEqual(bm.sorted_schedule_indices(bot), [1, 2, 0])

    def test_sorted_schedule_indices_invalid_time_last(self):
        bot = self._add_three_schedules()
        bot["schedules"][1]["time"] = "xx"
        # 09:30 gone invalid -> sorts last; the rest keep order.
        self.assertEqual(bm.sorted_schedule_indices(bot), [2, 0, 1])
        self.assertEqual(bm.schedule_sort_key({"time": "xx"}), "99:99")
        self.assertEqual(bm.schedule_sort_key({"time": "09:30"}),
                         "09:30")

    def test_sorted_schedule_indices_ties_keep_stored_order(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Pehla")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Doosra")
        bot = self.store.get_bot(self.bot["id"])
        self.assertEqual(bm.sorted_schedule_indices(bot), [0, 1])

    def test_schedules_kb_buttons_follow_sorted_order(self):
        bot = self._add_three_schedules()
        kb = bm.schedules_kb(bot)
        cbs = _kb_callbacks(kb)
        # First delete button addresses stored index 1 (09:30),
        # not stored index 0 (18:00).
        dels = [c for c in cbs if c.startswith("scheddel:")]
        self.assertEqual(dels, [
            f"scheddel:{bot['id']}:1",
            f"scheddel:{bot['id']}:2",
            f"scheddel:{bot['id']}:0",
        ])
        # Every other per-schedule button uses the same stored index.
        self.assertIn(f"schedtog:{bot['id']}:1", cbs)
        self.assertIn(f"schednow:{bot['id']}:2", cbs)
        self.assertIn(f"scheddup:{bot['id']}:0", cbs)

    def test_all_schedules_text_sorted_by_time(self):
        self._add_three_schedules()
        other, err = self.store.create_bot(
            111, "TOKEN-y", "Second Bot", "secondbot")
        self.assertIsNone(err)
        bm.add_bot_schedule(self.store, other, "07:00", "Jaldi")
        text = bm.all_schedules_text(self.store)
        self.assertLess(text.index("07:00"), text.index("09:30"))
        self.assertLess(text.index("09:30"), text.index("12:00"))
        self.assertLess(text.index("12:00"), text.index("18:00"))

    # -- (e) Keywords export ---------------------------------------
    def test_keywords_export_text(self):
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        # A multi-reply keyword joins its replies with " | ".
        self.bot["keywords"]["multi"] = ["pehla", "doosra"]
        body = bm.build_keywords_export_text(self.bot)
        self.assertEqual(body.split("\n"), [
            "hi → Hiee! 🙂",
            "multi → pehla | doosra",
            "price → Plans dekho",
        ])

    def test_keywords_export_text_empty(self):
        self.assertEqual(bm.build_keywords_export_text(self.bot), "")
        self.bot["keywords"] = "nope"
        self.assertEqual(bm.build_keywords_export_text(self.bot), "")

    def test_keywords_kb_has_export_button(self):
        cbs = _kb_callbacks(bm.keywords_kb(self.bot))
        self.assertIn(f"kwexp:{self.bot['id']}", cbs)

    # -- custom-commands export ------------------------------------
    def test_custom_commands_export_text(self):
        self.bot["custom_commands"] = {
            "/hello": "Hi!", "/bye": "Bye!"}
        body = bm.build_custom_commands_export_text(self.bot)
        self.assertEqual(body.split("\n"), [
            "/bye → Bye!",
            "/hello → Hi!",
        ])

    def test_custom_commands_export_text_empty(self):
        self.assertEqual(
            bm.build_custom_commands_export_text(self.bot), "")
        self.bot["custom_commands"] = "nope"
        self.assertEqual(
            bm.build_custom_commands_export_text(self.bot), "")

    def test_customcmds_kb_has_export_button(self):
        cbs = _kb_callbacks(bm.customcmds_kb(self.bot))
        self.assertIn(f"cmdexp:{self.bot['id']}", cbs)

    # -- Stats total keyword replies -------------------------------
    def test_keyword_replies_total(self):
        bm.record_keyword_hit(self.bot, "hi")
        bm.record_keyword_hit(self.bot, "hi")
        bm.record_keyword_hit(self.bot, "price")
        self.assertEqual(bm.keyword_replies_total(self.bot), 3)

    def test_keyword_replies_total_empty_and_damaged(self):
        self.assertEqual(bm.keyword_replies_total(self.bot), 0)
        self.bot["keyword_hits"] = "nope"
        self.assertEqual(bm.keyword_replies_total(self.bot), 0)
        self.bot["keyword_hits"] = {"hi": 2, "bad": "x", "neg": -1}
        self.assertEqual(bm.keyword_replies_total(self.bot), 2)

    def test_stats_text_shows_keyword_replies(self):
        bm.record_keyword_hit(self.bot, "hi")
        bm.record_keyword_hit(self.bot, "hi")
        bm.record_keyword_hit(self.bot, "price")
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Keyword replies: 3", text)
        self.assertIn("Top keyword: hi (×2)", text)

    def test_stats_export_shows_keyword_replies(self):
        bm.record_keyword_hit(self.bot, "hi")
        body = bm.build_stats_export_text(self.bot)
        self.assertIn("Keyword replies: 1", body)


class TestV1132Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.32 flows: the keywords + custom-commands export buttons
    send the .txt document (and stay polite when empty), and the
    Schedules screen lists earliest time first with buttons that
    still address the stored schedule."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        self.store.set_bot(self.bot)

    async def test_kwexp_flow_sends_document(self):
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("keywords", bot_id=self.bot["id"])
            q = await h.callback(f"kwexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            body, caption = q.message.documents[0]
            self.assertEqual(
                body.getvalue().decode("utf-8").split("\n"), [
                    "hi → Hiee! 🙂",
                    "price → Plans dekho",
                ])
            self.assertIn("Keywords", caption)
            self.assertIn("(2 keywords)", caption)

    async def test_kwexp_flow_empty_shows_polite(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("keywords", bot_id=self.bot["id"])
            q = await h.callback(f"kwexp:{self.bot['id']}")
            self.assertIn("Pehle se koi keyword nahi hai 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(q.message.documents, [])

    async def test_cmdexp_flow_sends_document(self):
        self.bot["custom_commands"] = {"/hello": "Hi!"}
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("customcmds", bot_id=self.bot["id"])
            q = await h.callback(f"cmdexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            body, caption = q.message.documents[0]
            self.assertEqual(body.getvalue().decode("utf-8"),
                             "/hello → Hi!")
            self.assertIn("Custom commands", caption)
            self.assertIn("(1 commands)", caption)

    async def test_cmdexp_flow_empty_shows_polite(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("customcmds", bot_id=self.bot["id"])
            q = await h.callback(f"cmdexp:{self.bot['id']}")
            self.assertIn("Abhi koi custom command nahi hai 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(q.message.documents, [])

    async def test_schedules_screen_sorted_flow(self):
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = _FakeQuery(self.OWNER, "noop")
            await bm.show_screen(q, self.store, h.sess())
            text, kb = q.message.edited[-1]
            # Text lists 09:30 before 18:00 even though it was
            # added second.
            self.assertLess(text.index("09:30"), text.index("18:00"))
            # The first delete button addresses stored index 1
            # (the 09:30 schedule), not stored index 0.
            cbs = _kb_callbacks(kb)
            dels = [c for c in cbs if c.startswith("scheddel:")]
            self.assertEqual(dels, [
                f"scheddel:{self.bot['id']}:1",
                f"scheddel:{self.bot['id']}:0",
            ])


class TestV1133(unittest.TestCase):
    """v1.1.33: Finance Bot template (26th), Stats pichle-7-din total,
    per-bot feedbacks view, saare schedules hatao, child-bot /time.

    NOTE on the brief: one of the five briefed items already
    existed in code and was verified, not built — Owner Panel ->
    "💬 Feedbacks" (v1.1.15, screen "panel_feedbacks", helper
    feedbacks_text): ALL child bots' feedbacks, newest first, cap
    MAX_FEEDBACKS_SHOWN (20), each line bot name + user name +
    feedback text. The brief asked for the same screen with cap
    10 — a duplicate, so it was NOT rebuilt. Replacement, per the
    brief's backup rule: the per-bot feedbacks view below (same
    feedbacks area, genuinely new — only the count existed on
    Stats). The Stats "Is hafte" line is NOT the same as the new
    rolling total: it counts the Mon–Sun calendar week from
    weekly_msgs, while msgs_last_7d_total sums msg_history."""

    # Wed 2026-12-09 17:51 IST = 12:21 UTC (cycle 29 run time).
    NOW_UTC = datetime(2026, 12, 9, 12, 21, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Finance Bot template ----------------------------------
    def test_finance_template_is_26th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        # "nature" is last now (v1.1.44) — finance sits just
        # before horoscope.
        self.assertEqual(list(bm.TEMPLATES)[-11], "finance")
        tpl = bm.TEMPLATES["finance"]
        self.assertEqual(tpl["label"], "💰 Finance Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"paise", "bachat", "budget", "kharcha"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/tip", "/about"})
        self.assertIn("Money-saving tip",
                      tpl["patch"]["commands"]["/tip"]["text"])
        self.assertIn("finance",
                      tpl["patch"]["welcome"].lower())

    def test_apply_finance_template(self):
        self.assertTrue(bm.apply_template(self.bot, "finance"))
        self.assertIn("finance", self.bot["welcome"].lower())
        self.assertIn("Money-saving tip",
                      self.bot["commands"]["/tip"]["text"])
        self.assertEqual(
            self.bot["keywords"]["budget"],
            "💰 Budget banana hai? /tip likho — paise sambhalne ki tip milegi!")
        self.assertFalse(self.bot["ai_chat"])
        # Re-templating replaces the commands (no /tip on Tech Bot).
        bm.apply_template(self.bot, "tech")
        self.assertNotIn("/tip", self.bot["commands"])

    def test_finance_tip_routes(self):
        bm.apply_template(self.bot, "finance")
        r = bm.route_child_message(self.bot, "/tip", 999)
        self.assertIn("Money-saving tip", r["text"])
        r = bm.route_child_message(self.bot, "paise bachane hain", 999)
        self.assertIn("/tip", r["text"])

    def test_newbot_picker_lists_finance(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:finance", cbs)
        self.assertEqual(len([c for c in cbs if c.startswith("tpl:")]),
                         36)

    # -- (b) Stats pichle 7 din total -------------------------------
    def test_msgs_last_7d_total_sums_history(self):
        self.bot["msg_history"] = {"2026-12-09": 5, "2026-12-08": 4,
                                   "2026-12-07": 3}
        self.assertEqual(bm.msgs_last_7d_total(self.bot), 12)
        self.bot["msg_history"] = {}
        self.assertEqual(bm.msgs_last_7d_total(self.bot), 0)
        # Damaged values never count and never crash: only int
        # values add up, whatever the date key looks like.
        self.bot["msg_history"] = {"2026-12-09": "junk", "bad": 4}
        self.assertEqual(bm.msgs_last_7d_total(self.bot), 4)
        self.bot["msg_history"] = "junk"
        self.assertEqual(bm.msgs_last_7d_total(self.bot), 0)

    def test_msgs_last_7d_total_differs_from_calendar_week(self):
        # Calendar week (Mon–Sun) says 5; the rolling 7-day sum
        # says 9 — two different numbers on purpose.
        self.bot["weekly_msgs"] = {
            "week_start": bm.monday_ist_str(self.NOW_UTC), "count": 5}
        self.bot["msg_history"] = {"2026-12-09": 4, "2026-12-08": 3,
                                   "2026-12-07": 2}
        self.assertEqual(
            bm.weekly_msgs_count(self.bot, now=self.NOW_UTC), 5)
        self.assertEqual(bm.msgs_last_7d_total(self.bot), 9)

    def test_stats_screen_and_export_show_7d_total(self):
        self.bot["msg_history"] = {"2026-12-09": 5, "2026-12-08": 4,
                                   "2026-12-07": 3}
        self.assertIn("Pichle 7 din (total): 12 msgs",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Pichle 7 din (total): 12 msgs",
                      bm.build_stats_export_text(self.bot))

    # -- (c) Per-bot feedbacks view (replacement) -------------------
    def test_bot_feedbacks_text_newest_first_cap_10(self):
        for i in range(12):
            bm.record_feedback(self.bot, 100 + i, f"User{i}",
                               f"feedback {i}")
        # Per-bot inbox keeps the last 10 (newest first).
        self.assertEqual(len(self.bot["feedbacks"]), 10)
        text = bm.bot_feedbacks_text(self.bot)
        self.assertIn("User11", text)
        self.assertIn("feedback 11", text)
        self.assertNotIn("User0", text)
        self.assertNotIn("feedback 0", text)
        self.assertLess(text.index("User11"), text.index("User10"))

    def test_bot_feedbacks_text_empty_and_long(self):
        self.assertIn("Abhi koi feedback nahi hai.",
                      bm.bot_feedbacks_text(self.bot))
        bm.record_feedback(self.bot, 1, "Rahul", "x" * 100)
        text = bm.bot_feedbacks_text(self.bot)
        self.assertIn("Rahul", text)
        self.assertIn("…", text)

    def test_manage_kb_has_feedbacks_button(self):
        cbs = _kb_callbacks(bm.manage_kb(self.bot))
        self.assertIn(f"bfeedback:{self.bot['id']}", cbs)

    def test_owner_panel_all_feedbacks_untouched(self):
        # The v1.1.15 all-bots screen still aggregates across bots.
        bot2 = _make_bot(self.store, owner=111)
        bm.record_feedback(self.bot, 1, "Rahul", "bot1 achha hai")
        bm.record_feedback(bot2, 2, "Simran", "bot2 achha hai")
        text = bm.feedbacks_text(self.store)
        self.assertIn("Rahul", text)
        self.assertIn("Simran", text)

    # -- (d) Saare schedules hatao ----------------------------------
    def test_clear_all_bot_schedules_removes_only_this_bot(self):
        bot2 = _make_bot(self.store, owner=111)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam")
        bm.add_bot_schedule(self.store, bot2, "12:00", "Dopahar")
        self.assertEqual(
            bm.clear_all_bot_schedules(self.store, self.bot), 2)
        self.assertEqual(self.bot["schedules"], [])
        self.assertEqual(len(bot2["schedules"]), 1)
        # Empty already: 0, no crash, other bot still untouched.
        self.assertEqual(
            bm.clear_all_bot_schedules(self.store, self.bot), 0)
        self.assertEqual(len(bot2["schedules"]), 1)

    def test_clear_all_preserves_other_bot_fields(self):
        bm.apply_template(self.bot, "finance")
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        bm.clear_all_bot_schedules(self.store, self.bot)
        self.assertEqual(self.bot["schedules"], [])
        self.assertIn("hi", self.bot["keywords"])
        self.assertIn("/tip", self.bot["commands"])

    def test_schedules_kb_clear_button_only_when_schedules(self):
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertNotIn(f"schedclear:{self.bot['id']}", cbs)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedclear:{self.bot['id']}", cbs)

    # -- (e) Child-bot /time ----------------------------------------
    def test_time_replies_ist_date_and_time(self):
        epoch = self.NOW_UTC.timestamp()
        r = bm.route_child_message(self.bot, "/time", 999, now=epoch)
        # 12:21 UTC = 17:51 IST on 09 Dec 2026.
        self.assertEqual(r["text"], "📅 09 Dec 2026\n🕐 05:51 PM IST")
        self.assertFalse(r["ai"])

    def test_time_works_in_group(self):
        epoch = self.NOW_UTC.timestamp()
        r = bm.route_child_message(self.bot, "/time", 999, now=epoch,
                                   is_group=True)
        self.assertEqual(r["text"], "📅 09 Dec 2026\n🕐 05:51 PM IST")

    def test_time_not_counted_as_command(self):
        bm.record_bot_message(self.bot, "/time")
        self.assertEqual(self.bot["msg_count"], 1)
        self.assertEqual(self.bot["cmd_count"], 0)
        self.assertEqual(self.bot["cmd_counts"], {})

    def test_time_is_reserved_and_in_menu(self):
        self.assertFalse(bm.add_bot_custom_command(
            self.store, self.bot, "/time", "fake")[0])
        self.assertIn("/time", bm.RESERVED_COMMANDS)
        menu = bm.build_child_menu_commands(self.bot)
        self.assertIn(("/time", "Aaj ki date aur time"), menu)
        # A template never duplicates the base /time entry.
        bm.apply_template(self.bot, "finance")
        cmds = [c for c, _ in bm.build_child_menu_commands(self.bot)]
        self.assertEqual(cmds.count("/time"), 1)


class TestV1133Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.33 flows: the Schedules clear-all Confirm step deletes
    only that bot's schedules (Cancel keeps them), and the per-bot
    feedbacks screen lists that bot's feedbacks."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        self.store.set_bot(self.bot)

    async def test_schedules_clear_all_flow(self):
        other = _make_bot(self.store, owner=self.OWNER)
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam")
        bm.add_bot_schedule(self.store, other, "12:00", "Dopahar")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedclear:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Saare schedules hatao?", text)
            self.assertIn("2 schedules", text)
            q = await h.callback(f"schedclearok:{self.bot['id']}")
            self.assertIn("2 schedules hata diye.",
                          q.message.edited[-1][0])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["schedules"], [])
        self.assertEqual(
            len(self.store.get_bot(other["id"])["schedules"]), 1)

    async def test_schedules_clear_cancel_keeps_schedules(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        bm.add_bot_schedule(self.store, self.bot, "18:00", "Shaam")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            await h.callback(f"schedclear:{self.bot['id']}")
            q = await h.callback(f"sched:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("09:30", text)
            self.assertIn("18:00", text)
        self.assertEqual(
            len(self.store.get_bot(self.bot["id"])["schedules"]), 2)

    async def test_botfeedbacks_flow(self):
        bm.record_feedback(self.bot, 1, "Rahul", "bot bahut achha hai")
        bm.record_feedback(self.bot, 2, "Simran", "tip wala bot mast")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback(f"bfeedback:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Rahul", text)
            self.assertIn("bot bahut achha hai", text)
            self.assertIn("Simran", text)
            self.assertIn("tip wala bot mast", text)

    async def test_botfeedbacks_flow_empty(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            q = await h.callback(f"bfeedback:{self.bot['id']}")
            self.assertIn("Abhi koi feedback nahi hai.",
                          q.message.edited[-1][0])


class TestV1134(unittest.TestCase):
    """v1.1.34: schedule repeat "Yearly", per-bot "Saare banned words
    saaf karo", per-bot "Saare custom commands saaf karo", Owner
    Panel "Saare keywords" + "Saare custom commands" overviews,
    /rules reserved (drive-by hardening).

    NOTE on the brief: three of the five briefed items already
    existed in code and were verified, not built —
    (a) the Music Bot template (v1.1.15, TEMPLATES["music"]: label
    "🎵 Music Bot", /song command, keywords gaana/music/song);
    (b) child-bot /rules (v1.1.14: route_child_message serves
    bot_rules_text — the owner's custom text when set, else the
    default group rules — DM + group, and CHILD_MENU_COMMANDS
    already lists ("/rules", "Group rules")); the only gap was
    "/rules" missing from RESERVED_COMMANDS, closed here;
    (c) the Stats last-7-days daily breakdown (v1.1.20:
    msg_history_lines + the "Pichle 7 din:" block in
    bot_detail_stats_text — one "YYYY-MM-DD: N msgs" line per day,
    newest first — already visibly different from both the
    "Is hafte" calendar-week line and the v1.1.33 "Pichle 7 din
    (total)" line). Replacements, per the brief's backup rule:
    Yearly repeat, clear-all banned words, and the Owner Panel
    custom-commands overview."""

    # Wed 2026-12-09 18:22 IST = 12:52 UTC (cycle 30 run time).
    NOW_UTC = datetime(2026, 12, 9, 12, 52, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (sub 1) Schedule repeat "Yearly" ---------------------------
    def test_yearly_repeat_due_jan_first_only(self):
        jan1 = datetime(2027, 1, 1, 4, 0,
                        tzinfo=timezone.utc).astimezone(bm.IST)
        jan2 = datetime(2027, 1, 2, 4, 0,
                        tzinfo=timezone.utc).astimezone(bm.IST)
        dec31 = datetime(2026, 12, 31, 4, 0,
                         tzinfo=timezone.utc).astimezone(bm.IST)
        self.assertTrue(
            bm.schedule_repeat_due({"repeat": "yearly"}, jan1))
        self.assertFalse(
            bm.schedule_repeat_due({"repeat": "yearly"}, jan2))
        self.assertFalse(
            bm.schedule_repeat_due({"repeat": "yearly"}, dec31))

    def test_set_repeat_yearly_ok_and_label(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        ok, info = bm.set_bot_schedule_repeat(
            self.store, self.bot, 0, "yearly")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["repeat"], "yearly")
        self.assertEqual(
            bm.schedule_repeat_label(self.bot["schedules"][0]),
            "Yearly")
        self.assertIn("Yearly", info)
        # The invalid-repeat error now names Yearly as a real pick.
        ok, info = bm.set_bot_schedule_repeat(
            self.store, self.bot, 0, "hourly")
        self.assertFalse(ok)
        self.assertIn("Yearly", info)
        self.assertEqual(self.bot["schedules"][0]["repeat"], "yearly")

    def test_next_run_yearly_reaches_next_jan_first(self):
        # From 09 Dec 2026, a 09:30 yearly schedule fires next on
        # 1 Jan 2027 — the 366-day lookahead reaches it.
        nxt = bm.next_schedule_run(
            {"time": "09:30", "repeat": "yearly"}, now=self.NOW_UTC)
        self.assertIsNotNone(nxt)
        self.assertEqual((nxt.year, nxt.month, nxt.day), (2027, 1, 1))
        self.assertEqual((nxt.hour, nxt.minute), (9, 30))
        # Past 09:30 on 1 Jan 2027 itself: next run is 1 Jan 2028.
        jan1_late = datetime(2027, 1, 1, 4, 30, tzinfo=timezone.utc)
        nxt2 = bm.next_schedule_run(
            {"time": "09:30", "repeat": "yearly"}, now=jan1_late)
        self.assertEqual((nxt2.year, nxt2.month, nxt2.day),
                         (2028, 1, 1))
        # The longer lookahead did not break monthly: from 09 Dec
        # 2026 a monthly 09:30 schedule still lands on 1 Jan 2027.
        nxt3 = bm.next_schedule_run(
            {"time": "09:30", "repeat": "monthly"}, now=self.NOW_UTC)
        self.assertEqual((nxt3.year, nxt3.month, nxt3.day),
                         (2027, 1, 1))

    def test_yearly_due_schedules_only_on_jan_first(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Saalana!")
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "yearly")
        jan1 = datetime(2027, 1, 1, 4, 0, tzinfo=timezone.utc)
        jan2 = datetime(2027, 1, 2, 4, 0, tzinfo=timezone.utc)
        due_jan1 = [s["text"] for _b, s in
                    bm.due_schedules(self.store, jan1)]
        self.assertEqual(due_jan1, ["Saalana!"])
        due_jan2 = [s["text"] for _b, s in
                    bm.due_schedules(self.store, jan2)]
        self.assertEqual(due_jan2, [])

    def test_repeat_picker_has_yearly_button(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedrep:{self.bot['id']}:0:yearly", cbs)
        self.assertIn(f"schedrep:{self.bot['id']}:0:monthly", cbs)

    # -- (b) /rules reserved (drive-by hardening) -------------------
    def test_rules_is_reserved_and_in_menu(self):
        self.assertFalse(bm.add_bot_custom_command(
            self.store, self.bot, "/rules", "fake")[0])
        self.assertIn("/rules", bm.RESERVED_COMMANDS)
        menu = bm.build_child_menu_commands(self.bot)
        self.assertIn(("/rules", "Group rules"), menu)
        # A template never duplicates the base /rules entry.
        bm.apply_template(self.bot, "welcome")
        cmds = [c for c, _ in bm.build_child_menu_commands(self.bot)]
        self.assertEqual(cmds.count("/rules"), 1)

    def test_rules_routes_custom_then_default_dm_and_group(self):
        r = bm.route_child_message(self.bot, "/rules", 999)
        self.assertIn("Group Rules", r["text"])
        self.assertFalse(r["ai"])
        r = bm.route_child_message(self.bot, "/rules", 999,
                                   is_group=True)
        self.assertIn("Group Rules", r["text"])
        ok, _ = bm.set_bot_rules_text(self.store, self.bot,
                                      "Mere rules: no spam.")
        self.assertTrue(ok)
        r = bm.route_child_message(self.bot, "/rules", 999)
        self.assertEqual(r["text"], "Mere rules: no spam.")
        r = bm.route_child_message(self.bot, "/rules", 999,
                                   is_group=True)
        self.assertEqual(r["text"], "Mere rules: no spam.")

    # -- (sub 2) Saare banned words saaf karo -----------------------
    def test_clear_bot_banned_words_removes_only_this_bot(self):
        bot2 = _make_bot(self.store, owner=111)
        for w in ("spam", "bad"):
            self.assertTrue(
                bm.add_bot_banned_word(self.store, self.bot, w)[0])
        self.assertTrue(
            bm.add_bot_banned_word(self.store, bot2, "junk")[0])
        self.assertEqual(
            bm.clear_bot_banned_words(self.store, self.bot), 2)
        self.assertEqual(self.bot["banned_words"], [])
        self.assertEqual(bot2["banned_words"], ["junk"])
        # Empty already: 0, no crash, other bot still untouched.
        self.assertEqual(
            bm.clear_bot_banned_words(self.store, self.bot), 0)
        self.assertEqual(bot2["banned_words"], ["junk"])

    def test_clear_banned_preserves_other_bot_fields(self):
        bm.apply_template(self.bot, "finance")
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah")
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        bm.clear_bot_banned_words(self.store, self.bot)
        self.assertEqual(self.bot["banned_words"], [])
        self.assertIn("hi", self.bot["keywords"])
        self.assertIn("/price", self.bot["custom_commands"])
        self.assertIn("/tip", self.bot["commands"])
        self.assertEqual(len(self.bot["schedules"]), 1)

    def test_banned_kb_clear_button_only_when_words(self):
        cbs = _kb_callbacks(bm.banned_kb(self.bot))
        self.assertNotIn(f"bannedclear:{self.bot['id']}", cbs)
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        cbs = _kb_callbacks(bm.banned_kb(self.bot))
        self.assertIn(f"bannedclear:{self.bot['id']}", cbs)

    def test_banned_words_text_matches_screen(self):
        # The extracted helper renders exactly the old screen text.
        self.assertIn("0/10 words", bm.banned_words_text(self.bot))
        self.assertIn("Abhi koi banned word nahi hai",
                      bm.banned_words_text(self.bot))
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        text = bm.banned_words_text(self.bot)
        self.assertIn("1/10 words", text)
        self.assertIn("• `spam`", text)

    # -- (d) Saare custom commands saaf karo -----------------------
    def test_clear_bot_custom_commands_removes_only_this_bot(self):
        bot2 = _make_bot(self.store, owner=111)
        self.assertTrue(bm.add_bot_custom_command(
            self.store, self.bot, "/price", "₹100")[0])
        self.assertTrue(bm.add_bot_custom_command(
            self.store, self.bot, "/hello", "Hi!")[0])
        self.assertTrue(bm.add_bot_custom_command(
            self.store, bot2, "/other", "x")[0])
        self.assertEqual(
            bm.clear_bot_custom_commands(self.store, self.bot), 2)
        self.assertEqual(self.bot["custom_commands"], {})
        self.assertEqual(list(bot2["custom_commands"]), ["/other"])
        self.assertEqual(
            bm.clear_bot_custom_commands(self.store, self.bot), 0)

    def test_clear_commands_preserves_template_commands(self):
        bm.apply_template(self.bot, "finance")
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        bm.clear_bot_custom_commands(self.store, self.bot)
        self.assertEqual(self.bot["custom_commands"], {})
        # Template commands (/tip) are NOT custom commands.
        self.assertIn("/tip", self.bot["commands"])

    def test_customcmds_kb_clear_button_only_when_commands(self):
        cbs = _kb_callbacks(bm.customcmds_kb(self.bot))
        self.assertNotIn(f"cmdclear:{self.bot['id']}", cbs)
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        cbs = _kb_callbacks(bm.customcmds_kb(self.bot))
        self.assertIn(f"cmdclear:{self.bot['id']}", cbs)

    def test_customcmds_text_matches_screen(self):
        self.assertIn("0/10 commands", bm.customcmds_text(self.bot))
        self.assertIn("Abhi koi custom command nahi hai",
                      bm.customcmds_text(self.bot))
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        text = bm.customcmds_text(self.bot)
        self.assertIn("1/10 commands", text)
        self.assertIn("• `/price` → ₹100", text)

    # -- (e) Owner Panel "Saare keywords" ---------------------------
    def test_all_keywords_text_lists_all_bots_sorted(self):
        bot2 = _make_bot(self.store, owner=111)
        bot2["name"] = "Alpha Bot"
        self.store.set_bot(bot2)
        bm.add_bot_keyword(self.store, self.bot, "zebra", "Z reply")
        bm.add_bot_keyword(self.store, bot2, "apple", "A reply")
        text = bm.all_keywords_text(self.store)
        self.assertIn("Total keywords: 2", text)
        self.assertIn("Alpha Bot — `apple` → A reply", text)
        self.assertIn("Test Bot — `zebra` → Z reply", text)
        self.assertLess(text.index("Alpha Bot"), text.index("Test Bot"))

    def test_all_keywords_text_truncates_long_reply(self):
        bm.add_bot_keyword(self.store, self.bot, "hi", "x" * 100)
        text = bm.all_keywords_text(self.store)
        self.assertIn("x" * 40, text)
        self.assertNotIn("x" * 41, text)

    def test_all_keywords_text_empty(self):
        text = bm.all_keywords_text(self.store)
        self.assertIn("Total keywords: 0", text)
        self.assertIn("Abhi koi keyword nahi hai", text)

    def test_all_keywords_text_cap_30(self):
        for owner in (222, 333, 444, 555):
            b = _make_bot(self.store, owner=owner)
            for i in range(10):
                bm.add_bot_keyword(self.store, b, f"kw{i}",
                                   f"reply {i}")
        text = bm.all_keywords_text(self.store)
        self.assertIn("Total keywords: 40", text)
        self.assertIn("…aur 10 keywords", text)
        self.assertEqual(text.count("• "), 30)

    # -- (sub 3) Owner Panel "Saare custom commands" ---------------
    def test_all_custom_commands_text_lists_custom_only(self):
        bm.apply_template(self.bot, "finance")
        bm.add_bot_custom_command(self.store, self.bot, "/hello",
                                  "Hello dost!")
        text = bm.all_custom_commands_text(self.store)
        self.assertIn("Total custom commands: 1", text)
        self.assertIn("Test Bot — `/hello` → Hello dost!", text)
        # Template commands (/tip) are not custom commands.
        self.assertNotIn("/tip", text)

    def test_all_custom_commands_text_sorted_and_empty(self):
        bot2 = _make_bot(self.store, owner=222)
        bot2["name"] = "Alpha Bot"
        self.store.set_bot(bot2)
        bm.add_bot_custom_command(self.store, self.bot, "/zeta", "Z")
        bm.add_bot_custom_command(self.store, bot2, "/alpha", "A")
        text = bm.all_custom_commands_text(self.store)
        self.assertIn("Total custom commands: 2", text)
        self.assertLess(text.index("Alpha Bot"), text.index("Test Bot"))
        # Empty store reads empty.
        store2, _ = _make_store()
        text2 = bm.all_custom_commands_text(store2)
        self.assertIn("Total custom commands: 0", text2)
        self.assertIn("Abhi koi custom command nahi hai", text2)

    def test_all_custom_commands_text_cap_30(self):
        for owner in (222, 333, 444, 555):
            b = _make_bot(self.store, owner=owner)
            for i in range(10):
                bm.add_bot_custom_command(
                    self.store, b, f"/c{i}", f"reply {i}")
        text = bm.all_custom_commands_text(self.store)
        self.assertIn("Total custom commands: 40", text)
        self.assertIn("…aur 10 commands", text)
        self.assertEqual(text.count("• "), 30)

    def test_panel_kb_has_new_overview_buttons(self):
        cbs = _kb_callbacks(bm.panel_kb(self.store))
        self.assertIn("panel_keywords", cbs)
        self.assertIn("panel_customcmds", cbs)
        self.assertIn("panel_schedules", cbs)


class TestV1134Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.34 flows: the banned-words and custom-commands clear-all
    Confirm steps delete only that bot's items (Cancel keeps them),
    and the two new Owner Panel overviews list every bot's rows."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        self.store.set_bot(self.bot)

    async def test_banned_clear_all_flow(self):
        other = _make_bot(self.store, owner=self.OWNER)
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        bm.add_bot_banned_word(self.store, other, "junk")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("banned", bot_id=self.bot["id"])
            q = await h.callback(f"bannedclear:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Saare banned words saaf kar dun?", text)
            self.assertIn("2 banned words", text)
            q = await h.callback(f"bannedclear_yes:{self.bot['id']}")
            self.assertIn("2 banned words saaf kar diye",
                          q.message.edited[-1][0])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["banned_words"], [])
        self.assertEqual(
            self.store.get_bot(other["id"])["banned_words"], ["junk"])

    async def test_banned_clear_cancel_keeps_words(self):
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("banned", bot_id=self.bot["id"])
            await h.callback(f"bannedclear:{self.bot['id']}")
            q = await h.callback("back")
            text = q.message.edited[-1][0]
            self.assertIn("`spam`", text)
            self.assertIn("`bad`", text)
        self.assertEqual(
            len(self.store.get_bot(self.bot["id"])["banned_words"]), 2)

    async def test_cmds_clear_all_flow(self):
        other = _make_bot(self.store, owner=self.OWNER)
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        bm.add_bot_custom_command(self.store, self.bot, "/hello",
                                  "Hi!")
        bm.add_bot_custom_command(self.store, other, "/other", "x")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("customcmds", bot_id=self.bot["id"])
            q = await h.callback(f"cmdclear:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Saare custom commands saaf kar dun?", text)
            self.assertIn("2 custom commands", text)
            q = await h.callback(f"cmdclear_yes:{self.bot['id']}")
            self.assertIn("2 custom commands saaf kar diye",
                          q.message.edited[-1][0])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["custom_commands"], {})
        self.assertEqual(
            list(self.store.get_bot(other["id"])["custom_commands"]),
            ["/other"])

    async def test_cmds_clear_cancel_keeps_commands(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("customcmds", bot_id=self.bot["id"])
            await h.callback(f"cmdclear:{self.bot['id']}")
            q = await h.callback("back")
            self.assertIn("`/price`", q.message.edited[-1][0])
        self.assertEqual(
            list(self.store.get_bot(self.bot["id"])["custom_commands"]),
            ["/price"])

    async def test_panel_keywords_flow(self):
        other = _make_bot(self.store, owner=self.OWNER)
        bm.add_bot_keyword(self.store, self.bot, "hi", "Hiee! 🙂")
        bm.add_bot_keyword(self.store, other, "bye", "Bye! 🙂")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_keywords", cbs)
            self.assertIn("panel_customcmds", cbs)
            q2 = await h.callback("panel_keywords")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Saare keywords", text2)
            self.assertIn("`hi` → Hiee!", text2)
            self.assertIn("`bye` → Bye!", text2)

    async def test_panel_customcmds_flow(self):
        bm.add_bot_custom_command(self.store, self.bot, "/price",
                                  "₹100")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            await h.callback("panel")
            q = await h.callback("panel_customcmds")
            text = q.message.edited[-1][0]
            self.assertIn("Saare custom commands", text)
            self.assertIn("`/price` → ₹100", text)

    async def test_panel_keywords_flow_empty(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            await h.callback("panel")
            q = await h.callback("panel_keywords")
            self.assertIn("Abhi koi keyword nahi hai",
                          q.message.edited[-1][0])

    async def test_repeat_yearly_picker_flow(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Saalana!")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"sched:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"schedrep:{self.bot['id']}:0:yearly", cbs)
            q2 = await h.callback(
                f"schedrep:{self.bot['id']}:0:yearly")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Yearly", text2)
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["repeat"], "yearly")


class TestV1135(unittest.TestCase):
    """v1.1.35: Owner Panel "Saare banned words", banned-words
    export, Horoscope Bot template (27th), Stats "Sabse shaant
    din" (quietest day), per-bot feedbacks export.

    NOTE on the brief: three of the five briefed items already
    existed in code and were verified, not built —
    (c) the Study Bot template (v1.1.13, TEMPLATES["study"]:
    "📚 Study Bot", /tip, keywords padhai / study / motivation /
    exam / timetable — the exact brief, down to /tip);
    (d) the Stats busiest day in the last 7 days (v1.1.22,
    best_msg_day + "Sabse zyada: N msgs (DD Mon)" on the Stats
    screen AND in the stats export — the same msg_history, the
    same "Sabse active din: <date> (N msgs)" shape the brief
    asked for, already visibly different from both the "Is hafte"
    calendar-week line and the "Pichle 7 din (total)" sum);
    (e) the per-bot users export (v1.1.13, "📤 Users export karo"
    / buserexp: → {name}-users.txt, "name — id" per line, cap
    MAX_BOT_USERS). Replacements, per the brief's backup rule:
    Horoscope Bot template, quietest day in the last 7 days, and
    the per-bot feedbacks export (same families, genuinely new)."""

    # Wed 2026-12-09 18:52 IST = 13:22 UTC (cycle 31 run time).
    NOW_UTC = datetime(2026, 12, 9, 13, 22, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Owner Panel "Saare banned words" ----------------------
    def test_all_banned_words_text_sorted_by_bot_then_word(self):
        other = _make_bot(self.store, owner=222)
        other["name"] = "Zulu Bot"
        self.store.set_bot(other)
        self.bot["name"] = "Alpha Bot"
        self.store.set_bot(self.bot)
        bm.add_bot_banned_word(self.store, other, "zebra")
        bm.add_bot_banned_word(self.store, other, "apple")
        bm.add_bot_banned_word(self.store, self.bot, "mango")
        text = bm.all_banned_words_text(self.store)
        self.assertIn("Total banned words: 3", text)
        rows = [ln for ln in text.split("\n") if ln.startswith("•")]
        self.assertEqual(rows, [
            "• Alpha Bot — `mango`",
            "• Zulu Bot — `apple`",
            "• Zulu Bot — `zebra`",
        ])

    def test_all_banned_words_text_caps_at_30(self):
        bots = []
        for owner, name in ((111, "Alpha Bot"), (222, "Mid Bot"),
                            (333, "Test Bot"), (444, "Zulu Bot")):
            b = _make_bot(self.store, owner=owner)
            b["name"] = name
            bots.append(b)
        for b, prefix, n in ((bots[0], "a", 10), (bots[1], "m", 10),
                             (bots[2], "t", 10), (bots[3], "z", 5)):
            b["banned_words"] = [f"{prefix}{i:02d}" for i in range(n)]
            self.store.set_bot(b)
        text = bm.all_banned_words_text(self.store)
        self.assertIn("Total banned words: 35", text)
        self.assertEqual(text.count("•"), 30)
        self.assertIn("…aur 5 banned words", text)
        # The 31st+ rows (Zulu Bot, sorted last) are not shown.
        self.assertNotIn("Zulu Bot", text)

    def test_all_banned_words_text_empty(self):
        text = bm.all_banned_words_text(self.store)
        self.assertIn("Total banned words: 0", text)
        self.assertIn("Abhi koi banned word nahi hai", text)

    # -- (b) Banned-words export -----------------------------------
    def test_banned_words_export_text_sorted(self):
        self.bot["banned_words"] = ["spam", "bad", "junk"]
        self.assertEqual(
            bm.build_banned_words_export_text(self.bot).split("\n"),
            ["bad", "junk", "spam"])

    def test_banned_words_export_text_empty_and_damaged(self):
        self.assertEqual(bm.build_banned_words_export_text(self.bot),
                         "")
        self.bot["banned_words"] = "nope"
        self.assertEqual(bm.build_banned_words_export_text(self.bot),
                         "")

    def test_banned_kb_has_export_button(self):
        cbs = _kb_callbacks(bm.banned_kb(self.bot))
        self.assertIn(f"banexp:{self.bot['id']}", cbs)

    # -- (c) Horoscope Bot template (27th) -------------------------
    def test_horoscope_template_is_27th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-10], "horoscope")
        tpl = bm.TEMPLATES["horoscope"]
        self.assertEqual(tpl["label"], "🔮 Horoscope Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"rashi", "horoscope", "bhavishya",
                          "kismat", "lucky"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/horoscope", "/about"})
        self.assertIn("rashifal",
                      tpl["patch"]["commands"]["/horoscope"]["text"])
        self.assertIn("horoscope",
                      tpl["patch"]["welcome"].lower())

    def test_apply_horoscope_template(self):
        self.assertTrue(bm.apply_template(self.bot, "horoscope"))
        self.assertIn("horoscope", self.bot["welcome"].lower())
        self.assertIn("rashifal",
                      self.bot["commands"]["/horoscope"]["text"])
        self.assertEqual(
            self.bot["keywords"]["rashi"],
            "🔮 Apni rashi ka haal jaanne ke liye /horoscope likho — aaj ka rashifal milega!")
        self.assertFalse(self.bot["ai_chat"])
        # Re-templating replaces the commands (no /horoscope on
        # the Finance Bot).
        bm.apply_template(self.bot, "finance")
        self.assertNotIn("/horoscope", self.bot["commands"])

    def test_horoscope_routes(self):
        bm.apply_template(self.bot, "horoscope")
        r = bm.route_child_message(self.bot, "/horoscope", 999)
        self.assertIn("rashifal", r["text"])
        r = bm.route_child_message(self.bot, "meri kismat kaisi hai",
                                   999)
        self.assertIn("/horoscope", r["text"])

    def test_newbot_picker_lists_horoscope(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:horoscope", cbs)
        self.assertEqual(len([c for c in cbs if c.startswith("tpl:")]),
                         36)

    # -- (d) Stats quietest day ------------------------------------
    def test_quietest_msg_day_lowest_with_ties_earliest(self):
        self.bot["msg_history"] = {"2026-12-09": 5, "2026-12-08": 2,
                                   "2026-12-07": 9, "2026-12-06": 2}
        self.assertEqual(bm.quietest_msg_day(self.bot),
                         ("2026-12-06", 2))
        # The best day is the opposite end of the same history.
        self.assertEqual(bm.best_msg_day(self.bot),
                         ("2026-12-07", 9))
        self.assertNotEqual(bm.quietest_msg_day(self.bot),
                            bm.best_msg_day(self.bot))

    def test_quietest_msg_day_empty_and_damaged(self):
        self.assertIsNone(bm.quietest_msg_day(self.bot))
        self.bot["msg_history"] = {"2026-12-09": 0}
        self.assertIsNone(bm.quietest_msg_day(self.bot))
        self.bot["msg_history"] = {"2026-12-09": "junk"}
        self.assertIsNone(bm.quietest_msg_day(self.bot))
        self.bot["msg_history"] = "junk"
        self.assertIsNone(bm.quietest_msg_day(self.bot))

    def test_quietest_msg_day_text(self):
        self.bot["msg_history"] = {"2026-12-09": 5, "2026-12-08": 2,
                                   "2026-12-07": 9}
        self.assertEqual(bm.quietest_msg_day_text(self.bot),
                         "2 msgs (08 Dec)")
        self.bot["msg_history"] = {}
        self.assertEqual(bm.quietest_msg_day_text(self.bot), "—")

    def test_quietest_differs_from_best_total_and_breakdown(self):
        # 5 + 2 + 9: best 9 (07 Dec), quietest 2 (08 Dec), total
        # 16 — three different numbers from the same history, plus
        # the per-day breakdown lines the quietest day is not.
        self.bot["msg_history"] = {"2026-12-09": 5, "2026-12-08": 2,
                                   "2026-12-07": 9}
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Sabse zyada: 9 msgs (07 Dec)", text)
        self.assertIn("Sabse shaant din: 2 msgs (08 Dec)", text)
        self.assertIn("Pichle 7 din (total): 16 msgs", text)
        self.assertIn("2026-12-07: 9 msgs", text)
        body = bm.build_stats_export_text(self.bot)
        self.assertIn("Sabse zyada: 9 msgs (07 Dec)", body)
        self.assertIn("Sabse shaant din: 2 msgs (08 Dec)", body)

    # -- (e) Feedbacks export --------------------------------------
    def test_feedbacks_export_text_newest_first_full_text(self):
        long_text = "Bahut badhiya bot hai! " + "x" * 100
        self.bot["feedbacks"] = [
            {"user": 2, "name": "Doosra", "text": "Chhota sawaal",
             "time": "09 Dec 18:00"},
            {"user": 1, "name": "Pehla", "text": long_text,
             "time": "09 Dec 17:00"},
        ]
        body = bm.build_feedbacks_export_text(self.bot)
        lines = body.split("\n")
        # Newest first (stored order), FULL text — the screen
        # truncates to 80 chars, the export does not.
        self.assertEqual(lines[0], f"Doosra (09 Dec 18:00): Chhota sawaal")
        self.assertEqual(lines[1], f"Pehla (09 Dec 17:00): {long_text}")
        self.assertNotIn("…", body)

    def test_feedbacks_export_text_empty_and_no_time(self):
        self.assertEqual(bm.build_feedbacks_export_text(self.bot), "")
        self.bot["feedbacks"] = [
            {"user": 1, "name": "Ravi", "text": "Shukriya", "time": ""},
        ]
        self.assertEqual(bm.build_feedbacks_export_text(self.bot),
                         "Ravi: Shukriya")

    def test_bot_feedbacks_kb_has_export_button(self):
        cbs = _kb_callbacks(bm.bot_feedbacks_kb(self.bot))
        self.assertIn(f"fbexp:{self.bot['id']}", cbs)


class TestV1135Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.35 flows: the Owner Panel banned-words overview lists
    every bot's words, and the banned-words + feedbacks export
    buttons send the .txt document (and stay polite when empty)."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        self.store.set_bot(self.bot)

    async def test_panel_bannedwords_flow(self):
        other = _make_bot(self.store, owner=self.OWNER)
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        bm.add_bot_banned_word(self.store, other, "junk")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_bannedwords", cbs)
            q2 = await h.callback("panel_bannedwords")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Saare banned words", text2)
            self.assertIn("`spam`", text2)
            self.assertIn("`junk`", text2)

    async def test_panel_bannedwords_flow_empty(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            await h.callback("panel")
            q = await h.callback("panel_bannedwords")
            self.assertIn("Abhi koi banned word nahi hai",
                          q.message.edited[-1][0])

    async def test_banexp_flow_sends_document(self):
        bm.add_bot_banned_word(self.store, self.bot, "spam")
        bm.add_bot_banned_word(self.store, self.bot, "bad")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("banned", bot_id=self.bot["id"])
            q = await h.callback(f"banexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            body, caption = q.message.documents[0]
            self.assertEqual(body.getvalue().decode("utf-8").split("\n"),
                             ["bad", "spam"])
            self.assertIn("Banned words", caption)
            self.assertIn("(2 words)", caption)

    async def test_banexp_flow_empty_shows_polite(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("banned", bot_id=self.bot["id"])
            q = await h.callback(f"banexp:{self.bot['id']}")
            self.assertIn("Abhi koi banned word nahi hai 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(q.message.documents, [])

    async def test_fbexp_flow_sends_document(self):
        bm.record_feedback(self.bot, 111, "Pehla", "Pehla feedback")
        bm.record_feedback(self.bot, 222, "Doosra", "Doosra feedback")
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("botfeedbacks", bot_id=self.bot["id"])
            q = await h.callback(f"fbexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            body, caption = q.message.documents[0]
            lines = body.getvalue().decode("utf-8").split("\n")
            # Newest first: Doosra (recorded second) comes first.
            self.assertTrue(lines[0].startswith("Doosra ("))
            self.assertIn("Doosra feedback", lines[0])
            self.assertTrue(lines[1].startswith("Pehla ("))
            self.assertIn("Pehla feedback", lines[1])
            self.assertIn("Feedbacks", caption)
            self.assertIn("(2 feedbacks)", caption)

    async def test_fbexp_flow_empty_shows_polite(self):
        async with _MasterHarness(self.store, user_id=self.OWNER) as h:
            h.sess()["nav"].push("botfeedbacks", bot_id=self.bot["id"])
            q = await h.callback(f"fbexp:{self.bot['id']}")
            self.assertIn("Abhi koi feedback nahi hai 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(q.message.documents, [])


class TestV1136(unittest.TestCase):
    """v1.1.36: Shopping Bot template (28th), Stats "Lagatar active
    din" streak, per-bot feedback reply, Owner Panel "Saare AI
    keys", per-bot settings export.

    NOTE on the brief: all five briefed items were verified as NEW
    in code before building — no Shopping template (grep: no
    "shopping"/"offer" rotation), no streak (grep: no "Lagatar"),
    no feedback reply (v1.1.33 has the per-bot Feedbacks VIEW and
    v1.1.35 its export, but no "Jawab do"), no all-AI-keys overview
    (v1.1.34/35 have "Saare keywords/custom commands/banned
    words", v1.1.20 only the per-bot masked key status), and no
    settings export (v1.1.14 stats, v1.1.32 keywords/commands,
    v1.1.35 banned-words/feedbacks exports exist, but no settings
    file). Nothing was substituted."""

    # Wed 2026-12-09 19:22 IST = 13:52 UTC (cycle 32 run time).
    NOW_UTC = datetime(2026, 12, 9, 13, 52, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Shopping Bot template (28th) ---------------------------
    def test_shopping_template_is_28th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-9], "shopping")
        tpl = bm.TEMPLATES["shopping"]
        self.assertEqual(tpl["label"], "🛍️ Shopping Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"shopping", "kharidari", "offer",
                          "discount", "price"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/offer", "/about"})
        # First offer = the /offer command text AND the offer the
        # welcome mentions (Kurta ₹499).
        self.assertEqual(
            tpl["patch"]["commands"]["/offer"]["text"], bm.OFFERS[0])
        self.assertIn("₹499", tpl["patch"]["welcome"])
        self.assertIn("₹499", bm.OFFERS[0])
        self.assertEqual(len(bm.OFFERS), 5)
        self.assertEqual(tpl["patch"]["offers"], bm.OFFERS)

    def test_apply_shopping_template(self):
        self.assertTrue(bm.apply_template(self.bot, "shopping"))
        self.assertIn("shopping", self.bot["welcome"].lower())
        self.assertIn("₹499",
                      self.bot["commands"]["/offer"]["text"])
        self.assertEqual(
            self.bot["keywords"]["discount"],
            "🛍️ Discount ki baat hai? /offer likho — aaj ki sabse badi deal dekho!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["offers"], bm.OFFERS)
        # Re-templating replaces the commands and clears the list
        # (no /offer on the Finance Bot).
        bm.apply_template(self.bot, "finance")
        self.assertNotIn("/offer", self.bot["commands"])
        self.assertEqual(self.bot["offers"], [])

    def test_shopping_offer_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "shopping")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/offer", 999)
        self.assertEqual(r["text"], bm.OFFERS[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/offer", 999)
        self.assertEqual(r["text"], bm.OFFERS[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/offer", 999)
        self.assertEqual(r["text"], bm.OFFERS[0])
        # No offer list → the fixed /offer command text answers.
        self.bot["offers"] = []
        r = bm.route_child_message(self.bot, "/offer", 999)
        self.assertIn("₹499", r["text"])

    def test_shopping_keywords_route(self):
        bm.apply_template(self.bot, "shopping")
        r = bm.route_child_message(self.bot, "koi discount hai?", 999)
        self.assertIn("/offer", r["text"])
        r = bm.route_child_message(self.bot, "price kya hai", 999)
        self.assertIn("/offer", r["text"])
        r = bm.route_child_message(self.bot, "kharidari karni hai", 999)
        self.assertIn("/offer", r["text"])

    def test_newbot_picker_lists_shopping(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:shopping", cbs)
        self.assertEqual(len([c for c in cbs if c.startswith("tpl:")]),
                         36)

    def test_offers_sanitize_backfill(self):
        old = dict(self.bot)
        old["offers"] = "not-a-list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["offers"], [])
        old2 = dict(self.bot)
        old2["offers"] = ["ok offer", "", 42, None, "  "]
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["offers"], ["ok offer"])
        # Export/import round-trips the list (wholesale JSON +
        # sanitize, same as jokes/tech_tips/motivation_lines).
        self.bot["offers"] = ["A", "B"]
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, _ = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["offers"], ["A", "B"])

    # -- (b) Stats — Lagatar active din streak ----------------------
    def test_active_streak_three_days(self):
        # NOW_UTC = 13:52 UTC = 18:52 IST Dec 9 — IST today is Dec 9.
        self.bot["msg_history"] = {
            "2026-12-09": 5, "2026-12-08": 3, "2026-12-07": 2,
            "2026-12-05": 9}
        self.assertEqual(bm.active_streak(self.bot, now=self.NOW_UTC),
                         3)
        self.assertEqual(
            bm.active_streak_text(self.bot, now=self.NOW_UTC), "3 din")

    def test_active_streak_today_empty_counts_from_yesterday(self):
        self.bot["msg_history"] = {"2026-12-08": 3, "2026-12-07": 2}
        self.assertEqual(bm.active_streak(self.bot, now=self.NOW_UTC),
                         2)

    def test_active_streak_today_zero_counts_from_yesterday(self):
        self.bot["msg_history"] = {"2026-12-09": 0, "2026-12-08": 1}
        self.assertEqual(bm.active_streak(self.bot, now=self.NOW_UTC),
                         1)

    def test_active_streak_gap_breaks_it(self):
        self.bot["msg_history"] = {"2026-12-09": 5, "2026-12-07": 2}
        self.assertEqual(bm.active_streak(self.bot, now=self.NOW_UTC),
                         1)

    def test_active_streak_empty_and_damaged(self):
        self.assertEqual(bm.active_streak(self.bot, now=self.NOW_UTC),
                         0)
        self.assertEqual(
            bm.active_streak_text(self.bot, now=self.NOW_UTC), "0 din")
        self.bot["msg_history"] = "nope"
        self.assertEqual(bm.active_streak(self.bot, now=self.NOW_UTC),
                         0)

    def test_active_streak_ist_midnight_boundary(self):
        # 2026-12-09 20:00 UTC = 2026-12-10 01:30 IST — IST today
        # is Dec 10, NOT the UTC date. A UTC-date reading would
        # miss the Dec-10 messages and report 1 instead of 3.
        now = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)
        self.bot["msg_history"] = {
            "2026-12-10": 4, "2026-12-09": 5, "2026-12-08": 2}
        self.assertEqual(bm.active_streak(self.bot, now=now), 3)

    def test_streak_on_stats_screen_and_export(self):
        # History built off the REAL today, so the screen (which
        # has no `now` parameter) reads the same streak.
        today = bm.today_ist_str()
        yday = (datetime.now(bm.IST) - timedelta(days=1)
                ).strftime("%Y-%m-%d")
        day_before = (datetime.now(bm.IST) - timedelta(days=2)
                      ).strftime("%Y-%m-%d")
        self.bot["msg_history"] = {today: 4, yday: 2, day_before: 1}
        self.assertIn("Lagatar active din: 3 din",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Lagatar active din: 3 din",
                      bm.build_stats_export_text(self.bot))
        # Pinned apart from the best day and the 7-day total.
        self.assertIn("Sabse zyada:", bm.bot_detail_stats_text(self.bot))
        self.assertIn("Pichle 7 din (total): 7 msgs",
                      bm.build_stats_export_text(self.bot))

    # -- (c) Feedback ka jawab --------------------------------------
    def test_feedbacks_kb_has_jawab_buttons(self):
        bm.record_feedback(self.bot, 111, "Pehla", "Pehla feedback")
        bm.record_feedback(self.bot, 222, "Doosra", "Doosra feedback")
        cbs = _kb_callbacks(bm.bot_feedbacks_kb(self.bot))
        # Newest first: Doosra is index 0, Pehla index 1.
        self.assertIn(f"fbans:{self.bot['id']}:0", cbs)
        self.assertIn(f"fbans:{self.bot['id']}:1", cbs)
        self.assertIn(f"fbexp:{self.bot['id']}", cbs)

    def test_feedbacks_kb_no_jawab_buttons_when_empty(self):
        cbs = _kb_callbacks(bm.bot_feedbacks_kb(self.bot))
        self.assertNotIn(f"fbans:{self.bot['id']}:0", cbs)
        self.assertIn(f"fbexp:{self.bot['id']}", cbs)

    # -- (d) Owner Panel "Saare AI keys" ----------------------------
    def test_all_ai_keys_text_masked_and_sorted(self):
        other = _make_bot(self.store, owner=222)
        other["name"] = "Zulu Bot"
        self.store.set_bot(other)
        self.bot["name"] = "Alpha Bot"
        self.store.set_bot(self.bot)
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testkey123")
        text = bm.all_ai_keys_text(self.store)
        self.assertIn("Total bots: 2", text)
        rows = [ln for ln in text.split("\n") if ln.startswith("•")]
        self.assertEqual(rows, [
            "• Alpha Bot — ✅ OpenRouter set (…y123)",
            "• Zulu Bot — ❌ nahi hai",
        ])
        # The full key value never appears anywhere in the text.
        self.assertNotIn("sk-or-testkey123", text)

    def test_all_ai_keys_text_groq_and_wrong_format(self):
        bm.set_bot_ai_key(self.store, self.bot, "groq", "gsk_testkey456")
        text = bm.all_ai_keys_text(self.store)
        self.assertIn("✅ Groq set (…y456)", text)
        self.assertNotIn("gsk_testkey456", text)
        # A wrong-format key reads as not set (bot_ai_key ignores
        # it), so the bot shows "❌ nahi hai".
        self.bot["ai_keys"] = {"openrouter": "not-a-key"}
        self.store.set_bot(self.bot)
        self.assertIn("❌ nahi hai", bm.all_ai_keys_text(self.store))

    def test_all_ai_keys_text_caps_at_50(self):
        for i in range(51):
            b = _make_bot(self.store, owner=1000 + i)
            b["name"] = f"Bot {i:02d}"
            self.store.set_bot(b)
        text = bm.all_ai_keys_text(self.store)
        self.assertIn("Total bots: 52", text)
        self.assertEqual(text.count("•"), 50)
        self.assertIn("…aur 2 bots", text)

    def test_all_ai_keys_text_empty(self):
        store, _ = _make_store()
        text = bm.all_ai_keys_text(store)
        self.assertIn("Total bots: 0", text)
        self.assertIn("Abhi koi bot nahi hai.", text)

    # -- (e) Per-bot settings export --------------------------------
    def test_settings_export_text_full(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testkey123")
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        self.bot["keyword_hits"] = {"price": 4}
        bm.add_bot_custom_command(self.store, self.bot, "/offer",
                                  "Aaj ki offer dekho")
        self.bot["schedules"] = [{
            "time": "09:00", "text": "Subah ki khabar",
            "repeat": "daily", "target": "users", "enabled": True}]
        self.bot["banned_words"] = ["spam"]
        self.store.set_bot(self.bot)
        text = bm.build_settings_export_text(self.bot)
        self.assertIn("Test Bot — Settings", text)
        self.assertIn("Welcome:", text)
        self.assertIn("Enabled: ON", text)
        self.assertIn("price → Plans dekho (×4)", text)
        self.assertIn("/offer → Aaj ki offer dekho", text)
        self.assertIn("AI chat: ON", text)
        self.assertIn("Model: Auto (default)", text)
        self.assertIn("Language: Hinglish", text)
        self.assertIn("OpenRouter key: Set ✅", text)
        self.assertIn("Groq key: Not set ❌", text)
        self.assertIn("Cooldown: Off", text)
        self.assertIn("Quiet hours: Off", text)
        self.assertIn("spam", text)
        self.assertIn("AI in groups: ON", text)
        self.assertIn("About: (default)", text)
        self.assertIn("09:00 (Daily, Users only) [Active]: "
                      "Subah ki khabar", text)
        # No secret in the file — the key value never appears.
        self.assertNotIn("sk-or-testkey123", text)
        self.assertNotIn("TOKEN-x", text)

    def test_settings_export_text_defaults_only(self):
        # A mostly-default bot still gets a complete file (the
        # caller always sends it, never a polite message instead).
        text = bm.build_settings_export_text(self.bot)
        self.assertIn("Test Bot — Settings", text)
        self.assertIn("Keywords:\n  koi nahi", text)
        self.assertIn("Custom commands:\n  koi nahi", text)
        self.assertIn("Banned words:\n  koi nahi", text)
        self.assertIn("Schedules:\n  koi nahi", text)
        self.assertIn("OpenRouter key: Not set ❌", text)

    def test_manage_kb_has_settings_export_button(self):
        cbs = _kb_callbacks(bm.manage_kb(self.bot))
        self.assertIn(f"setexp:{self.bot['id']}", cbs)


class TestV1136Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.36 flows: the feedback reply sends via the child bot's
    own client (blocked/empty/too-long guarded), the Owner Panel
    AI-keys overview lists masked statuses, and the settings
    export button sends the .txt document."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        self.store.set_bot(self.bot)

    async def test_fbans_flow_sends_reply(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Bot bahut achha hai")
        self.store.set_bot(self.bot)
        child = _FakeMasterClient()
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS[self.bot["id"]] = child
        try:
            async with _MasterHarness(self.store,
                                      user_id=self.OWNER) as h:
                h.sess()["nav"].push("botfeedbacks",
                                     bot_id=self.bot["id"])
                q = await h.callback(f"fbans:{self.bot['id']}:0")
                self.assertEqual(h.sess()["mode"], "fbans")
                self.assertIn("Rahul", q.message.edited[-1][0])
                self.assertIn("Bot bahut achha hai",
                              q.message.edited[-1][0])
                msg = await h.text("Shukriya Rahul! 🙂 Jald naya "
                                   "feature aayega.")
                self.assertTrue(any("Jawab preview" in t
                                    for t, _ in msg.replied))
                self.assertIn("fbans_send", _kb_callbacks(
                    msg.replied[-1][1]))
                q3 = await h.callback("fbans_send")
                self.assertIn("Jawab bhej diya",
                              q3.message.edited[-1][0])
                self.assertEqual(child.sent, [
                    (555, "Shukriya Rahul! 🙂 Jald naya feature aayega.")])
                self.assertEqual(h.sess()["mode"], "idle")
                self.assertIsNone(h.sess()["pending_fbans"])
                got = self.store.get_bot(self.bot["id"])
                self.assertTrue(any("jawab bheja" in e["event"]
                                    for e in got["log"]))
        finally:
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)

    async def test_fbans_blocked_user_shows_blocked(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Hi")
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"fbans:{self.bot['id']}:0")
            self.assertIn("blocked hai", q.message.edited[-1][0])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_fbans_empty_reply_rejected_stays_in_mode(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Hi")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            await h.callback(f"fbans:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "fbans")
            # Blank input is ignored by _texts — nothing is sent
            # and the owner stays in the reply mode.
            msg = await h.text("   ")
            self.assertEqual(msg.replied, [])
            self.assertEqual(h.sess()["mode"], "fbans")
            self.assertIsNone(h.sess()["pending_fbans"])

    async def test_fbans_too_long_rejected_stays_in_mode(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Hi")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            await h.callback(f"fbans:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "fbans")
            msg = await h.text("x" * (bm.MAX_USER_MESSAGE_LEN + 1))
            self.assertTrue(any("bahut lamba" in t
                                for t, _ in msg.replied))
            self.assertEqual(h.sess()["mode"], "fbans")

    async def test_fbans_cancel_clears(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Hi")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botfeedbacks",
                                 bot_id=self.bot["id"])
            await h.callback(f"fbans:{self.bot['id']}:0")
            await h.text("Shukriya!")
            q = await h.callback("fbans_cancel")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertIsNone(h.sess()["pending_fbans"])
            self.assertIn("Feedbacks", q.message.edited[-1][0])

    async def test_fbans_other_user_cannot(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Hi")
        child = _FakeMasterClient()
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS[self.bot["id"]] = child
        try:
            async with _MasterHarness(self.store, user_id=999) as h:
                await h.callback(f"fbans:{self.bot['id']}:0")
                self.assertEqual(h.sess()["mode"], "idle")
                msg = await h.text("Shukriya!")
                self.assertFalse(any("Jawab preview" in t
                                     for t, _ in msg.replied))
                self.assertEqual(child.sent, [])
        finally:
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)

    async def test_fbans_send_failure_reports_real_error(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Hi")
        child = _FakeMasterClient(fail_uids={555})
        old_children = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS[self.bot["id"]] = child
        try:
            async with _MasterHarness(self.store,
                                      user_id=self.OWNER) as h:
                await h.callback(f"fbans:{self.bot['id']}:0")
                await h.text("Shukriya!")
                q = await h.callback("fbans_send")
                self.assertIn("Jawab nahi bheja ja saka",
                              q.message.edited[-1][0])
                self.assertEqual(child.sent, [])
        finally:
            bm.CHILD_CLIENTS.clear()
            bm.CHILD_CLIENTS.update(old_children)

    async def test_panel_aikeys_flow(self):
        bm.set_bot_ai_key(self.store, self.bot, "openrouter",
                          "sk-or-testkey123")
        other = _make_bot(self.store, owner=self.OWNER)
        other["name"] = "Zulu Bot"
        self.store.set_bot(other)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_aikeys", cbs)
            q2 = await h.callback("panel_aikeys")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Saare AI keys", text2)
            self.assertIn("…y123", text2)
            self.assertNotIn("sk-or-testkey123", text2)
            self.assertIn("Zulu Bot — ❌ nahi hai", text2)

    async def test_panel_aikeys_flow_empty(self):
        store, _ = _make_store()
        async with _MasterHarness(store, user_id=self.OWNER) as h:
            await h.callback("panel")
            q = await h.callback("panel_aikeys")
            self.assertIn("Abhi koi bot nahi hai",
                          q.message.edited[-1][0])

    async def test_setexp_flow_sends_document(self):
        bm.add_bot_keyword(self.store, self.bot, "price", "Plans dekho")
        self.bot["keyword_hits"] = {"price": 4}
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"setexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            body, caption = q.message.documents[0]
            text = body.getvalue().decode("utf-8")
            self.assertIn("Test Bot — Settings", text)
            self.assertIn("price → Plans dekho (×4)", text)
            self.assertIn("OpenRouter key: Not set ❌", text)
            self.assertIn("Settings", caption)

    async def test_setexp_flow_defaults_still_sends(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"setexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            text = q.message.documents[0][0].getvalue().decode("utf-8")
            self.assertIn("Keywords:\n  koi nahi", text)
            self.assertIn("Schedules:\n  koi nahi", text)


class TestV1137(unittest.TestCase):
    """v1.1.37: Weather Bot template (29th), per-bot "Saare
    feedbacks saaf karo", Stats "Aaj ka sabse active user",
    schedule send count ("×N baar"), schedule target "Sirf owner".

    NOTE on the brief: all five briefed items were verified as NEW
    in code before building — no Weather template (grep: only a
    "Mausam:" word inside the News template text), no per-bot
    feedbacks clear (v1.1.19/31/34 have "Saare users/keywords/
    banned words/custom commands saaf karo", but no feedbacks),
    no daily_user_msgs, no schedule sent_count (only a docstring
    mention of a local variable), and no "Sirf owner" target (only
    the "Ye sirf owner ke liye hai" owner-gate notice). Nothing
    was substituted."""

    # Wed 2026-12-09 19:54 IST = 14:24 UTC (cycle 33 run time).
    NOW_UTC = datetime(2026, 12, 9, 14, 24, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Weather Bot template (29th) ---------------------------
    def test_weather_template_is_29th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-8], "weather")
        tpl = bm.TEMPLATES["weather"]
        self.assertEqual(tpl["label"], "🌤️ Weather Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"mausam", "weather", "baarish",
                          "garmi", "thand"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/weather", "/about"})
        # First tip = the /weather command text AND the tip the
        # welcome mentions (halki baarish + chhata).
        self.assertEqual(
            tpl["patch"]["commands"]["/weather"]["text"],
            bm.WEATHER_TIPS[0])
        self.assertIn("baarish", tpl["patch"]["welcome"])
        self.assertIn("baarish", bm.WEATHER_TIPS[0])
        self.assertEqual(len(bm.WEATHER_TIPS), 5)
        self.assertEqual(tpl["patch"]["weather_tips"], bm.WEATHER_TIPS)

    def test_apply_weather_template(self):
        self.assertTrue(bm.apply_template(self.bot, "weather"))
        self.assertIn("weather", self.bot["welcome"].lower())
        self.assertIn("baarish",
                      self.bot["commands"]["/weather"]["text"])
        self.assertEqual(
            self.bot["keywords"]["baarish"],
            "☔ Baarish ki baat hai? /weather likho — aaj baarish hogi ya nahi, dekho!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["weather_tips"], bm.WEATHER_TIPS)
        # Re-templating replaces the commands and clears the list
        # (no /weather on the Finance Bot).
        bm.apply_template(self.bot, "finance")
        self.assertNotIn("/weather", self.bot["commands"])
        self.assertEqual(self.bot["weather_tips"], [])

    def test_weather_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "weather")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/weather", 999)
        self.assertEqual(r["text"], bm.WEATHER_TIPS[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/weather", 999)
        self.assertEqual(r["text"], bm.WEATHER_TIPS[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/weather", 999)
        self.assertEqual(r["text"], bm.WEATHER_TIPS[0])
        # No tip list → the fixed /weather command text answers.
        self.bot["weather_tips"] = []
        r = bm.route_child_message(self.bot, "/weather", 999)
        self.assertIn("baarish", r["text"])

    def test_weather_keywords_route(self):
        bm.apply_template(self.bot, "weather")
        r = bm.route_child_message(self.bot, "aaj mausam kaisa hai",
                                   999)
        self.assertIn("/weather", r["text"])
        r = bm.route_child_message(self.bot, "baarish hogi kya", 999)
        self.assertIn("/weather", r["text"])
        r = bm.route_child_message(self.bot, "garmi bahut hai", 999)
        self.assertIn("/weather", r["text"])
        r = bm.route_child_message(self.bot, "thand lag rahi hai", 999)
        self.assertIn("/weather", r["text"])

    def test_newbot_picker_lists_weather(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:weather", cbs)
        self.assertEqual(len([c for c in cbs if c.startswith("tpl:")]),
                         36)

    def test_weather_tips_sanitize_backfill(self):
        old = dict(self.bot)
        old["weather_tips"] = "not-a-list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["weather_tips"], [])
        old2 = dict(self.bot)
        old2["weather_tips"] = ["ok tip", "", 42, None, "  "]
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["weather_tips"], ["ok tip"])
        # Export/import round-trips the list (wholesale JSON +
        # sanitize, same as offers/motivation_lines).
        self.bot["weather_tips"] = ["A", "B"]
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, _ = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["weather_tips"],
            ["A", "B"])

    # -- (b) Per-bot "Saare feedbacks saaf karo" -------------------
    def _bot_with_feedbacks(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Pehla feedback")
        bm.record_feedback(self.bot, 777, "Priya", "Doosra feedback")
        self.bot["feedback_count"] = 2
        self.store.set_bot(self.bot)
        return self.bot

    def test_clear_bot_feedbacks_empties_and_resets_count(self):
        self._bot_with_feedbacks()
        n = bm.clear_bot_feedbacks(self.store, self.bot)
        self.assertEqual(n, 2)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["feedbacks"], [])
        self.assertEqual(got["feedback_count"], 0)

    def test_clear_bot_feedbacks_empty_is_zero(self):
        n = bm.clear_bot_feedbacks(self.store, self.bot)
        self.assertEqual(n, 0)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["feedbacks"], [])
        self.assertEqual(got["feedback_count"], 0)

    def test_clear_bot_feedbacks_other_bot_untouched(self):
        self._bot_with_feedbacks()
        other = _make_bot(self.store, owner=222)
        bm.record_feedback(other, 555, "Rahul", "Doosre bot ka")
        other["feedback_count"] = 1
        self.store.set_bot(other)
        bm.clear_bot_feedbacks(self.store, self.bot)
        got = self.store.get_bot(other["id"])
        self.assertEqual(len(got["feedbacks"]), 1)
        self.assertEqual(got["feedback_count"], 1)

    def test_feedbacks_kb_clear_button_only_when_feedbacks_exist(self):
        cbs = _kb_callbacks(bm.bot_feedbacks_kb(self.bot))
        self.assertNotIn(f"fbclear:{self.bot['id']}", cbs)
        self._bot_with_feedbacks()
        cbs = _kb_callbacks(bm.bot_feedbacks_kb(self.bot))
        self.assertIn(f"fbclear:{self.bot['id']}", cbs)

    # -- (c) Stats — Aaj ka sabse active user ----------------------
    def _bot_with_daily_msgs(self, when=None):
        # `when` defaults to NOW_UTC (2026-12-09); tests that read a
        # Stats text with the real clock pass the real today instead,
        # or "Aaj ka sabse active user" reads "—" once the date moves.
        when = when or self.NOW_UTC
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        for _ in range(3):
            bm.record_bot_message(self.bot, "hi", now=when,
                                  user_id=555)
        bm.record_bot_message(self.bot, "hi", now=when,
                              user_id=777)
        self.store.set_bot(self.bot)

    def test_daily_user_msgs_tick(self):
        self._bot_with_daily_msgs()
        dum = self.bot["daily_user_msgs"]
        self.assertEqual(dum["date"], "2026-12-09")
        self.assertEqual(dum["counts"], {"555": 3, "777": 1})

    def test_daily_top_user_text_names_top_user(self):
        self._bot_with_daily_msgs()
        self.assertEqual(
            bm.daily_top_user_text(self.bot, now=self.NOW_UTC),
            "Rahul (3 msgs)")

    def test_daily_top_user_ties_go_to_earliest_added(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        for uid in (555, 777, 555, 777):
            bm.record_bot_message(self.bot, "hi", now=self.NOW_UTC,
                                  user_id=uid)
        # Both have 2 — the earliest-added (555) wins.
        self.assertEqual(
            bm.daily_top_user_text(self.bot, now=self.NOW_UTC),
            "Rahul (2 msgs)")

    def test_daily_top_user_other_day_is_dash(self):
        self.bot["daily_user_msgs"] = {
            "date": "2026-12-08", "counts": {"555": 9}}
        self.assertEqual(
            bm.daily_top_user_text(self.bot, now=self.NOW_UTC), "—")

    def test_daily_top_user_damaged_is_dash(self):
        for bad in (None, "nope", {}, {"date": "2026-12-09"},
                    {"date": "2026-12-09", "counts": "nope"}):
            self.bot["daily_user_msgs"] = bad
            self.assertEqual(
                bm.daily_top_user_text(self.bot, now=self.NOW_UTC),
                "—")

    def test_daily_user_msgs_rolls_over_new_day(self):
        bm.record_bot_message(self.bot, "hi", now=self.NOW_UTC,
                              user_id=555)
        next_day = datetime(2026, 12, 10, 14, 24,
                            tzinfo=timezone.utc)
        bm.record_bot_message(self.bot, "hi", now=next_day,
                              user_id=777)
        dum = self.bot["daily_user_msgs"]
        self.assertEqual(dum["date"], "2026-12-10")
        self.assertEqual(dum["counts"], {"777": 1})

    def test_stats_screen_shows_daily_top_user(self):
        # Seeded "today" is the real today: the Stats text reads the
        # real clock, so NOW_UTC (2026-12-09) would read "—" now.
        self._bot_with_daily_msgs(when=datetime.now(timezone.utc))
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Aaj ka sabse active user: Rahul (3 msgs)",
                      text)
        # All-time top user (user_msgs) is the same Rahul (3 msgs).
        self.assertIn("Sabse active user: Rahul (3 msgs)", text)

    def test_stats_export_shows_daily_top_user(self):
        # Seeded "today" is the real today: the stats export reads
        # the real clock, so NOW_UTC (2026-12-09) would read "—" now.
        self._bot_with_daily_msgs(when=datetime.now(timezone.utc))
        text = bm.build_stats_export_text(self.bot)
        self.assertIn("Aaj ka sabse active user: Rahul (3 msgs)",
                      text)

    def test_reset_stats_zeroes_daily_user_msgs(self):
        self._bot_with_daily_msgs()
        bm.reset_bot_stats(self.store, self.bot)
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["daily_user_msgs"], {})
        self.assertEqual(bm.daily_top_user_text(got), "—")

    def test_daily_user_msgs_backfill_and_roundtrip(self):
        old = dict(self.bot)
        old["daily_user_msgs"] = "not-a-dict"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["daily_user_msgs"], {})
        old2 = dict(self.bot)
        old2["daily_user_msgs"] = {
            "date": "2026-12-09",
            "counts": {"555": 3, "777": "bad", 999: 2}}
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["daily_user_msgs"]["counts"],
                         {"555": 3, "999": 2})
        # Export/import round-trips the field.
        self._bot_with_daily_msgs()
        raw = bm.export_data_bytes(self.store)
        ok, _ = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok)
        got = self.store.get_bot(self.bot["id"])["daily_user_msgs"]
        self.assertEqual(got["date"], "2026-12-09")
        self.assertEqual(got["counts"], {"555": 3, "777": 1})

    # -- (d) Schedule send count ("×N baar") -----------------------
    def test_new_schedule_starts_sent_count_zero(self):
        ok, _ = bm.add_bot_schedule(self.store, self.bot,
                                    "09:30", "Subah!")
        self.assertTrue(ok)
        self.assertEqual(self.bot["schedules"][0]["sent_count"], 0)

    def test_schedule_line_shows_sent_count(self):
        sched = {"time": "09:30", "text": "Subah!", "repeat": "daily",
                 "enabled": True, "sent_count": 3}
        line = bm.schedule_line_text(
            sched, now=datetime(2026, 12, 9, 3, 0,
                                tzinfo=timezone.utc))
        self.assertIn("×3 baar", line)
        # The existing state/repeat shape is untouched.
        self.assertIn("(▶️ active · Daily)", line)
        fresh = dict(sched, sent_count=0)
        line2 = bm.schedule_line_text(
            fresh, now=datetime(2026, 12, 9, 3, 0,
                                tzinfo=timezone.utc))
        self.assertIn("×0 baar", line2)

    def test_sent_count_backfill(self):
        old = dict(self.bot)
        old["schedules"] = [{"time": "09:30", "text": "x"}]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["schedules"][0]["sent_count"], 0)
        old2 = dict(self.bot)
        old2["schedules"] = [{"time": "09:30", "text": "x",
                              "sent_count": "damaged"}]
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["schedules"][0]["sent_count"], 0)
        old3 = dict(self.bot)
        old3["schedules"] = [{"time": "09:30", "text": "x",
                              "sent_count": 5}]
        bm._normalize_bot_fields(old3)
        self.assertEqual(old3["schedules"][0]["sent_count"], 5)

    def test_duplicate_schedule_resets_sent_count(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        self.bot["schedules"][0]["sent_count"] = 3
        self.store.set_bot(self.bot)
        ok, _ = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        scheds = self.store.get_bot(self.bot["id"])["schedules"]
        self.assertEqual(len(scheds), 2)
        self.assertEqual(scheds[0]["sent_count"], 3)
        self.assertEqual(scheds[1]["sent_count"], 0)

    # -- (e) Schedule target "Sirf owner" ---------------------------
    def test_owner_target_in_options(self):
        self.assertEqual(bm.SCHEDULE_TARGET_OPTIONS["owner"],
                         "Sirf owner")
        self.assertEqual(
            bm.schedule_target_label({"target": "owner"}),
            "Sirf owner")

    def test_set_schedule_target_accepts_owner_rejects_unknown(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        ok, _ = bm.set_bot_schedule_target(
            self.store, self.bot, 0, "owner")
        self.assertTrue(ok)
        self.assertEqual(self.bot["schedules"][0]["target"], "owner")
        ok, msg = bm.set_bot_schedule_target(
            self.store, self.bot, 0, "nobody")
        self.assertFalse(ok)
        self.assertIn("Sirf owner", msg)
        self.assertEqual(self.bot["schedules"][0]["target"], "owner")

    def test_schedule_recipients_owner_only(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_group(self.bot, -100)
        self.assertEqual(
            bm.schedule_recipients(self.bot, {"target": "owner"}),
            [111])
        self.assertEqual(
            bm.schedule_recipients(self.bot, {"target": "all"}),
            [555, -100])

    def test_owner_target_backfill(self):
        # A damaged target still reads as "users" — a pre-existing
        # schedule never silently starts posting somewhere new.
        old = dict(self.bot)
        old["schedules"] = [{"time": "09:30", "text": "x",
                             "target": "bogus"}]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["schedules"][0]["target"], "users")
        # "owner" is a valid option now — it survives the backfill.
        old2 = dict(self.bot)
        old2["schedules"] = [{"time": "09:30", "text": "x",
                              "target": "owner"}]
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["schedules"][0]["target"], "owner")

    def test_duplicate_schedule_copies_owner_target(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Subah!")
        bm.set_bot_schedule_target(self.store, self.bot, 0, "owner")
        ok, _ = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        scheds = self.store.get_bot(self.bot["id"])["schedules"]
        self.assertEqual(scheds[1]["target"], "owner")

    def test_schedule_line_shows_owner_target(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_target(self.store, self.bot, 0, "owner")
        sched = self.bot["schedules"][0]
        line = bm.schedule_line_text(
            sched, now=datetime(2026, 12, 9, 3, 0,
                                tzinfo=timezone.utc),
            bot=self.bot)
        self.assertIn("🎯 Sirf owner: 1 recipients", line)


class TestV1137Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.37 flows: the feedbacks clear confirm clears the inbox
    + count, the schedule tick and "Abhi bhejo" both bump the send
    count, and the "Sirf owner" target sends only to the owner."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    # -- (b) Feedbacks clear flow ----------------------------------
    async def test_fbclear_flow_confirms_and_clears(self):
        bm.record_feedback(self.bot, 555, "Rahul", "Pehla feedback")
        bm.record_feedback(self.bot, 777, "Priya", "Doosra feedback")
        self.bot["feedback_count"] = 2
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botfeedbacks",
                                 bot_id=self.bot["id"])
            q = await h.callback(f"fbclear:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Saare feedbacks saaf kar dun?", text)
            self.assertIn("2 feedbacks hain", text)
            self.assertIn(f"fbclear_yes:{self.bot['id']}",
                          _kb_callbacks(q.message.edited[-1][1]))
            q2 = await h.callback(f"fbclear_yes:{self.bot['id']}")
            self.assertIn("2 feedbacks saaf kar diye 🙂",
                          q2.message.edited[-1][0])
            self.assertIn("Abhi koi feedback nahi hai.",
                          q2.message.edited[-1][0])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["feedbacks"], [])
            self.assertEqual(got["feedback_count"], 0)
            # Back on the feedbacks screen — the clear button is
            # gone now that the inbox is empty.
            self.assertNotIn(
                f"fbclear:{self.bot['id']}",
                _kb_callbacks(q2.message.edited[-1][1]))

    # -- (d) Send count: 60s loop + "Abhi bhejo" --------------------
    async def test_tick_increments_sent_count(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])
            ["schedules"][0]["sent_count"], 1)
        # Same minute again: no double-send, count stays 1.
        n2 = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n2, 0)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])
            ["schedules"][0]["sent_count"], 1)
        # Next day: sends again, count goes to 2.
        n3 = await bm.run_schedule_tick(
            self.store, datetime(2026, 12, 10, 4, 0,
                                 tzinfo=timezone.utc))
        self.assertEqual(n3, 1)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])
            ["schedules"][0]["sent_count"], 2)

    async def test_send_schedule_now_increments_sent_count(self):
        fake = _FakeClient()
        ok, sent, _ = await bm.send_schedule_now(
            fake, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 3)
        self.assertEqual(self.bot["schedules"][0]["sent_count"], 1)
        ok, sent, _ = await bm.send_schedule_now(
            fake, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(self.bot["schedules"][0]["sent_count"], 2)

    # -- (e) "Sirf owner" target ------------------------------------
    async def test_tick_owner_target_sends_only_to_owner(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        bm.set_bot_schedule_target(self.store, self.bot, 0, "owner")
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(sent_to, [(self.OWNER, "Good morning!")])
        self.assertEqual(
            self.store.get_bot(self.bot["id"])
            ["schedules"][0]["sent_count"], 1)

    async def test_send_schedule_now_owner_target_sends_only_to_owner(self):
        bm.set_bot_schedule_target(self.store, self.bot, 0, "owner")
        fake = _FakeClient()
        ok, sent, info = await bm.send_schedule_now(
            fake, self.store, self.bot, 0)
        self.assertTrue(ok, info)
        self.assertEqual(sent, 1)
        self.assertEqual(fake.sent, [(self.OWNER, "Good morning!")])
        self.assertEqual(self.bot["schedules"][0]["sent_count"], 1)

    async def test_schednow_preview_owner_target(self):
        bm.set_bot_schedule_target(self.store, self.bot, 0, "owner")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"schednow:{self.bot['id']}:0")
            text = q.message.edited[-1][0]
            self.assertIn("Abhi bhejo", text)
            self.assertIn(
                "Sirf owner (1) ko jayega (Target: Sirf owner)",
                text)

    async def test_schedtgt_flow_owner(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedtgt:{self.bot['id']}:0:owner")
            text = q.message.edited[-1][0]
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["target"], "owner")
            # The re-rendered list shows the picked target + count.
            self.assertIn("🎯 Sirf owner: 1 recipients", text)
            # The picked button carries the ✅ mark.
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("✅ Sirf owner", labels)


class TestV1138(unittest.TestCase):
    """v1.1.38: Bhakti Bot template (30th), Stats "Pehla active
    din", Owner Panel "Saare AI models", schedule "last sent"
    timestamp ("Aakhri:"), schedule repeat "Ek baar" (once).

    NOTE on the brief — four of the five briefed items already
    existed in code and were verified before building, so they
    were NOT rebuilt (substitutes below, same kind):
    - Gaming Bot template: the 🎲 Game Bot template (v1.1.16)
      already covers the gaming theme with keywords game/khelo
      (+ /dice), and a 🎲 Dice Bot exists too — a Gaming Bot
      would have been a near-duplicate. Replaced by 🙏 Bhakti
      Bot (genuinely new theme, keywords, /bhajan).
    - Stats "Sabse zyada use hua keyword": top_keyword /
      top_keyword_text already exist (v1.1.24 — same
      keyword_hits, same Stats screen + export). Replaced by
      "Pehla active din" (earliest date in msg_history).
    - Owner Panel "Saare schedules": all_schedules_text already
      exists (v1.1.29 — same bot + time + repeat + target +
      state shape). Replaced by "Saare AI models".
    - Schedule pause/resume toggle: toggle_bot_schedule (v1.1.23)
      + loop skip (due_schedules) + "Abhi bhejo" sends paused +
      "⏸️ Paused" badge + duplicate copies the flag + backfill
      defaults True all already exist. Replaced by repeat
      "Ek baar" (once — fires once, then auto-pauses).
    The briefed last_sent_at timestamp was genuinely new (the
    existing last_sent is only a YYYY-MM-DD send-once-a-day
    guard) and was built as briefed."""

    # Wed 2026-12-09 20:24 IST = 14:54 UTC (cycle 34 run time).
    NOW_UTC = datetime(2026, 12, 9, 14, 54, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a') Bhakti Bot template (30th) ---------------------------
    def test_bhakti_template_is_30th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-7], "bhakti")
        tpl = bm.TEMPLATES["bhakti"]
        self.assertEqual(tpl["label"], "🙏 Bhakti Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"bhakti", "bhajan", "aarti",
                          "mandir", "prarthna"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/bhajan", "/about"})
        # First line = the /bhajan command text AND the line the
        # welcome mentions (Ganesh vandana).
        self.assertEqual(
            tpl["patch"]["commands"]["/bhajan"]["text"],
            bm.BHAJAN_LINES[0])
        self.assertIn("Ganesh", tpl["patch"]["welcome"])
        self.assertIn("Ganesh", bm.BHAJAN_LINES[0])
        self.assertEqual(len(bm.BHAJAN_LINES), 5)
        self.assertEqual(tpl["patch"]["bhajan_lines"], bm.BHAJAN_LINES)

    def test_apply_bhakti_template(self):
        self.assertTrue(bm.apply_template(self.bot, "bhakti"))
        self.assertIn("bhakti", self.bot["welcome"].lower())
        self.assertIn("Ganesh",
                      self.bot["commands"]["/bhajan"]["text"])
        self.assertEqual(
            self.bot["keywords"]["aarti"],
            "🪔 Aarti ki baat hai? /bhajan likho — aaj ka bhajan aur shanti milegi!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["bhajan_lines"], bm.BHAJAN_LINES)
        # Re-templating replaces the commands and clears the list
        # (no /bhajan on the Finance Bot).
        bm.apply_template(self.bot, "finance")
        self.assertNotIn("/bhajan", self.bot["commands"])
        self.assertEqual(self.bot["bhajan_lines"], [])

    def test_bhajan_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "bhakti")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/bhajan", 999)
        self.assertEqual(r["text"], bm.BHAJAN_LINES[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/bhajan", 999)
        self.assertEqual(r["text"], bm.BHAJAN_LINES[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/bhajan", 999)
        self.assertEqual(r["text"], bm.BHAJAN_LINES[0])
        # No bhajan list → the fixed /bhajan command text answers.
        self.bot["bhajan_lines"] = []
        r = bm.route_child_message(self.bot, "/bhajan", 999)
        self.assertIn("Ganesh", r["text"])

    def test_bhakti_keywords_route(self):
        bm.apply_template(self.bot, "bhakti")
        r = bm.route_child_message(self.bot, "bhakti karo", 999)
        self.assertIn("/bhajan", r["text"])
        r = bm.route_child_message(self.bot, "bhajan sunao", 999)
        self.assertIn("/bhajan", r["text"])
        r = bm.route_child_message(self.bot, "aarti kab hai", 999)
        self.assertIn("/bhajan", r["text"])
        r = bm.route_child_message(self.bot, "mandir jaana hai", 999)
        self.assertIn("/bhajan", r["text"])
        r = bm.route_child_message(self.bot, "prarthna karni hai",
                                   999)
        self.assertIn("/bhajan", r["text"])

    def test_newbot_picker_lists_bhakti(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:bhakti", cbs)
        self.assertEqual(len([c for c in cbs if c.startswith("tpl:")]),
                         36)

    def test_bhajan_lines_sanitize_backfill(self):
        old = dict(self.bot)
        old["bhajan_lines"] = "not-a-list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["bhajan_lines"], [])
        old2 = dict(self.bot)
        old2["bhajan_lines"] = ["ok line", "", 42, None, "  "]
        bm._normalize_bot_fields(old2)
        self.assertEqual(old2["bhajan_lines"], ["ok line"])
        # Export/import round-trips the list (wholesale JSON +
        # sanitize, same as weather_tips/offers).
        self.bot["bhajan_lines"] = ["A", "B"]
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, _ = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["bhajan_lines"],
            ["A", "B"])

    # -- (b') Stats — Pehla active din ------------------------------
    def _bot_with_history(self):
        self.bot["msg_history"] = {"2026-12-05": 3,
                                   "2026-12-07": 0,
                                   "2026-12-09": 7}
        self.store.set_bot(self.bot)

    def test_first_active_day_earliest_with_count(self):
        self._bot_with_history()
        self.assertEqual(bm.first_active_day(self.bot),
                         ("2026-12-05", 3))
        self.assertEqual(bm.first_active_day_text(self.bot),
                         "05 Dec 2026")

    def test_first_active_day_empty_is_dash(self):
        self.assertIsNone(bm.first_active_day(self.bot))
        self.assertEqual(bm.first_active_day_text(self.bot), "—")
        self.bot["msg_history"] = {"2026-12-09": 0}
        self.assertIsNone(bm.first_active_day(self.bot))
        self.assertEqual(bm.first_active_day_text(self.bot), "—")
        # Damaged history reads as no history.
        self.bot["msg_history"] = "not-a-dict"
        self.assertIsNone(bm.first_active_day(self.bot))

    def test_first_active_day_on_stats_and_export(self):
        self._bot_with_history()
        self.assertIn("Pehla active din: 05 Dec 2026",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Pehla active din: 05 Dec 2026",
                      bm.build_stats_export_text(self.bot))
        # A fresh bot shows the dash on both.
        self.bot["msg_history"] = {}
        self.assertIn("Pehla active din: —",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Pehla active din: —",
                      bm.build_stats_export_text(self.bot))

    # -- (c') Owner Panel "Saare AI models" -------------------------
    def test_all_ai_models_text_labels_and_sorted(self):
        other = _make_bot(self.store, owner=222)
        other["name"] = "Zulu Bot"
        self.store.set_bot(other)
        self.bot["name"] = "Alpha Bot"
        self.store.set_bot(self.bot)
        bm.set_bot_ai_model(self.store, self.bot,
                            bm.AI_MODELS[0]["id"])
        text = bm.all_ai_models_text(self.store)
        self.assertIn("Total bots: 2", text)
        rows = [ln for ln in text.split("\n") if ln.startswith("•")]
        self.assertEqual(rows, [
            "• Alpha Bot — Gemma 4 31B (AI ON)",
            "• Zulu Bot — Auto (default) (AI ON)",
        ])

    def test_all_ai_models_text_ai_off_and_no_key_shown(self):
        bm.set_bot_ai_enabled(self.store, self.bot, False)
        text = bm.all_ai_models_text(self.store)
        self.assertIn("• Test Bot — Auto (default) (AI OFF)", text)
        # No key material appears — only the public model label.
        self.assertNotIn("TOKEN-x", text)

    def test_all_ai_models_text_caps_at_50(self):
        for i in range(51):
            b = _make_bot(self.store, owner=1000 + i)
            b["name"] = f"Bot {i:02d}"
            self.store.set_bot(b)
        text = bm.all_ai_models_text(self.store)
        self.assertIn("Total bots: 52", text)
        self.assertEqual(text.count("•"), 50)
        self.assertIn("…aur 2 bots", text)

    def test_all_ai_models_text_empty(self):
        store, _ = _make_store()
        text = bm.all_ai_models_text(store)
        self.assertIn("Total bots: 0", text)
        self.assertIn("Abhi koi bot nahi hai.", text)

    def test_panel_kb_has_ai_models_button(self):
        cbs = _kb_callbacks(bm.panel_kb(self.store))
        self.assertIn("panel_aimodels", cbs)

    # -- (d) Schedule "last sent" timestamp ------------------------
    def _bot_with_schedule(self):
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)
        return self.bot["schedules"][0]

    def test_new_schedule_last_sent_at_is_none(self):
        sched = self._bot_with_schedule()
        self.assertIsNone(sched["last_sent_at"])
        self.assertEqual(bm.schedule_last_sent_text(sched),
                         "Aakhri: kabhi nahi")
        self.assertIn("Aakhri: kabhi nahi",
                      bm.schedule_line_text(sched))

    def test_schedule_last_sent_text_with_stamp(self):
        sched = self._bot_with_schedule()
        sched["last_sent_at"] = "09 Dec 2026, 09:30 AM IST"
        self.assertEqual(bm.schedule_last_sent_text(sched),
                         "Aakhri: 09 Dec 2026, 09:30 AM IST")
        self.assertIn("Aakhri: 09 Dec 2026, 09:30 AM IST",
                      bm.schedule_line_text(sched))

    def test_schedule_last_sent_at_backfill(self):
        old = dict(self.bot)
        old["schedules"] = [{"time": "09:30", "text": "Hi"}]
        bm._normalize_bot_fields(old)
        self.assertIsNone(old["schedules"][0]["last_sent_at"])
        old2 = dict(self.bot)
        old2["schedules"] = [{"time": "09:30", "text": "Hi",
                              "last_sent_at": 42}]
        bm._normalize_bot_fields(old2)
        self.assertIsNone(old2["schedules"][0]["last_sent_at"])
        old3 = dict(self.bot)
        old3["schedules"] = [{"time": "09:30", "text": "Hi",
                              "last_sent_at": "  "}]
        bm._normalize_bot_fields(old3)
        self.assertIsNone(old3["schedules"][0]["last_sent_at"])
        # A valid stamp survives the backfill untouched.
        old4 = dict(self.bot)
        old4["schedules"] = [{"time": "09:30", "text": "Hi",
                              "last_sent_at":
                              "09 Dec 2026, 09:30 AM IST"}]
        bm._normalize_bot_fields(old4)
        self.assertEqual(old4["schedules"][0]["last_sent_at"],
                         "09 Dec 2026, 09:30 AM IST")

    def test_duplicate_schedule_last_sent_at_starts_none(self):
        sched = self._bot_with_schedule()
        sched["last_sent_at"] = "09 Dec 2026, 09:30 AM IST"
        sched["sent_count"] = 5
        self.store.set_bot(self.bot)
        ok, _ = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        copy = self.store.get_bot(self.bot["id"])["schedules"][1]
        self.assertIsNone(copy["last_sent_at"])
        self.assertEqual(copy["sent_count"], 0)
        self.assertEqual(copy["time"], "09:30")

    def test_last_sent_at_export_import_roundtrip(self):
        sched = self._bot_with_schedule()
        sched["last_sent_at"] = "09 Dec 2026, 09:30 AM IST"
        sched["sent_count"] = 2
        self.store.set_bot(self.bot)
        raw = bm.export_data_bytes(self.store)
        ok, _ = bm.import_data_bytes(self.store, raw)
        self.assertTrue(ok)
        got = self.store.get_bot(self.bot["id"])["schedules"][0]
        self.assertEqual(got["last_sent_at"],
                         "09 Dec 2026, 09:30 AM IST")
        self.assertEqual(got["sent_count"], 2)

    def test_now_ist_str_format(self):
        self.assertEqual(
            bm.now_ist_str(datetime(2026, 12, 9, 4, 0,
                                    tzinfo=timezone.utc)),
            "09 Dec 2026, 09:30 AM IST")
        # Naive datetimes read as UTC, like today_ist_str.
        self.assertEqual(
            bm.now_ist_str(datetime(2026, 12, 9, 4, 0)),
            "09 Dec 2026, 09:30 AM IST")

    # -- (e') Schedule repeat "Ek baar" (once) ----------------------
    def test_once_repeat_option_exists(self):
        self.assertEqual(bm.SCHEDULE_REPEAT_OPTIONS["once"], "Ek baar")
        self.assertEqual(len(bm.SCHEDULE_REPEAT_OPTIONS), 6)

    def test_set_schedule_repeat_once(self):
        self._bot_with_schedule()
        ok, info = bm.set_bot_schedule_repeat(self.store, self.bot,
                                              0, "once")
        self.assertTrue(ok, info)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])
            ["schedules"][0]["repeat"], "once")
        self.assertEqual(
            bm.schedule_repeat_label(
                self.store.get_bot(self.bot["id"])["schedules"][0]),
            "Ek baar")

    def test_set_schedule_repeat_invalid_mentions_once(self):
        self._bot_with_schedule()
        ok, info = bm.set_bot_schedule_repeat(self.store, self.bot,
                                              0, "kabhi-kabhi")
        self.assertFalse(ok)
        self.assertIn("Ek baar", info)

    def test_once_repeat_due_any_day(self):
        sched = {"time": "09:30", "repeat": "once"}
        # Any weekday: a once schedule is due whenever its time
        # matches (the last_sent guard + auto-pause stop repeats).
        for day in (7, 8, 9, 10, 11, 12, 13):  # Mon..Sun Dec 2026
            now = datetime(2026, 12, day, 4, 0,
                           tzinfo=timezone.utc)
            self.assertTrue(bm.schedule_repeat_due(
                sched, now.astimezone(bm.IST)))

    def test_once_next_run_is_next_occurrence(self):
        sched = {"time": "09:30", "repeat": "once"}
        # 04:00 UTC = 09:30 IST — the time is right now, so the
        # next run rolls to tomorrow (same rule as daily).
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 4, 0,
                                tzinfo=timezone.utc))
        self.assertEqual(nxt.strftime("%Y-%m-%d %H:%M"),
                         "2026-12-10 09:30")
        # An hour earlier: today at 09:30.
        nxt2 = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 3, 0,
                                tzinfo=timezone.utc))
        self.assertEqual(nxt2.strftime("%Y-%m-%d %H:%M"),
                         "2026-12-09 09:30")

    def test_schedules_kb_has_once_button(self):
        self._bot_with_schedule()
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedrep:{self.bot['id']}:0:once", cbs)
        labels = [b.text for row in
                  bm.schedules_kb(self.bot).inline_keyboard
                  for b in row]
        self.assertIn("Ek baar", labels)


class TestV1138Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.38 flows: the 60s loop stamps last_sent_at and
    auto-pauses an "Ek baar" schedule, "Abhi bhejo" stamps it too
    without consuming the one shot, the repeat picker switches a
    schedule to "Ek baar", and the new Owner Panel overview
    renders."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    # -- (d) last_sent_at: 60s loop ---------------------------------
    async def test_tick_stamps_last_sent_at(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        sched = self.store.get_bot(self.bot["id"])["schedules"][0]
        self.assertEqual(sched["last_sent_at"],
                         "09 Dec 2026, 09:30 AM IST")
        self.assertEqual(sched["sent_count"], 1)
        # A daily schedule stays enabled after the tick.
        self.assertTrue(sched["enabled"])

    # -- (e') "Ek baar": loop sends once, then auto-pauses ----------
    async def test_tick_once_auto_pauses_after_send(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "once")
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        sched = self.store.get_bot(self.bot["id"])["schedules"][0]
        self.assertEqual(sched["last_sent_at"],
                         "09 Dec 2026, 09:30 AM IST")
        self.assertFalse(sched["enabled"])
        # Next day at the same time: paused, so never due again.
        n2 = await bm.run_schedule_tick(
            self.store, datetime(2026, 12, 10, 4, 0,
                                 tzinfo=timezone.utc))
        self.assertEqual(n2, 0)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])
            ["schedules"][0]["sent_count"], 1)
        # The list shows it paused, with the last-send stamp.
        text = bm.schedule_line_text(
            self.store.get_bot(self.bot["id"])["schedules"][0])
        self.assertIn("⏸️ paused", text)
        self.assertIn("Aakhri: 09 Dec 2026, 09:30 AM IST", text)

    # -- (d) last_sent_at: "Abhi bhejo" ------------------------------
    async def test_send_schedule_now_stamps_last_sent_at(self):
        fake = _FakeClient()
        ok, sent, _ = await bm.send_schedule_now(
            fake, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 3)
        stamp = self.bot["schedules"][0]["last_sent_at"]
        self.assertIsInstance(stamp, str)
        self.assertRegex(
            stamp, r"^\d{2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2} [AP]M IST$")
        self.assertIn("Aakhri: ", bm.schedule_last_sent_text(
            self.bot["schedules"][0]))
        # The manual send does NOT touch last_sent (the loop's
        # once-a-day guard), so the loop still sends at 09:30.
        self.assertEqual(self.bot["schedules"][0]["last_sent"], "")

    async def test_send_schedule_now_once_not_consumed(self):
        bm.set_bot_schedule_repeat(self.store, self.bot, 0, "once")
        fake = _FakeClient()
        ok, sent, _ = await bm.send_schedule_now(
            fake, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 3)
        sched = self.bot["schedules"][0]
        # Stamped (a completed send), but the one shot survives:
        # only the loop consumes it.
        self.assertIsNotNone(sched["last_sent_at"])
        self.assertTrue(sched["enabled"])

    # -- (e') Repeat picker flow ------------------------------------
    async def test_schedrep_flow_once(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedrep:{self.bot['id']}:0:once")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["repeat"], "once")
            text = q.message.edited[-1][0]
            self.assertIn("Ek baar", text)
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("✅ Ek baar", labels)

    # -- (c') Owner Panel "Saare AI models" flow --------------------
    async def test_panel_aimodels_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel_aimodels")
            text = q.message.edited[-1][0]
            self.assertIn("Saare AI models", text)
            self.assertIn("Test Bot — Auto (default) (AI ON)", text)
            self.assertIn("panel_aimodels",
                          _kb_callbacks(bm.panel_kb(self.store)))


class TestV1139(unittest.TestCase):
    """v1.1.39: Sports Bot template (31st), per-bot AI short-replies
    toggle, export-this-bot (single-bot JSON), schedule start date,
    Owner Panel Storage info.

    NOTE on the brief — one of the five briefed items already
    existed in code and was verified before building, so it was
    NOT rebuilt (substitute below, same kind):
    - Stats "Aaj ke messages": the Stats screen already shows
      "Aaj: N msgs" (v1.1.10 — daily_msgs_today) and the stats
      export already has "Messages today: N" (v1.1.14) — the exact
      line, on the exact screen and in the exact file the brief
      asked for. Replaced by schedule "start date" (shuru ki
      tareekh): a schedule only fires on/after its start date.
    - The briefed Sports Bot is NOT a rebuild of the Cricket Bot
      (v1.1.29): cricket alone was already covered (keywords
      cricket/score/match/khel + /cricket), but football was not
      covered by any template and /match is a new command mixing
      both games — the shared keywords are fine because templates
      are a per-bot choice. Documented in the template comment.
    - The briefed "AI screen" for the short-replies toggle does not
      exist as a separate screen: AI settings live on the bot
      detail (manage) screen next to the other AI toggles, so the
      toggle button lives there (same pattern as AI ON/OFF).
    - The briefed single-bot export needed NO import change: the
      file is {"bots": {id: bot}, "users": {owner: ...}} — the
      exact shape import_data_bytes already accepts — verified by
      a round-trip test below."""

    # Wed 2026-12-09 20:56 IST = 15:26 UTC (cycle 35 run time).
    NOW_UTC = datetime(2026, 12, 9, 15, 26, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Sports Bot template (31st) ---------------------------
    def test_sports_template_is_31st(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-6], "sports")
        tpl = bm.TEMPLATES["sports"]
        self.assertEqual(tpl["label"], "⚽ Sports Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"cricket", "football", "khel", "match"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/match", "/about"})
        # First line = the /match command text AND the line the
        # welcome mentions (warm-up tip).
        self.assertEqual(
            tpl["patch"]["commands"]["/match"]["text"],
            bm.SPORTS_LINES[0])
        self.assertIn("warm-up", tpl["patch"]["welcome"])
        self.assertIn("warm-up", bm.SPORTS_LINES[0])
        self.assertEqual(len(bm.SPORTS_LINES), 5)
        self.assertEqual(tpl["patch"]["sports_lines"], bm.SPORTS_LINES)

    def test_apply_sports_template(self):
        self.assertTrue(bm.apply_template(self.bot, "sports"))
        self.assertIn("sports", self.bot["welcome"].lower())
        self.assertIn("warm-up",
                      self.bot["commands"]["/match"]["text"])
        self.assertEqual(
            self.bot["keywords"]["football"],
            "⚽ Football ki baat hai? /match likho — aaj ka sports line milega!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["sports_lines"], bm.SPORTS_LINES)
        # Re-templating replaces the commands and clears the list
        # (no /match on the Bhakti Bot).
        bm.apply_template(self.bot, "bhakti")
        self.assertNotIn("/match", self.bot["commands"])
        self.assertEqual(self.bot["sports_lines"], [])

    def test_match_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "sports")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/match", 999)
        self.assertEqual(r["text"], bm.SPORTS_LINES[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/match", 999)
        self.assertEqual(r["text"], bm.SPORTS_LINES[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/match", 999)
        self.assertEqual(r["text"], bm.SPORTS_LINES[0])
        # No sports list → the fixed /match command text answers.
        self.bot["sports_lines"] = []
        r = bm.route_child_message(self.bot, "/match", 999)
        self.assertIn("warm-up", r["text"])

    def test_sports_lines_sanitize_backfill(self):
        old = dict(self.bot)
        old["sports_lines"] = "not a list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["sports_lines"], [])
        old["sports_lines"] = ["  ", "ok", 7, None, "fine  "]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["sports_lines"], ["ok", "fine  "])

    # -- (b) AI short-replies toggle ------------------------------
    def test_ai_short_default_off(self):
        self.assertFalse(bm.is_ai_short(self.bot))
        self.assertEqual(bm.ai_short_instruction(self.bot), "")
        self.assertNotIn("chhota",
                         bm.child_ai_system_prompt(self.bot))

    def test_ai_short_on_appends_instruction(self):
        bm.set_bot_ai_short(self.store, self.bot, True)
        self.assertTrue(bm.is_ai_short(self.bot))
        prompt = bm.child_ai_system_prompt(self.bot)
        self.assertIn("Jawab hamesha chhota rakho (1-2 lines me).",
                      prompt)
        # Toggle back off — the prompt is byte-identical to before.
        bm.set_bot_ai_short(self.store, self.bot, False)
        self.assertFalse(bm.is_ai_short(self.bot))
        self.assertNotIn("chhota",
                         bm.child_ai_system_prompt(self.bot))

    def test_ai_short_with_lang_tone_and_custom_prompt(self):
        bm.set_bot_ai_lang(self.store, self.bot, "hindi")
        bm.set_bot_ai_tone(self.store, self.bot, "funny")
        bm.set_bot_ai_system_prompt(self.store, self.bot,
                                    "Tum ek sports expert ho.")
        bm.set_bot_ai_short(self.store, self.bot, True)
        prompt = bm.child_ai_system_prompt(self.bot)
        self.assertIn("Tum ek sports expert ho.", prompt)
        self.assertIn("chhota rakho", prompt)
        # Language + tone instructions still appended too.
        self.assertIn("Hindi", prompt)
        self.assertIn("funny", prompt.lower())

    def test_ai_short_backfill_damaged(self):
        old = dict(self.bot)
        old["ai_short"] = "yes"
        bm._normalize_bot_fields(old)
        self.assertFalse(old["ai_short"])
        old["ai_short"] = 1
        bm._normalize_bot_fields(old)
        self.assertFalse(old["ai_short"])

    def test_ai_short_roundtrips_export_import(self):
        bm.set_bot_ai_short(self.store, self.bot, True)
        raw = bm.export_data_bytes(self.store)
        store2, _ = _make_store()
        ok, _msg = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok)
        self.assertTrue(bm.is_ai_short(
            store2.get_bot(self.bot["id"])))

    def test_ai_short_in_clone_and_settings_export(self):
        bm.set_bot_ai_short(self.store, self.bot, True)
        target = _make_bot(self.store, owner=111)
        bm.copy_bot_settings(self.store, target, self.bot)
        self.assertTrue(bm.is_ai_short(target))
        self.assertIn("Chhote jawab: ON",
                      bm.build_settings_export_text(self.bot))
        bm.set_bot_ai_short(self.store, self.bot, False)
        self.assertIn("Chhote jawab: OFF",
                      bm.build_settings_export_text(self.bot))

    # -- (c) Export this bot (single-bot JSON) ---------------------
    def test_single_bot_export_shape(self):
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(data["bots"]), {self.bot["id"]})
        self.assertEqual(data["bots"][self.bot["id"]]["name"],
                         "Test Bot")
        self.assertEqual(data["bots"][self.bot["id"]]["token"],
                         "TOKEN-x")
        self.assertEqual(data["users"],
                         {"111": {"bots": [self.bot["id"]]}})
        caption = bm.export_single_bot_caption(self.bot, 2048)
        self.assertIn("Test Bot", caption)
        self.assertIn("2.0 KB", caption)
        self.assertIn("replace", caption)

    def test_single_bot_export_imports_unchanged(self):
        # A second bot in the store must NOT leak into the file.
        other = _make_bot(self.store, owner=222)
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        data = json.loads(raw.decode("utf-8"))
        self.assertNotIn(other["id"], data["bots"])
        # The file imports with NO import change — the existing
        # import path accepts the bots-dict + users-dict shape.
        store2, _ = _make_store()
        ok, msg = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, msg)
        got = store2.get_bot(self.bot["id"])
        self.assertIsNotNone(got)
        self.assertEqual(got["name"], "Test Bot")
        self.assertEqual(got["token"], "TOKEN-x")
        self.assertIsNone(store2.get_bot(other["id"]))

    # -- (d') Schedule start date (substitute for "Aaj: N msgs") --
    def test_aaj_msgs_already_exists_note(self):
        # The briefed "Aaj ke messages" stat already exists — this
        # pins it so a later cycle does not rebuild it: the Stats
        # screen shows "Aaj: N msgs" (v1.1.10) and the stats export
        # has "Messages today: N" (v1.1.14).
        # Date is dynamic (was hardcoded "2026-12-09"): the stats
        # export reads the real clock, so "today" must be today.
        self.bot["daily_msgs"] = {"date": bm.today_ist_str(),
                                  "count": 7}
        self.assertEqual(
            bm.daily_msgs_today(self.bot,
                                now=datetime.now(timezone.utc)),
            7)
        text = bm.build_stats_export_text(self.bot)
        self.assertIn("Messages today: 7", text)

    def test_parse_schedule_date(self):
        self.assertEqual(bm.parse_schedule_date("2026-12-15"),
                         "2026-12-15")
        self.assertEqual(bm.parse_schedule_date(" 2026-12-15 "),
                         "2026-12-15")
        self.assertIsNone(bm.parse_schedule_date("2026-02-30"))
        self.assertIsNone(bm.parse_schedule_date("15-12-2026"))
        self.assertIsNone(bm.parse_schedule_date("2026-13-01"))
        self.assertIsNone(bm.parse_schedule_date(""))
        self.assertIsNone(bm.parse_schedule_date("kal"))
        self.assertIsNone(bm.parse_schedule_date(None))

    def test_schedule_start_due(self):
        # Wed 2026-12-09 20:56 IST.
        now_ist = self.NOW_UTC.astimezone(bm.IST)
        self.assertTrue(bm.schedule_start_due({}, now_ist))
        self.assertTrue(bm.schedule_start_due(
            {"start_date": None}, now_ist))
        self.assertTrue(bm.schedule_start_due(
            {"start_date": "2026-12-09"}, now_ist))
        self.assertTrue(bm.schedule_start_due(
            {"start_date": "2026-12-01"}, now_ist))
        self.assertFalse(bm.schedule_start_due(
            {"start_date": "2026-12-10"}, now_ist))
        self.assertFalse(bm.schedule_start_due(
            {"start_date": "2027-01-01"}, now_ist))
        # A damaged start date never blocks — behaves as unset.
        self.assertTrue(bm.schedule_start_due(
            {"start_date": "garbage"}, now_ist))

    def test_set_bot_schedule_start_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        ok, info = bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-15")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["start_date"],
                         "2026-12-15")
        self.assertIn("15 Dec 2026", info)
        # Only the start date changed — time/text untouched.
        self.assertEqual(self.bot["schedules"][0]["time"], "09:30")
        self.assertEqual(self.bot["schedules"][0]["text"], "Hi!")
        # Clear it again.
        ok, info = bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "clear")
        self.assertTrue(ok)
        self.assertIsNone(self.bot["schedules"][0]["start_date"])
        # Invalid date is rejected and the value is untouched.
        ok, info = bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "kal")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", info)
        self.assertIsNone(self.bot["schedules"][0]["start_date"])
        ok, _ = bm.set_bot_schedule_start_date(
            self.store, self.bot, 9, "2026-12-15")
        self.assertFalse(ok)

    def test_due_schedules_skips_future_start(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-20")
        # Wed 2026-12-09 09:30 IST = 04:00 UTC — the time matches,
        # but the start date is 11 days away.
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(bm.due_schedules(self.store, when), [])
        # Start date reached → due again.
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-09")
        due = bm.due_schedules(self.store, when)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0][1]["text"], "Hi!")

    def test_next_schedule_run_respects_start_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-20")
        sched = self.bot["schedules"][0]
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 4, 0,
                                tzinfo=timezone.utc))
        self.assertIsNotNone(nxt)
        self.assertEqual((nxt.day, nxt.hour, nxt.minute),
                         (20, 9, 30))
        # No start date → tomorrow (09:30 IST already passed at
        # exactly 09:30 IST — cand <= now rolls to the next day).
        sched["start_date"] = None
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 4, 0,
                                tzinfo=timezone.utc))
        self.assertEqual((nxt.day, nxt.hour, nxt.minute),
                         (10, 9, 30))

    def test_schedule_line_shows_start_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        sched = self.bot["schedules"][0]
        self.assertNotIn("Shuru:", bm.schedule_line_text(sched))
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-15")
        self.assertIn("Shuru: 15 Dec 2026",
                      bm.schedule_line_text(sched))
        # Settings export lists the start date too.
        self.assertIn("[Shuru: 15 Dec 2026]",
                      bm.build_settings_export_text(self.bot))

    def test_duplicate_copies_start_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-15")
        ok, _ = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(
            self.bot["schedules"][1]["start_date"], "2026-12-15")
        # ...but last_sent_at / sent_count still start fresh.
        self.assertIsNone(self.bot["schedules"][1]["last_sent_at"])
        self.assertEqual(self.bot["schedules"][1]["sent_count"], 0)

    def test_start_date_backfill_damaged(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        sched = self.bot["schedules"][0]
        sched["start_date"] = "garbage"
        bm._normalize_bot_fields(self.bot)
        self.assertIsNone(sched["start_date"])
        sched["start_date"] = "2026-12-15"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(sched["start_date"], "2026-12-15")

    # -- (e) Owner Panel Storage info ------------------------------
    def test_storage_info_text(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        self.store.set_bot(self.bot)
        text = bm.storage_info_text(self.store)
        self.assertIn("Storage info", text)
        self.assertIn("Total bots: 1", text)
        self.assertIn("Total users: 2", text)
        self.assertIn("Total schedules: 1", text)
        # The store file was saved by set_bot, so a real size shows.
        self.assertRegex(text, r"Data file: [\d.]+ KB")

    def test_storage_info_missing_file_shows_dash(self):
        # A store that was never saved has no data.json file yet —
        # the size must read "—", never crash.
        store, _ = _make_store()
        text = bm.storage_info_text(store)
        self.assertIn("Data file: —", text)
        self.assertIn("Total bots: 0", text)
        self.assertIn("Total users: 0", text)
        self.assertIn("Total schedules: 0", text)


class TestV1139Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.39 flows: the ai_short toggle on the manage screen,
    single-bot export (owner only), the start-date button + text
    flow (set / clear / invalid), the 60s loop skipping a
    future-dated schedule, and the Owner Panel Storage screen."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    # -- (b) ai_short toggle flow ----------------------------------
    async def test_aishort_toggle_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"aishort:{self.bot['id']}")
            self.assertTrue(bm.is_ai_short(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("✂️ Chhote jawab: ON ✅", labels)
            q = await h.callback(f"aishort:{self.bot['id']}")
            self.assertFalse(bm.is_ai_short(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("✂️ Chhote jawab: OFF", labels)

    # -- (c) single-bot export flow --------------------------------
    async def test_botexp_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"botexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            raw, caption = q.message.documents[0]
            self.assertIn("Test Bot", caption)
            self.assertIn("KB", caption)
            data = json.loads(raw.getvalue().decode("utf-8"))
            self.assertEqual(set(data["bots"]), {self.bot["id"]})
            self.assertEqual(data["users"],
                             {str(self.OWNER): {"bots": [self.bot["id"]]}})

    async def test_botexp_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"botexp:{self.bot['id']}")
            self.assertEqual(q.message.documents, [])

    # -- (d') start-date button + text flow ------------------------
    async def test_scheddate_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"scheddate:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "sched_date")
            self.assertIn("shuru tareekh",
                          q.message.edited[-1][0].lower())
            msg = await h.text("2026-12-20")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["start_date"], "2026-12-20")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertTrue(any("Shuru tareekh set" in t
                                for t, _ in msg.replied))
            # The list button now shows the set date.
            labels = [b.text for _, kb in msg.replied
                      for row in kb.inline_keyboard for b in row]
            self.assertTrue(any("20 Dec 2026" in l for l in labels))
            # Clear it again with "clear".
            await h.callback(f"scheddate:{self.bot['id']}:0")
            msg = await h.text("clear")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["start_date"])
            self.assertTrue(any("hata di" in t
                                for t, _ in msg.replied))

    async def test_scheddate_invalid_stays_in_mode(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            await h.callback(f"scheddate:{self.bot['id']}:0")
            msg = await h.text("kal se")
            self.assertEqual(h.sess()["mode"], "sched_date")
            self.assertTrue(any("Tareekh galat hai" in t
                                for t, _ in msg.replied))
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["start_date"])

    # -- (d') 60s loop skips a future-dated schedule ---------------
    async def test_tick_skips_future_start_schedule(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-20")
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 0)
        self.assertEqual(sent_to, [])
        # Start date reached → the same tick sends.
        bm.set_bot_schedule_start_date(
            self.store, self.bot, 0, "2026-12-09")
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(len(sent_to), 3)

    # -- (e) Owner Panel Storage info flow -------------------------
    async def test_panel_storage_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel_storage")
            text = q.message.edited[-1][0]
            self.assertIn("Storage info", text)
            self.assertIn("Total bots: 1", text)
            self.assertIn("Total users: 2", text)
            self.assertIn("Total schedules: 1", text)
            self.assertIn("panel_storage",
                          _kb_callbacks(bm.panel_kb(self.store)))


class TestV1140(unittest.TestCase):
    """v1.1.40: English Bot template (32nd), Stats busiest month,
    schedule end date (aakhiri tareekh), clear-all tracked groups,
    welcome preview to the owner.

    NOTE on the brief — THREE of the five briefed items already
    existed in code and were verified before building (grep +
    cycles 26–35 of improvement-log.md), so they were NOT rebuilt
    (substitutes below, same kind):
    - Study Bot template: TEMPLATES["study"] since v1.1.13 —
      /tip, keywords padhai/study/motivation/exam/timetable, AI
      chat OFF. Replaced by the English Bot template: no template
      covered English learning, /word is a new command.
    - Stats "Sabse zyada messages wala din": best_msg_day /
      best_msg_day_text since v1.1.22 — same msg_history, same
      Stats screen + export, ties → earliest date. Replaced by
      the busiest MONTH (monthly_msgs / prev_month_msgs) — a
      different corner of the stats, pinned apart below.
    - "Saare schedules saaf karo": clear_all_bot_schedules +
      the "Saare schedules hatao" button + Confirm step since
      v1.1.29 — the exact screen, button and report the brief
      asked for. Replaced by "Saare groups saaf karo" (same
      clear-all shape on the next list).
    Deliberate deviations from the brief (both documented in the
    code comments too):
    - The schedule list shows the end date as "Aakhiri tareekh:
      20 Dec 2026", not the brief's literal "Aakhiri: 20 Dec
      2026" — "Aakhri:" is already the last-sent line (v1.1.38,
      "Aakhri: <time>" / "Aakhri: kabhi nahi"), so the full label
      keeps the two lines from ever being confused. The Settings
      export DOES use the brief's "[Aakhiri: …]" suffix, where
      the "[Shuru: …]" neighbour makes it unambiguous.
    - The welcome preview does NOT go through
      maybe_send_user_message (v1.1.11) — that helper refuses the
      owner by design, and the preview's whole point is sending
      TO the owner. It uses the schedule loop's direct
      child-client DM send to the owner id (the same path the
      "Sirf owner" schedule target uses, v1.1.33)."""

    # Wed 2026-12-09 21:24 IST = 15:54 UTC (cycle 36 run time).
    NOW_UTC = datetime(2026, 12, 9, 15, 54, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    def _bot_with_months(self, cur_month="2026-12", cur=45, prev=30):
        self.bot["monthly_msgs"] = {"month": cur_month, "count": cur}
        self.bot["prev_month_msgs"] = prev
        return self.bot

    # -- (a) English Bot template (32nd) ---------------------------
    def test_english_template_is_32nd(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-5], "english")
        tpl = bm.TEMPLATES["english"]
        self.assertEqual(tpl["label"], "🇬🇧 English Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"english", "grammar", "vocabulary", "word",
                          "shabd"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/word", "/about"})
        # First word = the /word command text AND the word the
        # welcome mentions (Apple — Seb).
        self.assertEqual(
            tpl["patch"]["commands"]["/word"]["text"],
            bm.ENGLISH_WORDS[0])
        self.assertIn("Apple", tpl["patch"]["welcome"])
        self.assertIn("Apple", bm.ENGLISH_WORDS[0])
        self.assertEqual(len(bm.ENGLISH_WORDS), 5)
        self.assertEqual(tpl["patch"]["english_words"],
                         bm.ENGLISH_WORDS)

    def test_english_template_in_picker(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:english", cbs)
        self.assertEqual(len([c for c in cbs
                              if c.startswith("tpl:")]), 36)

    def test_apply_english_template(self):
        self.assertTrue(bm.apply_template(self.bot, "english"))
        self.assertIn("english", self.bot["welcome"].lower())
        self.assertIn("Apple",
                      self.bot["commands"]["/word"]["text"])
        self.assertEqual(
            self.bot["keywords"]["grammar"],
            "📖 Grammar ki baat hai? /word likho — aaj ka English word seekho!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["english_words"], bm.ENGLISH_WORDS)
        # Re-templating replaces the commands and clears the list
        # (no /word on the Sports Bot).
        bm.apply_template(self.bot, "sports")
        self.assertNotIn("/word", self.bot["commands"])
        self.assertEqual(self.bot["english_words"], [])

    def test_word_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "english")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/word", 999)
        self.assertEqual(r["text"], bm.ENGLISH_WORDS[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/word", 999)
        self.assertEqual(r["text"], bm.ENGLISH_WORDS[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/word", 999)
        self.assertEqual(r["text"], bm.ENGLISH_WORDS[0])
        # No word list → the fixed /word command text answers.
        self.bot["english_words"] = []
        r = bm.route_child_message(self.bot, "/word", 999)
        self.assertIn("Apple", r["text"])

    def test_english_words_sanitize_backfill(self):
        old = dict(self.bot)
        old["english_words"] = "not a list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["english_words"], [])
        old["english_words"] = ["  ", "ok", 7, None, "fine  "]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["english_words"], ["ok", "fine  "])

    def test_study_template_still_exists_not_rebuilt(self):
        # The briefed Study Bot already exists since v1.1.13 —
        # this pins it so a later cycle does not rebuild it.
        tpl = bm.TEMPLATES["study"]
        self.assertEqual(tpl["label"], "📚 Study Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertIn("/tip", tpl["patch"]["commands"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"padhai", "study", "motivation", "exam",
                          "timetable"})
        self.assertNotEqual("study", "english")

    # -- (b) Stats busiest month (substitute for best day) --------
    def test_busiest_month_current_wins(self):
        self._bot_with_months(cur=45, prev=30)
        self.assertEqual(bm.busiest_msg_month(self.bot),
                         ("2026-12", 45))
        self.assertEqual(bm.busiest_msg_month_text(self.bot),
                         "Dec 2026 (45 msgs)")

    def test_busiest_month_prev_wins_and_tie_goes_earliest(self):
        self._bot_with_months(cur=20, prev=30)
        self.assertEqual(bm.busiest_msg_month(self.bot),
                         ("2026-11", 30))
        self.assertEqual(bm.busiest_msg_month_text(self.bot),
                         "Nov 2026 (30 msgs)")
        # Tie → the earlier month (last month) wins.
        self._bot_with_months(cur=30, prev=30)
        self.assertEqual(bm.busiest_msg_month(self.bot),
                         ("2026-11", 30))

    def test_busiest_month_empty_is_dash(self):
        self.assertIsNone(bm.busiest_msg_month(self.bot))
        self.assertEqual(bm.busiest_msg_month_text(self.bot), "—")
        self._bot_with_months(cur=0, prev=0)
        self.assertIsNone(bm.busiest_msg_month(self.bot))
        self.assertEqual(bm.busiest_msg_month_text(self.bot), "—")
        # Damaged monthly_msgs reads as no current month.
        self.bot["monthly_msgs"] = "not-a-dict"
        self.bot["prev_month_msgs"] = 0
        self.assertIsNone(bm.busiest_msg_month(self.bot))

    def test_busiest_month_ist_boundary(self):
        # Sun 2026-11-30 19:00 UTC = Mon 2026-12-01 00:30 IST —
        # the fallback month must be the IST month (Dec), not the
        # raw-UTC month (Nov). With a damaged monthly_msgs and
        # prev_month_msgs=7 (last month = Nov in IST), the
        # busiest month is Nov — a raw-UTC fallback would label
        # the same 7 messages "Oct 2026" instead.
        self.bot["monthly_msgs"] = "damaged"
        self.bot["prev_month_msgs"] = 7
        ist_midnight = datetime(2026, 11, 30, 19, 0,
                                tzinfo=timezone.utc)
        self.assertEqual(
            bm.busiest_msg_month(self.bot, now=ist_midnight),
            ("2026-11", 7))
        self.assertEqual(
            bm.busiest_msg_month_text(self.bot, now=ist_midnight),
            "Nov 2026 (7 msgs)")

    def test_busiest_month_on_stats_and_export(self):
        self._bot_with_months(cur=45, prev=30)
        self.assertIn("Sabse busy mahina: Dec 2026 (45 msgs)",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Sabse busy mahina: Dec 2026 (45 msgs)",
                      bm.build_stats_export_text(self.bot))
        # A fresh bot shows the dash on both.
        self.bot["monthly_msgs"] = {"month": "2026-12", "count": 0}
        self.bot["prev_month_msgs"] = 0
        self.assertIn("Sabse busy mahina: —",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("Sabse busy mahina: —",
                      bm.build_stats_export_text(self.bot))

    def test_best_day_still_exists_not_rebuilt(self):
        # The briefed "Sabse zyada messages wala din" already
        # exists since v1.1.22 — pinned so a later cycle does not
        # rebuild it; the busiest month above is a different stat.
        self.bot["msg_history"] = {"2026-12-08": 3,
                                   "2026-12-09": 7}
        self.assertEqual(bm.best_msg_day(self.bot),
                         ("2026-12-09", 7))
        self.assertEqual(bm.best_msg_day_text(self.bot),
                         "7 msgs (09 Dec)")

    # -- (c) Schedule end date -------------------------------------
    def test_schedule_end_due(self):
        # Tue 2026-12-09 09:30 IST.
        now_ist = datetime(2026, 12, 9, 9, 30)
        self.assertTrue(bm.schedule_end_due({}, now_ist))
        self.assertTrue(bm.schedule_end_due(
            {"end_date": "2026-12-09"}, now_ist))
        self.assertTrue(bm.schedule_end_due(
            {"end_date": "2026-12-20"}, now_ist))
        self.assertFalse(bm.schedule_end_due(
            {"end_date": "2026-12-08"}, now_ist))
        # A damaged end date never blocks — behaves as unset.
        self.assertTrue(bm.schedule_end_due(
            {"end_date": "garbage"}, now_ist))
        self.assertEqual(bm.schedule_end_date(
            {"end_date": "2026-12-20"}), "2026-12-20")
        self.assertIsNone(bm.schedule_end_date(
            {"end_date": "2026-02-30"}))
        self.assertEqual(bm.schedule_end_date_text(
            {"end_date": "2026-12-20"}), "20 Dec 2026")
        self.assertEqual(bm.schedule_end_date_text({}), "")

    def test_set_bot_schedule_end_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        ok, info = bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-20")
        self.assertTrue(ok, info)
        self.assertEqual(self.bot["schedules"][0]["end_date"],
                         "2026-12-20")
        self.assertIn("20 Dec 2026", info)
        # Only the end date changed — time/text untouched.
        self.assertEqual(self.bot["schedules"][0]["time"], "09:30")
        self.assertEqual(self.bot["schedules"][0]["text"], "Hi!")
        # Clear it again.
        ok, info = bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "clear")
        self.assertTrue(ok)
        self.assertIsNone(self.bot["schedules"][0]["end_date"])
        # Invalid date is rejected and the value is untouched.
        ok, info = bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "kal")
        self.assertFalse(ok)
        self.assertIn("YYYY-MM-DD", info)
        self.assertIsNone(self.bot["schedules"][0]["end_date"])
        ok, _ = bm.set_bot_schedule_end_date(
            self.store, self.bot, 9, "2026-12-20")
        self.assertFalse(ok)

    def test_due_schedules_skips_past_end(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-08")
        # Wed 2026-12-09 09:30 IST = 04:00 UTC — the time matches,
        # but the schedule ended yesterday.
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        self.assertEqual(bm.due_schedules(self.store, when), [])
        # End date today → due again.
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-09")
        due = bm.due_schedules(self.store, when)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0][1]["text"], "Hi!")

    def test_next_schedule_run_never_after_end(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-10")
        sched = self.bot["schedules"][0]
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 4, 0,
                                tzinfo=timezone.utc))
        self.assertIsNotNone(nxt)
        self.assertEqual((nxt.day, nxt.hour, nxt.minute),
                         (10, 9, 30))
        # End date today, but 09:30 IST already passed at exactly
        # 09:30 IST — the next day is past the end date, so no
        # next run at all.
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-09")
        nxt = bm.next_schedule_run(
            sched, now=datetime(2026, 12, 9, 4, 0,
                                tzinfo=timezone.utc))
        self.assertIsNone(nxt)
        self.assertIn("Agli baar: —",
                      bm.schedule_next_run_text(sched, now=datetime(
                          2026, 12, 9, 4, 0, tzinfo=timezone.utc)))

    def test_schedule_line_shows_end_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        sched = self.bot["schedules"][0]
        self.assertNotIn("Aakhiri tareekh:",
                         bm.schedule_line_text(sched))
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-20")
        # The full label keeps it apart from the "Aakhri:" last
        # sent line (v1.1.38) on the same schedule line.
        self.assertIn("Aakhiri tareekh: 20 Dec 2026",
                      bm.schedule_line_text(sched))
        self.assertIn("Aakhri: kabhi nahi",
                      bm.schedule_line_text(sched))
        # Settings export lists the end date too (brief's
        # "[Aakhiri: …]" suffix).
        self.assertIn("[Aakhiri: 20 Dec 2026]",
                      bm.build_settings_export_text(self.bot))

    def test_duplicate_copies_end_date(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-20")
        ok, _ = bm.duplicate_bot_schedule(self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(
            self.bot["schedules"][1]["end_date"], "2026-12-20")
        # ...but last_sent_at / sent_count still start fresh.
        self.assertIsNone(self.bot["schedules"][1]["last_sent_at"])
        self.assertEqual(self.bot["schedules"][1]["sent_count"], 0)

    def test_end_date_backfill_damaged(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        sched = self.bot["schedules"][0]
        self.assertIsNone(sched["end_date"])
        sched["end_date"] = "garbage"
        bm._normalize_bot_fields(self.bot)
        self.assertIsNone(sched["end_date"])
        sched["end_date"] = "2026-12-20"
        bm._normalize_bot_fields(self.bot)
        self.assertEqual(sched["end_date"], "2026-12-20")

    def test_end_date_export_import_roundtrip(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-20")
        raw = bm.export_data_bytes(self.store)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["schedules"][0]["end_date"],
                         "2026-12-20")

    # -- (d) Clear all tracked groups (substitute for schedules) --
    def test_clear_bot_groups(self):
        bm.record_bot_group(self.bot, -100)
        bm.record_bot_group(self.bot, -200)
        other = _make_bot(self.store, owner=111)
        other["name"] = "Dusra Bot"
        bm.record_bot_group(other, -300)
        self.store.set_bot(other)
        n = bm.clear_bot_groups(self.store, self.bot)
        self.assertEqual(n, 2)
        self.assertEqual(self.bot["groups"], [])
        # The other bot is untouched.
        self.assertEqual(bm.bot_group_ids(other), [-300])

    def test_clear_bot_groups_empty(self):
        self.assertEqual(bm.clear_bot_groups(self.store, self.bot), 0)
        self.assertEqual(self.bot["groups"], [])

    def test_groups_kb_shows_clear_only_when_groups(self):
        self.assertEqual(_kb_callbacks(bm.bot_groups_kb(self.bot)),
                         ["back"])
        bm.record_bot_group(self.bot, -100)
        self.assertIn(f"grpclear:{self.bot['id']}",
                      _kb_callbacks(bm.bot_groups_kb(self.bot)))

    def test_clear_all_schedules_still_exists_not_rebuilt(self):
        # The briefed "Saare schedules saaf karo" already exists
        # since v1.1.29 — pinned so a later cycle does not rebuild
        # it; clearing groups above is the substitute.
        bm.add_bot_schedule(self.store, self.bot, "09:30", "Hi!")
        bm.add_bot_schedule(self.store, self.bot, "10:30", "Bye!")
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedclear:{self.bot['id']}", cbs)
        n = bm.clear_all_bot_schedules(self.store, self.bot)
        self.assertEqual(n, 2)
        self.assertEqual(self.bot["schedules"], [])


class TestV1140Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.40 flows: the end-date button + text flow (set / clear /
    invalid), the 60s loop skipping a past-ended schedule, the
    groups clear-all confirm flow, and the welcome preview to the
    owner (sent / empty welcome / bot OFF / blocked / non-owner)."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        bm.record_bot_group(self.bot, -100)
        bm.add_bot_schedule(self.store, self.bot,
                            "09:30", "Good morning!")
        self.store.set_bot(self.bot)
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    # -- (c) end-date button + text flow ---------------------------
    async def test_schedend_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedend:{self.bot['id']}:0")
            self.assertEqual(h.sess()["mode"], "sched_end")
            self.assertIn("aakhiri tareekh",
                          q.message.edited[-1][0].lower())
            msg = await h.text("2026-12-20")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["end_date"], "2026-12-20")
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertTrue(any("Aakhiri tareekh set" in t
                                for t, _ in msg.replied))
            # The list button now shows the set date.
            labels = [b.text for _, kb in msg.replied
                      for row in kb.inline_keyboard for b in row]
            self.assertTrue(any("20 Dec 2026" in l for l in labels))
            # Clear it again with "clear".
            await h.callback(f"schedend:{self.bot['id']}:0")
            msg = await h.text("clear")
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["end_date"])
            self.assertTrue(any("hata di" in t
                                for t, _ in msg.replied))

    async def test_schedend_invalid_stays_in_mode(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            await h.callback(f"schedend:{self.bot['id']}:0")
            msg = await h.text("kal se")
            self.assertEqual(h.sess()["mode"], "sched_end")
            self.assertTrue(any("Tareekh galat hai" in t
                                for t, _ in msg.replied))
            self.assertIsNone(
                self.store.get_bot(self.bot["id"])
                ["schedules"][0]["end_date"])

    # -- (c) 60s loop skips a past-ended schedule -------------------
    async def test_tick_skips_past_end_schedule(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-08")
        when = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 0)
        self.assertEqual(sent_to, [])
        # End date today → the same tick sends.
        bm.set_bot_schedule_end_date(
            self.store, self.bot, 0, "2026-12-09")
        n = await bm.run_schedule_tick(self.store, when)
        self.assertEqual(n, 1)
        self.assertEqual(len(sent_to), 3)

    # -- (d) groups clear-all confirm flow -------------------------
    async def test_grpclear_flow_confirms_and_clears(self):
        bm.record_bot_group(self.bot, -200)
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botgroups", bot_id=self.bot["id"])
            q = await h.callback(f"grpclear:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Saare groups saaf kar dun?", text)
            self.assertIn("2 groups hain", text)
            self.assertIn(f"grpclear_yes:{self.bot['id']}",
                          _kb_callbacks(q.message.edited[-1][1]))
            q2 = await h.callback(f"grpclear_yes:{self.bot['id']}")
            self.assertIn("2 groups saaf kar diye 🙂",
                          q2.message.edited[-1][0])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["groups"], [])
            # Back on the groups screen — the clear button is
            # gone now that the list is empty.
            self.assertNotIn(
                f"grpclear:{self.bot['id']}",
                _kb_callbacks(q2.message.edited[-1][1]))

    async def test_grpclear_empty_is_polite(self):
        self.bot["groups"] = []
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botgroups", bot_id=self.bot["id"])
            q2 = await h.callback(f"grpclear_yes:{self.bot['id']}")
            self.assertIn("Pehle se koi group nahi hai 🙂",
                          q2.message.edited[-1][0])

    # -- (e) welcome preview ---------------------------------------
    async def test_welprev_sends_welcome_to_owner(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"welprev:{self.bot['id']}")
            self.assertIn("Welcome preview bhej diya",
                          q.message.edited[-1][0])
            self.assertEqual(sent_to,
                             [(self.OWNER,
                               self.bot["welcome"])])
            # The button lives on the manage screen.
            self.assertIn(f"welprev:{self.bot['id']}",
                          _kb_callbacks(bm.manage_kb(self.bot)))

    async def test_welprev_empty_welcome_is_polite(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        self.bot["welcome"] = "   "
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"welprev:{self.bot['id']}")
            self.assertIn("Welcome text khaali hai",
                          q.message.edited[-1][0])
            self.assertEqual(sent_to, [])

    async def test_welprev_bot_off_is_polite(self):
        # No child client running — nothing is sent.
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"welprev:{self.bot['id']}")
            self.assertIn("pehle bot On karo",
                          q.message.edited[-1][0])

    async def test_welprev_blocked_owner_is_polite(self):
        class _FakeBlockedChild:
            async def send_message(self, uid, text, **_kw):
                raise Exception("Forbidden: bot was blocked "
                                "by the user")

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeBlockedChild()
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"welprev:{self.bot['id']}")
            self.assertIn("blocked hai",
                          q.message.edited[-1][0])

    async def test_welprev_other_user_cannot(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"welprev:{self.bot['id']}")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(sent_to, [])


class TestV1141(unittest.TestCase):
    """v1.1.41: GK Bot template (33rd), Stats sabse shaant hour,
    per-bot single group remove, daily report to the owner
    ("Rozana report"), Owner Panel "Saare groups" overview.

    NOTE on the brief — the briefed "daily report" asked for the
    send at exactly 21:00 IST with a retry on the next loop tick
    after a failed send. A strict HH:MM == "21:00" due-check can
    never retry (the next tick is 21:01), so due_daily_reports
    fires at 21:00 IST *or later* the same day — the first tick
    at/after 21:00 sends it, a failed send retries on the next
    tick, and the guard (stamped only on success) still caps it
    at one report a day. A bot that comes ON after 21:00 still
    gets that day's report instead of waiting a whole day."""

    # Wed 2026-12-09 21:00 IST = 15:30 UTC (cycle 37 run time).
    NOW_UTC = datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    def _bot_with_hours(self, hours):
        counts = [0] * 24
        for h, n in hours.items():
            counts[h] = n
        self.bot["hour_counts"] = counts
        return self.bot

    # -- (a) GK Bot template (33rd) --------------------------------
    def test_gk_template_is_33rd(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        # GK is still the 33rd template — but no longer the last:
        # v1.1.42 added Festival as the 34th, v1.1.43 Pet as the
        # 35th, v1.1.44 Nature as the 36th.
        self.assertEqual(list(bm.TEMPLATES)[32], "gk")
        self.assertEqual(list(bm.TEMPLATES)[-3], "festival")
        tpl = bm.TEMPLATES["gk"]
        self.assertEqual(tpl["label"], "🧠 GK Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"gk", "general knowledge", "sawal", "jawab"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/gk", "/about"})
        # First line = the /gk command text AND the question the
        # welcome mentions (Bharat ki rajdhani — New Delhi).
        self.assertEqual(
            tpl["patch"]["commands"]["/gk"]["text"],
            bm.GK_LINES[0])
        self.assertIn("rajdhani", tpl["patch"]["welcome"])
        self.assertIn("New Delhi", tpl["patch"]["welcome"])
        self.assertIn("New Delhi", bm.GK_LINES[0])
        self.assertEqual(len(bm.GK_LINES), 5)
        self.assertEqual(tpl["patch"]["gk_lines"], bm.GK_LINES)

    def test_gk_template_in_picker(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:gk", cbs)
        self.assertEqual(len([c for c in cbs
                              if c.startswith("tpl:")]), 36)

    def test_apply_gk_template(self):
        self.assertTrue(bm.apply_template(self.bot, "gk"))
        self.assertIn("gk", self.bot["welcome"].lower())
        self.assertIn("New Delhi",
                      self.bot["commands"]["/gk"]["text"])
        self.assertEqual(
            self.bot["keywords"]["sawal"],
            "🧠 Sawal chahiye? /gk likho — aaj ka GK sawal milega!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["gk_lines"], bm.GK_LINES)
        # Re-templating replaces the commands and clears the list
        # (no /gk on the English Bot).
        bm.apply_template(self.bot, "english")
        self.assertNotIn("/gk", self.bot["commands"])
        self.assertEqual(self.bot["gk_lines"], [])

    def test_gk_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "gk")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/gk", 999)
        self.assertEqual(r["text"], bm.GK_LINES[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/gk", 999)
        self.assertEqual(r["text"], bm.GK_LINES[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/gk", 999)
        self.assertEqual(r["text"], bm.GK_LINES[0])
        # No GK list → the fixed /gk command text answers.
        self.bot["gk_lines"] = []
        r = bm.route_child_message(self.bot, "/gk", 999)
        self.assertIn("New Delhi", r["text"])

    def test_gk_lines_sanitize_backfill(self):
        old = dict(self.bot)
        old["gk_lines"] = "not a list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["gk_lines"], [])
        old["gk_lines"] = ["  ", "ok", 7, None, "fine  "]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["gk_lines"], ["ok", "fine  "])

    def test_fact_template_still_exists_not_rebuilt(self):
        # The briefed GK Bot is NOT a rebuild of the Fact Bot
        # (v1.1.22): Fact Bot gives facts (/fact + facts list),
        # GK Bot asks a question and gives its answer (/gk +
        # gk_lines). This pins the Fact template so a later cycle
        # does not confuse the two.
        tpl = bm.TEMPLATES["fact"]
        self.assertEqual(tpl["label"], "🧠 Fact Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertIn("/fact", tpl["patch"]["commands"])
        self.assertNotEqual("fact", "gk")

    # -- (b) Stats sabse shaant hour -------------------------------
    def test_quietest_hour_lowest_above_zero(self):
        self._bot_with_hours({3: 2, 7: 5, 22: 9})
        self.assertEqual(bm.quietest_hour(self.bot), (3, 2))
        self.assertEqual(bm.quietest_hour_text(self.bot),
                         "03:00–03:59 (2 msgs)")

    def test_quietest_hour_tie_goes_earliest(self):
        # Two hours share the lowest count — the earlier wins.
        self._bot_with_hours({5: 4, 9: 4, 13: 7})
        self.assertEqual(bm.quietest_hour(self.bot), (5, 4))
        self.assertEqual(bm.quietest_hour_text(self.bot),
                         "05:00–05:59 (4 msgs)")

    def test_quietest_hour_single_nonzero(self):
        self._bot_with_hours({13: 1})
        self.assertEqual(bm.quietest_hour(self.bot), (13, 1))

    def test_quietest_hour_all_zero_is_dash(self):
        self.assertIsNone(bm.quietest_hour(self.bot))
        self.assertEqual(bm.quietest_hour_text(self.bot), "—")
        self._bot_with_hours({})
        self.assertIsNone(bm.quietest_hour(self.bot))
        self.assertEqual(bm.quietest_hour_text(self.bot), "—")
        # Damaged hour_counts reads as no message counted.
        self.bot["hour_counts"] = "not a list"
        self.assertIsNone(bm.quietest_hour(self.bot))
        # Zero buckets are never the answer — an hour with no
        # message at all is empty, not quiet.
        self._bot_with_hours({0: 0, 23: 3})
        self.assertEqual(bm.quietest_hour(self.bot), (23, 3))

    def test_quietest_hour_pinned_apart_from_busiest(self):
        self._bot_with_hours({3: 2, 7: 5, 22: 9})
        # Same hour_counts, opposite ends: busiest is 22 (9),
        # quietest is 3 (2) — the two lines can never agree.
        self.assertEqual(bm.busiest_hour(self.bot), 22)
        self.assertEqual(bm.peak_hour(self.bot), (22, 9))
        self.assertEqual(bm.quietest_hour(self.bot), (3, 2))
        text = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Sabse active hour: 22:00–22:59", text)
        self.assertIn("Sabse shaant hour: 03:00–03:59 (2 msgs)",
                      text)
        self.assertIn("Peak hour: 22:00–23:00 (9 msgs)", text)

    def test_quietest_hour_in_stats_export(self):
        self._bot_with_hours({3: 2, 7: 5})
        text = bm.build_stats_export_text(self.bot)
        self.assertIn("Sabse active hour: 07:00–07:59", text)
        self.assertIn("Sabse shaant hour: 03:00–03:59 (2 msgs)",
                      text)
        # Fresh bot: the export still shows the line, with "—".
        fresh = _make_bot(self.store, owner=222)
        fresh["hour_counts"] = [0] * 24
        self.assertIn("Sabse shaant hour: —",
                      bm.build_stats_export_text(fresh))
        self.assertIn("Sabse shaant hour: —",
                      bm.bot_detail_stats_text(fresh))

    # -- (c) per-bot single group remove ---------------------------
    def test_remove_bot_group_only_that_one(self):
        other = _make_bot(self.store, owner=222)
        bm.record_bot_group(other, -500)
        self.store.set_bot(other)
        for gid in (-100, -200, -300):
            bm.record_bot_group(self.bot, gid)
        self.store.set_bot(self.bot)
        self.assertTrue(bm.remove_bot_group(
            self.store, self.bot, -200))
        got = self.store.get_bot(self.bot["id"])
        self.assertEqual(got["groups"], [-100, -300])
        # The other bot is untouched.
        self.assertEqual(
            self.store.get_bot(other["id"])["groups"], [-500])

    def test_remove_bot_group_missing_is_false(self):
        bm.record_bot_group(self.bot, -100)
        self.store.set_bot(self.bot)
        self.assertFalse(bm.remove_bot_group(
            self.store, self.bot, -999))
        self.assertFalse(bm.remove_bot_group(
            self.store, self.bot, "not-an-id"))
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["groups"], [-100])

    def test_bot_groups_kb_has_hatao_per_group(self):
        bm.record_bot_group(self.bot, -100)
        bm.record_bot_group(self.bot, -200)
        cbs = _kb_callbacks(bm.bot_groups_kb(self.bot))
        self.assertIn(f"grpclear:{self.bot['id']}", cbs)
        self.assertIn(f"grpdel:{self.bot['id']}:-100", cbs)
        self.assertIn(f"grpdel:{self.bot['id']}:-200", cbs)
        labels = [b.text for row in
                  bm.bot_groups_kb(self.bot).inline_keyboard
                  for b in row]
        self.assertTrue(any("-100 hatao" in l for l in labels))
        # Empty groups list → no Hatao button at all (and no
        # clear-all either) — the screen stays as it is.
        self.bot["groups"] = []
        cbs = _kb_callbacks(bm.bot_groups_kb(self.bot))
        self.assertEqual(
            [c for c in cbs if c.startswith("grpdel:")], [])
        self.assertNotIn(f"grpclear:{self.bot['id']}", cbs)

    def test_delgrp_confirm_screen(self):
        bm.record_bot_group(self.bot, -100)
        nav = bm.NavStack()
        nav.push("delgrp_confirm", bot_id=self.bot["id"],
                 group_id=-100)
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("Group `-100` hata dun?", text)
        self.assertIn(f"grpdel_yes:{self.bot['id']}:-100",
                      _kb_callbacks(kb))
        self.assertIn("back", _kb_callbacks(kb))
        # A group that is not on the list says so politely.
        nav2 = bm.NavStack()
        nav2.push("delgrp_confirm", bot_id=self.bot["id"],
                  group_id=-999)
        text2, _ = bm.screen_for(self.store, nav2, 111)
        self.assertIn("list me nahi hai", text2)

    # -- (d) daily report to the owner -----------------------------
    def test_daily_report_default_off_and_backfill(self):
        self.assertFalse(bm.is_daily_report(self.bot))
        self.assertIsNone(self.bot.get("daily_report_last_sent"))
        old = dict(self.bot)
        old["daily_report"] = "yes"
        old["daily_report_last_sent"] = "garbage"
        bm._normalize_bot_fields(old)
        self.assertFalse(old["daily_report"])
        self.assertIsNone(old["daily_report_last_sent"])
        old["daily_report"] = True
        old["daily_report_last_sent"] = "2026-12-09"
        bm._normalize_bot_fields(old)
        self.assertTrue(old["daily_report"])
        self.assertEqual(old["daily_report_last_sent"], "2026-12-09")

    def test_daily_report_toggle(self):
        bm.set_daily_report(self.store, self.bot, True)
        self.assertTrue(bm.is_daily_report(
            self.store.get_bot(self.bot["id"])))
        bm.set_daily_report(self.store, self.bot, False)
        self.assertFalse(bm.is_daily_report(
            self.store.get_bot(self.bot["id"])))
        # The toggle lives on the manage screen.
        self.assertIn(f"dailyrep:{self.bot['id']}",
                      _kb_callbacks(bm.manage_kb(self.bot)))

    def test_daily_report_text(self):
        self.bot["daily_msgs"] = {"date": "2026-12-09", "count": 7}
        self.bot["daily_new_users"] = {"date": "2026-12-09",
                                       "count": 2}
        self.bot["cmd_counts"] = {"/gk": 3}
        text = bm.daily_report_text(self.bot, now=self.NOW_UTC)
        self.assertEqual(
            text,
            "📬 Aaj ki report — Test Bot\n"
            "Aaj messages: 7\n"
            "Naye users: 2\n"
            "Top command: /gk (3)")
        # No command counted yet → "—".
        self.bot["cmd_counts"] = {}
        self.assertIn("Top command: —",
                      bm.daily_report_text(self.bot, now=self.NOW_UTC))
        # Yesterday's counts read as today's zero.
        self.bot["daily_msgs"] = {"date": "2026-12-08", "count": 9}
        self.assertIn("Aaj messages: 0",
                      bm.daily_report_text(self.bot, now=self.NOW_UTC))

    def test_due_daily_reports(self):
        bm.set_daily_report(self.store, self.bot, True)
        # Before 21:00 IST — not due yet.
        before = datetime(2026, 12, 9, 15, 29, tzinfo=timezone.utc)
        self.assertEqual(bm.due_daily_reports(self.store, before), [])
        # 21:00 IST exactly — due.
        self.assertEqual(
            [b["id"] for b in
             bm.due_daily_reports(self.store, self.NOW_UTC)],
            [self.bot["id"]])
        # After 21:00 the same day — still due (retry window).
        later = datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc)
        self.assertEqual(
            [b["id"] for b in
             bm.due_daily_reports(self.store, later)],
            [self.bot["id"]])
        # Already sent today — not due again.
        self.bot["daily_report_last_sent"] = "2026-12-09"
        self.assertEqual(
            bm.due_daily_reports(self.store, self.NOW_UTC), [])
        # Toggle OFF — never due.
        self.bot["daily_report_last_sent"] = None
        bm.set_daily_report(self.store, self.bot, False)
        self.assertEqual(
            bm.due_daily_reports(self.store, self.NOW_UTC), [])
        # Bot OFF — never due.
        bm.set_daily_report(self.store, self.bot, True)
        self.bot["on"] = False
        self.assertEqual(
            bm.due_daily_reports(self.store, self.NOW_UTC), [])

    def test_daily_report_export_import_roundtrip(self):
        bm.set_daily_report(self.store, self.bot, True)
        self.bot["daily_report_last_sent"] = "2026-12-09"
        self.store.set_bot(self.bot)
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertTrue(got["daily_report"])
        self.assertEqual(got["daily_report_last_sent"], "2026-12-09")
        # And the full /export round-trips it too.
        raw2 = bm.export_data_bytes(self.store)
        store3, _ = _make_store()
        ok, info = bm.import_data_bytes(store3, raw2)
        self.assertTrue(ok, info)
        got3 = store3.get_bot(self.bot["id"])
        self.assertTrue(got3["daily_report"])

    # -- (e) Owner Panel "Saare groups" ----------------------------
    def test_all_groups_text_sorted_and_capped(self):
        for name, owner, groups in (
                ("Zulu", 401, [-100]),
                ("Alpha", 402, [-300, -100]),
                ("Mango", 403, [-200])):
            b = _make_bot(self.store, owner=owner)
            # _make_bot names every bot "Test Bot" — rename so
            # the sort order is visible.
            b["name"] = name
            for gid in groups:
                bm.record_bot_group(b, gid)
            self.store.set_bot(b)
        text = bm.all_groups_text(self.store)
        self.assertIn("Total groups: 4", text)
        # Sorted by bot name, then group id (Alpha -300 before
        # Alpha -100, Alpha before Mango before Zulu).
        self.assertLess(text.index("Alpha — `-300`"),
                        text.index("Alpha — `-100`"))
        self.assertLess(text.index("Alpha — `-100`"),
                        text.index("Mango — `-200`"))
        self.assertLess(text.index("Mango — `-200`"),
                        text.index("Zulu — `-100`"))
        self.assertNotIn("…aur", text)

    def test_all_groups_text_cap_30(self):
        for i in range(11):
            b, _ = self.store.create_bot(500 + i, f"T{i}",
                                         f"Cap{i}", f"cap{i}")
            for gid in (-100, -200, -300):
                bm.record_bot_group(b, gid)
            self.store.set_bot(b)
        text = bm.all_groups_text(self.store)
        self.assertIn("Total groups: 33", text)
        self.assertIn("…aur 3 groups", text)
        rows = [ln for ln in text.split("\n") if ln.startswith("• ")]
        self.assertEqual(len(rows), 30)

    def test_all_groups_text_empty(self):
        self.assertIn("Total groups: 0", bm.all_groups_text(self.store))
        self.assertIn("Abhi koi group nahi hai 🙂",
                      bm.all_groups_text(self.store))

    def test_panel_kb_has_groups_button(self):
        cbs = _kb_callbacks(bm.panel_kb(self.store))
        self.assertIn("panel_groups", cbs)

    def test_panel_groups_screen(self):
        bm.record_bot_group(self.bot, -100)
        self.store.set_bot(self.bot)
        nav = bm.NavStack()
        nav.push("panel_groups")
        text, kb = bm.screen_for(self.store, nav, 7966027018)
        self.assertIn("Saare groups", text)
        self.assertIn("Test Bot — `-100`", text)
        self.assertEqual(_kb_callbacks(kb), ["back"])


class TestV1141Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.41 flows: the per-group Hatao confirm flow, the daily
    report toggle, the 60s-loop daily report tick (send once,
    skip before 21:00 / OFF bot / no client, failed send retries),
    and the Owner Panel "Saare groups" flow."""

    OWNER = 7966027018

    # Wed 2026-12-09 21:00 IST = 15:30 UTC.
    NOW_UTC = datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_group(self.bot, -100)
        bm.record_bot_group(self.bot, -200)
        self.store.set_bot(self.bot)
        self._old_clients = dict(bm.CHILD_CLIENTS)
        bm.CHILD_CLIENTS.clear()

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()
        bm.CHILD_CLIENTS.update(self._old_clients)

    # -- (c) per-group Hatao confirm flow --------------------------
    async def test_grpdel_flow_confirms_and_removes(self):
        other = _make_bot(self.store, owner=222)
        bm.record_bot_group(other, -500)
        self.store.set_bot(other)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botgroups", bot_id=self.bot["id"])
            q = await h.callback(f"grpdel:{self.bot['id']}:-200")
            text = q.message.edited[-1][0]
            self.assertIn("Group `-200` hata dun?", text)
            self.assertIn(f"grpdel_yes:{self.bot['id']}:-200",
                          _kb_callbacks(q.message.edited[-1][1]))
            # Still on the list until confirmed.
            self.assertIn(-200, self.store.get_bot(
                self.bot["id"])["groups"])
            q2 = await h.callback(
                f"grpdel_yes:{self.bot['id']}:-200")
            self.assertIn("Group hata diya 🙂",
                          q2.message.edited[-1][0])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got["groups"], [-100])
            # The other bot is untouched.
            self.assertEqual(
                self.store.get_bot(other["id"])["groups"], [-500])
            # Back on the groups screen — the -200 Hatao button
            # is gone, the -100 one is still there.
            cbs = _kb_callbacks(q2.message.edited[-1][1])
            self.assertNotIn(f"grpdel:{self.bot['id']}:-200", cbs)
            self.assertIn(f"grpdel:{self.bot['id']}:-100", cbs)

    async def test_grpdel_missing_group_is_polite(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botgroups", bot_id=self.bot["id"])
            q = await h.callback(
                f"grpdel_yes:{self.bot['id']}:-999")
            self.assertIn("Group list me nahi hai 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(self.store.get_bot(
                self.bot["id"])["groups"], [-100, -200])

    async def test_grpdel_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            h.sess()["nav"].push("botgroups", bot_id=self.bot["id"])
            q = await h.callback(f"grpdel:{self.bot['id']}:-200")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(self.store.get_bot(
                self.bot["id"])["groups"], [-100, -200])

    # -- (d) daily report toggle flow ------------------------------
    async def test_dailyrep_toggle_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"dailyrep:{self.bot['id']}")
            self.assertTrue(bm.is_daily_report(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("📬 Rozana report: ON ✅", labels)
            q = await h.callback(f"dailyrep:{self.bot['id']}")
            self.assertFalse(bm.is_daily_report(
                self.store.get_bot(self.bot["id"])))
            labels = [b.text for row in
                      q.message.edited[-1][1].inline_keyboard
                      for b in row]
            self.assertIn("📬 Rozana report: OFF", labels)

    async def test_dailyrep_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"dailyrep:{self.bot['id']}")
            self.assertFalse(bm.is_daily_report(
                self.store.get_bot(self.bot["id"])))

    # -- (d) daily report 60s-loop tick ----------------------------
    def _report_bot(self):
        bm.set_daily_report(self.store, self.bot, True)
        self.bot["daily_msgs"] = {"date": "2026-12-09", "count": 7}
        self.bot["daily_new_users"] = {"date": "2026-12-09",
                                       "count": 2}
        self.bot["cmd_counts"] = {"/gk": 3}
        self.store.set_bot(self.bot)

    async def test_daily_report_tick_sends_once(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        self._report_bot()
        n = await bm.run_daily_report_tick(self.store, self.NOW_UTC)
        self.assertEqual(n, 1)
        self.assertEqual(len(sent_to), 1)
        uid, text = sent_to[0]
        self.assertEqual(uid, self.OWNER)
        self.assertIn("📬 Aaj ki report — Test Bot", text)
        self.assertIn("Aaj messages: 7", text)
        self.assertIn("Naye users: 2", text)
        self.assertIn("Top command: /gk (3)", text)
        # The guard is stamped — a second tick the same day
        # sends nothing.
        self.assertEqual(self.store.get_bot(
            self.bot["id"])["daily_report_last_sent"], "2026-12-09")
        n2 = await bm.run_daily_report_tick(self.store, self.NOW_UTC)
        self.assertEqual(n2, 0)
        self.assertEqual(len(sent_to), 1)

    async def test_daily_report_tick_skips_before_2100(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        self._report_bot()
        before = datetime(2026, 12, 9, 15, 29, tzinfo=timezone.utc)
        n = await bm.run_daily_report_tick(self.store, before)
        self.assertEqual(n, 0)
        self.assertEqual(sent_to, [])
        self.assertIsNone(self.store.get_bot(
            self.bot["id"]).get("daily_report_last_sent"))

    async def test_daily_report_tick_skips_off_bot_and_no_client(self):
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        self._report_bot()
        # Bot OFF → skipped, unstamped.
        self.bot["on"] = False
        self.store.set_bot(self.bot)
        n = await bm.run_daily_report_tick(self.store, self.NOW_UTC)
        self.assertEqual(n, 0)
        self.assertEqual(sent_to, [])
        # Bot ON but no client running → skipped, unstamped, so
        # the next tick (when the client is back) still sends.
        self.bot["on"] = True
        self.store.set_bot(self.bot)
        del bm.CHILD_CLIENTS[self.bot["id"]]
        n = await bm.run_daily_report_tick(self.store, self.NOW_UTC)
        self.assertEqual(n, 0)
        self.assertIsNone(self.store.get_bot(
            self.bot["id"]).get("daily_report_last_sent"))

    async def test_daily_report_tick_failed_send_retries(self):
        class _FakeFailingChild:
            async def send_message(self, uid, text, **_kw):
                raise Exception("Forbidden: bot was blocked "
                                "by the user")

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeFailingChild()
        self._report_bot()
        n = await bm.run_daily_report_tick(self.store, self.NOW_UTC)
        self.assertEqual(n, 0)
        # Failed send leaves the guard unstamped — the next tick
        # retries the same day (never crashes the loop).
        self.assertIsNone(self.store.get_bot(
            self.bot["id"]).get("daily_report_last_sent"))

        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        n = await bm.run_daily_report_tick(self.store, self.NOW_UTC)
        self.assertEqual(n, 1)
        self.assertEqual(len(sent_to), 1)

    # -- (e) Owner Panel "Saare groups" flow -----------------------
    async def test_panel_groups_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_groups", cbs)
            q2 = await h.callback("panel_groups")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Saare groups", text2)
            self.assertIn("Test Bot — `-100`", text2)
            self.assertIn("Test Bot — `-200`", text2)


class TestV1142(unittest.TestCase):
    """v1.1.42: Festival Bot template (34th), Stats \"Is saal\" +
    \"Is mahine naye users\", Owner Panel \"Saare users\" overview,
    per-bot user search. Plus a pin of the briefed child-bot
    /stats — it ALREADY existed (owner-only /stats in the child
    router, /stats in RESERVED_COMMANDS), so it was NOT rebuilt;
    substitute (1) \"Is mahine naye users\" replaces it instead.

    NOTE on the (b) brief: the brief described monthly_msgs as a
    YYYY-MM-keyed dict, but the stored shape is a single
    {"month": "YYYY-MM", "count": N} (this month, v1.1.24) plus
    prev_month_msgs (last month) — so \"Is saal\" sums those two
    stored months when they fall in the current IST year (the
    same trust-the-stored-month rule as busiest_msg_month)."""

    # Wed 2026-12-09 21:00 IST = 15:30 UTC; Mon 2027-01-05 21:00
    # IST = 15:30 UTC.
    NOW_UTC = datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc)
    JAN_UTC = datetime(2027, 1, 5, 15, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Festival Bot template (34th) --------------------------
    def test_festival_template_is_34th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-3], "festival")
        tpl = bm.TEMPLATES["festival"]
        self.assertEqual(tpl["label"], "🎉 Festival Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"tyohar", "festival", "diwali", "eid",
                          "holi", "christmas", "rakhi"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/wish", "/about"})
        # First wish = the /wish command text AND the wish the
        # welcome mentions (Diwali — roshni).
        self.assertEqual(
            tpl["patch"]["commands"]["/wish"]["text"],
            bm.FESTIVAL_WISHES[0])
        self.assertIn("Diwali", tpl["patch"]["welcome"])
        self.assertIn("roshni", tpl["patch"]["welcome"])
        self.assertEqual(len(bm.FESTIVAL_WISHES), 5)
        self.assertEqual(tpl["patch"]["festival_wishes"],
                         bm.FESTIVAL_WISHES)

    def test_festival_template_in_picker(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:festival", cbs)
        self.assertEqual(len([c for c in cbs
                              if c.startswith("tpl:")]), 36)

    def test_apply_festival_template(self):
        self.assertTrue(bm.apply_template(self.bot, "festival"))
        self.assertIn("festival", self.bot["welcome"].lower())
        self.assertIn("Diwali",
                      self.bot["commands"]["/wish"]["text"])
        self.assertEqual(
            self.bot["keywords"]["diwali"],
            "🪔 Diwali ki shubhkamnayein! /wish likho — aur "
            "shubhkamnayein milegi!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["festival_wishes"],
                         bm.FESTIVAL_WISHES)
        # Re-templating replaces the commands and clears the list
        # (no /wish on the GK Bot).
        bm.apply_template(self.bot, "gk")
        self.assertNotIn("/wish", self.bot["commands"])
        self.assertEqual(self.bot["festival_wishes"], [])

    def test_wish_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "festival")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/wish", 999)
        self.assertEqual(r["text"], bm.FESTIVAL_WISHES[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/wish", 999)
        self.assertEqual(r["text"], bm.FESTIVAL_WISHES[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/wish", 999)
        self.assertEqual(r["text"], bm.FESTIVAL_WISHES[0])
        # No wish list → the fixed /wish command text answers.
        self.bot["festival_wishes"] = []
        r = bm.route_child_message(self.bot, "/wish", 999)
        self.assertIn("Diwali", r["text"])

    def test_festival_wishes_sanitize_backfill(self):
        old = dict(self.bot)
        old["festival_wishes"] = "not a list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["festival_wishes"], [])
        old["festival_wishes"] = ["  ", "ok", 7, None, "fine  "]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["festival_wishes"], ["ok", "fine  "])

    def test_birthday_template_still_exists_not_rebuilt(self):
        # The briefed Festival Bot is NOT a rebuild of the
        # Birthday Bot (v1.1.27): Birthday Bot gives birthday
        # wishes (/birthday + wish list), Festival Bot gives
        # festival greetings (/wish + festival_wishes). This pins
        # the Birthday template so a later cycle does not
        # confuse the two.
        tpl = bm.TEMPLATES["birthday"]
        self.assertIn("/birthday", tpl["patch"]["commands"])
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertNotEqual("birthday", "festival")

    # -- (b) Stats "Is saal: N msgs" -------------------------------
    def test_yearly_msgs_count_december(self):
        self.bot["monthly_msgs"] = {"month": "2026-12", "count": 5}
        self.bot["prev_month_msgs"] = 3
        self.assertEqual(
            bm.yearly_msgs_count(self.bot, now=self.NOW_UTC), 8)

    def test_yearly_msgs_count_january_excludes_last_year(self):
        # January reads only January — December's count (last
        # year) is NOT in this year's total.
        self.bot["monthly_msgs"] = {"month": "2027-01", "count": 4}
        self.bot["prev_month_msgs"] = 9
        self.assertEqual(
            bm.yearly_msgs_count(self.bot, now=self.JAN_UTC), 4)

    def test_yearly_msgs_count_zero_and_damaged(self):
        self.assertEqual(
            bm.yearly_msgs_count(self.bot, now=self.NOW_UTC), 0)
        self.bot["monthly_msgs"] = "broken"
        self.bot["prev_month_msgs"] = "broken"
        self.assertEqual(
            bm.yearly_msgs_count(self.bot, now=self.NOW_UTC), 0)

    def test_stats_screen_and_export_show_is_saal(self):
        self.bot["monthly_msgs"] = {"month": "2026-12", "count": 5}
        self.bot["prev_month_msgs"] = 3
        screen = bm.bot_detail_stats_text(self.bot)
        # Pinned apart from "Is mahine": 5 this month, 8 this year.
        self.assertIn("Is mahine: 5 msgs", screen)
        self.assertIn("Is saal: 8 msgs", screen)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn("Is saal: 8 msgs", export)
        # A fresh bot reads 0, never "—".
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Is saal: 0 msgs",
                      bm.bot_detail_stats_text(fresh))
        self.assertNotIn("Is saal: —",
                         bm.bot_detail_stats_text(fresh))

    # -- (d) PIN: child-bot /stats already existed ------------------
    def test_child_stats_owner_only_pinned(self):
        # (v1.1.42) The briefed child-bot /stats was NOT rebuilt:
        # the owner-only /stats route, /stats in
        # RESERVED_COMMANDS and stats_text already existed. These
        # tests pin that behaviour instead. Gaps the brief wanted
        # that are still open (for a later cycle): stats_text has
        # no "messages today" / "AI replies" lines, a non-owner
        # gets "Ye command nahi hai" instead of the polite
        # owner-only notice, and /stats IS counted in cmd_counts
        # (unlike /id and /time).
        self.bot["owner_id"] = 111
        r = bm.route_child_message(self.bot, "/stats", 111)
        self.assertEqual(r["text"], bm.stats_text(self.bot))
        self.assertFalse(r["ai"])
        # Works with AI OFF too.
        self.bot["ai_chat"] = False
        r = bm.route_child_message(self.bot, "/stats", 111)
        self.assertEqual(r["text"], bm.stats_text(self.bot))
        # A non-owner never gets the stats (current behaviour).
        r = bm.route_child_message(self.bot, "/stats", 999)
        self.assertEqual(r["text"], "Ye command nahi hai 🙂 /help likho")
        # Reserved: an owner cannot shadow it with a custom command.
        self.assertIsNone(bm.validate_custom_command_name("/stats"))
        ok, _ = bm.add_bot_custom_command(
            self.store, self.bot, "/stats", "nope")
        self.assertFalse(ok)
        # Not in the auto /help list.
        self.assertNotIn("/stats", bm.help_text(self.bot))

    # -- substitute (1): "Is mahine naye users: N" -----------------
    def test_monthly_new_users_tick_on_first_sighting(self):
        bm.record_daily_new_user(self.bot, now=self.NOW_UTC)
        bm.record_daily_new_user(self.bot, now=self.NOW_UTC)
        self.assertEqual(self.bot["monthly_new_users"],
                         {"2026-12": 2})
        self.assertEqual(
            bm.monthly_new_users_count(self.bot, now=self.NOW_UTC),
            2)

    def test_monthly_new_users_rolls_to_next_month(self):
        bm.record_daily_new_user(self.bot, now=self.NOW_UTC)
        bm.record_daily_new_user(self.bot, now=self.NOW_UTC)
        bm.record_daily_new_user(self.bot, now=self.JAN_UTC)
        self.assertEqual(self.bot["monthly_new_users"],
                         {"2026-12": 2, "2027-01": 1})
        self.assertEqual(
            bm.monthly_new_users_count(self.bot, now=self.JAN_UTC),
            1)
        self.assertEqual(
            bm.monthly_new_users_count(self.bot, now=self.NOW_UTC),
            2)

    def test_monthly_new_users_backfill_and_trim(self):
        old = dict(self.bot)
        old.pop("monthly_new_users", None)
        bm._normalize_bot_fields(old)
        self.assertEqual(old["monthly_new_users"], {})
        old["monthly_new_users"] = {"2026-12": 2, "bad": 1,
                                    "2026-13": 3, "2026-11": "x"}
        bm._normalize_bot_fields(old)
        self.assertEqual(old["monthly_new_users"], {"2026-12": 2})
        old["monthly_new_users"] = {
            f"2025-{m:02d}": 1 for m in range(1, 13)}
        old["monthly_new_users"]["2026-01"] = 1
        bm._normalize_bot_fields(old)
        self.assertEqual(len(old["monthly_new_users"]), 12)
        self.assertNotIn("2025-01", old["monthly_new_users"])
        self.assertIn("2026-01", old["monthly_new_users"])

    def test_stats_screen_and_export_show_monthly_new_users(self):
        bm.record_daily_new_user(self.bot)
        bm.record_daily_new_user(self.bot)
        n = bm.monthly_new_users_count(self.bot)
        self.assertEqual(n, 2)
        screen = bm.bot_detail_stats_text(self.bot)
        self.assertIn(f"Is mahine naye users: {n}", screen)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn(f"Is mahine naye users: {n}", export)
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Is mahine naye users: 0",
                      bm.bot_detail_stats_text(fresh))

    def test_monthly_new_users_export_import_roundtrip(self):
        self.bot["monthly_new_users"] = {"2026-12": 4,
                                         "2026-11": 7}
        self.store.set_bot(self.bot)
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["monthly_new_users"],
                         {"2026-12": 4, "2026-11": 7})
        self.assertEqual(bm.monthly_new_users_count(got), 4)

    # -- (c) Owner Panel "Saare users" overview --------------------
    def _bot_with_users(self, owner, name, users):
        b = _make_bot(self.store, owner=owner)
        b["name"] = name
        b["users"] = [{"id": uid, "name": n} for uid, n in users]
        self.store.set_bot(b)
        return b

    def test_all_users_text_empty(self):
        store, _ = _make_store()
        text = bm.all_users_text(store)
        self.assertIn("Saare users", text)
        self.assertIn("Abhi koi user nahi hai", text)

    def test_all_users_text_sorted_and_capped(self):
        self._bot_with_users(111, "Zulu Bot",
                             [(301, "Zed"), (302, "Amy")])
        self._bot_with_users(222, "Alpha Bot",
                             [(201, "Rahul"), (202, "Priya")])
        text = bm.all_users_text(self.store)
        # Bot name first, then user name — Alpha before Zulu,
        # Amy before Zed inside Zulu Bot.
        self.assertLess(text.index("Alpha Bot"),
                        text.index("Zulu Bot"))
        self.assertLess(text.index("Amy"), text.index("Zed"))
        self.assertIn("Alpha Bot — Rahul (`201`)", text)
        self.assertIn("Zulu Bot — Amy (`302`)", text)
        # A master-only user (never chatted a child bot) is not
        # listed: the owner id 111 appears nowhere as a user row.
        self.assertNotIn("(`111`)", text)
        # Cap: 31 users on one bot → 30 rows total + "…aur 5 users"
        # (the cap is global, not per bot — Alpha's 2 + Big's first
        # 28 fill the 30 rows; Zulu's users fall past the cap).
        big = self._bot_with_users(
            333, "Big Bot",
            [(1000 + i, f"User{i:02d}") for i in range(31)])
        text = bm.all_users_text(self.store)
        self.assertIn("Total users: 35", text)
        self.assertIn("…aur 5 users", text)
        self.assertIn("Big Bot — User27 (`1027`)", text)
        self.assertNotIn("Big Bot — User28 (`1028`)", text)

    def test_panel_all_users_button_in_panel(self):
        cbs = _kb_callbacks(bm.panel_kb(self.store))
        self.assertIn("panel_all_users", cbs)
        # The old master-users screen is untouched.
        self.assertIn("panel_users", cbs)

    # -- (e) per-bot user search ------------------------------------
    def _search_bot(self):
        self.bot["users"] = [
            {"id": 101, "name": "Rahul"},
            {"id": 102, "name": "Rahim"},
            {"id": 103, "name": "Priya"},
            104,
        ]
        return self.bot

    def test_search_bot_users_name_substring(self):
        bot = self._search_bot()
        self.assertEqual(bm.search_bot_users(bot, "rah"),
                         [(101, "Rahul"), (102, "Rahim")])
        self.assertEqual(bm.search_bot_users(bot, "PRIYA"),
                         [(103, "Priya")])
        self.assertEqual(bm.search_bot_users(bot, "zzz"), [])

    def test_search_bot_users_numeric_id(self):
        bot = self._search_bot()
        self.assertEqual(bm.search_bot_users(bot, "102"),
                         [(102, "Rahim")])
        # Exact id, not a substring: "10" matches nobody.
        self.assertEqual(bm.search_bot_users(bot, "10"), [])
        # Legacy plain-int entries are searchable by id.
        self.assertEqual(bm.search_bot_users(bot, "104"),
                         [(104, "—")])

    def test_search_bot_users_empty_and_limit(self):
        bot = self._search_bot()
        self.assertEqual(bm.search_bot_users(bot, ""), [])
        self.assertEqual(bm.search_bot_users(bot, "   "), [])
        bot["users"] = [{"id": 200 + i, "name": f"Test{i:02d}"}
                        for i in range(12)]
        got = bm.search_bot_users(bot, "test")
        self.assertEqual(len(got), 10)
        self.assertEqual(got[0], (200, "Test00"))
        # Search never changes stored data.
        self.assertEqual(len(bot["users"]), 12)

    def test_bot_users_kb_has_search_button(self):
        cbs = _kb_callbacks(bm.bot_users_kb(self.bot))
        self.assertIn(f"busearch:{self.bot['id']}", cbs)


class TestV1142Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.42 flows: the Owner Panel \"Saare users\" overview and
    the per-bot user search (prompt → matches → user detail)."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 101, "Rahul")
        bm.record_bot_user(self.bot, 102, "Rahim")
        bm.record_bot_user(self.bot, 103, "Priya")
        self.store.set_bot(self.bot)

    # -- (c) Owner Panel "Saare users" flow ------------------------
    async def test_panel_all_users_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback("panel")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn("panel_all_users", cbs)
            q2 = await h.callback("panel_all_users")
            text2 = q2.message.edited[-1][0]
            self.assertIn("Saare users", text2)
            self.assertIn("Test Bot — Rahul (`101`)", text2)
            self.assertIn("Test Bot — Rahim (`102`)", text2)
            self.assertIn("Test Bot — Priya (`103`)", text2)

    async def test_panel_all_users_empty(self):
        store, _ = _make_store()
        async with _MasterHarness(store, user_id=self.OWNER) as h:
            q = await h.callback("panel_all_users")
            self.assertIn("Abhi koi user nahi hai",
                          q.message.edited[-1][0])

    # -- (e) per-bot user search flow ------------------------------
    async def test_user_search_flow_found(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            q = await h.callback(f"busearch:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "user_search")
            self.assertIn("User dhoondo",
                          q.message.edited[-1][0])
            msg = await h.text("rah")
            text, kb = msg.replied[-1]
            self.assertIn("2 user mile", text)
            cbs = _kb_callbacks(kb)
            self.assertIn(f"buser:{self.bot['id']}:101", cbs)
            self.assertIn(f"buser:{self.bot['id']}:102", cbs)
            self.assertNotIn(f"buser:{self.bot['id']}:103", cbs)
            self.assertEqual(h.sess()["mode"], "idle")
            # A match button opens the existing user-detail screen.
            q2 = await h.callback(f"buser:{self.bot['id']}:101")
            self.assertIn("Rahul", q2.message.edited[-1][0])

    async def test_user_search_flow_by_id(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            await h.callback(f"busearch:{self.bot['id']}")
            msg = await h.text("103")
            text, kb = msg.replied[-1]
            self.assertIn("1 user mile", text)
            self.assertIn(f"buser:{self.bot['id']}:103",
                          _kb_callbacks(kb))

    async def test_user_search_flow_no_match(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            await h.callback(f"busearch:{self.bot['id']}")
            msg = await h.text("zzz")
            self.assertIn("Koi user nahi mila",
                          msg.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "idle")

    async def test_user_search_flow_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            q = await h.callback(f"busearch:{self.bot['id']}")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(h.sess()["mode"], "idle")


class TestV1143(unittest.TestCase):
    """v1.1.43: Pet Bot template (35th), Stats "Sabse active
    group", schedule {name}/{date}/{time} placeholders, per-user
    owner notes, per-bot schedules export.

    NOTE on the (b) brief: the brief described the per-group
    counts as bot["group_msgs"], but that key is already the
    total group-message count (an int, v1.1.26) — read by
    group_msgs_total, reset by reset_bot_stats and backfilled as
    an int. The per-group dict is bot["per_group_msgs"] instead,
    so the old int is never disturbed (same precedent as the
    v1.1.42 monthly_msgs brief-vs-shape note)."""

    # Wed 2026-12-09 21:00 IST = 15:30 UTC.
    NOW_UTC = datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Pet Bot template (35th) -------------------------------
    def test_pet_template_is_35th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-2], "pet")
        # Festival is still the 34th template, pet is the 35th,
        # nature is the 36th.
        self.assertEqual(list(bm.TEMPLATES)[-3], "festival")
        tpl = bm.TEMPLATES["pet"]
        self.assertEqual(tpl["label"], "🐾 Pet Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"pet", "janwar", "kutta", "billi"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/pet", "/about"})
        # First fact = the /pet command text AND the fact the
        # welcome mentions (kutta — wafadar dost).
        self.assertEqual(
            tpl["patch"]["commands"]["/pet"]["text"],
            bm.PET_FACTS[0])
        self.assertIn(bm.PET_FACTS[0], tpl["patch"]["welcome"])
        self.assertIn("/pet", tpl["patch"]["welcome"])
        self.assertEqual(len(bm.PET_FACTS), 5)
        self.assertEqual(tpl["patch"]["pet_facts"], bm.PET_FACTS)

    def test_pet_template_in_picker(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:pet", cbs)
        self.assertEqual(len([c for c in cbs
                              if c.startswith("tpl:")]), 36)

    def test_apply_pet_template(self):
        self.assertTrue(bm.apply_template(self.bot, "pet"))
        self.assertIn("pet", self.bot["welcome"].lower())
        self.assertIn("Kutta",
                      self.bot["commands"]["/pet"]["text"])
        self.assertEqual(
            self.bot["keywords"]["kutta"],
            "🐶 Kutta sabse wafadar dost hai! /pet likho — aur "
            "facts milege!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["pet_facts"], bm.PET_FACTS)
        # Re-templating replaces the commands and clears the list
        # (no /pet on the Festival Bot).
        bm.apply_template(self.bot, "festival")
        self.assertNotIn("/pet", self.bot["commands"])
        self.assertEqual(self.bot["pet_facts"], [])

    def test_pet_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "pet")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/pet", 999)
        self.assertEqual(r["text"], bm.PET_FACTS[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/pet", 999)
        self.assertEqual(r["text"], bm.PET_FACTS[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/pet", 999)
        self.assertEqual(r["text"], bm.PET_FACTS[0])
        # No fact list → the fixed /pet command text answers.
        self.bot["pet_facts"] = []
        r = bm.route_child_message(self.bot, "/pet", 999)
        self.assertIn("Kutta", r["text"])

    def test_pet_facts_sanitize_backfill(self):
        old = dict(self.bot)
        old["pet_facts"] = "not a list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["pet_facts"], [])
        old["pet_facts"] = ["  ", "ok", 7, None, "fine  "]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["pet_facts"], ["ok", "fine  "])

    # -- (b) Stats "Sabse active group" ----------------------------
    def test_per_group_msgs_tick_in_record_bot_message(self):
        bm.record_bot_message(self.bot, "hi", user_id=555,
                              is_group=True, chat_id=-100)
        bm.record_bot_message(self.bot, "hi2", user_id=555,
                              is_group=True, chat_id=-100)
        bm.record_bot_message(self.bot, "hi3", user_id=555,
                              is_group=True, chat_id=-200)
        # A DM never ticks the per-group counts.
        bm.record_bot_message(self.bot, "dm", user_id=555,
                              is_group=False)
        # A group message without a known chat id ticks the
        # total only, never a per-group bucket.
        bm.record_bot_message(self.bot, "nogid", user_id=555,
                              is_group=True)
        self.assertEqual(self.bot["per_group_msgs"],
                         {"-100": 2, "-200": 1})
        # The old int totals are untouched by the new dict.
        self.assertEqual(self.bot["group_msgs"], 4)
        self.assertEqual(self.bot["dm_msgs"], 1)
        self.assertEqual(self.bot["msg_count"], 5)

    def test_most_active_group_text(self):
        self.assertEqual(bm.most_active_group_text(self.bot), "—")
        self.bot["per_group_msgs"] = {"-100": 5, "-200": 3}
        self.assertEqual(bm.most_active_group_text(self.bot),
                         "-100 (5 msgs)")
        # Ties go to the earliest-added group (dict order).
        self.bot["per_group_msgs"] = {"-200": 3, "-100": 3}
        self.assertEqual(bm.most_active_group_text(self.bot),
                         "-200 (3 msgs)")
        # Damaged values read as "—", never crash.
        self.bot["per_group_msgs"] = "broken"
        self.assertEqual(bm.most_active_group_text(self.bot), "—")
        self.bot["per_group_msgs"] = {"-100": "x"}
        self.assertEqual(bm.most_active_group_text(self.bot), "—")

    def test_stats_screen_and_export_show_active_group(self):
        self.bot["per_group_msgs"] = {"-100": 5, "-200": 3}
        screen = bm.bot_detail_stats_text(self.bot)
        self.assertIn("Sabse active group: -100 (5 msgs)", screen)
        export = bm.build_stats_export_text(self.bot)
        self.assertIn("Sabse active group: -100 (5 msgs)", export)
        # A fresh bot reads "—", never a crash.
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("Sabse active group: —",
                      bm.bot_detail_stats_text(fresh))
        self.assertIn("Sabse active group: —",
                      bm.build_stats_export_text(fresh))

    def test_reset_stats_zeroes_per_group_msgs(self):
        self.bot["per_group_msgs"] = {"-100": 5}
        bm.reset_bot_stats(self.store, self.bot)
        self.assertEqual(self.bot["per_group_msgs"], {})
        self.assertIn("Sabse active group: —",
                      bm.bot_detail_stats_text(self.bot))
        # The old int total is zeroed too (existing behaviour).
        self.assertEqual(self.bot["group_msgs"], 0)

    def test_per_group_msgs_backfill_and_roundtrip(self):
        old = dict(self.bot)
        old.pop("per_group_msgs", None)
        bm._normalize_bot_fields(old)
        self.assertEqual(old["per_group_msgs"], {})
        old["per_group_msgs"] = {"-100": 5, "abc": 2, "100": 3,
                                 "-200": "x", "-300": 0}
        bm._normalize_bot_fields(old)
        self.assertEqual(old["per_group_msgs"],
                         {"-100": 5, "-300": 0})
        self.bot["per_group_msgs"] = {"-100": 5, "-200": 3}
        self.bot["user_notes"] = {"101": "VIP user"}
        self.store.set_bot(self.bot)
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertEqual(got["per_group_msgs"],
                         {"-100": 5, "-200": 3})
        self.assertEqual(got["user_notes"], {"101": "VIP user"})

    # -- (c) Schedule {name} / {date} / {time} placeholders --------
    def test_schedule_recipient_name(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.assertEqual(
            bm.schedule_recipient_name(self.bot, 555), "Rahul")
        # Unknown user → "dost".
        self.assertEqual(
            bm.schedule_recipient_name(self.bot, 777), "dost")
        # Groups never have a stored name → "dost".
        self.assertEqual(
            bm.schedule_recipient_name(self.bot, -100), "dost")
        # The owner reads their stored name when known.
        self.bot["owner_id"] = 111
        bm.record_bot_user(self.bot, 111, "Sanji")
        self.assertEqual(
            bm.schedule_recipient_name(self.bot, 111), "Sanji")

    def test_schedule_send_text_placeholders(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        sched = {"text": "Namaste {name}! Aaj {date}, {time} baje."}
        got = bm.schedule_send_text(self.bot, sched, 555,
                                    now=self.NOW_UTC)
        self.assertEqual(
            got, "Namaste Rahul! Aaj 09 Dec 2026, 09:00 PM baje.")
        # A group recipient gets "dost".
        got = bm.schedule_send_text(self.bot, sched, -100,
                                    now=self.NOW_UTC)
        self.assertEqual(
            got, "Namaste dost! Aaj 09 Dec 2026, 09:00 PM baje.")
        # An unknown user gets "dost" too.
        got = bm.schedule_send_text(self.bot, sched, 777,
                                    now=self.NOW_UTC)
        self.assertTrue(got.startswith("Namaste dost!"))
        # Unknown placeholders are left untouched.
        sched2 = {"text": "Hello {name} {xyz}"}
        self.assertEqual(
            bm.schedule_send_text(self.bot, sched2, 555,
                                  now=self.NOW_UTC),
            "Hello Rahul {xyz}")

    def test_schedule_send_text_no_placeholders_unchanged(self):
        sched = {"text": "Good morning!"}
        self.assertEqual(
            bm.schedule_send_text(self.bot, sched, 555,
                                  now=self.NOW_UTC),
            "Good morning!")

    # -- (d) Per-user owner note ------------------------------------
    def test_user_note_set_clear_validate(self):
        bm.record_bot_user(self.bot, 101, "Rahul")
        ok, info = bm.set_bot_user_note(self.store, self.bot, 101,
                                        "VIP — kal call karna")
        self.assertTrue(ok, info)
        self.assertEqual(bm.bot_user_note(self.bot, 101),
                         "VIP — kal call karna")
        # Exactly 200 chars is fine, 201 is rejected.
        ok, _ = bm.set_bot_user_note(self.store, self.bot, 101,
                                     "x" * 200)
        self.assertTrue(ok)
        ok, info = bm.set_bot_user_note(self.store, self.bot, 101,
                                        "x" * 201)
        self.assertFalse(ok)
        self.assertIn("200", info)
        self.assertEqual(bm.bot_user_note(self.bot, 101), "x" * 200)
        # Empty is rejected — clearing is the separate button.
        ok, info = bm.set_bot_user_note(self.store, self.bot, 101,
                                        "   ")
        self.assertFalse(ok)
        self.assertIn("khaali", info)
        # Unknown user is rejected.
        ok, _ = bm.set_bot_user_note(self.store, self.bot, 999,
                                     "note")
        self.assertFalse(ok)
        # Clear: one tap, no confirm.
        ok, info = bm.clear_bot_user_note(self.store, self.bot, 101)
        self.assertTrue(ok, info)
        self.assertEqual(bm.bot_user_note(self.bot, 101), "")
        # Clearing again is still fine (already clear).
        ok, _ = bm.clear_bot_user_note(self.store, self.bot, 101)
        self.assertTrue(ok)

    def test_user_note_in_detail(self):
        bm.record_bot_user(self.bot, 101, "Rahul")
        self.assertEqual(bm.bot_user_detail(self.bot, 101)["note"],
                         "")
        bm.set_bot_user_note(self.store, self.bot, 101, "VIP user")
        detail = bm.bot_user_detail(self.bot, 101)
        self.assertEqual(detail["note"], "VIP user")
        self.assertEqual(detail["name"], "Rahul")
        # A damaged notes dict reads as "".
        self.bot["user_notes"] = "broken"
        self.assertEqual(bm.bot_user_note(self.bot, 101), "")

    def test_user_note_removed_with_user(self):
        bm.record_bot_user(self.bot, 101, "Rahul")
        bm.record_bot_user(self.bot, 102, "Priya")
        bm.set_bot_user_note(self.store, self.bot, 101, "note 101")
        bm.set_bot_user_note(self.store, self.bot, 102, "note 102")
        # Removing one user clears only their note.
        ok, _ = bm.remove_bot_user(self.store, self.bot, 101)
        self.assertTrue(ok)
        self.assertEqual(bm.bot_user_note(self.bot, 101), "")
        self.assertEqual(bm.bot_user_note(self.bot, 102), "note 102")
        # "Saare users saaf karo" clears the rest.
        n = bm.clear_bot_users(self.store, self.bot)
        self.assertEqual(n, 1)
        self.assertEqual(self.bot["user_notes"], {})
        self.assertEqual(bm.bot_user_note(self.bot, 102), "")

    def test_user_notes_backfill(self):
        old = dict(self.bot)
        old.pop("user_notes", None)
        bm._normalize_bot_fields(old)
        self.assertEqual(old["user_notes"], {})
        old["user_notes"] = {"101": "hello", "bad": "x",
                             "102": "  ", "103": "x" * 201,
                             "104": "  padded  "}
        bm._normalize_bot_fields(old)
        self.assertEqual(old["user_notes"],
                         {"101": "hello", "104": "padded"})

    def test_botuser_kb_note_buttons(self):
        bm.record_bot_user(self.bot, 101, "Rahul")
        cbs = _kb_callbacks(bm.botuser_kb(self.bot, 101))
        self.assertIn(f"bunote:{self.bot['id']}:101", cbs)
        # No note yet → no remove button.
        self.assertNotIn(f"bunotedel:{self.bot['id']}:101", cbs)
        bm.set_bot_user_note(self.store, self.bot, 101, "VIP")
        cbs = _kb_callbacks(bm.botuser_kb(self.bot, 101))
        self.assertIn(f"bunotedel:{self.bot['id']}:101", cbs)
        # The owner never gets note buttons (same as block/msg).
        cbs = _kb_callbacks(
            bm.botuser_kb(self.bot, self.bot["owner_id"]))
        self.assertNotIn(f"bunote:{self.bot['id']}:"
                         f"{self.bot['owner_id']}", cbs)

    # -- (e) Per-bot schedules export -------------------------------
    def test_build_schedules_export_text(self):
        bm.add_bot_schedule(self.store, self.bot, "18:00",
                            "Shaam ki chai ☕")
        bm.add_bot_schedule(self.store, self.bot, "09:30",
                            "Subah " + "x" * 50)
        # New schedules default to target "all" (v1.1.31) — narrow
        # the 18:00 one to users-only so both labels are covered.
        bm.set_bot_schedule_target(self.store, self.bot, 0, "users")
        text = bm.build_schedules_export_text(self.bot)
        lines = text.split("\n")
        # Sorted by time, not by add order.
        self.assertEqual(lines[0],
                         "09:30 [Daily] [All] — " + "Subah " + "x" * 34)
        self.assertEqual(lines[1],
                         "18:00 [Daily] [Users only] — Shaam ki chai ☕")
        self.assertEqual(len(lines[0].split("— ")[1]), 40)

    def test_build_schedules_export_text_empty(self):
        self.assertEqual(bm.build_schedules_export_text(self.bot),
                         "")
        self.bot["schedules"] = "broken"
        self.assertEqual(bm.build_schedules_export_text(self.bot),
                         "")

    def test_schedules_kb_has_export_button(self):
        cbs = _kb_callbacks(bm.schedules_kb(self.bot))
        self.assertIn(f"schedexp:{self.bot['id']}", cbs)


class TestV1143Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.43 flows: schedule placeholder hints, the per-user
    note write/remove flow, the schedules export, and the two
    send paths filling {name}/{date}/{time} per recipient."""

    OWNER = 7966027018
    # Wed 2026-12-09 09:30 IST = 04:00 UTC.
    TICK_UTC = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        bm.record_bot_user(self.bot, 101, "Rahul")
        self.store.set_bot(self.bot)

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()

    # -- (c) Schedule placeholder hints -----------------------------
    async def test_schedule_hint_on_add_screen(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"schedadd:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("{name} {date} {time}", text)

    async def test_schedule_hint_on_edit_screen(self):
        bm.add_bot_schedule(self.store, self.bot, "09:30",
                            "Good morning!")
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            q = await h.callback(f"schededit:{self.bot['id']}:0")
            text = q.message.edited[-1][0]
            self.assertIn("{name} {date} {time}", text)
            self.assertIn("Good morning!", text)

    # -- (c) Send paths fill placeholders per recipient -------------
    async def test_send_schedule_now_fills_name(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        ok, info = bm.add_bot_schedule(
            self.store, self.bot, "09:30", "Good morning {name}!")
        assert ok, info
        client = _FakeMasterClient()
        ok, sent, info = await bm.send_schedule_now(
            client, self.store, self.bot, 0)
        self.assertTrue(ok)
        self.assertEqual(sent, 3)
        by_uid = dict(client.sent)
        self.assertEqual(by_uid[555], "Good morning Rahul!")
        self.assertEqual(by_uid[777], "Good morning Priya!")
        # User 101 (also stored as "Rahul") gets their own name too.
        self.assertEqual(by_uid[101], "Good morning Rahul!")

    async def test_schedule_tick_fills_placeholders(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_group(self.bot, -100)
        ok, info = bm.add_bot_schedule(
            self.store, self.bot, "09:30",
            "Good morning {name}! Aaj {date}, {time}.")
        assert ok, info
        bm.set_bot_schedule_target(self.store, self.bot, 0, "all")
        sent_to = []

        class _FakeChild:
            async def send_message(self, uid, text, **_kw):
                sent_to.append((uid, text))

        bm.CHILD_CLIENTS[self.bot["id"]] = _FakeChild()
        n = await bm.run_schedule_tick(self.store, self.TICK_UTC)
        self.assertEqual(n, 1)
        by_uid = dict(sent_to)
        self.assertEqual(
            by_uid[555],
            "Good morning Rahul! Aaj 09 Dec 2026, 09:30 AM.")
        self.assertEqual(
            by_uid[-100],
            "Good morning dost! Aaj 09 Dec 2026, 09:30 AM.")
        # Same minute again: no double-send.
        n2 = await bm.run_schedule_tick(self.store, self.TICK_UTC)
        self.assertEqual(n2, 0)
        self.assertEqual(len(sent_to), 3)

    # -- (d) Per-user note flow --------------------------------------
    async def test_user_note_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            q = await h.callback(f"buser:{self.bot['id']}:101")
            text, kb = q.message.edited[-1]
            self.assertIn("Rahul", text)
            self.assertNotIn("📝 Note:", text)
            cbs = _kb_callbacks(kb)
            self.assertIn(f"bunote:{self.bot['id']}:101", cbs)
            self.assertNotIn(f"bunotedel:{self.bot['id']}:101", cbs)
            q2 = await h.callback(f"bunote:{self.bot['id']}:101")
            self.assertEqual(h.sess()["mode"], "user_note")
            self.assertIn("note", q2.message.edited[-1][0].lower())
            msg = await h.text("Rahul ko kal call karna")
            self.assertIn("Note save ho gaya", msg.replied[-1][0])
            self.assertIn("📝 Note: Rahul ko kal call karna",
                          msg.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "idle")
            # The detail screen now shows the note + remove button.
            q3 = await h.callback(f"buser:{self.bot['id']}:101")
            text3, kb3 = q3.message.edited[-1]
            self.assertIn("📝 Note: Rahul ko kal call karna", text3)
            self.assertIn(f"bunotedel:{self.bot['id']}:101",
                          _kb_callbacks(kb3))
            # Remove it — one tap, no confirm step.
            q4 = await h.callback(f"bunotedel:{self.bot['id']}:101")
            self.assertNotIn("📝 Note:", q4.message.edited[-1][0])
            self.assertEqual(bm.bot_user_note(self.bot, 101), "")

    async def test_user_note_too_long_stays_in_mode(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            await h.callback(f"bunote:{self.bot['id']}:101")
            self.assertEqual(h.sess()["mode"], "user_note")
            msg = await h.text("x" * 201)
            self.assertIn("bahut lamba", msg.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "user_note")
            self.assertEqual(bm.bot_user_note(self.bot, 101), "")

    async def test_user_note_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            h.sess()["nav"].push("botusers", bot_id=self.bot["id"])
            q = await h.callback(f"bunote:{self.bot['id']}:101")
            self.assertEqual(q.message.edited, [])
            self.assertEqual(h.sess()["mode"], "idle")

    # -- (e) Schedules export flow -----------------------------------
    async def test_schedules_export_flow_sends_document(self):
        bm.add_bot_schedule(self.store, self.bot, "18:00",
                            "Shaam ki chai ☕")
        bm.add_bot_schedule(self.store, self.bot, "09:30",
                            "Subah " + "x" * 50)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedexp:{self.bot['id']}")
            self.assertEqual(len(q.message.documents), 1)
            body, caption = q.message.documents[0]
            self.assertEqual(
                body.getvalue().decode("utf-8").split("\n"), [
                    # New schedules default to target "all" (v1.1.31).
                    "09:30 [Daily] [All] — " + "Subah "
                    + "x" * 34,
                    "18:00 [Daily] [All] — Shaam ki chai ☕",
                ])
            self.assertIn("Schedules", caption)
            self.assertIn("(2 schedules)", caption)

    async def test_schedules_export_flow_empty_shows_polite(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("schedules", bot_id=self.bot["id"])
            q = await h.callback(f"schedexp:{self.bot['id']}")
            self.assertIn("Abhi koi schedule nahi hai 🙂",
                          q.message.edited[-1][0])
            self.assertEqual(q.message.documents, [])


# --------------------------------------------------------------------------
# v1.1.44 tests: 🌿 Nature Bot template (36th — SUBSTITUTE for the
# briefed News Bot, which ALREADY EXISTED), 👋 group goodbye,
# 📊 Stats "AI replies" line in the child-bot /stats text,
# 🚫 block/unblock Confirm step + Blocked users list,
# 📩 broadcast to one group.
# --------------------------------------------------------------------------


class TestV1144(unittest.TestCase):
    """v1.1.44: Nature Bot template (36th), group goodbye (toggle +
    text + leave handler), stats_text "AI replies" line, block
    Confirm + Blocked users list, broadcast to one group.

    NOTES on the brief (duplicate check, standing rule):
    - (a) The briefed News Bot ALREADY EXISTS (v1.1.6: "news" key,
      /news command, keywords news / khabar / headline / taaza —
      pinned below, NOT rebuilt). The Nature Bot is the same-kind
      substitute (new /nature command, new keywords).
    - (c) The ai_replies counter + the "AI replies" line on the
      Stats screen + in the stats export ALREADY EXISTED (v1.1.23);
      only stats_text() (the child-bot owner /stats text) lacked
      the line — the gap cycle 38's log recorded. This cycle
      closes that one gap and pins all three surfaces.
    - (d) Per-bot block/unblock ALREADY EXISTED (v1.1.10:
      blocked_ids, user-detail Block/Unblock toggle, owner never
      blocked, blocked messages get one polite notice + no
      counting, 🚫 marks on the Users screen). This cycle adds the
      two missing sub-parts the brief asked for: a Confirm step
      on the toggle, and a Blocked users list. The "no reply"
      part of the brief is NOT implemented: v1.1.10 deliberately
      sends one polite notice (BOT_BLOCKED_MSG) instead of
      silence, and changing that would alter established
      behaviour — pinned below.
    """

    # Wed 2026-12-09 23:00 IST = 17:30 UTC (night, in 22-08).
    NIGHT_UTC = datetime(2026, 12, 9, 17, 30, tzinfo=timezone.utc)
    DAY_UTC = datetime(2026, 12, 9, 6, 30, tzinfo=timezone.utc)

    def setUp(self):
        self.store, self.path = _make_store()
        self.bot = _make_bot(self.store)
        self.store.set_bot(self.bot)

    # -- (a) Nature Bot template (36th, substitute) -----------------
    def test_nature_template_is_36th(self):
        self.assertEqual(len(bm.TEMPLATES), 36)
        self.assertEqual(list(bm.TEMPLATES)[-1], "nature")
        # Pet is still the 35th template, nature is the 36th.
        self.assertEqual(list(bm.TEMPLATES)[-2], "pet")
        tpl = bm.TEMPLATES["nature"]
        self.assertEqual(tpl["label"], "🌿 Nature Bot")
        self.assertFalse(tpl["patch"]["ai_chat"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"nature", "prakriti", "ped", "paudha",
                          "jungle"})
        self.assertEqual(
            set(tpl["patch"]["commands"]),
            {"/start", "/help", "/nature", "/about"})
        # First fact = the /nature command text AND the fact the
        # welcome mentions (ped — 4 logon jitni oxygen).
        self.assertEqual(
            tpl["patch"]["commands"]["/nature"]["text"],
            bm.NATURE_FACTS[0])
        self.assertIn(bm.NATURE_FACTS[0], tpl["patch"]["welcome"])
        self.assertIn("/nature", tpl["patch"]["welcome"])
        self.assertEqual(len(bm.NATURE_FACTS), 5)
        self.assertEqual(tpl["patch"]["nature_facts"], bm.NATURE_FACTS)

    def test_nature_template_in_picker(self):
        cbs = _kb_callbacks(bm.newbot_kb())
        self.assertIn("tpl:nature", cbs)
        self.assertEqual(len([c for c in cbs
                              if c.startswith("tpl:")]), 36)

    def test_apply_nature_template(self):
        self.assertTrue(bm.apply_template(self.bot, "nature"))
        self.assertIn("nature", self.bot["welcome"].lower())
        self.assertIn("Ped",
                      self.bot["commands"]["/nature"]["text"])
        self.assertEqual(
            self.bot["keywords"]["ped"],
            "🌳 Ped ek din me 4 logon jitni oxygen deta hai! "
            "/nature likho — aur facts milege!")
        self.assertFalse(self.bot["ai_chat"])
        self.assertEqual(self.bot["nature_facts"], bm.NATURE_FACTS)
        # Re-templating replaces the commands and clears the list
        # (no /nature on the Pet Bot).
        bm.apply_template(self.bot, "pet")
        self.assertNotIn("/nature", self.bot["commands"])
        self.assertEqual(self.bot["nature_facts"], [])

    def test_nature_rotates_by_msg_count(self):
        bm.apply_template(self.bot, "nature")
        self.bot["msg_count"] = 0
        r = bm.route_child_message(self.bot, "/nature", 999)
        self.assertEqual(r["text"], bm.NATURE_FACTS[0])
        self.bot["msg_count"] = 1
        r = bm.route_child_message(self.bot, "/nature", 999)
        self.assertEqual(r["text"], bm.NATURE_FACTS[1])
        self.bot["msg_count"] = 5
        r = bm.route_child_message(self.bot, "/nature", 999)
        self.assertEqual(r["text"], bm.NATURE_FACTS[0])
        # No fact list → the fixed /nature command text answers.
        self.bot["nature_facts"] = []
        r = bm.route_child_message(self.bot, "/nature", 999)
        self.assertIn("Ped", r["text"])

    def test_nature_facts_sanitize_backfill(self):
        old = dict(self.bot)
        old["nature_facts"] = "not a list"
        bm._normalize_bot_fields(old)
        self.assertEqual(old["nature_facts"], [])
        old["nature_facts"] = ["  ", "ok", 7, None, "fine  "]
        bm._normalize_bot_fields(old)
        self.assertEqual(old["nature_facts"], ["ok", "fine  "])

    def test_news_template_already_exists_not_rebuilt(self):
        # PIN (v1.1.44): the briefed News Bot already existed —
        # same label, same /news command, same keywords the brief
        # suggested (news / khabar / headline / taaza). It was
        # NOT rebuilt; the Nature Bot above is the substitute.
        tpl = bm.TEMPLATES["news"]
        self.assertEqual(tpl["label"], "📰 News Bot")
        self.assertIn("/news", tpl["patch"]["commands"])
        self.assertEqual(set(tpl["patch"]["keywords"]),
                         {"news", "khabar", "headline", "taaza"})
        self.assertTrue(bm.apply_template(self.bot, "news"))
        self.assertIn("/news", self.bot["commands"])
        self.assertIn("news", self.bot["keywords"])
        r = bm.route_child_message(self.bot, "khabar sunao", 999)
        self.assertIn("/news", r["text"])

    # -- (b) Group goodbye -------------------------------------------
    def test_group_goodbye_defaults_and_backfill(self):
        self.assertFalse(self.bot.get("group_goodbye_enabled"))
        self.assertIsNone(self.bot.get("group_goodbye_text"))
        self.assertFalse(bm.is_group_goodbye_enabled(self.bot))
        old = dict(self.bot)
        old.pop("group_goodbye_enabled", None)
        old.pop("group_goodbye_text", None)
        bm._normalize_bot_fields(old)
        self.assertFalse(old["group_goodbye_enabled"])
        self.assertIsNone(old["group_goodbye_text"])
        # A damaged toggle reads as OFF, never trusted.
        self.bot["group_goodbye_enabled"] = "yes"
        self.assertFalse(bm.is_group_goodbye_enabled(self.bot))

    def test_group_goodbye_toggle_and_text(self):
        self.assertFalse(bm.is_group_goodbye_enabled(self.bot))
        bm.set_group_goodbye_enabled(self.store, self.bot, True)
        self.assertTrue(bm.is_group_goodbye_enabled(
            self.store.get_bot(self.bot["id"])))
        ok, msg = bm.set_bot_group_goodbye_text(
            self.store, self.bot, "Alvida {name}! 👋")
        self.assertTrue(ok)
        self.assertEqual(
            self.store.get_bot(self.bot["id"])["group_goodbye_text"],
            "Alvida {name}! 👋")
        # Too long → refused, old text kept.
        ok, msg = bm.set_bot_group_goodbye_text(
            self.store, self.bot, "x" * (bm.MAX_GROUP_GOODBYE_LEN + 1))
        self.assertFalse(ok)
        self.assertIn("lamba", msg)
        ok, _ = bm.set_bot_group_goodbye_text(self.store, self.bot, "")
        self.assertTrue(ok)
        self.assertIsNone(
            self.store.get_bot(self.bot["id"])["group_goodbye_text"])
        self.assertEqual(bm.group_goodbye_text(self.bot),
                         bm.DEFAULT_GROUP_GOODBYE_TEXT)
        self.assertIn("{name}", bm.group_goodbye_text(self.bot))
        bm.set_group_goodbye_enabled(self.store, self.bot, False)
        self.assertFalse(bm.is_group_goodbye_enabled(
            self.store.get_bot(self.bot["id"])))

    def test_group_goodbye_reply_branches(self):
        # OFF by default → nothing, even in a group.
        self.assertIsNone(
            bm.group_goodbye_reply(self.bot, True, False, "Rahul"))
        bm.set_group_goodbye_enabled(self.store, self.bot, True)
        # Private chat → nothing.
        self.assertIsNone(
            bm.group_goodbye_reply(self.bot, False, False, "Rahul"))
        # The leaving member is a bot → nothing.
        self.assertIsNone(
            bm.group_goodbye_reply(self.bot, True, True, "SomeBot"))
        # Group + human → default text with the name in.
        text = bm.group_goodbye_reply(self.bot, True, False, "Rahul")
        self.assertIn("Rahul", text)
        self.assertNotIn("{name}", text)
        # Custom text wins over the default.
        bm.set_bot_group_goodbye_text(self.store, self.bot,
                                      "Bye {name}, phir milenge! 👋")
        self.assertEqual(
            bm.group_goodbye_reply(self.bot, True, False, "Amit"),
            "Bye Amit, phir milenge! 👋")
        # Quiet hours → nothing (22-08 window, 23:00 IST).
        bm.set_bot_quiet_hours(self.store, self.bot, "22-08")
        night = datetime(2026, 12, 9, 23, 0, tzinfo=bm.IST)
        self.assertIsNone(
            bm.group_goodbye_reply(self.bot, True, False, "Rahul",
                                   now=night))
        # Same bot outside the window → the goodbye comes back.
        day = datetime(2026, 12, 9, 12, 0, tzinfo=bm.IST)
        self.assertIn("Amit", bm.group_goodbye_reply(
            self.bot, True, False, "Amit", now=day))

    def test_group_goodbye_export_import_roundtrip(self):
        bm.set_group_goodbye_enabled(self.store, self.bot, True)
        bm.set_bot_group_goodbye_text(self.store, self.bot,
                                      "Alvida {name}! 👋")
        self.store.set_bot(self.bot)
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertTrue(got["group_goodbye_enabled"])
        self.assertEqual(got["group_goodbye_text"], "Alvida {name}! 👋")
        # Old bot without the fields still imports as OFF/default.
        old = dict(self.bot)
        old.pop("group_goodbye_enabled", None)
        old.pop("group_goodbye_text", None)
        bm._normalize_bot_fields(old)
        self.assertFalse(old["group_goodbye_enabled"])
        self.assertIsNone(old["group_goodbye_text"])

    # -- (c) Stats "AI replies" line ---------------------------------
    def test_stats_text_shows_ai_replies(self):
        self.bot["ai_replies"] = 7
        self.assertIn("AI replies: 7", bm.stats_text(self.bot))
        # A fresh bot reads 0, next to the Messages count.
        fresh = _make_bot(self.store, owner=222)
        self.assertIn("AI replies: 0", bm.stats_text(fresh))
        self.assertIn("Messages: 0", bm.stats_text(fresh))
        # A damaged stored value reads as 0, never crashes.
        self.bot["ai_replies"] = "broken"
        self.assertIn("AI replies: 0", bm.stats_text(self.bot))

    def test_stats_screen_and_export_already_show_ai_replies(self):
        # PIN (v1.1.23): the Stats screen + the stats export
        # already had the line — only stats_text() lacked it.
        self.bot["ai_replies"] = 7
        self.assertIn("AI replies: 7",
                      bm.bot_detail_stats_text(self.bot))
        self.assertIn("AI replies: 7",
                      bm.build_stats_export_text(self.bot))

    def test_ai_reply_count_ticks_only_on_success(self):
        # PIN (v1.1.23): only a successful AI reply ticks the
        # counter — an AI error never does.
        self.assertEqual(bm.ai_replies_total(self.bot), 0)
        bm.record_ai_reply_count(self.bot)
        self.assertEqual(bm.ai_replies_total(self.bot), 1)
        self.assertIn("AI replies: 1", bm.stats_text(self.bot))
        bm.record_ai_error_count(self.bot)
        self.assertEqual(bm.ai_replies_total(self.bot), 1)
        self.assertEqual(bm.ai_errors_total(self.bot), 1)
        # Damaged values read as 0 / restart at 1.
        self.bot["ai_replies"] = "broken"
        self.assertEqual(bm.ai_replies_total(self.bot), 0)
        bm.record_ai_reply_count(self.bot)
        self.assertEqual(bm.ai_replies_total(self.bot), 1)

    def test_child_stats_route_shows_ai_replies(self):
        self.bot["owner_id"] = 111
        self.bot["ai_replies"] = 3
        r = bm.route_child_message(self.bot, "/stats", 111)
        self.assertEqual(r["text"], bm.stats_text(self.bot))
        self.assertIn("AI replies: 3", r["text"])
        self.assertFalse(r["ai"])

    # -- (d) Block Confirm + Blocked users list -----------------------
    def test_blocked_users_text_and_kb(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.assertIn("Koi blocked user nahi hai",
                      bm.blocked_users_text(self.bot))
        self.assertEqual(
            _kb_callbacks(bm.blocked_users_kb(self.bot)), ["back"])
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        bm.set_bot_user_blocked(self.store, self.bot, 777, True)
        got = self.store.get_bot(self.bot["id"])
        text = bm.blocked_users_text(got)
        self.assertIn("Total blocked: 2", text)
        self.assertIn("Rahul — `555`", text)
        self.assertIn("Priya — `777`", text)
        cbs = _kb_callbacks(bm.blocked_users_kb(got))
        self.assertIn(f"bublock:{self.bot['id']}:555", cbs)
        self.assertIn(f"bublock:{self.bot['id']}:777", cbs)
        labels = [b.text for row in bm.blocked_users_kb(got)
                  .inline_keyboard for b in row]
        self.assertIn("✅ Rahul unblock karo", labels)
        # Unblocked users never appear on the list.
        bm.set_bot_user_blocked(self.store, self.bot, 555, False)
        got = self.store.get_bot(self.bot["id"])
        self.assertNotIn("Rahul", bm.blocked_users_text(got))
        self.assertIn("Priya", bm.blocked_users_text(got))

    def test_users_screen_links_blocked_list(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.assertNotIn(f"bblocked:{self.bot['id']}",
                         _kb_callbacks(bm.bot_users_kb(self.bot)))
        self.assertNotIn("Blocked users:",
                         bm.bot_users_text(self.bot))
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        got = self.store.get_bot(self.bot["id"])
        self.assertIn(f"bblocked:{self.bot['id']}",
                      _kb_callbacks(bm.bot_users_kb(got)))
        self.assertIn("🚫 Blocked users: 1",
                      bm.bot_users_text(got))
        self.assertIn("🚫 Rahul", bm.bot_users_text(got))

    def test_botuserblock_confirm_screen(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        nav = bm.NavStack()
        nav.push("botuserblock_confirm", bot_id=self.bot["id"],
                 user_id=555)
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("block kar dun?", text)
        self.assertIn(f"buserblock_yes:{self.bot['id']}:555",
                      _kb_callbacks(kb))
        # Blocked: the same screen asks to unblock instead.
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        text, kb = bm.screen_for(self.store, nav, 111)
        self.assertIn("unblock kar dun?", text)
        # The owner never gets a confirm screen.
        nav2 = bm.NavStack()
        nav2.push("botuserblock_confirm", bot_id=self.bot["id"],
                  user_id=111)
        text2, _ = bm.screen_for(self.store, nav2, 111)
        self.assertIn("block nahi kar sakte", text2)

    def test_blocked_ids_export_import_roundtrip(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        raw = bm.export_single_bot_bytes(self.store, self.bot)
        store2, _ = _make_store()
        ok, info = bm.import_data_bytes(store2, raw)
        self.assertTrue(ok, info)
        got = store2.get_bot(self.bot["id"])
        self.assertTrue(bm.is_bot_user_blocked(got, 555))

    def test_blocked_user_gets_polite_notice_not_silence(self):
        # PIN (v1.1.10, deliberate deviation from the brief's "no
        # reply"): a blocked user gets exactly one polite notice
        # (BOT_BLOCKED_MSG) — never a command, keyword or AI
        # reply, and never counted. The notice text is the pin;
        # the no-counting part is driven in TestV1144Flows.
        self.assertEqual(bm.BOT_BLOCKED_MSG,
                         "Is bot par aapko rok diya gaya hai 🙂")

    # -- (e) Broadcast to one group -----------------------------------
    def test_one_group_recipients(self):
        bm.record_bot_group(self.bot, -100)
        bm.record_bot_group(self.bot, -200)
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "one_group",
                                        group_id=-100), [-100])
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "one_group",
                                        group_id=-200), [-200])
        # An untracked group → nobody, never "all".
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "one_group",
                                        group_id=-300), [])
        # No group picked → nobody.
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "one_group"), [])
        # A string id still resolves (session values are strings).
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "one_group",
                                        group_id="-100"), [-100])
        # Damaged group id → nobody.
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "one_group",
                                        group_id="abc"), [])
        # The old targets are untouched by the new signature.
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "groups"),
            [-100, -200])
        self.assertEqual(
            bm.bot_broadcast_recipients(self.bot, "all"), [555])

    def test_bbc_target_labels_has_one_group(self):
        self.assertEqual(bm.BBC_TARGET_LABELS["one_group"],
                         "Sirf ek group")
        self.assertEqual(bm.BBC_TARGET_LABELS["all"], "All users")
        self.assertEqual(bm.BBC_TARGET_LABELS["groups"], "Groups only")

    def test_bbc_target_kb_has_one_group_button(self):
        cbs = _kb_callbacks(bm.bbc_target_kb(self.bot))
        self.assertIn(f"bbc_grouppick:{self.bot['id']}", cbs)
        self.assertIn(f"bbc_target:{self.bot['id']}:groups", cbs)
        self.assertIn(f"bbc_target:{self.bot['id']}:all", cbs)

    def test_group_pick_screen_no_groups(self):
        text, kb = bm.bbc_group_pick_screen(self.bot)
        self.assertIn("koi group nahi hai", text)
        # The manage keyboard is offered (owner can go back).
        self.assertIn(f"toggle:{self.bot['id']}",
                      _kb_callbacks(kb))

    def test_group_pick_screen_lists_groups(self):
        bm.record_bot_group(self.bot, -100)
        bm.record_bot_group(self.bot, -200)
        text, kb = bm.bbc_group_pick_screen(self.bot)
        self.assertIn("Kis group ko bhejna hai?", text)
        cbs = _kb_callbacks(kb)
        self.assertIn(f"bbc_group:{self.bot['id']}:-100", cbs)
        self.assertIn(f"bbc_group:{self.bot['id']}:-200", cbs)
        # The plain group-picker keyboard has the same buttons.
        self.assertEqual(
            cbs, _kb_callbacks(bm.bbc_group_pick_kb(self.bot)))


class TestV1144Flows(unittest.IsolatedAsyncioTestCase):
    """v1.1.44 flows: goodbye toggle + text editor, the leave
    handler, block Confirm + Blocked users list, broadcast to one
    group end-to-end."""

    OWNER = 7966027018

    def setUp(self):
        self.store, _ = _make_store()
        self.bot = _make_bot(self.store, owner=self.OWNER)
        self.store.set_bot(self.bot)

    def tearDown(self):
        bm.CHILD_CLIENTS.clear()

    # -- (b) Goodbye toggle + text editor flow -----------------------
    async def test_goodbye_toggle_and_text_flow(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"gbye:{self.bot['id']}")
            text = q.message.edited[-1][0]
            self.assertIn("Group goodbye: ON", text)
            self.assertTrue(bm.is_group_goodbye_enabled(
                self.store.get_bot(self.bot["id"])))
            # The manage keyboard shows the goodbye buttons.
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"gbye:{self.bot['id']}", cbs)
            self.assertIn(f"gbyetext:{self.bot['id']}", cbs)
            # Text editor: type a custom goodbye.
            q2 = await h.callback(f"gbyetext:{self.bot['id']}")
            self.assertEqual(h.sess()["mode"], "gbyetext")
            self.assertIn("{name}", q2.message.edited[-1][0])
            msg = await h.text("Alvida {name}! 👋")
            self.assertIn("Group goodbye set ho gaya",
                          msg.replied[-1][0])
            self.assertIn("Alvida {name}! 👋", msg.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "idle")
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                ["group_goodbye_text"], "Alvida {name}! 👋")
            # Too long → stays in the editor.
            await h.callback(f"gbyetext:{self.bot['id']}")
            msg2 = await h.text("x" * 301)
            self.assertIn("lamba", msg2.replied[-1][0])
            self.assertEqual(h.sess()["mode"], "gbyetext")
            # Toggle back OFF.
            await h.callback(f"gbye:{self.bot['id']}")
            self.assertFalse(bm.is_group_goodbye_enabled(
                self.store.get_bot(self.bot["id"])))

    async def test_goodbye_toggle_other_user_cannot(self):
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"gbye:{self.bot['id']}")
            # The tap re-renders the current screen (same as the
            # gwelcome: toggle) but the goodbye stays OFF.
            self.assertFalse(bm.is_group_goodbye_enabled(
                self.store.get_bot(self.bot["id"])))
            self.assertNotIn("Group goodbye: ON",
                             q.message.edited[-1][0])

    # -- (b) The leave handler ----------------------------------------
    async def _goodbye(self):
        app = Client("t-child-v1144", api_id=123, api_hash="abc",
                     bot_token="test-token")
        bm._register_child_handlers(app, self.bot["id"])
        await asyncio.sleep(0.1)
        for handlers in app.dispatcher.groups.values():
            for hh in handlers:
                if hh.callback.__name__ == "_goodbye":
                    return hh.callback
        self.fail("child _goodbye handler not found")

    class _FakeMember:
        def __init__(self, uid, name, is_bot=False):
            self.id = uid
            self.first_name = name
            self.is_bot = is_bot

    class _FakeChat:
        def __init__(self, ctype):
            self.type = ctype

    class _FakeLeaveMsg:
        def __init__(self, member, ctype="group"):
            self.left_chat_member = member
            self.chat = TestV1144Flows._FakeChat(ctype)
            self.replied = []

        async def reply_text(self, text, **_kw):
            self.replied.append(text)

    async def test_goodbye_handler_sends_on_leave(self):
        old_store = bm.STORE
        bm.STORE = self.store
        try:
            bm.set_group_goodbye_enabled(self.store, self.bot, True)
            self.bot["on"] = True
            self.store.set_bot(self.bot)
            goodbye = await self._goodbye()
            msg = self._FakeLeaveMsg(
                self._FakeMember(555, "Rahul"))
            await goodbye(None, msg)
            self.assertEqual(len(msg.replied), 1)
            self.assertIn("Rahul", msg.replied[0])
            # Never counted in msg stats.
            self.assertEqual(
                self.store.get_bot(self.bot["id"])
                .get("msg_count", 0), 0)
        finally:
            bm.STORE = old_store

    async def test_goodbye_handler_off_sends_nothing(self):
        old_store = bm.STORE
        bm.STORE = self.store
        try:
            self.bot["on"] = True
            self.store.set_bot(self.bot)
            goodbye = await self._goodbye()
            msg = self._FakeLeaveMsg(
                self._FakeMember(555, "Rahul"))
            await goodbye(None, msg)
            self.assertEqual(msg.replied, [])
            # A bot leaving never gets a goodbye either.
            bm.set_group_goodbye_enabled(self.store, self.bot, True)
            msg2 = self._FakeLeaveMsg(
                self._FakeMember(777, "SomeBot", is_bot=True))
            await goodbye(None, msg2)
            self.assertEqual(msg2.replied, [])
            # A private-chat leave never gets one either.
            msg3 = self._FakeLeaveMsg(
                self._FakeMember(555, "Rahul"), ctype="private")
            await goodbye(None, msg3)
            self.assertEqual(msg3.replied, [])
        finally:
            bm.STORE = old_store

    # -- (d) Block Confirm + Blocked users list flow ------------------
    async def test_block_confirm_and_blocked_list_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_user(self.bot, 777, "Priya")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"busers:{self.bot['id']}")
            q = await h.callback(f"buser:{self.bot['id']}:555")
            self.assertIn("Allowed", q.message.edited[-1][0])
            # Block asks first — nothing changes on the tap.
            q2 = await h.callback(f"buserblock:{self.bot['id']}:555")
            self.assertIn("block kar dun?", q2.message.edited[-1][0])
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))
            # Back from the confirm leaves him unblocked.
            q2b = await h.callback("back")
            self.assertIn("Allowed", q2b.message.edited[-1][0])
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))
            # Confirm for real this time.
            await h.callback(f"buserblock:{self.bot['id']}:555")
            q3 = await h.callback(
                f"buserblock_yes:{self.bot['id']}:555")
            self.assertIn("Blocked", q3.message.edited[-1][0])
            self.assertTrue(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))
            # The Users screen now links the Blocked users list.
            q4 = await h.callback("back")
            self.assertIn("🚫 Rahul", q4.message.edited[-1][0])
            cbs4 = _kb_callbacks(q4.message.edited[-1][1])
            self.assertIn(f"bblocked:{self.bot['id']}", cbs4)
            q5 = await h.callback(f"bblocked:{self.bot['id']}")
            self.assertIn("Blocked users", q5.message.edited[-1][0])
            self.assertIn("Rahul — `555`", q5.message.edited[-1][0])
            self.assertNotIn("Priya", q5.message.edited[-1][0])
            cbs5 = _kb_callbacks(q5.message.edited[-1][1])
            self.assertIn(f"bublock:{self.bot['id']}:555", cbs5)
            # Unblock from the list (confirm step again).
            q6 = await h.callback(f"bublock:{self.bot['id']}:555")
            self.assertIn("unblock kar dun?",
                          q6.message.edited[-1][0])
            q7 = await h.callback(
                f"buserblock_yes:{self.bot['id']}:555")
            self.assertNotIn("Rahul", q7.message.edited[-1][0])
            self.assertIn("Koi blocked user nahi hai",
                          q7.message.edited[-1][0])
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))

    async def test_block_confirm_other_user_cannot(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store, user_id=999) as h:
            q = await h.callback(f"buserblock:{self.bot['id']}:555")
            # No confirm screen for a non-owner — nothing edits.
            self.assertEqual(q.message.edited, [])
            q2 = await h.callback(
                f"buserblock_yes:{self.bot['id']}:555")
            # The tap re-renders the current screen (the confirm's
            # Back step sits outside the owner check) but nothing
            # is blocked.
            self.assertNotIn("Blocked", q2.message.edited[-1][0])
            self.assertFalse(bm.is_bot_user_blocked(
                self.store.get_bot(self.bot["id"]), 555))

    async def test_blocked_user_gets_notice_and_no_count(self):
        # PIN (v1.1.10): a blocked user gets exactly the one
        # polite notice — no reply handling, no counting.
        self.bot["ai_chat"] = True
        self.bot["keywords"] = {"hi": "Hiee! 🙂"}
        self.store.set_bot(self.bot)
        bm.set_bot_user_blocked(self.store, self.bot, 555, True)
        old_store = bm.STORE
        old_sessions = bm.SESSIONS
        old_master = bm.MASTER_CLIENT
        bm.STORE = self.store
        bm.SESSIONS = {}
        bm.MASTER_CLIENT = _FakeClient()
        try:
            app = Client("t-child-v1144b", api_id=123, api_hash="abc",
                     bot_token="test-token")
            bm._register_child_handlers(app, self.bot["id"])
            await asyncio.sleep(0.1)
            route = None
            for handlers in app.dispatcher.groups.values():
                for hh in handlers:
                    if hh.callback.__name__ == "_route":
                        route = hh.callback
            self.assertIsNotNone(route)
            msg = TestV1123ChildRoute._FakeChildMsg(555, "Rahul",
                                                    "hi there")
            await route(None, msg)
            self.assertEqual(msg.replied, [bm.BOT_BLOCKED_MSG])
            got = self.store.get_bot(self.bot["id"])
            self.assertEqual(got.get("msg_count", 0), 0)
            self.assertEqual(got.get("ai_replies", 0), 0)
        finally:
            bm.STORE = old_store
            bm.SESSIONS = old_sessions
            bm.MASTER_CLIENT = old_master

    # -- (e) Broadcast to one group flow ------------------------------
    async def test_broadcast_one_group_flow(self):
        bm.record_bot_user(self.bot, 555, "Rahul")
        bm.record_bot_group(self.bot, -100)
        bm.record_bot_group(self.bot, -200)
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc:{self.bot['id']}")
            cbs = _kb_callbacks(q.message.edited[-1][1])
            self.assertIn(f"bbc_grouppick:{self.bot['id']}", cbs)
            # Pick the group.
            q2 = await h.callback(f"bbc_grouppick:{self.bot['id']}")
            self.assertIn("Kis group ko bhejna hai?",
                          q2.message.edited[-1][0])
            cbs2 = _kb_callbacks(q2.message.edited[-1][1])
            self.assertIn(f"bbc_group:{self.bot['id']}:-100", cbs2)
            self.assertIn(f"bbc_group:{self.bot['id']}:-200", cbs2)
            q3 = await h.callback(f"bbc_group:{self.bot['id']}:-100")
            self.assertIn("1 group (`-100`) ko jayega",
                          q3.message.edited[-1][0])
            self.assertEqual(h.sess()["bbc_target"], "one_group")
            self.assertEqual(h.sess()["bbc_group"], -100)
            # Type the message → preview names the one group.
            preview = await h.text("Hello group! 👋")
            self.assertIn("Sirf ek group (-100)",
                          preview.replied[-1][0])
            self.assertIn("1 group ko jayega",
                          preview.replied[-1][0])
            # Send: ONLY -100 gets it, not -200, not the user.
            fake = _FakeClient()
            q4 = _FakeQuery(self.OWNER, "bbc_send")
            await h.cbs["_callbacks"](fake, q4)
            self.assertEqual(fake.sent, [(-100, "Hello group! 👋")])
            self.assertEqual(h.sess()["bbc_target"], "all")
            self.assertIsNone(h.sess()["bbc_group"])
            self.assertIn("1/1", q4.message.edited[-1][0])
            self.assertIn("group ko bheja", q4.message.edited[-1][0])
            # History records the one-group target.
            history = self.store.get_bot(self.bot["id"]).get(
                "broadcast_history", [])
            self.assertTrue(history)
            self.assertIn("Sirf ek group (-100)",
                          history[-1]["target"])

    async def test_broadcast_one_group_no_groups_polite(self):
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            q = await h.callback(f"bbc_grouppick:{self.bot['id']}")
            self.assertIn("koi group nahi hai",
                          q.message.edited[-1][0])

    async def test_broadcast_one_group_vanished_sends_nothing(self):
        # The group is untracked between pick and send: nothing
        # goes out (the send path re-checks the group).
        bm.record_bot_group(self.bot, -100)
        self.store.set_bot(self.bot)
        async with _MasterHarness(self.store,
                                  user_id=self.OWNER) as h:
            h.sess()["nav"].push("manage", bot_id=self.bot["id"])
            await h.callback(f"bbc_grouppick:{self.bot['id']}")
            await h.callback(f"bbc_group:{self.bot['id']}:-100")
            preview = await h.text("Hello group!")
            self.assertIn("1 group ko jayega",
                          preview.replied[-1][0])
            bot = self.store.get_bot(self.bot["id"])
            bot["groups"] = []
            self.store.set_bot(bot)
            fake = _FakeClient()
            q = _FakeQuery(self.OWNER, "bbc_send")
            await h.cbs["_callbacks"](fake, q)
            self.assertEqual(fake.sent, [])
            self.assertIn("0/0", q.message.edited[-1][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
