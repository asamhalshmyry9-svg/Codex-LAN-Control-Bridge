from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QCloseEvent, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QProgressDialog,
    QSpinBox,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .config import (
    ensure_skill_config,
    load_host_password_record,
    load_or_create_client_id,
    load_settings,
    save_host_password,
    save_successful_host,
    save_successful_slave,
    set_skipped_version,
    update_settings,
)
from .constants import (
    DEFAULT_API_BIND_HOST,
    DEFAULT_API_PORT,
    DEFAULT_SLAVE_BIND_HOST,
    DEFAULT_SLAVE_PORT,
    DISPLAY_NAME,
    GITHUB_REPOSITORY,
)
from .desktop import get_availability_guard
from .qt_runtime import BridgeSignals
from .runtime import HostRuntime, SlaveRuntime
from .startup import is_autostart_enabled, set_autostart
from .updater import (
    UpdateCancelled,
    UpdateProgress,
    UpdateStageError,
    download_release,
    fetch_latest_release,
    is_newer,
    launch_replacement,
)


def resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return base / "assets" / name


class WorkerSignals(QObject):
    update_result = pyqtSignal(object, object, bool)
    download_result = pyqtSignal(object)
    download_progress = pyqtSignal(object)
    download_error = pyqtSignal(str, str)
    download_cancelled = pyqtSignal()


def _format_bytes(value: float) -> str:
    units = ("B", "KiB", "MiB", "GiB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024
    return f"{int(value)} B"


class UpdateProgressDialog(QDialog):
    cancel_requested = pyqtSignal()

    def __init__(self, version: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.active = True
        self.setWindowTitle(f"更新到 v{version}")
        self.setMinimumWidth(500)
        self.setModal(False)
        self.stage_label = QLabel("正在准备更新")
        self.stage_label.setStyleSheet("font-size:15px;font-weight:600;")
        self.detail_label = QLabel("正在读取 Release 信息")
        self.detail_label.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMinimumHeight(22)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self._cancel)
        self.retry_button = QPushButton("重试")
        self.retry_button.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(self.stage_label)
        layout.addWidget(self.detail_label)
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.retry_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

    def _cancel(self) -> None:
        if not self.active:
            self.close()
            return
        self.cancel_button.setEnabled(False)
        self.stage_label.setText("正在取消")
        self.detail_label.setText("当前网络读取结束后将停止，不会进入安装阶段。")
        self.progress.setRange(0, 0)
        self.cancel_requested.emit()

    def set_progress(self, progress: UpdateProgress) -> None:
        stages = {
            "preparing": "正在准备",
            "downloading": "正在下载",
            "verifying": "正在校验",
            "extracting": "正在解压",
            "ready": "准备安装",
        }
        self.stage_label.setText(stages.get(progress.stage, progress.message))
        detail = progress.message
        if progress.stage == "downloading" and progress.total > 0:
            detail = f"{_format_bytes(progress.current)} / {_format_bytes(progress.total)}"
            if progress.bytes_per_second > 0:
                detail += f"，{_format_bytes(progress.bytes_per_second)}/s"
        self.detail_label.setText(detail)
        percent = progress.percent
        if percent is None or progress.stage in {"preparing", "verifying"}:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(percent)

    def set_failed(self, stage: str, message: str) -> None:
        self.active = False
        self.stage_label.setText(f"更新失败：{stage}")
        self.detail_label.setText(message)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("关闭")
        self.retry_button.show()

    def set_waiting_restart(self) -> None:
        self.stage_label.setText("等待重启")
        self.detail_label.setText("即将打开独立安装窗口，完成备份、安装和重启。")
        self.progress.setRange(0, 0)
        self.cancel_button.setEnabled(False)

    def mark_cancelled(self) -> None:
        self.active = False
        self.reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.active:
            self._cancel()
            event.ignore()
        else:
            event.accept()


class HostTab(QWidget):
    def __init__(self, signals: BridgeSignals, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.signals = signals
        self.runtime = HostRuntime()
        self.current_password_record = load_host_password_record()
        settings = load_settings().get("host") or {}

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(settings.get("port", DEFAULT_SLAVE_PORT)))
        self.api_port_spin = QSpinBox()
        self.api_port_spin.setRange(1, 65535)
        self.api_port_spin.setValue(int(settings.get("api_port", DEFAULT_API_PORT)))
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("已保存密码可留空")
        self.status_label = QLabel("已停止")
        self.api_url_label = QLabel("-")

        self.start_button = QPushButton("启动主机")
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        self.disconnect_button = QPushButton("断开选中设备")
        self.targets_table = QTableWidget(0, 6)
        self.targets_table.setHorizontalHeaderLabels(
            ["设备 ID", "名称", "角色", "主机名", "用户", "来源"]
        )
        self.targets_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self._build_layout()
        self._wire_signals()

    def _build_layout(self) -> None:
        form = QFormLayout()
        form.addRow("组网端口", self.port_spin)
        form.addRow("本地 Skill API 端口", self.api_port_spin)
        form.addRow("组网密码", self.password_edit)
        form.addRow("本地 API", self.api_url_label)
        form.addRow("状态", self.status_label)
        buttons = QHBoxLayout()
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addWidget(self.disconnect_button)
        buttons.addStretch(1)
        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addLayout(buttons)
        root.addWidget(QLabel("网络内设备"))
        root.addWidget(self.targets_table)
        root.addWidget(QLabel("运行日志"))
        root.addWidget(self.log_view)

    def _wire_signals(self) -> None:
        self.start_button.clicked.connect(self.start_host)
        self.stop_button.clicked.connect(self.stop_host)
        self.disconnect_button.clicked.connect(self.disconnect_selected)
        self.signals.log_message.connect(self.log_view.append)
        self.signals.targets_changed.connect(self.refresh_targets)

    def start_host(self, automatic: bool = False) -> bool:
        password = self.password_edit.text().strip()
        if password:
            self.current_password_record = save_host_password(password)
        if self.current_password_record is None:
            if not automatic:
                QMessageBox.warning(self, "缺少密码", "请设置组网密码。")
            return False
        skill_cfg = ensure_skill_config(self.api_port_spin.value())
        try:
            self.runtime.start(
                password_record=self.current_password_record,
                api_token=skill_cfg["token"],
                slave_bind_host=DEFAULT_SLAVE_BIND_HOST,
                slave_port=self.port_spin.value(),
                api_bind_host=DEFAULT_API_BIND_HOST,
                api_port=self.api_port_spin.value(),
                host_id=load_or_create_client_id(),
                display_name=socket.gethostname(),
                log_callback=self.signals.log_message.emit,
                targets_callback=self.signals.targets_changed.emit,
            )
        except Exception as exc:
            self.log_view.append(f"主机启动失败：{exc}")
            if not automatic:
                QMessageBox.critical(self, "启动失败", str(exc))
            return False
        save_successful_host(port=self.port_spin.value(), api_port=self.api_port_spin.value())
        self.api_url_label.setText(skill_cfg["api_url"])
        self.status_label.setText("主机运行中")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.refresh_targets(self.runtime.list_targets())
        return True

    def stop_host(self) -> None:
        self.runtime.stop()
        self.status_label.setText("已停止")
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.targets_table.setRowCount(0)

    def refresh_targets(self, targets: list) -> None:
        self.targets_table.setRowCount(len(targets))
        for row, target in enumerate(targets):
            values = [
                target.get("client_id", ""),
                target.get("display_name", ""),
                target.get("role", "从机"),
                target.get("hostname", ""),
                target.get("user", ""),
                target.get("peer", ""),
            ]
            for col, value in enumerate(values):
                self.targets_table.setItem(row, col, QTableWidgetItem(str(value)))

    def disconnect_selected(self) -> None:
        row = self.targets_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "未选择设备", "请先选择一个从机。")
            return
        target_id = self.targets_table.item(row, 0).text()
        role = self.targets_table.item(row, 2).text()
        if role == "主机":
            QMessageBox.information(self, "主机设备", "主机本身保持在线，请使用停止按钮关闭组网。")
            return
        self.runtime.disconnect_target(target_id)


class SlaveTab(QWidget):
    def __init__(self, signals: BridgeSignals, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.signals = signals
        self.runtime = SlaveRuntime()
        settings = load_settings().get("slave") or {}
        self.host_edit = QLineEdit(str(settings.get("host", "127.0.0.1")))
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(settings.get("port", DEFAULT_SLAVE_PORT)))
        self.api_port_spin = QSpinBox()
        self.api_port_spin.setRange(1, 65535)
        self.api_port_spin.setValue(int(settings.get("api_port", DEFAULT_API_PORT)))
        self.password_edit = QLineEdit(str(settings.get("password", "")))
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.display_name_edit = QLineEdit(str(settings.get("display_name", socket.gethostname())))
        self.status_label = QLabel("已停止")
        self.connect_button = QPushButton("连接主机")
        self.disconnect_button = QPushButton("断开")
        self.disconnect_button.setEnabled(False)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self._build_layout()
        self._wire_signals()

    def _build_layout(self) -> None:
        form = QFormLayout()
        form.addRow("主机 IP", self.host_edit)
        form.addRow("组网端口", self.port_spin)
        form.addRow("本地 Skill API 端口", self.api_port_spin)
        form.addRow("组网密码", self.password_edit)
        form.addRow("本机显示名", self.display_name_edit)
        form.addRow("状态", self.status_label)
        buttons = QHBoxLayout()
        buttons.addWidget(self.connect_button)
        buttons.addWidget(self.disconnect_button)
        buttons.addStretch(1)
        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addLayout(buttons)
        root.addWidget(QLabel("从机也可通过本地 Skill API 控制网络内任意设备"))
        root.addWidget(QLabel("运行日志"))
        root.addWidget(self.log_view)

    def _wire_signals(self) -> None:
        self.connect_button.clicked.connect(self.connect_host)
        self.disconnect_button.clicked.connect(self.disconnect_host)
        self.signals.log_message.connect(self.log_view.append)
        self.signals.connected.connect(self._connected)

    def connect_host(self, automatic: bool = False) -> bool:
        password = self.password_edit.text().strip()
        if not password:
            if not automatic:
                QMessageBox.warning(self, "缺少密码", "请输入组网密码。")
            return False
        skill_cfg = ensure_skill_config(self.api_port_spin.value())
        try:
            self.runtime.start(
                host=self.host_edit.text().strip(),
                port=self.port_spin.value(),
                password=password,
                api_token=skill_cfg["token"],
                api_bind_host=DEFAULT_API_BIND_HOST,
                api_port=self.api_port_spin.value(),
                display_name=self.display_name_edit.text().strip() or None,
                client_id=load_or_create_client_id(),
                auto_reconnect=True,
                log_callback=self.signals.log_message.emit,
                connected_callback=self.signals.connected.emit,
            )
        except Exception as exc:
            self.log_view.append(f"从机服务启动失败：{exc}")
            if not automatic:
                QMessageBox.critical(self, "启动失败", str(exc))
            return False
        self.status_label.setText("连接中，自动重连已启用")
        self.connect_button.setEnabled(False)
        self.disconnect_button.setEnabled(True)
        return True

    def _connected(self) -> None:
        self.status_label.setText("已连接")
        save_successful_slave(
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            api_port=self.api_port_spin.value(),
            password=self.password_edit.text(),
            display_name=self.display_name_edit.text().strip() or socket.gethostname(),
        )

    def disconnect_host(self) -> None:
        self.runtime.stop()
        self.status_label.setText("已停止")
        self.connect_button.setEnabled(True)
        self.disconnect_button.setEnabled(False)


class MainWindow(QMainWindow):
    def __init__(self, *, autostart: bool = False) -> None:
        super().__init__()
        self.autostart_launch = autostart
        self.allow_exit = False
        self.update_check_in_progress = False
        self.update_check_manual = False
        self.update_check_dialog: QProgressDialog | None = None
        self.update_in_progress = False
        self.update_dialog: UpdateProgressDialog | None = None
        self.update_cancel_event: threading.Event | None = None
        self.update_release: object | None = None
        self.worker_signals = WorkerSignals()
        self.worker_signals.update_result.connect(self._handle_update_result)
        self.worker_signals.download_result.connect(self._apply_downloaded_update)
        self.worker_signals.download_progress.connect(self._update_download_progress)
        self.worker_signals.download_error.connect(self._download_failed)
        self.worker_signals.download_cancelled.connect(self._download_cancelled)
        self.setWindowTitle(f"{DISPLAY_NAME} v{__version__}")
        self.resize(1060, 720)
        icon = QIcon(str(resource_path("app.ico")))
        self.setWindowIcon(icon)
        self.host_signals = BridgeSignals()
        self.slave_signals = BridgeSignals()
        self.tabs = QTabWidget()
        self.host_tab = HostTab(self.host_signals)
        self.slave_tab = SlaveTab(self.slave_signals)
        self.tabs.addTab(self.host_tab, "主机模式")
        self.tabs.addTab(self.slave_tab, "从机模式")
        self.setCentralWidget(self.tabs)
        self._build_menu()
        self._build_tray(icon)
        self._apply_style()
        QTimer.singleShot(100, self.start_saved_configuration)
        QTimer.singleShot(1200, lambda: self.check_for_updates(False))

    def _build_menu(self) -> None:
        settings_menu = self.menuBar().addMenu("设置")
        self.autostart_action = QAction("开机自启", self, checkable=True)
        self.autostart_action.setChecked(is_autostart_enabled())
        self.autostart_action.toggled.connect(self._toggle_autostart)
        settings_menu.addAction(self.autostart_action)
        self.keep_available_action = QAction("保持远程可用（防自动锁屏和睡眠）", self, checkable=True)
        self.keep_available_action.setChecked(bool(load_settings().get("keep_remote_available", False)))
        self.keep_available_action.setToolTip("不阻止手动 Win+L、手动睡眠或关闭显示器")
        self.keep_available_action.toggled.connect(self._toggle_keep_available)
        settings_menu.addAction(self.keep_available_action)
        help_menu = self.menuBar().addMenu("关于")
        check_action = QAction("检查更新", self)
        check_action.triggered.connect(lambda: self.check_for_updates(True))
        help_menu.addAction(check_action)
        about_action = QAction(f"关于 {DISPLAY_NAME}", self)
        about_action.triggered.connect(self.show_about)
        help_menu.addAction(about_action)

    def _build_tray(self, icon: QIcon) -> None:
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip(f"{DISPLAY_NAME} v{__version__}")
        menu = QMenu()
        show_action = QAction("打开主窗口", self)
        show_action.triggered.connect(self.show_from_tray)
        check_action = QAction("检查更新", self)
        check_action.triggered.connect(lambda: self.check_for_updates(True))
        exit_action = QAction("退出", self)
        exit_action.triggered.connect(self.exit_application)
        menu.addAction(show_action)
        menu.addAction(check_action)
        menu.addSeparator()
        menu.addAction(exit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_from_tray()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick
            else None
        )
        self.tray.show()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            "QMainWindow{background:#f5f7fa;} QTabWidget::pane{border:1px solid #d9dee8;}"
            "QPushButton{min-height:30px;padding:0 14px;background:#136f8a;color:white;border:0;border-radius:4px;}"
            "QPushButton:disabled{background:#aeb8c2;} QLineEdit,QSpinBox,QTextEdit,QTableWidget{background:white;}"
            "QLineEdit,QSpinBox{min-height:28px;border:1px solid #c9d0da;border-radius:3px;padding:0 6px;}"
        )

    def _toggle_autostart(self, enabled: bool) -> None:
        try:
            set_autostart(enabled)
            update_settings(autostart=enabled)
        except Exception as exc:
            self.autostart_action.blockSignals(True)
            self.autostart_action.setChecked(not enabled)
            self.autostart_action.blockSignals(False)
            QMessageBox.critical(self, "设置失败", str(exc))

    def _toggle_keep_available(self, enabled: bool) -> None:
        try:
            get_availability_guard().set_persistent(enabled)
            state = "已长期启用" if enabled else "已关闭长期保持；Codex 远控时仍会临时启用"
            self.tray.showMessage(DISPLAY_NAME, state)
        except Exception as exc:
            self.keep_available_action.blockSignals(True)
            self.keep_available_action.setChecked(not enabled)
            self.keep_available_action.blockSignals(False)
            QMessageBox.critical(self, "设置失败", str(exc))

    def start_saved_configuration(self) -> None:
        settings = load_settings()
        mode = settings.get("last_mode")
        if mode == "host":
            self.tabs.setCurrentWidget(self.host_tab)
            self.host_tab.start_host(automatic=True)
        elif mode == "slave":
            self.tabs.setCurrentWidget(self.slave_tab)
            self.slave_tab.connect_host(automatic=True)

    def show_about(self) -> None:
        dialog = QMessageBox(self)
        dialog.setWindowTitle(f"关于 {DISPLAY_NAME}")
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setText(f"{DISPLAY_NAME}\n版本：{__version__}\nGitHub：{GITHUB_REPOSITORY}")
        check_button = dialog.addButton("检查更新", QMessageBox.ButtonRole.ActionRole)
        dialog.addButton(QMessageBox.StandardButton.Close)
        dialog.exec()
        if dialog.clickedButton() is check_button:
            self.check_for_updates(True)

    def check_for_updates(self, manual: bool) -> None:
        if self.update_in_progress and self.update_dialog is not None:
            self.update_dialog.show()
            self.update_dialog.raise_()
            self.update_dialog.activateWindow()
            return
        if self.update_check_in_progress:
            if manual:
                self.update_check_manual = True
                self._show_update_check_progress()
            return

        self.update_check_in_progress = True
        self.update_check_manual = manual
        if manual:
            self._show_update_check_progress()

        def worker() -> None:
            try:
                release = fetch_latest_release()
                error = None
            except Exception as exc:
                release = None
                error = exc
            self.worker_signals.update_result.emit(release, error, manual)

        threading.Thread(target=worker, name="CodexLanBridgeUpdateCheck", daemon=True).start()

    def _show_update_check_progress(self) -> None:
        self.show_from_tray()
        if self.update_check_dialog is None:
            dialog = QProgressDialog("正在连接 GitHub 并检查最新版本...", "", 0, 0, self)
            dialog.setWindowTitle("检查更新")
            dialog.setCancelButton(None)
            dialog.setMinimumDuration(0)
            dialog.setAutoClose(False)
            dialog.setAutoReset(False)
            dialog.setModal(False)
            self.update_check_dialog = dialog
        self.update_check_dialog.show()
        self.update_check_dialog.raise_()
        self.update_check_dialog.activateWindow()

    def _handle_update_result(self, release: object, error: object, manual: bool) -> None:
        manual = manual or self.update_check_manual
        self.update_check_in_progress = False
        self.update_check_manual = False
        if self.update_check_dialog is not None:
            self.update_check_dialog.close()
            self.update_check_dialog.deleteLater()
            self.update_check_dialog = None
        if error is not None:
            if manual:
                QMessageBox.warning(self, "检查更新失败", str(error))
            return
        if release is None or not is_newer(__version__, release.version):
            if manual:
                QMessageBox.information(self, "检查更新", "当前已经是最新版本。")
            return
        skipped = load_settings().get("skipped_version")
        if not manual and skipped == release.version:
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("发现新版本")
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setText(f"发现 {DISPLAY_NAME} v{release.version}，是否立即更新？")
        update_button = dialog.addButton("更新", QMessageBox.ButtonRole.AcceptRole)
        later_button = dialog.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        skip_button = dialog.addButton("跳过此版本", QMessageBox.ButtonRole.DestructiveRole)
        dialog.exec()
        clicked = dialog.clickedButton()
        if clicked is update_button:
            set_skipped_version(None)
            self._download_update(release)
        elif clicked is skip_button:
            set_skipped_version(release.version)
        elif clicked is later_button:
            set_skipped_version(None)

    def _download_update(self, release: object) -> None:
        if self.update_in_progress and self.update_dialog is not None:
            self.update_dialog.show()
            self.update_dialog.raise_()
            self.update_dialog.activateWindow()
            return
        self.update_in_progress = True
        self.update_release = release
        self.update_cancel_event = threading.Event()
        self.update_dialog = UpdateProgressDialog(str(release.version), self)
        self.update_dialog.cancel_requested.connect(self.update_cancel_event.set)
        self.update_dialog.retry_button.clicked.connect(self._retry_update)
        self.update_dialog.show()
        self.tray.showMessage(DISPLAY_NAME, "正在下载更新…")

        def worker() -> None:
            try:
                path = download_release(
                    release,
                    progress=self.worker_signals.download_progress.emit,
                    cancelled=self.update_cancel_event.is_set if self.update_cancel_event else None,
                )
                self.worker_signals.download_result.emit(path)
            except UpdateCancelled:
                self.worker_signals.download_cancelled.emit()
            except UpdateStageError as exc:
                self.worker_signals.download_error.emit(exc.stage, str(exc))
            except Exception as exc:
                self.worker_signals.download_error.emit("unknown", str(exc))

        threading.Thread(target=worker, name="CodexLanBridgeUpdateDownload", daemon=True).start()

    def _retry_update(self) -> None:
        release = self.update_release
        if release is None:
            return
        if self.update_dialog is not None:
            self.update_dialog.close()
        self.update_in_progress = False
        self._download_update(release)

    def _update_download_progress(self, progress: object) -> None:
        if self.update_dialog is not None and isinstance(progress, UpdateProgress):
            self.update_dialog.set_progress(progress)

    def _apply_downloaded_update(self, path: object) -> None:
        if self.update_dialog is not None:
            self.update_dialog.set_waiting_restart()
        try:
            launch_replacement(Path(path))
        except Exception as exc:
            self._download_failed("installing", str(exc))
            return
        self.allow_exit = True
        QApplication.quit()

    def _download_failed(self, stage: str, message: str) -> None:
        self.update_in_progress = False
        if self.update_dialog is not None:
            self.update_dialog.set_failed(stage, message)
            self.update_dialog.show()
            self.update_dialog.raise_()
            self.update_dialog.activateWindow()
        else:
            QMessageBox.warning(self, "更新失败", f"{stage}: {message}")

    def _download_cancelled(self) -> None:
        self.update_in_progress = False
        if self.update_dialog is not None:
            self.update_dialog.mark_cancelled()
        self.update_dialog = None
        self.update_cancel_event = None

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.allow_exit:
            event.accept()
            return
        event.ignore()
        self.hide()
        if self.update_in_progress and self.update_dialog is not None:
            self.update_dialog.show()
            self.update_dialog.raise_()
        self.tray.showMessage(DISPLAY_NAME, "应用继续在托盘运行，右键托盘可退出。")

    def show_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def exit_application(self) -> None:
        self.allow_exit = True
        self.host_tab.stop_host()
        self.slave_tab.disconnect_host()
        self.tray.hide()
        QApplication.quit()


def main(*, autostart: bool = False) -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    window = MainWindow(autostart=autostart)
    if not autostart:
        window.show()
    sys.exit(app.exec())
