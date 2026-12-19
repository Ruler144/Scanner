"use strict";
// All radio strings enter text nodes, never HTML, URLs or SVG markup.
const $ = id => document.getElementById(id);
function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const el = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "/static/icons.svg#" + name);
  el.append(use);
  el.setAttribute("aria-hidden", "true");
  return el;
}
function button(label, glyph, click) {
  const el = node("button");
  el.title = label;
  el.setAttribute("aria-label", label);
  el.append(icon(glyph));
  el.onclick = click;
  return el;
}
const trial = document.documentElement.dataset.trial === "yes";
let csrf = "", page = "monitor", warnedAt = 0;
function warn(message) {
  $("warning").textContent = message;
  $("warning").hidden = !message;
  warnedAt = Date.now();
}
async function request(path, body) {
  const ctrl = new AbortController();
  const abort = setTimeout(() => ctrl.abort(), 7000);
  try {
    const response = await fetch("/api/" + path, {
      method: body ? "POST" : "GET", mode: "same-origin", redirect: "error",
      signal: ctrl.signal, cache: "no-store",
      headers: body ? {"Content-Type":"application/json", "X-Console":"1", "X-CSRF-Token":csrf} : {},
      body: body ? JSON.stringify(body) : undefined
    });
    if (!response.ok) {
      if (response.status === 401 && csrf) { locked("Session ended. Sign in again."); location.reload(); }
      throw new Error(String(response.status));
    }
    return path.startsWith("live?") ? response : await response.json();
  } finally {
    clearTimeout(abort);
  }
}
function locked(reason) {
  csrf = "";
  stopLive();
  closeClip();
  document.querySelectorAll("dialog[open]").forEach(d => d.close());
  $("console").hidden = true;
  $("signin").hidden = false;
  $("loginError").textContent = reason;
  $("password").value = "";
  if (trial) {
    $("passwordLabel").hidden = true;
    $("greeting").textContent = "Offline demo";
    $("submitLogin").textContent = "Start demo";
  }
}
async function start(login) {
  try {
    const session = login ? await request("login", trial ? {} : {password:$("password").value}) : await request("session");
    csrf = session.csrf;
    $("password").value = "";
    $("signin").hidden = true;
    $("console").hidden = false;
    show("monitor");
    refresh();
  } catch (e) {
    if (!login && trial && e.message === "401") return start(true);
    locked(e.message === "429" ? "Please wait one minute before trying again." :
      e.message === "401" ? (login ? "Sign-in failed." : "") : "Connection failed. Check the local server and address.");
  }
}
$("login").onsubmit = e => { e.preventDefault(); start(true); };
$("logout").onclick = async () => {
  try { await request("logout", {}); locked("Signed out."); if (!trial) location.reload(); }
  catch { locked("Could not confirm sign-out. Close the browser and revoke the session by restarting the service."); }
};

const formatter = options => new Intl.DateTimeFormat("en-US", {timeZone:"America/Chicago", ...options});
const shortTime = {hourCycle:"h23",hour:"2-digit",minute:"2-digit"};
const clock = formatter({...shortTime, second:"2-digit"});
const day = formatter({month:"short",day:"numeric"});
const stamp = formatter({...shortTime, second:"2-digit",month:"short",day:"numeric",timeZoneName:"short"});
const time = epoch => epoch ? stamp.format(epoch * 1000) : "No packets";
const title = call => call.name || (call.talkgroup ? "TG " + call.talkgroup : "Unidentified");
const mhz = hz => hz ? (hz / 1e6).toFixed(6).replace(/(\.\d{4})0{1,2}$/, "$1").replace(/(\.\d{5})0$/, "$1") : "—";
function lengthText(seconds) {
  const s = Math.round(seconds);
  return s ? Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") : "<1s";
}
function line(label, text) {
  const row = node("div", undefined, "line");
  row.append(node("dt", label), node("dd", text === "" || text == null ? "—" : text));
  return row;
}
function renderLevels(levels) {
  const canvas = document.querySelector("canvas"), ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const width = canvas.width / levels.length;
  levels.forEach((value, i) => {
    const height = Math.max(3, Math.sqrt(value / 8000) * 108);
    ctx.fillStyle = value ? "#51dce8" : "#3d5b65";
    ctx.fillRect(i * width, (canvas.height - height) / 2, width * .58, height);
  });
}
function label(id, text, tone) {
  $(id).textContent = text;
  $(id).className = tone;
}
function renderStatus(s) {
  const ch = s.channel;
  $("demo").hidden = s.mode !== "demo";
  $("source").textContent = s.mode === "demo" ? "SDS200 simulator" : "SDS200 · Ethernet";
  const state = {
    receiving:["Receiving","good"], quiet:["Quiet",""], offline:["Offline","fail"],
    stale:["Status stale","warn"], encrypted:["Excluded","warn"]
  }[s.state];
  label("state", state[0], "badge light " + state[1]);
  label("connection", s.online ? "Connected" : s.failed ? "Receiver stopped" : "Offline", s.online ? "good" : "fail");
  const rec = {limited:"Storage limit", error:"Write failure", overloaded:"Queue full",
    ready:s.online ? "Ready" : "Waiting", recording:"Active"};
  label("recording", rec[s.recording], ({recording:"good", limited:"warn", error:"fail", overloaded:"fail"})[s.recording] || "");
  $("channel").textContent = ({offline:"Receiver offline", encrypted:"Encrypted traffic",
    stale:"Uncertain channel"})[s.state] || title(ch);
  $("context").textContent = [ch.system, ch.department].filter(Boolean).join("  /  ") ||
    (s.state === "stale" ? "Waiting for current status" : "—");
  $("frequency").textContent = mhz(ch.hz);
  $("scale").hidden = !ch.hz;
  for (const key of ["site","talkgroup","unit","modulation"]) $(key).textContent = ch[key] || "—";
  renderLevels(s.levels);
  $("clock").textContent = time(Date.now()/1000) + " · Chicago";
  $("listen").disabled = !s.online && !context;
}
let refreshing = false, lastSaved = null, lastList = 0;
async function refresh() {
  if (!csrf || refreshing || document.hidden) return;
  refreshing = true;
  try {
    const s = await request(page === "admin" ? "admin" : "status");
    renderStatus(s);
    if (Date.now() - warnedAt > 10000) warn("");
    if (page === "admin" && s.storage) admin(s);
    if (s.dropped) warn(s.dropped + " clip(s) could not be saved this session. Check Administration.");
    if (s.saved !== lastSaved || Date.now() - lastList > 30000) {
      if (page === "monitor" && !$("scroll").scrollTop && $("content").scrollTop < 80 &&
          !selected && !$("calls").contains(document.activeElement) && items.length <= 50) {
        lastSaved = s.saved;
        lastList = Date.now();
        calls(false);
      } else if (page === "history" && !$("groups").contains(document.activeElement)) {
        lastSaved = s.saved;
        lastList = Date.now();
        historyView();
      }
    }
  } catch {
    label("connection","Server unavailable","fail");
    label("recording","Unknown","warn");
    label("state","Disconnected","badge light fail");
    warn("Server unreachable. Displayed data may be outdated. Retrying…");
  } finally { refreshing = false; }
}

// The receiver never waits on a listener. Pull PCM only during live playback.
const audio = document.querySelector("audio");
let context = null, selected = null;
function controls() {
  const live = !!context;
  $("listen").replaceChildren(icon(live ? "pause" : "play"), live ? "Pause live" : "Listen live");
  $("listen").setAttribute("aria-pressed", String(live));
  $("dock").hidden = !live || (page === "monitor" && $("listen").getBoundingClientRect().bottom > 0);
  const playing = selected && !audio.paused;
  label("playback", live ? "Live" : playing ? "Recording" : "Paused", live || playing ? "good" : "");
  for (const row of $("calls").querySelectorAll(".call")) {
    const match = selected?.id === row.dataset.id;
    row.classList.toggle("selected", match);
    row.querySelector(".play use").setAttribute("href", "/static/icons.svg#" + (match && playing ? "pause" : "play"));
  }
}
function stopLive() {
  const old = context;
  context = null;
  if (old) old.close().catch(() => {});
  controls();
}
async function listen() {
  if (context) return stopLive();
  closeClip();
  let ctx;
  try {
    ctx = new (window.AudioContext || window.webkitAudioContext)();
    context = ctx;
    await ctx.resume();
    controls();
    let after = -1, boundary = 0;
    while (context === ctx && ctx.state === "running") {
      const response = await request("live?after=" + after);
      after = Number(response.headers.get("X-Cursor"));
      const bytes = new DataView(await response.arrayBuffer());
      if (ctx !== context) return;
      if (bytes.byteLength && boundary < ctx.currentTime + 1) {
        const buf = ctx.createBuffer(1, bytes.byteLength/2, 8000);
        const floats = buf.getChannelData(0);
        for (let i = 0; i < floats.length; i++) floats[i] = bytes.getInt16(i*2, true) / 32768;
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.connect(ctx.destination);
        if (boundary < ctx.currentTime) boundary = ctx.currentTime + .18;
        src.start(boundary);
        boundary += buf.duration;
      }
      await new Promise(done => setTimeout(done, 155));
    }
    if (ctx === context) stopLive();
  } catch {
    if (ctx === context || !ctx) { stopLive(); warn("Audio paused. Tap Listen live to try again."); }
  }
}
function closeClip() {
  selected = null;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  $("player").hidden = true;
  controls();
}
function play(call) {
  stopLive();
  if (selected?.id !== call.id) {
    selected = call;
    audio.src = "/api/audio/" + call.id;
    $("playing").textContent = title(call) + " · " + clock.format(call.start*1000);
    $("player").hidden = false;
  } else if (!audio.paused) return audio.pause();
  audio.play().catch(e => { if (e.name !== "AbortError") warn("Playback unavailable. Try again."); });
}
audio.onplay = audio.onpause = audio.onended = controls;
audio.onerror = () => { if (selected) warn("Could not open this recording."); };
$("listen").onclick = $("return").onclick = listen;
$("close").onclick = closeClip;
$("stop").onclick = stopLive;
$("replay").onclick = () => { audio.currentTime = 0; audio.play().catch(() => warn("Replay unavailable.")); };
$("content").addEventListener("scroll", () => {
  if (context) $("dock").hidden = page === "monitor" && $("listen").getBoundingClientRect().bottom > 0;
}, {passive:true});

function details(c) {
  $("info").replaceChildren(...[
    ["Start",time(c.start)], ["Duration",c.duration.toFixed(2)+" s"], ["Source",c.source],
    ["Channel",title(c)], ["System",c.system], ["Department",c.department], ["Site",c.site],
    ["Type", c.kind], ["Talkgroup",c.talkgroup], ["Unit ID",c.unit],
    ["MHz",mhz(c.hz)], ["Modulation",c.modulation],
    ["Quality", c.flags.join(", ").replaceAll("_"," ") || "No flags"]
  ].map(pair => line(...pair)));
  $("download").href = "/api/audio/" + c.id + "?download=true";
  $("details").showModal();
}
function row(c) {
  const el = node("article", undefined, "grid call");
  el.dataset.id = c.id;
  const start = clock.format(c.start*1000);
  const playButton = button("Play or pause " + title(c) + " at " + start, "play", () => play(c));
  playButton.className = "play";
  const timestamp = node("span", start);
  if (day.format(c.start*1000) !== day.format(Date.now())) timestamp.append(node("small", day.format(c.start*1000)));
  playButton.append(timestamp);
  playButton.title = time(c.start);
  const channel = node("div");
  channel.append(node("strong", title(c)), node("small", c.system || "Unknown system"));
  if (c.flags.length) {
    const flag = node("span", " ⚠", "warn");
    flag.title = c.flags.join(", ").replaceAll("_", " ");
    channel.firstChild.append(flag);
  }
  const identity = node("div");
  identity.append(node("b", c.talkgroup ? "TG " + c.talkgroup : mhz(c.hz) + " MHz"));
  identity.append(node("small", c.talkgroup ? mhz(c.hz) + " MHz" : c.modulation || "—"));
  const actions = node("div", undefined, "actions");
  const mark = button("Bookmark " + title(c), "bookmark", async () => {
    mark.disabled = true;
    try {
      const updated = await request("bookmark/" + c.id, {value:!c.bookmarked});
      c.bookmarked = updated.bookmarked;
      mark.setAttribute("aria-pressed", String(c.bookmarked));
      if (starred && !c.bookmarked) calls(true);
    } catch { warn("Bookmark could not be saved."); }
    finally { mark.disabled = false; }
  });
  mark.setAttribute("aria-pressed", String(c.bookmarked));
  actions.append(mark, button("Details and download for " + title(c), "more", () => details(c)));
  el.append(playButton, channel, identity, node("time", lengthText(c.duration)), actions);
  return el;
}
let filters = {}, starred = false, items = [], revision = 0;
async function calls(reset, more=false) {
  const version = ++revision;
  const params = new URLSearchParams(filters);
  if (starred) params.set("bookmarked","true");
  if (more) params.set("offset",items.length);
  const tags = Object.entries(filters).map(([key,val]) => {
    if (["start","end"].includes(key) && /^\d+$/.test(val)) val = time(Number(val));
    return key + " " + val;
  });
  $("applied").hidden = !tags.length;
  const clear = button("Clear filters","x", clearFilters);
  clear.append(tags.join(" · "));
  $("applied").replaceChildren(clear);
  $("stars").setAttribute("aria-pressed", String(starred));
  try {
    const result = await request("calls?" + params);
    if (revision !== version) return;
    const unique = more ? result.filter(c => !items.some(item => item.id === c.id)) : result;
    if (!more) { items = []; $("calls").replaceChildren(); }
    items.push(...unique);
    $("calls").append(...unique.map(row));
    if (!items.length) $("calls").append(node("p","No matching recordings.", "empty"));
    $("more").hidden = result.length < 50;
    if (reset) $("scroll").scrollTop = 0;
    controls();
  } catch (error) {
    if (version !== revision) return;
    if (!more) {
      $("calls").replaceChildren(node("p", error.message === "422" ?
        "Check your filters. For a repeated Chicago hour, choose a time in History." :
        "Could not load recordings.", "empty"));
      $("more").hidden = true;
    }
  }
}
function clearFilters() {
  filters = {};
  $("query").reset();
  $("filters").close();
  calls(true);
}
$("more").onclick = () => calls(false, true);
$("clearFilters").onclick = clearFilters;
$("stars").onclick = () => { starred = !starred; calls(true); };
$("filter").onclick = () => $("filters").showModal();
document.querySelectorAll("[data-dismiss]").forEach(b => b.onclick = () => b.closest("dialog").close());
$("query").onsubmit = event => {
  event.preventDefault();
  filters = {};
  for (const [key, value] of new FormData(event.target)) {
    if (!value.trim()) continue;
    if (key === "mhz") filters.hz = Math.round(Number(value) * 1e6);
    else filters[key] = value.trim();
  }
  $("filters").close();
  calls(true);
};
async function historyView() {
  try {
    const groups = await request("history");
    $("groups").replaceChildren(...groups.map(g => {
      const el = node("button");
      el.append(node("span", time(g.start)), node("strong", title(g) + (g.system ? " · " + g.system : "")),
        node("span", g.count + (g.count === 1 ? " call" : " calls") + " · " + lengthText(g.seconds)), icon("arrow"));
      el.onclick = () => {
        filters = {start:g.start, end:g.start + 3600};
        for (const field of ["system","name","talkgroup","hz","kind"]) if (g[field]) filters[field] = g[field];
        $("query").reset();
        starred = false;
        show("monitor");
        $("scroll").scrollTop = 0;
        $("calls").scrollIntoView({block:"nearest"});
      };
      return el;
    }));
    if (!groups.length) $("groups").append(node("p","No calls in this period."));
  } catch { warn("History unavailable."); }
}
function admin(s) {
  const disk = s.storage;
  const size = n => (n / 1048576).toLocaleString("en-US", {maximumFractionDigits:1}) + " MiB";
  function section(name, fields) {
    const el = node("section", undefined, "card");
    const data = node("dl");
    data.append(...fields.map(pair => line(...pair)));
    el.append(node("h2", name), data);
    return el;
  }
  $("stats").replaceChildren(
    section("Receiver", [
      ["Source",s.mode === "demo" ? "Simulator" : "SDS200"], ["Uptime", Math.floor(s.uptime/3600)+"h "+Math.floor(s.uptime/60)%60+"m "+s.uptime%60+"s"],
      ["Last audio",time(s.last_audio)], ["Last status",time(s.last_status)], ["Packet gaps",s.gaps],
      ["Invalid status",s.invalid], ["Reconnects",s.reconnects], ["Pre-roll",s.pre+" s"], ["End delay",s.delay+" s"]
    ]),
    section("Storage & retention", [
      ["Recorder",disk.limited ? "Storage limit" : $("recording").textContent], ["Archived calls",disk.count],
      ["Used / budget", size(disk.used) + " / " + size(disk.budget)], ["Free / reserve", size(disk.free) + " / " + size(disk.reserve)],
      ["Unsaved this session",s.dropped], ["Damaged writes",disk.damaged],
      ["Preview age",s.days+" days"], ["Eligible (excludes bookmarks)",disk.eligible_count+" · "+size(disk.eligible_bytes)]
    ])
  );
}
function show(next) {
  page = next;
  $("content").scrollTop = 0;
  document.querySelectorAll("[data-page]").forEach(btn => {
    $(btn.dataset.page).hidden = page !== btn.dataset.page;
    if (btn.dataset.page === page) btn.setAttribute("aria-current","page");
    else btn.removeAttribute("aria-current");
  });
  if (page === "history") historyView();
  if (page === "monitor") calls(false);
  controls();
  refresh();
}
document.querySelectorAll("[data-page]").forEach(b => b.onclick = () => show(b.dataset.page));
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
window.addEventListener("pagehide", () => { stopLive(); closeClip(); });
setInterval(refresh, 750);
start(false);
