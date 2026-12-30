# Ubuntu 26.04 AI Workstation & Reactive RGB Setup

Complete, reproducible setup for a dual-GPU Ubuntu 26.04 AI workstation featuring Basalt LLM serving, a live telemetry proxy, a 40 FPS 2D monochromatic RGB wave engine, and a tmux system dashboard.

## Hardware Baseline

| Component | Model | Role |
| :--- | :--- | :--- |
| CPU | Intel Core Ultra 7 265K | Host compute (Arrow Lake) |
| Motherboard | ASUS ROG STRIX Z890-F GAMING WIFI | 40 FPS ARGB (`ARGB1` Front Oval, `ARGB2` Lian Li Sync, `ARGB3` 24-pin Cable), Intel BE200 Wi-Fi 7, I226-V Ethernet |
| GPU 0 | ZOTAC RTX 5080 (16 GB, Blackwell) | Primary LLM inference (Basalt), requires NVIDIA open kernel modules |
| GPU 1 | Gigabyte RTX 3060 Gaming OC (12 GB) | Secondary GPU for robotics simulations (Isaac Lab / MuJoCo) |
| RAM | 4× Corsair Vengeance RGB DDR5 | 44 GiB RAM cap configured for Basalt |
| Fans / Cooler | Lian Li Uni Hub (SL-Infinity) | Driven via `uni-sync` Motherboard Sync (`ARGB2`) at 40 FPS |
| Keyboard | Corsair Strafe | 2D per-key matrix swept at 40 FPS |

## Architecture

```text
Tailscale Serve (https://<your-node>.ts.net/)
       │
       ▼
127.0.0.1:8080  ──▶  basalt-proxy.service (tracks active requests, tokens, success/fail)
       │                     │
       │                     └── GET /_rgb_state ──┐
       ▼                                           ▼
127.0.0.1:8081  ──▶  basalt.service          rgb-wave.service (40 FPS 2D wave + state machine)
                     (GPU 0 / RTX 5080)            │
                                                   ▼
                                             openrgb-server.service (127.0.0.1:6742)
                                             + uni-sync.service (ARGB2 sync to Lian Li hub)
```

---

## Full Reinstall From Scratch (Ubuntu 26.04 LTS)

### 1. BIOS / UEFI Settings
- Enable **Above 4G Decoding** and **Re-Size BAR**.
- Set **Primary Display** to `PEG` / `PCIe`.
- Disable **Secure Boot** (or enroll a MOK key for kernel modules).
- Keep your BIOS PWM fan curves configured on the motherboard header attached to the Lian Li Uni Hub.

### 2. Base OS & NVIDIA Open Kernel Modules
Blackwell GPUs (RTX 5080) require the **open** NVIDIA kernel modules (also recommended for Ampere RTX 3060).

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y ubuntu-drivers-common linux-headers-$(uname -r)

# Inspect available open drivers and install the recommended -open branch:
ubuntu-drivers devices
sudo ubuntu-drivers install
sudo reboot
```

Verify both GPUs after reboot:
```bash
nvidia-smi
```

### 3. Clone & Run the Automated Installer
```bash
git clone [https://github.com/](https://github.com/)<YOUR_USER>/<YOUR_REPO>.git ~/ai-workstation-setup
cd ~/ai-workstation-setup
chmod +x install.sh
./install.sh
source ~/.bashrc
```

### 4. Restore Basalt Binary & Model Weights
1. Install the `basalt` binary to `~/ai/basalt/bin/basalt`.
2. Download your model weights to the path specified in `~/ai/basalt/configs/deepseek-v4.1-flash.json`.
3. Review `~/ai/basalt/basalt.env` (created from `basalt/basalt.env.example`).
4. Start and verify:
   ```bash
   bsrv start
   bsrv status
   bsrv test
   ```

### 5. Reconnect Tailscale Serve
```bash
curl -fsSL [https://tailscale.com/install.sh](https://tailscale.com/install.sh) | sh
sudo tailscale up
sudo tailscale serve --bg [http://127.0.0.1:8080](http://127.0.0.1:8080)
tailscale serve status
```

### 6. Calibrate LEDs (If Needed) & Verify
```bash
sudo rgb-calibrate    # Walks a cyan LED over ARGB1/2/3 to lock exact strip lengths
rgb-wave-now 205      # Preview cobalt-blue 2D sweep across PC + keyboard
server-dash           # Launch tmux system dashboard
```

---

## Complete Command Reference

### Basalt Server (`bsrv` alias -> `/usr/local/bin/basalt-ctl`)
| Command | What It Does |
| :--- | :--- |
| `bsrv start` | Validates active config (blocking port 8080 conflicts) and starts `basalt` + `basalt-proxy` |
| `bsrv stop` or `bsrv shutdown` | Cleanly stops `basalt-proxy` and `basalt` (`rgb-wave` returns to VRAM-wave mode) |
| `bsrv restart` | Validates config and restarts `basalt` + `basalt-proxy` |
| `bsrv status` | Shows systemd service states, active model symlink, `/health` JSON, and dual-GPU VRAM |
| `bsrv models` | Lists all saved model configs in `~/ai/basalt/configs/` (marks active with `*`) |
| `bsrv switch <name>` | Validates `configs/<name>.json`, swaps symlink, and restarts Basalt + proxy |
| `bsrv test` | Queries `/health` for the active model name and streams a live test prompt |
| `bsrv logs` | Follows live `basalt.service` logs (`Ctrl+C` to exit) |

### RGB Lighting Controls
| Command | What It Does |
| :--- | :--- |
| `rgb-wave-now` | Triggers a random monochromatic wave immediately |
| `rgb-wave-now <0-360>` | Triggers a wave at a specific color-wheel hue (`0`=red, `120`=green, `205`=blue, `300`=magenta) |
| `rgb-wave-reload` | Hot-reloads `/etc/rgb-wave/layout.json` and `/etc/default/rgb-color` without restarting |
| `rgb-color --save <R> <G> <B>` | Sets and saves the standing warm-white idle color (default: `255 170 80`) |
| `rgb-color --from-config` | Re-applies the saved color from `/etc/default/rgb-color` |
| `sudo rgb-calibrate` | Interactive cyan-dot LED counter for `ARGB1`, `ARGB2`, and `ARGB3` |
| `rgb-probe` | Highlights each OpenRGB device/zone one by one for mapping new hardware |

### System, Logs & Remote Access
| Command | What It Does |
| :--- | :--- |
| `server-dash` | Launches or re-attaches the `tmux` monitoring dashboard |
| `journalctl -u rgb-wave.service -n 20 -f` | Watches live RGB wave hues, VRAM cadence, and Basalt state transitions |
| `journalctl -u basalt-proxy.service -n 20 -f` | Watches proxy logs |
| `curl -sS http://127.0.0.1:8080/_rgb_state \| jq` | Inspects live active requests, token counts, and `ema_tps` |
| `curl -sS http://127.0.0.1:8080/health \| jq` | Checks Basalt `/health` through the proxy |
| `sudo tailscale serve status` | Checks remote HTTPS endpoint status |

See **[docs/OPERATIONS.md](docs/OPERATIONS.md)** for runbooks covering GPU swaps, adding new LLM models, RTX 3060 robotics pinning, RGB customization, and troubleshooting.
