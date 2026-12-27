"""python -m server で起動する。"""
import argparse
import asyncio
import os
import signal
import socket
import ssl
import subprocess
import time
import urllib.request
from pathlib import Path

from aiohttp import web

from .app import App
from .brain import AsyncBrain, Brain
from .config import load, load_prompts
from .hermes import Hermes
from .shim import Shim
from .speech import Asr, Tts


def log(message):
    print(f"[server] {message}", flush=True)


def start_speech(cfg):
    """speech.cpp を子プロセスで起動する。使わない設定なら None。"""
    if not cfg.spawn:
        return None
    args = [cfg.spawn, "serve", cfg.model, "--host", "127.0.0.1", "--port", cfg.url.rsplit(":", 1)[1], "--codec-decoder", cfg.codec_decoder]
    if cfg.ref_wav and cfg.voice_file and not Path(cfg.voice_file).is_file():
        log("参照音声を変換しています")
        subprocess.run([cfg.spawn, "voice", cfg.model, cfg.ref_wav, cfg.voice_file], check=True)
    if cfg.voice_file:
        args += ["--add-voice", f"{cfg.voice}={cfg.voice_file}"]
    return subprocess.Popen(args)


def wait_speech(cfg, child, timeout=600):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child and child.poll() is not None:
            raise SystemExit(f"speech.cpp が終了しました (code={child.returncode})")
        try:
            with urllib.request.urlopen(f"{cfg.url}/health", timeout=2):
                return
        except OSError:
            time.sleep(0.3)
    raise SystemExit("speech.cpp が応答しません")


async def main(cfg):
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    except NotImplementedError:  # Windows
        pass
    child = start_speech(cfg.tts)
    try:
        m = cfg.model
        t0 = time.monotonic()

        def make():
            faces = bool(cfg.persona.faces or cfg.tts.emotion)  # 表情を選ぶための1本を足す。会話に使える長さは変えない
            shim = Shim(m.shim, m.gguf, m.mmproj, m.llama_dir, m.n_ctx * 3 // 2 if faces else m.n_ctx, m.n_gpu_layers, 3 if faces else 2)
            brain = Brain(shim, m, load_prompts(cfg.persona), cfg.hermes.mode != "off", faces)
            brain.warmup()
            log(f"モデルの準備ができました ({time.monotonic() - t0:.1f}s, 上限 {shim.limit} / 前置き {brain.sys[0]} トークン)")
            return brain
        brain, tts = AsyncBrain(make), Tts(cfg.tts, vars(cfg.voice_style))
        await asyncio.gather(brain.start(), asyncio.to_thread(wait_speech, cfg.tts, child))
        await tts.start()
        await tts.say("準備ができました。")
        asr = await asyncio.to_thread(Asr, cfg.asr) if cfg.asr.model_dir else None
        if not asr:
            log("ASRなし: 文字起こしと、委譲の出し損ねの回収を行いません")
        tls = None
        if cfg.server.tls_cert:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(cfg.server.tls_cert, cfg.server.tls_key)
        runner = web.AppRunner(App(cfg, brain, tts, asr, Hermes(cfg.hermes)).build(), access_log=None)
        await runner.setup()
        if (fd := os.environ.get("IRODORI_TALK_LISTEN_FD")) is not None:
            listener = socket.socket(fileno=int(fd))
            listener.set_inheritable(False)
            if (listener.getsockname() != ("127.0.0.1", cfg.server.port)
                    or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
                listener.close()
                raise ValueError("invalid managed session server listener")
            site = web.SockSite(runner, listener, ssl_context=tls)
        else:
            site = web.TCPSite(runner, cfg.server.host, cfg.server.port, ssl_context=tls, shutdown_timeout=3)
        await site.start()
        log(f"待ち受け中 {'https' if tls else 'http'}://{cfg.server.host}:{cfg.server.port}/")
        try:
            while child is None or child.poll() is None:
                await asyncio.sleep(1)
            raise SystemExit("speech.cpp が終了しました")
        finally:
            await runner.cleanup()
            await tts.close()
    finally:
        if child:
            child.terminate()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                child.kill()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m server")
    parser.add_argument("--config", default=os.environ.get("IRODORI_TALK_CONFIG"), help="config.toml の上書き用ファイル")
    config = load(parser.parse_args().config)
    try:
        asyncio.run(main(config))
    except (KeyboardInterrupt, asyncio.CancelledError):
        log("終了します")
