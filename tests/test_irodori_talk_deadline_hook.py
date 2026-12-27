import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins/hermes-irodori-talk"


def load_deadline():
    spec = importlib.util.spec_from_file_location("_test_irodori_talk_deadline", PLUGIN_DIR / "deadline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DeadlineHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.mod = load_deadline()
        self.hook = self.mod.DeadlineHook(self.state)

    def write(self, data):
        (self.state / "irodori-talk.deadline.json").write_text(json.dumps(data))

    def call(self, session_id="s1", **kw):
        return self.hook(tool_name="terminal", args={}, session_id=session_id, turn_id="t1", **kw)

    def past(self, **kw):
        self.write({"sid": "s1", "target": "live1", "wrap_at": time.time() - 1, "expires_at": time.time() + 60, **kw})

    def test_blocks_matching_session_after_wrap_time(self):
        self.write({"sid": "s1", "target": "live1", "wrap_at": time.time() - 1,
                    "expires_at": time.time() + 600})
        result = self.call()
        self.assertEqual(result["action"], "block")
        self.assertIn("答えて", result["message"])

    def test_blocks_live_target_id_too(self):
        self.write({"sid": "s1", "target": "live1", "wrap_at": time.time() - 1,
                    "expires_at": time.time() + 600})
        self.assertEqual(self.call("live1")["action"], "block")

    def test_uses_the_message_of_the_bridge(self):
        self.past(message="今すぐ答えてください。")
        self.assertEqual(self.call()["message"], "今すぐ答えてください。")
        for broken in ("", None, 1):
            self.past(message=broken)
            self.assertEqual(self.call()["message"], self.mod.BLOCK_MESSAGE)

    def test_blocks_by_conversation(self):
        # 子エージェントや、圧縮で id が変わった後の会話
        self.past()
        self.assertEqual(self.call("child", conversation_id="s1")["action"], "block")
        self.assertIsNone(self.call("child", conversation_id="chat-session"))

    def test_empty_ids_never_match(self):
        self.past(sid=None, target="")
        self.assertIsNone(self.call("", conversation_id=None))

    def test_invalid_state_dir_keeps_the_previous_one(self):
        self.past()
        for value in (None, "", "relative", 1):
            self.hook.configure(value)
            self.assertEqual(self.call()["action"], "block")

    def test_allows_before_wrap_time(self):
        self.write({"sid": "s1", "target": "live1", "wrap_at": time.time() + 60,
                    "expires_at": time.time() + 660})
        self.assertIsNone(self.call())

    def test_allows_other_sessions(self):
        self.write({"sid": "s1", "target": "live1", "wrap_at": time.time() - 1,
                    "expires_at": time.time() + 600})
        self.assertIsNone(self.call("chat-session"))

    def test_expired_deadline_allows(self):
        self.write({"sid": "s1", "target": "live1", "wrap_at": time.time() - 3600,
                    "expires_at": time.time() - 3000})
        self.assertIsNone(self.call())

    def test_missing_or_broken_file_allows(self):
        self.assertIsNone(self.call())
        (self.state / "irodori-talk.deadline.json").write_text("{broken")
        self.assertIsNone(self.call())

    def test_unconfigured_hook_allows(self):
        self.assertIsNone(self.mod.DeadlineHook()(tool_name="terminal", args={}, session_id="s1"))


if __name__ == "__main__":
    unittest.main()
