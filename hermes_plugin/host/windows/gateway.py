"""Hermes Gateway の制御チャネル。Windows の名前付きパイプへの接続は未実装。"""


def exchange(_home, _request, _limit):
    """Gateway がいないときと同じ扱いにする。会話はできるが、委譲はできない。"""
    raise FileNotFoundError("Gateway control pipe is not supported on Windows yet")
