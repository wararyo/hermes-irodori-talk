import asyncio
import hmac
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from server.app import App, find_faces
from server.config import load
from server.memo import Talk
from server.session import LINES
from tests.test_session import QUIET, SPEAK, VOICE, FakeAsr, FakeBrain, FakeHermes, FakeTts

HELLO = {"type": "hello", "protocol": 2}


class FindFacesTest(unittest.TestCase):
    def test_no_folder_or_no_images_is_the_water_display(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(find_faces(""), {})
            self.assertEqual(find_faces(str(Path(d) / "missing")), {})
            self.assertEqual(find_faces(d), {})

    def test_missing_tags_fall_back_to_neutral(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "neutral.png").write_bytes(b"x")
            faces = find_faces(d)
            self.assertEqual(set(faces.values()), {Path(d) / "neutral.png"})
            self.assertEqual(len(faces), 10)

    def test_without_neutral_any_image_fills_all_tags(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "happy.jpg").write_bytes(b"x")
            faces = find_faces(d)
            self.assertEqual(set(faces.values()), {Path(d) / "happy.jpg"})
            self.assertEqual(len(faces), 10)


class AppTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.brain = FakeBrain()
        self.photos = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = App(load(env={"IRODORI_TALK_SERVER_LOG": "", "IRODORI_TALK_PERSONA_NAME": "あい<b>", "IRODORI_TALK_PHOTO_DIR": str(self.photos)}), self.brain, FakeTts(), FakeAsr(), FakeHermes())
        self.client = TestClient(TestServer(self.app.build()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def enter(self, **extra):
        ws = await self.client.ws_connect("/ws")
        await ws.send_json(HELLO | extra)
        return ws, await ws.receive_json(timeout=2)

    async def test_static_and_info(self):
        for path in ("/", "/index.html"):
            page = await (await self.client.get(path)).text()
            self.assertIn("<title>あい&lt;b&gt;</title>", page)
            self.assertIn('<meta name="apple-mobile-web-app-title" content="あい&lt;b&gt;">', page)
            self.assertIn("<h1>あい&lt;b&gt;</h1>", page)
            self.assertIn("Hermesとモデル提供元に送られます", page)
        manifest = await (await self.client.get("/manifest.webmanifest")).json()
        self.assertEqual((manifest["name"], manifest["short_name"]), ("あい<b>", "あい<b>"))
        self.assertTrue(manifest["icons"])
        self.assertEqual((await self.client.get("/worklet.js")).status, 200)
        self.assertEqual((await (await self.client.get("/api/info")).json())["protocol"], 2)
        self.assertEqual((await self.client.get("/../server/config.toml")).status, 404)

    async def test_default_pwa_uses_project_name(self):
        self.app.cfg.persona.name = load(env={}).persona.name
        async with TestClient(TestServer(self.app.build())) as client:
            page = await (await client.get("/")).text()
            self.assertIn("<title>Hermes Irodori Talk</title>", page)
            manifest = await (await client.get("/manifest.webmanifest")).json()
            self.assertEqual(manifest["name"], "Hermes Irodori Talk")

    async def test_health_proof_is_opt_in_and_challenge_specific(self):
        header = "X-Irodori-Talk-Health-Challenge"
        proof = "X-Irodori-Talk-Health-Proof"
        key = bytes(range(32))
        challenge = "ab" * 16
        request = await self.client.get("/healthz", headers={header: challenge})
        self.assertNotIn(proof, request.headers)
        with patch.dict(os.environ, {"IRODORI_TALK_MANAGED_HEALTH_KEY": key.hex()}):
            async with TestClient(TestServer(self.app.build())) as client:
                regular = await client.get("/healthz")
                self.assertEqual(await regular.json(), {"status": "ok"})
                self.assertNotIn(proof, regular.headers)
                for nonce in (challenge, "fe" * 16):
                    response = await client.get("/healthz", headers={header: nonce})
                    self.assertEqual(response.headers.get(proof), hmac.digest(key, nonce.encode(), "sha256").hex())
                    self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                malformed = await client.get("/healthz", headers={header: "not hex"})
                self.assertNotIn(proof, malformed.headers)

    async def test_faces(self):
        self.assertNotIn("data-faces", await (await self.client.get("/")).text())
        self.assertEqual((await self.client.get("/faces/neutral")).status, 404)
        with tempfile.TemporaryDirectory() as d:
            for name in ("neutral.jpg", "happy.png", "memo.txt"):
                (Path(d) / name).write_bytes(name.encode())
            self.app.cfg.persona.faces = d
            async with TestClient(TestServer(self.app.build())) as client:
                self.assertIn("<body data-faces ", await (await client.get("/")).text())
                got = [await (await client.get(f"/faces/{n}")).read() for n in ("neutral", "happy", "sad")]
                self.assertEqual(got, [b"neutral.jpg", b"happy.png", b"neutral.jpg"])
                self.assertEqual((await client.get("/faces/memo")).status, 404)

    async def test_talk_over_socket(self):
        ws, ready = await self.enter()
        self.assertEqual(ready["audio"], {"in_rate": 16000, "in_frame": 1280, "out_rate": 24000})
        for _ in range(12):
            await ws.send_bytes(VOICE.tobytes())
        await asyncio.sleep(0.05)
        self.brain.probe_result = SPEAK
        kinds = set()
        for _ in range(8):
            await ws.send_bytes(QUIET.tobytes())
        while "audio" not in kinds:
            m = await ws.receive(timeout=2)
            kinds.add("audio" if m.type == WSMsgType.BINARY else json.loads(m.data)["type"])
        self.assertTrue({"state", "reply", "caption"} <= kinds)

    async def test_photo(self):
        ws, ready = await self.enter()
        jpeg, mine = b"\xff\xd8\xff" + b"x" * 2**20, {"X-Session": ready["session"]}

        async def post(data=jpeg, **headers):
            return (await self.client.post("/api/photo", data=io.BytesIO(data), headers=headers)).status
        saved = await self.client.post("/api/photo", data=io.BytesIO(jpeg), headers=mine)
        self.assertEqual(saved.status, 200)
        data = await saved.json()
        self.assertEqual(data.get("status"), "saved")
        self.assertIsNone(self.app.session.photo)
        path = f"/api/photo/{data['id']}"
        self.assertEqual((await self.client.put(path, headers=mine)).status, 200)
        self.assertEqual(self.app.session.photo.data, jpeg)
        self.assertEqual((await self.client.delete(path, headers=mine)).status, 200)
        self.assertIsNone(self.app.session.photo)
        self.assertEqual((await self.client.put(path, headers=mine)).status, 409)
        image = await self.client.get(path)
        self.assertEqual((image.status, image.headers["Cache-Control"], await image.read()), (200, "private, no-store", jpeg))
        history = await (await self.client.get("/api/history")).json()
        self.assertIn(data["id"], [line.get("photo_id") for line in history["lines"]])
        self.assertEqual([await post(), await post(b"<svg>", **mine), await post(Origin="https://evil.example", **mine)], [409, 415, 403])
        self.assertEqual(await post(b"\xff\xd8\xff" + b"x" * 2**23, **mine), 413)
        self.app.cfg.hermes.mode = "off"
        self.assertEqual(await post(**mine), 404)
        self.assertIsNone(self.app.session.photo)

    async def test_photo_cancel_wins_against_inflight_arm_and_leaves_new_photo_alone(self):
        _, ready = await self.enter()
        mine = {"X-Session": ready["session"]}

        async def save():
            response = await self.client.post("/api/photo", data=b"\xff\xd8\xffphoto", headers=mine)
            return f"/api/photo/{(await response.json())['id']}"

        old = await save()
        started, release = threading.Event(), threading.Event()
        get = self.app.photos.get

        def hold(photo_id):
            started.set()
            if not release.wait(2):
                raise TimeoutError("test did not release arm")
            return get(photo_id)

        with patch.object(self.app.photos, "get", side_effect=hold):
            arming = asyncio.create_task(self.client.put(old, headers=mine))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertEqual((await self.client.delete(old, headers=mine)).status, 200)
            finally:
                release.set()
            self.assertEqual((await arming).status, 409)
        self.assertIsNone(self.app.session.photo)
        new = await save()
        self.assertEqual((await self.client.put(new, headers=mine)).status, 200)
        self.assertEqual((await self.client.delete(old, headers=mine)).status, 200)
        self.assertEqual(self.app.session.photo.id, new.rsplit('/', 1)[1])
        _, next_call = await self.enter()
        self.assertIsNone(self.app.session.photo)
        self.assertIn(old.rsplit('/', 1)[1], [line.get("photo_id") for line in next_call["history"]])

    async def test_bad_hello_and_junk(self):
        ws = await self.client.ws_connect("/ws")
        await ws.send_str("[]")
        self.assertEqual((await ws.receive(timeout=2)).type, WSMsgType.CLOSE)
        ws, _ = await self.enter()
        for junk in ("x", "[]", "{}", '{"type":"position"}', '{"type":"cancel","task":99}'):
            await ws.send_str(junk)
        await ws.send_bytes(b"abc")
        await ws.send_bytes(QUIET.tobytes())
        self.assertEqual((await ws.receive_json(timeout=2))["type"], "state")
        self.assertFalse(ws.closed)

    async def test_photo_archive_evicts_expired_and_then_oldest(self):
        _, ready = await self.enter()
        mine = {"X-Session": ready["session"]}
        self.app.cfg.photo.max_gb = 40 / 1e9
        async def save():
            res = await self.client.post("/api/photo", data=b"\xff\xd8\xff" + b"x" * 17, headers=mine)
            self.assertEqual(res.status, 200)
            return (await res.json())["id"]
        expired, oldest = await save(), await save()
        at = time.time() - 31 * 86400
        os.utime(next(self.photos.glob(f"{expired}.*")), (at, at))
        kept, newest = await save(), await save()
        for photo_id, status in [(expired, 404), (oldest, 404), (kept, 200), (newest, 200)]:
            self.assertEqual((await self.client.get(f"/api/photo/{photo_id}")).status, status)
        self.assertIsNone(self.app.session.photo)

    def test_photos_saved_at_the_same_time_are_evicted_in_order(self):
        store = self.app.photos
        store.cfg.max_gb = 40 / 1e9
        ids = [f"{n:032x}" for n in (3, 2, 1, 0)]  # 名前順では新しいものから消えてしまう並び
        with patch("server.photos.time.time_ns", return_value=time.time_ns()):
            for photo_id in ids:
                store.save(photo_id, ".jpg", b"x" * 20)
        self.assertEqual([store.get(photo_id) is not None for photo_id in ids], [False, False, True, True])

    async def test_other_site_is_refused(self):
        r = await self.client.get("/ws", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)

    async def test_resume_and_replace(self):
        ws, ready = await self.enter()
        await ws.close()
        ws, again = await self.enter(session=ready["session"])
        self.assertTrue(again["resumed"])
        self.assertEqual(self.brain.names().count("reset"), 1)
        other, third = await self.enter()
        self.assertFalse(third["resumed"])
        seen = [await ws.receive(timeout=2) for _ in range(2)]
        self.assertEqual(json.loads(seen[1].data).get("code"), "replaced")
        self.assertIsNotNone(self.app.session)

    async def test_next_conversation_gets_memo(self):
        ws, ready = await self.enter()
        self.app.session.talks.append(Talk(time.time(), "今度の土曜に水族館へ行くんだ。", "いいですね！"))
        await ws.close()
        ws, _ = await self.enter(session=ready["session"])  # つなぎ直しただけなら、続きのまま
        self.assertEqual(self.app.memo.past, [])
        await ws.close()
        await self.enter()
        write = [c for c in self.brain.calls if c[0] == "reset"][-1][1]
        self.assertIn("水族館", write(len, 1000))

    async def history(self):
        return [x["text"] for x in (await (await self.client.get("/api/history")).json())["lines"]]

    async def test_past_conversations_are_shown(self):
        ws, ready = await self.enter()
        self.assertEqual(ready["history"], [])
        self.app.session.lines += [{"kind": "me", "text": "やあ"}, {"kind": "ai", "text": ""}]
        self.assertEqual(await self.history(), ["やあ"])  # 声に出している途中の返答は、まだ出さない
        await ws.close()
        ws, again = await self.enter(session=ready["session"])
        self.assertNotIn("history", again)  # 続きから話すときは、画面に残っているものを使う
        await ws.close()
        _, third = await self.enter()
        self.assertEqual(third["history"], [{"kind": "me", "text": "やあ"}])
        self.app.session.lines.append({"kind": "card", "text": "- 表"})
        self.assertEqual(await self.history(), ["やあ", "- 表"])
        self.app.past = [{"kind": "me", "text": str(i)} for i in range(LINES)]
        await self.enter()
        self.assertEqual((len(self.app.past), self.app.past[-1]["text"]), (LINES, "- 表"))
        r = await self.client.get("/api/history", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)
