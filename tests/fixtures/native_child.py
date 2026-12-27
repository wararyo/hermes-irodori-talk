"""リアルな所有者ソケットと HTTP だけを使い、Hermes やモデルを起動しない。"""
import asyncio
import hmac
import http.server
import os
import signal
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from hermes_plugin.native import Role, owner_socket, run
from hermes_plugin.supervisor import OWNER_FD, Supervisor


def launch(state, behavior, ports):
    key = b"fixture proof secret"
    roles = tuple(Role(name, (sys.executable, __file__, 'child', str(state), behavior, str(port), name),
                       port, {'FIXTURE_KEY': key.hex()}, proof=key if name == 'server' else None)
                  for name, port in zip(('speech', 'bridge', 'server'), ports))
    with owner_socket(int(os.environ[OWNER_FD])) as channel:
        return run(state, roles, channel)


async def own(state, behavior, ports):
    proc = Supervisor((sys.executable, __file__, 'launch', str(state), behavior, *map(str, ports)),
                      env={}, cwd=ROOT, health_interval=.05)
    proc.start()
    try:
        while proc.state != 'ready':
            await asyncio.sleep(.03)
        (state / 'ready').touch()
        await asyncio.Event().wait()
    finally:
        await proc.stop()


def child(state, behavior, port, name):
    if behavior == 'ignore-term':
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (state / f'{name}.pid').write_text(str(os.getpid()))
    if behavior == 'no-speech-listener' and name == 'speech':
        signal.pause()
        return

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if challenge := self.headers.get('X-Irodori-Talk-Health-Challenge'):
                proof = hmac.digest(bytes.fromhex(os.environ['FIXTURE_KEY']), challenge.encode(), 'sha256').hex()
                self.send_header('X-Irodori-Talk-Health-Proof', proof)
            self.end_headers()

    server = http.server.HTTPServer(('127.0.0.1', port), Handler, bind_and_activate=False)
    if 'IRODORI_TALK_LISTEN_FD' in os.environ:
        server.socket.close()
        server.socket = socket.socket(fileno=int(os.environ['IRODORI_TALK_LISTEN_FD']))
    else:
        server.server_bind()
        server.server_activate()
    with server:
        server.serve_forever()


if __name__ == '__main__':
    mode, folder, behavior, *values = sys.argv[1:]
    state = Path(folder)
    if mode == 'child':
        child(state, behavior, int(values[0]), values[1])
    elif mode == 'launch':
        os.umask(0o077)
        raise SystemExit(launch(state, behavior, list(map(int, values))))
    else:
        asyncio.run(own(state, behavior, list(map(int, values))))
