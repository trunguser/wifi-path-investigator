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

test("editing run inputs invalidates both completed and pending evidence", async () => {
  const nodes = new Map();
  const get = key => {
    if (!nodes.has(key)) nodes.set(key, element());
    return nodes.get(key);
  };
  const form = get("#run-form");
  form.querySelector = get;
  const fields = {local_port: "8765", remote_port: "8766", samples: "1"};
  const summary = {outcomes: {connected: 1}, median_successful_connect_ms: 1, median_resolved_dns_ms: 1};
  const report = {samples_per_service: 1, local: summary, remote: summary, assessment: "Connected"};
  let respond;
  const context = {
    document: {querySelector: get},
    FormData: class { get(key) { return fields[key]; } },
    fetch: async url => {
      if (url === "/api/assistant/status") return {json: async () => ({gemini_available: true, gemini_calls_remaining: 2})};
      assert.equal(url, "/api/runs");
      return new Promise(resolve => { respond = () => resolve({ok: true, json: async () => report}); });
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"), context);
  get("#gemini-consent").checked = true;
  const submit = () => form.listeners.submit({preventDefault() {}});
  function edit(port) {
    fields.remote_port = port;
    form.listeners.input?.();
  }
  function checkInvalidated() {
    assert.equal(get("#results").hidden, true);
    assert.equal(get("#assistant-result").hidden, true);
    for (const id of ["#offline-assist", "#gemini-assist", "#download"]) assert.equal(get(id).disabled, true);
    assert.match(get("#status").textContent, /changed/i);
  }
  const first = submit();
  respond();
  await first;
  assert.equal(get("#results").hidden, false);
  get("#assistant-result").hidden = false;
  edit("8767");
  checkInvalidated();
  const pending = submit();
  edit("8768");
  respond();
  await pending;
  checkInvalidated();
  const fresh = submit();
  respond();
  await fresh;
  assert.equal(get("#results").hidden, false);
  assert.equal(get("#download").disabled, false);
});

test("medians show distinct contributing populations including zero-ms observations", () => {
  const nodes = {};
  const get = id => nodes[id] ??= element();
  const context = {document: {querySelector: get}, fetch: () => new Promise(() => {})};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"), context);
  context.renderSummary("local", {
    outcomes: {connected: 1, refused: 2, dns_error: 1},
    median_successful_connect_ms: 0, median_resolved_dns_ms: 1.2,
  });
  assert.match(get("#local-metric").textContent, /^0 ms .*1 of 4 samples/);
  assert.match(get("#local-dns").textContent, /3 of 4 samples/);
  context.renderSummary("local", {
    outcomes: {connected: 0, dns_error: 4},
    median_successful_connect_ms: null, median_resolved_dns_ms: null,
  });
  assert.match(get("#local-metric").textContent, /^No successful/);
  assert.match(get("#local-dns").textContent, /^No address/);
});

test("a replacement assistant request hides old advice until a fresh success", async () => {
  const nodes = new Map();
  const get = key => {
    if (!nodes.has(key)) nodes.set(key, element());
    return nodes.get(key);
  };
  const form = get("#run-form");
  form.querySelector = get;
  const summary = {outcomes: {connected: 1}, median_successful_connect_ms: 1, median_resolved_dns_ms: 1};
  const report = {samples_per_service: 1, local: summary, remote: summary, assessment: "Connected"};
  const suggestion = {source: "local rules", summary: "First", confidence: "observed",
    evidence_ids: ["local.outcomes"], limitations: [], action: {title: "Check", instruction: "Repeat"}};
  const ok = value => ({ok: true, json: async () => value});
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const replies = [ok(suggestion), pending, ok({...suggestion, summary: "Fresh"})];
  const context = {
    document: {querySelector: get},
    FormData: class { get(key) { return {local_port: "8765", remote_port: "8766", samples: "1"}[key]; } },
    fetch: async url => {
      if (url === "/api/assistant/status") return ok({gemini_available: true, gemini_calls_remaining: 3});
      if (url === "/api/runs") return ok(report);
      assert.equal(url, "/api/assistant");
      return replies.shift();
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8"), context);
  await form.listeners.submit({preventDefault() {}});
  const offline = get("#offline-assist");
  const gemini = get("#gemini-assist");
  const consent = get("#gemini-consent");
  const panel = get("#assistant-result");
  await offline.listeners.click();
  assert.equal(panel.hidden, false);
  consent.checked = true;
  consent.listeners.change();
  const waiting = gemini.listeners.click();
  assert.equal(panel.hidden, true);
  consent.checked = false;
  consent.listeners.change();
  consent.checked = true;
  consent.listeners.change();
  assert.equal(gemini.disabled, true);
  finish({ok: false, json: async () => ({error: "No suggestion"})});
  await waiting;
  assert.equal(panel.hidden, true);
  assert.match(get("#assistant-status").textContent, /No suggestion/);
  assert.equal(offline.disabled, false);
  await offline.listeners.click();
  assert.equal(panel.hidden, false);
  assert.equal(get("#assistant-summary").textContent, "Fresh");
});
