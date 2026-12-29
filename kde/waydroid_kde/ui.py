# SPDX-License-Identifier: GPL-3.0-or-later
"""The device manager window"""
import copy
import os
import signal
import sys
import uuid

from PyQt6.QtCore import QProcess, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import QAction, QDesktopServices, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                             QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QSpinBox, QToolBar,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QSizePolicy)

from . import devices, runner

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "waydroid-kde.py")
KIND_ICONS = {"phone": "smartphone", "tablet": "tablet", "foldable": "tablet", "desktop": "computer", "tv": "video-television"}
WINDOW_MODE_HELP = ("Android opens apps in windows that you can move and resize, instead of full screen. "
                    "Apps that you start from the application menu get their own window on the desktop.")


def icon(name):
    return QIcon.fromTheme(name)


def zoom_text(zoom):
    return "Fit to screen" if zoom == devices.FIT else f"{zoom}%"


class DeviceDialog(QDialog):
    def __init__(self, parent, device=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Device" if device else "New Device")
        self.device = copy.copy(device) if device else devices.from_profile("Medium Phone")

        self.profile = QComboBox()
        self.profile.addItem("Custom")
        for name, kind, width, height, dpi in devices.PROFILES:
            self.profile.addItem(icon(KIND_ICONS[kind]), f"{name}  ({width} × {height}, {dpi} dpi)", name)
        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.kind = QComboBox()
        for kind, text in devices.KINDS.items():
            self.kind.addItem(icon(KIND_ICONS[kind]), text, kind)
        self.size_x = self.spin(devices.MIN_SIZE, devices.MAX_SIZE, " px")
        self.size_y = self.spin(devices.MIN_SIZE, devices.MAX_SIZE, " px")
        self.dpi = self.spin(devices.MIN_DPI, devices.MAX_DPI, " dpi")
        self.zoom = QComboBox()
        for zoom in sorted({*devices.ZOOM_LEVELS, self.device.zoom}):
            self.zoom.addItem(zoom_text(zoom), zoom)
        self.zoom.setToolTip("Size of the window. Android always renders at the full resolution.")
        self.multi_window = QCheckBox("Open apps in windows")
        self.multi_window.setToolTip(WINDOW_MODE_HELP)
        self.side_buttons = QCheckBox("Show next to the screen")
        self.side_buttons.setToolTip("Power, volume, rotate, screenshot, back, home and notifications")
        rotate = QPushButton(icon("object-rotate-right"), "Rotate")
        rotate.setToolTip("Swap width and height")
        rotate.clicked.connect(self.rotate)
        self.summary = QLabel()

        size = QHBoxLayout()
        size.addWidget(self.size_x)
        size.addWidget(QLabel("×"))
        size.addWidget(self.size_y)
        size.addWidget(rotate)
        form = QFormLayout()
        form.addRow("Hardware profile:", self.profile)
        form.addRow("Name:", self.name)
        form.addRow("Type:", self.kind)
        form.addRow("Resolution:", size)
        form.addRow("Density:", self.dpi)
        form.addRow("Window zoom:", self.zoom)
        form.addRow("Window mode:", self.multi_window)
        form.addRow("Buttons:", self.side_buttons)
        form.addRow("", self.summary)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.show_device(self.device)
        self.profile.setCurrentIndex(0 if device else self.profile.findData("Medium Phone"))
        self.profile.activated.connect(self.apply_profile)
        for spin in (self.size_x, self.size_y, self.dpi):
            spin.valueChanged.connect(self.on_edited)
        self.name.textChanged.connect(self.update_summary)
        self.update_summary()

    @staticmethod
    def spin(low, high, suffix):
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setSuffix(suffix)
        return spin

    def show_device(self, device):
        self.name.setText(device.name)
        self.kind.setCurrentIndex(self.kind.findData(device.kind))
        self.size_x.setValue(device.width)
        self.size_y.setValue(device.height)
        self.dpi.setValue(device.dpi)
        self.zoom.setCurrentIndex(self.zoom.findData(device.zoom))
        self.multi_window.setChecked(device.multi_window)
        self.side_buttons.setChecked(device.side_buttons)

    def apply_profile(self):
        name = self.profile.currentData()
        if not name:
            return
        device = devices.from_profile(name)
        device.zoom = self.zoom.currentData()
        device.multi_window = self.multi_window.isChecked()
        device.side_buttons = self.side_buttons.isChecked()
        index = self.profile.currentIndex()
        self.show_device(device)
        self.profile.setCurrentIndex(index)

    def rotate(self):
        width, height = self.size_x.value(), self.size_y.value()
        self.size_x.setValue(height)
        self.size_y.setValue(width)

    def on_edited(self):
        self.profile.setCurrentIndex(0)
        self.update_summary()

    def update_summary(self):
        width, height, dpi = self.size_x.value(), self.size_y.value(), self.dpi.value()
        self.summary.setText(f"{width * 160 // dpi} × {height * 160 // dpi} dp, "
                             f"{'portrait' if height > width else 'landscape'}")
        self.save_button.setEnabled(bool(self.name.text().strip()))

    def accept(self):
        self.device.name = self.name.text()
        self.device.kind = self.kind.currentData()
        self.device.width = self.size_x.value()
        self.device.height = self.size_y.value()
        self.device.dpi = self.dpi.value()
        self.device.zoom = self.zoom.currentData()
        self.device.multi_window = self.multi_window.isChecked()
        self.device.side_buttons = self.side_buttons.isChecked()
        try:
            self.device.validate()
        except ValueError as e:
            QMessageBox.warning(self, self.windowTitle(), str(e))
            return
        super().accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Waydroid Device Manager")
        self.setWindowIcon(icon("waydroid"))
        self.resize(900, 440)
        self.devices = devices.load()
        self.processes = set()
        self.state = None

        toolbar = QToolBar()
        toolbar.setMovable(False)
        toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)

        def action(text, icon_name, slot, shortcut=None):
            result = QAction(icon(icon_name), text, self)
            result.triggered.connect(lambda: slot())
            if shortcut:
                result.setShortcut(shortcut)
            toolbar.addAction(result)
            return result

        self.launch_action = action("Launch", "media-playback-start", self.launch)
        self.stop_action = action("Stop", "media-playback-stop", self.stop)
        toolbar.addSeparator()
        action("New…", "list-add", self.create, "Ctrl+N")
        self.edit_action = action("Edit…", "document-edit", self.edit, "F2")
        self.copy_action = action("Duplicate", "edit-copy", self.duplicate, "Ctrl+D")
        self.delete_action = action("Delete", "edit-delete", self.delete, "Del")
        toolbar.addSeparator()
        self.window_action = action("Window Mode", "window-duplicate", self.toggle_window_mode, "Ctrl+M")
        self.window_action.setCheckable(True)
        self.window_action.setToolTip(WINDOW_MODE_HELP)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        self.install_action = action("Install APK…", "install", self.install)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setIconSize(QSize(32, 32))
        self.tree.setHeaderLabels(["Device", "Type", "Resolution", "Density", "Zoom", "Window Mode", "Status"])
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.itemSelectionChanged.connect(self.update_actions)
        self.tree.itemDoubleClicked.connect(lambda: self.launch_action.trigger())
        self.setCentralWidget(self.tree)

        self.status = QLabel()
        self.statusBar().addWidget(self.status)

        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(1000)
        self.poll()
        if not runner.is_initialized():
            QTimer.singleShot(0, self.offer_setup)

    # Device list

    def current(self):
        items = self.tree.selectedItems()
        return devices.find(self.devices, items[0].data(0, Qt.ItemDataRole.UserRole)) if items else None

    def refresh(self, select=None):
        select = select or self.current() or (self.devices[0] if self.devices else None)
        self.tree.clear()
        for d in self.devices:
            running = bool(self.state) and self.state["device"] == d.id
            item = QTreeWidgetItem([d.name, devices.KINDS[d.kind], f"{d.width} × {d.height}", f"{d.dpi} dpi",
                                    zoom_text(d.zoom), "On" if d.multi_window else "Off", "Running" if running else ""])
            item.setIcon(0, icon(KIND_ICONS[d.kind]))
            item.setSizeHint(0, QSize(0, 44))
            item.setData(0, Qt.ItemDataRole.UserRole, d.id)
            if running:
                font = item.font(0)
                font.setBold(True)
                item.setFont(0, font)
                item.setFont(6, font)
            self.tree.addTopLevelItem(item)
            if select and d.id == select.id:
                item.setSelected(True)
        self.update_actions()

    def update_actions(self):
        device = self.current()
        running = self.state is not None
        is_current = running and device is not None and self.state["device"] == device.id
        # Starting an app from the menu replaces the window of the device, so there has to be a way back
        self.launch_action.setText("Show" if is_current else "Launch")
        self.launch_action.setEnabled(device is not None and (is_current or not running))
        self.window_action.setEnabled(device is not None)
        self.window_action.setChecked(device is not None and device.multi_window)
        self.stop_action.setEnabled(running)
        self.install_action.setEnabled(running)
        self.edit_action.setEnabled(device is not None)
        self.copy_action.setEnabled(device is not None)
        self.delete_action.setEnabled(device is not None and not is_current)

    def store(self, updated, select=None):
        try:
            devices.save(updated)
        except OSError as e:
            QMessageBox.critical(self, "Saving failed", str(e))
            return False
        self.devices = updated
        self.refresh(select)
        return True

    def create(self):
        dialog = DeviceDialog(self)
        if dialog.exec():
            self.store(self.devices + [dialog.device], dialog.device)

    def edit(self):
        dialog = DeviceDialog(self, self.current())
        if dialog.exec():
            self.replace(dialog.device)

    def toggle_window_mode(self):
        device = copy.copy(self.current())
        device.multi_window = not device.multi_window
        self.replace(device)

    def replace(self, device):
        """Save a changed device, and offer to apply the changes if it is running"""
        previous = devices.find(self.devices, device.id)
        if not self.store([device if d.id == device.id else d for d in self.devices], device):
            self.update_actions()
            return
        if not self.state or self.state["device"] != device.id or not self.state["pid"]:
            return
        keys = "width", "height", "dpi", "zoom", "multi_window", "side_buttons"
        if any(getattr(previous, key) != getattr(device, key) for key in keys):
            answer = QMessageBox.question(self, "Restart Android?", f"The changes to “{device.name}” apply after "
                                          "Android restarts. Restart it now?\n\nUnsaved work in Android apps is lost.")
            # Look again, it may have been stopped in the meantime
            state = runner.running_device()
            if answer == QMessageBox.StandardButton.Yes and state and state["pid"] and state["device"] == device.id:
                os.kill(state["pid"], signal.SIGUSR1)
                self.statusBar().showMessage(f"Restarting {device.name}…", 8000)

    def duplicate(self):
        device = copy.copy(self.current())
        device.id = uuid.uuid4().hex[:12]
        device.name = f"{device.name[:73]} (copy)"
        self.store(self.devices + [device], device)

    def delete(self):
        device = self.current()
        answer = QMessageBox.question(self, "Delete Device", f"Delete “{device.name}”?\n\n"
                                      "Apps and data are shared by all devices, and are kept.")
        if answer == QMessageBox.StandardButton.Yes:
            self.store([d for d in self.devices if d.id != device.id])

    # Running

    def poll(self):
        state = runner.running_device()
        if state != self.state:
            self.state = state
            self.refresh()
        device = devices.find(self.devices, state["device"]) if state and state["device"] else None
        if device:
            text = f"{device.name} is running"
        elif state:
            text = "A device is running"
        elif runner.is_initialized():
            text = "Ready"
        else:
            text = "Android is not set up yet"
        self.status.setText(text)

    def start_process(self, program, args, finished):
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.processes.add(process)

        def done(code):
            self.processes.discard(process)
            finished(code, bytes(process.readAll()).decode(errors="replace").strip())
            process.deleteLater()

        def failed(error):
            if error == QProcess.ProcessError.FailedToStart:
                self.processes.discard(process)
                finished(-1, f"Could not start {program}: {process.errorString()}")

        process.finished.connect(done)
        process.errorOccurred.connect(failed)
        process.start(program, args)

    def offer_setup(self):
        answer = QMessageBox.question(self, "Set Up Android", "Waydroid has no Android image yet. Download one now?")
        if answer == QMessageBox.StandardButton.Yes:
            # Detached: closing this window must not interrupt the download
            if not QProcess.startDetached(runner.WAYDROID, ["init", "--client"])[0]:
                QMessageBox.critical(self, "Set Up Android", f"Could not start {runner.WAYDROID}. Is Waydroid installed?")

    def show_device(self):
        def finished(code, output):
            if code:
                QMessageBox.warning(self, "Show Device", output or "Could not show the device")
        self.start_process(runner.WAYDROID, ["show-full-ui"], finished)

    def launch(self):
        device = self.current()
        if self.state:
            # Without a session, which is the case while it starts, this would start one of its own
            if self.state["device"] == device.id and runner.session_active():
                self.show_device()
            return
        if not runner.is_initialized():
            self.offer_setup()
            return
        args = [LAUNCHER, "run", device.id]
        if runner.session_active():
            answer = QMessageBox.question(self, "Waydroid Is Running", "Waydroid is already running outside of the "
                                          f"device manager. Stop it, and launch “{device.name}”?")
            if answer != QMessageBox.StandardButton.Yes:
                return
            args.append("--replace")
        # Detached, so that Android goes on when this window is closed
        ok, _pid = QProcess.startDetached(sys.executable, args)
        if not ok:
            QMessageBox.critical(self, "Launch failed", "Could not start the device")
            return
        self.launch_action.setEnabled(False)
        self.statusBar().showMessage(f"Launching {device.name}…", 5000)
        QTimer.singleShot(6000, self.check_launch)

    def check_launch(self):
        if runner.running_device():
            return
        self.update_actions()
        try:
            with open(runner.log_path()) as f:
                errors = [line.split("ERROR: ", 1)[1] for line in f if "ERROR: " in line]
        except OSError:
            errors = []
        if errors:
            box = QMessageBox(QMessageBox.Icon.Critical, "Launch failed", errors[-1].strip(),
                              QMessageBox.StandardButton.Close, self)
            show_log = box.addButton("Show Log", QMessageBox.ButtonRole.ActionRole)
            box.exec()
            if box.clickedButton() is show_log:
                QDesktopServices.openUrl(QUrl.fromLocalFile(runner.log_path()))

    def stop(self):
        if self.state and self.state["pid"]:
            try:
                os.kill(self.state["pid"], signal.SIGTERM)
            except ProcessLookupError:
                pass
            self.statusBar().showMessage("Stopping…", 5000)

    def install(self):
        path, _ = QFileDialog.getOpenFileName(self, "Install APK", "", "Android packages (*.apk)")
        if not path:
            return

        def finished(code, output):
            self.statusBar().clearMessage()
            if code or output:
                QMessageBox.warning(self, "Install APK", output or "The installation failed")
            else:
                self.statusBar().showMessage(f"{os.path.basename(path)} was sent to Android", 6000)
        self.statusBar().showMessage(f"Installing {os.path.basename(path)}…")
        self.start_process(runner.WAYDROID, ["app", "install", path], finished)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("waydroid-kde")
    app.setApplicationDisplayName("Waydroid Device Manager")
    app.setDesktopFileName(runner.APP_ID)
    window = MainWindow()
    window.show()
    # Let Ctrl+C work; the timer of the window gives Python a chance to run
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    return app.exec()
