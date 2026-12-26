"""A single Qt worker owns the SQLite connection and serializes desktop operations."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

from .demo import DEMO_FILE, DEMO_PASSWORD, populate
from .errors import (
    Cancelled,
    IntegrityError,
    Locked,
    SourceChanged,
    UnlockError,
    UnsafePath,
    VaultError,
)
from .models import Difference, Manifest, Summary, differences
from .source import Progress
from .store import Repository


@dataclass(frozen=True)
class View:
    path: Path
    summary: Summary
    manifest: Manifest | None
    differences: tuple[Difference, ...]
    previous: str | None
    result: Any = None
    selected: str | None = None
    problem: str = ""
    comparison_problem: str = ""


def report_error(error: Exception) -> str:
    if isinstance(error, Cancelled):
        return "Операция отменена."
    if isinstance(error, UnlockError):
        return "Неверная парольная фраза или повреждены данные ключа."
    if isinstance(error, IntegrityError):
        return "Проверка целостности не пройдена. " + str(error)
    if isinstance(error, Locked):
        return "Хранилище занято. Дождитесь завершения другой операции."
    if isinstance(error, SourceChanged):
        return "Данные изменились. Обновите список и повторите операцию."
    if isinstance(error, UnsafePath):
        return "Проверьте выбранный путь. " + str(error)
    if isinstance(error, PermissionError):
        return "Нет прав на чтение или запись в выбранной папке."
    if isinstance(error, FileExistsError):
        return "Объект уже существует. Выберите другое имя."
    if isinstance(error, sqlite3.DatabaseError):
        return "Ошибка базы данных: " + str(error)
    return str(error)


class Worker(QObject):
    done = Signal(str, object)
    failed = Signal(str)
    progress = Signal(object)

    def __init__(self, cancel: Event) -> None:
        super().__init__()
        self.cancel = cancel
        self.repo: Repository | None = None
        self.last_progress = 0.0

    def observe(self, progress: Progress) -> None:
        now = monotonic()
        if now - self.last_progress > 0.05:
            self.progress.emit(progress)
            self.last_progress = now

    @Slot()
    def lock(self) -> None:
        if self.repo:
            self.repo.close()
            self.repo = None

    @Slot(str, object)
    def perform(self, name: str, options: dict[str, Any]) -> None:
        try:
            outcome = self._execute(name, options)
        except Exception as error:
            if name in ("create", "open", "demo"):
                self.lock()
            self.failed.emit(report_error(error))
        else:
            self.done.emit(name, outcome)
        finally:
            options.clear()

    def _execute(self, name: str, options: dict[str, Any]) -> View | None:
        if name == "lock":
            self.lock()
            return None
        if name in ("demo", "create", "open"):
            self.lock()
            path = options["path"]
            if name == "demo":
                populate(path, self.observe)
                self.repo = Repository.open(path / DEMO_FILE, DEMO_PASSWORD)
            elif name == "create":
                self.repo = Repository.create(path, options.pop("password"))
            else:
                self.repo = Repository.open(path, options.pop("password"))
        repo = self.repo
        if repo is None:
            raise VaultError("Сначала откройте хранилище.")
        result: Any = None
        selected = options.get("selected")
        previous = options.get("previous")
        if name == "backup":
            result = repo.snapshot(
                options["source"], options["label"], self.observe, cancel=self.cancel.is_set
            )
            selected = result.id
            previous = None
        elif name == "verify":
            result = repo.verify(notify=self.observe, cancel=self.cancel.is_set)
        elif name == "restore":
            result = repo.restore(
                options["selected"],
                options["target"],
                self.observe,
                subtree=options.get("subtree"),
                cancel=self.cancel.is_set,
            )
        elif name == "replica":
            result = repo.replica(options["target"], self.observe, cancel=self.cancel.is_set)
        elif name == "pin":
            result = repo.pin(options["selected"], options["pinned"])
        elif name == "plan":
            result = repo.plan_prune(options["policy"], cancel=self.cancel.is_set)
        elif name == "prune":
            plan = options["plan"]
            result = repo.prune(
                plan.policy, plan.confirmation, self.observe, cancel=self.cancel.is_set
            )
        elif name == "password":
            repo.change_password(options.pop("password"))
        elif name == "compact":
            result = repo.compact()
        elif name not in ("view", "create", "open", "demo"):
            raise VaultError("Неизвестная операция.")
        summary = repo.summary()
        if not summary.snapshots:
            return View(repo.path, summary, None, (), None, result)
        identifiers = [snap.id for snap in summary.snapshots]
        if selected not in identifiers:
            selected = identifiers[-1]
        index = identifiers.index(selected)
        if previous not in identifiers or previous == selected:
            previous = identifiers[index - 1] if len(identifiers) > 1 else None
        # A bad version must not hide the other recovery points in the authenticated catalog.
        try:
            manifest = repo.manifest(selected)
        except (IntegrityError, UnsafePath) as exc:
            return View(
                repo.path, summary, None, (), previous, result, selected, problem=report_error(exc)
            )
        changes: tuple[Difference, ...] = ()
        comparison_problem = ""
        if previous:
            try:
                changes = tuple(differences(repo.manifest(previous), manifest))
            except (IntegrityError, UnsafePath) as exc:
                comparison_problem = report_error(exc)
        return View(
            repo.path,
            summary,
            manifest,
            changes,
            previous,
            result,
            selected,
            comparison_problem=comparison_problem,
        )
