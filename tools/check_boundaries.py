# tools/check_boundaries.py
"""The three module borders of pyproject.toml, checked with the standard library only.

Use it when `lint-imports` cannot run (for example Windows Application Control blocks its Rust DLL):

  python tools/check_boundaries.py

It reads every .py file under hotel_booking/ and looks at the modules each one imports directly.
(import-linter also follows indirect imports; for this small project the direct check is the same.)
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "hotel_booking"

CONTRACTS = [
    ("Reservations uses only the public contracts of other modules",
     [f"{PACKAGE}.reservations"],
     [f"{PACKAGE}.rooms.internal", f"{PACKAGE}.payments.internal", f"{PACKAGE}.notifications.internal"]),
    ("Rooms does not depend on any other module",
     [f"{PACKAGE}.rooms"],
     [f"{PACKAGE}.reservations", f"{PACKAGE}.payments", f"{PACKAGE}.notifications"]),
    ("Payments and Notifications do not depend on Reservations",
     [f"{PACKAGE}.payments", f"{PACKAGE}.notifications"],
     [f"{PACKAGE}.reservations"]),
]


def module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports_of(path: Path, current: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)  # "from pkg import submodule"
    return found


def inside(name: str, package: str) -> bool:
    return name == package or name.startswith(package + ".")


def main() -> int:
    files = {module_name(p): p for p in (ROOT / PACKAGE).rglob("*.py")}
    broken = 0
    for title, sources, forbidden in CONTRACTS:
        problems = []
        for module, path in files.items():
            if not any(inside(module, source) for source in sources):
                continue
            for imported in sorted(imports_of(path, module)):
                if any(inside(imported, bad) for bad in forbidden):
                    problems.append(f"    {module} imports {imported}")
        print(f"{'BROKEN' if problems else 'KEPT  '}  {title}")
        for line in problems:
            print(line)
        broken += bool(problems)
    print(f"\nContracts: {len(CONTRACTS) - broken} kept, {broken} broken.")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
