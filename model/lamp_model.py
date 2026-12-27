"""Builds the Mi LED Desk Lamp 1S in Blender and renders the light passes the app mixes.

  blender -b -P lamp_model.py -- OUT_DIR [draft|final|look]

Sizes in millimetres: 445 x 445 with a 150 base from Xiaomi's drawing, the rest measured from their product photos.
"""
import math
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

OUT = Path(sys.argv[sys.argv.index("--") + 1])
QUALITY = sys.argv[sys.argv.index("--") + 2]
MM = .001
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
root = bpy.data.objects.new("Mi LED Desk Lamp 1S", None)
scene.collection.objects.link(root)


# ---------- materials ----------
def material(name, color, rough, metal=0., coat=0., bump=0.):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    n, b = m.node_tree.nodes, m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    b.inputs["Coat Weight"].default_value = coat
    if bump:                                     # the fine grain of powder paint
        t, k = n.new("ShaderNodeTexNoise"), n.new("ShaderNodeBump")
        t.inputs["Scale"].default_value, t.inputs["Detail"].default_value = 2600, 2
        k.inputs["Strength"].default_value, k.inputs["Distance"].default_value = bump, .00005
        o = n.new("ShaderNodeTexCoord")
        m.node_tree.links.new(o.outputs["Object"], t.inputs["Vector"])
        m.node_tree.links.new(t.outputs[0], k.inputs["Height"])
        m.node_tree.links.new(k.outputs["Normal"], b.inputs["Normal"])
    return m


PAINT = material("White painted aluminium", (.80, .80, .80), .42, bump=.25)
PLASTIC = material("White plastic", (.82, .82, .81), .38, bump=.1)
GLOSS = material("Glossy insert", (.76, .75, .75), .14, coat=.4)
KNOB = material("Knob", (.84, .84, .84), .32)
STEEL = material("Hinge steel", (.42, .42, .43), .3, 1.)
RUBBER = material("Rubber foot", (.03, .03, .03), .8)
PRINT = material("Printed marks", (.33, .33, .34), .6)
CABLE = material("Orange-red cable", (.74, .115, .018), .5)
CORD = material("Power cord", (.72, .72, .72), .45)
RECESS = material("Reflector", (.70, .70, .71), .3)
LENS = material("Fresnel lens", (.74, .75, .76), .12, coat=.5)
WALL = material("Wall", (.42, .39, .39), .9)
DESK = material("Desk", (.62, .56, .54), .5)
DESK.node_tree.nodes["Principled BSDF"].inputs["Specular IOR Level"].default_value = .3


# ---------- geometry helpers ----------
def add(name, bm, mat, smooth=35, parent=root):
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = bpy.data.objects.new(name, me)
    scene.collection.objects.link(o)
    o.parent = parent
    me.materials.append(mat)
    me.shade_smooth()
    me.set_sharp_from_angle(angle=math.radians(smooth))
    return o


def loft(rings, cap=True, closed=False):
    bm = bmesh.new()
    vs = [[bm.verts.new(Vector(p) * MM) for p in r] for r in rings]
    n = len(vs[0])
    pairs = list(zip(vs, vs[1:])) + ([(vs[-1], vs[0])] if closed else [])
    for a, b in pairs:
        for i in range(n):
            bm.faces.new((a[i], a[(i + 1) % n], b[(i + 1) % n], b[i]))
    if cap:
        bm.faces.new(vs[0][::-1])
        bm.faces.new(vs[-1])
    return bm


def lathe(points, x=0, n=192):
    """points: (radius, z) from the bottom to the top."""
    return loft([[(x + r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), z) for i in range(n)] for r, z in points])


def fillet(cx, cz, r, a0, a1, k=8):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / k)), cz + r * math.sin(math.radians(a0 + (a1 - a0) * i / k))) for i in range(k + 1)]


def stadium(x0, x1, r, z, n=48):
    """A slot shape lying flat, from centre x0 to centre x1."""
    a = [math.pi / 2 + math.pi * i / n for i in range(n + 1)]
    return [(x0 + r * math.cos(t), r * math.sin(t), z) for t in a] + [(x1 - r * math.cos(t), -r * math.sin(t), z) for t in a]


def section(x, w, t, r, z, n=14):
    """The arm's flattened oval, standing across x."""
    pts = []
    for sy, sz, a0 in ((1, 1, 0), (-1, 1, 90), (-1, -1, 180), (1, -1, 270)):
        for i in range(n + 1):
            a = math.radians(a0 + 90 * i / n)
            pts.append((x, sy * (w / 2 - r) + r * math.cos(a), z + sz * (t / 2 - r) + r * math.sin(a)))
    return pts


def box(name, lo, hi, mat, bevel=0.):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1)
    for v in bm.verts:
        v.co = Vector([(lo[i] + (hi[i] - lo[i]) * (v.co[i] + .5)) * MM for i in range(3)])
    if bevel:
        bmesh.ops.bevel(bm, geom=bm.edges[:], offset=bevel * MM, segments=5, profile=.5, affect="EDGES")
    return add(name, bm, mat)


def cut(target, tool):
    m = target.modifiers.new("Cut", "BOOLEAN")
    m.object, m.operation, m.solver = tool, "DIFFERENCE", "EXACT"
    bpy.context.view_layer.objects.active = target
    bpy.ops.object.modifier_apply(modifier=m.name)
    target.data.set_sharp_from_angle(angle=math.radians(35))
    bpy.data.objects.remove(tool, do_unlink=True)


def smooth_path(points, k=14):
    p = [Vector(q) for q in points]
    p = [2 * p[0] - p[1], *p, 2 * p[-1] - p[-2]]
    out = []
    for a, b, c, d in zip(p, p[1:], p[2:], p[3:]):
        for i in range(k):
            t = i / k
            out.append(.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t ** 3))
    return out + [p[-2]]


def tube(name, points, r, mat, flat=None):
    """Sweep a round cord, or a flat ribbon (width across y, thickness) along a path."""
    path, rings = smooth_path(points), []
    for i, p in enumerate(path):
        t = (path[min(i + 1, len(path) - 1)] - path[max(i - 1, 0)]).normalized()
        side = Vector((0, 1, 0)) if flat else t.cross(Vector((0, 0, 1))).normalized()
        up = side.cross(t).normalized()
        if flat:
            w, h = flat[0] / 2, flat[1] / 2
            c = [(s * (w - h) + h * math.cos(a), h * math.sin(a)) for s, a0 in ((1, -90), (-1, 90)) for a in [math.radians(a0 + 180 * j / 10) for j in range(11)]]
        else:
            c = [(r * math.cos(2 * math.pi * j / 20), r * math.sin(2 * math.pi * j / 20)) for j in range(20)]
        rings.append([p + side * u + up * v for u, v in c])
    return add(name, loft(rings), mat, 60)


# ---------- base: 150 across, 15 high; pole at x = 0, knob 63 in front of it ----------
BX, R, TOP = 31.5, 75, 16.
base = add("Base", lathe([(R - 3, 1.4), *fillet(R - 1, 2.4, 1, -90, 0), *fillet(R - 1.3, TOP - 1.3, 1.3, 0, 90), (R - 30, TOP)], BX, 256), PLASTIC)
cut(base, add("cutter", loft([stadium(0, 63, 21.2, TOP - .7), stadium(0, 63, 21.2, TOP + 5)]), PLASTIC))
add("Rubber foot", lathe([(R - 4, 0), (R - 3.4, .5), (R - 3.4, 1.6)], BX), RUBBER)
add("Glossy insert", loft([stadium(0, 63, 21, TOP - .7), stadium(0, 63, 21, TOP - .28), stadium(0, 63, 20.85, TOP - .13), stadium(0, 63, 20.6, TOP - .08)]), GLOSS)
add("Knob neck", lathe([(10.3, TOP - .2), (10.3, TOP + 1.2)], 63), RUBBER)
add("Knob", lathe([(11, TOP + .7), *fillet(11.2, TOP + 1.1, .4, -90, 0, 4), *fillet(10.6, TOP + 8.6, 1, 0, 90)], 63), KNOB)


def mark(name, pts):
    add(name, ribbon(pts), PRINT)


def ribbon(pts, w=.22):
    bm, prev = bmesh.new(), None
    for i, (x, y) in enumerate(pts):
        a, b = pts[max(i - 1, 0)], pts[min(i + 1, len(pts) - 1)]
        d = Vector((b[0] - a[0], b[1] - a[1])).normalized()
        q = [bm.verts.new(Vector((x - s * d.y * w, y + s * d.x * w, TOP - .055)) * MM) for s in (1, -1)]
        if prev:
            bm.faces.new((prev[0], prev[1], q[1], q[0]))
        prev = q
    return bm


mark("Dial arc", [(63 - 16.4 * math.sin(math.radians(a)), 16.4 * math.cos(math.radians(a))) for a in range(6, 175, 2)])
for y, plus in ((17, True), (-17, False)):
    mark("Dial mark", [(64.6, y - 1.1), (64.6, y + 1.1)])
    if plus:
        mark("Dial mark", [(63.5, y), (65.7, y)])

# ---------- pole: 18 across, with the slot the hinge folds into ----------
PT = 427.
pole = add("Pole", lathe([(9, TOP - .3), (9, 404.8), (8.75, 405), (8.75, 405.3), (9, 405.5), *fillet(8.3, PT - .7, .7, 0, 90)], 0), PAINT)
cut(pole, box("cutter", (-3.5, -3.3, 409), (20, 3.3, 440), PAINT))
add("Pole collar", lathe([(9.9, TOP - .3), (9.9, TOP + .3), (9.5, TOP + .75), (8.9, TOP + .8)]), PLASTIC)
box("Hinge tongue", (-2.9, -2.75, 411), (7.2, 2.75, 434), STEEL, .8)
box("Hinge liner", (-3.4, -3.25, 409.1), (8.4, 3.25, 410), RUBBER)


def across(name, r, y0, y1, x, z, mat, n=48):
    add(name, loft([[(x + r * math.cos(2 * math.pi * i / n), y, z + r * math.sin(2 * math.pi * i / n)) for i in range(n)] for y in (y0, y1)]), mat)


across("Hinge pin", 2.6, -3.3, 3.3, 3.2, 417, STEEL)

# ---------- arm: 445 long, 23 x 11.5 flattened oval, 64 behind the pole ----------
A0, A1, AZ, AW, AT, AR = -64., 381., 439.25, 23., 11.5, 5.7
f = [(.0, 1.), (.12, .62), (.35, .3), (.7, .08), (1.1, 0.)]           # rounded lips at both ends
rings = [section(A0 + .9, AW - 2.6, AT - 2.6, AR - 1.3, AZ), section(A0 + .05, AW - 2.4, AT - 2.4, AR - 1.2, AZ)]
rings += [section(A0 + d, AW - 2 * i, AT - 2 * i, AR - i, AZ) for d, i in f]
rings += [section(A1 - d, AW - 2 * i, AT - 2 * i, AR - i, AZ) for d, i in f[::-1]]
rings += [section(A1 - .05, AW - 2.4, AT - 2.4, AR - 1.2, AZ), section(A1 - .9, AW - 2.6, AT - 2.6, AR - 1.3, AZ)]
arm = add("Arm", loft(rings), PAINT)
for x, d in ((A0, 1), (A1, -1)):
    add("End cap", loft([section(x + d * 1.4, AW - 2.7, AT - 2.7, AR - 1.35, AZ), section(x + d * .55, AW - 2.9, AT - 2.9, AR - 1.45, AZ), section(x + d * .4, AW - 3.4, AT - 3.4, AR - 1.7, AZ)]), PLASTIC)
UND = AZ - AT / 2                                                     # underside
L0, L1, LR = 156., 363., 6.6                                          # the 220 mm light window
cut(arm, add("cutter", loft([stadium(L0, L1, LR - .25, UND - 3), stadium(L0, L1, LR - .25, UND + 3.4)]), PAINT))
add("Light window frame", loft([stadium(L0, L1, r, UND + z) for r, z in
    ((LR, .12), (LR, -.12), (LR - .15, -.2), (LR - .45, -.2), (LR - .7, -.05), (4.7, .65), (4.5, .9), (4.1, .95), (4.0, .8), (3.8, .8), (3.7, 3.2), (LR - .3, 3.3))], False, True), RECESS)
add("Hinge plate", loft([stadium(-9, 12, 5.2, UND + .2), stadium(-9, 12, 5.2, UND - .7), stadium(-9, 12, 4.9, UND - 1)]), PLASTIC)

# the lens strip: 44 little domes, each over an LED
bm, N, M, HW = bmesh.new(), 44 * 10, 14, 3.75
grid = []
for i in range(N + 1):
    x = L0 - 2.6 + (L1 - L0 + 5.2) * i / N
    end = max(0., min(1., min(x - (L0 - 2.6), L1 + 2.6 - x) / 2.6))
    w = HW * math.sqrt(1 - (1 - end) ** 2) + .02
    dome = math.sqrt(max(0., 1 - ((i % 10) / 5 - 1) ** 2 * .82))
    grid.append([bm.verts.new(Vector((x, w * (2 * j / M - 1), UND + 1.5 - 1.1 * dome * math.sqrt(max(0, 1 - (2 * j / M - 1) ** 2 * .9)))) * MM) for j in range(M + 1)])
for a, b in zip(grid, grid[1:]):
    for j in range(M):
        bm.faces.new((a[j], a[j + 1], b[j + 1], b[j]))
add("Lens strip", bm, LENS, 60)

# ---------- the red ribbon cable and the power cord ----------
tube("Red cable", [(-61, 0, 437.6), (-68, 0, 437.6), (-79, 0, 434.5), (-86, 0, 424), (-82.5, 0, 410.5), (-70, 0, 402.2), (-54, 0, 399.8), (-36, 0, 401.8), (-20, 0, 407), (-6, 0, 410.5)], 0, CABLE, (6.2, 2.3))
tube("Cord sleeve", [(BX - R + 2, 0, 7), (BX - R - 8, 0, 6.6), (BX - R - 17, 0, 5.4)], 2.9, CORD)
tube("Power cord", [(BX - R - 10, 0, 6.4), (BX - R - 25, 0, 3.4), (-93, 10, 1.9), (-125, 40, 1.9), (-155, 95, 1.9), (-190, 180, 1.9), (-230, 270, 1.9), (-268, 350, 1.9)], 1.75, CORD)   # back to the wall

# ---------- room ----------
root.rotation_euler[2] = math.radians(-27)                            # the arm comes a little towards you
WALL_Y = .42
for name, pts, mat in (("Desk", [(-5, -3, 0), (5, -3, 0), (5, WALL_Y, 0), (-5, WALL_Y, 0)], DESK), ("Wall", [(-5, WALL_Y, 0), (5, WALL_Y, 0), (5, WALL_Y, 4), (-5, WALL_Y, 4)], WALL)):
    bm = bmesh.new()
    bm.faces.new([bm.verts.new(p) for p in pts])
    add(name, bm, mat, parent=None)

world = scene.world = bpy.data.worlds.new("Room light")
world.use_nodes = True
sky = world.node_tree.nodes.get("Background") or world.node_tree.nodes.new("ShaderNodeBackground")
out = world.node_tree.nodes.get("World Output") or world.node_tree.nodes.new("ShaderNodeOutputWorld")
world.node_tree.links.new(sky.outputs[0], out.inputs[0])
sky.inputs[0].default_value = (1, 1, 1, 1)


def area(name, size, watts, matrix, parent=None, spread=180):
    d = bpy.data.lights.new(name, "AREA")
    d.shape, d.size, d.size_y, d.energy, d.spread = "RECTANGLE", *size, watts, math.radians(spread)
    o = bpy.data.objects.new(name, d)
    scene.collection.objects.link(o)
    o.parent, o.matrix_local = parent, matrix
    o.visible_camera = False
    return o


def aim(pos, to):
    return Matrix.Translation(pos) @ (Vector(to) - Vector(pos)).to_track_quat("-Z", "Y").to_matrix().to_4x4()


window = area("Window", (.7, 1.1), 9, aim((-1.15, -.75, .95), (0, 0, .25)))
led = area("LEDs", (.207, .0072), 2.2, Matrix.Translation(((L0 + L1) / 2 * MM, 0, (UND - .35) * MM)), root, 180)
# the lens glow itself: seen by the camera, while the LEDs light above does the lighting
glow = LENS.node_tree.nodes["Principled BSDF"].inputs["Emission Strength"]
LENS.node_tree.nodes["Principled BSDF"].inputs["Emission Color"].default_value = (1, 1, 1, 1)

# ---------- camera: level, so upright lines stay upright ----------
CAM, DIST = (.135, .215), 1.15
cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
scene.collection.objects.link(cam)
scene.camera = cam
cam.matrix_world = Matrix.Translation((CAM[0], -DIST, CAM[1])) @ Matrix.Rotation(math.pi / 2, 4, "X")
cam.data.sensor_fit = "HORIZONTAL"


def frame(x0, x1, z0, z1, ppm):
    """Show this rectangle of the lamp's own plane, at ppm pixels per metre."""
    w, h = x1 - x0, z1 - z0
    cam.data.sensor_width = 36
    cam.data.lens = 36 * DIST / w
    cam.data.shift_x, cam.data.shift_y = ((x0 + x1) / 2 - CAM[0]) / w, ((z0 + z1) / 2 - CAM[1]) / w
    r = scene.render
    r.resolution_x, r.resolution_y, r.resolution_percentage = round(w * ppm), round(h * ppm), 100


WIDE, NEAR = (-1.2, 1.4, -.25, 1.55), (-.15, .43, -.075, .515)
scene.render.engine = "CYCLES"
c = scene.cycles
c.use_denoising, c.denoiser, c.max_bounces, c.diffuse_bounces, c.caustics_reflective, c.caustics_refractive = True, "OPENIMAGEDENOISE", 8, 5, False, False
scene.view_settings.view_transform = "Raw"
scene.render.image_settings.file_format = "OPEN_EXR"
scene.render.image_settings.color_depth = "32"
bpy.ops.wm.save_as_mainfile(filepath=str(Path(__file__).with_name("mi-desk-lamp-1s.blend")))


def render(name, samples):
    c.samples = samples
    scene.render.filepath = str(OUT / f"{name}.exr")
    bpy.ops.render.render(write_still=True)
    im = bpy.data.images.load(scene.render.filepath)
    a = np.empty(len(im.pixels), np.float32)
    im.pixels.foreach_get(a)
    np.save(OUT / f"{name}.npy", a.reshape(im.size[1], im.size[0], 4)[::-1, :, :3])
    print("RENDERED", name, flush=True)


def light(room, leds, lens_glow):
    sky.inputs[1].default_value, window.data.energy = .75 * room, 9 * room
    led.data.energy, glow.default_value = 2.2 * leds, lens_glow


OUT.mkdir(parents=True, exist_ok=True)
if QUALITY == "look":                                                 # close-ups for checking against the photos
    light(1, 0, 0)
    for name, box_ in (("top", (-.13, .1, .36, .47)), ("base", (-.08, .16, -.035, .1)), ("window", (.1, .4, .4, .51))):
        frame(*box_, 900 / (box_[1] - box_[0]))
        render("look_" + name, 48)
    # square-on, to overlay on Xiaomi's drawing
    root.rotation_euler[2] = math.pi
    cam.data.type, cam.data.ortho_scale, cam.data.shift_x, cam.data.shift_y = "ORTHO", .56, 0, 0
    cam.location = (-.14, -DIST, .22)
    scene.render.resolution_x = scene.render.resolution_y = 900
    render("look_side", 32)
else:
    final = QUALITY == "final"
    for name, box_, ppm in (("wide", WIDE, 260), ("near", NEAR, 2000 if final else 900)):
        frame(*box_, ppm)
        light(1, 0, 0)
        render(name + "_room", 144 if final else 48)
        light(0, 1, 0)
        render(name + "_led", 176 if final else 48)
        if name == "near":
            c.max_bounces = 0
            light(0, 0, 1)
            render(name + "_glow", 64)
            c.max_bounces = 8
