"""セットアップが使うホストの要件とビルド設定。"""
import os
import platform
import shutil
import sys

from .layout import library_env

BUILD_TOOLS = ("git", "cmake", "ninja", "ctest", "cc", "c++")
VULKAN_TOOLS = ("glslc",)
# ビルドしたライブラリが、同じディレクトリの依存先を見つけられるようにする。
CMAKE_FLAGS = ("-DCMAKE_BUILD_RPATH_USE_ORIGIN=ON", "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
               "-DCMAKE_INSTALL_RPATH=$ORIGIN")


def unsupported_reason():
    """このホストで資材を準備できない理由。準備できるなら None。"""
    libc = os.confstr("CS_GNU_LIBC_VERSION") if sys.platform == "linux" else None
    if platform.machine() != "x86_64" or not libc:
        return "native setup supports glibc Linux x86_64 only"
    if tuple(int(part) for part in libc.split()[-1].split(".")[:2]) < (2, 34):
        return "speech.cpp requires glibc 2.34 or later"
    return None


def path_problem(_state, _destinations):
    """状態ディレクトリの場所のせいで準備できない理由。問題がなければ None。"""
    return None


def missing_tools(tools):
    return [tool for tool in tools if not shutil.which(tool)]


def build_env(env):
    return env


def command(args, _env):
    return args


def with_library_path(env, directory):
    return {**env, **library_env(directory)}


def without_library_env(env):
    """ライブラリの検索先を変える環境変数を除く。"""
    return {key: value for key, value in env.items() if not key.startswith("LD_")}


def is_venv_link(venv, path):
    """venv 自身が作る symlink か。"""
    return path == venv / "lib64" and os.readlink(path) == "lib"
