# Hermes Irodori Talk

Hermes Agent と声で話すための PWA です。相槌や割り込みの判断と音声合成は Linux ホストで行い、調べものや操作の依頼は Hermes Gateway に渡します。スマートフォンではブラウザから使います。Android アプリや APK はこの版に含みません。

**未リリースです。** この手順はリリース候補の検証用です。[権利確認](docs/rights.md)、[実機検証](docs/compatibility.md)と、固定した配布コミットのインストール確認が済むまで、一般向けの導入はできません。

## Hermes に頼む

Hermes の会話で、次のように伝えてください。

> GitHubの wararyo/hermes-irodori-talk を使いたい

Hermes はまず [導入スキル](skills/hermes-irodori-talk-install/SKILL.md) と [対応環境](docs/compatibility.md) を確認します。[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) に対象版と検証済みのコミットがなければ、未公開だと伝えて止まります。公開前の検証では、管理者が別途渡した候補ツリーと隔離した Hermes ホームだけを使います。

提供が確認できた場合は、導入スキルを専用の Hermes セッションで先読み込みし、対象プロファイルにはプラグインを無効のまま入れます。そこから先は選べます。

- 資材の取得には別の同意が必要です。通常の Vulkan 構成で、実行ファイルの ZIP と必須モデルが合計 **8,465,142,897 bytes**。ソースと Python wheel は別で、初回の空き容量の目安は **14 GiB 以上**です。[内訳・提供元・利用条件](docs/upstream.md) を確認してください。
- 起動の同意は取得と別です。モデルは通話していない間も待機し、専用 GPU では VRAM、内蔵 GPU などでは共有メモリー（システム RAM）を占有します。待機中・ピーク時の使用量は未計測で、ダウンロード容量からは分かりません。止めるときは [無効化とメモリーの解放](docs/operations.md#無効化とメモリーの解放) を参照してください。
- 別端末からのアクセスは任意です。初期状態はホストのループバックだけです。写真や依頼文がどこに渡るかも含め、[プライバシーと公開範囲](docs/privacy.md) を確認してください。

プラグインの導入後は [次の手順](after-install.md) へ。見た目は標準の水の玉のままでも、自分の画像でも使えます。Mizuha 専用の参照音声・顔画像はまだ配布していません。声や見た目を選ぶ際も Hermes の `SOUL.md` は変更しません。

## 開発用テスト

リポジトリのルートで実行します。Python 3.11 以降と `aiohttp`、`numpy` が必要です。ブラウザ側のテストは Node.js 22 で確認しています。実モデル、GPU、稼働中の Hermes Gateway は不要です。

```sh
python3 -B -m unittest discover -s tests
node --test tests/*.mjs
```

[運用・更新・切り戻し](docs/operations.md) · [通信プロトコル v2](docs/protocol-v2.md) · [上流依存と資材準備](docs/upstream.md)
