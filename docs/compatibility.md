# 対応環境と検証範囲

未リリースの `0.1.0` 候補についての記録です。`0.1.0` は [マニフェスト](../plugin.yaml)の版で、配布タグがあるという意味ではありません。

| 対象 | 前提と確認した範囲 |
| --- | --- |
| Hermes Agent | `v1.1.1` のローカル Git ビルド `4f19896848cf` で CLI、隔離ホームへの先読み込み、無効のままの固定版インストール、実 SDK の `ctx.state.data_dir` を確認。インストールは同じ候補ツリーから作ったローカル Git フィクスチャで検証。公開先からのインストール、別の Hermes 版、Desktop の導入導線は未検証。 |
| Gateway | 同一ホスト・同一プロファイルを提供する managed Gateway が必要。`identify` の runtime protocol 1 と `session-authority-v1`、`runtime.describe` の `durable-admission-v1`、画像の明示添付を使う。[ブリッジ実装](../app/bridge.py)参照。互換性を外れた場合に `hermes chat` に置き換えない。 |
| 音声ホスト | Linux x86_64、glibc 2.34 以上、標準 CPython 3.12–3.14（`venv` / `ensurepip` 付き）、Vulkan と実行ユーザーの render デバイス権限が必要。ビルド環境、固定資材、ドライバーの条件は [上流とセットアップ](upstream.md)。CPU 版はビルド・ABI 検証用。Windows、macOS、ARM、CPU だけでの実通話を案内しない。 |
| GPU と実通話 | モデルを使わないテストで配線を確認。Vulkan での実モデルのロード、相槌・割り込み・合成・委譲を含む実通話、待機中・ピーク時の VRAM／共有メモリーは未検証。モデルファイル容量を必要 GPU メモリーとして扱わない。 |
| クライアント | 配布候補は PWA のみ。WebSocket v2 とマイク・カメラ等のブラウザ権限が必要。ホストでのループバックか、許可した端末だけがアクセスできる HTTPS を使う。PWA シェルのテストはブラウザ各機種での通話保証ではない。 |

## 固定版の選び方

[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) に公開された対象版と、検証済みの完全な **40 桁のコミット SHA** の両方を確認して、スキル、プラグイン、ランタイム資材の一覧を同じコミットに揃えます。タグ名・ブランチの先端・短縮 SHA をインストーラーの `--ref` に指定しません。現在の未公開候補のローカル Git オブジェクトは 64 桁で、この Hermes の `--ref` が受理する形式ではありません。切り詰めず、公開コミットを確認できるまで一般向け導入を止めます。

## Android は別工程

スマートフォンでは PWA を使います。Android コンパニオンのソースは次の工程で、まず同じリポジトリに置く方針です。ルートからの Git プラグイン導入は同梱範囲も検査するため、追加後は隔離環境でパッケージスキャンと無効インストールをやり直します。それで通らない場合にだけソースや配布範囲の分離を再検討します。旧 APK との混在はサポートしません。移植時は WebView の `window.IrodoriTalkApp` と PWA の `window.irodoriTalk`（`stop`・`place`）を揃えます。[通信プロトコル v2](protocol-v2.md)は別の契約です。

[上流の固定版・サイズ・ライセンス](upstream.md) · [権利確認](rights.md) · [運用手順](operations.md)
