"""Validate publishable artifacts and their installed behavior in fresh environments."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.14.7"
CONSUMER_CHECK = """
import importlib, importlib.metadata as m, json, pathlib, sys, urllib.parse
name, version, artifact, expected_plugins = sys.argv[1:]
assert m.version(name) == version
distribution = m.distribution(name)
direct = json.loads(distribution.read_text('direct_url.json') or '{}')
url = urllib.parse.urlsplit(direct['url'])
assert url.scheme == 'file' and pathlib.Path(urllib.parse.unquote(url.path)).samefile(artifact)
assert not direct.get('dir_info', {}).get('editable', False)
module = importlib.import_module(name.replace('-', '_'))
location = pathlib.Path(module.__file__).resolve()
assert location.is_relative_to(pathlib.Path(sys.prefix).resolve())
entries = distribution.entry_points.select(group="toolframe.plugins")
expected = json.loads(expected_plugins)
installed = {entry.name: entry.value for entry in entries}
assert expected and installed == expected, (expected, installed)
for entry in entries:
    entry.load()
print(json.dumps({'name': name, 'version': version, 'module': str(location),
                  'entry_points': len(distribution.entry_points)}))
"""
SDK_CHECK = """
import hashlib, importlib.metadata, json, pathlib, sys, urllib.parse
directory = pathlib.Path(sys.argv[1])
selected = json.loads((directory / "selection.json").read_text())["packages"]["toolframe-sdk"]
sdk = importlib.metadata.distribution("toolframe-sdk")
origin = urllib.parse.urlsplit(json.loads(sdk.read_text("direct_url.json"))["url"])
wheel = pathlib.Path(urllib.parse.unquote(origin.path))
assert origin.scheme == "file" and wheel.samefile(directory / "wheels" / wheel.name)
assert sdk.version == selected["version"]
with wheel.open("rb") as archive:
    digest = hashlib.file_digest(archive, "sha256").hexdigest()
assert any(f["filename"] == wheel.name and f["sha256"] == digest for f in selected["files"])
print(json.dumps({"name": "toolframe-sdk", "version": sdk.version, "sha256": digest}))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--output", type=Path, help="Build and validate both distributions"
    )
    mode.add_argument(
        "--check-wheel",
        type=Path,
        metavar="DIRECTORY",
        help="Verify the previously built wheel in a fresh consumer environment",
    )
    parser.add_argument(
        "--skip-lint", action="store_true", help="Ruff is covered by the calling CI"
    )
    parser.add_argument("--wheelhouse", action="append", type=Path, default=[])
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--resolve-selection",
        type=Path,
        help="Save the candidate's stable PyPI dependencies",
    )
    selection.add_argument(
        "--selection", type=Path, help="Reuse a verified dependency selection"
    )
    parser.add_argument("--release-ref", default="")
    args = parser.parse_args()
    document = tomllib.loads((ROOT / "pyproject.toml").read_text())
    project = document["project"]
    if args.release_ref and args.release_ref != f"refs/tags/v{project['version']}":
        parser.error(f"Release requires refs/tags/v{project['version']}")
    links = [
        part
        for path in args.wheelhouse
        for part in ("--find-links", str(path.resolve()))
    ]
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {"VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "UV_PROJECT_ENVIRONMENT"}
    }
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    with tempfile.TemporaryDirectory(prefix=f"{project['name']}-release-") as temporary:
        work = Path(temporary)

        def run(*command, cwd=ROOT):
            command = list(map(str, command))
            print("+ " + " ".join(command), flush=True)
            subprocess.run(command, cwd=cwd, env=env, check=True)

        def environment(name):
            path = work / name
            run("uv", "venv", "--python", PYTHON, path)
            return path / "bin/python"

        directory = args.resolve_selection or args.selection
        if directory:
            directory = directory.resolve()

        def use_selection(wheel):
            if directory is None:
                return
            helper = ROOT / "scripts" / "pypi_selection.py"
            if args.resolve_selection:
                run(
                    sys.executable,
                    helper,
                    "resolve",
                    "--output",
                    directory,
                    "--candidate-wheel",
                    wheel,
                )
            constraints = work / "pypi-wheel-constraints.txt"
            run(
                sys.executable,
                helper,
                "verify",
                "--directory",
                directory,
                "--candidate-wheel",
                wheel,
                "--wheel-constraints",
                constraints,
            )
            links.extend(["--constraint", constraints])

        def check_environment(python):
            run("uv", "pip", "check", "--python", python)
            if directory:
                run(python, "-I", "-c", SDK_CHECK, directory)

        def check_consumer(name, artifact):
            python = environment(name)
            run(
                "uv",
                "pip",
                "install",
                "--python",
                python,
                "--no-sources",
                *links,
                artifact,
            )
            check_environment(python)
            run(
                python,
                "-I",
                "-c",
                CONSUMER_CHECK,
                project["name"],
                project["version"],
                artifact,
                json.dumps(project["entry-points"]["toolframe.plugins"]),
                cwd=work,
            )

        if args.check_wheel:
            wheels = list(args.check_wheel.resolve().glob("*.whl"))
            if len(wheels) != 1:
                parser.error(
                    "--check-wheel requires a directory containing exactly one wheel"
                )
            use_selection(wheels[0])
            check_consumer("wheel-consumer", wheels[0])
            return

        output = args.output.resolve()
        if output.exists() and any(output.iterdir()):
            parser.error("--output must be absent or empty")
        dist = work / "dist"
        run("uv", "build", "--no-sources", "--python", PYTHON, "--out-dir", dist, ROOT)
        (wheel,) = dist.glob("*.whl")
        (sdist,) = dist.glob("*.tar.gz")
        use_selection(wheel)
        with zipfile.ZipFile(wheel) as bundle:
            names = bundle.namelist()
            metadata = BytesParser().parsebytes(
                bundle.read(next(n for n in names if n.endswith(".dist-info/METADATA")))
            )
            assert metadata["Name"] == project["name"]
            assert metadata["Version"] == project["version"]
            assert metadata["License-Expression"] == project["license"]
            assert "byfb" in metadata["Author-email"]
            assert len(metadata.get_all("Project-URL", [])) >= 3
            for name in project["license-files"]:
                assert (
                    bundle.read(
                        next(n for n in names if n.endswith("/licenses/" + name))
                    )
                    == (ROOT / name).read_bytes()
                )
        with tarfile.open(sdist) as bundle:
            source_names = bundle.getnames()
        forbidden = {".git", ".local", ".issues", ".worktrees", ".venv", "__pycache__"}
        assert not any(
            forbidden.intersection(Path(name).parts) for name in names + source_names
        )
        run(
            "uv",
            "tool",
            "run",
            "--python",
            PYTHON,
            "--from",
            "twine==7.0.0",
            "twine",
            "check",
            "--strict",
            wheel,
            sdist,
        )

        extras = sorted(project.get("optional-dependencies", {}))
        requirement = str(wheel) + ("[" + ",".join(extras) + "]" if extras else "")
        groups = document.get("dependency-groups", {})
        development = [*groups.get("dev", []), *groups.get("integration", [])]
        assert all(isinstance(item, str) for item in development)
        python = environment("tests")
        run(
            "uv",
            "pip",
            "install",
            "--python",
            python,
            "--no-sources",
            *links,
            requirement,
            *development,
        )
        check_environment(python)
        if not args.skip_lint:
            run(python, "-I", "-m", "ruff", "check", "src", "tests", "scripts")
        run(
            python,
            "-I",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
        )

        check_consumer("wheel-consumer", wheel)
        check_consumer("sdist-consumer", sdist)
        output.mkdir(parents=True, exist_ok=True)
        hashes = {}
        for artifact in (wheel, sdist):
            hashes[artifact.name] = hashlib.sha256(artifact.read_bytes()).hexdigest()
            shutil.copy2(artifact, output / artifact.name)
        if args.resolve_selection:
            (directory / "distributions.sha256").write_text(
                "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
            )
        print(
            json.dumps(
                {
                    "package": project["name"],
                    "version": project["version"],
                    "passed": True,
                    "sha256": hashes,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
