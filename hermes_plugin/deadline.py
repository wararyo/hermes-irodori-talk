"""音声委譲の締め切りを過ぎたツール呼び出しを止める pre_tool_call フック。

ブリッジ（別プロセス）がターン開始時に状態ディレクトリへ締め切りファイル
`irodori-talk.deadline.json` を書き、終了時に消す。フックは対象セッションの
新しいツール呼び出しだけを、ファイルにある文面（ブリッジの BLOCK_TEXT）とともに
ブロックする。ファイルが無い・壊れている・対象外のセッションでは何もしない
（チャットの会話に影響させない）。
フックのタイムアウトはGateway側でfail-closedになるため、例外はすべて握り潰す。
"""

import json
import time
from pathlib import Path

DEADLINE_FILE = "irodori-talk.deadline.json"
BLOCK_MESSAGE = (
    "音声で話しているユーザーへの返答の締め切りを過ぎました。"
    "このツールは実行されません。新たに調べ始めず、ここまでに分かったことで答えてください。"
)


class DeadlineHook:
    def __init__(self, state_dir=None):
        self._state_dir = None
        self._cache_key = None
        self._cache_data = None
        self.configure(state_dir)

    def configure(self, state_dir):
        """絶対パスのときだけ設定する。誤った設定は、アダプターの起動時に報告される。"""
        if isinstance(state_dir, (str, Path)) and Path(state_dir).is_absolute():
            self._state_dir = Path(state_dir)
            self._cache_key = self._cache_data = None

    def _read(self):
        if self._state_dir is None:
            return None
        path = self._state_dir / DEADLINE_FILE
        try:
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            if key == self._cache_key:
                return self._cache_data
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        self._cache_key, self._cache_data = key, data
        return data

    def __call__(self, **kwargs):
        try:
            # conversation_id は、子エージェントでは親の会話、圧縮で id が変わった後では元の会話を指す。
            ids = {kwargs.get("session_id"), kwargs.get("conversation_id")} - {None, ""}
            if not ids:
                return None
            data = self._read()
            if data is None:
                return None
            if ids.isdisjoint((data.get("sid"), data.get("target"))):
                return None
            now = time.time()
            wrap_at, expires_at = data.get("wrap_at"), data.get("expires_at")
            if not isinstance(wrap_at, (int, float)) or not isinstance(expires_at, (int, float)):
                return None
            if now < wrap_at or now > expires_at:
                return None
            message = data.get("message")
            return {"action": "block", "message": message if message and isinstance(message, str) else BLOCK_MESSAGE}
        except Exception:
            return None


# register() で登録する。状態ディレクトリは register() とアダプター生成時に設定する。
HOOK = DeadlineHook()
