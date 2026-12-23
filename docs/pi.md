# Network and the Pi

[← README](../README.md)

A Raspberry Pi runs the LiDAR analysis. Only `helper/` is in use on this printer; the services in `pi/` are written and tested off the printer, but not installed here yet (2026-12-23).

## LiDAR service

Install with `sudo sh helper/install.sh`.

The printer and the Pi are joined by a direct Ethernet cable. The addresses are in `custom/k1max-net.env` (read, never sourced):

| | |
|---|---|
| printer eth0 | 192.168.50.2/30 |
| Pi (helper) | 192.168.50.1 |
| LiDAR bridge on the printer | port 7130 |
| LiDAR service on the Pi | port 7131 (`[lidar] service: 192.168.50.1:7131`) |

The LiDAR service runs as user `k1lidar` with `OOMScoreAdjust=-500`, accepts connections only from the printer's address (`--allow`), and limits a request line to 4 MB. Its data folder `/var/lib/k1-lidar` is mode 0750, group `k1lidar`. The LiDAR camera on the printer (port 8081) serves resolutions 0-1 only, sends no CORS header, and listens on all addresses (`lidar-direct.py` has `--camera-bind ADDR`, but `lidar-start.sh` doesn't pass it, so Fluidd on the LAN can reach the camera).

**Without a Pi:** set `service: 127.0.0.1:7131` in `[lidar]` and `lidar-start.sh` runs the service on the printer itself. Scans and meshes work, more slowly; the camera calibrations need the Pi.

## Optional services

**Optional Pi services** (`pi/`), installed one at a time with `sudo sh pi/install.sh <component>`. Settings go into `/etc/k1-pi/k1-pi.env` (created from `pi/k1-pi.env.example`; the installer never prints it).

| Component | What it does | MemoryMax |
|---|---|---|
| `common` | the `k1pi` package in `/opt/k1-pi`, user `k1pi`, the env file; needed by the others | |
| `watch` | `k1-watch`: printer unreachable or stalled, part ready to remove, optional auto-off (`K1PI_AUTO_OFF=1`). Auto-off cuts the power only after a completed print (not a cancel or an error) and only when two polls in a row show: Klipper `Idle`, no SAVE_CONFIG pending and no forced-calibration save waiting, every heater target 0, the hotend below 50 °C and the bed at or below `K1PI_PART_READY_C`. A print start or any heater set after the print (preheat, filament load) disarms it until the next completed print | 64M |
| `timelapse` | `k1-timelapse`: a frame per layer, an mp4 per print, served on port 8092 (the last 20 kept). A print start stops a render still running (frames kept, rendered again when idle) | 384M |
| `plug` | `k1-plug` command for a smart plug (with `pi/moonraker/power.conf` on the printer). `k1-plug off` and `cycle` refuse while printing, paused or with the hotend above 50 °C; after a Klipper shutdown with a stale hot reading they refuse with "Klipper is down", which `--force` overrides. The Moonraker device is `_printer_plug` (the underscore hides it from the UI power menu): it has no temperature check, so switch off by hand only with `k1-plug off` | |
| `trend` | publishes the LiDAR trend page to Fluidd after each change | 32M |
| `spoolman` | limits for an existing Spoolman install, which runs at 192.168.50.1:7912 (with `pi/moonraker/spoolman.conf` on the printer) | 200M |
| `detector` | `k1-detector`, a failed-print detector. Installed **disabled** and report-only (`K1PI_DETECT_PAUSE=0`); needs a 64-bit OS. The model loads (sha256 checked again) when a print reaches layer 2 and is dropped when it ends. 512M is a starting value, not a measurement: `python -m k1pi.detector --image frame.jpg` under that limit prints the peak memory and the MemoryMax it needs (the command is in `pi/systemd/k1-detector.service`) | 512M |
| `tailscale [--route]` | remote access; `--route` also reaches the printer through the Pi | |

## Notifications

Notifications go through Moonraker's notifier: copy `pi/moonraker/notifier.conf` over the printer's `config/notifier.conf` (Simple AF includes it, empty), put the URLs into `/usr/data/printer_data/moonraker.secrets` (section `[k1max_notify]`: `url`, `alert_url`, e.g. `ntfys://ntfy.sh/<topic>` and `ntfys://ntfy.sh/<topic>?priority=high&tags=warning`) and restart Moonraker. From then on print done/cancelled/error/paused go out (done/error/paused with a camera picture); the printer's own messages (hotend guard, first-layer check, calibration, shaper trend) need `NOTIFY_ENABLE ENABLE=1` too.

`NOTIFY_TEST LEVEL=info|warn|error` sends a test message.
