"use strict";
let processingRequest = 0, transcriptRequest = 0, pollTranscript;
const bytes = n => (n / 1048576).toLocaleString("en-US", {maximumFractionDigits:2}) + " MiB";
function clearPrivateViews() {
  processingRequest++;
  transcriptRequest++;
  clearTimeout(pollTranscript);
  clearDaily();
  for (const id of ["transcript","info","jobStats","groups"]) $(id).replaceChildren();
  for (const id of ["aiConfig","backfill","query"]) $(id).reset();
  $("aiOptions").hidden = true;
  $("download").removeAttribute("href");
}
function aiMessage(a) {
  if (a.fault) return "Local processing unavailable. Check private storage and worker setup.";
  if (!a.enabled) return "Local processing is disabled. Recording and activity counts work offline.";
  if (a.error) return a.error;
  if (a.settings.mode === "off") return "Transcription is off. Select a mode to opt in.";
  return a.settings.paused ? "Processing paused." : "Local processing enabled. Check machine-generated text against the audio.";
}
async function processingView() {
  const version = ++processingRequest;
  try {
    const a = await request("ai");
    if (version !== processingRequest || !csrf) return;
    label("aiNote", aiMessage(a), a.error || a.fault ? "warn" : "");
    $("aiOptions").hidden = !a.enabled;
    if (!a.enabled) return;
    const s = a.settings;
    $("speechMode").value = s.mode;
    $("speechModel").value = s.model;
    $("channels").value = s.channels.join(", ");
    $("tgList").value = s.talkgroups.join(", ");
    $("idleFrom").value = s.idle_start < 0 ? "" : s.idle_start;
    $("idleUntil").value = s.idle_end < 0 ? "" : s.idle_end;
    $("summarize").checked = s.summary;
    $("scheduled").checked = a.schedule.enabled;
    $("runAt").value = a.schedule.clock;
    $("pauseJobs").textContent = s.paused ? "Resume processing" : "Pause processing";
    $("pauseJobs").onclick = () => saveProcessing({paused:!s.paused});
    $("jobStats").replaceChildren(...[
      ["Verified files",Object.keys(a.models).join(", ") || "None"],
      ["Model storage",bytes(a.model_bytes)], ["Queue / running / failed", [a.backlog,a.running,a.failed].join(" / ")],
      ["Derived use / budget",bytes(a.used)+" / "+bytes(a.budget)],
      ["Working copies",bytes(a.working)], ["Daily reports",bytes(a.reports)],
      ["Peak worker memory",bytes(a.rss)], ["Processing time",a.elapsed.toFixed(1)+" s"],
      ["Speech per recorded minute",a.seconds_per_minute.toFixed(1)+" s"],
      ["Last scheduled day",a.schedule.last]
    ].map(pair => line(...pair)));
    for (const id of ["first","last"]) {
      $(id).max = a.today;
      if (!$(id).value) $(id).value = a.today;
    }
    $("backfill").querySelector("button").disabled = s.mode === "off" || !a.models[s.model] || a.limited;
  } catch {
    label("aiNote","Cannot read local settings. Check private storage and refresh.","fail");
  }
}
async function saveProcessing(settings, schedule) {
  const session = csrf;
  try {
    await request("ai/settings", settings);
    if (!csrf || csrf !== session) return;
    if (schedule) await request("ai/schedule", schedule);
    await processingView();
  } catch {
    label("aiNote","Could not save all settings. Check channel choices, hours and processing mode. Refresh to verify.","fail");
  }
}
$("checkAI").onclick = processingView;
$("aiConfig").onsubmit = event => {
  event.preventDefault();
  const list = id => $(id).value.split(",").map(v => v.trim()).filter(Boolean);
  const hour = id => $(id).value === "" ? -1 : Number($(id).value);
  const mode = $("speechMode").value, summary = $("summarize").checked;
  if ((summary && mode === "off") || ($("scheduled").checked && !summary)) {
    label("aiNote","Choose a transcription mode for summaries. Scheduling also requires Allow local summaries.","warn");
    return;
  }
  saveProcessing({mode, summary, model:$("speechModel").value, channels:list("channels"),
    talkgroups:list("tgList"), idle_start:hour("idleFrom"), idle_end:hour("idleUntil")},
    {enabled:$("scheduled").checked,clock:$("runAt").value});
};
async function previewBackfill(first, last) {
  try {
    const session = csrf;
    const preview = await request("ai/backfill", {first,last});
    if (!csrf || csrf !== session) return;
    if (!preview.count) return window.alert("No new eligible recordings for the selected dates and settings.");
    if (!window.confirm("Queue up to " + preview.count + " eligible recordings for " + first + " through " + last +
        "? Estimated work space " + bytes(preview.estimate) + ". Queue and storage limits apply.")) return;
    const result = await request("ai/backfill", {first,last,confirm:true});
    if (!csrf || csrf !== session) return;
    window.alert(result.queued + " of " + result.count + " eligible recordings queued. Preview again after processing if needed.");
    if (page === "daily") dailyView();
    if (page === "admin") processingView();
  } catch { warn("Could not finish backfill. Check your dates, processing mode and available storage."); }
}
$("backfill").onsubmit = event => {
  event.preventDefault();
  previewBackfill($("first").value,$("last").value);
};

function control(text, action) {
  const btn = node("button", text, "control");
  btn.type = "button";
  btn.onclick = action;
  return btn;
}
function evidence(call, offset, caption, text) {
  const btn = node("button", undefined, "evidence");
  const body = node("span");
  body.append(node("small",caption),text);
  btn.append(icon("play"),body);
  btn.onclick = () => {
    if ($("details").open) $("details").close();
    play(call,offset);
  };
  return btn;
}
function correction(call, span, index, row) {
  const form = node("form"), input = node("input");
  form.method = "post";
  form.autocomplete = "off";
  input.value = span.text;
  input.spellcheck = false;
  input.setAttribute("autocorrect","off");
  input.setAttribute("aria-label","Correct transcript segment");
  input.required = true;
  input.maxLength = 2048;
  form.append(input,node("button","Save correction","control good"),control("Cancel",() => transcriptView(call)));
  form.onsubmit = async event => {
    event.preventDefault();
    try {
      await request("transcript/" + call.id + "/edit", {segment:index,text:input.value});
      if (form.isConnected) transcriptView(call);
    } catch { form.append(node("p","Correction rejected. Check the text and storage.","fail")); }
  };
  row.replaceWith(form);
  input.focus();
}
$("details").addEventListener("close",() => {
  transcriptRequest++;
  clearTimeout(pollTranscript);
  $("transcript").replaceChildren();
});
async function transcriptView(c) {
  clearTimeout(pollTranscript);
  const version = ++transcriptRequest, box = $("transcript"), path = "transcript/" + c.id;
  const active = () => csrf && version === transcriptRequest && $("details").open;
  const heading = node("h3","Transcript");
  box.replaceChildren(heading);
  try {
    const a = await request("ai");
    if (!active()) return;
    if (!a.enabled) return box.append(node("p",aiMessage(a)));
    const tr = await request(path);
    if (!active()) return;
    const s = a.settings;
    const messages = {
      usable:"Machine-generated · Unverified. Check the original audio.",
      silent:"Silence detected.", unclear:"Speech unintelligible.", unintelligible:"Speech unintelligible.",
      pending:"Pending local transcription.", failed:"Transcription failed.",
      skipped:tr.removed ? "Transcript removed. Automatic processing blocked." : "No transcript."
    };
    box.append(node("p",messages[tr.state],tr.state === "failed" ? "fail" : ""));
    if (tr.model) box.append(node("p",a.engine.split("+")[0] + " · " + tr.model +
      (tr.sha256 ? " · SHA-256 " + tr.sha256.slice(0,12) + "…" : ""),"fine"));
    if (uncertain(c) || c.flags.includes("packet_gap")) box.append(node("p",
      [uncertain(c) && "Uncertain channel",c.flags.includes("packet_gap") && "Packet gaps"].filter(Boolean).join(" · "),"warn"));
    tr.segments.forEach((span,i) => {
      const row = node("div",undefined,"segment");
      const edited = tr.edits.some(e => e.segment === i);
      row.append(evidence(c,span.start,(edited ? "Owner edit · " : "") + span.start.toFixed(2) + "–" +
        span.end.toFixed(2) + " s",span.text),control("Edit",()=>correction(c,span,i,row)));
      box.append(row);
    });
    if (tr.edits.length) {
      const log = node("details");
      log.append(node("summary","Original and edit history"));
      tr.original.forEach((seg,i) => log.append(node("p","Original " + (i+1) + " · " + seg.text)));
      tr.edits.forEach(e => log.append(node("p","v" + e.version + " · Segment " + (e.segment+1) + " · " + time(e.edited) + " · " + e.text)));
      box.append(log);
    }
    const actions = node("div",undefined,"toolsRow");
    function add(name,action) {
      actions.append(control(name,async () => {
        if (action === "remove" && !window.confirm("Remove this transcript, edits and affected daily summary? The WAV stays saved.")) return;
        try {
          await request(path,{action});
          if (active()) transcriptView(c);
        } catch { if (active()) box.append(node("p","Check processing mode, channel selection and queue capacity.","fail")); }
      }));
    }
    if (tr.state === "pending") {
      add("Cancel job","cancel");
      pollTranscript = setTimeout(() => { if (active()) transcriptView(c); },5000);
    } else if (["skipped","failed"].includes(tr.state) && s.mode !== "off" && a.models[s.model] && !a.limited) {
      if (tr.state === "failed") add("Retry","retry");
      else add("Transcribe","queue");
    }
    if (tr.state !== "skipped") add("Remove transcript","remove");
    box.append(actions);
    if (a.error || s.mode === "off" || s.paused) box.append(node("p",aiMessage(a),"warn"));
  } catch { if (active()) box.append(node("p","Transcript unavailable. The original audio is independent.","fail")); }
}
