# Hermes Irodori Talk

Hermes Agent と声で会話するための開発中のプロジェクトです。相槌・割り込みの判断と音声合成は Linux ホストで行い、マイクと再生にはブラウザを使う設計です。クライアントは **PWA のみ**で、Android アプリや APK は含みません。

## 開発版の状態

このリポジトリは開発ソースの公開用です。**インストール可能な一般向けリリースはまだありません。**

- 通常の音声委譲は、対応する Hermes Gateway が依頼ごとの実行承認を保証できないため、送信前に拒否します。委譲の依頼文や添付を Gateway に渡さず、CLI で迂回しません。既存の Hermes テキスト操作の承認設定は変えません。
- 質問や写真相談のための実験的なモデル SDK／RPC 経路はこの版に含みません。
- 以前の候補では、ローカル Git フィクスチャから隔離 Hermes ホームへの無効インストールを検証しました。この開発版を公開リポジトリから正規インストールする手順と、Vulkan で実モデルを使った通話は未検証です。
- 専用の顔画像や参照音声は同梱していません。実行時の標準表示は水の玉で、声はモデルの既定声を使う設計です。Hermes の `SOUL.md` は変更しません。

## 導入手順の位置づけ

[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) に対象リリースと検証済みの完全な 40 桁のコミット SHA が揃うまで、一般向けの導入は行わないでください。`main` やマニフェストの版番号は配布ピンではありません。[導入スキル](skills/hermes-irodori-talk-install/SKILL.md)と[運用手順](docs/operations.md)は固定版の検証用です。固定版が提供された場合に使う Hermes CLI は `hermes plugins install --ref "$PIN" --no-enable --no-deps wararyo/hermes-irodori-talk`（`plugins` は複数形）です。この開発版での実行を案内するものではありません。

音声ホストの対象は Linux x86_64（glibc 2.34 以上）、標準 CPython **3.12–3.14**（`venv`／`ensurepip` 付き）、Vulkan と実行ユーザーの render デバイス権限です。音声ランタイムの Python は Gateway の環境とは別です。Hermes Agent 本体は[公式の導入要件](https://hermes-agent.nousresearch.com/docs/user-guide/installation/#prerequisites)を参照してください。通常のネイティブ検証には同じホスト・プロファイルの managed Gateway を使います。

通常の Vulkan 構成では配布 ZIP と必須モデルだけで約 8.5 GB、初回の空き容量の目安は 14 GiB 以上です。プラグインの配置、資材の取得、常駐の起動は別の手順で、モデルは同梱していません。待機中・ピーク時の VRAM／共有メモリー使用量は未計測です。待受は既定でループバックのみで、PWA 自体にログインはありません。[上流と資材準備](docs/upstream.md)・[プライバシーと公開範囲](docs/privacy.md)を確認してください。

## 開発用テスト

リポジトリのルートで、CPython 3.12–3.14 の隔離環境に `aiohttp` と `numpy` を入れて実行します。ブラウザ側のテストは Node.js 22 を使います。実モデル、GPU、稼働中の Hermes Gateway は不要です。

```sh
python -B -m unittest discover -s tests
node --test tests/*.mjs
```

[検証範囲](docs/compatibility.md) · [運用・更新・切り戻し](docs/operations.md) · [通信プロトコル v2](docs/protocol-v2.md)
