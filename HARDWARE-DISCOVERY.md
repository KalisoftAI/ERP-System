# Hardware Discovery & ERP Integration Evidence

Generated: 2026-12-10T03:34:38.7161288Z (UTC)
Host: `DESKTOP-O30AT1L` — Microsoft Windows NT 10.0.26300.0 (Windows PowerShell 5.1)
Branch: `feat/hardware-discovery-hy4flash` (from `docs/gcp-hardware-usb-roadmap`)

> Discovery first. Everything below is observed output. No hardware reading, baud rate,
> barcode or scan has been invented. Probe settings are explicitly labelled as probes.

---

## 1. USB / bus devices (observed)

| Name | VID:PID | Status | Service | Instance |
|------|---------|--------|---------|----------|
| FTDI USB Serial Port (COM3) | `0403:6001` | **Unknown, problem 45** | USB Serial Port | `FTDIBUS\VID_0403+PID_6001+FTB6SPL3A\0000` |
| CH340 USB-SERIAL (COM4) | `1A86:7523` | **Unknown, problem 45** | USB-SERIAL CH340 | `USB\VID_1A86&PID_7523\6&2BA4AEC4&0&9` |
| Realtek Bluetooth Adapter | `0BDA:C820` MI_00 | OK | BTHUSB | `USB\VID_0BDA&PID_C820&MI_00\...` |
| Realtek 8821CU USB Wi-Fi | `0BDA:C820` MI_02 | OK | RtlWlanu | `USB\VID_0BDA&PID_C820&MI_02\...` |
| USB Input Device | `10C4:0005` | OK | HidUsb | `USB\VID_10C4&PID_0005\6&103A2AC2&0&2` |
| USB Composite Device | `1A2C:2124` | OK | usbccgp | `USB\VID_1A2C&PID_2124\6&103A2AC2&0&1` |
| USB Input Device | `0483:0011` | OK | HidUsb | `USB\VID_0483&PID_0011\6&2BA4AEC4&0&9` |
| USB Input Device (MI_00 / MI_01) | `1A2C:2124` | OK | HidUsb | `USB\VID_1A2C&PID_2124&MI_00|MI_01\...` |
| USB Root Hub (USB 3.0) ×3 | — | OK | USBHUB3 | `USB\ROOT_HUB30\...` |
| AMD USB 3.10 xHCI controller ×3 | — | OK | — | Generic USB xHCI Host Controller |

`10C4` is Silicon Labs; `0483` is STMicroelectronics. Their exact product roles were not
confirmed and they are **not** treated as barcode devices.

## 2. Serial ports and drivers

| Port | Present in PnP | Problem | Openable by .NET | Driver |
|------|----------------|---------|------------------|--------|
| COM3 (FTDI) | yes | 45 (not currently connected) | **no** — “The port 'COM3' does not exist.” | USB Serial Port |
| COM4 (CH340) | yes | 45 (not currently connected) | **no** — “The port 'COM4' does not exist.” | USB-SERIAL CH340 |
| COM1 | yes | 0 | yes | Communications Port |

`[System.IO.Ports.SerialPort]::GetPortNames()` returned **only `COM1`**.
`HKLM\HARDWARE\DEVICEMAP\SERIALCOMM` maps only `\Device\Serial0 = COM1`.

## 3. Active baud rate / serial settings

**Not confirmed.** The `Device Parameters` registry keys for the FTDI and CH340 nodes exist
but contain no `BaudRate`, `Parity`, `DataBits`, `StopBits` or `FlowControl` values. No device
sent bytes during the probe, so line settings cannot be inferred.

The `9600,8,N,1` value used in the read probe is a **test probe only**, not an active setting.
Manual `.env.example` defaults are not treated as active configuration.

## 4. Barcode scanner interface

**Unconfirmed.** HID keyboard devices exist:

| VID:PID | Friendly name | Status |
|---------|---------------|--------|
| `413C:2113` | HID Keyboard Device | Unknown / OK instances |
| `0483:0011` | HID Keyboard Device | OK |
| `1A2C:2124` | HID Keyboard Device | Unknown / OK instances |

None identifies as a barcode scanner. No scanner VID/PID, suffix, delimiter or scan pattern
was captured. A keyboard-wedge scanner cannot be distinguished from a normal keyboard without
an operator scan session.

## 5. Capture attempt (real, no bytes)

For each of COM3 and COM4, a 6-second `SerialPort.Open()` + `ReadByte()` probe was attempted
at `9600, 8, N, 1` with a 500 ms read timeout. Both opens failed with “port does not exist”;
**0 bytes** were read. Consequently:

- No raw HEX, ASCII, timestamps, delimiters, suffixes or frame lengths from a real device.
- No repeated-scan, partial-frame or reconnect-recovery evidence.
- See `hardware-scan-samples.txt` and `hardware-scan-results.txt` — they record the absence of samples rather than inventing them.

### 5b. USR-TCP232-302 gateway probe (re-run 2026-12-10T04:04Z)

- `ping 192.168.0.7` returned `TTL expired in transit` from `203.192.198.237`; no direct reply.
- ARP cache has no `192.168.0.7` entry; no local IPv4 `192.168.*` adapter exists.
- TCP connect probes (300 ms) on 23, 80, 443, 1024, 5000, 8000, 9000, 10001 and 20000 were all closed.
- **Actual TCP port: not discovered.** No port was assumed; `DEVICE_PORT` stays empty in `bridge/.env.example`.

The requested reference `HARDWARE-BARCODE-DISCOVERY.md` does not exist in this repository;
the equivalent evidence is this file plus `hardware-scan-results.txt` and `hardware-evidence.txt`.

Manual configuration-barcode options (baud rates 4800–115200, USA/UK/French layouts, Enter /
Enter+LF / Cancel suffixes, listed symbologies) are **not** active settings or product scans.

## 6. What is proven vs blocked

| Item | Status | Evidence |
|------|--------|----------|
| USB inventory | Proven | `hardware-evidence.txt`, `hardware-discovery.json` |
| FTDI COM3 / CH340 COM4 presence | Proven (stale nodes, problem 45) | PnP + driver output |
| Active baud/parity/stop bits | **Blocked** | No registry values, no open port, no bytes |
| USR gateway TCP port | **Blocked** | Host unreachable (TTL expired), no ARP, all probed ports closed |
| Barcode scanner interface | **Blocked** | No identified scanner, no scan session |
| Real HEX/ASCII scan samples | **Blocked** | 0 bytes read, no HID keydown capture |
| ERP API contract / dedupe / tare / inventory | Proven by code + tests (simulated DB) | `backend/tests/test_production_records.py` |
| GCS upload/read-back | **Blocked** | ADC project `gen-lang-client-0132243782` resolves, but upload fails with `RefreshError: Reauthentication is needed`. No object uploaded; no success claimed. |

## 7. Next physical step (requires operator)

1. Attach the actual barcode/scanner device and confirm it enumerates.
2. Record its VID/PID and whether it is HID keyboard or serial.
3. Run the capture tool during one real scan session; save raw HEX/ASCII + timestamps.
4. Only then approve `FRAME_REGEX` / `FIELD_MAP` and switch `PARSER_MODE` from `raw`.
5. Keep `DRY_RUN=true` for the first live shift.

## 8. Code and test results (local pre-deploy only)

- `bridge/hardware_discovery.py`, `bridge/frame_diagnostics.py`, `bridge/capture_serial.ps1` add
  detection, HEX/ASCII diagnostics and bounded retry capture without new Python dependencies.
- `backend/app/services/weighing_service.py` maps a supplied barcode to an existing
  `products.barcode` before creating any product; dedupe/tare/inventory logic is unchanged.
- `frontend/src/pages/MachineBridge.jsx` exposes raw HEX in the current reading and scan history.
- Tests: **33 passed** backend (`test_auth_security.py`, `test_hardware_discovery.py`,
  `test_hardware_api.py`, `test_production_records.py`), **6 passed** frontend
  (`tests/diagnostics.test.mjs`, `tests/auth.test.mjs`).
- Simulated frames are labelled `source=simulation`; no simulated value is evidence of a real scan.

No production data, deployment, push or merge was performed.
