bl_info = {
    "name": "Charybdis CAD Navigation",
    "author": "Charybdis",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "location": "F3 > Charybdis: Start CAD Navigation",
    "description": "Use the left Charybdis trackball to navigate the 3D viewport",
    "category": "3D View",
}


def register():
    from . import blender
    blender.register()


def unregister():
    from . import blender
    blender.unregister()
