"""Initialize a calculation workspace without overwriting existing material."""
import argparse
import json
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "assets" / "project_templates"
FILES = ("AGENTS.md", "research_context.md", "handoff.md", "tasks.json")
DIRS = ("01_sources", "02_models", "03_runs", "04_analysis", "05_archive")


def initialize(root: Path, dry_run: bool = False) -> dict:
    root = root.resolve()
    if root.exists() and not root.is_dir():
        raise ValueError("Project root is not a directory")
    plan = {"project": str(root), "dry_run": dry_run, "create": [], "preserve": []}
    for name in (*DIRS, *FILES):
        target = root / name
        if target.is_symlink() or (target.exists() and not target.resolve().is_relative_to(root)):
            raise ValueError(f"Unsafe linked target: {name}")
        if target.exists():
            if (name in DIRS and not target.is_dir()) or (name in FILES and not target.is_file()):
                raise ValueError(f"Existing target has wrong type: {name}")
            plan["preserve"].append(name)
        else:
            plan["create"].append(name)
    if not dry_run:
        root.mkdir(parents=True, exist_ok=True)
        for name in plan["create"]:
            target = root / name
            if name in DIRS:
                target.mkdir(exist_ok=False)
            else:
                with target.open("x", encoding="utf-8", newline="\n") as f:
                    f.write((TEMPLATES / name).read_text(encoding="utf-8"))
    return plan


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    try:
        print(json.dumps(initialize(a.project, a.dry_run), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        p.exit(1, f"Initialization failed: {exc}\n")
