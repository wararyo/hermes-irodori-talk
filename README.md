# Hermes Irodori Talk

Hermes Agent と声で会話するための開発中のプロジェクトです。会話の間合い・相槌・割り込みはローカルで扱い、調べものや依頼は Hermes Agent に委譲します。ブラウザがマイクと再生を担当し、音声合成に Irodori-TTS を使います。

**未リリースです。** 現段階は開発・検証用で、一般向けの導入手順や配布物はまだありません。権利確認とネイティブ実行環境での検証が済むまでは公開・配布しません。

## 開発用テスト

リポジトリのルートで実行します。Python 3.11 以降の環境に `aiohttp` と `numpy` が必要です。Node.js 22 でブラウザ側のテストを確認しています。モデル、GPU、稼働中の Hermes Gateway はテストには不要です。

```sh
python3 -m unittest discover -s tests
node --test tests/*.mjs
```

- [通信プロトコル v2](docs/protocol-v2.md)
- [公開前の権利確認](docs/rights.md)

Android コンパニオンは初版の対象外です。別工程で移植する際は、WebView が注入する `window.IrodoriTalkApp` と PWA が公開する `window.irodoriTalk`（`stop`・`place`）を Kotlin 側でも同時に更新してください。旧 APK との混在はサポートしません。WS 通信プロトコル v2 のメッセージは変更していません。

## ネイティブランタイム

プラグインはセットアップ済みのランタイムを確認し、明示的な `runtime_enabled` が設定されたときだけ起動します。配置先は `ctx.state.data_dir`（既定）を中心にし、ブリッジは attach-only の managed Gateway に接続します。`runtime.describe` で明示的添付を有効にし、`hermes chat` の代替は行いません。

Linux の資材準備は [ネイティブ実行の上流とセットアップ](docs/upstream.md) を参照してください。プラグインのインストールではモデルを取得せず、`runtime_enabled` の既定値は `false` です。
