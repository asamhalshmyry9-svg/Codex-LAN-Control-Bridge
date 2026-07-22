from __future__ import annotations

import base64
import io
import zipfile

import pytest

from codex_lan_bridge.fs_ops import (
    FileSystemOperationError,
    delete_path,
    list_path,
    pack_path,
    read_file,
    stat_path,
    unpack_package,
    write_file,
)


def test_file_read_write_stat_delete(tmp_path) -> None:
    target = tmp_path / "nested" / "demo.txt"

    write_result = write_file(str(target), text="hello")
    assert write_result["size"] == 5
    assert stat_path(str(target))["exists"] is True
    assert read_file(str(target))["content_b64"] == base64.b64encode(b"hello").decode("ascii")
    assert list_path(str(target.parent))["entries"][0]["name"] == "demo.txt"
    assert delete_path(str(target))["deleted"] is True
    assert stat_path(str(target))["exists"] is False


def test_pack_unpack_directory(tmp_path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.txt").write_text("a", encoding="utf-8")
    (source / "child").mkdir()
    (source / "child" / "b.txt").write_text("b", encoding="utf-8")

    package = pack_path(str(source))
    destination = tmp_path / "destination"
    result = unpack_package(package, str(destination))

    assert result["kind"] == "directory"
    assert (destination / "a.txt").read_text(encoding="utf-8") == "a"
    assert (destination / "child" / "b.txt").read_text(encoding="utf-8") == "b"


def test_unpack_rejects_zip_slip(tmp_path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../evil.txt", "bad")
    raw = buffer.getvalue()
    package = {
        "kind": "directory",
        "name": "bad",
        "sha256": "",
        "zip_b64": base64.b64encode(raw).decode("ascii"),
    }

    with pytest.raises(FileSystemOperationError):
        unpack_package(package, str(tmp_path / "out"))
