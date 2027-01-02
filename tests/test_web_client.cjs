const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function element() {
  return {
    disabled: false,
    hidden: false,
    checked: false,
    textContent: "",
    listeners: {},
    addEventListener(event, handler) { this.listeners[event] = handler; },
  };
}

test("a failed rerun cannot expose the previous report", async () => {
  const nodes = new Map();
  const get = selector => {
    if (!nodes.has(selector)) nodes.set(selector, element());
    return nodes.get(selector);
  };
  const form = get("#run-form");
  form.querySelector = () => get("#submit");
  const offline = get("#offline-assist");
  offline.disabled = true;
  const gemini = get("#gemini-assist");
  gemini.disabled = true;
  const results = get("#results");
  results.hidden = true;
  const suggestion = get("#assistant-result");
  suggestion.hidden = true;
  let downloaded = 0;
  let completeAssistant;
  const assistantResponse = new Promise(resolve => { completeAssistant = resolve; });
  const reports = [
    {
      ok: true,
      body: {
        samples_per_service: 1,
        local: {outcomes: {connected: 1}, median_successful_connect_ms: 1, median_resolved_dns_ms: 1},
        remote: {outcomes: {connected: 1}, median_successful_connect_ms: 1, median_resolved_dns_ms: 1},
        assessment: "Both accepted the connection.",
      },
    },
    {ok: false, body: {error: "Diagnostic evidence is unavailable"}},
  ];
  const context = {
    document: {
      querySelector: get,
      createElement: () => ({click() { downloaded++; }}),
    },
    FormData: class { get(key) { return {local_port: "8765", remote_port: "8766", samples: "1"}[key]; } },
    fetch: async url => {
      if (url === "/api/assistant/status") return {json: async () => ({gemini_available: false, gemini_calls_remaining: 0})};
      if (url === "/api/assistant") return assistantResponse;
      assert.equal(url, "/api/runs");
      const next = reports.shift();
      return {ok: next.ok, json: async () => next.body};
    },
    URL: {createObjectURL: () => "blob:test", revokeObjectURL() {}},
    Blob: class {},
  };
  const source = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8");
  vm.runInNewContext(source, context);

  const submit = () => form.listeners.submit({preventDefault() {}});
  await submit();
  assert.equal(results.hidden, false);
  assert.equal(offline.disabled, false);
  get("#download").listeners.click();
  assert.equal(downloaded, 1);
  const pendingSuggestion = offline.listeners.click();
  assert.equal(offline.disabled, true);

  await submit();
  completeAssistant({
    ok: true,
    json: async () => ({
      source: "local rules", summary: "Old result", confidence: "observed",
      evidence_ids: ["local.outcomes"], limitations: [],
      action: {title: "Old action", instruction: "Old instruction"},
    }),
  });
  await pendingSuggestion;
  assert.equal(results.hidden, true);
  assert.equal(suggestion.hidden, true);
  assert.equal(get("#assistant-status").textContent, "Run a measurement before requesting another step.");
  assert.equal(offline.disabled, true);
  assert.equal(gemini.disabled, true);
  assert.equal(get("#download").disabled, true);
  get("#download").listeners.click();
  assert.equal(downloaded, 1);
});

test("radio grid layout respects the hidden state between snapshots", () => {
  const css = fs.readFileSync(path.join(__dirname, "../web/style.css"), "utf8");
  // An unconditional grid display overrides the browser's hidden attribute.
  assert.doesNotMatch(css, /\.radio-grid\s*\{[^}]*display:\s*grid/);
  assert.match(css, /\.radio-grid:not\(\[hidden\]\)\s*\{[^}]*display:\s*grid/);
});
