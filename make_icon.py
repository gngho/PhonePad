"""
PhonePad 앱 아이콘 만들기 (외부 라이브러리 없이 PNG를 직접 그림)

사용법:  python3 make_icon.py <출력 폴더.iconset>
그 뒤 맥에서:  iconutil -c icns <출력 폴더.iconset>   → .icns 아이콘 파일

디자인: 어두운 둥근 사각형(맥 앱 아이콘 모양) 안에 트랙패드 판과 두 손가락 터치 자국.
"""
import math
import os
import struct
import sys
import zlib


def _rrect(px, py, cx, cy, hw, hh, r):
    """둥근 사각형까지의 거리 (안쪽이면 음수)."""
    qx, qy = abs(px - cx) - hw + r, abs(py - cy) - hh + r
    return math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r


def _cov(d, aa):
    """거리 → 덮임 정도(0~1). 가장자리를 부드럽게."""
    return min(1.0, max(0.0, 0.5 - d / aa))


def _mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def render(size):
    s = size / 1024.0                 # 1024px 기준 좌표를 비율로 축소
    aa = max(1.0, 1.0 / s) * s        # 한 픽셀 폭만큼 부드럽게
    rows = []
    for y in range(size):
        row = bytearray([0])          # PNG 줄마다 필터 바이트
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            # 바깥 판 (맥 아이콘 규격: 1024 안에 824 크기, 모서리 반지름 약 185)
            d_bg = _rrect(px, py, 512 * s, 512 * s, 412 * s, 412 * s, 185 * s)
            a = _cov(d_bg, aa)
            if a <= 0:
                row += b"\0\0\0\0"
                continue
            t = (py / s - 100) / 824
            col = _mix((58, 62, 76), (22, 23, 29), max(0, min(1, t)))        # 위→아래 어두워짐
            # 트랙패드 판
            d_pad = _rrect(px, py, 512 * s, 540 * s, 300 * s, 230 * s, 46 * s)
            c_pad = _cov(d_pad, aa)
            if c_pad > 0:
                tp = (py / s - 310) / 460
                pad = _mix((84, 89, 104), (52, 55, 66), max(0, min(1, tp)))
                col = _mix(col, pad, c_pad)
                rim = _cov(abs(d_pad + 3 * s) - 3 * s, aa)                  # 가장자리 하이라이트
                col = _mix(col, (118, 124, 142), rim * 0.6)
            # 두 손가락 터치 자국 (빛나는 파란 점)
            for fx, fy in ((432, 520), (592, 520)):
                d = math.hypot(px - fx * s, py - fy * s)
                glow = max(0.0, 1 - d / (95 * s)) ** 2 * 0.45
                col = _mix(col, (90, 200, 250), glow)
                col = _mix(col, (120, 214, 255), _cov(d - 44 * s, aa))
            row += bytes((int(col[0]), int(col[1]), int(col[2]), int(255 * a)))
        rows.append(bytes(row))
    return b"".join(rows)


def write_png(path, size):
    raw = render(size)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)


def main(out):
    os.makedirs(out, exist_ok=True)
    cache = {}
    for base in (16, 32, 128, 256, 512):          # 맥 아이콘 세트 규격
        for scale in (1, 2):
            px = base * scale
            name = f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
            if px not in cache:
                write_png(os.path.join(out, name), px)
                cache[px] = name
            else:
                with open(os.path.join(out, cache[px]), "rb") as src, \
                        open(os.path.join(out, name), "wb") as dst:
                    dst.write(src.read())
    print("아이콘 세트:", out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "PhonePad.iconset")
