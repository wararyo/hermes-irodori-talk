"""KV上の会話の操作。seq 0 に会話、seq 1 に「自分が話している間」の監視を置く。

すべてのメソッドを同じ1スレッドで呼ぶ (AsyncBrain がそうする)。
音声の後ろに判定用の文字列を足して1ステップだけ計算し、すぐ巻き戻すので、聞いている間の判定は会話に跡を残さない。
"""
import asyncio
import math
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .shim import utf8_decoder

MAIN, WATCH, FACE = 0, 1, 2
STEP_MS = 240
USER, MODEL, END = "<|turn>user\n", "<|turn>model\n<|channel>thought\n<channel|>", "<turn|>\n"
AUDIO, AUDIO_END = "<|audio>", "<audio|>"
PHOTO_MARK = "（写真を1枚添付）"
INTERRUPTED = "（相手が話し始めたため、ここで終了）"
RESERVE = 1100  # 1ターン分 (約30秒の音声と返答) として空けておく長さ
KEEP = 1000     # 詰め直すときに残す文字の長さ。多いほど覚えていられるが、詰め直しに時間がかかる
TAIL = 420      # 返答を書くために残す長さ
MEMO = 400      # 前回までの会話のメモの上限。長いほど、つないだ直後の最初の判定が遅れる


FACES = {"平": "neutral", "喜": "happy", "笑": "laugh", "照": "shy", "驚": "surprised", "悲": "sad", "怒": "angry", "考": "thinking", "困": "troubled", "眠": "sleepy"}
# どれも平静なセリフ。このときの点数を基準にして、モデルが特定の文字を選びたがる癖を打ち消す
# 短い返事だけを基準にすると、長い説明が「悲しい」「眠い」に偏る (実際の会話の記録で確認)
_PLAIN = (("今何時？", "今は三時です。"), ("これは何？", "それは机です。"), ("駅はどっち？", "右に曲がってください。"),
          ("会議は何時から？", "二時からです。"), ("この本は誰の？", "図書館の本です。"), ("今日は何曜日？", "今日は水曜日です。"),
          ("パソコンの選び方を教えて。", "用途によって、必要な性能が変わってきます。"), ("電車とバスはどう違うの？", "電車は線路を走り、バスは道路を走る乗り物です。"),
          ("冷蔵庫の容量ってどれくらい？", "一般的な家庭用なら、四百から五百リットルくらいです。"), ("来週の予定は？", "二十日の月曜日は、十時から会議の予定があります。"),
          ("消費税って何パーセント？", "標準の税率は十パーセントで、食料品などは八パーセントです。"), ("ちょっと調べて。", "承知しました。営業時間について調べてみますね。"),
          ("このプリンターの速度は？", "一分間に二十枚ほど印刷できて、前の機種の約一・五倍です。"), ("つまりどういうこと？", "つまり、大きいほうが二倍の量を一度に運べるという違いです。"),
          ("ありがとう。", "また何か気になることがあれば、声をかけてください。"), ("USBの規格って？", "USB3.2は最大で毎秒二十ギガビット、USB4は四十ギガビットです。"))


# 言葉だけで表情が決まるもの
_GIVEAWAY = ((r"どういたしまして|おめでとう|(?:わあ、?)?ありがとうございます|お役に立て|おはよう|こんにちは|承知しました|ちょっと調べて|調べてみますね", "happy"),
             (r"(?:あはは+|わはは+|ははは+|うふふ|ふふっ?)", "laugh"), (r"えへへ|てへ", "shy"), (r"うーん|う〜ん", "thinking"), (r"ふわあ|ふぁ|むにゃ", "sleepy"), (r"ええっ|えっ[、！!？?]", "surprised"))


def face_from_words(line):
    """言葉だけで決まる表情。計算が要らないので、急ぐときにも使える。"""
    return next((name for pattern, name in _GIVEAWAY if re.match(pattern, line)), None)


@dataclass
class Probe:
    w: float
    b: float
    s: float
    i: float
    delta_bw: float
    ms: float
    full: bool = False


@dataclass
class Watch:
    action: str
    p_int: float
    ms: float


def _softmax(values):
    top = max(values)
    exps = [math.exp(v - top) for v in values]
    return [e / sum(exps) for e in exps]


def user_turn(text):
    return f"{USER}{text}{END}"


def model_turn(text):
    return f"{MODEL}[S]「{text}」{END}"


class Brain:
    def __init__(self, shim, model_cfg, prompts, delegate=True, faces=False):
        self.k, self.cfg = shim, model_cfg
        tok = shim.tokenize
        self.turn_tags = [tok(c, special=False)[0] for c in "WBSI"]
        self.watch_tags = [tok(c, special=False)[0] for c in "CHYT"]
        self.open_quote = tok("]「", special=False)
        self.probe_tail = tok(f"{AUDIO_END}{END}{MODEL}[")
        self.system = "\n\n".join([prompts["persona"], prompts["turn"]] + ([prompts["delegate"]] if delegate else []))
        self.watch_system = prompts["overlap"]
        self.face_system = prompts["face"] if faces else ""
        self.photo_note, self.waiting_note = prompts["photo"], prompts["waiting"]
        self.face_tags = [tok(c, special=False)[0] for c in FACES]
        self.face_base = [0.0] * len(FACES)
        self.sys = [0, 0, 0]
        self.draft_abort = False
        self._gen = 0
        self._load_system()
        self.reset()

    def _load_system(self):
        self.k.clear()
        for seq, text in ((MAIN, self.system), (WATCH, self.watch_system), (FACE, self.face_system)):
            if text:
                self.sys[seq] = self.k.decode(self.k.tokenize(f"<|turn>system\n{text}{END}", bos=True), 0, seq)

    def reset(self, memo=None):
        """会話を最初の状態に戻す。前置きのKVは使い回す。

        memo(長さを数える関数, 上限) が返す文を、前置きのすぐ後ろに置く。置いた文を返す。"""
        self._gen += 1
        for seq in (MAIN, WATCH):
            self.k.audio_end(seq)
            self.k.rollback(seq, self.sys[seq])
        self.pos, self.watch_pos = self.sys[:2]
        text = memo(lambda t: len(self.k.tokenize(t)), min(MEMO, (self.k.limit - RESERVE - self.pos) // 3)) if memo else ""
        if text:
            self.pos = self.k.decode(self.k.tokenize(f"<|turn>system\n{text}{END}"), self.pos, MAIN)
        self.start = self.pos    # 会話の始まり。詰め直すときも、ここより前は残す
        self.listening = self.watching = False
        self.turn_start = self.reply_start = self.pos
        self.reply_prefix = ""
        self.hinted = False      # 返答のためだけの指示が、KVに残っている
        self.history = []        # [相手, 自分]。KVを詰めるときに使う
        self._entries = {}
        self.undecided = False   # 返答を作り始めたが、まだ声に出していない
        return text

    def warmup(self):
        """最初の会話で待たせないよう、両方のシーケンスで計算を一度ずつ済ませる。"""
        import numpy as np
        noise = np.random.default_rng(0).normal(0, 0.01, 16000 * STEP_MS // 1000 * 2).astype(np.float32)
        for _ in range(2):
            self.probe(noise)
        self.watch_begin("こんにちは。", "今日は")
        self.watch_probe(noise)
        self.reset()
        if self.face_system:
            self.face_base = [sum(c) / len(_PLAIN) for c in zip(*(self._face_scores(*x) for x in _PLAIN))]

    # ---- 表情 ----
    def _face_scores(self, heard, line):
        self.k.decode(self.k.tokenize(f"{USER}相手「{heard[-80:]}」\nセリフ「{line[-120:]}」{END}{MODEL}"), self.sys[FACE], FACE, logits=True)
        scores = self.k.logits(self.face_tags)
        self.k.rollback(FACE, self.sys[FACE])
        return scores

    def face(self, heard, line, neutral=0.0):
        """line を言うときの表情。会話とは別の場所で1ステップだけ計算する。"""
        if known := face_from_words(line):
            return known
        scores = [a - b for a, b in zip(self._face_scores(heard, line), self.face_base)]
        scores[0] += neutral
        scores[-1] = -math.inf  # 眠そうな顔は、言葉ではっきり分かるときだけ
        return list(FACES.values())[max(range(len(scores)), key=scores.__getitem__)]

    # ---- 聞く ----
    def probe(self, pcm):
        t0 = time.perf_counter()
        if not self.listening:
            self._gen += 1
            self.turn_start = self.pos
            self.pos = self.k.audio_begin(MAIN, self.pos, STEP_MS, USER + AUDIO)
            self.listening = True
        self.pos, rows = self.k.audio_push(MAIN, pcm, self.pos)
        if not rows:
            return None
        self.k.decode(self.probe_tail, self.pos, MAIN, logits=True)
        raw = self.k.logits(self.turn_tags)
        self.k.rollback(MAIN, self.pos)
        w, b, s, i = _softmax(raw)
        return Probe(w, b, s, i, raw[1] - raw[0], (time.perf_counter() - t0) * 1000, self.pos > self.k.limit - TAIL - 40)

    def cancel_turn(self):
        if self.listening:
            self.k.audio_end(MAIN)
            self.k.rollback(MAIN, self.turn_start)
            self.pos, self.listening = self.turn_start, False

    def _cue(self, tag, note):
        """判定の続きとして tag を選んだ状態にするトークン列。"""
        if note:
            return self.k.tokenize(f"{AUDIO_END}{note}{END}{MODEL}[{tag}]「")
        return self.probe_tail + [self.turn_tags["WBSI".index(tag)]] + self.open_quote

    def _sample(self, seq=MAIN, temperature=None, top_k=None):
        return self.k.sample(seq, self.cfg.temperature if temperature is None else temperature, top_k or self.cfg.top_k, random.getrandbits(32))

    def _short(self, cue, limit, stop, temperature=None, top_k=None):
        """cue に続く短い文を作り、KVを元へ戻す。(文, 」で閉じたか) を返す。"""
        pos, out, dec = self.k.decode(cue, self.pos, MAIN, logits=True), "", utf8_decoder()
        closed = False
        try:
            for _ in range(limit):
                token = self._sample(MAIN, temperature, top_k)
                if self.k.is_eog(token):
                    closed = True
                    break
                out += dec.decode(self.k.piece(token))
                if "」" in out:
                    out, closed = out.split("」", 1)[0], True
                    break
                if stop(out) or self.draft_abort:
                    break
                pos = self.k.decode([token], pos, MAIN, logits=True)
        finally:
            self.k.rollback(MAIN, self.pos)
        return out, closed

    def backchannel(self, avoid):
        if not self.listening:
            return ""
        self.draft_abort = False
        excluded = "".join(f"「{word}」" for word in dict.fromkeys(avoid))
        note = f"（相槌は相手の話に合わせて一言だけ。{excluded}は今回は使わない。）" if excluded else ""
        text, _ = self._short(self._cue("B", note), 6, lambda t: any(c in t for c in "\n。[<"), 0.65, 16)
        for c in "\n。[<":
            text = text.split(c, 1)[0]
        return text.strip(" 「」、,")

    def draft(self, recent_bc, waiting=False):
        """返答の最初の節だけを先に作る。会話には残さない。(文, それで全文か)"""
        self.draft_abort = False
        if not self.listening:
            return "", False

        def stop(t):
            t = t.strip()
            return "<" in t or (len(t) >= 6 and t[-1] in "。！？!?") or (len(t) >= 10 and t[-1] == "、")
        text, closed = self._short(self._cue("S", self._bc_note(recent_bc) + (self.waiting_note if waiting else "")), 28, stop)
        if self.draft_abort:
            return "", False
        cut = "<" in text
        text = text.split("<", 1)[0].strip()
        ended = closed or cut or text[-1:] in tuple("。！？!?、")
        return (text, closed and not cut) if ended else ("", False)

    @staticmethod
    def _bc_note(recent_bc):
        return f"（直前の「{recent_bc[-1]}」で聞いていることは伝わっています。次は用件への返事から始めてください。）" if recent_bc else ""

    # ---- 話す ----
    def begin_reply(self, recent_bc=(), prefill="", complete=False, waiting=False):
        """聞き終えた音声への返答を始める。commit するまでは reopen で聞く状態へ戻せる。

        waiting は、調べものの結果をまだ伝えていないとき。短く返すよう指示し、その指示は会話に残さない。"""
        if not self.listening:
            return 0
        note = self._bc_note(recent_bc)
        self.reply_start, self.reply_prefix = self.pos, f"{AUDIO_END}{note}{END}"
        cue = self._cue("S", note + (self.waiting_note if waiting else "")) + (self.k.tokenize(prefill, special=False) if prefill else [])
        self.history.append(["（ユーザー発話）", ""])
        gen = self._start(cue, prefill, complete)
        self.hinted = waiting
        return gen

    def begin_report(self, tool, result):
        """ツールの結果を自分の言葉で伝える返答を始める。"""
        self.cancel_turn()
        note = (f"[ツール実行結果: {tool}]\n{result}\nこの結果をもとに、話し言葉で分かりやすく簡潔にユーザーへ報告してください。"
                "（<tool_call> は出力しないでください）")
        self.reply_start, self.reply_prefix = self.pos, user_turn(note)
        self.history.append([f"[ツール結果: {tool}]", ""])
        return self._start(self.k.tokenize(f"{self.reply_prefix}{MODEL}[S]「"), "", False)

    def begin_photo_reply(self, text):
        """写真つきで話しかけられた。写真は見えないので、これから見てみることを一言伝える返答を始める。

        音声のままだと質問をつかみ損ねやすいので、音声を外して文字起こしに置き換える。reopen しても音声は戻らない。"""
        self.cancel_turn()
        said = f"{PHOTO_MARK}{text}"
        self.reply_start, self.reply_prefix = self.pos, user_turn(said)
        self.history.append([said, ""])
        gen = self._start(self.k.tokenize(f"{user_turn(self.photo_note + chr(10) + text)}{MODEL}[S]「"), "", False)
        self.hinted = True
        return gen

    def _start(self, cue, prefill, complete):
        self._gen += 1
        self.undecided, self.hinted = True, False
        self.k.sampler_reset(MAIN)
        self.pos = self.k.decode(cue, self.pos, MAIN, logits=True)
        self._text, self._left, self._dec = prefill, 0 if complete else self.cfg.max_tokens, utf8_decoder()
        self._token = self._sample()  # 次の計算 (監視など) で候補が消える前に選んでおく
        self._entries = {g: e for g, e in self._entries.items() if g > self._gen - 40} | {self._gen: self.history[-1]}
        return self._gen

    def next_piece(self, gen):
        """返答の続きを1トークン分返す。終わりか、別の処理で無効になっていたら None。"""
        if gen != self._gen or self._left <= 0 or self.pos >= self.k.limit - 16:
            return None
        token = self._token
        if self.k.is_eog(token):
            return None
        self._left -= 1
        self.pos = self.k.decode([token], self.pos, MAIN, logits=True)
        self._token = self._sample()
        text = self._dec.decode(self.k.piece(token))
        self._text += text
        return text

    def end_reply(self, gen, spoken):
        if gen != self._gen:
            return
        tail = END if self._text.rstrip().endswith("」") else f"」{END}"
        if self.hinted:  # 指示だけを消し、ツール呼び出しは残す
            self.hinted = False
            self.k.rollback(MAIN, self.reply_start)
            self.pos, tail = self.reply_start, f"{self.reply_prefix}{MODEL}[S]「{self._text}{tail}"
        self.pos = self.k.decode(self.k.tokenize(tail), self.pos, MAIN)
        self.history[-1][1] = spoken
        self._gen += 1

    def rewrite(self, gen, spoken):
        """声に出さずに落とした文を、会話の記録からも消す。残すと、同じ言い回しを繰り返しやすくなる。"""
        if self._entries.get(gen) is not self.history[-1]:
            return
        self.k.rollback(MAIN, self.reply_start)
        self.pos = self.k.decode(self.k.tokenize(self.reply_prefix + model_turn(spoken)), self.reply_start, MAIN)

    def nudge(self, gen, said, lead):
        """said まで言った所へ戻し、lead から続きを作らせる。"""
        if gen != self._gen:
            return False
        self.k.rollback(MAIN, self.reply_start)
        self.pos = self.k.decode(self.k.tokenize(f"{self.reply_prefix}{MODEL}[S]「{said}{lead}"), self.reply_start, MAIN, logits=True)
        self._text, self._left, self._dec = said + lead, 80, utf8_decoder()
        self._token = self._sample()
        return True

    def commit(self):
        """返答を声に出し始めた。もう聞き直せないので音声入力を閉じる。"""
        self.undecided = False
        if self.listening:
            self.k.audio_end(MAIN)
            self.listening = False

    def reopen(self):
        """声に出す前に相手が話し始めたので、作りかけの返答をなかったことにする。"""
        self._gen += 1
        if self.undecided:
            self.k.rollback(MAIN, self.reply_start)
            self.pos, self.undecided = self.reply_start, False
            self.history.pop()

    def interrupt(self, spoken):
        """割り込まれた。声に出し終えた所までを会話に残す。"""
        self._gen += 1
        self.commit()
        body = (f"{spoken}…" if spoken else "") + INTERRUPTED
        self.k.rollback(MAIN, self.reply_start)
        self.pos = self.k.decode(self.k.tokenize(self.reply_prefix + model_turn(body)), self.reply_start, MAIN)
        self.history[-1][1] = body

    def note(self, user, spoken):
        """KVの外で済んだやり取り (外部の回答の読み上げ) を会話に加える。"""
        self.cancel_turn()
        self.history.append([user, spoken])
        self.pos = self.k.decode(self.k.tokenize(user_turn(user) + model_turn(spoken)), self.pos, MAIN)

    def set_user_text(self, gen, text):
        """文字起こしが届いた。KVを詰めるときに、音声の代わりに使う。"""
        if gen in self._entries:
            self._entries[gen][0] = text

    def tidy(self, spare=0, keep=12):
        """残りが少なければ、古い音声を捨てて直近のやり取りを文字だけで入れ直す。詰めたら所要時間 (ms)。

        spare は、急がないときに早めに詰めておくための余裕。"""
        t0 = time.perf_counter()
        self.history = self.history[-16:]
        if self.listening or self.pos <= self.k.limit - RESERVE - spare:
            return 0
        room = min(KEEP, max(200, (self.k.limit - RESERVE - self.start) * 2 // 3))
        self.k.rollback(MAIN, self.start)
        self.pos = self.start
        turns = []
        for user, spoken in reversed([h for h in self.history if h[1]][-keep:]):
            tokens = self.k.tokenize(user_turn(user) + model_turn(spoken))
            if len(tokens) > room:
                break
            room -= len(tokens)
            turns.insert(0, tokens)
        self.pos = self.k.decode([t for tokens in turns for t in tokens], self.pos, MAIN)
        return (time.perf_counter() - t0) * 1000

    # ---- 自分が話している間の監視 ----
    def watch_begin(self, spoken, remaining):
        self.watch_end()
        head = f"{USER}[AI発声済み] {spoken}\n[AI残り予定] {remaining}\n[割り込みユーザー音声] {AUDIO}"
        self.watch_pos = self.k.audio_begin(WATCH, self.watch_pos, STEP_MS, head)
        self.watching = True

    def watch_probe(self, pcm, threshold=0.2):
        t0 = time.perf_counter()
        if not self.watching or self.watch_pos > self.k.limit - 60:
            return None
        self.watch_pos, rows = self.k.audio_push(WATCH, pcm, self.watch_pos)
        if not rows:
            return None
        self.k.decode(self.probe_tail, self.watch_pos, WATCH, logits=True)
        p = _softmax(self.k.logits(self.watch_tags))
        self.k.rollback(WATCH, self.watch_pos)
        action = "continue" if 1 - p[0] < threshold else ("hold", "yield", "steer")[max(range(3), key=lambda n: p[n + 1])]
        return Watch(action, 1 - p[0], (time.perf_counter() - t0) * 1000)

    def watch_end(self):
        self.k.audio_end(WATCH)
        self.k.rollback(WATCH, self.sys[WATCH])
        self.watch_pos, self.watching = self.sys[WATCH], False


class AsyncBrain:
    """Brain のメソッドを専用スレッドで順番に実行する。`await brain.probe(pcm)` のように使う。"""

    def __init__(self, factory):
        self._pool, self._factory, self._brain = ThreadPoolExecutor(1, "brain"), factory, None

    async def start(self):
        def make():
            self._brain = self._factory()
        await asyncio.get_running_loop().run_in_executor(self._pool, make)

    def abort_draft(self):
        self._brain.draft_abort = True

    def __getattr__(self, name):
        def call(*args):
            # 呼び出し側が取り消されても、順番待ちに入れた処理は必ず実行される
            return asyncio.shield(asyncio.get_running_loop().run_in_executor(self._pool, lambda: getattr(self._brain, name)(*args)))
        return call
