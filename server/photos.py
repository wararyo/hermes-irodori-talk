"""受け取った写真の保管。添付待ちかどうかは会話側だけで管理する。"""
import os
import re
import tempfile
import threading
import time
from pathlib import Path

ID = re.compile(r"[0-9a-f]{32}")
TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def extension(data):
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return None


class PhotoStore:
    def __init__(self, cfg):
        self.cfg = cfg
        self.root = Path(cfg.dir)
        self.lock = threading.Lock()
        self._saved_ns = 0

    def save(self, photo_id, suffix, data):
        with self.lock:
            if len(data) > self.cfg.max_gb * 10**9:
                return False
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as tmp:
                pending = Path(tmp.name)
                try:
                    tmp.write(data)
                    tmp.close()
                    # ファイルシステムの時刻は粗く、続けて保存すると同じになる。古い順に消せるよう、必ず前より新しくする。
                    self._saved_ns = max(time.time_ns(), self._saved_ns + 1000)
                    os.utime(pending, ns=(self._saved_ns, self._saved_ns))
                    os.replace(pending, self.root / (photo_id + suffix))
                finally:
                    pending.unlink(missing_ok=True)
            self._prune()
            return True

    def get(self, photo_id):
        if not ID.fullmatch(photo_id):
            return None
        with self.lock:
            for suffix, mime in TYPES.items():
                path = self.root / (photo_id + suffix)
                try:
                    if not path.is_symlink() and path.stat().st_mtime >= time.time() - self.cfg.keep_days * 86400:
                        return path.read_bytes(), mime
                except FileNotFoundError:
                    pass
        return None

    def prune(self):
        with self.lock:
            self._prune()

    def _prune(self):
        if not self.root.is_dir():
            return
        cutoff = time.time() - self.cfg.keep_days * 86400
        files = []
        for path in self.root.iterdir():
            if path.suffix not in TYPES or not ID.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            if stat.st_mtime < cutoff:
                path.unlink(missing_ok=True)
            else:
                files.append((stat.st_mtime_ns, path, stat.st_size))
        total = sum(size for _, _, size in files)
        for _, path, size in sorted(files):
            if total <= self.cfg.max_gb * 10**9:
                break
            path.unlink(missing_ok=True)
            total -= size
