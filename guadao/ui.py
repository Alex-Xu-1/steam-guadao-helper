"""终端交互：提示、等待、表格、打开链接、系统通知、日历提醒。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import unicodedata
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from .paths import REMINDERS, ensure_dirs

_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _COLOR else s


def bold(s: str) -> str: return _c("1", s)
def dim(s: str) -> str: return _c("2", s)
def green(s: str) -> str: return _c("32", s)
def yellow(s: str) -> str: return _c("33", s)
def red(s: str) -> str: return _c("31", s)
def cyan(s: str) -> str: return _c("36", s)


class Quit(Exception):
    """用户输入 q 退出；进度已保存。"""


def width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def pad(s: str, w: int, right: bool = False) -> str:
    s = str(s)
    gap = max(0, w - width(s))
    return (" " * gap + s) if right else (s + " " * gap)


def trunc(s: str, w: int) -> str:
    out, cur = "", 0
    for ch in str(s):
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if cur + cw > w - 1:
            return out + "…"
        out += ch
        cur += cw
    return out


def table(headers: Sequence[str], rows: Sequence[Sequence[Any]], right: Sequence[int] = (), maxw: int = 34) -> None:
    rows = [[trunc("" if v is None else v, maxw) for v in r] for r in rows]
    ws = [width(h) for h in headers]
    for r in rows:
        for i, v in enumerate(r):
            ws[i] = max(ws[i], width(v))
    print("  " + "  ".join(bold(pad(h, ws[i], i in right)) for i, h in enumerate(headers)))
    print("  " + "  ".join(dim("─" * ws[i]) for i in range(len(headers))))
    for r in rows:
        print("  " + "  ".join(pad(v, ws[i], i in right) for i, v in enumerate(r)))


def rule(title: str = "") -> None:
    cols = min(shutil.get_terminal_size((88, 20)).columns, 88)
    if title:
        t = f" {title} "
        side = max(2, (cols - width(t)) // 2)
        print("\n" + cyan("━" * side + bold(t) + "━" * side))
    else:
        print(dim("─" * cols))


def step(n: str, title: str, mode: str) -> None:
    tag = green("［自动］") if mode == "auto" else yellow("［需要你操作］")
    print(f"\n{bold(n)} {tag} {bold(title)}")


def say(lines: str | Sequence[str], indent: int = 2) -> None:
    if isinstance(lines, str):
        lines = [lines]
    for l in lines:
        print(" " * indent + l)


def warn(s: str) -> None:
    print("  " + red("⚠ ") + s)


def tip(s: str) -> None:
    print("  " + yellow("提示：") + s)


def ask(prompt: str, default: str | None = None) -> str:
    sfx = f" [{default}]" if default not in (None, "") else ""
    try:
        v = input(f"  {cyan('›')} {prompt}{sfx}：").strip()
    except EOFError:
        raise Quit()
    if v.lower() in {"q", "quit", "exit"}:
        raise Quit()
    return v or (default or "")


def ask_float(prompt: str, default: float | None = None, lo: float = 0.0, hi: float = 1e9) -> float:
    while True:
        v = ask(prompt, None if default is None else f"{default:g}")
        try:
            x = float(v.replace("¥", "").replace(",", ""))
            if lo <= x <= hi:
                return x
        except ValueError:
            pass
        warn(f"请输入 {lo:g} 到 {hi:g} 之间的数字（输入 q 退出，进度会保存）")


def ask_int(prompt: str, default: int | None = None, lo: int = 0, hi: int = 10**6) -> int:
    return int(ask_float(prompt, None if default is None else float(default), lo, hi))


def confirm(prompt: str, default: bool = True) -> bool:
    d = "Y/n" if default else "y/N"
    v = ask(f"{prompt} ({d})").lower()
    if not v:
        return default
    return v in {"y", "yes", "是", "好", "1"}


def wait(prompt: str = "完成后按回车继续") -> str:
    """等待用户手动操作。回车继续，s 跳过，q 退出。"""
    try:
        v = input(f"  {yellow('⏸')} {prompt}（回车继续 / s 跳过 / q 退出）").strip().lower()
    except EOFError:
        raise Quit()
    if v in {"q", "quit"}:
        raise Quit()
    return "skip" if v == "s" else "ok"


def open_url(url: str, ask_first: bool = True) -> None:
    print("    " + dim(url))
    if not ask_first or confirm("在浏览器中打开", True):
        try:
            webbrowser.open(url)
        except Exception:
            warn("没能自动打开，请手动复制上面的链接")


def notify(title: str, message: str) -> None:
    """macOS 系统通知；其他系统静默跳过。"""
    if sys.platform != "darwin":
        return
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
            check=False, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def make_ics(batch_id: int, when: str, title: str, body: str) -> Path:
    """生成一个日历提醒文件（.ics），用系统日历打开即可添加。"""
    ensure_dirs()
    t = datetime.fromisoformat(when)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    start = t.strftime("%Y%m%dT%H%M%S")
    end = (t + timedelta(minutes=30)).strftime("%Y%m%dT%H%M%S")
    body = body.replace("\n", "\\n")
    ics = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//guadao//CN",
        "BEGIN:VEVENT",
        f"UID:guadao-batch-{batch_id}-unlock@local", f"SEQUENCE:{int(time.time())}",
        f"DTSTAMP:{stamp}", f"DTSTART:{start}", f"DTEND:{end}",
        f"SUMMARY:{title}", f"DESCRIPTION:{body}",
        "BEGIN:VALARM", "TRIGGER:PT0M", "ACTION:DISPLAY", f"DESCRIPTION:{title}", "END:VALARM",
        "END:VEVENT", "END:VCALENDAR", "",
    ])
    path = REMINDERS / f"batch-{batch_id}-unlock.ics"
    path.write_text(ics, encoding="utf-8")
    return path


def open_file(path: Path) -> None:
    opener = "open" if sys.platform == "darwin" else ("xdg-open" if sys.platform.startswith("linux") else None)
    if opener:
        subprocess.run([opener, str(path)], check=False)
    elif os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]


def open_url_scheme(url: str) -> None:
    """用系统打开自定义协议链接（例如 steam://store/123，会唤起 Steam 客户端）。调用方负责先校验链接。"""
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    else:
        webbrowser.open(url)
