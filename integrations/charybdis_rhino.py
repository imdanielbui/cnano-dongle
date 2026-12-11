#! python3
"""Run from Rhino 8's Script Editor to toggle Charybdis CAD navigation."""

import math
import os
import sys

import Eto.Forms
import Rhino
import scriptcontext
from System.Drawing import Point

script_directory = os.path.dirname(os.path.abspath(__file__))
if script_directory not in sys.path:
    sys.path.insert(0, script_directory)

from charybdis_cad.transport import Gesture, NavigationPort, frontmost_check, motion_groups

SESSION_KEY = "charybdis_cad_navigation"
ROTATION = 0.003
ZOOM = 0.003
PAN_PIXELS = 0.5


def view_at_cursor(doc):
    mouse = Rhino.UI.MouseCursor.Location
    for view in doc.Views.GetViewList(True, False):
        screen = Point(int(mouse.X), int(mouse.Y))
        if view.ScreenRectangle.Contains(screen):
            return view, view.ScreenToClient(screen)
    return None, None


def pivot_at(viewport, point):
    try:
        capture = Rhino.Display.ZBufferCapture(viewport)
        try:
            depth = capture.ZValueAt(point.X, point.Y)
            if 0 <= depth < 1:
                pivot = capture.WorldPointAt(point.X, point.Y)
                if pivot.IsValid:
                    return pivot
        finally:
            capture.Dispose()
    except Exception:
        # A display mode may not provide a readable depth buffer.
        pass
    return viewport.CameraTarget


class NavigationSession:
    def __init__(self):
        self.frontmost = frontmost_check()
        self.port = NavigationPort()
        self.gesture = Gesture()
        self.timer = Eto.Forms.UITimer()
        self.timer.Interval = 1 / 60
        self.timer.Elapsed += self.on_tick
        self.view = None
        self.point = None
        self.pivot = None
        self.pan_remainder = (0.0, 0.0)
        self.timer.Start()

    def close(self):
        self.timer.Stop()
        self.timer.Elapsed -= self.on_tick
        self.port.close()

    def on_tick(self, sender, event):
        try:
            self.tick()
        except Exception as error:
            stop()
            Rhino.RhinoApp.WriteLine(f"Charybdis CAD navigation stopped: {error}")

    def tick(self):
        doc = Rhino.RhinoDoc.ActiveDoc
        if doc is None or not self.frontmost():
            self.port.close()
            self.gesture.key = None
            self.view = None
            return
        views_to_redraw = {}
        for mode, x, y in motion_groups(self.port.poll()):
            if self.gesture.update((doc.RuntimeSerialNumber, mode)):
                self.view, self.point = view_at_cursor(doc)
                self.pan_remainder = (0.0, 0.0)
                if self.view is not None:
                    self.pivot = pivot_at(self.view.ActiveViewport, self.point)
            if self.view is None:
                continue
            self.apply(mode, x, y)
            views_to_redraw[self.view.RuntimeSerialNumber] = self.view
        for view in views_to_redraw.values():
            view.Redraw()

    def apply(self, mode, x, y):
        viewport = self.view.ActiveViewport
        if mode == "P":
            dx = x * PAN_PIXELS + self.pan_remainder[0]
            dy = y * PAN_PIXELS + self.pan_remainder[1]
            ix, iy = round(dx), round(dy)
            self.pan_remainder = (dx - ix, dy - iy)
            if ix or iy:
                end = Point(self.point.X + ix, self.point.Y + iy)
                viewport.MouseLateralDolly(self.point, end)
        elif mode == "Z":
            factor = math.exp(max(-0.5, min(0.5, -y * ZOOM)))
            viewport.Magnify(factor, viewport.IsParallelProjection, self.point)
        elif mode == "R":
            viewport.Rotate(-x * ROTATION, -viewport.CameraDirection, self.pivot)
        else:
            viewport.Rotate(-x * ROTATION, viewport.CameraY, self.pivot)
            viewport.Rotate(-y * ROTATION, viewport.CameraX, self.pivot)


def stop():
    session = scriptcontext.sticky.pop(SESSION_KEY, None)
    if session:
        session.close()


def toggle():
    if SESSION_KEY in scriptcontext.sticky:
        stop()
        Rhino.RhinoApp.WriteLine("Charybdis CAD navigation stopped.")
    else:
        scriptcontext.sticky[SESSION_KEY] = NavigationSession()
        Rhino.RhinoApp.WriteLine("Charybdis CAD navigation started. Move over a modeling viewport.")


if __name__ == "__main__":
    toggle()
