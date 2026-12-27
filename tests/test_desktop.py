"""Drive the actual Qt worker, selection model and modal dialogs against temporary files."""

from threading import Event

import pytest
from conftest import PHRASE
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QListWidget

from vaulttrail import store
from vaulttrail.desktop import Window, application
from vaulttrail.dialogs import ConfirmPrune, Destination, NewSnapshot, Passphrase, Retention
from vaulttrail.widgets import human


@pytest.fixture
def window(qtbot, qapp):
    assert application() is qapp
    widget = Window()
    qtbot.addWidget(widget)
    widget.show()
    yield widget
    if widget.busy:
        widget.stop()
        idle(qtbot, widget)
    widget.close()
    assert not widget.worker_thread.isRunning()


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window.busy, timeout=30000)


def respond(dialog_type, configure):
    def answer():
        form = QApplication.activeModalWidget()
        assert isinstance(form, QDialog)
        try:
            assert isinstance(form, dialog_type)
            configure(form)
            form.accept()
            assert form.result() == QDialog.DialogCode.Accepted
        finally:
            if form.isVisible():
                form.reject()

    QTimer.singleShot(0, answer)


def test_create_backup_compare_search_and_selective_restore(qtbot, window, tmp_path, source):
    path = tmp_path / "test.vault"

    def enter_secret(form):
        form.phrase.setText(PHRASE)
        form.again.setText(PHRASE)

    respond(Passphrase, enter_secret)
    window.unlock(path, create=True)
    idle(qtbot, window)
    assert window.view is not None and not window.restore_button.isEnabled()

    def choose_source(dialog):
        dialog.source.setText(str(source))
        dialog.name.setText("Initial files")

    respond(NewSnapshot, choose_source)
    window.new_button.click()
    idle(qtbot, window)
    assert window.model.rowCount() == 5
    assert window.snapshots.count() == 1
    assert not window.diff_tab.isEnabled()
    original = (source / "raw.bin").read_bytes()
    (source / "raw.bin").unlink()
    (source / "added.txt").write_bytes(b"added")
    window.submit("backup", source=source, label="After the change")
    idle(qtbot, window)
    assert window.snapshots.count() == 2
    qtbot.mouseClick(window.diff_tab, Qt.MouseButton.LeftButton)
    assert window.model.rowCount() == 2
    window.table.selectRow(1)
    assert not window.single_button.isEnabled()  # removed file
    window.table.selectRow(0)
    assert window.current_path() == "added.txt"
    window.files_tab.click()
    window.snapshots.setCurrentRow(1)
    idle(qtbot, window)
    assert window.selected.label == "Initial files"
    window.search.setText("absent")
    assert window.model.rowCount() == 0
    window.search.setText("RAW")
    assert window.model.rowCount() == 1
    window.table.selectRow(0)
    assert window.current_path() == "raw.bin"
    assert window.single_button.isEnabled()
    respond(Destination, lambda form: form.name.setText("recovered"))
    window.single_button.click()
    idle(qtbot, window)
    assert (tmp_path / "recovered" / "raw.bin").read_bytes() == original
    assert len(list((tmp_path / "recovered").iterdir())) == 1
    window.pin_button.click()
    idle(qtbot, window)
    assert window.selected.pinned
    window.verify_button.click()
    idle(qtbot, window)
    assert window.view.result.files == 6
    window.lock()
    idle(qtbot, window)
    assert window.view is None and window.worker.repo is None
    assert window.snapshots.count() == window.model.rowCount() == 0
    assert not window.hint.toolTip() and not window.filename.text()


def test_demo_retention_baseline_and_repeat(qtbot, window, tmp_path, monkeypatch):
    window.submit("demo", path=tmp_path / "example")
    idle(qtbot, window)
    assert window.demo and not window.password_action.isEnabled()
    assert window.snapshots.count() == 4
    assert window.view.summary.stored_bytes < window.view.summary.logical_bytes // 3
    assert window.model.rowCount() == 10
    window.diff_tab.click()
    window.baseline.setCurrentIndex(2)
    idle(qtbot, window)
    assert window.view.previous == window.view.summary.snapshots[0].id
    assert {"removed", "modified", "added"} <= {c.change for c in window.view.differences}
    respond(NewSnapshot, lambda form: None)
    window.new_button.click()
    idle(qtbot, window)
    assert window.selected.new_bytes == 0
    assert window.model.rowCount() == 0
    assert window.snapshots.count() == 5

    def set_policy(form):
        form.last.setValue(1)

    def confirm(form):
        assert form.findChild(QListWidget).count() == 3
        form.accept()
        assert form.message.isVisible()
        form.confirm.setChecked(True)

    def inspect_preview(dialog):
        respond(ConfirmPrune, confirm)
        return QDialog.exec(dialog)

    monkeypatch.setattr(ConfirmPrune, "exec", inspect_preview)
    respond(Retention, set_policy)
    window.retention()
    idle(qtbot, window)
    assert window.snapshots.count() == 2
    assert window.view.summary.snapshots[0].pinned


def test_file_browser_sort_preserves_restore_target(qtbot, window, tmp_path):
    window.submit("demo", path=tmp_path / "archive")
    idle(qtbot, window)
    assert 775 < window.storage.meter.value() < 790
    window.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
    window.table.selectRow(0)
    path = window.current_path()
    assert path and path.endswith(".bin")
    window.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    assert window.current_path() == path
    respond(Destination, lambda form: form.name.setText("sorted"))
    window.single_button.click()
    idle(qtbot, window)
    assert (tmp_path / "archive" / "sorted" / path).read_bytes() == (
        tmp_path / "archive" / "Field-notes" / path
    ).read_bytes()
    window.diff_tab.click()
    window.baseline.setCurrentIndex(window.baseline.count() - 1)
    idle(qtbot, window)
    for i in range(window.model.rowCount()):
        if window.model.index(i, 0).data().endswith("draft.txt"):
            assert window.model.index(i, 2).data().endswith(" Б")
            assert window.model.index(i, 3).data() == "–"
            break
    else:
        pytest.fail("Expected a deleted draft")


def test_wrong_password_and_damaged_latest_leave_earlier_version_available(
    window, qtbot, vault, source, tmp_path
):
    older = vault.snapshot(source, "Healthy")
    latest = vault.snapshot(source, "Incomplete")
    vault.db.execute("DELETE FROM manifests WHERE id=?", (bytes.fromhex(latest.id),))
    vault.close()
    window.submit("open", path=vault.path, password="wrong test password")
    idle(qtbot, window)
    assert window.view is None and window.status.objectName() == "error"
    window.submit("open", path=vault.path, password=PHRASE)
    idle(qtbot, window)
    assert window.view.problem and not window.restore_button.isEnabled()
    window.snapshots.setCurrentRow(1)
    idle(qtbot, window)
    assert window.selected.id == older.id and window.restore_button.isEnabled()
    assert window.view.comparison_problem
    window.submit("restore", target=tmp_path / "out")
    idle(qtbot, window)
    assert (tmp_path / "out" / "raw.bin").read_bytes() == (source / "raw.bin").read_bytes()


def test_validation_stays_in_dialog(window, tmp_path, qtbot):
    form = Passphrase(window, tmp_path / "new.vault", create=True)
    form.phrase.setText("short")
    form.accept()
    assert not form.result()
    form.phrase.setText(PHRASE)
    form.again.setText(PHRASE + "!")
    form.accept()
    assert not form.result()
    form.reject()
    target = Destination(window, tmp_path, "1" * 32, None)
    for name in ("..", "older/test", "C:\\name", "folder\\file"):
        target.name.setText(name)
        target.accept()
        assert not target.result()
    assert human(0) == "0 Б"
    assert human(1536) == "1,5 КиБ"


def test_cancelled_operation_does_not_close_session(window, qtbot, vault, source, monkeypatch):
    vault.snapshot(source, "Base")
    vault.close()
    window.submit("open", path=vault.path, password=PHRASE)
    idle(qtbot, window)
    started, proceed = Event(), Event()
    capture = store.capture

    def delayed_capture(*args):
        started.set()
        assert proceed.wait(timeout=10)
        return capture(*args)

    monkeypatch.setattr(store, "capture", delayed_capture)
    window.submit("backup", source=source, label="Cancel")
    try:
        qtbot.waitUntil(started.is_set, timeout=5000)
        window.stop_button.click()
    finally:
        proceed.set()
    idle(qtbot, window)
    assert window.status.objectName() == "error"
    window.refresh()
    idle(qtbot, window)
    assert len(window.view.summary.snapshots) == 1
