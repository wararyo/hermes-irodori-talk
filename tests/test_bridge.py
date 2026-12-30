import asyncio
import base64
import importlib.util
import http.client
import json
import os
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest import mock

from aiohttp import web

from server.rescue import offers_more
from tests.test_irodori_talk_deadline_hook import load_deadline

ROOT = Path(__file__).resolve().parent.parent
# hermes の代わり。引数の [秒, 出来事] を順に流す
FAKE = """
import json, sys, time
for wait, event in json.loads(sys.argv[1]):
    time.sleep(wait)
    if event is None: sys.exit(1)
    print(json.dumps(event), flush=True)
"""
TOOL, DONE = {"type": "tool_use", "name": "web"}, {"type": "tool_result", "name": "web"}


# Gateway が返す添付のパス。OS に合った絶対パスにする
PHOTO = str(ROOT / "photo.jpg")


def readable_by_others(path, allowed):
    """ほかのユーザーが読めるかどうかを変える。"""
    if sys.platform == "win32":
        users = "*S-1-5-32-545"
        change = f"/grant {users}:(R)" if allowed else f"/remove {users}"
        assert os.system(f'icacls "{path}" {change} >nul') == 0  # subprocess は fixture が差し替えている
    else:
        path.chmod(0o644 if allowed else 0o600)


def text(t):
    return {"type": "text", "text": t}


def result(t):
    return {"type": "result", "exit_code": 0, "text": t, "session_id": "s1"}


def load_bridge(folder):
    with mock.patch.dict(os.environ, {"IRODORI_TALK_BRIDGE_BASE": folder}):
        spec = importlib.util.spec_from_file_location("bridge", ROOT / "app/bridge.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class BridgeProfileTest(unittest.TestCase):
    def test_defaults_to_native_server_loopback(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_bridge(folder).BIND_HOST, "127.0.0.1")

    def test_session_fallback_uses_selected_profile_database(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / "profile with #"
            profile.mkdir()
            with closing(sqlite3.connect(profile / "state.db")) as con, con:
                con.execute("create table sessions (id, source, started_at)")
                con.execute("insert into sessions values ('profile-session', 'oneshot', 1)")
            with mock.patch.dict(os.environ, {"HERMES_HOME": str(profile), "IRODORI_TALK_HERMES_HOME": folder}):
                self.assertEqual(load_bridge(folder)._find_latest_oneshot_sid(), "profile-session")


class ChatTest(unittest.TestCase):
    """つながっていないとき (hermes chat で実行する)。"""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.b = load_bridge(self.dir.name)
        self.b._write_sid("s1")
        self.runs, self.sent, self.events, self.gone, self.after = [], [], [], False, None
        # Exercise the transport independently of the production admission guard.
        self.b._require_voice_policy = lambda _: None
        popen, test = self.b.subprocess.Popen, self

        def start(cmd, **kw):
            test.runs.append(cmd)
            script = test.after if len(test.runs) > 1 and test.after else test.script
            return popen([sys.executable, "-c", FAKE, json.dumps(script)], **kw)

        class Gateway:
            def __init__(self, env): pass
            def close(self): pass

            def call(self, method, **params):
                test.sent.append((method, params.get("text", "")))
                return {"session_id": "s1", "running": True, "execution_generation": 3}
        for patch in (mock.patch.object(self.b.subprocess, "Popen", start), mock.patch.object(self.b, "_Gateway", Gateway), mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.dir.cleanup)

    def emit(self, ev):
        if self.gone:
            raise BrokenPipeError
        self.events.append(ev)

    def ask(self, script, budget=30.0, **kw):
        self.script, self.b.BUDGET_SEC = script, budget
        return self.b.ask_hermes("調べて", emit=self.emit, **kw)

    def spoken(self):
        return "".join(e["text"] for e in self.events if e["type"] == "delta")

    def test_new_session_does_not_notify_the_phone(self):
        self.b._clear_sid()
        self.ask([[0, result("はい")]])
        self.assertEqual(self.runs[0][self.runs[0].index("--source") + 1], "oneshot")
        self.assertIn(self.b.STEER_TEXT, self.runs[0][-1])  # oneshot では Hermes がこの説明を省く

    def test_quick_answer_is_untouched(self):
        self.assertEqual(self.ask([[0, TOOL], [0, DONE], [0, text("晴れです。")], [0, result("晴れです。")]]), "晴れです。")
        self.assertEqual((self.sent, self.spoken(), len(self.runs)), ([], "晴れです。", 1))

    def test_told_to_wrap_up_while_a_tool_is_running(self):
        # 予算4秒なら 4*0.8-3=0.2秒で伝え始めるが、道具が動くまで待つ
        self.ask([[1.0, TOOL], [1.0, DONE], [0, text("途中まで。")], [0, result("途中まで。")]], 4.0)
        self.assertEqual([m for m, _ in self.sent], ["session.resume", "session.steer"])
        self.assertIn(self.b.OFFER_TEXT, self.sent[1][1])

    def test_not_told_once_answering(self):
        self.ask([[1.0, text("答え")], [0.6, text("です。")], [0, result("答えです。")]], 4.0)
        self.assertNotIn("session.steer", [m for m, _ in self.sent])

    def test_deadline_is_written_for_a_known_session_only(self):
        seen = []
        with mock.patch.object(self.b, "_clear_deadline", lambda: seen.append(self.b._DEADLINE_FILE.exists())):
            self.ask([[0, result("はい")]])
            self.assertEqual(json.loads(self.b._DEADLINE_FILE.read_text(encoding="utf-8"))["sid"], "s1")
            self.b._DEADLINE_FILE.unlink()
            self.b._clear_sid()
            self.ask([[0, result("はい")]])
        self.assertEqual(seen, [True, False])
        self.ask([[0, result("はい")]])
        self.assertFalse(self.b._DEADLINE_FILE.exists())

    def test_deep_does_not_offer_again(self):
        self.b.DEEP_BUDGET_SEC = 4.0
        self.ask([[0, TOOL], [1.5, DONE], [0, result("x")]], deep=True)
        self.assertNotIn(self.b.OFFER_TEXT, self.sent[1][1])

    def test_stopped_at_twice_the_budget_then_answers_with_what_it_has(self):
        self.after = [[0, text("分かったのはここまで。")], [0, result("分かったのはここまで。")]]
        self.assertEqual(self.ask([[0, TOOL], [20, DONE]], 0.5), "分かったのはここまで。")
        self.assertEqual((self.sent[-1][0], len(self.runs), self.spoken()), ("session.interrupt", 2, "分かったのはここまで。"))
        self.assertIn(self.b.FINISH_TEXT, self.runs[1][-1])  # 依頼そのものは送り直さない
        self.assertNotIn("質問: ", self.runs[1][-1])

    def test_fixed_words_when_it_cannot_even_finish(self):
        self.after = [[0, None]]
        answer = self.ask([[0, TOOL], [20, DONE]], 0.5)
        self.assertTrue(offers_more(answer))
        self.assertEqual((answer, len(self.runs)), (self.spoken(), 2))

    def test_cancel_stops_hermes(self):
        self.gone = True
        with self.assertRaises(self.b._Gone):
            self.ask([[0, TOOL], [20, DONE]])
        self.assertEqual((self.sent[-1][0], len(self.runs)), ("session.interrupt", 1))

    def test_retries_only_when_nothing_was_started(self):
        with self.assertRaises(RuntimeError):
            self.ask([[0, None]])
        self.assertEqual((["--resume" in c for c in self.runs]), [True, False])
        self.runs.clear()
        self.b._write_sid("s1")
        with self.assertRaises(self.b._Failed):
            self.ask([[0, TOOL], [0, None]])
        self.assertEqual(len(self.runs), 1)

    def test_waits_with_the_same_session_while_hermes_restarts(self):
        down, tries = "hermes exited 1: Error: Gateway inaccessible: invalid_control_peer", []

        def run(args, *_, **kw):
            tries.append(args)
            if len(tries) < 3:
                raise RuntimeError(down)
            return "はい", "s1"
        with mock.patch.object(self.b, "_run_hermes", run), mock.patch.object(self.b.time, "sleep"):
            self.assertEqual(self.b.ask_hermes("調べて", emit=self.emit), "はい")
        self.assertEqual((tries, self.b._read_sid()), ([["--resume", "s1"]] * 3, "s1"))
        self.b.WAIT_SEC = -1
        tries.clear()
        with mock.patch.object(self.b, "_run_hermes", run), self.assertRaises(RuntimeError):
            self.b.ask_hermes("調べて", emit=self.emit)
        self.assertEqual((len(tries), self.b._read_sid()), (1, "s1"))

    def test_offer_matches_the_server(self):
        self.assertTrue(offers_more(self.b.OFFER_TEXT))


def ev(kind, payload=None, admission="a1"):
    return {"type": kind, "admission_id": admission, "execution_generation": 7, "payload": payload or {}}


def delta(t):
    return ev("message.delta", {"text": t})


def complete(t, outcome="completed"):
    return ev("message.complete", {"text": t, "outcome": outcome})


class FakeHermes:
    """gateway のふりをする WebSocket サーバー。script の [秒, 出来事] を、依頼のたびに順に流す。"""

    def __init__(self):
        self.calls, self.scripts, self.refuse, self.made, self.sockets = [], [], {}, None, []
        self.explicit_attachments = self.bad_receipt = False
        self.config = {}
        self.drop_before_receipt = False
        self.loop, ready = asyncio.new_event_loop(), threading.Event()

        async def start():
            app = web.Application()
            app.router.add_get("/api/ws", self.serve)
            self.runner = web.AppRunner(app, shutdown_timeout=0.1)
            await self.runner.setup()
            site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await site.start()
            self.port = site._server.sockets[0].getsockname()[1]
            ready.set()

        def run():
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(start())
            self.loop.run_forever()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        ready.wait(5)

    def do(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    async def _drop(self):
        for ws in self.sockets:
            await ws.close()

    def drop(self):
        self.do(self._drop())

    def stop(self):
        self.drop()
        self.do(self.runner.cleanup())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()

    async def play(self, ws, script):
        for wait, event in script:
            await asyncio.sleep(wait)
            if event is None:
                return await ws.close()
            await ws.send_json({"jsonrpc": "2.0", "method": "event", "params": event})

    async def serve(self, request):
        ws = web.WebSocketResponse(protocols=["hermes-gateway-v1"], max_msg_size=2**25)
        await ws.prepare(request)
        self.sockets.append(ws)
        await ws.ping()
        tasks = []
        described = False
        async for m in ws:
            q = json.loads(m.data)
            self.calls.append((q["method"], q["params"]))
            if q["method"] in self.refuse:
                await ws.send_json({"id": q["id"], "error": {"message": self.refuse[q["method"]]}})
                continue
            if q["method"] == "runtime.describe":
                described = True
                result = {"capabilities": ["durable-admission-v1"]}
            elif q["method"] == "config.get":
                result = self.config[q["params"]["key"]]
            elif q["method"] == "image.attach_bytes" and self.explicit_attachments:
                if not described:
                    await ws.send_json({"id": q["id"], "error": {"message": "runtime not described"}})
                    continue
                result = {"attached": True, "path": PHOTO, "mime": "image/jpeg"}
            elif q["method"] == "session.create":
                result = {"session_id": "live1", "stored_session_id": "s1"}
            elif q["method"] == "session.resume":
                made = self.made or {"model": "deepseek-v4.1-flash-1214", "provider": "openrouter", "reasoning": "low"}
                result = {"session_id": "live1", "running": True, "execution_generation": 7, "info": {"launch_request": made}, "messages": ["あ" * 70000]}
            else:
                result = {"status": "queued"} if self.bad_receipt else {"admission_id": "a1", "status": "queued"}
            if q["method"] == "prompt.submit" and self.drop_before_receipt:
                await ws.close()
                break
            await ws.send_json({"id": q["id"], "result": result})
            if q["method"] == "prompt.submit":
                tasks.append(asyncio.create_task(self.play(ws, self.scripts.pop(0))))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return ws


class ManagedGatewayFixture:
    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        folder = self.contexts.enter_context(tempfile.TemporaryDirectory())
        self.env = {"IRODORI_TALK_MANAGED": "1", "HERMES_HOME": folder, "IRODORI_TALK_BRIDGE_GATEWAY": "1"}
        self.contexts.enter_context(mock.patch.dict(os.environ, self.env))
        self.b = load_bridge(folder)
        self.hermes = FakeHermes()
        self.addCleanup(self.hermes.stop)
        self.events, self.logs, self.control_calls = [], [], []
        self.reply = {"runtime_protocol": 1, "state": "ready", "instance_id": "owner1",
                      "api_origin": f"http://127.0.0.1:{self.hermes.port}",
                      "capabilities": ["session-authority-v1"],
                      "served_profiles": [{"home": folder, "profile_id": "profile1"}]}
        for action in ("run", "Popen"):
            self.contexts.enter_context(mock.patch.object(
                self.b.subprocess, action, side_effect=AssertionError("managed mode spawned a CLI")))
        self.contexts.enter_context(mock.patch.object(self.b, "_log", self.logs.append))

    def control(self, home=None):
        test = self

        class Control(socketserver.StreamRequestHandler):
            def handle(self):
                request = json.loads(self.rfile.readline())
                test.control_calls.append(request)
                result = test.reply if request["verb"] == "identify" else {
                    "ticket": "never-log-this-ticket", "runtime_protocol": 1,
                    "instance_id": "owner1", "profile_id": "profile1"}
                self.wfile.write(json.dumps({"ok": True, "protocol": 1,
                                             "id": request["id"], "result": result}).encode() + b"\n")

        home = Path(home or self.env["HERMES_HOME"])
        if sys.platform == "win32":
            from tests.fixtures.windows_pipe import PipeServer
            server = PipeServer(home, Control)
            self.addCleanup(server.close)
            return
        path = home / "gateway.sock"
        server = self.contexts.enter_context(socketserver.UnixStreamServer(str(path), Control))
        path.chmod(0o600)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

    def connect(self):
        self.control()
        gw = self.b._gateway = self.b._Gateway(dict(os.environ))
        self.addCleanup(gw.close)


@unittest.skipUnless(sys.platform in ("linux", "win32"), "managed attach uses OS peer credentials")
class ManagedGatewayTest(ManagedGatewayFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.b._require_voice_policy = lambda _: None

    def test_creates_and_reuses_session_without_any_hermes_child(self):
        self.connect()
        self.hermes.scripts = [[(0, complete("はい。"))], [(0, complete("続き。"))]]
        self.assertEqual(self.b.ask_hermes("調べて"), "はい。")
        self.assertEqual(self.b._read_sid(), "s1")
        self.assertEqual(self.b.ask_hermes("続けて", emit=self.events.append), "続き。")
        self.assertEqual([m for m, _ in self.hermes.calls], ["session.create", "prompt.submit", "prompt.submit"])
        creation = self.hermes.calls[0][1]
        self.assertTrue(creation.pop("request_id"))
        self.assertEqual(creation, {"source": "oneshot"})
        self.assertEqual(self.hermes.calls[1][1]["session_id"], "live1")
        self.assertIs(self.hermes.calls[1][1]["finite"], True)
        self.assertEqual(self.control_calls[-1]["params"], {
            "purpose": "interactive", "profile_id": "profile1", "instance_id": "owner1"})

    def test_deadline_file_known_during_turn_and_cleared_after(self):
        self.connect()
        seen = {}

        def emit(event):
            path = Path(self.env["HERMES_HOME"]) / "irodori-talk.deadline.json"
            if path.exists():
                seen.update(json.loads(path.read_text()))

        # emit まで届くtextイベントで締め切りファイルを読むため、text入りで完了させる
        self.hermes.scripts = [[(0, ev("message.delta", {"text": "はい"})), (0, complete("はい。"))]]
        before = time.time()
        self.assertEqual(self.b.ask_hermes("調べて", emit=emit), "はい。")
        self.assertEqual(seen.get("sid"), "s1")
        self.assertEqual(seen.get("target"), "live1")
        # 通常予算30秒の8割後から締め切りが効く
        self.assertTrue(before + 20 < seen["wrap_at"] < before + 30)
        self.assertGreater(seen["expires_at"], seen["wrap_at"])
        self.assertFalse((Path(self.env["HERMES_HOME"]) / "irodori-talk.deadline.json").exists())

    def deadline(self, deep=False, limit=None):
        """書かれた締め切り (何秒後から断るか, 何秒後に無効になるか, 文)。書かれなければ None。"""
        self.b._clear_deadline()
        now = time.time()
        self.b._write_deadline("s1", "live1", deep, limit)
        try:
            data = json.loads(self.b._DEADLINE_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return round(data["wrap_at"] - now), round(data["expires_at"] - now), data["message"]

    def test_deadline_follows_the_budget(self):
        spare = self.b.DEADLINE_SPARE_SEC
        wrap, expires, message = self.deadline()
        self.assertEqual((wrap, expires), (24, 60 + spare))
        self.assertIn(self.b.OFFER_TEXT, message)
        wrap, expires, message = self.deadline(deep=True)
        self.assertEqual((wrap, expires), (160, 240 + spare))
        self.assertNotIn(self.b.OFFER_TEXT, message)
        self.assertEqual(self.deadline(limit=25)[:2], (0, 25 + spare))  # 仕上げは最初から断る

    def test_zero_budget_has_no_deadline(self):
        self.b.BUDGET_SEC = self.b.DEEP_BUDGET_SEC = 0.0
        self.assertIsNone(self.deadline())
        self.assertIsNone(self.deadline(deep=True))
        self.assertEqual(self.deadline(limit=25)[0], 0)

    def test_refused_request_leaves_no_deadline(self):
        self.connect()
        self.hermes.refuse["prompt.submit"] = "busy"
        self.b.ask_hermes("調べて", emit=self.events.append)
        self.assertFalse(self.b._DEADLINE_FILE.exists())

    def test_deadline_left_by_a_crash_is_removed_at_start(self):
        self.b._write_deadline("s1", "live1", False, None)
        with mock.patch.object(self.b, "ThreadingHTTPServer") as server, mock.patch.object(self.b, "USE_GATEWAY", False):
            server.return_value.serve_forever.side_effect = lambda: self.assertFalse(self.b._DEADLINE_FILE.exists())
            self.b.main()
        server.return_value.serve_forever.assert_called_once()

    def think(self, *turns):
        """本物の締め切りフックを通してツールを呼ぶモデルのふりをする。turns は依頼ごとの、各ツールにかかる秒数。

        断られたツールは、Hermes 本体と同じく tool.start も tool.complete も出さない。
        """
        hook, ran, blocked, turns = load_deadline().DeadlineHook(self.env["HERMES_HOME"]), [], [], list(turns)

        async def play(ws, _):
            async def send(event):
                await ws.send_json({"jsonrpc": "2.0", "method": "event", "params": event})
            turn, tools = len(self.hermes.scripts), turns.pop(0)
            for seconds in tools:
                await asyncio.sleep(0.8)
                if refused := hook(tool_name="vision", session_id="s1"):
                    blocked.append((turn, refused["message"]))
                    continue
                ran.append(turn)
                await send(ev("tool.start"))
                await asyncio.sleep(seconds)
                await send(ev("tool.complete"))
            await send(complete("ここまで分かりました。"))
        self.hermes.play, self.hermes.scripts = play, [[] for _ in turns]
        return ran, blocked

    def test_blocked_tool_tells_what_the_steer_could_not(self):
        # 締め切りの1.5秒の時点では考え中 (道具は 0.8〜1.1秒)。次の道具は始まらないので、ステアは届かない
        self.connect()
        ran, blocked = self.think([0.3, 1])
        self.b.BUDGET_SEC = 1.5 / 0.8
        self.assertEqual(self.b.ask_hermes("調べて", emit=self.events.append), "ここまで分かりました。")
        self.assertEqual((len(ran), len(blocked)), (1, 1))
        self.assertNotIn("session.steer", [m for m, _ in self.hermes.calls])
        self.assertIn(self.b.OFFER_TEXT, blocked[0][1])

    def test_no_tool_runs_while_finishing(self):
        self.connect()
        ran, blocked = self.think([20], [0, 0])  # 最初の依頼は、道具の途中で止められる
        self.b.BUDGET_SEC = 2.0
        self.assertEqual(self.b.ask_hermes("調べて", emit=self.events.append), "ここまで分かりました。")
        self.assertIn("session.interrupt", [m for m, _ in self.hermes.calls])
        self.assertEqual((ran, [turn for turn, _ in blocked]), ([1], [0, 0]))

    def test_zero_budget_blocks_nothing(self):
        self.connect()
        ran, blocked = self.think([0, 0])
        self.b.BUDGET_SEC = 0.0
        self.b.ask_hermes("調べて", emit=self.events.append)
        self.assertEqual((len(ran), blocked), (2, []))

    def test_no_owner_returns_spoken_fallback_and_preserves_sid(self):
        self.b._write_sid("s1")
        with self.assertRaises(ConnectionError):
            self.b._Gateway(dict(os.environ))
        answer = self.b.ask_hermes("調べて", emit=self.events.append)
        self.assertIn("Gateway", answer)
        self.assertEqual(self.b._read_sid(), "s1")
        self.assertEqual(self.hermes.calls, [])

    def test_first_request_with_photo_does_not_send_a_bootstrap_prompt(self):
        self.connect()
        self.hermes.scripts = [[(0, complete("写真です。"))]]
        self.assertEqual(self.b.ask_hermes("何ですか", emit=self.events.append, photo="anBn"), "写真です。")
        self.assertEqual([m for m, _ in self.hermes.calls], ["session.create", "image.attach_bytes", "prompt.submit"])

    def test_native_describes_then_submits_only_the_explicit_photo(self):
        self.b.NATIVE_MANAGED = True
        self.hermes.explicit_attachments = True
        self.connect()
        self.hermes.scripts = [[(0, complete("写真です。"))], [(0, complete("続き。"))]]
        self.assertEqual(self.b.ask_hermes("何ですか", emit=self.events.append, photo="anBn"), "写真です。")
        self.assertEqual(self.b.ask_hermes("続き", emit=self.events.append), "続き。")
        self.assertEqual([m for m, _ in self.hermes.calls], ["runtime.describe", "session.create", "image.attach_bytes",
                                                             "prompt.submit", "prompt.submit"])
        self.assertEqual(self.hermes.calls[-2][1]["attachments"], [{"path": PHOTO, "mime": "image/jpeg"}])
        self.assertNotIn("attachments", self.hermes.calls[-1][1])

    def test_native_will_not_spawn_hermes_even_if_legacy_fallback_is_allowed(self):
        self.b.NATIVE_MANAGED = True
        self.b.CLI_FALLBACK = True
        self.b._down_since -= 100
        with self.assertRaises(ConnectionError):
            self.b._connect(dict(os.environ), True)
        self.assertEqual(self.b.ask_hermes("調べて", emit=self.events.append), self.b.NO_GATEWAY_TEXT)

    def test_native_does_not_retry_an_ambiguous_submit(self):
        self.b.NATIVE_MANAGED = True
        self.hermes.explicit_attachments = True
        self.connect()
        self.hermes.scripts = [[]]
        self.hermes.bad_receipt = True
        with self.assertRaises(self.b._Failed):
            self.b.ask_hermes("調べて", emit=self.events.append, photo="anBn")
        self.assertEqual([m for m, _ in self.hermes.calls].count("prompt.submit"), 1)
        self.assertFalse(self.b._DEADLINE_FILE.exists())

    def test_native_does_not_resend_when_connection_drops_before_receipt(self):
        self.b.NATIVE_MANAGED = self.b.CLI_FALLBACK = True
        self.hermes.explicit_attachments = self.hermes.drop_before_receipt = True
        self.connect()
        with self.assertRaises(self.b._Failed):
            self.b.ask_hermes("調べて", emit=self.events.append, photo="anBn")
        self.assertEqual([m for m, _ in self.hermes.calls], [
            "runtime.describe", "session.create", "image.attach_bytes", "prompt.submit"])
        self.assertFalse(self.b._DEADLINE_FILE.exists())

    def test_native_approval_request_only_interrupts(self):
        self.b.NATIVE_MANAGED = True
        self.connect()
        self.hermes.scripts = [[(0, ev("approval.request"))]]
        self.assertEqual(self.b.ask_hermes("調べて", emit=self.events.append), self.b.APPROVAL_TEXT)
        self.assertEqual([m for m, _ in self.hermes.calls], [
            "runtime.describe", "session.create", "prompt.submit", "session.interrupt"])

    def test_managed_http_requires_readable_private_token(self):
        server = self.b.ThreadingHTTPServer(("127.0.0.1", 0), self.b.Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        seen = []
        self.b.ask_hermes = lambda _request: seen.append(True) or "はい。"
        def post(token=None):
            with closing(http.client.HTTPConnection(*server.server_address, timeout=2)) as conn:
                conn.request("POST", "/ask_hermes", b'{"request":"test"}', {"X-Bridge-Token": token} if token else {})
                return conn.getresponse().status
        self.assertEqual(post(), 401)
        self.b.TOKEN_FILE.write_text("")
        readable_by_others(self.b.TOKEN_FILE, False)
        self.assertEqual(post(), 401)
        self.b.TOKEN_FILE.write_text("fixture-value\n")
        readable_by_others(self.b.TOKEN_FILE, True)
        self.assertEqual(post("fixture-value"), 401)
        readable_by_others(self.b.TOKEN_FILE, False)
        self.assertEqual(post("wrong"), 401)
        self.assertEqual(post("fixture-value"), 200)
        self.assertEqual(seen, [True])

    def test_refused_prompt_does_not_trigger_cli_or_recreate(self):
        self.connect()
        self.b._write_sid("s1")
        self.hermes.refuse = {"prompt.submit": "sensitive provider details"}
        self.assertIn("Gateway", self.b.ask_hermes("調べて", emit=self.events.append))
        self.assertEqual(self.b._read_sid(), "s1")
        self.assertEqual([m for m, _ in self.hermes.calls], ["session.resume", "prompt.submit"])
        self.assertNotIn("sensitive provider details", "\n".join(self.logs))

    def test_missing_session_is_replaced_on_the_connected_owner(self):
        self.connect()
        self.b._write_sid("missing")
        self.hermes.refuse = {"session.resume": "not_found"}
        self.hermes.scripts = [[(0, complete("はい。"))]]
        self.assertEqual(self.b.ask_hermes("調べて"), "はい。")
        self.assertEqual(self.b._read_sid(), "s1")
        self.assertEqual([m for m, _ in self.hermes.calls], ["session.resume", "session.create", "prompt.submit"])

    def test_indeterminate_resume_failure_preserves_the_saved_session(self):
        self.connect()
        self.b._write_sid("keep-me")
        self.hermes.refuse = {"session.resume": "storage_unavailable"}
        self.assertEqual(self.b.ask_hermes("調べて"), self.b.NO_GATEWAY_TEXT)
        self.assertEqual(self.b._read_sid(), "keep-me")
        self.assertEqual([m for m, _ in self.hermes.calls], ["session.resume"])

    def attach(self):
        """hermes gateway attach の代わり。呼ばれた引数を返す。"""
        runs = []

        def run(cmd, **kw):
            runs.append(cmd)
            info = {"url": f"ws://127.0.0.1:{self.hermes.port}/api/ws", "protocols": ["hermes-gateway-v1", "ticket"]}
            return mock.Mock(stdout=json.dumps(info), stderr="")
        self.contexts.enter_context(mock.patch.object(self.b.subprocess, "run", run))
        return runs

    def chat(self, script):
        """hermes chat の代わり。"""
        runs, popen = [], type(self).popen

        def start(cmd, **kw):
            runs.append(cmd)
            return popen([sys.executable, "-c", FAKE, json.dumps(script)], **kw)
        self.contexts.enter_context(mock.patch.object(self.b.subprocess, "Popen", start))
        return runs

    popen = staticmethod(subprocess.Popen)

    def test_attach_finds_the_gateway_when_the_direct_way_is_gone(self):
        runs = self.attach()
        with self.assertRaises(ConnectionError):
            self.b._connect(dict(os.environ), False)
        self.assertEqual(runs, [])
        gw = self.b._gateway = self.b._connect(dict(os.environ), True)
        self.addCleanup(gw.close)
        self.assertEqual([cmd[1:] for cmd in runs], [["gateway", "attach"]])
        self.hermes.scripts = [[(0, complete("写真です。"))]]
        self.assertEqual(self.b.ask_hermes("何ですか", emit=self.events.append, photo="anBn"), "写真です。")

    def test_attach_waits_until_the_gateway_had_time_to_start(self):
        for down, expected in ((5, False), (31, True)):
            self.b._down_since = self.b.time.monotonic() - down
            with mock.patch.object(self.b, "_connect", side_effect=ConnectionError) as connect, \
                    mock.patch.object(self.b.time, "sleep", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                self.b._keep_connected()
            self.assertIs(connect.call_args.args[1], expected)

    def test_chat_is_used_only_when_allowed_and_after_waiting(self):
        self.b._write_sid("s1")
        runs = self.chat([(0, text("はい。")), (0, result("はい。"))])
        ask = lambda **kw: self.b.ask_hermes("調べて", emit=self.events.append, **kw)
        self.b._down_since = self.b.time.monotonic() - 100
        self.assertEqual(ask(), self.b.NO_GATEWAY_TEXT)
        self.b.CLI_FALLBACK, self.b._down_since = True, self.b.time.monotonic()
        self.assertEqual(ask(), self.b.NO_GATEWAY_TEXT)
        self.assertEqual(runs, [])
        self.b._down_since -= 100
        self.assertEqual(ask(photo="anBn"), self.b.NO_PHOTO_TEXT)
        self.assertEqual(runs, [])
        self.assertEqual(ask(), "はい。")
        self.assertEqual(runs[0][1:4], ["chat", "--resume", "s1"])

    def test_chat_is_not_used_right_after_a_disconnect(self):
        self.b.CLI_FALLBACK, self.b._down_since = True, self.b.time.monotonic() - 1000
        self.control()
        with mock.patch.object(self.b.time, "sleep", side_effect=KeyboardInterrupt):
            def keep():
                with self.assertRaises(KeyboardInterrupt):
                    self.b._keep_connected()
            thread = threading.Thread(target=keep, daemon=True)
            thread.start()
            until = self.b.time.monotonic() + 3
            while (self.b._gateway is None or self.b._down_since is not None) and self.b.time.monotonic() < until:
                threading.Event().wait(.01)
            self.assertTrue(self.b._chat_allowed())  # つながっているのに断られた場合
            self.b._gateway.closed.set()
            self.assertFalse(self.b._chat_allowed())
            thread.join(3)
        self.assertFalse(self.b._chat_allowed())

    def test_chat_when_the_connected_gateway_refuses(self):
        self.connect()
        self.b.CLI_FALLBACK = True
        self.hermes.refuse = {"session.create": "sensitive provider details"}
        runs = self.chat([(0, text("はい。")), (0, result("はい。"))])
        self.assertEqual(self.b.ask_hermes("調べて", emit=self.events.append), "はい。")
        self.assertEqual((len(runs), self.b._read_sid()), (1, "s1"))
        self.assertNotIn("sensitive", "\n".join(self.logs))

    def test_missing_hermes_keeps_the_saved_session(self):
        self.b._write_sid("s1")
        self.b.CLI_FALLBACK, self.b.USE_GATEWAY = True, False
        with mock.patch.object(self.b.subprocess, "Popen", side_effect=FileNotFoundError), self.assertRaises(FileNotFoundError):
            self.b.ask_hermes("調べて", emit=self.events.append)
        self.assertEqual(self.b._read_sid(), "s1")

    def test_refuses_wrong_profile_before_requesting_ticket(self):
        self.reply["served_profiles"][0]["home"] += "-other"
        self.control()
        with self.assertRaises(ConnectionError):
            self.b._Gateway(dict(os.environ))
        self.assertEqual([call["verb"] for call in self.control_calls], ["identify"])


class GatewayTest(unittest.TestCase):
    """つながっているとき。"""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.b = load_bridge(self.dir.name)
        self.b._write_sid("s1")
        self.hermes = FakeHermes()
        self.addCleanup(self.hermes.stop)
        self.events, self.gone, self.chats = [], False, []
        self.b._require_voice_policy = lambda _: None
        info = {"url": f"ws://127.0.0.1:{self.hermes.port}/api/ws", "protocols": ["hermes-gateway-v1", "hermes-gateway-ticket.x"]}
        done = mock.Mock(stdout=json.dumps(info), stderr="")

        def chat(cmd, env, emit, *_):
            self.chats.append(cmd)
            return "CLIの答え", "s2"
        for patch in (mock.patch.object(self.b.subprocess, "run", return_value=done), mock.patch.object(self.b, "_run_chat", chat), mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)
        self.gw = self.b._gateway = self.b._Gateway({})
        self.addCleanup(self.gw.close)

    def emit(self, event):
        if self.gone:
            raise BrokenPipeError
        self.events.append(event)

    def ask(self, *scripts, budget=30.0, **kw):
        self.hermes.scripts, self.b.BUDGET_SEC = list(scripts), budget
        return self.b.ask_hermes("調べて", emit=self.emit, **kw)

    def spoken(self):
        return "".join(e["text"] for e in self.events if e["type"] == "delta")

    def methods(self):
        return [m for m, _ in self.hermes.calls]

    def test_answers_without_starting_a_process(self):
        script = [(0, ev("tool.start")), (0, ev("tool.complete")), (0, ev("message.delta", {"text": "よその話"}, "other")), (0, delta("晴れ")), (0, delta("です。")), (0, complete("晴れです。"))]
        self.assertEqual([self.ask(script), self.ask(script)], ["晴れです。"] * 2)
        self.assertEqual((self.spoken(), self.chats), ("晴れです。" * 2, []))
        self.assertEqual(self.methods(), ["session.resume", "prompt.submit", "prompt.submit"])
        self.assertIn({"type": "end"}, self.events)

    def test_voice_transport_marks_single_query(self):
        self.ask([(0, complete("はい"))])
        self.assertIs(self.hermes.calls[-1][1]["finite"], True)

    def test_answer_that_was_not_streamed(self):
        self.ask([(0, complete("はい。"))])
        self.assertEqual(self.spoken(), "はい。")

    def test_falls_back_when_refused(self):
        for method in ("session.resume", "prompt.submit"):
            with self.subTest(method):
                self.hermes.refuse, self.gw.session = {method: "invalid_params"}, None
                self.assertEqual(self.ask([]), "CLIの答え")
        self.assertEqual(len(self.chats), 2)

    def test_falls_back_when_the_session_has_other_settings(self):
        self.b.MODEL = "selected-model"
        self.hermes.made = {"model": "other", "provider": "openrouter", "reasoning": "low"}
        self.assertEqual(self.ask([]), "CLIの答え")
        self.assertNotIn("prompt.submit", self.methods())

    def test_not_repeated_after_the_request_was_accepted(self):
        for script in ([(0, ev("tool.start")), (0, complete("", "failed"))], [(0, ev("tool.start")), (0.1, None)]):
            with self.subTest(script), self.assertRaises(self.b._Failed):
                self.ask(script)
        self.assertEqual(self.chats, [])

    def test_told_to_wrap_up(self):
        self.ask([(0, ev("tool.start")), (1.8, ev("tool.complete")), (0, delta("途中まで。")), (0, complete("途中まで。"))], budget=1.5)
        method, params = self.hermes.calls[-1]
        self.assertEqual((method, params["execution_generation"], params["session_id"]), ("session.steer", 7, "live1"))
        self.assertIn(self.b.OFFER_TEXT, params["text"])

    def test_stopped_then_answers_with_what_it_has(self):
        answer = self.ask([(0, ev("tool.start")), (9, ev("tool.complete"))], [(0, delta("ここまで。")), (0, complete("ここまで。"))], budget=0.3)
        self.assertEqual((answer, self.methods()[-2:]), ("ここまで。", ["session.interrupt", "prompt.submit"]))

    def test_cancel(self):
        self.gone = True
        with self.assertRaises(self.b._Gone):
            self.ask([(0, ev("tool.start")), (9, ev("tool.complete"))])
        self.assertEqual((self.methods()[-1], self.chats), ("session.interrupt", []))

    def test_needs_a_person(self):
        self.assertEqual(self.ask([(0, ev("approval.request"))]), self.b.APPROVAL_TEXT)
        self.assertEqual(self.methods()[-1], "session.interrupt")

    def test_reconnects_and_uses_chat_meanwhile(self):
        self.gw.close()
        sleeping, again = threading.Event(), threading.Event()

        def sleep(_):
            sleeping.set()
            again.wait(5)
        with mock.patch.object(self.b.time, "sleep", sleep):
            self.b._gateway = None
            threading.Thread(target=self.b._keep_connected, daemon=True).start()
            self.wait(lambda: self.b._gateway)
            self.hermes.drop()
            sleeping.wait(5)
            self.assertIsNone(self.b._gateway)
            self.assertEqual(self.ask([]), "CLIの答え")
            again.set()
            self.wait(lambda: self.b._gateway)
        self.addCleanup(self.b._gateway.close)
        self.b._write_sid("s1")
        self.assertEqual(self.ask([(0, complete("つながりました"))]), "つながりました")

    def wait(self, check):
        end = self.b.time.monotonic() + 5
        while not check() and self.b.time.monotonic() < end:
            threading.Event().wait(0.02)
        self.assertTrue(check())

    def test_photo_is_attached_to_the_request(self):
        photo = base64.b64encode(os.urandom(3 * 2**20)).decode()
        self.assertEqual(self.ask([(0, complete("駐車禁止です。"))], photo=photo), "駐車禁止です。")
        self.assertEqual(self.methods(), ["session.resume", "image.attach_bytes", "prompt.submit"])
        self.assertEqual(self.hermes.calls[1][1]["content_base64"], photo)
        self.assertIn(self.b.PHOTO_TEXT, self.hermes.calls[2][1]["text"])
        self.ask([(0, complete("はい。"))])
        self.assertNotIn(self.b.PHOTO_TEXT, self.hermes.calls[-1][1]["text"])

    def test_photo_prepares_a_session_first(self):
        self.b._clear_sid()
        self.assertEqual(self.ask([(0, complete("駐車禁止です。"))], photo="anBn"), "駐車禁止です。")
        self.assertIn(self.b.READY_TEXT, self.chats[0])
        self.assertEqual((len(self.chats), self.b._read_sid(), self.spoken()), (1, "s2", "駐車禁止です。"))

    def test_photo_that_cannot_be_passed_is_told(self):
        self.b.RECONNECT_SEC = 0
        self.hermes.refuse = {"image.attach_bytes": "invalid_params"}
        self.assertEqual(self.ask([(0, complete("はい"))], photo="anBn"), self.b.NO_PHOTO_TEXT)
        self.assertEqual((self.spoken(), self.b._read_sid()), (self.b.NO_PHOTO_TEXT, "s1"))  # 会話の記憶は消さない
        self.b._gateway = None
        self.events.clear()
        self.assertEqual(self.ask([], photo="anBn"), self.b.NO_PHOTO_TEXT)
        self.assertEqual(self.spoken(), self.b.NO_PHOTO_TEXT)

    def test_photo_does_not_leak_into_another_request(self):
        self.b.RECONNECT_SEC, self.hermes.refuse = 0, {"prompt.submit": "draining"}
        self.ask([], photo="anBn")
        self.assertTrue(self.gw.closed.wait(2))  # 預けた写真は、接続ごと捨てる

    def test_other_protocol_is_not_used(self):
        info = {"url": f"ws://127.0.0.1:{self.hermes.port}/api/ws", "protocols": ["hermes-gateway-v2"]}
        self.b.subprocess.run.return_value = mock.Mock(stdout=json.dumps(info), stderr="")
        with self.assertRaises(ConnectionError):
            self.b._Gateway({})


if __name__ == "__main__":
    unittest.main()
