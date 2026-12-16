"""
QR 코드 생성기 (외부 라이브러리 없음, 파이썬 표준 기능만 사용)

- 바이트 모드, 오류 정정 수준 M, 버전 1~10 (최대 약 210자) 자동 선택
- 결과: SVG(브라우저용) 또는 터미널 출력용 문자열
- QR 코드 규격(ISO/IEC 18004)의 공개된 알고리즘을 그대로 구현

QR Code는 DENSO WAVE INCORPORATED의 등록 상표입니다.
"""

# 오류 정정 수준 M 기준: 블록당 오류정정 코드워드 수, 블록 수 (인덱스 = 버전)
_ECC_PER_BLOCK = [None, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26]
_NUM_BLOCKS = [None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5]
_FORMAT_BITS_M = 0  # 형식 정보에서 M 수준을 나타내는 값


def _raw_modules(ver):
    """데이터를 담을 수 있는 모듈(칸) 수."""
    n = (16 * ver + 128) * ver + 64
    if ver >= 2:
        a = ver // 7 + 2
        n -= (25 * a - 10) * a - 55
        if ver >= 7:
            n -= 36
    return n


def _data_codewords(ver):
    return _raw_modules(ver) // 8 - _ECC_PER_BLOCK[ver] * _NUM_BLOCKS[ver]


# ---------------------------------------------------------------- 리드-솔로몬 오류 정정
def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    res = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            res[j] = _gf_mul(res[j], root)
            if j + 1 < degree:
                res[j] ^= res[j + 1]
        root = _gf_mul(root, 0x02)
    return res


def _rs_remainder(data, divisor):
    res = [0] * len(divisor)
    for b in data:
        factor = b ^ res.pop(0)
        res.append(0)
        for i, coef in enumerate(divisor):
            res[i] ^= _gf_mul(coef, factor)
    return res


# ---------------------------------------------------------------- 데이터 → 코드워드
def _encode(data, ver):
    bits = []

    def put(val, n):
        bits.extend((val >> i) & 1 for i in reversed(range(n)))

    put(0b0100, 4)                              # 바이트 모드
    put(len(data), 8 if ver <= 9 else 16)       # 글자 수
    for b in data:
        put(b, 8)
    cap = _data_codewords(ver) * 8
    put(0, min(4, cap - len(bits)))             # 종료 표시
    put(0, (-len(bits)) % 8)                    # 바이트 단위로 맞춤
    pad = 0xEC
    while len(bits) < cap:                      # 남는 공간 채우기
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]

    # 블록으로 나누고 오류 정정 코드를 붙인 뒤 섞기(인터리브)
    nblocks, ecclen = _NUM_BLOCKS[ver], _ECC_PER_BLOCK[ver]
    raw = _raw_modules(ver) // 8
    nshort = nblocks - raw % nblocks
    shortlen = raw // nblocks
    div = _rs_divisor(ecclen)
    blocks, k = [], 0
    for i in range(nblocks):
        dat = cw[k:k + shortlen - ecclen + (0 if i < nshort else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, div)
        if i < nshort:
            dat = dat + [0]
        blocks.append(dat + ecc)
    out = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != shortlen - ecclen or j >= nshort:
                out.append(blk[i])
    return out


# ---------------------------------------------------------------- 그림 그리기
class _Matrix:
    def __init__(self, ver):
        self.ver = ver
        self.size = n = ver * 4 + 17
        self.mod = [[False] * n for _ in range(n)]
        self.fn = [[False] * n for _ in range(n)]   # 고정 패턴(데이터 아님) 표시

    def setf(self, x, y, dark):
        self.mod[y][x] = dark
        self.fn[y][x] = True

    def draw_function(self):
        n = self.size
        for i in range(n):                          # 타이밍 패턴
            self.setf(6, i, i % 2 == 0)
            self.setf(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):   # 모서리 3개의 큰 네모
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        self.setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = self._align_positions()               # 작은 정렬 네모
        last = len(pos) - 1
        for i, a in enumerate(pos):
            for j, b in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.setf(a + dx, b + dy, max(abs(dx), abs(dy)) != 1)
        self.draw_format(0)                         # 자리만 잡아 두기
        if self.ver >= 7:
            rem = self.ver
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.ver << 12 | rem
            for i in range(18):
                bt = (bits >> i) & 1 == 1
                a, b = n - 11 + i % 3, i // 3
                self.setf(a, b, bt)
                self.setf(b, a, bt)

    def _align_positions(self):
        if self.ver == 1:
            return []
        a = self.ver // 7 + 2
        step = (self.ver * 8 + a * 3 + 5) // (a * 4 - 4) * 2
        return [6] + [self.size - 7 - i * step for i in range(a - 1)][::-1]

    def draw_format(self, mask):
        data = _FORMAT_BITS_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        bit = lambda i: (bits >> i) & 1 == 1
        n = self.size
        for i in range(6):
            self.setf(8, i, bit(i))
        self.setf(8, 7, bit(6))
        self.setf(8, 8, bit(7))
        self.setf(7, 8, bit(8))
        for i in range(9, 15):
            self.setf(14 - i, 8, bit(i))
        for i in range(8):
            self.setf(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.setf(8, n - 15 + i, bit(i))
        self.setf(8, n - 8, True)

    def draw_data(self, cw):
        n, i = self.size, 0
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    up = ((right + 1) & 2) == 0
                    y = n - 1 - vert if up else vert
                    if not self.fn[y][x] and i < len(cw) * 8:
                        self.mod[y][x] = (cw[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def apply_mask(self, m):
        f = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0,
             lambda x, y: x % 3 == 0, lambda x, y: (x + y) % 3 == 0,
             lambda x, y: (x // 3 + y // 2) % 2 == 0, lambda x, y: x * y % 2 + x * y % 3 == 0,
             lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0][m]
        for y in range(self.size):
            for x in range(self.size):
                if not self.fn[y][x] and f(x, y):
                    self.mod[y][x] = not self.mod[y][x]

    def penalty(self):
        """카메라가 읽기 어려운 무늬일수록 점수가 높음 (가장 낮은 마스크를 고른다)."""
        n, M, p = self.size, self.mod, 0
        lines = [row for row in M] + [[M[y][x] for y in range(n)] for x in range(n)]
        for line in lines:                          # 같은 색이 5칸 이상 이어짐
            run = 1
            for a, b in zip(line, line[1:]):
                if a == b:
                    run += 1
                else:
                    if run >= 5:
                        p += run - 2
                    run = 1
            if run >= 5:
                p += run - 2
            s = "".join("1" if v else "0" for v in line)   # 모서리 네모와 닮은 무늬
            p += 40 * (s.count("1011101" + "0000") + s.count("0000" + "1011101"))
        for y in range(n - 1):                      # 같은 색 2x2 덩어리
            for x in range(n - 1):
                if M[y][x] == M[y][x + 1] == M[y + 1][x] == M[y + 1][x + 1]:
                    p += 3
        dark = sum(v for row in M for v in row)     # 검은 칸 비율이 50%에서 멀수록
        p += (abs(dark * 20 - n * n * 10) + n * n - 1) // (n * n) * 10
        return p


def matrix(text):
    """문자열 → QR 칸 배열 (True = 검은 칸)."""
    data = text.encode("utf-8")
    for ver in range(1, 11):
        if len(data) + (2 if ver <= 9 else 3) <= _data_codewords(ver):
            break
    else:
        raise ValueError("QR에 담기에 너무 긴 글자입니다")
    cw = _encode(data, ver)
    best = None
    for mask in range(8):
        m = _Matrix(ver)
        m.draw_function()
        m.draw_data(cw)
        m.apply_mask(mask)
        m.draw_format(mask)
        score = m.penalty()
        if best is None or score < best[0]:
            best = (score, m)
    return best[1].mod


def svg(text, scale=6, border=4):
    """브라우저에 바로 넣을 수 있는 SVG 문자열."""
    mod = matrix(text)
    n = len(mod)
    size = (n + border * 2) * scale
    path = "".join(f"M{(x + border) * scale},{(y + border) * scale}h{scale}v{scale}h-{scale}z"
                   for y in range(n) for x in range(n) if mod[y][x])
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
            f'viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
            f'<rect width="100%" height="100%" fill="#fff"/><path d="{path}" fill="#000"/></svg>')


def terminal(text, border=2):
    """터미널에 출력할 QR. 터미널 색 설정과 상관없이 흰 바탕·검은 칸으로 보이도록 색을 직접 지정."""
    mod = matrix(text)
    n = len(mod)
    full = [[False] * (n + border * 2) for _ in range(border)]
    full += [[False] * border + row + [False] * border for row in mod]
    full += [[False] * (n + border * 2) for _ in range(border + 1)]
    out = []
    for y in range(0, n + border * 2, 2):
        line = []
        for x in range(n + border * 2):
            top, bot = full[y][x], full[y + 1][x]
            fg = "30" if top else "97"              # 윗칸 색(글자색)
            bg = "40" if bot else "107"             # 아랫칸 색(배경색)
            line.append(f"\033[{fg};{bg}m▀")
        out.append("".join(line) + "\033[0m")
    return "\n".join(out)
