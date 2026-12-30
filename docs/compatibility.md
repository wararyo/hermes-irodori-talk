# 対応環境と検証範囲

`0.2.1` についての記録です。配布タグと Release は GitHub 上の `0.2.1` を参照してください。`0.2.1` は、`0.2.0` が Hermes の導入時スキャンで止められる問題を直した版です。スキャンを単体で実行して通ることは確認しましたが、修正後の版の `plugins install` は未検証です。機能は `0.2.0` と同じで、以下の実機での確認は `0.2.0` までのものです。`0.2.0` では Windows 対応のために OS に依存する処理を切り出しました。Linux の動きは変えていませんが、`0.2.0` の Linux での確認はモデルを使わないテストと、設定・ビルド手順の出力の比較までです。実モデルを使った通話の確認は `0.1.0` のものです。

| 対象 | 前提と確認した範囲 |
| --- | --- |
| Hermes Agent | `v1.1.1` のローカル Git ビルド `4f19896848cf` で CLI、隔離ホームへの先読み込み、実 SDK の `ctx.state.data_dir` を確認。無効のままの固定版インストールは、以前の候補から作ったローカル Git フィクスチャでのみ検証。公開先からのインストール、別の Hermes 版、Desktop の導入導線は未検証。 |
| Gateway | 同一ホスト・同一プロファイルを提供する managed Gateway が必要。`identify` の runtime protocol 1 と `session-authority-v1`、`runtime.describe` の `durable-admission-v1`、画像の明示添付を使う。[ブリッジ実装](../app/bridge.py)参照。音声からの委譲は、認証済みプロファイルで `approvals.single_query_mode` が `deny` の場合にのみ送る。ブリッジにツールごとの例外はなく、通常の承認ポリシーで実行できる操作だけが通り、人の承認が必要な操作は拒否される。Gateway の改変は不要。`hermes chat` への代替経路は使わない。 |
| 音声ホスト | Linux x86_64、glibc 2.34 以上、標準 CPython 3.12–3.14（`venv` / `ensurepip` 付き）、Vulkan と実行ユーザーの render デバイス権限が必要。ビルド環境、固定資材、ドライバーの条件は [上流とセットアップ](upstream.md)。CPU 版はビルド・ABI 検証用。macOS、ARM、CPU だけでの実通話を案内しない。 |
| Windows x64 | `0.2.0` から対応。Windows 11、AMD GPU、Microsoft Store 版 CPython 3.13 で、隔離した Hermes（手元の Git ビルド `03c49b530ea`）の Gateway からの自動起動、合成音声での会話・割り込み・委譲、子プロセスの異常終了からの復帰、`gateway stop` での全子プロセスの終了を確認。音声合成には F16 の代わりに Q8 のモデルを使い、委譲先の LLM は固定応答の代役。F16 のモデル、実際のマイク、NVIDIA／Intel の GPU、python.org と uv の Python での準備、`plugins install` からの導入、デスクトップアプリ版 Hermes での動作は未検証。 |
| GPU と実通話 | Linux では `0.1.0` のときに、隔離環境での初回通話と、Gateway への読み取り・書き込みの委譲、要承認操作の拒否を確認。Windows での確認は上の行のとおり。CPU だけでの実通話と CUDA 専用の経路は未検証。待機中・ピーク時の VRAM／共有メモリーは未計測。モデルファイル容量を必要 GPU メモリーとして扱わない。 |
| クライアント | PWA のみ。WebSocket v2 とマイク・カメラ等のブラウザ権限が必要。ホストでのループバックか、許可した端末だけがアクセスできる HTTPS を使う。PWA シェルのテストはブラウザ各機種での通話保証ではない。 |

## 固定版の選び方

検証に使った Hermes ビルドの `plugins install --ref` は完全な40桁のコミットID（SHA-1）のみ受け付けます。[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) で案内する版のタグから、対象のコミットIDを確認してください。タグ名、ブランチ名、短縮IDや、旧SHA-256版のコミットIDでは代用できません。形式が適合することと、公開先からの導入が検証済みであることは別です。

## Android は別工程

スマートフォンでは PWA を使います。Android コンパニオンのソースは次の工程で、まず同じリポジトリに置く方針です。ルートからの Git プラグイン導入は同梱範囲も検査するため、追加後は隔離環境でパッケージスキャンと無効インストールをやり直します。それで通らない場合にだけソースや配布範囲の分離を再検討します。旧 APK との混在はサポートしません。移植時は WebView の `window.IrodoriTalkApp` と PWA の `window.irodoriTalk`（`stop`・`place`）を揃えます。[通信プロトコル v2](protocol-v2.md)は別の契約です。

[上流の固定版・サイズ・ライセンス](upstream.md) · [権利確認](rights.md) · [運用手順](operations.md)
