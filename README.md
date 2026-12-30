# Hermes Irodori Talk

Hermes Agent と声で会話するための開発中のプロジェクトです。相槌・割り込みの判断と音声合成は Linux または Windows のホストで行い、マイクと再生にはブラウザを使う設計です。クライアントは **PWA のみ**で、Android アプリや APK は含みません。

## 現在の状態

最新版は [`0.2.1`](https://github.com/wararyo/hermes-irodori-talk/releases/tag/0.2.1) です。`0.2.0` で Linux に加えて Windows x64 に対応し、`0.2.1` で Hermes の導入時スキャンに止められる問題を直しました。開発の初期段階にあり、確認できていない環境や機能があります。導入の前に[対応環境と検証範囲](docs/compatibility.md)を確認してください。

- 音声委譲は、認証済みプロファイルで `approvals.single_query_mode` が `deny` の場合にのみ送ります。ブリッジにツールごとの例外はなく、人の承認が必要な操作は拒否されます。CLI で迂回しません。既存の Hermes テキスト操作の承認設定は変えません。
- 質問や写真相談のための実験的なモデル SDK／RPC 経路はこの版に含みません。
- 公開リポジトリから `plugins install` で導入する手順は、通しでは未検証です。
- サンプルの「音梨みずは」の人格文・声・10種の表情を [`assets/mizuha/`](assets/mizuha/README.md) に同梱しています。設定しなければ同梱素材が既定で使われ、`voice_sample` や状態領域の `faces/` の指定が優先されます。Hermes の `SOUL.md` は変更しません。

## 導入

固定版の導入には、[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) に案内された検証済みの完全な40桁のコミットID（SHA-1）が必要です。`main`、タグ名、短縮IDでは代用しません。手順は[導入スキル](skills/hermes-irodori-talk-install/SKILL.md)と[運用手順](docs/operations.md)にあります。

音声ホストの対象は Linux x86_64（glibc 2.34 以上）と Windows x64、標準 CPython **3.12–3.14**（`venv`／`ensurepip` 付き）、Vulkan（Linux では実行ユーザーの render デバイス権限も）です。Windows は `0.2.0` 以降が必要で、[Windows の導入手順](docs/operations.md#windows)が別にあります。音声ランタイムの Python は Gateway の環境とは別です。Hermes Agent 本体は[公式の導入要件](https://hermes-agent.nousresearch.com/docs/user-guide/installation/#prerequisites)を参照してください。通常のネイティブ検証には同じホスト・プロファイルの managed Gateway を使います。

通常の Vulkan 構成では配布 ZIP と必須モデルだけで約 8.5 GB、初回の空き容量の目安は 14 GiB 以上です。プラグインの配置、資材の取得、常駐の起動は別の手順で、モデルは同梱していません。待機中・ピーク時の VRAM／共有メモリー使用量は未計測です。待受は既定でループバックのみで、PWA 自体にログインはありません。[上流と資材準備](docs/upstream.md)・[プライバシーと公開範囲](docs/privacy.md)を確認してください。

## 開発用テスト

リポジトリのルートで、CPython 3.12–3.14 の隔離環境に `aiohttp` と `numpy` を入れて実行します。ブラウザ側のテストは Node.js 22 を使います。実モデル、GPU、稼働中の Hermes Gateway は不要です。

```sh
python -B -m unittest discover -s tests
node --test tests/*.mjs
```

[検証範囲](docs/compatibility.md) · [運用・更新・切り戻し](docs/operations.md) · [通信プロトコル v2](docs/protocol-v2.md)
