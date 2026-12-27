"""前回までの会話のメモ。言葉の規則だけで抜き出すので、モデルの計算は要らない。

文字起こしには聞き間違いが多いので、頼まれたことは、モデルが書いたHermesへの依頼文を使う。
答えの中身は書かない。書くと、変わったはずの天気や予定をメモから答えてしまう。
"""
import difflib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from .rescue import offers_more

NOW = "今は{now}。"
HEAD = "前回までの会話のメモ。続きの話をされたときだけ参考にする。天気・価格・予定など変わる情報は、メモにあっても調べ直す。\n"


@dataclass
class Asked:
    """Hermesへの依頼。"""
    request: str
    status: str = ""      # done / failed / cancelled。空なら答えが出ていない
    answer: str = ""
    told: bool = False    # 答えを声に出した


@dataclass
class Talk:
    """1往復のやり取り。"""
    at: float
    user: str
    said: str
    asked: list = field(default_factory=list)


_SMALL_TALK = re.compile(
    r"[\s、。，．,.？！!?…]+|えっ?とね?|あの[ねさ]?|いやー?|今日ね|こんに?ち[はわ]|こんばん[はわ]|おはよう|おやすみ(?:なさい)?|お疲れ(?:様|さま)(?:です|でした)?|ありがとう|ござい(?:ます|ました)"
    r"|わかりました|分かりました|わかった|了解(?:です)?|オッケー|なるほど|大丈夫(?:です)?|お願いします|聞こえますか|元気ですか|またね|うん|はい|はーい|ええ|そう(?:です)?ね?|じゃあ|まあ|一旦|やっぱり|ごめん")
_CORRECTION = re.compile(r"違い?ます|じゃなくて|そうじゃなく|ちが[うい]")
_FAILED = re.compile(r"すみません|ごめんなさい|できませんでした|該当しませ|見つかりません")
_ACTION = re.compile(r"登録|リマインド|変更|削除|入れて|覚えて(?:おいて|いて)")
_REQUEST_END = re.compile(r"(?:について|を|の|は)?(?:詳しく)?(?:調べて|教えて|比較して|登録して)?(?:ください)?[。？?か]*$")
_LOOKUP_END = re.compile(r"(?:について|を)?(?:詳しく)?(?:調べて|教えて|比較して)(?:ください)?[。？?]*$")
_SENTENCE = re.compile(r"[^。！？!?]+[。！？!?]*")
_EMPTY_REPLY = re.compile(r"(?:承知(?:いた)?しました|どういたしまして|こんにちは|こんばんは|なるほど|そうなんです[ねか])[。！!]*")
SHORT = 9  # 挨拶や言いよどみを除いてこれより短い発話は、後で思い出す手がかりにならない


def _core(text):
    return _SMALL_TALK.sub("", text)


def _cut(text, n):
    return text if len(text) <= n else text[:n - 1] + "…"


def _same(a, b):
    return difflib.SequenceMatcher(None, _REQUEST_END.sub("", a), _REQUEST_END.sub("", b)).ratio() > 0.6


def _outcome(a):
    first = _SENTENCE.match(re.sub(r"\s+", "", a.answer))
    if a.status == "cancelled":
        return "中止した"
    if a.status == "failed" or first and _FAILED.search(first.group()):
        return "うまくいかなかった"
    if not first:
        return "答えは出ていない"
    if _ACTION.search(a.request):
        return "済み"
    if not a.told:
        return "調べたが、答えはまだ伝えていない"
    return "途中まで調べて答えた" if offers_more(a.answer) else "調べて答えた"


def _reply(said):
    return next((s for s in _SENTENCE.findall(said) if not _EMPTY_REPLY.fullmatch(s.strip())), "").strip()


def extract(talks):
    """1つの会話から、覚えておく行を抜き出す。[(種類, 比べるための文, 行)]"""
    out = []
    for i, t in enumerate(talks):
        corrects = _CORRECTION.search(t.user)
        for a in t.asked:
            request = a.request.strip().split("\n", 1)[0].removesuffix("（続き）")
            if len(_core(request)) < SHORT and _core(request) == _core(t.user):
                continue  # 聞き間違いが、そのまま頼まれたもの
            while out and out[-1][0] == "asked" and (corrects or _same(out[-1][1], request)):
                out.pop()  # 言い直したので、最後のものだけでよい
            corrects = None
            out.append(("asked", request, f"- 頼まれた: {_cut(_LOOKUP_END.sub('', request) or request, 50)}（{_outcome(a)}）"))
        if t.asked:
            continue
        if corrects and out and out[-1][0] == "asked":
            out.pop()
            continue
        if len(_core(t.user)) < SHORT or "割り込みにより中断" in t.said:
            continue
        following = talks[i + 1] if i + 1 < len(talks) else None
        if following and following.asked and (len(_core(following.user)) < 15 or "調べて" in following.user):
            continue  # 次の依頼文に、同じ話が入っている
        reply = _cut(_reply(t.said), 25)
        out.append(("talk", t.user, f"- 相手の話: {_cut(t.user, 40)}" + (f"（返事: {reply}）" if reply else "")))
    return out


def _clock(now):
    """「12/27(日) 0:45」のような言い方。曜日が無いと、「日曜の天気」を別の日と取り違える。"""
    n = datetime.fromtimestamp(now)
    return f"{n.month}/{n.day}({'月火水木金土日'[n.weekday()]}) {n.hour}:{n.minute:02}"


def _when(at, now):
    """「昨日の夜」のような言い方。朝5時までは前の日とみなす。"""
    a, n = (datetime.fromtimestamp(x - 5 * 3600).date() for x in (at, now))
    days, hour = (n - a).days, datetime.fromtimestamp(at).hour
    day = ("今日", "昨日", "おととい")[days] if 0 <= days < 3 else f"{days}日前"
    return day + "の" + ("深夜" if hour < 5 else "朝" if hour < 11 else "昼" if hour < 16 else "夕方" if hour < 19 else "夜")


class Memo:
    """終わった会話を覚えておき、次の会話に渡すメモを書く。サーバーを止めると消える。"""

    def __init__(self, hours):
        self.hours, self.past = hours, []

    def add(self, talks):
        if self.hours > 0 and talks:
            self.past.append(talks)

    def write(self, count, room, now=None):
        """room トークンに収まるだけ、新しいものから順に入れる。覚えていることが無ければ、今の日時だけを書く。"""
        now = now or time.time()
        self.past = [t for t in self.past if t[-1].at >= now - self.hours * 3600]
        clock = NOW.format(now=_clock(now))
        if count(clock) > room:
            return ""
        head = f"{clock}\n{HEAD}"
        left, seen, picked = room - count(head), [], []
        for talks in reversed(self.past):
            when = _when(talks[0].at, now)
            for kind, text, line in reversed(extract(talks)):
                if any(kind == k and _same(text, s) for k, s in seen):
                    continue
                left -= count(line + "\n") + (count(when + "\n") if not picked or picked[0][0] != when else 0)
                if left < 0:
                    break
                seen.append((kind, text))
                picked.insert(0, (when, line))
            if left < 0:
                break
        out, last = [], ""
        for when, line in picked:
            out += [when, line] if when != last else [line]
            last = when
        return head + "\n".join(out) if out else clock
