"""Read a saved v2 loopback console report without starting a service."""

import argparse
import math
import sys
from pathlib import Path

from assistant_engine import normalize_report
from strict_json import strict_json_loads


def timing(value, eligible):
    if value is None:
        return "missing" if eligible else "no qualifying samples"
    if not eligible or type(value) not in (int, float) or value < 0 or not math.isfinite(value):
        raise ValueError("Inconsistent timing")
    return f"{value} ms"


def render(report):
    normalized = normalize_report(report)
    if type(report.get("schema_version")) is not int or report["schema_version"] != 2:
        raise ValueError("Unsupported version")
    total = normalized["samples_per_service"]
    lines = [f"Loopback TCP only | {total} samples per group"]
    for key, label in (("local", "Reference"), ("remote", "Comparison")):
        counts = normalized[key]["outcomes"]
        lines.append(f"\n{label}")
        lines.append("  " + ", ".join(f"{k}: {v}" for k, v in counts.items()))
        group = report[key]
        for title, field, eligible in (
            ("Resolution", "median_resolved_dns_ms", total - counts["dns_error"]),
            ("Successful connect", "median_successful_connect_ms", counts["connected"]),
        ):
            value = timing(group.get(field), eligible)
            lines.append(f"  {title} median ({eligible}/{total} eligible): {value}")
    lines.append("\nThese observations cannot diagnose Wi-Fi quality.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        with args.report.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError
        output = render(strict_json_loads(data))
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        parser.error("Expected a supported UTF-8 report up to 64 KiB")
    sys.stdout.write(output)


if __name__ == "__main__":
    main()
