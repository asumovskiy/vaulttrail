from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .crypto import check_password
from .errors import VaultError
from .models import Plan, Policy, Summary
from .widgets import button, human, label, row


class Form(QDialog):
    def __init__(self, parent: QWidget, heading: str, description: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("VaultTrail")
        self.setMinimumWidth(465)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(24, 22, 24, 22)
        self.box.setSpacing(14)
        self.box.addWidget(label(heading, "h2"))
        info = label(description, "muted")
        info.setWordWrap(True)
        self.box.addWidget(info)
        self.message = label("", "error")
        self.message.setWordWrap(True)
        self.message.hide()

    def add_actions(self, caption: str, danger: bool = False) -> None:
        self.box.addWidget(self.message)
        confirm = button(caption, self.accept, "danger" if danger else "primary")
        confirm.setDefault(True)
        self.box.addLayout(row(None, button("Отмена", self.reject), confirm))

    def warn(self, message: str) -> None:
        self.message.setText(message)
        self.message.show()


class Passphrase(Form):
    def __init__(
        self, parent: QWidget, path: Path, *, create: bool = False, rotation: bool = False
    ):
        self.new = create or rotation
        title = (
            "Смена парольной фразы"
            if rotation
            else ("Новое хранилище" if create else "Открыть хранилище")
        )
        info = (
            "Не менее 12 символов. Без парольной фразы восстановить файлы нельзя."
            if self.new
            else "Введите парольную фразу для расшифровки каталога."
        )
        super().__init__(parent, title, info)
        self.box.addWidget(label(path.name, "strong"))
        self.phrase = QLineEdit()
        self.phrase.setEchoMode(QLineEdit.EchoMode.Password)
        self.phrase.setPlaceholderText("Парольная фраза")
        self.box.addWidget(self.phrase)
        self.again = QLineEdit()
        self.again.setEchoMode(QLineEdit.EchoMode.Password)
        self.again.setPlaceholderText("Повторите парольную фразу")
        if self.new:
            self.box.addWidget(self.again)
        if rotation:
            warning = label(
                "Ранее сделанные копии хранилища по-прежнему открываются старой фразой.", "muted"
            )
            warning.setWordWrap(True)
            self.box.addWidget(warning)
        self.add_actions("Сохранить" if self.new else "Открыть")

    def accept(self) -> None:
        try:
            check_password(self.phrase.text())
        except VaultError:
            self.warn("Введите от 12 до 1024 символов.")
            return
        if self.new and self.phrase.text() != self.again.text():
            self.warn("Парольные фразы не совпадают.")
            return
        super().accept()

    def ask(self) -> str | None:
        result = self.phrase.text() if self.exec() == QDialog.DialogCode.Accepted else None
        self.phrase.clear()
        self.again.clear()
        self.deleteLater()
        return result


class NewSnapshot(Form):
    def __init__(self, parent: QWidget, source: Path | None, *, demo: bool = False):
        super().__init__(
            parent,
            "Новый снимок",
            "Выберите папку, в которой нет открытых для записи файлов. Хранилище должно находиться за её пределами.",
        )
        self.source = QLineEdit(str(source) if source else "")
        self.source.setReadOnly(True)
        self.source.setPlaceholderText("Папка с исходными файлами")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Название снимка")
        self.name.setMaxLength(96)
        browse = button("Обзор", self.choose)
        if demo:
            browse.setDisabled(True)
            self.name.setText("Повторный снимок")
        self.box.addLayout(row(self.source, browse))
        self.box.addWidget(self.name)
        self.add_actions("Создать снимок")

    def choose(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Исходная папка", self.source.text())
        if selected:
            self.source.setText(selected)
            if not self.name.text():
                self.name.setText(Path(selected).name)

    def accept(self) -> None:
        if not self.source.text() or not self.name.text().strip():
            self.warn("Выберите папку и укажите название снимка.")
            return
        super().accept()


class Destination(Form):
    def __init__(self, parent: QWidget, folder: Path, identifier: str, subtree: str | None):
        super().__init__(
            parent,
            "Восстановление файлов",
            "VaultTrail проверит содержимое и создаст новую папку. Уже существующие файлы останутся на месте.",
        )
        selected = label(subtree or "Весь снимок", "strong")
        selected.setWordWrap(True)
        self.box.addWidget(selected)
        self.parent_dir = QLineEdit(str(folder))
        self.parent_dir.setReadOnly(True)
        self.box.addLayout(row(self.parent_dir, button("Обзор", self.choose)))
        self.box.addWidget(label("Имя новой папки", "muted"))
        self.name = QLineEdit("Restored-" + identifier[:8])
        self.box.addWidget(self.name)
        self.add_actions("Восстановить")

    def choose(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Куда восстановить", self.parent_dir.text()
        )
        if selected:
            self.parent_dir.setText(selected)

    def target(self) -> Path:
        return Path(self.parent_dir.text()) / self.name.text().strip()

    def accept(self) -> None:
        name = self.name.text().strip()
        if (
            not name
            or name in (".", "..")
            or Path(name).name != name
            or "/" in name
            or "\\" in name
        ):
            self.warn("Укажите одно имя новой папки.")
        elif self.target().exists():
            self.warn("Папка уже существует. Выберите другое имя.")
        else:
            super().accept()


class Retention(Form):
    def __init__(self, parent: QWidget):
        super().__init__(
            parent,
            "Хранение версий",
            "Сохраняется последняя версия каждого выбранного дня и недели по UTC. Закреплённые снимки всегда остаются в хранилище.",
        )
        form = QFormLayout()
        form.setHorizontalSpacing(25)
        form.setVerticalSpacing(10)
        self.last = QSpinBox()
        self.last.setRange(1, 100000)
        self.last.setValue(3)
        self.days = QSpinBox()
        self.days.setRange(0, 3650)
        self.weeks = QSpinBox()
        self.weeks.setRange(0, 520)
        form.addRow("Последние снимки", self.last)
        form.addRow("Дни со снимками", self.days)
        form.addRow("Недели со снимками", self.weeks)
        self.box.addLayout(form)
        self.add_actions("Предпросмотр")

    def policy(self) -> Policy:
        return Policy(last=self.last.value(), daily=self.days.value(), weekly=self.weeks.value())


class ConfirmPrune(Form):
    def __init__(self, parent: QWidget, plan: Plan, summary: Summary):
        super().__init__(
            parent,
            "Проверка перед очисткой",
            f"Останется снимков: {len(plan.keep)}. К удалению: {len(plan.remove)}. Освободится {human(plan.reclaim_bytes)} внутри файла. Для уменьшения размера файла нужна отдельная операция сжатия базы.",
        )
        removed = set(plan.remove)
        details = QListWidget()
        details.setTextElideMode(Qt.TextElideMode.ElideRight)
        details.setFixedHeight(min(220, 32 + len(removed) * 26))
        for snap in summary.snapshots:
            if snap.id in removed:
                when = snap.created.astimezone().strftime("%d.%m.%Y %H:%M")
                details.addItem(f"{when}  ·  {snap.id[:8]}  ·  {snap.label}")
        self.box.addWidget(details)
        self.confirm = QCheckBox("Я понимаю, что эти версии будут удалены")
        self.box.addWidget(self.confirm)
        self.add_actions("Проверить и удалить", danger=True)

    def accept(self) -> None:
        if self.confirm.isChecked():
            super().accept()
        else:
            self.warn("Подтвердите удаление или отмените операцию.")
