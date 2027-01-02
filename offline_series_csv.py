"""Convert existing radio series observations to CSV on stdout."""

import argparse
import csv
import io
import math
import sys
from pathlib import Path

from strict_json import strict_json_loads
from wifi_radio import PRIVACY_NOTICE, validate_public_snapshot

FIELDS = ("rssi_dbm", "noise_dbm", "snr_db", "channel", "transmit_rate_mbps")


def render(report):
    if (not isinstance(report, dict)
            or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1
            or report.get("scope") != "bounded macOS CoreWLAN observation series"):
        raise ValueError("Expected a v1 radio series")
    rows = report["observations"]
    if (not isinstance(rows, list) or not 2 <= len(rows) <= 10
            or type(report["sample_count"]) is not int or len(rows) != report["sample_count"]):
        raise ValueError("Invalid observation count")

    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(("sample_index", "elapsed_offset_seconds", "available", "reason_code", *FIELDS))
    previous = 0
    for index, row in enumerate(rows, 1):
        offset = row["elapsed_offset_seconds"]
        if type(row["sample_index"]) is not int or row["sample_index"] != index:
            raise ValueError("Out-of-order observation")
        if type(offset) not in (int, float) or not math.isfinite(offset) or offset < previous:
            raise ValueError("Invalid offset")
        previous = offset
        snapshot = validate_public_snapshot({
            "schema_version": 1, "privacy": PRIVACY_NOTICE,
            "available": row["available"], "reason_code": row["reason_code"],
            "reason": row["reason"], "measurements": row["measurements"],
        })
        values = snapshot["measurements"] or {}
        writer.writerow((index, offset, snapshot["available"], snapshot["reason_code"],
                         *(values.get(field) for field in FIELDS)))
    return output.getvalue()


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
