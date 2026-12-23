"""Створює таблиці поляр для всіх секцій однієї поверхні. Аргумент — JSON з її описом, який пише симулятор
(AerodynamicPhysicalCalculationUtil::GenerateSurfacePolars). Розрахунок — polar_fast.py."""
import importlib
import json
import os
import sys

import unreal

TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(TOOLS_DIR, "OpenVSP"), os.path.join(TOOLS_DIR, "PyInstall")]
from airfoilprep import Airfoil, Polar
import polar_fast

importlib.reload(polar_fast)  # редактор тримає завантажені модулі до закриття

CD_MAX = 1.25


def curve(alphas, values):
    """FRuntimeFloatCurve у вигляді, якого чекає імпорт DataTable."""
    keys = [{"InterpMode": "RCIM_Cubic", "TangentMode": "RCTM_Auto", "TangentWeightMode": "RCTWM_WeightedNone",
             "Time": float(alpha), "Value": float(value), "ArriveTangent": 0.0, "ArriveTangentWeight": 0.0,
             "LeaveTangent": 0.0, "LeaveTangentWeight": 0.0, "KeyHandlesToIndices": ""}
            for alpha, value in zip(alphas, values)]
    return {"EditorCurveData": {"KeyHandlesToIndices": {}, "Keys": keys, "DefaultValue": 3.402823466e+38,
                                "PreInfinityExtrap": "RCCE_Constant", "PostInfinityExtrap": "RCCE_Constant"},
            "ExternalCurve": ""}


def table_rows(polars, reynolds):
    rows = []
    for angle, data in polars.items():
        # Поширення на ±180° (Вітерна), потім — переведення в одиниці таблиці.
        polar = Airfoil([Polar(reynolds, polar_fast.ALPHAS, *(data[:, i].tolist() for i in range(3)))])\
            .extrapolate(CD_MAX).getPolar(reynolds)
        rows.append({"Name": f"Flap_{angle}_Deg", "FlapAngle": angle,
                     "ClVsAoA": curve(polar.alpha, polar.cl * polar_fast.FORCE_SCALE),
                     "CdVsAoA": curve(polar.alpha, polar.cd * polar_fast.FORCE_SCALE),
                     "CmVsAoA": curve(polar.alpha, polar.cm * polar_fast.MOMENT_SCALE)})
    return rows


def save_table(asset_path, rows):
    folder, name = asset_path.rsplit("/", 1)
    factory = unreal.DataTableFactory()
    factory.struct = unreal.load_object(None, "/Script/UAVSimulator.AerodynamicProfileRow")
    table = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, unreal.DataTable, factory)
    if not table:
        raise RuntimeError(f"не вдалося створити {asset_path}")
    if not unreal.DataTableFunctionLibrary.fill_data_table_from_json_string(table, json.dumps(rows)):
        raise RuntimeError(f"не вдалося заповнити {asset_path}")
    unreal.EditorAssetLibrary.save_loaded_asset(table)


def main(spec_path):
    with open(spec_path, encoding="utf-8-sig") as file:
        spec = json.load(file)
    assets = spec.pop("assets")
    tables = polar_fast.compute(spec, os.path.splitext(spec_path)[0] + "_runs.json", log=unreal.log)
    for asset_path, polars in zip(assets, tables):
        if not unreal.EditorAssetLibrary.does_asset_exist(asset_path):
            save_table(asset_path, table_rows(polars, spec["reynolds"]))
            unreal.log(f"Створено {asset_path}")


main(sys.argv[1])
