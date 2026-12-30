"""Explicit PySCF/OpenMM adapters. Import solver packages only for authorized probe/run."""
import argparse
import csv
import json
import math
import os
import sys
from pathlib import Path

# Isolated Python (-I) intentionally does not include the script directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from job_manifest import sha256, relative_path
from manage_jobs import safe_path, file_record, read_json, now, path_conflict
from probe_env import opencl_inventory

ENGINES = {"pyscf", "openmm"}
_PLUGIN_DIR = None


def finite_number(value, name, minimum=None, strict=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name}: finite number required")
    if minimum is not None and (value <= minimum if strict else value < minimum):
        raise ValueError(f"{name}: value outside allowed range")
    return float(value)


def integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name}: integer >= {minimum} required")
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ValueError(f"{name}: boolean required")
    return value


def text(value, name):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{name}: nonempty string required")
    return value


def write_new_json(path, value):
    # Serialize before opening to avoid malformed partial records from NaN/Infinity.
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    with Path(path).open("x", encoding="utf-8", newline="\n") as f:
        f.write(encoded)


def configure_packages(roots=(), plugin_dir=None):
    global _PLUGIN_DIR
    normalized = []
    for value in roots:
        p = Path(value).resolve()
        if not p.is_dir():
            raise ValueError(f"Package root not found: {p}")
        normalized.append(str(p))
    sys.path[:0] = normalized
    if plugin_dir is not None:
        p = Path(plugin_dir).resolve()
        if not p.is_dir():
            raise ValueError(f"OpenMM plugin directory not found: {p}")
        _PLUGIN_DIR = p
        if str(p).isascii():
            os.environ["OPENMM_PLUGIN_DIR"] = str(p)
    return normalized


def doctor(engine):
    """Actual import and version, not a license or solve-readiness assertion."""
    if engine == "pyscf":
        import pyscf
        return {"engine": engine, "version": pyscf.__version__, "module_path": str(Path(pyscf.__file__).resolve()), "state": "import_verified", "compute_readiness": "not_tested"}
    if engine == "openmm":
        # Some Windows native wrappers cannot encode a non-ASCII absolute plugin path.
        # Use a relative ASCII plugin path during import only; restore the working directory.
        if os.name == "nt" and _PLUGIN_DIR is not None and not str(_PLUGIN_DIR).isascii():
            before = Path.cwd()
            old = os.environ.get("OPENMM_PLUGIN_DIR")
            try:
                os.chdir(_PLUGIN_DIR)
                os.environ["OPENMM_PLUGIN_DIR"] = "."
                import openmm
            finally:
                os.chdir(before)
                if old is None:
                    os.environ.pop("OPENMM_PLUGIN_DIR", None)
                else:
                    os.environ["OPENMM_PLUGIN_DIR"] = old
        else:
            import openmm
        platforms = [openmm.Platform.getPlatform(i).getName() for i in range(openmm.Platform.getNumPlatforms())]
        return {"engine": engine, "version": openmm.version.version, "module_path": str(Path(openmm.__file__).resolve()), "state": "import_verified", "compute_readiness": "not_tested", "platforms": platforms, "plugin_load_failures": list(openmm.Platform.getPluginLoadFailures()), "opencl_inventory": opencl_inventory() if "OpenCL" in platforms else None}
    raise ValueError("Unsupported engine")


def parse_xyz(path):
    """Strict, single-frame XYZ in Angstrom; charge and spin remain explicit in config."""
    import re
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    if len(lines) < 2:
        raise ValueError("XYZ header missing")
    count = int(lines[0].strip())
    if count <= 0 or len(lines) != count + 2:
        raise ValueError("XYZ atom count does not match single frame")
    atoms = []
    for line in lines[2:]:
        fields = line.split()
        if len(fields) != 4 or not re.fullmatch(r"[A-Za-z]{1,2}", fields[0]):
            raise ValueError("XYZ requires element x y z, no extra columns")
        xyz = [float(v) for v in fields[1:]]
        if not all(math.isfinite(v) for v in xyz):
            raise ValueError("XYZ contains nonfinite coordinate")
        atoms.append((fields[0].capitalize(), xyz))
    return atoms


def validate_config(cfg):
    """Pure format validation shared with task-plan generator; no solver import."""
    if not isinstance(cfg, dict) or type(cfg.get("schema_version")) is not int or cfg["schema_version"] != 1 or cfg.get("engine") not in ENGINES:
        raise ValueError("Expected schema_version 1 and supported engine")
    text(cfg.get("expected_version"), "expected_version")
    if cfg["expected_version"].casefold() == "unknown":
        raise ValueError("Verify actual engine version before building a task")
    integer(cfg.get("threads"), "threads", 1)
    if cfg["engine"] == "pyscf":
        if cfg.get("kind") != "single_point" or cfg.get("method") not in ("RHF", "UHF", "RKS", "UKS"):
            raise ValueError("PySCF adapter supports RHF/UHF/RKS/UKS single point only")
        basis = text(cfg.get("basis"), "basis")
        if any(x in basis for x in ("/", "\\", ":")):
            raise ValueError("Use a named basis; external basis files not supported by this adapter")
        if type(cfg.get("charge")) is not int:
            raise ValueError("Charge must be integer")
        spin = integer(cfg.get("spin_2s"), "spin_2s")
        if cfg["method"] in ("RHF", "RKS") and spin != 0:
            raise ValueError("Restricted closed-shell method requires spin_2s=0")
        if cfg["method"] in ("RKS", "UKS"):
            text(cfg.get("xc"), "xc")
            integer(cfg.get("grid_level"), "grid_level")
        elif cfg.get("xc") is not None:
            raise ValueError("Do not attach a DFT functional to an HF method")
        integer(cfg.get("memory_mib"), "memory_mib", 1)
        integer(cfg.get("max_cycle"), "max_cycle", 1)
        finite_number(cfg.get("conv_tol_hartree"), "conv_tol_hartree", 0, True)
        boolean(cfg.get("gradient"), "gradient")
        boolean(cfg.get("density_fit"), "density_fit")
        inputs = [cfg.get("structure_xyz")]
        outputs = [cfg.get("result_json")]
    else:
        if cfg.get("kind") != "md" or cfg.get("platform") not in ("Reference", "CPU", "CUDA", "OpenCL"):
            raise ValueError("OpenMM MD requires an explicit supported platform")
        props = cfg.get("platform_properties")
        if not isinstance(props, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in props.items()):
            raise ValueError("platform_properties must be a string map")
        if cfg["platform"] == "CPU" and props.get("Threads") != str(cfg["threads"]):
            raise ValueError("CPU OpenMM Threads must agree with requested threads")
        if cfg["platform"] in ("CUDA", "OpenCL"):
            import re
            if not re.fullmatch(r"[0-9]+", props.get("DeviceIndex", "")):
                raise ValueError("GPU adapter requires an explicit single DeviceIndex")
            if cfg["platform"] == "OpenCL" and not re.fullmatch(r"[0-9]+", props.get("OpenCLPlatformIndex", "")):
                raise ValueError("OpenCL requires explicit OpenCLPlatformIndex as well as DeviceIndex")
            text(cfg.get("expected_device_name"), "expected_device_name")
        integrator = cfg.get("integrator")
        if not isinstance(integrator, dict) or integrator.get("kind") not in ("verlet", "langevin_middle"):
            raise ValueError("Explicit verlet or langevin_middle integrator required")
        finite_number(integrator.get("dt_fs"), "dt_fs", 0, True)
        if integrator["kind"] == "langevin_middle":
            finite_number(integrator.get("temperature_k"), "temperature_k", 0, True)
            finite_number(integrator.get("friction_per_ps"), "friction_per_ps", 0, True)
            integer(integrator.get("seed"), "integrator.seed", 1)
        velocities = cfg.get("initialize_velocities")
        if not isinstance(velocities, dict):
            raise ValueError("Explicit temperature/seed for initial velocities required; no implicit resume")
        finite_number(velocities.get("temperature_k"), "initial temperature", 0)
        integer(velocities.get("seed"), "velocity seed", 1)
        steps = integer(cfg.get("steps"), "steps", 1)
        interval = integer(cfg.get("report_interval"), "report_interval", 1)
        if steps % interval:
            raise ValueError("steps must be divisible by report_interval for explicit frame count")
        boolean(cfg.get("wrap_positions"), "wrap_positions")
        outputs_object = cfg.get("outputs")
        if not isinstance(outputs_object, dict) or set(outputs_object) != {"result", "samples", "trajectory", "state", "checkpoint"}:
            raise ValueError("Specify exactly result, samples, trajectory, state and checkpoint output paths")
        inputs = [cfg.get("system_xml"), cfg.get("initial_pdb")]
        outputs = list(outputs_object.values())
    paths = inputs + outputs
    if not all(relative_path(p) for p in paths) or any(path_conflict(a, b) for i, a in enumerate(paths) for b in paths[i+1:]):
        raise ValueError("Unsafe or colliding adapter paths")
    return inputs, outputs


def checked_config(config_path, workdir):
    workdir = Path(workdir).resolve()
    config = safe_path(workdir, config_path)
    cfg = read_json(config)
    inputs, outputs = validate_config(cfg)
    if any(path_conflict(config_path, p) for p in inputs + outputs):
        raise ValueError("Config collides with adapter input or output")
    records = [file_record(config, config_path)] + [file_record(safe_path(workdir, name), name) for name in inputs]
    for name in outputs:
        path = safe_path(workdir, name)
        if path.exists():
            raise ValueError(f"Refuse to overwrite output: {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
    return cfg, records


def run_pyscf(cfg, root, record):
    import numpy as np
    from pyscf import gto, scf, dft, lib
    lib.num_threads(cfg["threads"])
    atoms = parse_xyz(safe_path(root, cfg["structure_xyz"]))
    mol = gto.M(atom=atoms, unit="Angstrom", charge=cfg["charge"], spin=cfg["spin_2s"], basis=cfg["basis"], max_memory=cfg["memory_mib"], verbose=4)
    method = cfg["method"]
    mf = {"RHF": scf.RHF, "UHF": scf.UHF, "RKS": dft.RKS, "UKS": dft.UKS}[method](mol)
    if method in ("RKS", "UKS"):
        mf.xc = cfg["xc"]
        mf.grids.level = cfg["grid_level"]
    if cfg["density_fit"]:
        mf = mf.density_fit()
    mf.max_cycle, mf.conv_tol, mf.max_memory = cfg["max_cycle"], cfg["conv_tol_hartree"], cfg["memory_mib"]
    mf.chkfile = None
    iterations = []
    def callback(env):
        step = {}
        for name in ("cycle", "e_tot", "norm_gorb", "norm_ddm"):
            value = env.get(name)
            if value is not None:
                try:
                    value = float(value)
                    if math.isfinite(value):
                        step[name] = int(value) if name == "cycle" else value
                except (TypeError, ValueError):
                    pass
        if step:
            iterations.append(step)
    mf.callback = callback
    energy = float(mf.kernel())
    record.update(atom_count=mol.natm, electrons=mol.nelectron, alpha_beta_electrons=list(mol.nelec), scf_converged=bool(mf.converged), energy_hartree=energy if math.isfinite(energy) else None, iterations=iterations, actual_threads=lib.num_threads())
    if mf.converged and math.isfinite(energy):
        if method in ("UHF", "UKS"):
            s2, multiplicity = mf.spin_square()
            record["spin_square"] = float(s2) if math.isfinite(float(s2)) else None
            record["effective_multiplicity"] = float(multiplicity) if math.isfinite(float(multiplicity)) else None
        if cfg["gradient"]:
            gradient = np.asarray(mf.nuc_grad_method().kernel(), dtype=float)
            if gradient.shape != (mol.natm, 3) or not np.all(np.isfinite(gradient)):
                raise ValueError("Invalid gradient")
            record["gradient_hartree_per_bohr"] = gradient.tolist()
            record["max_gradient_norm_hartree_per_bohr"] = float(np.linalg.norm(gradient, axis=1).max())
        record["completed"] = True
    else:
        record["error"] = "SCF did not converge or energy was nonfinite"
    return record


def run_openmm(cfg, root, record):
    import numpy as np
    import openmm as mm
    from openmm import app, unit
    system = mm.XmlSerializer.deserialize(safe_path(root, cfg["system_xml"]).read_text(encoding="utf-8"))
    if not isinstance(system, mm.System):
        raise ValueError("XML must serialize an OpenMM System")
    pdb = app.PDBFile(str(safe_path(root, cfg["initial_pdb"])))
    count = system.getNumParticles()
    if count <= 0 or count != pdb.topology.getNumAtoms():
        raise ValueError("Topology/System particle count mismatch")
    if any("Barostat" in type(system.getForce(i)).__name__ for i in range(system.getNumForces())):
        raise ValueError("Barostat/NPT not supported by this minimal adapter")
    periodic = system.usesPeriodicBoundaryConditions()
    if periodic and pdb.topology.getPeriodicBoxVectors() is None:
        raise ValueError("Periodic system requires explicit initial PDB cell")
    ini = cfg["integrator"]
    timestep = ini["dt_fs"] * unit.femtosecond
    if ini["kind"] == "verlet":
        integrator = mm.VerletIntegrator(timestep)
    else:
        integrator = mm.LangevinMiddleIntegrator(ini["temperature_k"] * unit.kelvin, ini["friction_per_ps"] / unit.picosecond, timestep)
        integrator.setRandomNumberSeed(ini["seed"])
    platform = mm.Platform.getPlatformByName(cfg["platform"])
    if cfg["platform"] == "OpenCL":
        detected = opencl_inventory()
        props = cfg["platform_properties"]
        matches = [d for p in detected.get("platforms", []) if p["index"] == int(props["OpenCLPlatformIndex"]) for d in p["devices"] if d["index"] == int(props["DeviceIndex"]) and str(d["name"]).casefold() == cfg["expected_device_name"].casefold()]
        if len(matches) != 1:
            raise ValueError("Current OpenCL index/name map does not match requested device; re-probe before Context creation")
    simulation = app.Simulation(pdb.topology, system, integrator, platform, cfg["platform_properties"])
    context = simulation.context
    actual = context.getPlatform().getName()
    if actual != cfg["platform"]:
        raise ValueError("Unexpected platform; no automatic CPU fallback")
    if periodic:
        context.setPeriodicBoxVectors(*pdb.topology.getPeriodicBoxVectors())
    positions = np.asarray(pdb.positions.value_in_unit(unit.nanometer))
    if positions.shape != (count, 3) or not np.all(np.isfinite(positions)):
        raise ValueError("Invalid initial coordinates")
    context.setPositions(pdb.positions)
    velocity = cfg["initialize_velocities"]
    context.setVelocitiesToTemperature(velocity["temperature_k"] * unit.kelvin, velocity["seed"])
    context.applyConstraints(integrator.getConstraintTolerance())
    if system.getNumConstraints():
        context.applyVelocityConstraints(integrator.getConstraintTolerance())
    properties = {}
    for name in platform.getPropertyNames():
        try:
            properties[name] = str(platform.getPropertyValue(context, name))
        except Exception:
            properties[name] = None
    record.update(actual_platform=actual, actual_platform_properties=properties, particle_count=count, periodic=bool(periodic), system_constraints=system.getNumConstraints(), force_types=[type(system.getForce(i)).__name__ for i in range(system.getNumForces())], requested_steps=cfg["steps"], report_interval=cfg["report_interval"])
    if cfg["platform"] in ("CUDA", "OpenCL") and str(properties.get("DeviceName", "")).casefold() != cfg["expected_device_name"].casefold():
        raise ValueError("Actual GPU device name differs from explicitly selected device; abort before sampling")
    paths = {key: safe_path(root, name) for key, name in cfg["outputs"].items()}
    frame_count = 0
    def read_sample():
        s = context.getState(getEnergy=True, getPositions=True, getVelocities=True, enforcePeriodicBox=cfg["wrap_positions"])
        arr = np.asarray(s.getPositions(asNumpy=True).value_in_unit(unit.nanometer))
        vel = np.asarray(s.getVelocities(asNumpy=True).value_in_unit(unit.nanometer / unit.picosecond))
        sample = [simulation.currentStep, s.getTime().value_in_unit(unit.picosecond), s.getPotentialEnergy().value_in_unit(unit.kilojoule_per_mole), s.getKineticEnergy().value_in_unit(unit.kilojoule_per_mole)]
        if arr.shape != (count, 3) or not np.all(np.isfinite(arr)) or not np.all(np.isfinite(vel)) or not all(math.isfinite(float(v)) for v in sample):
            raise ValueError("Nonfinite trajectory state or energy")
        return s, sample
    with paths["samples"].open("x", encoding="utf-8", newline="") as f, paths["trajectory"].open("xb") as dcd_file:
        writer = csv.writer(f)
        writer.writerow(["step", "time_ps", "potential_kj_mol", "kinetic_kj_mol"])
        state, sample = read_sample()
        writer.writerow(sample)
        dcd = app.DCDFile(dcd_file, pdb.topology, timestep, firstStep=cfg["report_interval"], interval=cfg["report_interval"])
        for _ in range(cfg["steps"] // cfg["report_interval"]):
            simulation.step(cfg["report_interval"])
            state, sample = read_sample()
            writer.writerow(sample)
            dcd.writeModel(state.getPositions(), periodicBoxVectors=state.getPeriodicBoxVectors() if periodic else None)
            frame_count += 1
            f.flush()
            dcd_file.flush()
    final = context.getState(getPositions=True, getVelocities=True, getParameters=True, getEnergy=True)
    state_text = mm.XmlSerializer.serialize(final)
    roundtrip = mm.XmlSerializer.deserialize(state_text)
    if len(roundtrip.getPositions()) != count:
        raise ValueError("Serialized final state failed particle-count round trip")
    with paths["state"].open("x", encoding="utf-8") as f:
        f.write(state_text)
    with paths["checkpoint"].open("xb") as f:
        f.write(context.createCheckpoint())
    record.update(completed=True, actual_steps=simulation.currentStep, trajectory_frames=frame_count, sample_rows=frame_count + 1, final_time_ps=float(sample[1]), final_potential_kj_mol=float(sample[2]), final_kinetic_kj_mol=float(sample[3]), state_xml_roundtrip_particles=count, checkpoint_reload_verified=False)
    record["artifacts"] = [file_record(path, cfg["outputs"][key]) for key, path in paths.items() if key != "result"]
    return record


def run_config(config_path, root, *, confirm=False):
    if not confirm:
        raise ValueError("Adapter execution needs explicit --confirm-run")
    root = Path(root).resolve()
    cfg, inputs = checked_config(config_path, root)
    result_path = safe_path(root, cfg["result_json"] if cfg["engine"] == "pyscf" else cfg["outputs"]["result"])
    record = {"schema_version": 1, "engine": cfg["engine"], "kind": cfg["kind"], "settings": cfg, "inputs": inputs, "started_at_utc": now(), "scientific_review": "not_reviewed", "completed": False, "worker_sha256": sha256(Path(__file__))}
    try:
        info = doctor(cfg["engine"])
        record["runtime"] = info
        if info["version"] != cfg["expected_version"]:
            raise ValueError(f"Engine version changed: expected {cfg['expected_version']}, actual {info['version']}")
        (run_pyscf if cfg["engine"] == "pyscf" else run_openmm)(cfg, root, record)
        for entry in inputs:
            if sha256(safe_path(root, entry["path"])) != entry["sha256"]:
                raise ValueError(f"Input changed during computation: {entry['path']}")
    except Exception as exc:
        record.update(completed=False, error=f"{type(exc).__name__}: {exc}")
    record["ended_at_utc"] = now()
    write_new_json(result_path, record)
    return record


def make_neutral_example(engine, root):
    """Generate new neutral, nonresearch inputs; never use user models."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    info = doctor(engine)
    if engine == "pyscf":
        (root / "h2.xyz").write_text("2\nH2 neutral test, Angstrom\nH 0 0 0\nH 0 0 0.74\n", encoding="utf-8")
        cfg = {"schema_version": 1, "engine": engine, "expected_version": info["version"], "kind": "single_point", "structure_xyz": "h2.xyz", "method": "RKS", "xc": "pbe", "basis": "sto-3g", "charge": 0, "spin_2s": 0, "grid_level": 1, "threads": 1, "memory_mib": 256, "max_cycle": 50, "conv_tol_hartree": 1e-9, "density_fit": False, "gradient": True, "result_json": "result.json"}
    else:
        import openmm as mm
        from openmm import app, unit
        # A standard isolated water monomer; not a bulk-water or production MD validation.
        topology = app.Topology()
        chain = topology.addChain()
        residue = topology.addResidue("HOH", chain)
        oxygen = topology.addAtom("O", app.element.oxygen, residue)
        h1 = topology.addAtom("H1", app.element.hydrogen, residue)
        h2 = topology.addAtom("H2", app.element.hydrogen, residue)
        topology.addBond(oxygen, h1)
        topology.addBond(oxygen, h2)
        positions = [mm.Vec3(0, 0, 0), mm.Vec3(0.09572, 0, 0), mm.Vec3(-0.0239987, 0.0926627, 0)] * unit.nanometer
        ff = app.ForceField("tip3p.xml")
        system = ff.createSystem(topology, nonbondedMethod=app.NoCutoff, constraints=None, rigidWater=False)
        with (root / "water.pdb").open("x", encoding="utf-8") as f:
            app.PDBFile.writeFile(topology, positions, f)
        with (root / "system.xml").open("x", encoding="utf-8") as f:
            f.write(mm.XmlSerializer.serialize(system))
        cfg = {"schema_version": 1, "engine": engine, "expected_version": info["version"], "kind": "md", "system_xml": "system.xml", "initial_pdb": "water.pdb", "platform": "Reference", "platform_properties": {}, "threads": 1, "integrator": {"kind": "verlet", "dt_fs": 0.5}, "initialize_velocities": {"temperature_k": 100, "seed": 42}, "steps": 20, "report_interval": 5, "wrap_positions": False, "outputs": {"result": "result.json", "samples": "samples.csv", "trajectory": "trajectory.dcd", "state": "final_state.xml", "checkpoint": "final.chk"}}
    write_new_json(root / "config.json", cfg)
    return cfg


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("doctor", "make-neutral", "smoke", "run"))
    p.add_argument("--engine", choices=sorted(ENGINES))
    p.add_argument("--package-root", action="append", default=[])
    p.add_argument("--openmm-plugin-dir")
    p.add_argument("--work-dir", type=Path, default=Path.cwd())
    p.add_argument("--config", default="config.json")
    p.add_argument("--worker-sha256")
    p.add_argument("--confirm-test", action="store_true")
    p.add_argument("--confirm-run", action="store_true")
    a = p.parse_args()
    try:
        if a.worker_sha256 and a.worker_sha256 != sha256(Path(__file__)):
            raise ValueError("Adapter worker version changed after planning")
        configure_packages(a.package_root, a.openmm_plugin_dir)
        if a.action == "doctor":
            result = doctor(a.engine)
        elif a.action in ("make-neutral", "smoke"):
            if not a.confirm_test or a.engine not in ENGINES:
                raise ValueError("Neutral example requires explicit engine and --confirm-test")
            result = make_neutral_example(a.engine, a.work_dir)
            if a.action == "smoke":
                result = run_config("config.json", a.work_dir, confirm=True)
        else:
            result = run_config(a.config, a.work_dir, confirm=a.confirm_run)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
        return 2 if "completed" in result and not result["completed"] else 0
    except Exception as exc:
        print(f"Adapter failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
