"""极简 HTTP 工具：只发 GET，只访问公开接口，带缓存和限速。"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .paths import CACHE, ensure_dirs

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

_next_slot: dict[str, float] = {}
_throttle_lock = threading.Lock()


class FetchError(RuntimeError):
    """网络请求失败。status 是 HTTP 状态码（拿不到时为 None），调用方可以据此区分限流、无权限等情况。"""

    def __init__(self, msg: str, status: int | None = None) -> None:
        super().__init__(msg)
        self.status = status


def _throttle(host: str, min_interval: float) -> None:
    """同一网站的请求至少间隔 min_interval 秒。多个线程同时请求时，在锁里依次预约时间点。"""
    if min_interval <= 0:
        return
    with _throttle_lock:
        now = time.time()
        slot = max(now, _next_slot.get(host, 0.0))
        _next_slot[host] = slot + min_interval
    if slot > now:
        time.sleep(slot - now)


def _safe(url: str) -> str:
    """报错信息里只保留网址的主机和路径，去掉查询参数，避免把任何参数（比如 Key）带进日志或界面。"""
    u = urllib.parse.urlparse(url)
    return f"{u.netloc}{u.path}"


def get(url: str, *, min_interval: float = 0.0, timeout: float = 20, retries: int = 2,
        headers: dict[str, str] | None = None, data: bytes | None = None) -> bytes:
    """GET；传了 data 时用 POST 发送（JSON）。"""
    host = urllib.parse.urlparse(url).netloc
    hdrs = {"User-Agent": UA, "Accept": "application/json,text/plain,*/*", "Accept-Encoding": "gzip"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        _throttle(host, min_interval)
        try:
            req = urllib.request.Request(url, headers=hdrs, data=data, method="POST" if data is not None else "GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code == 429:
                time.sleep(15 * (attempt + 1))
                continue
            if exc.code >= 500:
                time.sleep(3 * (attempt + 1))
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(2 * (attempt + 1))
    status = last_err.code if isinstance(last_err, urllib.error.HTTPError) else None
    raise FetchError(f"请求失败：{_safe(url)}（{last_err}）", status=status)


def get_json(url: str, *, cache_seconds: float = 0, min_interval: float = 0.0, refresh: bool = False,
             **kw: Any) -> Any:
    """refresh=True：不读缓存、直接请求，但仍把新结果写进缓存，后面的调用能拿到最新值。"""
    ensure_dirs()
    key = hashlib.sha1(url.encode()).hexdigest()[:20]
    path = CACHE / f"{key}.json"
    if (not refresh and cache_seconds > 0 and path.exists()
            and time.time() - path.stat().st_mtime < cache_seconds):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    data = json.loads(get(url, min_interval=min_interval, **kw).decode("utf-8"))
    if cache_seconds > 0:
        try:
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return data


def post_json(url: str, payload: Any, *, cache_seconds: float = 0, refresh: bool = False, **kw: Any) -> Any:
    """POST 一段 JSON 并解析返回的 JSON。缓存按“网址 + 请求体”区分。请求头不参与缓存键，所以 Key 不会出现在文件名里。"""
    ensure_dirs()
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    key = hashlib.sha1(url.encode() + b"\n" + body).hexdigest()[:20]
    path = CACHE / f"{key}.json"
    if (not refresh and cache_seconds > 0 and path.exists()
            and time.time() - path.stat().st_mtime < cache_seconds):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    data = json.loads(get(url, data=body, **kw).decode("utf-8"))
    if cache_seconds > 0:
        try:
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return data


def get_text(url: str, **kw: Any) -> str:
    return get(url, **kw).decode("utf-8", errors="replace")
