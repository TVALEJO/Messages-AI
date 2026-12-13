"use strict";
const $ = (s, el = document) => el.querySelector(s);
const cards = new Map(); // account_id -> {el, filled, pendKey}
const STATE_TXT = { stopped: "Detenida", starting: "Iniciando", running: "Activa", paused: "Pausada", error: "Error" };

async function api(method, url, body) {
  const res = await fetch(url, {
    method, headers: { "Content-Type": "application/json", "X-KC": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

function fillForm(form, cfg) {
  for (const [k, v] of Object.entries(cfg)) {
    const input = form.elements[k];
    if (!input) continue;
    if (input.type === "checkbox") input.checked = !!v; else input.value = v;
  }
}

function readForm(form) {
  const out = {};
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.type === "checkbox") out[el.name] = el.checked;
    else if (el.type === "number") out[el.name] = Number(el.value);
    else out[el.name] = el.value;
  }
  return out;
}

function stat(label, value) {
  const d = document.createElement("div"); d.className = "stat";
  const b = document.createElement("b"); b.textContent = value;
  d.append(b, document.createTextNode(label)); return d;
}

function makeCard(a) {
  const el = $("#cardTpl").content.firstElementChild.cloneNode(true);
  const id = a.account.id;
  const act = (path) => async () => {
    try { await api("POST", `/api/accounts/${id}/${path}`); refresh(); } catch (e) { alert(e.message); }
  };
  $(".start", el).onclick = act("start");
  $(".stop", el).onclick = act("stop");
  $(".pause", el).onclick = () => act($(".pause", el).dataset.paused === "1" ? "resume" : "pause")();
  $(".remove", el).onclick = async () => {
    if (!confirm(`¿Desconectar y borrar la cuenta ${a.account.username}? Se revoca su token.`)) return;
    await api("DELETE", `/api/accounts/${id}`).catch(e => alert(e.message)); refresh();
  };
  $(".label", el).onchange = (ev) => api("PUT", `/api/accounts/${id}/label`, { label: ev.target.value });
  $("form.cfg", el).onsubmit = async (ev) => {
    ev.preventDefault();
    const saved = $(".saved", el);
    try {
      const r = await api("PUT", `/api/accounts/${id}/config`, readForm(ev.target));
      saved.textContent = r.restarted ? "Guardado (sesión reiniciada)" : "Guardado ✓";
    } catch (e) { saved.textContent = "Error: " + e.message; }
    setTimeout(() => (saved.textContent = ""), 5000);
  };
  $("details.hist", el).ontoggle = (ev) => ev.target.open && loadHistory(id, el);
  return el;
}

async function loadHistory(id, el) {
  const rows = await api("GET", `/api/accounts/${id}/log`);
  const ul = $(".history", el); ul.replaceChildren();
  for (const r of rows) {
    const li = document.createElement("li"); li.className = "st-" + r.status;
    const t = new Date(r.created_at * 1000).toLocaleTimeString();
    li.textContent = `${t} [${r.status}] ${r.text || ""} ${r.detail ? "· " + r.detail : ""}`;
    ul.append(li);
  }
}

function renderPending(a, el) {
  const box = $(".pending", el); box.replaceChildren();
  for (const p of a.pending) {
    const d = document.createElement("div"); d.className = "pend";
    if (p.frame_b64) { const img = document.createElement("img"); img.src = "data:image/jpeg;base64," + p.frame_b64; d.append(img); }
    const ta = document.createElement("textarea"); ta.value = p.text; ta.rows = 2; ta.maxLength = a.config.max_chars;
    const ok = document.createElement("button"); ok.className = "btn"; ok.textContent = "Enviar";
    const no = document.createElement("button"); no.className = "btn ghost"; no.textContent = "Descartar";
    ok.onclick = () => api("POST", `/api/accounts/${a.account.id}/pending/${p.id}/approve`, { text: ta.value }).then(refresh).catch(e => alert(e.message));
    no.onclick = () => api("POST", `/api/accounts/${a.account.id}/pending/${p.id}/reject`).then(refresh);
    const row = document.createElement("div"); row.className = "row"; row.append(ok, no);
    d.append(ta, row); box.append(d);
  }
}

function renderUpdate(u) {
  const box = $("#updateBanner");
  const show = !!(u && u.available && localStorage.getItem("dismissedUpdate") !== u.latest);
  box.classList.toggle("hidden", !show);
  if (!show || box.dataset.latest === u.latest) return;
  box.dataset.latest = u.latest;
  box.replaceChildren();
  const txt = document.createElement("span");
  txt.textContent = `Hay una versión nueva de Messages AI: ${u.latest} (tienes v${u.current}). `;
  const link = document.createElement("a");
  link.className = "btn"; link.target = "_blank"; link.rel = "noopener"; link.textContent = "Descargar";
  if (/^https:\/\/github\.com\//.test(u.url)) link.href = u.url; // solo enlaces a GitHub
  const close = document.createElement("button");
  close.className = "btn ghost"; close.textContent = "Ocultar";
  close.onclick = () => { localStorage.setItem("dismissedUpdate", u.latest); box.classList.add("hidden"); };
  box.append(txt, link, document.createTextNode(" "), close);
}

// ---------------- Configuración (Kick + IA) ----------------
let setupInfo = null, setupForced = false;

async function loadSetup() {
  setupInfo = await api("GET", "/api/setup");
  const f = $("#aiForm");
  const opt = (v, t) => { const o = document.createElement("option"); o.value = v; o.textContent = t; return o; };
  f.provider.replaceChildren(...setupInfo.providers.map(p => opt(p.name, p.label)));
  f.transcriber.replaceChildren(...setupInfo.transcribers.map(t => opt(t.name, t.label)));
  f.provider.value = setupInfo.ai.provider; f.transcriber.value = setupInfo.ai.transcriber;
  f.model.value = setupInfo.ai.model; f.base_url.value = setupInfo.ai.base_url;
  f.api_key.placeholder = setupInfo.ai.has_key ? "guardada ✓ (deja vacío para conservarla)" : "pega tu key";
  syncAiForm();
}

function syncAiForm() {
  const f = $("#aiForm"), p = setupInfo.providers.find(x => x.name === f.provider.value) || {};
  f.model.placeholder = p.default_model ? `${p.default_model} (por defecto)` : "nombre del modelo (míralo en la web del proveedor)";
  $(".baseurl", f).classList.toggle("hidden", f.provider.value !== "custom");
  $(".tkey", f).classList.toggle("hidden", ["local", "none"].includes(f.transcriber.value));
  f.api_key.required = !p.local && !setupInfo.ai.has_key;
}

function renderSetup(st, accounts) {
  const need = !st.kick_ready || !st.ai_ready || !accounts;
  $("#setup").classList.toggle("hidden", !(need || setupForced));
  $("#kickWarn").classList.toggle("hidden", st.kick_ready);
  $("#stepKick .ok").textContent = accounts ? `✓ ${accounts} cuenta(s) conectada(s)` : "";
  $("#stepAI").classList.toggle("done", st.ai_ready);
  if (need && !setupInfo) loadSetup().catch(() => {});
}

$("#setupBtn").onclick = async () => { setupForced = !setupForced; if (setupForced) await loadSetup(); refresh(); };
// Detección automática: al pegar la key se averigua el proveedor, se valida y se elige el modelo
let detectTimer = null, detectSeq = 0;

async function detectAI(body, autosave) {
  const f = $("#aiForm"), out = $(".detect", f), seq = ++detectSeq;
  out.className = "detect wide muted"; out.textContent = "Comprobando la key…";
  try {
    const r = await api("POST", "/api/setup/detect", body);
    if (seq !== detectSeq) return;
    f.provider.value = r.provider; syncAiForm();
    $("#modelList").replaceChildren(...r.models.map(m => { const o = document.createElement("option"); o.value = m; return o; }));
    f.model.value = r.model;
    out.className = "detect wide ok-text";
    out.textContent = `✓ ${r.label} · ${r.models.length} modelos disponibles · elegido: ${r.model} (puedes cambiarlo)`;
    if (autosave) await saveAI(f, true);
  } catch (e) {
    if (seq !== detectSeq) return;
    out.className = "detect wide err-text"; out.textContent = "✗ " + e.message;
  }
}

function scheduleDetect(ev, delay) {
  clearTimeout(detectTimer);
  const key = $("#aiForm").api_key.value.trim();
  if (key.length >= 20) detectTimer = setTimeout(() => detectAI({ api_key: key }, true), delay);
}
// input (teclear), paste (pegar), change/blur (autocompletado o gestor de contraseñas)
for (const evName of ["input", "change"]) $("#aiForm").api_key.addEventListener(evName, (ev) => scheduleDetect(ev, 500));
$("#aiForm").api_key.addEventListener("paste", (ev) => setTimeout(() => scheduleDetect(ev, 50), 0));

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
    saved.textContent = `${auto ? "Guardado automáticamente" : "Guardado"} ✓ ${r.provider} · ${r.model}`;
    form.api_key.value = ""; form.transcribe_api_key.value = "";
    setupForced = false; await loadSetup(); refresh();
  } catch (e) { saved.textContent = "Error: " + e.message; }
}

$("#aiForm").onsubmit = (ev) => { ev.preventDefault(); saveAI(ev.target, false); };

function renderGoogle(g) {
  $("#googleBox").classList.toggle("hidden", !g.available);
  $("#googleHint").classList.toggle("hidden", !g.available || g.linked);
  $("#googleLogin").classList.toggle("hidden", g.linked);
  for (const id of ["#googleUser", "#googleSync", "#googleLogout"]) $(id).classList.toggle("hidden", !g.linked);
  if (g.linked) {
    const when = g.last_sync ? new Date(g.last_sync * 1000).toLocaleTimeString() : "pendiente";
    $("#googleUser").textContent = `☁ ${g.email} · ${g.error ? "error: " + g.error : "sincronizado " + when}`;
  }
}

$("#googleSync").onclick = () => api("POST", "/api/google/sync").then(refresh).catch(e => alert(e.message));
$("#googleLogout").onclick = async () => {
  if (!confirm("¿Dejar de sincronizar este PC con Google? Lo guardado en este PC y en tu Drive no se borra.")) return;
  await api("POST", "/api/google/logout").catch(e => alert(e.message)); refresh();
};

function render(data) {
  if (data.setup) renderSetup(data.setup, data.accounts.length);
  if (data.google) renderGoogle(data.google);
  $("#panicBanner").classList.toggle("hidden", !data.panic);
  renderUpdate(data.update);
  $("#globals").textContent =
    `v${data.version} · IA: ${data.provider} · ${data.model} · Transcripción: ${data.transcriber} · Gasto hoy: $${data.cost_today_total.toFixed(3)} / $${data.global_daily_budget_usd} · ` +
    `Intervalo mínimo global: ${data.min_interval_floor}s · Tope: ${data.max_per_hour_cap}/h`;
  const main = $("#accounts");
  if (!data.accounts.length) {
    main.innerHTML = '<p class="muted">No hay cuentas todavía. Pulsa «Conectar con Kick» e inicia sesión.</p>';
    cards.clear(); return;
  }
  main.querySelector("p.muted")?.remove();
  const seen = new Set();
  for (const a of data.accounts) {
    const id = a.account.id; seen.add(id);
    let c = cards.get(id);
    if (!c) { c = { el: makeCard(a), filled: false }; cards.set(id, c); main.append(c.el); }
    const el = c.el;
    if (!c.filled) { fillForm($("form.cfg", el), a.config); $(".label", el).value = a.account.label; c.filled = true; }
    $(".username", el).textContent = a.account.username;
    $(".dot", el).className = "dot " + a.state;
    $(".detail", el).textContent = `${STATE_TXT[a.state] || a.state}${a.detail ? " · " + a.detail : ""}` +
      (a.is_live === false ? " · offline" : a.is_live ? " · 🔴 en directo" : "");
    $(".next", el).textContent = a.running && a.next_run_in ? `(próximo ciclo en ${a.next_run_in}s)` : "";
    const err = $(".error", el); err.textContent = a.last_error; err.classList.toggle("hidden", !a.last_error);
    $(".start", el).disabled = a.running || data.panic;
    $(".stop", el).disabled = !a.running;
    const pb = $(".pause", el); pb.disabled = !a.running;
    pb.textContent = a.state === "paused" ? "Reanudar" : "Pausar"; pb.dataset.paused = a.state === "paused" ? "1" : "0";
    $(".stats", el).replaceChildren(
      stat("enviados última hora", `${a.sent_last_hour} / ${Math.min(a.config.max_per_hour, data.max_per_hour_cap)}`),
      stat("gasto hoy", `$${a.cost_today.toFixed(3)} / $${a.config.daily_budget_usd}`),
      stat(a.estimate.price_known ? "estimado por hora" : "estimado por hora (precio aproximado: define AI_PRICE_*)", `$${a.estimate.usd_per_hour}`),
      stat("coste por comentario", `$${a.estimate.usd_per_call}`),
    );
    $(".transcript", el).textContent = a.last_transcript || "—";
    const pendKey = a.pending.map(p => p.id).join(",");
    if (c.pendKey !== pendKey) { renderPending(a, el); c.pendKey = pendKey; }
  }
  for (const [id, c] of cards) if (!seen.has(id)) { c.el.remove(); cards.delete(id); }
}

async function refresh() {
  try { render(await api("GET", "/api/status")); } catch (e) { $("#globals").textContent = "Sin conexión con el servidor local"; }
}

$("#panicBtn").onclick = async () => { await api("POST", "/api/panic"); refresh(); };
$("#clearPanic").onclick = async () => { await api("POST", "/api/panic/clear"); refresh(); };
$("#copyLogin").onclick = async () => {
  await navigator.clipboard.writeText(location.origin + "/login");
  alert("Enlace copiado. Pégalo en una ventana privada para conectar otra cuenta sin cerrar sesión en Kick.");
};
document.addEventListener("keydown", (e) => { if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "x") $("#panicBtn").click(); });
refresh(); setInterval(refresh, 2500);
