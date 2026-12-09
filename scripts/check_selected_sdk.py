"""Run the SDK compatibility driver with the exact published wheel selected for this host."""

import argparse
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from packaging.requirements import Requirement


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("minimum", "latest"), required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--driver", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resolve", action="store_true")
    args = parser.parse_args()
    directory = args.selection.resolve()
    wheel = args.wheel.resolve()
    resolver = Path(__file__).with_name("pypi_selection.py")

    if args.resolve:
        command = [
            sys.executable,
            resolver,
            "resolve",
            "--output",
            directory,
            "--candidate-wheel",
            wheel,
        ]
        if args.mode == "minimum":
            project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
            sdk_requirement = runpy.run_path(str(args.driver))["sdk_requirement"]
            _, floor = sdk_requirement(project)
            command.extend(["--requirement", f"toolframe-sdk=={floor}"])
        subprocess.run(command, check=True)

    with tempfile.TemporaryDirectory() as temp:
        constraints = Path(temp) / "wheel-constraints.txt"
        subprocess.run(
            [
                sys.executable,
                resolver,
                "verify",
                "--directory",
                directory,
                "--candidate-wheel",
                wheel,
                "--wheel-constraints",
                constraints,
            ],
            check=True,
        )
        selected = {}
        for line in constraints.read_text().splitlines():
            requirement = Requirement(line)
            selected[requirement.name] = Path(unquote(urlsplit(requirement.url).path))
        sdk = selected.pop("toolframe-sdk")
        command = [
            sys.executable,
            args.driver,
            "--project",
            ".",
            "--mode",
            args.mode,
            "--wheel",
            wheel,
            "--sdk-wheel",
            sdk,
            "--output",
            args.output,
        ]
        for dependency in selected.values():
            command.extend(["--dependency-wheel", dependency])
        subprocess.run(
            command, check=True, env={**os.environ, "UV_CONSTRAINT": str(constraints)}
        )
    shutil.copyfile(directory / "selection.json", args.output / "selection.json")


if __name__ == "__main__":
    main()
