"""Hermes Gateway の代わりに、制御用の名前付きパイプで1行ずつ応答する。"""
import _winapi
import io
import threading

from hermes_plugin.host.windows.gateway import pipe_name


class PipeServer:
    """handler は socketserver.StreamRequestHandler の派生クラス。rfile と wfile だけを使う。"""

    def __init__(self, home, handler):
        self.name, self.handler, self.stopping = pipe_name(home), handler, False
        self.pipe = self._create()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _create(self):
        return _winapi.CreateNamedPipe(self.name, _winapi.PIPE_ACCESS_DUPLEX, 0, _winapi.PIPE_UNLIMITED_INSTANCES,
                                       65536, 65536, 0, _winapi.NULL)

    def _run(self):
        while not self.stopping:
            pipe = self.pipe
            try:
                _winapi.ConnectNamedPipe(pipe)
            except OSError:
                pass  # 待つ前につながっていた
            self.pipe = None if self.stopping else self._create()
            try:
                data = b""
                while not data.endswith(b"\n"):
                    data += _winapi.ReadFile(pipe, 65536)[0]
                request = self.handler.__new__(self.handler)
                request.rfile, request.wfile = io.BytesIO(data), io.BytesIO()
                request.handle()
                _winapi.WriteFile(pipe, request.wfile.getvalue())
                _winapi.ReadFile(pipe, 1)  # 相手が読み終えて閉じるまで待つ
            except OSError:
                pass
            finally:
                _winapi.CloseHandle(pipe)

    def close(self):
        self.stopping = True
        try:
            _winapi.CloseHandle(_winapi.CreateFile(self.name, _winapi.GENERIC_READ, 0, _winapi.NULL,
                                                   _winapi.OPEN_EXISTING, 0, _winapi.NULL))
        except OSError:
            pass
        self.thread.join(2)
