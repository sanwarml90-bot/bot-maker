"""Tests for Bot Creater v1.1.1. Run: python test_bot_maker.py (exit code 0 = pass).

Covers: JSON store save/load, max-3-bots enforcement, child command routing,
agent-loop completion marker + step cap, token verification (mocked getMe),
Back-button navigation state, templates, log cap, draft cleanup,
Owner Panel (owner gating, dashboard counts, maintenance toggle,
broadcast recipients, AI model picker, key status, prompt reset).
No network, no real tokens, no Telegram calls.
"""

import asyncio
import json
import os
import re
import sys
import tempfile
import time
import unittest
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
