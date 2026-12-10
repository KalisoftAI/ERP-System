"""Normalize Windows USB/HID/serial discovery output into evidence records.

Only parses observed output; it never invents device settings or readings.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Any


def parse_pnp_json(text: str) -> list[dict[str, Any]]:
    """Read the first JSON array/object from PowerShell ConvertTo-Json output."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            return [value]
    return []


def _vid_pid(instance: str) -> str:
    match = re.search(r"VID_([0-9A-F]{4}).*?PID_([0-9A-F]{4})", instance.upper())
    return f"{match.group(1)}:{match.group(2)}" if match else ""


def classify_port(device: dict[str, Any]) -> dict[str, Any]:
    """Classify one Ports-class device; openable means OK and no problem code."""
    status = str(device.get("Status") or "")
    problem = int(device.get("Problem") or 0)
    instance = str(device.get("InstanceId") or device.get("PNPDeviceID") or "")
    return {
        "name": str(device.get("FriendlyName") or device.get("Name") or ""),
        "status": status,
        "problem": problem,
        "openable": status.upper() == "OK" and problem == 0,
        "driver": str(device.get("Driver") or device.get("Service") or ""),
        "instance": instance,
        "vid_pid": _vid_pid(instance),
    }


def active_baud_from_registry(text: str) -> int | None:
    """Return a baud value only if the observed registry output actually has one."""
    for line in text.splitlines():
        if not line.strip().startswith("BaudRate"):
            continue
        value = line.split(":", 1)[-1].strip()
        if value and value.lower() != "<empty>":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def run_discovery() -> dict[str, Any]:
    """Collect live Windows PnP/Ports evidence via PowerShell (read-only)."""
    script = """
$ports = Get-PnpDevice -Class Ports -ErrorAction SilentlyContinue |
  ForEach-Object {
    $props = Get-PnpDeviceProperty -InstanceId $_.InstanceId -ErrorAction SilentlyContinue
    $driver = ($props | Where-Object { $_.KeyName -eq 'DEVPKEY_Device_DriverDesc' }).Data
    [pscustomobject]@{ FriendlyName=$_.FriendlyName; Status=$_.Status; Problem=$_.Problem;
                       Driver=$driver; InstanceId=$_.InstanceId }
  }
[pscustomobject]@{ Ports=@($ports); AvailablePorts=@([System.IO.Ports.SerialPort]::GetPortNames()) } |
  ConvertTo-Json -Depth 4
"""
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        return {"error": completed.stderr.strip()[:1000], "ports": [], "available_ports": []}
    data, _ = json.JSONDecoder().raw_decode(completed.stdout[completed.stdout.find("{"):])
    ports = [classify_port(item) for item in data.get("Ports", [])]
    return {
        "ports": ports,
        "available_ports": list(data.get("AvailablePorts", [])),
        "active_baud": None,
        "note": "Baud/parity/stop bits must be confirmed from a live device or manufacturer spec.",
    }
