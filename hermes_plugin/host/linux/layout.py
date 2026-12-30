"""Linux 版の資材のファイル名と配置。パスは状態ディレクトリからの相対。"""
import os
import re

SHIM = "libduplex.so"
LLAMA_ARTIFACT = SHIM_ARTIFACT = None  # 固定ソースからビルドする
NATIVE_RECIPE = 1
LIBRARIES = (SHIM, "libllama.so", "libmtmd.so", "libggml.so", "libggml-base.so", "libggml-cpu.so")
VULKAN_LIBRARY = "libggml-vulkan.so"
VULKAN_LOADER = "libvulkan.so.1"
SPEECH = "runtime/bin/speech"
SPEECH_FILES = {"speech": (SPEECH, 0o755), "libspeech.so.4": ("runtime/bin/libspeech.so.4", 0o644)}
SPEECH_ARTIFACTS = {"vulkan": "speech_vulkan", "cpu": "speech_cpu"}
PYTHON = "runtime/venv/bin/python"
# リポジトリのルートからの相対。
CORE_REQUIREMENTS = "runtime/requirements-linux.txt"
ASR_REQUIREMENTS = "runtime/requirements-sensevoice-linux.txt"
# コマンドを一つも見つけさせない PATH。
NO_COMMANDS = "/dev/null"
# ランチャーの PATH。
COMMAND_PATH = os.defpath
# speech.cpp に、モデルを勝手に取得させないための環境変数。PATH だけで足りる。
NO_DOWNLOADS = {}


def system_env():
    """親の環境変数を引き継がない子にも、OS が必要とするもの。"""
    return {}


def library_path(relative):
    return re.fullmatch(r"runtime/lib/(?:lib(?:llama|mtmd|ggml(?:-[a-z\d-]+)?))\.so(?:\.\d+)*", relative)


def is_shared_library(name):
    return re.search(r"\.so(?:\.|$)", name)


def site_packages(version):
    return f"runtime/venv/lib/python{version}/site-packages"


def library_env(directory):
    return {"LD_LIBRARY_PATH": str(directory)}
