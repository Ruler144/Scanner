"use strict";
// The server supplies Chicago dates and UTC boundaries. Phone time never sets scope.
let dayRequest = 0, reportOffset = 0, reportClock, reportRevision = "";
function clearDaily() {
  dayRequest++;
  clearTimeout(reportClock);
  reportOffset = 0;
  $("reportDate").value = "";
  $("scope").replaceChildren(new Option("All channels",""));
  $("dailyData").hidden = true;
  for (const id of ["metrics","timeline","byHour","byChannel","dayStats","coverage","breakdown","dayHelp","reportTotals"]) $(id).replaceChildren();
}
function dayScope() {
  return $("scope").value ? JSON.parse($("scope").value) : {};
}
function channelFilter(c) {
  const {kind,system,name,talkgroup,hz,department,modulation} = c;
  return {channel:{kind,system,name,talkgroup,hz,department,modulation}};
}
function channelTitle(c) {
  return [c.name || "Unknown",c.system,c.talkgroup ? "TG " + c.talkgroup : c.hz ? mhz(c.hz) + " MHz" : "",
    c.department,c.modulation].filter(Boolean).join(" · ");
}
function scopeOptions(data, selected) {
  const options = [new Option("All channels","")];
  const systems = new Set();
  for (const c of data.channels) if (c.system) systems.add(c.system);
  for (const system of systems) options.push(new Option("System · " + system,JSON.stringify({system})));
  for (const c of data.channels) options.push(new Option(
    (c.talkgroup ? "Talkgroup" : c.kind === "conventional" ? "Conventional" : "Channel") +
    " · " + channelTitle(c), JSON.stringify(channelFilter(c))));
  $("scope").replaceChildren(...options);
  $("scope").value = selected;
}
function openRecordings(data, scope, hour) {
  const start = hour ?? data.start;
  browseFilters({...scope,start:String(start),end:String(hour === undefined ? data.end : start + 3600)});
}
function durationLabel(seconds) {
  if (seconds < 60) return seconds === 0 ? "0 s" : +seconds.toFixed(3) + " s";
  return Math.floor(seconds/3600) + "h " + Math.floor(seconds/60)%60 + "m " + +(seconds%60).toFixed(3) + "s";
}
function countText(n, label) {
  return n + " " + label + (n === 1 ? "" : "s");
}
function dayActivity(data, scope) {
  const h = data.health;
  const peak = Math.max(0,...data.hours.map(x => x[1]));
  const busiest = data.hours.filter(x => x[1] === peak).map(x => time(x[0])).join(", ");
  $("metrics").replaceChildren(...[
    ["Recorded clips",data.count],["Recorded audio",durationLabel(data.seconds)],
    ["Bookmarked",data.bookmarked],["Clips with gaps",data.flagged]
  ].map(([name,value]) => {
    const card = node("dl",undefined,"card inset");
    card.append(node("dt",name),node("dd",value));
    return card;
  }));
  $("dayStats").replaceChildren(...[
    ["Busiest hour" + (peak ? " · " + countText(peak,"clip") : ""),busiest],
    ["Clips crossing midnight",data.crossing],["Gap events logged · all channels",h.gaps],
    ["Receiver online · all channels",durationLabel(h.received)],
    ["Offline · " + countText(h.outages,"outage"),durationLabel(h.offline)],
    ["Unknown monitoring time",durationLabel(h.unknown)],["Dropped recordings",h.dropped]
  ].map(pair => line(...pair)));
  const entry = (name,amount,click) => {
    const el = node("button");
    el.append(node("span",name),node("small",amount));
    el.onclick = click;
    return el;
  };
  $("byChannel").replaceChildren(...data.channels.map(c => entry(channelTitle(c),countText(c.count,"clip"),
    () => openRecordings(data,channelFilter(c)))));
  $("byHour").replaceChildren(...data.hours.map(([hour,count]) => entry(time(hour),countText(count,"clip"),
    () => openRecordings(data,scope,hour))));
  $("allCalls").onclick = () => openRecordings(data,scope);
}
function daySummary(data, ai, scope) {
  const s = data.summary, c = data.categories, active = ai.enabled && ai.settings.mode !== "off";
  const capable = active && ai.settings.summary && ai.models.qwen && !ai.limited;
  // The processing state and batch counts belong to the entire request. Only
  // the timeline, visible count and coverage breakdown follow the channel filter.
  const day = data.full_categories;
  const partial = day.failed + day.pending + day.skipped > 0 || s.failed > 0 || s.partial > 0;
  const status = data.stale ? "Stale · " + s.state :
    s.state === "complete" && partial ? "Partial" : s.state === "idle" ? (capable ? "Ready" : "Off") : s.state;
  label("dayState",status,"badge " + (partial || data.stale ? "warn" : ""));
  const help = [];
  if (!active || ai.error || ai.settings.paused) help.push(aiMessage(ai));
  if (active && !ai.settings.summary) help.push("Summaries are off. Enable in Administration.");
  if (!c.usable) help.push("No usable transcripts in this view.");
  if (data.stale) help.push("Sources changed or a refresh is incomplete. Older selections may still appear.");
  const totals = $("reportTotals");
  totals.hidden = s.state === "idle";
  totals.replaceChildren();
  if (!totals.hidden) {
    help.push("Full-day processing includes privacy checks. Only eligible excerpts are ranked.");
    totals.append(...[
      ["Sources fully processed",s.sent + " of " + s.sources],
      ["Sources partly processed",s.partial],
      ["Sources ranked",s.ranked],
      ["Failed batches",s.failed + " of " + s.batches],
      ["Excerpts withheld for privacy or evidence",s.omitted],
      ["Batches with no selection",s.abstentions],
      ["Highlights · entire day",s.highlights],
      ["Highlights in this view",data.item_count]
    ].map(pair => line(...pair)));
    if (s.version) help.push("Last complete version " + s.version + " · " + time(s.completed) + ".");
    if (s.state === "pending") help.push("Processing in progress.");
    if (s.state === "complete" && !data.item_count) help.push("No supported excerpts to show.");
  }
  if (active && partial) help.push("Partial transcript or summary coverage for the day.");
  if (Object.keys(scope).length) help.push("Actions below apply to the entire day within your transcription settings.");
  label("dayHelp",help.join(" "),s.failed ? "fail" : partial ? "warn" : "");
  $("generate").textContent = data.today && s.state !== "idle" ? "Refresh today" : "Generate now";
  $("generate").disabled = !capable || !s.revision || !data.total || s.state === "pending";
  $("fillDay").disabled = !active || ai.settings.paused || !ai.models[ai.settings.model] || ai.limited;
  $("forgetDay").hidden = s.state === "idle";
  $("forgetDay").disabled = !s.revision;
  $("breakdown").replaceChildren(...[
    ["Usable",c.usable],["Silence",c.silent],["Unintelligible",c.unclear],["Pending",c.pending],
    ["Failed",c.failed],["Skipped or not requested",c.skipped],["Total",data.count]
  ].map(pair => line(...pair)));
  const timeline = $("timeline");
  timeline.replaceChildren();
  if (data.items.length) {
    timeline.append(node("h3","Reported traffic · " + (reportOffset+1) + "–" +
      (reportOffset+data.items.length) + " of " + data.item_count));
    const sources = node("details");
    sources.append(node("summary","Source calls on this page"));
    const ids = new Set();
    for (const item of data.items) {
      const call = item.call;
      const channel = uncertain(call) ? "Unknown · Uncertain channel" : channelTitle(call);
      const caption = time(call.start+item.offset) + " · " + channel + (call.flags.includes("packet_gap") ? " · Audio gap" : "");
      timeline.append(evidence(call,item.offset,caption,"“" + item.text + "”"));
      if (ids.has(call.id)) continue;
      ids.add(call.id);
      sources.append(evidence(call,0,time(call.start) + " · " + lengthText(call.duration),channel));
    }
    timeline.append(sources);
  }
  $("prevItems").hidden = !reportOffset;
  $("nextItems").hidden = reportOffset + data.items.length >= data.item_count;
}
async function dailyView() {
  clearTimeout(reportClock);
  const version = ++dayRequest, scope = dayScope();
  let date = $("reportDate").value;
  try {
    const ai = await request("ai");
    if (!csrf || version !== dayRequest) return;
    date ||= ai.today;
    $("reportDate").value = date;
    $("reportDate").max = ai.today;
    $("today").onclick = () => changeDay(ai.today);
    $("yesterday").onclick = () => changeDay(ai.yesterday);
    const data = await request("daily",{day:date,...scope,offset:reportOffset});
    if (!csrf || version !== dayRequest) return;
    if (reportOffset && reportOffset >= data.item_count) {
      reportOffset = 0;
      return dailyView();
    }
    if (!Object.keys(scope).length) scopeOptions(data,"");
    const h = data.health, c = data.categories;
    const lines = [data.count + " of " + countText(data.total,"finalized clip") + " · " + countText(c.usable,"usable transcript") + " · " +
      c.pending + " pending · " + c.failed + " failed · " + c.skipped + " skipped."];
    if (data.today) lines.push("Today so far · " + (data.capturing ? "Capturing" : "No open clip") + " · " + data.pending + " saving.");
    if (!data.count) lines.push(h.received ? "No recordings matched." : "No monitoring data confirms quiet conditions.");
    if (h.unknown || h.offline || h.degraded || h.dropped || h.gaps) lines.push("Monitoring incomplete. See activity for gaps.");
    if (data.fault) lines.push("Processing unavailable. Derived results may be missing.");
    label("coverage",lines.join(" "),data.fault || h.dropped ? "warn" : "");
    dayActivity(data,scope);
    reportRevision = data.summary.revision;
    daySummary(data,ai,scope);
    $("dailyData").hidden = false;
    if (data.summary.state === "pending" || data.stale || c.pending) reportClock = setTimeout(() => {
      if (page === "daily" && version === dayRequest && !document.hidden && !document.querySelector("#daily details[open]")) dailyView();
    },15000);
  } catch {
    if (version === dayRequest) {
      $("dailyData").hidden = true;
      label("coverage","Daily activity unavailable. Check the date and update the view.","warn");
    }
  }
}
function changeDay(date) {
  reportRevision = "";
  $("reportDate").value = date;
  $("scope").replaceChildren(new Option("All channels",""));
  $("dailyData").hidden = true;
  reportOffset = 0;
  dailyView();
}
async function reportAction(action) {
  const day = $("reportDate").value, revision = reportRevision;
  if (!revision) return;
  if (action === "remove" && !window.confirm("Remove this day's selections and prevent automatic regeneration? Audio and transcripts stay saved.")) return;
  // One decision per displayed report. Every refresh supplies a new one.
  reportRevision = "";
  $("generate").disabled = $("forgetDay").disabled = true;
  try {
    await request("daily/"+action,{day,revision});
    if (day === $("reportDate").value) dailyView();
  } catch (error) {
    if (day !== $("reportDate").value) return;
    clearTimeout(reportClock);
    label("dayHelp",error.message === "409" ?
      "Nothing changed. The report is different from the one shown, or summaries are unavailable. Update the view and review it first." :
      "Could not confirm the action. Check model setup, processing and storage, then update the view.","fail");
  }
}
$("scope").onchange = () => { reportOffset = 0; dailyView(); };
$("reportDate").onchange = () => { if ($("reportDate").validity.valid) changeDay($("reportDate").value); };
$("reloadDay").onclick = dailyView;
$("generate").onclick = () => reportAction("generate");
$("forgetDay").onclick = () => reportAction("remove");
$("fillDay").onclick = () => previewBackfill($("reportDate").value,$("reportDate").value);
$("prevItems").onclick = () => { reportOffset -= 50; dailyView(); };
$("nextItems").onclick = () => { reportOffset += 50; dailyView(); };
