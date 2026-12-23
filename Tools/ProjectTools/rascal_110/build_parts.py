"""Rascal 110: FBX з моделі FlightGear -> окремі деталі (OBJ) для імпорту в Unreal.

Деталі відповідають будові Cessna_172: Fuselage (усе нерухоме), Aileron_Left/Right,
Elevator_Left/Right, Rudder, Propeller. Початок координат рухомих деталей — на осі шарніра.

Вихідна система: метри, X — назад від кока, Y — вгору, Z — ліворуч.
Деталі: сантиметри, X — вперед, Y — праворуч, Z — вгору (система літака в Unreal).
Початок координат літака — X0 (приблизно чверть хорди крила); це НЕ центр мас.

    python build_parts.py [тека_виходу]      # типово Saved/Rascal_110

Крім OBJ пише Rascal_Texture.png і parts.json (розташування деталей для Blueprint).
"""
import json
import struct
import sys
import zlib
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
X0 = 0.56

FIXED = ["Fuselage", "Wing", "HStab", "Fin", "UC_L_Spat", "UC_L_Tyre", "UC_Main_Center", "UC_Main_Left",
         "UC_Main_Right", "UC_R_Spat", "UC_R_Tyre", "UC_tailstrut", "UC_Tailwheel"]

# деталь: (вихідні об'єкти, шарнір у вихідній системі, фільтр половини за Z)
# Шарніри — Rascal110.xml; для елеронів і руля висоти точка взята посередині розмаху деталі.
AILERON_MID = (0.735 + 0.037 * 0.321, 0.139 - 0.029 * -0.321, 0.771)
PARTS = {
    "Fuselage": (FIXED, (X0, 0.0, 0.0), None),
    "Aileron_Left": (["L_Aileron"], (AILERON_MID[0], AILERON_MID[1], AILERON_MID[2]), None),
    "Aileron_Right": (["R_Aileron"], (AILERON_MID[0], AILERON_MID[1], -AILERON_MID[2]), None),
    "Elevator_Left": (["Elevator"], (1.752, 0.051, 0.191), +1),
    "Elevator_Right": (["Elevator"], (1.752, 0.051, -0.191), -1),
    "Rudder": (["Rudder"], (1.752, 0.0, 0.0), None),
    "Propeller": (["Spinner", "Prop_Disk"], (0.051, 0.0, 0.0), None),
}


def read_fbx(path):
    data = Path(path).read_bytes()
    big = struct.unpack("<I", data[23:27])[0] >= 7500
    head, size = ("<QQQ", 24) if big else ("<III", 12)

    def node(o):
        end, count, _ = struct.unpack(head, data[o:o + size]); o += size
        n = data[o]; name = data[o + 1:o + 1 + n].decode(); o += 1 + n
        if end == 0:
            return None, o
        props = []
        for _ in range(count):
            t = chr(data[o]); o += 1
            if t in "SR":
                n = struct.unpack("<I", data[o:o + 4])[0]; props.append(data[o + 4:o + 4 + n]); o += 4 + n
            elif t in "YCIFDL":
                f = "<" + {"Y": "h", "C": "?", "I": "i", "F": "f", "D": "d", "L": "q"}[t]
                props.append(struct.unpack(f, data[o:o + struct.calcsize(f)])[0]); o += struct.calcsize(f)
            else:
                n, packed, length = struct.unpack("<III", data[o:o + 12]); o += 12
                raw = data[o:o + length]; o += length
                props.append(struct.unpack(f"<{n}{dict(f='f', d='d', l='q', i='i', b='b')[t]}",
                                           zlib.decompress(raw) if packed else raw))
        children = []
        while o < end:
            child, o = node(o)
            if child is None:
                break
            children.append(child)
        return (name, props, children), end

    out, o = [], 27
    while True:
        n, o = node(o)
        if n is None:
            return out
        out.append(n)


def child(node, name):
    return next((c for c in node[2] if c[0] == name), None)


def layer(geometry, kind, values, index):
    """Повертає функцію (вершина кутка, № кутка) -> кортеж значень шару."""
    el = child(geometry, kind)
    if el is None:
        return None
    vals = child(el, values)[1][0]
    idx = child(el, index)
    idx = idx[1][0] if idx else None
    by_vertex = child(el, "MappingInformationType")[1][0] in (b"ByVertice", b"ByVertex")
    width = 2 if kind == "LayerElementUV" else 3

    def get(vertex, corner):
        i = vertex if by_vertex else corner
        if idx is not None:
            i = idx[i]
        return vals[i * width:(i + 1) * width]
    return get


def load(path):
    objects = next(n for n in read_fbx(path) if n[0] == "Objects")
    links = next(n for n in read_fbx(path) if n[0] == "Connections")[2]
    text = lambda b: b.split(b"\0")[0].decode()
    materials = {n[1][0]: text(n[1][1]) for n in objects[2] if n[0] == "Material"}
    model_of, mats_of = {}, defaultdict(list)
    for c in links:
        src, dst = c[1][1], c[1][2]
        if src in materials:
            mats_of[dst].append(materials[src])
        else:
            model_of[src] = dst
    meshes = {}
    for g in (n for n in objects[2] if n[0] == "Geometry"):
        v = child(g, "Vertices")[1][0]
        verts = [v[i:i + 3] for i in range(0, len(v), 3)]
        nrm = layer(g, "LayerElementNormal", "Normals", "NormalsIndex")
        uv = layer(g, "LayerElementUV", "UV", "UVIndex")
        mel = child(g, "LayerElementMaterial")
        mids = child(mel, "Materials")[1][0] if mel else (0,)
        names = mats_of[model_of[g[1][0]]]
        faces, poly = [], []
        for corner, i in enumerate(child(g, "PolygonVertexIndex")[1][0]):
            last = i < 0
            i = ~i if last else i
            poly.append((verts[i], uv(i, corner) if uv else (0, 0), nrm(i, corner) if nrm else None))
            if last:
                k = mids[len(faces)] if len(mids) > len(faces) else mids[0]
                faces.append((names[k] if k < len(names) else "default", poly))
                poly = []
        meshes[text(g[1][1]).removesuffix("_2")] = faces
    return meshes


def clip_half(poly, sign):
    """Відсікає багатокутник площиною Z = 0, лишає половину знака sign."""
    out = []
    for a, b in zip(poly, poly[1:] + poly[:1]):
        da, db = a[0][2] * sign, b[0][2] * sign
        if da >= 0:
            out.append(a)
        if (da > 0 > db) or (da < 0 < db):
            t = da / (da - db)
            out.append(tuple(None if p is None else tuple(x + (y - x) * t for x, y in zip(p, q)) for p, q in zip(a, b)))
    return out if len(out) > 2 else []


def write_obj(path, faces, pivot):
    # OBJ пишемо правосторонньою системою «Z угору» з віддзеркаленим Y: імпортер Unreal
    # повертає лівосторонню систему, дзеркалячи Y назад.
    to = lambda p, s=1.0: (-p[0] * s, p[2] * s, p[1] * s)
    groups = defaultdict(list)
    for mat, poly in faces:
        groups[mat].append(poly)
    lines, n = [f"mtllib {path.stem}.mtl"], 0
    for mat, polys in sorted(groups.items()):
        lines.append(f"usemtl {mat}")
        for poly in polys:
            for p, uv, nr in poly:
                lines.append("v %.5f %.5f %.5f" % to([a - b for a, b in zip(p, pivot)], 100.0))
                lines.append("vt %.6f %.6f" % tuple(uv))
                lines.append("vn %.5f %.5f %.5f" % to(nr or (0, 1, 0)))
            ids = range(n + 1, n + 1 + len(poly))
            lines.append("f " + " ".join(f"{i}/{i}/{i}" for i in ids))
            n += len(poly)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    path.with_suffix(".mtl").write_text("".join(f"newmtl {m}\nKd 0.8 0.8 0.8\n" for m in sorted(groups)), encoding="ascii")


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parents[2] / "Saved" / "Rascal_110"
    out.mkdir(parents=True, exist_ok=True)
    meshes = load(HERE / "Rascal110.fbx")
    used = {n for sources, _, _ in PARTS.values() for n in sources}
    assert used == set(meshes), f"невраховані об'єкти: {used ^ set(meshes)}"
    info = {}
    for part, (sources, pivot, half) in PARTS.items():
        faces = [(m, clip_half(p, half) if half else p) for s in sources for m, p in meshes[s]]
        faces = [f for f in faces if f[1]]
        write_obj(out / f"Rascal_110_{part}.obj", faces, pivot)
        pts = [[-(p[0] - pivot[0]) * 100, -(p[2] - pivot[2]) * 100, (p[1] - pivot[1]) * 100] for _, f in faces for p, _, _ in f]
        info[part] = {
            "location_cm": [round(-(pivot[0] - X0) * 100, 3), round(-pivot[2] * 100, 3), round(pivot[1] * 100, 3)],
            "expected_min": [round(min(c), 2) for c in zip(*pts)],
            "expected_max": [round(max(c), 2) for c in zip(*pts)],
            "materials": sorted({m for m, _ in faces}), "polygons": len(faces)}
    (out / "parts.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    from PIL import Image
    Image.open(HERE / "Rascal.rgb").convert("RGB").save(out / "Rascal_Texture.png")
    print(json.dumps(info, indent=1))


if __name__ == "__main__":
    main()
