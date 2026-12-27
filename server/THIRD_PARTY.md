# DuplexKit 由来の箇所と著作権表示

セッションサーバーは DuplexKit を実行時に使わないが、由来する文面・実装を含む。下表の上流部分の出典は、ルートに MIT ライセンスがある `0a6fb8b3a62e94543b83bb492579aa34e2134eb5`。[1][2] 元の固定版 `bcc8f54` に対して後の MIT ライセンスが遡及するとは扱わない。[3]

| このリポジトリの箇所 | 照合結果 |
| --- | --- |
| `prompts/turn.txt` | MIT 版の `prompts/foreground_system.txt` の導入・判定定義を使用。[8] 相槌・返答の出力指示は、このサーバーの `[B]「…」` / `[S]「…」` に合わせて独自に記述した。上流のトーンタグ、韻律ラベル、Thinker 用の指示、`{persona_prompt}` は移植していない（`brain.py` が人格を連結する）。同じ挨拶を返すなどローカルで追加した会話ルールは維持。 |
| `prompts/overlap.txt` | MIT 版の `duplex_kit/llm/streaming_kv_brain.py` の `OVERLAP_SYSTEM_PROMPT` から導入と C/H/Y の定義を使用し、T の判定基準を取り入れた。[4] このサーバーは割り込み監視で採点だけを行い、T も発話を生成せずユーザーにターンを譲るため、C/H/Y/T はすべてタグのみを指示する。 |
| `config.toml`、`brain.py` | MIT 版の Gemma 4 プロファイルにあるターン閾値 (`0.75` / `0.52`)、相槌 (`-3.8` / `1.6`)、割り込み (`0.20`)、マイク正規化 (`0.075` / `6.0`)、240 ms のステップ、生成パラメーター (`0.35` / `24`)、モデル用トークンと割り込み監視の前置きを使用。[5] ツール結果を報告する文面と、文字起こし前の発話を示す記号も MIT 版に対応する。[9] 相槌を繰り返さないための二つの補助指示と、中断を会話に記録する文面は本プロジェクトで書き直した。 |
| `vad.py`、`session.py` | 80 ms の VAD に使う周波数帯、自己相関、発話・割り込みの閾値、ノイズ床・話者レベルの更新を MIT 版の `_SimpleAudioVAD` と照合。NumPy と 16 kHz のサーバー用に構成している。[6] 音量調整、相槌スコアの移動平均、無音による返答、割り込み判定時の残り文が空の場合の補助文も MIT 版に対応する。[7] ターン・相槌の分岐は、既存の判定条件と較正値を仕様として、旧版の記述を使わずサーバー用に組み直した。 |
| `prompts/persona.txt`、`prompts/delegate.txt`、`rescue.py`、`speech.py` | 標準の人格・委譲指示、委譲漏れを補う判定、短すぎる TTS の減速再試行は、移行元で本プロジェクトが DuplexKit に加えた差分から取り込んでいる。元のパッチのコンテキスト行や上流ファイルは同梱しない。人格の相槌に関する短い共通句は MIT 版にもある。[10] |

`prompts/turn.txt` と `prompts/overlap.txt` の上流文面、および表中の MIT 版に由来する部分には、以下の著作権表示と MIT ライセンス全文が適用される。[2] モデルへの入力に混ぜず、この文書に表示をまとめている。プロジェクト独自の部分はルートの [LICENSE](../LICENSE) を参照。

```
MIT License

Copyright (c) 2026 DuplexKit Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Sources

[1] https://github.com/pic-jpn/DuplexKit/commit/0a6fb8b3a62e94543b83bb492579aa34e2134eb5 — DuplexKit: MIT 版のマージ
[2] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/LICENSE — DuplexKit: MIT License
[3] https://github.com/pic-jpn/DuplexKit/blob/bcc8f54d0d9cb51a0e9267a41306d6e0e724d72a/duplex_kit/llm/streaming_kv_server.py — DuplexKit 旧版: TURN_SYSTEM_TEMPLATE
[4] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/duplex_kit/llm/streaming_kv_brain.py#L237-L247 — DuplexKit MIT 版: 割り込みのプロンプト
[5] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/duplex_kit/llm/kv_profiles.py — DuplexKit MIT 版: Gemma 4 の較正値とフレーミング
[6] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/duplex_kit/runtime/duplex_base.py — DuplexKit MIT 版: 音声検出
[7] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/duplex_kit/runtime/duplex_engine.py — DuplexKit MIT 版: 発話・相槌の判定
[8] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/prompts/foreground_system.txt — DuplexKit MIT 版: ターンのプロンプト
[9] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/duplex_kit/llm/streaming_kv_brain.py#L1937-L1944 — DuplexKit MIT 版: 発話の仮記号。同ファイル L2136–L2142 にツール結果の報告指示。
[10] https://github.com/pic-jpn/DuplexKit/blob/0a6fb8b3a62e94543b83bb492579aa34e2134eb5/duplex_kit/config.py#L222 — DuplexKit MIT 版: 標準人格の相槌に関する共通句
