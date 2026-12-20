import json
import platform
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from strict_json import InvalidJsonValue, strict_json_loads


MAX_HELPER_OUTPUT_BYTES = 8 * 1024
UNAVAILABLE_REASON_CODES = {
    "helper_compile_failed",
    "helper_execution_failed",
    "helper_invalid_output",
    "helper_nonzero_exit",
    "measurements_unavailable",
    "unsupported_platform",
}


SNAPSHOT_KEYS = {
    "schemaVersion",
    "platform",
    "interfacePowerOn",
    "available",
    "rssiDbm",
    "noiseDbm",
    "snrDb",
    "channel",
    "transmitRateMbps",
}


def unavailable(reason_code, reason):
    if reason_code not in UNAVAILABLE_REASON_CODES:
        raise ValueError("Unsupported unavailability reason")
    return {
        "schema_version": 1,
        "available": False,
        "reason_code": reason_code,
        "reason": reason,
        "measurements": None,
        "privacy": "SSID, BSSID, IP addresses and interface identifiers are not collected.",
    }


def validate_snapshot(raw):
    if not isinstance(raw, dict) or set(raw) != SNAPSHOT_KEYS:
        raise ValueError("Unexpected CoreWLAN output")
    if raw["schemaVersion"] != 1 or raw["platform"] != "macOS CoreWLAN":
        raise ValueError("Unsupported snapshot schema")
    if type(raw["interfacePowerOn"]) is not bool or type(raw["available"]) is not bool:
        raise ValueError("Invalid interface state")
    if not raw["available"]:
        measurement_fields = ("rssiDbm", "noiseDbm", "snrDb", "channel", "transmitRateMbps")
        if any(raw[field] is not None for field in measurement_fields):
            raise ValueError("Unavailable snapshot contains measurements")
        return unavailable(
            "measurements_unavailable",
            "Wi-Fi radio measurements were unavailable. Check that Wi-Fi is on and macOS permits access.",
        )
    if not raw["interfacePowerOn"]:
        raise ValueError("Available snapshot requires Wi-Fi power")
    integer_fields = ("rssiDbm", "noiseDbm", "snrDb", "channel")
    if any(type(raw[field]) is not int for field in integer_fields):
        raise ValueError("Invalid radio measurement")
    if not -120 <= raw["rssiDbm"] <= -1 or not -120 <= raw["noiseDbm"] <= -1:
        raise ValueError("Radio measurement is outside the accepted range")
    if raw["snrDb"] != raw["rssiDbm"] - raw["noiseDbm"] or not 1 <= raw["channel"] <= 233:
        raise ValueError("Inconsistent radio measurement")
    rate = raw["transmitRateMbps"]
    if type(rate) not in (int, float) or not 0 <= rate <= 100000:
        raise ValueError("Invalid transmit rate")
    return {
        "schema_version": 1,
        "available": True,
        "reason_code": None,
        "reason": None,
        "measurements": {
            "rssi_dbm": raw["rssiDbm"],
            "noise_dbm": raw["noiseDbm"],
            "snr_db": raw["snrDb"],
            "channel": raw["channel"],
            "transmit_rate_mbps": float(rate),
        },
        "privacy": "SSID, BSSID, IP addresses and interface identifiers are not collected.",
    }


def decode_helper_result(result):
    if result.returncode != 0:
        return unavailable(
            "helper_nonzero_exit",
            "The macOS CoreWLAN helper did not return a measurement.",
        )
    try:
        if not isinstance(result.stdout, str):
            raise ValueError("CoreWLAN output must be text")
        if len(result.stdout.encode("utf-8", errors="strict")) > MAX_HELPER_OUTPUT_BYTES:
            raise ValueError("CoreWLAN output exceeds the accepted size")
        return validate_snapshot(strict_json_loads(result.stdout))
    except (UnicodeError, json.JSONDecodeError, InvalidJsonValue, ValueError):
        return unavailable(
            "helper_invalid_output",
            "The macOS CoreWLAN helper returned an unsupported result.",
        )


def run_helper(command, execute, timeout):
    try:
        result = execute(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except UnicodeError:
        return unavailable(
            "helper_invalid_output",
            "The macOS CoreWLAN helper returned an unsupported result.",
        )
    except (OSError, subprocess.TimeoutExpired):
        return unavailable(
            "helper_execution_failed",
            "The macOS CoreWLAN helper could not run.",
        )
    return decode_helper_result(result)


def run_bounded_helper(command, timeout):
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                command,
                stdout=output,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            if result.returncode != 0:
                return unavailable(
                    "helper_nonzero_exit",
                    "The macOS CoreWLAN helper did not return a measurement.",
                )
            if output.tell() > MAX_HELPER_OUTPUT_BYTES:
                return unavailable(
                    "helper_invalid_output",
                    "The macOS CoreWLAN helper returned an unsupported result.",
                )
            output.seek(0)
            stdout = output.read().decode("utf-8", errors="strict")
    except UnicodeError:
        return unavailable(
            "helper_invalid_output",
            "The macOS CoreWLAN helper returned an unsupported result.",
        )
    except (OSError, subprocess.TimeoutExpired):
        return unavailable(
            "helper_execution_failed",
            "The macOS CoreWLAN helper could not run.",
        )
    return decode_helper_result(subprocess.CompletedProcess(command, 0, stdout=stdout))


def collect_snapshot(runner=None, system=None):
    current_system = system or platform.system()
    if current_system != "Darwin":
        return unavailable(
            "unsupported_platform",
            "Wi-Fi radio collection is supported only on macOS in this release.",
        )
    script = Path(__file__).resolve().with_name("macos_wifi_snapshot.swift")
    command = ["xcrun", "swift", str(script)]
    if runner is None:
        return run_bounded_helper(command, 20)
    return run_helper(command, runner, 20)


@contextmanager
def compiled_snapshot_collector(runner=None, system=None):
    current_system = system or platform.system()
    if current_system != "Darwin":
        yield lambda: unavailable(
            "unsupported_platform",
            "Wi-Fi radio collection is supported only on macOS in this release.",
        )
        return

    script = Path(__file__).resolve().with_name("macos_wifi_snapshot.swift")
    with tempfile.TemporaryDirectory(prefix="wifi-radio-") as directory:
        executable = Path(directory) / "wifi_snapshot"
        try:
            command = ["xcrun", "swiftc", str(script), "-o", str(executable)]
            if runner is None:
                result = subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=False,
                )
            else:
                result = runner(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            result = None
        if result is None or result.returncode != 0:
            yield lambda: unavailable(
                "helper_compile_failed",
                "The macOS CoreWLAN helper could not be compiled.",
            )
            return
        if runner is None:
            yield lambda: run_bounded_helper([str(executable)], 20)
        else:
            yield lambda: run_helper([str(executable)], runner, 20)


def main():
    print(json.dumps(collect_snapshot(), indent=2))


if __name__ == "__main__":
    main()
