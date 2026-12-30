# ライセンスと同梱範囲

プロジェクト独自のソース・テスト・文書はルートの [MIT ライセンス](../LICENSE) に従います。DuplexKit 由来の部分には、[第三者の著作権表示と MIT ライセンス](../server/THIRD_PARTY.md) を残しています。開発版のソースを使えることと、実行環境やモデルを再配布できることは別です。

| 対象 | 同梱範囲と条件 |
| --- | --- |
| DuplexKit 由来の文面・実装 | MIT 版に出典を確認したものは [対応箇所の一覧](../server/THIRD_PARTY.md) に記載。旧版にだけあった相槌の補助指示と中断の記録文は書き直し、ターン・相槌の分岐は較正値を保って組み直した。旧版リポジトリや、それに適用したパッチ一式は配布しない。実モデルで会話の間合いを検証したことを意味しない。 |
| Hermes Agent、llama.cpp、duplex.cpp、speech.cpp | 外部ランタイム。バイナリや上流ソースは同梱しない。例外として、duplex.cpp を無改変でビルドした Windows 用の `duplex.dll` を、[MIT ライセンスの全文](../runtime/LICENSE-duplex.cpp.txt)と取得元を添えて GitHub Releases で配布する。取得元と採用版は [上流の一覧](upstream.md) を参照。`libduplex` は duplex.cpp のもので DuplexKit とは別。 |
| Python 依存 | `aiohttp`、NumPy、Python 3.10 の TOML 用 `tomli`、任意の ASR 用 `sherpa-onnx`。wheel は同梱しない。パッケージとして束ねる場合は版ごとのライセンスと同梱物の表示を確認する。 |
| モデル | Gemma 4 E4B の GGUF と mmproj、Irodori-TTS とコーデック、SenseVoice ASR。重みは同梱しない。入手元、再配布・商用利用の条件、ミラーの出所を採用ファイルごとに確定する。コードのライセンスで重みまで許諾されるわけではない。 |
| アイコン、人格、録音 | 権利の確認できない旧アイコンは移行せず、`frontend/icons/` はこの移行で新規作成した波形の SVG と、その PNG 版を置く。個人の人格設定、顔画像、参照音声、録音、写真は移行しない。同梱サンプル「音梨みずは」の人格文・声・表情画像は [`assets/mizuha/`](../assets/mizuha/README.md) に置き、来歴を同所に記載する。声は Irodori-TTS への説明文のみから生成し、実在人物の録音やコーパス由来の素材を含まない。 |
