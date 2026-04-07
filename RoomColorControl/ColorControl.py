import time
import json
import threading
import numpy as np
from mss import mss
from PIL import Image
import tinytuya
import colorsys

with open("bulb_config.json", "r") as f:
    config = json.load(f)

bulb = tinytuya.BulbDevice(config['device_id'], config['ip'], config['local_key'])
bulb.set_version(3.5)

# ── SETTINGS ─────────────────────────────────────────────
UPDATE_HZ = 12
SMOOTHING = 0.25
MIN_BRIGHTNESS = 220
SATURATION_BOOST = 1.3
EDGE_THICKNESS = 80
SAT_THRESHOLD = 0.18
# ────────────────────────────────────────────────────────

def set_color_hsv(h, s, v):
    h = int(max(0, min(360, h)))
    s = int(max(0, min(1000, s)))
    v = int(max(0, min(1000, v)))
    hex_color = f"{h:04x}{s:04x}{v:04x}"
    
    try:
        bulb.set_value(21, 'colour')
        time.sleep(0.01)
        bulb.set_value(24, hex_color)
    except Exception:
        pass

# ── FAST RGB → HSV (VECTOR) ──────────────────────────────
def rgb_to_hsv_vectorized(arr):
    r, g, b = arr[...,0], arr[...,1], arr[...,2]
    maxc = np.max(arr, axis=-1)
    minc = np.min(arr, axis=-1)
    v = maxc

    s = np.zeros_like(maxc)
    mask = maxc != 0
    s[mask] = (maxc - minc)[mask] / maxc[mask]

    h = np.zeros_like(maxc)
    diff = maxc - minc

    mask_r = (maxc == r) & (diff != 0)
    mask_g = (maxc == g) & (diff != 0)
    mask_b = (maxc == b) & (diff != 0)

    h[mask_r] = (g - b)[mask_r] / diff[mask_r]
    h[mask_g] = 2.0 + (b - r)[mask_g] / diff[mask_g]
    h[mask_b] = 4.0 + (r - g)[mask_b] / diff[mask_b]

    h = (h / 6.0) % 1.0
    return h, s, v

# ── EDGE SAMPLING ────────────────────────────────────────
def get_edges(img):
    h, w = img.shape[:2]
    t = EDGE_THICKNESS

    top = img[:t, :]
    bottom = img[-t:, :]
    left = img[:, :t]
    right = img[:, -t:]

    return np.vstack([
        top.reshape(-1,3),
        bottom.reshape(-1,3),
        left.reshape(-1,3),
        right.reshape(-1,3)
    ])

# ── PREMIUM COLOR LOGIC ──────────────────────────────────
def get_screen_color():
    with mss() as sct:
        monitor = sct.monitors[1]
        frame = sct.grab(monitor)
        img = Image.frombytes("RGB", frame.size, frame.bgra, "raw", "BGRX")

        img = img.resize((200, 120), Image.Resampling.BILINEAR)
        arr = np.array(img, dtype=np.float32) / 255.0

        edges = get_edges(arr)

        # Convert HSV fast
        h, s, v = rgb_to_hsv_vectorized(edges)

        # FILTER LOW SATURATION
        mask = s > SAT_THRESHOLD
        if np.sum(mask) < 50:
            return 0, 0, MIN_BRIGHTNESS

        h = h[mask]
        s = s[mask]
        v = v[mask]

        # WEIGHT (brightness + saturation)
        weights = (v * 0.7 + s * 0.3)

        # ── DOMINANT COLOR (BINNING) ──
        h_bins = (h * 36).astype(int)  # 10° bins
        hist = np.bincount(h_bins, weights=weights, minlength=36)

        dominant_bin = np.argmax(hist)

        # Select pixels in dominant hue bin
        bin_mask = h_bins == dominant_bin
        if np.sum(bin_mask) < 10:
            return 0, 0, MIN_BRIGHTNESS

        h_sel = h[bin_mask]
        s_sel = s[bin_mask]
        v_sel = v[bin_mask]
        w_sel = weights[bin_mask]

        # ── STABLE HUE AVERAGE ──
        sin_sum = np.sum(np.sin(h_sel * 2*np.pi) * w_sel)
        cos_sum = np.sum(np.cos(h_sel * 2*np.pi) * w_sel)
        avg_h = (np.arctan2(sin_sum, cos_sum) / (2*np.pi)) % 1.0

        avg_s = np.sum(s_sel * w_sel) / np.sum(w_sel)
        avg_v = np.sum(v_sel * w_sel) / np.sum(w_sel)

        # BOOST
        avg_s = min(1.0, avg_s * SATURATION_BOOST)
        avg_v = max(MIN_BRIGHTNESS/1000, avg_v)

        return avg_h*360, avg_s*1000, avg_v*1000

# ── THREAD STATE ─────────────────────────────────────────
_lock = threading.Lock()
_target = [0, 0, MIN_BRIGHTNESS]
_current = [0, 0, MIN_BRIGHTNESS]

def capture_loop():
    while True:
        try:
            h, s, v = get_screen_color()
            with _lock:
                _target[:] = [h, s, v]
        except:
            pass
        time.sleep(1.0 / UPDATE_HZ)

def bulb_loop():
    while True:
        with _lock:
            th, ts, tv = _target
            ch, cs, cv = _current

        # SMOOTH (better hue wrap)
        dh = ((th - ch + 180) % 360) - 180

        ch = (ch + SMOOTHING * dh) % 360
        cs += SMOOTHING * (ts - cs)
        cv += SMOOTHING * (tv - cv)

        with _lock:
            _current[:] = [ch, cs, cv]

        set_color_hsv(ch, cs, cv)
        time.sleep(1.0 / UPDATE_HZ)

# ── STARTUP ──────────────────────────────────────────────
print("🎨 PREMIUM Ambient Sync Running...")

bulb.turn_on()
time.sleep(0.5)

threading.Thread(target=capture_loop, daemon=True).start()
threading.Thread(target=bulb_loop, daemon=True).start()

try:
    while True:
        time.sleep(3)
        with _lock:
            h, s, v = _target
        print(f"H:{h:.0f} S:{s:.0f} V:{v:.0f}")
except KeyboardInterrupt:
    set_color_hsv(0, 0, 1000)
    print("Stopped.")