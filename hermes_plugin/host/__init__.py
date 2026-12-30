"""OS に依存する処理の境界。

呼び出し側は、ここで選んだモジュールだけを使い、OS を直接判定しない。
Windows は、Gateway の制御ソケット (gateway) 以外を実装している。委譲ができないため、常駐はまだ
supported() が止める。それ以外の OS は Linux 版を import できるだけで動かず、準備は
build.unsupported_reason() が止める。

- layout: 資材のファイル名・配置・ライブラリ検索用の環境変数
- files: 所有者と権限の確認、非公開ファイル、ロック、Vulkan デバイス
- channel: Gateway とランチャーをつなぐ所有者チャネル
- process: 待受ソケットの照合、子プロセスの起動と子孫の回収
- gateway: Hermes Gateway の制御ソケット
- build: セットアップ時のホスト確認とビルド設定
"""
import sys

if sys.platform == "win32":
    from .windows import build, channel, files, gateway, layout, process
else:
    from .linux import build, channel, files, gateway, layout, process

__all__ = ["build", "channel", "files", "gateway", "layout", "process", "supported"]


def supported():
    """音声ランタイムを常駐させられる OS か。"""
    return sys.platform == "linux"
