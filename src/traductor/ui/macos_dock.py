"""Keeps Python's icon out of the macOS Dock when it is Traductor.app that stands there.

Traductor.app (`installer/make-macos-app.sh`) has the icon in the Dock and starts Traductor, a
Python program. Shown there as well, Python would be a second icon, and the one the Dock keeps
among the recent ones once Traductor is closed.
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager

_FRAMEWORKS = "/System/Library/Frameworks"
_UTF8 = 0x08000100
_NO_ICON_IN_THE_DOCK = 1  # NSApplicationActivationPolicyAccessory: windows, and no icon


def opened_by_the_app() -> bool:
    return sys.platform == "darwin" and os.environ.get("TRADUCTOR_APP") == "1"


@contextmanager
def leave_the_dock_to_the_app() -> Iterator[None]:
    """Around the making of the QApplication: that is when a program gets its icon in the Dock."""
    if not opened_by_the_app():
        yield
        return
    _say_it_has_no_icon()
    yield
    _take_its_icon_away()


def _say_it_has_no_icon() -> None:
    # What an app says in its Info.plist, said by this program of itself: the Mac and Qt read it from
    # memory. Python's own Info.plist, where it has one, asks for an icon.
    core = ctypes.CDLL(f"{_FRAMEWORKS}/CoreFoundation.framework/CoreFoundation")
    core.CFBundleGetMainBundle.restype = ctypes.c_void_p
    core.CFBundleGetInfoDictionary.restype = ctypes.c_void_p
    core.CFBundleGetInfoDictionary.argtypes = [ctypes.c_void_p]
    core.CFStringCreateWithCString.restype = ctypes.c_void_p
    core.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    core.CFDictionarySetValue.restype = None
    core.CFDictionarySetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    said = core.CFBundleGetInfoDictionary(core.CFBundleGetMainBundle())
    if said:
        key = core.CFStringCreateWithCString(None, b"LSUIElement", _UTF8)
        core.CFDictionarySetValue(said, key, core.CFStringCreateWithCString(None, b"1", _UTF8))


def _take_its_icon_away() -> None:
    ctypes.CDLL(f"{_FRAMEWORKS}/AppKit.framework/AppKit")
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    send = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
    get = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(send)
    set_policy = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long)(send)
    application = get(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
    set_policy(application, objc.sel_registerName(b"setActivationPolicy:"), _NO_ICON_IN_THE_DOCK)
