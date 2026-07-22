from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal


class BridgeSignals(QObject):
    log_message = pyqtSignal(str)
    targets_changed = pyqtSignal(list)
    status_changed = pyqtSignal(str)
    connected = pyqtSignal()
