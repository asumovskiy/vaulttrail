"""Windowed entry point with a non-interactive check for the frozen app."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEventLoop, Qt

from vaulttrail.desktop import Window, application, main


def smoke_test() -> int:
    app = application()
    window = Window()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()
    loop = QEventLoop()
    window.worker.failed.connect(loop.quit)
    window.worker.done.connect(loop.quit)

    def run(operation, **kwargs):
        window.submit(operation, **kwargs)
        loop.exec()
        app.processEvents()
        return window.status.objectName() != "error"

    try:
        with TemporaryDirectory(prefix="vaulttrail-test-") as tmp:
            root = Path(tmp)
            if not run("demo", path=root / "tour") or window.model.rowCount() != 10:
                return 1
            if window.windowIcon().pixmap(32, 32).isNull() or window.storage.meter.value() <= 0:
                return 2
            if not run("verify") or window.view.result.snapshots != 4:
                return 3
            if not run("restore", target=root / "out", subtree="reports/overview.md"):
                return 4
            if (root / "out/reports/overview.md").read_bytes() != (
                root / "tour/Field-notes/reports/overview.md"
            ).read_bytes():
                return 5
            if not run("lock") or window.view is not None:
                return 6
    finally:
        window.close()
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        raise SystemExit(smoke_test())
    raise SystemExit(main())
