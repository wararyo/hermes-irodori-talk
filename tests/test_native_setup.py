import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/setup_runtime.py'


class CliTests(unittest.TestCase):
    def cli(self, state, *flags):
        return subprocess.run([sys.executable, str(SCRIPT), '--state-dir', str(state), *flags],
                              capture_output=True, text=True, cwd=ROOT, timeout=30)

    def test_check_reports_missing_without_creating_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'missing'
            result = self.cli(state, '--check')
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('gemma-4-E4B-it-Q4_0.gguf', result.stdout)
            self.assertIn('renderD', result.stdout)
            self.assertFalse(state.exists())

    def test_apply_requires_an_explicit_operation(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'missing'
            result = self.cli(state, '--apply')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('--download-models', result.stderr)
            self.assertFalse(state.exists())

    def test_check_rejects_mutating_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'missing'
            result = self.cli(state, '--check', '--download-models')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(state.exists())


class Response(io.BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}


class SetupTests(unittest.TestCase):
    def setUp(self):
        from scripts import setup_runtime as setup
        self.setup = setup
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.data = b'0123456789'
        self.asset = setup.Asset('fixture', 'https://example.test/model', len(self.data),
                                 hashlib.sha256(self.data).hexdigest(), 'models/model.gguf')
        self.dest = self.state / self.asset.path
        self.part = self.dest.with_name(self.dest.name + '.part')

    def test_fixed_artifacts_have_expected_destinations(self):
        manifest = self.setup.load_manifest()
        self.assertEqual(manifest['gemma'].size, 4590807392)
        self.assertEqual(manifest['mmproj'].size, 991552288)
        self.assertEqual(manifest['irodori'].path, 'models/speech/sakasegawa--Irodori-TTS-v5-Small-PDD-2step-GGUF/'
                         '56568efbfcd651d05cb5449ecc1e63df684b8d9e1b86f37ed097d4f1ae0f9475/Irodori-TTS-1.3B-PDD-2step-v5-F16.gguf')

    def test_check_never_calls_downloader_or_subprocess(self):
        with patch.object(self.setup, 'urlopen_https', side_effect=AssertionError('network')), \
                patch.object(self.setup.subprocess, 'run', side_effect=AssertionError('subprocess')):
            self.assertEqual(self.setup.main(['--state-dir', str(self.state / 'fresh'), '--check']), 1)
        self.assertFalse((self.state / 'fresh').exists())

    def test_models_apply_installs_only_approved_group_and_reuses_verified_files(self):
        assets = dict(self.setup.load_manifest())
        for name in ('gemma', 'mmproj', 'irodori'):
            assets[name] = self.setup.Asset(name, self.asset.url, self.asset.size,
                                            self.asset.sha256, f'models/{name}.gguf')
        args = ['--state-dir', str(self.state), '--apply', '--download-models']
        with patch.object(self.setup, 'load_manifest', return_value=assets), \
                patch.object(self.setup, 'urlopen_https', side_effect=lambda *a, **k: Response(self.data)) as net, \
                patch.object(self.setup.subprocess, 'run', side_effect=AssertionError('subprocess')):
            self.assertEqual(self.setup.main(args), 0)
            self.assertEqual(net.call_count, 3)
            self.assertEqual(self.setup.main(args), 0)
            self.assertEqual(net.call_count, 3)
        self.assertEqual(sorted(p.name for p in (self.state / 'models').iterdir()),
                         ['gemma.gguf', 'irodori.gguf', 'mmproj.gguf'])
        self.assertFalse((self.state / 'runtime').exists())

    def test_unpack_is_idempotent_and_repairs_missing_or_changed_files(self):
        archive = self.state / 'fixture.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('speech', self.data)
        payload = archive.read_bytes()
        asset = self.setup.Asset('speech_cpu', self.asset.url, len(payload),
                                 hashlib.sha256(payload).hexdigest(), 'runtime/downloads/fixture.zip')
        marker = 'runtime/speech.json'
        selected = {'speech': ('runtime/bin/speech', 0o755)}
        with patch.object(self.setup, 'urlopen_https', side_effect=lambda *a, **k: Response(payload)) as net:
            self.setup.install_archive(self.state, asset, marker, 'zip', selected, 1024)
            output = self.state / 'runtime/bin/speech'
            self.assertEqual(output.read_bytes(), self.data)
            installed = output.stat().st_mtime_ns
            self.setup.install_archive(self.state, asset, marker, 'zip', selected, 1024)
            self.assertEqual(output.stat().st_mtime_ns, installed)
            output.write_bytes(b'corrupted!')
            self.setup.install_archive(self.state, asset, marker, 'zip', selected, 1024)
            self.assertEqual(output.read_bytes(), self.data)
            self.assertEqual(net.call_count, 1)

    def test_install_refuses_to_overwrite_symlink_destination(self):
        archive = self.state / 'fixture.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('speech', self.data)
        payload = archive.read_bytes()
        asset = self.setup.Asset('speech_cpu', self.asset.url, len(payload),
                                 hashlib.sha256(payload).hexdigest(), 'runtime/downloads/fixture.zip')
        output = self.state / 'runtime/bin/speech'
        output.parent.mkdir(parents=True)
        target = self.state / 'unrelated'
        target.write_bytes(b'keep')
        output.symlink_to(target)
        selected = {'speech': ('runtime/bin/speech', 0o755)}
        with patch.object(self.setup, 'urlopen_https', side_effect=lambda *a, **k: Response(payload)):
            with self.assertRaisesRegex(self.setup.SetupError, 'symlink'):
                self.setup.install_archive(self.state, asset, 'runtime/speech.json', 'zip', selected, 1024)
        self.assertEqual(target.read_bytes(), b'keep')
        self.assertTrue(output.is_symlink())

    def test_backend_change_refused_for_existing_native_bundle(self):
        identity = self.setup.native_identity('cpu')
        marker = self.state / self.setup.NATIVE_MARKER
        marker.parent.mkdir()
        marker.write_text(json.dumps({'identity': identity, 'files': {}}))
        with patch.object(self.setup.subprocess, 'run', side_effect=AssertionError('build')):
            self.assertEqual(self.setup.main(['--state-dir', str(self.state), '--apply', '--build-native']), 1)
        self.assertEqual(json.loads(marker.read_text())['identity'], identity)

    def test_python_check_requires_venv_for_actual_interpreter_version(self):
        venv = self.state / 'runtime/venv'
        interpreter = venv / 'bin/python'
        interpreter.parent.mkdir(parents=True)
        interpreter.write_text('fixture')
        interpreter.chmod(0o755)
        packages = venv / 'lib/python3.12/site-packages'
        for name, version in self.setup.requirements(False).items():
            metadata = packages / f'{name}-{version}.dist-info/METADATA'
            metadata.parent.mkdir(parents=True)
            metadata.write_text(f'Name: {name}\nVersion: {version}\n')
        (venv / 'pyvenv.cfg').write_text('include-system-site-packages = false\nversion = 3.14.0\n')
        self.assertFalse(self.setup.python_ready(self.state, False))
        (venv / 'pyvenv.cfg').write_text('include-system-site-packages = false\nversion = 3.12.0\n')
        self.assertTrue(self.setup.python_ready(self.state, False))

    def test_archive_member_path_type_and_size_are_checked_before_publish(self):
        archive = self.state / 'fixture.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            bad = zipfile.ZipInfo('speech')
            bad.create_system = 3
            bad.external_attr = 0o120777 << 16
            zf.writestr(bad, '../../wrong')
        with self.assertRaisesRegex(self.setup.SetupError, 'regular file'):
            self.setup.extract_selected(archive, 'zip', self.state, {'speech': ('speech', 0o755)}, 1024)
        self.assertFalse((self.state / 'speech').exists())

    def test_installed_model_must_not_be_writable_by_other_users(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(self.data)
        self.dest.chmod(0o666)
        self.assertFalse(self.setup.matches(self.dest, self.asset.size, self.asset.sha256))

    def test_download_is_verified_before_becoming_visible_and_idempotent(self):
        def open_response(request, timeout):
            self.assertFalse(self.dest.exists())
            self.assertIsNone(request.get_header('Range'))
            return Response(self.data, headers={'Content-Length': '10'})
        self.assertEqual(self.setup.download(self.state, self.asset, opener=open_response), self.dest)
        self.assertEqual(self.dest.read_bytes(), self.data)
        self.assertFalse(self.part.exists())
        self.setup.download(self.state, self.asset, opener=lambda *args, **kwargs: self.fail('network'))

    def test_short_download_resumes_with_exact_content_range(self):
        with self.assertRaisesRegex(self.setup.SetupError, 'short'):
            self.setup.download(self.state, self.asset, opener=lambda *a, **k: Response(self.data[:4]))
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.part.read_bytes(), self.data[:4])

        def resume(request, timeout):
            self.assertEqual(request.get_header('Range'), 'bytes=4-')
            return Response(self.data[4:], 206, {'Content-Range': 'bytes 4-9/10', 'Content-Length': '6'})
        self.setup.download(self.state, self.asset, opener=resume)
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_ignored_range_restarts_not_appends(self):
        self.part.parent.mkdir()
        self.part.write_bytes(b'WRONG')
        self.setup.download(self.state, self.asset, opener=lambda *a, **k: Response(self.data))
        self.assertEqual(self.dest.read_bytes(), self.data)

    def test_bad_content_range_preserves_the_partial(self):
        self.part.parent.mkdir()
        self.part.write_bytes(self.data[:4])
        with self.assertRaisesRegex(self.setup.SetupError, 'Content-Range'):
            self.setup.download(self.state, self.asset, opener=lambda *a, **k: Response(
                self.data[4:], 206, {'Content-Range': 'bytes 3-8/10'}))
        self.assertEqual(self.part.read_bytes(), self.data[:4])
        self.assertFalse(self.dest.exists())

    def test_oversize_or_wrong_hash_never_replaces_existing_file(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(b'old')
        for data, error in ((b'x' * 11, 'size'), (b'x' * 10, 'SHA-256')):
            with self.subTest(error=error), self.assertRaisesRegex(self.setup.SetupError, error):
                self.setup.download(self.state, self.asset, opener=lambda *a, **k: Response(data))
            self.assertFalse(self.part.exists())
            self.assertEqual(self.dest.read_bytes(), b'old')

    def test_symlinked_download_parent_is_not_followed(self):
        outside = self.state / 'other'
        outside.mkdir()
        self.dest.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(self.setup.SetupError, 'symlink'):
            self.setup.download(self.state, self.asset, opener=lambda *a, **k: self.fail('network'))
        self.assertEqual(list(outside.iterdir()), [])

    def test_hardlinked_partial_is_not_modified(self):
        self.part.parent.mkdir()
        target = self.state / 'unrelated'
        target.write_bytes(b'old')
        os.link(target, self.part)
        with self.assertRaisesRegex(self.setup.SetupError, 'link'):
            self.setup.download(self.state, self.asset, opener=lambda *a, **k: self.fail('network'))
        self.assertEqual(target.read_bytes(), b'old')

    def test_zip_publishes_only_selected_files_with_fixed_execution_mode(self):
        archive = self.state / 'fixture.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('package/speech', b'speech bytes')
            zf.writestr('package/extra.h', b'not installed')
        stage = self.state / 'stage'
        stage.mkdir()
        self.setup.extract_selected(archive, 'zip', stage, {'package/speech': ('bin/speech', 0o755)}, 1024)
        binary = stage / 'bin/speech'
        self.assertEqual(binary.read_bytes(), b'speech bytes')
        self.assertEqual(binary.stat().st_mode & 0o777, 0o755)
        self.assertEqual(sorted(p.name for p in (stage / 'bin').iterdir()), ['speech'])

    def test_zip_traversal_is_rejected_even_for_an_unselected_member(self):
        archive = self.state / 'fixture.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('../../escape', b'no')
        with self.assertRaisesRegex(self.setup.SetupError, 'unsafe archive path'):
            self.setup.extract_selected(archive, 'zip', self.state, {}, 1024)

    def test_tar_bounds_hidden_pax_metadata(self):
        archive = self.state / 'fixture.tar.bz2'
        with tarfile.open(archive, 'w:bz2', format=tarfile.PAX_FORMAT) as tf:
            member = tarfile.TarInfo('package/tokens.txt')
            member.pax_headers = {'comment': 'x' * 30000}
            member.size = len(self.data)
            tf.addfile(member, io.BytesIO(self.data))
        with self.assertRaisesRegex(self.setup.SetupError, 'expanded size'):
            self.setup.extract_selected(archive, 'tar.bz2', self.state,
                                        {member.name: ('tokens.txt', 0o644)}, 1024)
        self.assertFalse((self.state / 'tokens.txt').exists())

    def test_valid_tar_extracts_only_the_selected_model_and_tokens(self):
        archive = self.state / 'fixture.tar.bz2'
        with tarfile.open(archive, 'w:bz2') as tf:
            for name in ('model.int8.onnx', 'tokens.txt', 'README.md'):
                member = tarfile.TarInfo(f'{self.setup.SENSEVOICE_DIR}/{name}')
                member.size = len(self.data)
                tf.addfile(member, io.BytesIO(self.data))
        stage = self.state / 'stage'
        stage.mkdir()
        self.setup.extract_selected(archive, 'tar.bz2', stage, self.setup.ASR_FILES, 1024)
        model_dir = stage / 'models/sensevoice'
        self.assertEqual(sorted(p.name for p in model_dir.iterdir()), ['model.int8.onnx', 'tokens.txt'])
        self.assertEqual((model_dir / 'tokens.txt').read_bytes(), self.data)

    def test_concurrent_prepare_is_rejected(self):
        with self.setup.apply_lock(self.state):
            with self.assertRaisesRegex(self.setup.SetupError, 'already running'), self.setup.apply_lock(self.state):
                self.fail('lock acquired twice')

    def test_tar_rejects_selected_symlinks(self):
        archive = self.state / 'fixture.tar.bz2'
        with tarfile.open(archive, 'w:bz2') as tf:
            link = tarfile.TarInfo('package/model.int8.onnx')
            link.type = tarfile.SYMTYPE
            link.linkname = '../../secret'
            tf.addfile(link)
        with self.assertRaisesRegex(self.setup.SetupError, 'regular file'):
            self.setup.extract_selected(archive, 'tar.bz2', self.state,
                                        {link.name: ('model.int8.onnx', 0o644)}, 1024)
        self.assertFalse((self.state / 'model.int8.onnx').exists())

    def test_extraction_size_bound_is_checked_before_writing(self):
        archive = self.state / 'fixture.tar.bz2'
        with tarfile.open(archive, 'w:bz2') as tf:
            member = tarfile.TarInfo('package/tokens.txt')
            member.size = len(self.data)
            tf.addfile(member, io.BytesIO(self.data))
        with self.assertRaisesRegex(self.setup.SetupError, 'size'):
            self.setup.extract_selected(archive, 'tar.bz2', self.state,
                                        {member.name: ('tokens.txt', 0o644)}, 9)
        self.assertFalse((self.state / 'tokens.txt').exists())
