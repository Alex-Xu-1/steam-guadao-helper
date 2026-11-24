"""账本备份与恢复。

备份是一个 zip：ledger.db（用 SQLite 自带的在线备份接口拷出，写入中也是一致的快照）+ config.json。
回测用的 SkinPan 快照（snapshots.db）不进备份：它会越来越大，丢了也只是少些回测数据。
config.json 里的 ITAD Key 不进备份（备份文件可能被拷到别处）；恢复时保留你当前填的 Key。
恢复前会先自动备份一次当前状态，恢复错了还能退回去。
"""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import flow, ledger, paths

KEEP_AUTO = 14            # 自动备份最多留这么多个，更早的删掉；手动备份不自动删
SECRET_KEYS = ("itad_key", "csqaq_token")
NAME_RE = re.compile(r"^guadao-\d{8}-\d{6}(?:-\d+)?-(auto|manual|before-restore)\.zip$")
_lock = threading.Lock()


class BackupError(flow.FlowError):
    pass


def backup_dir() -> Path:
    d = paths.DATA / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _public_config() -> dict[str, Any]:
    cfg = paths.load_config()
    for k in SECRET_KEYS:
        cfg.pop(k, None)
    return cfg


def create(kind: str = "manual") -> dict[str, Any]:
    if kind not in ("auto", "manual", "before-restore"):
        raise BackupError("未知的备份类型")
    with _lock:
        d = backup_dir()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = d / f"guadao-{stamp}-{kind}.zip"
        i = 1
        while path.exists():  # 同一秒内连续备份
            path = d / f"guadao-{stamp}-{i}-{kind}.zip"
            i += 1
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "ledger.db"
            src = ledger.connect()
            dst = sqlite3.connect(snap)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            part = path.with_suffix(".part")
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(snap, "ledger.db")
                z.writestr("config.json", json.dumps(_public_config(), ensure_ascii=False, indent=2))
                z.writestr("meta.json", json.dumps({"created": datetime.now().isoformat(timespec="seconds"),
                                                    "kind": kind, "format": 1}))
            part.replace(path)
        if kind == "auto":
            _prune()
    return _info(path)


def _info(p: Path) -> dict[str, Any]:
    m = NAME_RE.match(p.name)
    st = p.stat()
    return {"name": p.name, "kind": m.group(1) if m else "?", "size": st.st_size,
            "created": datetime.fromtimestamp(st.st_mtime).isoformat(sep=" ", timespec="seconds")}


def list_backups() -> list[dict[str, Any]]:
    d = backup_dir()
    files = [p for p in d.iterdir() if p.is_file() and NAME_RE.match(p.name)]
    # 按修改时间排：同一秒内的第二个备份（文件名带 -1-）按名字排会排错
    return [_info(p) for p in sorted(files, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)]


def _prune() -> None:
    autos = [p for p in backup_dir().iterdir() if NAME_RE.match(p.name) and p.name.endswith("-auto.zip")]
    for p in sorted(autos, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)[KEEP_AUTO:]:
        p.unlink(missing_ok=True)


def last_auto() -> datetime | None:
    autos = [b for b in list_backups() if b["kind"] == "auto"]
    return datetime.fromisoformat(autos[0]["created"]) if autos else None


def auto_backup_if_due(hours: float = 24) -> dict[str, Any] | None:
    """后台每天自动备份一次。"""
    last = last_auto()
    if last and (datetime.now() - last).total_seconds() < hours * 3600:
        return None
    return create("auto")


def _resolve(name: str) -> Path:
    # 只接受本程序生成的文件名，避免 ../ 之类的路径
    if not NAME_RE.match(name or ""):
        raise BackupError("备份文件名不对")
    p = backup_dir() / name
    if not p.is_file():
        raise BackupError("找不到这个备份")
    return p


def restore(name: str) -> dict[str, Any]:
    """用某个备份覆盖当前账本和设置。先自动备份当前状态。"""
    src_zip = _resolve(name)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with zipfile.ZipFile(src_zip) as z:
                names = set(z.namelist())
                if "ledger.db" not in names:
                    raise BackupError("备份里没有账本文件")
                z.extract("ledger.db", tmp)
                cfg = json.loads(z.read("config.json").decode("utf-8")) if "config.json" in names else None
        except (zipfile.BadZipFile, ValueError, KeyError) as exc:
            raise BackupError(f"备份文件损坏：{exc}") from exc
        snap = Path(tmp) / "ledger.db"
        src = sqlite3.connect(snap)
        try:
            ok = src.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.DatabaseError as exc:
            src.close()
            raise BackupError(f"备份里的账本打不开：{exc}") from exc
        if not ok or not {"batches", "lines"} <= tables:
            src.close()
            raise BackupError("备份里的账本不完整，没有恢复")
        if "skinpan_snapshots" in tables:
            # v0.9/v0.9.1 的备份里带着快照；快照现在存在单独的 snapshots.db，恢复账本时不碰它，免得重复导入
            src.execute("DROP TABLE skinpan_snapshots")
            src.commit()
        before = create("before-restore")
        dst = ledger.connect()
        try:
            with flow._db_lock:                 # 和业务写入互斥
                src.backup(dst)                 # 原地覆盖：其他线程之后打开的连接直接看到新数据
                dst.executescript(ledger.SCHEMA)  # 旧备份可能缺后来加的表和列，补上
                ledger._migrate(dst)
        except sqlite3.OperationalError as exc:
            raise BackupError(f"账本正忙（{exc}），请稍后再试。当前状态已备份为 {before['name']}") from exc
        finally:
            dst.close()
            src.close()
    if isinstance(cfg, dict):
        def apply(cur: dict[str, Any]) -> None:
            keep = {k: cur.get(k) for k in SECRET_KEYS if cur.get(k)}
            for k in list(cur):
                if k not in SECRET_KEYS:
                    del cur[k]
            cur.update({k: v for k, v in cfg.items() if k not in SECRET_KEYS})
            cur.update(keep)
        paths.update_config(apply)
    return {"restored": name, "before": before["name"]}
