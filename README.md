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

For an IPv6 loopback reference, use bracketed notation such as `--local '[::1]:8765'`. The CLI removes the brackets before resolution; it rejects malformed brackets and ports outside 1..65535. This CLI syntax does not expand the web console's loopback-only target policy.

The CLI permits at most 60 seconds of configured TCP connect wait across both services
(`2 × samples × timeout`). It rejects larger combinations before probing. DNS resolution and
process scheduling are outside that budget, so it is not a wall-clock deadline.

### Local web console

Keep the reference service on port 8765 running. In another terminal, start the web app:

```bash
python3 web_app.py
```

Open `http://127.0.0.1:8787` in a browser. Set both ports to `8765` to sample one listener twice per round. The two groups are interleaved observations of the same port. To compare against a closed port, set the comparison port to `8766` after verifying it is unused. The web app runs locally; no cloud account, Docker, or installed Python package is required.
If port 8787 is already in use, stop the earlier web server with Control-C in its Terminal, or run `python3 web_app.py --port 8788` and open `http://127.0.0.1:8788` instead. This is a web server port conflict, not a failed TCP probe.

```mermaid
flowchart TD
    A["Browser form"] --> B["Local HTTP API"]
    B --> C["Loopback TCP probes"]
    C --> D["Outcome counts and timings"]
    D --> E["Redacted JSON report"]
```

The web interface accepts only numeric ports and always probes `127.0.0.1`; the CLI has explicit operator-selected targets. These are deliberately different scopes. The loopback test and offline assistant run locally. A separate button requests a read-only macOS radio snapshot. Only asking Gemini with consent sends evidence to Google (lab scope, sample count and outcome counts per service). Radio measurements stay local. Starting a new snapshot hides the previous values until fresh measurements are available. Editing a port or the sample count, or starting another run, clears the displayed report and suggestion. A pending run can finish locally, but its results stay hidden if the settings changed. If the new run fails, download and assistant actions remain unavailable until another run succeeds.
In the loopback example, `median_resolved_dns_ms` is time spent in address resolution for a numeric address; it is **not** a DNS server latency measurement.

### Investigation assistant

After a run, **Suggest with local rules** selects a next step without a model or network request. The app uses the observed outcome counts and links each suggestion to a report field. It never runs the proposed step.

Offline and Gemini-assisted selections return the same fixed response schema: local summary,
`observed` or `inconclusive` confidence, evidence field IDs, one allowlisted next action, locally
written action text, and explicit limitations. The UI presents the evidence and confidence before
the recommended action. Requesting another suggestion hides the earlier one immediately. If the request fails, the panel stays hidden until a new suggestion succeeds.

The web report is now schema version 2 and includes a fresh, opaque `run_id` for each
completed loopback run. The server keeps that identifier and the normalized outcome counts in
memory. An assistant request must include both the current identifier and matching counts;
an older report is rejected with `409` even if a new run produces identical counts. Missing or
malformed identifiers receive `400`. The identifier is used only by the local API and is removed
before the assistant passes outcome counts to the optional provider. Previously saved web reports
without `run_id` cannot be used to request a new assistant suggestion. Starting another run
invalidates the old evidence, including when the new run fails. If a run starts while a provider
call is in flight, the older suggestion is discarded when that call returns. The provider request
may still consume one of the per-process calls. This is a local consistency check, not
authentication or durable proof of report provenance. Another tab's run supersedes the previous
one, and restarting the server clears the retained evidence.

**Ask Gemini to choose** is optional. It requires a `GEMINI_API_KEY` in the server process environment and the user must check the disclosure box for each browser session before clicking. Every Gemini API request must carry an explicit boolean provider-consent field; missing, false, or non-boolean consent is rejected before report processing, quota use, or provider contact. Offline requests must set consent to false. This is an explicit request-intent check, not authentication against another process already running on the same machine. The backend sends only the lab scope, sample count, and five outcome counts per service to Google's Gemini API. It does not send ports, IP addresses, SSIDs, timing measurements, free-text assessment, or raw logs. It accepts only one step ID from a small allowlist; summary, confidence, evidence references, instructions, and limitations are generated locally. A maximum of five Gemini requests is allowed per server process. There is no API key field in the browser and the key is never written to the repo. Do not commit `.env` or share terminal screenshots containing a key.

The provider adapter rejects HTTP redirects. The configured API key is sent only to the fixed Gemini
endpoint and is not forwarded by an automatically constructed follow-up request to another URL.
The default transport also requires an `application/json` response before the bounded body is parsed;
an HTML or text response containing JSON-like content is not treated as model output.

The Gemini integration uses the Interactions REST API and a server-side environment key. An integration test checks the request body and a fake model response; a **live Gemini call has not been verified**. Provider availability, limits, and pricing can change. Configuring a key and pressing the button can incur charges on the user's account. Running the app without a key keeps this feature disabled and costs nothing.

The assistant is a next-step selector, not a Wi-Fi diagnostic system. It cannot decide whether a router, ISP, DNS server, or wireless channel caused a failure from this loopback report.

### macOS Wi-Fi radio snapshot

The radio adapter uses Apple's CoreWLAN framework through a small Swift helper. It collects one point-in-time snapshot containing RSSI, noise, derived SNR, channel number, and transmit rate. It deliberately does not request or return SSID, BSSID, IP addresses, interface names, saved networks, or credentials.

Run the adapter directly:

```bash
python3 wifi_radio.py
```

For a bounded comparison interval, collect 2–10 observations with an explicit delay:

```bash
python3 wifi_radio_series.py --samples 5 --interval 1
```

The CLI checks the sample count and interval before compiling the Swift helper; invalid options
cannot start an OS collector.

The series preserves every observation, counts unavailable samples separately, and summarizes only
available measurements with median, minimum, and maximum. It also reports the observed channel
distribution. Observations use relative offsets rather than wall-clock timestamps to avoid adding
unnecessary identifying metadata. The series deliberately does not calculate a single quality score
or infer interference. For a series, the Swift helper is compiled once into an automatically removed
temporary directory and the same executable is used for every observation. This avoids adding Swift
compiler startup to each sampling interval. Neither the executable path nor the helper command is
derived from browser or CLI input.
Compilation has a 30-second deadline. If it expires or waiting for the compiler fails, the isolated
compiler process group is stopped and the radio observation remains unavailable; this does not
indicate a Wi-Fi fault.

An unexpected ordinary collector exception affects only that series observation. It becomes the
canonical `collector_internal_failure` unavailable state, its original message is not retained, and
the remaining bounded observations continue. Unavailable observations never enter radio summaries;
schema drift still stops analysis rather than being normalized into evidence.

Or start the web console and select **Measure Wi-Fi radio**. The browser invokes a guarded JSON
`POST`; a plain cross-site `GET` cannot start the helper. On non-macOS systems, when Wi-Fi is off,
when the Swift toolchain is unavailable, or when CoreWLAN does not provide valid values, the adapter
returns `available: false` with no synthetic measurement. The helper command has a 20-second timeout
and malformed helper text, including decoding failures, is contained without returning stderr or a
traceback through the HTTP API.

When CoreWLAN has no interface, the helper emits explicit nulls for all five measurements.
The adapter reports `measurements_unavailable`. Missing fields still count as invalid helper output.

### Export an existing series to CSV

Use `python3 offline_series_csv.py saved-series.json > observations.csv` for a UTF-8
v1 series up to 64 KiB. Each observation occupies one row. Unavailable readings retain
their reason code and blank numeric cells. Elapsed offsets mark sample completion,
including unavailable observations. The export validates observations independently
of cached summaries and excludes free text. No hardware or running service is needed.

The direct CLI validates the normalized snapshot again before serialization. Collector schema drift is emitted as canonical unavailable evidence, and an unexpected collector exception is contained without printing its message. The snapshot does not label a signal as good or bad. RSSI and noise are point-in-time observations; transmit rate is a negotiated link value rather than application throughput. A channel number alone does not demonstrate congestion or interference. Useful conclusions require repeated measurements under a stated condition and an independent connectivity or throughput experiment.

Both targets are deliberately loopback in this reproducible example. For investigation on your own network, choose a known responsive local TCP service and a remote service you are allowed to test. A router with no TCP service at the chosen port is not a valid reference. The program makes sequential, bounded TCP connections; no packet capture or privileged access is needed.

## Reading the result

The CLI reports success only when every sample connects. It assesses the local reference first and interprets the comparison only if all reference samples connected. When address resolution fails, the assessment counts the affected samples. Those samples never reached TCP. Check the outcome counts for any other failures in the same run.

The CLI distinguishes a run of refusals from a run of timeouts. For mixed TCP outcomes it gives the number of successful samples. A successful TCP connection does not establish that an application answered a request.

The report counts outcomes for each service. The CLI counts hostname encoding failures as `dns_error` even when no DNS query was sent. `median_resolved_dns_ms` includes attempts for which address resolution succeeded; `median_successful_connect_ms` only includes successful connections. A refusal means the tested TCP service refused the connection; it does not prove the Wi-Fi link failed. A timeout alone does not prove a firewall is responsible. The JSON intentionally omits target names and IP addresses, but review any report before publishing it.

For a CLI target that resolves to multiple addresses, the probe tries them within one shared
connect budget. A successful connection takes precedence. If none connects, a timeout takes
precedence over other failures, then a generic connect error, and `refused` is reported only
when every attempted address refused. This preserves a relevant uncertainty regardless of
resolver order; the single outcome does not identify which address failed or why. The loopback
web console uses a numeric target, so this rule mainly affects operator-selected CLI hosts.

## Security decisions and limits

- Explicit targets and bounded sample counts prevent accidental network sweeps.
- The web server binds to `127.0.0.1`, restricts its probe target to loopback, caps request size and samples, and rejects cross-origin JSON requests. It serves only three allowlisted assets and does not persist reports.
- The local API rejects duplicate routing/body headers, transfer encoding, incomplete bodies,
  non-decimal or excessively long content lengths, duplicate JSON keys, and non-standard JSON
  constants instead of choosing an ambiguous interpretation.
- JSON endpoints accept `application/json` with no media-type parameter or one `charset=utf-8`
  parameter. Other charsets, duplicate parameters, and extension parameters are rejected before the
  body is read.
- Request bodies are decoded as strict UTF-8 before JSON parsing. Invalid UTF-8, UTF-16/32 bodies,
  and byte-order marks are rejected rather than relying on the JSON decoder's encoding detection.
- Request-body reads have one absolute deadline. Sending occasional bytes does not reset the budget
  and cannot retain a server thread indefinitely.
- Request-line and header reads have a separate absolute deadline. Sending occasional header bytes
  does not reset the budget or retain a server thread before body validation begins. Header fields
  also share a 16 KiB byte budget and are rejected with 431 before API dispatch when it is exceeded.
- A client disconnect while response headers or body are being written closes that connection
  without escaping the request handler as an unhandled transport error.
- Shared JSON decoding caps structural nesting at 64 levels for both local API input and provider
  output. CoreWLAN helper output uses the same strict decoder, so duplicate keys, non-standard
  constants, and excessive nesting cannot change the OS-adapter interpretation. Brackets inside
  strings do not count toward the nesting limit.
- Unsupported HTTP methods return the same bounded JSON error contract and security headers as API
  responses. The server omits the default Python HTTP implementation fingerprint.
- No automatic router configuration or credential collection.
- AI receives only validated numeric outcome counts and cannot run commands or change network settings. Provider envelopes and model selections must be bounded, unambiguous UTF-8 JSON; duplicate keys, excessive nesting, non-standard constants, and invalid model-selected steps are rejected. The external request occurs only after the user opts in.
- The CoreWLAN helper receives no target from the browser and emits a fixed JSON schema without network identifiers. The production runner starts it in an isolated process session, reads stdout through a bounded pipe, discards stderr, and terminates the process group when output exceeds 8 KiB or execution times out, including when the direct helper has already exited but a child still holds the pipe open. Missing, inconsistent, invalid UTF-8, or out-of-range results remain unavailable evidence.
- CoreWLAN execution failures are kept separate from output validation failures. A timeout or OS error means the helper could not run; invalid UTF-8, malformed JSON, or an unsupported schema means it ran but did not produce usable evidence.
- Radio snapshots expose a bounded `reason_code` for automation with one canonical human-readable `reason` per code. Available evidence uses null; unavailable evidence distinguishes unsupported platform, missing measurements, helper exit, helper execution, compilation, invalid output, and an internal collector failure before evidence exists. Arbitrary collector text cannot cross this field, and observation series preserve the code per sample instead of requiring callers to parse prose.
- Before a radio snapshot crosses the local API boundary, its exact normalized schema, measurement invariants, privacy notice, reason code, and reason length are revalidated. Unexpected collector fields or contradictory states produce a generic 503 response rather than being serialized to the browser.
- An unexpected collector exception at that boundary also produces the same generic 503 response, never the raw exception message. It establishes only that radio evidence is unavailable; it is not evidence of a Wi-Fi or wider network failure.
- An unexpected loopback probe or summary exception is contained at the diagnostic API boundary and returns a generic 503 response without exposing its message. The run lock is always released. This establishes only that diagnostic evidence is unavailable; it is not a Wi-Fi or network-failure observation.
- Provider-backed assistant requests use a lock separate from loopback collection. A slow provider
  cannot hold the diagnostic run lock, while assistant requests remain serialized so the per-process
  provider-call limit is updated consistently.
- Bounded radio series apply the same normalized-snapshot validator before recording each sample. Schema drift or contradictory measurements stop analysis instead of entering median, minimum, maximum, or channel summaries as evidence.
- A bounded series contains an ordinary collector exception as one canonical unavailable observation and continues its remaining samples. The exception text is discarded, and that observation contributes no radio measurement or timing statistic.
- DNS and TCP timing can include scheduling and host effects; they are observations, not diagnoses.
- This first version is a connectivity path probe. Wi-Fi RSSI, noise, roaming and packet loss need separate, platform-specific measurements and their own tests before any Wi-Fi claim.

## Development status

The automated suite covers the loopback probe, local HTTP boundary, assistant contract, and radio
schema. A macOS Actions job type-checks the Swift helper, exercises the one-shot unavailable-radio
path, and runs a two-sample series through the compiled helper path. A hosted runner can establish
that compilation and bounded execution work; it does not supply real user radio evidence. The optional Gemini adapter is tested with a fake response but has not made a verified live
call. The CoreWLAN adapter is tested through controlled fixtures outside macOS; compilation and real
radio values on the author's Mac are **not yet verified**. The local web server is a lab interface,
not a remotely deployed service.
