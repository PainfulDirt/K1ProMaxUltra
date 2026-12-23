# Using this on your own K1 / K1 Max

[← README](../README.md)

> This is one specific printer. Read `tuning.cfg` before copying anything.

Only want the LiDAR? [FreeTheBeam](https://github.com/PainfulDirt/FreeTheBeam) is that part on its own, for any K1 Max.

## What you need

- **Simple AF** (Pellcorp) from September 2026 or later, installed with the Microprobe option. This build's `S13mcu_update` can also flash the bed MCU.
- **Kalico instead of Klipper**, on Pellcorp's `nov2026` branch, which has the multi-chip `hx711s` load-cell driver with a tare per channel and `register_as_probe: False`:
  ```
  cd /usr/data/pellcorp && sh ./installer.sh --klipper-repo kalico nov2026
  ```
  Then **switch the printer off and on**. That flashes the main, nozzle and bed MCUs (bed firmware `bed0 221` is needed). Check `/usr/data/mcu.versions` afterwards. Then, with the bed empty, measure the load-cell tare: `LOAD_CELL_CALIBRATE TARE=1 SAVE=1`.
  Long prints on `nov2026` can stop with "Internal error in stepcompress" on the K1's CPU: see [maintenance.md](maintenance.md#updates).
- A **Microprobe V2**. The stock load cells stay in place; they're only used for the nozzle touch.

## Steps

The values **tied to this hardware** are:

- `[probe]` / Microprobe: `x_offset 0`, `y_offset 20.3`, `z_offset` (SAVE_CONFIG, measure it with the load cells: nozzle contact vs Microprobe at the same spot), `zero_reference_position` (the probe position while homing Z: nozzle 153,153 → 153,173.3), and `mesh_min`/`mesh_max` (the probe's reach)
- `[load_cell_probe]`: the load-cell settings. The leveling board needs Pellcorp's Kalico **bed MCU firmware with HX711 support** (bed0 221 with nov2026). The pins are the stock K1 ones. The tare is measured on your printer with `LOAD_CELL_CALIBRATE TARE=1 SAVE=1` (bed empty). `counts_per_gram` is Pellcorp's K1 value.
- `[axis_twist_compensation]` values (SAVE_CONFIG block), Adaptive Glass Soak thresholds (`_GLASS_SOAK`), the Nozzle Deep Clean strip location (`[nozzle_wipe]`, X 40–100 at Y 297.4–298.6), and the `[keep_out]` zones (measure your own: they depend on the probe mount)

Rough steps on a Simple AF printer that has Kalico and the load-cell bed firmware:

1. Copy `custom/` to `/usr/data/pellcorp-overrides/custom/` and run `custom/k1max-boot.sh`. This has to come **first**: `tuning.cfg` has sections for the 12 plugins in `custom/` (see [custom/README.md](../custom/README.md)), and Klipper won't start until they are linked in. `custom/k1max-boot.sh check` then reports what is missing.
2. Copy `tuning.cfg` to `printer_data/config/` and add `[include tuning.cfg]` to `printer.cfg` (this repo's `printer.cfg` has it on line 1).
3. Change the hardware-specific values above, restart, then run `CONFIG_OVERRIDES` so updates keep your changes.

Then go through the [printer checklist](printer-checklist.md) before the first print. Optional: the [touch screen](../screen/README.md), the [OrcaSlicer profiles](../orcaslicer/README.md) and the [Pi](pi.md).
