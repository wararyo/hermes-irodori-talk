"""リアルな所有者ソケットと HTTP だけを使い、Hermes やモデルを起動しない。"""
import asyncio
import hmac
import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from hermes_plugin.host import channel, layout
from hermes_plugin.native import Role, owner_socket, run
from hermes_plugin.supervisor import OWNER_FD, Supervisor


def launch(state, behavior, ports):
    key = b"fixture proof secret"
    roles = tuple(Role(name, (sys.executable, __file__, 'child', str(state), behavior, str(port), name),
                       port, {**layout.system_env(), 'FIXTURE_KEY': key.hex()}, proof=key if name == 'server' else None)
                  for name, port in zip(('speech', 'bridge', 'server'), ports))
    if behavior == 'bridge-detached':
        from dataclasses import replace
        role = roles[1]
        role = replace(role, argv=(sys.executable, '-I', str(ROOT / 'app/bridge.py')), env={
            **layout.system_env(), 'HERMES_HOME': str(state / 'empty-profile'), 'IRODORI_TALK_MANAGED': '1',
            'IRODORI_TALK_NATIVE_MANAGED': '1', 'IRODORI_TALK_BRIDGE_GATEWAY': '0',
            'IRODORI_TALK_BRIDGE_BASE': str(state), 'IRODORI_TALK_BRIDGE_PORT': str(role.port),
        })
        roles = (roles[0], role, roles[2])
    with owner_socket(int(os.environ[OWNER_FD])) as owner:
        return run(state, roles, channel.Owner(owner))


async def own(state, behavior, ports):
    proc = Supervisor((sys.executable, __file__, 'launch', str(state), behavior, *map(str, ports)),
                      env=layout.system_env(), cwd=ROOT, health_interval=.05)
    proc.start()
    try:
        while proc.state != 'ready':
            await asyncio.sleep(.03)
        (state / 'ready').touch()
        await asyncio.Event().wait()
    finally:
        await proc.stop()


def pause():
    while True:
        time.sleep(60)


def orphan(state):
    """直接の子が終わっても残ろうとする孫を起動する。"""
    if sys.platform == 'win32':
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        process = subprocess.Popen([sys._base_executable, '-c', 'import time; time.sleep(60)'], creationflags=flags)
        (state / 'grandchild.pid').write_text(str(process.pid))
        return
    # The direct child takes the default SIGTERM; a stubborn descendant outlives it.
    reader, writer = os.pipe()
    if os.fork() == 0:
        os.close(reader)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        (state / 'grandchild.pid').write_text(str(os.getpid()))
        os.close(writer)
        pause()
    os.close(writer)
    os.read(reader, 1)
    os.close(reader)


def child(state, behavior, port, name):
    if behavior == 'ignore-term':
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if behavior == 'orphan' and name == 'server':
        orphan(state)
    (state / f'{name}.pid').write_text(str(os.getpid()))
    if behavior == 'no-speech-listener' and name == 'speech':
        pause()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if challenge := self.headers.get('X-Irodori-Talk-Health-Challenge'):
                proof = hmac.digest(bytes.fromhex(os.environ['FIXTURE_KEY']), challenge.encode(), 'sha256').hex()
                self.send_header('X-Irodori-Talk-Health-Proof', proof)
            self.end_headers()
            if name == 'bridge':
                self.wfile.write(json.dumps({'gateway_connected': True}).encode())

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
