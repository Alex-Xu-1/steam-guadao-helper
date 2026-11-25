"""v0.15：CSQAQ 数据开放 API（csqaq.com，国内、免费、非商用）。

用途：饰品在 BUFF / Steam 的历史价格（周波动、7 日 / 30 日走势）、多件饰品的现价（持仓监控）。
文档：https://docs.csqaq.com（2026-11-24 通读，接口说明见 docs/计划-v0.15.md）。

- 认证：请求头 ApiToken（在 csqaq.com 注册后在头像里查看）+ 绑定本机 IP 白名单；令牌存在 config.json 的
  csqaq_token（文件权限 600），界面只显示末 4 位，日志里遮掉原文。
- 频率：每个 IP 1 次/秒、不限次数。这里统一隔 1.1 秒以上；429 / 503 退避 1 → 2 → 4 … 分钟，最多 30 分钟。
- 没填令牌时这个模块什么都不请求，调用方照旧用 SkinPan 和自己的快照。
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime
from typing import Any

from . import ledger, log as logmod
from .log import log
from .net import FetchError, get_json, post_json
from .paths import load_config

BASE = "https://api.csqaq.com/api/v1"
MIN_INTERVAL = 1.1
BACKOFF_START = 60
BACKOFF_MAX = 30 * 60
ID_TTL_DAYS = 30            # 名字 → good_id 的映射（找不到的也记，7 天后再查）
MISS_TTL_DAYS = 7
CHART_CACHE = 12 * 3600
PRICE_CACHE = 10 * 60
PLAT = {"buff": 1, "youpin": 2, "steam": 3, "c5": 4}
AUTH_HINT = ("CSQAQ 不认这个令牌，或者本机 IP 不在白名单里。请到 csqaq.com 点头像 → 查看 ApiToken 核对，"
             "或者在“准备与设置”里点“绑定本机 IP”。")

_lock = threading.Lock()
_state = {"backoff": 0.0, "until": 0.0, "last_error": ""}


def token() -> str:
    t = (load_config().get("csqaq_token") or "").strip()
    if t:
        logmod.add_secret(t)  # 日志里出现令牌原文时遮掉
    return t


def enabled() -> bool:
    return bool(token())


def status() -> dict[str, Any]:
    wait = max(0, int(_state["until"] - time.time()))
    return {"enabled": enabled(), "backoff_s": wait, "last_error": _state["last_error"]}


def _check(data: Any, path: str) -> Any:
    """CSQAQ 有时 HTTP 200、错误码写在 JSON 的 code 里。"""
    if not isinstance(data, dict):
        raise FetchError(f"CSQAQ 返回的不是 JSON：{path}", status=200, kind="badjson")
    code = data.get("code")
    if code in (200, "200", None) and "data" in data:
        return data["data"]
    if code in (400, 401, "400", "401"):
        raise FetchError(AUTH_HINT, status=401, kind="forbidden")
    if code in (429, "429"):
        raise FetchError("CSQAQ 请求太快", status=429, kind="ratelimit")
    if code in (503, "503"):
        raise FetchError("CSQAQ 网关忙", status=503, kind="busy")
    raise FetchError(f"CSQAQ 返回错误 {code}：{str(data.get('msg') or '')[:80]}", status=200, kind="http")


def _reject(data: Any) -> str | None:
    """不要把错误回复写进缓存（也不要用缓存里的错误回复）：错误码按 _check 的口径抛出，kind 不变（401 → forbidden、429 → ratelimit）。"""
    if isinstance(data, dict) and data.get("code") not in (200, "200", None):
        _check(data, "")
        return f"CSQAQ 返回 {data.get('code')}"
    return None


def call(path: str, body: dict[str, Any] | None = None, query: str = "", cache_seconds: float = 0,
         refresh: bool = False) -> Any:
    """发一次请求（GET 或 POST JSON）。返回 data 字段。没有令牌、正在退避时抛 FetchError。"""
    tok = token()
    if not tok:
        raise FetchError("没有填 CSQAQ 令牌", kind="forbidden")
    now = time.time()
    if now < _state["until"]:
        raise FetchError(f"CSQAQ 限流，{int(_state['until'] - now)} 秒后再试", status=429, kind="ratelimit")
    url = BASE + path + (("?" + query) if query else "")
    headers = {"ApiToken": tok}
    try:
        with _lock:  # 一次只发一个请求，全局 1.1 秒间隔（net._throttle 按主机名计时）
            if body is None:
                data = get_json(url, cache_seconds=cache_seconds, refresh=refresh, min_interval=MIN_INTERVAL,
                                retries=0, headers=headers, reject=_reject)
            else:
                data = post_json(url, body, cache_seconds=cache_seconds, refresh=refresh, min_interval=MIN_INTERVAL,
                                 retries=0, headers=headers, reject=_reject)
        out = _check(data, path)
    except FetchError as exc:
        if exc.status in (429, 503) or exc.kind in ("ratelimit", "busy"):
            _state["backoff"] = min(BACKOFF_MAX, _state["backoff"] * 2 if _state["backoff"] else BACKOFF_START)
            _state["until"] = time.time() + _state["backoff"]
            _state["last_error"] = f"CSQAQ 限流，{int(_state['backoff'] // 60) or 1} 分钟后再试"
            log.warning("CSQAQ %s → 限流 / 忙，退避 %d 秒", path, _state["backoff"])
        elif exc.status in (400, 401, 403) or exc.kind == "forbidden":
            _state["last_error"] = AUTH_HINT
            raise FetchError(AUTH_HINT, status=401, kind="forbidden") from exc
        else:
            _state["last_error"] = str(exc)[:120]
        raise
    _state["backoff"] = 0.0
    _state["last_error"] = ""
    return out


# ---------------- 名字 → good_id ----------------

def good_id(name: str) -> int | None:
    """按 market_hash_name 找 CSQAQ 的 good_id；找不到返回 None（新上市的饰品可能还没收录）。结果记在账本里。"""
    con = ledger.connect()
    r = con.execute("SELECT good_id, checked_at FROM csqaq_ids WHERE name=?", (name,)).fetchone()
    if r:
        age = (datetime.now() - datetime.fromisoformat(r["checked_at"])).days
        if (r["good_id"] and age < ID_TTL_DAYS) or (not r["good_id"] and age < MISS_TTL_DAYS):
            return r["good_id"]
    data = call("/info/get_good_id", {"page_index": 1, "page_size": 50, "search": name}, cache_seconds=3600)
    rows = (data or {}).get("data") or {} if isinstance(data, dict) else {}
    gid = None
    for k, v in (rows.items() if isinstance(rows, dict) else []):
        if isinstance(v, dict) and v.get("market_hash_name") == name:
            gid = int(v.get("id") or k)
            break
    con.execute("INSERT OR REPLACE INTO csqaq_ids(name, good_id, checked_at) VALUES (?,?,?)", (name, gid, ledger.now()))
    con.commit()
    return gid


# ---------------- 历史价格 ----------------

def chart(gid: int, platform: str = "steam", period: int = 90, refresh: bool = False) -> list[tuple[float, float]]:
    """单件饰品的出售价历史：[(unix 秒, 价格元), …]，按时间排序，去掉单点异常。"""
    data = call("/info/chart", {"good_id": gid, "key": "sell_price", "platform": PLAT[platform], "period": period,
                                "style": "all_style"}, cache_seconds=CHART_CACHE, refresh=refresh)
    ts = (data or {}).get("timestamp") or []
    px = (data or {}).get("main_data") or []
    pts = sorted((t / 1000, float(p)) for t, p in zip(ts, px) if isinstance(p, (int, float)) and p > 0)
    return clean(pts)


SPIKE = 0.4   # 相邻点涨跌超过 40%、下一个点又回去：当成单点异常去掉


def clean(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(pts) < 3:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        prev, cur, nxt = out[-1][1], pts[i][1], pts[i + 1][1]
        up, back = cur / prev - 1, nxt / cur - 1
        if abs(up) > SPIKE and abs(back) > SPIKE * 0.7 and (up > 0) != (back > 0):
            continue
        out.append(pts[i])
    out.append(pts[-1])
    return out


def change(pts: list[tuple[float, float]], days: float) -> float | None:
    """最近一个点相对 days 天前（最接近的点，误差不超过 days 的一半）的涨跌。"""
    if len(pts) < 2:
        return None
    t1, p1 = pts[-1]
    target = t1 - days * 86400
    t0, p0 = min(pts, key=lambda x: abs(x[0] - target))
    if abs(t0 - target) > days * 86400 / 2 or t0 >= t1:
        return None
    return round(p1 / p0 - 1, 4)


def trends(name: str) -> dict[str, Any] | None:
    """一件饰品的 Steam 7 日涨跌、BUFF 7 日涨跌（都按 CSQAQ 的历史价）。名字不在 CSQAQ 库里返回 None。"""
    gid = good_id(name)
    if not gid:
        return None
    steam = chart(gid, "steam", 30)
    buff = chart(gid, "buff", 7)
    return {"good_id": gid, "steam7": change(steam, 7), "buff7": change(buff, 7), "steam_last": steam[-1][1] if steam else None,
            "buff_last": buff[-1][1] if buff else None}


def daily(pts: list[tuple[float, float]]) -> dict[str, float]:
    """按本地日期合并成每天一个价（当天几个点取中位数）。"""
    days: dict[str, list[float]] = {}
    for t, p in pts:
        days.setdefault(datetime.fromtimestamp(t).date().isoformat(), []).append(p)
    return {d: sorted(v)[len(v) // 2] for d, v in days.items()}


# ---------------- 现价（批量） ----------------

def prices(names: list[str]) -> dict[str, dict[str, Any]]:
    """多件饰品的现价：{名字: {steam, buff, youpin, steam_num, buff_num}}；不在库里的不出现。每 50 个名字一次请求。"""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(names), 50):
        part = sorted(set(names[i:i + 50]))
        data = call("/goods/getPriceByMarketHashName", {"marketHashNameList": part}, cache_seconds=PRICE_CACHE)
        ok = (data or {}).get("success") or {} if isinstance(data, dict) else {}
        for n, v in ok.items():
            if isinstance(v, dict) and v.get("steamSellPrice"):
                out[n] = {"steam": float(v["steamSellPrice"]), "steam_num": v.get("steamSellNum"),
                          "buff": v.get("buffSellPrice"), "buff_num": v.get("buffSellNum"),
                          "youpin": v.get("yyypSellPrice")}
    return out


def bind_ip() -> str:
    """把当前 IP 绑到令牌的白名单（用户在设置页点按钮才调用；CSQAQ 限制 30 秒一次）。"""
    data = call("/sys/bind_local_ip", {})
    return str(data or "已绑定")


def check() -> str:
    """保存令牌时验证一次：返回空字符串表示可用，否则是给用户看的说明。"""
    try:
        call("/info/get_good_id", {"page_index": 1, "page_size": 1, "search": "AK-47"}, cache_seconds=0)
        return ""
    except FetchError as exc:
        return str(exc)


def log_vol(pts: dict[str, float]) -> float | None:
    """按天价格算周波动：日对数收益标准差 × √7（和 history.stats 口径一致时用）。"""
    days = sorted(pts)
    rets = [math.log(pts[b] / pts[a]) for a, b in zip(days, days[1:]) if pts[a] > 0 and pts[b] > 0]
    if len(rets) < 10:
        return None
    m = sum(rets) / len(rets)
    return round(math.sqrt(sum((r - m) ** 2 for r in rets) / len(rets)) * math.sqrt(7), 4)
