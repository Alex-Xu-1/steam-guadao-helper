"""本地服务：给图形界面提供静态页面和 JSON 接口。只监听 127.0.0.1，每个接口都要带启动令牌。"""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import __version__, backtest, backtest_hist, backup, diag, events, flow, history, market, ui, wish
from . import log as logmod
from .log import log
from . import net
from .net import FetchError
from .paths import WEB, load_config
from . import paths as _paths


STEAM_STORE_RE = re.compile(r"steam://store/([0-9]{1,10})")  # 只认 ASCII 数字


def steam_client_installed() -> bool:
    from pathlib import Path
    return any(p.exists() for p in (Path("/Applications/Steam.app"), Path.home() / "Applications" / "Steam.app"))


def paths_logs():
    return _paths.LOGS

ALLOWED_OPEN_HOSTS = (
    "steamcommunity.com", "store.steampowered.com", "help.steampowered.com",
    "buff.163.com", "www.youpin898.com", "youpin898.com", "skinpan.com",
    "github.com", "raw.githubusercontent.com", "claude.ai", "isthereanydeal.com",
)


# ======================= 后台任务 =======================

class Jobs:
    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start(self, kind: str, fn: Callable[[Callable[[int, int, str], None]], Any]) -> str:
        """kind 相同的任务正在运行时直接返回那个任务的 id（避免重复点击开出两个同样的任务）。
        需要区分对象时把对象写进 kind，例如 "receive:3"。"""
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "kind": kind, "state": "running", "progress": 0, "total": 0, "current": "",
               "result": None, "error": None, "started": time.time()}
        with self._lock:
            for other in self._jobs.values():
                if other["kind"] == kind and other["state"] == "running":
                    return other["id"]
            self._jobs[jid] = job
            # 只保留最近 30 个
            for old in sorted(self._jobs.values(), key=lambda j: j["started"])[:-30]:
                self._jobs.pop(old["id"], None)

        def progress(i: int, n: int, cur: str) -> None:
            job.update(progress=i, total=n, current=cur)

        def run() -> None:
            log.info("任务开始 %s（%s）", kind, jid)
            try:
                job["result"] = fn(progress)
                job["state"] = "done"
                log.info("任务完成 %s，用时 %.1f 秒", kind, time.time() - job["started"])
            except (flow.FlowError, FetchError) as exc:
                job["error"], job["state"] = str(exc), "error"
                log.warning("任务失败 %s，用时 %.1f 秒：%s", kind, time.time() - job["started"], exc)
            except Exception as exc:  # pragma: no cover
                log.exception("任务出错 %s", kind)
                job["error"], job["state"] = f"程序出错：{exc}", "error"

        threading.Thread(target=run, daemon=True).start()
        return jid

    def running(self) -> list[str]:
        with self._lock:
            return [j["kind"] for j in self._jobs.values() if j["state"] == "running"]

    def get(self, jid: str) -> dict[str, Any] | None:
        job = self._jobs.get(jid)
        return {k: v for k, v in job.items()} if job else None


# ======================= 服务 =======================

class App:
    def __init__(self, token: str | None = None, idle_timeout: float | None = None) -> None:
        self.token = token or secrets.token_urlsafe(18)
        self.jobs = Jobs()
        self.last_ping = time.time()
        self.idle_timeout = idle_timeout
        self.httpd: ThreadingHTTPServer | None = None
        self.notices: list[dict[str, Any]] = []
        self._notices_lock = threading.Lock()
        self._last_auto_scan = 0.0
        self._basket_retry_at = 0.0
        self.restoring = False
        self._clientlog_seen: dict[str, float] = {}
        self._last_backup_check = 0.0
        self._last_watch = 0.0
        self._last_wish = 0.0

    # ---------- 路由 ----------

    def route(self, method: str, path: str, body: dict[str, Any], query: dict[str, str]) -> Any:
        parts = [p for p in path.split("/") if p][1:]  # 去掉 "api"
        head = parts[0] if parts else ""

        if head == "ping":
            self.last_ping = time.time()
            with self._notices_lock:
                notices, self.notices = self.notices, []
            return {"ok": True, "version": __version__, "notices": notices}
        if head == "shutdown" and method == "POST":
            # 新版本启动时请旧版本退出（只接受带令牌的请求）
            if self.httpd:
                threading.Thread(target=self.httpd.shutdown, daemon=True).start()
            return {"ok": True}
        if head == "state":
            return flow.dashboard()
        if head == "config":
            return flow.update_config(body) if method == "POST" else flow.get_config()
        if head == "profile":
            return flow.verify_profile(body.get("profile", ""))
        if head == "jobs" and len(parts) == 2:
            job = self.jobs.get(parts[1])
            if not job:
                raise flow.FlowError("任务不存在或已过期")
            return job
        if head == "scan":
            limit = int(body.get("limit") or load_config().get("scan_limit") or 25)
            if body.get("limit") and limit != load_config().get("scan_limit"):
                flow.update_config({"scan_limit": limit})  # 记住用户选的复核件数
            # 手动扫描和后台自动扫描用同一个 kind：同时只跑一个，避免两边一起请求 Steam
            kind = body.get("kind")
            if kind and kind != load_config().get("scan_kind"):
                flow.update_config({"scan_kind": kind})  # 记住“倒什么”
            return {"job": self.jobs.start("scan", lambda p: flow.scan(limit=limit, progress=p, kind=kind))}
        if head == "plan":
            target = float(body.get("target") or 0)
            engine = body.get("engine") or "default"
            cands = body.get("candidates")
            kind = body.get("kind")
            return {"job": self.jobs.start(f"plan:{target}:{engine}:{bool(cands)}:{kind}",
                                           lambda p: flow.make_plan(target, engine, cands, p, kind))}
        if head == "totals":
            return flow.totals(body.get("lines") or [])
        if head == "net":
            return {"net_each": flow.net_each(float(body.get("price") or 0))}
        if head == "ledger":
            return flow.ledger_data()
        if head == "export":
            out = flow.export()
            if body.get("reveal"):
                ui.open_file(__import__("pathlib").Path(out["ledger"]).parent)
            return out
        if head == "open":
            return self.open_external(body.get("url", ""))
        if head == "index":
            days = body.get("days", query.get("days", 30))
            return flow.index_data(float(days) if days not in (None, "", "all", 0, "0") else None)
        if head == "blacklist":
            sub = parts[1] if len(parts) > 1 else ""
            if sub == "add":
                return flow.blacklist_add(body.get("name", ""), body.get("name_zh", ""), body.get("reason", ""))
            if sub == "remove":
                return flow.blacklist_remove(body.get("name", ""))
            return flow.blacklist_list()
        if head == "wishlist":
            sub = parts[1] if len(parts) > 1 else ""
            if sub == "search":
                return flow.wishlist_search(body.get("term", ""))
            if sub == "add":
                flow.wishlist_add(int(body["appid"]), body.get("name", ""), body.get("price"), body.get("initial"))
                threading.Thread(target=self._reviews_soon, daemon=True).start()  # 新加的游戏马上补评测
                return wish.wishlist_view()
            if sub == "remove":
                flow.wishlist_remove(int(body["appid"]))
                return wish.wishlist_view()
            if sub == "refresh":
                return {"job": self.jobs.start("wishlist", lambda p: self._notify_all(wish.refresh_all(True, p)))}
            if sub == "import":
                def run_import(p):
                    r = flow.wishlist_import(p)   # 导入就是一次同步；读取失败时报错给界面
                    v = wish.refresh_all(True, p, sync=False)
                    v.update(imported=r.get("imported"), skipped=r.get("skipped"),
                             sync_removed=r.get("removed"), sync_restored=r.get("restored"))
                    return self._notify_all(v)
                return {"job": self.jobs.start("wishimport", run_import)}
            if sub == "detail":
                appid = int(body.get("appid") or query.get("appid") or 0)
                return {"job": self.jobs.start(f"wishdetail:{appid}", lambda p: wish.game_detail(appid))}
            if sub == "alerts":
                tp = body.get("target_price")
                return wish.set_alerts(int(body["appid"]), float(tp) if tp not in (None, "") else None,
                                       bool(body.get("alert_on_low")))
            if sub == "purchase":
                r = body.get("ratio")
                return wish.mark_purchased(int(body["appid"]), float(body.get("price") or 0),
                                           float(r) if r not in (None, "") else None)
            if sub == "unpurchase":
                return wish.unmark_purchased(int(body["appid"]))
            return wish.wishlist_view()
        if head == "sales":
            sub = parts[1] if len(parts) > 1 else ""
            if sub == "save":
                return wish.save_sale(body.get("name", ""), body.get("start", ""), body.get("end", ""),
                                      body.get("id"), body.get("note", ""), body.get("kind") or "sale",
                                      body.get("risk_before"), body.get("risk_after"))
            if sub == "delete":
                return wish.delete_sale(int(body["id"]))
            return events.list_events(include_past=True)
        if head == "backtest":
            if len(parts) > 1 and parts[1] == "hist":
                sub = parts[2] if len(parts) > 2 else ""
                if sub == "fetch" and method == "POST":
                    m = body.get("mode")
                    return backtest_hist.start_fetch(m if m in ("update", "extend") else "full")
                if sub == "stop" and method == "POST":
                    return backtest_hist.stop_fetch()
                if sub == "run" and method == "POST":
                    return {"job": self.jobs.start("bt-hist", lambda p: backtest_hist.run())}
                return backtest_hist.status()
            if len(parts) > 1 and parts[1] == "run":
                return {"job": self.jobs.start("backtest", lambda p: backtest.run())}
            return backtest.status()
        if head == "history":
            if len(parts) > 1 and parts[1] == "stats":
                return history.stats(str(query.get("name", "")))
            return history.status()
        if head == "events":
            try:
                days = int(query.get("days", events.HORIZON))
            except ValueError:
                days = events.HORIZON
            return events.plan(max(30, min(365, days)))
        if head == "clientlog" and method == "POST":
            # 界面里的报错：只记文本，截断，防止刷爆日志
            msg = str(body.get("message", ""))[:1000]
            extra = str(body.get("stack", ""))[:2000]
            key = f"{body.get('page', '')}|{msg}"
            now_t = time.time()
            if now_t - self._clientlog_seen.get(key, 0) < 60:
                return {"ok": True, "dedup": True}  # 同一个错误 60 秒内只记一次
            self._clientlog_seen[key] = now_t
            if len(self._clientlog_seen) > 200:
                self._clientlog_seen.clear()
            log.warning("界面错误 [%s] %s%s", str(body.get("page", ""))[:30], msg, ("\n" + extra) if extra else "")
            return {"ok": True}
        if head == "logs":
            sub = parts[1] if len(parts) > 1 else ""
            if method == "POST" and sub == "reveal":
                ui.open_file(logmod.log_dir or paths_logs())
                return {"ok": True}
            if method == "POST" and sub == "export":
                out = diag.export()
                if body.get("reveal", True):
                    ui.open_file(out.parent)
                return {"path": str(out), "name": out.name}
            n = max(1, min(2000, int(query.get("n", 200))))
            return {"tail": logmod.tail(n), "dir": str(logmod.log_dir or "")}
        if head == "backup":
            sub = parts[1] if len(parts) > 1 else ""
            if method == "POST" and sub == "create":
                return {"created": backup.create("manual"), "backups": backup.list_backups()}
            if method == "POST" and sub == "restore":
                busy = self.jobs.running()
                if busy:
                    raise flow.FlowError("还有后台任务在运行（" + "、".join(busy) + "），等它结束再恢复")
                self.restoring = True
                try:
                    out = backup.restore(str(body.get("name", "")))
                finally:
                    self.restoring = False
                return {**out, "backups": backup.list_backups()}
            if method == "POST" and sub == "reveal":
                ui.open_file(backup.backup_dir())
                return {"ok": True}
            return {"backups": backup.list_backups(), "keep_auto": backup.KEEP_AUTO}
        if head == "advice":
            return wish.advice()
        if head == "csqaq":
            from . import csqaq
            if len(parts) > 1 and parts[1] == "bind" and method == "POST":
                return {"message": csqaq.bind_ip(), **csqaq.status()}
            return csqaq.status()
        if head == "batches":
            return flow.active_batches()
        if head == "batch":
            return self.route_batch(method, parts[1:], body, query)
        raise flow.FlowError(f"未知接口：{path}")

    def route_batch(self, method: str, parts: list[str], body: dict[str, Any], query: dict[str, str]) -> Any:
        if not parts:
            if method == "POST":
                return flow.create_batch(float(body.get("target") or 0), body.get("lines") or [], body.get("kind"))
            aid = flow.active_batch_id()
            return flow.get_batch(aid) if aid else None
        bid = int(parts[0])
        action = "/".join(parts[1:])
        if action == "":
            return flow.get_batch(bid)
        if action == "cancel":
            return flow.cancel_batch(bid)
        if action == "back" and method == "POST":
            return flow.step_back(bid)
        if action == "end":
            return flow.end_batch_early(bid, body.get("reason", ""))
        if action == "buy":
            return flow.record_buy(bid, int(body["line_id"]), int(body.get("qty") or 0),
                                   float(body.get("price") or 0), bool(body.get("skipped")))
        if action == "buff":
            return {"job": self.jobs.start(f"buff:{bid}", lambda p: flow.live_quotes_for_batch(bid))}
        if action == "watch":
            # 手动检查时用户已经在看结果表，不再发系统通知，但同样保存状态，避免之后重复提醒
            return {"job": self.jobs.start(f"watch:{bid}", lambda p: flow.check_listings(bid)[0])}
        if action == "list/update":
            return flow.update_list_price(bid, int(body["line_id"]), float(body.get("price") or 0))
        if action == "poor":
            return flow.poor_lines(bid)
        if action == "snapshot":
            return {"job": self.jobs.start(f"snapshot:{bid}", lambda p: flow.retry_snapshot(bid))}
        if action == "buy/done":
            return flow.finish_buying(bid)
        if action == "receive/check":
            return {"job": self.jobs.start(f"receive:{bid}", lambda p: flow.check_receipt(bid))}
        if action == "receive/done":
            rec = {int(k): int(v) for k, v in (body.get("received") or {}).items()}
            return flow.mark_received(bid, rec or None)
        if action == "calendar":
            return flow.open_calendar(bid)
        if action == "wait":
            check = bool(body.get("check_inventory"))
            if check:
                return {"job": self.jobs.start(f"wait:{bid}", lambda p: flow.wait_state(bid, True))}
            return flow.wait_state(bid, False)
        if action == "list/start":
            return flow.start_listing(bid)
        if action == "inventory/verify":
            return {"job": self.jobs.start(f"invverify:{bid}", lambda p: flow.verify_inventory(bid))}
        if action == "inventory/apply":
            return flow.apply_inventory_counts(bid)
        if action == "list/suggest":
            return {"job": self.jobs.start(f"suggest:{bid}", lambda p: flow.list_suggestions(bid, p))}
        if action == "list/save":
            prices = {int(k): float(v) for k, v in (body.get("prices") or {}).items() if v not in (None, "")}
            return flow.save_listing(bid, prices)
        if action == "confirm":
            return flow.confirm_listing(bid)
        if action == "sell/guess":
            return {"job": self.jobs.start(f"sellguess:{bid}", lambda p: flow.sell_guess(bid))}
        if action == "sell/save":
            entries = {int(k): v for k, v in (body.get("entries") or {}).items()}
            return flow.record_sales(bid, entries, bool(body.get("finish")))
        raise flow.FlowError(f"未知操作：{action}")

    def open_external(self, url: str) -> dict[str, Any]:
        m = STEAM_STORE_RE.fullmatch(url or "")
        if m:
            # 用 Steam 客户端打开商店页（客户端没开会自动启动）；没装 Steam 时退回网页
            if steam_client_installed():
                ui.open_url_scheme(url)
                return {"ok": True, "client": True}
            webbrowser.open(f"https://store.steampowered.com/app/{m.group(1)}/")
            return {"ok": True, "client": False}
        u = urllib.parse.urlparse(url or "")
        if u.scheme != "https" or not any(u.netloc == h or u.netloc.endswith("." + h) for h in ALLOWED_OPEN_HOSTS):
            raise flow.FlowError("只能打开 Steam、BUFF、悠悠有品等白名单网站的 https 链接")
        webbrowser.open(url)
        return {"ok": True}

    # ---------- 后台定时 ----------

    def background(self) -> None:
        while True:
            time.sleep(30)
            if self.restoring:
                continue  # 正在从备份恢复账本，这一轮后台任务跳过
            # 每项任务单独处理异常：一项出错不影响其他几项
            self.run_tasks((self.unlock_tick, self.watch_tick, self.wish_tick, self.auto_scan_tick, self.basket_tick,
                            self.backup_tick))
            if self.idle_timeout and time.time() - self.last_ping > self.idle_timeout and self.httpd:
                print("窗口已关闭，退出。")
                threading.Thread(target=self.httpd.shutdown, daemon=True).start()
                return

    def net_background(self) -> None:
        """慢的公开数据任务单独一个线程：一次慢请求（4 MB 饰品页、SkinPan 重试）不会拖住保护期到期通知。"""
        while True:
            time.sleep(30)
            if self.restoring:
                continue
            self.run_tasks((self.snapshot_tick, self.followup_tick, self.history_tick, self.marks_tick,
                            backtest_hist.ensure_running))

    @staticmethod
    def run_tasks(tasks) -> None:
        # 每项任务单独处理异常：一项出错不影响其他几项
        for task in tasks:
            try:
                task()
            except Exception:
                log.exception("后台任务出错：%s", getattr(task, "__name__", task))

    def notify(self, kind: str, title: str, message: str, **extra: Any) -> None:
        log.info("通知 [%s] %s", kind, message)
        ui.notify(title, message)
        with self._notices_lock:
            self.notices.append({"kind": kind, "message": message, **extra})

    def unlock_tick(self) -> None:
        for bid in flow.check_unlocks():
            self.notify("unlock", "挂刀助手", f"第 {bid} 批已过交易保护期，可以上架了", batch=bid)
            # 物品刚回到公开库存、还没上架：这时核对收货件数最准（网络请求放到单独线程）
            threading.Thread(target=self._verify_after_unlock, args=(bid,), daemon=True).start()

    def _verify_after_unlock(self, bid: int) -> None:
        try:
            r = flow.verify_inventory(bid)
            if r and r.get("mismatch"):
                self.notify("unlock", "挂刀助手", f"第 {bid} 批：库存里的件数和收货时记的不一致，打开上架步骤看看", batch=bid)
        except Exception:
            log.exception("保护期后核对库存出错：第 %d 批", bid)

    def snapshot_tick(self) -> None:
        """SkinPan 每小时快照（回测用）。不碰 Steam。"""
        backtest.tick()

    def followup_tick(self) -> None:
        """跟踪掉榜的回测候选（每 15 分钟最多一件）。"""
        backtest.followup_tick()

    _last_marks = 0.0

    def marks_tick(self, force: bool = False) -> list[str]:
        """持仓估值：每 3 小时一次；某批按现价比计划少很多时通知一次。"""
        if not force and time.time() - self._last_marks < flow.MARK_EVERY:
            return []
        self._last_marks = time.time()
        msgs = flow.mark_holdings()
        for m in msgs:
            self.notify("marks", "挂刀助手：持仓估值", m)
        return msgs

    def history_tick(self) -> None:
        """价格历史：每次最多取一件饰品的历史，自己控制节奏（饰品页限流很严）。"""
        history.tick()

    BACKUP_CHECK = 60 * 60

    def backup_tick(self) -> None:
        """每小时看一眼：距上次自动备份满 24 小时就再备份一次。"""
        if time.time() - self._last_backup_check < self.BACKUP_CHECK:
            return
        self._last_backup_check = time.time()
        backup.auto_backup_if_due()

    BASKET_RETRY = 15 * 60

    def basket_tick(self) -> None:
        """每小时记一个“市场基准”挂刀指数点（一次 SkinPan 请求）。失败后 15 分钟再试，不刷屏重试。"""
        if time.time() < self._basket_retry_at:
            return
        try:
            flow.record_basket()
        except Exception:
            self._basket_retry_at = time.time() + self.BASKET_RETRY
            raise

    def auto_scan_tick(self) -> None:
        cfg = load_config()
        hours = float(cfg.get("auto_scan_hours") or 2)
        if not cfg.get("auto_scan") or time.time() - self._last_auto_scan <= hours * 3600:
            return
        if "scan" in self.jobs.running():
            return  # 用户正在手动扫描，下一轮再说
        if net.breaker_open(net.MARKET):
            return  # Steam 限流冷却中：扫出来全是“未复核”，还会盖掉上次复核过的结果（审查 L2）；冷却完下一轮再扫
        self._last_auto_scan = time.time()
        # 放进 Jobs 在单独线程里跑：复核遇到限流可能要冷却几分钟，不能卡住保护期到期通知等其他后台任务
        self.jobs.start("scan", lambda p: self.auto_scan_job(cfg, p))

    def auto_scan_job(self, cfg: dict[str, Any], progress=None) -> list[dict[str, Any]]:
        rows = flow.scan(cfg, progress=progress)
        # 只看 Steam 实时复核过的结果：限流时降级的 SkinPan 数据偏乐观，不能拿来提醒“到价”
        good = [g for g in rows if not g.get("unverified") and g.get("verified_ratio")]
        if good and good[0]["verified_ratio"] <= float(cfg.get("alert_below") or 0.78):
            g = good[0]
            self.notify("alert", "挂刀助手：比例到价",
                        f"{g['name_zh']} 比例 {g['verified_ratio']:.3f}，低于你设的 {cfg['alert_below']}")
        return rows

    WATCH_INTERVAL = 30 * 60
    WISH_INTERVAL = 30 * 60  # 每 30 分钟看一眼；价格快照和史低内部按“每天一次”节流，在线人数按“每小时一次”

    def _notify_all(self, view: dict[str, Any]) -> dict[str, Any]:
        for m in view.get("alerts") or []:
            self.notify("wish", "挂刀助手：愿望单", m)
        return view

    def wish_tick(self, force: bool = False) -> list[str]:
        """愿望单后台任务：每天记一次价格、更新一次史低，每小时记一次在线人数；新出现的提醒发通知。"""
        if not force and time.time() - self._last_wish < self.WISH_INTERVAL:
            return []
        self._last_wish = time.time()
        msgs: list[str] = []
        for step in (lambda: wish.snapshot_prices(force=False).get("alerts") or [],
                     lambda: wish.sync_itad(force=False).get("alerts") or [],
                     lambda: (wish.sync_sale_ends(), [])[-1],
                     lambda: (wish.sync_reviews(), [])[-1],
                     lambda: (wish.record_players(force=False), wish.prune_history(), [])[-1]):
            try:
                msgs += step()
            except Exception:
                log.exception("愿望单后台任务出错")  # 一项失败不影响其他几项
        msgs = list(dict.fromkeys(msgs))
        self._notify_all({"alerts": msgs})
        return msgs

    def _reviews_soon(self) -> None:
        try:
            wish.sync_reviews(limit=5)
        except Exception:
            log.exception("新游戏评测查询出错")

    def watch_tick(self, force: bool = False) -> list[str]:
        """挂单监控：等待成交的批次每 30 分钟检查一次，新出现被压价或回到库存时发通知。"""
        if not force and time.time() - self._last_watch < self.WATCH_INTERVAL:
            return []
        self._last_watch = time.time()
        out: list[str] = []
        if not force and net.breaker_open(net.MARKET) and net.breaker_open(net.INVENTORY):
            log.info("挂单监控跳过这一轮：%s", net.cooling_message(net.MARKET))
            return out
        for bid in flow.active_batch_ids():  # v0.11 起可以几批同时在等成交
            if flow.get_batch(bid)["status"] != "sell":
                continue
            _, msgs = flow.check_listings(bid)
            for m in msgs:
                self.notify("watch", "挂刀助手：挂单监控", m, batch=bid)
            out += msgs
        return out

    # ---------- 启动 ----------

    def make_server(self, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "guadao"

            def log_message(self, fmt: str, *args: Any) -> None:  # 安静一点
                pass

            def _send(self, code: int, payload: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(payload)

            def _json(self, code: int, obj: Any) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                           "application/json; charset=utf-8")

            def _authed(self) -> bool:
                return secrets.compare_digest(self.headers.get("X-Guadao-Token", ""), app.token)

            def _handle(self, method: str) -> None:
                u = urllib.parse.urlparse(self.path)
                if not u.path.startswith("/api/"):
                    if method != "GET":
                        return self._json(405, {"error": "不支持"})
                    return self._static(u.path)
                if not self._authed():
                    return self._json(403, {"error": "令牌无效，请从挂刀助手 App 打开"})
                body: dict[str, Any] = {}
                if method == "POST":
                    try:
                        n = int(self.headers.get("Content-Length") or 0)
                    except ValueError:
                        return self._json(400, {"error": "请求格式不对"})
                    if n > 0:
                        try:
                            body = json.loads(self.rfile.read(min(n, 2_000_000)).decode("utf-8")) or {}
                        except ValueError:
                            return self._json(400, {"error": "请求格式不对"})
                query = dict(urllib.parse.parse_qsl(u.query))
                t0 = time.time()
                # 心跳和任务进度轮询太频繁，成功时不记
                quiet = u.path in ("/api/ping", "/api/state") or u.path.startswith("/api/jobs/")
                try:
                    self._json(200, {"data": app.route(method, u.path, body, query)})
                    if not quiet:
                        log.debug("API %s %s → 200 %.0fms", method, u.path, (time.time() - t0) * 1000)
                except (flow.FlowError, FetchError) as exc:
                    log.info("API %s %s → 400 %s", method, u.path, exc)
                    self._json(400, {"error": str(exc)})
                except (KeyError, ValueError, TypeError) as exc:
                    log.warning("API %s %s → 400 参数不对：%r", method, u.path, exc)
                    self._json(400, {"error": f"参数不对：{exc}"})
                except Exception as exc:  # pragma: no cover
                    log.exception("API %s %s → 500", method, u.path)
                    self._json(500, {"error": f"程序出错：{exc}"})

            def _static(self, path: str) -> None:
                name = "index.html" if path in ("/", "") else path.lstrip("/")
                f = (WEB / name).resolve()
                if WEB.resolve() not in f.parents or not f.is_file():
                    return self._send(404, b"not found", "text/plain")
                ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype in ("application/javascript",):
                    ctype += "; charset=utf-8"
                self._send(200, f.read_bytes(), ctype)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        return self.httpd

    def url(self) -> str:
        assert self.httpd
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/?t={self.token}"


def serve_forever(port: int = 0, idle_timeout: float | None = None, on_ready: Callable[[App], None] | None = None) -> App:
    app = App(idle_timeout=idle_timeout)
    httpd = app.make_server(port=port)
    threading.Thread(target=app.background, daemon=True).start()
    threading.Thread(target=app.net_background, daemon=True).start()
    # 后台预热饰品商品 ID 表（8.6MB），打开批次页时就不用等它下载
    threading.Thread(target=market.marketplace_ids, daemon=True).start()
    if on_ready:
        on_ready(app)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return app
