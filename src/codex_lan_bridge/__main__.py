from __future__ import annotations

import sys

from . import __version__


def run(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--version" in args:
        print(__version__)
        return 0
    if "--smoke-test" in args:
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication

        from .gui import MainWindow

        app = QApplication.instance() or QApplication([])
        window = MainWindow()
        window.close()
        QTimer.singleShot(0, app.quit)
        return app.exec()
    from .gui import main

    main(autostart="--autostart" in args)
    return 0


def main() -> None:
    raise SystemExit(run())


if __name__ == "__main__":
    raise SystemExit(run())
