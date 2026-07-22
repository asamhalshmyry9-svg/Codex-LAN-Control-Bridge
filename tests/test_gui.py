from __future__ import annotations

import os

import pytest


def test_main_window_constructs(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    try:
        from PyQt6.QtWidgets import QApplication
        from codex_lan_bridge import __version__
        from codex_lan_bridge.gui import MainWindow
    except Exception as exc:  # pragma: no cover - depends on local Qt availability
        pytest.skip(f"PyQt6 is not available: {exc}")

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    assert __version__ in window.windowTitle()
    window.close()
    app.processEvents()
