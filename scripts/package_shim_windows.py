#!/usr/bin/env python3
"""Pack the duplex.dll built by setup_runtime.py --build-native for a GitHub Release. Publishes nothing."""

import argparse
import hashlib
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ''):
    sys.path.insert(0, str(ROOT))
from hermes_plugin.host.windows import layout
from scripts import setup_runtime as setup

REPOSITORY = 'https://github.com/wararyo/hermes-irodori-talk'
BUILD = 1  # Increase when republishing the same duplex.cpp revision; a published asset never changes.


def pack(library, sources, output):
    rev = sources['duplex']['rev']
    tag = f'duplex-windows-{rev[:12]}-{BUILD}'
    archive = output / f'{tag}-x64.zip'
    origin = ''.join(f'{name}: {pin["url"]} @ {pin["rev"]}\n' for name, pin in sources.items())
    files = {
        layout.SHIM: library.read_bytes(),
        'LICENSE.txt': (ROOT / 'runtime/LICENSE-duplex.cpp.txt').read_text(encoding='utf-8').encode(),
        'SOURCE.txt': f'Unmodified build of duplex.cpp. llama.cpp supplied the headers only.\n{origin}'.encode(),
    }
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as writer:
        for name, data in files.items():
            writer.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED)  # fixed timestamp
    data = archive.read_bytes()
    pin = (f'[artifact.{layout.SHIM_ARTIFACT}]\n'
           f'url = "{REPOSITORY}/releases/download/{tag}/{archive.name}"\n'
           f'size = {len(data)}\n'
           f'sha256 = "{hashlib.sha256(data).hexdigest()}"\n'
           f'path = "runtime/downloads/{archive.name}"\n')
    return tag, archive, pin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path, required=True, help='state directory prepared with --build-native')
    parser.add_argument('--output', type=Path, required=True, help='new directory for the archive, tag and pin')
    args = parser.parse_args()
    if sys.platform != 'win32' or not setup.native_ready(args.state_dir, 'vulkan'):
        parser.error('run setup_runtime.py --apply --build-native on Windows first')
    args.output.mkdir(parents=True)
    tag, archive, pin = pack(args.state_dir / 'runtime/lib' / layout.SHIM, setup.sources(), args.output)
    (args.output / 'tag.txt').write_text(tag, encoding='utf-8')
    (args.output / 'pin.toml').write_text(pin, encoding='utf-8')
    print(f'{archive}\n\nAdd to runtime/artifacts.toml after publishing {tag}:\n\n{pin}')


if __name__ == '__main__':
    main()
