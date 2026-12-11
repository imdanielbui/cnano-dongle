"""Apply left-trackball motion directly to a Blender viewport."""

import math

import bpy
from bpy_extras import view3d_utils
from mathutils import Quaternion, Vector

from .transport import Gesture, NavigationPort, frontmost_check, motion_groups

ROTATION = 0.003
ZOOM = 0.003
PAN_PIXELS = 0.5
_sessions = {}


def viewport_at(window, cursor):
    x, y = cursor
    for area in window.screen.areas:
        if area.type != "VIEW_3D":
            continue
        for region in area.regions:
            if region.type != "WINDOW":
                continue
            if region.x <= x < region.x + region.width and region.y <= y < region.y + region.height:
                space = area.spaces.active
                if space.region_quadviews:
                    # Quad view uses multiple independent RegionView3D objects.
                    continue
                if space.region_3d.view_perspective != "CAMERA":
                    return area, region, space.region_3d, (x - region.x, y - region.y)
    return None


def pivot_at(window, region, rv3d, position):
    origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, position)
    direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, position)
    with bpy.context.temp_override(window=window):
        hit, point, *_ = window.scene.ray_cast(
            bpy.context.evaluated_depsgraph_get(), origin, direction
        )
    return point if hit else rv3d.view_location.copy()


def apply_motion(region, rv3d, pivot, mode, x, y):
    orientation = rv3d.view_rotation.copy()
    if mode == "P":
        center = (region.width * 0.5, region.height * 0.5)
        start = view3d_utils.region_2d_to_location_3d(region, rv3d, center, pivot)
        end = view3d_utils.region_2d_to_location_3d(
            region, rv3d, (center[0] + x * PAN_PIXELS, center[1] - y * PAN_PIXELS), pivot
        )
        rv3d.view_location += start - end
        return
    if mode == "Z":
        distance = rv3d.view_distance
        if distance > 0.0:
            amount = math.exp(max(-0.5, min(0.5, y * ZOOM)))
            updated = max(1e-5, min(1e8, distance * amount))
            rv3d.view_location = pivot + (rv3d.view_location - pivot) * (updated / distance)
            rv3d.view_distance = updated
        return

    if mode == "R":
        rotation = Quaternion(orientation @ Vector((0, 0, 1)), -x * ROTATION)
    else:
        pitch = Quaternion(orientation @ Vector((1, 0, 0)), -y * ROTATION)
        yaw = Quaternion(orientation @ Vector((0, 1, 0)), -x * ROTATION)
        rotation = yaw @ pitch
        if rv3d.view_perspective == "ORTHO":
            rv3d.view_perspective = "PERSP"
    rv3d.view_location = pivot + rotation @ (rv3d.view_location - pivot)
    rv3d.view_rotation = (rotation @ orientation).normalized()


class CHARYBDIS_OT_start(bpy.types.Operator):
    bl_idname = "view3d.charybdis_cad_start"
    bl_label = "Charybdis: Start CAD Navigation"

    def invoke(self, context, event):
        self.window = context.window
        self.window_id = self.window.as_pointer()
        if self.window_id in _sessions:
            self.report({"INFO"}, "Charybdis CAD navigation is already running.")
            return {"CANCELLED"}
        try:
            self.frontmost = frontmost_check()
        except (RuntimeError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.port = NavigationPort()
        self.gesture = Gesture()
        self.cursor = (event.mouse_x, event.mouse_y)
        self.target = None
        self.pivot = None
        self.stopped = False
        self.timer = context.window_manager.event_timer_add(1 / 60, window=self.window)
        context.window_manager.modal_handler_add(self)
        _sessions[self.window_id] = self
        self.report({"INFO"}, "Charybdis CAD navigation started. Move over a 3D viewport.")
        return {"RUNNING_MODAL"}

    def close(self, window_manager):
        self.stopped = True
        self.port.close()
        if self.timer is not None:
            window_manager.event_timer_remove(self.timer)
            self.timer = None
        if _sessions.get(self.window_id) is self:
            del _sessions[self.window_id]

    def cancel(self, context):
        self.close(context.window_manager)

    def modal(self, context, event):
        if self.stopped:
            return {"CANCELLED"}
        if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
            self.cursor = (event.mouse_x, event.mouse_y)
        if event.type == "TIMER":
            try:
                self.tick()
            except Exception as error:
                self.close(context.window_manager)
                self.report({"ERROR"}, f"Charybdis CAD navigation stopped: {error}")
                return {"CANCELLED"}
        return {"PASS_THROUGH"}

    def tick(self):
        if not self.frontmost():
            self.port.close()
            self.gesture.key = None
            return
        for mode, x, y in motion_groups(self.port.poll()):
            if self.gesture.update((self.window.screen.as_pointer(), mode)):
                self.target = viewport_at(self.window, self.cursor)
                if self.target:
                    _, region, rv3d, point = self.target
                    self.pivot = pivot_at(self.window, region, rv3d, point)
            if self.target:
                area, region, rv3d, _ = self.target
                apply_motion(region, rv3d, self.pivot, mode, x, y)
                area.tag_redraw()


class CHARYBDIS_OT_stop(bpy.types.Operator):
    bl_idname = "view3d.charybdis_cad_stop"
    bl_label = "Charybdis: Stop CAD Navigation"

    def execute(self, context):
        session = _sessions.get(context.window.as_pointer())
        if session:
            session.close(context.window_manager)
        return {"FINISHED"}


def register():
    bpy.utils.register_class(CHARYBDIS_OT_start)
    bpy.utils.register_class(CHARYBDIS_OT_stop)


def unregister():
    for session in list(_sessions.values()):
        session.close(bpy.context.window_manager)
    bpy.utils.unregister_class(CHARYBDIS_OT_stop)
    bpy.utils.unregister_class(CHARYBDIS_OT_start)
