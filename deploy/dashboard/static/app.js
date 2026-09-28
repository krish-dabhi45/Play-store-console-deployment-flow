"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const field = (df) =>
  document.querySelector(`input[data-field="${df}"], select[data-field="${df}"], textarea[data-field="${df}"]`);
const commas = (s) => (s || "").split(",").map((x) => x.trim()).filter(Boolean);

let BASE = {};          // last loaded input — keeps fields the form doesn't cover (data_safety.answers)

/* ---------- list rows (features / changelog / screenshots) ---------- */
function addRow(list, value) {
  const row = document.createElement("div");
  row.className = "row";
  row.innerHTML = `<input type="text"><button type="button" class="del" title="remove">×</button>`;
  row.querySelector(".del").onclick = () => row.remove();
  $(`#list-${list}`).appendChild(row);
  if (value != null) row.querySelector("input").value = value;
  return row;
}
function rowValues(list) {
  return $$(`#list-${list} input`).map((i) => i.value.trim()).filter(Boolean);
}
function setList(list, arr) {
  $(`#list-${list}`).innerHTML = "";
  (arr || []).forEach((v) => addRow(list, v));
}

/* ---------- form <-> Play input ---------- */
function buildInput() {
  const v = (df) => (field(df) ? field(df).value.trim() : "");
  const b = (df) => (field(df) ? field(df).checked : false);
  const tri = (df) => ({ true: true, false: false }[v(df)] ?? null);   // "" = not answered
  const bands = $$("[data-band]").filter((c) => c.checked).map((c) => c.dataset.band);
  const uf = v("release.user_fraction");
  const box = (i, k) => !!$(`#ds-collected input[data-i="${i}"][data-k="${k}"]`)?.checked;
  const collected = ((BASE.data_safety || {}).collected || [])
    .map((f, i) => ({ ...f, collected: box(i, "collected"), shared: box(i, "shared") }));
  const ds = { ...(BASE.data_safety || {}), collected };
  if (v("data_safety.csv_path")) ds.csv_path = v("data_safety.csv_path"); else delete ds.csv_path;
  return {
    app: {
      package_name: v("app.package_name"), name: v("app.name"), app_id: v("app.app_id"),
      default_locale: v("app.default_locale") || "en-US", locales: commas(v("app.locales")),
      category: v("app.category"),
    },
    concept: {
      pitch: v("concept.pitch"), features: rowValues("features"),
      audience: v("concept.audience"), tone: v("concept.tone") || "clear, friendly",
      changelog: rowValues("changelog"),
    },
    contact: { email: v("contact.email"), website: v("contact.website"), phone: v("contact.phone") },
    urls: { privacy_policy_url: v("urls.privacy_policy_url") },
    release: {
      track: v("release.track"), aab_path: v("release.aab_path") || null,
      version_codes: commas(v("release.version_codes")).map(Number).filter((n) => !isNaN(n)),
      name: v("release.name"), status: v("release.status"),
      user_fraction: uf ? Number(uf) : null, all_countries: b("release.all_countries"),
    },
    data_safety: ds,
    app_content: {
      ...(BASE.app_content || {}),
      contains_ads: tri("app_content.contains_ads"), target_age_bands: bands,
      uses_advertising_id: tri("app_content.uses_advertising_id"),
      sign_in_required: b("app_content.sign_in_required"),
      has_financial_features: b("app_content.has_financial_features"),
      has_health_features: b("app_content.has_health_features"),
      is_government_app: b("app_content.is_government_app"),
      collects_user_data: b("app_content.collects_user_data"),
      rate_content_all_no: b("app_content.rate_content_all_no"),
    },
    media: {
      icon: v("media.icon") || null, featureGraphic: v("media.featureGraphic") || null,
      phoneScreenshots: rowValues("phone"), sevenInchScreenshots: rowValues("seven"),
      tenInchScreenshots: rowValues("ten"),
    },
  };
}

function fillForm(o) {
  BASE = o || {};
  const set = (df, val) => { const e = field(df); if (e) e.value = val == null ? "" : val; };
  // A key the input leaves out takes the spec default, which the box's `checked`
  // attribute carries (tests pin the two together) — never false.
  const chk = (df, val) => { const e = field(df); if (e) e.checked = val == null ? e.defaultChecked : !!val; };
  const a = o.app || {}, c = o.concept || {}, ct = o.contact || {}, u = o.urls || {},
        r = o.release || {}, ac = o.app_content || {}, m = o.media || {};
  set("app.package_name", a.package_name); set("app.name", a.name); set("app.app_id", a.app_id);
  set("app.default_locale", a.default_locale); set("app.locales", (a.locales || []).join(", "));
  set("app.category", a.category);
  set("concept.pitch", c.pitch); set("concept.audience", c.audience); set("concept.tone", c.tone);
  setList("features", c.features); setList("changelog", c.changelog);
  set("contact.email", ct.email); set("contact.website", ct.website); set("contact.phone", ct.phone);
  set("urls.privacy_policy_url", u.privacy_policy_url);
  set("release.track", r.track || "internal"); set("release.status", r.status || "draft");
  set("release.version_codes", (r.version_codes || [1]).join(", ")); set("release.name", r.name);
  set("release.aab_path", r.aab_path); set("release.user_fraction", r.user_fraction);
  chk("release.all_countries", r.all_countries);
  for (const k of ["sign_in_required", "has_financial_features",
                   "has_health_features", "is_government_app", "collects_user_data",
                   "rate_content_all_no"]) chk("app_content." + k, ac[k]);
  for (const k of ["contains_ads", "uses_advertising_id"])
    set("app_content." + k, ac[k] == null ? "" : String(ac[k]));
  const bands = ac.target_age_bands || ["13_15", "16_17", "18_PLUS"];
  $$("[data-band]").forEach((c2) => (c2.checked = bands.includes(c2.dataset.band)));
  set("data_safety.csv_path", (o.data_safety || {}).csv_path);
  // Shown and editable: it decides whether Data safety is answered "No", so it must
  // never ride along unseen from an imported input.
  const tick = (i, k, f) =>
    `<label class="radio"><input type="checkbox" data-i="${i}" data-k="${k}"${f[k] ? " checked" : ""}> ${k[0].toUpperCase() + k.slice(1)}</label>`;
  $("#ds-collected").innerHTML = ((o.data_safety || {}).collected || []).map((f, i) =>
    `<div class="row"><span style="flex:1">${esc(f.data_type || "?")}</span>${tick(i, "collected", f)}${tick(i, "shared", f)}</div>`
  ).join("") || `<small>None recorded.</small>`;
  set("media.icon", m.icon); set("media.featureGraphic", m.featureGraphic);
  setList("phone", m.phoneScreenshots); setList("seven", m.sevenInchScreenshots);
  setList("ten", m.tenInchScreenshots);
}

/* ---------- top chip + dock summary: what Deploy would ship ---------- */
function updateSummary() {
  const i = buildInput(), r = i.release, m = i.media;
  const has = !!i.app.package_name;
  $("#app-chip").classList.toggle("loaded", has);
  $("#app-chip-text").textContent = has ? `${i.app.package_name}${i.app.name ? " · " + i.app.name : ""}` : "No input loaded";
  $("#app-chip-sub").textContent = has ? `${r.track} · ${r.status} · version ${r.version_codes.join(", ") || "—"}`
                                       : "import a play_input.json or fill the form";
  const shots = m.phoneScreenshots.length + m.sevenInchScreenshots.length + m.tenInchScreenshots.length;
  $("#dock-text").textContent = has
    ? `${i.app.package_name} → ${r.track} (${r.status}) · ${r.aab_path ? "bundle + release" : "listing & details only, no .aab"} · ` +
      `${shots} screenshot${shots === 1 ? "" : "s"}${m.icon ? " · icon" : ""}${m.featureGraphic ? " · feature graphic" : ""}`
    : "Nothing yet — import a play_input.json or fill the form.";
}

/* ---------- findings / banners ---------- */
function clearFieldErrors() {
  $$("details.ok, details.err").forEach((d) => d.classList.remove("ok", "err"));
  $$(".field-msg").forEach((s) => (s.textContent = ""));
  $$(".invalid").forEach((e) => e.classList.remove("invalid"));
}
const SECTION_OF = { app: "sec-app", concept: "sec-concept", app_content: "sec-content", contact: "sec-urls",
                     urls: "sec-urls", release: "sec-release", data_safety: "sec-datasafety", media: "sec-media" };
const DATA_SECTIONS = ["sec-app", "sec-concept", "sec-content", "sec-urls", "sec-release", "sec-datasafety", "sec-media"];

// Does a section hold real content? An empty card stays white even when nothing in it is wrong.
// appActive: the App Identity card itself passed — App content and Release hold only defaults
// that apply to an app, so they count as filled once there is a valid app, not before.
function sectionHasContent(sec, i, appActive) {
  const a = i.app, c = i.concept, ct = i.contact, u = i.urls, r = i.release, m = i.media, ds = i.data_safety || {};
  const arr = (x) => Array.isArray(x) && x.length > 0;
  switch (sec) {
    case "sec-app":        return !!(a.package_name || a.name || a.app_id || a.category) || arr(a.locales);
    case "sec-concept":    return !!(c.pitch || c.audience) || arr(c.features) || arr(c.changelog);
    case "sec-content":    return appActive;
    case "sec-urls":       return !!(ct.email || ct.website || ct.phone || u.privacy_policy_url);
    case "sec-release":    return appActive || !!(r.name || r.aab_path);
    case "sec-datasafety": return !!ds.csv_path;
    case "sec-media":      return !!(m.icon || m.featureGraphic) || arr(m.phoneScreenshots) || arr(m.sevenInchScreenshots) || arr(m.tenInchScreenshots);
  }
  return false;
}
const badSections = (findings) =>
  new Set((findings || []).map((f) => SECTION_OF[String(f.field).split(".")[0]]).filter(Boolean));

// Green needs proof from the real validator (/api/validate), never just "something was typed":
//   VALIDATED — sections a Validate/Deploy passed; an edit inside the section drops it.
//   LIVE_OK   — sections the latest background check of the current form found no problem in.
let VALIDATED = new Set(), LIVE_OK = new Set(), liveSeq = 0, liveTimer = 0;

// Paint each card: red = Validate flagged it; green = Validate passed it, or it has content
// and meets every requirement; otherwise stock white.
function markFillState() {
  const i = buildInput();
  const appActive = !!i.app.package_name && !$("#sec-app").classList.contains("err") &&
                    (VALIDATED.has("sec-app") || LIVE_OK.has("sec-app"));
  for (const sec of DATA_SECTIONS) {
    const d = document.getElementById(sec);
    if (!d) continue;
    d.classList.toggle("filled", !d.classList.contains("err") &&
      (VALIDATED.has(sec) || (sectionHasContent(sec, i, appActive) && LIVE_OK.has(sec))));
  }
}
// Background check after edits: same validator as the Validate button, but silent — it
// never paints red or writes field messages; it only turns cards green, and clears a
// card's red once the problem Validate reported there is fixed.
async function liveCheck() {
  const seq = ++liveSeq;
  let res;
  try { res = await api("/api/validate", { input: buildInput() }); } catch { return; }
  if (seq !== liveSeq) return;                              // a newer edit or a Validate superseded this
  const bad = res.ok ? new Set() : badSections(res.findings);
  LIVE_OK = new Set(DATA_SECTIONS.filter((s) => !bad.has(s)));
  for (const sec of DATA_SECTIONS) {
    const d = document.getElementById(sec);
    if (d.classList.contains("err") && !bad.has(sec)) {
      d.classList.remove("err");
      $$(".invalid", d).forEach((e) => e.classList.remove("invalid"));
      $$(".field-msg", d).forEach((m) => (m.textContent = ""));
    }
  }
  markFillState();
}
function scheduleLive() { clearTimeout(liveTimer); liveTimer = setTimeout(liveCheck, 350); }

// An explicit Validate / Deploy result: red where it found problems, green everywhere else.
function markSections(findings) {
  liveSeq++; clearTimeout(liveTimer);                       // this result supersedes any pending check
  const bad = badSections(findings);
  for (const id of DATA_SECTIONS) document.getElementById(id).classList.toggle("err", bad.has(id));
  VALIDATED = new Set(DATA_SECTIONS.filter((s) => !bad.has(s)));
  LIVE_OK = new Set(VALIDATED);
  markFillState();
}
function showFindings(findings) {
  clearFieldErrors();
  markSections(findings || []);
  const banner = $("#result-banner");
  if (!findings || !findings.length) {
    banner.className = "banner ok"; banner.textContent = "✓ Input is valid"; return;
  }
  banner.className = "banner err";
  banner.textContent = `Input blocked — ${findings.length} issue(s); see the highlighted fields.`;
  for (const f of findings) {
    const top = String(f.field).split(".").slice(0, 2).join(".");
    const input = field(f.field) || field(top);
    // A plain input's message slot is in its <label>; a list section (features,
    // screenshots…) is a <div data-field> holding its own slot.
    const box = input ? input.closest("label")
                      : document.querySelector(`div[data-field="${top}"]`);
    if (!box) continue;
    if (input) input.classList.add("invalid");
    else $$("input", box).filter((i) => i.value && f.message.includes(i.value))
                         .forEach((i) => i.classList.add("invalid"));   // the exact bad row
    const msg = box.querySelector(".field-msg");
    if (msg) msg.textContent = msg.textContent ? `${msg.textContent} · ${f.message}` : f.message;
  }
  $("#result-banner").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* ---------- api ---------- */
const api = (path, body) =>
  fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" },
                       body: JSON.stringify(body) } : undefined).then((r) => r.json());

/* ---------- popup (the stock dashboard's modal) ---------- */
const ICONS = { ok: "✓", err: "!", info: "i" };
function modal(kind, title, bodyHtml, busy = false) {
  $("#modal-backdrop .modal").className = `modal ${kind}`;
  $("#modal-icon").textContent = ICONS[kind] || "i";
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = bodyHtml;
  $("#modal-ok").disabled = busy;                // no dismissing a check that is still running
  $("#modal-backdrop").classList.remove("hidden");
  if (!busy) $("#modal-ok").focus();
}
function closeModal() { if (!$("#modal-ok").disabled) $("#modal-backdrop").classList.add("hidden"); }
const dl = (pairs) => "<dl>" + pairs.filter(([, v]) => v !== undefined && v !== null && v !== "")
  .map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("") + "</dl>";
function countValues(o) {                        // how many values were actually checked
  let n = 0;
  (function walk(v) {
    if (Array.isArray(v)) v.forEach(walk);
    else if (v && typeof v === "object") Object.values(v).forEach(walk);
    else if (v !== "" && v !== null && v !== undefined) n++;
  })(o);
  return n;
}
function issuesHtml(findings) {
  return "<ul>" + findings.map((f) => `<li><code>${esc(f.field)}</code> — ${esc(f.message)}</li>`).join("") + "</ul>";
}

async function doValidate() {
  const input = buildInput();
  modal("info", "Validating…",
    `<p>Checking ${countValues(input)} values against the Play input contract — identity, listing
     source, contact, release, App content, data safety and every image file.</p>`, true);
  const [res] = await Promise.all([api("/api/validate", { input }),
                                   new Promise((r) => setTimeout(r, 450))]);   // readable, not a flash
  showFindings(res.ok ? [] : res.findings);
  if (res.ok) {
    const r = input.release, m = input.media;
    const shots = [m.phoneScreenshots.length, m.sevenInchScreenshots.length, m.tenInchScreenshots.length];
    modal("ok", "Validated — ready to deploy", dl([
      ["App", `<code>${esc(input.app.package_name)}</code> ${esc(input.app.name || "")}`],
      ["Release", `${esc(r.track)} · ${esc(r.status)} · version ${esc(r.version_codes.join(", "))}` +
                  (r.aab_path ? "" : " · <em>no .aab — listing &amp; details only</em>")],
      ["Graphics", `icon ${m.icon ? "✓" : "—"} · feature ${m.featureGraphic ? "✓" : "—"} · ` +
                   `phone ${shots[0]} · 7″ ${shots[1]} · 10″ ${shots[2]}`],
      ["Checked", `${countValues(input)} values, 0 issues`],
    ]) + `<p class="note">Nothing has been sent to Google yet. Press <strong>Validate &amp; Deploy</strong> to start the flow.</p>`);
  } else {
    modal("err", `Validation failed — ${res.findings.length} issue${res.findings.length > 1 ? "s" : ""}`,
      issuesHtml(res.findings) + `<p class="note">The fields are highlighted in the form. Fix them and Validate again.</p>`);
  }
  return res.ok;
}

const STAGE_LABELS = {
  manufacture: "Manufacture — LLM writes the store listing",
  app: "App shell + App content",
  plan: "Plan — diff against Play Console",
  deploy: "Deploy — upload, dry run, commit",
};
const esc = (t) => String(t).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));

let RUN_STARTED = 0;
function renderRun(log, running, exitCode, expected, stopped = false) {
  const text = log.join("\n");
  // The run prints "=== [i/n] name ===" as each stage starts; that list is the truth.
  const seen = [...text.matchAll(/=== \[(\d+)\/(\d+)\] (\w+) ===/g)].map((m) => m[3]);
  const stages = seen.length ? [...new Set([...seen, ...expected.filter((x) => !seen.includes(x))])] : expected;
  const allOk = /=== \d+\/\d+ stages OK ===/.test(text);
  const halted = (text.match(/HALTED at stage \d+\/\d+ \((\w+)\)/) || [])[1];
  $("#run-stages").innerHTML = stages.map((name, i) => {
    const started = seen.includes(name), last = seen[seen.length - 1] === name;
    let cls = "pending", icon = `<span style="opacity:.3">${i + 1}</span>`, label = STAGE_LABELS[name] || name;
    if (name === halted) { cls = "failed"; icon = "✗"; label += " — halted"; }
    else if (stopped && last && !running) { cls = "stopped"; icon = "■"; label += " — stopped here"; }
    else if (allOk && started) { cls = "done"; icon = "✓"; }
    else if (started && !last) { cls = "done"; icon = "✓"; }
    else if (started && last && running) { cls = "running"; icon = "●"; }
    return `<div class="stage-step ${cls}"><div class="stage-node">${icon}</div><div class="stage-label">${esc(label)}</div></div>`;
  }).join("");
  $("#run-cmd").textContent = log[0] || "";
  $("#run-log").textContent = log.slice(1).join("\n");
  $("#run-log").scrollTop = $("#run-log").scrollHeight;
  const inStage = seen[seen.length - 1];
  $("#run-status").innerHTML = running ? `<span class="running">● Running…</span>`
    : stopped ? `<span class="failed">■ Stopped by you</span>`
    : exitCode === 0 ? `<span class="done">✓ Finished — exit 0</span>`
    : `<span class="failed">✗ Failed — exit ${exitCode}</span>`;
  const errBox = $("#run-errors");
  if (!running && stopped) {
    errBox.className = "banner err";
    errBox.textContent = `You stopped the run${inStage ? ` during the “${STAGE_LABELS[inStage] || inStage}” stage` : ""}. ` +
      "Nothing after that stage ran, and nothing was committed unless the Deploy stage had already finished.";
  } else if (!running && exitCode !== 0) {
    // The CLI prints a precise block on a halt: "HALTED at stage i/n (name), exit N."
    // then "why it halted (from the ledger):" and the indented reasons. Show exactly
    // that; fall back to "error:" lines, then to declined/blocked lines.
    let reasons = [];
    const w = log.findIndex((l) => l.startsWith("why it halted"));
    if (w >= 0) for (let i = w + 1; i < log.length && /^\s+\S/.test(log[i]); i++) reasons.push(log[i].trim());
    if (!reasons.length) reasons = log.filter((l) => /^error:/.test(l)).map((l) => l.replace(/^error:\s*/, ""));
    if (!reasons.length) reasons = log.filter((l) => /declined|blocked/i.test(l)).slice(-4);
    const record = log.find((l) => l.startsWith("full record:"));
    errBox.className = "banner err";
    errBox.innerHTML = reasons.length
      ? `<strong>${halted ? `Halted at “${esc(STAGE_LABELS[halted] || halted)}” (exit ${exitCode})` : `Failed (exit ${exitCode})`}:</strong><ul>` +
        [...new Set(reasons)].map((l) => `<li><code>${esc(l)}</code></li>`).join("") + "</ul>" +
        (record ? `<div style="margin-top:6px">${esc(record)}</div>` : "")
      : `The run exited with code ${exitCode} without printing a reason — the full log is below.`;
  } else if (!running && exitCode === 0) {
    errBox.className = "banner ok";
    errBox.textContent = $("#mode").value === "plan"
      ? "Plan finished — nothing was committed. Switch the mode to Full deploy to push it."
      : "Deployment finished — changes are committed to Play Console.";
  } else errBox.className = "hidden";
  const state = running ? "running" : stopped ? "stopped" : exitCode === 0 ? "done" : "failed";
  $("#run-pill").dataset.state = state;
  $("#run-pill-text").textContent = { running: "Running", stopped: "Stopped", done: "Finished", failed: "Failed" }[state];
  // the reference's corner readout (T / I / N / S), with this run's real numbers
  const secs = RUN_STARTED ? ((Date.now() - RUN_STARTED) / 1000).toFixed(1) : "0.0";
  const done = stages.filter((n, i) => seen.includes(n) && (allOk || seen[seen.length - 1] !== n || !running)).length;
  $("#run-stats").innerHTML = `<span>T: ${secs}s</span><span>S: ${Math.min(done, stages.length)}/${stages.length}</span>` +
    `<span>E: ${running ? "–" : exitCode}</span><span>L: ${Math.max(0, log.length - 1)}</span>`;
}

async function doDeploy() {
  const btn = $("#btn-deploy");
  const planOnly = $("#mode").value === "plan";
  const expected = ["manufacture", "app", "plan", ...(planOnly ? [] : ["deploy"])];
  btn.disabled = true;
  // The server validates first; a blocked input never starts a run.
  const res = await api("/api/deploy", { input: buildInput(), plan_only: planOnly, yes: true });
  if (res.setup_required) {
    btn.disabled = false;
    await loadSettings();
    return openSetup("Finish setup to deploy. Nothing was started.");
  }
  if (res.ok === false) {
    btn.disabled = false;
    showFindings(res.findings);
    return modal("err", `Cannot deploy — ${res.findings.length} issue${res.findings.length > 1 ? "s" : ""}`,
      issuesHtml(res.findings) + `<p class="note">Nothing was started. Fix the highlighted fields, then Deploy again.</p>`);
  }
  showFindings([]);
  $("#result-banner").textContent = "✓ Input valid — deployment started";
  $("#run-panel").classList.remove("hidden");
  $("#btn-stop").classList.remove("hidden"); $("#btn-stop").dataset.run = res.run_id;
  RUN_STARTED = Date.now();
  renderRun([], true, null, expected);
  $("#run-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  const poll = setInterval(async () => {
    const s = await api("/api/runs/" + res.run_id);
    const running = s.status === "running";
    renderRun(s.log || [], running, s.exit_code, expected, s.status === "stopped");
    if (running) return;
    clearInterval(poll);
    RUN_STARTED = 0;                                   // freeze T: at the final value
    btn.disabled = false; $("#btn-stop").classList.add("hidden");
  }, 1500);
}

/* ---------- Settings card: the .env (GET / POST /api/settings) ---------- */
let SETTINGS = null, CONFIG_ERROR = "";
const escAttr = (t) => esc(t).replace(/"/g, "&quot;");
const codes = (keys) => [...new Set(keys)].map((k) => `<code>${esc(k)}</code>`).join(" ");
function openSettings() {
  const sec = $("#sec-settings");
  sec.open = true;
  const offset = $(".topbar").getBoundingClientRect().height - 6;
  window.scrollTo({ top: sec.getBoundingClientRect().top + window.scrollY - offset, behavior: "smooth" });
}
// Page-top banner: a value every command refuses (red) beats a setting still missing (yellow).
function settingsBanner() {
  const b = $("#global-errors"), s = SETTINGS || { errors: [], warnings: [] };
  const open = ` <a data-open-settings>Open Settings</a>`;
  if (CONFIG_ERROR || s.errors.length) {
    b.className = "banner err";
    b.innerHTML = (s.errors.length ? `.env has ${s.errors.length} invalid value(s): ${codes(s.errors.map((e) => e.key))}`
                                   : `.env: ${esc(CONFIG_ERROR)}`) + " — every command refuses to start until it is fixed." + open;
  } else if (s.setup_missing && s.setup_missing.length) {
    b.className = "banner warn";
    b.innerHTML = `Setup incomplete: ${codes(s.setup_missing.map((m) => m.key))}. Deploy stays blocked until it is done.`
      + ` <a data-open-setup>Finish setup</a>`;
  } else if (s.warnings.length) {
    b.className = "banner warn";
    b.innerHTML = `Settings to fix before a full run: ${codes(s.warnings.map((w) => w.key))}.` + open;
  } else b.className = "banner hidden";
}
function renderSettings(snap) {
  SETTINGS = snap;
  $("#set-path").innerHTML = snap.exists
    ? `Saved in <code>${esc(snap.path)}</code>. Every Validate and Deploy reads it fresh — no restart after saving. ` +
      `Developer id, NVIDIA key and model and the service-account key are also under <a data-open-setup>Credentials</a>.`
    : `<code>${esc(snap.path)}</code> does not exist yet — Save creates it from the template with the values below.`;
  const group = (list) => list.reduce((m, x) => ((m[x.key] = m[x.key] || []).push(x.message), m), {});
  const errs = group(snap.errors), warns = group(snap.warnings);
  $("#set-fields").innerHTML = snap.sections.map((sec) => `
    <div class="set-section"><h3>${esc(sec.name)}</h3><div class="set-grid">${sec.settings.map((f) => `
      <${f.key === SA_KEY ? "div" : "label"} class="set-field">
        <span class="set-key"><code>${esc(f.key)}</code>${
          f.required ? `<span class="tag req" title="needed for ${escAttr(f.required)}">required</span>` : ""}${
          f.overridden ? `<span class="tag env" title="set in this dashboard's environment — the .env value is ignored while it is">environment overrides</span>` : ""}</span>
        <input data-env="${escAttr(f.key)}" autocomplete="off" spellcheck="false" ${f.secret
          ? `type="password" data-secret="1" value="" placeholder="${escAttr(f.is_set ? f.value + " — blank keeps it" : "not set")}"`
          : `value="${escAttr(f.value)}" data-saved="${escAttr(f.value)}" placeholder="${escAttr(f.default ? "template example: " + f.default : "")}"`}>
        ${f.doc ? `<span class="set-doc">${esc(f.doc)}</span>` : ""}
        <span class="field-msg">${esc((errs[f.key] || []).join(" · "))}</span>
        <span class="field-warn">${esc((warns[f.key] || []).join(" · "))}</span>
        ${f.key === SA_KEY ? `<button type="button" class="add" data-sa-upload>Upload key file (.json)…</button>` : ""}
      </${f.key === SA_KEY ? "div" : "label"}>`).join("")}</div></div>`).join("");
  $$("#set-fields input").forEach((i) => i.classList.toggle("invalid", !!errs[i.dataset.env]));
  settingsBanner();
}
async function loadSettings() {
  const d = await api("/api/defaults");
  CONFIG_ERROR = (d.config && d.config.config_error) || "";
  $("#app-version").textContent = `play-pipeline ${d.version} · ${d.workspace}`;
  renderSettings(await api("/api/settings"));
  return d;
}
/* ---------- first-run setup: the REQUIRED settings, asked in the dashboard ---------- */
const SA_KEY = "PLAY_SERVICE_ACCOUNT_JSON";
const SETUP_KEYS = ["PLAY_DEVELOPER_ID", "NVIDIA_API_KEY", "NVIDIA_MODEL", SA_KEY];
let SA_CONTEXT = "settings";                       // where an uploaded key's result is shown
const settingOf = (key) => SETTINGS.sections.flatMap((s) => s.settings).find((f) => f.key === key);
function closeSetup() { $("#setup-backdrop").classList.add("hidden"); }
// typed: what the person entered but was not saved (a refused save must not make
// them type it again); otherwise each field shows the saved value.
// One screen, two jobs: the first-run setup while a required setting is missing, and
// afterwards the Credentials editor (sidebar -> Credentials) for changing them.
function openSetup(reason, typed = {}) {
  const editing = SETTINGS.ready;
  // "unset" is what a first run looks like: shown as plain guidance. Red is kept for a
  // value that is there and refused (an invalid setting, a key file that will not load).
  const missing = Object.fromEntries((SETTINGS.setup_missing || []).map((m) => [m.key, m]));
  const invalid = Object.fromEntries([
    ...(SETTINGS.setup_missing || []).filter((m) => m.kind === "invalid").map((m) => [m.key, m.message]),
    ...(SETTINGS.errors || []).map((e) => [e.key, e.message])]);
  const status = (key) => missing[key] || invalid[key]
    ? `<span class="tag req">needed</span>` : `<span class="tag ok">✓ ${editing ? "saved" : "done"}</span>`;
  $("#setup-title").textContent = editing ? "Credentials" : "Set up Play Pipeline";
  $("#setup-later").textContent = editing ? "Close" : "Later";
  $("#setup-save").textContent = editing ? "Save changes" : "Save and continue";
  $("#setup-intro").innerHTML = (reason ? `<strong>${esc(reason)}</strong> ` : "") + (editing
    ? `The credentials every Validate and Deploy uses, saved in <code>${esc(SETTINGS.path)}</code>. ` +
      `Change a value and press Save changes. A blank API-key field keeps the saved key; a new key ` +
      `file replaces the saved one only after the pipeline's loader accepts it.`
    : `A run needs these four settings. They are saved to <code>${esc(SETTINGS.path)}</code> on this ` +
      `machine and read by every Validate and Deploy; change them later under Credentials.`);
  const sa = SETTINGS.service_account || {};
  $("#setup-fields").innerHTML = SETUP_KEYS.map((key) => {
    const f = settingOf(key), msg = invalid[key] || "";
    const need = !invalid[key] && missing[key] ? `<span class="set-doc">${esc(missing[key].message)}</span>` : "";
    if (key === SA_KEY) return `
      <div class="setup-field" data-setup-field="${key}">
        <span class="set-key"><code>${key}</code>${status(key)}</span>
        ${sa.client_email ? `<span class="set-doc">Saved: <code>${esc(sa.path)}</code>, service account ` +
                            `<code>${esc(sa.client_email)}</code></span>` : ""}
        <button type="button" class="add" data-sa-upload>${sa.client_email ? "Replace key file (.json)…" : "Upload key file (.json)…"}</button>
        <span class="set-doc">${esc(f.doc)}</span>${need}
        <span class="field-msg">${esc(msg)}</span><span class="field-ok"></span>
      </div>`;
    return `
      <label class="setup-field" data-setup-field="${key}">
        <span class="set-key"><code>${key}</code>${status(key)}</span>
        <input data-setup="${key}" spellcheck="false" ${f.secret
          ? `type="password" autocomplete="new-password" value="${escAttr(typed[key] || "")}" placeholder="${escAttr(f.is_set ? f.value + " — blank keeps it" : "paste the key")}"`
          : `value="${escAttr(key in typed ? typed[key] : f.value)}"`}>
        <span class="set-doc">${esc(f.doc)}</span>${need}
        <span class="field-msg">${esc(msg)}</span>
      </label>`;
  }).join("");
  $("#setup-backdrop").classList.remove("hidden");
  const first = $$("#setup-fields [data-setup]").find((i) => !i.value) || $("#setup-save");
  first.focus();
}
function setupFieldMessage(key, text, ok = false) {
  const box = $(`#setup-fields [data-setup-field="${key}"]`);
  if (box) box.querySelector(ok ? ".field-ok" : ".field-msg").textContent = text;
}
async function saveSetup(e) {
  e.preventDefault();
  const btn = $("#setup-save");
  btn.disabled = true;
  try {
    const values = {}, typed = {}, wasReady = SETTINGS.ready;
    $$("#setup-fields [data-setup]").forEach((i) => {
      const v = i.value.trim();
      typed[i.dataset.setup] = v;
      if (i.type !== "password" || v) values[i.dataset.setup] = v;   // a blank key field keeps the saved key
    });
    const res = await api("/api/settings", { values });
    await loadSettings();
    if (res.ok === false || res.error) {                  // nothing was written: keep every typed value
      openSetup("Not saved: fix the value below.", typed);
      for (const x of res.errors || [{ key: "PLAY_DEVELOPER_ID", message: res.error }]) setupFieldMessage(x.key, x.message);
      return;
    }
    if (!SETTINGS.ready) return openSetup("Saved. Still needed:");
    closeSetup();
    if (wasReady) {
      return modal("ok", res.changed.length ? "Credentials saved" : "Nothing changed", res.changed.length
        ? dl([["File", `<code>${esc(SETTINGS.path)}</code>`], ["Changed", codes(res.changed)]]) +
          `<p class="note">The next Validate or Deploy uses the new values; no restart.</p>`
        : `<p>The values are the same as the saved ones.</p>`);
    }
    modal("ok", "Setup complete", `<p>Saved to <code>${esc(SETTINGS.path)}</code>. Validate and Deploy use these ` +
      `values from now on; change them under Credentials.</p>`);
  } finally {
    btn.disabled = false;
  }
}
async function uploadServiceAccount(file) {
  const r = await api("/api/settings/service-account", { json: await file.text() });
  await loadSettings();
  const ok = r.ok === true;
  const text = ok ? `Saved ${r.key_path} (${r.client_email}).`
                  : (r.error || (r.errors || []).map((x) => x.message).join(" · "));
  if (SA_CONTEXT === "setup" && !$("#setup-backdrop").classList.contains("hidden")) {
    setupFieldMessage(SA_KEY, ok ? "" : text);
    setupFieldMessage(SA_KEY, ok ? text : "", true);
    const tag = $(`#setup-fields [data-setup-field="${SA_KEY}"] .tag`);
    if (ok && tag) { tag.className = "tag ok"; tag.textContent = "✓ done"; }
  } else {
    modal(ok ? "ok" : "err", ok ? "Service-account key saved" : "Key not saved", `<p>${esc(text)}</p>` +
      (ok ? "" : `<p class="note">Nothing was written. Download a JSON key for the service account in Google Cloud Console.</p>`));
  }
}

async function saveSettings() {
  const values = {}, wasNew = !SETTINGS.exists;
  $$("#set-fields [data-env]").forEach((i) => {
    const v = i.value.trim();
    if (i.dataset.secret) { if (v) values[i.dataset.env] = v; }          // blank = keep the saved secret
    else if (v !== i.dataset.saved) values[i.dataset.env] = v;
  });
  if (!Object.keys(values).length && !wasNew)
    return modal("info", "Nothing to save", "<p>No setting was changed.</p>");
  const res = await api("/api/settings", { values });
  if (res.error) return modal("err", "Not saved", `<p>${esc(res.error)}</p>`);
  if (!res.ok) {
    $$("#set-fields .field-msg").forEach((m) => (m.textContent = ""));
    $$("#set-fields input").forEach((i) => i.classList.remove("invalid"));
    for (const e of res.errors) {
      const i = $(`#set-fields [data-env="${e.key}"]`);
      if (!i) continue;
      i.classList.add("invalid");
      const m = i.closest("label").querySelector(".field-msg");
      m.textContent = m.textContent ? `${m.textContent} · ${e.message}` : e.message;
    }
    return modal("err", `Not saved — ${res.errors.length} invalid value${res.errors.length > 1 ? "s" : ""}`,
      issuesHtml(res.errors.map((e) => ({ field: e.key, message: e.message }))) +
      `<p class="note">Nothing was written. Fix the highlighted settings and save again.</p>`);
  }
  await loadSettings();
  modal("ok", "Settings saved", dl([
    ["File", `<code>${esc(res.path)}</code>`],
    ["Changed", res.changed.length ? codes(res.changed)
                                   : wasNew ? "nothing — file created from the template" : "nothing — same values as saved"],
  ]) + (res.warnings.length ? `<p class="note">Still to fix before a full run:</p>` +
        issuesHtml(res.warnings.map((w) => ({ field: w.key, message: w.message }))) : "") +
    `<p class="note">The next Validate or Deploy reads the new values — no restart needed.</p>`);
}

/* ---------- theme + nav (stock behaviour) ---------- */
/* ---------- wiring ---------- */
window.addEventListener("DOMContentLoaded", async () => {
  $$("button.add").forEach((b) => (b.onclick = () => addRow(b.dataset.list)));
  $("#mobile-toggle").onclick = () => $("#sidebar").classList.toggle("open");
  $("#sidebar-nav").addEventListener("click", (e) => {
    const item = e.target.closest("[data-target]");
    if (!item) return;
    $$(".nav-item").forEach((n) => n.classList.remove("active"));
    item.classList.add("active");
    const sec = $("#" + item.dataset.target);
    if (sec) {
      sec.open = true;
      // Land just below the sticky top bar (its real height, desktop or mobile).
      const offset = $(".topbar").getBoundingClientRect().height - 6;
      window.scrollTo({ top: sec.getBoundingClientRect().top + window.scrollY - offset, behavior: "smooth" });
    }
    $("#sidebar").classList.remove("open");
  });
  // Scroll-spy, as in the stock dashboard: the active nav item follows the section in view.
  const spy = $$("#sidebar-nav [data-target]").map((btn) => ({ btn, el: document.getElementById(btn.dataset.target) }))
                                            .filter((x) => x.el);
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const match = spy.find((x) => x.el === entry.target);
      if (match) { $$(".nav-item").forEach((n) => n.classList.remove("active")); match.btn.classList.add("active"); }
    }
  }, { rootMargin: "-20% 0px -60% 0px" });
  spy.forEach((x) => observer.observe(x.el));
  document.addEventListener("click", (e) => {        // tap outside closes the mobile sidebar
    const sb = $("#sidebar");
    if (sb.classList.contains("open") && !sb.contains(e.target) && !e.target.closest("#mobile-toggle"))
      sb.classList.remove("open");
  });
  const setLoaded = (on) => {
    const b = $("#btn-import");
    b.textContent = on ? "✓ Loaded" : "Load into Form";
    b.classList.toggle("is-loaded", on);
  };
  const loadJSON = (text, label) => {
    let o;
    try { o = JSON.parse(text); }
    catch (e) {
      setLoaded(false);
      $("#result-banner").className = "banner err";
      $("#result-banner").textContent = `Could not parse ${label}: ${e.message} — form unchanged.`;
      return modal("err", "Not valid JSON", `<p>${esc(e.message)}</p><p class="note">Nothing was loaded — the form is unchanged.</p>`);
    }
    if (!o || typeof o !== "object" || Array.isArray(o)) {
      setLoaded(false);
      return modal("err", "Not a play_input.json", "<p>The JSON must be an object with sections like <code>app</code>, <code>concept</code>, <code>release</code>.</p><p class=\"note\">Nothing was loaded.</p>");
    }
    fillForm(o);
    clearFieldErrors();
    VALIDATED = new Set(); LIVE_OK = new Set();             // new data: nothing is proven yet
    markFillState(); liveCheck();
    $("#import-json").value = JSON.stringify(o, null, 2);   // the box always shows what the form holds
    $("#export-json").classList.add("hidden");               // an earlier export is now stale
    $("#result-banner").className = "banner ok";
    $("#result-banner").textContent = `✓ Loaded ${label} into the form — review, then Validate or Deploy.`;
    setLoaded(true);
    updateSummary();
  };
  $("#import-json").addEventListener("input", () => setLoaded(false));   // edited text is not loaded yet
  $("#import-file").onchange = (e) => {
    const file = e.target.files[0]; if (!file) return;
    $("#import-file-name").textContent = file.name;
    const r = new FileReader();
    r.onload = () => loadJSON(String(r.result), file.name);
    r.readAsText(file);
  };
  $("#btn-import").onclick = () => loadJSON($("#import-json").value || "", "pasted JSON");
  $("#btn-export").onclick = () => {           // stock: show the form as the JSON it would submit
    const pre = $("#export-json");
    pre.textContent = JSON.stringify(buildInput(), null, 2);
    pre.classList.remove("hidden");
  };
  $("#btn-example").onclick = async () => {
    const d = await api("/api/defaults");
    if (d.example) loadJSON(JSON.stringify(d.example), "the example");
  };
  $("#btn-validate").onclick = doValidate;
  $("#btn-deploy").onclick = doDeploy;
  const edited = (target) => {                              // any change to the form's data
    const d = target.closest("details");
    if (!d || d.id === "sec-import") return;                // the paste box is not form data
    VALIDATED.delete(d.id);                                 // a passed Validate no longer covers this card
    updateSummary(); scheduleLive();
  };
  $("#f").addEventListener("input", (e) => edited(e.target));
  $("#f").addEventListener("change", (e) => edited(e.target));
  $("#f").addEventListener("click", (e) => {             // capture: find the card before × removes its row
    if (e.target.matches(".del, button.add")) { const t = e.target.closest("details"); setTimeout(() => edited(t)); }
  }, true);
  $("#run-pill").onclick = () => {
    if (!$("#run-panel").classList.contains("hidden")) $("#run-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  };
  $("#btn-stop").onclick = () => api("/api/runs/" + $("#btn-stop").dataset.run + "/stop", {});
  $("#modal-ok").onclick = closeModal;
  $("#modal-backdrop").addEventListener("click", (e) => { if (e.target.id === "modal-backdrop") closeModal(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#modal-backdrop").classList.contains("hidden")) closeModal(); else closeSetup();
  });

  $("#settings-form").addEventListener("submit", (e) => { e.preventDefault(); saveSettings(); });   // Save or Enter
  $("#btn-settings-reload").onclick = async () => renderSettings(await api("/api/settings"));
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-open-settings]")) openSettings();
    if (e.target.closest("[data-open-setup]")) { $("#sidebar").classList.remove("open"); openSetup(); }
    if (e.target.closest("[data-sa-upload]")) {
      SA_CONTEXT = e.target.closest("#setup-backdrop") ? "setup" : "settings";
      $("#sa-file").value = "";
      $("#sa-file").click();
    }
  });
  $("#sa-file").onchange = () => { const f = $("#sa-file").files[0]; if (f) uploadServiceAccount(f); };
  $("#setup-form").addEventListener("submit", saveSetup);
  $("#setup-later").onclick = closeSetup;
  await loadSettings();
  if (!SETTINGS.ready) openSetup();                  // first run, or a required setting went missing
  ["features", "changelog", "phone", "seven", "ten"].forEach((l) => { if (!$(`#list-${l} .row`)) addRow(l); });
  DATA_SECTIONS.forEach((id) => document.getElementById(id).classList.add("stateful"));
  markFillState();                                          // fresh form: every data card starts white
});
