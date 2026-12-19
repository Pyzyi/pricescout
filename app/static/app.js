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
  for (const c of children.flat()) if (c != null && c !== false && c !== "") n.append(c);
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
  if (path === "/alerts") loadWatches(); else stopWatchPolling();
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
  const actions = state.mode === "offers" && (id.name || id.query || id.gtin)
    ? el("div", { class: "actions btn-row" }, bellButton("Preisalarm anlegen", () => openWatchDialog({
      kind: "product", name: title, identity: id, url: id.source_url || "", price: id.price })))
    : null;
  box.replaceChildren(thumb, el("div", {},
    el("span", { class: "label mono", text: state.mode === "offers" ? "Gesuchtes Produkt" : "Alternativen zu" }),
    el("h2", { text: title }), meta,
    ...(id.notes || []).map((n) => el("p", { class: "muted small mono", text: `› ${n}` })), actions));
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
    const bell = $(".bell", li);
    if (o.aggregator && !o.via) bell.remove();
    else bell.addEventListener("click", () => openWatchDialog({
      kind: "url", name: o.name || state.identity?.name || o.shop, url: o.url, price: cost(o),
      identity: state.identity, shop: o.shop || o.domain }));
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
  await Promise.all([refreshStatus(), loadNotify()]);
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
    await saveNotify();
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
  if (!confirm("Wirklich ALLE Daten löschen (Verlauf, Cache, Einstellungen, Schlüssel, Preisalarme, Telegram-Verknüpfung)?")) return;
  await api("/api/data", { method: "DELETE" }); flash("Alle Daten gelöscht"); loadSettings();
});


// ---------------------------------------------------------------- Preisalarme
const INTERVAL_LABEL = (m) => (m < 60 ? `${m} Minuten` : m === 60 ? "1 Stunde" : m < 1440 ? `${m / 60} Stunden` : "24 Stunden");
let notifyInfo = null;
let watchTimer = null;

function bellButton(label, onClick) {
  const b = el("button", { type: "button", class: "btn-ghost" },
    svgUse("icon-bell"), document.createTextNode(` ${label}`));
  b.addEventListener("click", onClick);
  return b;
}
function svgUse(id) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", "14"); svg.setAttribute("height", "14"); svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
}
function ago(ts) {
  if (!ts) return "nie";
  const d = Math.round(Date.now() / 1000 - ts);
  if (d < 60) return "gerade eben";
  if (d < 3600) return `vor ${Math.round(d / 60)} min`;
  if (d < 86400) return `vor ${Math.round(d / 3600)} h`;
  return new Date(ts * 1000).toLocaleDateString("de-DE");
}
function until(ts) {
  const d = Math.round(ts - Date.now() / 1000);
  if (d <= 60) return "gleich";
  if (d < 3600) return `in ${Math.round(d / 60)} min`;
  if (d < 86400) return `in ${Math.round(d / 3600)} h`;
  return new Date(ts * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" });
}

function sparkline(points, target) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "spark"); svg.setAttribute("viewBox", "0 0 150 44");
  svg.setAttribute("role", "img");
  if (points.length < 2) {
    const t = document.createElementNS(ns, "text");
    t.setAttribute("x", "0"); t.setAttribute("y", "26"); t.textContent = points.length ? "erste Messung" : "noch keine Daten";
    svg.append(t); svg.setAttribute("aria-label", "Noch kein Preisverlauf");
    return svg;
  }
  const vals = target ? [...points, target] : points;
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const span = hi - lo || 1;
  const x = (i) => (i / (points.length - 1)) * 148 + 1;
  const y = (v) => 40 - ((v - lo) / span) * 36;
  const d = points.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const area = document.createElementNS(ns, "path");
  area.setAttribute("class", "area"); area.setAttribute("d", `${d} L149 44 L1 44 Z`);
  const line = document.createElementNS(ns, "path");
  line.setAttribute("class", "line"); line.setAttribute("d", d);
  svg.append(area, line);
  if (target && target >= lo && target <= hi) {
    const tl = document.createElementNS(ns, "line");
    tl.setAttribute("class", "target");
    tl.setAttribute("x1", "0"); tl.setAttribute("x2", "150");
    tl.setAttribute("y1", y(target).toFixed(1)); tl.setAttribute("y2", y(target).toFixed(1));
    svg.append(tl);
  }
  svg.setAttribute("aria-label", `Preisverlauf: ${money(points[0])} bis ${money(points[points.length - 1])}`);
  return svg;
}

async function loadWatches() {
  stopWatchPolling();
  const list = $("#watch-list");
  try {
    const [data, n] = await Promise.all([api("/api/watches"), api("/api/notify")]);
    notifyInfo = n;
    const anyChannel = n.channels.some((c) => n[`notify_${c.id}`]);
    $("#alerts-nochannel").hidden = anyChannel;
    list.replaceChildren(...data.watches.map(renderWatch));
    $("#watch-empty").hidden = data.watches.length > 0;
    if (!data.scheduler.enabled) {
      $("#alerts-note").textContent = "Preisalarme sind auf diesem Server deaktiviert (WATCH_ENABLED=false).";
    }
    // Während Prüfungen laufen oder bald anstehen, Ansicht aktuell halten
    const soon = data.watches.some((w) => w.running || (w.enabled && w.next_check - Date.now() / 1000 < 90));
    watchTimer = setTimeout(loadWatches, soon ? 4000 : 30000);
    loadNotifyLog();
  } catch (err) { list.replaceChildren(el("li", { class: "muted", text: err.message })); }
}
function stopWatchPolling() { clearTimeout(watchTimer); watchTimer = null; }

async function loadNotifyLog() {
  try {
    const { items } = await api("/api/notify/log");
    const label = { sent: "gesendet", failed: "fehlgeschlagen", pending: "wartet" };
    $("#notify-log").replaceChildren(...items.slice(0, 15).map((i) => el("li", {},
      el("span", { text: new Date((i.sent_ts || i.created) * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) }),
      el("span", { text: i.channel }),
      el("span", { text: i.title, title: i.error || i.title }),
      el("span", { class: i.status, text: label[i.status] || i.status }))));
    $("#notify-log-box").hidden = items.length === 0;
  } catch { /* optional */ }
}

function renderWatch(w) {
  const st = w.state || {};
  const r = w.rules || {};
  const cur = st.currency || "EUR";
  const hit = r.target_price && st.price != null && st.price <= r.target_price && st.known_avail !== "out_of_stock";
  const failing = (st.fail_count || 0) >= 3;
  const li = el("li", { class: `watch${w.enabled ? "" : " paused"}${hit ? " hit" : ""}${failing ? " failing" : ""}` });
  const rules = el("div", { class: "rules" },
    el("span", { class: "badge via", text: w.kind === "product" ? "alle Shops" : "Shop-Seite" }),
    r.target_price && el("span", { class: `badge ${hit ? "ok" : "heat"}`, text: `Ziel ≤ ${money(r.target_price, cur)}` }),
    r.drop_pct && el("span", { class: "badge", text: `−${r.drop_pct} %` }),
    r.notify_stock && el("span", { class: "badge", text: "wieder lieferbar" }),
    r.notify_low && el("span", { class: "badge", text: "Tiefstpreis" }),
    st.known_avail === "out_of_stock" && el("span", { class: "badge bad", text: "ausverkauft" }),
    st.known_avail === "in_stock" && el("span", { class: "badge ok", text: "lieferbar" }));
  const shopLink = st.offer_url && st.shop
    ? el("a", { href: safeUrl(st.offer_url), target: "_blank", rel: "noopener noreferrer nofollow", text: `bei ${st.shop}` })
    : null;
  const meta = w.running ? "Prüfung läuft …"
    : `Geprüft ${ago(st.last_check)} · ${w.enabled ? `nächste ${until(w.next_check)}` : "pausiert"} · alle ${INTERVAL_LABEL(w.interval_min)}`
      + (st.lowest ? ` · Tiefst ${money(st.lowest, cur)}` : "");
  const info = el("div", {},
    el("h3", { text: w.name, title: w.name }),
    el("div", { class: "now" }, el("strong", { text: st.price != null ? money(st.price, cur) : "–" }), shopLink),
    rules,
    el("div", { class: "meta mono", text: meta }),
    st.last_error && el("div", { class: "err mono", text: `Letzter Fehler: ${st.last_error}` }));

  const act = (label, fn, cls = "btn-ghost") => {
    const b = el("button", { type: "button", class: cls, text: label });
    b.addEventListener("click", async () => {
      b.disabled = true;
      try { await fn(); } catch (err) { alert(err.message); } finally { b.disabled = false; }
    });
    return b;
  };
  const acts = el("div", { class: "acts" },
    act("Jetzt prüfen", async () => { await api(`/api/watches/${w.id}/check`, { method: "POST" }); loadWatches(); }),
    act(w.enabled ? "Pausieren" : "Fortsetzen", async () => {
      await api(`/api/watches/${w.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !w.enabled }) }); loadWatches();
    }),
    act("Bearbeiten", async () => openWatchDialog({ ...w, edit: true })),
    act("Löschen", async () => {
      if (!confirm(`Alarm „${w.name}“ samt Preisverlauf löschen?`)) return;
      await api(`/api/watches/${w.id}`, { method: "DELETE" }); loadWatches();
    }, "btn-ghost danger"));
  li.append(info, sparkline(w.spark || [], r.target_price), acts);
  return li;
}

// Dialog: Alarm anlegen / bearbeiten
const wd = $("#watch-dialog");
const wf = $("#watch-form");
let wdContext = null;

async function ensureNotifyInfo() {
  if (!notifyInfo) notifyInfo = await api("/api/notify");
  return notifyInfo;
}
function fillIntervals(select, value) {
  const intervals = notifyInfo?.intervals || [15, 30, 60, 120, 180, 360, 720, 1440];
  select.replaceChildren(...intervals.map((m) => el("option", { value: m, text: INTERVAL_LABEL(m) })));
  select.value = String(intervals.includes(Number(value)) ? value : 60);
}
function syncKind() {
  const kind = wf.kind.value;
  const editing = !!wdContext?.edit;
  $("#wd-url-field").hidden = kind !== "url";
  wf.url.disabled = editing;
  wf.url.required = kind === "url";
  const id = wdContext?.identity;
  $("#wd-product-info").textContent = kind === "product"
    ? (id && (id.name || id.gtin) ? `Sucht regelmäßig in allen Shops und Preisportalen nach „${id.name || id.gtin}“ und meldet den günstigsten lieferbaren Preis.`
      : "Sucht regelmäßig in allen Shops und Preisportalen nach dem Namen und meldet den günstigsten lieferbaren Preis.")
    : "Prüft nur diese eine Seite – schnell und schonend.";
  const min = kind === "product" ? 60 : 15;
  $("#wd-interval-hint").textContent = `Kürzer als ${INTERVAL_LABEL(min)} ist für diesen Typ nicht möglich (schont Shops und NAS).`;
}

async function openWatchDialog(ctx) {
  try { await ensureNotifyInfo(); } catch { /* Standardwerte */ }
  wdContext = ctx;
  const r = ctx.rules || {};
  wf.name.value = (ctx.name || "").slice(0, 120);
  wf.url.value = ctx.url || "";
  wf.kind.value = ctx.kind || "product";
  $$('input[name="kind"]', wf).forEach((i) => { i.disabled = !!ctx.edit || (i.value === "url" && ctx.kind === "product" && !ctx.url && ctx.identity); });
  if (!ctx.edit && ctx.kind === "product" && !ctx.url && !ctx.identity) $$('input[name="kind"]', wf).forEach((i) => (i.disabled = false));
  const suggested = ctx.price ? Math.floor(ctx.price * 0.9) : "";
  wf.target_price.value = ctx.edit ? (r.target_price ?? "") : suggested;
  wf.drop_pct.value = ctx.edit ? (r.drop_pct ?? "") : "";
  wf.notify_stock.checked = ctx.edit ? r.notify_stock !== false : true;
  wf.notify_low.checked = ctx.edit ? !!r.notify_low : false;
  fillIntervals(wf.interval_min, ctx.edit ? ctx.interval_min : notifyInfo?.watch_default_interval || 60);
  $("#wd-title").textContent = ctx.edit ? "Alarm bearbeiten" : "Preisalarm anlegen";
  $("#wd-error").hidden = true;
  syncKind();
  wd.showModal();
  wf.name.focus();
}
$$('input[name="kind"]', wf).forEach((i) => i.addEventListener("change", syncKind));
$("#wd-cancel").addEventListener("click", () => wd.close());
$("#watch-new").addEventListener("click", () => openWatchDialog({ kind: "url", name: "", url: "" }));

wf.addEventListener("submit", async (e) => {
  e.preventDefault();
  const num = (v) => (v === "" || v == null ? null : Number(String(v).replace(",", ".")));
  const rules = {
    target_price: num(wf.target_price.value),
    drop_pct: num(wf.drop_pct.value),
    notify_stock: wf.notify_stock.checked,
    notify_low: wf.notify_low.checked,
  };
  if (!rules.target_price && !rules.drop_pct && !rules.notify_stock && !rules.notify_low) {
    $("#wd-error").textContent = "Bitte mindestens eine Bedingung wählen (Zielpreis, Preissturz, lieferbar oder Tiefstpreis).";
    $("#wd-error").hidden = false;
    return;
  }
  const interval = Number(wf.interval_min.value);
  $("#wd-submit").disabled = true;
  try {
    if (wdContext.edit) {
      await api(`/api/watches/${wdContext.id}`, { method: "PATCH",
        body: JSON.stringify({ name: wf.name.value.trim(), rules, interval_min: interval }) });
    } else {
      const kind = wf.kind.value;
      const id = wdContext.identity || {};
      const body = { name: wf.name.value.trim(), kind, rules, interval_min: interval };
      if (kind === "url") body.url = wf.url.value.trim();
      else body.identity = { query: id.query || wf.name.value.trim(), name: id.name || "", brand: id.brand || "",
        gtin: id.gtin || "", mpn: id.mpn || "", category: id.category || "", image: id.image || "" };
      await api("/api/watches", { method: "POST", body: JSON.stringify(body) });
    }
    wd.close();
    if (location.hash === "#/alerts") loadWatches(); else location.hash = "#/alerts";
  } catch (err) {
    $("#wd-error").textContent = err.message;
    $("#wd-error").hidden = false;
  } finally { $("#wd-submit").disabled = false; }
});

// Benachrichtigungs-Einstellungen
const NOTIFY_BOOL = ["notify_telegram", "notify_ntfy", "notify_gotify", "notify_discord", "telegram_commands",
  "notify_errors", "quiet_enabled"];
let tgPoll = null;

function notifyMsg(msg) { const n = $("#notify-msg"); n.textContent = msg; setTimeout(() => { if (n.textContent === msg) n.textContent = ""; }, 6000); }

function renderNotify(n) {
  notifyInfo = n;
  for (const k of NOTIFY_BOOL) form[k].checked = !!n[k];
  form.ntfy_url.value = n.ntfy_url || "";
  form.gotify_url.value = n.gotify_url || "";
  form.quiet_start.value = n.quiet_start || "22:00";
  form.quiet_end.value = n.quiet_end || "07:00";
  fillIntervals(form.watch_default_interval, n.watch_default_interval);
  for (const s of $$("[data-secret-state]")) {
    s.textContent = n[`${s.dataset.secretState}_set`] ? "● gespeichert" : "○ nicht gesetzt";
  }
  const tg = n.telegram_status || {};
  let txt = !n.telegram_bot_token_set ? "Kein Bot-Token gespeichert"
    : n.telegram_linked ? `✓ verknüpft mit @${n.telegram_bot_username}`
    : n.telegram_link_pending ? "Warte auf /start im Telegram-Chat …" : `Bot @${n.telegram_bot_username} – noch nicht verknüpft`;
  if (tg.status === "error" && tg.error && n.telegram_bot_token_set) txt += ` · ${tg.error}`;
  $("#tg-state").textContent = txt;
  $("#tg-link").hidden = !n.telegram_bot_token_set;
  $("#tg-link").textContent = n.telegram_linked ? "Neu verknüpfen" : "Chat verknüpfen";
  $("#tg-unlink").hidden = !n.telegram_linked;
  if (n.telegram_linked || !n.telegram_link_pending) $("#tg-link-box").hidden = true;
}
async function loadNotify() {
  try { renderNotify(await api("/api/notify")); } catch (err) { notifyMsg(err.message); }
}
function notifyBody() {
  const body = {};
  for (const k of NOTIFY_BOOL) body[k] = form[k].checked;
  body.ntfy_url = form.ntfy_url.value.trim();
  body.gotify_url = form.gotify_url.value.trim();
  body.quiet_start = form.quiet_start.value || "22:00";
  body.quiet_end = form.quiet_end.value || "07:00";
  body.watch_default_interval = Number(form.watch_default_interval.value) || 60;
  return body;
}
async function saveNotify() {
  renderNotify(await api("/api/notify", { method: "PUT", body: JSON.stringify(notifyBody()) }));
}
for (const box of $$("[data-secret]")) {
  const name = box.dataset.secret;
  const input = $("input", box);
  $('[data-act="save"]', box).addEventListener("click", async () => {
    const value = input.value.trim();
    if (!value) return;
    try {
      renderNotify(await api("/api/notify/secret", { method: "PUT", body: JSON.stringify({ name, value }) }));
      input.value = ""; notifyMsg("Gespeichert ✓");
    } catch (err) { notifyMsg(err.message); }
  });
  $('[data-act="delete"]', box).addEventListener("click", async () => {
    try {
      renderNotify(await api("/api/notify/secret", { method: "PUT", body: JSON.stringify({ name, value: "" }) }));
      notifyMsg("Entfernt");
    } catch (err) { notifyMsg(err.message); }
  });
}
for (const b of $$("[data-test]")) {
  b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      await saveNotify();
      await api("/api/notify/test", { method: "POST", body: JSON.stringify({ channel: b.dataset.test }) });
      notifyMsg("Testnachricht gesendet ✓");
    } catch (err) { notifyMsg(err.message); } finally { b.disabled = false; }
  });
}
$("#tg-link").addEventListener("click", async () => {
  try {
    const r = await api("/api/notify/telegram/link", { method: "POST" });
    const a = $("#tg-link-url");
    a.href = safeUrl(r.url);
    $("#tg-link-box").hidden = false;
    window.open(safeUrl(r.url), "_blank", "noopener,noreferrer");
    clearInterval(tgPoll);
    const started = Date.now();
    tgPoll = setInterval(async () => {
      const n = await api("/api/notify").catch(() => null);
      if (!n) return;
      renderNotify(n);
      $("#tg-wait").textContent = n.telegram_linked ? "" : `noch ${Math.max(0, Math.round((r.expires * 1000 - Date.now()) / 60000))} min`;
      if (n.telegram_linked || !n.telegram_link_pending || Date.now() - started > 11 * 60_000) {
        clearInterval(tgPoll);
        if (n.telegram_linked) notifyMsg("Telegram verknüpft ✓");
      }
    }, 3000);
  } catch (err) { notifyMsg(err.message); }
});
$("#tg-unlink").addEventListener("click", async () => {
  if (!confirm("Telegram-Verknüpfung lösen?")) return;
  renderNotify(await api("/api/notify/telegram/link", { method: "DELETE" }));
});

// ---------------------------------------------------------------- Start
setMode("offers");
route();
refreshStatus();
setInterval(refreshStatus, 60_000);
$("#q").focus();
