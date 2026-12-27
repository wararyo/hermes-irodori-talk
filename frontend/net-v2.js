// session-server 用の通信 (docs/protocol-v2.md)。制御はJSON、音声はバイナリ。
export class LinkV2 {
  constructor(on) { this.on = on; this.jobs = new Map(); }
  open() {
    this.ws = new WebSocket(`${location.origin.replace(/^http/, "ws")}/ws`);
    this.ws.binaryType = "arraybuffer";
    this.ws.onopen = () => this.send({ type: "hello", protocol: 2, session: LinkV2.session, debug: /[?&]debug\b/.test(location.search) });
    this.ws.onmessage = ({ data }) => (typeof data === "string" ? this.event(JSON.parse(data)) : this.audio(data));
    this.ws.onclose = () => this.on.close(this.reason || "");
  }
  audio(data) {
    const v = new DataView(data), kind = v.getUint8(0), src = new Int16Array(data, 8), pcm = new Float32Array(src.length);
    for (let i = 0; i < src.length; i++) pcm[i] = src[i] / 32768;
    this.on.audio(v.getUint32(4, true), pcm, kind === 2);
  }
  event(m) {
    switch (m.type) {
      case "ready":
        LinkV2.session = m.session; // 通信が切れても、画面を開いている間は続きから話せる
        if (m.history) this.on.past(m.history);
        this.rate = m.audio.out_rate; this.jobs.clear(); this.on.task({ status: "done" });
        this.on.open({ inRate: m.audio.in_rate, frame: m.audio.in_frame, outRate: m.audio.out_rate, prebuffer: 0 }); this.on.flush(m.epoch);
        break;
      case "state": this.on.state(m.state); break;
      case "reply": this.on.reply(m.epoch); break;
      case "caption": this.on.caption(m); break;
      case "face": this.on.face(m); break;
      case "flush": this.on.flush(m.epoch); break;
      case "mode": this.on.mode(m.mode); break;
      case "heard": this.on.heard(m.text, m.epoch, m.photo); break;
      case "photo": this.on.photo(m); break;
      case "card": this.on.card(m); break;
      case "backchannel": this.on.backchannel(m.text); break;
      case "task": this.task(m); break;
      case "error": if (m.code) this.reason = m.code; else this.on.error(m.message); break;
      default: if (m.type.startsWith("debug.")) console.debug(m.type, m);
    }
  }
  task(m) {
    if (m.status === "started") { this.jobs.set(m.id, m); this.on.task(m); return; }
    this.jobs.delete(m.id);
    const next = [...this.jobs.values()].pop();
    this.on.task(next ? { ...next, again: true } : m);
  }
  mic(pcm) {
    if (this.ws.readyState !== 1 || this.ws.bufferedAmount > 64000) return; // 2秒以上詰まったら捨てる
    const out = new Int16Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) out[i] = Math.max(-1, Math.min(1, pcm[i])) * 32767;
    this.ws.send(out);
  }
  position(p) { if (this.rate) this.send({ type: "position", epoch: p.epoch, ms: Math.round((p.played / this.rate) * 1000) }); }
  // 保存と添付予約は別。取り消しも、撮影を始めたときの会話IDと写真IDに対して行う
  async savePhoto(blob, session, signal) {
    return this.photoRequest("api/photo", "POST", session, signal, blob);
  }
  armPhoto(id, session, signal) { return this.photoRequest(`api/photo/${id}`, "PUT", session, signal); }
  dropPhoto(id, session) { return this.photoRequest(`api/photo/${id}`, "DELETE", session); }
  async photoRequest(path, method, session, signal, body) {
    const r = await fetch(path, { method, headers: { "X-Session": session }, body, signal, cache: "no-store" });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  }
  get canCancel() { return true; }
  cancelTask() { const id = [...this.jobs.keys()].pop(); if (id) this.send({ type: "cancel", task: id }); }
  send(m) { if (this.ws.readyState === 1) this.ws.send(JSON.stringify(m)); }
  close() { LinkV2.session = null; this.ws.onclose = null; this.ws.close(); }
}
