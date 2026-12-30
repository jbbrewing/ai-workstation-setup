#!/usr/bin/env bash
set -euo pipefail

if [[ "$EUID" -eq 0 ]]; then
  echo "Run ./install.sh as your normal user (not sudo); it elevates with sudo as needed." >&2
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="$USER"
TARGET_HOME="$HOME"

echo "=== [1/7] Installing base APT packages ==="
sudo -v
sudo apt update
sudo apt install -y \
  git curl ca-certificates jq tmux iw i2c-tools nvme-cli \
  python3 python3-venv python3-pip build-essential libudev-dev \
  pkg-config openrgb

echo "=== [2/7] Enabling i2c kernel modules for OpenRGB ==="
sudo modprobe i2c-dev || true
sudo modprobe i2c-i801 || true
printf "i2c-dev\ni2c-i801\n" | sudo tee /etc/modules-load.d/openrgb.conf >/dev/null
sudo usermod -aG i2c "$TARGET_USER" || true

echo "=== [3/7] Installing uni-sync (Lian Li Uni Hub motherboard sync) ==="
if ! command -v uni-sync >/dev/null 2>&1 && [[ ! -x /usr/local/bin/uni-sync ]]; then
  if ! command -v cargo >/dev/null 2>&1; then
    sudo apt install -y cargo rustc
  fi
  TMP_DIR="$(mktemp -d)"
  git clone https://github.com/EightB1ts/uni-sync.git "$TMP_DIR/uni-sync"
  (cd "$TMP_DIR/uni-sync" && chmod +x install.sh && sudo ./install.sh)
  rm -rf "$TMP_DIR"
else
  echo "  uni-sync already installed."
fi

echo "=== [4/7] Creating Python venv (/opt/load-rgb/.venv) ==="
sudo mkdir -p /opt/load-rgb /opt/rgb-wave /etc/rgb-wave /etc/uni-sync
if [[ ! -x /opt/load-rgb/.venv/bin/python ]]; then
  sudo python3 -m venv /opt/load-rgb/.venv
fi
sudo /opt/load-rgb/.venv/bin/pip install --upgrade pip openrgb-python

echo "=== [5/7] Installing scripts, daemons, and configs ==="
for f in "$REPO_DIR"/bin/*; do
  [[ -f "$f" ]] || continue
  sudo install -m 0755 "$f" "/usr/local/bin/$(basename "$f")"
done

sudo install -m 0755 "$REPO_DIR/opt/rgb-wave/rgb_wave.py" /opt/rgb-wave/rgb_wave.py
sudo install -m 0755 "$REPO_DIR/opt/rgb-wave/basalt_proxy.py" /opt/rgb-wave/basalt_proxy.py
sudo install -m 0644 "$REPO_DIR/etc/default/rgb-color" /etc/default/rgb-color
sudo install -m 0644 "$REPO_DIR/etc/rgb-wave/layout.json" /etc/rgb-wave/layout.json
sudo install -m 0644 "$REPO_DIR/etc/uni-sync/uni-sync.json" /etc/uni-sync/uni-sync.json

mkdir -p "$TARGET_HOME/ai/basalt/configs"
for cfg in "$REPO_DIR"/basalt/configs/*.json; do
  [[ -f "$cfg" ]] || continue
  sed "s|/home/brewing|$TARGET_HOME|g" "$cfg" > "$TARGET_HOME/ai/basalt/configs/$(basename "$cfg")"
done
if [[ ! -e "$TARGET_HOME/ai/basalt/basalt_config.json" && -f "$TARGET_HOME/ai/basalt/configs/deepseek-v4.1-flash.json" ]]; then
  ln -sfn configs/deepseek-v4.1-flash.json "$TARGET_HOME/ai/basalt/basalt_config.json"
fi
if [[ ! -f "$TARGET_HOME/ai/basalt/basalt.env" && -f "$REPO_DIR/basalt/basalt.env.example" ]]; then
  sed "s|/home/brewing|$TARGET_HOME|g" "$REPO_DIR/basalt/basalt.env.example" > "$TARGET_HOME/ai/basalt/basalt.env"
  echo "  [!] Created ~/ai/basalt/basalt.env from example — review paths before starting Basalt."
fi

echo "=== [6/7] Installing systemd units, sudoers, and bsrv alias ==="
for svc in "$REPO_DIR"/etc/systemd/system/*.service; do
  [[ -f "$svc" ]] || continue
  sed -e "s|/home/brewing|$TARGET_HOME|g" -e "s|^User=brewing$|User=$TARGET_USER|g" "$svc" \
    | sudo tee "/etc/systemd/system/$(basename "$svc")" >/dev/null
done

TMP_SUDO="$(mktemp)"
sed "s|^brewing |${TARGET_USER} |g" "$REPO_DIR/etc/sudoers.d/basalt-ctl" > "$TMP_SUDO"
sudo visudo -cf "$TMP_SUDO"
sudo install -o root -g root -m 0440 "$TMP_SUDO" /etc/sudoers.d/basalt-ctl
rm -f "$TMP_SUDO"

grep -qxF "alias bsrv='/usr/local/bin/basalt-ctl'" "$TARGET_HOME/.bashrc" || \
  echo "alias bsrv='/usr/local/bin/basalt-ctl'" >> "$TARGET_HOME/.bashrc"

echo "=== [7/7] Enabling and starting services ==="
sudo systemctl daemon-reload
sudo systemctl enable --now openrgb-server.service uni-sync.service rgb-wave.service || true

if [[ -x "$TARGET_HOME/ai/basalt/bin/basalt" ]]; then
  sudo systemctl enable --now basalt.service basalt-proxy.service || true
else
  echo "  [!] Basalt binary not yet present at ~/ai/basalt/bin/basalt."
  echo "      Install Basalt + weights, then run: bsrv start"
fi

echo ""
echo "Install complete! Run 'source ~/.bashrc && bsrv status' to verify."
