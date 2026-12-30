"""セットアップが使うホストの要件とビルド設定。"""
import os
import platform
import sys

BUILD_TOOLS = ("git", "cmake", "ninja", "ctest", "cc", "c++")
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


def without_library_env(env):
    """ライブラリの検索先を変える環境変数を除く。"""
    return {key: value for key, value in env.items() if not key.startswith("LD_")}


def is_venv_link(venv, path):
    """venv 自身が作る symlink か。"""
    return path == venv / "lib64" and os.readlink(path) == "lib"
