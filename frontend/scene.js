// 水辺の情景と水の玉。声が水を動かす: 相手の声は玉の中の水面と湖の波紋に、自分の声は手前からの波紋になる。
const LOOK = {
  day: { sky: ["#8fcbe0", "#d3ecef", "#f7f4ea"], hill: ["#a9cdd0", "#86b3b6"], lake: ["#dbeeee", "#9ccdd3", "#74b3bd"], sun: "#fffbe8", glow: "#fff6d0", y: 0.2, ring: "#ffffff", mine: "#c4401c", orb: ["#e8f8f8", "#6fbcc8", "#2c8799"] },
  evening: { sky: ["#54395f", "#c76d74", "#ffbe86"], hill: ["#8d5468", "#5e3650"], lake: ["#f0a182", "#9a5872", "#4a2a47"], sun: "#ffe7bd", glow: "#ffcf92", y: 0.49, ring: "#ffe6cf", mine: "#ffd9a0", orb: ["#ffe0c6", "#d07f7f", "#6b3a5e"] },
  night: { sky: ["#060f1f", "#0f2740", "#24485c"], hill: ["#13303f", "#0b1f2d"], lake: ["#25495b", "#11293b", "#071320"], sun: "#f5f3df", glow: "#b9dbe3", y: 0.17, ring: "#a8dbe4", mine: "#ff9a6b", orb: ["#24566b", "#5fb9cb", "#1d6d84"] },
};
const HORIZON = 0.56, FLAT = 0.3;

export const sceneAt = (d = new Date()) => { const h = d.getHours(); return h >= 6 && h < 16 ? "day" : h >= 16 && h < 19 ? "evening" : "night"; };

export class Scene {
  constructor(back, orb, meter) {
    this.cv = { back, orb, meter }; this.g = { back: back.getContext("2d"), orb: orb.getContext("2d"), meter: meter.getContext("2d") };
    this.name = "night"; this.state = "idle"; this.voice = this.mic = 0; this.rings = []; this.drips = []; this.last = { ai: 0, me: 0, drip: 0 };
    this.bars = new Array(28).fill(0); this.calm = matchMedia("(prefers-reduced-motion: reduce)");
    new ResizeObserver(() => this.resize()).observe(document.body);
    for (const c of [orb, meter]) new ResizeObserver(() => this.resize()).observe(c); // 玉はカードが出ると小さくなる
    document.addEventListener("visibilitychange", () => this.loop());
    this.resize(); this.loop();
  }
  set(name) { if (name !== this.name) { this.name = name; this.resize(); } }
  levels(voice, mic) { this.voice = Math.max(voice, this.voice * 0.75); this.mic = Math.max(mic, this.mic * 0.75); }
  resize() {
    const r = Math.min(devicePixelRatio || 1, 2);
    for (const [k, c] of Object.entries(this.cv)) {
      const w = c.clientWidth, h = c.clientHeight; if (!w) continue;
      if (c.width !== Math.round(w * r) || c.height !== Math.round(h * r)) { c.width = Math.round(w * r); c.height = Math.round(h * r); }
      this.g[k].setTransform(r, 0, 0, r, 0, 0);
    }
    this.w = this.cv.back.clientWidth; this.h = this.cv.back.clientHeight; this.paint(r);
  }
  // 動かない部分は1枚に描いておく
  paint(r) {
    const { w, h } = this, L = LOOK[this.name], c = (this.still = document.createElement("canvas")); if (!w) return;
    c.width = w * r; c.height = h * r; const g = c.getContext("2d"); g.scale(r, r);
    const hz = h * HORIZON, grad = (y0, y1, cs) => { const q = g.createLinearGradient(0, y0, 0, y1); cs.forEach((v, i) => q.addColorStop(i / (cs.length - 1), v)); return q; };
    let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    g.fillStyle = grad(0, hz, L.sky); g.fillRect(0, 0, w, hz + 1);
    if (this.name === "night") for (let i = 0; i < 110; i++) { g.globalAlpha = 0.15 + rnd() * 0.65; g.fillStyle = "#fff"; const s = rnd() < 0.1 ? 1.1 : 0.6; g.beginPath(); g.arc(rnd() * w, rnd() ** 1.4 * hz * 0.85, s, 0, 7); g.fill(); }
    const sx = w * 0.79, sy = h * L.y, sr = Math.min(w, h) * (this.name === "evening" ? 0.062 : 0.045);
    const glow = g.createRadialGradient(sx, sy, sr * 0.5, sx, sy, sr * 9); glow.addColorStop(0, L.glow); glow.addColorStop(1, L.glow + "00");
    g.globalAlpha = this.name === "night" ? 0.28 : 0.75; g.fillStyle = glow; g.fillRect(0, 0, w, hz); g.globalAlpha = 1;
    g.fillStyle = L.sun; g.beginPath(); g.arc(sx, sy, sr, 0, 7); g.fill();
    // 横にたなびく雲
    g.filter = `blur(${Math.max(8, w * 0.02)}px)`; g.fillStyle = L.sky[2];
    for (let i = 0; i < 7; i++) { g.globalAlpha = this.name === "day" ? 0.75 : 0.22; g.beginPath(); g.ellipse(rnd() * w, hz * (0.12 + rnd() * 0.68), w * (0.12 + rnd() * 0.25), h * (0.006 + rnd() * 0.014), 0, 0, 7); g.fill(); }
    g.filter = "none"; g.globalAlpha = 1;
    L.hill.forEach((col, k) => {
      g.fillStyle = col; g.beginPath(); g.moveTo(0, hz); const a = h * (0.075 - k * 0.035);
      for (let x = 0; x <= w + 6; x += 6) { const t = x / Math.max(w, 500) * 6 + k * 2.3; g.lineTo(x, hz - a * (0.55 + 0.3 * Math.sin(t) + 0.15 * Math.sin(t * 2.7 + 1))); }
      g.lineTo(w + 6, hz); g.fill();
    });
    g.fillStyle = grad(hz, h, L.lake); g.fillRect(0, hz, w, h - hz);
    // 光の道: 横長のきらめきを、手前ほど広くまばらに
    g.fillStyle = L.sun;
    for (let i = 0; i < 90; i++) { const d = rnd() ** 1.6, y = hz + 3 + d * (h - hz) * 0.75; g.globalAlpha = (1 - d) * (this.name === "day" ? 0.55 : 0.38) * rnd(); g.beginPath(); g.ellipse(sx + (rnd() - 0.5) * w * (0.08 + d * 0.5), y, 4 + d * 26 * rnd(), 0.6 + d * 1.3, 0, 0, 7); g.fill(); }
    g.globalAlpha = 1;
  }
  ring(x, y, power, mine) { if (!this.w) return; if (this.rings.length > 36) this.rings.shift(); this.rings.push({ x, y, power: Math.min(1, power), mine, t: performance.now() }); }
  loop() {
    if (this.raf || document.hidden) return;
    const tick = (now) => { this.raf = 0; this.step(now); if (!document.hidden) this.raf = requestAnimationFrame(tick); };
    this.raf = requestAnimationFrame(tick);
  }
  step(now) {
    const { w, h, last } = this, gap = this.calm.matches ? 900 : 300, busy = this.state === "thinking" || this.state === "composing";
    const box = this.cv.orb.getBoundingClientRect(), cx = w > h && h < 480 ? w / 2 : box.left - this.cv.back.getBoundingClientRect().left + box.width / 2;
    if (this.voice > 0.015 && now - last.ai > gap) { last.ai = now; this.ring(cx, h * 0.72, 0.25 + this.voice * 5, false); }
    if (this.mic > 0.02 && now - last.me > gap) { last.me = now; this.ring(cx, h * 0.98, 0.2 + this.mic * 5, true); }
    if (now - last.drip > (busy ? 1100 : 5500)) { last.drip = now; busy ? this.drips.push(now) : this.ring(w * (0.15 + Math.random() * 0.7), h * (0.64 + Math.random() * 0.25), 0.25, false); }
    const smooth = (this.lv = (this.lv || 0) * 0.8 + Math.min(1, this.voice * 7) * 0.2);
    this.cv.orb.parentElement.style.setProperty("--level", smooth.toFixed(3));
    if (w) this.drawBack(now); // ほかの画面に重ねるときは景色を出さない (style.css)
    this.drawOrb(now, smooth); this.drawMeter(now);
  }
  drawBack(now) {
    const { w, h } = this, g = this.g.back, L = LOOK[this.name], reach = Math.min(Math.max(w, 420), 900) * 0.6;
    g.globalAlpha = 1; g.drawImage(this.still, 0, 0, w, h);
    this.rings = this.rings.filter((r) => now - r.t < 3600);
    g.save(); g.beginPath(); g.rect(0, h * HORIZON, w, h); g.clip();
    for (const r of this.rings) {
      const a = (now - r.t) / 3600, rad = 5 + reach * (1 - (1 - a) ** 2); g.strokeStyle = r.mine ? L.mine : L.ring;
      for (let i = 0; i < 2; i++) { const q = rad - i * (9 + 12 * a); if (q <= 0) continue; g.globalAlpha = r.power * (1 - a) ** 1.7 * (i ? 0.35 : 0.85); g.lineWidth = i ? 1 : 1 + 1.6 * r.power; g.beginPath(); g.ellipse(r.x, r.y, q, q * FLAT, 0, 0, 7); g.stroke(); }
    }
    g.restore();
  }
  drawOrb(now, lv) {
    const c = this.cv.orb, g = this.g.orb, s = c.clientWidth, L = LOOK[this.name], t = this.calm.matches ? 0 : now / 1000; if (!s) return;
    const [air, mid, deep] = L.orb, amp = s * (0.012 + lv * 0.055), base = s * (0.56 - lv * 0.03);
    g.globalAlpha = 1; const sky = g.createLinearGradient(0, 0, 0, s); sky.addColorStop(0, L.sky[1]); sky.addColorStop(0.7, air); g.fillStyle = sky; g.fillRect(0, 0, s, s);
    const surf = (x, k) => base + k * s * 0.05 + amp * (Math.sin((x / s) * 5.5 + t * (1.6 - k * 0.5) + k * 2) + 0.6 * Math.sin((x / s) * 11 - t * 2.3 + k));
    [[mid, 0, 0.55], [mid, 0.6, 0.8], [deep, 1.6, 0.9]].forEach(([col, k, al], i) => {
      g.globalAlpha = al; const q = g.createLinearGradient(0, base, 0, s); q.addColorStop(0, col); q.addColorStop(1, deep); g.fillStyle = i === 1 ? q : col;
      g.beginPath(); g.moveTo(0, s); for (let x = 0; x <= s; x += 3) g.lineTo(x, surf(x, k)); g.lineTo(s, s); g.fill();
    });
    g.globalAlpha = 0.8; g.strokeStyle = "#fff"; g.lineWidth = 1.4; g.beginPath(); for (let x = 0; x <= s; x += 3) g.lineTo(x, surf(x, 0)); g.stroke();
    // 考えている間は玉の中へしずくが落ちる
    this.drips = this.drips.filter((d) => now - d < 1300);
    for (const d of this.drips) {
      const a = (now - d) / 1300, fall = 0.38; g.globalAlpha = 0.95;
      if (a < fall) { const y = s * 0.12 + (base - s * 0.12) * (a / fall) ** 2; g.fillStyle = "#fff"; g.beginPath(); g.moveTo(s / 2, y - s * 0.045); g.quadraticCurveTo(s / 2 + s * 0.032, y + s * 0.012, s / 2, y + s * 0.02); g.quadraticCurveTo(s / 2 - s * 0.032, y + s * 0.012, s / 2, y - s * 0.045); g.fill(); }
      else { const b = (a - fall) / (1 - fall); g.globalAlpha = (1 - b) * 0.9; g.strokeStyle = "#fff"; g.lineWidth = 1.6; g.beginPath(); g.ellipse(s / 2, base + s * 0.02, s * 0.4 * b, s * 0.09 * b, 0, 0, 7); g.stroke(); }
    }
    // ガラスの照り返し
    g.globalAlpha = 1; const sh = g.createRadialGradient(s * 0.5, s * 0.45, s * 0.3, s * 0.5, s * 0.5, s * 0.52); sh.addColorStop(0, "#00141f00"); sh.addColorStop(1, "#00141f40"); g.fillStyle = sh; g.fillRect(0, 0, s, s);
    g.strokeStyle = "#ffffffb0"; g.lineCap = "round"; g.lineWidth = s * 0.022; g.beginPath(); g.arc(s / 2, s / 2, s * 0.41, Math.PI * 1.1, Math.PI * 1.32); g.stroke(); g.beginPath(); g.arc(s / 2, s / 2, s * 0.41, Math.PI * 1.375, Math.PI * 1.385); g.stroke();
  }
  drawMeter(now) {
    const c = this.cv.meter, g = this.g.meter, w = c.clientWidth, h = c.clientHeight; if (!w) return;
    if (now - (this.lastBar || 0) > 70) { this.lastBar = now; this.bars.shift(); this.bars.push(Math.min(1, this.mic * 9)); }
    g.clearRect(0, 0, w, h); g.strokeStyle = getComputedStyle(c).color; g.lineWidth = 3; g.lineCap = "round";
    const n = Math.min(this.bars.length, Math.floor((w - 16) / 8)), x0 = (w - (n - 1) * 8) / 2;
    for (let i = 0; i < n; i++) { const v = this.bars[this.bars.length - n + i], y = 1 + v * (h * 0.34); g.globalAlpha = 0.25 + v * 0.75; g.beginPath(); g.moveTo(x0 + i * 8, h / 2 - y); g.lineTo(x0 + i * 8, h / 2 + y); g.stroke(); }
  }
}
