#!/bin/sh
# Install the k1-lidar service on a helper computer (Debian / DietPi /
# Raspberry Pi OS). Run as root from a checkout of this repo:
#   sh helper/install.sh
# The addresses come from custom/k1max-net.env (ETH0_ADDR, HELPER_ADDR,
# LIDAR_BRIDGE_PORT, LIDAR_SERVICE_PORT), copied to /etc/default/k1-lidar
# for the unit. The service runs as the unprivileged user k1lidar (group
# k1lidar) and writes only /var/lib/k1-lidar (camera photos and scans).
set -e
R=$(cd "$(dirname "$0")/.." && pwd)
NET="$R/custom/k1max-net.env"
if [ ! -f "$NET" ]; then
    echo "install.sh: $NET is missing (the printer <-> Pi addresses)" >&2
    exit 1
fi
# KEY=value lines only (comments and blank lines dropped)
ENV=$(sed -n 's/^\([A-Z][A-Z0-9_]*=[^[:space:]]*\)[[:space:]]*$/\1/p' "$NET")
for k in ETH0_ADDR HELPER_ADDR LIDAR_BRIDGE_PORT LIDAR_SERVICE_PORT; do
    if ! printf '%s\n' "$ENV" | grep -q "^$k=."; then
        echo "install.sh: $k is missing in $NET" >&2
        exit 1
    fi
done
# the service user and its group (W6's k1pi joins the group to read the
# trend page)
getent group k1lidar > /dev/null 2>&1 || groupadd --system k1lidar
id k1lidar > /dev/null 2>&1 ||
    useradd --system --gid k1lidar --home-dir /var/lib/k1-lidar \
        --no-create-home --shell /usr/sbin/nologin k1lidar
mkdir -p /opt/k1-lidar /var/lib/k1-lidar
chown -R k1lidar:k1lidar /var/lib/k1-lidar
# group-traversable: W6's k1pi (a member of group k1lidar) reads trend.html
chmod 0750 /var/lib/k1-lidar
printf '# written by helper/install.sh from custom/k1max-net.env\n%s\n' \
    "$ENV" > /etc/default/k1-lidar
chmod 0644 /etc/default/k1-lidar
# the service, the camera/PA/flow modules it imports, the trend page
# renderer (lidar_trend.py: /var/lib/k1-lidar/trend.html, mode 0640, group
# k1lidar), the shared analysis (lidar.py imports lidar_checks.py) and the
# FL8-FL10 spike scripts (spike_*.py, run by hand; they import lidar.py)
cp "$R/custom/lidar.py" "$R/custom/lidar_checks.py" "$R"/helper/lidar_*.py \
    "$R"/helper/spike_*.py /opt/k1-lidar/
for m in lidar.py lidar_checks.py lidar_service.py lidar_camera.py lidar_pa_flow.py lidar_bands.py lidar_trend.py lidar_xycheck.py lidar_microscope.py lidar_shaper.py lidar_shaper_calibrate.py lidar_shaper_defs.py lidar_chopper.py lidar_phase.py spike_shrink.py spike_tare.py spike_zdrift.py; do
    [ -f "/opt/k1-lidar/$m" ] || { echo "missing /opt/k1-lidar/$m"; exit 1; }
done
ls /opt/k1-lidar
# numpy + PIL: the camera calibrations, PA and flow analysis
if ! python3 -c "import numpy, PIL" 2>/dev/null; then
    echo "installing python3-numpy python3-pil"
    if ! { apt-get update && apt-get install -y python3-numpy python3-pil; }; then
        echo "WARNING: could not install numpy/PIL (offline?): LiDAR scans and"
        echo "meshes work, the camera/PA/flow calibrations answer an error until"
        echo "'apt-get install python3-numpy python3-pil' succeeds"
    fi
fi
python3 -c "import numpy, PIL; print('numpy', numpy.__version__, 'PIL', PIL.__version__)" || true
# matplotlib: only the phase correction graphs
python3 -c "import matplotlib" 2>/dev/null ||
    apt-get install -y --no-install-recommends python3-matplotlib fonts-dejavu-core ||
    echo "WARNING: no matplotlib: no phase correction graphs"
cp "$R/helper/k1-lidar.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable k1-lidar
systemctl restart k1-lidar
systemctl --no-pager status k1-lidar | head -5
