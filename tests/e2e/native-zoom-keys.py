"""Send real browser accelerators to the focused window on an isolated Xvfb."""
import ctypes as c
import time

x = c.CDLL("libX11.so.6")
t = c.CDLL("libXtst.so.6")
x.XOpenDisplay.argtypes = [c.c_char_p]
x.XOpenDisplay.restype = c.c_void_p
x.XKeysymToKeycode.argtypes = [c.c_void_p, c.c_ulong]
x.XKeysymToKeycode.restype = c.c_uint
x.XFlush.argtypes = [c.c_void_p]
x.XCloseDisplay.argtypes = [c.c_void_p]
t.XTestFakeKeyEvent.argtypes = [c.c_void_p, c.c_uint, c.c_int, c.c_ulong]
display = x.XOpenDisplay(None)
if not display:
    raise RuntimeError("Run under isolated xvfb-run")
try:
    ctrl = x.XKeysymToKeycode(display, 0xffe3)
    plus = x.XKeysymToKeycode(display, ord('='))
    zero = x.XKeysymToKeycode(display, ord('0'))
    for key in [zero] + [plus] * 5:
        for code, down in [(ctrl, 1), (key, 1), (key, 0), (ctrl, 0)]:
            if not t.XTestFakeKeyEvent(display, code, down, 0):
                raise RuntimeError("XTest failed")
        x.XFlush(display)
        time.sleep(.25)
finally:
    x.XCloseDisplay(display)
