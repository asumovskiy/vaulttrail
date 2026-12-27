"""Qt desktop browser for local VaultTrail repositories."""

import argparse
import sys
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import (
    QMetaObject,
    QSize,
    QSortFilterProxyModel,
    QStandardPaths,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QProgressBar,
    QStackedWidget,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from vaulttrail.dialogs import ConfirmPrune, Destination, NewSnapshot, Passphrase, Retention
from vaulttrail.file_table import SORT_ROLE, FileTable
from vaulttrail.models import Snapshot
from vaulttrail.source import Progress
from vaulttrail.widgets import (
    ASSETS,
    SnapshotRow,
    StorageInfo,
    button,
    glyph,
    human,
    icon,
    label,
    panel,
    row,
)
from vaulttrail.worker import View, Worker

BUSY = {
    "open": "Открываю хранилище",
    "demo": "Готовлю демонстрационные данные",
    "create": "Создаю хранилище",
    "view": "Загружаю снимок",
    "lock": "Закрываю хранилище",
    "verify": "Проверяю целостность",
    "backup": "Создаю снимок",
    "restore": "Восстанавливаю файлы",
    "replica": "Копирую и проверяю хранилище",
    "pin": "Обновляю отметку",
    "plan": "Рассчитываю очистку",
    "prune": "Проверяю и удаляю старые версии",
    "compact": "Уменьшаю размер базы",
    "password": "Меняю парольную фразу",
}


class Window(QMainWindow):
    request = Signal(str, object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("VaultTrail")
        self.setWindowIcon(icon("logo"))
        self.resize(1160, 825)
        self.setMinimumSize(940, 660)
        self.view: View | None = None
        self.selected: Snapshot | None = None
        self.demo = False
        self.source: Path | None = None
        self.busy = ""
        self.cancel = Event()
        self.worker_thread = QThread(self)
        self.worker = Worker(self.cancel)
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.finished.connect(self.worker.deleteLater)
        self.request.connect(self.worker.perform)
        self.worker.done.connect(self.complete)
        self.worker.failed.connect(self.failed)
        self.worker.progress.connect(self.progress)
        self._build()
        self._welcome()
        self.worker_thread.start()

    def _build(self) -> None:
        canvas = QWidget()
        canvas.setObjectName("canvas")
        self.setCentralWidget(canvas)
        layout = QVBoxLayout(canvas)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QFrame()
        bar.setObjectName("top")
        bar.setFixedHeight(54)
        self.filename = label("", "strong")
        self.filename.setMaximumWidth(230)
        self.filename.setMinimumWidth(0)
        self.badge = label("(пример)", "muted")
        self.badge.setFixedHeight(26)
        self.divider = QFrame()
        self.divider.setObjectName("separator")
        self.divider.setFixedHeight(26)
        self.new_button = button(" Новый снимок", self.new_snapshot, "", "plus")
        self.verify_button = button(" Проверить", self.verify, "", "verify")
        self.more = QToolButton()
        self.more.setIcon(icon("more"))
        self.more.setIconSize(QSize(20, 20))
        self.more.setFixedSize(34, 32)
        self.more.setAccessibleName("Операции с хранилищем")
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more.setToolTip("Операции с хранилищем")
        self.menu = QMenu(self.more)
        self.menu.addAction(icon("reload"), "Обновить", self.refresh)
        self.menu.addAction(icon("copy"), "Создать проверенную копию", self.replica)
        self.menu.addAction(icon("archive"), "Настроить очистку", self.retention)
        self.menu.addAction("Уменьшить размер базы", self.compact)
        self.password_action = self.menu.addAction("Сменить парольную фразу", self.rotate)
        self.menu.addSeparator()
        self.menu.addAction(icon("lock"), "Закрыть хранилище", self.lock)
        self.more.setMenu(self.menu)
        top = row(
            glyph("logo", 25),
            label("VaultTrail", "brand"),
            self.divider,
            self.filename,
            self.badge,
            None,
            self.new_button,
            self.verify_button,
            self.more,
            gap=9,
        )
        top.setContentsMargins(14, 0, 14, 0)
        bar.setLayout(top)
        layout.addWidget(bar)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._start_page())
        self.stack.addWidget(self._browser())
        layout.addWidget(self.stack, 1)
        footer = QWidget()
        self.indicator = glyph("check", 17)
        self.status = label("", "status")
        self.status.setMinimumWidth(0)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(158)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.hide()
        self.stop_button = button("Отмена", self.stop, "flat")
        self.stop_button.hide()
        self.hint = label("Локальное хранилище", "tiny")
        bottom = row(
            self.indicator, self.status, None, self.progress_bar, self.stop_button, self.hint, gap=7
        )
        bottom.setContentsMargins(14, 0, 14, 0)
        footer.setFixedHeight(35)
        footer.setLayout(bottom)
        layout.addWidget(footer)

    def _start_page(self) -> QWidget:
        start = QWidget()
        outer = QVBoxLayout(start)
        outer.setContentsMargins(60, 18, 60, 18)
        outer.addStretch()
        box, body = panel((28, 26, 28, 26), 12)
        box.setFixedWidth(550)
        body.addWidget(label("Хранилище резервных копий", "h1"))
        info = label(
            "Откройте файл .vault или создайте хранилище для снимков папки. "
            "Для доступа к снимкам понадобится парольная фраза.",
            "muted",
        )
        info.setWordWrap(True)
        body.addWidget(info)
        body.addSpacing(6)
        body.addLayout(
            row(
                button(" Открыть файл…", self.open_file, "primary", "folder"),
                button(" Создать хранилище…", self.create_file, "", "plus"),
                None,
            )
        )
        body.addSpacing(10)
        body.addLayout(
            row(button("Открыть пример с четырьмя снимками", self.start_demo, "flat"), None)
        )
        outer.addWidget(box, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch()
        return start

    def _browser(self) -> QWidget:
        browser = QWidget()
        layout = QVBoxLayout(browser)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        split = QHBoxLayout()
        split.setSpacing(0)
        sidebar, side = panel((0, 14, 0, 0), 10)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(276)
        self.counter = label("0", "count")
        header = row(label("История снимков", "h2"), None, self.counter)
        header.setContentsMargins(16, 0, 16, 0)
        side.addLayout(header)
        self.snapshots = QListWidget()
        self.snapshots.setAccessibleName("История снимков")
        self.snapshots.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.snapshots.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.snapshots.currentRowChanged.connect(self.choose_snapshot)
        side.addWidget(self.snapshots, 1)
        self.storage = StorageInfo()
        side.addWidget(self.storage)
        split.addWidget(sidebar)
        panel_widget, content = panel((18, 11, 18, 14), 8)
        panel_widget.setObjectName("contents")
        self.heading = label("", "h2")
        self.heading.setMinimumWidth(0)
        self.pin_button = button("Закрепить", self.toggle_pin, "flat", "pin")
        content.addLayout(row(self.heading, None, self.pin_button))
        self.detail = label("", "muted")
        content.addWidget(self.detail)
        self.files_tab = button("Файлы", self.show_files, "tab")
        self.diff_tab = button("Изменения", self.show_diff, "tab")
        for tab in (self.files_tab, self.diff_tab):
            tab.setCheckable(True)
        self.files_tab.setChecked(True)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Поиск в снимке")
        self.search.setPlaceholderText("Найти файл или папку")
        self.search.setMaximumWidth(238)
        self.search.textChanged.connect(self.filter_rows)
        self.baseline = QComboBox()
        self.baseline.setMaximumWidth(267)
        self.baseline.setToolTip("Сравнить выбранную версию с другой")
        self.baseline.currentIndexChanged.connect(self.choose_baseline)
        self.baseline.hide()
        content.addLayout(
            row(self.files_tab, self.diff_tab, None, self.search, self.baseline, gap=2)
        )
        self.table = QTableView()
        self.model = FileTable()
        self.sorted_files = QSortFilterProxyModel(self.table)
        self.sorted_files.setSourceModel(self.model)
        self.sorted_files.setSortRole(SORT_ROLE)
        self.table.setModel(self.sorted_files)
        self.table.horizontalHeader().setSortIndicatorClearable(True)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.table.setSortingEnabled(True)
        self.table.setAccessibleName("Содержимое снимка")
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setIconSize(QSize(17, 17))
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 116)
        self.table.setColumnWidth(3, 108)
        self.table.selectionModel().selectionChanged.connect(self.selection)
        self.table.doubleClicked.connect(self.restore_selected)
        self.empty = label("", "muted")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        content.addWidget(self.table, 1)
        content.addWidget(self.empty, 1)
        self.file_count = label("", "tiny")
        self.single_button = button("Восстановить выбранное…", self.restore_selected)
        self.restore_button = button(" Восстановить всё…", self.restore_all, "", "restore")
        content.addLayout(
            row(self.file_count, None, self.single_button, self.restore_button, gap=8)
        )
        split.addWidget(panel_widget, 1)
        layout.addLayout(split, 1)
        return browser

    def _welcome(self) -> None:
        self.stack.setCurrentIndex(0)
        self.view = None
        self.selected = None
        self.demo = False
        self.source = None
        self.setWindowTitle("VaultTrail")
        self.snapshots.clear()
        self.model.load(None)
        self.baseline.clear()
        self.search.clear()
        self.heading.clear()
        self.heading.setToolTip("")
        self.detail.clear()
        self.filename.clear()
        self.filename.setToolTip("")
        for control in (
            self.badge,
            self.divider,
            self.filename,
            self.new_button,
            self.verify_button,
            self.more,
        ):
            control.hide()
        self.hint.setText("VaultTrail  0.1")
        self.hint.setToolTip("")
        self.notice("Хранилище закрыто")

    def notice(self, message: str, error: bool = False) -> None:
        self.indicator.setVisible(not error)
        self.status.setObjectName("error" if error else "status")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setToolTip(message)
        self.status.setText(
            self.status.fontMetrics().elidedText(
                message, Qt.TextElideMode.ElideMiddle, self.width() - 400
            )
        )

    def submit(self, operation: str, **options: object) -> None:
        if self.busy:
            return
        self.busy = operation
        self.cancel.clear()
        if self.selected:
            options.setdefault("selected", self.selected.id)
        if self.view:
            options.setdefault("previous", self.view.previous)
        self.stack.setEnabled(False)
        for control in (self.verify_button, self.new_button, self.more):
            control.setEnabled(False)
        self.notice(BUSY[operation] + "…")
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(operation != "view")
        self.stop_button.setEnabled(True)
        self.stop_button.setVisible(
            operation in ("verify", "backup", "plan", "prune", "restore", "replica")
        )
        self.request.emit(operation, options)

    def stop(self) -> None:
        self.cancel.set()
        self.stop_button.setEnabled(False)
        self.notice("Отменяю операцию…")

    @Slot(object)
    def progress(self, progress: Progress) -> None:
        if not self.busy or self.cancel.is_set():
            return
        if progress.total:
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(int(progress.processed * 1000 / progress.total))
        caption = "Сверяю записанные файлы" if progress.operation == "readback" else BUSY[self.busy]
        self.notice(f"{caption}: {progress.path}")

    def _ready(self) -> None:
        self.busy = ""
        self.stack.setEnabled(True)
        for control in (self.verify_button, self.new_button, self.more):
            control.setEnabled(True)
        self.stop_button.hide()
        self.progress_bar.hide()

    @Slot(str)
    def failed(self, message: str) -> None:
        self._ready()
        if self.view:
            self.show_view(self.view)
        self.notice(message, True)

    @Slot(str, object)
    def complete(self, operation: str, view: View | None) -> None:
        self._ready()
        if view is None:
            self._welcome()
            return
        if operation in ("create", "open", "demo"):
            self.demo = operation == "demo"
            self.source = view.path.parent / "Field-notes" if self.demo else None
            self.files_tab.setChecked(True)
            self.diff_tab.setChecked(False)
        self.show_view(view)
        result = view.result
        if operation == "plan":
            if not result.remove:
                self.notice("Все снимки подходят под условия хранения. Удалять нечего.")
            else:
                confirm = ConfirmPrune(self, result, view.summary)
                if confirm.exec() == QDialog.DialogCode.Accepted:
                    self.submit("prune", plan=result)
                else:
                    self.notice("Очистка отменена")
                confirm.deleteLater()
        elif operation == "verify":
            self.notice(
                f"Целостность подтверждена. Снимков: {result.snapshots}, файлов: {result.files}, проверено {human(result.bytes_read)}."
            )
        elif operation == "restore":
            self.notice("Файлы восстановлены: " + result.destination)
        elif operation == "backup":
            self.notice(
                f"Создан снимок. Новых блоков: {result.new_chunks}, записано {human(result.new_bytes)}."
            )
        elif operation == "prune":
            self.notice(
                f"Удалено снимков: {len(result.remove)}. Освобождено {human(result.reclaim_bytes)} внутри файла."
            )
        elif operation == "compact":
            self.notice("Размер файла после сжатия базы: " + human(result))
        elif operation == "password":
            self.notice("Парольная фраза изменена.")
        elif operation == "replica":
            self.notice(
                f"Копия проверена. В ней {result.snapshots} снимков и {result.files} файлов."
            )
        elif view.problem:
            self.notice("Снимок повреждён. Выберите другую версию.", True)
        elif self.demo:
            self.notice("Пароль демо известен всем. Для своих файлов создайте отдельное хранилище.")
        else:
            self.notice("Хранилище открыто")

    def show_view(self, view: View) -> None:
        self.view = view
        self.stack.setCurrentIndex(1)
        self.filename.setText(
            self.filename.fontMetrics().elidedText(
                view.path.name, Qt.TextElideMode.ElideMiddle, 222
            )
        )
        self.filename.setToolTip(str(view.path))
        self.setWindowTitle(view.path.name + " · VaultTrail")
        for control in (
            self.divider,
            self.filename,
            self.new_button,
            self.verify_button,
            self.more,
        ):
            control.show()
        self.badge.setVisible(self.demo)
        self.password_action.setEnabled(not self.demo)
        self.storage.show_summary(view.summary)
        self.counter.setText(str(len(view.summary.snapshots)))
        self.hint.setText("Каталог  " + view.summary.anchor[:12])
        self.hint.setToolTip(view.summary.anchor)
        self.selected = None
        self.snapshots.blockSignals(True)
        self.baseline.blockSignals(True)
        self.snapshots.clear()
        self.baseline.clear()
        for i, snap in enumerate(reversed(view.summary.snapshots)):
            item = QListWidgetItem()
            item.setSizeHint(QSize(228, 61))
            item.setToolTip(f"{snap.label}\n{snap.id}")
            item.setData(Qt.ItemDataRole.UserRole, snap.id)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, snap.label)
            self.snapshots.addItem(item)
            self.snapshots.setItemWidget(item, SnapshotRow(snap))
            if view.selected == snap.id:
                self.selected = snap
                self.snapshots.setCurrentRow(i)
            else:
                self.baseline.addItem(f"{snap.label} · {snap.id[:8]}", snap.id)
        self.baseline.setCurrentIndex(self.baseline.findData(view.previous))
        self.snapshots.blockSignals(False)
        self.baseline.blockSignals(False)
        self.pin_button.setVisible(self.selected is not None)
        self.restore_button.setEnabled(view.manifest is not None)
        self.diff_tab.setEnabled(len(view.summary.snapshots) > 1 and view.manifest is not None)
        if self.selected:
            snap = self.selected
            self.heading.setText(
                self.heading.fontMetrics().elidedText(snap.label, Qt.TextElideMode.ElideRight, 410)
            )
            self.heading.setToolTip(snap.id)
            self.pin_button.setText("Открепить" if snap.pinned else "Закрепить")
            self.pin_button.setToolTip("При очистке закреплённые снимки остаются в хранилище")
            self.detail.setText(
                f"Файлов: {snap.files}    ·    {human(snap.logical_bytes)}    ·    Новых блоков: {snap.new_chunks}    ·    Записано: {human(snap.new_bytes)}"
            )
        else:
            self.heading.setText("Первый снимок")
            self.detail.setText("Добавьте папку в новое хранилище.")
        if self.diff_tab.isChecked() and self.diff_tab.isEnabled():
            self.show_diff()
        else:
            self.show_files()

    def show_files(self) -> None:
        self.diff_tab.setChecked(False)
        self.files_tab.setChecked(True)
        self.search.show()
        self.baseline.hide()
        self.populate_table()

    def show_diff(self) -> None:
        self.files_tab.setChecked(False)
        self.diff_tab.setChecked(True)
        self.search.hide()
        self.baseline.show()
        self.populate_table()

    def populate_table(self) -> None:
        diff = self.diff_tab.isChecked()
        self.table.setColumnWidth(2, 108 if diff else 160)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        if self.view:
            self.model.load(self.view.manifest, self.view.differences if diff else None)
        self.filter_rows("")

    @Slot(str)
    def filter_rows(self, query: str) -> None:
        self.model.filter_paths(query)
        count = self.model.rowCount()
        self.file_count.setText(f"Показано: {count}")
        self.table.setVisible(count > 0)
        self.empty.setVisible(count == 0)
        if not count:
            problem = self.view.problem if self.view else ""
            if self.view and self.diff_tab.isChecked():
                problem = problem or self.view.comparison_problem
            self.empty.setText(
                problem
                or (
                    "Нет совпадений"
                    if query
                    else ("Нет изменений" if self.diff_tab.isChecked() else "Здесь пока нет файлов")
                )
            )
        self.selection()

    def current_path(self) -> str | None:
        items = self.table.selectionModel().selectedRows()
        if not items:
            return None
        value = items[0].data(Qt.ItemDataRole.UserRole)
        return str(value) if value else None

    def selection(self) -> None:
        self.single_button.setEnabled(self.current_path() is not None)
        self.single_button.setToolTip("Восстановить выбранный файл или папку")

    @Slot(int)
    def choose_snapshot(self, index: int) -> None:
        if index >= 0 and self.view and not self.busy:
            item = self.snapshots.item(index)
            self.submit("view", selected=item.data(Qt.ItemDataRole.UserRole), previous=None)

    @Slot(int)
    def choose_baseline(self, index: int) -> None:
        if index >= 0 and self.view and not self.busy:
            self.submit("view", previous=self.baseline.itemData(index))

    def start_demo(self) -> None:
        parent = Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
        )
        self.submit("demo", path=parent / "Samples" / uuid4().hex[:12])

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть хранилище", "", "VaultTrail (*.vault);;Все файлы (*)"
        )
        if path:
            self.unlock(Path(path))

    def create_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Создать новое хранилище", "Archive.vault", "VaultTrail (*.vault)"
        )
        if path:
            self.unlock(Path(path), create=True)

    def unlock(self, path: Path, create: bool = False) -> None:
        password = Passphrase(self, path, create=create).ask()
        if password:
            self.submit("create" if create else "open", path=path, password=password)

    def new_snapshot(self) -> None:
        form = NewSnapshot(self, self.source, demo=self.demo)
        if form.exec() == QDialog.DialogCode.Accepted:
            self.source = Path(form.source.text())
            self.submit("backup", source=self.source, label=form.name.text())
        form.deleteLater()

    def restore_all(self) -> None:
        self._restore(None)

    def restore_selected(self) -> None:
        path = self.current_path()
        if path:
            self._restore(path)

    def _restore(self, subtree: str | None) -> None:
        if not self.view or not self.selected:
            return
        form = Destination(self, self.view.path.parent, self.selected.id, subtree)
        if form.exec() == QDialog.DialogCode.Accepted:
            self.submit("restore", target=form.target(), subtree=subtree)
        form.deleteLater()

    def toggle_pin(self) -> None:
        if self.selected:
            self.submit("pin", pinned=not self.selected.pinned)

    def verify(self) -> None:
        self.submit("verify")

    def refresh(self) -> None:
        self.submit("view")

    def compact(self) -> None:
        self.submit("compact")

    def lock(self) -> None:
        self.submit("lock")

    def replica(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Куда сохранить копию", "Replica.vault", "VaultTrail (*.vault)"
        )
        if path:
            self.submit("replica", target=Path(path))

    def rotate(self) -> None:
        if self.view:
            phrase = Passphrase(self, self.view.path, rotation=True).ask()
            if phrase:
                self.submit("password", password=phrase)

    def retention(self) -> None:
        form = Retention(self)
        if form.exec() == QDialog.DialogCode.Accepted:
            self.submit("plan", policy=form.policy())
        form.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.busy:
            self.stop()
            self.notice("Дождитесь завершения операции, затем закройте окно ещё раз.")
            event.ignore()
            return
        if self.worker_thread.isRunning():
            QMetaObject.invokeMethod(
                self.worker, "lock", Qt.ConnectionType.BlockingQueuedConnection
            )
            self.worker_thread.quit()
            self.worker_thread.wait()
        event.accept()


def application() -> QApplication:
    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else QApplication([sys.argv[0]])
    app.setApplicationName("VaultTrail")
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI" if sys.platform == "win32" else "DejaVu Sans", 10))
    app.setStyleSheet((ASSETS / "theme.qss").read_text(encoding="utf-8"))
    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="Open VaultTrail Desktop")
    parser.add_argument("--demo", action="store_true", help="start with fresh synthetic files")
    args = parser.parse_args()
    app = application()
    window = Window()
    window.show()
    if args.demo:
        QTimer.singleShot(0, window.start_demo)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
