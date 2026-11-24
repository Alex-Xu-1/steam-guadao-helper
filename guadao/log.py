"""运行日志：data/logs/guadao.log（滚动，2 MB × 5 个文件）。

用法：其他模块 `from .log import log`，然后 `log.info(...)`。App 启动时调用 setup()；
没调用 setup() 时（测试、命令行）日志什么都不写。

隐私：写入文件前统一脱敏——
- 页面令牌 `t=...`、`X-Guadao-Token` 的值
- 32 位以上的十六进制串（ITAD API Key 等）
- 17 位 Steam ID 只保留末 4 位
网址由调用方先用 net._safe() 去掉查询参数，这里再兜一层底。
"""

from __future__ import annotations

import logging
import re
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

log = logging.getLogger("guadao")
log.addHandler(logging.NullHandler())
log.propagate = False

MAX_BYTES = 2 * 1024 * 1024
BACKUPS = 4
FILE_NAME = "guadao.log"

# 边界不用 \b：Python 把汉字也当成“单词字符”，“资料7656…读取失败”这种紧挨中文的内容 \b 匹配不到
_NB = r"(?<![0-9A-Za-z])"
_NA = r"(?![0-9A-Za-z])"
_REDACT = [
    (re.compile(r"([?&]t=)[\w\-]+"), r"\1***"),
    (re.compile(r"(X-Guadao-Token['\"]?\s*[:=]\s*['\"]?)[\w\-]+", re.I), r"\1***"),
    (re.compile(r"(ApiToken['\"]?\s*[:=]\s*['\"]?)[\w\-]+", re.I), r"\1***"),
    (re.compile(_NB + r"[0-9a-fA-F]{32,}" + _NA), "<hex已隐藏>"),
    (re.compile(_NB + r"7656119\d{6}(\d{4})" + _NA), r"7656119…\1"),
    # 自定义个人资料链接 steamcommunity.com/id/<名字> 能直接定位到人，整段隐藏
    (re.compile(r"(steamcommunity\.com/id/)[^/\s?#\"']+", re.I), r"\1***"),
    # 本机路径里的 macOS 用户名
    (re.compile(r"/Users/[^/\s\"']+"), "~"),
]


_SECRETS: set[str] = set()


def add_secret(value: str) -> None:
    """登记一个要在日志里遮掉的原文（比如 CSQAQ 令牌：24 位字母数字，上面的规则遮不住）。"""
    if value and len(value) >= 8:
        _SECRETS.add(value)


def redact(text: str) -> str:
    for s in _SECRETS:
        if s in text:
            text = text.replace(s, "<令牌已隐藏>")
    for pat, rep in _REDACT:
        text = pat.sub(rep, text)
    return text


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


_lock = threading.Lock()
_handler: RotatingFileHandler | None = None
log_dir: Path | None = None


def setup(directory: Path, level: int = logging.DEBUG) -> Path:
    """把日志写到 directory/guadao.log。重复调用时换到新目录（测试用）。"""
    global _handler, log_dir
    with _lock:
        directory.mkdir(parents=True, exist_ok=True)
        if _handler is not None:
            log.removeHandler(_handler)
            _handler.close()
        h = RotatingFileHandler(directory / FILE_NAME, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        h.setFormatter(_Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(module)s: %(message)s"))
        log.addHandler(h)
        log.setLevel(level)
        _handler, log_dir = h, directory
    return directory / FILE_NAME


def shutdown() -> None:
    """关掉文件句柄（测试清理临时目录前调用）。"""
    global _handler, log_dir
    with _lock:
        if _handler is not None:
            log.removeHandler(_handler)
            _handler.close()
        _handler, log_dir = None, None


def files() -> list[Path]:
    """当前所有日志文件，最新的在前。"""
    if log_dir is None or not log_dir.exists():
        return []
    return sorted(log_dir.glob(FILE_NAME + "*"), key=lambda p: p.stat().st_mtime, reverse=True)


def tail(n: int = 200) -> list[str]:
    fs = files()
    if not fs:
        return []
    try:
        return fs[0].read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []
