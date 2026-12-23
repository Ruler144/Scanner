"use strict";
// A new arrival never moves, replaces or reorders the open window.
let starred = false;
const {calls, historyView, browseFilters, resetBrowse} = (() => {
  let filters = {}, cursor = "", revision = 0, historyRevision = 0;
  let loading = false, checking = false;

  function groupLabel(g) {
    const frequency = g.hz ? mhz(g.hz) + " MHz" : "";
    const identifier = g.talkgroup ? "TG " + g.talkgroup :
      g.kind === "trunked" ? ["Unknown TG", frequency].filter(Boolean).join(" · ") :
      frequency || "Unknown";
    return [g.name || "Unknown channel", g.system || "Unknown system", identifier,
      g.department, g.modulation].filter(Boolean).join(" · ");
  }

  function renderFilters() {
    const tags = Object.entries(filters).map(([key, value]) => {
      if (key === "group") return time(value.start) + " · " + groupLabel(value);
      if (key === "channel") return groupLabel(value);
      if (key === "uncertain") return "Uncertain only";
      if (key === "phrase") return "Transcript phrase";
      if (key === "hz") return mhz(value) + " MHz";
      if (["start", "end"].includes(key) && /^\d+$/.test(value)) value = time(Number(value));
      return key + " " + value;
    });
    $("applied").hidden = !tags.length;
    const clear = button("Clear filters", "x", clearFilters);
    clear.append(tags.join(" · "));
    $("applied").replaceChildren(clear);
    $("stars").setAttribute("aria-pressed", String(starred));
  }

  function invalidate() {
    revision++;
    cursor = "";
    loading = checking = false;
    $("more").hidden = $("newCalls").hidden = true;
    $("calls").replaceChildren();
    $("scroll").scrollTop = 0;
  }

  function resetBrowse() {
    invalidate();
    historyRevision++;
    filters = {};
    starred = false;
    $("query").reset();
    $("groups").replaceChildren();
    $("applied").replaceChildren();
  }

  function query() {
    return {filters: {...filters, bookmarked: starred}, cursor};
  }

  async function arrivals() {
    if (checking) return;
    checking = true;
    const version = revision;
    try {
      const result = await request("browse", {...query(), check: true});
      if (version !== revision) return;
      const count = result.arrivals;
      const before = $("calls").getBoundingClientRect().top;
      $("newCalls").textContent = "Show " + count + (count === 1 ? " new call" : " new calls");
      $("newCalls").hidden = !count;
      // Compensate only for movement the browser did not already anchor.
      // Desktop has an inner scroller. Mobile scrolls the entire page.
      if (page === "monitor") {
        const delta = $("calls").getBoundingClientRect().top - before;
        if ($("scroll").scrollTop) $("scroll").scrollTop += delta;
        else if (before < 0) $("content").scrollTop += delta;
      }
    } catch {
      if (version === revision) warn("Could not check for new recordings.");
    } finally {
      if (version === revision) checking = false;
    }
  }

  async function calls(reset, more = false) {
    if (reset) invalidate();
    if (loading || !csrf) return;
    if (!more && cursor) return arrivals();
    const version = revision;
    loading = true;
    $("more").disabled = true;
    if (!more) renderFilters();
    try {
      const result = await request("browse", query());
      if (version !== revision) return;
      if (!more) $("calls").replaceChildren();
      $("calls").append(...result.items.map(row));
      cursor = result.cursor;
      if (!$("calls").childElementCount) {
        $("calls").append(node("p", "No matching recordings.", "empty"));
      }
      $("more").hidden = !result.more;
      controls();
    } catch (error) {
      if (version !== revision) return;
      if (more) {
        warn("Could not load earlier calls. Try again.");
      } else {
        const message = error.message === "422" ?
          "Check your filters. For a repeated Chicago hour, choose a time in History." :
          error.message === "409" ? "Transcript search is unavailable." : "Could not load recordings.";
        $("calls").replaceChildren(node("p", message, "empty"));
      }
    } finally {
      if (version === revision) {
        loading = false;
        $("more").disabled = false;
      }
    }
  }

  function clearFilters() {
    filters = {};
    $("query").reset();
    $("filters").close();
    calls(true);
  }

  function browseFilters(values) {
    invalidate();
    filters = Object.fromEntries(Object.entries(values).filter(([, v]) => v != null && v !== ""));
    starred = false;
    $("query").reset();
    show("monitor");
    document.querySelector(".records").scrollIntoView({block:"nearest"});
  }

  async function historyView() {
    const version = ++historyRevision;
    try {
      const groups = await request("history");
      if (version !== historyRevision || page !== "history") return;
      $("groups").replaceChildren(...groups.map(({count, seconds, truncated, ...group}) => {
        const el = node("button");
        el.append(node("span", time(group.start)), node("strong", groupLabel(group)),
          node("span", count + (count === 1 ? " call" : " calls") + " · " + lengthText(seconds)),
          icon("arrow"));
        el.onclick = () => browseFilters({group});
        return el;
      }));
      if (!groups.length) $("groups").append(node("p", "No calls in this period."));
      if (groups[0]?.truncated) {
        $("groups").prepend(node("p", "Only the first 500 groups are shown. Use Recordings filters for the rest.", "warn"));
      }
    } catch {
      if (version === historyRevision) warn("History unavailable.");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("more").onclick = () => calls(false, true);
    $("newCalls").onclick = () => {
      if (filters.group) delete filters.group.through;
      calls(true);
    };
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
        else if (key === "uncertain") filters.uncertain = true;
        else filters[key] = value.trim();
      }
      $("filters").close();
      calls(true);
    };
  });

  return {calls, historyView, browseFilters, resetBrowse};
})();
