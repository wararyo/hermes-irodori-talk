"""duplex.dll の配布物の梱包と、固定版の取り込み。コンパイラーとネットワークは使わない。"""
import hashlib
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from scripts import package_shim_windows as package, setup_runtime as setup


class PackageTest(unittest.TestCase):
    def test_archive_is_reproducible_and_matches_the_printed_pin(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        library = root / 'duplex.dll'
        library.write_bytes(b'fixture')
        packed = []
        for name in ('first', 'second'):
            (root / name).mkdir()
            packed.append(package.pack(library, setup.sources(), root / name))
        (tag, archive, pin), (_, again, _) = packed
        data = archive.read_bytes()
        self.assertEqual(data, again.read_bytes())
        record = tomllib.loads(pin)['artifact']['duplex_windows']
        self.assertEqual((record['size'], record['sha256']), (len(data), hashlib.sha256(data).hexdigest()))
        self.assertTrue(record['url'].endswith(f'/{tag}/{archive.name}'))
        with zipfile.ZipFile(archive) as source:
            self.assertEqual(source.namelist(), ['duplex.dll', 'LICENSE.txt', 'SOURCE.txt'])
            self.assertIn(b'Copyright (c) 2026 pic-jpn', source.read('LICENSE.txt'))
            self.assertIn(setup.sources()['duplex']['rev'].encode(), source.read('SOURCE.txt'))


@unittest.skipUnless(sys.platform == 'win32', 'only Windows installs a prebuilt shim')
class InstallTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assets = setup.load_manifest()
        for name, files in (('duplex_windows', ['duplex.dll', 'LICENSE.txt']),
                            ('llama_windows_vulkan', [*setup.host_layout.LLAMA_LIBRARIES, 'ggml-vulkan.dll', 'llama-cli.exe'])):
            path = self.state / f'{name}.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                for file in files:
                    archive.writestr(file, file)
            data = path.read_bytes()
            self.assets[name] = setup.Asset(name, 'https://example.test/a', len(data), hashlib.sha256(data).hexdigest(), path.name)

    def apply(self, *flags):
        with mock.patch.object(setup, 'load_manifest', return_value=self.assets), \
                mock.patch.object(setup, 'install_archive'), mock.patch.object(setup, 'seal') as seal, \
                mock.patch.object(setup, 'checked_run') as run, mock.patch.object(setup, 'build_native') as build:
            self.assertEqual(setup.main(['--state-dir', str(self.state), '--apply', *flags]), 0)
        return [call.args[1] for call in seal.call_args_list], run, build

    def test_download_runtime_installs_pinned_libraries_without_building(self):
        sealed, run, build = self.apply('--download-runtime')
        self.assertEqual(sealed, ['native', 'speech'])
        self.assertTrue(setup.native_ready(self.state, 'vulkan'))
        self.assertFalse((self.state / 'runtime/lib/llama-cli.exe').exists())
        self.assertEqual(run.call_count, 1)  # ABI の確認だけ
        build.assert_not_called()

    def test_without_a_pin_only_speech_is_installed(self):
        self.assets.pop('duplex_windows')
        sealed, run, _ = self.apply('--download-runtime')
        self.assertEqual(sealed, ['speech'])
        run.assert_not_called()
        self.assertFalse(setup.native_ready(self.state, 'vulkan'))


if __name__ == '__main__':
    unittest.main()
