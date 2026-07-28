from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget


class TestWindow(QWidget):
    def __init__(self, state_path: Path, command_path: Path, token: str) -> None:
        super().__init__()
        self.state_path = state_path
        self.command_path = command_path
        self.clicked = 0
        self.wheel_delta = 0
        self.setWindowTitle(f"GuGu Desktop E2E {token}")
        self.setGeometry(180, 140, 640, 420)

        self.button = QPushButton("Click target")
        self.button.setFixedSize(220, 72)
        self.button.clicked.connect(self._clicked)
        self.entry = QLineEdit()
        self.entry.setPlaceholderText("Type target")
        self.entry.setFixedHeight(48)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(60, 60, 60, 60)
        layout.setSpacing(48)
        layout.addWidget(self.button)
        layout.addWidget(self.entry)
        layout.addStretch(1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(50)

    def _clicked(self) -> None:
        self.clicked += 1
        self._write_state()

    def wheelEvent(self, event) -> None:
        self.wheel_delta += event.angleDelta().y()
        self._write_state()
        event.accept()

    def _rect(self, widget) -> dict[str, int]:
        top_left = widget.mapTo(self, widget.rect().topLeft())
        return {
            "x": top_left.x(),
            "y": top_left.y(),
            "width": widget.width(),
            "height": widget.height(),
        }

    def _write_state(self) -> None:
        state = {
            "pid": os.getpid(),
            "hwnd": int(self.winId()),
            "title": self.windowTitle(),
            "button": self._rect(self.button),
            "entry": self._rect(self.entry),
            "clicked": self.clicked,
            "text": self.entry.text(),
            "wheel_delta": self.wheel_delta,
            "minimized": self.isMinimized(),
            "geometry": {
                "x": self.x(),
                "y": self.y(),
                "width": self.width(),
                "height": self.height(),
            },
        }
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, self.state_path)

    def _tick(self) -> None:
        if self.command_path.exists():
            command = json.loads(self.command_path.read_text(encoding="utf-8"))
            self.command_path.unlink(missing_ok=True)
            if command.get("move"):
                self.move(int(command["move"][0]), int(command["move"][1]))
            if command.get("minimize"):
                self.showMinimized()
            if command.get("restore"):
                self.showNormal()
                self.raise_()
                self.activateWindow()
        self._write_state()


def main() -> int:
    state_path = Path(sys.argv[1])
    command_path = Path(sys.argv[2])
    token = sys.argv[3]
    app = QApplication([])
    window = TestWindow(state_path, command_path, token)
    window.show()
    window.raise_()
    window.activateWindow()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
