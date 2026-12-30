#!/opt/load-rgb/.venv/bin/python
import colorsys
import json
import math
import os
import random
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from openrgb import OpenRGBClient
from openrgb.utils import RGBColor

HOST = "127.0.0.1"
PORT = 6742
LAYOUT_PATH = "/etc/rgb-wave/layout.json"
COLOR_CFG_PATH = "/etc/default/rgb-color"
TRIGGER_FILE = "/run/rgb-wave.trigger"

TRIGGER_NOW = False
RELOAD_CFG = False
SHUTDOWN = False


def on_usr1(signum, frame):
    global TRIGGER_NOW
    TRIGGER_NOW = True


def on_hup(signum, frame):
    global RELOAD_CFG
    RELOAD_CFG = True


def on_term(signum, frame):
    global SHUTDOWN
    SHUTDOWN = True


signal.signal(signal.SIGUSR1, on_usr1)
signal.signal(signal.SIGHUP, on_hup)
signal.signal(signal.SIGTERM, on_term)
signal.signal(signal.SIGINT, on_term)


def load_rest_white():
    r, g, b = 255, 170, 80
    if os.path.exists(COLOR_CFG_PATH):
        with open(COLOR_CFG_PATH) as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = [p.strip() for p in line.split("=", 1)]
                    if k == "RGB_R":
                        r = int(v)
                    elif k == "RGB_G":
                        g = int(v)
                    elif k == "RGB_B":
                        b = int(v)
    return (float(r), float(g), float(b))


def load_layout():
    with open(LAYOUT_PATH) as f:
        return json.load(f)


def consume_forced_hue():
    if not os.path.exists(TRIGGER_FILE):
        return None
    try:
        raw = open(TRIGGER_FILE).read().strip()
        os.remove(TRIGGER_FILE)
        if raw:
            return (float(raw) % 360.0) / 360.0
    except Exception:
        pass
    return None


def hsl_to_rgb255(h, s, l):
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return (r * 255.0, g * 255.0, b * 255.0)


def rgb_to_lin(c, gamma):
    if gamma == 1.0:
        return (c[0] / 255.0, c[1] / 255.0, c[2] / 255.0)
    return (
        (max(0.0, min(255.0, c[0])) / 255.0) ** gamma,
        (max(0.0, min(255.0, c[1])) / 255.0) ** gamma,
        (max(0.0, min(255.0, c[2])) / 255.0) ** gamma,
    )


def lin_to_tuple(c, inv_gamma):
    if inv_gamma == 1.0:
        return (
            max(0, min(255, int(round(max(0.0, min(1.0, c[0])) * 255.0)))),
            max(0, min(255, int(round(max(0.0, min(1.0, c[1])) * 255.0)))),
            max(0, min(255, int(round(max(0.0, min(1.0, c[2])) * 255.0)))),
        )
    return (
        max(0, min(255, int(round((max(0.0, min(1.0, c[0])) ** inv_gamma) * 255.0)))),
        max(0, min(255, int(round((max(0.0, min(1.0, c[1])) ** inv_gamma) * 255.0)))),
        max(0, min(255, int(round((max(0.0, min(1.0, c[2])) ** inv_gamma) * 255.0)))),
    )


def lerp3(a, b, t):
    return (
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    )


def hue_dist_deg(h1, h2):
    d = abs((h1 - h2) * 360.0) % 360.0
    return min(d, 360.0 - d)


def pick_hue(last_hue, min_gap_deg):
    if last_hue is None or min_gap_deg <= 0.0:
        return random.random()
    for _ in range(32):
        cand = random.random()
        if hue_dist_deg(cand, last_hue) >= min_gap_deg:
            return cand
    return random.random()


def build_palette_lut(cfg, rest_white, last_hue, forced_hue=None, status_note="", lut_size=256):
    gamma = float(cfg.get("gamma", 1.0))
    inv_gamma = 1.0 / gamma
    min_gap = float(cfg.get("min_hue_gap_deg", 0.0))

    hue = forced_hue if forced_hue is not None else pick_hue(last_hue, min_gap)
    min_sat = max(0.151, float(cfg.get("min_saturation", 0.16)))
    max_sat = min(1.0, float(cfg.get("max_saturation", 1.00)))
    sat = random.uniform(min_sat, max_sat)
    light = float(cfg.get("lightness", 0.50))

    base_rgb = hsl_to_rgb255(hue, sat, light)
    tint_rgb = hsl_to_rgb255(hue, sat, min(0.88, light + 0.22))
    tone_rgb = hsl_to_rgb255(hue, max(0.12, sat * 0.60), light)
    shade_rgb = hsl_to_rgb255(hue, sat, max(0.14, light * 0.48))

    named_lin = {
        "tint": rgb_to_lin(tint_rgb, gamma),
        "tone": rgb_to_lin(tone_rgb, gamma),
        "base": rgb_to_lin(base_rgb, gamma),
        "shade": rgb_to_lin(shade_rgb, gamma),
    }
    rest_lin = rgb_to_lin(rest_white, gamma)

    order = cfg.get("palette_order", ["tint", "tone", "base", "shade"])
    color_stops = [named_lin[k] for k in order if k in named_lin]
    edge = max(0.03, min(0.20, float(cfg.get("edge_blend", 0.08))))

    knots = [(0.0, rest_lin)]
    n_stops = len(color_stops)
    for idx, col in enumerate(color_stops):
        pos = edge + (1.0 - 2.0 * edge) * (idx / max(1, n_stops - 1))
        knots.append((pos, col))
    knots.append((1.0, rest_lin))

    lut = []
    for i in range(lut_size):
        u = i / (lut_size - 1)
        for k in range(len(knots) - 1):
            p0, c0 = knots[k]
            p1, c1 = knots[k + 1]
            if u <= p1 or k == len(knots) - 2:
                t = (u - p0) / max(1e-6, p1 - p0)
                lt = 0.5 - 0.5 * math.cos(max(0.0, min(1.0, t)) * math.pi)
                lut.append(lin_to_tuple(lerp3(c0, c1, lt), inv_gamma))
                break

    fmt = lambda c: f"({int(round(c[0]))},{int(round(c[1]))},{int(round(c[2]))})"
    suffix = f" | {status_note}" if status_note else ""
    print(
        f"Wave -> H={int(round(hue * 360))}deg S={int(round(sat * 100))}% L={int(round(light * 100))}% "
        f"[{'->'.join(order)}] tint={fmt(tint_rgb)} tone={fmt(tone_rgb)} "
        f"base={fmt(base_rgb)} shade={fmt(shade_rgb)}{suffix}",
        flush=True,
    )
    return lut, hue


class SystemMonitor(threading.Thread):
    """Polls total multi-GPU VRAM, Basalt /health, and basalt-proxy /_rgb_state."""

    def __init__(self, cfg):
        super().__init__(daemon=True)
        bcfg = cfg.get("basalt", {})
        self.enabled = bool(bcfg.get("enabled", True))
        self.health_url = bcfg.get("health_url", "http://127.0.0.1:8081/health")
        self.proxy_url = bcfg.get("proxy_state_url", "http://127.0.0.1:8080/_rgb_state")
        self.poll_sec = max(0.10, float(bcfg.get("poll_sec", 0.15)))
        self.vram_poll_sec = max(0.5, float(bcfg.get("vram_poll_sec", 1.5)))
        self.idle_interval = float(bcfg.get("vram_idle_interval_sec", 90.0))
        self.full_interval = float(bcfg.get("vram_full_interval_sec", 10.0))
        self.tau_tokens = max(50.0, float(bcfg.get("asymptotic_tau_tokens", 280.0)))

        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.last_vram_t = 0.0

        self.vram_ratio = 0.0
        self.vram_used_mib = 0
        self.vram_total_mib = 0

        self.basalt_loading = False
        self.basalt_online = False
        self.basalt_model = None

        self.active_requests = 0
        self.requests = []
        self.ema_tps = 25.0
        self.last_event = {"id": 0, "status": "none", "ts": 0.0}
        self._last_logged_mode = None

    def _query_vram(self):
        try:
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                stderr=subprocess.DEVNULL,
                timeout=1.0,
                text=True,
            ).strip()
            used_sum = 0.0
            total_sum = 0.0
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) == 2:
                    used_sum += float(parts[0])
                    total_sum += float(parts[1])
            ratio = max(0.0, min(1.0, used_sum / total_sum)) if total_sum > 0 else 0.0
            return ratio, int(round(used_sum)), int(round(total_sum))
        except Exception:
            return 0.0, 0, 0

    def _fetch_json(self, url, timeout=0.35):
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))

    def poll_once(self, force_vram=False):
        now = time.monotonic()

        if force_vram or (now - self.last_vram_t) >= self.vram_poll_sec:
            vr, vu, vt = self._query_vram()
            with self.lock:
                self.vram_ratio = vr
                self.vram_used_mib = vu
                self.vram_total_mib = vt
                self.last_vram_t = now

        if not self.enabled:
            return

        loading = False
        online = False
        model = None
        try:
            h = self._fetch_json(self.health_url)
            online = True
            model = h.get("model") or "model"
            loading = bool(h.get("loading", False))
        except urllib.error.HTTPError as e:
            if e.code == 503:
                online = True
                loading = True
                model = "model"
        except Exception:
            online = False

        active_reqs = 0
        reqs_list = []
        ema_tps = self.ema_tps
        last_ev = None
        try:
            st = self._fetch_json(self.proxy_url)
            active_reqs = int(st.get("active_requests", 0))
            reqs_list = st.get("requests") or []
            ema_tps = float(st.get("ema_tps", ema_tps))
            if isinstance(st.get("last_event"), dict):
                last_ev = st["last_event"]
        except Exception:
            active_reqs = 0
            reqs_list = []

        with self.lock:
            self.basalt_loading = loading
            self.basalt_online = online
            self.basalt_model = model
            self.active_requests = active_reqs
            self.requests = reqs_list
            self.ema_tps = ema_tps
            if last_ev is not None:
                self.last_event = last_ev

            if loading:
                mode_tag = f"loading ({model})"
            elif active_reqs > 0:
                mode_tag = f"generating ({active_reqs} active)"
            elif online:
                mode_tag = f"idle ({model})"
            else:
                mode_tag = "offline"

            if mode_tag != self._last_logged_mode:
                self._last_logged_mode = mode_tag
                print(
                    f"State -> {mode_tag} | VRAM={int(round(self.vram_ratio * 100))}% "
                    f"({self.vram_used_mib}/{self.vram_total_mib} MiB)",
                    flush=True,
                )

    def snapshot(self):
        with self.lock:
            return {
                "vram_ratio": self.vram_ratio,
                "vram_used_mib": self.vram_used_mib,
                "vram_total_mib": self.vram_total_mib,
                "loading": self.basalt_loading,
                "online": self.basalt_online,
                "model": self.basalt_model,
                "active_requests": self.active_requests,
                "requests": list(self.requests),
                "ema_tps": self.ema_tps,
                "last_event": dict(self.last_event),
            }

    def vram_interval(self):
        with self.lock:
            r = self.vram_ratio
        return self.idle_interval - (self.idle_interval - self.full_interval) * r

    def compute_request_progress(self, snap, gen_elapsed_sec):
        reqs = snap["requests"]
        if not reqs:
            return 0.0
        ema_tps = max(5.0, float(snap["ema_tps"]))
        progresses = []
        for r in reqs:
            mt = r.get("max_tokens")
            toks = int(r.get("tokens", 0))
            is_stream = bool(r.get("is_stream", False))

            if is_stream and toks > 0:
                if isinstance(mt, int) and 0 < mt <= 2048:
                    p = min(1.0, toks / float(mt))
                else:
                    p = 1.0 - math.exp(-toks / self.tau_tokens)
            else:
                est_tokens = max(0.0, gen_elapsed_sec * ema_tps)
                if isinstance(mt, int) and 0 < mt <= 2048:
                    p = min(0.95, est_tokens / float(mt))
                else:
                    p = min(0.95, 1.0 - math.exp(-est_tokens / self.tau_tokens))
            progresses.append(max(0.0, min(1.0, p)))
        return max(progresses)

    def stop(self):
        self.stop_event.set()
        self.join(timeout=2.0)

    def run(self):
        while not self.stop_event.is_set():
            self.poll_once()
            self.stop_event.wait(self.poll_sec)


def extract_matrix_xy(zone):
    mm = getattr(zone, "matrix_map", None)
    if mm is None and hasattr(zone, "data"):
        mm = getattr(zone.data, "matrix_map", None)
    rows = getattr(mm, "map", mm) if mm is not None else None
    if not (isinstance(rows, list) and rows and isinstance(rows[0], list)):
        return None
    height = len(rows)
    width = max(len(r) for r in rows)
    if width <= 1:
        return None
    coords = {}
    n_leds = len(zone.leds)
    for r_idx, row in enumerate(rows):
        for c_idx, led_id in enumerate(row):
            if isinstance(led_id, int) and 0 <= led_id < n_leds:
                fx = c_idx / (width - 1)
                fy = (r_idx / (height - 1)) if height > 1 else 0.5
                coords[led_id] = (fx, fy)
    return coords if coords else None


def match_rule(mappings, dev_name, inst, zone_name):
    dn = dev_name.lower()
    zn = zone_name.lower()
    for rule in mappings:
        if rule["match"].lower() not in dn:
            continue
        if "instance" in rule and rule["instance"] != inst:
            continue
        if rule.get("zone") and rule["zone"].lower() != zn:
            continue
        return rule
    return None


def compute_zone_coords(z, rule):
    zn = len(z.leds)
    coords = [None] * zn
    if not rule or zn == 0:
        return coords
    if rule.get("use_matrix_xy") or rule.get("use_matrix_x"):
        x0, x1 = float(rule.get("x0", 0.68)), float(rule.get("x1", 1.00))
        y0, y1 = float(rule.get("y0", 0.62)), float(rule.get("y1", 0.96))
        mat = extract_matrix_xy(z)
        for i in range(zn):
            if mat and i in mat:
                fx, fy = mat[i]
            else:
                fx, fy = i / max(1, zn - 1), 0.5
            coords[i] = (x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy)
    else:
        for seg in rule.get("segments", []):
            s_start = max(0, int(seg["start"]))
            s_end = min(zn, int(seg["end"]))
            span = max(1, (s_end - s_start) - 1)
            x0, x1 = float(seg["x0"]), float(seg["x1"])
            y0, y1 = float(seg.get("y0", 0.5)), float(seg.get("y1", 0.5))
            for i in range(s_start, s_end):
                f = (i - s_start) / span if (s_end - s_start) > 1 else 0.0
                coords[i] = (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
    return coords


def set_preferred_mode(dev):
    mode_map = {m.name.lower(): m for m in dev.modes}
    for wanted in ("direct", "custom", "static", "static color"):
        if wanted in mode_map:
            try:
                dev.set_mode(mode_map[wanted])
            except Exception:
                pass
            break


def init_devices(cfg):
    client = OpenRGBClient(HOST, PORT, name="RGBWave-Main")
    if len(client.devices) == 0:
        raise RuntimeError("OpenRGB reported 0 devices")

    mappings = cfg.get("mappings", [])
    skip_tags = [t.lower() for t in cfg.get("skip_devices", [])]

    resized = False
    seen = {}
    for dev in client.devices:
        inst = seen.get(dev.name, 0)
        seen[dev.name] = inst + 1
        if any(t in dev.name.lower() for t in skip_tags):
            continue
        for z in dev.zones:
            rule = match_rule(mappings, dev.name, inst, z.name)
            if rule and "resize" in rule and len(z.leds) != int(rule["resize"]):
                try:
                    z.resize(int(rule["resize"]))
                    resized = True
                except Exception as e:
                    print(f"Resize warning {dev.name}/{z.name}: {e}", flush=True)
    if resized:
        time.sleep(0.45)
        client.update()

    fast_entries = []
    seen = {}
    for dev in client.devices:
        inst = seen.get(dev.name, 0)
        seen[dev.name] = inst + 1
        if any(t in dev.name.lower() for t in skip_tags):
            continue
        if len(dev.leds) == 0:
            continue

        set_preferred_mode(dev)
        coords_all = []
        for z in dev.zones:
            rule = match_rule(mappings, dev.name, inst, z.name)
            coords_all.extend(compute_zone_coords(z, rule))
        fast_entries.append({"dev": dev, "coords": coords_all, "last": None})

    return client, fast_entries


def apply_solid(fast_entries, rgb_tuple):
    rc = RGBColor(rgb_tuple[0], rgb_tuple[1], rgb_tuple[2])
    for e in fast_entries:
        n = len(e["coords"])
        frame = [rgb_tuple] * n
        if frame != e["last"]:
            e["dev"].set_colors([rc] * n, fast=True)
            e["last"] = frame


def apply_rest(fast_entries, rest_white):
    rt = (int(round(rest_white[0])), int(round(rest_white[1])), int(round(rest_white[2])))
    apply_solid(fast_entries, rt)


def scale_rgb(base_rgb, factor):
    f = max(0.0, min(1.0, factor))
    return (
        max(0, min(255, int(round(base_rgb[0] * f)))),
        max(0, min(255, int(round(base_rgb[1] * f)))),
        max(0, min(255, int(round(base_rgb[2] * f)))),
    )


def run_loading_breath(fast_entries, cfg, rest_white, monitor):
    """5s warm-amber breathing (100% -> 20% -> 100%) while model weights load."""
    bcfg = cfg.get("basalt", {})
    period = max(0.5, float(bcfg.get("loading_period_sec", 5.0)))
    min_b = max(0.0, min(0.95, float(bcfg.get("loading_min_brightness", 0.20))))
    fps = int(cfg.get("fps", 40))

    start_t = time.monotonic()
    factor = 1.0
    while not SHUTDOWN and not RELOAD_CFG:
        snap = monitor.snapshot()
        if not snap["loading"]:
            break
        now = time.monotonic()
        elapsed = now - start_t
        factor = min_b + (1.0 - min_b) * (0.5 + 0.5 * math.cos(2.0 * math.pi * elapsed / period))
        apply_solid(fast_entries, scale_rgb(rest_white, factor))
        sleep_for = (1.0 / fps) - (time.monotonic() - now)
        if sleep_for > 0:
            time.sleep(sleep_for)

    snap = monitor.snapshot()
    if not SHUTDOWN and snap["active_requests"] == 0 and factor < 0.99:
        steps = max(6, int(0.45 * fps))
        for step in range(1, steps + 1):
            t = 0.5 - 0.5 * math.cos(math.pi * (step / steps))
            apply_solid(fast_entries, scale_rgb(rest_white, factor + (1.0 - factor) * t))
            time.sleep(1.0 / fps)
        apply_rest(fast_entries, rest_white)


def run_request_breath(fast_entries, cfg, rest_white, monitor):
    """2s warm-amber breathing (0% -> peak), scaling perceptually from 10% -> 100%."""
    bcfg = cfg.get("basalt", {})
    period = max(0.4, float(bcfg.get("request_period_sec", 2.0)))
    min_peak = max(0.05, min(0.95, float(bcfg.get("request_min_peak", 0.10))))
    max_peak = max(min_peak, min(1.0, float(bcfg.get("request_max_peak", 1.00))))
    peak_gamma = max(1.0, float(bcfg.get("request_brightness_gamma", 1.65)))
    fps = int(cfg.get("fps", 40))

    start_t = time.monotonic()
    smooth_prog = 0.0

    while not SHUTDOWN and not RELOAD_CFG:
        snap = monitor.snapshot()
        if snap["loading"] or snap["active_requests"] == 0:
            break
        now = time.monotonic()
        elapsed = now - start_t
        target_prog = monitor.compute_request_progress(snap, elapsed)
        smooth_prog += 0.18 * (target_prog - smooth_prog)
        curved_prog = smooth_prog ** peak_gamma
        peak = min_peak + (max_peak - min_peak) * curved_prog

        raw_wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * elapsed / period)
        wave = raw_wave ** 1.35
        apply_solid(fast_entries, scale_rgb(rest_white, peak * wave))

        sleep_for = (1.0 / fps) - (time.monotonic() - now)
        if sleep_for > 0:
            time.sleep(sleep_for)


def run_completion_flash(fast_entries, cfg, rest_white, status, monitor):
    """Instant warm-balanced pastel green/red flash (0.5s hold) -> smooth 1.0s fade to warm amber."""
    bcfg = cfg.get("basalt", {})
    hold_sec = max(0.05, float(bcfg.get("flash_hold_sec", 0.5)))
    fade_sec = max(0.10, float(bcfg.get("flash_fade_sec", 1.0)))
    fps = int(cfg.get("fps", 40))

    if status == "success":
        c = bcfg.get("success_color", [130, 255, 45])
    else:
        c = bcfg.get("error_color", [255, 85, 40])
    flash_rgb = (float(c[0]), float(c[1]), float(c[2]))
    flash_tuple = (int(round(flash_rgb[0])), int(round(flash_rgb[1])), int(round(flash_rgb[2])))

    print(f"Completion flash -> {status.upper()} RGB{flash_tuple}", flush=True)
    apply_solid(fast_entries, flash_tuple)

    hold_end = time.monotonic() + hold_sec
    while not SHUTDOWN and not RELOAD_CFG and time.monotonic() < hold_end:
        time.sleep(0.025)

    fade_start = time.monotonic()
    while not SHUTDOWN and not RELOAD_CFG:
        snap = monitor.snapshot()
        if snap["loading"] or snap["active_requests"] > 0:
            return
        now = time.monotonic()
        p = (now - fade_start) / fade_sec
        if p >= 1.0:
            break
        t = 0.5 - 0.5 * math.cos(p * math.pi)
        blended = lerp3(flash_rgb, rest_white, t)
        apply_solid(
            fast_entries,
            (int(round(blended[0])), int(round(blended[1])), int(round(blended[2]))),
        )
        sleep_for = (1.0 / fps) - (time.monotonic() - now)
        if sleep_for > 0:
            time.sleep(sleep_for)

    apply_rest(fast_entries, rest_white)


def run_wave(fast_entries, cfg, rest_white, last_hue, monitor, seen_event_id, forced_hue=None, status_note=""):
    duration = float(cfg.get("wave_duration_sec", 5.0))
    width = float(cfg.get("wave_width", 0.50))
    fps = int(cfg.get("fps", 40))

    tilt_min = float(cfg.get("tilt_deg_min", 10.0))
    tilt_max = float(cfg.get("tilt_deg_max", 18.0))
    tilt_rad = math.radians(random.uniform(tilt_min, tilt_max))
    cos_a, sin_a = math.cos(tilt_rad), math.sin(tilt_rad)

    corners = (0.0, cos_a, sin_a, cos_a + sin_a)
    norm_min = min(corners)
    norm_span = max(1e-6, max(corners) - norm_min)

    lut, chosen_hue = build_palette_lut(
        cfg, rest_white, last_hue, forced_hue=forced_hue, status_note=status_note
    )
    lut_max = len(lut) - 1
    rt = (int(round(rest_white[0])), int(round(rest_white[1])), int(round(rest_white[2])))

    proj_cache = []
    for e in fast_entries:
        proj_cache.append([
            None if xy is None else ((xy[0] * cos_a + xy[1] * sin_a) - norm_min) / norm_span
            for xy in e["coords"]
        ])

    start_t = time.monotonic()
    interrupted = False
    while not SHUTDOWN and not RELOAD_CFG:
        snap = monitor.snapshot()
        if (
            snap["loading"]
            or snap["active_requests"] > 0
            or snap["last_event"]["id"] > seen_event_id
        ):
            interrupted = True
            break

        now = time.monotonic()
        p = (now - start_t) / duration
        if p >= 1.0:
            break

        wave_head = p * (1.0 + width)
        wave_tail = wave_head - width

        for e, proj in zip(fast_entries, proj_cache):
            frame_t = []
            for s in proj:
                if s is None or s < wave_tail or s > wave_head:
                    frame_t.append(rt)
                else:
                    u = (wave_head - s) / width
                    idx = max(0, min(lut_max, int(u * lut_max)))
                    frame_t.append(lut[idx])
            if frame_t != e["last"]:
                e["dev"].set_colors([RGBColor(t[0], t[1], t[2]) for t in frame_t], fast=True)
                e["last"] = frame_t

        sleep_for = (1.0 / fps) - (time.monotonic() - now)
        if sleep_for > 0:
            time.sleep(sleep_for)

    if not interrupted:
        apply_rest(fast_entries, rest_white)
    return chosen_hue, interrupted


def connect_loop():
    while not SHUTDOWN:
        try:
            cfg = load_layout()
            client, fast_entries = init_devices(cfg)
            rest_white = load_rest_white()
            apply_rest(fast_entries, rest_white)
            print(
                f"RGBWave ready: {len(fast_entries)} devices (40 FPS) | "
                f"rest=RGB({int(rest_white[0])},{int(rest_white[1])},{int(rest_white[2])})",
                flush=True,
            )
            return client, cfg, fast_entries
        except Exception as e:
            print(f"Waiting on OpenRGB SDK: {e}", flush=True)
            time.sleep(3.0)
    return None, None, None


def cleanup(client, monitor=None):
    if monitor:
        monitor.stop()
    if client:
        try:
            client.disconnect()
        except Exception:
            pass


def main():
    global TRIGGER_NOW, RELOAD_CFG
    last_hue = None
    client, cfg, fast_entries = connect_loop()
    if SHUTDOWN:
        return

    monitor = SystemMonitor(cfg)
    monitor.poll_once(force_vram=True)
    seen_event_id = monitor.snapshot()["last_event"]["id"]
    monitor.start()

    if cfg.get("startup_wave", True):
        snap = monitor.snapshot()
        if not snap["loading"] and snap["active_requests"] == 0:
            time.sleep(1.0)
            last_hue, _ = run_wave(
                fast_entries, cfg, load_rest_white(), last_hue, monitor, seen_event_id, status_note="startup"
            )

    last_wave_end = time.monotonic()

    try:
        while not SHUTDOWN:
            try:
                if RELOAD_CFG:
                    RELOAD_CFG = False
                    cleanup(client, monitor)
                    client, cfg, fast_entries = connect_loop()
                    if SHUTDOWN:
                        break
                    monitor = SystemMonitor(cfg)
                    monitor.poll_once(force_vram=True)
                    seen_event_id = monitor.snapshot()["last_event"]["id"]
                    monitor.start()
                    last_wave_end = time.monotonic()
                    print("Reloaded layout.json and rgb-color", flush=True)

                snap = monitor.snapshot()

                if snap["loading"]:
                    run_loading_breath(fast_entries, cfg, load_rest_white(), monitor)
                    last_wave_end = time.monotonic()
                    continue

                if snap["active_requests"] > 0:
                    run_request_breath(fast_entries, cfg, load_rest_white(), monitor)
                    continue

                ev = snap["last_event"]
                if ev["id"] > seen_event_id:
                    seen_event_id = ev["id"]
                    if ev["status"] in ("success", "error"):
                        run_completion_flash(fast_entries, cfg, load_rest_white(), ev["status"], monitor)
                        last_wave_end = time.monotonic()
                        continue

                interval = monitor.vram_interval()
                now = time.monotonic()
                if TRIGGER_NOW or (now - last_wave_end) >= interval:
                    TRIGGER_NOW = False
                    forced_hue = consume_forced_hue()
                    note = (
                        f"VRAM={int(round(snap['vram_ratio'] * 100))}% "
                        f"({snap['vram_used_mib']}/{snap['vram_total_mib']} MiB) cadence={interval:.1f}s"
                    )
                    last_hue, interrupted = run_wave(
                        fast_entries,
                        cfg,
                        load_rest_white(),
                        last_hue,
                        monitor,
                        seen_event_id,
                        forced_hue=forced_hue,
                        status_note=note,
                    )
                    if not interrupted:
                        last_wave_end = time.monotonic()
                else:
                    time.sleep(0.05)
            except Exception as e:
                print(f"Runtime error, reconnecting: {e}", flush=True)
                cleanup(client, monitor)
                time.sleep(2.0)
                client, cfg, fast_entries = connect_loop()
                if SHUTDOWN:
                    break
                monitor = SystemMonitor(cfg)
                monitor.poll_once(force_vram=True)
                seen_event_id = monitor.snapshot()["last_event"]["id"]
                monitor.start()
                last_wave_end = time.monotonic()
    finally:
        cleanup(client, monitor)


if __name__ == "__main__":
    main()
