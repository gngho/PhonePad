"""
PhonePad 맥 앱 화면 — Dock 아이콘과 메뉴 (앱 버전에서만 사용)

- Dock 아이콘 클릭        → 연결 안내 화면 열기
- Dock 아이콘 우클릭      → 상태(접속 코드·권한) 확인, 안내 화면, 설정, 종료
- 화면 위 메뉴 막대       → 같은 메뉴 + ⌘Q 로 끄기

맥의 앱 시스템(Cocoa)을 파이썬에서 쓰기 위해 PyObjC를 사용합니다.
(앱을 만들 때 build_app.sh가 함께 넣어 주므로, 앱을 쓰는 사람은 설치할 필요가 없어요)
"""
import subprocess

import objc
from AppKit import (NSAlert, NSApplication, NSApplicationActivationPolicyRegular,
                    NSMenu, NSMenuItem, NSObject, NSTerminateNow)
from Foundation import NSTimer
from PyObjCTools import AppHelper

try:  # 로그인 항목 등록 (macOS 13 이상)
    from ServiceManagement import SMAppService
except Exception:
    SMAppService = None

ACCESSIBILITY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
LOGIN_ITEMS_URL = "x-apple.systempreferences:com.apple.LoginItems-Settings.extension"
ALERT_FIRST_BUTTON = 1000

_delegate = None  # 앱이 켜져 있는 동안 참조를 유지 (사라지면 메뉴가 동작하지 않음)


def _open(target, *args):
    subprocess.Popen(["open", *args, target])


class Delegate(NSObject):
    def initWithController_(self, ctl):
        self = objc.super(Delegate, self).init()
        if self is None:
            return None
        self.ctl = ctl
        self.stopped = False
        return self

    # ---------------------------------------------------------------- 앱 생명주기
    def applicationDidFinishLaunching_(self, note):
        NSApplication.sharedApplication().setMainMenu_(self._main_menu())
        # 메뉴 앱은 대부분 시간을 맥 쪽(C 코드)에서 보내므로, 종료 신호(pkill 등)를
        # 파이썬이 알아챌 수 있게 0.5초마다 잠깐 깨어나게 한다.
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.5, self, "tick:", None, True)

    def tick_(self, timer):
        pass

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, flag):
        self.ctl["open_connect"]()       # Dock 아이콘을 누르면 안내 화면
        return True

    def applicationDockMenu_(self, app):
        return self._menu(for_dock=True)  # 우클릭할 때마다 새로 만들어 최신 상태 표시

    def applicationShouldTerminate_(self, app):
        if not self.stopped:
            self.stopped = True
            try:
                self.ctl["stop"]()           # 눌린 버튼 해제, 포트 반납
            except Exception as e:
                print("종료 정리 중 오류:", e, flush=True)
        return NSTerminateNow

    # ---------------------------------------------------------------- 메뉴
    @objc.python_method
    def _item(self, title, action=None, key=""):
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
        if action and not action.startswith("terminate"):
            item.setTarget_(self)
        return item

    @objc.python_method
    def _menu(self, for_dock):
        m = NSMenu.alloc().init()
        perm = self.ctl["perm"]()
        m.addItem_(self._item(f"접속 코드: {self.ctl['token']()}"))          # 정보(누를 수 없음)
        if perm:
            m.addItem_(self._item("손쉬운 사용 권한: ✅ 켜짐"))
        else:
            m.addItem_(self._item("⚠️ 손쉬운 사용 권한 꺼짐 — 눌러서 설정 열기", "openAccessibility:"))
        m.addItem_(NSMenuItem.separatorItem())
        m.addItem_(self._item("연결 안내 화면 열기", "openConnect:", "" if for_dock else "o"))

        settings = NSMenu.alloc().initWithTitle_("설정")
        login = self._item("로그인할 때 자동으로 켜기", "toggleLogin:")
        state = self._login_status()
        if state is None:
            login.setTitle_("로그인할 때 자동으로 켜기 (설정 열기)")
        else:
            login.setState_(1 if state else 0)
        settings.addItem_(login)
        settings.addItem_(self._item("접속 코드 새로 만들기…", "newCode:"))
        settings.addItem_(NSMenuItem.separatorItem())
        settings.addItem_(self._item("손쉬운 사용 설정 열기", "openAccessibility:"))
        settings.addItem_(self._item("기록(로그) 보기", "showLog:"))
        settings.addItem_(self._item("인증서 폴더 보기", "showCerts:"))
        sitem = self._item("설정")
        sitem.setSubmenu_(settings)
        m.addItem_(sitem)

        if not for_dock:  # Dock 메뉴에는 macOS가 '종료'를 자동으로 붙여 준다
            m.addItem_(NSMenuItem.separatorItem())
            m.addItem_(self._item("PhonePad 끄기", "terminate:", "q"))
        return m

    @objc.python_method
    def _main_menu(self):
        bar = NSMenu.alloc().init()
        top = NSMenuItem.alloc().init()
        bar.addItem_(top)
        top.setSubmenu_(self._menu(for_dock=False))
        return bar

    # ---------------------------------------------------------------- 메뉴 동작
    def openConnect_(self, sender):
        self.ctl["open_connect"]()

    def openAccessibility_(self, sender):
        _open(ACCESSIBILITY_URL)

    def showLog_(self, sender):
        _open(self.ctl["log_path"], "-a", "Console")

    def showCerts_(self, sender):
        _open(self.ctl["cert_dir"])

    def newCode_(self, sender):
        if not self._confirm("접속 코드를 새로 만들까요?",
                             "지금 연결된 아이폰은 끊기고, 아이폰에서 새 코드를 한 번 입력해야 해요."):
            return
        code = self.ctl["new_token"]()
        self._info("새 접속 코드", f"{code}\n\n아이폰에서 PhonePad를 열면 이 코드를 물어봐요.")
        self._refresh_main_menu()

    def toggleLogin_(self, sender):
        state = self._login_status()
        if state is None:
            _open(LOGIN_ITEMS_URL)
            return
        svc = SMAppService.mainAppService()
        try:
            if state:
                svc.unregisterAndReturnError_(None)
            else:
                ok, err = svc.registerAndReturnError_(None)
                if not ok or self._login_status() is not True:
                    # 맥이 사용자 승인을 요구하는 경우: 로그인 항목 설정을 열어 준다
                    SMAppService.openSystemSettingsLoginItems()
        except Exception as e:
            print("로그인 항목 변경 실패:", e, flush=True)
            _open(LOGIN_ITEMS_URL)
        self._refresh_main_menu()

    # ---------------------------------------------------------------- 도우미
    @objc.python_method
    def _login_status(self):
        """True=켜짐, False=꺼짐, None=확인 불가(macOS 12 이하 등)."""
        if SMAppService is None:
            return None
        try:
            return SMAppService.mainAppService().status() == 1   # 1 = enabled
        except Exception:
            return None

    @objc.python_method
    def _refresh_main_menu(self):
        NSApplication.sharedApplication().setMainMenu_(self._main_menu())

    @objc.python_method
    def _confirm(self, title, text):
        a = NSAlert.alloc().init()
        a.setMessageText_(title)
        a.setInformativeText_(text)
        a.addButtonWithTitle_("확인")
        a.addButtonWithTitle_("취소")
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        return a.runModal() == ALERT_FIRST_BUTTON

    @objc.python_method
    def _info(self, title, text):
        a = NSAlert.alloc().init()
        a.setMessageText_(title)
        a.setInformativeText_(text)
        a.addButtonWithTitle_("확인")
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        a.runModal()


def request_quit():
    """다른 스레드(안내 화면의 끄기 버튼, 종료 신호)에서 앱 종료를 요청."""
    AppHelper.callAfter(lambda: NSApplication.sharedApplication().terminate_(None))


def run(ctl):
    """앱 화면을 띄우고 종료될 때까지 실행 (반드시 메인 스레드에서 호출)."""
    global _delegate
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)   # Dock에 아이콘 표시
    _delegate = Delegate.alloc().initWithController_(ctl)
    app.setDelegate_(_delegate)
    AppHelper.runEventLoop(installInterrupt=False)
