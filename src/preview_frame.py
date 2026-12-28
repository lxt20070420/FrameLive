"""Shared Qt preview geometry, independent of the selected network."""
from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QColor

from detector import CENTER_SIZE, native_region, center_padding


def draw_preview(painter, widget, image):
    """Draw a native patch or the centre of a full still. Return its content rect."""
    side = min(CENTER_SIZE, widget.width(), widget.height())
    scale = side / CENTER_SIZE
    left = (widget.width() - side) // 2
    top = (widget.height() - side) // 2
    x, y, w, h = native_region(image.width(), image.height())
    if w < CENTER_SIZE or h < CENTER_SIZE:
        painter.fillRect(QRectF(left, top, side, side), QColor(114, 114, 114))
        pad_x, pad_y = center_padding(w, h)
        left += pad_x * scale
        top += pad_y * scale
    content = QRectF(left, top, w * scale, h * scale)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, side < CENTER_SIZE)
    painter.drawImage(content, image, QRectF(x, y, w, h))
    return content, scale
