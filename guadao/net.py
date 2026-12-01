"""极简 HTTP 工具：只访问公开接口，带缓存、限速和统一的错误类型。"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .paths import CACHE, ensure_dirs
from .log import log

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
# Steam 社区（市场价格、库存）对“自称浏览器、却没有浏览器其他特征”的请求几乎每次都回 429。
# 2026-11-23 实测：同一 IP 交替请求，浏览器 UA → 429，如实说明是本程序的 UA → 200。所以对这些主机如实报身份。
APP_UA = "guadao/1 (local Steam balance helper; public market data only)"
HONEST_UA_HOSTS = ("steamcommunity.com",)

# 这些请求头里放着 Key：重定向到别的主机时一律去掉，不把 Key 转发给第三方
SENSITIVE_HEADERS = {"itad-api-key", "apitoken", "authorization", "cookie"}

_next_slot: dict[str, float] = {}
_throttle_lock = threading.Lock()

# v0.19 断路器：Steam 社区回 429 后，同一个接口一段时间内不再发请求（2026-12-01 实测：挂单监控每 30 分钟照常请求，
# 12 小时 135 次 429、1 次成功，还可能拖长整个 IP 的限流）。连续 429 依次加倍，这个接口成功一次清零；只存在内存里。
# 按“主机 + 第一段路径”分开记（审查 M1）：库存（/inventory）和市场（/market）是两套限流，
# 一个成功不能把另一个的档位清零，否则挂单监控每轮“库存 200、查价 429”，档位永远升不上去。
BREAKER_HOSTS = ("steamcommunity.com",)
BREAKER_STEPS_MIN = (10, 20, 40, 80, 120)
MARKET = "steamcommunity.com/market"
INVENTORY = "steamcommunity.com/inventory"
_breaker: dict[str, dict[str, float]] = {}
_breaker_lock = threading.Lock()


def _breaker_key(url: str) -> str | None:
    u = urllib.parse.urlparse(url)
    for h in BREAKER_HOSTS:
        if u.netloc == h or u.netloc.endswith("." + h):
            seg = u.path.strip("/").split("/", 1)[0]
            return f"{h}/{seg}"
    return None


def breaker_until(key: str = MARKET) -> float:
    """这个接口冷却到什么时候（时间戳）；没在冷却返回 0。"""
    with _breaker_lock:
        st = _breaker.get(key)
        return st["until"] if st and st["until"] > time.time() else 0.0


def breaker_open(key: str = MARKET) -> bool:
    return breaker_until(key) > 0


def _breaker_trip(key: str) -> float:
    """记一次 429，返回这次冷却的分钟数。已经在冷却时（在途的并发请求）不再升档（审查 L1）。"""
    with _breaker_lock:
        now = time.time()
        st = _breaker.setdefault(key, {"until": 0.0, "step": 0})
        if st["until"] > now:
            return round((st["until"] - now) / 60)
        mins = BREAKER_STEPS_MIN[min(int(st["step"]), len(BREAKER_STEPS_MIN) - 1)]
        st["step"] += 1
        st["until"] = now + mins * 60
        return mins


def _breaker_ok(key: str) -> None:
    with _breaker_lock:
        _breaker.pop(key, None)


def breaker_reset() -> None:
    with _breaker_lock:
        _breaker.clear()


def _cooling_text(until: float) -> str:
    return f"Steam 限流中，约 {time.strftime('%H:%M', time.localtime(until))} 后再试"


def cooling_message(key: str = MARKET) -> str:
    until = breaker_until(key)
    return _cooling_text(until) if until else ""


def _check_breaker(key: str | None) -> None:
    until = breaker_until(key) if key else 0.0   # 只取一次，避免恰好到期时提示是空串（审查 N2）
    if until:
        raise FetchError(_cooling_text(until), status=429, kind="ratelimit", cooling=True)


class FetchError(RuntimeError):
    """网络请求失败。

    status：HTTP 状态码（拿不到时为 None）。
    kind：network（断网、超时、DNS）/ ratelimit（429）/ forbidden（401、403）/ http（其他状态码）/
          badjson（返回的不是 JSON，比如空内容或网页）/ busy（对方返回了“正忙”之类的错误对象）。调用方据此给出准确的提示。
    """

    def __init__(self, msg: str, status: int | None = None, kind: str | None = None, cooling: bool = False) -> None:
        super().__init__(msg)
        self.status = status
        self.cooling = cooling  # True：断路器在冷却，这次根本没有发请求
        if kind is None:
            kind = ("network" if status is None else "ratelimit" if status == 429
                    else "forbidden" if status in (401, 403) else "http")
        self.kind = kind


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlparse(newurl).netloc != urllib.parse.urlparse(req.full_url).netloc:
            for h in list(new.headers):
                if h.lower() in SENSITIVE_HEADERS:
                    del new.headers[h]
        return new


_opener = urllib.request.build_opener(_SafeRedirect)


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
    path = u.path
    if u.netloc.endswith("steamcommunity.com"):
        # /id/<自定义名>、/profiles/<ID>、/inventory/<ID> 都能定位到用户，日志里不需要
        path = re.sub(r"^/(id|profiles|inventory)/[^/]+", r"/\1/***", path)
    return f"{u.netloc}{path}"


def get(url: str, *, min_interval: float = 0.0, timeout: float = 20, retries: int = 2,
        headers: dict[str, str] | None = None, data: bytes | None = None) -> bytes:
    """GET；传了 data 时用 POST 发送（JSON）。"""
    host = urllib.parse.urlparse(url).netloc
    honest = any(host == h or host.endswith("." + h) for h in HONEST_UA_HOSTS)
    hdrs = {"User-Agent": APP_UA if honest else UA, "Accept": "application/json,text/plain,*/*", "Accept-Encoding": "gzip"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    last_err: Exception | None = None
    where = _safe(url)
    method = "POST" if data is not None else "GET"
    bkey = _breaker_key(url)
    _check_breaker(bkey)
    for attempt in range(retries + 1):
        _throttle(host, min_interval)
        _check_breaker(bkey)   # 排队等时间槽期间断路器可能已经打开（审查 L1）
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers=hdrs, data=data, method=method)
            with _opener.open(req, timeout=timeout) as resp:
                body = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                log.debug("%s %s → %s %d 字节 %.0fms%s", method, where, resp.status, len(body),
                          (time.time() - t0) * 1000, f"（第 {attempt + 1} 次）" if attempt else "")
                if bkey:
                    _breaker_ok(bkey)
                return body
        except urllib.error.HTTPError as exc:
            last_err = exc
            ms = (time.time() - t0) * 1000
            if exc.code == 429 and bkey:
                mins = _breaker_trip(bkey)
                log.warning("%s %s → 429 限流 %.0fms，%d 分钟内不再请求这个接口", method, where, ms, mins)
                break
            if exc.code == 429:
                wait = 15 * (attempt + 1)
                log.warning("%s %s → 429 限流 %.0fms（第 %d/%d 次）%s", method, where, ms, attempt + 1, retries + 1,
                            f"，等 {wait} 秒重试" if attempt < retries else "，不再重试")
                if attempt < retries:
                    time.sleep(wait)
                continue
            if exc.code >= 500:
                log.warning("%s %s → %s %.0fms（第 %d/%d 次）", method, where, exc.code, ms, attempt + 1, retries + 1)
                if attempt < retries:
                    time.sleep(3 * (attempt + 1))
                continue
            log.warning("%s %s → %s %.0fms", method, where, exc.code, ms)
            break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            # ValueError：gzip 内容损坏等
            last_err = exc
            log.warning("%s %s → 网络错误 %s（第 %d/%d 次）", method, where, exc, attempt + 1, retries + 1)
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    status = last_err.code if isinstance(last_err, urllib.error.HTTPError) else None
    raise FetchError(f"请求失败：{where}（{last_err}）", status=status)


def cache_path(key_material: bytes) -> Path:
    return CACHE / f"{hashlib.sha1(key_material).hexdigest()[:20]}.json"


def drop_cache(url: str) -> None:
    """删掉某个 GET 请求的缓存（例如不想长期缓存“没找到”这种结果）。"""
    try:
        cache_path(url.encode()).unlink()
    except OSError:
        pass


def _read_cache(path: Path, max_age: float | None) -> tuple[bool, Any]:
    if not path.exists():
        return False, None
    if max_age is not None and time.time() - path.stat().st_mtime >= max_age:
        return False, None
    try:
        return True, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, None


def _write_cache(path: Path, data: Any) -> None:
    """先写临时文件再替换，别的线程不会读到写了一半的缓存。"""
    try:
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _parse(raw: bytes, url: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise FetchError(f"返回的不是 JSON 数据：{_safe(url)}（可能被限流或拦截，请稍后再试）", status=200, kind="badjson")


def _cached_request(path: Path, url: str, fetch, cache_seconds: float, refresh: bool, stale_ok: bool,
                    reject=None) -> Any:
    ensure_dirs()
    if not refresh and cache_seconds > 0:
        hit, data = _read_cache(path, cache_seconds)
        if hit and reject:
            # 旧版本可能已经把错误回复写进了缓存（v0.16 复核：CSQAQ 的 POST 没传 reject）：这种缓存当没命中
            try:
                bad = reject(data)
            except FetchError as exc:
                bad = str(exc)
            if bad:
                log.info("缓存里是错误回复（%s），重新请求 %s", bad, _safe(url))
                hit = False
        if hit:
            log.debug("缓存命中 %s", _safe(url))
            return data
    try:
        data = _parse(fetch(), url)
        # reject(data) 返回说明文字时，这份数据不能用（比如 SkinPan 的 {"error":"busy"}）：不写缓存，按失败处理。
        # reject 也可以自己抛 FetchError，带上更准确的 kind（CSQAQ 的 401 / 429）
        why = reject(data) if reject else None
        if why:
            raise FetchError(why, status=200, kind="busy")
    except FetchError:
        if stale_ok:
            hit, data = _read_cache(path, None)  # 请求失败时用过期缓存，总比没有强
            if hit:
                log.warning("请求失败，改用过期缓存 %s", _safe(url))
                return data
        raise
    if cache_seconds > 0:
        _write_cache(path, data)
    return data


def get_json(url: str, *, cache_seconds: float = 0, min_interval: float = 0.0, refresh: bool = False,
             stale_ok: bool = False, reject=None, **kw: Any) -> Any:
    """GET 并解析 JSON。refresh=True：不读缓存、直接请求，但仍把新结果写进缓存。
    stale_ok=True：请求失败时退回过期的缓存。返回的不是 JSON 时抛 FetchError(kind="badjson")。"""
    return _cached_request(cache_path(url.encode()), url, lambda: get(url, min_interval=min_interval, **kw),
                           cache_seconds, refresh, stale_ok, reject)


def post_json(url: str, payload: Any, *, cache_seconds: float = 0, refresh: bool = False,
              stale_ok: bool = False, reject=None, **kw: Any) -> Any:
    """POST 一段 JSON 并解析返回的 JSON。缓存按“网址 + 请求体”区分。请求头不参与缓存键，所以 Key 不会出现在文件名里。"""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return _cached_request(cache_path(url.encode() + b"\n" + body), url, lambda: get(url, data=body, **kw),
                           cache_seconds, refresh, stale_ok, reject)


def get_text(url: str, **kw: Any) -> str:
    return get(url, **kw).decode("utf-8", errors="replace")
