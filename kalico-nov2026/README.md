# Kalico nov2026 and phase correction on a K1

[← README](../README.md)

How to get a Simple AF printer (K1, K1C, K1 Max) to the versions this printer runs, with any probe, BTT Eddy included. You don't need the rest of this repo for it.

| | This printer |
|---|---|
| Kalico | [pellcorp/kalico](https://github.com/pellcorp/kalico), branch `nov2026`, commit `e907be1b` |
| MCU firmware | mcu0 `221`, noz0 `226`, bed0 `221` (comes with that branch) |
| Phase correction | [klipper-phase-correction](https://github.com/tetsu97/klipper-phase-correction) v0.16.0 |
| Fix for long prints | patched `c_helper.so`, in `k1/` |

> **Read this first.**
> - Simple AF's normal Kalico is `aug2026`. `nov2026` is a branch Pellcorp hasn't made the default yet (checked 2027-01-01).
> - Tested on **one K1 Max with a Microprobe and load cells**. The steps for the other probes come from Pellcorp's installer and wiki and were not run here. My printer also switched from an older Simple AF, so the commands below were checked against the installer's own code, not run on a printer.
> - After switching, stay at the printer with a finger on the power switch for the first `G28`.
> - CFS/AFC users: Simple AF's `nov2026` branch doesn't have the CFS support of `main` yet. Wait.

## Why `aug2026` is not enough

Phase correction hooks into Kalico's `motion_queuing`, which only exists since v2026.11. `aug2026` doesn't have it. On a K1 two more things get in the way:

1. **No compiler.** The plugin builds a small C library at its first start; Creality OS has no `gcc`. Its installer also refuses to run as root, and root is the only user on a K1. So `setup.sh` links the plugin by hand and adds the library ready built. The plugin's author doesn't support root-only firmware: with problems come here, not there.
2. **Long prints can stop** with `Internal error in stepcompress` on the K1's CPU ([kalico#1111](https://github.com/KalicoCrew/kalico/issues/1111), open). It happened here twice in one day. With the patched `c_helper.so`: about 140 hours of printing since 2026-12-13, the longest print 18 hours, no crash during a print.

## 1. Switch to nov2026

Nothing may be printing. Over SSH, back up first:

```
/usr/data/pellcorp/tools/backups.sh --create
```

Both Simple AF **and** Kalico have to go to `nov2026`. Simple AF's branch has the config the new Kalico needs (the load-cell macros and the axis-twist options changed).

```
/usr/data/pellcorp/installer.sh --branch nov2026
/usr/data/pellcorp/installer.sh --update --kalico
/usr/data/pellcorp/installer.sh --kalico-branch nov2026
```

The **second line depends on the probe**:

| Probe | Second line |
|---|---|
| Microprobe, BLTouch, Klicky, EddyNG, load cells | `/usr/data/pellcorp/installer.sh --update --kalico` |
| **BTT Eddy**, stays as it is | `/usr/data/pellcorp/installer.sh --update --kalico --loadcells-zoffset` |
| **BTT Eddy**, changes to EddyNG | `/usr/data/pellcorp/installer.sh --update --kalico --probe eddyng --mount Default` |

- It is the same whether you are on Klipper or already on Kalico.
- Simple AF supports the old BTT Eddy software on Kalico only when the printer's own load cells set the Z offset, hence the longer line. If they don't work on your printer, take EddyNG: the same Eddy, other software, and what Simple AF recommends anyway. `--mount` is the one you have: `Default`, `Pellcorp` or `Slam`.
- Klipper can show an error between the second and the third line. That is expected.
- If `installer.sh` is not found, your Simple AF is old: run the first line as `/usr/data/pellcorp/k1/installer.sh --branch nov2026`.

**Cartographer and Beacon** bring their own plugins. I don't know whether those work with this Kalico: ask on Pellcorp's Discord first.

**Then switch the printer off and on.** That flashes the main, nozzle and bed boards. Check it with `CHECK_FIRMWARE` in Fluidd or `cat /usr/data/mcu.versions`. If it still says an update is pending, switch it off and on once more.

## 2. Calibrate what changed

- **Load cells** (also as the Z offset of another probe): the new Kalico wants one zero value per cell. If Klipper stops with `reference_tare_counts has 1 values, expected 4`, delete that line in the `SAVE_CONFIG` block at the end of `printer.cfg` and restart. Then, with an **empty bed**:
  ```
  LOAD_CELL_CALIBRATE TARE=1 SAVE=1
  SAVE_CONFIG
  ```
  Load cells you have never used need the full [calibration with a weight](https://pellcorp.github.io/creality-wiki/loadcells_zoffset/#calibration). Don't home before that.
- **BTT Eddy / EddyNG**: the firmware for the Eddy itself changed too. Flash the new `/usr/data/klipper/fw/K1/btteddy.uf2` ([how](https://pellcorp.github.io/creality-wiki/eddyng_flashing/)), then repeat the calibration on the wiki page of [BTT Eddy](https://pellcorp.github.io/creality-wiki/btteddy/#calibration) or [EddyNG](https://pellcorp.github.io/creality-wiki/eddyng/), with the Eddy cold. The driver's default coil current changed, so don't trust the old values.
- **Every probe**: check the Z offset before the first print. Axis twist: calibrate again if you use it. Input shaper: worth repeating, the test shakes harder now.

Print something short now. Go on only when that works.

## 3. The fix and phase correction

```
git clone --depth 1 https://github.com/PainfulDirt/K1ProMaxUltra.git /usr/data/K1ProMaxUltra
cd /usr/data/K1ProMaxUltra/kalico-nov2026
sh setup.sh check
```

`check` changes nothing. When it says `ok    Kalico ... fits these files`:

```
sh setup.sh steps
sh setup.sh phase
```

Add this to `printer.cfg`, above the `SAVE_CONFIG` block:

```
[phase_correction]
steppers: stepper_x, stepper_y
compression_error: 0.00001
```

(`compression_error` keeps the extra step data within what the K1's serial link to the main board can carry.) Then:

```
/etc/init.d/S55klipper_service restart
```

Phase correction does nothing until it is calibrated. It needs an accelerometer in the config. Empty plate, heaters off:

```
G28
PHASE_CORRECTION_CALIBRATE
PHASE_CORRECTION_VERIFY
```

`VERIFY` takes about 7 minutes and prints how much less the motors vibrate. Here: X -78 %, Y -75 %.

## Afterwards

- **After every Kalico update** run `sh setup.sh check`. An update puts the original `c_helper.so` back (`sh setup.sh steps` again). While the fix is in, Fluidd calls Kalico "dirty": that is the replaced file. If `check` says the sources differ, remove `[phase_correction]` from the config **before** restarting Klipper, or it won't start.
- **Don't update the plugin** through Fluidd or Mainsail: a newer one needs a newly built library.
- It costs some CPU and about 65 % more step data. If `Timer too close` shows up in `klippy.log`, print slower or turn it off with `PHASE_CORRECTION_DISABLE`. I haven't tried it together with an Eddy.

## Back to aug2026

Remove `[phase_correction]` from `printer.cfg`, then:

```
sh /usr/data/K1ProMaxUltra/kalico-nov2026/setup.sh undo
/usr/data/pellcorp/installer.sh --branch main
/usr/data/pellcorp/installer.sh --kalico-branch aug2026
/usr/data/pellcorp/installer.sh --update
```

Switch the printer off and on. With load cells, delete the `reference_tare_counts` line in the `SAVE_CONFIG` block and measure the zero again.

## What is in `k1/`

Both libraries are GPLv3, built from public sources. `k1/build/build.sh` rebuilds them on a PC with Docker, byte for byte the same.

| File | Source |
|---|---|
| `c_helper.so` | `klippy/chelper` of pellcorp/kalico `e907be1b` + `k1/build/sync-stepgen.patch`: the steps are generated on one thread instead of in the background |
| `phase_sk-f0aea849076801c0.so` | `phase_sk.c` of klipper-phase-correction v0.16.0 with the headers of the same Kalico |
