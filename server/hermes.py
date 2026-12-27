"""Hermesブリッジ (app/bridge.py) のクライアント。"""
import asyncio
import base64
import json
from pathlib import Path

import aiohttp

from .cards import CardSplitter

FAILED = "ごめんなさい、Hermesへの接続に失敗しました。"
EMPTY = "ごめんなさい、Hermesから回答が得られませんでした。"
ONLY_CARD = "画面に出しました。"
_DUMMY_CARD = "### ダミーのカード\n\n| 項目 | 値 |\n|---|---|\n| 配線 | つながっています |"


class HermesError(Exception):
    """str() をそのまま読み上げる。"""


class Hermes:
    def __init__(self, cfg):
        self.cfg = cfg

    async def ask(self, request, deep=False, photo=None):
        """回答を ("delta", 断片) で順に返し、最後に ("result", 全文) を返す。

        画面に出すカードがあれば、読み上げる文が終わった所で ("spoken", "")、書き終えた所で ("card", Markdown) を挟む。
        承認が必要で止まった場合などの断りは、ブリッジが断片なしの result として返す。
        deep なら、途中でまとめずに時間をかけて調べる。photo は一緒に渡す画像 (bytes)。
        """
        if self.cfg.mode == "dummy":
            answer = f"（ダミー応答）{'写真と' if photo else ''}「{request.splitlines()[0]}」について、Hermesが調べた結果をここで読み上げます。"
            yield "delta", answer
            if self.cfg.card:
                yield "spoken", ""
                yield "card", _DUMMY_CARD
            yield "result", answer
            return
        headers = {}
        if self.cfg.token_file and Path(self.cfg.token_file).is_file():
            headers["X-Bridge-Token"] = Path(self.cfg.token_file).read_text(encoding="utf-8").strip()
        body = {"request": request, "card": self.cfg.card, "deep": deep}
        if photo:
            body["photo"] = base64.b64encode(photo).decode()
        timeout = aiohttp.ClientTimeout(total=self.cfg.timeout, sock_connect=5)
        got, answer, split, spoken = False, "", CardSplitter(self.cfg.card), ""
        async with aiohttp.ClientSession(timeout=timeout, headers=headers, read_bufsize=2**20) as http:
            try:
                async with http.post(f"{self.cfg.url}/ask_hermes_stream", json=body) as r:
                    r.raise_for_status()
                    async for line in r.content:
                        try:
                            ev = json.loads(line)
                        except ValueError:
                            continue
                        if ev.get("type") == "delta" and ev.get("text"):
                            got, before = True, split.spoken
                            text = split.feed(str(ev["text"]))
                            spoken += text
                            if split.spoken and not before and not spoken.strip():
                                text = ONLY_CARD
                            if text:
                                yield "delta", text
                            if split.spoken and not before:
                                yield "spoken", ""
                        elif ev.get("type") == "end" and (card := split.card()):  # 途中で失敗したときは届かない
                            yield "card", card
                        elif ev.get("type") == "result":
                            answer = str(ev.get("answer") or "").strip()
            except aiohttp.ClientConnectorError as e:
                raise HermesError(FAILED) from e
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                # 依頼は受け付けられた後かもしれないので、二重に実行しないよう送り直さない
                if not got:
                    raise HermesError(EMPTY) from e
        if not got and not answer:
            raise HermesError(EMPTY)
        if text := split.feed("", True):
            yield "delta", text
        whole = CardSplitter(self.cfg.card)
        yield "result", whole.feed(answer, True).strip() or (ONLY_CARD if whole.spoken else answer)
