#!/usr/bin/env python3
"""Launcher for the recovery verification demonstration scenarios.

The scenarios themselves live in ``backend/app/scenarios.py`` and run inside
the backend container, which is where the backup repository credentials and
the control plane database already are. Keeping them there means no
credential has to be handed to a host-side script.

    python scripts/scenarios.py --list
    python scripts/scenarios.py --scenario B
    python scripts/scenarios.py --all
    python scripts/scenarios.py --cleanup

Each invocation runs, from the repository root:

    docker compose exec backend python -m app.scenarios <args>

Pass --print-only to see the command without running it.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys

BASE = ["docker", "compose", "exec", "backend", "python", "-m", "app.scenarios"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=["A", "B", "C", "D"])
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument(
        "--print-only",
        action="store_true",
        help="print the docker command instead of running it",
    )
    args = parser.parse_args()

    forwarded: list[str] = []
    if args.list:
        forwarded.append("--list")
    elif args.cleanup:
        forwarded.append("--cleanup")
    elif args.all:
        forwarded.append("--all")
    elif args.scenario:
        forwarded += ["--scenario", args.scenario]
    else:
        parser.print_help()
        return 1

    command = BASE + forwarded
    printable = " ".join(command)

    if args.print_only:
        print(printable)
        return 0

    if shutil.which("docker") is None:
        print("docker is not on PATH. Run this instead, from the repository root:")
        print(f"    {printable}")
        return 2

    print(f"$ {printable}")
    # An argument list with shell=False: nothing here is interpolated into a
    # shell, and the only variable part is a fixed choice from argparse.
    return subprocess.run(command, shell=False, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
