"""HTTP / WebSocket の入口。画面の配信、/api/info、/ws (docs/protocol-v2.md)。"""
import asyncio
import hmac
import html
import json
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from aiohttp import WSCloseCode, WSMsgType, web

from .brain import FACES
from .memo import Memo
from .photos import PhotoStore, extension
from .record import Recorder
from .session import LINES, Session

PROTOCOL = 2
IN_RATE, IN_FRAME, OUT_RATE = 16000, 1280, 24000
HEALTH_KEY = web.AppKey("managed_health_key", bytes)


class EventLog:
    def __init__(self, path):
        self._file = None
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._file = open(path, "a", encoding="utf-8", buffering=1)

    def __call__(self, kind, data):
        if self._file:
            self._file.write(json.dumps({"at": round(time.time(), 3), "event": kind, **data}, ensure_ascii=False) + "\n")


def find_faces(folder):
    """表情ごとの絵。足りないものは neutral で代える。画像が無ければ空（水の玉表示）。"""
    if not folder or not Path(folder).is_dir():
        return {}
    found = {p.stem: p for p in Path(folder).iterdir() if p.stem in FACES.values() and p.suffix.lower() in (".webp", ".png", ".jpg", ".jpeg")}
    if not found:
        return {}
    fallback = found.get("neutral") or next(iter(found.values()))
    return {n: found.get(n, fallback) for n in FACES.values()}


def _shown(lines):
    return [x for x in lines if x["text"]]  # 声に出している途中の返答は、まだ中身がない


class App:
    def __init__(self, cfg, brain, tts, asr, hermes):
        self.cfg, self.parts = cfg, (brain, tts, asr, hermes)
        self.log, self.memo = EventLog(cfg.server.log), Memo(cfg.persona.recall_hours)
        self.photos = PhotoStore(cfg.photo)
        self.past = []  # 終わった会話の、画面に出す行。サーバーを止めると消える
        self.ws = self.session = self.sid = self._expiry = None

    def build(self):
        app = web.Application(client_max_size=int(self.cfg.photo.max_mb * 2**20))
        health_key = os.getenv("IRODORI_TALK_MANAGED_HEALTH_KEY", "")
        if re.fullmatch(r"[0-9a-f]{64}", health_key):
            app[HEALTH_KEY] = bytes.fromhex(health_key)
        app.router.add_get("/api/info", self.info)
        app.router.add_get("/api/history", self.history)
        app.router.add_post("/api/photo", self.take_photo)
        app.router.add_get("/api/photo/{id}", self.get_photo)
        app.router.add_put("/api/photo/{id}", self.arm_photo)
        app.router.add_delete("/api/photo/{id}", self.drop_photo)
        app.router.add_get("/healthz", self.health)
        app.router.add_get("/ws", self.socket)
        root = Path(self.cfg.server.frontend)

        name, faces = self.cfg.persona.name, find_faces(self.cfg.persona.faces)

        # 画面の表示名だけを変え、委譲先の Hermes への言及は残す。
        async def index(_):
            page = (root / "index.html").read_text(encoding="utf-8")
            if faces:
                page = page.replace("<body ", "<body data-faces ", 1)
            return web.Response(text=page.replace("Hermes Irodori Talk", html.escape(name)), content_type="text/html")

        async def face(request):
            return web.FileResponse(faces[request.match_info["name"]])

        async def manifest(_):
            data = json.loads((root / "manifest.webmanifest").read_text(encoding="utf-8"))
            return web.json_response(data | {"name": name, "short_name": name}, content_type="application/manifest+json")
        app.router.add_get("/", index)
        app.router.add_get("/index.html", index)
        app.router.add_get("/manifest.webmanifest", manifest)
        if faces:
            app.router.add_get(f"/faces/{{name:{'|'.join(faces)}}}", face)
        app.router.add_static("/", root)
        app.on_response_prepare.append(self._headers)
        app.on_shutdown.append(self._shutdown)
        app.cleanup_ctx.append(self._photo_cleanup)
        return app

    async def _photo_cleanup(self, _):
        async def prune():
            try:
                await asyncio.to_thread(self.photos.prune)
            except OSError as exc:
                self.log("photo.cleanup_failed", {"error": str(exc)})

        async def periodic():
            while True:
                await asyncio.sleep(3600)
                await prune()

        await prune()
        task = asyncio.create_task(periodic())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    async def _headers(_, response):
        response.headers.setdefault("Cache-Control", "no-cache")
        response.headers["X-Content-Type-Options"] = "nosniff"

    async def _shutdown(self, _):
        if self.ws:
            await self.ws.close(code=WSCloseCode.GOING_AWAY)
        await self._discard()

    async def info(self, _):
        c = self.cfg
        return web.json_response({"protocol": PROTOCOL, "name": c.persona.name,
                                  "server": f"session-server（{Path(c.model.gguf).stem}）", "delegate": c.hermes.mode, "photo": c.hermes.mode != "off", "asr": bool(self.parts[2]), "record": bool(c.record.dir)})

    async def history(self, request):
        """話し始める前の画面に出す、これまでの会話。"""
        if not self._same_origin(request):
            raise web.HTTPForbidden(text="origin")
        return web.json_response({"lines": _shown(self.past + (self.session.lines if self.session else []))})

    def _talking(self, request):
        """写真を渡す相手の会話。別の画面に切り替わっていたら断る。"""
        if not self._same_origin(request):
            raise web.HTTPForbidden(text="origin")
        if not self.session or request.headers.get("X-Session") != self.sid:
            raise web.HTTPConflict(text="session")
        return self.session

    async def take_photo(self, request):
        """写真を預かる。本文は画像そのもの。"""
        self._talking(request)
        if self.cfg.hermes.mode == "off":
            raise web.HTTPNotFound(text="delegate is off")
        data = await request.read()
        if not (suffix := extension(data)):
            raise web.HTTPUnsupportedMediaType(text="image")
        self._talking(request)
        photo_id = uuid.uuid4().hex
        if not await asyncio.to_thread(self.photos.save, photo_id, suffix, data):
            raise web.HTTPRequestEntityTooLarge(max_size=int(self.cfg.photo.max_gb * 10**9), actual_size=len(data))
        self._talking(request).stage_photo(photo_id)
        return web.json_response({"status": "saved", "id": photo_id})

    async def get_photo(self, request):
        if not self._same_origin(request):
            raise web.HTTPForbidden(text="origin")
        item = await asyncio.to_thread(self.photos.get, request.match_info["id"])
        headers = {"Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin"}
        if item is None:
            raise web.HTTPNotFound(headers=headers)
        data, mime = item
        return web.Response(body=data, content_type=mime, headers=headers)

    async def arm_photo(self, request):
        session, photo_id = self._talking(request), request.match_info["id"]
        if self.cfg.hermes.mode == "off" or session.staged_photo != photo_id:
            raise web.HTTPConflict(text="photo")
        item = await asyncio.to_thread(self.photos.get, photo_id)
        if item is None or self._talking(request) is not session or session.staged_photo != photo_id:
            raise web.HTTPConflict(text="photo")
        session.staged_photo = None
        session.set_photo(item[0], photo_id)
        return web.json_response({"status": "waiting", "id": photo_id})

    async def drop_photo(self, request):
        session, photo_id = self._talking(request), request.match_info["id"]
        if photo_id in session.sent_photos:
            raise web.HTTPConflict(text="sent")
        if session.staged_photo == photo_id:
            session.staged_photo = None
        if session.photo and session.photo.id == photo_id:
            session.drop_photo()
        return web.json_response({"status": "dropped", "id": photo_id})

    async def health(self, request):
        headers = {}
        challenge = request.headers.get("X-Irodori-Talk-Health-Challenge", "")
        if (key := request.app.get(HEALTH_KEY)) is not None and re.fullmatch(r"[0-9a-f]{32}", challenge):
            headers = {"X-Irodori-Talk-Health-Proof": hmac.digest(key, challenge.encode("ascii"), "sha256").hex(),
                       "Cache-Control": "no-store"}
        return web.json_response({"status": "ok"}, headers=headers)

    def _same_origin(self, request):
        """ほかのサイトのページから、この端末経由で会話につながれるのを防ぐ。"""
        origin = request.headers.get("Origin")
        if not origin:
            return True  # ブラウザ以外
        hosts = {request.headers.get("Host"), request.headers.get("X-Forwarded-Host")}
        return urlsplit(origin).netloc in hosts or origin in self.cfg.server.allowed_origins

    async def _discard(self):
        session, self.session = self.session, None
        if session:
            self.memo.add(session.talks)
            self.past = (self.past + session.lines)[-LINES:]
            await session.close()

    def _recorder(self):
        c = self.cfg
        if not c.record.dir:
            return None
        meta = {"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "session": self.sid, "model": Path(c.model.gguf).name,
                "config": {n: vars(getattr(c, n)) for n in ("audio", "turn", "backchannel", "overlap", "tts", "model")}}
        return Recorder(c.record.dir, self.sid, meta, c.record.max_gb)

    async def _expire(self):
        await asyncio.sleep(self.cfg.server.resume_sec)
        await self._discard()

    async def _enter(self, ws, hello):
        """接続を会話に結びつける。前と同じ会話の番号なら続きから、違えば最初から始める。"""
        old, self.ws = self.ws, ws
        if self._expiry:
            self._expiry.cancel()
        if old and not old.closed:
            await old.send_json({"type": "error", "code": "replaced", "message": "別の画面で会話が始まりました。"})
            await old.close()
        resumed = bool(self.session and hello.get("session") == self.sid)
        if self.session:
            self.session.detach()
        if not resumed:
            await self._discard()
            brain, tts, asr, hermes = self.parts
            memo = await brain.reset(self.memo.write)
            self.sid = uuid.uuid4().hex
            self.session = Session(self.cfg, brain, tts, asr, hermes, self.log, self._recorder())
            if memo:
                self.session.note("memo", text=memo)
        return resumed

    async def socket(self, request):
        if not self._same_origin(request):
            raise web.HTTPForbidden(text="origin")
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=2**16)
        await ws.prepare(request)
        try:
            hello = await ws.receive_json(timeout=10)
            if hello.get("type") != "hello" or hello.get("protocol") != PROTOCOL:
                raise ValueError
        except (ValueError, TypeError, AttributeError, asyncio.TimeoutError):
            await ws.close(code=WSCloseCode.PROTOCOL_ERROR, message=b"hello expected")
            return ws
        resumed = await self._enter(ws, hello)
        if self.ws is not ws:  # 準備の間に、さらに新しい接続が来た
            return ws
        session, outbox = self.session, asyncio.Queue()
        sender = asyncio.create_task(self._sender(ws, outbox))
        ready = {"type": "ready", "protocol": PROTOCOL, "session": self.sid, "resumed": resumed, "epoch": session.epoch,
                 "audio": {"in_rate": IN_RATE, "in_frame": IN_FRAME, "out_rate": OUT_RATE}}
        if not resumed:
            ready["history"] = _shown(self.past)
        outbox.put_nowait(json.dumps(ready, ensure_ascii=False))
        session.attach(outbox.put_nowait, bool(hello.get("debug")))
        try:
            async for m in ws:
                if self.ws is not ws:
                    break
                if m.type == WSMsgType.BINARY:
                    pcm = np.frombuffer(m.data[:len(m.data) // 2 * 2], "<i2")
                    for i in range(0, len(pcm) - IN_FRAME + 1, IN_FRAME):
                        session.on_audio(pcm[i:i + IN_FRAME])
                elif m.type == WSMsgType.TEXT:
                    self._control(session, m.data)
        finally:
            sender.cancel()
            if self.ws is ws:
                self.ws = None
                session.detach()
                self._expiry = asyncio.create_task(self._expire())
        return ws

    @staticmethod
    def _control(session, raw):
        try:
            m = json.loads(raw)
            if m["type"] == "position":
                session.on_position(int(m["epoch"]), float(m["ms"]))
            elif m["type"] == "cancel":
                session.cancel_job(int(m["task"]))
        except (ValueError, KeyError, TypeError):
            pass  # 知らない・壊れた制御メッセージは読み飛ばす

    @staticmethod
    async def _sender(ws, outbox):
        try:
            while True:
                item = await outbox.get()
                await (ws.send_bytes(item) if isinstance(item, bytes) else ws.send_str(item))
        except (ConnectionError, RuntimeError):
            pass  # 切断は受信側で処理する
