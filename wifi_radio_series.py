"""Collect a bounded series of privacy-preserving Wi-Fi radio snapshots."""

import argparse
import json
import statistics
import time

from wifi_radio import (
    collect_snapshot,
    compiled_snapshot_collector,
    unavailable,
    validate_public_snapshot,
)


MEASUREMENTS = ("rssi_dbm", "noise_dbm", "snr_db", "transmit_rate_mbps")


def validate_parameters(samples, interval_seconds):
    if type(samples) is not int or not 2 <= samples <= 10:
        raise ValueError("samples must be an integer from 2 to 10")
    if type(interval_seconds) not in (int, float) or not 0 <= interval_seconds <= 10:
        raise ValueError("interval must be between 0 and 10 seconds")


def median_absolute_deviation(values):
    """Unscaled MAD in the original units. One reading cannot show spread."""
    if len(values) < 2:
        return None
    center = statistics.median(values)
    return statistics.median(abs(value - center) for value in values)


def summarize_values(values):
    if not values:
        return {"sample_count": 0, "median": None, "minimum": None, "maximum": None}
    return {
        "sample_count": len(values),
        "median": statistics.median(values),
        "minimum": min(values),
        "maximum": max(values),
    }


def collect_series(
    samples,
    interval_seconds,
    collector=collect_snapshot,
    sleeper=time.sleep,
    monotonic=time.monotonic,
):
    validate_parameters(samples, interval_seconds)
    observations = []
    started = monotonic()
    for index in range(1, samples + 1):
        try:
            collected = collector()
        except Exception:
            snapshot = unavailable("collector_internal_failure")
        else:
            snapshot = validate_public_snapshot(collected)
        observations.append({
            "sample_index": index,
            "elapsed_offset_seconds": round(monotonic() - started, 3),
            "available": snapshot["available"],
            "reason_code": snapshot["reason_code"],
            "reason": snapshot["reason"],
            "measurements": snapshot["measurements"],
        })
        if index < samples:
            sleeper(interval_seconds)

    available = [item["measurements"] for item in observations if item["available"]]
    summaries = {
        name: summarize_values([item[name] for item in available])
        for name in MEASUREMENTS
    }
    channels = {}
    for item in available:
        channel = str(item["channel"])
        channels[channel] = channels.get(channel, 0) + 1
    return {
        "schema_version": 1,
        "scope": "bounded macOS CoreWLAN observation series",
        "parameters": {"samples": samples, "interval_seconds": interval_seconds},
        "median_absolute_deviation": {
            name: median_absolute_deviation([item[name] for item in available])
            for name in MEASUREMENTS
        },
        "sample_count": len(observations),
        "available_count": len(available),
        "unavailable_count": len(observations) - len(available),
        "observations": observations,
        "summaries": summaries,
        "channel_distribution": channels,
        "limitation": "This series describes one local link interval; it does not establish interference or root cause.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Collect a bounded macOS Wi-Fi radio series")
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--interval", type=float, default=1.0, dest="interval_seconds")
    args = parser.parse_args(argv)
    try:
        validate_parameters(args.samples, args.interval_seconds)
        with compiled_snapshot_collector() as collector:
            report = collect_series(args.samples, args.interval_seconds, collector=collector)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
