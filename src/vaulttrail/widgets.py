"""Shared Qt widgets for the vault browser."""

from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPaintEvent, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .models import Snapshot, Summary

ASSETS = Path(__file__).with_name("assets")
GLYPHS = {
    "plus": "M12 4v16M4 12h16",
    "verify": "M12 2l8 3v6c0 5-3 8-8 11-5-3-8-6-8-11V5zM8 11l3 3 5-6",
    "restore": "M12 3v12m-5-5 5 5 5-5M4 14v6h16v-6",
    "lock": "M5 10h14v11H5zm3 0V7a4 4 0 0 1 8 0v3m-4 4v3",
    "folder": "M3 5h7l2 2h9v13H3zM3 10h18",
    "file": "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h6",
    "data": "M4 3h16v18H4zM4 9h16M4 15h16M10 9v12",
    "binary": "M8 6l-5 6 5 6m8-12 5 6-5 6m-2-14-4 16",
    "pin": "M8 3h8m-7 0v6l-4 5h14l-4-5V3M12 14v7",
    "clock": "M12 3a9 9 0 1 1-.1 0M12 7v5l3 2",
    "archive": "M3 4h18v5H3zM5 9v11h14V9m-10 4h6",
    "check": "m5 12 4.5 4.5L19 7",
    "reload": "M4 11a8 8 0 1 1 2 6M4 5v6h6",
    "copy": "M8 8h12v13H8zM4 16V3h11v2",
    "more": "M5 12h.1m6.9 0h.1m6.9 0h.1",
}


@lru_cache(maxsize=48)
def icon(name: str, color: str = "#246b59") -> QIcon:
    if name == "logo":
        return QIcon(str(ASSETS / "logo.svg"))
    width = "3.8" if name == "more" else "1.85"
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{GLYPHS[name]}" '
        f'fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
        'stroke-linejoin="round"/></svg>'
    )
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


def human(size: int) -> str:
    value = float(size)
    for suffix in ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ"):
        if value < 1024 or suffix == "ТиБ":
            digits = 0 if suffix == "Б" or value.is_integer() else 1
            return f"{value:.{digits}f} {suffix}".replace(".", ",")
        value /= 1024
    raise AssertionError(size)


def label(text: str, style: str = "") -> QLabel:
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setObjectName(style)
    return widget


def glyph(name: str, size: int = 18, color: str = "#246b59") -> QLabel:
    item = label("")
    item.setFixedSize(size, size)
    item.setPixmap(icon(name, color).pixmap(size, size))
    return item


def button(
    text: str, callback: Callable[[], None], style: str = "", image: str = ""
) -> QPushButton:
    result = QPushButton(text)
    result.setObjectName(style)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    if image:
        result.setIcon(icon(image, "#ffffff" if style == "primary" else "#236b58"))
        result.setIconSize(QSize(18, 18))
    result.clicked.connect(callback)
    result.setAutoDefault(False)
    return result


def row(*items: QWidget | None, gap: int = 10) -> QHBoxLayout:
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return layout


def panel(
    margins: tuple[int, int, int, int] = (18, 18, 18, 18), gap: int = 12
) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("panel")
    box = QVBoxLayout(frame)
    box.setContentsMargins(*margins)
    box.setSpacing(gap)
    return frame, box


class Landscape(QFrame):
    def __init__(self, *, welcome: bool = False) -> None:
        super().__init__()
        self.art = QSvgRenderer(str(ASSETS / "ridge.svg"), self)
        self.setFixedHeight(150)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 16, 25, 18)
        layout.setSpacing(8)
        if welcome:
            layout.addStretch()
            layout.addWidget(label("Зашифрованные копии", "h1"))
            layout.addWidget(label("Версии папок на вашем компьютере", "metric"))
            layout.addStretch()
            return
        self.message = label("Локальное хранилище", "eyebrow")
        layout.addLayout(row(glyph("lock", 16), self.message, None, gap=6))
        metrics = QHBoxLayout()
        metrics.setSpacing(32)
        self.numbers = []
        for name in ("Все версии", "В хранилище", "Экономия места"):
            box = QVBoxLayout()
            box.setSpacing(1)
            value = label("0", "number")
            box.addWidget(value)
            box.addWidget(label(name, "metric"))
            self.numbers.append(value)
            metrics.addLayout(box)
        metrics.addStretch()
        layout.addLayout(metrics)
        self.caption = label("", "metric")
        layout.addWidget(self.caption)

    def show_summary(self, summary: Summary) -> None:
        logical = summary.logical_bytes
        ratio = 100 * (1 - summary.stored_bytes / logical) if logical else 0
        self.numbers[0].setText(human(logical))
        self.numbers[1].setText(human(summary.stored_bytes))
        self.numbers[2].setText(f"{ratio:.1f} %".replace(".", ","))
        self.message.setText("AES-256-GCM   /   Argon2id")
        self.caption.setText(
            f"Уникальных блоков: {summary.unique_chunks}     ·     Файл на диске: {human(summary.file_bytes)}"
        )
        self.setToolTip(
            "Экономия по размеру зашифрованных блоков относительно суммы размеров файлов всех версий. Файл SQLite дополнительно содержит каталог, манифесты и свободные страницы."
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 15, 15)
        painter.setClipPath(clip)
        painter.fillRect(bounds, QColor("#e2efe8"))
        width = min(self.width() - 260, self.height() * 3.3)
        self.art.render(painter, QRectF(self.width() - width, 0, width + 1, self.height()))
        painter.end()


class SnapshotRow(QWidget):
    def __init__(self, snapshot: Snapshot) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 9, 14, 9)
        layout.setSpacing(5)
        name = label(snapshot.label, "strong")
        name.setText(
            name.fontMetrics().elidedText(snapshot.label, Qt.TextElideMode.ElideRight, 205)
        )
        name.setMinimumWidth(0)
        name.setToolTip(snapshot.label)
        top = row(name, None)
        if snapshot.pinned:
            top.addWidget(glyph("pin", 17))
        layout.addLayout(top)
        stamp = snapshot.created.astimezone().strftime("%d.%m.%Y, %H:%M")
        layout.addLayout(
            row(label(stamp, "tiny"), None, label(human(snapshot.logical_bytes), "muted"))
        )
