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

from . import devices
from .proxy import Proxy, WindowSpec

APP_ID = "waydroid-kde"
WAYDROID = os.environ.get("WAYDROID_BIN", "waydroid")
WAYDROID_CONFIG = "/var/lib/waydroid/waydroid.cfg"
# These take precedence over the size of the window
SIZE_PROPS = ["persist.waydroid.width", "persist.waydroid.height"]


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
    def __init__(self, device, available):
        self.device = device
        zoom = devices.zoom_for(device, available)
        width, height, scale = devices.window_size(device.width, device.height, zoom)
        logging.info("%s: %dx%d at %d dpi, in a %dx%d window", device.name,
                     device.width, device.height, device.dpi, width, height)
        self.spec = WindowSpec(width, height, scale, f"{device.name} — Waydroid", APP_ID)
        self.quit = threading.Event()
        self.wrong_size = threading.Event()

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

    def on_wrong_size(self, width, height):
        if not self.wrong_size.is_set():
            logging.warning("Waydroid made its window %dx%d instead of %dx%d",
                            width, height, self.spec.width, self.spec.height)
            self.wrong_size.set()

    def start_session(self, socket_name):
        env = dict(os.environ, WAYDROID_WAYLAND_DISPLAY=socket_name, WAYDROID_LCD_DENSITY=str(self.device.dpi))
        try:
            return subprocess.Popen([WAYDROID, "show-full-ui"], env=env, stdin=subprocess.DEVNULL)
        except OSError as e:
            raise RunnerError(f"Could not start Waydroid: {e}") from e

    def wait(self, session, timeout=None):
        """Wait for the session to end, or for a request to quit. True if it goes on after `timeout`."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while deadline is None or time.monotonic() < deadline:
            if self.quit.wait(0.3) or session.poll() is not None:
                return False
            if deadline is None and self.wrong_size.is_set():
                return True
        return True

    def reset_size_props(self, session):
        """Clear a resolution set with "waydroid prop set". Returns whether to restart the session."""
        for _ in range(90):
            if waydroid("prop", "get", "sys.boot_completed") == "1":
                break
            if not self.wait(session, 2):
                return False
        else:
            logging.error("Android did not finish booting, cannot reset its resolution")
            return False
        found = False
        for prop in SIZE_PROPS:
            value = waydroid("prop", "get", prop)
            if value:
                logging.warning("Clearing %s=%s, it conflicts with the resolution of the device", prop, value)
                waydroid("prop", "set", prop, "")
                found = True
        return found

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
        self.lock()
        if session_active():
            if not replace:
                raise RunnerError("A Waydroid session is already running. Stop it, or use --replace.")
            stop_session()

        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, lambda *_: self.quit.set())

        socket_name = "waydroid-kde-0"
        proxy = Proxy(runtime_path(socket_name), upstream, self.spec, self.quit.set, self.on_wrong_size)
        proxy.start()
        try:
            session = self.start_session(socket_name)
            if self.wait(session) and self.reset_size_props(session):
                logging.info("Restarting Waydroid with the right resolution")
                self.end_session(session)
                if not self.quit.is_set():
                    session = self.start_session(socket_name)
            while session.poll() is None and not self.quit.wait(0.3):
                pass
            requested = self.quit.is_set()
            if session.poll() is None:
                self.end_session(session)
        finally:
            proxy.stop()
            self.state.truncate(0)
        if not requested and not proxy.had_connection:
            raise RunnerError("Waydroid stopped before showing a window. Is the waydroid-container service running?")
