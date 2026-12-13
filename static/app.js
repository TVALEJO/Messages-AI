"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const STATE_TXT = { stopped: "Detenida", starting: "Iniciando", running: "Activa", paused: "Pausada", error: "Error" };
const TITLES = { welcome: "Inicio", ai: "Inteligencia artificial", sync: "Sincronización", settings: "Ajustes" };
const accounts = new Map(); // id -> {nav, view, filled, pendKey}
let last = null, view = localStorage.getItem("view") || "welcome", offline = false, bootVersion = null;

// ---------------- utilidades ----------------
async function api(method, url, body) {
  const res = await fetch(url, {
    method, headers: { "Content-Type": "application/json", "X-KC": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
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
  if (name === "ai" && !setupInfo) loadSetup().catch(fail);
  window.scrollTo({ top: 0 });
}
for (const n of $$(".nav-item[data-view]")) n.onclick = () => show(n.dataset.view);
document.addEventListener("click", (ev) => { const g = ev.target.closest("[data-go]"); if (g) show(g.dataset.go); });
$("#verChip").onclick = () => show("settings");

// ---------------- cuentas ----------------
async function loginPrivate() {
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
    if (!confirm(`¿Eliminar la cuenta ${a.account.username} de Messages AI? Se revoca su acceso y se borra su configuración.`)) return;
    try { await api("DELETE", `/api/accounts/${id}`); toast("Cuenta eliminada.", "ok"); show("welcome"); refresh(); } catch (e) { fail(e); }
  };
  $(".label-input", v).onchange = (ev) =>
    api("PUT", `/api/accounts/${id}/label`, { label: ev.target.value }).then(refresh).catch(fail);
  $("form.cfg", v).onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      const r = await api("PUT", `/api/accounts/${id}/config`, readForm(ev.target));
      flash($(".saved", v), r.restarted ? "Guardado. Sesión reiniciada." : "Guardado.");
    } catch (e) { flash($(".saved", v), "Error: " + e.message); }
  };
  $(".load-hist", v).onclick = () => loadHistory(id, v);
  $("#accList").append(nav); $("#accountViews").append(v);
  const rec = { nav, view: v, filled: false, pendKey: null };
  accounts.set(id, rec); loadHistory(id, v);
  return rec;
}

async function loadHistory(id, v) {
  try {
    const rows = await api("GET", `/api/accounts/${id}/log`);
    const ul = $(".history", v); ul.replaceChildren();
    for (const r of rows) {
      const li = el("li", "st-" + r.status);
      const t = el("time", "", timeStr(r.created_at));
      li.append(t, el("span", "st", r.status), el("span", "txt", `${r.text || ""}${r.detail ? " · " + r.detail : ""}`));
      ul.append(li);
    }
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
  if (!rec.filled) { fillForm($("form.cfg", v), a.config); $(".label-input", v).value = acc.label || ""; rec.filled = true; }
  for (const av of [$(".avatar", v), $(".avatar", nav)]) av.textContent = initial(acc.username);
  $(".username", v).textContent = acc.username;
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
  $(".start", v).disabled = a.running || data.panic || !a.logged_in;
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
  $(".transcript", v).textContent = a.last_transcript || "Todavía nada.";
  $(".pending-card", v).classList.toggle("hidden", !a.pending.length);
  const pendKey = a.pending.map(p => p.id).join(",");
  if (rec.pendKey !== pendKey) { renderPending(a, v); rec.pendKey = pendKey; }
}

// ---------------- inteligencia artificial ----------------
let setupInfo = null;

async function loadSetup() {
  setupInfo = await api("GET", "/api/setup");
  const f = $("#aiForm");
  const opt = (val, t) => { const o = el("option", "", t); o.value = val; return o; };
  f.provider.replaceChildren(...setupInfo.providers.map(p => opt(p.name, p.label)));
  f.transcriber.replaceChildren(...setupInfo.transcribers.map(t => opt(t.name, t.label)));
  f.provider.value = setupInfo.ai.provider; f.transcriber.value = setupInfo.ai.transcriber;
  f.model.value = setupInfo.ai.model; f.base_url.value = setupInfo.ai.base_url;
  f.api_key.placeholder = setupInfo.ai.has_key ? "Guardada. Déjala vacía para conservarla o pega otra."
    : "Pega aquí tu key de Claude, OpenAI, Gemini, Groq, OpenRouter...";
  $("#aiCurrent").textContent = setupInfo.ai_ready ? `En uso: ${providerLabel(setupInfo.ai.provider)} · ${setupInfo.ai.model || "modelo por defecto"}`
    : "Pega tu API key: detecto el proveedor y elijo el modelo.";
  syncAiForm();
}

const providerLabel = (name) => (setupInfo?.providers.find(p => p.name === name) || {}).label || name;

function syncAiForm() {
  const f = $("#aiForm"), p = setupInfo.providers.find(x => x.name === f.provider.value) || {};
  f.model.placeholder = p.default_model ? `${p.default_model} (por defecto)` : "Se rellena solo al detectar la key";
  $(".baseurl", f).classList.toggle("hidden", f.provider.value !== "custom");
  $(".tkey", f).classList.toggle("hidden", ["local", "none"].includes(f.transcriber.value));
}

let detectTimer = null, detectSeq = 0;
async function detectAI(body, autosave) {
  if (!setupInfo) await loadSetup();
  const f = $("#aiForm"), out = $(".detect", f), seq = ++detectSeq;
  out.className = "detect wide muted"; out.textContent = "Comprobando la key...";
  try {
    const r = await api("POST", "/api/setup/detect", body);
    if (seq !== detectSeq) return;
    f.provider.value = r.provider; syncAiForm();
    $("#modelList").replaceChildren(...r.models.map(m => { const o = el("option"); o.value = m; return o; }));
    f.model.value = r.model;
    out.className = "detect wide ok-text";
    out.textContent = `${r.label} detectado · ${r.models.length} modelos · elegido: ${r.model}. Puedes cambiarlo.`;
    if (autosave) await saveAI(f, true);
  } catch (e) {
    if (seq !== detectSeq) return;
    out.className = "detect wide err-text"; out.textContent = e.message;
  }
}

function scheduleDetect(delay) {
  clearTimeout(detectTimer);
  const key = $("#aiForm").api_key.value.trim();
  if (key.length >= 20) detectTimer = setTimeout(() => detectAI({ api_key: key }, true), delay);
}
for (const evName of ["input", "change"]) $("#aiForm").api_key.addEventListener(evName, () => scheduleDetect(500));
$("#aiForm").api_key.addEventListener("paste", () => setTimeout(() => scheduleDetect(50), 0));
$("#detectBtn").onclick = () => {
  const f = $("#aiForm"), key = f.api_key.value.trim();
  if (key) return detectAI({ api_key: key }, true);
  detectAI({ api_key: "", provider: f.provider.value, base_url: f.base_url.value }, false);
};

$("#aiForm").onchange = (ev) => {
  if (!["provider", "transcriber"].includes(ev.target.name)) return;
  syncAiForm();
  if (ev.target.name !== "provider") return;
  const f = ev.target.form, p = setupInfo.providers.find(x => x.name === f.provider.value) || {};
  const key = f.api_key.value.trim();
  if (p.local || key || (setupInfo.ai.has_key && setupInfo.ai.provider === f.provider.value))
    detectAI({ api_key: key, provider: f.provider.value, base_url: f.base_url.value }, false);
};

async function saveAI(form, auto) {
  const saved = $("#aiForm .saved");
  try {
    const r = await api("PUT", "/api/setup/ai", readForm(form));
    flash(saved, `${auto ? "Guardado automáticamente" : "Guardado"}: ${r.provider} · ${r.model}`);
    toast(`IA lista: ${r.provider} · ${r.model}`, "ok");
    form.api_key.value = ""; form.transcribe_api_key.value = "";
    await loadSetup(); refresh();
  } catch (e) { flash(saved, "Error: " + e.message); }
}
$("#aiForm").onsubmit = (ev) => { ev.preventDefault(); saveAI(ev.target, false); };

// ---------------- sincronización ----------------
function renderSync(g) {
  $("#navSync").classList.toggle("hidden", !g.available);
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

// ---------------- render general ----------------
function render(data) {
  last = data;
  if (bootVersion && data.version !== bootVersion) { location.reload(); return; }
  bootVersion = bootVersion || data.version;
  const st = data.setup;
  $("#kickWarn").classList.toggle("hidden", st.kick_ready);
  $("#stepAI").classList.toggle("done", st.ai_ready);
  $("#stepKick").classList.toggle("done", data.accounts.length > 0);
  $("#aiDot").classList.toggle("hidden", st.ai_ready);
  $("#aiChip").textContent = st.ai_ready ? `${data.provider} · ${data.model}` : "IA sin configurar";
  $("#aiChip").className = "chip mono" + (st.ai_ready ? "" : " warn");
  $("#spend").textContent = `Hoy $${data.cost_today_total.toFixed(3)} / $${data.global_daily_budget_usd}`;
  $("#panicBanner").classList.toggle("hidden", !data.panic);
  $("#verChip").textContent = "v" + data.version;
  renderSync(data.google);
  renderUpdates(data.update);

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

$("#panicBtn").onclick = async () => { await api("POST", "/api/panic").catch(fail); toast("Pánico: todas las sesiones detenidas.", "err"); refresh(); };
$("#clearPanic").onclick = async () => { await api("POST", "/api/panic/clear").catch(fail); refresh(); };
document.addEventListener("keydown", (e) => { if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "x") $("#panicBtn").click(); });

refresh().then(() => show(view));
setInterval(refresh, 2500);
