#!/usr/bin/env python3
"""Prepare an isolated runtime; never run the voice server or alter Hermes settings."""

import argparse
import bz2
from contextlib import contextmanager, ExitStack
import csv
from dataclasses import dataclass, replace
import hashlib
from http.client import HTTPException
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ''):  # Also support direct invocation with -I.
    sys.path.insert(0, str(ROOT))
from hermes_plugin import runtime as contract
from hermes_plugin.host import build as host_build, files as host_files, layout as host_layout
from hermes_plugin.runtime import (ASR, ASR_FILES, ASR_MARKER, CORE, MODEL_KEYS, NATIVE_MARKER, PYTHON,
                                   SENSEVOICE_DIR, SPEECH_FILES, SPEECH_MARKER, access, library_path,
                                   native_files, requirements)
from hermes_plugin.settings import ConfigError

fsync_directory = host_files.fsync_directory

BLOCK = 1024 * 1024
SPEECH_UNPACKED = 128 * BLOCK
LLAMA_UNPACKED = 256 * BLOCK
ASR_UNPACKED = 384 * BLOCK
BUILD_SPACE = 4 * 1024 * BLOCK
PYTHON_SPACE = 768 * BLOCK


class SetupError(Exception):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int
    sha256: str
    path: str


def manifest_data():
    return contract.manifest_data()


def load_manifest():
    assets = {name: Asset(name, **record) for name, record in manifest_data()['artifact'].items()}
    for asset in assets.values():
        relative_parts(asset.path)
        require_https(asset.url)
        if asset.size <= 0 or not re.fullmatch(r'[0-9a-f]{64}', asset.sha256):
            raise SetupError(f'invalid artifact pin: {asset.name}')
    return assets


def relative_parts(text):
    parts = text.split('/')
    if '\\' in text or ':' in text or '\x00' in text or any(p in ('', '.', '..') for p in parts):
        raise SetupError(f'unsafe archive path or destination: {text!r}')
    return parts


def lstat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def require_directory(path):
    try:
        contract.require_owned_directory(path, missing_ok=True)
    except ConfigError as exc:
        raise SetupError(str(exc)) from None


def state_path(root, relative, *, mkdir=False):
    """Reject symlink components; the selected state tree belongs to the launching user."""
    parts = relative_parts(relative)
    current = root
    require_directory(current)
    for part in parts[:-1]:
        current /= part
        require_directory(current)
        if mkdir:
            current.mkdir(mode=0o700, exist_ok=True)
    return current / parts[-1]


def regular(path):
    info = lstat(path)
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise SetupError(f'not a regular file (symlinks disallowed): {path}')
    return info


def digest(path):
    with path.open('rb') as reader:
        return hashlib.file_digest(reader, 'sha256').hexdigest()


def matches(path, size, sha256):
    info = regular(path)
    return (info is not None and info.st_size == size and host_files.file_is_trusted(path, info)
            and digest(path) == sha256)


def require_https(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username is not None or parts.password is not None:
        raise SetupError('artifact URLs and redirects must use HTTPS without credentials')


class HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urlopen_https(request, timeout):
    require_https(request.full_url)
    return build_opener(HTTPSRedirect()).open(request, timeout=timeout)


def transfer(response, writer, remaining, deadline):
    # read1 yields after one raw read, so slow trickles cannot hide a wall-clock timeout.
    read = getattr(response, 'read1', response.read)
    while True:
        if time.monotonic() >= deadline:
            raise SetupError('artifact transfer timed out; rerun to resume')
        chunk = read(min(BLOCK, remaining + 1))
        if len(chunk) > remaining:
            return -1
        if not chunk:
            return remaining
        writer.write(chunk)
        remaining -= len(chunk)


def download(root, asset, *, opener=None):
    dest = state_path(root, asset.path, mkdir=True)
    if matches(dest, asset.size, asset.sha256):
        return dest
    part = dest.with_name(dest.name + '.part')
    info = regular(part)
    if info and info.st_nlink != 1:
        raise SetupError(f'refusing linked partial download: {part}')
    offset = info.st_size if info else 0
    if offset == asset.size and matches(part, asset.size, asset.sha256):
        os.replace(part, dest)
        fsync_directory(dest.parent)
        return dest
    if info and offset >= asset.size:
        part.unlink()
        offset = 0
    require_https(asset.url)
    headers = {'Accept-Encoding': 'identity', 'User-Agent': 'hermes-irodori-talk-runtime/1'}
    if offset:
        headers['Range'] = f'bytes={offset}-'
    print(f'Download: {asset.name} ({asset.size} bytes; resume at {offset})', flush=True)
    request = Request(asset.url, headers=headers)
    with (opener or urlopen_https)(request, timeout=45) as response:
        if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
            raise SetupError('unexpected Content-Encoding for artifact')
        if response.status == 200:
            offset = 0
        elif response.status != 206 or not offset or response.headers.get('Content-Range') != (
                f'bytes {offset}-{asset.size - 1}/{asset.size}'):
            raise SetupError(f'invalid status or Content-Range for {asset.name}')
        expected = asset.size - offset
        length = response.headers.get('Content-Length')
        if length is not None and length != str(expected):
            raise SetupError(f'unexpected Content-Length (pinned size) for {asset.name}')
        fd = host_files.open_nofollow(part, os.O_CREAT | os.O_WRONLY)
        with os.fdopen(fd, 'wb') as writer:
            info = os.fstat(writer.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SetupError(f'refusing non-regular or linked partial download: {part}')
            host_files.set_mode(writer.fileno(), 0o600)
            writer.truncate(offset)
            writer.seek(offset)
            pending = transfer(response, writer, expected, time.monotonic() + 12 * 3600)
            writer.flush()
            os.fsync(writer.fileno())
    if pending < 0:
        part.unlink()
        raise SetupError(f'artifact exceeds pinned size: {asset.name}')
    if pending:
        raise SetupError(f'short download of {asset.name}; rerun to resume')
    if not matches(part, asset.size, asset.sha256):
        part.unlink()
        raise SetupError(f'SHA-256 mismatch for {asset.name}; invalid partial removed')
    os.replace(part, dest)
    fsync_directory(dest.parent)
    return dest


class BoundedReader:
    """Bound tar metadata as well as declared members before tarfile parses it."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.remaining = limit

    def read(self, size):
        chunk = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise SetupError('archive exceeds allowed expanded size')
        return chunk


def extract_selected(archive, kind, stage, selected, limit):
    """Never extract archive metadata, links, or arbitrary paths."""
    remaining = limit
    seen = set()
    extracted = set()
    with ExitStack() as stack:
        if kind == 'zip':
            source = stack.enter_context(zipfile.ZipFile(archive))
            members = source.infolist()
        elif kind == 'tar.bz2':
            raw = stack.enter_context(bz2.open(archive, 'rb'))
            stream = BoundedReader(raw, limit + 16 * 1024)
            members = source = stack.enter_context(tarfile.open(fileobj=stream, mode='r|'))
        else:
            raise SetupError(f'unsupported archive format: {kind}')
        for index, member in enumerate(members):
            if index >= 128:
                raise SetupError('too many archive members')
            if kind == 'zip':
                name, size = member.orig_filename, member.file_size
                is_dir = member.is_dir()
                is_file = not is_dir and stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG)
                open_file = source.open
            else:
                name, size = member.name, member.size
                is_dir, is_file = member.isdir(), member.isreg() and member.sparse is None
                open_file = source.extractfile
            relative_parts(name.removesuffix('/') if is_dir else name)
            if name in seen:
                raise SetupError(f'duplicate archive member: {name}')
            seen.add(name)
            if size < 0 or size > remaining:
                raise SetupError(f'archive exceeds allowed expanded size: {name}')
            remaining -= size
            if name not in selected:
                continue
            if not is_file or size == 0:
                raise SetupError(f'expected a nonempty regular file: {name}')
            relative, mode = selected[name]
            output = state_path(stage, relative, mkdir=True)
            with open_file(member) as reader, output.open('xb') as writer:
                while chunk := reader.read(min(BLOCK, size + 1)):
                    if len(chunk) > size:
                        raise SetupError(f'archive member exceeds declared size: {name}')
                    writer.write(chunk)
                    size -= len(chunk)
                if size:
                    raise SetupError(f'short archive member: {name}')
                host_files.set_mode(writer.fileno(), mode)
                writer.flush()
                os.fsync(writer.fileno())
            extracted.add(name)
    missing = selected.keys() - extracted
    if missing:
        raise SetupError(f'missing archive members: {", ".join(sorted(missing))}')


def file_record(path, mode):
    info = regular(path)
    if not info or not host_files.file_is_trusted(path, info, mode):
        raise SetupError(f'missing file or incorrect permissions: {path}')
    return {'size': info.st_size, 'sha256': digest(path), 'mode': mode}


def read_marker(root, marker):
    path = state_path(root, marker)
    info = regular(path)
    if not info or info.st_size > 128 * 1024:
        return {}
    try:
        with path.open(encoding='utf-8') as reader:
            value = json.load(reader)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def installed(root, marker, identity, files, *, extra=None):
    record = read_marker(root, marker)
    inventory = record.get('files')
    if record.get('identity') != identity or not isinstance(inventory, dict) or files.keys() - inventory.keys():
        return False
    for relative in inventory:
        if relative in files:
            mode = files[relative]
        elif extra and extra(relative):
            mode = 0o644
        else:
            return False
        try:
            actual = file_record(state_path(root, relative), mode)
        except SetupError:
            return False
        if actual != inventory[relative]:
            return False
    return True


def publish(root, stage, marker, identity, files):
    records = {relative: file_record(state_path(stage, relative), mode) for relative, mode in files.items()}
    paths = {relative: state_path(root, relative, mkdir=True) for relative in files}
    destination = state_path(root, marker, mkdir=True)
    for path in (*paths.values(), destination):
        regular(path)
    staged_marker = stage / 'install.json'
    with staged_marker.open('x', encoding='utf-8') as writer:
        json.dump({'identity': identity, 'files': records}, writer, sort_keys=True, indent=2)
        writer.write('\n')
        writer.flush()
        os.fsync(writer.fileno())
    for relative, target in paths.items():
        os.replace(stage / relative, target)
    for directory in {p.parent for p in paths.values()}:
        fsync_directory(directory)
    # Do not advertise a successful group until every individual file has been published.
    os.replace(staged_marker, destination)
    fsync_directory(destination.parent)


def installed_files(selected):
    return dict(selected.values())


def install_archive(root, asset, marker, kind, selected, limit):
    files = installed_files(selected)
    if installed(root, marker, asset.sha256, files):
        return
    archive = download(root, asset)
    staging_parent = state_path(root, f'{marker}.stage', mkdir=True).parent
    with tempfile.TemporaryDirectory(prefix='.unpack-', dir=staging_parent) as tmp:
        stage = Path(tmp)
        extract_selected(archive, kind, stage, selected, limit)
        publish(root, stage, marker, asset.sha256, files)
    if not installed(root, marker, asset.sha256, files):
        raise SetupError(f'installed archive did not verify: {asset.name}')


def build_tools(backend):
    return host_build.BUILD_TOOLS + (host_build.VULKAN_TOOLS if backend == 'vulkan' else ())


def sources():
    pins = manifest_data()['source']
    for pin in pins.values():
        require_https(pin['url'])
        if not re.fullmatch(r'[0-9a-f]{40}', pin['rev']):
            raise SetupError('source revisions must be full commit IDs')
    return pins


def checked_run(args, **kwargs):
    return subprocess.run(host_build.command(args, kwargs.get('env')), check=True, **kwargs)


def checkout(path, pin, env):
    git = ['git', '-c', 'core.hooksPath=/dev/null', '-C', path]
    path.mkdir()
    checked_run(git + ['init', '--quiet'], env=env)
    checked_run(git + ['fetch', '--quiet', '--depth=1', '--no-tags', '--no-recurse-submodules',
                       pin['url'], pin['rev']], env=env, timeout=900)
    checked_run(git + ['checkout', '--quiet', '--detach', 'FETCH_HEAD'], env=env)
    revision = checked_run(git + ['rev-parse', 'HEAD'], env=env, capture_output=True, text=True).stdout.strip()
    if revision != pin['rev']:
        raise SetupError(f'wrong source revision: {path.name}')


def native_identity(backend):
    return contract.native_identity(backend, sources())


def native_ready(root, backend):
    return installed(root, NATIVE_MARKER, native_identity(backend), native_files(backend), extra=library_path)


def speech_asset(backend, assets):
    return assets[host_layout.SPEECH_ARTIFACTS[backend]]


def require_same_backend(root, backend, assets):
    native = read_marker(root, NATIVE_MARKER).get('identity')
    speech = read_marker(root, SPEECH_MARKER).get('identity')
    others = [name for name in host_layout.SPEECH_ARTIFACTS if name != backend]
    if (isinstance(native, dict) and native.get('backend') not in (None, backend)) or speech in (
            speech_asset(other, assets).sha256 for other in others):
        raise SetupError('use a separate --state-dir for each backend; refusing to mix CPU and Vulkan artifacts')


def compile_llama(source, build, backend, flags, parallel, env):
    checked_run(['cmake', '-S', source, '-B', build, *flags, '-DBUILD_SHARED_LIBS=ON',
                 '-DGGML_NATIVE=OFF', f'-DGGML_VULKAN={"ON" if backend == "vulkan" else "OFF"}',
                 '-DLLAMA_BUILD_TESTS=OFF', '-DLLAMA_BUILD_EXAMPLES=OFF', '-DLLAMA_BUILD_SERVER=OFF',
                 '-DLLAMA_BUILD_TOOLS=ON', '-DLLAMA_OPENSSL=OFF'], env=env)
    checked_run(['cmake', '--build', build, '--target', 'llama', 'mtmd', 'llama-bench', *parallel], env=env)
    return build / 'bin'


def unpack_llama(root, asset, output, build, env):
    """Use the pinned upstream binaries; the shim still compiles against the pinned headers."""
    output.mkdir()
    archive = download(root, asset)
    extract_selected(archive, 'zip', output, {name: (name, 0o644) for name in (*host_layout.LLAMA_LIBRARIES, host_layout.VULKAN_LIBRARY)}, LLAMA_UNPACKED)
    host_build.import_libraries(output, build, env)
    return output


def build_native(root, backend, jobs, assets):
    if native_ready(root, backend):
        return
    pins = sources()
    parent = state_path(root, NATIVE_MARKER, mkdir=True).parent
    env = dict(os.environ)
    # Do not inherit Git working-tree overrides, per-user hooks or URL rewrite rules.
    env = {key: val for key, val in env.items() if not key.startswith('GIT_')}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0')
    env = host_build.build_env(env)
    flags = ['-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release', *host_build.CMAKE_FLAGS]
    with tempfile.TemporaryDirectory(prefix='.build-', dir=parent) as tmp:
        work = Path(tmp)
        llama, duplex = work / 'llama', work / 'duplex'
        llama_build, duplex_build = work / 'llama-build', work / 'duplex-build'
        checkout(llama, pins['llama'], env)
        checkout(duplex, pins['duplex'], env)
        parallel = ['--parallel', str(jobs)]
        if host_layout.LLAMA_ARTIFACT:
            lib_dir = unpack_llama(root, assets[host_layout.LLAMA_ARTIFACT], work / 'llama-bin', llama_build, env)
        else:
            lib_dir = compile_llama(llama, llama_build, backend, flags, parallel, env)
        checked_run(['cmake', '-S', duplex, '-B', duplex_build, *flags, f'-DLLAMA_CPP_DIR={llama}',
                     f'-DLLAMA_BUILD_DIR={llama_build}', '-DDUPLEX_BUILD_TESTS=ON'], env=env)
        env = host_build.with_library_path(env, lib_dir)
        checked_run(['cmake', '--build', duplex_build, *parallel], env=env)
        checked_run(['ctest', '--test-dir', duplex_build, '--output-on-failure', '--no-tests=error'], env=env)
        stage = work / 'output'
        stage.mkdir(mode=0o700)
        files = native_files(backend)
        for lib in lib_dir.iterdir():
            relative = f'runtime/lib/{lib.name}'
            if library_path(relative):
                files[relative] = 0o644
        copies = {}
        for relative in files:
            path = state_path(stage, relative, mkdir=True)
            source = duplex_build / path.name if path.name == host_layout.SHIM else lib_dir / path.name
            real = source.resolve(strict=True)
            if real.parent != source.parent or not stat.S_ISREG(real.stat().st_mode):
                raise SetupError(f'unexpected build product: {source}')
            if real in copies:
                os.link(copies[real], path)
            else:
                with real.open('rb') as reader, path.open('xb') as writer:
                    shutil.copyfileobj(reader, writer)
                    host_files.set_mode(writer.fileno(), 0o644)
                    writer.flush()
                    os.fsync(writer.fileno())
                copies[real] = path
        publish_native(root, stage, backend, files, env)


def publish_native(root, stage, backend, files, env):
    # dlopen + ABI symbol binding only: no model or Vulkan device initialization.
    check = ('import ctypes, sys; dll = ctypes.CDLL(sys.argv[1]); '
             'sys.exit(dll.duplex_kv_api_version() != 1)')
    checked_run([sys.executable, '-I', '-B', '-c', check, stage / 'runtime/lib' / host_layout.SHIM],
                env=host_build.without_library_env(env), timeout=30)
    publish(root, stage, NATIVE_MARKER, native_identity(backend), files)
    if not native_ready(root, backend):
        raise SetupError('installed native libraries did not verify')


def prebuilt_native(assets):
    """Pinned archives that replace a local build: {asset: file names}. Empty where a build is required."""
    if host_layout.SHIM_ARTIFACT not in assets:
        return {}
    return {assets[host_layout.SHIM_ARTIFACT]: (host_layout.SHIM,),
            assets[host_layout.LLAMA_ARTIFACT]: (*host_layout.LLAMA_LIBRARIES, host_layout.VULKAN_LIBRARY)}


def install_native(root, backend, archives):
    if native_ready(root, backend):
        return
    parent = state_path(root, NATIVE_MARKER, mkdir=True).parent
    with tempfile.TemporaryDirectory(prefix='.unpack-', dir=parent) as tmp:
        stage = Path(tmp)
        for asset, names in archives.items():
            extract_selected(download(root, asset), 'zip', stage,
                             {name: (f'runtime/lib/{name}', 0o644) for name in names}, LLAMA_UNPACKED)
        publish_native(root, stage, backend, native_files(backend), dict(os.environ))


def python_ready(root, with_asr):
    path = state_path(root, PYTHON)
    try:
        file_record(path, 0o755)
    except SetupError:
        return False
    cfg = path.parent.parent / 'pyvenv.cfg'
    info = regular(cfg)
    if not info or info.st_size > 16 * 1024 or not access(cfg, os.R_OK):
        return False
    lines = cfg.read_text(encoding='utf-8', errors='replace').splitlines()
    settings = dict(line.split(' = ', 1) for line in lines if ' = ' in line)
    version = re.fullmatch(r'(3\.(?:12|13|14))\.\d+.*', settings.get('version', ''))
    if not version or settings.get('include-system-site-packages') != 'false':
        return False
    site = host_layout.site_packages(version[1])
    for name, pinned in requirements(with_asr).items():
        metadata = state_path(root, f'{site}/{name}-{pinned}.dist-info/METADATA')
        info = regular(metadata)
        if not info or not info.st_size or not access(metadata, os.R_OK):
            return False
    return True


def install_python(root, with_asr):
    env = {key: val for key, val in os.environ.items() if not key.startswith(('PIP_', 'PYTHON', 'VIRTUAL_ENV'))}
    env['PIP_CONFIG_FILE'] = os.devnull
    env['TMPDIR'] = str(state_path(root, 'runtime/.tmp', mkdir=True).parent)
    path = state_path(root, PYTHON)
    check = 'import aiohttp, numpy' + ('; import sherpa_onnx' if with_asr else '')
    if python_ready(root, with_asr):
        try:
            checked_run([path, '-I', '-B', '-c', check], env=env, timeout=60)
            return
        except subprocess.CalledProcessError:
            pass
    regular(path)
    venv = path.parent.parent
    # venv's entry points embed this path, so create it at its final location, not in a renamed stage.
    if venv.exists():
        for child in venv.rglob('*'):
            if child.is_symlink() and not host_build.is_venv_link(venv, child):
                raise SetupError(f'unexpected symlink in setup venv: {child}')
    checked_run([sys.executable, '-I', '-B', '-m', 'venv', '--copies', venv], env=env, timeout=300)
    locks = ['-r', CORE] + (['-r', ASR] if with_asr else [])
    checked_run([path, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'install',
                 '--index-url', 'https://pypi.org/simple', '--no-cache-dir', '--only-binary=:all:',
                 '--no-compile', '--force-reinstall', '--timeout', '45', *locks], env=env, timeout=900)
    checked_run([path, '-I', '-B', '-m', 'pip', 'check'], env=env, timeout=60)
    checked_run([path, '-I', '-B', '-c', check], env=env, timeout=60)
    if not python_ready(root, with_asr):
        raise SetupError('installed Python dependencies did not verify')


def existing_parent(path):
    while not path.exists():
        path = path.parent
    return path


def setup_manifest(assets):
    return {'source': sources(), 'artifact': {name: vars(asset) for name, asset in assets.items()}}


def model_assets(root, model_dir, assets):
    for key in MODEL_KEYS:
        asset = assets[key]
        base, relative = contract.model_location(root, model_dir, key, vars(asset))
        yield base, replace(asset, path=relative)


def seal(root, group, manifest, **kwargs):
    record = contract.snapshot(root, group, manifest, **kwargs)
    destination = root / contract.prepared_name(group)
    regular(destination)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=root, prefix='.prepared-', delete=False) as writer:
            temporary = Path(writer.name)
            json.dump(record, writer, separators=(',', ':'))
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, destination)
        fsync_directory(root)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def report_check(root, args, assets):
    checkpoint = existing_parent(root)
    print(f'State: {root}\nFree space: {shutil.disk_usage(checkpoint).free} bytes ({checkpoint})')
    print(f'Host: {platform.system()} {platform.machine()}, CPython {platform.python_version()}, {host_files.user_label()}')
    missing_tools = host_build.missing_tools(build_tools(args.backend))
    print('Build tools (needed only for --build-native): ' + (', '.join(missing_tools) + ' missing' if missing_tools else 'found'))
    if args.backend == 'vulkan':
        devices = contract.render_devices()
        usable = contract.usable_render_devices(devices)
        print(f'{host_files.DEVICES_TITLE}: ' +
              (', '.join(f'{path} ({"accessible" if path in usable else host_files.DEVICES_UNUSABLE})' for path in devices) or 'none'))
    else:
        usable = True
        print('CPU build/diagnostic only; not the Gateway Vulkan runtime.')
    speech = speech_asset(args.backend, assets)
    manifest = setup_manifest(assets)
    results = [
        (PYTHON, python_ready(root, args.with_asr)),
        (f'runtime/lib/{host_layout.SHIM} + llama shared libraries', native_ready(root, args.backend)),
        (f'runtime/bin/{" + ".join(SPEECH_FILES)}', installed(root, SPEECH_MARKER, speech.sha256, installed_files(SPEECH_FILES))),
    ]
    for base, asset in model_assets(root, args.model_dir, assets):
        results.append((asset.path, matches(state_path(base, asset.path), asset.size, asset.sha256)))
    groups = ['native', 'speech', 'python', 'models']
    if args.with_asr:
        results.append(('models/sensevoice/model.int8.onnx + tokens.txt', installed(
            root, ASR_MARKER, assets['sensevoice'].sha256, installed_files(ASR_FILES))))
        groups += ['asr-wheels', 'asr-model']
    results.extend((f'{group} preparation (rerun corresponding --apply if missing/changed)',
                    contract.prepared(root, group, manifest, backend=args.backend, model_dir=args.model_dir))
                   for group in groups)
    if args.backend == 'vulkan':
        results.append((f'Vulkan loader {host_layout.VULKAN_LOADER}', contract.vulkan_loader_available()))
    for name, present in results:
        print(f'{"OK" if present else "Missing/invalid"}: {name}')
    return 0 if usable and all(present for _, present in results) else 1


def remaining_download(root, asset):
    path = state_path(root, asset.path)
    # The conservative estimate also covers restarting a partial rejected by its origin.
    return 0 if matches(path, asset.size, asset.sha256) else asset.size


@contextmanager
def apply_lock(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    contract.validate_state(root)
    try:
        lock = host_files.lock_directory(root)
    except BlockingIOError as exc:
        raise SetupError(f'another setup is already running: {root}') from exc
    with lock:
        yield


def apply(root, args, assets):
    if args.build_native or args.download_runtime:
        require_same_backend(root, args.backend, assets)
    speech = speech_asset(args.backend, assets)
    need_native = args.build_native and not native_ready(root, args.backend)
    archives = prebuilt_native(assets) if args.download_runtime else {}
    need_archives = archives and not args.build_native and not native_ready(root, args.backend)
    need_speech = args.download_runtime and not installed(root, SPEECH_MARKER, speech.sha256, installed_files(SPEECH_FILES))
    need_asr = args.download_models and args.with_asr and not installed(
        root, ASR_MARKER, assets['sensevoice'].sha256, installed_files(ASR_FILES))
    if need_native:
        missing = host_build.missing_tools(build_tools(args.backend))
        if missing:
            raise SetupError(f'missing native build tools: {", ".join(missing)} (not installed by this script)')
    if args.install_python and importlib.util.find_spec('ensurepip') is None:
        raise SetupError('the selected Python needs venv with ensurepip')
    needed = (BUILD_SPACE if need_native else 0) + (PYTHON_SPACE if args.install_python and not
                                                    python_ready(root, args.with_asr) else 0)
    if need_native and host_layout.LLAMA_ARTIFACT:
        needed += remaining_download(root, assets[host_layout.LLAMA_ARTIFACT]) + LLAMA_UNPACKED
    if need_archives:
        needed += sum(remaining_download(root, asset) for asset in archives) + LLAMA_UNPACKED
    if need_speech:
        needed += remaining_download(root, speech) + SPEECH_UNPACKED
    models = tuple(model_assets(root, args.model_dir, assets)) if args.download_models else ()
    needed += sum(remaining_download(root, asset) for where, asset in models if where == root)
    if need_asr:
        needed += remaining_download(root, assets['sensevoice']) + ASR_UNPACKED
    free = shutil.disk_usage(existing_parent(root)).free
    if free < needed:
        raise SetupError(f'insufficient free space: {free} bytes available, {needed} bytes needed (estimated)')
    print(f'State: {root}\nApproved operations require about {needed} additional bytes of free space.', flush=True)
    if not needed and not root.exists():
        return
    manifest = setup_manifest(assets)
    with apply_lock(root):
        if args.build_native or args.download_runtime:
            require_same_backend(root, args.backend, assets)
        if args.install_python:
            install_python(root, args.with_asr)
            seal(root, 'python', manifest)
            if args.with_asr:
                seal(root, 'asr-wheels', manifest)
        if args.build_native:
            build_native(root, args.backend, args.jobs, assets)
            seal(root, 'native', manifest, backend=args.backend)
        if archives:
            install_native(root, args.backend, archives)
            seal(root, 'native', manifest, backend=args.backend)
        if args.download_runtime:
            install_archive(root, speech, SPEECH_MARKER, 'zip', SPEECH_FILES, SPEECH_UNPACKED)
            seal(root, 'speech', manifest, backend=args.backend)
        if args.download_models:
            for base, asset in models:
                if base == root:
                    download(root, asset)
                elif not matches(state_path(base, asset.path), asset.size, asset.sha256):
                    raise SetupError(f'external Gemma asset missing or invalid: {base / asset.path}')
            seal(root, 'models', manifest, model_dir=args.model_dir)
            if args.with_asr:
                install_archive(root, assets['sensevoice'], ASR_MARKER, 'tar.bz2', ASR_FILES, ASR_UNPACKED)
                seal(root, 'asr-model', manifest)
    print('Approved operations verified. Use --check to assess all launch prerequisites.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        'After setup and consent, change runtime_enabled, then turn the platform off and on or restart Gateway to apply it. '
        'Wait for active voice to finish before restarting; edits do not disable its deadline.'))
    parser.add_argument('--state-dir', type=Path, required=True, help='absolute plugin data directory (ctx.state.data_dir)')
    parser.add_argument('--model-dir', type=Path, help='verify an existing private Gemma directory (match model_dir in Gateway); never download into it')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='local read-only preflight; no downloads or execution of installed artifacts')
    mode.add_argument('--apply', action='store_true', help='prepare only explicitly approved operations')
    operations = parser.add_argument_group('apply approvals (independent; no action selected by default)')
    operations.add_argument('--install-python', action='store_true', help='install pinned Python wheels from PyPI into the private venv')
    operations.add_argument('--build-native', action='store_true', help='fetch pinned Git sources, build and run model-free CTest')
    operations.add_argument('--download-runtime', action='store_true', help='download/install the pinned speech.cpp release (and, where pinned, prebuilt native libraries)')
    operations.add_argument('--download-models', action='store_true', help='download/verify pinned Gemma and Irodori GGUFs')
    parser.add_argument('--with-asr', action='store_true', help='also check/prepare the optional SenseVoice model and wheels (with respective approvals)')
    parser.add_argument('--backend', choices=tuple(host_layout.SPEECH_ARTIFACTS), default='vulkan', help='CPU is for isolated diagnostic builds only')
    parser.add_argument('--jobs', type=int, default=4, help='build parallelism, 1–32 (default: 4)')
    args = parser.parse_args(argv)
    operation_selected = any((args.install_python, args.build_native, args.download_runtime, args.download_models))
    if args.apply != operation_selected:
        parser.error('--apply requires at least one of --install-python, --build-native, --download-runtime, --download-models; these flags are not valid with --check')
    if args.apply and args.with_asr and not (args.install_python or args.download_models):
        parser.error('--with-asr requires --install-python or --download-models with --apply')
    if not 1 <= args.jobs <= 32:
        parser.error('--jobs must be in 1–32')
    root = args.state_dir
    if not root.is_absolute() or root == Path(root.anchor) or '..' in root.parts:
        parser.error('--state-dir must be an absolute, canonical, non-symlink directory other than /')
    if root.is_relative_to(ROOT):
        parser.error('--state-dir must be outside the plugin source directory')
    previous_umask = os.umask(0o077)
    try:
        if root.resolve() != root:
            parser.error('--state-dir must not have symlink components')
        if reason := host_build.unsupported_reason():
            raise SetupError(reason)
        if (sys.implementation.name != 'cpython' or not (3, 12) <= sys.version_info[:2] <= (3, 14)
                or sysconfig.get_config_var('Py_GIL_DISABLED')):
            raise SetupError('run this script with standard (non-free-threaded) CPython 3.12–3.14')
        assets = load_manifest()
        contract.validate_state(root, missing_ok=True)
        if args.model_dir is not None:
            contract.validate_state(args.model_dir, missing_ok=args.model_dir == root / 'models/gemma-4-E4B-it')
        destinations = [base / f'{asset.path}.part' for base, asset in model_assets(root, args.model_dir, assets)]
        if reason := host_build.path_problem(root, destinations):
            raise SetupError(reason)
        if args.check:
            return report_check(root, args, assets)
        apply(root, args, assets)
        return 0
    except (SetupError, ConfigError, OSError, csv.Error, HTTPException, subprocess.SubprocessError,
            zipfile.BadZipFile, tarfile.TarError) as exc:
        # A redirect URL may embed a short-lived signing token; do not log it.
        message = f'HTTP {exc.code}: {exc.reason}' if hasattr(exc, 'code') else str(exc)
        print(f'Setup: {message}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Setup interrupted; rerun the same approved operation to resume.', file=sys.stderr)
        return 130
    finally:
        os.umask(previous_umask)


if __name__ == '__main__':
    sys.exit(main())
