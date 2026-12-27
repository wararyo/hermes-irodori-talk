// マイクとスピーカー。AudioContextは必ずユーザー操作の中で作る (iOSの自動再生制限)。
// Androidのブラウザでは、マイクを開いてから作る。先に作ると声がメディアの音になり、会話中の音量ボタン (通話の音量) が効かない。
// アプリ (1.9以降) は音量ボタンを声に合わせるので、先に作ってメディアの音にする。通話の音量と違い、0まで下げられる。
const APP = window.IrodoriTalkApp?.voice && window.IrodoriTalkApp;
const MIC_FIRST = /Android/.test(navigator.userAgent) && !APP;

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

export class AudioIO {
  constructor(on) { this.on = on; }

  async open() {
    if (!navigator.mediaDevices?.getUserMedia) throw Object.assign(new Error("insecure"), { name: "InsecureError" });
    // iOS 17以降: 着信モードを避けつつ録音と再生を両立させる
    if (navigator.audioSession) try { navigator.audioSession.type = "play-and-record"; } catch { /* 未対応 */ }
    const early = MIC_FIRST ? null : this.speaker();
    try {
      if (APP) { await early; await this.media(); }
      this.stream = await this.mic();
      await (early || this.speaker());
      await this.connect();
    } catch (e) { this.close(); throw e; }
  }
  speaker(latencyHint = "interactive") {
    const ctx = this.ctx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint });
    ctx.addEventListener("statechange", () => { if (ctx === this.ctx) this.on.suspended(ctx.state !== "running"); });
    return ctx.resume();
  }
  // アプリ: WebViewは使い終わった声の出口を約5秒残し、同じ条件なら使い回す。通話の音のものに当たったら、新しく作らせる。
  // 条件はバッファの長さで変える。端末ごとの長さより短い指定は丸められて同じになるので、今の長さの倍数にする
  async media() {
    const base = this.ctx.baseLatency;
    for (const n of [2, 3, 4]) {
      await wait(150);
      if (this.closed || !APP.voice()) return;
      const old = this.ctx, resumed = this.speaker(base * n);
      old.close().catch(() => {}); await resumed;
    }
  }
  mic() {
    return navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false,
    });
  }
  async connect() {
    await this.ctx.audioWorklet.addModule("worklet.js");
    this.node = new AudioWorkletNode(this.ctx, "irodori-talk", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
    this.node.port.onmessage = ({ data: m }) => (m.t === "mic" ? this.on.mic(m.pcm, m.level) : m.t === "state" ? this.saved(m.state) : this.on.position(m));
    this.src = this.ctx.createMediaStreamSource(this.stream);
    this.src.connect(this.node); this.node.connect(this.ctx.destination);
    this.stream.getAudioTracks()[0].addEventListener("ended", () => this.on.lost());
  }
  // アプリ: 声の出口が変わったとき。音量の決まり方が途中で変わり一瞬大きく鳴るので、落ち着くまで声を止め、続きから鳴らす
  async move(place, route) {
    this.post({ t: "hush", on: true });
    await wait(60);
    if (place === "ear") { route(true); await wait(900); }
    // 作り直した直後に出口が切れ、通話の音で作り直されることがたまにあるので、スピーカーではメディアの音になるまで繰り返す
    else for (let i = 0; i < 3; i++) {
      await this.reopen();
      if (this.closed) return;
      if (place === "speaker") route(false);
      await wait(place === "headset" ? 1200 : 300); // Bluetoothは、つながって鳴り始めるまでに時間がかかる
      if (this.closed) return;
      if (place === "headset" || !APP.voice()) break;
    }
    this.post({ t: "hush", on: false });
  }
  // WebViewは、マイクを開くときにだけ機器を選び、声の出口を作るときにだけ音の種類を決める。両方を作り直し、途中の声は引き継ぐ
  async reopen() {
    const node = this.node, late = this.late = []; // 作り直す間に届いたものは、後で渡す
    const state = await Promise.race([new Promise((r) => { this.saved = r; node.port.postMessage({ t: "save" }); }), wait(1000)]);
    if (this.closed) return;
    if (!state) throw new Error("worklet");
    this.stream.getTracks().forEach((t) => t.stop());
    const old = this.ctx; this.ctx = null; await old.close();
    await wait(150);
    if (this.closed) return;
    await this.speaker(); await this.media();
    if (this.closed) return;
    const stream = await this.mic();
    if (this.closed) { stream.getTracks().forEach((t) => t.stop()); return; }
    this.stream = stream;
    await this.connect();
    if (this.closed) return;
    this.late = null; this.post({ t: "load", state });
    for (const [m, transfer] of late) this.post(m, transfer);
  }
  configure(f) { this.post({ t: "config", ...f }); }
  post(m, transfer) { if (this.late) this.late.push([m, transfer]); else this.node?.port.postMessage(m, transfer || []); }
  play(epoch, pcm, bc) { this.post({ t: "audio", epoch, pcm, bc }, [pcm.buffer]); }
  resume() { return this.ctx?.resume(); }
  close() {
    this.closed = true;
    this.stream?.getTracks().forEach((t) => t.stop());
    const ctx = this.ctx; this.ctx = this.node = this.stream = null;
    if (ctx?.state !== "closed") ctx?.close().catch(() => {});
  }
}
