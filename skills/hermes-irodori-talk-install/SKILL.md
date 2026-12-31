---
name: hermes-irodori-talk-install
description: Use when asked to install wararyo/hermes-irodori-talk. 導入可否の調査、条件確認、同意取得、導入、完了報告までをこのファイルだけで行う。
version: 0.3.1
author: Hermes Irodori Talk contributors
license: MIT
metadata:
  hermes:
    tags: [hermes, voice, onboarding]
    related_skills: []
---

# Hermes Irodori Talk 導入

「GitHubの wararyo/hermes-irodori-talk を使いたい」と頼まれたときに使う。最初の返事でインストールや起動を始めず、下の順に、調査→条件確認→同意→導入→報告を進める。各段階で問題があれば、その時点で理由を伝えて止まる。

対象は **Linux x86_64** と **Windows x64** の Hermes ホストです。macOS / ARM は未対応です。Windows では、各手順の「Windows の場合」を優先します。

## 1. 導入可能かどうか調べる

次を確認し、満たさない項目があれば「導入できない理由」を具体的に伝えて止まります。

- **OS・CPU・glibc**：`uname -s` が `Linux`、`uname -m` が `x86_64`、`ldd --version` の glibc が 2.34 以上。
- **Python**：`python3 --version` が 3.12〜3.14（`venv` / `ensurepip` 付き。free-threaded 版を除く）。
- **空き容量**：状態領域を置くディスク（既定はプロファイルホーム側）に **14 GiB 以上**の空き。必須モデル GGUF は 8,431,519,168 bytes、配布 ZIP と既定で入れる SenseVoice ASR 込みで約 8.63 GB。ビルド用の一時ファイルが別に要ります。`df -h` で確認します。
- **空き RAM**：`free -h` の available を確認します。モデル重みの合計が約 8.4 GB のため、available がそれを下回る場合は導入不可の目安として止め、理由を伝えます（目安であり、実使用量は保証しません）。
- **ビルド環境**：Git、CMake 3.22.1 以上、Ninja、CTest、C/C++ コンパイラー、`glslc`、Vulkan 開発用ヘッダー／ライブラリー、実行時の Vulkan ローダー (`libvulkan.so.1`) と GPU 用 ICD／ドライバー。不足していれば、揃える手段を確認してから進みます（資材準備の `--check` が自動で表示します）。

**Windows の場合**は、上の代わりに次を確認します。ビルド環境は要りません。

Windows の Hermes の端末は、PowerShell ではなく **Git Bash** です。このスキルの Windows 用コマンドも Git Bash で書いています。`No shell found` と出て端末のコマンドを実行できない場合は、Hermes が使う bash がありません。利用者に、PowerShell で `hermes pm install` を実行するか、Hermes を入れ直すよう案内して止まります。

コマンドを書くときは、次の点に注意します。

- PowerShell のコマンドは直接書かず、`powershell -NoProfile -Command '...'` で呼びます。**外側は必ずシングルクォート**にします。ダブルクォートでは `$_` や `$env:` を Bash が先に展開して壊れます。
- `git -C` などの Windows のプログラムやファイル読み取りツールに渡すパスは、`/c/Users/...` ではなく `C:/Users/...` の形にします。Hermes は Git Bash のパスの自動変換を無効にしています。`cygpath -m` で変換できます。
- Windows のプログラムの出力は行末に `\r` が付きます。変数に入れるときは `tr -d '\r'` で取り除きます。

```sh
powershell -NoProfile -Command '$env:PROCESSOR_ARCHITECTURE'
PY=python3   # 条件に合わなければ、使う python.exe の絶対パスに変える
"$PY" -c 'import sys, venv, ensurepip; print(sys.version); print(sys.base_prefix)'
df -h "$(cygpath -u "$LOCALAPPDATA")"
powershell -NoProfile -Command '(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory'
powershell -NoProfile -Command 'Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion | Format-Table -AutoSize'
```

- **OS・CPU**：`PROCESSOR_ARCHITECTURE` が `AMD64`。
- **Python**：python.org か uv の x64 版 3.12〜3.14。`sys.base_prefix` に `WindowsApps` が含まれれば Microsoft Store 版なので使えません。別の Python を入れてよいか確認します。
- **空き容量**：保存先のドライブに 14 GiB 以上。
- **空き RAM**：`FreePhysicalMemory`（KB）が、モデル重みの約 8.4 GB を下回れば止めて伝えます。
- **権限**：Gateway と準備のどちらも、管理者に昇格せずに動かします。
- **GPU**：Vulkan に対応したディスプレイドライバー。CPU だけの構成は選べません。

すべて満たせば次へ進みます。

## 2. 導入条件を確認する

- **別端末アクセスの手段**：会話画面は `127.0.0.1` だけで待ち受けるため、そのままでは**ホスト上のブラウザからしか開けません**。同じ LAN の端末から `http://<ホストの LAN IP>:18765` を開いてもつながらず、ブラウザのマイクにも HTTPS が必要です。スマートフォン等で使うには、アクセスを制限した HTTPS が要ります。Tailscale Serve か、Cloudflare Access などの認証を付けた Cloudflare Tunnel を使えるか確認し、次の確認事項に含めます。公衆インターネットへの直公開、内部ポートの転送はしません。
- **GPU の可否**：Vulkan が使える GPU と `/dev/dri/renderD*` への実行ユーザーの権限があるかを確認します（資材準備の `--check` が表示し、GPU デバイス自体は開きません）。使えなければ **CPU 構成**で進めます。その場合もビルドは可能ですが、レイテンシーが大きくなり実用性は未検証であることを伝えます。
- **人格（SOUL.md）**：対象プロファイルの `SOUL.md` を読みます。
  - Hermes の初期設定、またはそれにほとんど近い内容であれば、同梱サンプルの **「音梨みずは」**（人格文・声・10種の表情を同梱）での利用を案内します。表示名 `name` を「音梨みずは」にし、声と表情は同梱素材を既定で使います。
  - それ以外の場合、またはユーザーから人格の指定を受けている場合は、その人格での使用を案内します。`SOUL.md` 自体は上書き・追記・移行しません。声の会話側の人格は設定 `name` / `persona` で指定します。
- **みずは以外の場合の素材**：表情画像と音声データがあるかを確認します。
  - 表情は状態領域の `STATE/faces/` に `neutral.png` 等（WebP / PNG / JPEG）を置きます。表情はすべて任意で、足りないものは `neutral` で代用します。画像が1枚も無ければ水面の表示になります（人格だけ設定して画像を持たない場合もその表示です）。同梱の表情を使わず水面表示にしたい場合は、空の `faces` ディレクトリを作成します。
  - 音声は、本人の許可を得た WAV または対応する `voice.gguf` の絶対パスを `voice_sample` に設定します。**実在の人の声を、その人の許可なく使用しないよう案内します。** 素材が無く、既定声・同梱みずはでよい場合はその確認を取ります。
- **会話モデル**：利用可能な設定済みモデルのうち、可能な限りレイテンシーの低いものを選びます。2026-12-30 時点の推奨は OpenRouter の `deepseek/deepseek-v4.1-flash-1214` です。既存の設定で十分に速いものがあれば、変更せずそれを使います。

## 3. 確認すべき事項をユーザーに確認する

導入前にまとめて確認し、同意を得てから次へ進みます。

- モデル等（必須 GGUF 3本、SenseVoice ASR、配布 ZIP、wheel、ビルド用ソース）をダウンロードしてよいか
- Hermes を起動している間、一定の VRAM または RAM を使い続けることになるが構わないか（待機時・ピーク時の使用量は未計測であることも伝えます）
- 人格について：既定の「音梨みずは」でよいか、別の人格／アバター画像や音声データを使うか
- どこから使うか：「このホストのブラウザだけ」か「スマートフォン等の別端末からも（アクセスを制限した HTTPS の設定が必要）」。「LAN 内のみ」は選択肢に出しません
- 使用するモデルが従量課金制の場合、料金が発生すること（多くの場合、1会話あたり 0.2 円程度が目安）

## 4. 導入

### 4.1 版の固定

Release `0.2.1` の対象コミットを解決し、完全な40桁の SHA-1 を `PIN` にします。

```sh
git ls-remote https://github.com/wararyo/hermes-irodori-talk.git 'refs/tags/0.2.1^{}'
```

（注釈付きタグでなければ `refs/tags/0.2.1` の行を使います。）`main` やタグ名、短縮 ID を `--ref` に使ってはいけません。

### 4.2 プラグインを無効のまま配置する

対象プロファイルを `PROFILE` とし、Gateway ホストの端末で実行します。

```sh
h() { hermes -p "$PROFILE" "$@"; }
h --version
h config path
h plugins install --help
h plugins install --ref "$PIN" --no-enable --no-deps wararyo/hermes-irodori-talk
h plugins list --user --json
```

`hermes-irodori-talk` が `not enabled` で表示され、版と pin が一致することを確認します。スキャンで止まったら報告し、迂回するオプションは使いません。

### 4.3 データの保存先（STATE）を解決する

推測で決めず、実際の `ctx.state.data_dir` を解決します。`SOURCE` は `h --version` の `Install directory:` に表示される Hermes 本体のディレクトリです。

```sh
CONFIG=$(h config path)
PROFILE_HOME=$(dirname "$CONFIG")
PLUGIN_DIR="$PROFILE_HOME/plugins/hermes-irodori-talk"
git -C "$PLUGIN_DIR" rev-parse HEAD   # PIN と一致すること
HERMES_PY=$(hermes --print-runtime-command | python3 -c 'import json, sys; print(json.load(sys.stdin)[0])')
STATE=$(HERMES_HOME="$PROFILE_HOME" "$HERMES_PY" -I -B - "$SOURCE" <<'PY'
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hermes_bootstrap
from hermes_constants import get_hermes_home
from hermes_cli.plugins import PluginContext, PluginManager
from hermes_cli.plugins_discovery import scan_directory
home = get_hermes_home()
assert home == Path(os.environ.get("HERMES_HOME", ""))
[manifest] = [m for m in scan_directory(home / "plugins", "user") if m.name == "hermes-irodori-talk"]
ctx = PluginContext(manifest, PluginManager())
assert ctx.plugin_id == "hermes-irodori-talk"
if ctx.get_config("state_dir", ""):
    raise SystemExit("state_dir override is configured; review it first")
state = ctx.state.data_dir
assert state.is_absolute() and state == state.resolve()
print(state)
PY
)
```

出力が得られず、または既存の `state_dir` 上書きがある場合は、データを勝手に移さず止めて確認します。

### 4.4 資材を準備する

Gateway と同じ OS ユーザーで実行します。`--check` は取得を行いません。

```sh
cd "$PLUGIN_DIR"
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --check
```

同意を得た操作だけを `--apply` 付きで順に実行します（中断した場合は同じコマンドの再実行で `.part` から再開されます）。

```sh
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --install-python --with-asr
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --build-native
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-runtime
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-models --with-asr
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --check --with-asr
```

SenseVoice ASR は既定で入れます（ブラウザの音声認識が使えない端末でも発話を文字起こしできるようにするため）。入れない場合は `--with-asr` を外しますが、その場合はブラウザ音声認識に頼る形になります。`--check` が終了コード `0` でも、ドライバーと音声合成の実動作は別に確認します。

**Windows の場合**、4.3 と 4.4 の代わりに次を Git Bash で実行します。`PROFILE`、`PIN`、`h` は 4.1 と 4.2、`PY` は 1 で決めたものです。既存の `state_dir` があれば、上書きせずに止めて確認します。

```sh
CONFIG=$(h config path | tr -d '\r')
PLUGIN_DIR="$(dirname "$(cygpath -m "$CONFIG")")/plugins/hermes-irodori-talk"   # C:/... の形
git -C "$PLUGIN_DIR" rev-parse HEAD   # PIN と一致すること
h config get plugins.entries.hermes-irodori-talk.settings.state_dir   # 未設定であること
STATE="$(cygpath -w "$LOCALAPPDATA")\\hermes-irodori-talk"   # 85 文字まで
h config set plugins.entries.hermes-irodori-talk.settings.state_dir "$STATE"
cd "$PLUGIN_DIR"
"$PY" -B scripts/setup_runtime.py --state-dir "$STATE" --check
```

`--build-native` は実行しません。同意を得た操作だけを順に実行します。

```sh
"$PY" -B scripts/setup_runtime.py --state-dir "$STATE" --apply --install-python --with-asr
"$PY" -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-runtime
"$PY" -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-models --with-asr
"$PY" -B scripts/setup_runtime.py --state-dir "$STATE" --check --with-asr
```

端末の呼び出しをまたぐと変数や関数は消えることがあります。その場合は、`h` や `STATE` などを毎回定義し直します。4.5 以降のコマンドは、そのまま Git Bash で使えます。PowerShell で実行する場合は、配置したプラグイン内の `docs/operations.md` の Windows の節を使います。

### 4.5 表情画像を作る（希望した場合）

ユーザーが画像生成ツールを用いて表情を生成することを望んでいる場合は、同一キャラクターの表情を各タグで生成し、`STATE/faces/<tag>.png` として保存します。タグは `neutral`、`happy`、`laugh`、`shy`、`surprised`、`sad`、`angry`、`thinking`、`troubled`、`sleepy` です（すべて任意で、足りないものは代用されます）。生成には本人の許諾のある素材のみを使い、非公開の画像を探したりコピーしたりしません。

### 4.6 設定と有効化

人格・声の設定は `plugins.entries.hermes-irodori-talk.settings` に入れます。みずは既定なら `name` を「音梨みずは」にし、声と表情は同梱素材を既定で使います（`voice_sample` を設定すればそちらが優先されます）。

```sh
h config set plugins.entries.hermes-irodori-talk.settings.name "音梨みずは"
# 必要に応じて persona / voice_sample を設定する
h plugins enable --no-allow-tool-override hermes-irodori-talk
# runtime_enabled を先に設定する。platforms は稼働中の Gateway に即時反映されることがあり、逆順だと起動しない
h config set plugins.entries.hermes-irodori-talk.settings.runtime_enabled true
h config set platforms.hermes-irodori-talk.enabled true
```

このプロファイルを配信する Gateway が無ければ別端末で `hermes -p "$PROFILE" gateway run` を案内します。稼働中の Gateway がある場合は二重起動しません。`platforms` の設定時に `Running gateway applied it now: started hermes-irodori-talk` と表示されれば反映済みで、再起動は不要です。表示されなければ再起動が必要です。

**Hermes の会話の中から Gateway を再起動しません。** この会話も同じ Gateway で動いているため、`gateway restart` は `Refusing to restart the gateway` と拒否されます。`--yes` を付けると会話ごと中断するので使いません。先に下の「platform の入れ直し」を試し、それでも反映されなければ、影響を伝えたうえで、利用者に Gateway の外の端末から所有プロファイルで再起動してもらいます。

platform の入れ直しは、会話を切らずに音声ランタイムだけを起動し直す方法です。ログが `connected (degraded)` のままで 3 つのポートがどれも開かないときや、起動後に設定を変えたときに使います。音声で通話中なら、終わってから実行します。

```sh
h config set platforms.hermes-irodori-talk.enabled false   # stopped hermes-irodori-talk と表示される
h config set platforms.hermes-irodori-talk.enabled true    # started hermes-irodori-talk と表示される
```

起動には時間がかかります。モデルを読み込むため、初回は1〜2分ほど待ちます（NVIDIA RTX A4000 を載せた Windows 機では、初回の読み込みに約41秒、2回目は約5秒かかりました。ストレージや GPU で変わります）。**読み込み中は、ポートが開いていても `/healthz` は応答せずタイムアウトします。** 故障ではないので、入れ直しや再起動をせずに待ちます。次は最長で約3分待つので、端末のタイムアウトを200秒以上にして実行します。

```sh
end=$((SECONDS + 180))
until curl --disable -fsS --max-time 5 http://127.0.0.1:18765/healthz; do
  [ "$SECONDS" -lt "$end" ] || { echo "まだ準備できていません"; break; }
  sleep 3
done
```

3分たっても準備できないときは、最後の curl のエラーで見分けます。

- **タイムアウト（28）**：まだ読み込み中です。`STATE/server.stderr.log` の末尾に、今回の起動分の `モデルの準備ができました` が出るまで待ちます（前回の起動分も残っています）。ランタイムは既定で最長15分（`startup_timeout`）待ちます。
- **接続できない（7）**：ランタイムが起動していません。`h logs gateway -n 100` で理由を確認し、上の「platform の入れ直し」を試します。

準備ができたら `/healthz` と `/api/info` を確認します（成功しても GPU・音声・委譲の実動作確認とは取り違えません）。

音声からの Hermes への委譲は、認証済みプロファイルで `approvals.single_query_mode` が `deny` の場合にのみ送られます。ブリッジにツールごとの例外はなく、人の承認が必要な操作は拒否されます。

## 5. 完了報告

- 固定した版と SHA、対象プロファイル、どの段階まで同意・確認できたかを伝えます。起動した場合は会話画面の URL、止め方、録音と外部送信の設定を伝えます。
- **Tailscale Serve を使う場合は、有効化コマンドの実行をお願いします。** ネットワーク設定は利用者自身の端末で実行してもらうのが原則です。案内するコマンドの例：`tailscale serve --bg http://127.0.0.1:18765`（実行後に表示される HTTPS URL がスマートフォン等からのアクセス先になります）。
- アクセスできる URL を案内します。ホスト上のブラウザでは `http://127.0.0.1:18765/`、別端末では設定した HTTPS の URL です。HTTPS を設定していなければ、別端末からは使えないことを伝えます。LAN IP の URL は案内しません。
- 止め方は次です（ブラウザを閉じるだけでは子プロセスは止まりません）。

```sh
h config set plugins.entries.hermes-irodori-talk.settings.runtime_enabled false
h config set platforms.hermes-irodori-talk.enabled false
```

報告にトークン、セッション内容、写真、録音は含めません。実行していない取得・起動・通話を「確認済み」と書かないでください。
