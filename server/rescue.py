"""委譲の出し損ねの判定。「調べてみますね」と言ったのにツールを呼ばなかった返答を見つける。"""
import re

# 実行を約束している発話。ツール未発火なら出し損ねとみなす。
_PROMISE_RE = re.compile(
    r"調べてみます|確認します|確認してみます|調べます|ツール|登録しておきます|更新しておきます|覚えておきます|保存しておきます"
    r"|メモしておきます|リマインドしておきます|設定しておきます|やっておきます|対応しておきます|ご連絡します|手続きをします"
    r"|変更します|登録します|更新します"
)
# 単なる了解。「もう大丈夫です」への返事にも使われるため、ユーザー側の依頼表現があるときだけ約束とみなす。
_ACK_RE = re.compile(r"承知(?:いた)?しました|かしこまりました")
_HEDGE_RE = re.compile(
    r"確認できませんでした|確認できない|分かりません|わかりません|お答えできません|存じません|公開されていません"
)
_REQUEST_RE = re.compile(
    r"調べて|教えて|登録して|変更して|更新して|覚えておいて|してもらっていい|お願いします|頼む|リマインドして|入れておいて|直して|移して"
)
# 了解だけの返事に対して使う、より広い依頼表現 (「〜ておいて」「〜てください」「〜したくて」「〜入れて。」等)。
_REQUEST_WIDE_RE = re.compile(
    _REQUEST_RE.pattern
    + r"|[てで](?:おいて|ください|下さい|ほしい|欲しい|もらえ|もらって(?!ありが)|くれ(?!て|た))|[とど]いて"
    r"|お願い|頼み|頼んだ|したく?(?:て|い)|[てで][。、！？!?]*$"
)
# 依頼の打ち切り・待ってほしいという発話。
_DISMISS_RE = re.compile(
    r"もう(?:大丈夫|だいじょうぶ|いい(?!の)|結構|十分|充分)|(?:話|件|それ|これ)は(?:もう)?(?:大丈夫|いいです|いいや|結構)"
    r"|(?:しなくて|なくても?)(?:大丈夫|いい)|やめて(?:おいて|ください)?|ストップ"
    r"|(?:ちょっと|少し)?待って(?:ください|もらえますか|もらっていい(?:ですか)?|て)?"
)


# 具体的な答えのある質問
_FACT_RE = re.compile(
    r"どれ(?:くらい|ぐらい|だけ)|何(?:倍|円|時|日|月|年|人|個|回|歳|度|分|秒|メートル|キロ|センチ|パーセント|ギガ)(?!も|か)|いくら|いつ(?!も|か)|どっち|どちら|違い|違うの"
    r"|(?:より|さらに|もっと|結局).*(?:速|早|遅|高|安|大き|小さ|重|軽|強|新し)|(?:速|早|高|安|大き|重|強).*(?:の)?結局"
)
# 答えの代わりに出てくる、ぼかした言い方
_VAGUE_RE = re.compile(
    r"によって|による|によります|気になり(?:ます|ますよ|ますね)|に?ついて(?:です|知りたい)|比較ですね|難しい|注目され|期待され|可能性|かと思います|大幅に|非常に|より高い|変わってき"
)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.\-])[0-9][0-9.,]*|[一二三四五六七八九十百千万億]+(?:倍|円|時|日|月|年|人|個|回|歳|度|分|秒|割|パーセント)")


# Hermesが調べ切れなかったときの申し出 (app/bridge.py の OFFER_TEXT)
_OFFER_RE = re.compile(r"続[けき][^。？?]{0,12}調べ(?:てみ|ておき)?ま(?:しょうか|すか)")
# 申し出を受ける短い返事。別の依頼と取り違えないよう、全体がこの形のときだけ認める
_ACCEPT_RE = re.compile(
    r"(?=.)(?:(?:うん|はい|ええ|そう(?:だね|ですね|して)?|じゃあ?|それじゃあ?|それなら|では|ぜひ|もちろん|いいね|いいですね|オッケー|ok|おお|ああ|あ)[、。,.！!]*)*"
    r"(?:(?:続[けき](?:て|を|も)?|もっと|さらに|もう少し|詳しく|じっくり|しっかり|ちゃんと|時間をかけて|そのまま|それも?|で|[、。])*"
    r"(?:調べ|お願い|頼|やって|よろしく|続け).{0,14})?", re.I)


def offers_more(answer: str) -> bool:
    """調べ切れず、続きを調べるかを聞いている回答か。"""
    return bool(_OFFER_RE.search(re.sub(r"\s+", "", answer)))


def accepts(transcript: str) -> bool:
    """続きを調べるかを聞かれて、頼んでいる返事か。"""
    text = re.sub(r"\s+", "", transcript)
    return not re.search(r"いい(?:です|や|よ)?[。！!]?\Z|いら|不要|大丈夫|結構|なくて|ないで|やめ|あとで|後で", text) and bool(_ACCEPT_RE.fullmatch(text))


def dodged(planned: str, transcript: str) -> bool:
    """具体的なことを聞かれたのに、数字を出さずにぼかした返答か。"""
    text = re.sub(r"\s+", "", transcript)
    return bool(_FACT_RE.search(text) and _VAGUE_RE.search(planned) and not _NUMBER_RE.search(planned))


def needs_rescue(planned: str, transcript: str) -> bool:
    """ツール未発火の返答 planned が、transcript の依頼の出し損ねかどうかを判定する。"""
    text = re.sub(r"\s+", "", transcript)  # SenseVoice は日本語にも空白を挟むことがある
    dismissals = list(_DISMISS_RE.finditer(text))
    if dismissals:
        # 打ち切った後に改めて依頼している場合だけ、その部分を対象にする。
        text = text[dismissals[-1].end():]
        if not _REQUEST_WIDE_RE.search(text):
            return False
    if _HEDGE_RE.search(planned) or dodged(planned, text):
        return True
    if _PROMISE_RE.search(planned):
        return len(planned) <= 48 or bool(_REQUEST_RE.search(text))
    return bool(_ACK_RE.search(planned) and _REQUEST_WIDE_RE.search(text))
