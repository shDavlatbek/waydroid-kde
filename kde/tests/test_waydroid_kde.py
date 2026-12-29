# SPDX-License-Identifier: GPL-3.0-or-later
# Run with: python3 -m unittest discover -s kde/tests
import math
import os
import socket
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from waydroid_kde import devices, proxy, runner  # noqa: E402
from waydroid_kde.proxy import message, string, u32  # noqa: E402

try:
    from waydroid_kde import panel
except ImportError:  # No PyQt6
    panel = None

SPEC = proxy.WindowSpec(438, 973, 296, "Phone — Waydroid", "waydroid-kde")


class WindowSizeTest(unittest.TestCase):
    def test_android_resolution_is_exact(self):
        for name, _kind, width, height, _dpi in devices.PROFILES:
            for zoom in (0.25, 0.33, 0.4, 0.5, 0.67, 0.75, 1, 1.25, 1.5, 2):
                w, h, scale = devices.window_size(width, height, zoom)
                self.assertEqual((math.floor(w * (scale / 120.0)), math.floor(h * (scale / 120.0))), (width, height))
                self.assertAlmostEqual(w / width, zoom, delta=zoom * 0.05, msg=name)

    def test_fit_does_not_enlarge(self):
        self.assertEqual(devices.zoom_for(devices.Device("x", width=800, height=600), (1900, 1000)), 1)


class DeviceTest(unittest.TestCase):
    def test_devices_of_older_versions(self):
        device = devices.Device.from_dict({"name": "x", "width": 800, "height": 600, "dpi": 160, "id": "a", "zoom": 0})
        self.assertIs(device.multi_window, False)
        self.assertIs(device.side_buttons, True)

    def test_invalid(self):
        for change in ({"name": " "}, {"width": 1}, {"height": 100000}, {"dpi": 0}, {"zoom": 5}):
            with self.assertRaises(ValueError):
                devices.Device(**{"name": "x", **change}).validate()


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        upstream = os.path.join(self.dir.name, "upstream")
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(upstream)
        listener.listen()
        self.closed = []
        self.proxy = proxy.Proxy(os.path.join(self.dir.name, "proxy"), upstream, SPEC, lambda: self.closed.append(1))
        self.proxy.start()
        self.addCleanup(self.proxy.stop)
        self.client = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.client.close)
        self.client.connect(self.proxy.path)
        self.server, _ = listener.accept()
        self.addCleanup(self.server.close)
        self.client.settimeout(5)
        self.server.settimeout(5)

    def expect(self, sock, *messages):
        for expected in messages:
            data = b""
            while len(data) < len(expected):
                data += sock.recv(len(expected) - len(data))
            self.assertEqual(data, expected)

    @mock.patch.object(proxy, "SPARE_IDS", 2)
    def test_toplevel(self):
        client, server = self.client, self.server
        # Registry is object 2, two roundtrips use 3 and 4
        setup = [message(1, 1, u32(2)), message(1, 0, u32(3)), message(1, 0, u32(4))]
        client.sendall(b"".join(setup))
        self.expect(server, *setup)
        wm_global = message(2, 0, u32(7) + string("xdg_wm_base") + u32(6))
        deco_global = message(2, 0, u32(9) + string(proxy.DECORATION) + u32(1))
        # The deletion of the callbacks is not passed on, the proxy takes these ids
        server.sendall(wm_global + deco_global + message(1, 1, u32(3)) + message(1, 1, u32(4)) + message(1, 1, u32(5)))
        self.expect(client, wm_global, deco_global, message(1, 1, u32(5)))

        bind = message(2, 0, u32(7) + string("xdg_wm_base") + u32(1, 10))
        get_surface = message(10, 2, u32(12, 11))
        get_toplevel = message(12, 1, u32(13))
        client.sendall(bind + get_surface + get_toplevel + message(13, 9)
                       + message(13, 2, string("Waydroid")) + message(13, 3, string("Waydroid")))
        self.expect(server, bind, get_surface, get_toplevel,
                    message(13, 2, string(SPEC.title)), message(13, 3, string("waydroid-kde")),
                    message(13, 7, u32(438, 973)), message(13, 8, u32(438, 973)),
                    message(2, 0, u32(9) + string(proxy.DECORATION) + u32(1, 4)),
                    message(4, 1, u32(3, 13)), message(3, 1, u32(2)))

        # The compositor's size is replaced, events of our own objects are hidden, and close is reported
        server.sendall(message(3, 0, u32(2)) + message(13, 1) + message(13, 0, u32(1920, 1080, 0)))
        self.expect(client, message(13, 0, u32(438, 973, 0)))
        self.assertEqual(self.closed, [1])

        proxy.SPARE_IDS = 1
        client.sendall(message(13, 0))
        self.expect(server, message(3, 0), message(13, 0))
        # The freed decoration id is used again for the next window
        server.sendall(message(1, 1, u32(3)) + message(1, 1, u32(13)))
        self.expect(client, message(1, 1, u32(13)))
        # The window of an app keeps its title and icon, and closing it is up to Android
        title, app_id = message(13, 2, string("Clock")), message(13, 3, string("waydroid.com.android.deskclock"))
        app_window = [get_toplevel, title, app_id, message(13, 7, u32(438, 973)), message(13, 8, u32(438, 973))]
        client.sendall(get_toplevel + title + app_id)
        self.expect(server, *app_window, message(4, 1, u32(3, 13)), message(3, 1, u32(2)))
        server.sendall(message(13, 1))
        self.expect(client, message(13, 1))
        self.assertEqual(self.closed, [1])
        client.sendall(message(13, 0))
        self.expect(server, message(3, 0), message(13, 0))
        server.sendall(message(1, 1, u32(3)) + message(1, 1, u32(13)))
        self.expect(client, message(1, 1, u32(13)))

        # In multi-window mode Android draws the title bar of apps
        SPEC.decorate_apps = False
        self.addCleanup(setattr, SPEC, "decorate_apps", True)
        client.sendall(get_toplevel + title + app_id + message(13, 0))
        self.expect(server, *app_window, message(13, 0))

    def test_file_descriptors_and_split_messages(self):
        """More file descriptors than fit one message, a slow reader, and arbitrary message boundaries"""
        count, received, inodes = 400, b"", []
        payload = os.urandom(4000)
        expected = b"".join(message(50, 1, struct.pack("=I", n) + payload) for n in range(count))
        fds = [os.memfd_create(str(n)) for n in range(60)]
        wanted = [os.fstat(fd).st_ino for fd in fds]
        import threading

        def send():
            for start in range(0, 60, 20):
                socket.send_fds(self.client, [expected[start:start + 20]], fds[start:start + 20])
            self.client.sendall(expected[60:])
        sender = threading.Thread(target=send)
        self.client.settimeout(20)
        sender.start()
        while len(received) < len(expected):
            data, got, _flags, _ = socket.recv_fds(self.server, 5000, 60)
            self.assertTrue(data)
            received += data
            for fd in got:
                inodes.append(os.fstat(fd).st_ino)
                os.close(fd)
        sender.join()
        for fd in fds:
            os.close(fd)
        self.assertEqual(received, expected)
        self.assertEqual(inodes, wanted)


@unittest.skipUnless(panel, "needs PyQt6")
class PanelTest(unittest.TestCase):
    """The ids are: wl_registry 2, globals 10 to 16, input devices 20 to 22, the window 30 to 33"""
    POINTER, KEYBOARD, TOUCH, SURFACE, TOPLEVEL = 20, 21, 22, 30, 33

    def setUp(self):
        self.style = panel.Panel(0xffffffff, 0xff000000, 0xff0000ff)
        self.spec = proxy.WindowSpec(400, 800, 120, "Phone", "waydroid-kde", panel=self.style)
        sockets = [*socket.socketpair(), *socket.socketpair()]
        for s in sockets:
            self.addCleanup(s.close)
        self.rotated = []
        self.connection = c = proxy.Connection(sockets[0], sockets[2], self.spec, on_rotate=self.on_rotate)
        self.addCleanup(lambda: [os.close(fd) for fd in c.server.out_fds])

        c.on_request(1, 1, u32(2))
        for name, interface in enumerate([proxy.DECORATION, proxy.CURSOR_SHAPE]):
            c.on_event(2, 0, u32(name) + string(interface) + u32(1))
        for new_id, interface in enumerate(["wl_compositor", "wl_subcompositor", "wl_shm", "wp_viewporter", "wl_seat",
                                            "xdg_wm_base", "zwp_linux_dmabuf_v1"], 10):
            c.on_request(2, 0, u32(0) + string(interface) + u32(1, new_id))
        for opcode in range(3):
            c.on_request(14, opcode, u32(20 + opcode))
        for spare in range(100, 100 + proxy.SPARE_IDS):
            self.assertFalse(c.on_event(1, 1, u32(spare)))
        c.on_request(13, 1, u32(31, self.SURFACE))
        c.on_request(15, 2, u32(32, self.SURFACE))
        c.on_request(32, 1, u32(self.TOPLEVEL))

    def on_rotate(self):
        self.rotated.append(1)
        self.spec = proxy.WindowSpec(800, 400, 120, "Phone", "waydroid-kde", panel=self.style)
        return self.spec

    def show(self, app_id=proxy.MAIN_WINDOW):
        self.connection.on_request(self.TOPLEVEL, 3, string(app_id))
        self.connection.on_request(32, 3, u32(0, 0, 400, 800))
        self.connection.on_request(self.SURFACE, 6, b"")
        self.window = self.connection.windows[self.TOPLEVEL]
        self.sent()
        return self.window.panel

    def sent(self, side="client"):
        """Returns the messages since the last call, as (object, opcode, payload)"""
        out, result = getattr(self.connection, side).out, []
        while out:
            obj, word = proxy.HEADER.unpack_from(out)
            result.append((obj, word & 0xffff, bytes(out[8:word >> 16])))
            del out[:word >> 16]
        return result

    def center(self, name):
        area = next(area for button, area in self.style.layout(800, True) if button.name == name)
        return int(area.center().x() * 256), int(area.center().y() * 256)

    def pointer(self, opcode, *args):
        passed = self.connection.on_event(self.POINTER, opcode, struct.pack(f"={len(args)}i", *args))
        return passed, [(obj, op, struct.unpack(f"={len(data) // 4}I", data)) for obj, op, data in self.sent()]

    def assert_key(self, messages, key, pressed):
        self.assertEqual([(obj, op, data[2:]) for obj, op, data in messages], [(self.KEYBOARD, 3, (key, pressed))])

    def test_press_buttons(self):
        surface = self.show().surface
        self.assertEqual(self.pointer(0, 1, surface, *self.center("volume-up")), (False, []))
        passed, messages = self.pointer(3, 2, 0, proxy.BTN_LEFT, 1)
        self.assertFalse(passed)
        self.assert_key(messages, 115, 1)
        # Slides off the button, and is released together with the leave event
        self.assert_key(self.pointer(1, 3, surface)[1], 115, 0)
        self.assertEqual(self.pointer(3, 2, 0, proxy.BTN_LEFT, 0), (False, []))
        self.assertEqual(self.pointer(0, 1, self.SURFACE, 0, 0), (True, []))

    def test_drag_onto_panel_ends(self):
        surface = self.show().surface
        self.pointer(0, 1, self.SURFACE, 0, 0)
        self.assertTrue(self.pointer(3, 2, 0, proxy.BTN_LEFT, 1)[0])
        self.assertEqual(self.pointer(1, 3, self.SURFACE), (False, []))
        _passed, (release, leave) = self.pointer(0, 4, surface, 0, 0)
        self.assertEqual((release[1], release[2][2:]), (3, (proxy.BTN_LEFT, 0)))
        self.assertEqual(leave, (self.POINTER, 1, (3, self.SURFACE)))

    def test_drag_between_surfaces_of_android_goes_on(self):
        self.show()
        self.pointer(0, 1, self.SURFACE, 0, 0)
        self.pointer(3, 2, 0, proxy.BTN_LEFT, 1)
        self.pointer(1, 3, self.SURFACE)
        self.assertEqual(self.pointer(0, 4, 99, 0, 0), (True, [(self.POINTER, 1, (3, self.SURFACE))]))

    def test_touch(self):
        surface = self.show().surface
        x, y = self.center("back")

        def touch(opcode, *args):
            passed = self.connection.on_event(self.TOUCH, opcode, struct.pack(f"={len(args)}i", *args))
            return passed, [(obj, op, struct.unpack("=4I", data)) for obj, op, data in self.sent()]
        # One finger on the screen, and another one on the button
        self.assertEqual(touch(0, 1, 0, self.SURFACE, 0, 5, 5), (True, []))
        passed, messages = touch(0, 1, 0, surface, 1, x, y)
        self.assertFalse(passed)
        self.assert_key(messages, 158, 1)
        self.assertEqual([touch(2, 0, point, x, y)[0] for point in (0, 1)], [True, False])
        passed, messages = touch(1, 1, 0, 1)
        self.assertFalse(passed)
        self.assert_key(messages, 158, 0)
        self.assertEqual(touch(1, 1, 0, 0), (True, []))

    def test_rotate(self):
        self.pointer(0, 1, self.show().surface, *self.center("rotate"))
        self.pointer(3, 2, 0, proxy.BTN_LEFT, 1)
        self.sent("server")
        _passed, messages = self.pointer(3, 2, 0, proxy.BTN_LEFT, 0)
        self.assertEqual(messages, [(self.TOPLEVEL, 0, (800, 400, 0))])
        self.sent("server")
        self.assertFalse(self.connection.on_request(32, 3, u32(0, 0, 800, 400)))
        sent = self.sent("server")
        for expected in ((self.TOPLEVEL, 7, u32(844, 400)), (self.TOPLEVEL, 8, u32(844, 400)), (31, 2, u32(800, 400)),
                         (self.window.panel.subsurface, 1, u32(800, 0)), (32, 3, u32(0, 0, 844, 400))):
            self.assertIn(expected, sent)

    def test_waits_for_file_descriptors(self):
        """Its own must not get in between one of the client and the message that it belongs to"""
        self.connection.on_request(16, 1, u32(40))
        self.connection.fds_ahead = 1
        self.assertIsNone(self.show())
        self.connection.on_request(40, 1, u32(0, 0, 0, 0, 0))
        self.connection.on_request(self.SURFACE, 6, b"")
        self.assertIsNotNone(self.window.panel)
        self.assertEqual(len(self.connection.server.out_fds), 1)

    def test_events_after_destroy(self):
        """The compositor may have sent them before it gets to know"""
        shown = self.show()
        buffer = next(slot.buffer for slot in shown.slots if slot.buffer)
        self.connection.on_request(self.TOPLEVEL, 0, b"")
        self.assertIn((buffer, 0, b""), self.sent("server"))
        self.assertFalse(self.connection.on_event(buffer, 0, b""))
        self.assertEqual(self.sent("server"), [])
        self.assertFalse(self.connection.on_event(1, 1, u32(buffer)))
        self.assertIn(buffer, self.connection.free_ids)

    def test_which_windows_have_it(self):
        self.assertIsNotNone(self.show("waydroid.org.app"))
        self.connection.on_request(self.TOPLEVEL, 0, b"")
        self.assertEqual(self.connection.windows, {})
        self.spec.decorate_apps = False
        self.connection.on_request(32, 1, u32(self.TOPLEVEL))
        self.assertIsNone(self.show("waydroid.org.app"))


class RotateTest(unittest.TestCase):
    def runner(self, width, height, **kwargs):
        with self.assertLogs():
            return runner.Runner(devices.Device("x", width=width, height=height, **kwargs), (1880, 970))

    def test_while_running(self):
        r = self.runner(1080, 2400)
        size = r.spec.width, r.spec.height
        self.assertEqual((r.rotate().height, r.spec.width), size)
        self.assertEqual((r.rotate().width, r.spec.height), size)
        self.assertFalse(r.reload.is_set())

    def test_restarts_if_it_does_not_fit(self):
        r = self.runner(2560, 1600)
        self.assertIsNone(r.rotate())
        self.assertTrue(r.reload.is_set())
        with self.assertLogs():
            r.use_device(r.device)
        self.assertLess(r.spec.height, 1000)
        self.assertGreater(r.spec.height, r.spec.width)
        # Unless the size of the window is up to the user
        self.assertIsNotNone(self.runner(2560, 1600, zoom=50).rotate())


if __name__ == "__main__":
    unittest.main()
