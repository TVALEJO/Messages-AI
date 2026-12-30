"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const STATE_TXT = { stopped: "Detenida", starting: "Iniciando", running: "Activa", paused: "Pausada", error: "Error" };
const TITLES = { welcome: "Inicio", ai: "APIs de IA", sync: "Sincronización", connect: "Añadir cuenta", settings: "Ajustes" };
const accounts = new Map(); // id -> {nav, view, filled, pendKey}
let last = null, view = localStorage.getItem("view") || "welcome", offline = false, bootVersion = null;

// ---------------- utilidades ----------------
const isWeb = () => last?.web?.mode === "server";
async function api(method, url, body) {
  const res = await fetch(url, {
    method, headers: { "Content-Type": "application/json", "X-KC": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && isWeb()) { location.href = "/entrar"; }
  if (!res.ok) { const e = new Error(data.detail || res.statusText); e.status = res.status; throw e; }
  return data;
}

function icon(name, cls = "ic") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"); svg.setAttribute("class", cls);
  const use = document.createElementNS(ns, "use"); use.setAttribute("href", "#i-" + name);
  svg.append(use); return svg;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function button(text, cls, onclick, ic) {
  const b = el("button", "btn " + (cls || ""));
  b.type = "button";
  if (ic) b.append(icon(ic));
  b.append(document.createTextNode(text));
  b.onclick = onclick; return b;
}

function toast(msg, kind = "info") {
  const t = el("div", "toast " + kind);
  t.append(icon(kind === "ok" ? "check" : kind === "err" ? "alert" : "spark"), el("span", "", msg));
  $("#toasts").append(t);
  setTimeout(() => t.remove(), kind === "err" ? 7000 : 4500);
}
const fail = (e) => toast(e.message || String(e), "err");

function fillForm(form, cfg) {
  for (const [k, v] of Object.entries(cfg)) {
    const input = form.elements[k];
    if (!input) continue;
    if (input.type === "checkbox") input.checked = !!v; else input.value = v;
  }
  syncSchedule(form);
}

function syncSchedule(form) {
  const box = $(".schedule", form); if (!box) return;
  box.classList.toggle("hidden", !form.schedule_on.checked);
  for (const b of $$(".days button", box)) {
    const on = form.schedule_days.value.includes(b.dataset.day);
    b.classList.toggle("on", on); b.setAttribute("aria-pressed", on);
  }
  const a = form.schedule_start.value, z = form.schedule_end.value;
  $(".sched-help", box).textContent = (a === z ? "Todo el día. " : a > z ? "Termina al día siguiente. " : "") + "Fuera del horario no comenta ni gasta IA.";
}

function readForm(form) {
  const out = {};
  for (const e of form.elements) {
    if (!e.name) continue;
    if (e.type === "checkbox") out[e.name] = e.checked;
    else if (e.type === "number") out[e.name] = Number(e.value);
    else out[e.name] = e.value;
  }
  return out;
}

function flash(node, text) { node.textContent = text; clearTimeout(node._t); node._t = setTimeout(() => (node.textContent = ""), 5000); }
const timeStr = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const initial = (name) => (name || "?").trim().charAt(0) || "?";

// ---------------- tema ----------------
function applyTheme(pref) {
  localStorage.setItem("theme", pref);
  const t = pref === "system" ? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark") : pref;
  document.documentElement.dataset.theme = t;
  $("#themeBtn use").setAttribute("href", t === "dark" ? "#i-sun" : "#i-moon");
  for (const b of $$("#themeSeg button")) b.classList.toggle("on", b.dataset.theme === pref);
}
$("#themeBtn").onclick = () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
for (const b of $$("#themeSeg button")) b.onclick = () => applyTheme(b.dataset.theme);
matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
  if ((localStorage.getItem("theme") || "system") === "system") applyTheme("system");
});
applyTheme(localStorage.getItem("theme") || "system");

// ---------------- navegación ----------------
function show(name) {
  if (name.startsWith("acc-") && !accounts.has(Number(name.slice(4)))) name = "welcome";
  view = name; localStorage.setItem("view", name);
  for (const v of $$(".view")) v.classList.add("hidden");
  for (const n of $$(".nav-item")) n.classList.remove("active");
  if (name.startsWith("acc-")) {
    const a = accounts.get(Number(name.slice(4)));
    a.view.classList.remove("hidden"); a.nav.classList.add("active");
    $("#viewTitle").textContent = "Cuenta";
  } else {
    $("#view-" + name)?.classList.remove("hidden");
    $(`.nav-item[data-view="${name}"]`)?.classList.add("active");
    $("#viewTitle").textContent = TITLES[name] || "";
  }
  if (name === "ai") loadAI().catch(fail);
  window.scrollTo({ top: 0 });
  if (matchMedia("(max-width: 760px)").matches) $(".nav-item.active")?.scrollIntoView({ inline: "center", block: "nearest" });
}
for (const n of $$(".nav-item[data-view]")) n.onclick = () => show(n.dataset.view);
document.addEventListener("click", (ev) => { const g = ev.target.closest("[data-go]"); if (g) show(g.dataset.go); });
$("#verChip").onclick = () => show("settings");

// ---------------- cuentas ----------------
async function loginPrivate() {
  if (isWeb()) return show("connect");
  try {
    const r = await api("POST", "/api/accounts/login-private");
    if (r.opened) { toast(`Se abrió una ventana privada de ${r.browser}. Inicia sesión con la otra cuenta de Kick.`, "info"); return; }
    await navigator.clipboard.writeText(r.url).catch(() => {});
    toast("No encontré Chrome, Edge, Brave ni Firefox. Enlace copiado: pégalo en una ventana privada.", "info");
  } catch (e) { fail(e); }
}

$("#addAccount").onclick = () => {
  if (!last || !last.setup.kick_ready) return toast("Esta copia no trae la conexión con Kick integrada.", "err");
  // La primera cuenta usa el navegador normal; las demás, una ventana privada para no mezclar sesiones de Kick
  if (isWeb()) return show("connect");
  if (!last.accounts.length) window.open("/login", "_blank", "noopener"); else loginPrivate();
};

function makeAccount(a) {
  const id = a.account.id;
  const nav = $("#accNavTpl").content.firstElementChild.cloneNode(true);
  const v = $("#accViewTpl").content.firstElementChild.cloneNode(true);
  v.id = "view-acc-" + id;
  nav.onclick = () => show("acc-" + id);
  const act = (path) => async () => {
    try { await api("POST", `/api/accounts/${id}/${path}`); refresh(); } catch (e) { fail(e); }
  };
  $(".start", v).onclick = act("start");
  $(".stop", v).onclick = act("stop");
  $(".pause", v).onclick = () => act($(".pause", v).dataset.paused === "1" ? "resume" : "pause")();
  for (const b of $$(".relogin", v)) b.onclick = loginPrivate;
  $(".logout", v).onclick = async () => {
    if (!confirm(`¿Cerrar la sesión de ${a.account.username}? Se detiene y se revoca su acceso; la configuración se conserva.`)) return;
    try { await api("POST", `/api/accounts/${id}/logout`); toast("Sesión cerrada.", "ok"); refresh(); } catch (e) { fail(e); }
  };
  $(".remove", v).onclick = async () => {
    if (!confirm(`¿Eliminar la cuenta ${a.account.username} de Messages AI? Se revoca su acceso y se borran su configuración y su cajón de claves.`)) return;
    try { await api("DELETE", `/api/accounts/${id}`); toast("Cuenta eliminada.", "ok"); show("welcome"); refresh(); } catch (e) { fail(e); }
  };
  // Pestañas de la cuenta; sin canal puesto, lo primero es configurarla
  const tab = (name) => {
    for (const b of $$("[data-tab-btn]", v)) b.setAttribute("aria-selected", b.dataset.tabBtn === name);
    for (const p of $$("[data-tab]", v)) p.hidden = p.dataset.tab !== name;
  };
  for (const b of $$("[data-tab-btn]", v)) b.onclick = () => tab(b.dataset.tabBtn);
  tab(a.config.channel_slug ? "live" : "config");
  $(".label-input", v).onchange = (ev) =>
    api("PUT", `/api/accounts/${id}/label`, { label: ev.target.value }).then(refresh).catch(fail);
  const cfgForm = $("form.cfg", v);
  for (const b of $$(".days button", cfgForm)) b.onclick = () => {
    const d = new Set(cfgForm.schedule_days.value); d.has(b.dataset.day) ? d.delete(b.dataset.day) : d.add(b.dataset.day);
    cfgForm.schedule_days.value = [...d].sort().join(""); rec.dirty = true; syncSchedule(cfgForm);
  };
  for (const b of $$(".sum-days button", v)) b.onclick = () => {
    for (const x of $$(".sum-days button", v)) x.classList.toggle("on", x === b);
    loadSummary(id, v);
  };
  cfgForm.onsubmit = async (ev) => {
    ev.preventDefault();
    if (cfgForm.schedule_on.checked) cfgForm.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    try {
      const r = await api("PUT", `/api/accounts/${id}/config`, readForm(ev.target));
      ev.target.channel_slug.value = r.channel_slug; rec.dirty = false;
      flash($(".saved", v), r.restarted ? "Guardado. Sesión reiniciada." : "Guardado.");
    } catch (e) { flash($(".saved", v), "Error: " + e.message); }
  };
  for (const b of $$(".support", v)) b.onclick = async () => {
    if (isWeb()) {  // directo, sin esperas: el móvil bloquea las ventanas que se abren más tarde
      const slug = last.accounts.find(x => x.account.id === id)?.config.channel_slug;
      if (!slug) return toast("Pon primero el canal de esta cuenta y guarda.", "err");
      window.open("https://kick.com/" + encodeURIComponent(slug), "_blank", "noopener"); return;
    }
    try {
      const r = await api("POST", `/api/accounts/${id}/open-channel`);
      if (!r.opened) window.open(r.url, "_blank", "noopener");
      toast(r.opened && r.first_time
        ? `Entra en Kick con ${a.account.username} en la ventana que se abrió. Después podrás ${b.dataset.what}.`
        : `Canal abierto: allí puedes ${b.dataset.what}.`, "ok");
    } catch (e) { fail(e); }
  };
  $("form.cfg", v).addEventListener("input", () => { rec.dirty = true; syncSchedule(cfgForm); });
  $(".load-hist", v).onclick = () => loadHistory(id, v);
  $("#accList").append(nav); $("#accountViews").append(v);
  const rec = { nav, view: v, filled: false, pendKey: null };
  accounts.set(id, rec); loadHistory(id, v); loadSummary(id, v); setupVault(id, v);
  return rec;
}

// ---------------- cajón de claves ----------------
async function copyText(text, what) {
  try { await navigator.clipboard.writeText(text); toast(`${what}.`, "ok"); }
  catch (e) { toast("El navegador no dejó copiar. Haz clic en la página y prueba otra vez.", "err"); }
}

function iconButton(ic, title, onclick) {
  const b = el("button", "btn small ghost icon"); b.type = "button"; b.title = title; b.setAttribute("aria-label", title);
  b.append(icon(ic)); b.onclick = onclick; return b;
}

function setupVault(id, v) {
  const url = `/api/accounts/${id}/vault`, form = $(".vault-form", v), list = $(".vault-list", v);
  let editing = null;
  const close = () => { form.reset(); form.classList.add("hidden"); editing = null; };
  const open = (item) => {
    form.reset(); editing = item ? item.id : null;
    if (item) for (const k of ["title", "user", "note"]) form.elements[k].value = item[k];
    form.elements.secret.placeholder = item && item.has_secret ? "Vacío: conservar la actual" : "";
    form.classList.remove("hidden"); form.elements.title.focus();
  };
  const secret = async (item) => (await api("POST", `${url}/${item.id}/reveal`)).secret;
  const load = async () => {
    const items = await api("GET", url);
    list.replaceChildren(...items.map((item) => {
      const box = el("div", "vault-item"), head = el("div", "vault-line");
      head.append(el("b", "", item.title || item.user || "Sin nombre"));
      if (!item.broken) head.append(iconButton("edit", "Editar", () => open(item)));
      head.append(iconButton("trash", "Borrar", async () => {
        if (!confirm(`¿Borrar «${item.title || item.user || "Sin nombre"}» del cajón? No se puede recuperar.`)) return;
        try { await api("DELETE", `${url}/${item.id}`); if (editing === item.id) close(); await load(); toast("Borrado del cajón.", "ok"); } catch (e) { fail(e); }
      }));
      box.append(head);
      if (item.user) {
        const line = el("div", "vault-line");
        line.append(el("span", "val", item.user), button("Copiar", "small", () => copyText(item.user, "Correo copiado"), "copy"));
        box.append(line);
      }
      if (item.has_secret) {
        const line = el("div", "vault-line"), val = el("span", "val", "••••••••");
        let timer = null;
        const hide = () => { clearTimeout(timer); timer = null; val.textContent = "••••••••"; };
        line.append(val,
          iconButton("eye", "Ver u ocultar", async () => {
            if (timer) return hide();
            try { val.textContent = await secret(item); timer = setTimeout(hide, 15000); } catch (e) { fail(e); }
          }),
          button("Copiar", "small", async () => { try { await copyText(await secret(item), "Clave copiada"); } catch (e) { fail(e); } }, "copy"));
        box.append(line);
      }
      if (item.note) box.append(el("p", "muted small", item.note));
      return box;
    }));
  };
  $(".vault-add", v).onclick = () => (form.classList.contains("hidden") || editing ? open(null) : close());
  $(".vault-cancel", v).onclick = close;
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const body = readForm(form);
    if (editing && !body.secret) body.secret = null;
    try {
      await api(editing ? "PUT" : "POST", editing ? `${url}/${editing}` : url, body);
      close(); await load(); toast("Guardado en el cajón.", "ok");
    } catch (e) { fail(e); }
  };
  load().catch(fail);
}

const LOG_TXT = { sent: "Enviado", skipped: "Sin comentar", pending: "Por aprobar", rejected: "Descartado", failed: "No enviado", error: "Error" };
async function loadHistory(id, v) {
  try {
    const rows = await api("GET", `/api/accounts/${id}/log`);
    const ul = $(".history", v); ul.replaceChildren();
    for (const r of rows) {
      const li = el("li", "st-" + r.status);
      const t = el("time", "", timeStr(r.created_at));
      li.append(t, el("span", "st", LOG_TXT[r.status] || r.status), el("span", "txt", [r.text, r.detail].filter(Boolean).join(" · ")));
      ul.append(li);
    }
  } catch (e) { fail(e); }
}

async function loadSummary(id, v) {
  try {
    const s = await api("GET", `/api/accounts/${id}/summary?days=${$(".sum-days .on", v).dataset.days}`);
    const n = (k) => s.counts[k] || 0;
    $(".sum-stats", v).replaceChildren(
      stat("enviados", String(n("sent"))), stat("sin comentar", String(n("skipped") + n("rejected"))),
      stat("fallos", String(n("error") + n("failed"))), stat("gasto de IA", `$${s.cost.toFixed(3)}`));
    $(".reasons", v).replaceChildren(...s.reasons.map(r => {
      const li = el("li"); li.append(el("span", "", r.text), el("b", "mono", String(r.n))); return li;
    }));
  } catch (e) { fail(e); }
}

function stat(label, value) {
  const d = el("div", "stat"); d.append(el("b", "", value), document.createTextNode(label)); return d;
}

function renderPending(a, v) {
  const box = $(".pending", v); box.replaceChildren();
  for (const p of a.pending) {
    const d = el("div", "pend");
    if (p.frame_b64) { const img = el("img"); img.alt = "Captura del directo"; img.src = "data:image/jpeg;base64," + p.frame_b64; d.append(img); }
    const ta = el("textarea"); ta.value = p.text; ta.rows = 2; ta.maxLength = a.config.max_chars;
    const row = el("div", "row");
    row.append(
      button("Enviar", "primary small", () => api("POST", `/api/accounts/${a.account.id}/pending/${p.id}/approve`, { text: ta.value }).then(refresh).catch(fail), "check"),
      button("Descartar", "ghost small", () => api("POST", `/api/accounts/${a.account.id}/pending/${p.id}/reject`).then(refresh).catch(fail), "x"),
    );
    d.append(ta, row); box.append(d);
  }
}

function renderAccount(a, rec, data) {
  const v = rec.view, nav = rec.nav, acc = a.account;
  if (!rec.filled) { $(".label-input", v).value = acc.label || ""; rec.filled = true; }
  // Si la configuración cambia fuera de esta pestaña, el formulario se pone al día (salvo que estés editando):
  // así «Guardar» nunca pisa lo nuevo con valores viejos
  const cfgKey = JSON.stringify(a.config);
  if (rec.cfgKey !== cfgKey && !rec.dirty) { fillForm($("form.cfg", v), a.config); rec.cfgKey = cfgKey; }
  for (const av of [$(".avatar", v), $(".avatar", nav)]) av.textContent = initial(acc.username);
  $(".username", v).textContent = acc.username;
  const ready = data.setup.ai_ready;  // la otra estrella: la IA que contesta
  $(".brain-name", v).textContent = ready ? data.provider : "IA sin configurar";
  $(".brain-model", v).textContent = ready ? data.model : "";
  $(".acc-name", nav).textContent = acc.username;
  const st = !a.logged_in ? "loggedout" : a.state;
  $(".acc-sub", nav).textContent = !a.logged_in ? "Sesión cerrada" : (acc.label || STATE_TXT[a.state] || a.state);
  $(".state-dot", nav).className = "state-dot " + st;
  const chip = $(".state", v);
  chip.className = "chip state " + ({ running: "ok", paused: "warn", starting: "warn", error: "danger", loggedout: "danger" }[st] || "");
  chip.textContent = !a.logged_in ? "Sesión cerrada" : `${STATE_TXT[a.state] || a.state}${a.detail ? " · " + a.detail : ""}`;
  const live = $(".live", v), known = a.is_live === true || a.is_live === false;
  live.className = "chip live" + (a.is_live ? " on" : "") + (known ? "" : " hidden");
  live.textContent = a.is_live ? "En directo" : "Sin directo";
  $(".loggedout", v).classList.toggle("hidden", a.logged_in);
  $(".logout", v).classList.toggle("hidden", !a.logged_in);
  $(".next", v).textContent = a.running && a.next_run_in ? `Próximo ciclo en ${a.next_run_in} s` : (a.running ? "En marcha" : "Detenida");
  const err = $(".error", v); $(".error-text", v).textContent = a.last_error || ""; err.classList.toggle("hidden", !a.last_error);
  $(".start", v).disabled = a.running || data.panic || !a.logged_in || elsewhere(data.web);
  $(".stop", v).disabled = !a.running;
  const pb = $(".pause", v); pb.disabled = !a.running;
  const paused = a.state === "paused";
  $("span", pb).textContent = paused ? "Reanudar" : "Pausar";
  $("use", pb).setAttribute("href", paused ? "#i-play" : "#i-pause");
  pb.dataset.paused = paused ? "1" : "0";
  $(".stats", v).replaceChildren(
    stat("enviados en la última hora", `${a.sent_last_hour} / ${Math.min(a.config.max_per_hour, data.max_per_hour_cap)}`),
    stat("gasto de hoy", `$${a.cost_today.toFixed(3)} / $${a.config.daily_budget_usd}`),
    stat(a.estimate.price_known ? "estimado por hora" : "estimado por hora (aprox.)", `$${a.estimate.usd_per_hour}`),
    stat("coste por comentario", `$${a.estimate.usd_per_call}`),
  );
  if (rec.logId !== undefined && rec.logId !== a.log_id) { loadHistory(acc.id, v); loadSummary(acc.id, v); }
  rec.logId = a.log_id;
  $(".transcript", v).textContent = a.last_transcript || "Todavía nada.";
  $(".pending-card", v).classList.toggle("hidden", !a.pending.length);
  const count = $(".tabs .count", v); count.textContent = a.pending.length || ""; count.classList.toggle("hidden", !a.pending.length);
  const pendKey = a.pending.map(p => p.id).join(",");
  if (rec.pendKey !== pendKey) { renderPending(a, v); rec.pendKey = pendKey; }
}

// ---------------- APIs de IA (pool) ----------------
let setupInfo = null, poolData = null;
const poolRows = new Map(); // id -> elemento

async function loadSetup() {
  setupInfo = await api("GET", "/api/setup");
  const opt = (val, t) => { const o = el("option", "", t); o.value = val; return o; };
  const add = $("#poolAdd"), audio = $("#audioForm");
  add.provider.replaceChildren(opt("", "Detectar por la key"), ...setupInfo.providers.map(p => opt(p.name, p.label)));
  audio.transcriber.replaceChildren(...setupInfo.transcribers.map(t => opt(t.name, t.label)));
  audio.transcriber.value = setupInfo.ai.transcriber;
  syncForms();
}

async function loadAI() {
  if (!setupInfo) await loadSetup();
  await loadPool();
}

function syncForms() {
  const add = $("#poolAdd"), audio = $("#audioForm");
  const p = setupInfo?.providers.find(x => x.name === add.provider.value) || {};
  $(".baseurl", add).classList.toggle("hidden", !(add.provider.value === "custom" || p.local));
  $(".tkey", audio).classList.toggle("hidden", ["local", "none"].includes(audio.transcriber.value));
}
$("#poolAdd").provider.onchange = syncForms;
$("#audioForm").transcriber.onchange = syncForms;

const POOL_HELP = {
  true: "Activado: reparte las peticiones entre todas las keys activas y, si una falla (límite, saldo o caída), pasa sola a la siguiente.",
  false: "Desactivado: solo se usa la key principal. Si falla, se para hasta que lo arregles.",
};
const STATE_CHIP = { ok: ["Funciona", "ok"], idle: ["Sin usar", ""], cooldown: ["En pausa", "warn"], error: ["Con errores", "danger"] };

async function loadPool() {
  try { renderPool(await api("GET", "/api/ai/pool")); } catch (e) { fail(e); }
}

function renderPool(d) {
  poolData = d;
  $("#poolAuto").checked = d.auto;
  $("#poolHelp").textContent = POOL_HELP[d.auto];
  const n = d.entries.length;
  $("#poolSummary").textContent = !n ? "Sin keys todavía."
    : `${n} ${n === 1 ? "key" : "keys"} · ${d.active} ${d.active === 1 ? "activa" : "activas"}`;
  const seen = new Set();
  d.entries.forEach((e, i) => {
    seen.add(e.id);
    const row = poolRows.get(e.id) || makePoolRow(e);
    fillPoolRow(row, e);
    if ($("#poolList").children[i] !== row) $("#poolList").insertBefore(row, $("#poolList").children[i] || null);
  });
  for (const [id, row] of poolRows) if (!seen.has(id)) { row.remove(); poolRows.delete(id); }
}

function makePoolRow(e) {
  const row = $("#poolRowTpl").content.firstElementChild.cloneNode(true);
  const dl = $("datalist", row); dl.id = "models-" + e.id; $(".model-input", row).setAttribute("list", dl.id);
  const patch = (body, okMsg) => api("PATCH", `/api/ai/pool/${e.id}`, body)
    .then(d => { renderPool(d); if (okMsg) toast(okMsg, "ok"); refresh(); }).catch(err => { fail(err); loadPool(); });
  $(".enabled", row).onchange = (ev) => patch({ enabled: ev.target.checked }, ev.target.checked ? "Key activada." : "Key desactivada.");
  $(".make-primary", row).onclick = () => patch({ primary: true, enabled: true }, "Ahora es la key principal.");
  const input = $(".model-input", row);
  input.onfocus = async () => {
    if (dl.children.length) return;
    try {
      const r = await api("GET", `/api/ai/pool/${e.id}/models`);
      dl.replaceChildren(...r.models.map(m => { const o = el("option"); o.value = m; return o; }));
    } catch (err) { /* sin lista: se puede escribir el modelo a mano */ }
  };
  input.onchange = () => { if (input.value.trim()) patch({ model: input.value.trim() }, "Modelo guardado."); };
  $(".del", row).onclick = async () => {
    const name = row.dataset.name;
    if (!confirm(`¿Quitar «${name}» del pool? La key se borra de Messages AI.`)) return;
    try { renderPool(await api("DELETE", `/api/ai/pool/${e.id}`)); toast("Key quitada del pool.", "ok"); refresh(); } catch (err) { fail(err); }
  };
  poolRows.set(e.id, row);
  return row;
}

function fillPoolRow(row, e) {
  const name = e.label || e.provider_label;
  row.dataset.name = name;
  row.classList.toggle("disabled", !e.enabled);
  row.classList.toggle("is-current", e.current && poolData.auto);
  $(".tile", row).classList.toggle("off", !e.enabled);
  $(".pool-name", row).textContent = name;
  $(".primary-chip", row).classList.toggle("hidden", !e.primary);
  $(".primary-chip", row).className = "chip accent primary-chip" + (e.primary ? "" : " hidden");
  $(".now-chip", row).classList.toggle("hidden", !(e.current && e.enabled && e.health.uses));
  const h = e.health, [txt, cls] = STATE_CHIP[h.state] || ["", ""];
  const chip = $(".state-chip", row);
  chip.className = "chip state-chip " + cls;
  chip.textContent = !e.enabled ? "Desactivada" : h.state === "cooldown" ? `${txt} ${h.cooldown_left} s` : txt;
  $(".pool-key", row).textContent = e.key;
  $(".pool-meta", row).textContent = `${e.label ? e.provider_label + " · " : ""}${h.uses} usos · ${h.failures} fallos`;
  $(".pool-err", row).textContent = h.last_error && e.enabled ? h.last_error : "";
  const input = $(".model-input", row);
  if (document.activeElement !== input) input.value = e.model;
  input.placeholder = "Modelo por defecto";
  $(".enabled", row).checked = e.enabled;
  $(".make-primary", row).classList.toggle("hidden", e.primary);
}

$("#poolAuto").onchange = async (ev) => {
  try {
    renderPool(await api("PUT", "/api/ai/pool/settings", { auto: ev.target.checked }));
    toast(ev.target.checked ? "Pool automático activado." : "Pool automático desactivado.", "ok"); refresh();
  } catch (e) { fail(e); loadPool(); }
};

let addTimer = null, addBusy = false, lastTried = "";
async function addToPool(auto) {
  const f = $("#poolAdd"), out = $(".detect", f);
  const key = f.api_key.value.trim(), provider = f.provider.value;
  const p = setupInfo?.providers.find(x => x.name === provider) || {};
  if (!key && !p.local) { if (!auto) { out.className = "detect wide err-text"; out.textContent = "Pega una API key."; } return; }
  if (addBusy || (auto && key === lastTried)) return;
  addBusy = true; lastTried = key;
  out.className = "detect wide muted"; out.textContent = "Comprobando la key...";
  try {
    const r = await api("POST", "/api/ai/pool", { api_key: key, provider, base_url: f.base_url.value, label: f.label.value });
    renderPool(r);
    out.className = "detect wide ok-text";
    out.textContent = `${r.provider_label} añadida al pool · modelo: ${r.model}.`;
    toast(`API añadida: ${r.provider_label} · ${r.model}`, "ok");
    f.api_key.value = ""; f.label.value = ""; lastTried = "";
    refresh();
  } catch (e) {
    out.className = "detect wide err-text"; out.textContent = e.message;
    if (e.status === 409) toast(e.message, "err");
  } finally { addBusy = false; }
}
function scheduleAdd(delay) {
  clearTimeout(addTimer);
  if ($("#poolAdd").api_key.value.trim().length >= 20) addTimer = setTimeout(() => addToPool(true), delay);
}
$("#poolAdd").api_key.addEventListener("input", () => scheduleAdd(700));
$("#poolAdd").api_key.addEventListener("paste", () => setTimeout(() => scheduleAdd(50), 0));
$("#poolAdd").onsubmit = (ev) => { ev.preventDefault(); clearTimeout(addTimer); lastTried = ""; addToPool(false); };

$("#audioForm").onsubmit = async (ev) => {
  ev.preventDefault();
  const f = ev.target, saved = $(".saved", f);
  try {
    const r = await api("PUT", "/api/setup/transcriber", { transcriber: f.transcriber.value, transcribe_api_key: f.transcribe_api_key.value });
    f.transcribe_api_key.value = "";
    flash(saved, r.warning || "Guardado.");
    refresh();
  } catch (e) { flash(saved, "Error: " + e.message); }
};

// ---------------- sincronización ----------------
function renderSync(g) {
  $("#googleCard").classList.toggle("hidden", !g.available);
  $("#stepSync").classList.toggle("hidden", !g.available || g.linked);
  const box = $("#syncBody");
  const key = JSON.stringify([g.available, g.linked, g.email, g.last_sync, g.error]);
  if (box.dataset.key === key) return;
  box.dataset.key = key; box.replaceChildren();
  if (!g.available) { box.append(el("p", "muted", "Esta copia no trae la sincronización con Google.")); return; }
  if (!g.linked) {
    box.append(el("p", "muted", "Entra con Google y tus cuentas, ajustes y API keys se guardan en una carpeta privada de tu Drive."));
    const a = el("a", "btn primary", "Entrar con Google"); a.href = "/google/login"; a.target = "_blank"; a.rel = "noopener";
    box.append(el("div", "row")); box.lastChild.append(a); return;
  }
  const when = g.last_sync ? timeStr(g.last_sync) : "pendiente";
  box.append(el("p", g.error ? "err-text" : "", g.error ? `Error al sincronizar: ${g.error}` : `Conectado como ${g.email}. Última sincronización: ${when}.`));
  const row = el("div", "row wrap");
  row.append(
    button("Sincronizar ahora", "", () => api("POST", "/api/google/sync").then(() => { toast("Sincronizado.", "ok"); refresh(); }).catch(fail), "refresh"),
    button("Desvincular", "ghost", async () => {
      if (!confirm("¿Dejar de sincronizar este PC con Google? No se borra nada de este PC ni de tu Drive.")) return;
      await api("POST", "/api/google/logout").catch(fail); refresh();
    }, "logout"),
  );
  box.append(row);
}

// ---------------- tu web ----------------
// Las cuentas comentan en un solo sitio: aquí o en el otro (PC <-> web)
const elsewhere = (w) => (w.mode === "server" ? w.place === "pc" : w.place === "web");
const busyBtn = (b, fn) => { b.onclick = async () => { b.disabled = true; try { await fn(); } catch (e) { fail(e); } finally { b.disabled = false; refresh(); } }; return b; };

function renderWeb(w) {
  document.documentElement.dataset.mode = w.mode;
  const away = elsewhere(w), server = w.mode === "server";
  $("#placeBanner").classList.toggle("hidden", !away);
  $("#placeBanner span").textContent = server ? "Tus cuentas comentan ahora desde el PC." : "Tus cuentas comentan ahora desde la web. Este PC puede estar apagado.";
  const key = JSON.stringify([w.mode, w.place, w.linked, w.url, w.error, w.taking, w.last_sync && timeStr(w.last_sync), (w.devices || []).map(d => [d.id, d.name, timeStr(d.seen)])]);
  const box = $("#webBody");
  if (box.dataset.key === key || (box.contains(document.activeElement) && document.activeElement.tagName === "INPUT")) return;
  box.dataset.key = key; box.replaceChildren();
  $("#webTitle").textContent = server ? "Esta web y tu PC" : "Tu web";
  $("#webIntro").textContent = server ? "Cuentas, API keys y ajustes se mantienen iguales en los dos sitios."
    : "Usa Messages AI desde el móvil y con el PC apagado. Entras con tu cuenta de Kick.";
  (server ? webServer : webPC)(w, box);
}

function webPC(w, box) {
  if (!w.linked) {
    const f = el("form", "form"), l = el("label", "wide", "Dirección de tu web"), row = el("span", "input-row"), input = el("input");
    input.placeholder = "https://mi-web.com"; input.name = "url"; input.autocomplete = "off"; input.spellcheck = false;
    const b = el("button", "btn primary"); b.type = "submit"; b.append(icon("link"), document.createTextNode("Vincular"));
    row.append(input, b); l.append(row);
    f.append(l, el("p", "wide muted small", "Se copian tus cuentas, API keys y ajustes, y tus cuentas pasan a comentar desde la web. El cajón de claves se queda solo en este PC."));
    f.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const r = await api("POST", "/api/web/link", { url: input.value });
        input.blur(); window.open(r.url, "_blank", "noopener");
        toast("Entra con Kick en la pestaña que se abrió y pulsa «Vincular este PC».", "info");
      } catch (e) { fail(e); }
    };
    box.append(f); return;
  }
  const when = w.last_sync ? timeStr(w.last_sync) : "pendiente";
  box.append(el("p", w.error ? "err-text" : "", w.error ? `Error al sincronizar: ${w.error}` : `Vinculado con ${w.url.replace(/^https?:\/\//, "")}. Última sincronización: ${when}.`));
  const row = el("div", "row wrap"), onWeb = w.place === "web";
  const open = el("a", "btn primary"); open.href = w.url; open.target = "_blank"; open.rel = "noopener"; open.append(icon("link"), document.createTextNode("Abrir la web"));
  row.append(open,
    busyBtn(button(onWeb ? "Comentar desde este PC" : "Comentar desde la web", "", null, onWeb ? "play" : "cloud"), async () => {
      await api("POST", "/api/web/place", { place: onWeb ? "pc" : "web" });
      toast(onWeb ? "Tus cuentas comentan ahora desde este PC." : "Tus cuentas comentan ahora desde la web.", "ok");
    }),
    busyBtn(button("Sincronizar ahora", "", null, "refresh"), async () => { await api("POST", "/api/web/sync"); toast("Sincronizado.", "ok"); }),
    busyBtn(button("Desvincular", "ghost", null, "logout"), async () => {
      if (!confirm("¿Desvincular este PC? No se borra nada. Si tus cuentas comentan desde la web, seguirán allí: no las actives también aquí.")) return;
      await api("POST", "/api/web/unlink");
    }));
  box.append(row);
}

function webServer(w, box) {
  if (w.place === "pc") {
    const row = el("div", "row wrap");
    box.append(el("p", "", w.taking ? "Esperando a que el PC pare. Tarda unos segundos." : "Ahora comentan desde el PC."));
    if (!w.taking) row.append(busyBtn(button("Comentar desde la web", "primary", null, "cloud"), () => api("POST", "/api/web/place", { place: "web" })));
    box.append(row);
  } else box.append(el("p", "", "Tus cuentas comentan desde aquí, aunque el PC esté apagado."));
  const list = el("div", "dev-list");
  for (const d of w.devices) {
    const line = el("div", "vault-line");
    line.append(el("span", "val", `${d.name} · visto a las ${timeStr(d.seen)}`), button("Quitar", "small ghost", async () => {
      if (!confirm(`¿Quitar el acceso a «${d.name}»?`)) return;
      try { await api("DELETE", `/api/web/devices/${d.id}`); refresh(); } catch (e) { fail(e); }
    }, "x"));
    list.append(line);
  }
  if (!w.devices.length) list.append(el("p", "muted small", "Ningún PC vinculado. En la app del PC: Sincronización, pega la dirección de esta web y pulsa «Vincular»."));
  const out = el("div", "row wrap");
  const bye = async (all) => { try { await api("POST", "/api/web/logout" + (all ? "?everywhere=true" : "")); } catch (e) { fail(e); } location.href = "/entrar"; };
  out.append(button("Salir", "", () => bye(false), "logout"), button("Salir en todos los dispositivos", "ghost", () => bye(true), "logout"));
  box.append(list, out);
}

// Otras cuentas de Kick que pueden entrar en la web (solo lo ve el dueño)
function renderAccess(list) {
  $("#accessCard").classList.toggle("hidden", !list);
  const box = $("#accessList"), key = JSON.stringify(list || []);
  if (!list || box.dataset.key === key) return;
  box.dataset.key = key; box.replaceChildren();
  for (const p of list) {
    const line = el("label", "access-row"), text = el("span"), sw = el("span", "switch"), input = el("input");
    text.append(el("b", "", p.name), el("small", "", p.on ? "Puede entrar" : p.asked ? "Ha intentado entrar" : "Sin acceso"));
    input.type = "checkbox"; input.checked = p.on; sw.append(input, el("span", "track")); line.append(text, sw);
    input.onchange = async () => {
      const on = input.checked;
      const sure = confirm(on
        ? `¿Dejar entrar a «${p.name}»? Quien use esa cuenta podrá ver y cambiar todas tus cuentas, API keys y claves guardadas. Actívala solo si es tuya o confías del todo en esa persona.`
        : `¿Quitar el acceso a «${p.name}»? Se cierra su sesión al momento y se desvinculan los PC que haya vinculado.`);
      if (!sure) { input.checked = !on; return; }
      try {
        await api("PUT", `/api/web/access/${p.id}`, { on });
        toast(on ? `«${p.name}» ya puede entrar.` : `«${p.name}» ya no puede entrar.`, "ok");
      } catch (e) { input.checked = !on; fail(e); }
      refresh();
    };
    box.append(line);
  }
  if (!list.length) box.append(el("p", "muted small", "Intenta entrar con la otra cuenta y aparecerá aquí para que la actives."));
}

$("#inviteBtn").onclick = async () => {
  try {
    const r = await api("POST", "/api/accounts/invite");
    $("#inviteBox .val").textContent = r.url; $("#inviteBox").classList.remove("hidden");
    $("#inviteShare").classList.toggle("hidden", !navigator.share);
  } catch (e) { fail(e); }
};
$("#inviteCopy").onclick = () => navigator.clipboard.writeText($("#inviteBox .val").textContent).then(() => toast("Enlace copiado.", "ok")).catch(() => toast("No se pudo copiar. Mantén pulsado el enlace.", "err"));
$("#inviteShare").onclick = () => navigator.share({ title: "Conecta tu cuenta de Kick", url: $("#inviteBox .val").textContent }).catch(() => {});

// ---------------- actualizaciones ----------------
const MODE_HELP = {
  auto: "Descarga e instala sola las versiones nuevas cuando no hay sesiones activas.",
  ask: "Te avisa cuando hay una versión nueva y tú decides cuándo instalarla.",
  off: "No comprueba nada por su cuenta. Puedes buscar a mano cuando quieras.",
};

async function saveUpdateSettings(patch) {
  const u = last?.update; if (!u) return;
  const body = { mode: u.mode, beta: u.beta, interval_hours: u.interval_hours, ...patch };
  try { last.update = await api("PUT", "/api/settings/update", body); renderUpdates(last.update); toast("Ajustes guardados.", "ok"); }
  catch (e) { fail(e); }
}
for (const b of $$("#updMode button")) b.onclick = () => saveUpdateSettings({ mode: b.dataset.mode });
$("#updInterval").onchange = (ev) => saveUpdateSettings({ interval_hours: Number(ev.target.value) });
$("#updBeta").onchange = (ev) => saveUpdateSettings({ beta: ev.target.checked });
$("#updCheck").onclick = async () => {
  const b = $("#updCheck"); b.disabled = true;
  try {
    const u = await api("POST", "/api/update/check");
    if (last) last.update = u;
    renderUpdates(u);
    if (u.error) toast(u.error, "err");
    else toast(u.available ? `Hay una versión nueva: ${u.latest}` : "Ya tienes la última versión.", u.available ? "info" : "ok");
  } catch (e) { fail(e); } finally { b.disabled = false; }
};
$("#updApply").onclick = () => updateNow();

async function updateNow() {
  const u = last?.update; if (!u || !u.available) return;
  try {
    if (u.kind !== "git" && !u.ready) {
      await api("POST", "/api/update/download");
      toast("Descargando la actualización...", "info");
      wantApply = true; refresh(); return;
    }
    await applyUpdate(false);
  } catch (e) { fail(e); }
}

let wantApply = false;
async function applyUpdate(stop) {
  try {
    await api("POST", "/api/update/apply", { stop_sessions: stop });
    wantApply = false;
    toast("Instalando la actualización. Messages AI se reiniciará solo.", "info");
    offline = true; $("#offlineBanner").classList.remove("hidden");
  } catch (e) {
    if (e.status === 409) {
      wantApply = false;
      if (confirm("Hay sesiones activas. ¿Detenerlas y actualizar ahora?")) return applyUpdate(true);
      return;
    }
    wantApply = false; fail(e);
  }
}

function renderUpdates(u) {
  const dot = $("#updDot");
  if (!u) {
    $("#updSummary").textContent = "Las actualizaciones están desactivadas en esta copia.";
    for (const n of ["#updCheck", "#updApply", "#updLink"]) $(n).classList.add("hidden");
    dot.classList.add("hidden"); return;
  }
  for (const b of $$("#updMode button")) b.classList.toggle("on", b.dataset.mode === u.mode);
  $("#updModeHelp").textContent = MODE_HELP[u.mode] || "";
  if (document.activeElement !== $("#updInterval")) {
    const sel = $("#updInterval"), val = String(u.interval_hours);
    if (![...sel.options].some(o => o.value === val)) { const o = el("option", "", `${val} horas`); o.value = val; sel.append(o); }
    sel.value = val;
  }
  $("#updBeta").checked = !!u.beta;
  const checked = u.checked_at ? ` Última comprobación: ${timeStr(u.checked_at)}.` : "";
  $("#updSummary").textContent = u.available
    ? `Versión nueva disponible: ${u.latest}${u.prerelease ? " (beta)" : ""}. Tienes la v${u.current}.`
    : `Tienes la v${u.current}, la más reciente.${checked}`;
  dot.classList.toggle("hidden", !u.available);
  const apply = $("#updApply");
  apply.classList.toggle("hidden", !u.available);
  apply.disabled = ["downloading", "verifying", "applying"].includes(u.phase);
  apply.lastChild.textContent = u.kind === "git" ? "Actualizar (git pull)" : u.ready ? "Instalar y reiniciar" : "Actualizar ahora";
  const link = $("#updLink");
  link.classList.toggle("hidden", !(u.url && /^https:\/\/github\.com\//.test(u.url)));
  if (/^https:\/\/github\.com\//.test(u.url || "")) link.href = u.url;
  const prog = $("#updProgress");
  prog.classList.toggle("hidden", u.phase !== "downloading");
  $("span", prog).style.width = Math.round((u.progress || 0) * 100) + "%";
  const status = { downloading: `Descargando... ${Math.round((u.progress || 0) * 100)} %`, verifying: "Comprobando la descarga (SHA-256)...",
    ready: "Descargada y verificada. Lista para instalar.", applying: "Instalando..." }[u.phase] || "";
  const st = $("#updStatus");
  st.className = u.error ? "wide err-text" : "wide muted";
  st.textContent = u.error || (u.checking ? "Buscando actualizaciones..." : status);
  const notes = $("#updNotes");
  notes.classList.toggle("hidden", !(u.available && u.notes));
  $("pre", notes).textContent = u.notes || "";
  if (wantApply && u.ready) { wantApply = false; applyUpdate(false); }
  if (wantApply && u.phase === "error") wantApply = false;
  renderUpdateBanner(u);
  renderResult(u.last_result);
}

function renderUpdateBanner(u) {
  const box = $("#updateBanner");
  const visible = u.available && u.mode !== "auto" && localStorage.getItem("dismissedUpdate") !== u.latest;
  box.classList.toggle("hidden", !visible);
  if (!visible || box.dataset.latest === u.latest) return;
  box.dataset.latest = u.latest; box.replaceChildren();
  const actions = el("div", "actions");
  actions.append(
    button("Actualizar ahora", "primary small", () => { show("settings"); updateNow(); }, "download"),
    button("Más tarde", "ghost small", () => { localStorage.setItem("dismissedUpdate", u.latest); box.classList.add("hidden"); }),
    button("Ver cambios", "small", () => show("settings")),
  );
  box.append(icon("download"), el("span", "", `Hay una versión nueva de Messages AI: ${u.latest}. Tienes la v${u.current}.`), actions);
}

function renderResult(r) {
  const box = $("#resultBanner");
  const visible = !!r && String(r.at) !== localStorage.getItem("dismissedResult");
  box.classList.toggle("hidden", !visible);
  if (!visible || box.dataset.at === String(r.at)) return;
  box.dataset.at = String(r.at); box.replaceChildren();
  const ok = r.result === "ok";
  box.className = "banner " + (ok ? "success" : "danger");
  const msg = ok ? `Actualizado a la v${String(r.version).replace(/^v/, "")}.`
    : (r.error || "La actualización no se pudo completar. Sigues en la versión anterior.");
  box.append(icon(ok ? "check" : "alert"), el("span", "", msg),
    button("Cerrar", "ghost small", () => { localStorage.setItem("dismissedResult", String(r.at)); box.classList.add("hidden"); }, "x"));
}

// La web no se actualiza sola: se avisa y se dice cómo hacerlo en Railway
function renderWebUpdate(w) {
  const box = $("#updateBanner"), show = !!w?.available && localStorage.getItem("dismissedUpdate") !== w.latest;
  box.classList.toggle("hidden", !show);
  if (!show || box.dataset.latest === w.latest) return;
  box.dataset.latest = w.latest; box.replaceChildren();
  const actions = el("div", "actions");
  const link = (text, href, cls) => { const a = el("a", "btn small " + cls, text); a.href = href; a.target = "_blank"; a.rel = "noopener"; return a; };
  if (w.deploy_url) actions.append(link("Abrir Railway", w.deploy_url, "primary"));
  if (/^https:\/\/github\.com\//.test(w.notes_url)) actions.append(link("Ver cambios", w.notes_url, ""));
  actions.append(button("Más tarde", "ghost small", () => { localStorage.setItem("dismissedUpdate", w.latest); box.classList.add("hidden"); }));
  const how = w.deploy_url ? " En Railway pulsa la lupa de arriba, escribe «Deploy latest commit» y pulsa Intro." : " Vuelve a desplegarla en tu servidor.";
  box.append(icon("download"), el("span", "", `Hay una versión nueva: ${w.latest}.${how}`), actions);
}

// ---------------- avisos por Discord ----------------
const NOTIFY_HELP = {
  channel: "El bot debe estar en ese servidor y poder escribir en el canal. Para el ID: en Discord, Ajustes, Avanzado, activa el modo desarrollador; luego clic derecho en el canal y «Copiar ID».",
  dm: "Comparte un servidor con el bot y permite sus mensajes privados. Tu ID: con el modo desarrollador activado, clic derecho en tu nombre y «Copiar ID de usuario».",
  webhook: "En Discord: editar canal, Integraciones, Webhooks, copiar URL. Solo sirve para escribir en ese canal, así que es más seguro que el token del bot.",
};
const nForm = $("#notifyForm");
function syncNotify() {
  const hook = nForm.kind.value === "webhook", saved = last?.notify;
  const keep = saved?.enabled && (saved.kind === "webhook") === hook;
  $(".n-secret", nForm).textContent = hook ? "URL del webhook" : "Token del bot";
  $(".n-target", nForm).classList.toggle("hidden", hook);
  $(".n-target span", nForm).textContent = nForm.kind.value === "dm" ? "Tu ID de usuario" : "ID del canal";
  $(".n-help", nForm).textContent = NOTIFY_HELP[nForm.kind.value];
  nForm.secret.placeholder = keep ? "Vacío: conservar el actual" : "";
}
nForm.kind.onchange = syncNotify;
nForm.addEventListener("input", () => { nForm.dataset.dirty = "1"; });
nForm.onsubmit = async (ev) => {
  ev.preventDefault();
  const b = $("[type=submit]", nForm); b.disabled = true;
  try {
    await api("PUT", "/api/notify", readForm(nForm));
    nForm.secret.value = ""; nForm.dataset.dirty = "";
    toast("Avisos activados. Mira Discord: te llegó un mensaje.", "ok"); refresh();
  } catch (e) { fail(e); } finally { b.disabled = false; }
};
busyBtn($(".n-test", nForm), async () => { await api("POST", "/api/notify/test"); toast("Mensaje enviado.", "ok"); });
busyBtn($(".n-off", nForm), async () => {
  if (!confirm("¿Quitar los avisos? Se borra el acceso a Discord guardado aquí.")) return;
  await api("DELETE", "/api/notify"); nForm.dataset.dirty = ""; toast("Avisos quitados.", "ok");
});

function renderExtras(data) {
  const n = data.notify, c = data.chat;
  if (!nForm.dataset.dirty) { nForm.kind.value = n.kind; nForm.target.value = n.target; }
  syncNotify();
  for (const q of [".n-test", ".n-off"]) $(q, nForm).classList.toggle("hidden", !n.enabled);
  const st = $(".n-status", nForm);
  st.className = "wide small n-status " + (n.error ? "err-text" : "ok-text");
  st.textContent = !n.enabled ? "" : n.error ? `Último aviso sin enviar: ${n.error}` : "Activados.";
  if (c) {
    $("#chatUrl").textContent = c.url;
    const cs = $("#chatStatus");
    cs.className = "small " + (c.error ? "err-text" : c.last ? "ok-text" : "muted");
    cs.textContent = c.error || (c.last ? `Funciona. Último mensaje a las ${timeStr(c.last)}.`
      : c.channels ? "Pedido a Kick. Todavía no ha llegado ningún mensaje." : "Se conecta cuando una cuenta comenta en un directo.");
  }
}
$("#chatCopy").onclick = () => copyText($("#chatUrl").textContent, "Dirección copiada");

// ---------------- copia de seguridad ----------------
const bForm = $("#backupForm");
bForm.onsubmit = async (ev) => {
  ev.preventDefault();
  try {
    const d = await api("POST", "/api/backup", { password: bForm.password.value });
    const a = el("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(d)], { type: "application/json" }));
    a.download = `messages-ai-copia-${new Date().toISOString().slice(0, 10)}.json`;
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    bForm.reset(); toast("Copia descargada. Guárdala junto con su contraseña en un sitio seguro.", "ok");
  } catch (e) { fail(e); }
};
$("#restoreBtn").onclick = () => { if (bForm.reportValidity()) $("#restoreFile").click(); };
$("#restoreFile").onchange = async (ev) => {
  const file = ev.target.files[0]; if (!file) return;
  const text = await file.text(); ev.target.value = "";
  if (!confirm("¿Restaurar esta copia? Las cuentas que estén en ella recuperan su configuración de entonces. No se borra ninguna cuenta.")) return;
  try {
    const r = await api("POST", "/api/backup/restore", { password: bForm.password.value, data: text });
    bForm.reset(); toast(`Copia restaurada: ${r.accounts} ${r.accounts === 1 ? "cuenta" : "cuentas"}.`, "ok");
    setTimeout(() => location.reload(), 1500);
  } catch (e) { fail(e); }
};

// ---------------- render general ----------------
function render(data) {
  last = data;
  if (bootVersion && data.version !== bootVersion) { location.reload(); return; }
  bootVersion = bootVersion || data.version;
  const st = data.setup;
  $("#kickWarn").classList.toggle("hidden", st.kick_ready);
  $("#stepAI").classList.toggle("done", st.ai_ready);
  $("#stepKick").classList.toggle("done", data.accounts.length > 0);
  if (isWeb()) { $("#kickConnect").href = "/login"; $("#kickConnect").removeAttribute("target"); }
  $("#aiDot").classList.toggle("hidden", st.ai_ready);
  const keys = data.pool && data.pool.size > 1 ? ` · ${data.pool.size} keys${data.pool.auto ? "" : " (solo principal)"}` : "";
  $("#aiChip").textContent = st.ai_ready ? `${data.provider} · ${data.model}${keys}` : "IA sin configurar";
  if (view === "ai" && setupInfo) loadPool();
  $("#aiChip").className = "chip mono" + (st.ai_ready ? "" : " warn");
  $("#spend").textContent = `Hoy $${data.cost_today_total.toFixed(3)} / $${data.global_daily_budget_usd}`;
  document.documentElement.dataset.activa = data.accounts.some(a => a.running && a.state !== "paused") ? "1" : "0";  // mueve el fondo
  $("#panicBanner").classList.toggle("hidden", !data.panic);
  $("#verChip").textContent = "v" + data.version;
  renderSync(data.google);
  renderWeb(data.web);
  if (isWeb()) renderAccess(data.web.access);
  renderUpdates(data.update);
  if (isWeb()) renderWebUpdate(data.web_update);
  renderExtras(data);

  const seen = new Set();
  for (const a of data.accounts) {
    const id = a.account.id; seen.add(id);
    const rec = accounts.get(id) || makeAccount(a);
    renderAccount(a, rec, data);
  }
  for (const [id, rec] of accounts) if (!seen.has(id)) { rec.nav.remove(); rec.view.remove(); accounts.delete(id); }
  const cur = $(".view:not(.hidden)");
  if (!cur || (view.startsWith("acc-") && !accounts.has(Number(view.slice(4))))) show(view);
}

async function refresh() {
  let data;
  try { data = await api("GET", "/api/status"); } catch (e) {
    if (!e.status) { offline = true; $("#offlineBanner").classList.remove("hidden"); }
    return;
  }
  if (offline) { offline = false; $("#offlineBanner").classList.add("hidden"); }
  try { render(data); } catch (e) { console.error(e); }
}

$("#exitApp").onclick = async () => {
  if (!confirm("¿Cerrar Messages AI? Se detienen todas las cuentas.")) return;
  try { await api("POST", "/api/exit"); toast("Messages AI se ha cerrado. Ábrelo de nuevo cuando quieras.", "ok"); } catch (e) { fail(e); }
};
$("#panicBtn").onclick = async () => { await api("POST", "/api/panic").catch(fail); toast("Pánico: todas las sesiones detenidas.", "err"); refresh(); };
$("#clearPanic").onclick = async () => { await api("POST", "/api/panic/clear").catch(fail); refresh(); };
document.addEventListener("keydown", (e) => { if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "x") $("#panicBtn").click(); });

refresh().then(() => show(view));
setInterval(refresh, 2500);
