"""Sao lưu / khôi phục profile thành file .tar.gz.

Cấu trúc archive:
  manifest.json   {"format": 1, "name": ..., "meta": {...}, "has_cli": bool}
  data/...        user-data-dir (bỏ cache)
  cli/...         CLAUDE_CONFIG_DIR (nếu chọn)
"""
from __future__ import annotations

import io
import json
import os
import shutil
import tarfile
import tempfile
from typing import Callable

from . import cli_auth
from .profiles import CLONE_EXCLUDES, ProfileError, ProfileManager, normalize_name, validate_name

FORMAT = 1
CLI_EXCLUDES = {"shell-snapshots", "statsig", "todos", "debug", "telemetry", "cache"}


def export_profile(pm: ProfileManager, name: str, dest: str, *, include_data: bool = True,
                   include_cli: bool = True, include_credentials: bool = False,
                   progress: Callable[[str], None] | None = None) -> str:
    meta = pm.store.get(name)
    data_dir = pm.data_dir(name)
    cli_dir = cli_auth.config_dir(pm.s, name, meta)
    has_cli = bool(include_cli and cli_dir and os.path.isdir(cli_dir))

    def data_filter(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        rel = ti.name.split("/", 2)
        if len(rel) >= 2 and rel[0] == "data":
            top = rel[1]
            if top in CLONE_EXCLUDES or top.startswith("Singleton"):
                return None
        if progress and ti.isdir():
            progress(ti.name)
        return ti

    def cli_filter(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        rel = ti.name.split("/")
        if len(rel) >= 2 and rel[1] in CLI_EXCLUDES:
            return None
        if not include_credentials and os.path.basename(ti.name) == ".credentials.json":
            return None
        if ti.name.endswith(".lock"):
            return None
        return ti

    manifest = {"format": FORMAT, "name": name, "meta": meta, "has_cli": has_cli,
                "has_data": include_data and os.path.isdir(data_dir),
                "credentials": include_credentials}
    tmp = dest + ".part"
    try:
        with tarfile.open(tmp, "w:gz") as tar:
            raw = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
            ti = tarfile.TarInfo("manifest.json")
            ti.size = len(raw)
            ti.mode = 0o600
            tar.addfile(ti, io.BytesIO(raw))
            if manifest["has_data"]:
                tar.add(data_dir, arcname="data", filter=data_filter)
            if has_cli:
                tar.add(cli_dir, arcname="cli", filter=cli_filter)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return dest


def read_manifest(path: str) -> dict:
    with tarfile.open(path, "r:gz") as tar:
        m = tar.extractfile("manifest.json")
        if m is None:
            raise ProfileError("Archive không có manifest.json")
        data = json.loads(m.read().decode("utf-8"))
    if data.get("format") != FORMAT:
        raise ProfileError("Định dạng archive không được hỗ trợ")
    return data


def import_profile(pm: ProfileManager, path: str, new_name: str = "", *,
                   desktop_shortcut: bool = True, progress: Callable[[str], None] | None = None) -> str:
    manifest = read_manifest(path)
    name = normalize_name(new_name or manifest.get("name", ""))
    err = validate_name(name)
    if err:
        raise ProfileError(err)
    if pm.exists(name):
        raise ProfileError(f"Profile '{name}' đã tồn tại — chọn tên khác.")
    meta = manifest.get("meta") or {}
    cli_meta = dict(meta.get("cli") or {})
    if cli_meta.get("mode") == "custom":
        cli_meta.update(mode="isolated", custom_dir="")
    cli_meta["wrapper"] = False
    meta["cli"] = cli_meta
    pm.store.set(name, meta)
    cli_dir = cli_auth.config_dir(pm.s, name, pm.store.get(name))
    if manifest.get("has_cli") and cli_dir and os.path.exists(cli_dir):
        raise ProfileError(f"Thư mục CLI {cli_dir} đã tồn tại.")

    staging = tempfile.mkdtemp(prefix=".import-", dir=pm.s.dummy_root if os.path.isdir(pm.s.dummy_root) else None)
    try:
        with tarfile.open(path, "r:gz") as tar:
            for member in tar:
                if progress and member.isdir():
                    progress(member.name)
                tar.extract(member, staging, filter="data")
        src_data = os.path.join(staging, "data")
        os.makedirs(pm.s.dummy_root, exist_ok=True)
        if os.path.isdir(src_data):
            shutil.move(src_data, pm.data_dir(name))
        else:
            os.makedirs(pm.data_dir(name), exist_ok=True)
        src_cli = os.path.join(staging, "cli")
        if os.path.isdir(src_cli) and cli_dir:
            os.makedirs(os.path.dirname(cli_dir), exist_ok=True)
            shutil.move(src_cli, cli_dir)
            os.chmod(cli_dir, 0o700)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    pm.write_integration(name, desktop_shortcut=desktop_shortcut)
    return name
