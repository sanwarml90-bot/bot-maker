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
import sys
import tempfile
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

        old_chat = bm.openrouter_chat
        bm.openrouter_chat = lambda messages, model=None, **_kw: (
            None, "AI error 429")
        try:
            msg = _FakeClientMsg()
            await bm._run_agent_for_user(
                msg, self.store, {}, self.bot["id"], "banao")
        finally:
            bm.openrouter_chat = old_chat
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
        self.assertNotIn("sk-or-", src)
        self.assertNotIn("gsk_", src)
        self.assertNotIn("AIza", src)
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
        self.assertEqual(self.store.get_ai_model(), bm.OPENROUTER_MODEL)
        model_id = bm.AI_MODELS[1]["id"]
        self.assertTrue(self.store.set_ai_model(model_id))
        self.assertEqual(self.store.get_ai_model(), model_id)
        self.assertFalse(self.store.set_ai_model("no-such-model"))
        self.assertEqual(self.store.get_ai_model(), model_id)

    def test_default_model_is_in_picker(self):
        # The configured default must be pickable — otherwise the
        # Owner Panel shows a model that cannot be re-selected.
        self.assertIn(bm.OPENROUTER_MODEL,
                      {m["id"] for m in bm.AI_MODELS})

    def test_stale_saved_model_falls_back_to_default(self):
        # A model saved from the old picker (no longer served free)
        # must not 404 forever — it falls back to the default.
        self.store.set_setting(
            "ai_model", "meta-llama/llama-3.3-70b-instruct:free")
        self.assertEqual(self.store.get_ai_model(), bm.OPENROUTER_MODEL)

    def test_ai_model_and_settings_persist_across_reload(self):
        self.store.set_ai_model(bm.AI_MODELS[2]["id"])
        self.store.set_setting("maintenance", True)
        reloaded = bm.Store(self.store.path)
        self.assertEqual(reloaded.get_ai_model(), bm.AI_MODELS[2]["id"])
        self.assertTrue(reloaded.get_setting("maintenance"))

    def test_ai_key_status(self):
        old = os.environ.get("OPENROUTER_API_KEY")
        try:
            os.environ["OPENROUTER_API_KEY"] = "sk-test"
            self.assertIn("Set", bm.ai_key_status())
            self.assertNotIn("sk-test", bm.ai_key_status())
            os.environ["OPENROUTER_API_KEY"] = ""
            self.assertIn("Not set", bm.ai_key_status())
            os.environ.pop("OPENROUTER_API_KEY", None)
            self.assertIn("Not set", bm.ai_key_status())
        finally:
            if old is None:
                os.environ.pop("OPENROUTER_API_KEY", None)
            else:
                os.environ["OPENROUTER_API_KEY"] = old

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
