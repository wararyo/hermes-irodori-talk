"""Windows の ACL・リンク・パス長・ビルド環境の判定。ネットワークもコンパイラーも使わない。"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_native_setup import link_directory


@unittest.skipUnless(sys.platform == 'win32', 'uses Windows security descriptors')
class WindowsHostTest(unittest.TestCase):
    def setUp(self):
        from hermes_plugin.host.windows import build, files
        self.build, self.files = build, files
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / 'file'
        self.file.write_text('x')

    def grant(self, path, rule):
        subprocess.run(['icacls', path, '/grant', rule], check=True, capture_output=True)

    def trusted(self, path):
        check = self.files.directory_is_trusted if path.is_dir() else self.files.file_is_trusted
        return check(path, path.lstat())

    def test_private_paths_are_trusted_and_others_may_only_read(self):
        self.assertTrue(self.trusted(self.root))
        self.assertTrue(self.trusted(self.file))
        self.grant(self.file, '*S-1-1-0:(RX)')
        self.assertTrue(self.trusted(self.file))

    def test_any_right_that_lets_others_change_a_file_is_rejected(self):
        for right in ('WD', 'AD', 'DE', 'WDAC', 'WO', 'M', 'F'):
            with self.subTest(right=right):
                path = self.root / right
                path.write_text('x')
                self.grant(path, f'*S-1-5-32-545:({right})')
                self.assertFalse(self.trusted(path))

    def test_child_deletion_by_others_makes_a_directory_untrusted(self):
        self.grant(self.root, '*S-1-5-11:(DC)')
        self.assertFalse(self.trusted(self.root))

    def test_junction_is_not_a_trusted_directory(self):
        target, link = self.root / 'target', self.root / 'link'
        target.mkdir()
        link_directory(link, target)
        self.assertTrue(self.trusted(target))
        self.assertFalse(self.trusted(link))
        with self.assertRaises(PermissionError):
            self.files.open_nofollow(link, os.O_RDONLY)

    def test_partial_downloads_are_written_without_newline_translation(self):
        with os.fdopen(self.files.open_nofollow(self.root / 'part', os.O_CREAT | os.O_WRONLY), 'wb') as file:
            file.write(b'a\nb')
        self.assertEqual((self.root / 'part').read_bytes(), b'a\nb')

    def test_private_runtime_files_fail_closed(self):
        with self.assertRaises(OSError):
            self.files.open_private(self.file, os.O_RDONLY)

    def test_path_limit_and_store_python_are_explained(self):
        long = Path('C:/state') / ('x' * 260)
        with mock.patch.object(self.build.sys, 'base_prefix', r'C:\Python313'):
            self.assertIsNone(self.build.path_problem(Path('C:/state'), [Path('C:/state/model')]))
            self.assertIn('too long', self.build.path_problem(Path('C:/state'), [long]))
        local = Path(os.environ['LOCALAPPDATA'])
        with mock.patch.object(self.build.sys, 'base_prefix', r'C:\Program Files\WindowsApps\Python'):
            self.assertIn('Store', self.build.path_problem(local / 'hermes', [local]))
            self.assertIsNone(self.build.path_problem(Path('C:/state'), [Path('C:/state/model')]))

    def test_command_is_resolved_from_the_given_environment(self):
        tool = self.root / 'tool.exe'
        tool.write_bytes(b'x')
        self.assertEqual(self.build.command(['tool', 'arg'], {'Path': str(self.root)})[0].lower(), str(tool).lower())
        self.assertEqual(self.build.command(['tool', 'arg'], None), ['tool', 'arg'])

    def test_missing_visual_studio_is_reported(self):
        with mock.patch.object(self.build, '_visual_studio', return_value=(None, None)), \
                mock.patch.dict(os.environ, {'PATH': str(self.root)}):
            self.assertEqual(self.build.missing_tools(('cl', 'ninja')), ['cl', 'ninja'])


if __name__ == '__main__':
    unittest.main()
