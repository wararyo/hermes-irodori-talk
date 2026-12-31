# 導入・運用

[対応環境と検証範囲](compatibility.md)を確認し、[GitHub Releases](https://github.com/wararyo/hermes-irodori-talk/releases) の版の完全な40桁のコミットIDを使って導入してください。`main` では代用しません。音声からの Hermes への委譲は、認証済みプロファイルで `approvals.single_query_mode` が `deny` の Gateway でのみ有効です。

## 導入スキルだけを先に読む

[Hermes のスキルと CLI](https://hermesagent.com/docs/user-guide/features/skills)では、`--skills` でそのセッションだけスキルを先読み込みできます。通常のプロファイルや Gateway を触る前に、配布 SHA を設定し、次を対話端末で順に実行します。未公開検証では、手渡された作業ツリーを読み、GitHub から取得しません。

```sh
BOOT_DIR=$(mktemp -d)
INSTALL_REPO="$BOOT_DIR/source"
ONBOARD_HOME="$BOOT_DIR/home"
git clone --no-checkout https://github.com/wararyo/hermes-irodori-talk.git "$INSTALL_REPO"
git -C "$INSTALL_REPO" checkout --detach "$PIN"
git -C "$INSTALL_REPO" rev-parse HEAD
```

`HEAD` が確認した `PIN` と完全一致してから、[SKILL.md](../skills/hermes-irodori-talk-install/SKILL.md) を読みます。その内容と出所を確認した上で、専用の Hermes ホームにコピーして読み込ませます。既存のスキルや認証、`SOUL.md` はコピーしません。新しいホームでモデル設定が必要になったときは、データ送信先を利用者が確認して選んでから、そのホームだけで `HERMES_HOME="$ONBOARD_HOME" hermes setup model` を実行してください。

```sh
install -D -m 600 "$INSTALL_REPO/skills/hermes-irodori-talk-install/SKILL.md" \
  "$ONBOARD_HOME/skills/hermes-irodori-talk-install/SKILL.md"
(cd "$INSTALL_REPO" && HERMES_HOME="$ONBOARD_HOME" hermes --cli --skills hermes-irodori-talk-install)
```

ここで「GitHubの wararyo/hermes-irodori-talk を使いたい」と伝えます。このホームは導入相談用です。永続的な `auto_load` や承認バイパスは不要です。以下の対象プロファイルでの操作は、利用者が一段階ずつ承認してから行います。

## プラグインを無効のまま配置する

`PROFILE` は利用者が選んだ既存の対象プロファイル名です。導入相談用の `ONBOARD_HOME` を使わず、Gateway ホストの端末で実行します。

```sh
h() { hermes -p "$PROFILE" "$@"; }
h --version
h config path
h plugins install --help
h plugins install --ref "$PIN" --no-enable --no-deps wararyo/hermes-irodori-talk
h plugins list --user --json
```

`hermes-irodori-talk` が指定版で `not enabled`、`source` が `git pinned@` に続く指定 SHA の先頭を表示することを確認します。完全な SHA はインストールされたプラグインの Git `HEAD` でも確認します。`--no-enable --no-deps` は有効化や依存導入を先送りするための指定で、スキャンを省略しません。停止・拒否の表示を回避するオプションは使いません。[Hermes のプラグインガイド](https://hermes-agent.nousresearch.com/docs/user-guide/features/plugins)も参照してください。

未公開のパッケージ検証では、対象を既存プロファイルにしません。新しい `HERMES_HOME` で、候補と同じツリーの手元の SHA-1 Git フィクスチャを `file://` で指定し、`--ref`、`--no-enable`、`--no-deps` を変えずに実行できます。これは本番で `file://` を使う指示ではありません。フィクスチャの SHA-1 を配布ピンにしません。

## データの保存先を確認する

先の `h config path` が示す実際のプロファイルの `config.yaml` と同じディレクトリを `PROFILE_HOME` にします。`SOURCE` は同じ `h --version` の `Install directory:` に表示された **Hermes Agent 本体**のディレクトリです。プラグインのディレクトリではありません。以下は [検証した Hermes の Git インストール](compatibility.md) で、配置済みマニフェストを読むだけの手順です。プラグイン本体を import せず、Gateway を動かす必要もありません。SDK API やランチャーが違って動かない場合は、保存先を推測せず止めてください。

```sh
CONFIG=$(h config path)
PROFILE_HOME=$(dirname "$CONFIG")
PLUGIN_DIR="$PROFILE_HOME/plugins/hermes-irodori-talk"
git -C "$PLUGIN_DIR" rev-parse HEAD
HERMES_PY=$(hermes --print-runtime-command | python3 -c 'import json, sys; print(json.load(sys.stdin)[0])')
STATE=$(HERMES_HOME="$PROFILE_HOME" "$HERMES_PY" -I -B - "$SOURCE" <<'PY'
import os
import sys
from pathlib import Path

expected_home = Path(os.environ["HERMES_HOME"])
sys.path.insert(0, sys.argv[1])
import hermes_bootstrap
from hermes_constants import get_hermes_home
from hermes_cli.plugins import PluginContext, PluginManager
from hermes_cli.plugins_discovery import scan_directory

home = get_hermes_home()
if home != expected_home:
    raise SystemExit(f"unexpected Hermes home; expected {expected_home}")
[manifest] = [m for m in scan_directory(home / "plugins", "user")
              if m.name == "hermes-irodori-talk"]
ctx = PluginContext(manifest, PluginManager())
assert ctx.plugin_id == "hermes-irodori-talk"
if ctx.get_config("state_dir", ""):
    raise SystemExit("state_dir is already configured; review the override before proceeding")
state = ctx.state.data_dir
if not state.is_absolute() or state != state.resolve():
    raise SystemExit("state path must be absolute and must not traverse a symlink")
print(state)
PY
)
printf '%s\n' "$STATE"
```

出力が得られ、Git HEAD が `PIN` と同じ場合だけ次に進みます。`ctx.state.data_dir` は、`ctx.state.sdk_data_dir` や単純な `<home>/plugin-data/hermes-irodori-talk` とは異なります。候補の実装は前者を使います。既存の `state_dir` 上書きがある場合は設定先と所有者を個別に確認し、データを勝手に移さないでください。

## 資材を準備する

プラグインのコードは `PLUGIN_DIR`、書き込む資材と記録は `STATE` に分けます。Gateway と同じ OS ユーザーで実行し、旧コンテナーの状態やモデルを流用しません。Linux ホストの標準 CPython 3.12–3.14 を `python3` として使います。

```sh
cd "$PLUGIN_DIR"
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --check
```

`--check` はモデルや依存の取得を行いません。未準備の状態なら不足を表示して終了コード `1` になります。取得する前に、[提供元、固定版、サイズ、条件](upstream.md)を確認します。PyPI の wheel、GitHub のソース・Vulkan 配布 ZIP、Hugging Face の必須モデル 3 本と SenseVoice ASR（既定で入れます）を区別し、同意した行だけ実行してください。

```sh
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --install-python --with-asr
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --build-native
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-runtime
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-models --with-asr
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --check --with-asr
```

SenseVoice ASR は既定で入れます。`--install-python` と `--download-models` の行、それに最後の `--check` に `--with-asr` を付けます。入れない場合は `--with-asr` を外しますが、ブラウザの音声認識が使えない端末では発話を文字起こしできません。サイズの内訳、再開方法、ビルドに必要なコマンドは [上流の準備手順](upstream.md) にあります。セットアップは Gateway、録音、プラグイン有効化、待受を変更しません。`--check` が `0` でも、ドライバーと音声合成の動作は別に確認します。

## Windows

`0.2.0` 以降が対象です。上の手順のうち、プラグインの無効インストールまでは同じで、データの保存先の確認と資材の準備だけを次に置き換えます。PowerShell で、Gateway と同じユーザーで、管理者に昇格せずに実行します。Gateway も管理者として動かさないでください。Hermes の端末は Git Bash で、書き方が違います。そこから実行する場合は、[導入スキル](../skills/hermes-irodori-talk-install/SKILL.md)の Windows 用コマンドを使ってください。

1. **Python を用意します。** python.org か uv の x64 版 CPython 3.12–3.14 を使います。Microsoft Store 版は、下の `STATE` に書き込めないため使えません。Visual Studio は要りません。

2. **データの保存先を決めます。** Windows のパスの長さの上限に収まるよう、短い絶対パス（85 文字まで）を `state_dir` に設定します。フォルダーは準備のときに、本人・SYSTEM・Administrators だけが使える権限で作られます。先に作っておく必要はありません。

   ```powershell
   $STATE = "$env:LOCALAPPDATA\hermes-irodori-talk"
   hermes -p $PROFILE_NAME config set plugins.entries.hermes-irodori-talk.settings.state_dir $STATE
   ```

3. **資材を準備します。** `PLUGIN_DIR` は `hermes -p $PROFILE_NAME config path` が示す `config.yaml` と同じフォルダーの `plugins\hermes-irodori-talk` です。`py -3.13` は、用意した Python に合わせて読み替えます。`--build-native` は要りません。

   ```powershell
   Set-Location $PLUGIN_DIR
   py -3.13 -B scripts/setup_runtime.py --state-dir $STATE --check
   py -3.13 -B scripts/setup_runtime.py --state-dir $STATE --apply --install-python --with-asr
   py -3.13 -B scripts/setup_runtime.py --state-dir $STATE --apply --download-runtime
   py -3.13 -B scripts/setup_runtime.py --state-dir $STATE --apply --download-models --with-asr
   py -3.13 -B scripts/setup_runtime.py --state-dir $STATE --check --with-asr
   ```

`--check` が `0` になったら、下の「有効化と起動」に進みます。確認には `Invoke-RestMethod http://127.0.0.1:18765/healthz` を使えます。停止すると、子プロセスは猶予なく終了します。[使う資材と、常駐の仕組みの違い](upstream.md#windows-x64)も参照してください。

## 有効化と起動

資材取得の承認は、モデルの常駐や外部アクセスへの承認ではありません。会話していなくてもモデルがメモリーに残ること、待機時とピーク時の VRAM／共有メモリーの使用量は未計測であることを伝えます。使用量が分からないまま常駐させたくない場合は無効のままにします。計測する場合は、了承の上で実機の同じモニターで起動前・起動直後・無通話の待機中・停止後を比較します。

起動に同意があり、`--check` を通過した場合だけ、対象の Hermes プロファイルで次を実行します。録音を有効にする合意がなければ `record` は `false` のままです。

```sh
h plugins enable --no-allow-tool-override hermes-irodori-talk
h config set plugins.entries.hermes-irodori-talk.settings.runtime_enabled true
h config set platforms.hermes-irodori-talk.enabled true
```

- プラグインの有効化はコードの読み込み許可、`platforms.hermes-irodori-talk.enabled` は Gateway へのアダプターの接続、`runtime_enabled` はモデルを含むランタイム起動への明示的な opt-in です。`runtime_enabled` の既定値は `false` です。
- **`runtime_enabled` を先に設定します。** 稼働中の Gateway は `platforms` の変更をその場で反映することがあり、アダプターは接続時に一度だけ `runtime_enabled` を読みます。逆の順にすると、音声ランタイムは起動しないまま `connected (degraded)` になります。その場合は `platforms.hermes-irodori-talk.enabled` を `false` にしてから `true` に戻すと、接続し直して起動します。
- このプロファイルを配信する Gateway がまだなければ、別の端末ウィンドウで `hermes -p "$PROFILE" gateway run` を実行します。すでにいる場合は二重起動しません。`platforms` の設定時に `Running gateway applied it now: started hermes-irodori-talk` と表示されれば反映済みで、再起動は不要です。表示されなければ、利用者に稼働中のタスク・別プロファイルへの影響を確認して、その Gateway を再起動します。前面起動なら起動端末から終了して起動し直し、既設サービスなら Gateway の外のシェルから **所有プロファイル**で `hermes -p "$OWNER_PROFILE" gateway restart` を使います。`gateway status` / `gateway list` で所有者を確認してください。Hermes の会話の中からは再起動できません。その会話も Gateway で動いているため拒否され、`--yes` を付けると会話ごと中断します。
- `scripts/launch_native.py` は Gateway から所有者ソケットを継承して動きます。直接実行したり、別のデーモンとして登録したりしません。会話画面は既定 `127.0.0.1:18765` です。別端末への公開は設定されません。

## 無効化とメモリーの解放

ブラウザを閉じるだけでは子プロセスは止まりません。次回起動も止めるには、対象で以下を設定します。

```sh
h config set plugins.entries.hermes-irodori-talk.settings.runtime_enabled false
h config set platforms.hermes-irodori-talk.enabled false
```

前面の所有 Gateway を終了するか、既設サービスなら影響を確認して Gateway の外のシェルから `hermes -p "$OWNER_PROFILE" gateway stop` を実行します。他の機能を使い続けるときは、`platforms` の設定時に `Running gateway applied it now: stopped hermes-irodori-talk` と表示されれば、Gateway を動かしたまま音声ランタイムだけが止まっています。表示されなければ、無効の設定でその Gateway を再起動します。後述のポートから応答がなくなり、音声ランタイムの子プロセス `speech`・ブリッジ・セッションサーバーが消え、GPU のメモリー表示が戻ることを確認します。戻らない場合は、別のワークロードを止めずにプロセス所有者とログを調べます。プラグインのコードも読ませたくないときは、停止後に `h plugins disable hermes-irodori-talk`。記録やモデルはこの操作では削除しません。

## 診断

```sh
h plugins show hermes-irodori-talk
h plugins config hermes-irodori-talk
h gateway status
h logs gateway -n 100
curl --disable -fsS http://127.0.0.1:18765/healthz
curl --disable -fsS http://127.0.0.1:18765/api/info
```

`plugins config` は対話端末では設定エディターなので、診断だけなら値を変えずに閉じます。`http_port` を変えたときは URL に反映し、3 ポートには別々の空きポートを選びます。起動直後はモデルの読み込みに1〜2分ほどかかることがあり、その間はポートが開いていても `/healthz` が応答せずタイムアウトします。接続自体を拒否されるときは、ランタイムが起動していません。`/healthz` の `{"status":"ok"}` と `/api/info` の `protocol: 2` は音声サーバーの確認で、委譲先の接続と実通話の証拠ではありません。ログは `STATE/{speech,bridge,server}.stderr.log` と `STATE/bridge.log` も対象です。`voice_runtime_not_ready`、ポート競合、状態ディレクトリのロック、render ノードの権限、資材の不足を切り分けてください。同じ `STATE` への並行起動や準備はしません。診断のためにトークン、認証設定、録音、写真、会話ログを送らないでください。

実通話を試すときは、録音をオフにしたまま、ブラウザでマイクを許可して短く挨拶します。返答の途中で言い直し、音声が止まって聞き直すことを確かめます。Hermes への依頼は、認証済みプロファイルで `approvals.single_query_mode` が `deny` の Gateway でのみ送信されます。画面が開いたことと、声が返ったことは分けて記録してください。

## 名前・声・アバター

既存の `SOUL.md` は上書き・追記しません。会話側の表示名と話し方は `plugins.entries.hermes-irodori-talk.settings` の `name` と `persona`。空欄の `persona` は [標準のプロンプト](../server/prompts/persona.txt)を使い、`{name}` は表示名に差し替わります。Hermes 側の人格設定はそのままです。

- 何も足さない場合は、同梱サンプルの「音梨みずは」の人格文・声・10種の表情が既定で使われます（[素材の出典](../assets/mizuha/README.md)）。表示名は `name` で変えられます。
- 自分のアバターは、使用許可のある通常の画像ファイルを `STATE/faces/neutral.png`（WebP、PNG、JPEG 対応）などとして置きます。表情はすべて任意で、足りないものは `neutral` で、neutral も無ければある画像で代用します。使える画像が1枚も無ければ水面の表示になります。同梱の表情より状態領域の `faces/` が優先されます。同梱の表情を使わず水面表示にしたい場合は、空の `faces` ディレクトリを作成します。
- 自分の声の見本は本人の許可を得た WAV または対応する `voice.gguf` の絶対パスを `voice_sample` に設定します。同梱の声より設定が優先されます。非標準の人格・声・顔はホスト内だけで使い、外部への共有やプロバイダーへのアップロードはしません。

設定と素材の変更は停止中に行い、同意がある場合だけ起動し直します。`platforms.hermes-irodori-talk.enabled` を `false` にすると止まり、`true` に戻すと新しい設定で起動します。[権利確認](rights.md)と [プライバシー](privacy.md)も参照してください。

## 更新・切り戻し

1. 利用者の承認を得て停止します。現行の版・完全なピン、プラグインとプラットフォームの設定、実際の `STATE` を控えます。設定や写真・音声・トークンが含まれるバックアップはローカルの非公開領域に保管してください。
2. 新しいピンを別の隔離ホームで `--no-enable --no-deps` のまま先に検査し、配布ノートと [資材一覧](../runtime/artifacts.toml) の差分を確認します。Hermes の更新でこのプラグインまで自動的に検証済みになるわけではありません。
3. 対象の Gateway が停止していることを確かめ、既存のプラグインを `h plugins remove hermes-irodori-talk` で取り除きます。設定が消える場合があるので、残す項目は先に記録します。別置きの `STATE` はそのままです。検証済みの新しい `PIN` で [無効インストール](#プラグインを無効のまま配置する)をやり直し、使う設定だけを復元します（`runtime_enabled` とプラットフォームはまだ `false`）。古い設定ファイル全体でプロファイルを上書きしません。
4. 新版の `--check` と同意の取り直しを経て起動します。資材に差分があるなら再取得と永続データの変更を個別に確認します。未検証の新版に旧版の資材を兼用させないでください。
5. 切り戻すときは停止して同じ入れ替え手順を旧 `PIN` で行い、旧版の設定と対応する資材を使います。新版で変更した資材や状態は、旧版に対応するバックアップから必要分だけ戻します。同意がない場合は無効のままにします。
