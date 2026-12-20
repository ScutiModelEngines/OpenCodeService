// Admin page. Plain JS, relative URLs only (the ServiceHub proxy breaks absolute ones).
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const TIERS = ["light", "standard", "heavy", "extreme"];
const ICONS = {
  playground: '<path d="M5 4l14 8-14 8z"/>',
  keys: '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>',
  models: '<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="8" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="10" cy="18" r="2"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>',
};
const PAGES = [["playground", "Playground"], ["keys", "API keys"], ["models", "Models and tiers"], ["settings", "Settings"]];
let pollTimer = null;

async function api(path, method = "GET", body) {
  const res = await fetch("api/" + path, { method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== "login") showAuth(false);
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function toast(text) {
  const t = $("toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.remove("show"), 2600);
}

// A button that starts work keeps its size: the label stays in layout, one spinner sits on top.
async function busy(btn, work) {
  btn.classList.add("busy");
  btn.disabled = true;
  try { return await work(); } catch (e) { toast(e.message); return false; } finally { btn.classList.remove("busy"); btn.disabled = false; }
}

// ---- theme ----
function theme() {
  const order = ["", "light", "dark"], next = order[(order.indexOf(localStorage.theme || "") + 1) % 3];
  const apply = () => { localStorage.theme = next; document.documentElement.className = next; toast("Theme: " + (next || "system")); };
  document.startViewTransition ? document.startViewTransition(apply) : apply();
}
document.documentElement.className = localStorage.theme || "";
$("theme").onclick = $("theme2").onclick = theme;

// ---- dialogs: primary button focused; destructive confirms focus Cancel; field dialogs focus the field ----
// navigator.clipboard exists only on https/localhost; the hub or a LAN http page needs the execCommand path.
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  const t = document.createElement("textarea");
  t.value = text;
  t.style.cssText = "position:fixed;opacity:0";
  ($("dlg").open ? $("dlg") : document.body).appendChild(t); // inside the modal, or focus is trapped out of it
  t.select();
  const ok = document.execCommand("copy");
  t.remove();
  if (!ok) throw new Error("copy failed");
}

function dialog(html, onSubmit) {
  const d = $("dlg");
  d.innerHTML = `<form method="dialog">${html}</form>`;
  const form = d.firstElementChild;
  // Cancel is not a submit button, so Enter in a field submits the primary button.
  form.querySelectorAll("[value=cancel]").forEach((b) => { b.type = "button"; b.onclick = () => d.close(); });
  form.onsubmit = async (e) => {
    e.preventDefault();
    const submit = e.submitter || form.querySelector("[value=ok]");
    if (!onSubmit) return d.close();
    const ok = await busy(submit, () => onSubmit(new FormData(form)));
    if (ok !== false) d.close();
  };
  d.showModal();
  return d;
}

// ---- auth ----
function showAuth(setup) {
  $("app").hidden = true;
  $("auth").hidden = false;
  $("code-row").hidden = !setup;
  $("code").required = setup;
  $("pw").autocomplete = setup ? "new-password" : "current-password";
  $("auth-hint").textContent = setup ? "First run. Enter the setup code from the service log, then choose an admin password." : "";
  $("auth-go").firstElementChild.textContent = setup ? "Create password" : "Log in";
  $("auth-form").dataset.setup = setup ? "1" : "";
  $("auth-error").textContent = "";
  (setup ? $("code") : $("pw")).focus();
}
$("auth-form").onsubmit = async (e) => {
  e.preventDefault();
  const setup = e.target.dataset.setup === "1";
  await busy($("auth-go"), async () => {
    try {
      await api(setup ? "setup" : "login", "POST", setup ? { code: $("code").value.trim(), password: $("pw").value } : { password: $("pw").value });
      $("pw").value = "";
      start();
    } catch (err) {
      $("auth-error").textContent = err.message;
      $("pw").setAttribute("aria-invalid", "true");
    }
  });
};

// ---- shell ----
function buildNav() {
  $("rail").innerHTML = '<span class="bar" id="bar"></span>' + PAGES.map(([id, name]) => `<a class="nav" href="#${id}" data-name="${name}"><svg viewBox="0 0 24 24">${ICONS[id]}</svg><span>${name}</span></a>`).join("");
  $("tabs").innerHTML = PAGES.map(([id, name]) => `<a class="tab" href="#${id}"><svg viewBox="0 0 24 24">${ICONS[id]}</svg>${name.split(" ")[0]}</a>`).join("");
  const tip = $("tip");
  $("rail").querySelectorAll(".nav").forEach((a) => {
    const show = () => { if (!$("app").classList.contains("slim")) return; const r = a.getBoundingClientRect(); tip.textContent = a.dataset.name; tip.style.left = r.right + 8 + "px"; tip.style.top = r.top + r.height / 2 + "px"; tip.classList.add("show"); };
    a.onmouseenter = a.onfocus = show;
    a.onmouseleave = a.onblur = () => tip.classList.remove("show");
  });
}
$("collapse").onclick = () => { $("app").classList.toggle("slim"); $("tip").classList.remove("show"); $("collapse").setAttribute("aria-label", $("app").classList.contains("slim") ? "Expand the menu" : "Collapse the menu"); };

const pages = { playground, keys, models, settings };
async function route() {
  clearInterval(pollTimer);
  const id = pages[location.hash.slice(1)] ? location.hash.slice(1) : "playground";
  const name = PAGES.find((p) => p[0] === id)[1];
  document.querySelectorAll(".nav,.tab").forEach((a) => (a.getAttribute("href") === "#" + id ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  const active = $("rail").querySelector('[aria-current="page"]');
  if (active) $("bar").style.transform = `translateY(${active.offsetTop + 8}px)`;
  $("crumbs").innerHTML = `<li>Admin</li><li>${name}</li>`;
  $("mtitle").textContent = name;
  document.title = name + " - OpenCode Admin";
  try { await pages[id]($("view")); } catch (e) { $("view").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
window.onhashchange = route;

async function start() {
  const state = await api("state");
  if (!state.authed) return showAuth(state.setup);
  $("auth").hidden = true;
  $("app").hidden = false;
  buildNav();
  route();
}

// ---- helpers ----
const modelOptions = (models, tiers, sel) => `<optgroup label="Tiers">${TIERS.map((t) => `<option value="${t}"${sel === t ? " selected" : ""}>${t} (${esc((tiers[t] || "").replace("opencode/", ""))})</option>`).join("")}</optgroup>` +
  `<optgroup label="Free models">${models.map((m) => `<option value="${esc(m.id)}"${sel === m.id ? " selected" : ""}>${esc(m.id.replace("opencode/", ""))}</option>`).join("")}</optgroup>`;
const statusBadge = (s) => (s ? `<span class="badge ${s === "ok" ? "ok" : "bad"}">${esc(s)}</span>` : '<span class="badge">not tested</span>');

// ---- pages ----
async function playground(view) {
  const { models, tiers } = await api("models");
  const settings = await api("settings");
  view.innerHTML = `<div class="page"><header><h2>Playground</h2></header>
    <div class="split"><form id="pf" class="panel">
      <label class="field">Model<select id="pm">${modelOptions(models, tiers, settings.default_model)}</select></label>
      <label class="field">Prompt<textarea id="pp" placeholder="Ask something short. This sends one prompt, with no tools and no files." required></textarea></label>
      <div class="row end"><button id="ps" class="pill primary" type="submit"><span>Send</span></button></div>
    </form>
    <div class="panel"><div class="row"><h3 class="grow">Reply</h3><span id="pmeta" class="badge" hidden></span></div><div id="pr" class="reply muted" aria-live="polite">The reply shows here.</div></div></div></div>`;
  $("pf").onsubmit = (e) => {
    e.preventDefault();
    return busy($("ps"), async () => {
      const r = await api("playground", "POST", { model: $("pm").value, prompt: $("pp").value });
      $("pr").textContent = r.text || "(no text)";
      $("pr").classList.remove("muted");
      $("pmeta").hidden = false;
      $("pmeta").textContent = `${r.status} in ${r.seconds}s`;
      $("pmeta").className = "badge " + (r.status === "ok" ? "ok" : "bad");
    });
  };
}

async function keys(view) {
  const rows = await api("keys");
  const base = location.origin + location.pathname.replace(/\/+$/, "") + "/v1";
  view.innerHTML = `<div class="page"><header><h2>API keys</h2><button id="kn" class="pill primary" type="button"><span>Create key</span></button></header>
    <div class="panel"><h3>Use a key</h3><p class="muted small">OpenAI-style chat. Send <span class="mono">Authorization: Bearer &lt;key&gt;</span>. Use a tier or a free model as <span class="mono">model</span>. No streaming.</p>
    <p class="mono">${esc(base)}/chat/completions</p><p class="mono">${esc(base)}/models</p></div>
    <ul class="list"><li class="item head"><span>Name</span><span>Key</span><span class="hide-s">Last used</span><span class="hide-s">Requests</span><span></span></li>
    ${rows.map((k) => `<li class="item"><b>${esc(k.name)}</b><span class="mono">${esc(k.prefix)}…</span><span class="hide-s muted">${esc(k.last_used || "never")}</span><span class="hide-s">${k.requests}</span>
      ${k.revoked ? '<span class="badge bad">revoked</span>' : `<button class="pill danger" data-id="${k.id}" data-name="${esc(k.name)}" type="button"><span>Revoke</span></button>`}</li>`).join("") || '<li class="item"><span class="muted">No keys yet.</span></li>'}</ul></div>`;
  $("kn").onclick = () => dialog(`<h2>Create key</h2><label class="field">Name<input name="name" placeholder="The app that will use it" required maxlength="64" autofocus></label>
    <div class="row end"><button class="pill" value="cancel" formnovalidate><span>Cancel</span></button><button class="pill primary" value="ok"><span>Create</span></button></div>`,
    async (f) => {
      const { key } = await api("keys", "POST", { name: f.get("name") });
      setTimeout(() => dialog(`<h2>Copy your key</h2><p class="muted">It is shown once. Only a hash is kept.</p><p class="mono panel">${esc(key)}</p>
        <div class="row end"><button class="pill" value="copy" type="button" id="kc"><span>Copy</span></button><button class="pill primary" value="ok" autofocus><span>Done</span></button></div>`)
        .querySelector("#kc").onclick = () => copyText(key).then(() => toast("Copied"), () => toast("Copy failed")), 0);
      route();
    });
  view.querySelectorAll("[data-id]").forEach((b) => (b.onclick = () => dialog(`<h2>Revoke ${esc(b.dataset.name)}?</h2><p class="muted">Apps using this key stop working. This cannot be undone.</p>
    <div class="row end"><button class="pill" value="cancel" autofocus><span>Cancel</span></button><button class="pill danger" value="ok"><span>Revoke</span></button></div>`,
    async () => { await api("keys/" + b.dataset.id, "DELETE", {}); route(); })));
}

async function models(view) {
  const { models: rows, tiers, job } = await api("models");
  const groups = Object.fromEntries(TIERS.map((t) => [t, rows.filter((m) => m.tier === t).sort((a, b) => b.score - a.score)]));
  view.innerHTML = `<div class="page"><header><h2>Models and tiers</h2><div class="row">
    <button id="mr" class="pill" type="button"><span>Refresh list</span></button>
    <button id="mb" class="pill" type="button"${job.running ? " disabled" : ""}><span>Run benchmark</span></button>
    <button id="ma" class="pill primary" type="button"><span>Apply best to tiers</span></button></div></header>
    <div id="mj" class="panel" ${job.running ? "" : "hidden"}><span id="mjt"></span><div class="progress"><i id="mjb"></i></div></div>
    <p class="muted small">A tier uses one model: the one set here. The benchmark groups models by name and size, tests each with one prompt, and Apply picks the best working model of each group. Nothing is disabled or removed. It uses free-model quota.</p>
    <div class="tiers">${TIERS.map((t) => `<div class="panel"><h3>${t}</h3>
      <select data-tier="${t}" aria-label="Model for ${t}"><option value="">(none)</option>${[...new Set([...rows.map((m) => m.id), tiers[t]].filter(Boolean))].map((id) => `<option value="${esc(id)}"${tiers[t] === id ? " selected" : ""}>${esc(id.replace("opencode/", ""))}</option>`).join("")}</select>
      <p class="muted small">Group</p><ul>${groups[t].map((m) => `<li>${esc(m.id.replace("opencode/", ""))} ${statusBadge(m.status)}</li>`).join("") || '<li class="muted">none</li>'}</ul></div>`).join("")}</div>
    <ul class="list"><li class="item head"><span>Model</span><span>Tier</span><span class="hide-s">Score</span><span class="hide-s">Seconds</span><span>Result</span></li>
    ${rows.map((m) => `<li class="item"><span><b>${esc(m.id.replace("opencode/", ""))}</b>${m.detail ? `<small class="muted" style="display:block;font-weight:400;overflow-wrap:anywhere">${esc(m.detail)}</small>` : ""}</span><span>${esc(m.tier || "none")}</span><span class="hide-s">${m.score}</span><span class="hide-s">${m.seconds ?? ""}</span>${statusBadge(m.status)}</li>`).join("") || '<li class="item"><span class="muted">No free models found. Check that the CLI works in the container.</span></li>'}</ul></div>`;
  view.querySelectorAll("select[data-tier]").forEach((s) => (s.onchange = async () => { try { await api("tiers", "PUT", { tiers: { [s.dataset.tier]: s.value } }); toast("Saved"); route(); } catch (e) { toast(e.message); } }));
  $("mr").onclick = () => busy($("mr"), async () => { await api("models?refresh=1"); route(); });
  $("ma").onclick = () => busy($("ma"), async () => { await api("tiers", "PUT", { apply: true }); toast("Tiers set to the best working models"); route(); });
  $("mb").onclick = () => busy($("mb"), async () => { await api("bench", "POST", {}); route(); });
  if (job.running) {
    const tick = async () => {
      const j = (await api("models")).job;
      if (!j.running) return route();
      $("mjt").textContent = `Testing ${j.done} of ${j.total}`;
      $("mjb").style.width = (100 * j.done / Math.max(1, j.total)) + "%";
    };
    tick();
    pollTimer = setInterval(() => tick().catch(() => {}), 3000);
  }
}

async function settings(view) {
  const [s, { models: rows, tiers }, zen, vpn] = await Promise.all([api("settings"), api("models"), api("zen"), api("vpn-keys")]);
  view.innerHTML = `<div class="page"><header><h2>Settings</h2></header><div class="split">
    <form id="zf" class="panel"><h3>OpenCode Zen</h3>
      <p class="muted small">${zen.connected ? `Connected, key ending ${esc(zen.tail)}.` : "Not connected. Free models share a small limit without a key."} Only free models are ever used.</p>
      <input type="text" name="username" value="zen" autocomplete="username" hidden>
      <label class="field">API key<input name="key" type="password" autocomplete="new-password" placeholder="${zen.connected ? "Paste a new key to replace it" : "Paste your Zen API key"}" required></label>
      <div class="row end">${zen.connected ? '<button id="zd" class="pill" type="button"><span>Disconnect</span></button>' : ""}<button id="zs" class="pill primary" type="submit"><span>${zen.connected ? "Replace key" : "Connect"}</span></button></div></form>
    <div class="panel"><h3>VPN keys (ProtonVPN WireGuard)</h3>
      <p class="muted small">Save several keys, each with a region. The active one is used. Reconnect VPN switches to the next key of the same region. <a href="https://account.proton.me/u/0/vpn/WireGuard" target="_blank" rel="noopener">Create a free key</a>: pick GNU/Linux, Free server configs, Create, then paste the <span class="mono">PrivateKey</span> value from the file.</p>
      ${vpn.keys.map((k) => `<div class="row"><b>${esc(k.label)}</b><span>${esc(k.region)}</span><span class="mono">…${esc(k.tail)}</span>
        ${k.id === vpn.active ? '<span class="badge">active</span>' : `<button class="pill" type="button" data-use="${k.id}"><span>Use</span></button>`}
        <button class="pill danger" type="button" data-del="${k.id}" data-name="${esc(k.label)}"><span>Remove</span></button></div>`).join("") || '<p class="muted small">No keys yet.</p>'}
      <form id="vf"><input type="text" name="username" value="vpn" autocomplete="username" hidden>
        <label class="field">Name<input name="label" placeholder="Netherlands 1" required maxlength="40"></label>
        <label class="field">Region (country)<input name="region" placeholder="Netherlands" required maxlength="60"></label>
        <label class="field">Private key<input name="key" type="password" autocomplete="new-password" placeholder="Paste the PrivateKey value" required></label>
        <div class="row end"><button id="vs" class="pill primary" type="submit"><span>Add key</span></button></div></form></div>
    <div class="panel"><h3>My IP address</h3>
      <p id="ipo" class="muted small">Press Check to see the IP that websites see, and whether the VPN proxy changed it.</p>
      <div class="row end"><button id="ipr" class="pill" type="button"><span>Reconnect VPN</span></button><button id="ipb" class="pill primary" type="button"><span>Check IP</span></button></div></div>
    <form id="sf" class="panel"><h3>Service</h3>
      <label class="field">Default model for API calls without a model<select name="default_model">${modelOptions(rows, tiers, s.default_model)}</select></label>
      <label class="field">Time limit per prompt (seconds)<input name="timeout_s" type="number" min="10" max="600" inputmode="numeric" value="${s.timeout_s}"></label>
      <label class="field">Prompts at the same time<input name="parallel" type="number" min="1" max="8" inputmode="numeric" value="${s.parallel}"></label>
      <p class="muted small">Playground, API calls and the benchmark share this limit.</p>
      <label class="field">VPN proxy (blank = ${esc(s.proxy_default)})<input name="proxy_url" value="${esc(s.proxy_url || "")}" placeholder="${esc(s.proxy_default)}" autocomplete="off"></label>
      <p class="muted small">OpenCode CLI traffic always goes through the VPN container, so keep it running: <span class="mono">docker compose --profile vpn up -d</span>. Add a key in the VPN keys card first. <a href="https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/protonvpn.md" target="_blank" rel="noopener">Provider guide</a></p>
      <div class="row end"><button id="ss" class="pill primary" type="submit"><span>Save</span></button></div></form>
    <form id="pwf" class="panel"><h3>Admin password</h3>
      <input type="text" name="username" value="admin" autocomplete="username" hidden>
      <label class="field">Current password<input name="current" type="password" autocomplete="current-password" required></label>
      <label class="field">New password<input name="password" type="password" autocomplete="new-password" minlength="8" placeholder="At least 8 characters" required></label>
      <div class="row end"><button id="sp" class="pill primary" type="submit"><span>Change password</span></button>
      <button id="so" class="pill" type="button"><span>Log out</span></button></div></form></div></div>`;
  $("zf").onsubmit = (e) => { e.preventDefault(); const f = new FormData(e.target); return busy($("zs"), async () => { await api("zen", "PUT", { key: f.get("key") }); toast("Zen connected"); settings(view); }); };
  $("ipr").onclick = () => busy($("ipr"), async () => { const r = await api("vpn-reconnect", "POST"); if (r.restarting) return toast("VPN restarting with the next key, check the IP in about 20 s"); toast("VPN reconnected"); $("ipb").click(); });
  $("ipb").onclick = () => busy($("ipb"), async () => {
    const r = await api("ip");
    const line = (label, ip, err) => `<div>${label}: <b class="mono">${esc(ip || err || "unknown")}</b></div>`;
    $("ipo").innerHTML = line("Direct", r.direct, r.direct_error) + line("Through VPN", r.vpn, r.vpn_error)
      + `<div>${r.changed ? "VPN is working: the IP changed." : "Not changed: the VPN container is not running or is down."}</div>`;
  });
  $("vf").onsubmit = (e) => { e.preventDefault(); const f = new FormData(e.target); return busy($("vs"), async () => { await api("vpn-keys", "POST", Object.fromEntries(f)); toast("VPN key added"); settings(view); }); };
  view.querySelectorAll("[data-use]").forEach((b) => (b.onclick = () => busy(b, async () => { await api(`vpn-keys/${b.dataset.use}/use`, "POST"); toast("VPN restarting with this key, check the IP in about 20 s"); settings(view); })));
  view.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => busy(b, async () => { await api(`vpn-keys/${b.dataset.del}`, "DELETE"); toast("VPN key removed"); settings(view); })));
  if ($("zd")) $("zd").onclick = () => busy($("zd"), async () => { await api("zen", "DELETE"); toast("Zen disconnected"); settings(view); });
  $("sf").onsubmit = (e) => { e.preventDefault(); const f = new FormData(e.target); return busy($("ss"), async () => { await api("settings", "PUT", Object.fromEntries(f)); toast("Saved"); }); };
  $("pwf").onsubmit = (e) => { e.preventDefault(); const f = new FormData(e.target); return busy($("sp"), async () => { await api("password", "POST", { current: f.get("current"), password: f.get("password") }); e.target.reset(); toast("Password changed"); }); };
  $("so").onclick = async () => { await api("logout", "POST", {}); start(); };
}

start();
