from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from codex_lan_bridge import updater


class _Response(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        self.close()


class _InterruptedResponse(_Response):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.reads = 0

    def read(self, size: int = -1) -> bytes:
        self.reads += 1
        if self.reads > 1:
            raise OSError("connection reset")
        return super().read(min(size, 1024))


def _release_zip(*, traversal: bool = False) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        name = "../escape.txt" if traversal else "CodexLanBridge/CodexLanBridge.exe"
        package.writestr(name, b"exe")
        if not traversal:
            package.writestr("CodexLanBridge/_internal/data.bin", b"data")
    return output.getvalue()


def test_download_reports_stages_and_verifies_sha256(monkeypatch, tmp_path) -> None:
    archive = _release_zip()
    release = updater.ReleaseInfo(
        version="1.2.0",
        page_url="https://example.invalid/release",
        download_url="https://example.invalid/update.zip",
        name="v1.2.0",
        sha256=hashlib.sha256(archive).hexdigest(),
    )
    work = tmp_path / "work"
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_kwargs: str(work))
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *_args, **_kwargs: _Response(archive))
    events: list[updater.UpdateProgress] = []

    app_dir = updater.download_release(release, progress=events.append)

    assert (app_dir / "CodexLanBridge.exe").read_bytes() == b"exe"
    assert [event.stage for event in events][0] == "preparing"
    assert {event.stage for event in events} >= {"downloading", "verifying", "extracting", "ready"}
    download_events = [event for event in events if event.stage == "downloading"]
    assert download_events[-1].percent == 100


def test_hash_mismatch_reports_verifying_and_removes_staging(monkeypatch, tmp_path) -> None:
    archive = _release_zip()
    release = updater.ReleaseInfo("1.2.0", "", "https://example.invalid/update.zip", "", sha256="0" * 64)
    work = tmp_path / "work"
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_kwargs: str(work))
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *_args, **_kwargs: _Response(archive))

    with pytest.raises(updater.UpdateStageError) as caught:
        updater.download_release(release)

    assert caught.value.stage == "verifying"
    assert not work.exists()


def test_cancel_stops_before_install_staging(monkeypatch, tmp_path) -> None:
    archive = _release_zip() + b"padding" * 100_000
    release = updater.ReleaseInfo(
        "1.2.0", "", "https://example.invalid/update.zip", "", sha256=hashlib.sha256(archive).hexdigest()
    )
    work = tmp_path / "work"
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_kwargs: str(work))
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *_args, **_kwargs: _Response(archive))
    cancel = False

    def progress(event: updater.UpdateProgress) -> None:
        nonlocal cancel
        if event.stage == "downloading" and event.current > 0:
            cancel = True

    with pytest.raises(updater.UpdateCancelled):
        updater.download_release(release, progress=progress, cancelled=lambda: cancel)

    assert not work.exists()


def test_zip_traversal_is_rejected(monkeypatch, tmp_path) -> None:
    archive = _release_zip(traversal=True)
    release = updater.ReleaseInfo(
        "1.2.0", "", "https://example.invalid/update.zip", "", sha256=hashlib.sha256(archive).hexdigest()
    )
    work = tmp_path / "work"
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_kwargs: str(work))
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *_args, **_kwargs: _Response(archive))

    with pytest.raises(updater.UpdateStageError, match="越界路径") as caught:
        updater.download_release(release)

    assert caught.value.stage == "extracting"
    assert not (tmp_path / "escape.txt").exists()


def test_network_interruption_reports_download_stage(monkeypatch, tmp_path) -> None:
    archive = _release_zip()
    release = updater.ReleaseInfo(
        "1.2.0", "", "https://example.invalid/update.zip", "", sha256=hashlib.sha256(archive).hexdigest()
    )
    work = tmp_path / "work"
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_kwargs: str(work))
    monkeypatch.setattr(
        updater.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _InterruptedResponse(archive),
    )

    with pytest.raises(updater.UpdateStageError, match="connection reset") as caught:
        updater.download_release(release)

    assert caught.value.stage == "downloading"
    assert not work.exists()


def test_corrupt_zip_reports_extracting_stage(monkeypatch, tmp_path) -> None:
    archive = b"not-a-zip"
    release = updater.ReleaseInfo(
        "1.2.0", "", "https://example.invalid/update.zip", "", sha256=hashlib.sha256(archive).hexdigest()
    )
    work = tmp_path / "work"
    monkeypatch.setattr(updater.tempfile, "mkdtemp", lambda **_kwargs: str(work))
    monkeypatch.setattr(updater.urllib.request, "urlopen", lambda *_args, **_kwargs: _Response(archive))

    with pytest.raises(updater.UpdateStageError) as caught:
        updater.download_release(release)

    assert caught.value.stage == "extracting"
    assert not work.exists()


def test_replacement_script_has_visible_stages_and_rollback(tmp_path) -> None:
    script = updater.build_replacement_script(
        tmp_path / "new" / "CodexLanBridge",
        tmp_path / "installed" / "CodexLanBridge",
        tmp_path / "update.log",
        123,
    )

    for text in ("正在备份当前版本", "正在安装新版本", "等待重启", "正在恢复旧版本"):
        assert text in script
    assert "System.Windows.Forms" in script
    assert "CodexLanBridge.backup-" in script
    assert "Start-Process -FilePath $oldExe" in script
