"""返答の文字列処理: 本文とツール呼び出しの分離、読み上げ単位への分割、読み上げ用の整形。"""
import json
import re

_CONTROL = ("<|channel>", "<channel|>", "<|turn>", "<turn|>", "<|audio>", "<audio|>")
SENTENCE_END = "。！？!?\n"
_CALL, _CALL_END = "<tool_call>", "</tool_call>"


def _held(text, markers):
    """末尾が markers のどれかの書き出しになっている長さ。"""
    return max((k for m in markers for k in range(1, min(len(text), len(m) - 1) + 1) if m.startswith(text[-k:])), default=0)


def parse_call(raw):
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        obj = json.loads(m.group(0))
        args = obj.get("arguments") or {}
        args = json.loads(args) if isinstance(args, str) else args
        name, request = str(obj.get("name") or ""), str(args.get("request") or "")
    except (AttributeError, ValueError):  # 途中で切れた・引用符が崩れたJSON
        name = (re.search(r'"name"\s*:\s*"([^"]+)', raw) or [None, ""])[1]
        request = (re.search(r'"request"\s*:\s*"(.*?)(?:"\s*\}|"?\s*$)', raw, re.S) or [None, ""])[1]
    request = request.strip()
    return {"name": name, "request": request} if name and request else None


class ReplyParser:
    """[S]「 に続く出力を読み、声に出す文とツール呼び出しに分ける。"""

    def __init__(self):
        self.buf, self.depth, self.calls, self.done = "", 1, [], False
        self._in_call = self._thinking = False

    @property
    def speech_over(self):
        """声に出す部分が終わった (残りはツール呼び出しだけ)。"""
        return self.done or self._in_call

    def feed(self, piece, final=False):
        if self.done:
            return ""
        self.buf += piece
        out = ""
        while self.buf and not self.done:
            if self._in_call:
                end = self.buf.find(_CALL_END)
                if end < 0 and not final:
                    break
                call = parse_call(self.buf if end < 0 else self.buf[:end])
                if call:
                    self.calls.append(call)
                self.done, self.buf = True, ""
            elif self._thinking:
                end = self.buf.find("<channel|>")
                if end < 0:
                    self.buf = self.buf[-9:]
                    break
                self.buf, self._thinking = self.buf[end + 10:], False
            else:
                hits = [(i, m) for m in (_CALL, *_CONTROL) if (i := self.buf.find(m)) >= 0]
                at, marker = min(hits) if hits else (len(self.buf) - (0 if final else _held(self.buf, (_CALL, *_CONTROL))), None)
                out += self._spoken(self.buf[:at])
                if self.done and marker != _CALL:
                    self.buf = ""
                    break
                self.buf = self.buf[at + len(marker or ""):]
                if marker is None:
                    break
                if marker == _CALL:
                    self._in_call, self.done = True, False
                elif marker == "<|channel>":
                    self._thinking = True
                elif marker != "<channel|>":
                    self.done = True
        return out

    def _spoken(self, text):
        # 本文中の「」は数えて、返答を閉じる 」 だけで終わる
        for i, c in enumerate(text):
            if c == "「":
                self.depth += 1
            elif c == "」":
                self.depth -= 1
                if self.depth == 0:
                    self.done = True
                    return text[:i]
        return text


class ClauseSplitter:
    """文の終わりと、十分に長い読点で区切る。最初の節は短くして早く声に出す。"""

    def __init__(self, first=6, second=10, rest=18):
        self.buf, self.count, self.sizes = "", 0, (first, second, rest)

    def feed(self, text, final=False):
        self.buf += text
        out = []
        while True:
            size, cut = self.sizes[min(self.count, 2)], 0
            for i, c in enumerate(self.buf):
                if (c in SENTENCE_END and i >= 2) or (c in "、，" and i >= size):
                    cut = i + 1
                    break
            if not cut:
                break
            self._push(out, self.buf[:cut])
            self.buf = self.buf[cut:]
        if final:
            self._push(out, self.buf)
            self.buf = ""
        return out

    def _push(self, out, raw):
        text = for_speech(raw).lstrip("。！？!?」』）、， ")  # 直前の区切りに続いていた記号
        if text:
            self.count += 1
            out.append(text)


def for_speech(text):
    t = re.sub(r"```.*?```", "", text, flags=re.S)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://[^\s、。）」]+", "", t)
    t = re.sub(r"(?m)^\s*(?:#{1,6}|[-*+]|\d+\.)\s+", "", t)
    t = re.sub(r"\[[^\]]*\]|[*#`_~|]|[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]", "", t).strip()
    # 笑い声の表記を揃える。「わはは」は「わ」が発音されて不自然なため、最も自然に聴こえる「あはは」に寄せる
    t = re.sub(r"(?:わはは+|ははは+|あはは+)", "あはは", t)
    return t if re.search(r"\w", t) else ""


_CLOSER_START = re.compile(r"(?:また|他に|ほかに|何か|なにか|もし|いつでも|お手伝い|お困り|ご不明|気になる)")
_CLOSER = re.compile(r"お困り|お手伝い|ご用|ご不明|(?:気にな|知りた|聞きた|疑問|質問).*(?:あれば|ありましたら|あったら|出てき|ありますか)|(?:いつでも|気軽に).*(?:声|言って|聞いて|おっしゃ|どうぞ)")
_SENTENCE = re.compile(r"[^。！？!?\n]*[。！？!?\n]+")


class CloserFilter:
    """会話の途中で付け足される用件伺い (「何かお困りのことは…」など) の文を落とす。最初の文は落とさない。"""

    def __init__(self, enabled):
        self.enabled, self.buf, self.kept, self.dropped, self.nudged = enabled, "", "", False, False

    def only_nod(self, said):
        return self.dropped and not self.nudged and len(said) <= 12 and bool(re.match(r"そう|なるほど|はい|へえ|ふむ", said.strip()))

    def feed(self, text, final=False):
        if not self.enabled:
            self.kept += text
            return text
        self.buf += text
        out = ""
        while self.buf:
            head = self.buf.lstrip()
            starts = bool(self.kept.strip()) and self.kept.rstrip()[-1:] in "。！？!?" and _CLOSER_START.match(head)
            undecided = self.kept.rstrip()[-1:] in "。！？!?" and len(head) < 4 and not final  # 書き出しがまだ短い
            m = _SENTENCE.match(self.buf)
            if (starts or undecided) and self.kept.strip():
                if not m and not final:
                    break  # 用件伺いかもしれない文は、終わりまで見てから決める
                sentence = m.group() if m else self.buf
                self.buf = self.buf[len(sentence):]
                if _CLOSER_START.match(sentence.lstrip()) and _CLOSER.search(sentence):
                    self.dropped = True
                    continue
            else:
                sentence = m.group() if m else self.buf
                self.buf = self.buf[len(sentence):]
            out, self.kept = out + sentence, self.kept + sentence
        return out


_UNFINISHED = re.compile(r"(?:えっと|えーと|あの|その|それ|で|でも|だから|なんか|まあ|あと|って|さ)ね?$")
_ASKING = re.compile(
    r"[？?]$|(?:です|ます|でしょう|ました|でした|ません)か$|(?:[るいただ]|ない|てん|な)の$|かな$|っけ$|よね$"
    r"|(?:ください|下さい|ちょうだい|お願い(?:します)?|教えて|調べて|ほしい|もらえる|くれる)$|ありがとう(?:ございます)?$"
)
_STATING = re.compile(r"(?:です|ます|ました|でした|ません|ない|(?<!ま)た|だ|よ|ね|な)$")


def has_words(transcript):
    """文字起こしに言葉があるか。衣ずれなどの物音は「。」だけになる。"""
    return bool(re.search(r"\w", transcript))


def ending(text):
    """文字起こしの終わり方。2: 質問や依頼で終わった / 1: 言い切った / 0: まだ続きそう。"""
    text = re.sub(r"[\s。、，！!…]+$", "", text)
    if not text or _UNFINISHED.search(text):
        return 0
    return 2 if _ASKING.search(text) else 1 if _STATING.search(text) else 0


def strip_opener(text, recent_bc):
    """相槌を打った直後の返答から、重なる感嘆詞を落とす。"""
    if not recent_bc:
        return text
    return re.sub(r"^(?:わあ|わぁ|へえ|へぇ|うんうん|うん|なるほど|いいね|おお|あぁ|ああ|あ)[！!、,\s]+", "", text).strip() or text
