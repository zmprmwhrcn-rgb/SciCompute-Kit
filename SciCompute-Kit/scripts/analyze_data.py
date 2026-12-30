"""Small, solver-independent energy, XYZ distance and CSV-series analyses."""
import argparse
import csv
import json
import math
import re
import statistics
from pathlib import Path

from job_manifest import sha256
from manage_jobs import read_json
from engine_worker import write_new_json

# Energy per particle to molar energy; rounded conversion constants.
EV_TO_KJ_MOL = 96.4853321233
HARTREE_TO_EV = 27.211386245988
TO_EV = {"hartree": HARTREE_TO_EV, "eV": 1.0, "kJ/mol": 1 / EV_TO_KJ_MOL}


def number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name}: expected finite number")
    try:
        v = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{name}: expected finite number") from None
    if not math.isfinite(v):
        raise ValueError(f"{name}: expected finite number")
    return v


def description(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}: explicit description required")
    return value


def summary(values):
    if not values:
        raise ValueError("No values selected")
    return {"count": len(values), "mean": statistics.mean(values),
            "sample_sd": statistics.stdev(values) if len(values) > 1 else None,
            "min": min(values), "max": max(values)}


def energy(path):
    """One common input unit, signed coefficients, explicit theory/reference/source."""
    spec = read_json(path)
    if not isinstance(spec, dict) or spec.get("unit") not in TO_EV:
        raise ValueError("Energy input unit must be hartree, eV or kJ/mol")
    unit = spec["unit"]
    method = description(spec.get("method"), "method")
    reference = description(spec.get("reference"), "reference")
    terms = spec.get("terms")
    if not isinstance(terms, list) or len(terms) < 2:
        raise ValueError("At least two energy terms required")
    checked, labels = [], set()
    for term in terms:
        if not isinstance(term, dict):
            raise ValueError("Energy term must be an object")
        label = description(term.get("label"), "label")
        if label in labels:
            raise ValueError("Duplicate term label")
        labels.add(label)
        coeff = number(term.get("coefficient"), "coefficient")
        if coeff == 0:
            raise ValueError("Zero coefficient")
        checked.append({"label": label, "coefficient": coeff,
                        "energy": number(term.get("energy"), "energy"),
                        "source": description(term.get("source"), "source")})
    if not any(t["coefficient"] > 0 for t in checked) or not any(t["coefficient"] < 0 for t in checked):
        raise ValueError("Energy difference needs positive and negative coefficients")
    delta = math.fsum(t["coefficient"] * t["energy"] for t in checked)
    ev = delta * TO_EV[unit]
    return {"analysis": "energy_difference", "input_unit": unit, "method": method,
            "reference": reference, "terms": checked,
            "difference": {"hartree": ev / HARTREE_TO_EV, "eV": ev, "kJ/mol": ev * EV_TO_KJ_MOL},
            "limitations": ["Signed sum only; comparability, stoichiometry, charge/spin, solvation, reference geometry and corrections must be checked by the researcher.",
                            "Electronic energy is not automatically Gibbs free energy. A negative adsorption energy is meaningful only for the explicitly defined reference/sign convention."]}


def xyz_frames(path):
    """Read ordinary XYZ (one or more frames), same element order, no extra columns."""
    elements = None
    with Path(path).open(encoding="utf-8-sig") as stream:
        while True:
            first = stream.readline()
            if not first:
                break
            if not first.strip():
                continue
            try:
                count = int(first)
            except ValueError:
                raise ValueError("Invalid XYZ atom count") from None
            if count <= 0 or not stream.readline():
                raise ValueError("Incomplete XYZ header")
            frame = []
            for _ in range(count):
                fields = stream.readline().split()
                if len(fields) != 4 or not re.fullmatch(r"[A-Za-z]{1,2}", fields[0]):
                    raise ValueError("XYZ requires element x y z and complete frames")
                frame.append((fields[0].capitalize(), [number(x, "coordinate") for x in fields[1:]]))
            current = [atom[0] for atom in frame]
            if elements is None:
                elements = current
            elif current != elements:
                raise ValueError("XYZ atom count/element order changed between frames")
            yield frame


def distance(path, atoms, unit, box=None, direct=False):
    if unit not in ("angstrom", "nm"):
        raise ValueError("Coordinate unit must be angstrom or nm")
    i, j = atoms
    if min(i, j) < 1 or i == j:
        raise ValueError("Choose two distinct one-based atom indexes")
    if (box is None) == (not direct):
        raise ValueError("Choose exactly one boundary mode: direct or fixed orthorhombic box")
    if box is not None:
        box = [number(x, "box length") for x in box]
        if len(box) != 3 or any(x <= 0 for x in box):
            raise ValueError("Box must contain three positive lengths in coordinate units")
    rows = []
    labels = None
    for frame_index, frame in enumerate(xyz_frames(path), 1):
        if max(i, j) > len(frame):
            raise ValueError("Atom index out of range")
        a, b = frame[i-1], frame[j-1]
        labels = [a[0], b[0]]
        displacement = [x-y for x,y in zip(a[1], b[1])]
        if box is not None:
            displacement = [d-l*round(d/l) for d,l in zip(displacement, box)]
        rows.append({"frame": frame_index, "distance": math.hypot(*displacement)})
    return {"analysis": "pair_distance", "atoms_one_based": [i,j], "elements": labels,
            "distance_unit": unit, "boundary": "direct_no_PBC" if direct else "fixed_orthorhombic_minimum_image",
            "box": box, "frames": rows, "statistics": summary([r["distance"] for r in rows]),
            "limitations": ["XYZ does not prove atom identity across frames; verify mapping and units.",
                            "No implicit time axis. For variable/triclinic cells or native binary trajectories use an appropriate trajectory library; fixed-box assumption must be verified."]}


def series(path, column, unit, time_column=None, time_unit=None, from_time=None):
    description(unit, "value unit")
    if (time_column is None) != (time_unit is None):
        raise ValueError("Provide both time column and time unit, or neither")
    if from_time is not None:
        from_time = number(from_time, "time cutoff")
        if time_column is None:
            raise ValueError("A time cutoff requires an explicit time column and unit")
    selected, times = [], []
    last_time, total = None, 0
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames
        if not headers or len(set(headers)) != len(headers) or column not in headers or (time_column and time_column not in headers):
            raise ValueError("Missing or ambiguous CSV column")
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("Malformed CSV row")
            value = number(row[column], column)
            time = number(row[time_column], time_column) if time_column else None
            if time is not None:
                if last_time is not None and time <= last_time:
                    raise ValueError("Time axis must be strictly increasing")
                last_time = time
            total += 1
            if from_time is None or time >= from_time:
                selected.append(value)
                if time is not None:
                    times.append(time)
    return {"analysis": "series_statistics", "column": column, "unit": unit,
            "time_column": time_column, "time_unit": time_unit, "from_time_inclusive": from_time,
            "input_rows": total, "discarded_rows": total - len(selected),
            "selected_time_range": [times[0], times[-1]] if times else None,
            "statistics": summary(selected),
            "limitations": ["Unweighted descriptive statistics of selected samples. Sample SD is not uncertainty of the mean.",
                            "No automatic equilibration, autocorrelation, effective sample size or convergence assessment; irregular sampling may require time-weighting."]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    e = sub.add_parser("energy")
    e.add_argument("--input", type=Path, required=True)
    d = sub.add_parser("distance")
    d.add_argument("--input", type=Path, required=True)
    d.add_argument("--atoms", type=int, nargs=2, required=True)
    d.add_argument("--unit", choices=("angstrom", "nm"), required=True)
    mode = d.add_mutually_exclusive_group(required=True)
    mode.add_argument("--direct", action="store_true")
    mode.add_argument("--box", type=float, nargs=3)
    s = sub.add_parser("series")
    s.add_argument("--input", type=Path, required=True)
    s.add_argument("--column", required=True)
    s.add_argument("--unit", required=True)
    s.add_argument("--time-column")
    s.add_argument("--time-unit")
    s.add_argument("--from-time", type=float)
    for parser in (e,d,s):
        parser.add_argument("--output", type=Path, help="Optional new JSON report (no overwrite)")
    a = p.parse_args()
    try:
        digest = sha256(a.input)
        if a.action == "energy":
            result = energy(a.input)
        elif a.action == "distance":
            result = distance(a.input, a.atoms, a.unit, box=a.box, direct=a.direct)
        else:
            result = series(a.input, a.column, a.unit, a.time_column, a.time_unit, a.from_time)
        if sha256(a.input) != digest:
            raise ValueError("Input changed during analysis")
        result.update(schema_version=1, input_path=str(a.input), input_sha256=digest,
                      scientific_review="not_reviewed")
        if a.output:
            write_new_json(a.output, result)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    except (OSError, ValueError, TypeError, OverflowError, KeyError) as exc:
        p.exit(1, f"Analysis refused: {exc}\n")


if __name__ == "__main__":
    main()
