import { AudioIO } from "./audio.js";
import { Camera } from "./camera.js";
import { markdown } from "./markdown.js";
import { LinkV2 } from "./net-v2.js";
import { Scene, sceneAt } from "./scene.js";

const app = window.IrodoriTalkApp; // Androidアプリ (android/) の中で開かれているとき
const card = document.body.dataset.mode === "card"; // ほかの画面に重ねて開いているとき (index.html)

const $ = (id) => document.getElementById(id);
const scene = new Scene($("scene"), $("water"), $("meter"));
const STATE = { listening: "聞いています", hearing: "聞いています", speaking: "話しています", thinking: "調べています", composing: "考えています" };

let audio = null, link = null, live = false, retry = 0, retryTimer = 0, wake = null;
let level = 0, micLevel = 0, outRate = 24000, muted = false, state = "listening";
let line = null; // 字幕に出している返答 {epoch, el, li, parts:[{text,start,dur,shown}]}
let task = null, ticker = 0, recording = false;
let shooting = false, sending = null, cancelling = null, photo = null;
const silent = () => muted || shooting || !!cancelling;

/* ---- 表情 (サーバーに絵が設定されているときだけ) ---- */
const FACES = ["neutral", "happy", "laugh", "shy", "surprised", "sad", "angry", "thinking", "troubled", "sleepy"];
const faces = {};
let shownFace = "", restFace = 0;
if ("faces" in document.body.dataset) for (const n of FACES) { const i = new Image(); i.alt = ""; i.src = `faces/${n}`; faces[n] = i; $("faces").append(i); }
function showFace(name) {
  if (name === shownFace || !faces[name]) return;
  faces[shownFace]?.classList.remove("on"); faces[name].classList.add("on"); shownFace = name;
}
// 話している間はその文の表情。話し終えたら少し残してから戻す
function poseFace() {
  clearTimeout(restFace);
  if (!live) showFace("sleepy");
  else if (state === "composing" || state === "thinking") showFace("thinking");
  else if (state !== "speaking") restFace = setTimeout(() => showFace("neutral"), shownFace === "thinking" || shownFace === "sleepy" ? 0 : 1800);
}

/* ---- 表示 ---- */
function status(text) { $("status").textContent = text; }
function notice(text) { $("notice").hidden = !text; $("notice").firstElementChild.textContent = text || ""; }
function phase(p) {
  document.body.dataset.phase = p;
  const b = $("btn-main"), text = { idle: "話しかける", opening: card ? "終わる" : "準備しています", live: "終わる" }[p];
  // 重ねて開いたときは、準備中から会話中のバーを出しておく。準備中に終わることもできる
  const bar = p === "live" || (card && p === "opening"); document.body.toggleAttribute("data-bar", bar);
  $("btn-cam").disabled = p !== "live";
  b.disabled = p === "opening" && !card; b.firstElementChild.textContent = text; b.setAttribute("aria-label", text); // アシスタントでは文字の代わりにアイコンを出す (style.css)
}
function showState(s) {
  state = s; document.body.dataset.state = s; scene.state = live ? s : "idle";
  poseFace();
  if (live) status(silent() && s !== "speaking" ? "マイクを切っています" : STATE[s] || STATE.listening);
}
// これまでの会話の1件。kind は me / ai / task / card
const photoUrl = (id) => `api/photo/${encodeURIComponent(id)}`;
function entry(kind, text, photoId) {
  const li = document.createElement("li"); li.className = kind;
  if (kind === "card") { li.classList.add("md"); li.append(markdown(text)); } else if (!photoId) li.textContent = text;
  if (photoId) { // 吹き出しに入れず、画像だけを出す
    const image = new Image(); image.alt = "撮った写真"; image.loading = "lazy";
    image.addEventListener("error", () => { image.remove(); li.textContent = "写真は表示できません（保存期間終了など）"; }, { once: true });
    image.src = photoUrl(photoId); li.prepend(image);
  }
  return li;
}
function log(kind, text, photoId) {
  const li = entry(kind, text, photoId);
  const list = $("log-list"), end = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
  $("log-now").append(li);
  const all = list.querySelectorAll(":scope > ol > li"); for (let i = 0; i < all.length - 200; i++) all[i].remove();
  if (end) list.scrollTop = list.scrollHeight;
  return li;
}
// サーバーが覚えている、終わった会話。新しい会話は、線で区切ってこの下に続く
function showPast(lines) {
  $("log-past").replaceChildren(...lines.map((l) => entry(l.kind, l.text, l.photo_id))); $("log-now").replaceChildren();
  $("log-list").scrollTop = 1e9;
}
// 今の会話の始まりを上端に合わせる。区切りの線と過去の会話は、上へ動かすと見える。今の会話がまだなければ、過去の会話の終わりを出す
function scrollLog() {
  const list = $("log-list"), now = $("log-now");
  list.scrollTop = now.children.length ? list.scrollTop + now.getBoundingClientRect().top - list.getBoundingClientRect().top : 1e9;
}
function intro(text) { const p = document.createElement("p"); p.textContent = text; $("caption").replaceChildren(p); }

function newLine(epoch) {
  if (line?.epoch === epoch) return line;
  const el = document.createElement("p"); $("caption").replaceChildren(el);
  return (line = { epoch, id: epoch, el, li: null, moods: [], parts: [], text: "" });
}
function addText(l, t) { l.text += t; l.el.textContent = l.text; l.li ??= log("ai", ""); l.li.textContent = l.text; $("caption").scrollTop = 1e6; }
// 音声の再生位置に合わせて字幕を進める
function advance(epoch, playedMs) {
  if (!line || line.epoch !== epoch) return;
  const mood = playedMs > 0 && line.moods.findLast((m) => m.start <= playedMs);
  if (mood) showFace(mood.face); else if (shownFace === "thinking" && playedMs > 1200) showFace("neutral"); // 最初の表情は声より少し遅れて届く
  for (const p of line.parts) {
    if (p.start > playedMs) break;
    const n = Math.min(p.text.length, Math.ceil(((playedMs - p.start) / Math.max(1, p.dur)) * p.text.length) + 1);
    if (n > p.shown) { addText(line, p.text.slice(p.shown, n)); p.shown = n; }
  }
}

function setTask(t) {
  if (t.status === "started") {
    if (t.request && !t.again && !t.elapsed) log("task", t.request);
    task = { t0: t.again && task ? task.t0 : Date.now() - (t.elapsed || 0) * 1000, text: t.request || "確認しています" };
    $("task-text").textContent = task.text; $("task-cancel").hidden = !link?.canCancel; $("task").hidden = false; clearTimeout(ticker); tickTask();
  } else { task = null; $("task").hidden = true; if (t.status === "failed") notice(t.message || "Hermesから回答を受け取れませんでした。"); }
}
function tickTask() {
  if (!task) return;
  const s = Math.floor((Date.now() - task.t0) / 1000);
  $("task-time").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  ticker = setTimeout(tickTask, 1000);
}

// 声とは別に、画面で見るための表や一覧。次のカードが来るか、左右に払うまで出しておく
function showCard(m) {
  swipe = null; leaving = clearTimeout(leaving); $("card").removeAttribute("style"); $("card").classList.remove("swiping");
  $("card-body").replaceChildren(m ? markdown(m.markdown) : "");
  $("card").hidden = !m; document.body.classList.toggle("has-card", !!m);
  if (!m) return;
  $("card-body").scrollTop = 0; markWide();
  log("card", m.markdown);
}

// 横に長い表は、払うのではなく表を動かせるようにする
function markWide() { for (const e of $("card-body").querySelectorAll(".scroll, pre")) e.classList.toggle("wide", e.scrollWidth > e.clientWidth + 1); }
addEventListener("resize", markWide);

let swipe = null, leaving = 0, swiped = -1e9;
{
  const el = $("card");
  const move = (x) => { el.style.transform = x ? `translateX(${x}px) rotate(${Math.max(-8, Math.min(8, x / 60))}deg)` : ""; el.style.opacity = x ? Math.max(0, 1 - Math.abs(x) / el.offsetWidth) : ""; };
  el.onpointerdown = (e) => { if (e.isPrimary && !e.button && !leaving && !e.target.closest(".wide")) { swipe = { x: e.clientX, y: e.clientY, last: [], on: false }; } };
  el.onpointermove = (e) => {
    if (!swipe || !e.isPrimary) return;
    const dx = e.clientX - swipe.x, dy = e.clientY - swipe.y;
    if (!swipe.on) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < 10) return;
      if (Math.abs(dy) > Math.abs(dx)) { swipe = null; return; } // 縦は中身のスクロール
      swipe.on = true; el.setPointerCapture(e.pointerId); el.classList.add("swiping");
    }
    swipe.last = [...swipe.last.filter((p) => e.timeStamp - p.t < 100), { x: dx, t: e.timeStamp }]; move(dx);
  };
  const end = (e) => {
    const s = swipe; swipe = null; if (!s?.on || !e.isPrimary) return;
    swiped = e.timeStamp; el.classList.remove("swiping");
    const dx = e.clientX - s.x, from = s.last[0], speed = (dx - from.x) / Math.max(16, e.timeStamp - from.t); // px/ms
    if (e.type === "pointerup" && (Math.abs(dx) > el.offsetWidth * 0.35 || (Math.abs(dx) > 30 && speed * Math.sign(dx) > 0.3))) {
      move(Math.sign(dx) * innerWidth); leaving = setTimeout(() => showCard(null), 200);
    } else move(0);
  };
  el.onpointerup = el.onpointercancel = end;
  el.ondragstart = (e) => e.preventDefault(); // マウスでリンクの上から払えるように
  el.addEventListener("click", (e) => { if (e.timeStamp - swiped < 60) { e.preventDefault(); e.stopPropagation(); } }, true);
}

/* ---- 会話 ---- */
const audioEvents = {
  mic(pcm, l) { micLevel = l; link?.mic(pcm); scene.levels(level, silent() ? 0 : micLevel); },
  position(p) { level = p.level; advance(p.epoch, (p.played / outRate) * 1000); link?.position(p); scene.levels(level, silent() ? 0 : micLevel); },
  lost() { stop(); notice("マイクが使えなくなりました。接続を確かめて、もう一度始めてください。"); },
  suspended(on) { if (live && on) { status("一時停止中"); notice("音声が止まりました。画面をタップすると再開します。"); } else if (live) { notice(""); showState(state); } },
};
const linkEvents = {
  open(format) { retry = 0; outRate = format.outRate; audio.configure(format); audio.post({ t: "mute", on: silent() }); showPhoto(false); phase("live"); showState("listening"); if (!line) intro("どうぞ、話しかけてください。" + (recording ? "この会話は記録されます。" : "")); },
  past: showPast,
  state: (s) => { if (s !== state) showState(s); },
  audio: (epoch, pcm, bc) => audio?.play(epoch, pcm, bc),
  mode: (mode) => audio?.post({ t: "mode", mode }),
  reply(epoch) { line = null; newLine(epoch); $("heard").textContent = ""; },
  caption({ epoch, text, start, dur }) {
    const l = newLine(epoch);
    if (start === undefined) addText(l, text); else l.parts.push({ text, start, dur, shown: 0 });
  },
  face({ epoch, start, face }) { if (line?.epoch === epoch) { line.moods.push({ start, face }); line.moods.sort((a, b) => a.start - b.start); } },
  flush(epoch) { audio?.post({ t: "flush", epoch }); if (line) { line.el.classList.add("cut"); line = { ...line, epoch: -1 }; } },
  backchannel() {},
  heard(text, epoch) {
    $("heard").textContent = text; const li = log("me", text);
    if (epoch !== undefined && line?.id === epoch) line.li?.before(li); // 文字起こしは返答の声より遅れて届く
  },
  photo({ status, id }) {
    if (status === "saved") log("photo", "撮った写真", id);
    else if (status === "waiting") showPhoto(id);
    else if (id === photo) showPhoto(null);
  },
  task: setTask,
  card: showCard,
  error: (m) => notice(m),
  close(reason) {
    link = null; if (!live) return;
    if (shooting) openPanel(null);
    if (reason === "replaced") { stop(); notice("別の画面で会話が始まったため、こちらは終了しました。"); return; }
    if (retry >= 6) { stop(); notice("サーバーにつながりません。起動しているか確かめてください。"); return; }
    status("つなぎ直しています"); clearTimeout(retryTimer);
    retryTimer = setTimeout(connect, Math.min(8000, 500 * 2 ** retry++));
  },
};

async function connect() {
  if (!live) return;
  try {
    const res = await fetch("api/info", { cache: "no-store" });
    if (!res.ok) throw new Error(res.status);
    const info = await res.json();
    $("server-info").textContent = info.server || "session-server";
    if (info.record) $("server-info").textContent += "\n会話を記録しています（声と話した内容がサーバーに残ります）";
    recording = !!info.record; $("btn-cam").hidden = !info.photo;
    if (!live) return;
    link = new LinkV2(linkEvents);
    link.open(info);
  } catch { linkEvents.close(""); }
}

async function start() {
  notice(""); showCard(null); phase("opening"); status("マイクの準備をしています");
  const io = (audio = new AudioIO(audioEvents));
  try { await io.open(); }
  catch (e) {
    if (audio !== io) return;
    audio = null; phase("idle"); status("おやすみ中");
    notice({
      NotAllowedError: app ? "マイクが許可されていません。Androidの設定で、このアプリのマイクを許可してください。" : "マイクが許可されていません。ブラウザの設定で、このサイトのマイクを許可してください。",
      NotFoundError: "マイクが見つかりません。接続を確かめてください。",
      NotReadableError: "マイクをほかのアプリが使っています。閉じてからもう一度お試しください。",
      InsecureError: "この接続ではマイクを使えません。https:// のアドレスで開いてください。",
    }[e.name] || `マイクを準備できませんでした（${e.name}）。`);
    return;
  }
  if (audio !== io) { io.close(); return; } // 準備の間に終わった
  live = true; retry = 0; line = null; status("つないでいます"); keepAwake(); app?.live(true); connect();
}
function stop() {
  live = false;
  if (shooting) openPanel(null);
  cancelling = null; showPhoto(null); app?.live(false); clearTimeout(retryTimer); link?.close(); LinkV2.session = null; link = null; audio?.close(); audio = null;
  wake?.release().catch(() => {}); wake = null; task = null; level = micLevel = 0; line = null;
  $("task").hidden = true; $("heard").textContent = ""; setMute(false); phase("idle"); showState("listening"); status("おやすみ中");
}
function setMute(on) { muted = on; applyMute(); }
function applyMute() {
  const on = silent(), b = $("btn-mute"); b.disabled = shooting || !!cancelling;
  b.setAttribute("aria-pressed", on); b.setAttribute("aria-label", on ? "マイクを入れる" : "マイクを切る"); audio?.post({ t: "mute", on }); showState(state);
}

/* ---- 写真 ---- */
const camera = new Camera($("finder").querySelector("video"), () => { openPanel(null); notice("カメラが使えなくなりました。もう一度開いてください。"); });
function finder(text, ready = false) { $("finder").lastElementChild.textContent = text; $("btn-shoot").disabled = !ready; }
async function openCamera() {
  shooting = true; applyMute(); finder("カメラの準備をしています");
  try { if (await camera.open()) finder("", true); }
  catch (e) {
    if (!shooting) return;
    openPanel(null);
    notice({
      NotAllowedError: app ? "カメラが許可されていません。Androidの設定で、このアプリのカメラを許可してください。" : "カメラが許可されていません。ブラウザの設定で、このサイトのカメラを許可してください。",
      NotFoundError: "カメラが見つかりません。",
      NotReadableError: "カメラをほかのアプリが使っています。閉じてからもう一度お試しください。",
    }[e.name] || `カメラを準備できませんでした（${e.name}）。`);
  }
}
function closeCamera() {
  const pending = sending; sending = null; pending?.controller.abort();
  camera.close(); shooting = false;
  if (live && pending?.id) {
    cancelling = pending;
    cancelCapture(pending).finally(() => { if (cancelling === pending) { cancelling = null; applyMute(); } });
  }
  applyMute();
}
async function cancelCapture(op) {
  try { await (op.cancel ??= op.link.dropPhoto(op.id, op.session)); return true; }
  catch (e) {
    if (e.message === "sent") { notice("写真の送信はすでに始まっています。"); return true; }
    if (live && LinkV2.session === op.session) {
      stop(); notice("写真の添付を取り消せたか確認できなかったため、会話を終了しました。");
    }
    return false;
  }
}
// 送り終えてから閉じる。先に閉じてマイクを入れると、写真が届く前に話し終わることがある
async function shoot() {
  if (sending || cancelling || !link || !LinkV2.session) return;
  const mine = sending = { controller: new AbortController(), link, session: LinkV2.session };
  const current = () => sending === mine && link === mine.link && LinkV2.session === mine.session;
  navigator.vibrate?.(30); notice(""); finder("");
  try {
    const blob = await camera.shoot();
    if (!current()) return;
    finder("写真を保存しています");
    const saved = await mine.link.savePhoto(blob, mine.session, mine.controller.signal);
    if (!current()) return; // 保存済みでも、閉じた画面から添付は予約しない
    mine.id = saved.id;
    await mine.link.armPhoto(mine.id, mine.session, mine.controller.signal);
    if (current()) { sending = null; openPanel(null); }
  } catch (e) {
    if (!current()) return;
    console.warn("photo", e);
    if (mine.id && !await cancelCapture(mine)) return;
    if (!current()) return;
    sending = null; camera.again(); finder("", true); notice("写真を添付できませんでした。もう一度撮ってください。");
  }
}
// 話しかけられるのを待っている写真
function showPhoto(id) {
  photo = id || null;
  const box = $("photo"), image = box.querySelector("img");
  if (photo) image.src = photoUrl(photo); else image.removeAttribute("src");
  box.hidden = !photo;
}
$("btn-shoot").onclick = shoot;
$("photo").querySelector("button").onclick = async (e) => {
  const button = e.currentTarget, id = photo, session = LinkV2.session;
  if (!id || !link || !session) return;
  button.disabled = true;
  try { await link.dropPhoto(id, session); if (photo === id) showPhoto(null); }
  catch (err) {
    if (err.message === "sent") { if (photo === id) showPhoto(null); notice("写真の送信はすでに始まっています。"); }
    else notice("写真の添付を取り消せませんでした。もう一度お試しください。");
  } finally { button.disabled = false; }
};

// 声の出口が変わった (Androidアプリから。speaker / ear / headset)。切り替えている間にまた変わったら、終わってから最後の状態に合わせる
let place, moving = null;
async function setPlace(p) {
  place = p; const io = audio; if (moving === io || !live) return;
  moving = io; let at;
  try { while (audio === io && at !== place) { at = place; await io.move(at, (ear) => app.route(ear)); } }
  catch { if (audio === io) audioEvents.lost(); }
  finally { if (moving === io) moving = null; }
}
async function keepAwake() { try { wake = await navigator.wakeLock?.request("screen"); } catch { /* 省電力時など */ } }

$("btn-main").onclick = () => { if (document.body.dataset.phase === "idle") start(); else { stop(); if (card) app.close(); } };
$("btn-mute").onclick = () => setMute(!muted);
$("task-cancel").onclick = () => link?.cancelTask?.();
$("notice").lastElementChild.onclick = () => notice("");
const PANELS = { camera: "btn-cam", log: "btn-log", settings: "btn-set" };
function openPanel(name) {
  for (const [id, btn] of Object.entries(PANELS)) {
    const open = id === name && $(id).hidden; if (!open && !$(id).hidden) $(btn).focus();
    $(id).hidden = !open; $(btn).setAttribute("aria-expanded", open);
  }
  document.body.classList.toggle("has-panel", Object.keys(PANELS).some((id) => !$(id).hidden));
  if (name === "log") scrollLog();
  if (shooting === $("camera").hidden) { if (shooting) closeCamera(); else openCamera(); }
}
for (const [id, btn] of Object.entries(PANELS)) { $(btn).onclick = () => openPanel(id); $(id).querySelector(".close").onclick = () => openPanel(null); }
document.querySelector("main").onclick = () => openPanel(null);
addEventListener("keydown", (e) => { if (e.key === "Escape") { if (document.body.classList.contains("has-panel")) openPanel(null); else showCard(null); } });

/* ---- 景色 ---- */
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch { /* 保存できない環境 */ } } };
let sceneChoice = store.get("scene") || "auto";
function applyScene() {
  const name = sceneChoice === "auto" ? sceneAt() : sceneChoice;
  document.body.dataset.scene = name; scene.set(name);
  app?.lightBars(name === "day");
  document.querySelector('meta[name="theme-color"]').content = { day: "#8fcbe0", evening: "#54395f", night: "#060f1f" }[name];
  for (const b of $("scene-choice").children) b.setAttribute("aria-pressed", b.dataset.v === sceneChoice);
}
$("scene-choice").onclick = (e) => { const v = e.target.dataset.v; if (v) { sceneChoice = v; store.set("scene", v); applyScene(); } };
setInterval(applyScene, 60000); applyScene();

addEventListener("pointerdown", () => { if (live && audio?.ctx?.state !== "running") audio?.resume(); });
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { if (shooting) openPanel(null); } // 見ていない間は、カメラを使わない
  else if (live) { keepAwake(); audio?.resume(); }
});

poseFace(); if (!card) {
  phase("idle"); intro("こんにちは。ボタンを押すと、そのまま声で話せます。");
  // 話し始めた後は、つないだときに届くもの (past) を使う
  fetch("api/history", { cache: "no-store" }).then((r) => r.json()).then((h) => { if (!live) showPast(h.lines); }).catch(() => {});
}
if (app) {
  app.name(document.querySelector("h1").textContent); // 通知に出す名前
  window.irodoriTalk = { stop, place: setPlace }; // 通知の「終わる」や、声の出口が変わったときに呼ばれる
  $("app-settings").hidden = false;
  $("app-assistant").onclick = () => app.chooseAssistant();
  $("app-server").onclick = () => app.changeServer();
}
if (card) {
  start();
  // 最初の描画で重い間に始めるとコマが飛ぶので、描き終えてから現れる動きを始める (style.css)
  requestAnimationFrame(() => requestAnimationFrame(() => { document.body.dataset.enter = ""; }));
}
// アプリの中では使わない。間に入るとつながらないことがアプリに伝わらず、案内 (TalkActivity.kt) を出せない
if (app) navigator.serviceWorker?.getRegistrations().then((all) => { for (const r of all) r.unregister(); }).catch(() => {});
else if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
