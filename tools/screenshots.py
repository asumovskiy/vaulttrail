"""Capture the actual demo with the native Qt font backend and disposable test data."""

from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QEventLoop, Qt

from vaulttrail.desktop import Window, application


def capture() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs"
    docs.mkdir(exist_ok=True)
    app = application()
    window = Window()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(1152, 740)
    window.show()
    loop = QEventLoop()
    window.worker.done.connect(loop.quit)
    window.worker.failed.connect(loop.quit)

    def wait():
        loop.exec()
        app.processEvents()
        if window.status.objectName() == "error":
            raise RuntimeError(window.status.toolTip())

    with TemporaryDirectory() as root:
        try:
            window.submit("demo", path=Path(root) / "sample")
            wait()
            window.verify_button.click()
            wait()
            assert window.grab().save(str(docs / "desktop.png"))
            window.diff_tab.click()
            window.baseline.setCurrentIndex(window.baseline.count() - 1)
            wait()
            assert window.grab().save(str(docs / "changes.png"))
            print([(snap.new_bytes, snap.new_chunks) for snap in window.view.summary.snapshots])
        finally:
            window.close()


if __name__ == "__main__":
    capture()
