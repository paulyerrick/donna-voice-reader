"""macOS shell for Donna: window buttons, menu-bar icon, quick-read panel, and
Open at Login.

Donna behaves like a menu-bar app:
  * Click the menu-bar icon for a small quick-read panel: paste text and it
    starts reading right away. Right-click the icon for the menu.
  * The main window does all the playback; the panel is a remote for it, so
    reading carries on after the panel closes.
  * The window shows the standard close / minimize / zoom buttons.
  * Closing the window (red button or Cmd+W) hides it; Donna keeps running in
    the menu bar and its Dock icon goes away until the window is reopened.
  * Quit from the menu-bar icon or with Cmd+Q.
  * "Open at Login" starts Donna in the background (menu-bar icon only) when
    you log in. It is on by default in the built Donna.app.
"""

import json
import os
import plistlib
import queue
import sys
import threading
import time

import AppKit
import Foundation
import objc
from PyObjCTools import AppHelper
from webview.platforms.cocoa import BrowserView

BACKGROUND_FLAG = '--background'
LAUNCH_AGENT_LABEL = 'com.donna.voicereader.login'
LAUNCH_AGENT_PATH = os.path.join(
    os.path.expanduser('~'), 'Library', 'LaunchAgents', f'{LAUNCH_AGENT_LABEL}.plist'
)

_REGULAR = AppKit.NSApplicationActivationPolicyRegular
_ACCESSORY = AppKit.NSApplicationActivationPolicyAccessory
_FULLSCREEN_MASK = AppKit.NSWindowStyleMaskFullScreen

_quitting = False
_shell = None
_main_window = None   # pywebview Window: the full app (owns playback)
_mini_window = None   # pywebview Window: the quick-read panel
_last_state = {}      # latest playback state reported by the main window
_mini_hidden_at = 0.0


def started_in_background():
    return BACKGROUND_FLAG in sys.argv


# ─── Open at Login (per-user LaunchAgent) ─────────────────────────────────────
def app_bundle_path():
    """Path to the running Donna.app, or None when running from source."""
    if not getattr(sys, 'frozen', False):
        return None
    path = os.path.realpath(sys.executable)
    while path and path != os.path.dirname(path):
        if path.endswith('.app'):
            return path
        path = os.path.dirname(path)
    return None


def login_item_supported():
    path = app_bundle_path()
    # A copy running from a disk image or a quarantined download gets a
    # temporary path, so a login item pointing at it would break later.
    return bool(path) and 'AppTranslocation' not in path and not path.startswith('/Volumes/')


def set_launch_at_login(enabled):
    """Write or remove the LaunchAgent. Returns True on success."""
    try:
        if not enabled:
            if os.path.exists(LAUNCH_AGENT_PATH):
                os.remove(LAUNCH_AGENT_PATH)
            return True
        if not login_item_supported():
            return False
        plist = {
            'Label': LAUNCH_AGENT_LABEL,
            'ProgramArguments': [
                '/usr/bin/open', '-a', app_bundle_path(), '--args', BACKGROUND_FLAG,
            ],
            'RunAtLoad': True,
            'LimitLoadToSessionType': 'Aqua',
            'ProcessType': 'Interactive',
        }
        os.makedirs(os.path.dirname(LAUNCH_AGENT_PATH), exist_ok=True)
        new_bytes = plistlib.dumps(plist)
        try:
            with open(LAUNCH_AGENT_PATH, 'rb') as f:
                if f.read() == new_bytes:
                    return True
        except OSError:
            pass
        with open(LAUNCH_AGENT_PATH, 'wb') as f:
            f.write(new_bytes)
        return True
    except OSError as e:
        print(f"Could not update login item: {e}", file=sys.stderr)
        return False


# ─── Window show / hide ───────────────────────────────────────────────────────
def _ns_window():
    return _main_window.native if _main_window else None


def _main_visible():
    ns_window = _ns_window()
    return bool(ns_window is not None and ns_window.isVisible())


def show_window():
    ns_window = _ns_window()
    if ns_window is None:
        return
    app = AppKit.NSApp()
    app.setActivationPolicy_(_REGULAR)
    if ns_window.isMiniaturized():
        ns_window.deminiaturize_(None)
    ns_window.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)


def hide_window():
    ns_window = _ns_window()
    if ns_window is None:
        return
    if ns_window.styleMask() & _FULLSCREEN_MASK:
        # Hiding a full-screen window leaves an empty Space behind, so leave
        # full screen first, then hide once the animation is done.
        ns_window.toggleFullScreen_(None)
        AppHelper.callLater(0.8, hide_window)
        return
    ns_window.orderOut_(None)
    AppKit.NSApp().setActivationPolicy_(_ACCESSORY)


def quit_app():
    AppKit.NSApp().terminate_(None)


# ─── Quick-read panel ─────────────────────────────────────────────────────────
def _mini_ns():
    return _mini_window.native if _mini_window else None


def _position_mini(ns_mini):
    item = _shell._status_item if _shell else None
    button = item.button() if item else None
    bar_window = button.window() if button is not None else None
    if bar_window is None:
        ns_mini.center()
        return
    anchor = bar_window.convertRectToScreen_(button.convertRect_toView_(button.bounds(), None))
    screen = bar_window.screen() or AppKit.NSScreen.mainScreen()
    visible = screen.visibleFrame()
    size = ns_mini.frame().size
    x = anchor.origin.x + anchor.size.width / 2 - size.width / 2
    x = max(visible.origin.x + 8, min(x, visible.origin.x + visible.size.width - size.width - 8))
    y = anchor.origin.y - size.height - 6
    ns_mini.setFrameOrigin_((x, y))


def show_mini():
    ns_mini = _mini_ns()
    if ns_mini is None:
        return
    _position_mini(ns_mini)
    ns_mini.makeKeyAndOrderFront_(None)
    AppKit.NSApp().activateIgnoringOtherApps_(True)
    _eval_async(_mini_window, 'window.donnaMini && window.donnaMini.onShow()')


def hide_mini(return_focus=True):
    global _mini_hidden_at
    ns_mini = _mini_ns()
    if ns_mini is None or not ns_mini.isVisible():
        return
    _mini_hidden_at = time.monotonic()
    ns_mini.orderOut_(None)
    # Hand focus back to the app you were in, unless Donna's window is open.
    if return_focus and not _main_visible():
        AppKit.NSApp().hide_(None)


def toggle_mini():
    ns_mini = _mini_ns()
    if ns_mini is None:
        return
    if ns_mini.isVisible():
        hide_mini()
    elif time.monotonic() - _mini_hidden_at > 0.3:
        # (Clicking the icon while the panel is open first dismisses it by
        # taking focus; don't immediately reopen it.)
        show_mini()


# ─── Bridge: panel <-> main window ────────────────────────────────────────────
_eval_queues = {}
_eval_queues_lock = threading.Lock()


def _eval_async(window, script):
    """Run JS in a window without blocking the caller (or the main thread).

    Each window gets one worker thread, so scripts run in the order they were
    sent (a burst of speed clicks lands on the last one, not a random one).
    """
    if window is None:
        return
    with _eval_queues_lock:
        q = _eval_queues.get(id(window))
        if q is None:
            q = queue.Queue()
            _eval_queues[id(window)] = q

            def worker():
                while True:
                    js = q.get()
                    try:
                        window.evaluate_js(js)
                    except Exception as e:
                        print(f"evaluate_js failed: {e}", file=sys.stderr)

            threading.Thread(target=worker, daemon=True).start()
    q.put(script)


def remote(action, value=None):
    """Forward a panel action to the main window's player."""
    calls = {
        'speak': lambda: f'window.donnaRemote.speak({json.dumps(str(value or ""))})',
        'toggle': lambda: 'window.donnaRemote.toggle()',
        'speed': lambda: f'window.donnaRemote.setSpeed({float(value)})',
        'skip': lambda: f'window.donnaRemote.skip({float(value)})',
        'publish': lambda: 'window.donnaRemote.publish()',
    }
    if action in calls:
        _eval_async(_main_window, f'window.donnaRemote && {calls[action]()}')


def relay_state(state):
    """Main window reports playback state; pass it on to the panel."""
    global _last_state
    if isinstance(state, dict):
        _last_state = state
        _eval_async(_mini_window, f'window.donnaMini && window.donnaMini.update({json.dumps(state)})')


def last_state():
    return _last_state


# ─── Cocoa classes ────────────────────────────────────────────────────────────
class DonnaAppDelegate(BrowserView.AppDelegate):
    """pywebview's app delegate, plus quit tracking and Dock/Finder reopen."""

    def applicationShouldTerminate_(self, app):
        global _quitting
        _quitting = True
        reply = objc.super(DonnaAppDelegate, self).applicationShouldTerminate_(app)
        if not reply:
            _quitting = False
        return reply

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, has_visible):
        show_window()
        return False


class DonnaStatusMenuTarget(Foundation.NSObject):
    def statusClicked_(self, sender):
        event = AppKit.NSApp().currentEvent()
        right_click = event is not None and (
            event.type() == AppKit.NSEventTypeRightMouseUp
            or event.modifierFlags() & AppKit.NSEventModifierFlagControl
        )
        if right_click and _shell:
            hide_mini(return_focus=False)
            _shell.show_menu()
        else:
            toggle_mini()

    def miniResignedKey_(self, notification):
        hide_mini(return_focus=False)

    def openDonna_(self, sender):
        show_window()

    def toggleLogin_(self, sender):
        if _shell:
            _shell.toggle_launch_at_login()

    def quitDonna_(self, sender):
        quit_app()

    def menuNeedsUpdate_(self, menu):
        if _shell:
            _shell.refresh_menu()


class MacShell:
    def __init__(self, get_launch_at_login, save_launch_at_login):
        self._get_launch_at_login = get_launch_at_login
        self._save_launch_at_login = save_launch_at_login
        self._status_item = None
        self._target = DonnaStatusMenuTarget.alloc().init()
        self._login_item = None
        self._menu = None

    def toggle_launch_at_login(self):
        enabled = not self._get_launch_at_login()
        if set_launch_at_login(enabled):
            self._save_launch_at_login(enabled)
        self.refresh_menu()

    def refresh_menu(self):
        if self._login_item is not None:
            on = self._get_launch_at_login() and os.path.exists(LAUNCH_AGENT_PATH)
            self._login_item.setState_(AppKit.NSControlStateValueOn if on else AppKit.NSControlStateValueOff)

    def install_status_item(self):
        item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(
            AppKit.NSVariableStatusItemLength
        )
        button = item.button()
        image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            'waveform', 'Donna'
        )
        if image is not None:
            image.setTemplate_(True)
            button.setImage_(image)
        else:
            button.setTitle_('Donna')
        button.setToolTip_('Donna: click to read, right-click for menu')
        button.setTarget_(self._target)
        button.setAction_('statusClicked:')
        button.sendActionOn_(AppKit.NSEventMaskLeftMouseUp | AppKit.NSEventMaskRightMouseUp)

        menu = AppKit.NSMenu.alloc().init()
        menu.setDelegate_(self._target)

        def add(title, action, key=''):
            menu_item = menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
            menu_item.setTarget_(self._target)
            return menu_item

        add('Open Donna', 'openDonna:')
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        if login_item_supported():
            self._login_item = add('Open at Login', 'toggleLogin:')
            menu.addItem_(AppKit.NSMenuItem.separatorItem())
        add('Quit Donna', 'quitDonna:', 'q')

        self._menu = menu
        self._status_item = item
        self.refresh_menu()

    def show_menu(self):
        # Attach the menu only for this click so a left click opens the panel.
        self.refresh_menu()
        self._status_item.setMenu_(self._menu)
        self._status_item.button().performClick_(None)
        self._status_item.setMenu_(None)


# ─── Wiring ───────────────────────────────────────────────────────────────────
def _on_before_show(window):
    """Runs on the main thread once the NSWindow exists."""
    ns_window = window.native
    for kind in (
        AppKit.NSWindowCloseButton,
        AppKit.NSWindowMiniaturizeButton,
        AppKit.NSWindowZoomButton,
    ):
        button = ns_window.standardWindowButton_(kind)
        if button is not None:
            button.setHidden_(False)


def _on_closing():
    """Closing the window hides it; only a real quit lets it close."""
    if _quitting:
        return True
    hide_window()
    return False


def _on_mini_before_show(window):
    ns_mini = window.native
    ns_mini.setCollectionBehavior_(
        AppKit.NSWindowCollectionBehaviorMoveToActiveSpace
        | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
        | AppKit.NSWindowCollectionBehaviorIgnoresCycle
    )
    ns_mini.setLevel_(AppKit.NSPopUpMenuWindowLevel)
    ns_mini.setExcludedFromWindowsMenu_(True)
    # Clicking anywhere else dismisses the panel. (Registered here because the
    # panel's NSWindow only exists once pywebview has created it.)
    Foundation.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
        _shell._target, 'miniResignedKey:', AppKit.NSWindowDidResignKeyNotification, ns_mini
    )


def _on_mini_closing():
    if _quitting:
        return True
    hide_mini()
    return False


def install(window, mini_window, get_launch_at_login, save_launch_at_login):
    """Call after webview.create_window() and before webview.start()."""
    global _shell, _main_window, _mini_window
    _shell = MacShell(get_launch_at_login, save_launch_at_login)
    _main_window = window
    _mini_window = mini_window

    BrowserView.AppDelegate = DonnaAppDelegate
    if started_in_background():
        AppKit.NSApp().setActivationPolicy_(_ACCESSORY)

    # Keep the login item pointed at wherever Donna.app lives now.
    if login_item_supported():
        set_launch_at_login(get_launch_at_login())

    window.events.before_show += _on_before_show
    window.events.closing += _on_closing
    if mini_window is not None:
        mini_window.events.before_show += _on_mini_before_show
        mini_window.events.closing += _on_mini_closing
    AppHelper.callAfter(_shell.install_status_item)
