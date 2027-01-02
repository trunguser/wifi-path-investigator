const form = document.querySelector("#run-form");
const statusNode = document.querySelector("#status");
const resultsNode = document.querySelector("#results");
const downloadButton = document.querySelector("#download");
let latestReport = null;
let geminiAvailable = false;
const offlineButton = document.querySelector("#offline-assist");
const geminiButton = document.querySelector("#gemini-assist");
const consent = document.querySelector("#gemini-consent");

let assistantPending = false;

function updateAssistantButtons() {
  offlineButton.disabled = assistantPending || !latestReport;
  geminiButton.disabled = offlineButton.disabled || !geminiAvailable || !consent.checked;
}

fetch("/api/assistant/status")
  .then(response => response.json())
  .then(status => {
    geminiAvailable = status.gemini_available && status.gemini_calls_remaining > 0;
    updateAssistantButtons();
    if (!geminiAvailable) document.querySelector("#assistant-status").textContent = "Local rules are ready. Gemini is not configured or this session reached its call limit.";
  })
  .catch(() => {
    document.querySelector("#assistant-status").textContent = "Assistant status is unavailable.";
  });

consent.addEventListener("change", updateAssistantButtons);

function describe(summary) {
  const counts = Object.entries(summary.outcomes)
    .filter(([, count]) => count > 0)
    .map(([name, count]) => `${count} ${name}`)
    .join(" · ");
  return counts || "No outcomes recorded";
}

const outcomeNames = ["connected", "refused", "timeout", "dns_error", "connect_error"];

function hasDisplaySummary(summary, samples) {
  const counts = summary?.outcomes;
  if (!counts || Object.keys(counts).length !== outcomeNames.length ||
      !outcomeNames.every(name => Number.isInteger(counts[name]) && counts[name] >= 0) ||
      outcomeNames.reduce((total, name) => total + counts[name], 0) !== samples) return false;

  // Zero milliseconds is a reading. Null means that no sample qualified.
  const median = (value, qualifying) => qualifying === 0
    ? value === null
    : Number.isFinite(value) && value >= 0;
  return median(summary.median_successful_connect_ms, counts.connected) &&
    median(summary.median_resolved_dns_ms, samples - counts.dns_error);
}

function renderSummary(prefix, summary) {
  document.querySelector(`#${prefix}-result`).textContent = describe(summary);
  const median = summary.median_successful_connect_ms;
  document.querySelector(`#${prefix}-metric`).textContent = median === null ? "No successful connection" : `${median} ms median successful connect`;
  const dns = summary.median_resolved_dns_ms;
  document.querySelector(`#${prefix}-dns`).textContent = dns === null ? "No address resolution succeeded" : `${dns} ms median address resolution`;
}

let runRevision = 0;

function invalidateReport() {
  runRevision++;
  resultsNode.hidden = true;
  latestReport = null;
  updateAssistantButtons();
  downloadButton.disabled = true;
  document.querySelector("#assistant-result").hidden = true;
  document.querySelector("#assistant-status").textContent = "Run a measurement before requesting another step.";
}

form.addEventListener("input", () => {
  invalidateReport();
  statusNode.textContent = "Settings changed. Run the investigation to collect new evidence.";
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  invalidateReport();
  const revision = runRevision;
  const data = new FormData(form);
  const body = Object.fromEntries(["local_port", "remote_port", "samples"].map(key => [key, Number(data.get(key))]));
  statusNode.textContent = "Measuring loopback services…";
  form.querySelector("button[type=submit]").disabled = true;
  try {
    const response = await fetch("/api/runs", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    const report = await response.json();
    if (revision !== runRevision) return;
    if (!response.ok) throw new Error(report.error || "The run failed");
    if (report?.samples_per_service !== body.samples || typeof report?.assessment !== "string" ||
        !report.assessment.trim() || !hasDisplaySummary(report.local, body.samples) ||
        !hasDisplaySummary(report.remote, body.samples)) {
      throw new Error("The report is incomplete. Run the investigation again.");
    }
    renderSummary("local", report.local);
    renderSummary("remote", report.remote);
    document.querySelector("#assessment").textContent = report.assessment;
    statusNode.textContent = `Completed ${report.samples_per_service} samples per group.`;
    latestReport = report;
    downloadButton.disabled = false;
    resultsNode.hidden = false;
    updateAssistantButtons();
    document.querySelector("#assistant-status").textContent = "Choose a next step below.";
    document.querySelector("#assistant-result").hidden = true;
  } catch (error) {
    if (revision === runRevision) statusNode.textContent = `Unable to complete the run: ${error.message}`;
  } finally {
    form.querySelector("button[type=submit]").disabled = false;
  }
});

async function askAssistant(mode) {
  if (assistantPending || !latestReport || (mode === "gemini" && (!geminiAvailable || !consent.checked))) return;
  const reportAtStart = latestReport;
  assistantPending = true;
  document.querySelector("#assistant-result").hidden = true;
  const message = document.querySelector("#assistant-status");
  message.textContent = mode === "gemini" ? "Waiting for Gemini…" : "Applying local rules…";
  updateAssistantButtons();
  try {
    const response = await fetch("/api/assistant", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        mode,
        report: reportAtStart,
        provider_consent: mode === "gemini" && consent.checked
      })
    });
    const result = await response.json();
    if (latestReport !== reportAtStart) return;
    if (!response.ok) throw new Error(result.error || "Assistant request failed");
    document.querySelector("#assistant-source").textContent = result.source;
    document.querySelector("#assistant-summary").textContent = result.summary;
    document.querySelector("#assistant-evidence").textContent = `Confidence: ${result.confidence}. Evidence: ${result.evidence_ids.join(", ")}. ${result.limitations.join(" ")}`;
    document.querySelector("#assistant-step").textContent = result.action.title;
    document.querySelector("#assistant-instruction").textContent = result.action.instruction;
    document.querySelector("#assistant-result").hidden = false;
    message.textContent = "Suggested next step is ready.";
  } catch (error) {
    if (latestReport === reportAtStart) message.textContent = `Assistant unavailable: ${error.message}`;
  } finally {
    assistantPending = false;
    if (mode === "gemini") geminiAvailable = false;
    updateAssistantButtons();
    if (mode === "gemini") {
      const status = await fetch("/api/assistant/status").then(response => response.json()).catch(() => ({gemini_calls_remaining: 0}));
      geminiAvailable = status.gemini_available && status.gemini_calls_remaining > 0;
      updateAssistantButtons();
    }
  }
}

offlineButton.addEventListener("click", () => askAssistant("offline"));
geminiButton.addEventListener("click", () => askAssistant("gemini"));

document.querySelector("#wifi-snapshot").addEventListener("click", async event => {
  const button = event.currentTarget;
  const status = document.querySelector("#wifi-status");
  const results = document.querySelector("#wifi-results");
  button.disabled = true;
  results.hidden = true;
  status.textContent = "Reading CoreWLAN measurements…";
  try {
    const response = await fetch("/api/wifi/snapshot", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: "{}"
    });
    const snapshot = await response.json();
    if (!response.ok) throw new Error(snapshot.error || "Measurement failed");
    if (!snapshot.available) {
      status.textContent = snapshot.reason;
      return;
    }
    const values = snapshot.measurements;
    document.querySelector("#wifi-rssi").textContent = values.rssi_dbm;
    document.querySelector("#wifi-noise").textContent = values.noise_dbm;
    document.querySelector("#wifi-snr").textContent = values.snr_db;
    document.querySelector("#wifi-channel").textContent = values.channel;
    document.querySelector("#wifi-rate").textContent = values.transmit_rate_mbps;
    results.hidden = false;
    status.textContent = "Snapshot collected. Repeat under a controlled condition before comparing values.";
  } catch (error) {
    status.textContent = `Unable to collect Wi-Fi measurements: ${error.message}`;
  } finally {
    button.disabled = false;
  }
});

downloadButton.addEventListener("click", () => {
  if (!latestReport) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(latestReport, null, 2)], {type: "application/json"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "loopback-investigation.json";
  link.click();
  URL.revokeObjectURL(url);
});
