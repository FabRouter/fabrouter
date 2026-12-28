// The project directory: prices for the visitor's country, the "any GitHub project" box, and the page for
// projects that have not been checked ahead of time. Nothing typed is sent anywhere but GitHub.
(() => {
  const $ = (s) => document.querySelector(s);
  const APP = "https://fabrouter.vbottechnologies.com", MAX = 3 * 1024 * 1024, BATCH = 6;
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const PROC = {injection_moulding:"Injection moulding", cnc_milling:"CNC milling", cnc_turning:"CNC turning", laser_cut_bend:"Laser cut and bent sheet", sls_mjf:"SLS / MJF 3D printing", fdm:"FDM 3D printing"};
  const CUR = {INR:"₹", USD:"$", EUR:"€"};
  const money = (v, c) => (CUR[c] || c + " ") + Number(v).toLocaleString("en", {maximumFractionDigits: v < 10 ? 2 : 0});
  const range = (r, c) => `${money(r[0], c)}–${money(r[1], c)}`;
  const live = location.hostname === "fabrouter.vbottechnologies.com";

  function hit(kind, extra) {
    try {
      if (!live || localStorage.getItem("fabrouter_internal") === "1" || navigator.webdriver) return;
      let from = "";
      try { const h = new URL(document.referrer).hostname; if (h !== location.hostname) from = h; } catch { /* no referrer */ }
      navigator.sendBeacon("/hit", new Blob([JSON.stringify({kind, ref: "projects", from, ...extra})], {type: "text/plain"}));
    } catch { /* counting must never break the page */ }
  }
  hit("view");

  // ---- prices for the visitor's country
  const ZONES = {"Asia/Kolkata":"IN", "Asia/Calcutta":"IN", "Europe/London":"GB", "Europe/Berlin":"DE", "Europe/Busingen":"DE", "Europe/Paris":"FR", "Europe/Amsterdam":"NL"};
  function home() {
    const z = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    if (ZONES[z]) return ZONES[z];
    if (z.startsWith("Australia/")) return "AU";
    if (/^America\/(Toronto|Vancouver|Edmonton|Winnipeg|Halifax|St_Johns|Regina|Montreal)$/.test(z)) return "CA";
    const lang = (navigator.language || "").split("-").pop().toUpperCase();
    return ["IN", "US", "GB", "DE", "FR", "NL", "CA", "AU"].includes(lang) ? lang : "US";
  }
  const country = $("#country");
  function prices() {
    document.querySelectorAll("[data-prices]").forEach((el) => {
      const p = JSON.parse(el.dataset.prices)[country.value];
      if (!p) return;
      const li = el.closest("li");
      li.querySelector(".way").textContent = PROC[p.process];
      li.querySelector(".note").textContent = p.note ? "Worth knowing: " + p.note : "";
      el.innerHTML = `${range(p["1"], p.currency)} for one` + (p["10"] ? `<br><span class="muted">${range(p["10"], p.currency)} each for 10</span>` : "");
    });
  }
  if (country) {
    country.value = home();
    country.addEventListener("change", prices);
    prices();
  }

  // ---- "any GitHub project"
  function parse(text) {
    const m = String(text || "").trim().match(/^(?:(?:https?:\/\/)?(?:www\.)?github\.com\/)?([A-Za-z0-9][A-Za-z0-9-]{0,38})\/([\w.-]{1,100})(?:[/?#].*)?$/i);
    const repo = m && m[2].replace(/\.git$/i, "");
    return m && repo && !/^\.+$/.test(repo) ? [m[1], repo] : null;
  }
  const form = $("form.any");
  if (form) form.addEventListener("submit", (e) => {
    e.preventDefault();
    const r = parse(form.elements.url.value);
    if (!r) { $(".say").textContent = "That is not a GitHub project. It looks like github.com/owner/project."; return; }
    location.href = live ? `/projects/${r[0].toLowerCase()}/${r[1].toLowerCase()}/` : `${form.dataset.any}?repo=${r.join("/")}`;
  });

  // ---- the page for a project nobody has checked yet
  const any = $("#any");
  if (!any) return;
  const say = (t) => { $(".say").textContent = t; };
  const named = parse(new URLSearchParams(location.search).get("repo") || (location.pathname.match(/\/projects\/([^/]+\/[^/]+)/) || [])[1]);
  if (!named) { say("Paste a GitHub project above to see its parts."); return; }
  const enc = (s) => s.split("/").map((x) => encodeURIComponent(x).replace(/[()'!*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase())).join("/");
  const stem = (p) => p.split("/").pop().replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  let files = [], next = 0, id = 0;

  async function github(path) {
    const res = await fetch("https://api.github.com/repos/" + path);
    if (res.status === 403 || res.status === 429) throw new Error("GitHub is limiting how often your network may look inside projects. Try again in an hour.");
    if (res.status === 404 || res.status === 409) throw new Error("GitHub has no such public project. Check the address; private projects can't be opened here.");
    if (!res.ok) throw new Error(`GitHub answered ${res.status}. Try again in a moment.`);
    return res.json();
  }

  async function plan(f) {
    const res = await fetch("/mcp", {method: "POST", headers: {"content-type": "application/json", "accept": "application/json, text/event-stream"},
      body: JSON.stringify({jsonrpc: "2.0", id: ++id, method: "tools/call", params: {name: "plan_project", arguments: {
        parts: [{name: f.name.replace(/[^A-Za-z0-9_]+/g, "_").slice(0, 40) || "part", quantity: 1, step_url: f.url}], country: country.value}}})});
    if (res.status === 429) throw new Error("Too many checks from your network right now. Wait a minute and try again.");
    if (!res.ok) throw new Error(`The server answered ${res.status}. Try again in a moment.`);
    const r = (await res.json()).result || {};
    let data = r.structuredContent;
    if (data && Object.keys(data).length === 1 && "result" in data) data = data.result;
    if (!data) try { data = JSON.parse(r.content[0].text); } catch { data = {}; }
    const p = (data.parts || [])[0];
    if (!p || p.error) throw new Error((p && p.error) || data.error || "This part could not be checked.");
    return p;
  }

  function card(f) {
    const li = document.createElement("li");
    li.innerHTML = `<div class="body"><h3>${esc(f.name)}</h3><p class="muted">${esc(f.path)}</p><div class="found"></div>
      <a class="btn plain" href="${APP}/app?ref=projects#github/${esc(f.repo)}/blob/HEAD/${esc(enc(f.path))}">Open this part</a></div>`;
    return li;
  }

  // what a checked part says, from plan_project's answer
  function found(p) {
    const e = p.estimate, bad = ((p.check || {}).issues || []).filter((i) => i.severity === "error");
    return `<p class="${bad.length ? "warn" : "ok"}">${bad.length ? "Needs a change first" : "Ready to make"}</p>
      <p>${esc(PROC[p.process] || p.process || "")}</p>` + (bad[0] ? `<p class="muted">${esc(bad[0].message)} ${esc(bad[0].fix)}</p>` : "")
      + (e && e.unit_price && !bad.length ? `<p class="price">${range(e.unit_price, e.currency)} for one</p>` : "");
  }
  // end of found

  function show(li, p) {
    const img = p.files && p.files.preview_png;
    if (img) li.insertAdjacentHTML("afterbegin", `<img src="${esc(img)}" alt="" width="640" height="480">`);
    li.querySelector(".found").innerHTML = found(p);
  }

  async function checkSome() {
    const btn = $("#check"), end = Math.min(next + BATCH, files.length), from = next;
    btn.disabled = true;
    let done = 0;
    const queue = files.slice(from, end);
    const work = async () => {
      for (let f; (f = queue.shift());) {
        say(`Checking ${f.name}… ${done} of ${end - from} done. Detailed parts take up to a minute.`);
        const out = f.li.querySelector(".found");
        out.innerHTML = '<p class="muted">Checking…</p>';
        try { show(f.li, await plan(f)); } catch (err) { out.innerHTML = `<p class="muted">${esc(err.message)}</p>`; }
        done += 1;
      }
    };
    await Promise.all([work(), work()]);
    next = end;
    say(next < files.length ? `${next} of ${files.length} parts checked.` : "Every part is checked.");
    btn.hidden = next >= files.length;
    btn.disabled = false;
    btn.textContent = `Check the next ${Math.min(BATCH, files.length - next)}`;
  }

  (async () => {
    say("Asking GitHub…");
    const info = await github(named.join("/")), repo = info.full_name;
    const tree = await github(`${repo}/git/trees/HEAD?recursive=1`);
    const all = (tree.tree || []).filter((f) => f.type === "blob" && /\.(step|stp|stl|3mf)$/i.test(f.path));
    const exact = new Set(all.filter((f) => /\.(step|stp)$/i.test(f.path)).map((f) => stem(f.path)));
    files = all.filter((f) => f.size <= MAX && (/\.(step|stp)$/i.test(f.path) || !exact.has(stem(f.path))))
      .sort((a, b) => a.path.localeCompare(b.path, "en", {numeric: true})).slice(0, 60)
      .map((f) => ({path: f.path, repo, name: f.path.split("/").pop().replace(/\.[^.]+$/, ""), url: `https://raw.githubusercontent.com/${repo}/HEAD/${enc(f.path)}`}));
    document.title = `${info.name}: get its parts made | FabRouter`;
    $("h1").textContent = info.name;
    $(".lede").textContent = info.description || "An open hardware project on GitHub.";
    $("#source").href = info.html_url;
    $("#source").textContent = `github.com/${repo}`;
    if (!files.length) { say("No STEP, STL or 3MF files under 3 MB in this project. FabRouter doesn't read native CAD files."); return; }
    files.forEach((f) => { f.li = card(f); $(".parts").append(f.li); });
    say(`${files.length}${tree.truncated || all.length > 60 ? "+" : ""} part${files.length > 1 ? "s" : ""} found. Check them here, or open one for its drawing and shops.`);
    const btn = $("#check");
    btn.hidden = false;
    btn.textContent = files.length === 1 ? "Check it" : `Check the first ${Math.min(BATCH, files.length)}`;
    btn.addEventListener("click", checkSome);
  })().catch((err) => say(err instanceof TypeError ? "Could not reach GitHub. Try again in a moment." : err.message));
})();
