"""1つの会話の進行。80msの音声が届くたびに on_audio が呼ばれ、聞く・返答を準備する・話すを切り替える。

- 聞く:     240msごとに判定し、話し終わりなら返答へ。途中なら相槌を挟むこともある
- 準備する: 声に出すまでは、相手が話し続けたら返答を捨てて続きを聞く
- 話す:     相手の声を監視し、相槌なら続け、言いかけなら待ち、割り込みならやめて聞く
"""
import asyncio
import itertools
import json
import struct
import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .brain import INTERRUPTED, PHOTO_MARK, face_from_words
from .hermes import HermesError
from .memo import Asked, Talk
from .rescue import accepts, needs_rescue, offers_more
from .speech import RATE
from .text import SENTENCE_END, CloserFilter, ClauseSplitter, ReplyParser, ending, for_speech, has_words, strip_opener
from .vad import Vad, leveled

FRAME_MS = 80
SPEECH, BACKCHANNEL = 1, 2
LEAD = "それは、"  # 言い足すときの書き出し
HEADER = struct.Struct("<BBHI")  # 種類, 予約, 予約, epoch
CHUNK = RATE * 240 // 1000
UNHEARD = "写真を見て。\n（話しかけられた言葉は聞き取れませんでした。何が写っているかを短く伝えてください。）"
LAST_PAUSE = 0.12  # 返答の最後に足す無音 (秒)。すぐに聞き始めると、自分の声の余韻を拾いやすい
LINES = 200  # 画面の「これまでの会話」に残す件数


@dataclass
class Draft:
    raw: str
    spoken: str
    complete: bool
    wav: asyncio.Task


@dataclass(eq=False)
class Photo:
    """撮ってから、次に話しかけられるのを待っている写真。"""
    data: bytes
    id: str


@dataclass
class Turn:
    """相手の発話。"""
    start: int
    pending: list = field(default_factory=list)  # まだモデルに渡していない音声
    pcm: list = field(default_factory=list)      # 文字起こし用の全体
    voiced: int = 0
    silence: int = 0
    probe: object = None
    busy: bool = False
    ema: float = None
    backchannels: list = field(default_factory=list)
    draft: Draft = None
    drafting: bool = False
    version: int = 0      # 声が続くたびに増え、先に作った返答を無効にする
    last_voice: float = 0.0
    text: str = None      # 最後の声までの文字起こし。声が続いたら無効になる
    ending: int = 0
    hearing: tuple = None  # 進行中の文字起こし (始めたときの voiced, Future)


@dataclass
class Clause:
    text: str
    start: int
    ms: int
    at: float = None      # 記録の中で、相手側の再生が始まった時刻


@dataclass(eq=False)
class Reply:
    """自分の発話。"""
    epoch: int
    kind: str                 # chat: 相手への返答 / report: 結果を言い直す / answer: 外部の回答をそのまま読む
    turn: Turn = None
    gen: int = 0
    user: str = ""            # 相手の発話の文字起こし
    exchange: tuple = None    # 途中でやめたときに残した (相手, 自分)
    queue: list = field(default_factory=list)     # 合成待ちの節
    clauses: list = field(default_factory=list)   # 送った節
    total: int = 0            # 送った音声の長さ (ms)
    played: float = 0.0       # 相手側で再生し終えた長さ (ms)
    moved: float = 0.0        # 再生位置が最後に進んだ時刻
    text_done: bool = False
    voice_done: bool = False
    synth: bool = False       # 音声合成中
    committed: bool = False   # 声に出し始めた
    dropped_text: bool = False  # 用件伺いの文を落とした
    dropped: bool = False     # 声に出す前にやめた
    sealed: bool = False      # 会話の記録 (KV) まで書き終えた
    line: dict = None         # 「これまでの会話」に出す行
    on_end: object = None     # 終わったときに一度だけ呼ぶ
    job: object = None
    photo: Photo = None       # 一緒に渡された写真
    held: list = field(default_factory=list)      # 準備中に届いた音声
    held_voiced: int = 0
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list = field(default_factory=list)
    timing: dict = field(default_factory=dict)

    def split_spoken(self):
        """(声に出した部分, まだの部分)"""
        said, rest = "", ""
        for c in self.clauses:
            part = min(1.0, max(0.0, (self.played - c.start) / max(1, c.ms)))
            n = len(c.text) if part > 0.97 else int(len(c.text) * part)
            said, rest = said + c.text[:n], rest + c.text[n:]
        return said, rest + "".join(self.queue)


@dataclass
class Overlap:
    """自分が話している間の相手の声。"""
    pending: list = field(default_factory=list)
    pcm: list = field(default_factory=list)
    voiced: int = 0
    silence: int = 0
    open: bool = False
    busy: bool = False
    early: bool = False       # 自分が話し始めた直後に重なった
    action: str = ""
    mode: str = "play"


class Session:
    def __init__(self, cfg, brain, tts, asr, hermes, log=None, rec=None):
        self.cfg, self.brain, self.tts, self.asr, self.hermes = cfg, brain, tts, asr, hermes
        self.log_event = log or (lambda *_: None)
        self.rec = rec
        self.vad = Vad(cfg.audio.vad_rms, cfg.audio.barge_in_rms)
        self.out = None          # 送信先。切断中は None
        self.debug = False
        self.frame = self.epoch = 0
        self.preroll = []
        self.turn = self.reply = None
        self.overlap = Overlap()
        self.last_bc, self.recent_bc = -10**6, []
        self.last_exchange = ("", "")  # 直前の (相手, 自分)
        self.talks = []  # 次の会話へ渡すメモの材料
        self.lines = []  # 画面の「これまでの会話」に出す {kind: me / ai / task / card, text}。モデルには渡さない
        self.photo = None
        self.staged_photo = None
        self.sent_photos = deque(maxlen=LINES)
        self.offer = ""  # 調べ切れず、続きを調べるかを聞いている依頼
        self.jobs, self._ids, self._tasks = {}, itertools.count(1), set()
        self.untold = set()      # 結果をまだ伝え終えていない調べものの番号
        self._cards = []         # 切断中に届いた、まだ画面へ送っていないカード
        self._state = None

    # ---- 送受信 ----
    def attach(self, out, debug=False):
        self.note("connected")
        self.out, self.debug, self._state = out, debug, None
        for job in self.jobs.values():
            self.send("task", id=job["id"], status="started", request=job["title"], elapsed=round(time.monotonic() - job["t0"]))
        if self.photo:
            self.send("photo", status="waiting", id=self.photo.id)
        cards, self._cards = self._cards, []
        for card in cards:
            self.send("card", **card)
        self._show_state()

    def detach(self):
        """通信が切れた。話すのをやめ、頼まれた調べものは続ける。"""
        if self.out:
            self.note("disconnected")
        self.out = None
        if self.reply:
            self._stop_reply()
        if self.turn:
            self._drop_turn()

    async def close(self):
        self.detach()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.rec:
            self.rec.close()

    def note(self, kind, **data):
        """記録にだけ残す。話した内容を含んでよい。"""
        if self.rec:
            self.rec.event(kind, data)

    def _keep(self, kind, text, before=None):
        """「これまでの会話」に1行足す。before の行があれば、その前に入れる。"""
        line = {"kind": kind, "text": text}
        self.lines.insert(next((i for i, x in enumerate(self.lines) if x is before), len(self.lines)), line)
        del self.lines[:-LINES]
        return line

    def send(self, kind, **data):
        if not kind.startswith("debug."):
            self.note(f"send.{kind}", **data)
        if self.out:
            self.out(json.dumps({"type": kind, **data}, ensure_ascii=False))

    def _trace(self, kind, **data):
        self.log_event(kind, data)
        self.note(kind, **data)
        if self.debug:
            self.send(f"debug.{kind}", **data)

    def _spawn(self, coro):
        async def guard():
            try:
                return await coro
            except asyncio.CancelledError:
                raise
            except Exception as e:  # 1つの返答の失敗で会話全体を止めない
                print(f"[session] {type(e).__name__}: {e}", flush=True)
                self._trace("error", error=f"{type(e).__name__}: {e}"[:300])
        task = asyncio.get_running_loop().create_task(guard())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda _: coro.close())  # 始まる前に取り消されたとき
        return task

    def _show_state(self):
        r = self.reply
        state = ("speaking" if r.committed else "composing") if r else "thinking" if self.jobs else "hearing" if self.turn else "listening"
        if state != self._state:
            self._state = state
            self.send("state", state=state)

    # ---- 写真 ----
    def stage_photo(self, photo_id):
        self.staged_photo = photo_id
        self._keep("photo", "撮った写真").update(photo_id=photo_id)
        self.send("photo", status="saved", id=photo_id)

    def set_photo(self, data, photo_id=""):
        """写真を預かる。次に話しかけられたとき、その言葉と一緒に Hermes へ渡す。撮り直したら置き換える。"""
        self.photo = Photo(data, photo_id)
        self.note("photo", bytes=len(data))
        self.send("photo", status="waiting", id=photo_id)

    def drop_photo(self, status="dropped"):
        if self.photo:
            photo_id = self.photo.id
            self.photo = None
            self.send("photo", status=status, id=photo_id)

    # ---- 入口 ----
    def on_audio(self, pcm16):
        """16kHz PCM16 の80ms。"""
        frame = pcm16.astype(np.float32) / 32768
        self.frame += 1
        if self.rec:
            self.rec.tick(pcm16)
        speaking = bool(self.reply and self.reply.committed)
        voiced, _ = self.vad.step(frame, speaking)
        if speaking:
            self._while_speaking(frame, voiced)
        elif self.reply:
            self._while_composing(frame, voiced)
        else:
            self._while_listening(frame, voiced)
        self.preroll = (self.preroll + [frame])[-3:]
        self._check_finished()
        self._show_state()

    def on_position(self, epoch, ms):
        r = self.reply
        if r and r.epoch == epoch and ms > r.played:
            if self.rec:
                self.rec.played(epoch, min(ms, r.total))
                for c in r.clauses:
                    if c.at is None and ms > c.start:
                        c.at = self.rec.t
            r.played, r.moved = min(ms, r.total), time.monotonic()
            r.wake.set()
            self._check_finished()
            self._show_state()

    # ---- 聞く ----
    def _while_listening(self, frame, voiced):
        t, c = self.turn, self.cfg.turn
        if voiced:
            if not t:
                t = self.turn = Turn(self.frame, list(self.preroll), list(self.preroll))
            t.voiced, t.silence, t.last_voice = t.voiced + 1, 0, time.monotonic()
            t.text, t.ending = None, 0
            if t.draft or t.drafting:
                self._drop_draft(t)
        elif t:
            t.silence += 1
        if not t:
            return
        t.pending.append(frame)
        t.pcm.append(frame)
        del t.pcm[:-250]
        self._pump(t)
        if self.asr and c.text_silence and t.silence == c.text_silence and t.voiced >= 8:
            self._spawn(self._check_ending(t))
        if t.ending and t.probe and t.probe.i < 0.75 and (t.ending == 2 or t.silence >= c.text_silence_weak and t.probe.w < 0.8):
            self._begin_reply(t, "text")
        elif t.silence >= c.commit_silence and not t.busy:
            if t.voiced >= 4 and (not t.probe or t.probe.i < 0.75):
                self._begin_reply(t, "silence")
            else:
                self._drop_turn()
        elif t.silence == 4:
            # このフレームでだけ、話の途中の間に相槌を返す余地があるかを見る。
            still_listening = t.probe is not None and t.probe.w >= 0.92
            if still_listening and t.voiced >= 18 and self._bc_ready():
                self._spawn_bc(t, "pause")

    async def _check_ending(self, t):
        voiced = t.voiced
        text = await self._transcribe(t)
        if t is self.turn and t.voiced == voiced:
            t.ending = ending(text)

    async def _transcribe(self, t):
        """最後の声までの文字起こし。同じ声について二度は行わない。"""
        if t.text is None and self.asr:
            voiced = t.voiced
            if not t.hearing or t.hearing[0] != voiced:
                t.hearing = voiced, asyncio.ensure_future(self.asr.text(np.concatenate(t.pcm)))
            text = await asyncio.shield(t.hearing[1])
            if t.voiced != voiced:  # 待つ間に声が続いた
                return text
            t.text = text
        return t.text or ""

    def _pump(self, t):
        if not t.busy and len(t.pending) >= self.cfg.turn.probe_frames:
            t.busy = True
            self._spawn(self._probe(t))

    async def _probe(self, t):
        a = self.cfg.audio
        try:
            while t is self.turn and len(t.pending) >= self.cfg.turn.probe_frames:
                chunk, t.pending = np.concatenate(t.pending), []
                p = await self.brain.probe(leveled(chunk, self.vad.gain(chunk, a.mic_target_rms, a.mic_max_gain)))
                if t is self.turn and p:
                    self._judge(t, p)
        finally:
            t.busy = False

    def _reply_reason(self, age, silence, p):
        c = self.cfg.turn
        # 短い呼びかけでは息継ぎを待つ。返答と待機の点差も含めて候補を絞る。
        usable_pause = silence - (2 if age < c.short_turn_frames else 0)
        for name, gap, score, lead in (
            ("clear", c.speak_silence, c.speak_prob, c.speak_margin),
            ("paused", c.speak_silence_paused, c.speak_prob_paused, c.speak_margin_paused),
        ):
            if usable_pause >= gap and p.s >= score and p.s - p.w >= lead:
                return name
        if silence >= c.speak_silence_long and p.s >= 0.03 and p.b + p.s >= 0.45:
            return "long"
        return "full" if p.full else ""

    def _backchannel_reason(self, t, p, age, spike):
        if not (p.s < 0.25 and self._bc_ready()):
            return ""
        b = self.cfg.backchannel
        if p.b >= b.prob and age >= 12 and t.voiced >= 8 and t.silence <= 6:
            return "model"
        # 相槌が明示されなくても、十分長い発話の切れ目なら点の変化を使う。
        if t.silence in range(2, 6) and age >= 56 and p.w >= 0.7:
            if spike >= b.spike_min and p.delta_bw >= b.delta_min:
                return "clause"
        return ""

    def _judge(self, t, p):
        c = self.cfg.turn
        t.probe, age = p, self.frame - t.start
        spike = 0.0 if t.ema is None else p.delta_bw - t.ema
        t.ema = p.delta_bw if t.ema is None else 0.75 * t.ema + 0.25 * p.delta_bw
        why = self._reply_reason(age, t.silence, p)
        self._trace("probe", age=age, silence=t.silence, w=round(p.w, 3), b=round(p.b, 3), s=round(p.s, 3), i=round(p.i, 3),
                    delta=round(p.delta_bw, 2), ms=round(p.ms), speak=why)
        if why:
            self._begin_reply(t, why)
        elif age <= 10 and t.voiced <= 3 and p.i >= 0.85:
            self._drop_turn()
        else:
            can_draft = c.draft and not (self.photo or t.draft or t.drafting)
            paused_speech = t.voiced >= 8 and t.silence >= c.draft_silence
            if can_draft and paused_speech and (p.s >= 0.15 or p.b + p.s >= 0.25):
                t.drafting = True
                self._spawn(self._make_draft(t))
            if reason := self._backchannel_reason(t, p, age, spike):
                self._spawn_bc(t, reason)

    def _drop_turn(self):
        if self.turn:
            self._drop_draft(self.turn)
        self.turn = None
        self._fire(self.brain.cancel_turn())

    @staticmethod
    def _fire(future):
        """結果を待たない処理。順番は brain 側が守る。"""
        future.add_done_callback(lambda f: f.cancelled() or (e := f.exception()) and print(f"[brain] {e}", flush=True))

    def _tidy(self):
        future = self.brain.tidy(0 if self.turn else 700)  # 相手が話していなければ、早めに済ませておく
        self._fire(future)
        future.add_done_callback(lambda f: not f.cancelled() and not f.exception() and f.result() and self._trace("compact", ms=round(f.result())))

    async def _make_draft(self, t):
        version = t.version
        try:
            raw, complete = await self.brain.draft(list(t.backchannels), bool(self.untold))
            if raw and t.version == version and t is self.turn:
                spoken = strip_opener(for_speech(raw), t.backchannels)
                if spoken:
                    t.draft = Draft(raw, spoken, complete, asyncio.create_task(self.tts.say(spoken)))
        finally:
            t.drafting = False

    def _drop_draft(self, t):
        t.version += 1
        self.brain.abort_draft()
        if t.draft:
            t.draft.wav.cancel()
            t.draft = None

    # ---- 相槌 ----
    def _bc_ready(self):
        b = self.cfg.backchannel
        return b.enabled and self.frame - self.last_bc >= b.cooldown

    def _spawn_bc(self, t, why):
        self.last_bc = self.frame

        async def run():
            text = await self.brain.backchannel(self.recent_bc[-3:])
            if not text or len(text) > 10 or text[-1] in "？?" or t is not self.turn:
                return
            wav = await self.tts.say_short(text, self.cfg.backchannel.gain)
            if t is not self.turn or not self.out:
                return
            t.backchannels.append(text)
            self.recent_bc = (self.recent_bc + [text])[-6:]
            self.send("backchannel", text=text)
            self._send_audio(BACKCHANNEL, self.epoch, wav)
            self._trace("backchannel", why=why)
        self._spawn(run())

    # ---- 返答を準備する ----
    def _open_reply(self, kind, turn=None):
        self.epoch += 1
        r = self.reply = Reply(self.epoch, kind, turn, moved=time.monotonic())
        self.overlap = Overlap()
        return r

    def _begin_reply(self, t, why):
        if self.photo:  # 先に作った返答は、写真のことを知らない
            self._drop_draft(t)
        self.turn = None
        r = self._open_reply("chat", t)
        r.photo = self.photo
        r.timing = {"why": why, "waited": round((time.monotonic() - t.last_voice) * 1000), "t0": time.monotonic(), "draft": bool(t.draft)}
        r.tasks = [self._spawn(self._complete(r, self._chat(r))), self._spawn(self._voice(r))]
        self._show_state()

    def _while_composing(self, frame, voiced):
        r = self.reply
        if r.kind != "chat":
            # 結果を伝える準備をしている間に話し始めた。先に聞いて、結果は後で伝える
            r.held_voiced = r.held_voiced + 1 if voiced else 0
            r.held = (r.held + [frame])[-12:]
            if r.held_voiced >= self.cfg.turn.resume_voiced:
                self._stop_reply()
                self._seed_turn(r.held)
            return
        r.held.append(frame)
        r.held_voiced = r.held_voiced + 1 if voiced else max(0, r.held_voiced - 1)
        if r.held_voiced >= self.cfg.turn.resume_voiced:
            self._stop_reply()
            t = self.turn = r.turn
            t.pcm += r.held
            if r.photo:  # 音声は文字に置き換えてしまったので、最初から入れ直す
                self._fire(self.brain.cancel_turn())  # 置き換える前だったとき
                t.pending = list(t.pcm)
            else:
                t.pending += r.held
            t.voiced, t.silence, t.last_voice, t.draft = t.voiced + r.held_voiced, 0, time.monotonic(), None
            t.text, t.ending = None, 0
            self._trace("resume")
            self._pump(t)

    async def _chat(self, r):
        t, draft = r.turn, r.turn.draft
        bc, waiting = list(t.backchannels), bool(self.untold)
        unsure = self.asr and (not t.probe or t.probe.i >= self.cfg.turn.noise_prob)  # 物音かもしれない
        if r.photo or unsure:
            text = await self._transcribe(t)
            if unsure and not has_words(text):
                self._ignore(r)
                return
        heard = self._spawn(self._heard(r))
        if r.photo:
            r.gen = await self.brain.begin_photo_reply(t.text or "これを見て。")
        else:
            r.gen = await self.brain.begin_reply(bc, draft.raw if draft else "", draft.complete if draft else False, waiting)
        said = draft.raw if draft else ""
        if draft:
            r.queue.append(draft.spoken)
            r.wake.set()
        text, calls = await self._generate(r, ClauseSplitter(*((10, 14, 18) if draft else (6, 10, 18))), None if draft else bc)
        said += text
        await self._seal(r, said)
        user = await asyncio.shield(heard)  # 割り込まれても、文字起こしは最後まで行う
        previous, self.last_exchange = self.last_exchange, (user, for_speech(said))
        self._trace("turn", tool=bool(calls), **({"user": user, "assistant": said} if self.cfg.server.log_text else {}))
        self.talks.append(Talk(time.time(), user, for_speech(said)))
        self.note("generated", epoch=r.epoch, user=user, assistant=said, calls=calls)
        if self.cfg.hermes.mode == "off":
            return
        if r.photo:  # 返答の準備中に取り消されたり、撮り直されたりしていないか確認する
            if self.photo is r.photo:
                self.offer = ""
                self.sent_photos.append(r.photo.id)
                self.drop_photo("sent")
                self.delegate(user or UNHEARD, photo=r.photo.data)
            return
        offer = self.offer
        if user or calls:
            self.offer = ""
        if offer and accepts(user or calls[0]["request"] if calls else user):
            self.delegate(f"{offer}（続き）\n先ほど途中だったこの調べものの続きを、時間をかけて詳しく調べてください。（ユーザーの返事: 「{user}」）", True)
        elif calls:
            self.delegate(calls[0]["request"])
        elif self.cfg.asr.rescue and user and needs_rescue(said, user) and not (waiting and accepts(user)):  # 待っている間の「お願いします」は、新しい依頼ではない
            context = f"\n（直前のやり取り: ユーザー「{previous[0]}」{self.cfg.persona.name}「{previous[1]}」）" if any(previous) else ""
            self._trace("rescue")
            self.delegate(user + context)

    def _ignore(self, r):
        """言葉ではなく物音だった。返事をせず、聞く状態に戻す。写真も預かったままにする。"""
        self.reply, r.dropped = None, True
        self._fire(self.brain.cancel_turn())
        self._trace("noise", why=r.timing["why"])
        if r.held_voiced:  # 確かめている間に話し始めた
            self._seed_turn(r.held)
        self._show_state()

    async def _complete(self, r, coro):
        """返答を最後まで作る。途中で失敗しても、できた所までで終えて聞く状態に戻す。"""
        try:
            await coro
        finally:
            if not r.text_done or not r.sealed:
                if not r.dropped and r is self.reply:
                    self._fire(self.brain.end_reply(r.gen, "".join(c.text for c in r.clauses)))
                r.text_done = r.sealed = True
                r.wake.set()

    async def _seal(self, r, said):
        await self.brain.end_reply(r.gen, for_speech(said))
        if r.dropped_text and not r.dropped and r is self.reply:
            await self.brain.rewrite(r.gen, for_speech(said))
        r.sealed = True
        self._check_finished()

    async def _heard(self, r):
        """文字起こし。声に出し始めて、聞き直しがなくなってから知らせる。"""
        ended = self.frame - r.turn.silence
        r.user = user = await self._transcribe(r.turn)
        if r.exchange and self.last_exchange is r.exchange:  # 文字起こしより先に割り込まれていた
            self.last_exchange = (user, r.exchange[1])
        while not (r.committed or r.voice_done or r.dropped):
            await asyncio.sleep(0.02)
        if r.dropped:
            return ""
        if self.rec:
            self.rec.label((r.turn.start - 1) * FRAME_MS / 1000, ended * FRAME_MS / 1000, f"相手: {user}")
        if user:
            photo = {"photo": True} if r.photo else {}
            self.send("heard", epoch=r.epoch, text=user, **photo)
            self._keep("me", user, before=r.line).update(photo)  # 文字起こしは、返答の声より遅れて届く
            self._fire(self.brain.set_user_text(r.gen, (PHOTO_MARK if r.photo else "") + user))
        return user

    async def _generate(self, r, splitter, opener_after=None):
        """モデルの出力を節に分けて合成待ちへ送る。(声に出す全文, ツール呼び出し) を返す。"""
        # 会話の最初の返事では、用件をうかがってよい
        closers = CloserFilter(self.cfg.persona.drop_closers and any(self.last_exchange) and r.kind == "chat" and not r.photo)
        parser, said, flushed = ReplyParser(), "", False

        def push(text, final=False):
            for clause in splitter.feed(text, final):
                r.queue.append(strip_opener(clause, opener_after) if not r.queue and not r.clauses else clause)
            r.wake.set()
        while not parser.done:
            # GPUを取り合うと合成が数倍遅くなるので、合成中は続きを作らずに待つ
            while (r.synth or (r.queue and not r.clauses)) and not r.voice_done:
                await asyncio.sleep(0.005)
            piece = await self.brain.next_piece(r.gen)
            if piece is None:
                break
            text = closers.feed(parser.feed(piece))
            said += text
            if "first_token" not in r.timing:
                r.timing["first_token"] = self._since(r)
            if parser.speech_over and not flushed:
                flushed = True
                rest = closers.feed("", True)
                text, said = text + rest, said + rest
                push(text, True)  # ツール呼び出しの出力を待たずに声に出す
            elif text:
                push(text)
            # 用件伺いを落としたら相槌しか残らなかった。そっけないので、続きを言わせる
            if parser.done and closers.only_nod(said) and not parser.calls and await self.brain.nudge(r.gen, said, LEAD):
                parser, closers.dropped = ReplyParser(), False
                closers.nudged, r.dropped_text = True, True
                said += LEAD
                push(LEAD)
        text = closers.feed(parser.feed("", True), True)
        said += text
        push(text, True)
        r.dropped_text = r.dropped_text or closers.dropped
        r.text_done = True
        r.wake.set()
        return said, parser.calls

    @staticmethod
    def _since(r):
        return round((time.monotonic() - r.timing["t0"]) * 1000) if "t0" in r.timing else 0

    # ---- 声に出す ----
    async def _next_text(self, r):
        """次に合成する文。再生に余裕がある間は、まとまるまで待って抑揚を良くする。"""
        while True:
            ready = "".join(r.queue)
            ahead = r.total - r.played
            if ready and (r.text_done or not r.clauses or ahead < 1500 or len(ready) >= 28 or (ready[-1] in "。！？!?" and len(ready) >= 12)):
                text = r.queue.pop(0)
                # 2文以上を一度に合成すると、文の間が延びた分だけ長さが足りなくなり、語尾が途切れやすい
                while r.clauses and r.queue and text[-1] not in SENTENCE_END and len(text) + len(r.queue[0]) <= 48:
                    text += r.queue.pop(0)
                return text
            if r.text_done and not ready:
                return None
            r.wake.clear()
            try:
                await asyncio.wait_for(r.wake.wait(), 0.25)
            except asyncio.TimeoutError:
                pass

    async def _voice(self, r):
        ready = r.turn.draft.wav if r.turn and r.turn.draft else None
        try:
            while (text := await self._next_text(r)) is not None:
                t0, r.synth = time.monotonic(), True
                try:
                    face = None if ready else await self._voice_face(r, text)
                    source, ready = ready or self.tts.say(text, face or "neutral"), None
                    wav = await source
                except Exception as e:
                    print(f"[tts] {e}", flush=True)
                    self._trace("error", error=str(e)[:300])
                    continue
                finally:
                    r.synth = False
                r.timing.setdefault("first_tts", round((time.monotonic() - t0) * 1000))
                if r is not self.reply or not self.out:
                    return
                if len(wav):
                    self._emit(r, text, wav, face)
            if r is self.reply and r.clauses:
                self._say(r, np.zeros(int(min(LAST_PAUSE, self.cfg.tts.pause_sentence) * RATE), np.float32))
        finally:
            r.voice_done = True
            self._check_finished()
            self._show_state()

    async def _voice_face(self, r, text):
        """声に付ける感情。選ばずに急ぐときは None。"""
        c = self.cfg.tts
        if not c.emotion:
            return None
        if known := face_from_words(text):
            return known
        if self.overlap.open:
            return None
        if r.turn and not r.clauses and time.monotonic() - r.turn.last_voice >= c.emotion_within:
            return None
        try:
            return await asyncio.wait_for(self._pick_face(r, text), 0.4)
        except asyncio.TimeoutError:
            return None

    def _pick_face(self, r, text):
        heard = r.user or (r.turn and r.turn.text) or (r.job or {}).get("title", "")
        return self.brain.face(heard, text, self.cfg.persona.face_neutral)

    def _emit(self, r, text, wav, face=None):
        if not r.committed:
            r.committed = True
            if r.kind == "chat" and r.held_voiced:  # ちょうど話し始めた声を、重なった声として引き継ぐ
                recent = r.held[-6:]
                self.overlap = Overlap(list(recent), list(recent), r.held_voiced, early=True)
            if r.kind != "answer":
                self._fire(self.brain.commit())
            self.send("reply", epoch=r.epoch)
            r.line = self._keep("ai", "")  # 中身は、どこまで声に出したかが決まってから入れる
            if t0 := r.timing.pop("t0", None):
                r.timing["first_audio"] = round((time.monotonic() - t0) * 1000)
            self._trace("latency", reply=r.kind, **r.timing)
        if r.clauses:
            pause = self.cfg.tts.pause_comma if r.clauses[-1].text[-1] in "、，" else self.cfg.tts.pause_sentence
            if r.played >= r.total:  # 合成が間に合わず、もう黙っている。その分は間から引く
                pause -= time.monotonic() - r.moved
            if pause > 0:
                self._say(r, np.zeros(int(pause * RATE), np.float32))
        clause = Clause(text, r.total, len(wav) * 1000 // RATE)
        r.clauses.append(clause)
        self.send("caption", epoch=r.epoch, text=text, start=clause.start, dur=clause.ms)
        self._say(r, wav)
        self._show_state()
        if self.cfg.persona.faces or face:
            self._spawn(self._face(r, r.clauses[-1], face))

    def _say(self, r, wav):
        r.total, r.moved = r.total + len(wav) * 1000 // RATE, time.monotonic()
        self._send_audio(SPEECH, r.epoch, wav)

    async def _face(self, r, clause, voice):
        """この節の表情を画面へ送る。声に感情を付けなかったときは、声を遅らせないよう今から選ぶ。"""
        if not voice and self.overlap.open:  # 割り込みの判定を優先する
            return
        name = voice or await self._pick_face(r, clause.text)
        if r is self.reply:
            if self.cfg.persona.faces:
                self.send("face", epoch=r.epoch, start=clause.start, face=name)
            self._trace("face", face=name, voice=bool(voice))

    def _send_audio(self, kind, epoch, wav):
        pcm = (np.clip(wav, -1, 1) * 32767).astype("<i2")
        if self.rec:
            self.rec.sent(epoch, pcm) if kind == SPEECH else self.rec.backchannel(pcm)
        for i in range(0, len(pcm), CHUNK):
            if self.out:
                self.out(HEADER.pack(kind, 0, 0, epoch) + pcm[i:i + CHUNK].tobytes())

    def _check_finished(self):
        r = self.reply
        if not r or not (r.voice_done and r.text_done and r.sealed):
            return
        stalled = self.overlap.mode != "hold" and time.monotonic() - r.moved > (r.total - r.played) / 1000 + 3
        if r.committed and r.played < r.total - 60 and not stalled:
            return
        if self.rec and not stalled:
            self.rec.played(r.epoch, r.total)
        r.played, self.reply = r.total, None
        if r.line:
            r.line["text"] = r.split_spoken()[0]
        self._label_reply(r)
        if not r.committed and r.kind != "answer":  # 声に出すものが無かった
            self._fire(self.brain.commit())
        if r.on_end:
            r.on_end()
        o, self.overlap = self.overlap, Overlap()
        if o.open:
            self._fire(self.brain.watch_end())
            if o.silence == 0 or o.action != "continue":
                self._seed_turn(o.pcm, o.silence)  # 話し終わりに重なった発話を取りこぼさない
        if o.mode != "play":
            self.send("mode", mode="play")
        self._tidy()

    def _label_reply(self, r):
        """実際に声に出した節を、記録の時刻つきで残す。"""
        if not self.rec:
            return
        for c in r.clauses:
            if c.at is not None:
                cut = r.played < c.start + c.ms * 0.95
                self.rec.label(c.at, min(self.rec.t, c.at + c.ms / 1000), f"{self.cfg.persona.name}: {c.text}{'（中断）' if cut else ''}")

    def _stop_reply(self):
        """返答をやめる。声に出した所までを会話に残す。"""
        r, self.reply = self.reply, None
        for task in r.tasks:
            task.cancel()
        if self.overlap.open:
            self._fire(self.brain.watch_end())
        self.overlap = Overlap()
        if not r.committed:
            r.dropped = True
            if r.kind != "answer":
                self._fire(self.brain.reopen())
            return
        self.epoch += 1
        r.line["text"] = r.split_spoken()[0]
        self.send("flush", epoch=self.epoch)
        self._label_reply(r)
        if self.rec:
            self.rec.stopped()
        if r.kind != "answer":
            said = r.split_spoken()[0]
            self._fire(self.brain.interrupt(said))
            r.exchange = self.last_exchange = (r.user, said)
        if r.on_end:
            r.on_end()
        self._tidy()

    def _seed_turn(self, frames, silence=0):
        """すでに届いている音声から、相手の発話を始める。"""
        t = self.turn = Turn(self.frame - len(frames), list(frames), list(frames), max(1, len(frames) - silence), silence, last_voice=time.monotonic())
        self._pump(t)

    # ---- 話している間 ----
    def _while_speaking(self, frame, voiced):
        o, c, r = self.overlap, self.cfg.overlap, self.reply
        if voiced:
            if not o.pcm:
                o.pcm, o.pending = list(self.preroll), list(self.preroll)
                o.early = r.kind == "chat" and r.played < c.early_ms
            o.voiced, o.silence = o.voiced + 1, 0
        else:
            o.silence += 1
            if not o.pcm:
                return
            if not o.open and o.silence > 2:  # 「ストップ」の子音のような短い途切れでは数え直さない
                self.overlap = Overlap()
                return
        o.pcm.append(frame)
        o.pending.append(frame)
        if not o.open and o.voiced >= c.start_voiced:
            o.open = True
            self._set_mode("duck")
        if o.early and o.voiced >= c.early_voiced:
            self._trace("overlap", action="early")
            self._yield()
            return
        if o.voiced >= (c.hold_voiced if o.action == "hold" else c.long_voiced):
            self._trace("overlap", action="long")
            self._yield()
            return
        if o.open and not o.busy and len(o.pending) >= self.cfg.turn.probe_frames:
            o.busy = True
            self._spawn(self._watch(r, o))
        if o.open and o.silence >= c.resume_silence and not o.busy:
            self._set_mode("play")
            self._fire(self.brain.watch_end())
            self.overlap = Overlap()

    def _yield(self):
        """話すのをやめ、重なった声を最初から聞く。"""
        o = self.overlap
        self._stop_reply()
        self._seed_turn(o.pcm, o.silence)
        self._show_state()

    def _set_mode(self, mode):
        if self.overlap.mode != mode:
            self.overlap.mode = mode
            if self.reply:
                self.reply.moved = time.monotonic()
            self.send("mode", mode=mode)

    async def _watch(self, r, o):
        a = self.cfg.audio
        try:
            if not o.action:
                o.action = "?"
                said, rest = r.split_spoken()
                await self.brain.watch_begin(said, rest.strip() or "（現在の文節をそのまま話し続けている）")
            while o is self.overlap and r is self.reply and len(o.pending) >= self.cfg.turn.probe_frames:
                chunk, o.pending = np.concatenate(o.pending), []
                w = await self.brain.watch_probe(leveled(chunk, self.vad.gain(chunk, a.mic_target_rms, a.mic_max_gain)), self.cfg.overlap.interrupt_prob)
                if o is not self.overlap or r is not self.reply or not w:
                    continue
                o.action = w.action
                self._trace("overlap", action=w.action, p=round(w.p_int, 3), ms=round(w.ms))
                if w.action == "continue":
                    self._set_mode("play")
                elif w.action == "hold":
                    self._set_mode("hold")
                else:
                    self._yield()  # 言われた内容ごと聞き直すので、話題の変更 (steer) も割り込みと同じでよい
        finally:
            o.busy = False

    # ---- 委譲 ----
    def delegate(self, request, deep=False, photo=None):
        job = {"id": next(self._ids), "title": request.splitlines()[0][:80], "t0": time.monotonic(), "deep": deep, "asked": Asked(request)}
        if self.talks:
            self.talks[-1].asked.append(job["asked"])
        self.jobs[job["id"]] = job
        job["t"] = self.rec.t if self.rec else 0
        self.note("tool.call", id=job["id"], name="ask_hermes", request=request)
        self.send("task", id=job["id"], status="started", request=job["title"])
        self._keep("task", job["title"])
        self.untold.add(job["id"])
        job["task"] = self._spawn(self._run_job(job, request, photo))
        job["task"].add_done_callback(lambda _: self.untold.discard(job["id"]))
        self._show_state()

    def cancel_job(self, job_id):
        job = self.jobs.pop(job_id, None)
        if job:
            job["asked"].status = "cancelled"
            job["task"].cancel()
            if self.reply and self.reply.job is job:
                self._stop_reply()
            self.send("task", id=job_id, status="cancelled")
            self._show_state()

    async def _run_job(self, job, request, photo=None):
        splitter, feed, reader = ClauseSplitter(), {"clauses": [], "done": False, "wake": asyncio.Event()}, None

        def push(clauses, done=False):
            feed["clauses"] += clauses
            feed["done"] = done
            feed["wake"].set()
        status, answer = "done", ""

        def read():
            job["reading"] = True
            return self._spawn(self._read_answer(job, feed, request))
        if self.cfg.hermes.reassure_sec:
            self._spawn(self._reassure(job))
        try:
            async for kind, text in self.hermes.ask(request, job["deep"], photo):
                self.note(f"tool.{kind}", id=job["id"], text=text)
                if kind == "result":
                    answer = text
                    continue
                if kind == "spoken":  # 残りはカードだけ。書き終わるのを待たずに読み終える
                    push(splitter.feed("", True), True)
                    if feed["clauses"] and not reader:
                        reader = read()
                    continue
                if kind == "card":
                    job["card"] = text
                    self._show_card({"id": job["id"], "title": job["title"], "markdown": text})
                    continue
                push(splitter.feed(text))
                answer += text
                if feed["clauses"] and not reader:
                    reader = read()
        except HermesError as e:
            status, answer = "failed", str(e)
            self.note("tool.failed", id=job["id"], error=str(e))
            push(splitter.feed(answer, True))
            reader = reader or read()
        except asyncio.CancelledError:
            push([], True)
            raise
        push(splitter.feed("", True), True)
        if not reader and feed["clauses"]:
            reader = read()
        job["asked"].status, job["asked"].answer = status, answer
        if offers_more(answer):
            self.offer = job["title"].removesuffix("（続き）")
        self._trace("job", status=status, deep=job["deep"], ms=round((time.monotonic() - job["t0"]) * 1000), streamed=bool(reader))
        self.jobs.pop(job["id"], None)
        if self.rec:
            self.rec.label(job["t"], self.rec.t, f"Hermes[{status}]: {job['title']}")
        self.send("task", id=job["id"], status=status)
        self._show_state()
        while not reader and answer:
            await self._floor()
            r = self._open_reply("report")
            r.tasks = [self._spawn(self._complete(r, self._report(r, answer))), self._spawn(self._voice(r))]
            while r is self.reply:
                await asyncio.sleep(0.04)
            job["asked"].told = r.committed
            if r.committed or r.sealed:  # 声に出す前に話しかけられたら、空いたときにやり直す
                break
        if reader:
            await reader

    def _show_card(self, card):
        self._keep("card", card["markdown"])
        if self.out:
            self.send("card", **card)
        else:
            self._cards.append(card)

    async def _reassure(self, job):
        """回答が遅いとき、忘れていないことを一度だけ伝える。"""
        await asyncio.sleep(self.cfg.hermes.reassure_sec)
        while self.reply or self.turn or not self.out:
            if job["id"] not in self.jobs or job.get("reading"):
                return
            await asyncio.sleep(0.04)
        if job["id"] in self.jobs and not job.get("reading"):
            r = self._open_reply("answer")
            r.queue, r.text_done, r.sealed, r.job = ["少し時間をかけて調べますね。", "分かったらお伝えします。"] if job["deep"] else ["もう少しかかりそうです。"], True, True, job
            r.tasks = [self._spawn(self._voice(r))]

    async def _floor(self):
        """相手も自分も話していない瞬間まで待つ。"""
        while self.reply or self.turn or not self.out:
            await asyncio.sleep(0.04)

    async def _report(self, r, answer):
        r.gen = await self.brain.begin_report("ask_hermes", json.dumps({"answer": answer[:1500]}, ensure_ascii=False))
        said, _ = await self._generate(r, ClauseSplitter())
        await self._seal(r, said)
        self.last_exchange = (self.last_exchange[0], for_speech(said))

    async def _read_answer(self, job, feed, request):
        """届いた回答を、言い直さずにそのまま読む。"""
        await self._floor()
        if feed["done"] and not feed["clauses"]:
            return
        r = self._open_reply("answer")
        r.sealed, r.job = True, job

        def record():
            said, rest = r.split_spoken()
            rest += "".join(feed["clauses"])
            if said:
                job["asked"].told = True
                body = f"{said}…{INTERRUPTED}" if rest else said
                self.last_exchange = (request.splitlines()[0], body)
                # 読み終えた回答は返答の側に全文が残る。言い残した分だけを結果として添える
                # カードの中身は声に出していないので、続けて聞かれても分かるように添える
                card = f"（画面に表示したカード）\n{job['card'][:600]}" if job.get("card") else ""
                self._fire(self.brain.note(f"[ツール実行結果: ask_hermes]{f'（続き）{rest[:400]}' if rest else ''}{card}", body[:600]))
        r.on_end = record
        r.tasks = [self._spawn(self._voice(r))]
        while r is self.reply:
            r.queue += feed["clauses"]
            feed["clauses"] = []
            r.text_done = feed["done"]
            r.wake.set()
            if feed["done"]:
                break
            feed["wake"].clear()
            await feed["wake"].wait()
        while r is self.reply:
            await asyncio.sleep(0.04)
        if not r.committed:  # 声に出す前に話しかけられた。空いたらもう一度
            feed["clauses"] = r.queue + feed["clauses"]
            await self._read_answer(job, feed, request)
