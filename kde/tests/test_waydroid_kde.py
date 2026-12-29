# SPDX-License-Identifier: GPL-3.0-or-later
# Run with: python3 -m unittest discover -s kde/tests
import math
import os
import socket
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))

from waydroid_kde import devices, proxy  # noqa: E402
from waydroid_kde.proxy import message, string, u32  # noqa: E402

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
                    message(13, 7, u32(438, 973)), message(13, 8, u32(438, 973)),
                    message(13, 2, string(SPEC.title)), message(13, 3, string("waydroid-kde")),
                    message(2, 0, u32(9) + string(proxy.DECORATION) + u32(1, 4)),
                    message(4, 1, u32(3, 13)), message(3, 1, u32(2)))

        # The compositor's size is replaced, events of our own objects are hidden, and close is reported
        server.sendall(message(3, 0, u32(2)) + message(13, 1) + message(13, 0, u32(1920, 1080, 0)))
        self.expect(client, message(13, 0, u32(438, 973, 0)))
        self.assertEqual(self.closed, [1])

        client.sendall(message(13, 0))
        self.expect(server, message(3, 0), message(13, 0))
        # The freed decoration id is used again for the next window
        server.sendall(message(1, 1, u32(3)) + message(1, 1, u32(13)))
        self.expect(client, message(1, 1, u32(13)))
        # The window of an app keeps its title and icon, and closing it is up to Android
        title, app_id = message(13, 2, string("Clock")), message(13, 3, string("waydroid.com.android.deskclock"))
        app_window = [get_toplevel, message(13, 7, u32(438, 973)), message(13, 8, u32(438, 973)), title, app_id]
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


if __name__ == "__main__":
    unittest.main()
