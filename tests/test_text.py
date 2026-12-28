import os
import shutil
import tempfile
import unittest
from pathlib import Path

from server.config import load, load_prompts
from server.rescue import accepts, needs_rescue, offers_more
from server.speech import Tts, cut_off, slower_for_short, tidy_wav
from server.text import ending, ClauseSplitter, CloserFilter, ReplyParser, for_speech, strip_opener

ACK = "承知しました！"
LONG = "承知しました！では、資料の準備について何かお手伝いできることはありますか？"
RESCUE = [
    (ACK, "えっと、場所は図書館なんだけど、じゃ場所を図書館って書いといてもらえますか？"),
    ("承知しました、予約を15時からに変更しますね。", "えっと ね、8 日 に 予約 があっ たと 思 うん だ けど、15 時 から に 変更 したく て。"),
    ("ちょっと調べてみますね！", "なるほど、駅 の 案内 所 って どこ に ある の？"),
    ("もう一度確認してみますね。", "一応もう一回調べてみて。"),
    ("確認しますね。", "えっとね、図 書 館 の 開 館 時 間 につ いて 確認 して もらって いい。"),
    ("申し訳ありません、その情報は分かりません。", "この展覧会の入場料は？"),
    (ACK, "来週の読書会の予定を登録して"), (ACK, "明日の朝8時に天気を教えてって登録しておいて"),
    (ACK, "買い物リストに牛乳を入れて。"), (ACK, "その話はもう大丈夫です。それより明日の天気を教えて"),
    ("少し調べてみますね。", "ちょっと待って、やっぱり明日の天気を教えて"), (LONG, "明日の予定、メモしといて"),
]
NO_RESCUE = [
    (LONG, "その 話 はもう 大丈夫です。"), (LONG, "ごめん、ちょっと待って。その話はもう大丈夫です。"), (ACK, "ちょっと待ってください"),
    (ACK, "教えてくれてありがとう、もう大丈夫です"), ("かしこまりました。", "もう調べなくていいよ"), (ACK, "ううん、特にないかな"),
    (ACK, "してもらってありがとうございます"), ("こんにちは！", "こんにちは"), ("お疲れ様です。無理しないでくださいね。", "最近眠いんですよね"),
    (ACK, "もういいです"),
]


def parse(pieces):
    p, out = ReplyParser(), ""
    for x in pieces:
        out += p.feed(x)
    return out + p.feed("", True), p


class Text(unittest.TestCase):
    def test_reply_ends_at_its_own_quote(self):
        out, p = parse(list("「夏の庭」を読みました。いい本ですよ」あとは無視"))
        self.assertEqual(out, "「夏の庭」を読みました。いい本ですよ")
        self.assertTrue(p.done)

    def test_tool_call_split_across_tokens(self):
        text = '調べてみますね！<tool_call>{"name": "ask_hermes", "arguments": {"request": "「夏の庭」の作者は？"}}</tool_call>」'
        for size in (1, 3, 7, 200):
            out, p = parse([text[i:i + size] for i in range(0, len(text), size)])
            self.assertEqual(out, "調べてみますね！")
            self.assertEqual(p.calls, [{"name": "ask_hermes", "request": "「夏の庭」の作者は？"}])

    def test_broken_tool_call(self):
        _, p = parse(['はい！<tool_call>{"name": "ask_hermes", "arguments": {"request": "明日の天気'])
        self.assertEqual(p.calls, [{"name": "ask_hermes", "request": "明日の天気"}])

    def test_control_tokens(self):
        self.assertEqual(parse(["<|channel>", "考え中", "<channel|>", "こんにちは", "<turn|>", "続き"])[0], "こんにちは")
        self.assertEqual(parse(["3 <", " 5 です"])[0], "3 < 5 です")

    def test_clauses(self):
        s = ClauseSplitter()
        out = [c for ch in "はい。今日は晴れていて、とても気持ちがいいですね！？散歩に行きませんか" for c in s.feed(ch)] + s.feed("", True)
        self.assertEqual(out, ["はい。", "今日は晴れていて、とても気持ちがいいですね！", "散歩に行きませんか"])

    def test_first_clause_is_short(self):
        self.assertEqual(ClauseSplitter().feed("そうですねえ、それなら"), ["そうですねえ、"])

    def test_for_speech(self):
        self.assertEqual(for_speech("- **結論**: [公式](https://x.y/z) を見て👍 https://a.b/c"), "結論: 公式 を見て")
        self.assertEqual(for_speech("[C]"), "")
        self.assertEqual(for_speech("わはは、それは面白いですね"), "あはは、それは面白いですね")
        self.assertEqual(for_speech("はははは、すごいですね"), "あはは、すごいですね")
        self.assertEqual(for_speech("あははは、いいですね"), "あはは、いいですね")
        self.assertEqual(strip_opener("へえ、いいですね", ["うん"]), "いいですね")
        self.assertEqual(strip_opener("へえ、いいですね", []), "へえ、いいですね")

    def test_rescue(self):
        for planned, heard in RESCUE:
            self.assertTrue(needs_rescue(planned, heard), (planned, heard))
        for planned, heard in NO_RESCUE:
            self.assertFalse(needs_rescue(planned, heard), (planned, heard))

    def test_offer_and_acceptance(self):
        for text in ("続けて詳しく調べましょうか？", "まだ分かっていません。続けて、詳しく調べましょうか?", "続きも調べますか？", "続けて調べておきましょうか？"):
            self.assertTrue(offers_more(text), text)
        for text in ("調べました。明日は晴れです。", "続けて予定を登録しましょうか？"):
            self.assertFalse(offers_more(text), text)
        for text in ("うん。", "はい、お願いします。", "お願い", "じゃあ お願い しよう かな", "うん、続けて調べて。", "続けて", "もっと詳しく調べて", "ぜひ！", "そうして", "いいね、よろしく", "時間をかけて調べてもらえますか"):
            self.assertTrue(accepts(text), text)
        for text in ("", "いいえ", "ううん、大丈夫", "いや、いいです。", "もういいよ", "はい、もう大丈夫です", "明日の天気を調べて", "じゃあ明日の天気をお願い", "うん、分かったありがとう", "調べなくていい"):
            self.assertFalse(accepts(text), text)

    def test_ending(self):
        for want, texts in {
            2: ("カメラは搭載してるの？", "バッテリーは搭載してる？", "明日の天気を教えて。", "それってどういう意味なの。", "調べてください。", "いいお店ないかな。"),
            1: ("今日はカレーを作りました。", "散歩するのが楽しみなんです。", "雨が降ってきたね。", "もう疲れた。"),
            0: ("えっとね。", "日本の昔話の桃太郎を。", "それで、", "今日は寒いから。", "カレーを作ったんだけど。", "じゃあまた", "", "散歩に行って。", "M5Stackってさ。"),
        }.items():
            for text in texts:
                self.assertEqual(ending(text), want, text)

    def test_closers(self):
        for size in (1, 3, 99):
            for text, want in {
                "そうですね、急に冷え込んできましたね。何かお困りのことはありますか？": "そうですね、急に冷え込んできましたね。",
                "どういたしまして！また何か気になることや、お手伝いできることがあれば、いつでも声をかけてくださいね。": "どういたしまして！",
                "また明日も雨だそうです。傘を忘れずに。": "また明日も雨だそうです。傘を忘れずに。",
                "いいですね。何かいいことがあったんですか？": "いいですね。何かいいことがあったんですか？",
                "週末の過ごし方ですね。何か興味のあることはありますか？": "週末の過ごし方ですね。何か興味のあることはありますか？",
                "晴れです。また夜には冷えます": "晴れです。また夜には冷えます",
                "何かお困りのことはありますか？": "何かお困りのことはありますか？",
            }.items():
                f = CloserFilter(True)
                out = "".join(f.feed(text[i:i + size]) for i in range(0, len(text), size)) + f.feed("", True)
                self.assertEqual((out, f.dropped), (want, out != text), size)
        f = CloserFilter(False)
        self.assertEqual(f.feed("こんにちは！何かお困りのことはありますか？"), "こんにちは！何かお困りのことはありますか？")

    def test_dodged_questions(self):
        for planned, heard in (
            ("DDR5のメモリ帯域についてですね。なるほど、どれくらい速いのか気になりますよね。", "デディル4と比べてどれくらい早いの？"),
            ("直接比較するのは用途や構成が大きく違うので難しいのですが、GDDR7の方が非常に高い性能を持っています。", "それは何倍ぐらい早い？"),
            ("V-DDR7についてですね。それも非常に高速な規格として注目されています。", "グラボに使われるやつはさらに速いの。"),
        ):
            self.assertTrue(needs_rescue(planned, heard), heard)
        for planned, heard in (
            ("GDDR7はGDDR6の1.5倍速く、帯域は最大で約2倍です。非常に高速ですね。", "早いの結局。"),
            ("何か興味のあることによって変わりますね。", "週末は何をしたらいいと思いますか？"),
            ("非常に楽しみですね。", "来週は旅行に行くんだ。"),
        ):
            self.assertFalse(needs_rescue(planned, heard), heard)

    def test_polite_ack_is_rescued(self):
        self.assertTrue(needs_rescue("承知いたしました。日曜日の天気ですね。", "日曜日の天気を教えてもらっていい。"))
        self.assertFalse(needs_rescue("承知いたしました。", "もう大丈夫です。"))

    def test_slower_for_short(self):
        e = '{"error":{"message":"the predicted length of %s s, times the duration scale and over the speed, is %s s, outside the 0.5 to 60 s that'
        self.assertEqual(slower_for_short(e % ("0.606323", "0.44"), 1.3), 1.102)
        self.assertEqual(slower_for_short(e % ("0.2", "0.15"), 1.3), 0.5)
        self.assertIsNone(slower_for_short(e % ("80.1", "61.6"), 1.3))
        self.assertIsNone(slower_for_short("other", 1.3))

    def test_cut_off(self):
        import numpy as np
        voice = (0.3 * np.sin(np.arange(24000) / 20)).astype(np.float32)
        self.assertTrue(cut_off(voice))
        self.assertFalse(cut_off(np.concatenate([voice, np.zeros(2400, np.float32)])))
        self.assertFalse(cut_off(np.zeros(2400, np.float32)))

    def test_cut_voice_is_remade(self):
        import asyncio
        import numpy as np
        from types import SimpleNamespace
        from unittest import mock
        voice = (0.3 * np.sin(np.arange(24000) / 20)).astype(np.float32)
        ended, faded = np.concatenate([voice, np.zeros(2400, np.float32)]), np.concatenate([voice, voice[:1200] * 0.4])
        speeds = []

        class Http:
            def post(self, url, json):
                speeds.append(round(json["speed"], 3))
                reply = mock.AsyncMock(status=200)
                reply.__aenter__.return_value = reply
                return reply
        tts = Tts(SimpleNamespace(url="", voice="v", seed=0, speed=1.0, style=""))
        tts._http = Http()
        for takes, best in (([voice, ended], ended), ([voice, voice, ended], ended), ([voice, faded, voice], faded)):
            speeds.clear()
            with mock.patch("server.speech.decode_wav", side_effect=takes), mock.patch("server.speech.tidy_wav", side_effect=lambda x: x):
                self.assertIs(asyncio.run(tts.say("やあ。")), best)
            self.assertEqual(speeds, [1.0, 0.87, 0.757][:len(takes)])

    def test_tidy_wav_drops_trailing_click(self):
        import numpy as np
        t = np.arange(24000) / 24000
        voice = (0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
        x = np.concatenate([np.zeros(6000, np.float32), voice, np.zeros(6000, np.float32), voice[:1200] * 0.2, np.zeros(2400, np.float32)])
        self.assertAlmostEqual(len(tidy_wav(x)) / 24000, 1.06, delta=0.03)

    def test_persona_from_config_file(self):
        self.assertIn("あなたはHermes Irodori Talk、", load_prompts(load(env={}).persona)["persona"])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.toml")
            with open(path, "w", encoding="utf-8") as f:
                f.write('[persona]\nname = "あおい"\nprompt = """\nあなたは{name}です。\n"""\n')
            prompts = load_prompts(load(path, env={}).persona)
        self.assertEqual(prompts["persona"], "あなたはあおいです。")
        self.assertIn("ask_hermes", prompts["delegate"])

    def test_delegate_rule_survives_default_custom_and_legacy_personas(self):
        rule = "質問や依頼は自分で説明せず、決まった形式で ask_hermes に渡してください。"
        for persona in ("", "あなたは{name}です。", f"あなたは{{name}}です。{rule}",
                        f"あなたは{{name}}です。\n{rule}\n"):
            with self.subTest(persona=persona):
                prompts = load_prompts(load(env={"IRODORI_TALK_PERSONA_PROMPT": persona}).persona)
                if persona:
                    self.assertEqual(prompts["persona"], "あなたはHermes Irodori Talkです。")
                # Brain appends delegate only when the tool is available.
                self.assertNotIn(rule, prompts["persona"])
                self.assertEqual(prompts["delegate"].count(rule), 1)

    def test_delegate_rule_does_not_depend_on_the_bundled_template(self):
        cfg = load(env={})
        with tempfile.TemporaryDirectory() as d:
            cfg.persona.prompts = str(shutil.copytree(cfg.persona.prompts, Path(d) / "prompts"))
            (Path(cfg.persona.prompts) / "delegate.txt").write_text("個別のツール指示", encoding="utf-8")
            self.assertEqual(load_prompts(cfg.persona)["delegate"],
                             "質問や依頼は自分で説明せず、決まった形式で ask_hermes に渡してください。\n\n個別のツール指示")

    def test_config_env(self):
        cfg = load(env={"IRODORI_TALK_SERVER_PORT": "9000", "IRODORI_TALK_ASR_RESCUE": "0", "IRODORI_TALK_TTS_SPEED": "1.1"})
        self.assertEqual((cfg.server.port, cfg.asr.rescue, cfg.tts.speed), (9000, False, 1.1))
        self.assertTrue(os.path.isabs(cfg.server.frontend))
