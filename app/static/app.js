// PriceScout Frontend – Vanilla JS, kein Build-Schritt, keine Abhängigkeiten.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const state = {
  mode: "offers",
  image: null,
  items: [],
  identity: null,
  summary: null,
  controller: null,
  renderQueued: false,
};

// ---------------------------------------------------------------- Helfer
const fmtCache = new Map();
function money(v, cur = "EUR") {
  if (v == null || Number.isNaN(v)) return "–";
  const key = cur || "EUR";
  if (!fmtCache.has(key)) {
    try { fmtCache.set(key, new Intl.NumberFormat("de-DE", { style: "currency", currency: key })); }
    catch { fmtCache.set(key, new Intl.NumberFormat("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })); }
  }
  return fmtCache.get(key).format(v);
}
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "#");
const imgUrl = (u) => (/^https?:\/\//i.test(u || "") ? `/api/img?u=${encodeURIComponent(u)}` : "");
function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else n.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null) n.append(c);
  return n;
}
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try { msg = (await r.json()).detail || msg; } catch { /* ignore */ }
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return r.json();
}

// ---------------------------------------------------------------- Router
function route() {
  const path = location.hash.replace(/^#/, "") || "/";
  $$(".view").forEach((v) => (v.hidden = v.dataset.view !== path));
  $$(".nav-links a[data-route]").forEach((a) => a.classList.toggle("active", a.dataset.route === path));
  if (path === "/settings") loadSettings();
  if (path === "/history") loadHistory();
  if (!$$(".view").some((v) => !v.hidden)) $('[data-view="/"]').hidden = false;
}
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------- Status
let statusInfo = {};
async function refreshStatus() {
  try {
    statusInfo = await api("/api/status");
    for (const d of $$("#status .dot")) {
      const on = !!statusInfo[d.dataset.svc];
      d.classList.toggle("on", on);
      d.classList.toggle("off", !on);
      d.title = `${d.dataset.svc}: ${on ? "verbunden" : "nicht erreichbar"}`;
    }
  } catch { /* offline */ }
}

// ---------------------------------------------------------------- Suche UI
function setMode(mode) {
  state.mode = mode;
  $$(".seg-btn").forEach((b) => {
    const a = b.dataset.mode === mode;
    b.classList.toggle("active", a);
    b.setAttribute("aria-selected", a);
  });
  $("#alt-options").hidden = mode !== "alternatives";
}
$$(".seg-btn").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));

function setImage(file) {
  if (!file || !file.type.startsWith("image/")) return;
  const max = (statusInfo.max_upload_mb || 8) * 1024 * 1024;
  if (file.size > max) { showError(`Bild ist größer als ${statusInfo.max_upload_mb || 8} MB.`); return; }
  state.image = file;
  const url = URL.createObjectURL(file);
  $("#image-preview").src = url;
  $("#image-name").textContent = file.name || "Bild";
  $("#image-chip").hidden = false;
}
function clearImage() {
  state.image = null;
  $("#image-chip").hidden = true;
  $("#file").value = "";
}
$("#pick-image").addEventListener("click", () => $("#file").click());
$("#file").addEventListener("change", (e) => setImage(e.target.files[0]));
$("#image-clear").addEventListener("click", clearImage);
const dz = $("#dropzone");
["dragenter", "dragover"].forEach((t) => dz.addEventListener(t, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
["dragleave", "drop"].forEach((t) => dz.addEventListener(t, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
dz.addEventListener("drop", (e) => setImage(e.dataTransfer.files[0]));
document.addEventListener("paste", (e) => {
  const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith("image/"));
  if (item) { e.preventDefault(); setImage(item.getAsFile()); }
});

function showError(msg) {
  const box = $("#error");
  box.textContent = msg;
  box.hidden = !msg;
  if (msg) $("#results").hidden = false;
}
function setProgress(text, pct) {
  $("#progress-text").textContent = text;
  const p = $("#progress");
  if (pct == null) p.classList.add("indeterminate");
  else { p.classList.remove("indeterminate"); $("#bar-fill").style.width = `${Math.max(3, pct)}%`; }
}

function resetResults() {
  state.items = []; state.identity = null; state.summary = null;
  $("#results").hidden = false;
  $("#progress").classList.remove("done");
  showError("");
  $("#identity").hidden = true;
  $("#stats").hidden = true;
  $("#toolbar").hidden = true;
  $("#offer-list").replaceChildren();
  $("#alt-grid").replaceChildren();
  $("#empty").hidden = true;
  $("#results-title").textContent = state.mode === "offers" ? "Angebote" : "Alternativen";
  $("#sort").value = state.mode === "offers" ? "price-asc" : "match";
  document.body.classList.add("searching");
}

async function runSearch(e) {
  e?.preventDefault();
  const query = $("#q").value.trim();
  if (!query && !state.image) { $("#q").focus(); return; }
  state.controller?.abort();
  state.controller = new AbortController();
  resetResults();
  setProgress("Analysiere Eingabe …", null);
  $("#submit").disabled = true;

  const fd = new FormData();
  fd.append("mode", state.mode);
  fd.append("query", query);
  fd.append("price_mode", $('input[name="price_mode"]:checked').value);
  fd.append("other_brands", $('input[name="other_brands"]').checked);
  if (state.image) fd.append("image", state.image, state.image.name || "bild.jpg");

  try {
    const r = await fetch("/api/search", { method: "POST", body: fd, signal: state.controller.signal });
    if (!r.ok) {
      let msg = `HTTP ${r.status}`;
      try { msg = (await r.json()).detail || msg; } catch { /* ignore */ }
      throw new Error(msg);
    }
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += value;
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (line) handleEvent(JSON.parse(line.slice(6)));
      }
    }
  } catch (err) {
    if (err.name !== "AbortError") showError(err.message || String(err));
  } finally {
    $("#submit").disabled = false;
    finish();
  }
}
$("#search-form").addEventListener("submit", runSearch);

function handleEvent(ev) {
  switch (ev.type) {
    case "progress": setProgress(ev.message, ev.stage === "scrape" ? 5 : null); break;
    case "tick": setProgress(`Prüfe Shops … ${ev.done}/${ev.total}`, (ev.done / Math.max(1, ev.total)) * 100); break;
    case "identity": renderIdentity(ev.identity); break;
    case "offer": state.items.push(ev.offer); queueRender(); break;
    case "alternative": state.items.push(ev.item); queueRender(); break;
    case "summary": state.summary = ev.summary; renderStats(); break;
    case "error": showError(ev.message); break;
    case "done": break;
  }
}

function finish() {
  const p = $("#progress");
  p.classList.remove("indeterminate");
  p.classList.add("done");
  $("#bar-fill").style.width = "100%";
  const n = visibleItems().length;
  const ms = state.summary?.duration_ms;
  $("#progress-text").textContent = `Fertig · ${n} Ergebnis${n === 1 ? "" : "se"}${ms ? ` · ${(ms / 1000).toFixed(1)} s` : ""}`;
  $("#empty").hidden = n > 0 || !$("#error").hidden;
  render();
}

// ---------------------------------------------------------------- Rendering
function renderIdentity(id) {
  state.identity = id;
  const methods = { url: "Link", text: "Suchbegriff", barcode: "Barcode", ocr: "Texterkennung", llm: "KI (OpenRouter)" };
  const thumb = imgUrl(id.image)
    ? el("img", { class: "thumb", src: imgUrl(id.image), alt: "", loading: "lazy" })
    : el("div", { class: "thumb ph", text: "◎" });
  thumb.addEventListener?.("error", () => thumb.replaceWith(el("div", { class: "thumb ph", text: "◎" })));
  const meta = el("div", { class: "meta mono" },
    id.brand && el("span", { text: `Marke: ${id.brand}` }),
    id.gtin && el("span", { text: `EAN: ${id.gtin}` }),
    id.mpn && el("span", { text: `MPN: ${id.mpn}` }),
    id.category && el("span", { text: `Kategorie: ${id.category}` }),
    id.price != null && el("span", { text: `Preis Quelle: ${money(id.price, id.currency)}` }),
    el("span", { text: `Erkannt via: ${methods[id.method] || id.method}` }),
  );
  const title = id.name || id.query || id.gtin;
  const box = $("#identity");
  box.replaceChildren(thumb, el("div", {},
    el("span", { class: "label mono", text: state.mode === "offers" ? "Gesuchtes Produkt" : "Alternativen zu" }),
    el("h2", { text: title }), meta,
    ...(id.notes || []).map((n) => el("p", { class: "muted small mono", text: `› ${n}` }))));
  box.hidden = false;
}

function renderStats() {
  const s = state.summary;
  if (!s || !s.count) { $("#stats").hidden = true; return; }
  const cur = s.currency;
  const stat = (k, v, sub, cls = "", href) => el("div", { class: `stat ${cls}` },
    el("div", { class: "k mono", text: k }), el("div", { class: "v mono", text: v }),
    sub ? (href ? el("a", { class: "s", href: safeUrl(href), target: "_blank", rel: "noopener noreferrer nofollow", text: sub })
                : el("span", { class: "s", text: sub })) : null);
  const cells = [
    stat("Günstigster", money(s.min, cur), s.cheapest?.shop, "good", s.cheapest?.url),
    stat("Teuerster", money(s.max, cur), s.priciest?.shop, "bad", s.priciest?.url),
    stat("Median", money(s.median, cur), `Ø ${money(s.avg, cur)}`),
    s.saving != null && s.saving > 0
      ? stat("Ersparnis", money(s.saving, cur), "ggü. deinem Link", "good")
      : stat("Spanne", money(s.spread, cur), `${s.spread_pct} % · ${s.count} Shops`),
  ];
  $("#stats").replaceChildren(...cells);
  $("#stats").title = "Preise inkl. Versand, sofern der Shop die Versandkosten angibt";
  $("#stats").hidden = false;
}

function queueRender() {
  if (state.renderQueued) return;
  state.renderQueued = true;
  requestAnimationFrame(() => { state.renderQueued = false; render(); });
}

function visibleItems() {
  const showUncertain = $("#show-uncertain").checked;
  const items = state.items.filter((o) => showUncertain || !o.uncertain);
  const sort = $("#sort").value;
  const price = (o) => o.total ?? o.price ?? Infinity;
  items.sort((a, b) =>
    sort === "price-asc" ? price(a) - price(b)
    : sort === "price-desc" ? price(b) - price(a)
    : (b.relevance ?? b.match ?? 0) - (a.relevance ?? a.match ?? 0));
  return items;
}

const AVAIL = { in_stock: ["Lieferbar", "ok"], out_of_stock: ["Ausverkauft", "bad"], preorder: ["Vorbestellung", "warn"] };

function render() {
  const items = visibleItems();
  $("#toolbar").hidden = state.items.length === 0;
  $("#results-title").replaceChildren(
    document.createTextNode(state.mode === "offers" ? "Angebote " : "Alternativen "),
    el("span", { class: "count", text: `(${items.length})` }));
  if (state.mode === "offers") renderOffers(items); else renderAlternatives(items);
}

function renderOffers(items) {
  const shops = items.filter((o) => !o.aggregator && !o.uncertain && o.availability !== "out_of_stock");
  // gleiche Basis wie Sortierung und Statistik: Preis inkl. bekannter Versandkosten
  const cost = (o) => o.total ?? o.price;
  const minP = Math.min(...shops.map(cost));
  const maxP = Math.max(...shops.map(cost));
  const tpl = $("#tpl-offer");
  const frag = document.createDocumentFragment();
  for (const o of items) {
    const li = tpl.content.firstElementChild.cloneNode(true);
    const inShops = shops.includes(o);
    const isMin = inShops && cost(o) === minP && shops.length > 1;
    const isMax = inShops && cost(o) === maxP && shops.length > 1 && maxP !== minP;
    li.classList.toggle("cheapest", isMin);
    li.classList.toggle("priciest", isMax);
    li.classList.toggle("uncertain", !!o.uncertain);
    $(".avatar", li).textContent = (o.shop || o.domain || "?").replace(/^www\./, "").slice(0, 2);
    const a = $(".shop-name", li);
    a.href = safeUrl(o.url);
    a.textContent = o.shop || o.domain;
    $(".pname", li).textContent = o.name;
    $(".pname", li).title = o.name;
    const badges = $(".badges", li);
    if (isMin) badges.append(el("span", { class: "badge ok", text: "GÜNSTIGSTER" }));
    if (isMax) badges.append(el("span", { class: "badge bad", text: "TEUERSTER" }));
    if (o.is_source) badges.append(el("span", { class: "badge heat", text: "DEIN LINK" }));
    if (o.via) badges.append(el("span", { class: "badge via", text: `via ${o.via}`, title: "Händlerdaten aus dem Preisportal" }));
    else if (o.aggregator) badges.append(el("span", { class: "badge", text: "Preisvergleich" }));
    if (o.uncertain) badges.append(el("span", { class: "badge warn", text: "unsicher" }));
    const av = AVAIL[o.availability];
    if (av) badges.append(el("span", { class: `badge ${av[1]}`, text: av[0] }));
    if (o.price_low != null && o.price_high != null) {
      badges.append(el("span", { class: "badge", text: `${money(o.price_low, o.currency)} – ${money(o.price_high, o.currency)}` }));
    }
    $(".price strong", li).textContent = money(o.price, o.currency);
    $(".price .ship", li).textContent = o.shipping === 0 ? "versandkostenfrei"
      : o.shipping ? `+ ${money(o.shipping, o.currency)} Versand` : o.aggregator ? "ab-Preis" : "";
    frag.append(li);
  }
  $("#offer-list").replaceChildren(frag);
}

function renderAlternatives(items) {
  const frag = document.createDocumentFragment();
  for (const o of items) {
    const src = imgUrl(o.image);
    const img = src ? el("img", { src, alt: "", loading: "lazy", decoding: "async" }) : null;
    const box = el("div", { class: src ? "img" : "img ph", text: src ? null : "◎" }, img);
    img?.addEventListener("error", () => { box.className = "img ph"; box.textContent = "◎"; });
    const diff = o.price_diff != null
      ? el("span", { class: `diff ${o.price_diff < 0 ? "down" : "up"}`,
          text: `${o.price_diff < 0 ? "−" : "+"}${money(Math.abs(o.price_diff), o.currency)}` })
      : null;
    frag.append(el("a", { class: "alt", href: safeUrl(o.url), target: "_blank", rel: "noopener noreferrer nofollow" },
      box,
      el("div", { class: "body" },
        el("h3", { text: o.name, title: o.name }),
        el("span", { class: "shopn mono", text: o.via
          ? `${o.via}${o.offer_count ? ` · ${o.offer_count} Angebote` : ""} · ab` : (o.shop || o.domain) }),
        el("div", { class: "row" }, el("span", { class: "p", text: money(o.price, o.currency) }), diff))));
  }
  $("#alt-grid").replaceChildren(frag);
}

$("#sort").addEventListener("change", render);
$("#show-uncertain").addEventListener("change", render);

$("#export").addEventListener("click", () => {
  const rows = [["Shop", "Produkt", "Preis", "Währung", "Versand", "Verfügbarkeit", "Übereinstimmung", "URL"]];
  for (const o of visibleItems()) {
    rows.push([o.shop, o.name, o.price, o.currency, o.shipping ?? "", o.availability, o.relevance ?? o.match, o.url]);
  }
  // Zellen, die mit = + - @ beginnen, würden Tabellenprogramme als Formel ausführen
  const cell = (c) => {
    let v = String(c ?? "");
    if (/^[=+\-@\t\r]/.test(v) && typeof c !== "number") v = "'" + v;
    return `"${v.replace(/"/g, '""')}"`;
  };
  const csv = rows.map((r) => r.map(cell).join(";")).join("\n");
  const blob = new Blob(["﻿" + csv], { type: "text/csv;charset=utf-8" });
  const a = el("a", { href: URL.createObjectURL(blob), download: `pricescout-${Date.now()}.csv` });
  document.body.append(a); a.click(); a.remove();
});

// ---------------------------------------------------------------- Verlauf
async function loadHistory() {
  const list = $("#history-list");
  try {
    const [items, s] = await Promise.all([api("/api/history"), api("/api/settings")]);
    $("#history-note").textContent = s.history_enabled
      ? `Einträge werden nach ${s.history_retention_days} Tagen automatisch gelöscht.`
      : "Der Verlauf ist deaktiviert (Einstellungen → Verlauf & Datenschutz).";
    list.replaceChildren(...items.map((h) => {
      const btn = el("button", { class: "link", type: "button", text: h.label });
      btn.addEventListener("click", () => {
        setMode(h.mode); $("#q").value = h.label; clearImage(); location.hash = "#/"; runSearch();
      });
      const del = el("button", { class: "x", type: "button", "aria-label": "Eintrag löschen", text: "×" });
      del.addEventListener("click", async () => { await api(`/api/history/${h.id}`, { method: "DELETE" }); loadHistory(); });
      const s2 = h.summary || {};
      return el("li", {},
        el("span", { class: "badge", text: h.mode === "offers" ? "Preis" : "Alternative" }),
        btn,
        el("span", { class: "mono muted small", text: s2.count ? `${money(s2.min, s2.currency)} – ${money(s2.max, s2.currency)}` : "–" }),
        el("span", { class: "mono muted small", text: new Date(h.ts * 1000).toLocaleDateString("de-DE") }),
        del);
    }));
    if (!items.length) list.replaceChildren(el("li", { class: "muted" }, "Noch keine Einträge."));
  } catch (err) { list.replaceChildren(el("li", { class: "muted", text: err.message })); }
}
$("#history-clear").addEventListener("click", async () => {
  if (!confirm("Gesamten Verlauf löschen?")) return;
  await api("/api/history", { method: "DELETE" }); loadHistory();
});

// ---------------------------------------------------------------- Einstellungen
const form = $("#settings-form");
async function loadSettings() {
  const s = await api("/api/settings");
  form.max_results.value = s.max_results ?? s.defaults.max_results;
  form.use_browser.checked = s.use_browser !== false;
  form.exclude_domains.value = s.exclude_domains || "";
  form.portal_geizhals.checked = s.portal_geizhals !== false;
  form.portal_idealo.checked = s.portal_idealo !== false;
  form.history_enabled.checked = !!s.history_enabled;
  form.history_retention_days.value = s.history_retention_days;
  form.llm_enabled.checked = !!s.llm_enabled;
  form.openrouter_model.value = s.openrouter_model || "";
  $("#key-state").textContent = s.openrouter_api_key_set ? "● gespeichert" : "○ nicht gesetzt";
  await refreshStatus();
  const yes = (b) => (b ? "✓ verfügbar" : "✗ nicht verfügbar");
  const info = [
    ["Version", statusInfo.version], ["Browser-Dienst", statusInfo.browser ? `✓ verfügbar (${statusInfo.browser_backend === "firecrawl" ? "Firecrawl" : "Playwright"})` : "✗ nicht verfügbar"], ["SearXNG", yes(statusInfo.searxng)],
    ["Barcode-Erkennung", yes(statusInfo.barcode)], ["Texterkennung (OCR)", yes(statusInfo.ocr)],
    ["KI-Fallback", statusInfo.llm ? "✓ aktiv" : "– aus"], ["Suchanbieter", statusInfo.search_provider],
  ];
  $("#sysinfo").replaceChildren(...info.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: String(v ?? "–") })]));
  $("#version").textContent = `v${statusInfo.version || ""}`;
}
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {
    max_results: Number(form.max_results.value) || null,
    use_browser: form.use_browser.checked,
    exclude_domains: form.exclude_domains.value,
    portal_geizhals: form.portal_geizhals.checked,
    portal_idealo: form.portal_idealo.checked,
    history_enabled: form.history_enabled.checked,
    history_retention_days: Number(form.history_retention_days.value) || 30,
    llm_enabled: form.llm_enabled.checked,
    openrouter_model: form.openrouter_model.value.trim() || null,
  };
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
    flash("Gespeichert ✓");
  } catch (err) { flash(err.message); }
});
function flash(msg) { const n = $("#settings-saved"); n.textContent = msg; setTimeout(() => (n.textContent = ""), 3000); }
$("#key-save").addEventListener("click", async () => {
  const key = $("#api-key").value.trim();
  if (!key) return;
  await api("/api/settings/secret", { method: "PUT", body: JSON.stringify({ openrouter_api_key: key }) });
  $("#api-key").value = ""; flash("API-Key gespeichert ✓"); loadSettings();
});
$("#key-delete").addEventListener("click", async () => {
  await api("/api/settings/secret", { method: "PUT", body: JSON.stringify({ openrouter_api_key: "" }) });
  flash("API-Key entfernt"); loadSettings();
});
$("#cache-clear").addEventListener("click", async () => {
  const r = await api("/api/cache", { method: "DELETE" }); flash(`${r.deleted} Cache-Einträge gelöscht`);
});
$("#wipe").addEventListener("click", async () => {
  if (!confirm("Wirklich ALLE Daten löschen (Verlauf, Cache, Einstellungen, API-Key)?")) return;
  await api("/api/data", { method: "DELETE" }); flash("Alle Daten gelöscht"); loadSettings();
});

// ---------------------------------------------------------------- Start
setMode("offers");
route();
refreshStatus();
setInterval(refreshStatus, 60_000);
$("#q").focus();
