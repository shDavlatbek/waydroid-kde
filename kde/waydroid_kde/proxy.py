# SPDX-License-Identifier: GPL-3.0-or-later
"""
A small Wayland proxy that sits between Waydroid and the desktop's compositor.

Waydroid's hwcomposer never asks for window decorations, always maximizes
itself and renders at whatever size the compositor gives it. This proxy fixes
that from the outside, without touching the Android images:

 * asks the compositor for a server-side title bar (xdg-decoration), so KWin
   draws its regular one, and the window can be moved like any other;
 * keeps the window at a fixed size, and reports a matching fractional scale
   so that Android renders at exactly the resolution of the virtual device;
 * sets the window title and icon;
 * adds a panel with buttons next to the screen, see panel.py.

Apps that are started from the desktop's menu get a window of their own from
hwcomposer. These keep their title and icon. In multi-window mode they also stay
without a title bar and buttons: Android draws the former, and the window itself is
a transparent area as large as the Android screen, in which the app moves around.

Everything else, including the file descriptors of the GPU buffers, is passed
through unmodified, so there is no additional copy or composition step.

About object ids: libwayland requires a client to allocate its ids without
gaps, so a proxy cannot just make up ids for the objects it adds. Instead it
adopts ids the client is done with: when the compositor confirms the deletion
of an id, that message is withheld. The client then never reuses the id, while
to the compositor it is free.

About file descriptors: they travel next to the messages, and are only matched to
them by their order. The proxy can thus only send one of its own while none of the
client's is waiting for its message, so it counts them.
"""
import array
import logging
import os
import selectors
import socket
import struct
import threading
import time
from dataclasses import dataclass, field

HEADER = struct.Struct("=II")
MAX_FDS = 28  # The most libwayland sends or expects per sendmsg()
MAX_BACKLOG = 1 << 20
DISPLAY_ID = 1

DECORATION = "zxdg_decoration_manager_v1"
FRACTIONAL = "wp_fractional_scale_manager_v1"
CURSOR_SHAPE = "wp_cursor_shape_manager_v1"
DECORATION_SERVER_SIDE = 2
CURSOR_DEFAULT = 1
BTN_LEFT = 0x110
SPARE_IDS = 12  # How many ids to have at hand for objects of our own
# Requests that come with a file descriptor, among those that hwcomposer uses
FD_REQUESTS = {("wl_shm", 0), ("zwp_linux_buffer_params_v1", 1), ("wl_data_offer", 1)}
MAIN_WINDOW = "Waydroid"  # The app id of the window with the whole Android screen


def message(obj, opcode, payload=b""):
    return HEADER.pack(obj, (8 + len(payload)) << 16 | opcode) + payload


def u32(*values):
    return struct.pack(f"={len(values)}I", *values)


def string(text):
    data = text.encode() + b"\0"
    return u32(len(data)) + data + b"\0" * (-len(data) % 4)


def read_string(payload, offset):
    """Returns the string and the offset of the argument after it"""
    length, = struct.unpack_from("=I", payload, offset)
    offset += 4
    return payload[offset:offset + length - 1].decode(errors="replace"), offset + (length + 3) // 4 * 4


@dataclass
class WindowSpec:
    width: int  # of the screen, without the panel
    height: int
    scale: int  # in 1/120th
    title: str
    app_id: str
    decorate_apps: bool = True
    panel: object = None  # a panel.Panel


@dataclass
class Window:
    """What we know about an xdg_toplevel"""
    toplevel: int
    xdg_surface: int
    surface: int
    title: bytes = None      # held back until the app id is known
    ready: bool = False      # whether it is
    is_main: bool = False
    decoration: int = None
    size: tuple = None       # as set by the client
    states: bytes = field(default_factory=lambda: u32(0))
    panel_width: int = 0
    panel: object = None     # a panel.PanelSurface


class Peer:
    """One of the two sockets of a connection, with its pending output"""
    def __init__(self, sock):
        self.sock = sock
        self.events = 0  # what the selector currently waits for
        self.inbuf = bytearray()
        self.out = bytearray()
        self.out_fds = []

    def flush(self):
        while self.out:
            fds = self.out_fds[:MAX_FDS]
            # File descriptors must never arrive later than the message they belong to
            data = self.out[:4] if len(self.out_fds) > MAX_FDS else self.out[:65536]
            ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
            try:
                sent = self.sock.sendmsg([data], ancillary, socket.MSG_NOSIGNAL)
            except BlockingIOError:
                return
            del self.out[:sent]
            del self.out_fds[:len(fds)]
            for fd in fds:
                os.close(fd)

    def close(self):
        self.sock.close()
        for fd in self.out_fds:
            os.close(fd)
        self.out_fds = []


class Connection:
    def __init__(self, client, server, spec, on_close=None, on_size=None, on_rotate=None):
        self.client = Peer(client)
        self.server = Peer(server)
        self.spec = spec
        self.on_close = on_close
        self.on_size = on_size
        self.on_rotate = on_rotate
        self.objects = {}      # id -> interface, only for those we care about
        self.globals = {}      # interface -> name
        self.bound = {}        # interface -> id the client has bound it to
        self.registry = None
        self.fds_ahead = 0     # file descriptors of the client whose message is still to come
        self.free_ids = []     # adopted ids, which the client will not use again
        self.own_objects = {}  # id -> function to call with its events, or None
        self.own_globals = {}  # interface -> id we have bound it to
        self.windows = {}      # xdg_toplevel id -> Window
        self.surfaces = {}     # xdg_surface id -> wl_surface id
        self.viewports = {}    # wl_surface id -> wp_viewport id
        self.hovered = {}      # id of a wl_pointer or tablet tool -> the panel it is on
        self.held = {}         # wl_pointer id -> set of buttons that are pressed in the client
        self.leaving = {}      # wl_pointer id -> leave event that is held back
        self.touched = {}      # touch point -> the panel it is on
        self.cursors = {}      # wl_pointer id -> wp_cursor_shape_device_v1 id

    def send(self, obj, opcode, payload=b"", fd=None):
        """Send a request of our own to the compositor"""
        if fd is not None:
            self.server.out_fds.append(os.dup(fd))
        self.server.out += message(obj, opcode, payload)

    # Both return True if the message is to be passed on

    def on_request(self, obj, opcode, payload):
        interface = "wl_display" if obj == DISPLAY_ID else self.objects.get(obj)
        if interface is None:
            return True
        if (interface, opcode) in FD_REQUESTS:
            self.fds_ahead -= 1

        if interface == "wl_display":
            if opcode == 1:  # get_registry
                self.registry, = struct.unpack("=I", payload)
                self.objects[self.registry] = "wl_registry"
        elif interface == "wl_registry":
            if opcode == 0:  # bind
                name, offset = read_string(payload, 4)
                _version, new_id = struct.unpack_from("=II", payload, offset)
                self.objects[new_id] = name
                self.bound[name] = new_id
        elif interface == FRACTIONAL:
            if opcode == 1:  # get_fractional_scale
                new_id, _surface = struct.unpack("=II", payload)
                self.objects[new_id] = "wp_fractional_scale_v1"
                self.client.out += message(new_id, 0, u32(self.spec.scale))
        elif interface == "wp_viewporter":
            if opcode == 1:  # get_viewport
                new_id, surface = struct.unpack("=II", payload)
                self.viewports[surface] = new_id
        elif interface == "zwp_linux_dmabuf_v1":
            if opcode == 1:  # create_params
                self.objects[struct.unpack("=I", payload)[0]] = "zwp_linux_buffer_params_v1"
        elif interface == "wl_data_device_manager":
            if opcode == 1:  # get_data_device
                self.objects[struct.unpack_from("=I", payload)[0]] = "wl_data_device"
        elif interface == "wl_seat":
            if opcode < 3:
                self.objects[struct.unpack("=I", payload)[0]] = ("wl_pointer", "wl_keyboard", "wl_touch")[opcode]
        elif interface == "zwp_tablet_manager_v2":
            if opcode == 0:  # get_tablet_seat
                self.objects[struct.unpack_from("=I", payload)[0]] = "zwp_tablet_seat_v2"
        elif interface == "xdg_wm_base":
            if opcode == 2:  # get_xdg_surface
                new_id, surface = struct.unpack("=II", payload)
                self.objects[new_id] = "xdg_surface"
                self.objects[surface] = "wl_surface"
                self.surfaces[new_id] = surface
        elif interface == "xdg_surface":
            if opcode == 1:  # get_toplevel
                new_id, = struct.unpack("=I", payload)
                self.objects[new_id] = "xdg_toplevel"
                self.windows[new_id] = Window(new_id, obj, self.surfaces[obj])
            elif opcode == 3:  # set_window_geometry
                _x, _y, width, height = struct.unpack("=iiii", payload)
                window = next((w for w in self.windows.values() if w.xdg_surface == obj), None)
                if window:
                    self.on_geometry(window, width, height)
                    return False
        elif interface == "wl_surface":
            if opcode == 6:  # commit
                window = next((w for w in self.windows.values() if w.surface == obj), None)
                if window and window.panel_width:
                    self.update_panel(window)
        elif interface == "xdg_toplevel":
            return self.on_toplevel_request(self.windows[obj], opcode, payload)
        return True

    def on_toplevel_request(self, window, opcode, payload):
        if opcode == 0:  # destroy
            # What we have added has to go first
            if window.panel:
                self.forget_panel(window.panel)
                window.panel.destroy()
            if window.decoration:
                self.send(window.decoration, 0)
            del self.windows[window.toplevel]
        elif opcode == 2:  # set_title
            if not window.ready:
                window.title = payload
                return False
            return not window.is_main
        elif opcode == 3:  # set_app_id
            if not window.ready:
                self.setup_window(window, payload)
                return False
            return not window.is_main
        elif opcode in (9, 10):  # set_maximized, unset_maximized
            return False
        return True

    def on_event(self, obj, opcode, payload):
        if obj == DISPLAY_ID:
            if opcode == 0:  # error
                bad, code = struct.unpack_from("=II", payload)
                logging.error("Wayland error on object %d, code %d: %s", bad, code, read_string(payload, 8)[0])
            elif opcode == 1:  # delete_id
                return self.on_delete_id(struct.unpack("=I", payload)[0])
            return True
        if obj in self.own_objects:
            handler = self.own_objects[obj]
            if handler:
                handler(opcode, payload)
            return False
        interface = self.objects.get(obj)

        if interface == "wl_registry":
            if opcode == 0:  # global
                name, = struct.unpack_from("=I", payload)
                self.globals[read_string(payload, 4)[0]] = name
        elif interface == "wl_output":
            # An integer scale, which would override our fractional one
            return opcode != 3 or FRACTIONAL not in self.globals
        elif interface == "wp_fractional_scale_v1":
            return False  # Already answered in on_request()
        elif interface == "xdg_toplevel":
            window = self.windows.get(obj)
            if opcode == 0 and window:  # configure
                window.states = payload[8:]
                self.configure(window)
                return False
            if opcode == 1 and window and window.is_main and self.on_close:  # close
                self.on_close()
                return False
        elif interface == "wl_pointer":
            return self.on_pointer_event(obj, opcode, payload)
        elif interface == "wl_touch":
            return self.on_touch_event(opcode, payload)
        elif interface == "zwp_tablet_tool_v2":
            return self.on_tablet_event(obj, opcode, payload)
        elif interface == "zwp_tablet_seat_v2":
            if opcode == 1:  # tool_added
                self.objects[struct.unpack("=I", payload)[0]] = "zwp_tablet_tool_v2"
        elif interface == "wl_data_device":
            if opcode == 0:  # data_offer
                self.objects[struct.unpack("=I", payload)[0]] = "wl_data_offer"
        return True

    def on_delete_id(self, obj):
        if obj in self.own_objects:
            del self.own_objects[obj]
            self.free_ids.append(obj)
            return False
        self.objects.pop(obj, None)
        self.surfaces.pop(obj, None)
        self.viewports = {s: v for s, v in self.viewports.items() if obj not in (s, v)}
        if obj == self.registry:
            self.registry = None
        if len(self.free_ids) < SPARE_IDS:
            self.free_ids.append(obj)
            return False
        return True

    # Windows

    def setup_window(self, window, app_id):
        """Called with the first set_app_id, which hwcomposer sends before it shows the window"""
        window.ready = True
        window.is_main = read_string(app_id, 0)[0] == MAIN_WINDOW
        title = window.title
        if window.is_main:
            title, app_id = string(self.spec.title), string(self.spec.app_id)
        if title is not None:
            self.send(window.toplevel, 2, title)
        self.send(window.toplevel, 3, app_id)
        decorate = window.is_main or self.spec.decorate_apps
        if decorate and self.spec.panel:
            needed = {"wl_compositor", "wl_subcompositor", "wl_shm", "wp_viewporter"}
            if needed <= self.bound.keys():
                window.panel_width = self.spec.panel.width
            else:
                logging.warning("There will be no buttons, without %s", ", ".join(needed - self.bound.keys()))
        self.send_size_limits(window)
        if decorate:
            self.decorate(window)

    def send_size_limits(self, window):
        size = u32(self.spec.width + window.panel_width, self.spec.height)
        self.send(window.toplevel, 7, size)  # set_max_size
        self.send(window.toplevel, 8, size)  # set_min_size

    def decorate(self, window):
        if DECORATION not in self.globals:
            logging.warning("The compositor does not support server-side decorations, there will be no title bar")
            return
        manager = self.bind_own(DECORATION)
        if not manager or not self.free_ids:
            logging.error("No free object id, there will be no title bar")
            return
        window.decoration = self.adopt_id()
        self.send(manager, 1, u32(window.decoration, window.toplevel))
        self.send(window.decoration, 1, u32(DECORATION_SERVER_SIDE))

    def configure(self, window):
        """Tell the client the size that we want, instead of what the compositor suggests"""
        self.client.out += message(window.toplevel, 0, u32(self.spec.width, self.spec.height) + window.states)

    def on_geometry(self, window, width, height):
        if window.size not in (None, (width, height)):
            self.send_size_limits(window)
            # hwcomposer keeps its black background at the initial size
            if window.surface in self.viewports:
                self.send(self.viewports[window.surface], 2, u32(width, height))
        window.size = (width, height)
        if window.panel:
            window.panel.resize(width, height)
        self.send(window.xdg_surface, 3, u32(0, 0, width + window.panel_width, height))
        if self.on_size:
            self.on_size(width, height)

    def resize(self, spec):
        """Change the size of the screen while Android runs. on_size() is called if it goes along."""
        self.spec = spec
        for window in self.windows.values():
            if window.ready:
                self.configure(window)

    # The panel

    def update_panel(self, window):
        """Called right before the client commits the window"""
        if window.panel:
            if window.panel.dirty:
                window.panel.draw()
        elif window.size and self.fds_ahead == 0 and len(self.free_ids) >= self.spec.panel.IDS:
            window.panel = self.spec.panel.attach(self, window)

    def panel_on(self, surface):
        return next((w.panel for w in self.windows.values() if w.panel and w.panel.surface == surface), None)

    def forget_panel(self, panel):
        self.hovered = {k: v for k, v in self.hovered.items() if v is not panel}
        self.touched = {k: v for k, v in self.touched.items() if v is not panel}

    def on_button(self, name):
        if name == "rotate" and self.on_rotate:
            spec = self.on_rotate()
            if spec:
                self.resize(spec)

    def send_key(self, key, pressed):
        """Press a key on the keyboard of Android"""
        for obj, interface in self.objects.items():
            if interface == "wl_keyboard":
                self.client.out += message(obj, 3, u32(0, self.now(), key, pressed))

    @staticmethod
    def now():
        return int(time.monotonic() * 1000) & 0xffffffff

    def on_pointer_event(self, pointer, opcode, payload):
        held = self.held.setdefault(pointer, set())
        surface = struct.unpack_from("=I", payload, 4)[0] if opcode == 0 else None
        panel = self.panel_on(surface) if surface else None
        if pointer in self.leaving:
            if panel:
                # The button will be released on the panel, which Android would never know
                for button in held:
                    self.client.out += message(pointer, 3, u32(0, self.now(), button, 0))
                held.clear()
            self.client.out += message(pointer, 1, self.leaving.pop(pointer))
        if opcode == 0:  # enter
            serial, _surface, x, y = struct.unpack("=IIii", payload)
            if not panel:
                self.hovered.pop(pointer, None)
                return True
            self.hovered[pointer] = panel
            self.set_cursor(pointer, serial)
            panel.motion(x / 256, y / 256)
            return False
        panel = self.hovered.get(pointer)
        if not panel:
            if opcode == 1 and held:  # leave
                # While dragging, KWin only does this to go to another part of the same window
                self.leaving[pointer] = payload
                return False
            if opcode == 3:  # button
                _serial, _time, button, pressed = struct.unpack("=IIII", payload)
                if not pressed and button not in held:
                    return False  # Was pressed on the panel
                (held.add if pressed else held.discard)(button)
            return True
        if opcode == 1:  # leave
            del self.hovered[pointer]
            panel.leave()
        elif opcode == 2:  # motion
            _time, x, y = struct.unpack("=Iii", payload)
            panel.motion(x / 256, y / 256)
        elif opcode == 3:  # button
            _serial, _time, button, pressed = struct.unpack("=IIII", payload)
            if button == BTN_LEFT:
                panel.press() if pressed else panel.release()
        return False

    def on_touch_event(self, opcode, payload):
        if opcode == 0:  # down
            _serial, _time, surface, point, x, y = struct.unpack("=IIIiii", payload)
            panel = self.panel_on(surface)
            if not panel:
                return True
            self.touched[point] = panel
            panel.motion(x / 256, y / 256)
            panel.press()
            return False
        if opcode == 4:  # cancel
            for panel in self.touched.values():
                panel.leave()
            self.touched.clear()
            return True
        if opcode == 3:  # frame
            return True
        # The touch point is the first argument, except for up
        point, = struct.unpack_from("=i", payload, {1: 8, 2: 4}.get(opcode, 0))
        panel = self.touched.get(point)
        if not panel:
            return True
        if opcode == 1:  # up
            del self.touched[point]
            panel.release()
            panel.leave()
        elif opcode == 2:  # motion
            x, y = struct.unpack_from("=ii", payload, 8)
            panel.motion(x / 256, y / 256)
        return False

    def on_tablet_event(self, tool, opcode, payload):
        if opcode == 6:  # proximity_in
            _serial, _tablet, surface = struct.unpack("=III", payload)
            panel = self.panel_on(surface)
            if panel:
                self.hovered[tool] = panel
                return False
        panel = self.hovered.get(tool)
        if not panel:
            return True
        if opcode == 7:  # proximity_out
            del self.hovered[tool]
            panel.leave()
        elif opcode == 8:  # down
            panel.press()
        elif opcode == 9:  # up
            panel.release()
        elif opcode == 10:  # motion
            x, y = struct.unpack("=ii", payload)
            panel.motion(x / 256, y / 256)
        return False

    def set_cursor(self, pointer, serial):
        """Show the regular cursor, instead of the one that Android has set"""
        if pointer not in self.cursors:
            manager = self.bind_own(CURSOR_SHAPE)
            if not manager or not self.free_ids:
                return
            self.cursors[pointer] = self.adopt_id()
            self.send(manager, 1, u32(self.cursors[pointer], pointer))
        self.send(self.cursors[pointer], 1, u32(serial, CURSOR_DEFAULT))

    # Objects of our own

    def adopt_id(self, handler=None):
        obj = self.free_ids.pop()
        self.own_objects[obj] = handler
        return obj

    def bind_own(self, interface):
        """Bind to a global, unless we already have. Returns its id, or None if that is not possible."""
        if interface not in self.own_globals:
            if interface not in self.globals or not self.registry or not self.free_ids:
                return None
            self.own_globals[interface] = self.adopt_id()
            self.send(self.registry, 0, u32(self.globals[interface]) + string(interface)
                      + u32(1, self.own_globals[interface]))
        return self.own_globals[interface]

    def receive(self, source):
        """Read from one side and queue the result for the other. Returns False on disconnect."""
        from_client = source is self.client
        target = self.server if from_client else self.client
        handler = self.on_request if from_client else self.on_event
        try:
            data, fds, flags, _ = socket.recv_fds(source.sock, 65536, 253, socket.MSG_CMSG_CLOEXEC)
        except BlockingIOError:
            return True
        target.out_fds += fds
        if from_client:
            self.fds_ahead += len(fds)
        if flags & socket.MSG_CTRUNC:
            raise ConnectionError("Lost file descriptors")
        if not data:
            return False
        source.inbuf += data

        offset = 0
        while len(source.inbuf) - offset >= 8:
            obj, word = HEADER.unpack_from(source.inbuf, offset)
            size = word >> 16
            if size < 8:
                raise ConnectionError("Malformed Wayland message")
            if len(source.inbuf) - offset < size:
                break
            raw = bytes(source.inbuf[offset:offset + size])
            offset += size
            if handler(obj, word & 0xffff, raw[8:]):
                target.out += raw
        del source.inbuf[:offset]
        return True


class Proxy(threading.Thread):
    """Listens on `path`, and connects every client to the compositor at `upstream`"""
    def __init__(self, path, upstream, spec, on_close=None, on_size=None, on_rotate=None):
        super().__init__(name="wayland-proxy", daemon=True)
        self.path = path
        self.upstream = upstream
        self.spec = spec
        self.on_close = on_close
        self.on_size = on_size
        self.on_rotate = on_rotate
        self.selector = selectors.DefaultSelector()
        self.connections = set()
        self.had_connection = False
        self.wake_r, self.wake_w = os.pipe()

        if os.path.lexists(path):
            os.unlink(path)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(path)
        self.listener.listen(8)
        self.listener.setblocking(False)

    def stop(self):
        os.write(self.wake_w, b"x")
        self.join()

    def accept(self):
        client, _ = self.listener.accept()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.connect(self.upstream)
        except OSError as e:
            logging.error("Cannot connect to the compositor at %s: %s", self.upstream, e)
            client.close()
            server.close()
            return
        client.setblocking(False)
        server.setblocking(False)
        connection = Connection(client, server, self.spec, self.on_close, self.on_size, self.on_rotate)
        self.connections.add(connection)
        self.had_connection = True
        self.watch(connection, connection.client, selectors.EVENT_READ)
        self.watch(connection, connection.server, selectors.EVENT_READ)

    def watch(self, connection, peer, events):
        if events == peer.events:
            return
        if peer.events:
            self.selector.unregister(peer.sock)
        if events:
            self.selector.register(peer.sock, events, (connection, peer))
        peer.events = events

    def disconnect(self, connection):
        self.connections.discard(connection)
        for peer in (connection.client, connection.server):
            try:
                peer.flush()  # Best effort, so that a final wl_display.error gets through
            except OSError:
                pass
            self.watch(connection, peer, 0)
            peer.close()
        for window in connection.windows.values():
            if window.panel:
                window.panel.close()

    def handle(self, connection, peer, events):
        try:
            if events & selectors.EVENT_READ and not connection.receive(peer):
                self.disconnect(connection)
                return
            sides = (connection.client, connection.server)
            for side in sides:
                side.flush()
            for side, other in (sides, sides[::-1]):
                # Stop reading from one side while the other does not keep up
                wanted = selectors.EVENT_READ if len(other.out) < MAX_BACKLOG else 0
                if side.out:
                    wanted |= selectors.EVENT_WRITE
                self.watch(connection, side, wanted)
        except (OSError, struct.error) as e:
            logging.info("Wayland connection closed: %s", e)
            self.disconnect(connection)

    def run(self):
        self.selector.register(self.listener, selectors.EVENT_READ, "accept")
        self.selector.register(self.wake_r, selectors.EVENT_READ, "stop")
        running = True
        while running:
            for key, events in self.selector.select():
                if key.data == "accept":
                    self.accept()
                elif key.data == "stop":
                    running = False
                elif key.data[0] in self.connections:
                    self.handle(*key.data, events)
        for connection in list(self.connections):
            self.disconnect(connection)
        self.listener.close()
        os.close(self.wake_r)
        os.close(self.wake_w)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
