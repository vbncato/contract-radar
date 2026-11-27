// Contract Radar UI. All user-supplied text is rendered with textContent, never innerHTML.
"use strict";

const INPUTS = ["old_contract", "new_contract", "dependencies"];
const LABELS = { old_contract: "Old contract", new_contract: "New contract", dependencies: "Workflow dependencies" };
const OUTCOME = {
  impacted: { label: "Impacted", icon: "✕" },
  needs_review: { label: "Needs review", icon: "?" },
  clear: { label: "No impact detected", icon: "✓" },
};
const CLEAR_TEXT = "No impact detected for declared dependencies";

const $ = (id) => document.getElementById(id);
let current = null; // last successful result

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function badge(outcome, long = false) {
  const o = OUTCOME[outcome];
  return el("span", { class: `badge badge--${outcome}` },
    el("span", { class: "badge-icon", "aria-hidden": "true" }, o.icon),
    outcome === "clear" && long ? CLEAR_TEXT : o.label);
}

// ------------------------------------------------------------------ inputs ----

function formatSize(text) {
  const bytes = new TextEncoder().encode(text).length;
  return bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
}

function updateMeta(name) {
  const text = $(name).value;
  $(`meta-${name}`).textContent = text.trim() ? formatSize(text) : (name === "dependencies" ? "Manifest JSON" : "OpenAPI 3.0 / 3.1 JSON");
}

function clearErrors() {
  $("alert").hidden = true;
  $("alert").replaceChildren();
  for (const name of INPUTS) {
    $(`box-${name}`).classList.remove("invalid");
    $(name).removeAttribute("aria-invalid");
    $(`err-${name}`).hidden = true;
    $(`err-${name}`).textContent = "";
  }
}

function showErrors(errors) {
  const items = [];
  for (const err of errors) {
    const name = INPUTS.includes(err.input) ? err.input : null;
    const where = err.location ? ` (${err.location})` : "";
    if (name) {
      $(`box-${name}`).open = true;
      $(`box-${name}`).classList.add("invalid");
      $(name).setAttribute("aria-invalid", "true");
      const box = $(`err-${name}`);
      box.hidden = false;
      box.textContent = (box.textContent ? box.textContent + " " : "") + err.message + where;
    }
    items.push(el("li", {},
      name ? el("button", { type: "button", class: "link", onclick: () => $(name).focus() }, LABELS[name]) : "Request",
      `: ${err.message}${where}`));
  }
  current = null; // never leave a previous result on screen next to an error
  $("results").replaceChildren(el("div", { class: "empty" },
    el("p", { class: "empty-title" }, "No result"), el("p", {}, "Fix the inputs above and compare again.")));
  const alert = $("alert");
  alert.replaceChildren(el("p", { class: "alert-title" }, "The comparison did not run. Fix these inputs:"), el("ul", {}, items));
  alert.hidden = false;
}

// ----------------------------------------------------------------- actions ----

async function loadExample() {
  const name = $("example").value;
  const res = await fetch(`/api/examples/${encodeURIComponent(name)}`);
  if (!res.ok) return showErrors([{ input: "request", message: `Could not load example (${res.status}).` }]);
  const data = await res.json();
  for (const key of INPUTS) { $(key).value = data[key]; updateMeta(key); }
  clearErrors();
  $("compare").focus();
}

async function compareVersions() {
  clearErrors();
  const button = $("compare");
  button.disabled = true;
  button.textContent = "Comparing…";
  try {
    const payload = Object.fromEntries(INPUTS.map((k) => [k, $(k).value]));
    const res = await fetch("/api/compare", {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload),
    });
    const body = await res.json().catch(() => null);
    if (!res.ok) {
      showErrors(body && body.errors ? body.errors : [{ input: "request", message: `Server returned ${res.status}.` }]);
      return;
    }
    current = body;
    renderResult(body);
  } catch (e) {
    showErrors([{ input: "request", message: "Could not reach the server." }]);
  } finally {
    button.disabled = false;
    button.textContent = "Compare versions";
  }
}

// ------------------------------------------------------------------ result ----

function renderResult(result) {
  const s = result.summary;
  const tiles = el("div", { class: "summary" },
    tile("impacted", s.impacted, s.impacted === 1 ? "workflow impacted" : "workflows impacted"),
    tile("clear", s.no_impact, CLEAR_TEXT.toLowerCase()),
    tile("needs_review", s.needs_review, "need manual review"),
    el("div", { class: "tile tile--meta" },
      el("span", { class: "tile-num" }, s.changes),
      el("span", { class: "tile-label" }, `contract ${s.changes === 1 ? "change" : "changes"} found · ${s.workflows} workflows declared`)));

  const list = el("div", { class: "workflows" }, el("h2", {}, "Workflows"),
    result.workflows.length ? result.workflows.map(renderWorkflow) : el("p", { class: "muted" }, "The manifest declares no workflows."));
  const detail = el("aside", { class: "detail", id: "detail", "aria-label": "Selected finding", tabindex: "-1" });
  const board = el("div", { class: "board" }, list, detail);

  $("results").replaceChildren(tiles, board, renderChanges(result.changes));

  const first = document.querySelector(".check--impacted, .check--needs_review");
  if (first) first.click();
  else showPlaceholder();
}

function tile(outcome, count, label) {
  return el("div", { class: `tile tile--${outcome}` },
    el("span", { class: "tile-num" }, count),
    el("span", { class: "tile-label" }, el("span", { class: "badge-icon", "aria-hidden": "true" }, OUTCOME[outcome].icon), " ", label));
}

function renderWorkflow(wf) {
  const findings = wf.steps.reduce((n, st) => n + st.checks.filter((c) => c.outcome !== "clear").length, 0);
  const sub = wf.outcome === "clear" ? CLEAR_TEXT
    : `${findings} ${findings === 1 ? "finding" : "findings"} in ${wf.steps.length} ${wf.steps.length === 1 ? "step" : "steps"}`;
  return el("article", { class: `wf wf--${wf.outcome}` },
    el("header", { class: "wf-head" },
      el("div", { class: "wf-titles" }, el("h3", {}, wf.name), el("p", { class: "wf-sub" }, el("code", {}, wf.id), " · ", sub)),
      badge(wf.outcome)),
    wf.steps.map((st) => renderStep(wf, st)));
}

function renderStep(wf, st) {
  const open = st.checks.filter((c) => c.outcome !== "clear");
  const clear = st.checks.filter((c) => c.outcome === "clear");
  return el("div", { class: "step" },
    el("div", { class: "step-head" },
      el("span", { class: "step-name" }, st.name),
      el("code", { class: "op" }, el("span", { class: `verb verb--${st.method.toLowerCase()}` }, st.method), " ", st.path)),
    open.length ? el("ul", { class: "checks" }, open.map((c) => el("li", {},
      el("button", {
        type: "button", class: `check check--${c.outcome}`, "aria-pressed": "false", "aria-controls": "detail",
        onclick: (e) => selectCheck(e.currentTarget, wf, st, c, e.isTrusted),
      },
        badge(c.outcome),
        el("span", { class: "check-subject" }, c.subject),
        el("span", { class: "check-reason" }, c.reason))))) : null,
    clear.length ? el("details", { class: "clear-list" },
      el("summary", {}, `${clear.length} ${clear.length === 1 ? "dependency" : "dependencies"} checked, no impact detected`),
      el("ul", {}, clear.map((c) => el("li", {}, el("span", { class: "ok", "aria-hidden": "true" }, "✓ "),
        el("code", {}, c.subject), " — ", c.reason)))) : null);
}

function markSelected(button) {
  document.querySelectorAll("[aria-pressed='true']").forEach((b) => b.setAttribute("aria-pressed", "false"));
  if (button) button.setAttribute("aria-pressed", "true");
}

function showPlaceholder() {
  $("detail").replaceChildren(el("div", { class: "detail-empty" },
    el("p", { class: "empty-title" }, CLEAR_TEXT),
    el("p", {}, "No declared step is affected by the changes found. Unregistered changes are still listed below.")));
}

function selectCheck(button, wf, st, check, byUser = false) {
  markSelected(button);
  const change = check.change_id ? current.changes.find((c) => c.id === check.change_id) : null;
  const rule = change ? `Rule ${change.rule} · ${change.rule_title}` : "Could not be verified";
  $("detail").replaceChildren(
    el("div", { class: "detail-head" }, badge(check.outcome), el("span", { class: "rule" }, rule)),
    el("h2", { class: "detail-title" }, check.subject),
    el("dl", { class: "facts" },
      fact("Workflow", wf.name), fact("Step", `${st.name} (${st.id})`),
      fact("Operation", el("code", {}, `${st.method} ${st.path}`)),
      change && change.status ? fact("Response", change.status) : null,
      change && change.field ? fact("Field", el("code", {}, change.field)) : null),
    el("section", { class: "why" }, el("h3", {}, "Why"), el("p", {}, check.reason),
      change ? el("p", { class: "muted" }, change.message) : null),
    check.action ? el("section", { class: "fix" }, el("h3", {}, "What to do"), el("p", {}, check.action)) : null,
    change ? renderDiff(change) : (check.pointer ? pointerBlock(check.pointer) : null));
  if (byUser) revealDetail();
}

function revealDetail() {
  $("detail").focus({ preventScroll: true });
  if (window.matchMedia("(max-width: 980px)").matches) $("detail").scrollIntoView({ behavior: "smooth", block: "start" });
}

function selectChange(button, change) {
  markSelected(button);
  const steps = change.affected_steps.map((ref) => {
    const wf = current.workflows.find((w) => w.id === ref.workflow_id);
    const st = wf && wf.steps.find((s) => s.id === ref.step_id);
    return el("li", {}, wf ? wf.name : ref.workflow_id, " › ", st ? st.name : ref.step_id);
  });
  $("detail").replaceChildren(
    el("div", { class: "detail-head" }, el("span", { class: "rule" }, `Rule ${change.rule} · ${change.rule_title}`)),
    el("h2", { class: "detail-title" }, change.field || `${change.method} ${change.path}`),
    el("dl", { class: "facts" }, fact("Operation", el("code", {}, `${change.method} ${change.path}`)),
      change.status ? fact("Response", change.status) : null),
    el("section", { class: "why" }, el("h3", {}, "Change"), el("p", {}, change.message)),
    el("section", {}, el("h3", {}, "Declared steps affected"),
      steps.length ? el("ul", { class: "plain" }, steps) : el("p", { class: "muted" }, "None of the declared steps depend on this change.")),
    renderDiff(change));
  revealDetail();
}

function fact(name, value) {
  return [el("dt", {}, name), el("dd", {}, value)];
}

function pointerBlock(pointer) {
  return el("section", {}, el("h3", {}, "Where to look"), el("code", { class: "pointer" }, pointer));
}

// Marks which lines of `a` and `b` belong to their longest common subsequence.
// Trailing commas are ignored so that appending to a list does not mark its previous last item as changed.
function commonLines(a, b) {
  const key = (line) => line.replace(/,\s*$/, "");
  const n = a.length, m = b.length;
  const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      dp[i][j] = key(a[i]) === key(b[j]) ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const keepA = new Array(n).fill(false), keepB = new Array(m).fill(false);
  for (let i = 0, j = 0; i < n && j < m;) {
    if (key(a[i]) === key(b[j])) { keepA[i++] = true; keepB[j++] = true; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) i++;
    else j++;
  }
  return [keepA, keepB];
}

// Line-level before/after diff of the two excerpts.
function renderDiff(change) {
  const before = change.old.snippet.split("\n");
  const after = change.new.snippet.split("\n");
  const [keepBefore, keepAfter] = commonLines(before, after);
  const pane = (title, lines, keep, mark, sign, pointer) => {
    const rows = lines.map((line, i) => {
      if (keep[i]) return el("span", { class: "ln" }, el("span", { class: "sign", "aria-hidden": "true" }, " "), line);
      return el("span", { class: `ln ln--${mark}` }, el("span", { class: "sign" }, sign), el("span", { class: "visually-hidden" }, mark === "del" ? "removed: " : "added: "), line);
    });
    return el("figure", { class: `pane pane--${mark}` },
      el("figcaption", {}, el("span", {}, title), el("code", { class: "pointer", title: pointer }, pointer)),
      el("pre", { class: "code diff", tabindex: "0", "aria-label": `${title} excerpt` }, rows));
  };
  return el("section", { class: "diff-wrap" }, el("h3", {}, "Before / after"),
    el("div", { class: "diff-grid" },
      pane("Before (old contract)", before, keepBefore, "del", "−", change.old.pointer),
      pane("After (new contract)", after, keepAfter, "add", "+", change.new.pointer)));
}

function renderChanges(changes) {
  const body = changes.length ? el("ul", { class: "changes-list" }, changes.map((c) => el("li", {},
    el("button", { type: "button", class: "change", "aria-pressed": "false", "aria-controls": "detail",
      onclick: (e) => selectChange(e.currentTarget, c) },
      el("span", { class: `rule-chip rule-chip--${c.rule}` }, `Rule ${c.rule}`),
      el("code", { class: "op" }, el("span", { class: `verb verb--${c.method.toLowerCase()}` }, c.method), " ", c.path,
        c.status ? ` → ${c.status}` : ""),
      el("span", { class: "change-msg" }, c.message),
      el("span", { class: "change-steps" }, c.affected_steps.length
        ? `${c.affected_steps.length} declared ${c.affected_steps.length === 1 ? "step" : "steps"}`
        : "no declared dependency"))))) : el("p", { class: "muted" }, "No changes detected by the three supported rules.");
  return el("section", { class: "changes" },
    el("h2", {}, `Contract changes (${changes.length})`),
    el("p", { class: "muted" }, "Rule A: operation removed · Rule B: request field became required · Rule C: response field removed. Added optional fields are not listed."),
    body);
}

// ------------------------------------------------------------------- setup ----

$("load").addEventListener("click", loadExample);
$("compare").addEventListener("click", compareVersions);
for (const name of INPUTS) {
  $(name).addEventListener("input", () => updateMeta(name));
  $(name).addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); compareVersions(); }
  });
}
