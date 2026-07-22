from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any


class FileSystemOperationError(RuntimeError):
    pass


def _b64encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.b64decode(value.encode("ascii"))


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _entry_info(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "name": path.name,
        "path": str(path),
        "is_file": path.is_file(),
        "is_dir": path.is_dir(),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
    }


def stat_path(path: str) -> dict[str, Any]:
    target = Path(path)
    if not target.exists():
        return {"path": str(target), "exists": False}
    info = _entry_info(target)
    info["exists"] = True
    return info


def list_path(path: str) -> dict[str, Any]:
    target = Path(path)
    if not target.exists():
        raise FileSystemOperationError(f"Path does not exist: {target}")
    if not target.is_dir():
        raise FileSystemOperationError(f"Path is not a directory: {target}")
    entries = [_entry_info(child) for child in sorted(target.iterdir(), key=lambda item: item.name.lower())]
    return {"path": str(target), "entries": entries}


def read_file(path: str) -> dict[str, Any]:
    target = Path(path)
    if not target.is_file():
        raise FileSystemOperationError(f"Path is not a file: {target}")
    raw = target.read_bytes()
    return {
        "path": str(target),
        "name": target.name,
        "size": len(raw),
        "sha256": sha256_bytes(raw),
        "content_b64": _b64encode(raw),
    }


def write_file(
    path: str,
    *,
    content_b64: str | None = None,
    text: str | None = None,
    overwrite: bool = True,
    mkdirs: bool = True,
) -> dict[str, Any]:
    target = Path(path)
    if target.exists() and not overwrite:
        raise FileSystemOperationError(f"Path already exists: {target}")
    if mkdirs:
        target.parent.mkdir(parents=True, exist_ok=True)
    if content_b64 is None:
        if text is None:
            raise FileSystemOperationError("write requires content_b64 or text")
        raw = text.encode("utf-8")
    else:
        raw = _b64decode(content_b64)
    target.write_bytes(raw)
    return {"path": str(target), "size": len(raw), "sha256": sha256_bytes(raw)}


def mkdir_path(path: str) -> dict[str, Any]:
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    return stat_path(str(target))


def delete_path(path: str, recursive: bool = False) -> dict[str, Any]:
    target = Path(path)
    if not target.exists():
        return {"path": str(target), "deleted": False, "reason": "missing"}
    if target.is_dir():
        if not recursive:
            target.rmdir()
        else:
            shutil.rmtree(target)
    else:
        target.unlink()
    return {"path": str(target), "deleted": True}


def move_path(src: str, dst: str, overwrite: bool = False) -> dict[str, Any]:
    source = Path(src)
    target = Path(dst)
    if target.exists():
        if not overwrite:
            raise FileSystemOperationError(f"Destination already exists: {target}")
        delete_path(str(target), recursive=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    return {"src": str(source), "dst": str(target)}


def copy_path(src: str, dst: str, overwrite: bool = False) -> dict[str, Any]:
    source = Path(src)
    target = Path(dst)
    if target.exists():
        if not overwrite:
            raise FileSystemOperationError(f"Destination already exists: {target}")
        delete_path(str(target), recursive=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copy2(source, target)
    return {"src": str(source), "dst": str(target)}


def pack_path(path: str) -> dict[str, Any]:
    target = Path(path)
    if target.is_file():
        raw = target.read_bytes()
        return {
            "kind": "file",
            "name": target.name,
            "size": len(raw),
            "sha256": sha256_bytes(raw),
            "content_b64": _b64encode(raw),
        }
    if not target.is_dir():
        raise FileSystemOperationError(f"Path is neither file nor directory: {target}")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        wrote_any = False
        for child in sorted(target.rglob("*")):
            rel = child.relative_to(target).as_posix()
            if child.is_dir():
                archive.writestr(rel.rstrip("/") + "/", b"")
            else:
                archive.write(child, rel)
            wrote_any = True
        if not wrote_any:
            archive.writestr(".empty-dir", b"")
    raw_zip = buffer.getvalue()
    return {
        "kind": "directory",
        "name": target.name,
        "size": len(raw_zip),
        "sha256": sha256_bytes(raw_zip),
        "zip_b64": _b64encode(raw_zip),
    }


def _safe_zip_target(root: Path, member_name: str) -> Path:
    target = (root / member_name).resolve()
    root_resolved = root.resolve()
    if os.path.commonpath([str(root_resolved), str(target)]) != str(root_resolved):
        raise FileSystemOperationError(f"Unsafe zip member path: {member_name}")
    return target


def unpack_package(package: dict[str, Any], destination: str, overwrite: bool = True) -> dict[str, Any]:
    kind = package.get("kind")
    target = Path(destination)
    if kind == "file":
        content_b64 = package.get("content_b64")
        if not isinstance(content_b64, str):
            raise FileSystemOperationError("file package is missing content_b64")
        raw = _b64decode(content_b64)
        if package.get("sha256") and sha256_bytes(raw) != package["sha256"]:
            raise FileSystemOperationError("file package checksum mismatch")
        if target.exists() and target.is_dir():
            target = target / str(package.get("name") or "remote-file")
        if target.exists() and not overwrite:
            raise FileSystemOperationError(f"Destination already exists: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return {"path": str(target), "kind": "file", "size": len(raw), "sha256": sha256_bytes(raw)}
    if kind == "directory":
        zip_b64 = package.get("zip_b64")
        if not isinstance(zip_b64, str):
            raise FileSystemOperationError("directory package is missing zip_b64")
        raw_zip = _b64decode(zip_b64)
        if package.get("sha256") and sha256_bytes(raw_zip) != package["sha256"]:
            raise FileSystemOperationError("directory package checksum mismatch")
        if target.exists() and not target.is_dir():
            if not overwrite:
                raise FileSystemOperationError(f"Destination already exists: {target}")
            target.unlink()
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as archive:
            for member in archive.infolist():
                if member.filename == ".empty-dir":
                    continue
                member_target = _safe_zip_target(target, member.filename)
                if member.is_dir():
                    member_target.mkdir(parents=True, exist_ok=True)
                    continue
                if member_target.exists() and not overwrite:
                    raise FileSystemOperationError(f"Destination already exists: {member_target}")
                member_target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member, "r") as source, member_target.open("wb") as dest:
                    shutil.copyfileobj(source, dest)
        return {"path": str(target), "kind": "directory", "sha256": sha256_bytes(raw_zip)}
    raise FileSystemOperationError(f"Unknown package kind: {kind}")


def execute_fs_operation(op: str, payload: dict[str, Any]) -> dict[str, Any]:
    if op == "fs.stat":
        return stat_path(str(payload["path"]))
    if op == "fs.list":
        return list_path(str(payload["path"]))
    if op == "fs.read":
        return read_file(str(payload["path"]))
    if op == "fs.write":
        return write_file(
            str(payload["path"]),
            content_b64=payload.get("content_b64"),
            text=payload.get("text"),
            overwrite=bool(payload.get("overwrite", True)),
            mkdirs=bool(payload.get("mkdirs", True)),
        )
    if op == "fs.mkdir":
        return mkdir_path(str(payload["path"]))
    if op == "fs.delete":
        return delete_path(str(payload["path"]), recursive=bool(payload.get("recursive", False)))
    if op == "fs.move":
        return move_path(str(payload["src"]), str(payload["dst"]), overwrite=bool(payload.get("overwrite", False)))
    if op == "fs.copy":
        return copy_path(str(payload["src"]), str(payload["dst"]), overwrite=bool(payload.get("overwrite", False)))
    if op == "fs.push":
        return unpack_package(
            payload["package"],
            str(payload["path"]),
            overwrite=bool(payload.get("overwrite", True)),
        )
    if op == "fs.pull":
        return {"package": pack_path(str(payload["path"]))}
    raise FileSystemOperationError(f"Unsupported file-system operation: {op}")
