import argparse
import ipaddress
import json
import math
import socket
import statistics
import time


MAX_CONFIGURED_CONNECT_WAIT_SECONDS = 60


def probe(host, port, timeout):
    started = time.monotonic()
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return {"outcome": "dns_error", "dns_ms": round((time.monotonic() - started) * 1000, 3), "connect_ms": None}

    dns_ms = round((time.monotonic() - started) * 1000, 3)
    connection_started = time.monotonic()
    deadline = connection_started + timeout
    outcome = "connect_error"
    failures = set()
    for family, kind, protocol, _, address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            failures.add("timeout")
            break
        try:
            with socket.socket(family, kind, protocol) as connection:
                connection.settimeout(remaining)
                connection.connect(address)
            outcome = "connected"
            break
        except socket.timeout:
            failures.add("timeout")
        except ConnectionRefusedError:
            failures.add("refused")
        except OSError:
            failures.add("connect_error")
    if outcome != "connected":
        outcome = next(
            (name for name in ("timeout", "connect_error", "refused") if name in failures),
            "connect_error",
        )
    return {"outcome": outcome, "dns_ms": dns_ms, "connect_ms": round((time.monotonic() - connection_started) * 1000, 3)}


def summarize(samples):
    durations = [sample["connect_ms"] for sample in samples if sample["outcome"] == "connected"]
    dns_durations = [sample["dns_ms"] for sample in samples if sample["outcome"] != "dns_error"]
    return {
        "outcomes": {name: sum(sample["outcome"] == name for sample in samples) for name in ("connected", "refused", "timeout", "dns_error", "connect_error")},
        "median_resolved_dns_ms": round(statistics.median(dns_durations), 3) if dns_durations else None,
        "median_successful_connect_ms": round(statistics.median(durations), 3) if durations else None,
    }


def resolution_assessment(label, failures, total):
    return (
        f"The {label} address resolution failed for {failures} of {total} samples. "
        "TCP was not attempted for those samples. Check the host name or address "
        "and review the outcome counts before drawing conclusions about the service."
    )


def assessment(local, remote):
    for label, summary in (("local reference", local), ("remote", remote)):
        outcomes = summary["outcomes"]
        total = sum(outcomes.values())
        if not total:
            return f"No samples were recorded for the {label} target."
        if outcomes.get("dns_error"):
            return resolution_assessment(label, outcomes["dns_error"], total)
        if outcomes.get("refused") == total:
            return (
                f"Every TCP connection to the {label} target was refused. "
                "Check the selected port and whether a service is listening there."
            )
        if outcomes.get("timeout") == total:
            return (
                f"Every TCP sample for the {label} target timed out. "
                "Individual addresses may have returned other errors. "
                "The cause is unknown. Repeat under controlled conditions."
            )
        if outcomes["connected"] != total:
            return (
                f"TCP connections to the {label} target succeeded in {outcomes['connected']} "
                f"of {total} samples. Review the outcome counts before inferring a cause."
            )
    return "All configured TCP connections succeeded during this run. Application responses were not tested. Wi-Fi quality was not measured."


def endpoint(value):
    host, separator, port_text = value.rpartition(":")
    if (
        not separator
        or not host
        or not port_text.isascii()
        or not port_text.isdecimal()
        or len(port_text) > 5
        or not 1 <= int(port_text) <= 65535
    ):
        raise argparse.ArgumentTypeError("expected HOST:PORT with port 1..65535")
    if host.startswith("[") or host.endswith("]"):
        if not (host.startswith("[") and host.endswith("]")):
            raise argparse.ArgumentTypeError("expected [IPv6]:PORT")
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ipaddress.AddressValueError as error:
            raise argparse.ArgumentTypeError("expected [IPv6]:PORT") from error
        host = host[1:-1]
    return host, int(port_text)


def validate_parameters(samples, timeout):
    if (
        type(samples) is not int
        or not 1 <= samples <= 30
        or type(timeout) not in (int, float)
        or not math.isfinite(timeout)
        or not 0.1 <= timeout <= 10
        or 2 * samples * timeout > MAX_CONFIGURED_CONNECT_WAIT_SECONDS
    ):
        raise ValueError("samples, timeout or total configured connect wait is outside bounds")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare TCP reachability of two services you choose")
    parser.add_argument("--local", required=True, type=endpoint, help="local reference service HOST:PORT or [IPv6]:PORT")
    parser.add_argument("--remote", required=True, type=endpoint, help="remote reference service HOST:PORT or [IPv6]:PORT")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=1.0)
    args = parser.parse_args(argv)
    try:
        validate_parameters(args.samples, args.timeout)
    except ValueError as error:
        parser.error(str(error))

    local_samples = []
    remote_samples = []
    for _ in range(args.samples):
        local_samples.append(probe(*args.local, args.timeout))
        remote_samples.append(probe(*args.remote, args.timeout))
    local = summarize(local_samples)
    remote = summarize(remote_samples)
    print(json.dumps({"schema_version": 1, "samples_per_service": args.samples, "local": local, "remote": remote, "assessment": assessment(local, remote), "limitations": ["TCP service availability is not Wi-Fi quality.", "Targets, IP addresses and DNS answers are omitted from this report.", "Measurements are sequential; timing can reflect resolver and host behavior."]}, indent=2))


if __name__ == "__main__":
    main()
