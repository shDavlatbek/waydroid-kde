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
 * sets the window title and icon.

Apps that are started from the desktop's menu get a window of their own from
hwcomposer. These keep their title and icon. In multi-window mode they also stay
without a title bar: Android draws one, and the window itself is a transparent
area as large as the Android screen, in which the app moves around.

Everything else, including the file descriptors of the GPU buffers, is passed
through unmodified, so there is no additional copy or composition step.

About object ids: libwayland requires a client to allocate its ids without
gaps, so a proxy cannot just make up ids for the objects it adds. Instead it
adopts ids the client is done with: when the compositor confirms the deletion
of an id, that message is withheld. The client then never reuses the id, while
to the compositor it is free.
"""
import array
import logging
import os
import selectors
import socket
import struct
import threading

HEADER = struct.Struct("=II")
MAX_FDS = 28  # The most libwayland sends or expects per sendmsg()
MAX_BACKLOG = 1 << 20
DISPLAY_ID = 1

DECORATION = "zxdg_decoration_manager_v1"
FRACTIONAL = "wp_fractional_scale_manager_v1"
DECORATION_SERVER_SIDE = 2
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


class WindowSpec:
    def __init__(self, width, height, scale, title, app_id, decorate_apps=True):
        self.width = width
        self.height = height
        self.scale = scale  # in 1/120th
        self.title = title
        self.app_id = app_id
        self.decorate_apps = decorate_apps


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
    def __init__(self, client, server, spec, on_close=None, on_wrong_size=None):
        self.client = Peer(client)
        self.server = Peer(server)
        self.spec = spec
        self.on_close = on_close
        self.on_wrong_size = on_wrong_size
        self.objects = {}      # id -> interface, only for those we care about
        self.globals = {}      # interface -> name
        self.registry = None
        self.free_ids = []     # adopted ids, which the client will not use again
        self.own_objects = set()
        self.decoration_manager = None
        self.decorations = {}  # xdg_toplevel id -> decoration id
        self.titles = {}       # xdg_toplevel id -> title, until the app id is known
        self.main_windows = set()

    # Both return True if the message is to be passed on

    def on_request(self, obj, opcode, payload):
        interface = "wl_display" if obj == DISPLAY_ID else self.objects.get(obj)
        if interface is None:
            return True
        send = self.server.out.extend

        if interface == "wl_display":
            if opcode == 1:  # get_registry
                self.registry, = struct.unpack("=I", payload)
                self.objects[self.registry] = "wl_registry"
        elif interface == "wl_registry":
            if opcode == 0:  # bind
                name, offset = read_string(payload, 4)
                _version, new_id = struct.unpack_from("=II", payload, offset)
                if name in ("xdg_wm_base", "wl_output", FRACTIONAL):
                    self.objects[new_id] = name
        elif interface == FRACTIONAL:
            if opcode == 1:  # get_fractional_scale
                new_id, _surface = struct.unpack("=II", payload)
                self.objects[new_id] = "wp_fractional_scale_v1"
                self.client.out += message(new_id, 0, u32(self.spec.scale))
        elif interface == "xdg_wm_base":
            if opcode == 2:  # get_xdg_surface
                new_id, _surface = struct.unpack("=II", payload)
                self.objects[new_id] = "xdg_surface"
        elif interface == "xdg_surface":
            if opcode == 1:  # get_toplevel
                new_id, = struct.unpack("=I", payload)
                self.objects[new_id] = "xdg_toplevel"
                send(message(obj, opcode, payload))
                size = u32(self.spec.width, self.spec.height)
                send(message(new_id, 7, size))  # set_max_size
                send(message(new_id, 8, size))  # set_min_size
                self.titles[new_id] = None
                return False
            if opcode == 3:  # set_window_geometry
                _x, _y, width, height = struct.unpack("=iiii", payload)
                if (width, height) != (self.spec.width, self.spec.height) and self.on_wrong_size:
                    self.on_wrong_size(width, height)
        elif interface == "xdg_toplevel":
            if opcode == 0:  # destroy
                # The decoration has to go before its toplevel
                decoration = self.decorations.pop(obj, None)
                if decoration:
                    send(message(decoration, 0))
                self.titles.pop(obj, None)
                self.main_windows.discard(obj)
            elif opcode == 2:  # set_title
                if obj in self.titles:
                    self.titles[obj] = payload
                    return False
                return obj not in self.main_windows
            elif opcode == 3:  # set_app_id
                if obj in self.titles:
                    self.setup_toplevel(obj, payload)
                    return False
                return obj not in self.main_windows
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
            if opcode == 0:  # configure
                self.client.out += message(obj, opcode, u32(self.spec.width, self.spec.height) + payload[8:])
                return False
            if opcode == 1 and self.on_close and obj in self.main_windows:  # close
                self.on_close()
                return False
        return True

    def on_delete_id(self, obj):
        if obj in self.own_objects:
            self.own_objects.remove(obj)
            self.free_ids.append(obj)
            return False
        self.objects.pop(obj, None)
        if obj == self.registry:
            self.registry = None
        wanted = 1 if self.decoration_manager else 2
        if DECORATION in self.globals and len(self.free_ids) < wanted:
            self.free_ids.append(obj)
            return False
        return True

    def setup_toplevel(self, toplevel, app_id):
        """Called with the first set_app_id, which hwcomposer sends before it shows the window"""
        title = self.titles.pop(toplevel)
        is_main = read_string(app_id, 0)[0] == MAIN_WINDOW
        if is_main:
            self.main_windows.add(toplevel)
            title, app_id = string(self.spec.title), string(self.spec.app_id)
        if title is not None:
            self.server.out += message(toplevel, 2, title)
        self.server.out += message(toplevel, 3, app_id)
        if is_main or self.spec.decorate_apps:
            self.decorate(toplevel)

    def decorate(self, toplevel):
        if DECORATION not in self.globals:
            logging.warning("The compositor does not support server-side decorations, there will be no title bar")
            return
        if not (self.decoration_manager or self.registry) or len(self.free_ids) < (1 if self.decoration_manager else 2):
            logging.error("No free object id, there will be no title bar")
            return
        if not self.decoration_manager:
            self.decoration_manager = self.adopt_id()
            self.server.out += message(self.registry, 0, u32(self.globals[DECORATION]) + string(DECORATION)
                                       + u32(1, self.decoration_manager))
        decoration = self.adopt_id()
        self.decorations[toplevel] = decoration
        self.server.out += message(self.decoration_manager, 1, u32(decoration, toplevel))
        self.server.out += message(decoration, 1, u32(DECORATION_SERVER_SIDE))

    def adopt_id(self):
        obj = self.free_ids.pop()
        self.own_objects.add(obj)
        return obj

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
    def __init__(self, path, upstream, spec, on_close=None, on_wrong_size=None):
        super().__init__(name="wayland-proxy", daemon=True)
        self.path = path
        self.upstream = upstream
        self.spec = spec
        self.on_close = on_close
        self.on_wrong_size = on_wrong_size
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
        connection = Connection(client, server, self.spec, self.on_close, self.on_wrong_size)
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
