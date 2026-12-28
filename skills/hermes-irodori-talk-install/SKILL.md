---
name: hermes-irodori-talk-install
description: Use when asked to install wararyo/hermes-irodori-talk. 導入の案内、同意、停止手順。
version: 0.1.0
author: Hermes Irodori Talk contributors
license: MIT
metadata:
  hermes:
    tags: [hermes, voice, onboarding]
    related_skills: []
---

# Hermes Irodori Talk の会話ベース導入

「GitHubの wararyo/hermes-irodori-talk を使いたい」と頼まれたときに使う。最初の返事でインストールや起動を始めない。対象の Hermes ホストに対する操作であることを確かめ、利用者が選んだ段階だけ実施する。

## 版と対象を確かめる

1. 取得元は `wararyo/hermes-irodori-talk`。README、[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) と [対応環境](../../docs/compatibility.md) を照合する。`plugin.yaml` の版番号は配布の証拠ではない。公開リポジトリは SHA-256 形式。以前検証した `--ref` は 40 桁の SHA-1 のみ受け付ける。公開済みの対象版と、対象ビルドで検証済みの固定版導入方法を確認できなければ、一般向けの配布版はないと回答して止める。`main`、短縮 SHA、タグ名、検証用の SHA を `--ref` に代用しない。利用者が未公開検証を依頼し、候補を手渡した場合だけ、その候補と新しい隔離ホームを使う。候補を公開したり push したりしない。
2. [運用手順](../../docs/operations.md)を固定した候補・配布コミットの作業ツリーから読む。スキルだけが Hermes ホームにコピーされている場合、相対リンクはコピー先ではなく元の Git 作業ツリー基準。出所や Git HEAD を確認できない場合は続けない。スキルは隔離セッションに明示的に先読み込みする。既存プロファイルへの常設、`skills.auto_load` の変更、既存設定や認証のコピー、無承認のワンショット実行は行わない。
3. `hermes --version`、`hermes plugins install --help`、対象プロファイルの `config path` / Gateway の運用方法を確認する。Linux x86_64 / Vulkan、CPython、ディスク、render ノードへの Gateway ユーザーの実効権限を確認する。端末ツールが別ホストやサンドボックスを指している場合は、Gateway ホストに対して確認し直す。既存プロファイル、利用中の Gateway、プロバイダーの設定やトークンを勝手に変えない。

## 順番に確認する

| 段階 | 先に伝えること／同意後に行うこと |
| --- | --- |
| プラグイン配置 | プロファイル名、取得元、版と固定 SHA を伝える。承認後、`hermes -p "$PROFILE" plugins install --ref "$PIN" --no-enable --no-deps wararyo/hermes-irodori-talk`。`plugins list --user --json` で無効・版・pin を確認する。スキャンで止まったら報告し、迂回しない。 |
| 資材準備 | [実際の `ctx.state.data_dir` の解決](../../docs/operations.md#データの保存先を確認する)と `setup_runtime.py --check` を先に行う。上流の条件と容量を説明する。必須 GGUF **8,431,519,168 bytes**、Vulkan ZIP 込み **8,465,142,897 bytes**、任意の SenseVoice 込み **8,628,145,780 bytes**。ソース・wheel は別、空き容量の目安は **14 GiB 以上**。PyPI の wheel、GitHub のソース／配布 ZIP、Hugging Face のモデル、任意 ASR を区別して承認を取り、[上流手順](../../docs/upstream.md)の `--apply` に承認された動作だけを付ける。 |
| 起動・常駐 | 取得の同意だけでは起動しない。通話していない間も専用 GPU の VRAM や内蔵 GPU の共有メモリーを使い、容量は未計測だと伝える。数値を推測しない。必要なら利用者の許可を得た実機で起動前・待機中・停止後を比較する。同意後に [有効化と起動](../../docs/operations.md#有効化と起動)を行う。停止方法を渡す。 |
| 別端末アクセス | 任意、初期値はローカルのみ。誰がアクセスするか、画面・履歴・写真・委譲の範囲を説明する。別の同意がある場合だけ同一オリジンの [アクセス制限付き HTTPS](../../docs/privacy.md#別端末から開く場合)を検討する。公衆インターネット、共有 LAN への直公開、内部ポートの転送はしない。 |

どの段階でも承認がなければ、その操作は行わない。録音や外部プロバイダー、写真のテストにも別途確認を取る。起動に同意があった場合は、先に `/healthz`、`/api/info` と PWA を確認し、別端末アクセスの同意がなければローカルの会話画面だけを案内する。`--check` や `/healthz` の成功を GPU・音声・委譲の実動作確認と取り違えない。障害時は [診断](../../docs/operations.md#診断)へ。報告にはトークン、セッション内容、写真、録音を含めない。

## 表示名、声、アバターを聞かれたら

既存 `SOUL.md` は上書き・追記・移行しない。声の会話だけの変更は `name`、`persona`、`voice_sample` と `STATE/faces` を使う。標準の会話プロンプト、水の玉、モデルの既定声でよければ何も追加しない。サンプルは権利が確認され、対象版で配布されたものだけを案内する。Mizuha 専用の声・顔は未配布。非公開の声・顔・人格を探したりコピーしたりしない。自分の素材を使う場合も、本人の許諾のある音声・画像だけにする。標準以外の人格・声・顔はローカル専用とし、別端末共有、リポジトリやプロバイダーへのアップロード、サンプルへの流用を行わない。[見た目と声の設定](../../docs/operations.md#名前声アバター)と [データの扱い](../../docs/privacy.md)を参照する。

## 渡す情報

固定した版と SHA、対象プロファイル、どの段階まで同意・確認できたかを伝える。起動した場合は PWA のローカル URL、[止め方](../../docs/operations.md#無効化とメモリーの解放)、録音と外部送信の設定を伝える。未公開検証では、実行していない取得・起動・共有・通話を「確認済み」と書かない。
