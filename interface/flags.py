"""Small national flags drawn with QPainter (emoji flags don't render on
Windows and many Linux setups). Simplified, but recognisable at ~40 px."""

from PyQt5.QtCore import Qt, QPointF, QRectF
from PyQt5.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

W, H = 60, 40  # 3:2


def _stripes(p, colors, horizontal=True):
    n = len(colors)
    for i, c in enumerate(colors):
        if horizontal:
            p.fillRect(QRectF(0, i * H / n, W, H / n + 0.5), QColor(c))
        else:
            p.fillRect(QRectF(i * W / n, 0, W / n + 0.5, H), QColor(c))


def _shield(x, y, w, h):
    """Heater shield outline: flat top, rounded bottom to a point."""
    path = QPainterPath()
    path.moveTo(x, y)
    path.lineTo(x + w, y)
    path.lineTo(x + w, y + h * 0.55)
    path.quadTo(x + w, y + h * 0.9, x + w / 2, y + h)
    path.quadTo(x, y + h * 0.9, x, y + h * 0.55)
    path.closeSubpath()
    return path


def _slovakia(p):
    _stripes(p, ["#FFFFFF", "#0B4EA2", "#EE1C25"])
    x, y, w, h = 13, 8, 15, 22
    shield = _shield(x, y, w, h)
    p.setPen(QPen(QColor("white"), 1.4))
    p.setBrush(QColor("#EE1C25"))
    p.drawPath(shield)
    p.setPen(Qt.NoPen)
    # blue hills
    p.save()
    p.setClipPath(shield)
    p.setBrush(QColor("#0B4EA2"))
    p.drawEllipse(QRectF(x - 2, y + h * 0.72, w / 2 + 3, h * 0.5))
    p.drawEllipse(QRectF(x + w / 2 - 1, y + h * 0.72, w / 2 + 3, h * 0.5))
    p.drawEllipse(QRectF(x + w * 0.25, y + h * 0.64, w / 2, h * 0.5))
    p.restore()
    # white double cross
    p.setBrush(QColor("white"))
    cx = x + w / 2
    p.drawRect(QRectF(cx - 1.2, y + 2.5, 2.4, h * 0.62))
    p.drawRect(QRectF(cx - 4.5, y + 6, 9, 2))
    p.drawRect(QRectF(cx - 5.5, y + 10.5, 11, 2))


def _czech(p):
    _stripes(p, ["#FFFFFF", "#D7141A"])
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#11457E"))
    p.drawPolygon(QPolygonF([QPointF(0, 0), QPointF(W / 2, H / 2), QPointF(0, H)]))


def _hungary(p):
    _stripes(p, ["#CD2A3E", "#FFFFFF", "#436F4D"])


def _uk(p):
    p.fillRect(QRectF(0, 0, W, H), QColor("#012169"))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor("white"), 8))
    p.drawLine(QPointF(0, 0), QPointF(W, H))
    p.drawLine(QPointF(W, 0), QPointF(0, H))
    p.setPen(QPen(QColor("#C8102E"), 2.6))
    p.drawLine(QPointF(0, 0), QPointF(W, H))
    p.drawLine(QPointF(W, 0), QPointF(0, H))
    p.setPen(Qt.NoPen)
    p.fillRect(QRectF(W / 2 - 6.5, 0, 13, H), QColor("white"))
    p.fillRect(QRectF(0, H / 2 - 6.5, W, 13), QColor("white"))
    p.fillRect(QRectF(W / 2 - 4, 0, 8, H), QColor("#C8102E"))
    p.fillRect(QRectF(0, H / 2 - 4, W, 8), QColor("#C8102E"))


def _croatia(p):
    _stripes(p, ["#FF0000", "#FFFFFF", "#171796"])
    x, y, w, h = 22, 9, 16, 22
    shield = _shield(x, y, w, h)
    p.save()
    p.setClipPath(shield)
    p.fillRect(QRectF(x, y, w, h), QColor("white"))
    n = 5
    s = w / n
    for row in range(int(h / s) + 1):
        for col in range(n):
            if (row + col) % 2 == 0:
                p.fillRect(QRectF(x + col * s, y + row * s, s + 0.2, s + 0.2), QColor("#FF0000"))
    p.restore()
    p.setPen(QPen(QColor("#FF0000"), 1))
    p.setBrush(Qt.NoBrush)
    p.drawPath(shield)


def _serbia(p):
    _stripes(p, ["#C6363C", "#0C4076", "#FFFFFF"])
    x, y, w, h = 14, 8, 13, 19
    shield = _shield(x, y, w, h)
    p.setPen(QPen(QColor("#EDB92E"), 1.4))
    p.setBrush(QColor("#C6363C"))
    p.drawPath(shield)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("white"))
    cx = x + w / 2
    p.drawRect(QRectF(cx - 1.2, y + 3, 2.4, h * 0.7))
    p.drawRect(QRectF(x + 2.5, y + h * 0.38, w - 5, 2.4))
    # crown
    p.setBrush(QColor("#EDB92E"))
    p.drawRect(QRectF(x + 2, y - 4, w - 4, 3))


def _germany(p):
    _stripes(p, ["#000000", "#DD0000", "#FFCE00"])


def _ukraine(p):
    _stripes(p, ["#0057B7", "#FFD700"])


PAINTERS = {
    "sk": _slovakia,
    "cs": _czech,
    "hu": _hungary,
    "en": _uk,
    "hr": _croatia,
    "sr": _serbia,
    "de": _germany,
    "uk": _ukraine,
}


def flag_pixmap(code, scale=2):
    """Flag as a pixmap (drawn at scale x size for sharp HiDPI rendering)."""
    pixmap = QPixmap(W * scale, H * scale)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(scale, scale)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, W, H), 3, 3)
    p.setClipPath(clip)
    PAINTERS[code](p)
    p.end()
    return pixmap


def flag_icon(code):
    return QIcon(flag_pixmap(code))
