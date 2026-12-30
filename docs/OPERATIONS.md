# Operations & Future-Change Runbooks

## 1. Switching to or Adding a New LLM Model in Basalt

`basalt-proxy`, `rgb-wave`, and Tailscale Serve are completely model-agnostic. They read model metadata dynamically from `http://127.0.0.1:8081/health` and auto-calibrate token speed (`ema_tps`).

1. Download the new model weights to your storage directory.
2. Create a new profile in `~/ai/basalt/configs/`:
   ```bash
   cp ~/ai/basalt/configs/deepseek-v4.1-flash.json ~/ai/basalt/configs/<new-model>.json
   nano ~/ai/basalt/configs/<new-model>.json
   ```
3. **Critical rules for every Basalt config:**
   - **Port must be `8081`** (port `8080` is owned by `basalt-proxy.service`; `bsrv` refuses to start configs bound to `8080`).
   - Keep `idle-unload` configured if you want VRAM automatically released between sessions so `rgb-wave` relaxes back to the 90s idle cadence.
4. Activate and test:
   ```bash
   bsrv switch <new-model>
   bsrv test
   ```

---

## 2. Swapping, Upgrading, or Adding a GPU

1. Stop inference cleanly before powering down: `bsrv shutdown`.
2. **Driver compatibility:**
   - **NVIDIA (Turing / Ampere / Ada / Blackwell / newer):** Keep `nvidia-driver-*-open` (`sudo apt update && ubuntu-drivers devices && sudo ubuntu-drivers install`).
   - **AMD / Intel GPU swap:** Update `SystemMonitor._query_vram()` in `/opt/rgb-wave/rgb_wave.py` to read from `rocm-smi` or `/sys/class/drm/card*/device/mem_info_vram_*`.
3. **Check GPU ordering (`GPU 0` vs `GPU 1`):**
   ```bash
   nvidia-smi -L
   nvidia-smi --query-gpu=index,pci.bus_id,name,memory.total --format=csv
   ```
   - If PCIe enumeration changed, pin Basalt by GPU UUID (`CUDA_VISIBLE_DEVICES=GPU-<uuid>` in `~/ai/basalt/basalt.env`) so future slot swaps never flip it.
   - **RGB VRAM cadence requires zero changes:** `rgb_wave.py` sums `memory.used / memory.total` across *all* detected GPUs automatically.
4. **Update OpenRGB GPU lighting:**
   - Run `rgb-probe` to find the new card's OpenRGB device name and zone.
   - Update the GPU `"match"` entry in `/etc/rgb-wave/layout.json`, then run `rgb-wave-reload && rgb-wave-now 205`.

---

## 3. Pinning Robotics Simulations (Isaac Lab / MuJoCo / ROS 2) to GPU 1 (RTX 3060)

Keep simulation workloads isolated from Basalt on GPU 0 (RTX 5080):

```bash
# Run any PyTorch / Isaac Lab / MuJoCo process strictly on GPU 1:
CUDA_VISIBLE_DEVICES=1 VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/nvidia_icd.json <command>

# Docker / NVIDIA Container Toolkit:
docker run --gpus '"device=1"' ...
```
- Optional convenience alias in `~/.bashrc`: `alias on3060='CUDA_VISIBLE_DEVICES=1'`.
- Because `rgb-wave` reads total multi-GPU VRAM, running DeepSeek on GPU 0 plus sims on GPU 1 naturally drives wave cadence toward the 10-second busy ceiling.

---

## 4. Customizing Lighting, Colors & State-Machine Timings

### Change Standing Warm-White Idle Color
```bash
rgb-color --save 255 170 80
rgb-wave-reload
```

### Tune Wave & State-Machine Parameters (`/etc/rgb-wave/layout.json`)
Edit `/etc/rgb-wave/layout.json`, then run `rgb-wave-reload`:

| Key | Default | Effect |
| :--- | :--- | :--- |
| `wave_duration_sec` | `5.0` | Total sweep time across case + keyboard |
| `wave_width` | `0.50` | Ribbon thickness (`0.35` = tight, `0.65` = wide) |
| `palette_order` | `["tint","tone","base","shade"]` | Monochromatic harmony stop order |
| `min_saturation` / `max_saturation` | `0.16` / `1.00` | Random saturation range (always > 15%) |
| `tilt_deg_min` / `tilt_deg_max` | `10.0` / `18.0` | Subtle 2D diagonal wave tilt (set both to `0.0` for vertical) |
| `basalt.vram_idle_interval_sec` | `90.0` | Wave cadence at 0% total VRAM |
| `basalt.vram_full_interval_sec` | `10.0` | Wave cadence at 100% total VRAM |
| `basalt.loading_period_sec` | `5.0` | Warm-amber breath period (`20% ↔ 100%`) while loading weights |
| `basalt.request_period_sec` | `2.0` | Warm-amber breath period (`0% ↔ peak`) during active inference |
| `basalt.request_min_peak` | `0.10` | Starting peak brightness at 0% request progress |
| `basalt.request_brightness_gamma` | `1.65` | Perceptual curve shaping progress ramp (higher = bigger surge near finish) |
| `basalt.asymptotic_tau_tokens` | `280.0` | Token ramp constant when clients omit `max_tokens` (or set > 2048) |
| `basalt.flash_hold_sec` / `flash_fade_sec` | `0.5` / `1.0` | Completion flash hold time and smooth fade back to warm amber |
| `basalt.success_color` | `[130, 255, 45]` | Warm-white-balanced pastel green (low blue to prevent cyan shift) |
| `basalt.error_color` | `[255, 85, 40]` | Warm-white-balanced pastel red |

### Rewiring ARGB Strips or Adding Fans
1. Run `sudo rgb-calibrate` to measure exact LED counts on `ARGB1`, `ARGB2`, and `ARGB3`.
2. Keep `"skip_devices": ["lian li"]` in `/etc/rgb-wave/layout.json` while `uni-sync` uses `"sync_rgb": true`; writing USB packets directly to the Lian Li hub knocks it out of 40 FPS motherboard sync mode.

---

## 5. Networking & Remote Access

- **Wi-Fi troubleshooting (Intel BE200):** `server-dash` uses `/usr/sbin/iw`. If no interface appears, inspect `rfkill list wifi` and `lspci -k | grep -A 3 -i network`.
- **Switch to Ethernet:** Check link speed with `ethtool <iface> | grep Speed` and swap the `wifi_info` block in `/usr/local/bin/server-dash`.
- **Disable remote Tailscale exposure:** `sudo tailscale serve reset`.

---

## 6. Quick Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| Fans freeze or ignore waves | Confirm `"sync_rgb": true` in `/etc/uni-sync/uni-sync.json`, run `sudo systemctl restart uni-sync.service rgb-wave.service` |
| `rgb-wave` stuck waiting on OpenRGB | Run `systemctl status openrgb-server.service`; verify `lsmod \| grep i2c` |
| Requests work on `:8081` but fail on `:8080` | Check `journalctl -u basalt-proxy.service -n 30`; ensure Basalt config uses port `8081` |
| No breathing/flash on inference | Ensure client hits port **`8080`** (via `basalt-proxy`), not `8081` directly |
| Test pastel red error flash | Run `curl -X POST http://127.0.0.1:8080/v1/chat/completions -d '{bad'` |
| `nvidia-smi` breaks after kernel update | `sudo apt install --reinstall linux-headers-$(uname -r) && dkms status`, then reboot |
