# インストールの次にすること

Windows では、2〜4 の代わりに [Windows の導入手順](docs/operations.md#windows)に従います。

Hermes Irodori Talk は未リリースです。以下は公開前の検証用手順です。パッケージがインストールされたことは、モデルが揃ったことや、通話できることを意味しません。

1. インストールに使ったプロファイルで `hermes -p "$PROFILE" plugins list --user --json` を実行し、`hermes-irodori-talk` が `not enabled` になっていることを確認します。プラグイン、Gateway プラットフォーム、`runtime_enabled` はまだ有効にしません。
2. [データの保存先の確認](docs/operations.md#データの保存先を確認する)に従い、同じプロファイルの SDK から `ctx.state.data_dir` を取得します。`STATE` はその実パスです。プラグインのフォルダーや Hermes のソースツリーにモデルを置かないでください。
3. [取得する資材](docs/upstream.md)の提供元・条件・容量を確認します。通常の必須モデルと Vulkan ZIP は **8,465,142,897 bytes**、任意の SenseVoice も含めると **8,628,145,780 bytes**（いずれもソースと Python wheel は別）。作業領域込みで **14 GiB 以上**を目安にします。[準備コマンド](docs/operations.md#資材を準備する)は同意した項目だけ実行してください。
4. 待機中も VRAM または共有メモリーを使います。使用量はまだ測れていません。この点を了承して起動する場合だけ、[有効化と起動](docs/operations.md#有効化と起動)へ進みます。常駐させないなら無効のままにできます。
5. 最初はホスト上で `http://127.0.0.1:18765/`（既定ポート）を開きます。別端末で使いたい場合は [アクセス制限付き HTTPS](docs/privacy.md#別端末から開く場合)を別途設定してください。マイク、写真添付、録音、外部プロバイダーへの委譲の違いも同ページで確認できます。

表示名や話し方は [プラグイン内の設定](docs/operations.md#名前声アバター)で変えられます。既存の `SOUL.md` と個人の素材はそのまま。Mizuha の配布用の声・顔はまだなく、標準表示とモデルの既定声、または使用許可のある自分の素材を選びます。

[会話からの導入](README.md) · [停止・診断・更新](docs/operations.md) · [対応環境と未検証項目](docs/compatibility.md)
