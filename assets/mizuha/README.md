# 同梱サンプル「音梨みずは」の素材

導入時の既定として使う、権利確認済みのサンプル素材です。

- `sample_voice.voice.gguf`: Irodori-TTS へ声の説明文だけを渡して生成した合成音声から作った参照声。実在人物の録音やコーパス由来の素材を含みません。再配布の権利を確認済みです。
- `faces/`（10種）: neutral、happy、laugh、shy、surprised、sad、angry、thinking、troubled、sleepy。再配布の権利を確認済みです。
- `persona.txt`: 個人の情報を含まない公開用の汎用人格文です。導入時に `persona` 設定へ入れるか、既定の標準プロンプトのまま使います。

設定で `voice_sample` を指定した場合は同梱の声よりそちらが優先されます。状態領域の `faces/` に自分の画像を置いた場合は、そちらが優先されます。
