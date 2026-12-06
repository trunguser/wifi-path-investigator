const form = document.querySelector("#run-form");
const statusNode = document.querySelector("#status");
const resultsNode = document.querySelector("#results");
const downloadButton = document.querySelector("#download");
let latestReport = null;

function describe(summary) {
  const counts = Object.entries(summary.outcomes)
    .filter(([, count]) => count > 0)
    .map(([name, count]) => `${count} ${name}`)
    .join(" · ");
  return counts || "No outcomes recorded";
}

function renderSummary(prefix, summary) {
  document.querySelector(`#${prefix}-result`).textContent = describe(summary);
  const median = summary.median_successful_connect_ms;
  document.querySelector(`#${prefix}-metric`).textContent = median === null ? "No successful connection" : `${median} ms median successful connect`;
  const dns = summary.median_resolved_dns_ms;
  document.querySelector(`#${prefix}-dns`).textContent = dns === null ? "No address resolution succeeded" : `${dns} ms median address resolution`;
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const data = new FormData(form);
  const body = Object.fromEntries(["local_port", "remote_port", "samples"].map(key => [key, Number(data.get(key))]));
  statusNode.textContent = "Measuring loopback services…";
  resultsNode.hidden = true;
  form.querySelector("button[type=submit]").disabled = true;
  try {
    const response = await fetch("/api/runs", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    const report = await response.json();
    if (!response.ok) throw new Error(report.error || "The run failed");
    latestReport = report;
    renderSummary("local", report.local);
    renderSummary("remote", report.remote);
    document.querySelector("#assessment").textContent = report.assessment;
    statusNode.textContent = `Completed ${report.samples_per_service} samples per service.`;
    resultsNode.hidden = false;
  } catch (error) {
    statusNode.textContent = `Unable to complete the run: ${error.message}`;
  } finally {
    form.querySelector("button[type=submit]").disabled = false;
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
