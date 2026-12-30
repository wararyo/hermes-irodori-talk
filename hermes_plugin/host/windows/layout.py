"""Windows 版の資材のファイル名と配置。パスは状態ディレクトリからの相対で、区切りは / に統一する。"""
import os

SHIM = "duplex.dll"
# llama.cpp は固定ソースと同じコミットの公式ビルド (b13642) を使う。shim は、固定版が artifacts.toml にあれば
# それを取得し、なければビルドする。
# ggml は CPU に合う ggml-cpu-*.dll を実行時に選ぶため、すべて置く。
LLAMA_ARTIFACT = "llama_windows_vulkan"
SHIM_ARTIFACT = "duplex_windows"
LLAMA_LIBRARIES = ("llama.dll", "mtmd.dll", "ggml.dll", "ggml-base.dll", "libomp.dll", *(
    f"ggml-cpu-{cpu}.dll" for cpu in ("alderlake", "cannonlake", "cascadelake", "cooperlake", "haswell", "icelake", "ivybridge",
                                      "piledriver", "sandybridge", "sapphirerapids", "skylakex", "sse42", "x64", "zen4")))
NATIVE_RECIPE = "windows-1"
LIBRARIES = (SHIM, *LLAMA_LIBRARIES)
VULKAN_LIBRARY = "ggml-vulkan.dll"
VULKAN_LOADER = "vulkan-1.dll"
SPEECH = "runtime/bin/speech.exe"
SPEECH_FILES = {name: (f"runtime/bin/{name}", 0o755 if name.endswith(".exe") else 0o644) for name in (
    "speech.exe", "ggml.dll", "ggml-base.dll", "ggml-vulkan.dll",
    *(f"ggml-cpu-{cpu}.dll" for cpu in ("alderlake", "cannonlake", "cascadelake", "haswell", "icelake",
                                        "sandybridge", "skylakex", "sse42", "x64")))}
# speech.cpp の Windows 版は Vulkan 版だけが配布されている。
SPEECH_ARTIFACTS = {"vulkan": "speech_windows_vulkan"}
PYTHON = "runtime/venv/Scripts/python.exe"
# リポジトリのルートからの相対。固定版は Linux と同じ。
CORE_REQUIREMENTS = "runtime/requirements-linux.txt"
ASR_REQUIREMENTS = "runtime/requirements-sensevoice-linux.txt"
NO_COMMANDS = ""
COMMAND_PATH = ""
# CreateProcess は PATH が空でも System32 の curl.exe を見つける。つながらないプロキシを指定して通信させない。
NO_DOWNLOADS = {name: "http://127.0.0.1:1" for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")} | {"NO_PROXY": ""}


def system_env():
    """親の環境変数を引き継がない子にも、OS が必要とするもの。SystemRoot がないと Winsock を使えない。"""
    return {"SYSTEMROOT": os.environ["SYSTEMROOT"]}


def library_path(_relative):
    """置くライブラリは LIBRARIES で決まっているので、ほかは認めない。"""
    return None


def is_shared_library(name):
    return name.lower().endswith(".dll")


def site_packages(_version):
    return "runtime/venv/Lib/site-packages"


def library_env(directory):
    return {"PATH": str(directory)}
