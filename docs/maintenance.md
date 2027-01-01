# Updates and maintenance

[← README](../README.md)

- [Updates](#updates)
- [Cleanup](#cleanup), [boot script](#boot-script), [phase correction](#phase-correction), [driver settings](#driver-settings)
- [SSH](#ssh)
- [Backups](#backups)

## Updates

Cron (`custom/crontab`, merged into root's crontab at boot, other entries kept) runs the update check at 4:00 and tries the cleanup every hour (it cleans once a day).

**Every night at 4:00**, the printer checks Pellcorp and Kalico for new commits. Nothing is installed automatically. The result goes to `UPDATES.md`, visible in Fluidd under Configuration, with a `## Security` section from `security-check.sh`, and a message appears when the printer is idle. It also says when a Kalico update includes new MCU firmware (which needs a power cycle). `check-updates.sh --bg` runs it detached, `--boot` waits until the clock is set (NTP) first. **`PRINTER_CHECK_UPDATES`** runs it on demand.

**`PRINTER_UPDATE_PELLCORP`** / **`PRINTER_UPDATE_KALICO`** run `custom/update.sh`: a snapshot to `/usr/data/backups/k1max-update-<time>` (the last 2 are kept), the overrides saved (committed and pushed here), the update, the plugin links restored, and a check that Klipper came back `ready`. If it didn't, the snapshot is restored automatically, except when a power cycle is pending or Klipper was already broken before the update. The update refuses to start while a print runs or is paused, and when the clock isn't set yet (snapshots are kept by name, so a 2020-stamped one would be pruned at once). A rollback never stops Klipper while a print is running or paused, or while the print state can't be read and Klipper is up: it then changes nothing and the message says to run `update.sh --rollback <snapshot>` after the print. A manual `--rollback` first saves the current config folder as `config-before-rollback-<time>.tar.gz` inside that snapshot (the message names it); if that fails, it refuses. The log is `logs/k1max_update.log`.
```
custom/update.sh [--bg] [--dry-run] pellcorp|kalico
custom/update.sh --snapshot-only
custom/update.sh --rollback /usr/data/backups/k1max-update-<time>
```

> **Kalico updates and the step-generation fix.** On the K1's MIPS CPU, Kalico `nov2026` can stop a long print with "Internal error in stepcompress" ([kalico#1111](https://github.com/KalicoCrew/kalico/issues/1111)). This printer runs the patched `c_helper.so` from [kalico-nov2026/](../kalico-nov2026/README.md). A Kalico update overwrites it: `sh kalico-nov2026/setup.sh check`, then `steps`.

## Cleanup

Once a day, the first hour the printer has nothing to do (`custom/cleanup.sh --daily`; no print, no G-code running): rotated logs, old backups, old G-code when space is low. Of the `deploy-backup-*` folders it keeps the newest 3, plus always the oldest one (the state before this project) and any marked with `deploy-backup-<x>/.keep` or a sibling `deploy-backup-<x>.keep`. With old G-code it deletes only that file's own thumbnails (`<name>-<W>x<H>.png`). `cleanup.sh --dry-run` or `PRINTER_CLEANUP` only list; `PRINTER_CLEANUP APPLY=1` deletes.

## Boot script

`custom/k1max-boot.sh` runs from `/etc/init.d/S54k1max` before Klipper: `all` (default) does the plugin links, the pre-push hook, eth0, the SSH keys, cron and the background jobs; `links`, `ssh`, `cron` and `check` do one part (`check` changes nothing and exits 1 on a FAIL).

## Phase correction

`tuning.cfg` includes `/usr/data/k1max/phase_correction*.cfg`, which the boot script links only when klipper-phase-correction and Kalico's `motion_queuing` are installed ([how](../kalico-nov2026/README.md)). The profile isn't in git: make it with `PHASE_CORRECTION_CALIBRATE` (G28 first, bed clear). The `Phase_Correction` switch turns it on and off.

## Driver settings

`CHOPPER_TUNE_RUN` ([custom/chopper_tune.py](../custom/chopper_tune.py)) looks for the `driver_TBL`, `TOFF`, `HSTRT` and `HEND` the X and Y motors run smoothest with, measured with the accelerometer. It moves one motor at a time (the diagonals of a CoreXY printer), finds the two speeds where it hums most, tries 130-210 settings there and then compares the winner with the present setting, turn and turn about, at 25-200 mm/s. 15-18 min per motor, clear plate, the numbers are calculated on the Pi and kept in `/var/lib/k1-lidar/chopper/`.

It only reports: afterwards the drivers have the old setting, X and Y are homed and phase correction is on again. When it says "better", `CHOPPER_TUNE_SAVE` and `SAVE_CONFIG` keep the setting; then run `PHASE_CORRECTION_CALIBRATE`, the old profile belongs to the old setting. Settings whose chopper could be heard are left out. The method comes from [chopper-autotune](https://github.com/anton-vinogradov/chopper-autotune). During the run the extruder's motor is off (so are the questions to its driver, which got lost beside the accelerometer's data and stopped Klipper in the first try).

First runs on this printer, 2027-01-01: with the present 2/1/0/0 (TBL/TOFF/HSTRT/HEND) the motors hum most at 28-36 and 72 mm/s. Motor A: the best of 168 settings (3/4/7/1) is 13-37 % calmer there, but 11-25 % rougher at 110-200 mm/s. Motor B: 2/4/7/0 is 9-36 % calmer up to 72 mm/s, 9-14 % rougher at 110 and 170-200. Both kept as they were: little to gain at printing speed.

## SSH

Put public keys in `/usr/data/k1max/authorized_keys`; `k1max-boot.sh ssh` (and every boot) merges them with the keys already there. The key must be **ECDSA** (`ssh-keygen -t ecdsa -b 256`): dropbear 2019.78 has no ed25519 support, so an ed25519 key is rejected. The marker file `config/k1max_ssh_keys_only` turns password logins off; create it only after a key login worked in a second session (see step 13 of the [printer checklist](printer-checklist.md)). Keys-only is refused (the log says why, password login stays on) unless `/usr/data/k1max/authorized_keys` itself, not root's merged file, holds a key of a type the running dropbear accepts: `ecdsa-sha2-*` or `ssh-rsa`, `ssh-ed25519` only when `dropbear -h` lists it, never `sk-*`. dropbear is restarted in its own session, so the restart finishes even when it ends the SSH session that ran it, and it is started once more if nothing listens on port 22 afterwards. Deleting the marker and running `k1max-boot.sh ssh` turns passwords back on.

## Backups

### To this repo, from the printer

`/usr/data/pellcorp-overrides` on the printer is a git checkout of this repo. Pellcorp's `CONFIG_OVERRIDES` (also run by the update macros) commits and pushes whenever something changed, so this repo always matches the printer.

The printer pushes with its own **deploy key**, which works for this repo only. K1 firmware ships an old dropbear (2019.78), which has two quirks:

- RSA keys sign with SHA-1, which GitHub rejects for git operations (though `ssh -T` still says hello). Use an **ECDSA** key: `dropbearkey -t ecdsa -s 256 -f /usr/data/.ssh/k1max_github_ecdsa`, then add the public part (`dropbearkey -y -f ...`) under *Settings → Deploy keys* with write access.
- git assumes OpenSSH options that dropbear doesn't understand, so set:
  ```
  git config core.sshCommand "dbclient -i /usr/data/.ssh/k1max_github_ecdsa -y"
  git config ssh.variant simple
  ```

### Secret scan before every push

`custom/prepush-scan.sh` scans what a push would publish; the printer runs it before pushing the overrides, and `prepush-scan.sh --install-hook [REPO]` installs it as a git pre-push hook on a PC. A line it flags wrongly can carry the marker `prepush-scan:allow`. `.gitignore` is an allowlist: a new file has to be added to it before git sees it.

### printer.cfg

Before an automatic SAVE_CONFIG, `custom/backup-printer-cfg.sh` copies `printer.cfg` and `variables.cfg` locally and to the Pi (user `k1backup`, key `/usr/data/.ssh/k1max_pi_ecdsa`, settings in `/usr/data/k1max/backup.conf`). It never blocks the save.
