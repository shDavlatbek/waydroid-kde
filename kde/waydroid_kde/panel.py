# SPDX-License-Identifier: GPL-3.0-or-later
"""
The buttons next to the screen of the device, like the ones of Android Studio.

They are drawn on a subsurface that the proxy adds to Waydroid's window, so they
are a part of it and move along. Most of them press a key on the keyboard of
Android. That only works for keys which hwcomposer accepts, which are those with a
code below 239 except KEY_POWER, and which Android's Generic.kl gives a meaning.
"""
import os
from dataclasses import dataclass

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF

from .proxy import message, u32

WIDTH = 44
BUTTON_SIZE = 40
SEPARATOR = 9
ROTATE = "rotate"
XRGB8888 = 1
MAX_BUFFERS = 6


@dataclass(frozen=True)
class Button:
    name: str
    key: int = 0  # The code of the key to press, or 0 if the proxy has to do something else
    main_only: bool = False


# None is a separator
BUTTONS = [
    Button("power", 152),  # KEY_SCREENLOCK, which Android treats like KEY_POWER
    Button("volume-up", 115),
    Button("volume-down", 114),
    Button("mute", 113),
    None,
    Button(ROTATE),
    Button("screenshot", 99),  # KEY_SYSRQ
    None,
    Button("back", 158),
    # Would close the window if it is that of a single app
    Button("home", 172, main_only=True),
    Button("notifications", 204),
]


def draw_icon(painter, name):
    """Draws in an area of 24x24"""
    def line(*points):
        painter.drawPolyline(QPolygonF([QPointF(*p) for p in points]))

    def fill(*points):
        path = QPainterPath()
        path.addPolygon(QPolygonF([QPointF(*p) for p in points]))
        path.closeSubpath()
        painter.fillPath(path, painter.pen().color())

    if name == "power":
        painter.drawArc(QRectF(5, 5.5, 14, 14), 125 * 16, 290 * 16)
        line((12, 3), (12, 11))
    elif name in ("volume-up", "volume-down", "mute"):
        fill((2.5, 9), (6, 9), (11, 5), (11, 19), (6, 15), (2.5, 15))
        if name == "mute":
            line((15, 9), (21, 15))
            line((21, 9), (15, 15))
        else:
            line((14.5, 12), (21.5, 12))
            if name == "volume-up":
                line((18, 8.5), (18, 15.5))
    elif name == ROTATE:
        painter.drawArc(QRectF(5, 5, 14, 14), 45 * 16, 285 * 16)
        fill((20.5, 3), (20.5, 10.5), (13, 10.5))
    elif name == "screenshot":
        painter.drawRoundedRect(QRectF(3, 7, 18, 12.5), 2, 2)
        line((8, 7), (9.5, 4.5), (14.5, 4.5), (16, 7))
        painter.drawEllipse(QPointF(12, 13), 3.5, 3.5)
    elif name == "back":
        painter.drawPolygon(QPolygonF([QPointF(17, 5), QPointF(6, 12), QPointF(17, 19)]))
    elif name == "home":
        painter.drawEllipse(QPointF(12, 12), 7, 7)
    elif name == "notifications":
        bell = QPainterPath(QPointF(4.5, 17))
        bell.lineTo(6.5, 14.5)
        bell.lineTo(6.5, 10.5)
        bell.cubicTo(6.5, 3, 17.5, 3, 17.5, 10.5)
        bell.lineTo(17.5, 14.5)
        bell.lineTo(19.5, 17)
        bell.closeSubpath()
        painter.drawPath(bell)
        line((10.5, 20), (13.5, 20))


class Panel:
    """What the buttons look like. Colors are those of the desktop's theme."""
    width = WIDTH
    IDS = 7  # Object ids needed for a PanelSurface

    def __init__(self, background, foreground, highlight):
        self.background = QColor(background)
        self.foreground = QColor(foreground)
        self.highlight = QColor(highlight)

    def attach(self, connection, window):
        return PanelSurface(self, connection, window)

    @staticmethod
    def layout(height, is_main):
        """A list of buttons with their area. They shrink if the window is too low for them."""
        items = [b for b in BUTTONS if b is None or is_main or not b.main_only]
        gaps = items.count(None)
        size = min(BUTTON_SIZE, (height - 4 - gaps * SEPARATOR) / (len(items) - gaps))
        result, y = [], 2.0
        for item in items:
            if item:
                result.append((item, QRectF((WIDTH - size) / 2, y, size, size)))
            y += size if item else SEPARATOR
        return result

    def paint(self, height, scale, is_main, hovered=None, pressed=None):
        """Returns the size in pixels, and the pixels as XRGB"""
        image = QImage(round(WIDTH * scale), max(1, round(height * scale)), QImage.Format.Format_RGB32)
        image.fill(self.background)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(image.width() / WIDTH, image.height() / height)
        faint = QColor(self.foreground)
        faint.setAlphaF(0.15)
        painter.fillRect(QRectF(0, 0, 1, height), faint)

        previous = None
        for button, area in self.layout(height, is_main):
            if previous and area.top() > previous.bottom() + 1:
                painter.fillRect(QRectF(10, (previous.bottom() + area.top()) / 2, WIDTH - 20, 1), faint)
            previous = area
            if button is pressed or button is hovered:
                color = QColor(self.highlight)
                color.setAlphaF(0.6 if button is pressed else 0.25)
                path = QPainterPath()
                path.addRoundedRect(area.adjusted(2, 2, -2, -2), 5, 5)
                painter.fillPath(path, color)
            painter.save()
            painter.translate(area.center())
            painter.scale(area.width() * 0.55 / 24, area.height() * 0.55 / 24)
            painter.translate(-12, -12)
            painter.setPen(QPen(self.foreground, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                Qt.PenJoinStyle.RoundJoin))
            draw_icon(painter, button.name)
            painter.restore()
        painter.end()
        return image.width(), image.height(), image.constBits().asstring(image.sizeInBytes())


class Slot:
    """A part of the shared memory that holds one image"""
    def __init__(self, offset, size):
        self.offset = offset
        self.size = size
        self.buffer = None  # The id of the wl_buffer while the compositor uses it


class PanelSurface:
    """The buttons of one window. Everything here runs in the thread of the proxy."""
    def __init__(self, style, connection, window):
        self.style = style
        self.connection = connection
        self.is_main = window.is_main
        self.position, self.height = window.size
        self.scale = 120
        self.hovered = None
        self.pressed = None
        self.dirty = False
        self.slots = []
        self.pool_size = 0
        self.memory = os.memfd_create("waydroid-kde-panel", os.MFD_CLOEXEC)

        new_id, send, bound = connection.adopt_id, connection.send, connection.bound
        self.surface = new_id()
        send(bound["wl_compositor"], 0, u32(self.surface))
        self.subsurface = new_id()
        send(bound["wl_subcompositor"], 1, u32(self.subsurface, self.surface, window.surface))
        send(self.subsurface, 5)  # set_desync
        self.viewport = new_id()
        send(bound["wp_viewporter"], 1, u32(self.viewport, self.surface))
        self.fractional = None
        if "wp_fractional_scale_manager_v1" in bound:
            self.fractional = new_id(self.on_fractional_event)
            send(bound["wp_fractional_scale_manager_v1"], 1, u32(self.fractional, self.surface))
        self.pool = None
        self.move()

    def move(self):
        # Takes effect when Waydroid commits its window
        self.connection.send(self.subsurface, 1, u32(self.position, 0))
        self.connection.send(self.viewport, 2, u32(WIDTH, self.height))
        self.draw()

    def resize(self, width, height):
        if (width, height) != (self.position, self.height):
            self.position, self.height = width, height
            self.hovered = None  # The compositor only tells when the pointer moves again
            self.move()

    def destroy(self):
        self.release_button()
        send = self.connection.send
        for slot in self.slots:
            if slot.buffer:
                send(slot.buffer, 0)
        if self.pool:
            send(self.pool, 1)
        if self.fractional:
            send(self.fractional, 0)
        send(self.viewport, 0)
        send(self.subsurface, 0)
        send(self.surface, 0)
        # Events that the compositor has sent in the meantime are of no interest anymore
        for obj in [self.fractional, *(slot.buffer for slot in self.slots)]:
            if obj:
                self.connection.own_objects[obj] = None
        self.close()

    def close(self):
        os.close(self.memory)

    # Drawing

    def free_slot(self, size):
        for slot in self.slots:
            if not slot.buffer and slot.size >= size:
                return slot
        if len(self.slots) >= MAX_BUFFERS:
            # Can only be of use after another change of the size, start over
            self.slots = [s for s in self.slots if s.buffer]
            if len(self.slots) >= MAX_BUFFERS:
                return None
        offset = max((s.offset + s.size for s in self.slots), default=0)
        slot = Slot(offset, size)
        self.slots.append(slot)
        if offset + size > self.pool_size:
            self.pool_size = offset + size
            os.ftruncate(self.memory, self.pool_size)
            if self.pool:
                self.connection.send(self.pool, 2, u32(self.pool_size))
        return slot

    def draw(self):
        connection = self.connection
        self.dirty = True
        if len(connection.free_ids) < (1 if self.pool else 2):
            return
        width, height, pixels = self.style.paint(self.height, self.scale / 120, self.is_main, self.hovered, self.pressed)
        slot = self.free_slot(len(pixels))
        if not slot:
            return
        os.pwrite(self.memory, pixels, slot.offset)
        if not self.pool:
            self.pool = connection.adopt_id()
            connection.send(connection.bound["wl_shm"], 0, u32(self.pool, self.pool_size), fd=self.memory)
        slot.buffer = connection.adopt_id(lambda opcode, payload: self.on_release(slot))
        connection.send(self.pool, 0, u32(slot.buffer, slot.offset, width, height, width * 4, XRGB8888))
        connection.send(self.surface, 1, u32(slot.buffer, 0, 0))
        connection.send(self.surface, 2, u32(0, 0, WIDTH, self.height))
        connection.send(self.surface, 6)
        self.dirty = False

    def on_release(self, slot):
        self.connection.send(slot.buffer, 0)
        slot.buffer = None
        if self.dirty:
            self.draw()

    def on_fractional_event(self, _opcode, payload):
        scale = int.from_bytes(payload[:4], "little")
        if scale != self.scale:
            self.scale = scale
            self.draw()

    # Input, in the coordinates of the surface

    def update(self, hovered, pressed):
        if hovered is not self.hovered or pressed is not self.pressed:
            self.hovered, self.pressed = hovered, pressed
            self.draw()

    def motion(self, x, y):
        point = QPointF(x, y)
        self.update(next((b for b, area in self.style.layout(self.height, self.is_main) if area.contains(point)), None),
                    self.pressed)

    def press(self):
        self.release_button()
        button = self.hovered
        if button:
            self.update(button, button)
            if button.key:
                # Until it is released, so that Android repeats it, or sees a long press
                self.connection.send_key(button.key, True)

    def release_button(self):
        """Returns the button that was pressed, if any"""
        button = self.pressed
        if button and button.key:
            self.connection.send_key(button.key, False)
        self.pressed = None
        return button

    def release(self):
        button = self.release_button()
        self.draw()
        if button and not button.key and button is self.hovered:
            self.connection.on_button(button.name)

    def leave(self):
        if self.release_button() or self.hovered:
            self.hovered = None
            self.draw()
