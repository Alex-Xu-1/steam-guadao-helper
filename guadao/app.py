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
import sys
import urllib.request
import webbrowser
from pathlib import Path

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


def existing_instance() -> str | None:
    """已有实例在运行就返回它的地址。"""
    if not LOCK_PATH.exists():
        return None
    try:
        info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        req = urllib.request.Request(info["base"] + "/api/ping", headers={"X-Guadao-Token": info["token"]})
        with urllib.request.urlopen(req, timeout=2) as r:
            if r.status == 200:
                return info["url"]
    except Exception:
        pass
    return None


def _on_sigterm(signum, frame) -> None:
    """原生 Mac App 退出时会给服务发 SIGTERM；转成 KeyboardInterrupt，让服务正常收尾、清理锁文件。"""
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="guadao.app")
    ap.add_argument("--no-window", action="store_true", help="只启动服务，不打开窗口")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args(argv)
    ensure_dirs()
    signal.signal(signal.SIGTERM, _on_sigterm)

    url = existing_instance()
    if url:
        print("挂刀助手已经在运行，打开窗口：", url)
        if not args.no_window:
            open_window(url)
        return 0

    def ready(app: App) -> None:
        url = app.url()
        host, port = app.httpd.server_address[:2]
        LOCK_PATH.write_text(json.dumps({"url": url, "base": f"http://{host}:{port}", "token": app.token,
                                         "pid": os.getpid()}), encoding="utf-8")
        print("挂刀助手已启动：", url, flush=True)
        if not args.no_window:
            open_window(url)

    try:
        # 没装 Chrome、用普通浏览器标签页打开时上面的参数无效，所以超时也放宽到 3 分钟
        serve_forever(port=args.port, idle_timeout=None if args.no_window else IDLE_TIMEOUT, on_ready=ready)
    finally:
        try:
            info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
            if info.get("pid") == os.getpid():
                LOCK_PATH.unlink()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
