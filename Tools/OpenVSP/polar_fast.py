"""Поляри секцій поверхні, порахованої у VSPAERO цілком. Не залежить від Unreal, тож запускається й окремо.

Поверхня (крило, кіль тощо) моделюється всіма секціями разом, а коефіцієнти секції беруться з навантажень її
смужок у файлі .lod. Так враховано вплив сусідніх секцій і справжній розмах: секція, порахована як окреме
коротке крило, має занижений нахил підйомної сили.

Рулі одного типу відхиляються разом: елерони — на консолях протилежно, решта — однаково.
Кути руля рахуються з кроком, решту градусів заповнює інтерполяція.
"""
import json
import math
import os
import shutil
import subprocess
import tempfile

import numpy as np

ALPHAS = list(range(-8, 10))
WAKE_ITERATIONS = 3
SOLVER_TIMEOUT_S = 600

# AerodynamicPhysicsLibrary ділить значення таблиці: Cl і Cd на 100, Cm на 10000.
FORCE_SCALE = 100.0
MOMENT_SCALE = 10000.0


def sample_angles(start, end, step):
    """Кути руля для прямого розрахунку: краї, нуль і кратні кроку."""
    start, end, step = int(start), int(end), max(1, int(step))
    angles = {start, end} | {a for a in range(start, end + 1) if a % step == 0}
    return sorted(angles)


def interpolate(angles, values, target):
    """Кубічна інтерполяція Лагранжа за чотирма найближчими вузлами (менше вузлів — нижчий степінь)."""
    angles, values = np.asarray(angles, float), np.asarray(values, float)
    exact = np.nonzero(angles == target)[0]
    if exact.size:
        return values[exact[0]].copy()
    count = min(4, len(angles))
    left = int(np.clip(np.searchsorted(angles, target) - count // 2, 0, len(angles) - count))
    nodes, result = range(left, left + count), np.zeros(values.shape[1:])
    for i in nodes:
        weight = np.prod([(target - angles[j]) / (angles[i] - angles[j]) for j in nodes if j != i])
        result += weight * values[i]
    return result


def to_float(cell):
    """За нульової підйомної сили деякі похідні величини у файлах VSPAERO мають вигляд «-nan(ind)»."""
    return float("nan") if "nan" in cell.lower() else float(cell)


def has_flap(section):
    return section["flap_type"] != "None" and section["min_flap"] != section["max_flap"]


def leading_edges(sections):
    """Відстань передньої кромки кожної хорди назад від кореневої. Unreal суміщає середини хорд і додає зсув X (+ вперед)."""
    edges = [0.0]
    for section in sections:
        edges.append(edges[-1] - section["offset_x"] - 0.5 * (section["tip_chord"] - section["root_chord"]))
    return edges


def read_strips(path):
    """Навантаження смужок з .lod: список за кутами атаки [(кут, {стовпець: масив})]."""
    blocks, alpha, header, rows = [], None, None, []

    def close():
        nonlocal header, rows
        if rows:
            data = np.array(rows)
            blocks.append((alpha, {name: data[:, i] for i, name in enumerate(header)}))
        header, rows = None, []

    with open(path) as file:
        for line in file:
            cells = line.split()
            if len(cells) >= 2 and cells[0] == "AoA_":
                close()
                alpha = float(cells[1])
            elif "Yavg" in cells and "Cl" in cells and "dArea" in cells:
                close()
                header = cells
            elif header and len(cells) == len(header):
                rows.append([to_float(cell) for cell in cells])
            elif header and rows:
                close()
    close()
    return blocks


def solve(spec, flap_type=None, deflection=0.0, alphas=ALPHAS):
    """Один запуск VSPAERO для всієї поверхні. Масив [секція][кут атаки][cl, cd, cm] для правої консолі (Y > 0).

    Коефіцієнти віднесено до площі секції; cm — відносно передньої кромки, до середньої хорди, + кабрування."""
    import openvsp as vsp

    sections, mirror = spec["sections"], spec["mirror"]
    edges = leading_edges(sections)
    work_dir = tempfile.mkdtemp(prefix="vsp_")
    try:
        vsp.VSPCheckSetup()
        vsp.ClearVSPModel()
        vsp.SetVSP3FileName(os.path.join(work_dir, "s.vsp3"))
        wing = vsp.AddGeom("WING", "")
        vsp.SetParmVal(vsp.FindParm(wing, "Sym_Planar_Flag", "Sym"), float(vsp.SYM_XZ) if mirror else 0.0)
        for _ in sections[1:]:
            vsp.InsertXSec(wing, 1, vsp.XS_FOUR_SERIES)
        vsp.Update()

        surf = vsp.GetXSecSurf(wing, 0)
        for index in range(vsp.GetNumXSec(surf)):
            vsp.ChangeXSecShape(surf, index, vsp.XS_FILE_AIRFOIL)
            vsp.ReadFileAirfoil(vsp.GetXSec(surf, index), spec["airfoil"])
        vsp.Update()

        for number, section in enumerate(sections, 1):
            sweep = math.degrees(math.atan2(edges[number] - edges[number - 1], section["span"]))
            for name, value in (("Span", section["span"]), ("Root_Chord", section["root_chord"]),
                                ("Tip_Chord", section["tip_chord"]), ("Sweep", sweep)):
                vsp.SetParmVal(wing, name, f"XSec_{number}", value)
                vsp.Update()

        if flap_type:
            flapped = [i for i, s in enumerate(sections) if has_flap(s) and s["flap_type"] == flap_type]
            for _ in flapped:
                vsp.AddSubSurf(wing, vsp.SS_CONTROL)
            vsp.Update()
            part = 1.0 / (len(sections) + 2)  # перша й остання частини U — торці
            for number, index in enumerate(flapped, 1):
                for name, value in (("UStart", part * (index + 1)), ("UEnd", part * (index + 2)),
                                    ("Length_C_Start", 1.0 - sections[index]["hinge"])):
                    vsp.SetParmVal(wing, name, f"SS_Control_{number}", value)
            vsp.Update()
            vsp.AutoGroupVSPAEROControlSurfaces()
            vsp.Update()
            settings = vsp.FindContainer("VSPAEROSettings", 0)
            groups = 0
            for parm in vsp.FindContainerParmIDs(settings):
                name = vsp.GetParmName(parm)
                if not vsp.GetParmDisplayGroupName(parm).startswith("ControlSurfaceGroup"):
                    continue
                if name == "DeflectionAngle":
                    vsp.SetParmVal(parm, deflection)
                    groups += 1
                elif name.endswith("_1_Gain") and flap_type != "Aileron":
                    vsp.SetParmVal(parm, -1.0)  # типово VSPAERO відхиляє дзеркальний руль протилежно
            if groups != len(flapped):
                raise RuntimeError(f"груп рулів {groups}, а рулів {len(flapped)}")
            vsp.Update()

        geometry = "VSPAEROComputeGeometry"
        vsp.SetAnalysisInputDefaults(geometry)
        vsp.SetIntAnalysisInput(geometry, "GeomSet", [vsp.SET_NONE])
        vsp.SetIntAnalysisInput(geometry, "ThinGeomSet", [vsp.SET_ALL], 0)
        vsp.ExecAnalysis(geometry)

        areas = np.array([0.5 * (s["root_chord"] + s["tip_chord"]) * s["span"] for s in sections])
        chords = np.array([0.5 * (s["root_chord"] + s["tip_chord"]) for s in sections])
        sides = 2 if mirror else 1
        total_area, total_span = areas.sum() * sides, sum(s["span"] for s in sections) * sides
        mean_chord = total_area / total_span

        run = "VSPAEROSweep"
        vsp.SetAnalysisInputDefaults(run)
        for name, value in (("RefFlag", 0), ("AlphaNpts", len(alphas)), ("WakeNumIter", WAKE_ITERATIONS),
                            # OpenVSP лише готує файли: через його канал stdout вивід VSPAERO читається дуже повільно.
                            ("StopBeforeRun", 1)):
            vsp.SetIntAnalysisInput(run, name, [int(value)])
        for name, value in (("Sref", total_area), ("cref", mean_chord), ("bref", total_span),
                            ("Xcg", 0), ("Ycg", 0), ("Zcg", 0),
                            ("AlphaStart", alphas[0]), ("AlphaEnd", alphas[-1]), ("ReCref", spec["reynolds"])):
            vsp.SetDoubleAnalysisInput(run, name, [float(value)])
        vsp.ExecAnalysis(run)

        solver = os.path.join(os.path.dirname(vsp.__file__), "vspaero.exe")
        log_path = os.path.join(work_dir, "vspaero.log")
        with open(log_path, "w") as log_file:
            process = subprocess.run([solver, "-omp", str(max(1, (os.cpu_count() or 2) // 2)), "s"], cwd=work_dir,
                                     stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     timeout=SOLVER_TIMEOUT_S, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if process.returncode:
            with open(log_path, errors="replace") as log_file:
                raise RuntimeError(f"VSPAERO завершився з кодом {process.returncode}: {log_file.read()[-500:]}")

        blocks = read_strips(os.path.join(work_dir, "s.lod"))
        if [round(alpha, 3) for alpha, _ in blocks] != [round(float(alpha), 3) for alpha in alphas]:
            raise RuntimeError(f"у .lod кути атаки {[alpha for alpha, _ in blocks]} замість {list(alphas)}")

        bounds = np.concatenate([[0.0], np.cumsum([s["span"] for s in sections])])
        result = np.zeros((len(sections), len(alphas), 3))
        for a, (alpha, strip) in enumerate(blocks):
            load = strip["dArea"] * strip["V/Vref"] ** 2
            rad = math.radians(alpha)
            for i in range(len(sections)):
                own = (strip["Yavg"] > bounds[i]) & (strip["Yavg"] < bounds[i + 1])
                if abs(strip["dArea"][own].sum() - areas[i]) > 0.02 * areas[i]:
                    raise RuntimeError(f"секція {i}: площа смужок {strip['dArea'][own].sum():.0f} замість {areas[i]:.0f}")
                cl = (strip["Cl"] * load)[own].sum() / areas[i]
                cd = (strip["Cd"] * load)[own].sum() / areas[i]
                nose = (strip["Cmy"] * load)[own].sum() * mean_chord / areas[i]
                edge = 0.5 * (edges[i] + edges[i + 1])
                result[i, a] = cl, cd, (nose + edge * (cl * math.cos(rad) + cd * math.sin(rad))) / chords[i]
        if not np.isfinite(result).all():
            raise RuntimeError(f"VSPAERO: нечислові коефіцієнти, руль {flap_type}, кут {deflection}")
        return result
    finally:
        vsp.ClearVSPModel()
        shutil.rmtree(work_dir, ignore_errors=True)


def compute(spec, cache_path=None, solver=solve, log=print):
    """Для кожної секції — {цілий кут руля: масив [кут атаки][cl, cd, cm]}. Перерваний розрахунок продовжується."""
    sections = spec["sections"]
    for section in sections:
        if has_flap(section) and not 0.0 < section["hinge"] < 1.0:
            raise ValueError(f"положення шарніра {section['hinge']} має бути між 0 і 1")

    key = json.loads(json.dumps([spec, ALPHAS, WAKE_ITERATIONS]))
    done = {}
    if cache_path and os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as file:
            saved = json.load(file)
        if saved.get("key") == key:
            done = saved["runs"]

    ranges = {}
    for section in filter(has_flap, sections):
        low, high = ranges.get(section["flap_type"], (0, 0))
        ranges[section["flap_type"]] = min(low, section["min_flap"]), max(high, section["max_flap"])
    angles = {kind: sample_angles(low, high, spec["flap_step"]) for kind, (low, high) in ranges.items()}
    jobs = [(None, 0)] + [(kind, angle) for kind, values in angles.items() for angle in values if angle]

    def name(kind, angle):
        return f"{kind}:{angle}" if angle else "0"

    for number, (kind, angle) in enumerate(jobs, 1):
        if name(kind, angle) in done:
            continue
        log(f"Поляри поверхні {spec['name']}, запуск {number}/{len(jobs)}: руль {kind or 'нейтрально'} {angle}°")
        done[name(kind, angle)] = solver(spec, kind, angle).tolist()
        if cache_path:
            os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
            with open(cache_path + ".tmp", "w", encoding="utf-8") as file:
                json.dump({"key": key, "runs": done}, file)
            os.replace(cache_path + ".tmp", cache_path)

    tables = []
    for i, section in enumerate(sections):
        if not has_flap(section):
            tables.append({0: np.array(done["0"][i])})
            continue
        nodes = angles[section["flap_type"]]
        values = [done[name(section["flap_type"], angle)][i] for angle in nodes]
        tables.append({angle: interpolate(nodes, values, angle)
                       for angle in range(section["min_flap"], section["max_flap"] + 1)})
    return tables
