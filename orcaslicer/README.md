# K1 Max Tuned: OrcaSlicer 2.4 profiles

[← README](../README.md)

Made for this printer on 2026-09-28: Simple AF with Kalico, Microprobe V2 plus load cells, glass bed, and the calibration done that day.

These are the plain generated presets. The presets the printer's owner actually prints with live in their own Orca install, adjusted by hand from these; the published version of those is [PainfulDirt/Creality-K1-Max-2026-Orca-Slicer-Profiles](https://github.com/PainfulDirt/Creality-K1-Max-2026-Orca-Slicer-Profiles) (updated 2026-12-21).

## Import

In OrcaSlicer: **File → Import → Import Configs…**, then choose `K1Max-Tuned-OrcaSlicer-profiles.zip`. You can also multi-select the `.json` files in `machine/`, `process/` and `filament/`. Restart Orca if the new printers don't appear.

Then select the printer **K1 Max Tuned (0.4 nozzle)** (or the nozzle you have fitted). Only the processes and filaments that match that nozzle are shown.

The printers are **standalone**: they contain the full *Creality K1 Max* base settings (bed shape, thumbnails, limits) and the Moonraker upload to `10.0.1.28:7125` (for another printer, change `PRINT_HOST` in `make_profiles.py` and regenerate), but don't link to Creality's presets. So only these profiles appear in their dropdowns, not Creality's own ones (the 0.2 printer used to offer Creality's 0.4-nozzle presets).

## Bed keep-out zones

The Microprobe sits 20.3 mm behind the nozzle and hits the Z rod housings at the back of the printer. So the printers' bed is not a plain 300 × 300:

| Blocked area (nozzle) | Why |
|---|---|
| Back-left corner, X 0–19 beyond Y 292 | left Z rod housing |
| Middle, X 130–170 beyond Y 293 | middle Z rod housing (3 cm + 1 cm each side) |
| Back-right corner, X 286–300 beyond Y 287 | right Z rod housing |

Orca won't slice a part placed there. The corners are cut out of the bed shape (`printable_area`), and the middle notch is the excluded area (`bed_exclude_area`, shown hatched). Orca checks a part against the outline of the bed shape, so an inward notch alone doesn't stop it, and it allows only one excluded area. The printer enforces the same zones itself (`[keep_out]`): travel moves are routed around them, and anything else is refused.

## What's inside

| Nozzle | Layer heights (mm) | First layer |
|---|---|---|
| 0.2 | 0.04 · 0.06 · 0.08 · 0.10 · 0.12 · 0.14 | 0.12 |
| 0.4 | 0.06 · 0.08 · 0.12 · 0.16 · 0.20 · 0.24 · 0.28 · 0.32 | 0.20 |
| 0.6 | 0.12 · 0.18 · 0.24 · 0.30 · 0.36 · 0.42 | 0.30 |
| 0.8 | 0.16 · 0.24 · 0.32 · 0.40 · 0.48 · 0.56 | 0.40 |
| 1.0 | 0.20 · 0.30 · 0.40 · 0.50 · 0.60 · 0.70 | 0.50 |

- **Layer heights** run from about 20% of the nozzle size (finest) to 70–80% (coarsest).
- **Filaments:** 13 presets: the 12 below, each for all five nozzles, plus `PLA Speed Benchy` (see *Speed Benchy*):

| Filament | Nozzle / bed °C | Max flow (mm³/s) | PA (0.4) | Notes |
|---|---|---|---|---|
| PLA | 220 / 60 | 20 | 0.04 | |
| PLA Rapid | 225 / 60 | 23 | 0.04 | high-speed PLA, based on Creality's High Speed PLA preset |
| PLA Silk | 220 / 60 | 8 | 0.04 | low flow keeps the shine |
| PLA+ | 225 / 60 | 18 | 0.04 | tougher blend, a bit hotter |
| PLA Matte | 220 / 60 | 18 | 0.04 | |
| PETG | 250 / 70 | 12 | 0.046 | |
| PETG Rapid | 250 / 70 | 14 | 0.046 | the Elegoo Rapid PETG settings that printed the Benchy |
| PETG Silk | 245 / 70 | 8 | 0.046 | low flow keeps the shine |
| PETG+ | 245 / 70 | 12 | 0.046 | |
| PETG Matte | 245 / 70 | 11 | 0.046 | |
| ABS / ASA | 260 / 100 | 16 | 0.04 | chamber fan waits for 60 °C |

  Temperatures vary by brand, so check the range printed on the spool. PETG Rapid is the only row that's been proven on this printer: its PA of 0.046 comes from an Orca PA test on the 0.4 nozzle (0.040–0.052 all looked good). The other PETG variants use the same PA as a starting point, and everything else in the table is a starting point too.

## Speed tiers

**59 profiles** (plus the three Speed Benchy ones below). Every layer height has **Balanced**, and the other two tiers exist only where they change the print (`tier_makes_sense()` in `make_profiles.py`).

| Tier | Where | What |
|---|---|---|
| **Balanced** | every layer height | the everyday profile (original names, e.g. `0.20mm Standard @K1 Max Tuned 0.4`) |
| **Precision** | 0.4, 0.6, 0.8, 1.0 nozzles, fine to standard layers (up to half the nozzle size) | real quality: every feature is capped at **10 mm³/s** melt rate (fully melted plastic, good layer bonding) and accelerations are halved. On big nozzles that is much slower than Balanced: 0.8 at 0.40 mm walls ~30 mm/s, 1.0 at 0.50 mm ~19 mm/s. |
| **Fast** | 0.2 nozzle (all), 0.4 nozzle 0.06–0.12 mm, 0.6 nozzle 0.12 mm | infill, inner walls and travel at full speed (×2, 20000 mm/s²), outer wall kept gentle (×1.2, shaper-limit acceleration) |

Why Fast only there: the stock K1 Max hotend melts ~23 mm³/s of fast PLA, and Orca caps every speed at the filament's max flow, so on standard/coarse layers Balanced is already at that limit. On a 120×120×30 mm block Fast saved 29–41% where it's included (0.2 nozzle at 0.10 mm: 10.0 h → 5.9 h; 0.4 at 0.12 mm: 2.7 h → 1.9 h) and under 11% where it isn't. The 0.2 nozzle has no Precision because it never gets near 10 mm³/s. With a high-flow hotend, raise the filaments' `vol` in `MATERIALS` and re-run the generator: Fast then appears on more layer heights by itself.

## Speed Benchy

For fun and bragging rights. Use them with the **`PLA Speed Benchy @K1 Max Tuned`** filament (shown for the 0.4, 0.8 and 1.0 printers). Times are Orca's estimates:

| Profile | Orca estimate |
|---|---|
| `Speed Benchy 0.32mm @K1 Max Tuned 0.4` | **12:28** |
| `Speed Benchy 0.48mm @K1 Max Tuned 0.8` | **9:14** |
| `Speed Benchy 0.60mm @K1 Max Tuned 1.0` | **8:45** |

- **Process:** 2 walls, 10% lightning infill, 3 top / 2 bottom layers, 600 mm/s (800 on the 0.4) and 20000 mm/s² everywhere, with a gentle first layer (80 mm/s, 5000 mm/s²) so it sticks.
- **Filament:** fast PLA at 255 °C (250 °C first layer) and 32 mm³/s, which is the stock K1 hotend's rated maximum. All fans run at 100% from layer 2, and the minimum layer time is 1 s. Use a **high-speed PLA**; normal PLA won't melt that fast. If it under-extrudes, run Orca's max volumetric speed test and lower `vol` for this filament.
- **Why the 0.4 can't reach 10 minutes:** its limit is path length, not melting. More flow and heat help little (25 → 35 mm³/s: 16:44 → 16:26 at 0.28 mm), and 600 vs 800 mm/s makes no difference because the curvy hull never reaches top speed. What helps is 0.32 mm layers with extra-wide 0.55 mm lines (fewer passes). 10 minutes on a 0.4 needs a high-flow hotend.
- **Not counted:** the times are print time only. START_PRINT's soak, mesh and nozzle touch come on top, but they're short for a small print in the middle of a hot bed.

## Why the settings are what they are

- **Start G-code** is one `START_PRINT` line. The printer does the rest itself: glass soak, hot Z re-home, adaptive mesh, nozzle wipe, load-cell nozzle touch and purge. The stock `T0`, which Klipper doesn't know, and the extra Z moves are removed. START_PRINT receives (`START_PARAMS` in `make_profiles.py`):
  - `EXTRUDER_TEMP`, `BED_TEMP`, `CHAMBER_TEMP`: first-layer temperatures and the chamber target.
  - `PROFILE`: the presets' date (`PRESET_DATE`); the printer records it in the start report and arms the first-layer check only when it is there.
  - `FILAMENT_NAME`, `FILAMENT_TYPE`: the filament card key under which the printer keeps the filament's PA and flow.
  - `FIRST_LAYER_HEIGHT`: for the first-layer check.
  - `PRINT_MIN`, `PRINT_MAX`: the whole first layer, so the purge line goes outside the brim.
  - `NOZZLE`, `PLATE`: the printer checks them against the nozzle it has saved and the plate, before any heating.

  `PROFILE`, `FILAMENT_NAME`, `FILAMENT_TYPE` and `PLATE` are in double quotes, because names like `Textured PEI Plate` contain spaces; so filament and plate names must not contain `"`. Files sliced with older presets lack `PROFILE`, `NOZZLE` and `PLATE`: they still print, with warnings.
- **Layer progress:** every layer sends `SET_PRINT_STATS_INFO`, so Fluidd and the screen show layer X/Y and "pause at layer" works. At the start of layer 2 the layer G-code calls `_FIRST_LAYER_AFTER`, the printer's check of the finished first layer.
- **Object labels are on.** The adaptive bed mesh reads them.
- **Acceleration:** walls 4000–5000, top surfaces 2500–3000, infill 8000–10000, travel 12000. The input shaper result (X 3hump_ei 79.2 Hz, Y mzv 44.0 Hz) gives crisp corners up to roughly 4400–5800 mm/s².
- **Jerk is 0**, so Orca no longer overrides the printer's corner velocity of 5 (the value the shaper was tuned with). The stock Creality profile forced 20.
- **Arc fitting is off.** Klipper's `[gcode_arcs]` resolution is 1 mm, which would turn small circles into visible facets.
- **Filament start G-code:**
  - `MPC_SET` gives Kalico's MPC hotend control the material's density and heat capacity.
  - `M141` sets the temperature at which the chamber fan kicks in: PLA 35 °C, PETG 40 °C, ABS/ASA 60 °C (so the chamber stays warm).
  - `SET_PRESSURE_ADVANCE`, the file's only PA command, per nozzle when the printer has learned one (see below). Orca's own *Pressure advance* switch is off on purpose, so Orca adds no second PA command.
- **PETG** uses what printed your good Benchy: 250 °C nozzle, 70 °C bed. PA is 0.046, from your PA test.
- **Flow ratio is 1.0 for every filament.** The printer applies the flow measured by `LIDAR_FLOW_CALIBRATION` itself, as M221 at print start (`FILAMENT_APPLY`, called from `_SAF_START_PRINT_AFTER_BED_MESH` in tuning.cfg), so a ratio in Orca would correct the flow twice.
- **0.2 nozzle:** Arachne walls, and gap fill only on top and bottom surfaces. Orca 2.4.2's gap fill between walls fails on some models at 0.06 and 0.08 mm layers with this nozzle.

## Learned PA and flow from the printer

The printer keeps the PA and flow it has measured per filament and nozzle. The generator can merge them into the presets; it reads them from a file, never from the network:

1. In Fluidd's console, with the printer in standby: `FILAMENT_STORE_EXPORT`. It writes `filament_store_export.json` into the config folder.
2. Download it to `orcaslicer/learned/filament_store_export.json`, either in Fluidd (*Configuration* → right-click the file → *Download*) or with
   `curl -fsS --create-dirs -o orcaslicer/learned/filament_store_export.json http://10.0.1.28:7125/server/files/config/filament_store_export.json`
   (that works because the PC is a Moonraker trusted client; if logins are enforced later, add `-H "X-Api-Key: $MOONRAKER_API_KEY"` with the key from your environment, and never write the key into a file in the repo).
3. `python3 make_profiles.py`, then re-import the zip in Orca.
4. Commit the export file with the regenerated presets. It holds only PA and flow numbers, and the regeneration test needs it.

What the generator does with it:

- **PA per nozzle** goes into the filament start G-code: one `SET_PRESSURE_ADVANCE` line, e.g. `SET_PRESSURE_ADVANCE ADVANCE={if nozzle_diameter[0]==0.6}0.052{else}0.046{endif}`. The `else` value is the learned 0.4 PA, or the table value when there is none; the filament's *Pressure advance* field shows the same value. That's why Orca's PA switch is off: PA comes only from this line.
- **Flow stays 1.0** in Orca. The learned flow is shown in the filament's notes (e.g. `0.4 nozzle: PA 0.05, flow 0.96 (printer applies M221 S104.2)`), because the printer already applies it as M221 at print start.
- The printer still applies its own saved PA and flow at START_PRINT (`FILAMENT_APPLY`), so the presets are the fallback and the record.
- Values outside PA 0–0.2 or flow 0.8–1.2, unknown nozzles and broken entries are skipped with a warning. A file that isn't an export at all stops the generator before it writes anything.
- Filaments in the export that have no preset here (e.g. your own `PLA+ Lithophane`) are listed and skipped; the generator never creates presets from the export.
- If you make your own filament from these presets and replace its filament start G-code, keep the `SET_PRESSURE_ADVANCE` line.

## Still needs calibrating (Orca → Calibration menu)

- **Pressure advance for each nozzle size.** The table PAs are for the 0.4 nozzle. Calibrate the other nozzles on the printer and merge them with the export above; until then every nozzle uses the 0.4 value.
- **Max volumetric speed.** The starting values are PLA 20, PETG 12 (Rapid 14), ABS/ASA 16 mm³/s. PETG Rapid at 18 mm³/s left gaps on the second layer of big flat parts (the first layer is slow, so it looks perfect), so PETG was lowered to safe values. These, not the speed settings, are what limit the 0.8 and 1.0 nozzles, so the Orca max-flow test is worth doing if you use those nozzles a lot.
- **Flow** for each filament brand: measure it on the printer (`LIDAR_FLOW_CALIBRATION`), not with Orca's flow calibration. Orca's flow ratio stays 1.0.

## Testing

Every Balanced process, the tiers on every nozzle, and the Fast tier on a large block were sliced on a 3DBenchy with the Orca 2.4.2 command-line slicer, using the full inherited settings, as were all 13 filaments (`PLA Speed Benchy` with its own Speed Benchy processes). All sliced with the correct layer heights, line widths, first layers, temperatures and object labels. The GUI import itself hasn't been tried.

## Changing things

`make_profiles.py` regenerates everything: run `python3 make_profiles.py` in this folder. It rewrites `machine/`, `process/`, `filament/` and `K1Max-Tuned-OrcaSlicer-profiles.zip` in place, and deletes preset JSON it no longer generates (other files are left alone). `python3 make_profiles.py OUT_DIR` writes the same into another folder instead. All the per-nozzle values are in the `NOZZLES` table at the top, and the per-material values are in `MATERIALS`.

`base/creality_k1max.json` is a frozen snapshot of Creality's three *K1 Max* system printers (0.4, 0.6 and 0.8 nozzle, the whole inherits chain of Orca 2.3.2), minus the keys our printers set themselves (`MACHINE_OVERRIDE_KEYS`). The printers are built from it, and the generator never reads your local Orca install, so an Orca update can't change them silently. Update the snapshot only by hand, on purpose, and regenerate.

Commit the regenerated JSON and zip together with any change to `make_profiles.py`: the test suite (`tests/test_orca_consistency.py`) regenerates everything in memory and fails if the committed files or the zip differ.
