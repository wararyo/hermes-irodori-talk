# ネイティブ実行の上流とセットアップ

対象は **Linux x86_64、glibc 2.34 以降、標準の CPython 3.12–3.14**（`venv` / `ensurepip` 付き。free-threaded 版を除く）。Gateway の Python 環境とは分離する。Vulkan 版が通常の構成。CPU 版はモデルなしのビルド・ABI 検証用で、実通話の対応を意味しない。Docker や Torch は使わず、システムパッケージを自動インストールしない。Windows x64 は[資材の準備だけ](#windows-x64)に対応し、常駐はまだできない。

## 準備コマンド

`STATE` には対象プラグインの `ctx.state.data_dir` の絶対パスを指定する。プロファイル名を元に推測せず、Gateway と同じユーザーで実行する。シンボリックリンクを含むパスやプラグインのソースディレクトリ内は指定しない。準備中は対象ランタイムを停止しておく。

```sh
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --check
```

`--check` はネットワーク・書き込み・子プロセス起動なし。OS、空き容量、ビルド用コマンドの有無、`/dev/dri/renderD*` の実効読み書き権限、資材の配置・権限・整合性を表示する。GPU デバイスは開かない。ビルド済みならビルド用コマンドの不足だけで失敗にはしない。大きなファイルも SHA-256 を読み直すため、キャッシュ済み環境では時間がかかる。終了コードは `0` が資材とデバイス権限の確認通過、`1` が不足・不一致・非対応環境または処理失敗、`2` が引数エラー。`0` でも Vulkan ドライバーの動作、システム共有ライブラリー、通話までは保証しない。

提供元、容量、モデルの利用条件を確認し、同意した操作だけを `--apply` に付ける。各操作は別々にも実行でき、`--apply` だけでは何も取得しない。

```sh
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --install-python
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --build-native
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-runtime
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --apply --download-models
python3 -B scripts/setup_runtime.py --state-dir "$STATE" --check
```

- `--install-python`: PyPI の固定版 wheel を専用 venv へ。`--build-native`: GitHub から固定ソースを取得し、コンパイル、モデル不要の CTest、shim ABI チェックを行う。`--jobs` は既定 4（1–32）。標準のビルドでは Git / CMake 3.22.1 以上 / Ninja / CTest / C・C++ コンパイラー / `glslc` / Vulkan 開発用ヘッダー・ライブラリーが必要。実行時は Vulkan ローダー (`libvulkan.so.1`) と GPU に合う ICD/ドライバーも必要。UID・GID・render ノード番号は固定しない。ビルド自体は render ノードを必要としない。
- `--download-runtime`: speech.cpp の配布 ZIP。`--download-models`: Hugging Face の必須 GGUF 3 本。SenseVoice ASR は既定で入れます。既定の手順では `--download-models --with-asr` と `--install-python --with-asr` を使い、`--check --with-asr` で両方を検査します。入れない場合は `--with-asr` を外します。`--with-asr` 単独ではダウンロードしません。
- `--apply` は選択範囲だけを検証するので、終了コード `0` は起動可能の意味ではない。いずれの操作も Gateway 設定、プラグインの有効化、GPU 常駐、待受、Hermes プロファイル、音声見本には触れない。常駐の同意は別に取る。
- 中断したファイルは `.part` から再開する。同じコマンドを再実行する。HTTP Range が無視された場合は先頭から取得し、サイズ・SHA-256 検証後にのみ最終名へ更新する。上流が Range を恒常的に拒否する場合は、実行を止めて該当ファイルの `.part` だけを除き、最初から再取得する。破損済みの完成品は正常な代替を取得できるまで置き換えない。ZIP/TAR からは決められた通常ファイルだけを展開する。同じ状態ディレクトリへの同時準備を拒否し、インストール済みで検証に通った資材は再取得・再ビルドしない。`runtime/downloads/` に小さい配布アーカイブを残すので、展開済みファイルの破損時に再利用できる。

### 配置と起動側の契約

```text
<state>/runtime/venv/bin/python
<state>/runtime/bin/{speech,libspeech.so.4}
<state>/runtime/lib/{libduplex.so,libllama.so*,libmtmd.so*,libggml*.so*}
<state>/models/gemma-4-E4B-it/{gemma-4-E4B-it-Q4_0.gguf,mmproj-gemma-4-E4B-it-BF16.gguf}
<state>/models/speech/sakasegawa--Irodori-TTS-v5-Small-PDD-2step-GGUF/<sha256>/Irodori-TTS-1.3B-PDD-2step-v5-F16.gguf
<state>/models/sensevoice/{model.int8.onnx,tokens.txt}  # 任意
```

llama の backend ディレクトリは `<state>/runtime/lib`。共有ライブラリーの SONAME 名を同じディレクトリに置き、`$ORIGIN` の RUNPATH を使う。speech は `SPEECH_MODEL_DIR=<state>/models/speech`（絶対パス）、`SPEECH_NO_UPDATE_CHECK=1`、モデル名 **`irodori-tts-v5-pdd2:f16`**、`--codec-decoder w384-48k`。修飾子なしの `irodori-tts-v5-pdd2` は **Q8_0** を選び、未取得なら speech.cpp が暗黙に取りに行く。`SPEECH_NO_UPDATE_CHECK` は更新確認だけを止めるため、起動前に必ず F16 のキャッシュ不足を検知して停止する。旧コンテナーのモデルやユーザー状態からは自動移行しない。

## Windows x64

`scripts/setup_runtime.py` の各操作は Windows でも同じ引数で使える。導入から起動までの流れは [Windows の導入手順](operations.md#windows)。

```powershell
py -3.13 -B scripts/setup_runtime.py --state-dir "$STATE" --check
```

- **Python**: python.org か uv の x64 版 CPython 3.12–3.14。Microsoft Store 版は AppData への書き込みを専用の場所へ転送するため、`STATE` が AppData にあると拒否する。
- **ネイティブライブラリー**: llama.cpp は、固定ソースと同じコミットの公式ビルド `llama-b13642-bin-win-vulkan-x64.zip`（31,158,122 bytes、MIT。同梱の `libomp.dll` は LLVM のライセンス）を使う。`duplex.dll` は、固定ソースからビルドした配布物（49,540 bytes）を使う。どちらも `--download-runtime` が取得するので、コンパイラーは要らない。
- **自分でビルドする場合**（`--build-native`）: Visual Studio 2022 以降、または Build Tools の C++ ツール（同梱の CMake / Ninja を使える）と Git。Vulkan SDK は要らない。`vcvars64.bat` は自動で読み込む。開発者用プロンプトから実行した場合はその設定を使う。
- **実行時**: Visual C++ 再頒布可能パッケージ（x64）。
- **GPU**: `vulkan-1.dll` と、ディスプレイドライバーが登録した Vulkan ドライバーの有無を確認する。speech.cpp の Windows 版は Vulkan 版だけなので、`--backend cpu` は選べない。
- **権限**: `STATE` とその中身は、所有者と書き込み権が実行ユーザー・SYSTEM・Administrators に限られている必要がある。新しく作るフォルダーは継承を切って作る（Python 3.12.4 以降）。既存のフォルダーで拒否されたら、`icacls` でほかのユーザーの書き込み権を確認する。
- **パスの長さ**: 音声モデルのパスが長いため、`STATE` はおよそ 85 文字までにする。超える場合は準備を始める前に止まる。

配置は次のとおり。モデルは Linux と同じ。

```text
<state>/runtime/venv/Scripts/python.exe
<state>/runtime/bin/{speech.exe,ggml*.dll}
<state>/runtime/lib/{duplex.dll,llama.dll,mtmd.dll,ggml*.dll,libomp.dll}
```

### 常駐の仕組み

保証する内容は Linux と同じで、使う OS の機能が違う。

- **親の終了**: ランチャーは子を一時停止状態で起動し、ジョブオブジェクトに入れてから動かす。ランチャーがどう終わっても、カーネルが子孫をすべて終了させる。Gateway の終了は、ループバックのソケットの切断で知る。
- **venv の `python.exe`**: 本物の Python を別のプロセスとして起動し、それがジョブから外れることがある。ランチャーは、子の Python を直接起動する。
- **ポート**: `SO_EXCLUSIVEADDRUSE` で確保する。`SO_REUSEADDR` は、使用中のポートを重ねて確保できてしまうため使わない。待受の持ち主は `GetExtendedTcpTable` で確かめる。確保できないとき、動いているプロセスの待受が見つかれば設定の競合として止まり、見つからなければ一時的な失敗として間隔を空けて再試行する。OS が予約した範囲のポートを設定した場合も再試行を続けるので、ログに `temporarily unavailable` が繰り返し出たらポートを変える。
- **停止**: 子に穏やかな終了を求める手段がないため、すぐに強制終了する。
- **Gateway の制御チャネル**: Hermes が `HERMES_HOME` ごとに作る名前付きパイプを使う。要求を送る前に、相手のプロセスが同じユーザーで、こちらより高い権限（管理者）で動いていないことを確かめる。
- **トークン、ログ、ロック**: 本人・SYSTEM・Administrators だけが読み書きできる ACL を付けて作る。ほかのユーザーが読める既存のファイルは使わない。

### `duplex.dll` の配布物を更新する

1. GitHub Actions の `duplex.dll (Windows)` を `publish` 付きで手動実行する。固定ソースからビルドし、CTest と ABI の確認を通したうえで、Release の**下書き**を作る。
2. 下書きの ZIP の中身（`duplex.dll`、`LICENSE.txt`、`SOURCE.txt`）を確認して公開する。公開後のファイルは差し替えない。同じ revision を作り直すときは `scripts/package_shim_windows.py` の `BUILD` を増やす。
3. 実行結果にある `[artifact.duplex_windows]` を `runtime/artifacts.toml` に加え、別の PC の `--apply --download-runtime` で確かめる。

同じツールチェーンなら、別の場所でビルドしても同じハッシュになる。Visual C++ の版が違えばハッシュも変わる。

## 固定版・サイズ・ライセンス

機械可読な URL・バイト数・SHA-256 は [`runtime/artifacts.toml`](../runtime/artifacts.toml)。実行ファイル、wheel、重み、上流ソースはリポジトリに同梱しない。再配布するのは、GitHub Releases に置く Windows 用の `duplex.dll` だけ。コードとモデルの条件は別であり、再配布や商用利用時は各固定版の条件・表示義務を確認する。

| 資材 | 取得版 / 配布名 | bytes | 上流の表示・条件 |
| --- | --- | ---: | --- |
| llama.cpp | [`ggml-org/llama.cpp@b580dc116e822c85138c7dfcfc396ec60645cb23`](https://github.com/ggml-org/llama.cpp/tree/b580dc116e822c85138c7dfcfc396ec60645cb23) | ソース | MIT |
| duplex.cpp | [`pic-jpn/duplex.cpp@e377b7b9acc23400eaf98072641b19a3e0c40d5b`](https://github.com/pic-jpn/duplex.cpp/tree/e377b7b9acc23400eaf98072641b19a3e0c40d5b) | ソース | MIT。`libduplex` C shim ABI 1。DuplexKit ではない。 |
| speech.cpp | [v0.20.0](https://github.com/nyosegawa/speech.cpp/releases/tag/v0.20.0) (`f1e4765a8d2d4c73f5393df331561af8be32b3f4`), `speech-0.20.0-linux-x64-vulkan.zip` | 33,623,729 | 上流ソース MIT。アセットの SHA-256 は固定値と GitHub Release の値が一致。 |
| speech.cpp CPU（検証用） | 同版 `speech-0.20.0-linux-x64-cpu.zip` | 7,381,692 | 同上 |
| speech.cpp Windows | 同版 `speech-0.20.0-windows-x64-vulkan.zip` | 21,198,547 | 同上 |
| Gemma 4 E4B | [`ggml-org/gemma-4-E4B-it-GGUF@8903cb408c7df39cde2ed15fac397e6d7be92951`](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF/tree/8903cb408c7df39cde2ed15fac397e6d7be92951), `gemma-4-E4B-it-Q4_0.gguf` | 4,590,807,392 | カード表示 Apache-2.0。元モデルは [Google Gemma 4 E4B IT](https://huggingface.co/google/gemma-4-E4B-it)。 |
| Gemma 音声・画像プロジェクター | 同リポジトリ・同 revision、`mmproj-gemma-4-E4B-it-BF16.gguf` | 991,552,288 | 同上 |
| Irodori-TTS | [`sakasegawa/Irodori-TTS-v5-Small-PDD-2step-GGUF@e74afc94f947742e59ffbbcd85f5ce6c851b72a5`](https://huggingface.co/sakasegawa/Irodori-TTS-v5-Small-PDD-2step-GGUF/tree/e74afc94f947742e59ffbbcd85f5ce6c851b72a5), `Irodori-TTS-1.3B-PDD-2step-v5-F16.gguf` | 2,849,159,488 | カード表示 MIT。上流の [DeNA PDD 2-step モデル](https://huggingface.co/dena-ai/Irodori-TTS-v5-Small-PDD-2step/tree/13233a00063cfd5fd7b8252fcc9a489771fba70e) も MIT。無断の声の模倣など元の利用上の注意を守る。 |
| TTS コーデック | GGUF に埋め込み済みの `w384-48k` を使う | 追加なし | [当該 GGUF のメタデータ](https://huggingface.co/sakasegawa/Irodori-TTS-v5-Small-PDD-2step-GGUF/blob/e74afc94f947742e59ffbbcd85f5ce6c851b72a5/Irodori-TTS-1.3B-PDD-2step-v5-F16.gguf.json) に選択肢を記載。別のコーデック資材は取得しない。 |
| SenseVoice（任意） | [sherpa-onnx `asr-models`](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models), `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2` | 163,002,883 | 重みは [FunASR Model Open Source License Agreement v1.1](https://github.com/modelscope/FunASR/blob/414a50e35713c11d500c0dfe38741a028a8dfab3/MODEL_LICENSE)。[元モデルの条件・表示例](https://github.com/QwenAudio/SenseVoice/blob/995f3f014d60436dd3f0272b1cad4daa6a46d35c/MODEL_LICENSE.md) も参照。 |
| Python | [`requirements-linux.txt`](../runtime/requirements-linux.txt)、任意の [`requirements-sensevoice-linux.txt`](../runtime/requirements-sensevoice-linux.txt) | Python 版で異なる | aiohttp は Apache-2.0 / MIT、NumPy は BSD-3-Clause（wheel 内に他のライセンス表示あり）、sherpa-onnx / sherpa-onnx-core は Apache-2.0。詳細は各 wheel の `dist-info`。 |

必須 GGUF は合計 **8,431,519,168 bytes**。通常の Vulkan ZIP と必須 GGUF の計 **8,465,142,897 bytes**、SenseVoice も含めると **8,628,145,780 bytes**（ソースと Python wheel は別）。作業用のビルド・展開・venv を含めて初回は **14 GiB 以上**の空きを目安とする。見積りは中断ファイルを先頭から取り直す場合も含む。VRAM・共有メモリーは別で、この工程では未計測。

## 検証範囲

- 固定ソースの CMake 引数は従来の Vulkan ビルドと同じく Release/Ninja、共有ライブラリー、`GGML_NATIVE=OFF`、`GGML_VULKAN=ON`、llama のテスト・例・サーバーを無効、ツールを有効とし、`llama` / `mtmd` / `llama-bench` をビルドする。duplex 側は `LLAMA_CPP_DIR` と `LLAMA_BUILD_DIR` を明示して `DUPLEX_BUILD_TESTS=ON`。ネイティブ準備ではさらに相対 RUNPATH を指定し、アプリで使わない llama の HTTPS 対応 (`LLAMA_OPENSSL`) を無効化する。
- この固定版の組み合わせを、隔離ディレクトリの CMake 4.5.2 / Ninja 1.13.2 で `--apply --backend cpu --build-native --download-runtime` した。`duplex_api_contract` と `duplex_kv_state_fuzz` は **2/2 通過**。インストール先から `LD_LIBRARY_PATH` なしで `libduplex.so` をロードでき、`duplex_kv_api_version() == 1` を確認した。CPU 版 speech のカタログが F16 のキャッシュパス・サイズ・SHA-256 と一致することも確認した。CPU 検証には通常の Vulkan 用とは異なる `--state-dir` を使う。
- Vulkan 版 speech の配布 ZIP を取得し、ハッシュ・展開・再実行の検証を行った（実行なし）。CPython 3.12 と 3.14 の隔離 venv で、任意の sherpa-onnx を含め wheel を導入・import した。テストでは小さな ZIP/TAR・途中切断・Range 再開・破損・パス検査を使用した。
- 確認ホストの起動ユーザーからは render ノードへの実効アクセスがなく、Vulkan 開発用ライブラリーも未導入。Vulkan 版 llama/shim のビルド・GPU 認識、モデルの実ロード、実合成・通話・委譲は未検証。実モデルはダウンロードしていない。
