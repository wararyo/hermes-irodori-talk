// 撮影ダイアログのカメラ。音は使わない (マイクは audio.js)。シャッター音も鳴らさない。
const SIDE = 1440; // 送る写真の一辺の上限 (px)。小さな文字が読める大きさ

export class Camera {
  constructor(video, lost) { this.video = video; this.lost = lost; }
  // 背面カメラの映像を出す。準備の間に閉じられたら false
  async open() {
    if (!navigator.mediaDevices?.getUserMedia) throw Object.assign(new Error("insecure"), { name: "InsecureError" });
    const turn = this.turn = {};
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1440 } }, audio: false });
    if (this.turn !== turn) { stream.getTracks().forEach((t) => t.stop()); return false; }
    this.stream = stream;
    stream.getVideoTracks()[0].addEventListener("ended", () => { if (this.stream === stream) this.lost(); });
    this.video.srcObject = stream;
    try { await this.video.play(); } catch (e) { if (this.turn === turn) throw e; }
    return this.turn === turn;
  }
  // 見えている正方形をそのまま写真にする。映像は撮った瞬間で止まる。描き直した画像なので、撮影場所などの情報は付かない
  async shoot() {
    const v = this.video; v.pause();
    const w = v.videoWidth, h = v.videoHeight, from = Math.min(w, h), side = Math.min(from, SIDE);
    const c = document.createElement("canvas"); c.width = c.height = side;
    c.getContext("2d").drawImage(v, (w - from) / 2, (h - from) / 2, from, from, 0, 0, side, side);
    // toBlob は画面の描画の合間に少しずつ進むので、重い端末では何秒もかかる
    return (await fetch(c.toDataURL("image/jpeg", 0.85))).blob();
  }
  again() { this.video.play().catch(() => {}); }
  close() {
    this.turn = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = this.video.srcObject = null;
  }
}
