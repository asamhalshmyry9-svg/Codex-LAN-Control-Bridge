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


def test_update_progress_dialog_has_determinate_and_stage_states(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    try:
        from PyQt6.QtWidgets import QApplication
        from codex_lan_bridge.gui import UpdateProgressDialog
        from codex_lan_bridge.updater import UpdateProgress
    except Exception as exc:  # pragma: no cover - depends on local Qt availability
        pytest.skip(f"PyQt6 is not available: {exc}")

    app = QApplication.instance() or QApplication([])
    dialog = UpdateProgressDialog("1.2.0")
    dialog.set_progress(UpdateProgress("downloading", "正在下载", 50, 100, 1024 * 1024))
    assert dialog.progress.minimum() == 0
    assert dialog.progress.maximum() == 100
    assert dialog.progress.value() == 50
    assert "50 B" in dialog.detail_label.text()
    dialog.set_progress(UpdateProgress("verifying", "正在校验 SHA-256"))
    assert dialog.progress.maximum() == 0
    dialog.set_failed("verifying", "hash mismatch")
    assert dialog.retry_button.isVisible() is False  # Parent dialog is not shown yet.
    assert dialog.retry_button.isHidden() is False
    assert dialog.minimumWidth() >= 500
    dialog.close()
    app.processEvents()


def test_update_download_cannot_start_twice(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    try:
        from PyQt6.QtWidgets import QApplication
        from codex_lan_bridge import gui
        from codex_lan_bridge.updater import ReleaseInfo
    except Exception as exc:  # pragma: no cover - depends on local Qt availability
        pytest.skip(f"PyQt6 is not available: {exc}")

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(gui.threading.Thread, "start", lambda _self: None)
    window = gui.MainWindow()
    release = ReleaseInfo("1.2.0", "", "https://example.invalid/update.zip", "", sha256="0" * 64)
    window._download_update(release)
    first_dialog = window.update_dialog
    window._download_update(release)
    assert window.update_dialog is first_dialog
    assert window.update_in_progress is True
    assert first_dialog is not None
    first_dialog.active = False
    first_dialog.close()
    window.allow_exit = True
    window.close()
    app.processEvents()


def test_manual_update_check_is_immediate_and_cannot_start_twice(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    try:
        from PyQt6.QtWidgets import QApplication
        from codex_lan_bridge import gui
    except Exception as exc:  # pragma: no cover - depends on local Qt availability
        pytest.skip(f"PyQt6 is not available: {exc}")

    app = QApplication.instance() or QApplication([])
    starts = []
    warnings = []
    monkeypatch.setattr(gui.threading.Thread, "start", lambda thread: starts.append(thread))
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda *args: warnings.append(args))
    window = gui.MainWindow()

    window.check_for_updates(True)
    first_dialog = window.update_check_dialog
    window.check_for_updates(True)

    assert len(starts) == 1
    assert window.update_check_in_progress is True
    assert first_dialog is not None
    assert window.update_check_dialog is first_dialog
    assert window.isVisible() is True

    window._handle_update_result(None, RuntimeError("connection reset"), True)
    assert window.update_check_in_progress is False
    assert window.update_check_dialog is None
    assert warnings

    window.allow_exit = True
    window.close()
    app.processEvents()
