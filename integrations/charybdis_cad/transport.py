"""Non-blocking reader for the dedicated Charybdis CAD USB serial port."""

import ctypes
import fcntl
import glob
import os
import sys
import termios
import time

BEACON = b"CNAV1"
KEEPALIVE = b"NAV1\n"
KEEPALIVE_SECONDS = 0.10
PROBE_SECONDS = 0.70
MODES = (b"O", b"P", b"Z", b"R")


def frontmost_check():
    """Return a callable that checks whether this macOS process is active."""
    if sys.platform != "darwin":
        raise RuntimeError("Charybdis CAD navigation currently targets macOS.")

    ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    send = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    send_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    application = send(
        objc.objc_getClass(b"NSRunningApplication"),
        objc.sel_registerName(b"currentApplication"),
    )
    active_selector = objc.sel_registerName(b"isActive")
    return lambda: bool(application and send_bool(application, active_selector))


def parse_sample(line):
    fields = line.split()
    if len(fields) != 3 or fields[0] not in MODES:
        return None
    try:
        x, y = int(fields[1]), int(fields[2])
    except ValueError:
        return None
    if -32768 <= x <= 32767 and -32768 <= y <= 32767:
        return fields[0].decode("ascii"), x, y
    return None


class NavigationPort:
    def __init__(self):
        self.path = None
        self.fd = None
        self.ready = False
        self.partial = b""
        self.probe_deadline = 0.0
        self.next_send = 0.0
        self.next_search = 0.0
        self.skipped = set()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
        self.path = None
        self.fd = None
        self.ready = False
        self.partial = b""
        self.next_send = 0.0

    def _search(self, now):
        if now < self.next_search:
            return

        override = os.environ.get("CHARYBDIS_CAD_PORT")
        paths = [override] if override else sorted(glob.glob("/dev/cu.usbmodem*"))
        for path in paths:
            if path in self.skipped:
                continue
            try:
                fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                fcntl.ioctl(fd, termios.TIOCEXCL)
                attrs = termios.tcgetattr(fd)
                attrs[0] = attrs[1] = attrs[3] = 0
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL | termios.HUPCL
                attrs[4] = attrs[5] = termios.B115200
                attrs[6][termios.VMIN] = 1
                attrs[6][termios.VTIME] = 0
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
            except (OSError, termios.error):
                os.close(fd)
                self.skipped.add(path)
                continue
            self.fd, self.path = fd, path
            self.probe_deadline = now + PROBE_SECONDS
            return

        self.skipped.clear()
        self.next_search = now + 0.5

    def poll(self):
        now = time.monotonic()
        if self.fd is None:
            self._search(now)
        if self.fd is None:
            return []

        try:
            return self._poll_open(now)
        except (OSError, termios.error):
            self.close()
            self.next_search = now + 0.25
            return []

    def _poll_open(self, now):
        samples = []
        for _ in range(4):
            try:
                data = os.read(self.fd, 2048)
            except BlockingIOError:
                break
            if not data:
                self.close()
                return []
            lines = (self.partial + data).split(b"\n")
            self.partial = lines.pop()[-64:]
            for line in lines:
                if line == BEACON:
                    self.ready = True
                    self.skipped.clear()
                elif self.ready and (sample := parse_sample(line)):
                    samples.append(sample)

        if not self.ready:
            if now >= self.probe_deadline:
                self.skipped.add(self.path)
                self.close()
            return []

        if now >= self.next_send:
            try:
                self.next_send = now + KEEPALIVE_SECONDS
                if os.write(self.fd, KEEPALIVE) != len(KEEPALIVE):
                    self.next_send = now
            except BlockingIOError:
                self.next_send = now
        return samples


class Gesture:
    """Keep the pivot fixed during one motion, even if the other ball moves the cursor."""

    def __init__(self):
        self.key = None
        self.last_motion = 0.0

    def update(self, key):
        now = time.monotonic()
        fresh = key != self.key or now - self.last_motion > 0.20
        self.key, self.last_motion = key, now
        return fresh


def motion_groups(samples):
    """Combine adjacent samples in the same mode for one application redraw."""
    if not samples:
        return
    mode, x, y = samples[0]
    for next_mode, dx, dy in samples[1:]:
        if next_mode != mode:
            yield mode, x, y
            mode, x, y = next_mode, 0, 0
        x, y = x + dx, y + dy
    yield mode, x, y
