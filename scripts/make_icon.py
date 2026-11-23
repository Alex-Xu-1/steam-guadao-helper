"""用标准库画 App 图标（1024×1024 PNG）：深色圆角底 + 青绿折线。"""

import struct
import sys
import zlib

N = 1024


def png(path, px):
    raw = b"".join(b"\x00" + bytes(row) for row in px)
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 6, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 9)))
        f.write(chunk(b"IEND", b""))


def seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    cx, cy = ax + t * dx, ay + t * dy
    return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5


def main(out):
    bg, card, line = (20, 32, 42), (36, 52, 64), (111, 208, 182)
    m, rad = 90, 190
    pts = [(260, 640), (420, 480), (560, 580), (770, 360)]
    px = []
    for y in range(N):
        row = []
        for x in range(N):
            # 圆角矩形外为透明
            qx, qy = min(max(x, m + rad), N - m - rad), min(max(y, m + rad), N - m - rad)
            d = ((x - qx) ** 2 + (y - qy) ** 2) ** 0.5
            if d > rad:
                row += [0, 0, 0, 0]
                continue
            a = 255 if d < rad - 1 else int(255 * (rad - d))
            c = bg
            # 内框
            if 210 <= x <= 814 and 270 <= y <= 754:
                edge = min(x - 210, 814 - x, y - 270, 754 - y)
                c = card if edge > 26 else line if edge > 0 else bg
            # 折线
            dist = min(seg_dist(x, y, *pts[i], *pts[i + 1]) for i in range(len(pts) - 1))
            if dist < 30:
                c = line
            row += [c[0], c[1], c[2], a]
        px.append(row)
    png(out, px)


if __name__ == "__main__":
    main(sys.argv[1])
