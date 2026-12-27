"use strict";
let processingRequest = 0, transcriptRequest = 0, pollTranscript;
let settingsRevision = "";
const bytes = n => (n / 1048576).toLocaleString("en-US", {maximumFractionDigits:2}) + " MiB";
function clearPrivateViews() {
  processingRequest++;
  transcriptRequest++;
  clearTimeout(pollTranscript);
  clearDaily();
  for (const id of ["transcript","info","jobStats","groups","selections","selectionHint"]) $(id).replaceChildren();
  for (const id of ["aiConfig","backfill","query"]) $(id).reset();
  $("aiOptions").hidden = $("scopeReview").hidden = true;
  $("selectionEditor").hidden = $("selectionEditor").disabled = true;
  $("download").removeAttribute("href");
}
function aiMessage(a) {
  if (a.enabled && !a.schedule) {
    const running = a.settings.mode !== "off" && !a.settings.paused && !a.halted;
    return (a.halted ? a.error + " " : "") + "Daily reports and schedule unavailable. Check private storage. " + (running ?
      "Transcription is still on. You can still pause it or turn it off." : "Transcription is stopped.");
  }
  if (a.fault && !a.enabled) return "Local processing unavailable. Check private storage and worker setup.";
  if (a.halted) return a.error;
  if (a.fault) return "Daily reports unavailable. Check private storage. " + (a.error || "Transcription settings still apply.");
  if (!a.enabled) return "Local processing is disabled. Recording and activity counts work offline.";
  if (a.settings.review_required) return "Review your previous selection in Administration before processing.";
  if (a.error) return a.error;
  if (a.settings.mode === "off") return "Transcription is off. Select a mode to opt in.";
  return a.settings.paused ? "Processing paused." : "Local processing enabled. Check machine-generated text against the audio.";
}
// Lists of bare names and TG IDs can silently cover multiple systems. Keep
// each exact identity together and send only the fields for its own type.
function selectionCount() {
  const rows = [...$("selections").children];
  rows.forEach((row, i) => {
    row.querySelector("strong").textContent = "Channel " + (i+1);
    row.querySelector("button").setAttribute("aria-label","Remove channel " + (i+1));
  });
  $("addIdentity").disabled = rows.length >= 32;
  label("selectionHint",rows.length + " of 32 channels. Save settings to apply this list.","fine");
}
function addIdentity(item = {}) {
  const row = node("div",undefined,"identity");
  const header = node("div",undefined,"row");
  header.append(node("strong"),control("Remove",() => {
    row.remove();
    selectionCount();
    $("addIdentity").focus();
  }));
  const common = node("div",undefined,"fields");
  const kind = node("select");
  kind.name = "kind";
  kind.append(new Option("Talkgroup","trunked"),new Option("Conventional","conventional"));
  kind.value = item.kind || "trunked";
  const type = node("label","Type");
  type.append(kind);
  common.append(type);
  function field(name,caption) {
    const label = node("label",caption), input = node("input");
    input.name = name;
    input.value = item[name] ?? "";
    input.required = true;
    input.spellcheck = false;
    input.setAttribute("autocorrect","off");
    input.setAttribute("autocapitalize","none");
    input.maxLength = 64;
    if (name === "talkgroup" || name === "hz") {
      input.inputMode = "numeric";
      input.maxLength = name === "hz" ? 10 : 9;
      input.pattern = name === "hz" ? "[1-9][0-9]{0,9}" : "[0-9]{1,9}";
    }
    label.append(input);
    return label;
  }
  common.append(field("system","System"));
  const trunked = node("div",undefined,"fields");
  trunked.append(field("talkgroup","Talkgroup ID"));
  const conventional = node("div",undefined,"fields");
  conventional.append(field("department","Department"),field("name","Channel name"),
    field("hz","Frequency in Hz"),field("modulation","Modulation"));
  function chooseType() {
    trunked.hidden = kind.value !== "trunked";
    conventional.hidden = !trunked.hidden;
    for (const group of [trunked,conventional]) {
      for (const input of group.querySelectorAll("input")) input.disabled = group.hidden;
    }
  }
  kind.onchange = chooseType;
  chooseType();
  row.append(header,common,trunked,conventional);
  $("selections").append(row);
  selectionCount();
  return kind;
}
function chooseMode() {
  const inactive = $("speechMode").value !== "selected";
  $("selectionEditor").hidden = $("selectionEditor").disabled = inactive;
  if (!inactive && !$("selections").childElementCount) addIdentity();
}
$("speechMode").onchange = chooseMode;
$("addIdentity").onclick = () => addIdentity().focus();
function identities() {
  return [...$("selections").children].map(row => {
    const identity = {};
    for (const field of row.querySelectorAll("input:enabled,select:enabled")) {
      identity[field.name] = field.name === "hz" ? Number(field.value) : field.value;
    }
    return identity;
  });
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
    settingsRevision = a.revision;
    $("speechMode").value = s.mode;
    $("speechModel").value = s.model;
    $("selections").replaceChildren();
    s.selections.forEach(addIdentity);
    chooseMode();
    $("scopeReview").hidden = !s.review_required;
    $("idleFrom").value = s.idle_start < 0 ? "" : s.idle_start;
    $("idleUntil").value = s.idle_end < 0 ? "" : s.idle_end;
    $("summarize").checked = s.summary;
    // Unknown, not off. Stopping still works without the Daily database.
    $("scheduled").disabled = $("runAt").disabled = !a.schedule;
    $("scheduled").checked = !!a.schedule?.enabled;
    if (a.schedule) $("runAt").value = a.schedule.clock;
    $("pauseJobs").textContent = s.paused ? "Resume processing" : "Pause processing";
    $("pauseJobs").disabled = !!s.review_required;
    $("pauseJobs").onclick = () => saveProcessing({paused:!s.paused});
    $("jobStats").replaceChildren(...[
      ["Verified files",Object.keys(a.models).join(", ") || "None"],
      ["Model storage",bytes(a.model_bytes)], ["Queue / running / failed", [a.backlog,a.running,a.failed].join(" / ")],
      ["Derived use / budget",bytes(a.used)+" / "+bytes(a.budget)],
      ["Working copies",bytes(a.working)], ["Daily reports",bytes(a.reports)],
      ["Peak worker memory",bytes(a.rss)], ["Processing time",a.elapsed.toFixed(1)+" s"],
      ["Speech per recorded minute",a.seconds_per_minute.toFixed(1)+" s"],
      ["Last scheduled day",a.schedule ? a.schedule.last : "Unavailable"]
    ].map(pair => line(...pair)));
    for (const id of ["first","last"]) {
      $(id).max = a.today;
      if (!$(id).value) $(id).value = a.today;
    }
    $("backfill").querySelector("button").disabled = s.mode === "off" || s.paused || !a.models[s.model] || a.limited;
  } catch {
    label("aiNote","Cannot read local settings. Check private storage and refresh.","fail");
  }
}
async function saveProcessing(settings, schedule) {
  // One save at a time. The next one needs the revision this one returns.
  const session = csrf, pause = $("pauseJobs"), blocked = pause.disabled;
  $("saveAI").disabled = pause.disabled = true;
  try {
    const saved = await request("ai/settings", {...settings, revision:settingsRevision});
    if (!csrf || csrf !== session) return;
    if (schedule && saved.schedule) await request("ai/schedule", {...schedule, revision:saved.revision});
    await processingView();
  } catch (error) {
    pause.disabled = blocked;
    label("aiNote",error.message === "409" ?
      "Settings changed since this page loaded. Not everything was saved. Refresh, review the current settings and try again." :
      "Could not save all settings. Check channel choices, hours and processing mode. Refresh to verify.","fail");
  } finally { $("saveAI").disabled = false; }
}
$("checkAI").onclick = processingView;
$("aiConfig").onsubmit = event => {
  event.preventDefault();
  const hour = id => $(id).value === "" ? -1 : Number($(id).value);
  const mode = $("speechMode").value, summary = $("summarize").checked;
  if ((summary && mode === "off") || ($("scheduled").checked && !summary)) {
    label("aiNote","Choose a transcription mode for summaries. Scheduling also requires Allow local summaries.","warn");
    return;
  }
  const settings = {mode, summary, model:$("speechModel").value,
    idle_start:hour("idleFrom"), idle_end:hour("idleUntil")};
  if (mode === "selected") {
    settings.selections = identities();
    const invalid = settings.selections.some(identity =>
      Object.values(identity).some(v => typeof v === "string" && (!v.trim() || v !== v.trim())) ||
      identity.hz > 2000000000);
    const unique = new Set(settings.selections.map(v => JSON.stringify(v)));
    if (invalid || !unique.size || unique.size !== settings.selections.length) {
      label("selectionHint","Add at least one complete, unique channel. Check spacing and use a frequency up to 2000000000 Hz.","warn");
      return;
    }
    if (new TextEncoder().encode(JSON.stringify({...settings, revision:settingsRevision})).length > 4096) {
      label("selectionHint","This list exceeds the 4 KiB request limit. Remove some entries before saving.","warn");
      return;
    }
  }
  saveProcessing(settings,$("scheduled").disabled ? undefined :
    {enabled:$("scheduled").checked,clock:$("runAt").value});
};
async function previewBackfill(first, last) {
  const session = csrf;
  try {
    const preview = await request("ai/backfill", {first,last});
    if (!csrf || csrf !== session) return;
    if (!preview.count) return window.alert("No new eligible recordings for the selected dates and settings.");
    if (!preview.approval) return window.alert("Cannot confirm these recordings. Request a fresh preview.");
    if (!window.confirm("Queue up to " + preview.count + " eligible recordings for " + first + " through " + last +
        " (Chicago)? Estimated work space " + bytes(preview.estimate) + ". Only recordings in this preview can be queued." +
        (preview.more ? " Preview again for additional recordings." : ""))) return;
    const result = await request("ai/backfill", {first,last,confirm:true,approval:preview.approval});
    if (!csrf || csrf !== session) return;
    const partial = result.queued < preview.count;
    window.alert(result.queued + " of " + preview.count + " approved recordings queued." +
      (partial ? " Some were no longer eligible or exceeded queue or storage limits." : "") +
      (partial || preview.more ? " Preview again to review remaining recordings." : ""));
    if (page === "daily") dailyView();
    if (page === "admin") processingView();
  } catch (error) {
    if (!csrf || csrf !== session) return;
    warn(error.message === "409" ? "This preview expired or changed. Request a fresh preview before confirming." :
      "Could not finish backfill. Check your dates, processing mode and available storage.");
  }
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
function correction(call, span, index, row, revision) {
  // Keep the draft in this open dialog only. A competing edit or a replacement
  // transcript must never retarget it, even if the segment number is unchanged.
  for (const button of $("transcript").querySelectorAll("button")) button.disabled = true;
  const form = node("form"), input = node("input");
  form.method = "post";
  form.className = "draft";
  form.autocomplete = "off";
  input.value = span.text;
  input.spellcheck = false;
  input.setAttribute("autocorrect","off");
  input.setAttribute("aria-label","Correct transcript segment");
  input.required = true;
  input.maxLength = 2048;
  const save = node("button","Save correction","control good");
  const cancel = control("Cancel",() => transcriptView(call));
  const notice = node("p",undefined,"fail");
  notice.setAttribute("role","alert");
  form.append(node("small","Draft · " + span.start.toFixed(2) + "–" + span.end.toFixed(2) + " s"),
    input,save,cancel,notice);
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = cancel.disabled = input.readOnly = true;
    try {
      await request("transcript/" + call.id + "/edit", {segment:index,text:input.value,revision});
      if (form.isConnected) transcriptView(call);
    } catch (error) {
      if (!form.isConnected) return;
      cancel.disabled = input.readOnly = false;
      cancel.textContent = "Discard draft and refresh";
      notice.textContent = error.message === "409" ?
        "Transcript changed. Your draft was not saved. Copy it before refreshing, then check the recording and timing." :
        "Could not confirm the correction. Copy your draft and refresh to check the edit history.";
      input.focus();
    }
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
    const reasons = {
      cancelled:"No transcript. Job cancelled. Only a new per-call request can requeue it.",
      revoked:"A scope change stopped this job. An approved backfill can include it if still eligible.",
      legacy:"Previous skip reason unknown. Only a new per-call request can requeue this job.",
      unverified:"Source changed before verification. Review the audio before requeueing."
    };
    const messages = {
      usable:"Machine-generated · Unverified. Check the original audio.",
      silent:"Silence detected.", unclear:"Speech unintelligible.", unintelligible:"Speech unintelligible.",
      pending:"Pending local transcription.", failed:"Transcription failed.",
      skipped:tr.removed ? "Transcript removed. Automatic processing blocked." : reasons[tr.reason] || "No transcript."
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
        span.end.toFixed(2) + " s",span.text),control("Edit",()=>correction(c,span,i,row,tr.revision)));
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
        if (!active()) return;
        clearTimeout(pollTranscript);
        actions.querySelectorAll("button").forEach(btn => btn.disabled = true);
        try {
          await request(path,{action,revision:tr.revision,state:tr.state});
          if (active()) transcriptView(c);
        } catch (error) {
          if (!active()) return;
          const message = error.message === "409" ?
            "Transcript changed. Action refused. Copy any draft before refreshing, then review the latest state." :
            "Could not confirm the action. Copy any draft and refresh before trying again.";
          const notice = node("p",message,"fail");
          notice.setAttribute("role","alert");
          actions.replaceChildren(notice,control("Refresh transcript",() => transcriptView(c)));
        }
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
