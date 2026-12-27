import unittest
from datetime import datetime

from server.memo import Asked, Memo, Talk, extract

NOW = datetime(2026, 12, 26, 10, 0).timestamp()
HOUR = 3600


def talk(user, said="そうなんですね。", *requests, at=NOW - HOUR, answer="晴れです。", **kw):
    return Talk(at, user, said, [Asked(r, **{"status": "done", "told": True, "answer": answer} | kw) for r in requests])


def lines(*talks):
    return [x[2] for x in extract(list(talks))]


class MemoTest(unittest.TestCase):
    def test_request_instead_of_transcript_and_no_answer(self):
        self.assertEqual(lines(talk("ディディアル5のメモリ大域を調べて。", "調べますね！", "DDR5のメモリ帯域について調べて", answer="毎秒約50GBです。")),
                         ["- 頼まれた: DDR5のメモリ帯域（調べて答えた）"])

    def test_outcomes(self):
        def state(request="明日の天気を調べて", **kw):
            return lines(talk("お願いしたいことがあるんだけど", "", request, **kw))[0].rsplit("（", 1)[1][:-1]
        self.assertEqual(state(), "調べて答えた")
        self.assertEqual(state("明日の10時に会議を登録して", told=False), "済み")
        self.assertEqual(state(told=False), "調べたが、答えはまだ伝えていない")
        self.assertEqual(state(answer="", status=""), "答えは出ていない")
        self.assertEqual(state(answer="", status="cancelled"), "中止した")
        self.assertEqual(state(status="failed"), "うまくいかなかった")
        self.assertEqual(state("明日の10時に会議を登録して", answer="ごめんなさい、登録できませんでした。"), "うまくいかなかった")
        self.assertEqual(state(answer="三社ありました。続けて詳しく調べましょうか？"), "途中まで調べて答えた")

    def test_small_talk_is_left_out(self):
        self.assertEqual(lines(talk("こんにちは。"), talk("はい、ありがとうございます。"), talk("うん、そうだね。"), talk("")), [])
        self.assertEqual(lines(talk("今日ね、仕事で上司に褒められたんだ。", "承知しました。それはすごいですね！何をしたんですか？")),
                         ["- 相手の話: 今日ね、仕事で上司に褒められたんだ。（返事: それはすごいですね！）"])

    def test_only_last_of_restated_requests(self):
        self.assertEqual(lines(talk("甘酢と甘酢の違いは？", "", "甘酢と甘酢の違いって？"),
                               talk("違います、カンジャンケジャンです。", "", "カンジャンケジャンの作り方を調べて")), ["- 頼まれた: カンジャンケジャンの作り方（調べて答えた）"])
        self.assertEqual(lines(talk("年末の宿を探して。", "", "年末のホテルの料金を調べて"), talk("うん、お願い。", "", "年末のホテルの料金を調べて（続き）\n続きを…")),
                         ["- 頼まれた: 年末のホテルの料金（調べて答えた）"])

    def test_newest_first_within_room_and_hours(self):
        m = Memo(24)
        m.add([talk("去年行った北海道の話をしたいな。", at=NOW - 30 * HOUR)])
        m.add([talk("昨日の晩ごはんはカレーだったよ。", at=NOW - 14 * HOUR), talk("明日の夜は忘年会に行ってきます。", at=NOW - 14 * HOUR)])
        m.add([talk("新しい自転車を買おうか迷ってる。", at=NOW - 9 * HOUR)])
        m.add([])
        text = m.write(len, 1000, NOW)
        self.assertEqual([x for x in text.splitlines() if x[0] != "-"][2:], ["昨日の夜", "昨日の深夜"])
        self.assertTrue(text.startswith("今は12/26(土) 10:00。\n"))
        self.assertNotIn("北海道", text)
        short = m.write(len, len(text) - 1, NOW)  # 長い会話でも、新しい行は残る
        self.assertNotIn("カレー", short)
        self.assertIn("忘年会", short)
        self.assertIn("自転車", short)
        self.assertEqual(m.write(len, 10, NOW), "")
        self.assertEqual(m.write(len, 1000, NOW + 48 * HOUR), "今は12/28(月) 10:00。")  # 覚えていることが無くても、日時は伝える

    def test_same_request_in_older_conversation(self):
        m = Memo(24)
        m.add([talk("天気は？", "", "明日の東京の天気を調べて", at=NOW - 5 * HOUR)])
        m.add([talk("天気は？", "", "明日の東京の天気を教えて")])
        self.assertEqual(m.write(len, 1000, NOW).count("東京の天気"), 1)

    def test_off(self):
        m = Memo(0)
        m.add([talk("明日の夜は忘年会に行ってきます。")])
        self.assertEqual(m.past, [])
        self.assertEqual(m.write(len, 1000, datetime(2026, 12, 27, 0, 5).timestamp()), "今は12/27(日) 0:05。")
