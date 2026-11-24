"""图形界面启动器：启动本地服务。

    python3 -m guadao.app              # 用 Chrome 独立窗口打开（没有原生 App 时的备用方式）
    python3 -m guadao.app --no-window  # 只启动服务并打印地址；原生 挂刀助手.app 就是这样调用的

原生 App（scripts/macos/GuadaoApp.swift）退出时会结束服务；Chrome 窗口方式下，关掉窗口约 3 分钟后服务自动退出。
重复启动时，会直接连上已经在运行的那个实例。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import threading
import time
import sys
import urllib.request
import webbrowser
from pathlib import Path

from . import __version__
from . import paths as _paths
from .log import log, setup as setup_logging
from .paths import DATA, LOCK_PATH, ensure_dirs
from .server import App, serve_forever

IDLE_TIMEOUT = 180  # 秒；页面每 5 秒发一次心跳

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
]


def find_chrome() -> str | None:
    for p in CHROME_CANDIDATES:
        if os.path.exists(p):
            return p
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        w = shutil.which(name)
        if w:
            return w
    return None


def open_window(url: str) -> None:
    chrome = find_chrome()
    if chrome:
        profile = DATA / "chrome-app-profile"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [chrome, f"--app={url}", f"--user-data-dir={profile}", "--window-size=1280,860",
             "--no-first-run", "--no-default-browser-check", "--disable-features=Translate",
             # 窗口最小化或被挡住时，Chrome 默认会把定时器限流到每分钟一次，心跳就断了
             "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
             "--disable-backgrounding-occluded-windows"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    else:
        webbrowser.open(url)


def code_fingerprint() -> str:
    """当前代码的指纹（版本号 + 源码文件的最新修改时间）。更新代码后指纹会变。"""
    pkg = Path(__file__).resolve().parent
    newest = max((f.stat().st_mtime for f in list(pkg.glob("*.py")) + list((pkg / "web").glob("*")) if f.is_file()),
                 default=0)
    return f"{__version__}-{int(newest)}"


def _api(info: dict, path: str, data: bytes | None = None) -> int:
    req = urllib.request.Request(info["base"] + path, data=data, headers={"X-Guadao-Token": info["token"]},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=2) as r:
        return r.status


def existing_instance() -> str | None:
    """已有实例在运行、并且是同一份代码时返回它的地址。

    代码更新过的旧实例不复用：先请它退出，再由调用方启动新服务。否则更新代码后打开 App，连上的还是旧版本。"""
    if not LOCK_PATH.exists():
        return None
    try:
        info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        if _api(info, "/api/ping") != 200:
            return None
    except Exception:
        return None
    if info.get("code") == code_fingerprint():
        return info["url"]
    try:
        _api(info, "/api/shutdown", b"{}")
        print("发现旧版本的服务，已请它退出。", flush=True)
        time.sleep(1)
    except Exception:
        pass
    return None


def _watch_parent(app: App) -> None:
    """--no-window 模式由原生 Mac App 启动：如果 App 被强制退出（父进程没了），服务也退出，不留孤儿进程。"""
    parent = os.getppid()
    while True:
        time.sleep(5)
        if os.getppid() != parent:
            print("父进程已退出，服务随之退出。", flush=True)
            log.info("父进程已退出，服务随之退出")
            if app.httpd:
                app.httpd.shutdown()
            return


def _on_sigterm(signum, frame) -> None:
    """原生 Mac App 退出时会给服务发 SIGTERM；转成 KeyboardInterrupt，让服务正常收尾、清理锁文件。"""
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="guadao.app")
    ap.add_argument("--no-window", action="store_true", help="只启动服务，不打开窗口")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args(argv)
    ensure_dirs()
    logfile = setup_logging(_paths.LOGS)
    log.info("==== 挂刀助手 %s 启动（%s，Python %s，代码 %s）日志：%s", __version__,
             "原生 App" if args.no_window else "Chrome 窗口", sys.version.split()[0], code_fingerprint(), logfile)
    signal.signal(signal.SIGTERM, _on_sigterm)

    url = existing_instance()
    if url:
        log.info("已有同版本实例在运行，直接连上")
        print("挂刀助手已经在运行，打开窗口：", url)
        if not args.no_window:
            open_window(url)
        return 0

    def ready(app: App) -> None:
        url = app.url()
        host, port = app.httpd.server_address[:2]
        LOCK_PATH.write_text(json.dumps({"url": url, "base": f"http://{host}:{port}", "token": app.token,
                                         "pid": os.getpid(), "code": code_fingerprint()}), encoding="utf-8")
        os.chmod(LOCK_PATH, 0o600)  # 里面有接口令牌：只有自己能读
        print("挂刀助手已启动：", url, flush=True)
        if args.no_window:
            threading.Thread(target=_watch_parent, args=(app,), daemon=True).start()
        if not args.no_window:
            open_window(url)

    try:
        # 没装 Chrome、用普通浏览器标签页打开时上面的参数无效，所以超时也放宽到 3 分钟
        serve_forever(port=args.port, idle_timeout=None if args.no_window else IDLE_TIMEOUT, on_ready=ready)
    except Exception:
        log.exception("服务异常退出")
        raise
    finally:
        log.info("==== 服务退出")
        try:
            info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
            if info.get("pid") == os.getpid():
                LOCK_PATH.unlink()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
