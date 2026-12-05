"""Minimal end-to-end closed-loop demo:
.eprj3/.esch2 offline parser -> ngspice-47 AC/Tran sim -> E24 auto-tuning -> write back .esch2 -> re-verify.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

PROJECT_DIR = Path(r"d:\EDA agent\samples\rc_filter_demo")
ESCH2_PATH = PROJECT_DIR / "sch" / "Schematic1" / "P1.esch2"
NGSPICE_EXE = Path(r"d:\EDA agent\.tools\ngspice\Spice64\bin\ngspice_con.exe")
LCEDA_EXE = Path(r"D:\lceda-pro\lceda-pro.exe")

E24_BASE = [
    1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
    3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1,
]


def parse_esch2_lines(path: Path) -> List[Tuple[Dict[str, Any], Any, str]]:
    records = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        sep = raw.find("||")
        if sep < 0:
            continue
        head = json.loads(raw[:sep])
        rest = raw[sep + 2 :]
        if rest.endswith("|"):
            rest = rest[:-1]
        body = json.loads(rest) if rest else None
        records.append((head, body, raw))
    return records


def split_documents(records: List[Tuple[Dict[str, Any], Any, str]]) -> List[Dict[str, Any]]:
    docs: List[Dict[str, Any]] = []
    current = None
    for idx, (head, body, raw) in enumerate(records):
        if head.get("type") == "DOCHEAD":
            current = {"head": body or {}, "records": []}
            docs.append(current)
        elif current is not None:
            current["records"].append((idx, head, body, raw))
    return docs


def parse_engineering_value(text: str) -> float:
    s = text.strip().replace("Ω", "").replace("ohm", "").replace("OHM", "")
    s = re.sub(r"[FfHh]$", "", s)
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([pnuµmkMGRr]?)", s)
    if not m:
        raise ValueError(f"Unsupported value string: {text!r}")
    val = float(m.group(1))
    unit = m.group(2)
    mult = {
        "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6,
        "m": 1e-3, "": 1.0, "r": 1.0, "R": 1.0,
        "k": 1e3, "M": 1e6, "G": 1e9,
    }[unit]
    return val * mult


def format_spice_value(text: str) -> str:
    val = parse_engineering_value(text)
    if val >= 1e6:
        return f"{val/1e6:g}Meg"
    if val >= 1e3:
        return f"{val/1e3:g}k"
    if val >= 1:
        return f"{val:g}"
    if val >= 1e-3:
        return f"{val*1e3:g}m"
    if val >= 1e-6:
        return f"{val*1e6:g}u"
    if val >= 1e-9:
        return f"{val*1e9:g}n"
    return f"{val*1e12:g}p"


def snap_e24(ohms: float) -> Tuple[float, str]:
    exp = math.floor(math.log10(ohms))
    best_val = None
    best_err = float("inf")
    for e in (exp - 1, exp, exp + 1):
        for b in E24_BASE:
            cand = b * (10 ** e)
            err = abs(cand - ohms) / ohms
            if err < best_err:
                best_err = err
                best_val = cand
    assert best_val is not None
    if best_val >= 1e6:
        label = f"{best_val/1e6:g}M"
    elif best_val >= 1e3:
        label = f"{best_val/1e3:g}k"
    else:
        label = f"{best_val:g}R"
    return best_val, label


def rotate_point(x: float, y: float, deg: float, mirror: bool = False) -> Tuple[int, int]:
    if mirror:
        x = -x
    rad = math.radians(deg)
    rx = x * math.cos(rad) - y * math.sin(rad)
    ry = x * math.sin(rad) + y * math.cos(rad)
    return round(rx), round(ry)


def extract_schematic_netlist(esch2_path: Path) -> Dict[str, Any]:
    records = parse_esch2_lines(esch2_path)
    docs = split_documents(records)

    # 1. Index embedded SYMBOL pin geometries
    symbol_pins: Dict[str, List[Dict[str, Any]]] = {}
    for doc in docs:
        if doc["head"].get("docType") == "SYMBOL":
            sym_uuid = doc["head"].get("uuid")
            pins = {}
            pin_nums = {}
            for _, head, body, _ in doc["records"]:
                if head.get("type") == "PIN" and body:
                    pins[head["id"]] = (body.get("x", 0), body.get("y", 0))
                elif head.get("type") == "ATTR" and body and body.get("key") == "Pin Number":
                    pin_nums[body.get("parentId")] = str(body.get("value"))
            symbol_pins[sym_uuid] = [
                {"id": pid, "num": pin_nums.get(pid, str(i + 1)), "x": xy[0], "y": xy[1]}
                for i, (pid, xy) in enumerate(pins.items())
            ]

    # 2. Parse main SCH_PAGE
    sch_page = [d for d in docs if d["head"].get("docType") == "SCH_PAGE"][-1]
    attrs_by_parent: Dict[str, Dict[str, Tuple[int, Any]]] = {}
    components = []
    wires: Dict[str, List[Tuple[Tuple[int, int], Tuple[int, int]]]] = {}
    wire_nets: Dict[str, str] = {}

    for rec_idx, head, body, _ in sch_page["records"]:
        t = head.get("type")
        if t == "ATTR" and body and body.get("parentId"):
            attrs_by_parent.setdefault(body["parentId"], {})[body.get("key")] = (rec_idx, body)
        elif t == "COMPONENT" and body:
            components.append((head["id"], body))
        elif t == "LINE" and body and body.get("lineGroup"):
            lg = body["lineGroup"]
            p1 = (round(body["startX"]), round(body["startY"]))
            p2 = (round(body["endX"]), round(body["endY"]))
            wires.setdefault(lg, []).append((p1, p2))

    # Map wire lineGroup -> NET name
    for wid in wires:
        if "NET" in attrs_by_parent.get(wid, {}):
            wire_nets[wid] = str(attrs_by_parent[wid]["NET"][1].get("value"))

    # Union-Find over 2D points to merge connected wires & power flags
    parent_pt: Dict[Tuple[int, int], Tuple[int, int]] = {}
    point_net_name: Dict[Tuple[int, int], str] = {}

    def find(pt: Tuple[int, int]) -> Tuple[int, int]:
        parent_pt.setdefault(pt, pt)
        while parent_pt[pt] != pt:
            parent_pt[pt] = parent_pt[parent_pt[pt]]
            pt = parent_pt[pt]
        return pt

    def union(a: Tuple[int, int], b: Tuple[int, int]) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent_pt[rb] = ra

    for wid, segs in wires.items():
        for p1, p2 in segs:
            union(p1, p2)
            if wid in wire_nets:
                point_net_name[p1] = wire_nets[wid]
                point_net_name[p2] = wire_nets[wid]

    # Power flags & regular components
    parsed_parts = []
    for cid, cbody in components:
        cattrs = attrs_by_parent.get(cid, {})
        if "Global Net Name" in cattrs:
            pt = (round(cbody["x"]), round(cbody["y"]))
            find(pt)
            point_net_name[pt] = str(cattrs["Global Net Name"][1].get("value"))
            continue
        if "Designator" not in cattrs:
            continue  # Skip drawing frame
        des = str(cattrs["Designator"][1].get("value"))
        name_val = cattrs.get("Name", (None, {}))[1].get("value")
        sym_uuid = cattrs.get("Symbol", (None, {}))[1].get("value")
        pins_world = []
        for p in symbol_pins.get(sym_uuid, []):
            dx, dy = rotate_point(p["x"], p["y"], cbody.get("rotation", 0), cbody.get("isMirror", False))
            wx, wy = round(cbody["x"]) + dx, round(cbody["y"]) + dy
            find((wx, wy))
            pins_world.append({"num": p["num"], "pos": (wx, wy)})
        parsed_parts.append({
            "id": cid,
            "designator": des,
            "value": name_val,
            "name_attr_line_idx": cattrs["Name"][0] if "Name" in cattrs else None,
            "pins": pins_world,
        })

    # Propagate net names per connected component
    root_name: Dict[Tuple[int, int], str] = {}
    for pt, nm in point_net_name.items():
        root_name[find(pt)] = nm

    for part in parsed_parts:
        for p in part["pins"]:
            net = root_name.get(find(p["pos"]), f"N_{p['pos'][0]}_{p['pos'][1]}")
            p["net"] = "0" if net.upper() == "GND" else net

    return {"parts": parsed_parts}


def update_component_value_in_esch2(esch2_path: Path, designator: str, new_value: str) -> None:
    lines = esch2_path.read_text(encoding="utf-8").splitlines()
    parsed = extract_schematic_netlist(esch2_path)
    target = next(p for p in parsed["parts"] if p["designator"] == designator)
    idx = target["name_attr_line_idx"]
    assert idx is not None, f"No Name ATTR found for {designator}"
    raw = lines[idx]
    sep = raw.find("||")
    head_str = raw[:sep]
    body_str = raw[sep + 2 : -1]
    body = json.loads(body_str)
    body["value"] = new_value
    lines[idx] = f"{head_str}||{json.dumps(body, ensure_ascii=False, separators=(',', ':'))}|"
    esch2_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_ngspice_ac(parts: List[Dict[str, Any]]) -> float:
    spice_lines = ["* Auto-generated from EasyEDA Pro .eprj3", "V1 VIN 0 DC 0 AC 1"]
    for p in parts:
        des = p["designator"]
        nets = [pin["net"] for pin in sorted(p["pins"], key=lambda x: int(x["num"]))]
        val = format_spice_value(p["value"])
        spice_lines.append(f"{des} {nets[0]} {nets[1]} {val}")

    with tempfile.TemporaryDirectory() as tmp:
        cir = Path(tmp) / "sim.cir"
        out_txt = Path(tmp) / "ac_out.txt"
        spice_lines += [
            ".control",
            "ac dec 200 10 100k",
            f"wrdata {out_txt.as_posix()} vdb(VOUT)",
            "quit",
            ".endc",
            ".end",
        ]
        cir.write_text("\n".join(spice_lines) + "\n", encoding="utf-8")
        proc = subprocess.run(
            [str(NGSPICE_EXE), "-b", str(cir)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if proc.returncode != 0 or not out_txt.exists():
            raise RuntimeError(f"ngspice failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}")

        freqs, dbs = [], []
        for line in out_txt.read_text(encoding="utf-8").splitlines():
            cols = line.split()
            if len(cols) >= 2:
                freqs.append(float(cols[0]))
                dbs.append(float(cols[1]))

        # Find -3.0103 dB crossing by linear interpolation
        target_db = -3.0103
        for i in range(1, len(dbs)):
            if dbs[i - 1] >= target_db >= dbs[i]:
                t = (target_db - dbs[i - 1]) / (dbs[i] - dbs[i - 1])
                return freqs[i - 1] + t * (freqs[i] - freqs[i - 1])
        raise RuntimeError("Could not find -3 dB cutoff frequency in AC sweep")


def main() -> None:
    print("=== Step 0: Initialize R1=10k, C1=100nF in .esch2 ===")
    update_component_value_in_esch2(ESCH2_PATH, "R1", "10k")
    update_component_value_in_esch2(ESCH2_PATH, "C1", "100nF")

    print("\n=== Step 1: Parse .eprj3/.esch2 offline & run initial ngspice AC simulation ===")
    net1 = extract_schematic_netlist(ESCH2_PATH)
    for p in net1["parts"]:
        print(f"  Parsed {p['designator']} = {p['value']} | pins: {[(x['num'], x['net']) for x in p['pins']]}")
    fc_before = run_ngspice_ac(net1["parts"])
    target_fc = 1000.0
    err_before = (fc_before - target_fc) / target_fc * 100
    print(f"  Initial -3dB cutoff fc = {fc_before:.2f} Hz (Target: {target_fc:.1f} Hz, Error: {err_before:+.2f}%) -> FAIL")

    print("\n=== Step 2: Auto-tune R1 to nearest E24 standard resistor ===")
    c1_val = parse_engineering_value(next(p["value"] for p in net1["parts"] if p["designator"] == "C1"))
    r1_ideal = 1.0 / (2.0 * math.pi * target_fc * c1_val)
    r1_e24, r1_label = snap_e24(r1_ideal)
    print(f"  Ideal R1 = {r1_ideal:.2f} ohm -> Snapped E24 = {r1_label} ({r1_e24:g} ohm)")

    print("\n=== Step 3: Write tuned value back to .esch2 & re-simulate from disk ===")
    update_component_value_in_esch2(ESCH2_PATH, "R1", r1_label)
    net2 = extract_schematic_netlist(ESCH2_PATH)
    for p in net2["parts"]:
        print(f"  Re-parsed {p['designator']} = {p['value']}")
    fc_after = run_ngspice_ac(net2["parts"])
    err_after = (fc_after - target_fc) / target_fc * 100
    status = "PASS" if abs(err_after) <= 5.0 else "FAIL"
    print(f"  Tuned -3dB cutoff fc = {fc_after:.2f} Hz (Target: {target_fc:.1f} Hz, Error: {err_after:+.2f}%) -> {status}")

    print("\n=== Step 4: Verify updated .eprj3 opens cleanly in JLCEDA Pro headless CLI ===")
    eprj3_file = (PROJECT_DIR / "rc_filter_demo.eprj3").as_posix()
    op = json.loads(subprocess.run(
        [str(LCEDA_EXE), "open", "--path", eprj3_file, "--headless", "true"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
    ).stdout)
    sid = op.get("value", {}).get("sessionId")
    print("  CLI open:", op.get("ok"), "sessionId:", sid)
    if sid:
        try:
            code = (
                "const info = await eda.dmt_Project.getCurrentProjectInfo();"
                "const schs = await eda.dmt_Schematic.getAllSchematicsInfo();"
                "const comps = await eda.sch_SourcePrimitiveComponent.get({ projectId: info.uuid, schematicName: schs[0].name, pageName: schs[0].page[0].name });"
                "return { project: info.friendlyName || info.name, compsOk: comps.ok, count: comps.value ? comps.value.length : 0, sample: comps.value ? comps.value.slice(0, 3) : comps };"
            )
            inv = json.loads(subprocess.run(
                [str(LCEDA_EXE), "invoke", "--session", sid, "--code", code],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            ).stdout)
            print("  CLI readback:", json.dumps(inv, ensure_ascii=False)[:600])
        finally:
            subprocess.run(
                [str(LCEDA_EXE), "session", "close", "--session", sid, "--destroy"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            )


if __name__ == "__main__":
    main()
