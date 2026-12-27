import json
import unittest
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestServer

from server.cards import MAX_CHARS, CardSplitter, tidy
from server.hermes import EMPTY, ONLY_CARD, Hermes, HermesError

TABLE = "| 手段 | 時間 |\n|---|---|\n| 新幹線 | 2時間半 |\n| 飛行機 | 3時間 |"


def split(text, size):
    s = CardSplitter()
    said = "".join(s.feed(text[i:i + size]) for i in range(0, len(text), size))
    return said + s.feed("", True), s.card()


class SplitTest(unittest.TestCase):
    def test_any_chunk_size(self):
        for mark in ("\n\n<<<card>>>\n\n", "<<<card>>>\n", "\n<<< Card >>>\n", "\n"):  # 最後は区切りの書き忘れ
            for size in (1, 2, 3, 7, 1000):
                said, card = split("新幹線が速いです。2 < 3です。" + mark + TABLE, size)
                self.assertEqual((said.strip(), card), ("新幹線が速いです。2 < 3です。", TABLE), (mark, size))

    def test_without_card(self):
        for text in ("晴れです。\n傘は要りません。", "C# と #タグ の話です。\n#1の製品です。", "a|b です。", "末尾が <"):
            for size in (1, 4, 1000):
                self.assertEqual(split(text, size), (text, ""))

    def test_text_is_not_held_back(self):
        s = CardSplitter()
        self.assertEqual(s.feed("明日は晴れです。"), "明日は晴れです。")
        self.assertEqual(s.feed("\n\n"), "\n\n")
        self.assertEqual((s.feed("<<<ca"), s.spoken), ("", False))
        self.assertEqual((s.feed("rd>>>\n- 傘"), s.spoken), ("", True))
        self.assertEqual((s.feed("\n- 上着"), s.card()), ("", "- 傘\n- 上着"))

    def test_closing_tag(self):
        for tag in ("</card>", "<<</card>>>", "<<<card>>>", "<<<end card>>>", "</Card>\n</card>"):
            for size in (1, 3, 1000):
                for body in (f"{TABLE}\n{tag}", f"{TABLE}\n\n{tag}\n", f"```markdown\n{TABLE}\n```\n{tag}", f"```markdown\n{TABLE}\n{tag}\n```"):
                    self.assertEqual(split(f"速いです。\n<<<card>>>\n{body}", size), ("速いです。\n", TABLE), (tag, body))
                self.assertEqual(split(f"速いです。\n<<<card>>>\n☔ 雨 **30%**{tag}", size)[1], "☔ 雨 **30%**")
                self.assertEqual(split(f"1たす1は2です。\n{tag}", size), ("1たす1は2です。\n", ""))  # カードなしでも読み上げない
        for text in ("- 💳 Suica card", "- SD card", "使い方\n```html\n<card>\n</card>\n```", "| 種類 | 値 |\n|---|---|\n| ID card | あり |"):
            self.assertEqual(split(f"はい。\n<<<card>>>\n{text}", 3)[1], text)

    def test_mark_after_heading(self):
        self.assertEqual(split("はい。\n# 天気\n<<<card>>>\n- 晴れ", 3), ("はい。\n", "# 天気\n\n- 晴れ"))


class TidyTest(unittest.TestCase):
    def test_good_card_is_unchanged(self):
        for text in (TABLE, f"### 比較\n\n{TABLE}\n\n- 目安です\n- [時刻表](https://example.com/)", "```\n# 準備\nls | wc\n```", "例\n```\n| a | b |\n| 1 | 2 |\n```",
                     "a | b\n---|---\n1 | 2", "| a | b | c |\n|---|---|---|\n| 1 |  | 2 |\n| 未定 | --- | x |"):
            self.assertEqual(tidy(text), text)

    def test_heading_joined_to_table(self):  # 計測で実際に届いた崩れ方
        self.assertEqual(tidy("# 主な製品| シリーズ | 特徴 |\n|---|---|\n| Core | 画面付き |"), "# 主な製品\n\n| シリーズ | 特徴 |\n|---|---|\n| Core | 画面付き |")

    def test_table_on_one_line(self):
        self.assertEqual(tidy("| 手段 | 時間 | |---|---| | 新幹線 | 2時間半 | | 飛行機 | 3時間 |"), TABLE)
        self.assertEqual(tidy("| 手段 | 時間 |\n|---|---|\n| 新幹線 | 2時間半 || 飛行機 | 3時間 |"), TABLE)

    def test_joined_items(self):
        self.assertEqual(tidy("- 早めのチェックインが必要- 新幹線は遅延が少ない"), "- 早めのチェックインが必要\n- 新幹線は遅延が少ない")  # これも実際に届いた
        self.assertEqual(tidy("## 作り方1. 切る\n1. 切る2. 炒める3. 煮る"), "## 作り方1. 切る\n1. 切る\n2. 炒める\n3. 煮る")
        self.assertEqual(tidy("終わりです。## 次の話"), "終わりです。\n## 次の話")
        self.assertEqual(tidy("東京→大阪 速さ比べ# 🚄 ほぼ互角"), "東京→大阪 速さ比べ\n# 🚄 ほぼ互角")
        for text in ("- 10 - 5 は 5", "- USB-C - 充電用", "- 東京 - 大阪", "1. 全長は約2.5 m", "- 第1-2章", "- 重さ2. 5kg"):
            self.assertEqual(tidy(text), text)

    def test_joined_emoji_lines(self):  # これも実際に届いた
        self.assertEqual(tidy("# 💱 161円台後半🕘 12月26日時点\n📉 やや円高⚠️ 手数料は別"), "# 💱 161円台後半\n🕘 12月26日時点\n📉 やや円高\n⚠️ 手数料は別")
        self.assertEqual(tidy("# ☁️ 曇り、一時 ❄️雪🌡️ 最高 **-5℃**"), "# ☁️ 曇り、一時 ❄️雪\n🌡️ 最高 **-5℃**")
        self.assertEqual(tidy("🌡️ 最高 **7℃**☔ 雨 **30%**"), "🌡️ 最高 **7℃**\n☔ 雨 **30%**")
        for text in ("# ☀️ 晴れ\n💨 風速 **7m/s** ☔ 雨 **30%**", "🚆 東京➡️ 大阪", "⭐ 評価★★☆ 3", "🌤️ 晴れ（☔ 30%）", "☀️🌧️ 晴れのち雨", "👨‍👩‍👧 家族 👍🏽 良い", "🍎 **果物🍊 など**",
                     "```\n🍎 りんご🍊 みかん\n```", "- 晴れ☀️ のち雨"):
            self.assertEqual(tidy(text), text)

    def test_leaked_tags(self):
        self.assertEqual(tidy("# ☀️ 晴れ\n🧥 防寒を\n</｜DSML｜ parameter>\n</｜DSML｜ calls>"), "# ☀️ 晴れ\n🧥 防寒を")

    def test_missing_rule(self):
        self.assertEqual(tidy("| 手段 | 時間 |\n| 新幹線 | 2時間半 |"), "| 手段 | 時間 |\n| --- | --- |\n| 新幹線 | 2時間半 |")

    def test_fence_and_length(self):
        for lang in ("markdown", "md", ""):
            self.assertEqual(tidy(f"```{lang}\n{TABLE}\n```"), TABLE)
        self.assertLess(len(tidy("- あいうえお\n" * 5000)), MAX_CHARS + 10)


class HermesTest(unittest.IsolatedAsyncioTestCase):
    async def ask(self, *events, card=True, photo=None):
        async def handler(request):
            self.body = await request.json()
            return web.Response(text="".join(json.dumps(e) + "\n" for e in events))
        app = web.Application()
        app.router.add_post("/ask_hermes_stream", handler)
        async with TestServer(app) as server:
            hermes = Hermes(SimpleNamespace(mode="bridge", url=str(server.make_url("")).rstrip("/"), token_file="", timeout=5, card=card))
            return [e async for e in hermes.ask("x", photo=photo)]

    @staticmethod
    def delta(text):
        return {"type": "delta", "text": text}

    async def test_card(self):
        got = await self.ask(self.delta("晴れです。\n"), self.delta("<<<card>>>\n- "), self.delta("晴れ"), {"type": "end"}, {"type": "result", "answer": "晴れです。\n<<<card>>>\n晴れ"})
        self.assertEqual(got, [("delta", "晴れです。\n"), ("spoken", ""), ("card", "- 晴れ"), ("result", "晴れです。")])
        self.assertTrue(self.body["card"])

    async def test_photo_is_sent_as_base64(self):
        await self.ask({"type": "result", "answer": "はい"})
        self.assertNotIn("photo", self.body)
        await self.ask({"type": "result", "answer": "はい"}, photo=b"jpeg")
        self.assertEqual(self.body["photo"], "anBlZw==")

    async def test_no_card(self):
        self.assertEqual(await self.ask(self.delta("晴れ"), self.delta("です。#"), {"type": "end"}, {"type": "result", "answer": "晴れです。#"}, card=False),
                         [("delta", "晴れ"), ("delta", "です。#"), ("result", "晴れです。#")])
        self.assertEqual(await self.ask(self.delta("# 天気\n晴れ"), {"type": "end"}, {"type": "result", "answer": "天気\n晴れ"}, card=False),
                         [("delta", "# 天気\n晴れ"), ("result", "天気\n晴れ")])
        self.assertFalse(self.body["card"])

    async def test_card_only(self):
        got = await self.ask(self.delta("<<<card>>>\n- 晴れ"), {"type": "end"}, {"type": "result", "answer": "<<<card>>>\n晴れ"})
        self.assertEqual(got, [("delta", ONLY_CARD), ("spoken", ""), ("card", "- 晴れ"), ("result", ONLY_CARD)])

    async def test_failed_midway(self):
        got = await self.ask(self.delta("晴れです。\n<<<card>>>\n| a |"), {"type": "result", "answer": "失敗しました。"})
        self.assertNotIn("card", [k for k, _ in got])

    async def test_empty(self):
        with self.assertRaisesRegex(HermesError, EMPTY):
            await self.ask({"type": "result", "answer": ""})
