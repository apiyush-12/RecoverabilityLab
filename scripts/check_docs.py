"""Documentation consistency check. Docker-independent; reads files only.

Run from the repository root:

    python scripts/check_docs.py

Checks, across README.md, PROJECT_CONTEXT.md and docs/*.md:

* every ``python -m <cli> <subcommand>`` names a subcommand the CLI defines;
* every ``scripts/<name>.py`` exists;
* every relative Markdown link points at an existing file.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLIS = {
    "research.cli": ROOT / "research" / "cli.py",
    "app.ml.cli": ROOT / "backend" / "app" / "ml" / "cli.py",
    "app.scheduling.cli": ROOT / "backend" / "app" / "scheduling" / "cli.py",
    "app.experiments": ROOT / "backend" / "app" / "experiments.py",
}
COMMAND = re.compile(r"python -m (research\.cli|app\.ml\.cli|app\.scheduling\.cli|app\.experiments)\s+([a-z][a-z-]*)")
SCRIPT = re.compile(r"scripts[/\\]([A-Za-z0-9_]+\.py)")
LINK = re.compile(r"\]\(([^)#\s]+)(#[^)]*)?\)")


def subcommands(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    found = set(re.findall(r"add_parser\(\s*\"([a-z][a-z-]*)\"", text))
    found |= set(re.findall(r"\(\"([a-z][a-z-]*)\", cmd_", text))
    return found


def main() -> int:
    known = {name: subcommands(path) for name, path in CLIS.items()}
    documents = [ROOT / "README.md", ROOT / "PROJECT_CONTEXT.md", *sorted((ROOT / "docs").glob("*.md"))]
    problems: list[str] = []
    checked = 0
    for document in documents:
        text = document.read_text(encoding="utf-8")
        for cli, sub in COMMAND.findall(text):
            checked += 1
            if sub not in known[cli]:
                problems.append(f"{document.name}: '{cli} {sub}' is not a defined subcommand")
        for script in SCRIPT.findall(text):
            checked += 1
            if not (ROOT / "scripts" / script).is_file():
                problems.append(f"{document.name}: scripts/{script} does not exist")
        for target, _anchor in LINK.findall(text):
            if re.match(r"^[a-z]+:", target):
                continue
            checked += 1
            if not (document.parent / target).resolve().exists():
                problems.append(f"{document.name}: link target {target} does not exist")
    for problem in problems:
        print("FAIL", problem)
    print(f"{checked} references checked, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
