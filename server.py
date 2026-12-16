#!/usr/bin/env python3
"""
PhonePad — 아이폰을 맥북 트랙패드로 쓰는 웹앱 서버.

- 파이썬 표준 라이브러리만 사용 (pip 설치 불필요)
- 맥에서 실행하면, 같은 Wi-Fi의 아이폰 Safari에서 접속해 마우스를 조작
- 앱 서명이 없으므로 7일 만료 같은 제한이 없음

실행:  python3 server.py          (기본 포트 8765, 인증서 안내 8766)
       python3 server.py --no-tls (암호화 끄기)
       python3 server.py --new-code (접속 코드 새로 만들기)
       python3 server.py --no-qr   (터미널에 QR 표시 안 함)
       python3 server.py --open   (맥 브라우저에 접속용 QR 페이지 열기)
"""
import base64
import ctypes
import hashlib
import html
import ipaddress
import json
import math
import os
import secrets
import shutil
import signal
import socket
import ssl
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

import qr  # 같은 폴더의 QR 생성기 (외부 라이브러리 없음)

PORT = int(os.environ.get("PHONEPAD_PORT", "8765"))
HERE = os.path.dirname(os.path.abspath(__file__))

# .app으로 포장되어 실행 중인지 (파이썬 없이 쓰는 앱 버전)
FROZEN = getattr(sys, "frozen", False)
RES_DIR = getattr(sys, "_MEIPASS", HERE)       # 앱 안에 함께 넣은 파일(index.html) 위치
if FROZEN:
    # 앱은 터미널 창이 없으므로: 기록은 파일로, 안내는 브라우저 화면으로
    _logdir = os.path.expanduser("~/Library/Logs")
    os.makedirs(_logdir, exist_ok=True)
    sys.stdout = sys.stderr = open(os.path.join(_logdir, "PhonePad.log"), "a", buffering=1, encoding="utf-8")
    sys.argv += ["--open", "--no-qr"]
TOKEN_FILE = os.path.expanduser("~/.phonepad_token")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# ---------------------------------------------------------------- 접속 코드
def load_token(new=False):
    """같은 Wi-Fi의 다른 사람이 마우스를 못 건드리도록 6자리 코드를 둔다.
    파일에 저장해 두므로 서버를 재시작해도 홈 화면 바로가기가 계속 동작한다.
    --new-code 로 실행하면 새 코드를 만든다."""
    if new:
        try:
            os.remove(TOKEN_FILE)
        except OSError:
            pass
    try:
        with open(TOKEN_FILE) as f:
            t = f.read().strip()
            if t:
                return t
    except OSError:
        pass
    t = "".join(secrets.choice("0123456789") for _ in range(6))
    with open(TOKEN_FILE, "w") as f:
        f.write(t)
    os.chmod(TOKEN_FILE, 0o600)
    return t


# ---------------------------------------------------------------- 마우스 제어 (macOS Quartz)
class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


# CGEventType / CGMouseButton 상수
L_DOWN, L_UP, R_DOWN, R_UP, MOVED, L_DRAGGED = 1, 2, 3, 4, 5, 6
CLICK_STATE_FIELD = 1  # kCGMouseEventClickState
SCROLL_PIXEL = 0       # kCGScrollEventUnitPixel

# ---- 진짜 매직 트랙패드와 같은 신호 (실제 맥에서 동작 확인한 값) -----------------------
# 스크롤: 손가락이 닿아 움직이는 동안은 '단계(phase)', 손을 뗀 뒤 미끄러지는 동안은 '관성(momentum) 단계'를
# 붙여 보낸다. 앱들은 이 단계로 제스처의 시작·끝을 구분한다 (Safari 뒤로가기 스와이프, 탄성 스크롤 등).
F_SCROLL_CONTINUOUS = 88   # kCGScrollWheelEventIsContinuous (휠이 아닌 트랙패드식)
F_SCROLL_PHASE = 99        # kCGScrollWheelEventScrollPhase
F_MOMENTUM_PHASE = 123     # kCGScrollWheelEventMomentumPhase
PH_BEGAN, PH_CHANGED, PH_ENDED = 1, 2, 4
MOM_BEGIN, MOM_CONTINUE, MOM_END = 1, 2, 3
# 핀치·회전: 트랙패드 '제스처' 신호 (이벤트 종류 29). 애플이 공개하지 않은 값이지만
# 애플 WebKit 테스트 도구와 여러 공개 프로젝트가 쓰는 값이고, 이 맥(미리보기·Safari·피그마)에서 확인함.
GESTURE_EVENT = 29
F_GESTURE_HID_TYPE, F_GESTURE_ZOOM, F_GESTURE_ROTATION, F_GESTURE_PHASE = 110, 113, 114, 132
HID_ZOOM, HID_ROTATION = 8, 5

# 세 손가락 동작 → 맥 기본 단축키. 아이폰이 보낼 수 있는 건 이 목록뿐 (임의의 키 입력은 불가).
CMD, CTRL, SHIFT, OPT = 0x100000, 0x40000, 0x20000, 0x80000
ARROW = 0x800000 | 0x200000   # 화살표 키는 실제 키보드처럼 fn·숫자패드 표시가 있어야 시스템 단축키가 동작
MOD_KEYS = [(CMD, 55), (CTRL, 59), (SHIFT, 56), (OPT, 58)]
GESTURES = {
    "mission":     (126, CTRL | ARROW),   # ⌃ ↑   Mission Control   (세 손가락 위로)
    "expose":      (125, CTRL | ARROW),   # ⌃ ↓   앱 Exposé         (세 손가락 아래로)
    "space_left":  (123, CTRL | ARROW),   # ⌃ ←   왼쪽 데스크톱으로  (세 손가락 오른쪽으로 밀기)
    "space_right": (124, CTRL | ARROW),   # ⌃ →   오른쪽 데스크톱으로 (세 손가락 왼쪽으로 밀기)
    "lookup":      (2,   CMD | CTRL),     # ⌃⌘ D  찾아보기          (세 손가락 탭)
}


def _natural_scrolling():
    """맥의 '자연스러운 스크롤' 설정을 읽는다 (기본값: 켜짐)."""
    if sys.platform != "darwin":
        return True
    try:
        out = subprocess.run(["defaults", "read", "-g", "com.apple.swipescrolldirection"],
                             capture_output=True, text=True, timeout=2).stdout.strip()
        return out != "0"
    except Exception:
        return True


class MacMouse:
    def __init__(self):
        V, U32, I32, I64 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_int64
        self.cg = cg = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        self.cf = cf = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

        cg.CGEventSourceCreate.restype, cg.CGEventSourceCreate.argtypes = V, [ctypes.c_int32]
        cg.CGEventCreate.restype, cg.CGEventCreate.argtypes = V, [V]
        cg.CGEventSetType.restype, cg.CGEventSetType.argtypes = None, [V, U32]
        cg.CGEventGetLocation.restype, cg.CGEventGetLocation.argtypes = CGPoint, [V]
        cg.CGEventCreateMouseEvent.restype = V
        cg.CGEventCreateMouseEvent.argtypes = [V, U32, CGPoint, U32]
        cg.CGEventSetIntegerValueField.argtypes = [V, U32, I64]
        cg.CGEventSetDoubleValueField.restype = None
        cg.CGEventSetDoubleValueField.argtypes = [V, U32, ctypes.c_double]
        cg.CGEventPost.restype, cg.CGEventPost.argtypes = None, [U32, V]
        cg.CGGetActiveDisplayList.argtypes = [U32, ctypes.POINTER(U32), ctypes.POINTER(U32)]
        cg.CGDisplayBounds.restype, cg.CGDisplayBounds.argtypes = CGRect, [U32]
        cf.CFRelease.restype, cf.CFRelease.argtypes = None, [V]
        cg.CGEventCreateKeyboardEvent.restype = V
        cg.CGEventCreateKeyboardEvent.argtypes = [V, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventSetFlags.restype, cg.CGEventSetFlags.argtypes = None, [V, ctypes.c_uint64]

        # 스크롤: macOS 13+ 의 비가변인자 버전을 우선 사용 (Apple Silicon에서 안전)
        if hasattr(cg, "CGEventCreateScrollWheelEvent2"):
            self._scroll_fn = cg.CGEventCreateScrollWheelEvent2
            self._scroll_fn.argtypes = [V, U32, U32, I32, I32, I32]
        else:
            self._scroll_fn = cg.CGEventCreateScrollWheelEvent
            self._scroll_fn.argtypes = [V, U32, U32, I32, I32]
            self._scroll_old = True
        self._scroll_fn.restype = V

        # 스크롤·제스처는 '독립된 이벤트 출처'로 보낸다: 시스템 전체의 키 상태(Control 등)를
        # 바꾸지도, 물려받지도 않게 해서 '줌 모드가 남아 있는' 문제를 원천 차단.
        self.src = cg.CGEventSourceCreate(-1)          # kCGEventSourceStatePrivate

        self.lock = threading.Lock()
        self.left_down = False
        self.right_down = False
        self.click_count = 1
        self.last_down = (0.0, 0.0, 0.0)  # time, x, y
        self.scroll_rem = [0.0, 0.0]
        self.natural = _natural_scrolling()
        self._natural_check = time.time()
        self._refresh_displays()

    # 접근성 권한 ----------------------------------------------------------
    def trusted(self, prompt=False):
        cg, cf = self.cg, self.cf
        try:
            if prompt:
                V = ctypes.c_void_p
                key = V.in_dll(cg, "kAXTrustedCheckOptionPrompt")
                true = V.in_dll(cf, "kCFBooleanTrue")
                keys = (V * 1)(key.value)
                vals = (V * 1)(true.value)
                kcb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
                vcb = ctypes.addressof(ctypes.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
                cf.CFDictionaryCreate.restype = V
                cf.CFDictionaryCreate.argtypes = [V, V, V, ctypes.c_long, V, V]
                d = cf.CFDictionaryCreate(None, keys, vals, 1, kcb, vcb)
                cg.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
                cg.AXIsProcessTrustedWithOptions.argtypes = [V]
                ok = cg.AXIsProcessTrustedWithOptions(d)
                cf.CFRelease(d)
                return bool(ok)
            cg.AXIsProcessTrusted.restype = ctypes.c_bool
            return bool(cg.AXIsProcessTrusted())
        except Exception:
            return True  # 확인 불가 시 경고 생략

    # 화면 범위 ------------------------------------------------------------
    def _refresh_displays(self):
        ids = (ctypes.c_uint32 * 16)()
        n = ctypes.c_uint32(0)
        self.cg.CGGetActiveDisplayList(16, ids, ctypes.byref(n))
        self.displays = [self.cg.CGDisplayBounds(ids[i]) for i in range(n.value)]
        self._display_check = time.time()

    def _clamp(self, x, y):
        if time.time() - self._display_check > 5:
            self._refresh_displays()
        for r in self.displays:
            if r.origin.x <= x < r.origin.x + r.size.width and r.origin.y <= y < r.origin.y + r.size.height:
                return x, y
        # 화면 밖이면 가장 가까운 화면 안으로
        best = None
        for r in self.displays:
            cx = min(max(x, r.origin.x), r.origin.x + r.size.width - 1)
            cy = min(max(y, r.origin.y), r.origin.y + r.size.height - 1)
            d = (cx - x) ** 2 + (cy - y) ** 2
            if best is None or d < best[0]:
                best = (d, cx, cy)
        return (best[1], best[2]) if best else (x, y)

    def _pos(self):
        e = self.cg.CGEventCreate(None)
        p = self.cg.CGEventGetLocation(e)
        self.cf.CFRelease(e)
        return p.x, p.y

    def _post(self, etype, x, y, button, click_state=None):
        e = self.cg.CGEventCreateMouseEvent(None, etype, CGPoint(x, y), button)
        if click_state is not None:
            self.cg.CGEventSetIntegerValueField(e, CLICK_STATE_FIELD, click_state)
        self.cg.CGEventPost(0, e)  # kCGHIDEventTap
        self.cf.CFRelease(e)

    # 커서·클릭 ------------------------------------------------------------
    def move(self, dx, dy):
        with self.lock:
            x, y = self._pos()
            x, y = self._clamp(x + dx, y + dy)
            if self.left_down:
                self._post(L_DRAGGED, x, y, 0, self.click_count)
            else:
                self._post(MOVED, x, y, 0)

    def button(self, btn, down):
        with self.lock:
            x, y = self._pos()
            if btn == "r":
                self.right_down = down
                self._post(R_DOWN if down else R_UP, x, y, 1, 1)
                return
            if down:
                t, lx, ly = self.last_down
                now = time.time()
                if now - t < 0.4 and abs(x - lx) < 6 and abs(y - ly) < 6:
                    self.click_count = min(self.click_count + 1, 3)
                else:
                    self.click_count = 1
                self.last_down = (now, x, y)
                self.left_down = True
                self._post(L_DOWN, x, y, 0, self.click_count)
            else:
                self.left_down = False
                self._post(L_UP, x, y, 0, self.click_count)

    def click(self, btn):
        self.button(btn, True)
        self.button(btn, False)

    def release_all(self):
        """눌린 채 남은 버튼을 모두 놓는다 (연결 끊김·서버 종료 시)."""
        if self.left_down:
            self.button("l", False)
        if self.right_down:
            self.button("r", False)

    # 스크롤 (트랙패드 단계 포함) ----------------------------------------------
    def scroll(self, dx, dy, phase=0, momentum=0, force=False):
        """반올림 후 움직임이 없으면 보내지 않음(False). force=True면 0이라도 단계 신호를 보냄."""
        with self.lock:
            if time.time() - self._natural_check > 10:
                self.natural, self._natural_check = _natural_scrolling(), time.time()
            if not self.natural:           # 맥에서 '자연스러운 스크롤'을 끈 경우 진짜 트랙패드처럼 반대로
                dx, dy = -dx, -dy
            self.scroll_rem[0] += dy
            self.scroll_rem[1] += dx
            v, h = int(self.scroll_rem[0]), int(self.scroll_rem[1])
            if not v and not h and not force:
                return False
            self.scroll_rem[0] -= v
            self.scroll_rem[1] -= h
            if getattr(self, "_scroll_old", False):
                e = self._scroll_fn(self.src, SCROLL_PIXEL, 2, v, h)
            else:
                e = self._scroll_fn(self.src, SCROLL_PIXEL, 2, v, h, 0)
            self.cg.CGEventSetIntegerValueField(e, F_SCROLL_CONTINUOUS, 1)
            self.cg.CGEventSetIntegerValueField(e, F_SCROLL_PHASE, phase)
            self.cg.CGEventSetIntegerValueField(e, F_MOMENTUM_PHASE, momentum)
            self.cg.CGEventPost(0, e)
            self.cf.CFRelease(e)
            return True

    def scroll_reset(self):
        with self.lock:
            self.scroll_rem = [0.0, 0.0]

    # 핀치·회전 (트랙패드 제스처 신호) -------------------------------------------
    def _gesture_event(self, hid, field, value, phase):
        with self.lock:
            e = self.cg.CGEventCreate(self.src)
            self.cg.CGEventSetType(e, GESTURE_EVENT)
            self.cg.CGEventSetIntegerValueField(e, F_GESTURE_HID_TYPE, hid)
            self.cg.CGEventSetIntegerValueField(e, F_GESTURE_PHASE, phase)
            self.cg.CGEventSetDoubleValueField(e, field, value)
            self.cg.CGEventPost(0, e)
            self.cf.CFRelease(e)

    def magnify(self, amount, phase):
        """amount: 배율 변화 (0.05 = 5% 확대, -0.05 = 축소)."""
        self._gesture_event(HID_ZOOM, F_GESTURE_ZOOM, amount, phase)

    def rotate(self, degrees, phase):
        """degrees: 회전 각도 (양수 = 반시계 방향)."""
        self._gesture_event(HID_ROTATION, F_GESTURE_ROTATION, degrees, phase)

    # 세 손가락 동작용 단축키 ---------------------------------------------------
    def _key(self, code, down, flags):
        e = self.cg.CGEventCreateKeyboardEvent(None, code, down)
        self.cg.CGEventSetFlags(e, flags)
        self.cg.CGEventPost(0, e)
        self.cf.CFRelease(e)

    def gesture(self, name):
        """맥 기본 단축키로 보낸다. 실제 키보드처럼 수식키를 먼저 누르고, 마지막에 반드시 뗀다."""
        code, flags = GESTURES[name]
        with self.lock:
            held = 0
            for m, k in MOD_KEYS:
                if flags & m:
                    held |= m
                    self._key(k, True, held)
            self._key(code, True, flags)
            self._key(code, False, flags)
            for m, k in reversed(MOD_KEYS):
                if flags & m:
                    held &= ~m
                    self._key(k, False, held)


class DummyMouse:
    """맥이 아닌 환경에서 테스트용: 동작을 기록만 한다."""
    def __init__(self):
        self.log = []
        self.left_down = self.right_down = False
        self.debug = bool(os.environ.get("PHONEPAD_DEBUG"))
        self.rem = [0.0, 0.0]

    def _rec(self, *a):
        self.log.append(a)
        if self.debug:
            print("MOUSE", *a, flush=True)

    def trusted(self, prompt=False):
        return True

    def move(self, dx, dy): self._rec("move", dx, dy)
    def click(self, b): self._rec("click", b)
    def gesture(self, name): self._rec("gesture", name)
    def magnify(self, amount, phase): self._rec("magnify", round(amount, 5), phase)
    def rotate(self, degrees, phase): self._rec("rotate", round(degrees, 3), phase)
    def scroll_reset(self): self.rem = [0.0, 0.0]

    def scroll(self, dx, dy, phase=0, momentum=0, force=False):
        self.rem[0] += dx
        self.rem[1] += dy
        h, v = int(self.rem[0]), int(self.rem[1])
        if not h and not v and not force:
            return False
        self.rem[0] -= h
        self.rem[1] -= v
        self._rec("scroll", h, v, phase, momentum)
        return True

    def button(self, b, down):
        setattr(self, "left_down" if b == "l" else "right_down", down)
        self._rec("down" if down else "up", b)

    def release_all(self):
        if self.left_down:
            self.button("l", False)
        if self.right_down:
            self.button("r", False)


MOUSE = MacMouse() if sys.platform == "darwin" else DummyMouse()


class Smoother:
    """커서·스크롤·핀치를 부드럽게, 그리고 진짜 트랙패드와 같은 순서로 보낸다.

    1) 끊김 방지: Wi-Fi는 신호를 몰아서 보내기 때문에, 받은 양을 쌓아 두고 초당 120번 일정한 박자로
       조금씩 꺼내 보낸다 (지연은 수십 ms 이내).
    2) 단계 관리: 진짜 트랙패드는 '시작 → 진행 → 끝'을 반드시 짝지어 보낸다. 아이폰이 보낸
       시작/끝 표시를 받아, 쌓인 움직임을 모두 보낸 '뒤에' 끝 신호를 보낸다. 끝이 빠지면 앱이
       제스처가 계속되는 줄 알고 엉뚱하게 동작하므로(예: 줌 모드가 남음), 연결이 끊기거나
       신호가 한동안 없으면 스스로 끝을 보내 정리한다."""
    HZ = 120
    DRAIN = 0.5            # 한 박자에 쌓인 양의 몇 %를 꺼낼지
    STALE = 1.5            # 이 시간(초) 동안 아무 신호가 없으면 열린 제스처를 스스로 닫음

    def __init__(self, mouse):
        self.mouse = mouse
        self.lock = threading.Lock()        # 쌓인 값 보호
        self.post_lock = threading.RLock()  # 맥으로 보내는 순서 보호
        self.wake = threading.Event()
        self.move = [0.0, 0.0]
        self.scroll = [0.0, 0.0]            # 손가락 스크롤
        self.mom = [0.0, 0.0]               # 관성 스크롤
        self.zoom = [0.0, 0.0]              # [ln(배율), 0]
        self.rot = [0.0, 0.0]               # [각도, 0]
        self.scroll_st = None               # None | "pending"(시작 표시만 받음) | "active"(시작 신호 보냄)
        self.mom_st = None
        self.pinch_open = False
        self.zoom_st = None
        self.rot_st = None
        self.last_activity = time.time()
        threading.Thread(target=self._run, daemon=True).start()

    # ---- 아이폰에서 받은 움직임 쌓기
    def _add(self, acc, a, b):
        with self.lock:
            acc[0] += a
            acc[1] += b
            self.last_activity = time.time()
        self.wake.set()

    def add_move(self, dx, dy): self._add(self.move, dx, dy)
    def add_scroll(self, dx, dy): self._add(self.scroll, dx, dy)
    def add_momentum(self, dx, dy): self._add(self.mom, dx, dy)
    def add_zoom(self, ln_scale): self._add(self.zoom, ln_scale, 0.0)
    def add_rotate(self, degrees): self._add(self.rot, degrees, 0.0)

    @staticmethod
    def _take(acc, frac, small=1.0):
        if abs(acc[0]) + abs(acc[1]) < small:
            out = (acc[0], acc[1])          # 남은 게 적으면 한 번에 마무리
        else:
            out = (acc[0] * frac, acc[1] * frac)
        acc[0] -= out[0]
        acc[1] -= out[1]
        return out

    # ---- 쌓인 것 보내기 (post_lock 안에서만 호출)
    def _drain(self, frac):
        with self.lock:
            m = self._take(self.move, frac)
            sc = self._take(self.scroll, frac)
            mo = self._take(self.mom, frac)
            z = self._take(self.zoom, frac, 0.002)[0]
            r = self._take(self.rot, frac, 0.2)[0]
        if m[0] or m[1]:
            self.mouse.move(*m)
        if sc[0] or sc[1]:
            if self.scroll_st:
                phase = PH_BEGAN if self.scroll_st == "pending" else PH_CHANGED
                if self.mouse.scroll(sc[0], sc[1], phase=phase):
                    self.scroll_st = "active"
            else:
                self.mouse.scroll(sc[0], sc[1])           # (시작 표시 없는 예전 방식 호환)
        if mo[0] or mo[1]:
            if self.mom_st:
                mphase = MOM_BEGIN if self.mom_st == "pending" else MOM_CONTINUE
                if self.mouse.scroll(mo[0], mo[1], momentum=mphase):
                    self.mom_st = "active"
        if z and self.pinch_open:
            self.mouse.magnify(math.exp(z) - 1, PH_BEGAN if self.zoom_st is None else PH_CHANGED)
            self.zoom_st = "active"
        if r and self.pinch_open:
            self.mouse.rotate(r, PH_BEGAN if self.rot_st is None else PH_CHANGED)
            self.rot_st = "active"

    def _drain_all(self):
        self._drain(1.0)
        self._drain(1.0)

    # ---- 시작/끝 표시 (아이폰 → 서버)
    def scroll_begin(self):
        with self.post_lock:
            self._drain_all()
            self._end_momentum()          # 미끄러지는 중에 다시 손가락을 대면 관성 멈춤
            self._end_scroll()
            self.mouse.scroll_reset()
            self.scroll_st = "pending"

    def scroll_end(self):
        with self.post_lock:
            self._drain_all()
            self._end_scroll()

    def momentum_begin(self):
        with self.post_lock:
            self._drain_all()
            self._end_momentum()
            self.mom_st = "pending"

    def momentum_end(self):
        with self.post_lock:
            self._drain_all()
            self._end_momentum()

    def pinch_begin(self):
        with self.post_lock:
            self._drain_all()
            self._end_pinch()
            self.pinch_open = True

    def pinch_end(self):
        with self.post_lock:
            self._drain_all()
            self._end_pinch()

    def _end_scroll(self):
        if self.scroll_st == "active":
            self.mouse.scroll(0, 0, phase=PH_ENDED, force=True)
        self.scroll_st = None

    def _end_momentum(self):
        if self.mom_st == "active":
            self.mouse.scroll(0, 0, momentum=MOM_END, force=True)
        self.mom_st = None

    def _end_pinch(self):
        if self.zoom_st:
            self.mouse.magnify(0.0, PH_ENDED)
        if self.rot_st:
            self.mouse.rotate(0.0, PH_ENDED)
        self.zoom_st = self.rot_st = None
        self.pinch_open = False

    def end_all(self):
        """연결이 끊기거나 종료할 때: 남은 움직임을 보내고 열린 제스처를 모두 닫는다."""
        with self.post_lock:
            self._drain_all()
            self._end_scroll()
            self._end_momentum()
            self._end_pinch()

    def flush(self):
        """클릭·버튼 직전에 호출: 남은 이동을 모두 반영해 클릭이 정확한 위치에서 일어나게 한다."""
        with self.post_lock:
            self._drain_all()

    def _busy(self):
        with self.lock:
            return any(self.move) or any(self.scroll) or any(self.mom) or self.zoom[0] or self.rot[0]

    def _run(self):
        tick = 1.0 / self.HZ
        nxt = time.perf_counter()
        while True:
            if not self._busy():
                self.wake.wait(timeout=0.5)
                self.wake.clear()
                nxt = time.perf_counter()
                # 안전장치: 제스처가 열린 채 신호가 끊기면 스스로 닫는다
                if (self.scroll_st or self.mom_st or self.pinch_open) and \
                        time.time() - self.last_activity > self.STALE:
                    try:
                        self.end_all()
                    except Exception as e:
                        print("제스처 정리 오류:", e, flush=True)
                continue
            try:
                with self.post_lock:
                    self._drain(self.DRAIN)
            except Exception as e:
                print("이동 오류:", e, flush=True)
            nxt += tick
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.perf_counter()   # 밀렸으면 박자 다시 맞춤


SMOOTH = Smoother(MOUSE)
TOKEN = load_token(new="--new-code" in sys.argv)


# ---------------------------------------------------------------- 무차별 대입 방어
class Guard:
    """코드를 틀리면 기기(IP)별로 잠그고, 전체 실패가 많으면 서버 전체를 잠근다.
    6자리(100만 가지)라도 10분에 최대 20번만 시도할 수 있어 대입이 사실상 불가능해진다."""
    PER_IP_FREE = 5          # IP당 허용 실패 횟수
    GLOBAL_LIMIT = 20        # 10분 동안 전체 허용 실패 횟수
    WINDOW = 600

    def __init__(self):
        self.lock = threading.Lock()
        self.ip = {}          # ip -> [실패수, 잠금해제시각]
        self.fails = []       # 전체 실패 시각
        self.global_until = 0.0

    def blocked(self, ip):
        now = time.time()
        with self.lock:
            if now < self.global_until:
                return True
            rec = self.ip.get(ip)
            return bool(rec and now < rec[1])

    def fail(self, ip):
        now = time.time()
        with self.lock:
            rec = self.ip.setdefault(ip, [0, 0.0])
            rec[0] += 1
            if rec[0] >= self.PER_IP_FREE:   # 60초부터 두 배씩, 최대 1시간
                rec[1] = now + min(60 * 2 ** (rec[0] - self.PER_IP_FREE), 3600)
            self.fails = [t for t in self.fails if now - t < self.WINDOW] + [now]
            if len(self.fails) >= self.GLOBAL_LIMIT:
                self.global_until = now + self.WINDOW
                print("🚨 접속 코드 실패가 너무 많아 10분간 모든 새 접속을 막습니다. "
                      "누군가 코드를 맞히려 하는 중일 수 있어요. (--new-code 로 코드 변경 권장)", flush=True)

    def success(self, ip):
        with self.lock:
            self.ip.pop(ip, None)


GUARD = Guard()


# ---------------------------------------------------------------- 요청 출처 확인
def _host_only(h):
    h = h.strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")]
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def host_allowed(host):
    """DNS 리바인딩 방어: 'evil.com' 같은 외부 도메인 이름으로 들어온 요청은 거절.
    IP 주소, localhost, 맥의 .local 이름만 허용한다."""
    h = _host_only(host)
    if not h:
        return False
    if h == "localhost" or h.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


def is_loopback_host(host):
    return _host_only(host) in ("localhost", "127.0.0.1", "::1")


def origin_ok(headers):
    """다른 웹사이트가 몰래 이 서버에 WebSocket을 여는 것(CSWSH) 방지."""
    origin = headers.get("origin")
    if origin is None:
        return True  # 브라우저가 아닌 클라이언트 (코드는 여전히 필요)
    netloc = urllib.parse.urlsplit(origin).netloc
    return netloc.lower() == headers.get("host", "").lower() and host_allowed(netloc)


# ---------------------------------------------------------------- 네트워크 정보
def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # 실제로 패킷을 보내지 않음
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def local_hostname():
    if sys.platform == "darwin":
        try:
            n = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True,
                               text=True, timeout=2).stdout.strip()
            if n:
                return n + ".local"
        except Exception:
            pass
    h = socket.gethostname()
    return h if h.endswith(".local") else h + ".local"


# ---------------------------------------------------------------- 통신 암호화 (HTTPS/WSS)
# 맥 안에 '나만의 인증기관(CA)'을 만들고, 그 CA로 서버 인증서를 발급한다.
# 아이폰에는 CA 인증서를 한 번만 설치하면, 이후 IP가 바뀌어 서버 인증서를 새로 발급해도 그대로 신뢰된다.
CERT_DIR = os.path.expanduser("~/.phonepad")
CA_KEY, CA_CRT = os.path.join(CERT_DIR, "ca.key"), os.path.join(CERT_DIR, "ca.crt")
SRV_KEY, SRV_CRT = os.path.join(CERT_DIR, "server.key"), os.path.join(CERT_DIR, "server.crt")
SRV_META = os.path.join(CERT_DIR, "server.json")
HELPER_PORT = PORT + 1  # 인증서 내려받기·맥 연결 안내용 (암호화 필요 없는 공개 정보만)
TLS = "--no-tls" not in sys.argv

# 인증서가 유효한 범위를 '내 집 네트워크 주소'로 제한한다 (이름 제약).
# 혹시 CA 키가 유출돼도 google.com 같은 외부 사이트용 가짜 인증서로는 쓸 수 없게 하기 위함.
CA_CONF = """[req]
distinguished_name = dn
prompt = no
[dn]
CN = __CN__
O = PhonePad
[v3_ca]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
nameConstraints = permitted;DNS:local, permitted;DNS:localhost, permitted;IP:10.0.0.0/255.0.0.0, permitted;IP:172.16.0.0/255.240.0.0, permitted;IP:192.168.0.0/255.255.0.0, permitted;IP:169.254.0.0/255.255.0.0, permitted;IP:100.64.0.0/255.192.0.0, permitted;IP:127.0.0.0/255.0.0.0
"""
LEAF_CONF = """[v3_leaf]
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = __SAN__
"""


def _openssl(*args):
    subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=CERT_DIR)


def _write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


# 키 방식: 타원곡선 ECDSA P-256.
# RSA는 '소인수분해가 어렵다'는 데 기대는데, 타원곡선은 다른 수학 문제(이산로그)에 기대므로
# 소인수분해를 쉽게 하는 새 기법이 나와도 영향을 받지 않는다. 키도 작고 빠르다.
KEY_ALG = "ec-p256"
CA_VERSION = os.path.join(CERT_DIR, "ca.version")


def _new_ec_key(path):
    # ecparam은 macOS 기본 openssl(LibreSSL)과 OpenSSL 3 모두에서 같은 방식으로 동작한다
    _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", path)
    os.chmod(path, 0o600)


def _ca_alg():
    try:
        with open(CA_VERSION) as f:
            return f.read().strip()
    except OSError:
        return "rsa"  # 표시가 없으면 이전 버전(RSA)으로 만든 것


def ensure_ca():
    """CA가 없으면 만들고, 이전 RSA CA면 백업한 뒤 타원곡선으로 새로 만든다.
    새로 만들었으면 True (아이폰에 인증서를 다시 설치해야 함)."""
    os.makedirs(CERT_DIR, mode=0o700, exist_ok=True)
    os.chmod(CERT_DIR, 0o700)
    if os.path.exists(CA_KEY) and os.path.exists(CA_CRT):
        if _ca_alg() == KEY_ALG:
            return False
        backup = os.path.join(CERT_DIR, f"old-rsa-{time.strftime('%Y%m%d-%H%M%S')}")
        os.makedirs(backup, mode=0o700)
        for name in os.listdir(CERT_DIR):
            p = os.path.join(CERT_DIR, name)
            if os.path.isfile(p):
                os.replace(p, os.path.join(backup, name))
        print(f"🔁 이전 RSA 인증서를 {backup} 로 옮기고 타원곡선 인증서로 교체합니다.", flush=True)
    cn = f"PhonePad Local CA {secrets.token_hex(3).upper()}"
    _write_private(os.path.join(CERT_DIR, "ca.cnf"), CA_CONF.replace("__CN__", cn))
    _new_ec_key(CA_KEY)
    _openssl("req", "-x509", "-new", "-key", CA_KEY, "-sha256", "-days", "3650",
             "-out", CA_CRT, "-config", "ca.cnf", "-extensions", "v3_ca")
    with open(CA_VERSION, "w") as f:
        f.write(KEY_ALG)
    return True


PERMITTED_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10", "127.0.0.0/8")]


def ip_permitted(ip):
    """CA의 이름 제약 안에 드는 (사설) IP인지. 학교망처럼 공인 IP면 .local 주소로 접속해야 한다."""
    try:
        a = ipaddress.ip_address(ip)
        return any(a in n for n in PERMITTED_NETS)
    except ValueError:
        return False


def _is_ip(s):
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def ensure_leaf():
    """서버 인증서를 현재 IP/이름에 맞게 유지. 바뀌었거나 만료 30일 전이면 새로 발급."""
    ip, host = lan_ip(), local_hostname()
    try:
        with open(SRV_META) as f:
            meta = json.load(f)
        if (meta.get("ip") == ip and meta.get("host") == host and meta.get("alg") == KEY_ALG
                and os.path.exists(SRV_CRT)
                and os.path.exists(SRV_KEY) and meta.get("expires", 0) - time.time() > 30 * 86400):
            return False
    except (OSError, ValueError):
        pass
    names = [f"DNS:{host}", "DNS:localhost"] if not _is_ip(host) else ["DNS:localhost"]
    ips = sorted({ip, "127.0.0.1"} if ip_permitted(ip) else {"127.0.0.1"})
    san = ", ".join(names + [f"IP:{i}" for i in ips])
    _write_private(os.path.join(CERT_DIR, "leaf.cnf"), LEAF_CONF.replace("__SAN__", san))
    _new_ec_key(SRV_KEY)
    _openssl("req", "-new", "-key", SRV_KEY, "-out", "server.csr", "-subj", "/CN=PhonePad")
    days = 397  # 애플 기준(최대 398일) 이내
    _openssl("x509", "-req", "-in", "server.csr", "-CA", CA_CRT, "-CAkey", CA_KEY,
             "-set_serial", "0x" + secrets.token_hex(16), "-sha256", "-days", str(days),
             "-out", SRV_CRT, "-extfile", "leaf.cnf", "-extensions", "v3_leaf")
    os.chmod(SRV_KEY, 0o600)
    with open(SRV_META, "w") as f:
        json.dump({"ip": ip, "host": host, "alg": KEY_ALG, "expires": time.time() + days * 86400}, f)
    return True


def ca_fingerprint():
    with open(CA_CRT) as f:
        der = ssl.PEM_cert_to_DER_cert(f.read())
    h = hashlib.sha256(der).hexdigest().upper()
    return " ".join(h[i:i + 2] for i in range(0, len(h), 2))


CTX = None
if TLS:
    if shutil.which("openssl") is None:
        print("⚠️  openssl을 찾지 못해 암호화 없이 실행합니다.", flush=True)
        TLS = False
    else:
        if ensure_ca():
            print("🔐 새 보안 인증서를 만들었습니다. 아이폰에 한 번 설치해야 합니다.\n"
                  "   (예전에 설치한 PhonePad 인증서가 있다면: 아이폰 설정 → 일반 → VPN 및 기기 관리에서 삭제)",
                  flush=True)
        ensure_leaf()
        CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        CTX.minimum_version = ssl.TLSVersion.TLSv1_2
        CTX.load_cert_chain(SRV_CRT, SRV_KEY)


def phone_urls():
    scheme = "https" if TLS else "http"
    urls = [f"{scheme}://{lan_ip()}:{PORT}/?k={TOKEN}",
            f"{scheme}://{local_hostname()}:{PORT}/?k={TOKEN}"]
    if TLS and not ip_permitted(lan_ip()):
        urls.reverse()  # 공인 IP 네트워크: 인증서가 .local 이름에만 유효하므로 그걸 먼저(QR에 사용)
    return urls


def ca_url():
    return f"http://{lan_ip()}:{HELPER_PORT}/"


# ---------------------------------------------------------------- WebSocket
def ws_recv(rf):
    h = rf.read(2)
    if len(h) < 2:
        return None, None
    b1, b2 = h[0], h[1]
    op, n = b1 & 0x0F, b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", rf.read(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", rf.read(8))[0]
    if n > 1 << 16:
        return None, None
    mask = rf.read(4) if b2 & 0x80 else b"\0\0\0\0"
    data = bytearray(rf.read(n))
    for i in range(len(data)):
        data[i] ^= mask[i & 3]
    return op, bytes(data)


def ws_send(wf, op, data=b""):
    n = len(data)
    if n < 126:
        head = struct.pack(">BB", 0x80 | op, n)
    elif n < 1 << 16:
        head = struct.pack(">BBH", 0x80 | op, 126, n)
    else:
        head = struct.pack(">BBQ", 0x80 | op, 127, n)
    wf.write(head + data)
    wf.flush()


def _num(v, limit):
    """조작된 값 방어: 숫자가 아니거나 NaN/무한대면 0, 너무 크면 잘라낸다."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return 0.0
    return max(-limit, min(limit, float(v)))


def handle_msg(m):
    if not isinstance(m, dict):
        return
    t, b = m.get("t"), m.get("b")
    if b not in ("l", "r"):
        b = "l"
    if t == "m":
        SMOOTH.add_move(_num(m.get("x"), 3000), _num(m.get("y"), 3000))
    elif t == "s":                                   # 두 손가락 스크롤 (m=1: 관성)
        dx, dy = _num(m.get("x"), 5000), _num(m.get("y"), 5000)
        (SMOOTH.add_momentum if m.get("m") else SMOOTH.add_scroll)(dx, dy)
    elif t == "sp":                                  # 스크롤 시작/끝, 관성 시작/끝
        {"b": SMOOTH.scroll_begin, "e": SMOOTH.scroll_end,
         "mb": SMOOTH.momentum_begin, "me": SMOOTH.momentum_end}.get(m.get("p"), lambda: None)()
    elif t == "gp":                                  # 핀치·회전 시작/끝
        {"b": SMOOTH.pinch_begin, "e": SMOOTH.pinch_end}.get(m.get("p"), lambda: None)()
    elif t == "z":                                   # 핀치: ln(배율 변화)
        SMOOTH.add_zoom(_num(m.get("v"), 2))
    elif t == "r":                                   # 회전: 각도 (반시계 +)
        SMOOTH.add_rotate(_num(m.get("v"), 90))
    elif t == "c":
        SMOOTH.flush()
        MOUSE.click(b)
    elif t in ("d", "u"):
        SMOOTH.flush()
        MOUSE.button(b, t == "d")
    elif t == "g" and isinstance(m.get("n"), str) and m["n"] in GESTURES:   # 허용 목록에 있는 동작만
        SMOOTH.flush()
        MOUSE.gesture(m["n"])


def _reject_const(c):
    raise ValueError("NaN/Infinity 거부")


# ---------------------------------------------------------------- HTTP + WS 핸들러
_STYLE = """<style>body{font-family:-apple-system,system-ui,sans-serif;background:#111;color:#eee;margin:0;
padding:32px 20px;display:flex;flex-direction:column;align-items:center;gap:22px;line-height:1.6}
.step{background:#1b1b1f;border:1px solid #2a2a2e;border-radius:16px;padding:20px 24px;max-width:560px;width:100%;box-sizing:border-box}
h2{margin:0}h3{margin:0 0 10px}.qr{background:#fff;padding:12px;border-radius:12px;display:inline-block}
code{background:#26262b;padding:4px 8px;border-radius:6px;font-size:14px;word-break:break-all}
.code{font-size:36px;letter-spacing:8px;font-weight:700}p,li{color:#b5b5bb}small{color:#7a7a80;word-break:break-all}
button,.btn{font-size:15px;padding:10px 18px;border-radius:10px;border:0;background:#0a84ff;color:#fff;text-decoration:none;display:inline-block}
ol{padding-left:20px;margin:8px 0}</style>"""

CONNECT_PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>PhonePad 연결</title>""" + _STYLE + """
</head><body><h2>📱 아이폰 연결</h2>
<div class="step"><h3>상태</h3>
<p>손쉬운 사용 권한: __PERM__</p>
<p><button onclick="if(confirm('PhonePad를 끌까요?'))fetch('/quit',{method:'POST'}).then(()=>{document.body.innerHTML='<h2>PhonePad를 껐어요.</h2><p>다시 쓰려면 PhonePad 앱(또는 server.py)을 실행하세요.</p>'})"
 style="background:#3a3a40">PhonePad 끄기</button></p></div>
<div class="step" id="s1"><h3>1단계 · 보안 인증서 설치 <small>(처음 한 번만)</small></h3>
<p><b>가장 안전한 방법 — AirDrop</b><br>
<button onclick="fetch('/reveal-ca',{method:'POST'})">Finder에서 인증서 보기</button><br>
파일 <code>ca.crt</code>를 우클릭 → 공유 → AirDrop → 내 아이폰</p>
<p><b>AirDrop이 안 되면</b> 아이폰 카메라로 이 QR을 찍어 내려받으세요 (집 Wi-Fi·핫스팟에서만):</p>
<div class="qr">__QR1__</div>
<p>아이폰에서 마무리:</p><ol>
<li>설정 앱 맨 위 <b>‘프로파일이 다운로드됨’</b> → 설치</li>
<li>설정 → 일반 → 정보 → 맨 아래 <b>인증서 신뢰 설정</b> → PhonePad 켜기</li></ol>
<small>인증서 지문(SHA-256): __FP__<br>아이폰의 프로파일 → 자세한 사항에서 같은 값인지 확인할 수 있어요.</small></div>
<div class="step"><h3>2단계 · 트랙패드 열기</h3>
<div class="qr">__QR2__</div>
<p>또는 아이폰 Safari 주소창에 입력:<br><code>__URL1__</code><br><code>__URL2__</code></p>
<p>접속 코드</p><div class="code">__TOKEN__</div>
<p>열린 뒤 공유 버튼 → <b>홈 화면에 추가</b> 하면 앱처럼 쓸 수 있어요.</p></div>
<script>if(!__TLS__)document.getElementById('s1').style.display='none';</script></body></html>"""

CA_PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PhonePad 인증서</title>""" + _STYLE + """
</head><body><div class="step"><h3>🔐 PhonePad 보안 인증서</h3>
<p>이 인증서를 설치하면 아이폰과 맥 사이의 통신이 암호화됩니다.</p>
<p><a class="btn" href="/ca.crt">인증서 내려받기</a></p>
<ol><li>‘허용’ → 닫기</li>
<li>설정 앱 맨 위 <b>‘프로파일이 다운로드됨’</b> → 설치</li>
<li>설정 → 일반 → 정보 → 맨 아래 <b>인증서 신뢰 설정</b> → PhonePad 켜기</li></ol>
<small>지문(SHA-256): __FP__<br>맥 화면에 표시된 값과 같은지 확인하세요.</small></div></body></html>"""


def _fill(page, **kv):
    for k, v in kv.items():
        page = page.replace(f"__{k}__", v)
    return page


class Handler(socketserver.StreamRequestHandler):
    def setup(self):
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.request.settimeout(10)  # 아무것도 안 보내고 붙잡고 있는 연결은 10초 뒤 끊음
        if self.server.role == "app" and CTX is not None:
            self.request = CTX.wrap_socket(self.request, server_side=True)  # 암호화 연결
        super().setup()

    def handle(self):
        try:
            self._handle()
        except (socket.timeout, ConnectionError, OSError):
            pass

    def _local(self, headers):
        return (self.client_address[0] in ("127.0.0.1", "::1")
                and is_loopback_host(headers.get("host", "")))

    def _handle(self):
        line = self.rfile.readline(8192).decode("latin-1")
        parts = line.split()
        if len(parts) < 2:
            return
        method, target = parts[0], parts[1]
        headers = {}
        for _ in range(64):  # 헤더 개수 제한 (메모리 공격 방어)
            h = self.rfile.readline(8192).decode("latin-1")
            if h in ("\r\n", "\n", ""):
                break
            k, _, v = h.partition(":")
            headers[k.strip().lower()] = v.strip()
        else:
            return
        if not host_allowed(headers.get("host", "")):
            return self.respond(403, "text/plain", b"forbidden host")
        path, _, query = target.partition("?")
        role = self.server.role
        if path == "/quit" and method == "POST" and self._local(headers):
            origin = urllib.parse.urlsplit(headers.get("origin", "")).netloc
            if origin.lower() != headers.get("host", "").lower() or not is_loopback_host(origin):
                return self.respond(403, "text/plain", b"forbidden")
            self.respond(200, "text/plain", b"bye")
            print("안내 화면에서 끄기를 눌렀습니다.", flush=True)
            QUIT_HOOK()
            return
        html_t = "text/html; charset=utf-8"

        if role == "app":  # 트랙패드 본체 (TLS 사용 시 https/wss)
            if headers.get("upgrade", "").lower() == "websocket":
                return self.websocket(headers, urllib.parse.parse_qs(query))
            if path in ("/", "/index.html"):
                with open(os.path.join(RES_DIR, "index.html"), "rb") as f:
                    return self.respond(200, html_t, f.read())
            if not TLS and path == "/connect" and self._local(headers):
                return self.respond(200, html_t, self.connect_page())
            return self.respond(404, "text/plain", b"not found")

        # role == "helper": 인증서 배포 + 맥 안내 페이지 (비밀 정보는 맥 자신에게만)
        if path == "/connect" and self._local(headers):
            return self.respond(200, html_t, self.connect_page())
        if path == "/reveal-ca" and method == "POST" and self._local(headers):
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", CA_CRT])
            return self.respond(200, "text/plain", b"ok")
        if path == "/ca.crt":
            with open(CA_CRT, "rb") as f:
                return self.respond(200, "application/x-x509-ca-cert", f.read())
        if path == "/":
            return self.respond(200, html_t, _fill(CA_PAGE, FP=ca_fingerprint()).encode())
        self.respond(404, "text/plain", b"not found")

    def connect_page(self):
        u1, u2 = phone_urls()
        return _fill(CONNECT_PAGE, QR1=qr.svg(ca_url(), 5) if TLS else "", QR2=qr.svg(u1, 5),
                     URL1=html.escape(u1), URL2=html.escape(u2), TOKEN=html.escape(TOKEN),
                     FP=ca_fingerprint() if TLS else "", TLS="true" if TLS else "false",
                     PERM=self._perm_html()).encode()

    @staticmethod
    def _perm_html():
        if MOUSE.trusted():
            return "✅ 켜짐"
        who = "PhonePad" if FROZEN else "터미널(또는 python3)"
        return ("⚠️ <b>꺼짐</b> — 커서가 움직이지 않아요.<br>시스템 설정 → 개인정보 보호 및 보안 → 손쉬운 사용에서 "
                f"<b>{who}</b>을(를) 켠 뒤 이 페이지를 새로고침하세요. (그래도 안 되면 PhonePad를 껐다 켜기)")

    def respond(self, code, ctype, body):
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 429: "Too Many Requests"}.get(code, "OK")
        self.wfile.write((f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\n"
                          f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                          "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
                          "Referrer-Policy: no-referrer\r\n"
                          f"Connection: close\r\n\r\n").encode() + body)

    def websocket(self, headers, qs):
        ip = self.client_address[0]
        if not origin_ok(headers):
            return self.respond(403, "text/plain", b"forbidden origin")
        if GUARD.blocked(ip):
            return self.respond(429, "text/plain", b"too many attempts")
        key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        wf, rf = self.wfile, self.rfile
        given = qs.get("k", [""])[0]
        if not secrets.compare_digest(given.encode(), TOKEN.encode()):  # 시간차 공격 방지 비교
            GUARD.fail(ip)
            time.sleep(0.5)  # 실패 응답을 늦춰 대입 속도 저하
            ws_send(wf, 1, b'{"t":"auth_fail"}')
            ws_send(wf, 8, struct.pack(">H", 1008))
            return
        GUARD.success(ip)
        self.connection.settimeout(None)  # 인증된 연결은 오래 유지해도 됨
        ws_send(wf, 1, json.dumps({"t": "ok", "perm": MOUSE.trusted()}).encode())
        print(f"[연결됨] {self.client_address[0]}", flush=True)
        try:
            while True:
                op, data = ws_recv(rf)
                if op is None or op == 8:
                    break
                if op == 9:
                    ws_send(wf, 10, data)
                    continue
                if op != 1:
                    continue
                try:
                    msg = json.loads(data, parse_constant=_reject_const)
                    for m in (msg[:20] if isinstance(msg, list) else [msg]):
                        handle_msg(m)
                except Exception as e:
                    print("메시지 오류:", e, flush=True)
        except (ConnectionError, OSError):
            pass
        finally:
            SMOOTH.end_all()     # 열린 스크롤·핀치를 닫고
            MOUSE.release_all()  # 눌린 버튼을 풀어준다
            print(f"[연결 끊김] {self.client_address[0]}", flush=True)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, handler, role="app"):
        self.role = role
        super().__init__(addr, handler)

    def handle_error(self, request, client_address):
        pass  # 암호화 협상 실패(인증서 미설치 등)·끊긴 연결은 조용히 무시


def print_banner():
    u1, u2 = phone_urls()
    print("━" * 60)
    quit_hint = "끄기: 안내 화면의 'PhonePad 끄기'" if FROZEN else "끝내려면 Ctrl+C"
    print(f" PhonePad 실행 중  {'🔒 암호화 연결' if TLS else '⚠️ 암호화 꺼짐(--no-tls)'}   ({quit_hint})")
    if TLS:
        print(f"  ① 아이폰에 인증서 설치(처음 한 번):  {ca_url()}")
        print(f"     지문: {ca_fingerprint()[:47]}…")
    print(f"  {'②' if TLS else ' '} 아이폰 Safari에서 열기:  {u1}")
    print(f"                       또는:  {u2}")
    print(f"     접속 코드: {TOKEN}")
    print(f"  맥에서 QR 안내 보기: http://localhost:{HELPER_PORT if TLS else PORT}/connect")
    print("━" * 60, flush=True)
    if "--no-qr" not in sys.argv:
        try:
            if TLS:
                print("\n① 인증서 설치 QR (처음 한 번, 집 Wi-Fi·핫스팟에서만. AirDrop이 더 안전해요)")
                print(qr.terminal(ca_url()))
            print(f"\n{'②' if TLS else ''} 트랙패드 열기 QR — 아이폰 카메라로 찍으세요")
            print(qr.terminal(u1), flush=True)
        except Exception:
            pass


def watch_network():
    """Wi-Fi가 바뀌어 IP가 달라지면 서버 인증서를 새로 발급해 바로 적용 (아이폰 재설치 불필요)."""
    while True:
        time.sleep(30)
        try:
            if ensure_leaf():
                CTX.load_cert_chain(SRV_CRT, SRV_KEY)
                print("🔄 네트워크가 바뀌어 인증서를 갱신했습니다.", flush=True)
                print_banner()
        except Exception as e:
            print("인증서 갱신 실패:", e, flush=True)


def _on_signal(signum, frame):
    # 터미널 창 닫기(SIGHUP), kill·자동 실행 끄기(SIGTERM)도 Ctrl+C와 똑같이 깔끔하게 끄기
    raise KeyboardInterrupt


def _bind(port, role):
    try:
        return Server(("0.0.0.0", port), Handler, role)
    except OSError as e:
        if e.errno in (48, 98):  # 주소가 이미 사용 중 (macOS 48, 리눅스 98)
            if FROZEN:  # 앱을 한 번 더 열었으면: 이미 켜진 PhonePad의 안내 화면만 열어 줌
                if sys.platform == "darwin":
                    subprocess.Popen(["open", f"http://localhost:{HELPER_PORT if TLS else PORT}/connect"])
                print("이미 실행 중이라 안내 화면만 열었습니다.", flush=True)
                sys.exit(0)
            print(f"❌ 포트 {port}를 이미 다른 프로그램이 쓰고 있어요.\n"
                  "   PhonePad가 이미 켜져 있지 않은지 확인하거나, 다른 포트로 실행하세요:\n"
                  "   PHONEPAD_PORT=9000 python3 server.py", flush=True)
            sys.exit(1)
        raise


APP = None
QUIT_HOOK = lambda: threading.Thread(target=APP.shutdown, daemon=True).start()   # noqa: E731


def new_token():
    """접속 코드를 새로 만들어 바로 적용 (앱 메뉴의 '접속 코드 새로 만들기')."""
    global TOKEN
    TOKEN = load_token(new=True)
    print("접속 코드를 새로 만들었습니다.", flush=True)
    return TOKEN


def _connect_url():
    return f"http://localhost:{HELPER_PORT if TLS else PORT}/connect"


def _load_gui():
    """앱 버전(맥)에서만 Dock 아이콘·메뉴를 띄운다. 불가능하면 None (백그라운드로 동작)."""
    if not (FROZEN and sys.platform == "darwin") or "--no-gui" in sys.argv:
        return None
    try:
        import mac_app
        return mac_app
    except Exception as e:
        print("메뉴 기능을 불러오지 못해 백그라운드로 실행합니다:", e, flush=True)
        return None


def _cleanup(app, helper):
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, signal.SIG_IGN)  # 정리하는 동안 두 번째 신호로 중단되지 않게
        except ValueError:
            pass  # 메인 스레드가 아닌 곳에서 호출된 경우 (정리는 그대로 진행)
    try:
        SMOOTH.end_all()
        MOUSE.release_all()  # 드래그 중에 꺼져도 버튼이 눌린 채 남지 않게
    except Exception:
        pass
    app.server_close()
    if helper:
        helper.shutdown()
        helper.server_close()
    print("\n종료합니다. (눌린 버튼 해제, 포트 반납 완료)", flush=True)


def main():
    global APP, QUIT_HOOK
    app = APP = _bind(PORT, "app")
    helper = None
    if TLS:
        helper = _bind(HELPER_PORT, "helper")
        threading.Thread(target=helper.serve_forever, daemon=True).start()
        threading.Thread(target=watch_network, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    print_banner()
    if not MOUSE.trusted(prompt=True):
        print("⚠️  손쉬운 사용 권한이 없어 커서가 움직이지 않습니다.\n"
              "   시스템 설정 → 개인정보 보호 및 보안 → 손쉬운 사용 에서\n"
              f"   {'PhonePad' if FROZEN else '이 프로그램(터미널 또는 python3)'}을 켠 뒤, 서버를 다시 실행하세요.", flush=True)
    if "--open" in sys.argv and sys.platform == "darwin":
        subprocess.Popen(["open", _connect_url()])

    gui = _load_gui()
    if gui:
        # 앱 버전: 메인 스레드는 맥 앱 화면(Dock·메뉴), 서버는 뒤에서 실행
        threading.Thread(target=app.serve_forever, daemon=True).start()
        QUIT_HOOK = gui.request_quit
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, lambda *a: gui.request_quit())

        def stop():
            app.shutdown()
            _cleanup(app, helper)

        gui.run({
            "stop": stop,
            "token": lambda: TOKEN,
            "new_token": new_token,
            "perm": MOUSE.trusted,
            "open_connect": lambda: subprocess.Popen(["open", _connect_url()]),
            "log_path": os.path.expanduser("~/Library/Logs/PhonePad.log"),
            "cert_dir": CERT_DIR,
        })
        return

    # 소스 버전(터미널): 기존과 동일
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _cleanup(app, helper)


if __name__ == "__main__":
    main()
