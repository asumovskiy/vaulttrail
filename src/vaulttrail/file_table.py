"""Render only visible rows, even when a manifest contains thousands of entries."""

from html import escape
from pathlib import PurePosixPath

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QColor

from .models import Difference, Entry, Manifest
from .widgets import human, icon

CHANGES = {"added": "Добавлен", "modified": "Изменён", "removed": "Удалён", "metadata": "Атрибуты"}
COLORS = {"added": "#1d7351", "modified": "#a15c0a", "removed": "#aa4134", "metadata": "#526993"}
ICONS = {".csv": "data", ".bin": "binary", ".json": "binary"}
TINT = {"folder": "#b57f33", "binary": "#5477a4", "file": "#657c72", "data": "#248362"}
ROOT_INDEX = QModelIndex()


class FileTable(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self._rows: tuple[Entry | Difference, ...] = ()
        self._visible: list[int] | None = None
        self._diff = False

    def load(
        self, manifest: Manifest | None, changes: tuple[Difference, ...] | None = None
    ) -> None:
        self.beginResetModel()
        self._diff = changes is not None
        self._rows = changes if changes is not None else (manifest.entries if manifest else ())
        self._visible = None
        self.endResetModel()
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 2)

    def filter_paths(self, query: str) -> None:
        key = query.casefold()
        self.beginResetModel()
        self._visible = (
            [i for i, r in enumerate(self._rows) if key in r.path.casefold()] if key else None
        )
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = ROOT_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._rows) if self._visible is None else len(self._visible)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = ROOT_INDEX) -> int:
        return 0 if parent.isValid() else 3

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> str | None:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return ("Путь", "Изменение" if self._diff else "Тип", "Размер")[section]
        return None

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> object:
        if not index.isValid() or index.row() >= self.rowCount():
            return None
        item = self._rows[self._visible[index.row()] if self._visible is not None else index.row()]
        column = index.column()
        folder = item.kind == "directory"
        if role == Qt.ItemDataRole.UserRole:
            return None if isinstance(item, Difference) and item.after is None else item.path
        if role == Qt.ItemDataRole.ToolTipRole:
            details = escape(item.path)
            if isinstance(item, Entry) and item.sha256:
                details += "<br>SHA-256: " + item.sha256
            elif isinstance(item, Difference):
                before = human(item.before) if item.before is not None else "—"
                after = human(item.after) if item.after is not None else "—"
                details += f"<br>{before} → {after}"
            return "<qt>" + details + "</qt>"
        if column == 0 and role == Qt.ItemDataRole.DecorationRole:
            image = (
                "folder" if folder else ICONS.get(PurePosixPath(item.path).suffix.lower(), "file")
            )
            return icon(image, TINT[image])
        if column == 1 and role == Qt.ItemDataRole.ForegroundRole and isinstance(item, Difference):
            return QColor(COLORS[item.change])
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if column == 0:
            return "  " + item.path
        if column == 1:
            if isinstance(item, Difference):
                return CHANGES[item.change]
            return (
                "Папка"
                if folder
                else PurePosixPath(item.path).suffix.removeprefix(".").upper() or "Файл"
            )
        if folder:
            return ""
        if isinstance(item, Difference):
            return human(item.after) if item.after is not None else "—"
        return human(item.size)
