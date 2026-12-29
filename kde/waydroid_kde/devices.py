# SPDX-License-Identifier: GPL-3.0-or-later
"""Virtual device definitions, their storage, and window size calculation."""
import json
import math
import os
import uuid
from dataclasses import asdict, dataclass, field

MIN_SIZE, MAX_SIZE = 240, 7680
MIN_DPI, MAX_DPI = 72, 800
# Zoom is a percentage, 0 means "shrink to fit the screen"
FIT = 0
ZOOM_LEVELS = [FIT, 25, 33, 50, 67, 75, 100, 125, 150, 200]
KINDS = {"phone": "Phone", "tablet": "Tablet", "foldable": "Foldable", "desktop": "Desktop", "tv": "TV"}

# Name, kind, width, height, dpi
PROFILES = [
    ("Small Phone", "phone", 720, 1280, 320),
    ("Medium Phone", "phone", 1080, 2400, 420),
    ("Pixel 9", "phone", 1080, 2424, 420),
    ("Pixel 9 Pro XL", "phone", 1344, 2992, 480),
    ("Pixel 8", "phone", 1080, 2400, 420),
    ("Pixel 5", "phone", 1080, 2340, 440),
    ("Galaxy S24", "phone", 1080, 2340, 420),
    ("Galaxy S24 Ultra", "phone", 1440, 3120, 560),
    ("Pixel Fold (unfolded)", "foldable", 2208, 1840, 420),
    ("Nexus 7", "tablet", 1200, 1920, 320),
    ("Medium Tablet", "tablet", 2560, 1600, 320),
    ("Pixel Tablet", "tablet", 2560, 1600, 320),
    ("Desktop 720p", "desktop", 1280, 720, 160),
    ("Desktop 1080p", "desktop", 1920, 1080, 160),
    ("Desktop 1440p", "desktop", 2560, 1440, 160),
    ("Television 1080p", "tv", 1920, 1080, 320),
]
INITIAL_DEVICES = ["Medium Phone", "Pixel 9", "Pixel Tablet", "Desktop 1080p"]


@dataclass
class Device:
    name: str
    kind: str = "phone"
    width: int = 1080
    height: int = 2400
    dpi: int = 420
    zoom: int = FIT
    multi_window: bool = False
    side_buttons: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def validate(self):
        self.name = " ".join(str(self.name).split())[:80]
        if not self.name:
            raise ValueError("The device needs a name")
        for key, low, high in (("width", MIN_SIZE, MAX_SIZE), ("height", MIN_SIZE, MAX_SIZE), ("dpi", MIN_DPI, MAX_DPI)):
            value = int(getattr(self, key))
            if not low <= value <= high:
                raise ValueError(f"{key} must be between {low} and {high}")
            setattr(self, key, value)
        self.zoom = int(self.zoom)
        if self.zoom != FIT and not 10 <= self.zoom <= 400:
            raise ValueError("zoom must be between 10 and 400 percent")
        self.multi_window = bool(self.multi_window)
        self.side_buttons = bool(self.side_buttons)
        if self.kind not in KINDS:
            self.kind = "phone"
        return self

    @classmethod
    def from_dict(cls, data):
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data}).validate()


def from_profile(profile_name):
    name, kind, width, height, dpi = next(p for p in PROFILES if p[0] == profile_name)
    return Device(name=name, kind=kind, width=width, height=height, dpi=dpi)


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "waydroid-kde", "devices.json")


def load():
    try:
        with open(config_path()) as f:
            return [Device.from_dict(d) for d in json.load(f)["devices"]]
    except FileNotFoundError:
        devices = [from_profile(name) for name in INITIAL_DEVICES]
        save(devices)
        return devices
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"Could not read {config_path()}: {e}") from e


def save(devices):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"devices": [asdict(d) for d in devices]}, f, indent=2)
    os.replace(tmp, path)


def find(devices, key):
    """Look a device up by id, or by name ignoring case"""
    for device in devices:
        if key == device.id or key.lower() == device.name.lower():
            return device
    return None


def zoom_for(device, available):
    """Zoom factor to use, given the (width, height) that a window may occupy"""
    if device.zoom != FIT:
        return device.zoom / 100
    return min(1.0, available[0] / device.width, available[1] / device.height)


def window_size(width, height, zoom):
    """
    Pick the window size and the Wayland scale (in 1/120th) closest to `zoom`
    which make Android come out at exactly width x height.

    Waydroid's hwcomposer computes its resolution as floor(window * scale / 120).
    """
    def fit(size, scale):
        window = math.ceil(size * 120 / scale)
        return window if math.floor(window * (scale / 120.0)) == size else None

    wanted = max(1, round(120 / zoom))
    for distance in range(wanted + 120):
        # Prefer the larger scale, i.e. the smaller window, so that "fit" fits
        for scale in (wanted + distance, wanted - distance):
            if scale < 1:
                continue
            w, h = fit(width, scale), fit(height, scale)
            if w and h:
                return w, h, scale
    return width, height, 120
