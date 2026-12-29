# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import logging
import os
import signal
import sys

from . import devices, runner

VERSION = "1.2.0"


def desktop():
    """Space for the contents of a window, which is the screen without taskbar and title bar, and the theme's colors"""
    from PyQt6.QtGui import QGuiApplication, QPalette

    from .panel import Panel
    app = QGuiApplication(sys.argv[:1])
    size = app.primaryScreen().availableGeometry().size()
    colors = [app.palette().color(role).rgb() for role in (
        QPalette.ColorRole.Window, QPalette.ColorRole.WindowText, QPalette.ColorRole.Highlight)]
    # Wayland does not tell clients about the taskbar, so leave room for a regular one
    return (size.width() - 40, size.height() - 110), Panel(*colors)


def run(args):
    path = runner.log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s",
                        handlers=[logging.FileHandler(path, mode="w"), logging.StreamHandler()])
    device = devices.find(devices.load(), args.device)
    if not device:
        raise runner.RunnerError(f'There is no device "{args.device}"')
    runner.upstream_socket()  # Qt would abort without a display
    runner.Runner(device, *desktop()).run(replace=args.replace)


def stop():
    state = runner.running_device()
    if state and state["pid"]:
        os.kill(state["pid"], signal.SIGTERM)
    else:
        print("No device is running")


def main():
    parser = argparse.ArgumentParser(prog="waydroid-kde", description="Virtual device manager for Waydroid on KDE Plasma")
    parser.add_argument("-V", "--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("list", help="list the virtual devices")
    run_parser = sub.add_parser("run", help="run a virtual device in a window")
    run_parser.add_argument("device", help="name or id of the device")
    run_parser.add_argument("--replace", action="store_true", help="stop a Waydroid session that is already running")
    sub.add_parser("stop", help="stop the running virtual device")
    args = parser.parse_args()

    try:
        if args.action == "list":
            for d in devices.load():
                print(f"{d.id}  {d.name}  {d.width}x{d.height}  {d.dpi} dpi")
        elif args.action == "run":
            run(args)
        elif args.action == "stop":
            stop()
        else:
            from . import ui
            return ui.main()
    except RuntimeError as e:
        if args.action == "run":
            logging.error("%s", e)
        else:
            print(e, file=sys.stderr)
        return 1
    return 0
