// マイク捕捉と再生を1つのAudioWorkletで行う。レート変換もここで行い、端末のサンプルレートには依存しない。
class IrodoriTalkProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.inRate = 16000; this.frame = 1280; this.outRate = 24000; this.prebuffer = 0;
    this.queue = []; this.qlen = 0; this.head = 0; // 本編
    this.bc = []; this.bcHead = 0;                  // 相槌 (本編の再生位置には数えない)
    this.epoch = 0; this.played = 0; this.frac = 0; this.started = false;
    this.gain = 1; this.target = 1; this.held = false; this.fade = null; this.muted = false;
    this.hush = false; this.vol = 1; // 音の出口を切り替える間だけ、声を止める
    this.outAcc = 0; this.outN = 0; this.tick = 0; this.lastPost = "";
    this.setIn();
    this.port.onmessage = ({ data: m }) => this.on(m);
  }
  setIn() {
    this.ratio = sampleRate / this.inRate; this.buf = new Float32Array(this.frame); this.n = 0; this.phase = 0;
    // 折り返し防止の窓付きsinc (出力ナイキストの0.92倍で遮断)
    const taps = this.ratio > 1.01 ? 2 * Math.ceil(8 * this.ratio) + 1 : 1, fc = 0.46 / this.ratio, mid = (taps - 1) / 2;
    this.fir = new Float32Array(taps); let sum = 0;
    for (let i = 0; i < taps; i++) {
      const x = i - mid, w = taps === 1 ? 1 : 0.5 - 0.5 * Math.cos((2 * Math.PI * (i + 1)) / (taps + 1));
      this.fir[i] = (x === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * x) / (Math.PI * x)) * w; sum += this.fir[i];
    }
    for (let i = 0; i < taps; i++) this.fir[i] /= sum;
    this.hist = new Float32Array(taps + 1);
  }
  on(m) {
    if (m.t === "config") { Object.assign(this, { inRate: m.inRate, frame: m.frame, outRate: m.outRate, prebuffer: m.prebuffer || 0 }); this.setIn(); }
    else if (m.t === "epoch") this.setEpoch(m.epoch);
    else if (m.t === "audio") {
      if (m.bc) { this.bc.push(m.pcm); return; }
      if (m.epoch < this.epoch) return; // 割り込み済みの世代は捨てる
      if (m.epoch > this.epoch) this.setEpoch(m.epoch);
      this.queue.push(m.pcm); this.qlen += m.pcm.length;
    } else if (m.t === "flush") {
      this.fade = { pcm: this.peek(Math.round(this.outRate * 0.012)), i: 0 };
      this.setEpoch(m.epoch);
    } else if (m.t === "mode") { this.held = m.mode === "hold"; this.target = m.mode === "duck" ? 0.45 : m.mode === "hold" ? 0 : 1; }
    else if (m.t === "mute") this.muted = m.on;
    else if (m.t === "hush") this.hush = m.on;
    else if (m.t === "save") this.port.postMessage({ t: "state", state: { ...this } }); // 出口を作り直すとき、次のものへ引き継ぐ
    else if (m.t === "load") { Object.assign(this, m.state); this.setIn(); }
  }
  setEpoch(e) { this.epoch = e; this.queue = []; this.qlen = 0; this.head = 0; this.played = 0; this.frac = 0; this.started = false; this.held = false; this.target = 1; }
  peek(n) {
    const out = new Float32Array(n); let k = 0, h = this.head;
    for (const q of this.queue) { for (; h < q.length && k < n; h++) out[k++] = q[h]; h = 0; if (k >= n) break; }
    for (let i = 0; i < n; i++) out[i] *= (1 - i / n) * this.gain;
    return out;
  }
  process([input], [output]) {
    const mic = input[0];
    if (mic) for (let i = 0; i < mic.length; i++) this.capture(this.muted ? 0 : mic[i]);
    const out = output[0], step = this.outRate / sampleRate;
    if (!this.started && this.qlen >= Math.max(1, this.prebuffer)) this.started = true;
    for (let i = 0; i < out.length; i++) {
      this.gain += (this.target - this.gain) * 0.004; this.vol += ((this.hush ? 0 : 1) - this.vol) * 0.004;
      let v = 0;
      const hushed = this.hush && this.vol < 0.02, stop = hushed || (this.held && this.gain < 0.02);
      if (this.started && this.qlen > 1 && !stop) {
        const q = this.queue[0], a = q[this.head];
        const b = this.head + 1 < q.length ? q[this.head + 1] : this.queue[1] ? this.queue[1][0] : a;
        v = (a + (b - a) * this.frac) * this.gain;
        this.frac += step;
        while (this.frac >= 1 && this.qlen > 0) { this.frac -= 1; this.head++; this.qlen--; this.played++; if (this.head >= this.queue[0].length) { this.queue.shift(); this.head = 0; if (!this.queue.length) break; } }
      } else if (this.qlen <= 1 && this.started) { this.played += this.qlen; this.qlen = 0; this.queue = []; this.head = 0; this.started = false; }
      if (this.fade) { const k = Math.floor(this.fade.i); if (k < this.fade.pcm.length) { v += this.fade.pcm[k]; this.fade.i += step; } else this.fade = null; }
      if (this.bc.length && !hushed) {
        const q = this.bc[0], k = Math.floor(this.bcHead); v += q[k]; this.bcHead += step;
        if (this.bcHead >= q.length) { this.bc.shift(); this.bcHead = 0; }
      }
      v = hushed ? 0 : v * this.vol; out[i] = v; this.outAcc += v * v; this.outN++;
    }
    for (let c = 1; c < output.length; c++) output[c].set(out);
    if (++this.tick % 24 === 0) { // 約60ms毎
      const level = Math.sqrt(this.outAcc / this.outN); this.outAcc = this.outN = 0;
      const key = `${this.epoch}:${this.played}:${this.qlen}:${level > 0}`;
      if (key !== this.lastPost) { this.lastPost = key; this.port.postMessage({ t: "pos", epoch: this.epoch, played: this.played, queued: this.qlen, level }); }
    }
    return true;
  }
  capture(x) {
    const H = this.hist, F = this.fir, n = F.length;
    H.copyWithin(0, 1); H[n] = x;
    this.phase += 1;
    while (this.phase >= this.ratio) {
      this.phase -= this.ratio;
      const f = Math.min(1, this.phase); let a = 0, b = 0; // f: 直近サンプルから見た過去方向の端数
      for (let i = 0; i < n; i++) { a += F[i] * H[i + 1]; b += F[i] * H[i]; }
      this.buf[this.n++] = a + (b - a) * f;
      if (this.n === this.frame) {
        let s = 0; for (const v of this.buf) s += v * v;
        const pcm = this.buf; this.buf = new Float32Array(this.frame); this.n = 0;
        this.port.postMessage({ t: "mic", pcm, level: Math.sqrt(s / this.frame) }, [pcm.buffer]);
      }
    }
  }
}
registerProcessor("irodori-talk", IrodoriTalkProcessor);
