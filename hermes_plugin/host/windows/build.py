"""セットアップが使うホストの要件とビルド環境。コンパイラーは Visual C++ (x64)。"""
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

BUILD_TOOLS = ("git", "cmake", "ninja", "ctest", "cl")
VULKAN_TOOLS = ()  # シェーダーはコンパイル済みの DLL に含まれる
# DLL は同じディレクトリの依存先を自動で見つけるので、検索先の指定は要らない。
CMAKE_FLAGS = ()
MAX_PATH = 259


def unsupported_reason():
    """このホストで資材を準備できない理由。準備できるなら None。"""
    if sys.platform != "win32" or sysconfig.get_platform() != "win-amd64":
        return "native setup on Windows supports x64 CPython only"
    return None


def path_problem(state, destinations):
    """状態ディレクトリの場所のせいで準備できない理由。問題がなければ None。"""
    if "\\windowsapps\\" in f"{sys.base_prefix}\\".lower():
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        for root in (local, Path(os.environ.get("APPDATA", ""))):
            if root.is_absolute() and state.is_relative_to(root) and not state.is_relative_to(local / "Temp"):
                return ("Microsoft Store Python redirects writes under AppData to a private copy that Gateway cannot see; "
                        "run setup with CPython from python.org or uv")
    longest = max(map(str, destinations), key=len)
    if len(longest) > MAX_PATH:
        return f"--state-dir is {len(longest) - MAX_PATH} characters too long for the Windows path limit: {longest}"
    return None


def _visual_studio():
    """最新の Visual Studio の (vcvars64.bat, 同梱 CMake のフォルダー)。プロセスは起動しない。"""
    found = []
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        if base := os.environ.get(variable):
            found += Path(base, "Microsoft Visual Studio").glob("*/*/VC/Auxiliary/Build/vcvars64.bat")
    if not found:
        return None, None
    # フォルダー名は 2022 までは年、以降は 18 のような製品版。
    def version(path):
        name = path.parents[4].name
        number = int(name) if name.isdigit() else 0
        return {2017: 15, 2019: 16, 2022: 17}.get(number, number)
    script = max(found, key=version)
    return script, script.parents[3] / "Common7/IDE/CommonExtensions/Microsoft/CMake"


def _search_path(env):
    """PATH に無くても使える、Visual Studio 同梱の CMake と Ninja を後ろに足す。"""
    parts = [env.get("PATH", "")]
    if (bundled := _visual_studio()[1]) is not None:
        parts += [str(bundled / "CMake/bin"), str(bundled / "Ninja")]
    return os.pathsep.join(filter(None, parts))


def missing_tools(tools):
    path = _search_path(os.environ)
    return [tool for tool in tools if not shutil.which(tool, path=path)
            and not (tool == "cl" and _visual_studio()[0] is not None)]


def build_env(env):
    """Visual C++ を使える環境変数を返す。開発者用プロンプトから起動されていれば、その設定を使う。"""
    env = {key.upper(): value for key, value in env.items()}
    if not shutil.which("cl", path=env.get("PATH", "")):
        script, _ = _visual_studio()
        # /u で環境変数を UTF-16 のまま受け取る。
        command = f'"{Path(os.environ["SystemRoot"], "System32/cmd.exe")}" /d /u /s /c ""{script}" >nul && set"'
        output = subprocess.run(command, env=env, check=True, capture_output=True, timeout=300).stdout.decode("utf-16-le")
        env = {key.upper(): value for key, _, value in (line.partition("=") for line in output.splitlines()) if key}
    env["PATH"] = _search_path(env)
    # PATH に GCC などがあっても Visual C++ を選ばせる。/Brepro は、同じ入力から同じ DLL を作るため。
    return {**env, "CC": "cl", "CXX": "cl", "CL": "/Brepro", "LINK": "/Brepro"}


def command(args, env):
    """CreateProcess は子の PATH を探さないので、渡す環境変数から実行ファイルを決める。"""
    if env is None:
        return args
    path = next((value for key, value in env.items() if key.upper() == "PATH"), "")
    return [shutil.which(str(args[0]), path=path) or args[0], *args[1:]]


def import_libraries(source, output, env):
    """DLL の公開シンボルから、shim のリンクに使う .lib を作る。"""
    output.mkdir()
    for name in ("llama", "mtmd", "ggml", "ggml-base"):
        dump = subprocess.run(command(["dumpbin", "/nologo", "/exports", source / f"{name}.dll"], env), env=env,
                              check=True, capture_output=True, timeout=120).stdout.decode("ascii", "replace")
        # 序数、ヒント、RVA、名前の行。見出しは表示言語で変わりうるので頼らない。
        symbols = re.findall(r"(?m)^\s+\d+\s+[0-9A-F]+\s+[0-9A-F]{8}\s+(\S+)", dump)
        if not symbols:
            raise OSError(f"no exported symbols found in {name}.dll")
        definition = output / f"{name}.def"
        definition.write_text("\n".join((f"LIBRARY {name}.dll", "EXPORTS", *symbols, "")), encoding="ascii")
        subprocess.run(command(["lib", "/nologo", "/machine:x64", f"/def:{definition}", f"/out:{output / name}.lib"], env),
                       env=env, check=True, stdout=subprocess.DEVNULL, timeout=120)


def with_library_path(env, directory):
    return {**env, "PATH": f"{directory}{os.pathsep}{env.get('PATH', '')}"}


def without_library_env(env):
    """ctypes は PATH から依存先を探さないので、除くものはない。"""
    return env


def is_venv_link(_venv, _path):
    return False
