// Context Fold panel: a chip under the composer, on the left; a click opens the fold report. Everything shown was
// read by the server (/api/workbench/fold?session=...): folds/state.json (what was folded, when) and the session
// journal's model_call rows (tokens in, cached, cost). It never estimates a cache hit.
(() => {
  "use strict";
  if (window.freehandFoldPanel) return;
  const REFRESH_MS = 4000;
  const NS = "http://www.w3.org/2000/svg";
  const compact = (n) => {
    const v = Number(n) || 0;
    return v >= 1e6 ? `${(v / 1e6).toFixed(2)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}K` : String(Math.round(v));
  };
  const pct = (n) => (n === null || n === undefined ? "—" : `${Number(n).toFixed(n >= 10 ? 0 : 1)}%`);
  const money = (n) => (n === null || n === undefined ? "—"
    : Math.abs(n) >= 0.005 ? `$${Number(n).toFixed(2)}` : `$${Number(n).toFixed(4)}`);
  const svgEl = (tag, attrs = {}) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const root = el("div", "cf-panel");
  root.id = "cf-panel";
  root.hidden = true;
  const chip = el("button", "cf-chip");
  chip.type = "button";
  chip.id = "cf-chip";
  chip.setAttribute("aria-expanded", "false");
  chip.setAttribute("aria-controls", "cf-pop");
  chip.title = "Context Fold: folds, cache hit after the last fold, context left";
  const mark = svgEl("svg", { viewBox: "0 0 12 12", "aria-hidden": "true" });
  const markPath = svgEl("path", { d: "M2 9V3l4 6 4-6v6", fill: "none", stroke: "currentColor", "stroke-width": "1.3",
                                  "stroke-linecap": "round", "stroke-linejoin": "round" });
  mark.append(markPath);
  const chipText = el("span", "cf-chip-text");
  chip.append(mark, chipText);
  const pop = el("div", "cf-pop");
  pop.id = "cf-pop";
  pop.hidden = true;
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "Context Fold");
  root.append(chip, pop);

  const state = { open: false, session: "", data: null, at: 0, asking: false, drawn: "" };

  // The rail is the one row directly under the composer: Context Fold's chip sits on its left and the meters' chips
  // on its right. Whichever add-on loads first makes the row and the others join it; if the page ever moves the
  // row, it is put back under the composer. The row keeps its height with or without a chip.
  function rail() {
    const composer = document.getElementById("composer");
    if (!composer || !composer.parentNode) return null;
    let bar = document.getElementById("fh-rail");
    if (!bar) {
      bar = el("div", "fh-rail");
      bar.id = "fh-rail";
    }
    if (bar.previousElementSibling !== composer) composer.insertAdjacentElement("afterend", bar);
    if (root.parentNode !== bar) bar.append(root);
    return bar;
  }
  function mount() { return Boolean(rail()); }
  let watching = false;
  function watchRail() {
    if (watching || typeof MutationObserver !== "function") return;
    const composer = document.getElementById("composer");
    const dock = composer && composer.parentNode;
    if (!dock) return;
    watching = true;
    new MutationObserver(() => { rail(); }).observe(dock, { childList: true });
  }

  function setOpen(open) {
    state.open = open;
    pop.hidden = !open;
    chip.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) ask(true);
  }

  function chart(series) {
    const W = 316, H = 78, TOP = 5, BASE = 56, PLOT = BASE - TOP;
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "cf-chart", role: "img" });
    const points = (series || []).slice(-48);
    svg.setAttribute("aria-label", points.length
      ? `cache hit per call, calls ${points[0].n} to ${points[points.length - 1].n}, fold calls highlighted`
      : "no calls yet");
    if (!points.length) return svg;
    const n = points.length, step = W / n, bw = Math.max(1.4, step - (n > 36 ? 0.7 : 1.4));
    const guide = svgEl("line", { x1: 0, x2: W, y1: BASE - PLOT * 0.9, y2: BASE - PLOT * 0.9, class: "cf-guide" });
    svg.append(guide);
    points.forEach((p, i) => {
      const h = Math.max(1, PLOT * Math.min(100, Math.max(0, Number(p.hit) || 0)) / 100);
      const bar = svgEl("rect", {
        x: (i * step + (step - bw) / 2).toFixed(2), y: (BASE - h).toFixed(2),
        width: bw.toFixed(2), height: h.toFixed(2), rx: Math.min(1.4, bw / 3).toFixed(2),
        class: p.mark === "fold" ? "cf-bar cf-bar-fold" : "cf-bar",
      });
      const tip = svgEl("title");
      tip.textContent = `call ${p.n} · turn ${p.turn} · hit ${p.hit}% · in ${compact(p.input)} (cached ${compact(p.cached)})`
        + (p.mark === "fold" ? " · fold" : "");
      bar.append(tip);
      svg.append(bar);
    });
    const first = svgEl("text", { x: 0, y: H - 4, class: "cf-axis" });
    first.textContent = `call ${points[0].n}`;
    const last = svgEl("text", { x: W, y: H - 4, class: "cf-axis cf-axis-r" });
    last.textContent = `call ${points[n - 1].n}`;
    const g = svgEl("text", { x: W, y: BASE - PLOT * 0.9 - 3, class: "cf-axis cf-axis-r" });
    g.textContent = "90%";
    svg.append(first, last, g);
    return svg;
  }

  function stat(label, value, sub) {
    const box = el("div", "cf-stat");
    box.append(el("i", "", label), el("b", "", value));
    if (sub) box.append(el("small", "", sub));
    return box;
  }

  function draw() {
    if (!rail()) return;
    const d = state.data;
    if (!d || !d.ok) { root.hidden = true; return; }
    root.hidden = false;
    const c = d.context || {};
    const left = c.pct_left;
    chip.classList.toggle("low", left !== null && left !== undefined && left < 25);
    chip.classList.toggle("off", Boolean(d.muted) || !d.enabled);
    chipText.replaceChildren();
    if (d.muted || !d.enabled) {
      chipText.append("Fold ", el("b", "", "muted"));
    } else {
      chipText.append("Fold ", el("b", "", String(d.folds)));
      if (left !== null && left !== undefined) chipText.append(" · ", el("b", "", `${Math.round(left)}%`), " ctx left");
    }
    if (d.health && d.health.ok === false) document.getElementById("cf-chip")?.classList.add("bad");
    else document.getElementById("cf-chip")?.classList.remove("bad");
    const key = JSON.stringify(d);
    if (key === state.drawn && !state.open) return;
    state.drawn = key;
    if (!state.open) return;

    const bits = [];
    const head = el("div", "cf-head");
    head.append(el("b", "", "Context Fold"));
    head.append(el("i", "", d.muted || !d.enabled ? "muted" : `${d.folds} fold${d.folds === 1 ? "" : "s"}`
      + (d.merges ? ` · ${d.merges} merge${d.merges === 1 ? "" : "s"}` : "")
      + (d.gate_blocks ? ` · ${d.gate_blocks} gate block${d.gate_blocks === 1 ? "" : "s"}` : "")));
    bits.push(head);

    const f = d.last_fold;
    if (f) {
      const grid = el("div", "cf-grid");
      grid.append(
        stat("folds", String(d.folds), `budget ${compact(d.budget_tokens)} tok`),
        stat("last fold hit", pct(f.hit), `${f.block} · ${compact(f.tokens)} tok folded`),
        stat("missed by fold", `${compact(f.extra_miss)} tok`, `+${money(f.extra_cost)} · was ${f.baseline_hit}% hit`),
        stat("hit back after", f.recovered === true ? `${f.recovered_turns} turn${f.recovered_turns === 1 ? "" : "s"}`
          : f.recovered === false ? "not yet" : "awaiting call",
          f.recovered === true ? `${f.recovered_calls} call${f.recovered_calls === 1 ? "" : "s"} after the fold` : `fold call hit ${pct(f.hit)}`),
      );
      bits.push(grid);
    } else {
      bits.push(el("div", "cf-empty", d.muted ? "Fold is muted for this session."
        : "No folds yet. Finished turns fold once the raw span passes the budget."));
    }

    const ctx = el("div", "cf-ctx");
    const line = el("div", "cf-ctx-line" + (left !== null && left !== undefined && left < 25 ? " low" : ""));
    line.append(el("i", "", "context window"));
    line.append(el("b", "", c.window ? `${compact(c.used)} / ${compact(c.window)} · ${compact(c.remaining)} left (${pct(left)})`
      : `${compact(c.used)} used`));
    const track = el("div", "cf-bar-track");
    const fill = el("span", "cf-bar-fill");
    fill.style.width = `${c.window ? Math.min(100, 100 * c.used / c.window) : 0}%`;
    track.append(fill);
    ctx.append(line, track);
    bits.push(ctx);

    const cache = d.cache || {};
    if (cache.state) {
      const row = el("div", "cf-state cf-cache " + cache.state);
      row.append(el("i", "", "cache"), el("b", "", cache.state), el("span", "",
        cache.hit === null || cache.hit === undefined ? "no model call recorded yet" : `last call hit ${pct(cache.hit)}`));
      row.title = `${cache.calls || 0} model call(s) recorded in the session journal`;
      bits.push(row);
    }
    const sav = d.savings || {};
    if (sav.folded_tokens) {
      const row = el("div", "cf-state cf-savings");
      const vs = sav.vs_compaction_tokens || 0;
      const word = vs > 0 ? `${compact(vs)} tok under the estimate` : vs < 0 ? `${compact(-vs)} tok over the estimate` : "same as the estimate";
      row.append(el("i", "", "savings"), el("b", "", `${compact(sav.saved_tokens)} tok`),
        el("span", "", `${pct(sav.saved_pct)} of ${compact(sav.folded_tokens)} folded · stack ${compact(sav.stack_tokens)} · ${word}`));
      row.title = `folded text ${sav.folded_tokens} tok -> block stack ${sav.stack_tokens} tok; a harness compaction `
        + `summary is estimated at ~10% of compacted text (${sav.compaction_est_tokens} tok)`;
      bits.push(row);
    }

    bits.push(chart(d.series));

    const hist = Array.isArray(d.history) ? d.history.slice(-8).reverse() : [];
    if (hist.length) {
      const box = el("div", "cf-hist");
      box.append(el("div", "cf-sub", "history"));
      for (const h of hist) {
        const row = el("div", "cf-hist-row" + (h.op === "merge" ? " merge" : ""));
        const when = String(h.at || "").slice(11, 16);
        const what = h.op === "merge" ? `${h.block} = ${(h.ids || []).join(" + ")}` : h.block;
        const tail = h.op === "merge" ? `${compact(h.tokens)} tok`
          : `${compact(h.tokens)} tok · hit ${pct(h.hit)}`
            + (h.recovered === true ? ` · back in ${h.recovered_calls} call${h.recovered_calls === 1 ? "" : "s"}`
              : h.recovered === false ? " · not recovered" : "");
        row.append(el("b", "", what), el("span", "", tail), el("i", "", when));
        row.title = h.archive ? `${h.block} · ${h.archive}` : String(h.block || "");
        box.append(row);
      }
      bits.push(box);
    }

    const alarm = d.alarms && d.alarms.last;
    const bad = d.health && d.health.ok === false;
    if (alarm || bad) {
      const box = el("div", "cf-alarms" + (bad ? " bad" : ""));
      if (bad) box.append(el("div", "", `health: ${(d.health.problems || []).length} problem(s) · run fh-fold verify`));
      if (alarm) {
        const kinds = Object.entries((d.alarms && d.alarms.by_kind) || {}).map(([k, v]) => `${k} ${v}`).join(" · ");
        box.append(el("div", "", `alarms ${d.alarms.total}: ${kinds}`));
        box.append(el("div", "cf-alarm-last", `${String(alarm.at || "").slice(11, 19)} ${alarm.kind}: ${alarm.detail}`));
      }
      bits.push(box);
    }

    const foot = el("div", "cf-foot");
    foot.append(el("span", "", "cache hit per call · amber = the fold call"));
    foot.append(el("span", "", `${d.model_calls} calls`));
    bits.push(foot);
    pop.replaceChildren(...bits);
  }

  async function ask(fresh = false) {
    if (!state.session || state.asking) return;
    if (!fresh && Date.now() - state.at < REFRESH_MS) return;
    state.asking = true;
    try {
      const query = new URLSearchParams({ session: state.session });
      const response = await fetch(`/api/workbench/fold?${query}`,
        { headers: { ...window.freehandAuthHeaders() } });
      if (!response.ok) throw new Error(String(response.status));
      state.data = await response.json();
      state.at = Date.now();
      draw();
    } catch { /* keep what the chip last showed; a panel that cannot read is not worth an error */ }
    finally { state.asking = false; }
  }

  function setSession(sid) {
    const next = sid || "";
    if (next === state.session) return;
    state.session = next;
    state.data = null;
    state.at = 0;
    state.drawn = "";
    if (next) ask(true); else draw();
  }

  chip.addEventListener("click", () => setOpen(!state.open));
  document.addEventListener("pointerdown", (event) => {
    if (state.open && !root.contains(event.target)) setOpen(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.open) { setOpen(false); chip.focus(); }
  });

  window.freehandFoldPanel = { refresh: () => ask(true), toggle: () => setOpen(!state.open), get data() { return state.data; } };
  addEventListener("freehand-session", (event) => setSession(event.detail && event.detail.id ? event.detail.id : ""));
  // A new conversation clears the open session without announcing another one, so the open conversation is read
  // from the page's own view on every state change too: a chip never shows numbers that belong to another one.
  addEventListener("freehand-state", () => {
    let busy = false, sid = "";
    try {
      busy = Boolean(typeof view !== "undefined" && view.state && view.state.busy);
      sid = (typeof view !== "undefined" && view.session) || "";
    } catch (e) { /* no view yet */ }
    if (sid !== state.session) setSession(sid);
    if (!busy) ask(true);
  });
  setInterval(() => { if (!document.hidden && state.session) ask(state.open); }, REFRESH_MS);
  const start = () => {
    mount();
    watchRail();
    try { if (typeof view !== "undefined" && view.session) setSession(view.session); } catch (e) { /* nothing open yet */ }
  };
  if (document.readyState === "loading") addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
