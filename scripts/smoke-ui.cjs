/**
 * Smoke test for the interface switch: the app must render, switch from search to
 * the chat and back (through Settings and through the header's mode switch), survive a
 * reload in each mode, and do chat turns (one the library answers, one it cannot cover) and one search, with no console error,
 * failed load or renderer crash along the way. It also checks what the shelved graph screens must no longer show (no "Open map"
 * or "Compare"), that the connected papers arrive in a second step without taking focus, that the passages panel has its
 * "Connected papers" tab, and that Library shows its build section without a review list. The stored interface setting is put back.
 *
 *   npm run smoke:ui            # needs the backend on :8000 and Vite on :5173 (npm run dev)
 *   npm run smoke:ui -- --no-chat   # skip the chat turn (no model set up)
 *
 * Runs the repo's own Electron offscreen. Exits 1 on any failure, 2 when a server is down.
 */
const { app, BrowserWindow } = require("electron");
const fs = require("fs");
const os = require("os");
const path = require("path");

const arg = (name, fallback) => { const i = process.argv.indexOf(name); return i === -1 ? fallback : process.argv[i + 1]; };
const APP = arg("--app", "http://localhost:5173/");
const API = arg("--api", "http://localhost:8000");
const NO_CHAT = process.argv.includes("--no-chat");
const QUERY = arg("--query", "learning");
const CHAT = arg("--chat", "What are the central themes in the current LLM de-anonymisation research?"); // something the library answers
const UNCOVERED = arg("--uncovered", "what is the chemistry behind sourdough fermentation?"); // nothing in a research library covers this

const problems = [];
const warnings = [];
const steps = [];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function preflight() {
  for (const [name, url, hint] of [["backend", `${API}/health`, "npm run dev:backend"], ["frontend", APP, "npm run dev:frontend"]]) {
    try {
      const r = await fetch(url);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
    } catch (e) {
      console.error(`${name} is not answering at ${url} (${e.message}). Start it with: ${hint}`);
      process.exit(2);
    }
  }
}

async function settings(patch) {
  const r = await fetch(`${API}/api/settings`, patch ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) } : undefined);
  return r.json();
}

async function main() {
  await preflight();
  const before = (await settings()).interfaceMode || "desk";
  const win = new BrowserWindow({ show: false, width: 1440, height: 820, webPreferences: { offscreen: true } });
  const wc = win.webContents;
  wc.on("console-message", (_e, level, message, line, source) => {
    // The CSP warning is the harness's: the app's main process sets the policy on its own window.
    if (level < 2 || /Download the React DevTools|\[vite\]|Electron Security Warning/.test(message)) return;
    (level === 3 ? problems : warnings).push(`console ${level === 3 ? "error" : "warning"}: ${message.slice(0, 300)} (${path.basename(source || "")}:${line})`);
  });
  wc.on("did-fail-load", (_e, code, desc, url) => problems.push(`failed to load ${url}: ${desc} (${code})`));
  wc.on("render-process-gone", (_e, d) => problems.push(`renderer gone: ${d.reason}`));
  wc.on("unresponsive", () => problems.push("renderer unresponsive"));

  const js = (code) => wc.executeJavaScript(code).catch((e) => { problems.push(`script failed: ${String(e).slice(0, 160)}`); return undefined; });
  const until = async (name, code, ms = 30000) => {
    const started = Date.now();
    while (Date.now() - started < ms) {
      if (await js(code)) { steps.push(`ok   ${name}`); return true; }
      await wait(250);
    }
    steps.push(`FAIL ${name} (after ${ms / 1000} s)`);
    problems.push(`timed out: ${name}`);
    const shot = path.join(os.tmpdir(), `smoke-ui-${name.replace(/\W+/g, "-")}.png`);
    fs.writeFileSync(shot, (await wc.capturePage()).toPNG());
    steps.push(`     screenshot: ${shot}`);
    return false;
  };
  const click = (selector) => js(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.click(); return true; })()`);
  const toSettings = async () => { await click("button[aria-label='Settings']"); await until("settings page opens", `!!document.querySelector("input[name=interfaceMode]")`); };
  const chooseMode = async (mode) => {
    await click(`input[name=interfaceMode][value=${mode}]`);
    await until(`setting saved as ${mode}`, `document.querySelector("input[name=interfaceMode][value=${mode}]")?.checked === true`);
    await wait(600); // the save round-trips to the backend before the shell can follow it
    await click("button.btn"); // "← Back to …", the first button on the page
  };

  try {
    await settings({ interfaceMode: "desk" });
    await win.loadURL(APP);
    await until("search interface renders", `!!document.querySelector(".desk .query-desk")`);

    // Settings → legacy chat
    await toSettings();
    await chooseMode("chat");
    await until("chat renders after the switch", `!!document.querySelector(".desk .chat-input__textarea")`);
    await win.reload();
    await until("chat renders after a reload", `!!document.querySelector(".desk .chat-input__textarea")`);

    if (!NO_CHAT) {
      const answers = () => js(`document.querySelectorAll(".message--assistant:not([aria-busy])").length`);
      const ask = async (name, text, ms) => {
        const had = (await answers()) || 0;
        await js(`document.querySelector(".chat-input__textarea").focus()`);
        wc.insertText(text);
        await wait(300);
        await js(`document.querySelector(".chat-input__textarea").dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }))`);
        const started = Date.now();
        const ok = await until(name, `document.querySelectorAll(".message--assistant:not([aria-busy])").length > ${had} || !!document.querySelector(".chat-view__error")`, ms);
        steps.push(`     ${((Date.now() - started) / 1000).toFixed(1)} s`);
        if (await js(`!!document.querySelector(".chat-view__error")`)) problems.push(`${name}: the chat showed an error`);
        return ok;
      };
      const lastAnswer = `[...document.querySelectorAll(".message--assistant:not([aria-busy])")].pop()`;

      // A new session, so the turns neither join the owner's last conversation nor inherit its scope.
      await click(".sessions > button");
      await click(".sessions__head .btn--primary");
      await until("a new session is open", `!document.querySelector(".sessions__menu") && !document.querySelector(".message")`);
      // Items attached as context scope the answer, and the fixed reply only covers the whole library.
      const scoped = await js(`!!document.querySelector(".chat-view__scope")`);
      if (scoped) warnings.push("the chat is scoped to attached items (the context tray), so the uncovered-question check was skipped; clear the context to run it");
      await ask("chat turn gets an answer", CHAT, 90000);
      if (!(await js(`!!${lastAnswer}?.querySelector(".citation-ref a[href^='zotero://']")`))) problems.push("the chat answer has no source number linking to a source");
      else steps.push("ok   the chat answer has a source number that links to a source");

      // The library cannot cover this: a fixed reply, with no model call, so it comes back at once.
      if (!scoped) {
        const started = Date.now();
        await ask("an uncovered question gets the fixed reply", UNCOVERED, 20000);
        if (!(await js(`/matched this closely enough to answer from/.test(${lastAnswer}?.textContent || "")`))) problems.push(`the uncovered question did not get the fixed reply, but: ${(await js(`(${lastAnswer}?.textContent || "").slice(0, 200)`))}`);
        if (Date.now() - started > 10000) problems.push(`the fixed reply took ${((Date.now() - started) / 1000).toFixed(1)} s, which means a model was called`);
      }
    }

    // The mode switch in the header
    await click(".segmented button[data-mode='desk']");
    await until("search renders from the mode switch", `!!document.querySelector(".desk .query-desk")`);

    // Settings → legacy chat → Settings → search
    await toSettings();
    await chooseMode("chat");
    await until("chat renders a second time", `!!document.querySelector(".desk .chat-input__textarea")`);
    await toSettings();
    await chooseMode("desk");
    await until("search interface renders after switching back", `!!document.querySelector(".desk .query-desk")`);
    await win.reload();
    await until("search interface renders after a reload", `!!document.querySelector(".desk .query-desk")`);

    await js(`const t = document.querySelector("#desk-query"); t.focus();`);
    wc.insertText(QUERY);
    await wait(300);
    await click("form[role=search] button[type=submit]");
    await until("a search returns and the reading shows", `!!document.querySelector(".reading") && !document.querySelector(".loading-rule")`, 90000);

    // The list comes first; the connected papers follow from a second request.
    const noShelved = `![...document.querySelectorAll("button, a, [role=button]")].some((el) => /^(Open map|Compare)$/.test((el.textContent || "").trim())) && !document.querySelector("[data-open-map], [data-compare]")`;
    await until("a search returns its list", `!!document.querySelector(".bibliography .row__select")`, 90000);
    const listAt = Date.now();
    const focusAtList = await js(`(() => { const a = document.activeElement; window.__focusAtList = a; return a && a !== document.body ? a.tagName + "." + a.className : "body"; })()`);
    steps.push(`     list shown; quiet line ${(await js(`document.body.innerText.includes("Looking for connected papers")`)) ? "present" : "absent"}`);
    await until("the quiet line gives way to the connected block, or to nothing", `!document.body.innerText.includes("Looking for connected papers")`, 20000);
    steps.push(`     ${((Date.now() - listAt) / 1000).toFixed(1)} s after the list`);
    const connectedShown = await js(`!!document.querySelector("[aria-label='Connected to these results']")`);
    steps.push(`     connected block: ${connectedShown ? "shown" : "none for this search"}`);
    if (await js(`document.activeElement !== window.__focusAtList || !!document.activeElement.closest("[aria-label='Connected to these results'], .bibliography__status")`)) {
      problems.push(`focus moved when the connected papers arrived (it was on ${focusAtList})`);
    }
    if (!(await js(noShelved))) problems.push("Search still offers Open map or Compare");

    // The passages panel of the first result. A search with no results has no tab to open.
    await click(".bibliography .row__select");
    if (await until("the passages panel has a Connected papers tab", `/^Connected papers/.test(document.querySelector(".evidence [data-tab='connected']")?.textContent || "")`)) {
      await click(".evidence [data-tab='connected']");
      await until("connected papers shows a list or says why it is empty", `!!document.querySelector(".connected .connected__group, .connected .connected__empty")`);
      if (!(await js(noShelved))) problems.push("the passages panel still offers Open map or Compare");
    }

    // Library: the build section, and none of the review lists that were shelved.
    await click("button[aria-label='Library and index']");
    await until("Library shows its build section", `!!document.querySelector("#graph-build-title")`);
    if (await js(`!!document.querySelector(".review, .review__answers, #corrections-title")`)) problems.push("Library still shows a review or corrections list");
    // The two automatic steps show once the status has loaded; the model steps and their "Look for" list are shelved.
    await until("the build section lists its two steps", `document.querySelectorAll("section[aria-labelledby='graph-build-title'] .build-steps > li").length === 2`);
    if (await js(`/What passages are about|Methods, datasets and sources|Look for/.test(document.querySelector("section[aria-labelledby='graph-build-title']").textContent)`)) problems.push("Library still shows the model steps");
  } finally {
    await settings({ interfaceMode: before });
  }

  console.log(steps.join("\n"));
  if (warnings.length) console.log("\nWarnings (not failures):\n" + [...new Set(warnings)].map((w) => `- ${w}`).join("\n"));
  const unique = [...new Set(problems)];
  if (unique.length) {
    console.log("\nProblems:\n" + unique.map((p) => `- ${p}`).join("\n"));
    process.exitCode = 1;
  } else {
    console.log("\nNo console errors, failed loads or renderer crashes.");
  }
  app.quit();
}

setTimeout(() => { console.error("smoke-ui: gave up after 5 minutes"); process.exit(1); }, 300000);
app.whenReady().then(main).catch((e) => { console.error(e); process.exit(1); });
