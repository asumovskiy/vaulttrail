"""Shared Qt widgets for the vault browser."""

from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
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
def icon(name: str, color: str = "#445363") -> QIcon:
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


def glyph(name: str, size: int = 18, color: str = "#445363") -> QLabel:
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
        result.setIcon(icon(image))
        result.setIconSize(QSize(16, 16))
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


class StorageInfo(QFrame):
    """Compare the stored blocks with file sizes across all snapshots."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("storage")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 13, 16, 12)
        layout.setSpacing(6)
        self.savings = label("", "strong")
        layout.addWidget(self.savings)
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.meter.setRange(0, 1000)
        self.meter.setAccessibleName("Экономия места на блоках")
        layout.addWidget(self.meter)
        self.values = []
        for name in ("Все снимки", "Данные блоков", "Уникальных блоков", "Файл на диске"):
            value = label("", "value")
            self.values.append(value)
            layout.addLayout(row(label(name, "muted"), None, value))
        layout.addSpacing(3)
        layout.addLayout(row(glyph("lock", 14), label("AES-256-GCM  /  Argon2id", "tiny"), None))
        self.setToolTip(
            "Экономия рассчитана по объёму зашифрованных блоков относительно всех снимков. "
            "На диске также хранятся каталог, манифесты и свободные страницы SQLite."
        )

    def show_summary(self, summary: Summary) -> None:
        logical = summary.logical_bytes
        stored = summary.stored_bytes
        ratio = stored / logical if logical else 0
        self.meter.setValue(max(0, round(1000 * (1 - ratio))) if logical else 0)
        caption = "Нет данных"
        if logical:
            change = "Экономия" if ratio <= 1 else "Накладные расходы"
            caption = f"{change} {abs(1 - ratio):.1%}".replace(".", ",")
        self.savings.setText(caption)
        self.values[0].setText(human(logical))
        self.values[1].setText(human(stored))
        self.values[2].setText(str(summary.unique_chunks))
        self.values[3].setText(human(summary.file_bytes))


class SnapshotRow(QWidget):
    def __init__(self, snapshot: Snapshot) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 7, 14, 7)
        layout.setSpacing(3)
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
