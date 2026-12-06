# Wi-Fi Path Investigator

An early, read-only connectivity investigation CLI. It compares TCP reachability of two services chosen by the operator and produces a shareable summary without endpoint names or IP addresses. It does **not** measure radio signal, diagnose Wi-Fi interference, or change router settings.

## Why this exists

When a page fails to load, a single timeout does not tell us whether the Wi-Fi link, DNS, network path, or service is responsible. The first experiment separates successful TCP connections from refusal and timeout, records DNS and connection intervals separately, and leaves the cause unresolved when evidence is insufficient.

## Run locally

Requires Python 3.10 or newer. In one terminal, start a reference service you control:

```bash
python3 -m http.server 8765 --bind 127.0.0.1
```

In a second terminal, from the repository directory:

```bash
python3 path_probe.py --local 127.0.0.1:8765 --remote 127.0.0.1:8765 --samples 5
python3 -m unittest discover -s tests -v
```

### Local web console

Keep the reference service on port 8765 running. In another terminal, start the web app:

```bash
python3 web_app.py
```

Open `http://127.0.0.1:8787` in a browser. Set both ports to `8765` for the all-connected case, then leave one port at `8766` for the refused case. The web app runs locally; no cloud account, Docker, or installed Python package is required.

```mermaid
flowchart TD
    A["Browser form"] --> B["Local HTTP API"]
    B --> C["Loopback TCP probes"]
    C --> D["Outcome counts and timings"]
    D --> E["Redacted JSON report"]
```

The web interface accepts only numeric ports and always probes `127.0.0.1`; the CLI has explicit operator-selected targets. These are deliberately different scopes. The web app does not inspect or configure Wi-Fi and does not send a report to a server.
In the loopback example, `median_resolved_dns_ms` is time spent in address resolution for a numeric address; it is **not** a DNS server latency measurement.

Both targets are deliberately loopback in this reproducible example. For investigation on your own network, choose a known responsive local TCP service and a remote service you are allowed to test. A router with no TCP service at the chosen port is not a valid reference. The program makes sequential, bounded TCP connections; no packet capture or privileged access is needed.

## Reading the result

The report counts outcomes for each service. `median_resolved_dns_ms` includes attempts for which address resolution succeeded; `median_successful_connect_ms` only includes successful connections. A refusal means the tested TCP service refused the connection; it does not prove the Wi-Fi link failed. A timeout alone does not prove a firewall is responsible. The JSON intentionally omits target names and IP addresses, but review any report before publishing it.

## Security decisions and limits

- Explicit targets and bounded sample counts prevent accidental network sweeps.
- The web server binds to `127.0.0.1`, restricts its probe target to loopback, caps request size and samples, and rejects cross-origin JSON requests. It serves only three allowlisted assets and does not persist reports.
- No automatic router configuration or credential collection.
- DNS and TCP timing can include scheduling and host effects; they are observations, not diagnoses.
- This first version is a connectivity path probe. Wi-Fi RSSI, noise, roaming and packet loss need separate, platform-specific measurements and their own tests before any Wi-Fi claim.

## Development status

This is a proposed first implementation. The CLI and local web API passed tests in the development environment; browser behavior and results on the author's Mac have not yet been verified. AI assisted with the implementation; the author will run and review the experiment before reporting observed outcomes. The local web server is a lab interface, not a remotely deployed service.
