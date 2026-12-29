# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs a virtual device: the Wayland proxy, plus a Waydroid session inside of it"""
import fcntl
import json
import logging
import os
import signal
import subprocess
import threading
import time
from dataclasses import replace

from . import devices
from .proxy import Proxy, WindowSpec

APP_ID = "waydroid-kde"
WAYDROID = os.environ.get("WAYDROID_BIN", "waydroid")
WAYDROID_CONFIG = "/var/lib/waydroid/waydroid.cfg"
# These take precedence over the size of the window
SIZE_PROPS = ["persist.waydroid.width", "persist.waydroid.height"]
MULTI_WINDOW_PROP = "persist.waydroid.multi_windows"
RESIZE_TIMEOUT = 3  # seconds


class RunnerError(RuntimeError):
    pass


def is_initialized():
    return os.path.isfile(WAYDROID_CONFIG)


def runtime_path(name):
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base:
        raise RunnerError("XDG_RUNTIME_DIR is not set. Run this from your desktop session, without sudo.")
    return os.path.join(base, name)


def state_path():
    return runtime_path("waydroid-kde.state")


def log_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "waydroid-kde", "waydroid-kde.log")


def upstream_socket():
    display = os.environ.get("WAYLAND_DISPLAY")
    if not display:
        raise RunnerError("No Wayland display found. Waydroid needs a Plasma (Wayland) session.")
    path = display if os.path.isabs(display) else runtime_path(display)
    if not os.path.exists(path):
        raise RunnerError(f"The Wayland socket {path} does not exist")
    return path


def running_device():
    """The state of the running device as a dict with "pid" and "device", or None"""
    try:
        with open(state_path()) as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    return json.load(f)
                except ValueError:
                    return {"pid": None, "device": None}  # Just starting
    except FileNotFoundError:
        pass
    return None


def session_active():
    """Whether there is any Waydroid session, including ones not started by us"""
    import dbus
    try:
        return bool(dbus.SessionBus().name_has_owner("id.waydro.Session"))
    except dbus.DBusException:
        return False


def waydroid(*args, timeout=30):
    try:
        result = subprocess.run([WAYDROID, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, timeout=timeout)
        return result.stdout.strip()
    except subprocess.TimeoutExpired:
        return ""


def stop_session(timeout=30):
    waydroid("session", "stop", timeout=timeout)
    deadline = time.monotonic() + timeout
    while session_active():
        if time.monotonic() > deadline:
            raise RunnerError("The running Waydroid session did not stop")
        time.sleep(0.2)


class Runner:
    def __init__(self, device, available, panel=None):
        """`available` is the space for windows, and `panel` what to show next to the screen if the device wants it"""
        self.available = available
        self.panel = panel
        self.rotated = False
        self.resize_deadline = None
        self.use_device(device)
        self.quit = threading.Event()
        self.reload = threading.Event()

    def orient(self, device):
        """Returns the device the way it is turned at the moment, and the zoom for that"""
        if self.rotated:
            device = replace(device, width=device.height, height=device.width)
        width, height = self.available
        if self.panel and device.side_buttons:
            width -= self.panel.width
        return device, devices.zoom_for(device, (width, height))

    def use_device(self, device):
        self.device = device
        shown, zoom = self.orient(device)
        width, height, scale = devices.window_size(shown.width, shown.height, zoom)
        logging.info("%s: %dx%d at %d dpi, in a %dx%d window, multi-window mode %s", device.name,
                     shown.width, shown.height, device.dpi, width, height, "on" if device.multi_window else "off")
        self.spec = WindowSpec(width, height, scale, f"{device.name} — Waydroid", APP_ID,
                               decorate_apps=not device.multi_window,
                               panel=self.panel if device.side_buttons else None)

    def rotate(self):
        """
        Called from the thread of the proxy. Returns the new window, or None if
        it needs a smaller scale to fit the screen, which takes a restart.
        """
        self.rotated = not self.rotated
        _shown, zoom = self.orient(self.device)
        if zoom < 0.95 * 120 / self.spec.scale:
            self.reload.set()
            return None
        self.spec = replace(self.spec, width=self.spec.height, height=self.spec.width)
        self.resize_deadline = time.monotonic() + RESIZE_TIMEOUT
        return self.spec

    def lock(self):
        # Opened without truncating: the file may belong to a running instance
        self.state = open(state_path(), "a+")
        for attempt in range(5):
            try:
                fcntl.flock(self.state, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # Could also be the device manager, checking on us for an instant
                if attempt == 4:
                    raise RunnerError("Another device is already running")
                time.sleep(0.05)
        self.state.truncate(0)
        json.dump({"pid": os.getpid(), "device": self.device.id}, self.state)
        self.state.flush()

    def on_size(self, width, height):
        if (width, height) == (self.spec.width, self.spec.height):
            self.resize_deadline = None
        else:
            logging.warning("Waydroid made its window %dx%d instead of %dx%d",
                            width, height, self.spec.width, self.spec.height)

    def start_session(self, socket_name):
        env = dict(os.environ, WAYDROID_WAYLAND_DISPLAY=socket_name, WAYDROID_LCD_DENSITY=str(self.device.dpi))
        try:
            return subprocess.Popen([WAYDROID, "show-full-ui"], env=env, stdin=subprocess.DEVNULL)
        except OSError as e:
            raise RunnerError(f"Could not start Waydroid: {e}") from e

    def interrupted(self, session):
        return self.quit.is_set() or self.reload.is_set() or session.poll() is not None

    def prop(self, session, *args, timeout=60):
        """Run "waydroid prop", which blocks while Android boots. Returns None if interrupted."""
        process = subprocess.Popen([WAYDROID, "prop", *args], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        deadline = time.monotonic() + timeout
        while True:
            try:
                return process.communicate(timeout=0.2)[0].strip()
            except subprocess.TimeoutExpired:
                if self.interrupted(session) or time.monotonic() > deadline:
                    process.kill()
                    process.communicate()
                    return None

    def apply_props(self, session):
        """
        Make the persistent settings of Android match the device. Only possible
        while it runs, but they take effect on the next start.
        Returns whether there was anything to change.
        """
        deadline = time.monotonic() + 300
        while self.prop(session, "get", "sys.boot_completed") != "1":
            if self.interrupted(session):
                return False
            if time.monotonic() > deadline:
                logging.error("Android did not finish booting, cannot check its settings")
                return False
            self.quit.wait(1)

        changed = False
        for prop in SIZE_PROPS:
            value = self.prop(session, "get", prop)
            if value:
                logging.warning("Clearing %s=%s, it conflicts with the resolution of the device", prop, value)
                self.prop(session, "set", prop, "")
                changed = True
        value = self.prop(session, "get", MULTI_WINDOW_PROP)
        wanted = "true" if self.device.multi_window else "false"
        if value is not None and value != wanted and (value or self.device.multi_window):
            logging.info("Turning multi-window mode %s", "on" if self.device.multi_window else "off")
            self.prop(session, "set", MULTI_WINDOW_PROP, wanted)
            changed = True
        return changed and not self.interrupted(session)

    def supervise(self, session, may_restart):
        """Watch over a session until it ends or has to. Returns whether to start another one."""
        if self.apply_props(session):
            if may_restart:
                logging.info("Restarting Android to apply its settings")
                return True
            logging.error("Android does not keep its settings")
        while not self.interrupted(session):
            if self.resize_deadline and time.monotonic() > self.resize_deadline:
                logging.info("This version of Android cannot change its size while it runs")
                self.reload.set()
            self.quit.wait(0.3)
        self.resize_deadline = None
        if self.quit.is_set() or not self.reload.is_set():
            return False

        self.reload.clear()
        device = devices.find(devices.load(), self.device.id)
        if device:
            self.use_device(device)
            if session.poll() is None:
                # Now, as doing it after the restart would take another one
                self.apply_props(session)
        logging.info("Restarting Android")
        return True

    def end_session(self, session):
        try:
            stop_session()
            session.wait(15)
        except (RunnerError, subprocess.TimeoutExpired) as e:
            logging.error("%s", e)
            session.terminate()
            try:
                session.wait(5)
            except subprocess.TimeoutExpired:
                session.kill()
                session.wait()

    def run(self, replace=False):
        if not is_initialized():
            raise RunnerError("Waydroid is not set up yet, run: waydroid init --client")
        upstream = upstream_socket()
        # Through a thread, as the handler may interrupt a wait() that holds the lock of the event
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, lambda *_: threading.Thread(target=self.quit.set).start())
        signal.signal(signal.SIGUSR1, lambda *_: threading.Thread(target=self.reload.set).start())
        self.lock()
        if session_active():
            if not replace:
                raise RunnerError("A Waydroid session is already running. Stop it, or use --replace.")
            stop_session()

        socket_name = "waydroid-kde-0"
        proxy = Proxy(runtime_path(socket_name), upstream, self.spec, self.quit.set, self.on_size, self.rotate)
        proxy.start()
        try:
            may_restart = True
            again = True
            while again and not self.quit.is_set():
                proxy.spec = self.spec
                session = self.start_session(socket_name)
                device = self.device
                again = self.supervise(session, may_restart)
                # Do not restart over and over for settings that do not stick
                may_restart = self.device is not device
                if session.poll() is None:
                    self.end_session(session)
        finally:
            proxy.stop()
            self.state.truncate(0)
        if not self.quit.is_set() and not proxy.had_connection:
            raise RunnerError("Waydroid stopped before showing a window. Is the waydroid-container service running?")
