"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ICONS = {
  phone: '<rect x="6" y="2.5" width="8" height="15" rx="1.8"/><path d="M9 15h2"/>',
  tablet: '<rect x="3.5" y="2.5" width="13" height="15" rx="1.8"/><path d="M9 15h2"/>',
  computer: '<rect x="3" y="4" width="14" height="9.5" rx="1.2"/><path d="M1.5 16.5h17"/>',
  tv: '<rect x="2" y="3.5" width="16" height="10.5" rx="1.2"/><path d="M7 17h6M10 14v3"/>',
  router: '<rect x="2.5" y="11" width="15" height="5" rx="1.2"/><path d="M6 13.5h.01M9 13.5h.01M14 11V7.5"/><path d="M11.5 5.5a3.5 3.5 0 0 1 5 0"/>',
  speaker: '<rect x="5" y="2.5" width="10" height="15" rx="2"/><circle cx="10" cy="11.5" r="2.6"/><path d="M10 6h.01"/>',
  printer: '<path d="M5.5 7V3h9v4"/><rect x="2.5" y="7" width="15" height="7" rx="1.2"/><path d="M5.5 12h9v5h-9z"/>',
  console: '<path d="M6 6.5h8a4 4 0 0 1 4 4V12a2.5 2.5 0 0 1-4.5 1.5L12.5 12h-5l-1 1.5A2.5 2.5 0 0 1 2 12v-1.5a4 4 0 0 1 4-4Z"/><path d="M6 9v2.5M4.8 10.2h2.4M13.5 10h.01M15 11.2h.01"/>',
  camera: '<circle cx="10" cy="9" r="6"/><circle cx="10" cy="9" r="2.2"/><path d="M7 17.5h6"/>',
  server: '<rect x="3" y="3" width="14" height="6" rx="1.2"/><rect x="3" y="11" width="14" height="6" rx="1.2"/><path d="M6 6h.01M6 14h.01"/>',
  iot: '<rect x="5" y="5" width="10" height="10" rx="1.5"/><path d="M8 2.5V5M12 2.5V5M8 15v2.5M12 15v2.5M2.5 8H5M2.5 12H5M15 8h2.5M15 12h2.5"/>',
  unknown: '<circle cx="10" cy="10" r="7.5"/><path d="M8 8a2 2 0 1 1 2.8 1.8c-.5.3-.8.7-.8 1.2v.5M10 14h.01"/>',
};
const KIND_NAMES = {
  phone: "טלפון", tablet: "טאבלט", computer: "מחשב", tv: "טלוויזיה / סטרימר", router: "נתב",
  speaker: "רמקול חכם", printer: "מדפסת", console: "קונסולת משחק", camera: "מצלמה",
  server: "שרת / מחשב קטן", iot: "מכשיר חכם", unknown: "לא ידוע",
};
const icon = (kind) => `<svg viewBox="0 0 20 20" aria-hidden="true">${ICONS[kind] || ICONS.unknown}</svg>`;

let state = null;
let filter = "all";
let query = "";
let openMac = null;
let knownMacs = null;
let scanRequestedAt = 0;

/* ------------------------------------------------------------- time */
const pad = (n) => String(n).padStart(2, "0");
const hhmm = (ts) => { const d = new Date(ts * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
function dayLabel(ts) {
  const d = new Date(ts * 1000), today = new Date();
  const diff = Math.round((new Date(today.toDateString()) - new Date(d.toDateString())) / 86400000);
  if (diff === 0) return "היום";
  if (diff === 1) return "אתמול";
  return d.toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "long" });
}
function ago(ts, now = Date.now() / 1000) {
  const s = Math.max(0, now - ts);
  if (s < 45) return "עכשיו";
  if (s < 3600) return `לפני ${Math.round(s / 60)} דק׳`;
  if (s < 86400) { const h = Math.round(s / 3600); return h === 1 ? "לפני שעה" : h === 2 ? "לפני שעתיים" : `לפני ${h} שעות`; }
  const d = Math.round(s / 86400);
  if (d === 1) return `אתמול, ${hhmm(ts)}`;
  if (d < 30) return `לפני ${d} ימים`;
  return new Date(ts * 1000).toLocaleDateString("he-IL");
}
function fullDate(ts) {
  return new Date(ts * 1000).toLocaleString("he-IL", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

/* ------------------------------------------------------------- data */
async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}
async function refresh() {
  try {
    state = await api("/api/state");
    detectNewDevices();
    render();
  } catch {
    $("#scan-status").classList.add("error");
    $("#scan-text").textContent = "אין חיבור לשרת";
  }
}

const isNew = (d) => state.now - d.first_seen < 86400;
// The best title we have for a device, and whether it is only a guess.
function title(d) {
  if (d.label || d.hostname) return { text: d.label || d.hostname, guess: false };
  if (d.model) return { text: d.model, guess: false };
  if (d.vendor) return { text: d.vendor, guess: false };
  if (d.kind && d.kind !== "unknown") return { text: KIND_NAMES[d.kind], guess: true };
  return { text: "מכשיר לא מזוהה", guess: true };
}
function subline(d) {
  const shown = title(d).text, parts = [];
  if (d.label && d.hostname) parts.push(d.hostname);
  if (d.model && d.model !== shown) parts.push(d.model);
  if (d.vendor && d.vendor !== shown && !(d.model || "").toLowerCase().includes(d.vendor.split(" ")[0].toLowerCase())) parts.push(d.vendor);
  if (d.kind && d.kind !== "unknown" && KIND_NAMES[d.kind] !== shown) parts.push(KIND_NAMES[d.kind]);
  if (d.randomized && !d.vendor) parts.push(d.label || d.hostname ? "כתובת MAC פרטית" : "כתובת MAC פרטית · כנראה טלפון או מחשב נייד");
  return parts.join(" · ") || "אין פרטים נוספים";
}
function nameHtml(d) {
  const t = title(d);
  return t.guess ? `<span class="unnamed">${esc(t.text)}</span>` : esc(t.text);
}

/* ----------------------------------------------------------- render */
function render() {
  const { stats, network, scan, devices, mode } = state;

  $("#demo-note").hidden = mode !== "demo";
  $("#net-meta").innerHTML = [
    `<span class="mono">${esc(network.subnet || "")}</span>`,
    network.iface ? esc(network.iface) : null,
    network.gateway ? `נתב <span class="mono">${esc(network.gateway)}</span>` : null,
  ].filter(Boolean).join(" · ");

  // scan status
  const scanning = scan.scanning || (scanRequestedAt && (!scan.at || scan.at < scanRequestedAt));
  $("#scan-status").classList.toggle("scanning", !!scanning);
  $("#scan-status").classList.toggle("error", !!scan.error);
  $("#scan-text").textContent = scan.error ? "שגיאה בסריקה" : scanning ? "סורק…" : scan.at ? `נסרק ${ago(scan.at, state.now)}` : "ממתין לסריקה ראשונה";
  $("#scan-status").title = scan.error || "";
  $("#scan-btn").disabled = !!scanning;
  if (!scanning) scanRequestedAt = 0;
  $("#foot-scan").textContent = scan.at ? `סריקה כל ${scan.interval} שניות · האחרונה ארכה ${scan.duration} ש׳ ומצאה ${scan.found} מכשירים` : "";

  // stats
  $("#s-online").textContent = stats.online;
  $("#s-online-note").textContent = `מתוך ${stats.total} מוכרים`;
  $("#s-total").textContent = stats.total;
  $("#s-new").textContent = stats.new_24h;
  $("#s-new-note").textContent = stats.new_24h ? "הופיעו לראשונה היום" : "לא הופיעו מכשירים חדשים";
  $("#s-review").textContent = stats.unreviewed;
  $("#s-review").parentElement.classList.toggle("attention", stats.unreviewed > 0);
  document.title = (stats.unreviewed ? `(${stats.unreviewed}) ` : "") + "שומר · ניטור רשת";

  if (!speedPolling) renderSpeed(null, state.speedtests || []);
  renderReview(devices.filter((d) => !d.trusted));
  renderTable(devices);
  renderFeed($("#feed"), state.events, true);
  if (openMac) fillDrawer(false);
}

function renderReview(list) {
  $("#review").hidden = !list.length;
  if (!list.length) return;
  list = [...list].sort((a, b) => b.first_seen - a.first_seen);
  $("#review-title").textContent = list.length === 1 ? "מכשיר אחד ממתין לבדיקה" : `${list.length} מכשירים ממתינים לבדיקה`;
  $("#trust-all").hidden = list.length < 2;
  $("#review-list").innerHTML = list.map((d) => `
    <li class="review-item">
      <div class="dev">
        <span class="kind-icon">${icon(d.kind)}<i class="dot ${d.online ? "on" : ""}"></i></span>
        <div style="min-width:0">
          <div class="dev-name">${nameHtml(d)}${d.mac === state.network.self_mac ? ' <span class="tag tag-self">המחשב הזה</span>' : ""}</div>
          <div class="dev-sub">${esc(subline(d))}</div>
        </div>
      </div>
      <span class="mono hide-sm">${esc(d.ip)}</span>
      <span class="mono muted hide-sm">${esc(d.mac)}</span>
      <span class="muted hide-sm">הופיע ${ago(d.first_seen, state.now)}</span>
      <div class="review-actions">
        <button class="btn btn-sm" data-open="${d.mac}" type="button">פרטים</button>
        <button class="btn btn-sm btn-primary" data-trust="${d.mac}" type="button">זה מוכר</button>
      </div>
    </li>`).join("");
}

function matches(d) {
  if (filter === "online" && !d.online) return false;
  if (filter === "offline" && d.online) return false;
  if (filter === "review" && d.trusted) return false;
  if (!query) return true;
  const hay = [d.label, d.hostname, d.model, d.vendor, d.ip, d.mac, KIND_NAMES[d.kind]].join(" ").toLowerCase();
  return hay.includes(query);
}

function renderTable(devices) {
  const counts = {
    all: devices.length,
    online: devices.filter((d) => d.online).length,
    offline: devices.filter((d) => !d.online).length,
    review: devices.filter((d) => !d.trusted).length,
  };
  for (const b of $("#filters").children) b.querySelector("span").textContent = counts[b.dataset.filter];

  const self = state.network.self_mac;
  const rows = devices.filter(matches);
  $("#empty").hidden = rows.length > 0;
  $("#device-rows").innerHTML = rows.map((d) => `
    <tr data-open="${d.mac}" tabindex="0" class="${d.online ? "" : "offline"}">
      <td>
        <div class="dev">
          <span class="kind-icon">${icon(d.kind)}<i class="dot ${d.online ? "on" : ""}"></i></span>
          <div style="min-width:0">
            <div class="dev-name">${nameHtml(d)}
              ${!d.trusted ? '<span class="tag tag-new">לבדיקה</span>' : ""}
              ${d.mac === self ? '<span class="tag tag-self">המחשב הזה</span>' : ""}
            </div>
            <div class="dev-sub">${esc(subline(d))}</div>
          </div>
        </div>
      </td>
      <td><div class="mono">${esc(d.ip)}</div><div class="mono muted addr-mac">${esc(d.mac)}</div></td>
      <td class="col-presence">${presence(d.presence)}</td>
      <td><span class="when ${d.online ? "live" : ""}">${d.online ? "מחובר" : ago(d.last_seen, state.now)}</span></td>
    </tr>`).join("");
}

function presence(arr) {
  const now = new Date();
  return `<div class="presence" title="נוכחות לפי שעה, 24 השעות האחרונות">${arr.map((on, i) => {
    const h = (now.getHours() - 23 + i + 24) % 24;
    return `<i class="${on ? "on" : ""}" title="${pad(h)}:00"></i>`;
  }).join("")}</div>`;
}

const EVENT_TEXT = { join: "התחבר", leave: "התנתק", new: "הצטרף לראשונה" };
function renderFeed(el, events, clickable) {
  if (!events.length) { el.innerHTML = '<li class="feed-empty">עדיין אין פעילות.</li>'; return; }
  let lastDay = null, html = "";
  for (const e of events) {
    const day = dayLabel(e.ts);
    if (clickable && day !== lastDay) { html += `<li class="feed-day">${esc(day)}</li>`; lastDay = day; }
    const who = e.label || e.hostname || e.model || e.vendor || (e.kind && e.kind !== "unknown" ? KIND_NAMES[e.kind] : "מכשיר לא מזוהה");
    html += `
      <li class="feed-item" ${clickable ? `data-open="${e.mac}"` : ""}>
        <time datetime="${new Date(e.ts * 1000).toISOString()}">${clickable ? hhmm(e.ts) : `${esc(dayLabel(e.ts))} ${hhmm(e.ts)}`}</time>
        <i class="mk mk-${e.type}"></i>
        <div class="feed-text">${clickable ? `<b>${esc(who)}</b> ` : ""}<span class="${clickable ? "muted" : ""}">${EVENT_TEXT[e.type] || e.type}</span>
          ${clickable && e.type === "new" ? `<div class="muted mono">${esc(e.ip || "")}</div>` : ""}</div>
      </li>`;
  }
  el.innerHTML = html;
}

/* ------------------------------------------------------------ speed */
let speedPolling = false;
const fmt = (v) => (v == null ? "—" : v >= 100 ? Math.round(v) : v.toFixed(1));
function quality(kind, v) {
  if (v == null) return null;
  const scale = {
    down: [[100, "great", "מצוין"], [25, "good", "טוב"], [10, "ok", "סביר"], [0, "bad", "איטי"]],
    up: [[20, "great", "מצוין"], [5, "good", "טוב"], [2, "ok", "סביר"], [0, "bad", "איטי"]],
  }[kind];
  if (kind === "ping") {
    return v < 20 ? ["great", "מצוין"] : v < 50 ? ["good", "טוב"] : v < 100 ? ["ok", "סביר"] : ["bad", "גבוה"];
  }
  const hit = scale.find(([min]) => v >= min);
  return [hit[1], hit[2]];
}
const USES = {
  down: (v) => v >= 100 ? "מספיק לכמה סטרימינג 4K במקביל" : v >= 25 ? "מספיק לסטרימינג 4K" : v >= 10 ? "מספיק לסטרימינג HD" : "גלישה בסיסית",
  up: (v) => v >= 20 ? "שיחות וידאו והעלאת קבצים בלי בעיה" : v >= 5 ? "מספיק לשיחות וידאו" : "שיחות וידאו עלולות להיתקע",
  ping: (v, j) => (v < 50 ? "מתאים למשחקים אונליין" : "עלול להורגש במשחקים ובשיחות") + (j != null ? ` · ג׳יטר ${fmt(j)} ms` : ""),
};

function renderSpeed(live, history) {
  const last = history[0];
  const r = live ? live.result : last ? { down: last.down, up: last.up, ping: last.ping, jitter: last.jitter, server: last.server } : {};
  const testing = !!(live && live.running);
  const panel = $("#speed");
  panel.classList.toggle("testing", testing);
  $("#sp-bar").style.width = testing ? `${Math.round(live.progress * 100)}%` : "0";
  $("#sp-btn").disabled = testing;
  $("#sp-btn-text").textContent = testing
    ? { ping: "מודד פינג…", download: "מודד הורדה…", upload: "מודד העלאה…" }[live.phase] || "בודק…"
    : "בדיקת מהירות";

  const order = ["ping", "download", "upload"];
  for (const el of panel.querySelectorAll(".metric")) {
    const phase = { down: "download", up: "upload", ping: "ping" }[el.dataset.m];
    el.classList.toggle("active", testing && live.phase === phase);
    el.classList.toggle("done", testing && order.indexOf(live.phase) > order.indexOf(phase));
  }
  for (const k of ["down", "up", "ping"]) {
    $(`#sp-${k}`).textContent = fmt(r[k]);
    const q = quality(k, r[k]);
    const settled = r[k] != null && (!testing || order.indexOf(live.phase) > order.indexOf({ down: "download", up: "upload", ping: "ping" }[k]));
    $(`#sp-${k}-note`).innerHTML = settled && q ? `<b class="q-${q[0]}">${q[1]}</b><span class="use"> · ${esc(USES[k](r[k], r.jitter))}</span>` : "&nbsp;";
  }

  if (live && live.error) $("#sp-sub").textContent = live.error;
  else if (testing) $("#sp-sub").textContent = "הבדיקה לוקחת כ־20 שניות. בזמן הבדיקה כדאי לא להוריד דברים כבדים.";
  else if (last) $("#sp-sub").textContent = `בדיקה אחרונה ${ago(last.ts, state.now)}${last.server ? ` · שרת ${last.server}` : ""} · נמדד מהמחשב שמריץ את שומר`;
  else $("#sp-sub").textContent = "עדיין לא נבדק. הבדיקה נמדדת מהמחשב שמריץ את שומר.";

  const hist = [...history].slice(0, 12).reverse();
  const max = Math.max(...hist.map((h) => h.down || 0), 1);
  $("#sp-hist-max").textContent = hist.length ? `עד ${fmt(max)} Mbps` : "";
  $("#sp-history").innerHTML = hist.length
    ? hist.map((h, i) => `<i class="${i === hist.length - 1 ? "last" : ""}" style="height:${Math.max(4, (h.down / max) * 100)}%"
        title="${esc(fullDate(h.ts))}\nהורדה ${fmt(h.down)} · העלאה ${fmt(h.up)} Mbps · פינג ${fmt(h.ping)} ms"></i>`).join("")
    : '<span class="history-empty">ההיסטוריה תופיע כאן אחרי הבדיקה הראשונה</span>';
}

async function pollSpeed() {
  speedPolling = true;
  try {
    for (;;) {
      const s = await api("/api/speedtest");
      renderSpeed(s, s.history);
      if (!s.running) {
        if (s.phase === "error") toast("בדיקת המהירות נכשלה. בדוק את החיבור לאינטרנט.");
        if (s.phase === "done") toast(`הורדה ${fmt(s.result.down)} Mbps · העלאה ${fmt(s.result.up)} Mbps`);
        if (state) state.speedtests = s.history;
        break;
      }
      await new Promise((r) => setTimeout(r, 400));
    }
  } finally {
    speedPolling = false;
  }
}

/* ----------------------------------------------------------- drawer */
function openDrawer(mac) {
  openMac = mac;
  fillDrawer(true);
  $("#scrim").hidden = false;
  const dr = $("#drawer");
  dr.classList.add("open");
  dr.setAttribute("aria-hidden", "false");
  dr.focus();
}
function closeDrawer() {
  openMac = null;
  $("#scrim").hidden = true;
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
}
function fillDrawer(resetInputs) {
  const d = state.devices.find((x) => x.mac === openMac);
  if (!d) return closeDrawer();
  $("#d-icon").innerHTML = icon(d.kind);
  $("#d-name").innerHTML = nameHtml(d);
  $("#d-sub").textContent = d.online ? "מחובר עכשיו" : `נראה ${ago(d.last_seen, state.now)}`;
  if (resetInputs) {
    $("#d-label").value = d.label || "";
    $("#d-trusted").checked = !!d.trusted;
  }
  $("#d-presence").innerHTML = presence(d.presence).replace('class="presence"', 'class="presence presence-lg"');
  const rows = [
    ["כתובת IP", `<span class="mono">${esc(d.ip)}</span>`],
    ["כתובת MAC", `<span class="mono">${esc(d.mac)}</span>${d.randomized ? '<span class="hint">כתובת פרטית (אקראית) — טלפונים ומחשבים מודרניים משתמשים בה כדי לשמור על פרטיות, ולכן היצרן לא ידוע.</span>' : ""}`],
    ["יצרן", esc(d.vendor || "לא ידוע")],
    ["דגם", d.model ? esc(d.model) : '<span class="muted">המכשיר לא מפרסם את הדגם שלו</span>'],
    ["שם ברשת", d.hostname ? `<span class="mono">${esc(d.hostname)}</span>` : '<span class="muted">—</span>'],
    ["סוג משוער", esc(KIND_NAMES[d.kind] || "לא ידוע")],
    ["נראה לראשונה", esc(fullDate(d.first_seen))],
    ["נראה לאחרונה", d.online ? "מחובר עכשיו" : esc(fullDate(d.last_seen))],
  ];
  $("#d-details").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
  renderFeed($("#d-events"), state.events.filter((e) => e.mac === d.mac).slice(0, 12), false);
}

/* ------------------------------------------------------ notifications */
function detectNewDevices() {
  const macs = new Set(state.devices.map((d) => d.mac));
  if (knownMacs) {
    const fresh = state.devices.filter((d) => !knownMacs.has(d.mac));
    for (const d of fresh) {
      toast(`מכשיר חדש הצטרף לרשת: ${title(d).text}`);
      if (localStorage.getItem("shomer.notify") === "1" && "Notification" in window && Notification.permission === "granted") {
        new Notification("מכשיר חדש ברשת", { body: `${title(d).text} · ${d.ip} · ${d.mac}`, tag: d.mac });
      }
    }
  }
  knownMacs = macs;
}
function syncNotifyButton() {
  const on = localStorage.getItem("shomer.notify") === "1" && "Notification" in window && Notification.permission === "granted";
  $("#notify-btn").classList.toggle("on", on);
  $("#notify-label").textContent = on ? "התראות פעילות" : "התראות";
}

let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 3200);
}

/* ------------------------------------------------------------ events */
async function trust(mac, trusted = true) {
  await api(`/api/devices/${mac}`, { method: "POST", body: JSON.stringify({ trusted }) });
  await refresh();
}

document.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-trust]");
  if (t) { e.stopPropagation(); await trust(t.dataset.trust); toast("המכשיר סומן כמוכר"); return; }
  const o = e.target.closest("[data-open]");
  if (o) openDrawer(o.dataset.open);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && openMac) closeDrawer();
  if (e.key === "Enter" && e.target.matches("tr[data-open]")) openDrawer(e.target.dataset.open);
  if (e.key === "Enter" && e.target.id === "d-label") $("#d-save").click();
});

$("#filters").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  filter = b.dataset.filter;
  for (const x of $("#filters").children) x.setAttribute("aria-selected", x === b);
  renderTable(state.devices);
});
$("#search").addEventListener("input", (e) => { query = e.target.value.trim().toLowerCase(); renderTable(state.devices); });

$("#scan-btn").addEventListener("click", async () => {
  scanRequestedAt = Date.now() / 1000;
  $("#scan-btn").disabled = true;
  $("#scan-status").classList.add("scanning");
  $("#scan-text").textContent = "סורק…";
  await api("/api/scan", { method: "POST", body: "{}" });
  for (let i = 0; i < 30 && scanRequestedAt; i++) { await new Promise((r) => setTimeout(r, 1000)); await refresh(); }
});

$("#sp-btn").addEventListener("click", async () => {
  $("#sp-btn").disabled = true;
  await api("/api/speedtest", { method: "POST", body: "{}" });
  pollSpeed();
});

$("#trust-all").addEventListener("click", async () => {
  await api("/api/devices/trust-all", { method: "POST", body: "{}" });
  await refresh();
  toast("כל המכשירים סומנו כמוכרים");
});

$("#notify-btn").addEventListener("click", async () => {
  if (!("Notification" in window)) return toast("הדפדפן לא תומך בהתראות");
  if (localStorage.getItem("shomer.notify") === "1" && Notification.permission === "granted") {
    localStorage.removeItem("shomer.notify");
    toast("התראות כובו");
  } else {
    const p = await Notification.requestPermission();
    if (p === "granted") { localStorage.setItem("shomer.notify", "1"); toast("תקבל התראה כשמכשיר חדש מצטרף"); }
    else toast("ההרשאה להתראות נחסמה בדפדפן");
  }
  syncNotifyButton();
});

$("#d-close").addEventListener("click", closeDrawer);
$("#scrim").addEventListener("click", closeDrawer);
$("#d-save").addEventListener("click", async () => {
  await api(`/api/devices/${openMac}`, {
    method: "POST",
    body: JSON.stringify({ label: $("#d-label").value, trusted: $("#d-trusted").checked }),
  });
  await refresh();
  closeDrawer();
  toast("נשמר");
});
$("#d-forget").addEventListener("click", async () => {
  if (!confirm("להסיר את המכשיר מהרשימה? אם הוא יחזור לרשת, הוא יופיע שוב כמכשיר חדש.")) return;
  await api(`/api/devices/${openMac}`, { method: "DELETE" });
  closeDrawer();
  await refresh();
});

syncNotifyButton();
refresh().then(async () => { const s = await api("/api/speedtest"); if (s.running) pollSpeed(); });
setInterval(refresh, 5000);
