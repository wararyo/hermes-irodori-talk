"""Hermesの回答を、読み上げる文と画面に出すカード (Markdown) に分ける。書き方の指示は app/bridge.py にある。"""
import re

MAX_CHARS = 8000

_MARK = re.compile(r"<<<[ \t]*card[ \t]*>>>", re.I)
# 区切りのつもりで書かれたもの。指示していない閉じタグ (</card> など) を付けるモデルがある
_NAME = r"[ \t]*(?:/|end)?[ \t]*card[ \t]*/?"
_CLOSE = re.compile(rf"(?:\s*<{{1,3}}{_NAME}>{{1,3}})+\s*\Z", re.I)
# カードの始まり。書き忘れたときのために、行頭の表・見出し・コードの囲みからもカードとみなす
_START = re.compile(rf"<<<{_NAME}>>>|(?<!<)<{_NAME}>" + r"|^[ \t]*(?=\||```|#{1,6}[ \t])", re.I | re.M)
# 区切りの書きかけかもしれない末尾。続きが届くまで読み上げに回さない
_PARTIAL = re.compile(r"(?:<{1,3}[ \t]*(?:/|e(?:nd?)?)?[ \t]*[card]{0,4}[ \t]*/?>{0,2}|^[ \t]*(?:`{1,2}|#{1,6})?)\Z", re.I | re.M)


class CardSplitter:
    """届いた断片から、読み上げる文だけを返す。区切りより後ろはカードとして溜める。"""

    def __init__(self, enabled=True):
        self.enabled, self.text, self.sent, self.start = enabled, "", 0, None

    @property
    def spoken(self):
        """読み上げる文が終わった (残りはカードだけ)。"""
        return self.start is not None

    def feed(self, piece, final=False):
        if not self.enabled:
            return piece
        self.text += piece
        if self.spoken:
            return ""
        at = self.text.rfind("\n", 0, self.sent) + 1  # 行頭かどうかを見分けるため、行の初めから探す
        if m := next((m for m in _START.finditer(self.text, at) if m.start() >= self.sent), None):
            self.start, end = m.end(), m.start()
        else:
            held = None if final else _PARTIAL.search(self.text, at)
            end = max(self.sent, held.start()) if held else len(self.text)
        out, self.sent = self.text[self.sent:end], end
        return out

    def card(self):
        return tidy(_MARK.sub("", self.text[self.start:])) if self.spoken else ""


_RULE = re.compile(r"\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)*\|?")
_INNER_RULE = re.compile(r"\|(?:[ \t]*:?-{3,}:?[ \t]*\|){2,}")


# 絵文字 (肌の色や結合でつながったものは1つとみなす)。★や✓や➡は文中でも使うので含めない
_PICT = "[\u231a\u231b\u23e9-\u23fa\u2600-\u2604\u2607-\u2712\u2719-\u27a0\u27a2-\u27bf\u2b1b\u2b1c\u2b55\U0001f1e6-\U0001f1ff\U0001f300-\U0001faff]"
_EMOJI = re.compile(f"{_PICT}[\ufe0f\U0001f3fb-\U0001f3ff]*(?:\u200d{_PICT}[\ufe0f\U0001f3fb-\U0001f3ff]*|[\U0001f1e6-\U0001f1ff])*")
_EMOJI_LINE = re.compile(rf"^[ \t]*(?:#{{1,6}} |[-*+] )?{_PICT}", re.M)
_LEAK = re.compile(r"^[ \t]*</?｜[^\n]*(?:\n|\Z)", re.M)  # モデルのツール呼び出し用の印が漏れたもの


def _cells(row):
    row = re.sub(r"(?<!\\)\|$", "", row.strip().removeprefix("|"))
    return [c.strip() for c in re.split(r"(?<!\\)\|", row)]


def _row(cells):
    return f"| {' | '.join(cells)} |"


def _is_rule(line):
    return "|" in line and bool(_RULE.fullmatch(line.strip()))


def _split_rule(line):
    """見出し行・区切り行・中身が1行につながった表を、3つに分ける。"""
    m = _INNER_RULE.search(line)
    if not m or _is_rule(line):
        return [line]
    return [p for p in (line[:m.start()].rstrip(), m.group(), line[m.end():].strip()) if p]


def _split_items(line):
    """改行が抜けて前の文につながった、箇条書き・見出し・番号を分ける。日本語の直後にあるものだけを対象にする。"""
    if "|" in line:
        return [line]
    line = re.sub(r"(?<=[^\x00-\x7f])(?=(?:[-*+]|#{1,6}) \S)", "\n", line)
    if m := re.match(r"[ \t]*(\d+)\. ", line):
        n, at = int(m.group(1)), m.end()
        while m := re.compile(rf"(?<=[^\x00-\x7f])(?={n + 1}\. )").search(line, at):
            line, n, at = f"{line[:m.start()]}\n{line[m.start():]}", n + 1, m.start() + 1
    return line.split("\n")


def _split_emoji(line):
    """改行が抜けて前の文につながった、絵文字で始まる行を分ける。絵文字の後ろに空白があり、前には無い所が目印。"""
    out, at = [], 0
    for m in _EMOJI.finditer(line):
        if m.start() > at and line[m.end():m.end() + 1] == " " and not re.search(r"[\s（(「\[/／・、\ufe0f]\Z", line[:m.start()]) \
                and not _EMOJI.fullmatch(line[m.start() - 1]) and line[at:m.start()].count("**") % 2 == 0:
            out.append(line[at:m.start()])
            at = m.start()
    return out + [line[at:]]


def _split_rows(line, n):
    """改行が抜けてつながった行を、n列ずつに分ける。"""
    cells = _cells(line)
    if len(cells) > n and (len(cells) + 1) % (n + 1) == 0 and not any(cells[n::n + 1]):
        return [_row(cells[i:i + n]) for i in range(0, len(cells), n + 1)]
    return [line]


def tidy(text):
    """モデルが書き損ねやすい所 (表や項目の前の改行、区切り行) を直す。"""
    text = _CLOSE.sub("", _LEAK.sub("", text.replace("\r\n", "\n"))).strip()
    if m := re.fullmatch(r"```(?:(?:markdown|md)[ \t]*\n|[ \t]*\n(?=[ \t]*\|))(.*?)\n?```", text, re.S | re.I):  # 全体がコードの囲みに入っている
        text = _CLOSE.sub("", m.group(1)).strip()
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0] + "\n\n…"
    lines, fenced, emoji = [], False, bool(_EMOJI_LINE.search(text))  # emoji: 絵文字で行を始めるカード
    for line in text.split("\n"):
        fence = line.lstrip().startswith("```")
        parts = [line] if fence or fenced else [p for part in _split_rule(line) for p in _split_items(part)]
        lines += [p for part in parts for p in _split_emoji(part)] if emoji and not (fence or fenced or "|" in line) else parts
        fenced ^= fence
    out, cols, fenced = [], 0, False  # cols: いま読んでいる表の列数
    for i, line in enumerate(lines):
        row = line.lstrip().startswith("|")
        after = lines[i + 1] if i + 1 < len(lines) else ""
        if line.lstrip().startswith("```"):
            fenced, cols = not fenced, 0
        elif fenced:
            pass
        elif cols and "|" in line:
            out += _split_rows(line, cols)
            continue
        elif _is_rule(after) and "|" in line:
            cols, at = len(_cells(after)), line.index("|")
            if not row and len(_cells(line[at:])) == cols:  # 見出しなどの後の改行が抜けている
                out += [line[:at].rstrip(), ""]
                line = line[at:]
        elif row and not _is_rule(line) and after.lstrip().startswith("|") and len(_cells(line)) == len(_cells(after)) > 1:
            cols = len(_cells(line))  # 区切り行が抜けている
            out += [line, _row(["---"] * cols)]
            continue
        else:
            cols = 0
        out.append(line)
    return "\n".join(out).strip()
