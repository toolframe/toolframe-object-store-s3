# /// script
# requires-python = ">=3.14"
# dependencies = ["httpx>=0.28,<1", "psutil>=7,<8"]
# ///
"""Verify independent AWS identities through installed Toolframe plugin workers."""

import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from hashlib import sha256
from pathlib import Path

import httpx
import psutil
from loopback_s3 import (
    APP_ID,
    BILLING_BUCKET,
    MEDIA_BUCKET,
    SOURCE,
    Identity,
    loopback_s3,
)

S3 = "object-store-s3"
BILLING = "billing-export"
MANAGEMENT = "/_toolframe/v1"


def scope(plugin, settings):
    prefix = "TOOLFRAME_PLUGIN__" + plugin.upper().replace("-", "_") + "__"
    return {prefix + key: value for key, value in settings.items()}


def prepare(root, args, env):
    def uv(*command):
        subprocess.run(
            ["uv", "--no-config", "--quiet", *command], cwd=root, env=env, check=True
        )

    wheels = {}
    print("Wheel SHA-256", flush=True)
    for name, source in (
        ("core", args.core),
        ("sdk", args.sdk),
        (S3, args.s3),
        (BILLING, Path(__file__).parent / "billing_export"),
    ):
        wheel = source.resolve()
        if wheel.is_dir():
            destination = root / name
            uv("build", "--wheel", "--no-sources", "--out-dir", destination, wheel)
            (wheel,) = destination.glob("*.whl")
        elif not wheel.is_file() or wheel.suffix != ".whl":
            raise ValueError(f"Expected a wheel or a Python project at {wheel}")
        wheels[name] = wheel
        print(f"{sha256(wheel.read_bytes()).hexdigest()}  {wheel.name}", flush=True)
    core = root / "core-env"
    python = core / "bin/python"
    uv("venv", "--python", sys.executable, core)
    uv("pip", "install", "--python", python, wheels["core"], wheels["sdk"])
    # Core syncs pylock.toml by wheel URL. Prime those cache entries too.
    requirements = root / "requirements.in"
    requirements.write_text(
        "\n".join(wheels[name].as_uri() for name in ("sdk", S3, BILLING))
    )
    lock = root / "pylock.toml"
    uv("pip", "compile", "--python", python, "-o", lock, requirements)
    uv("pip", "sync", "--python", python, "--target", root / "warm-cache", lock)
    return core / "bin/toolframe-core", wheels


def write_composition(home, wheels, url):
    parts = [
        f"""
required_capabilities = ["plugin:{S3}", "plugin:{BILLING}"]

[application]
id = "{APP_ID}"
host = "127.0.0.1"
port = 0

[packages]
offline = true

[logging]
level = "INFO"
worker_output = true

[logging.file]
enabled = true
"""
    ]
    for name in (S3, BILLING):
        parts.append(f"""
[plugins.{name}]
source = {json.dumps(str(wheels[name]))}
enabled = true

[plugins.{name}.config]
bucket = "toml-default"
endpoint_url = "{url}"
""")
    (home / "toolframe.toml").write_text("".join(parts))


def assert_private(data, markers, location):
    if any(marker in data for marker in markers):
        raise AssertionError(f"Private AWS value found in {location}")


def scan_home(home, markers):
    # Package archives, installed site-packages and bundled skills contain static docs.
    exclude = {
        home / ".agents",
        home / ".toolframe/artifacts",
        home / ".toolframe/environments",
    }
    locks = (home / ".toolframe/environments").glob("*/pylock.toml")
    for root, dirs, files in home.walk():
        dirs[:] = [name for name in dirs if root / name not in exclude]
        for name in files:
            path = root / name
            if path.is_file() and not path.is_symlink():
                assert_private(path.read_bytes(), markers, path.relative_to(home))
    for path in locks:
        assert_private(path.read_bytes(), markers, "worker dependency lock")
    for name in ("data/core.sqlite", ".toolframe/logs/toolframe.log", "toolframe.lock"):
        if not (home / name).stat().st_size:
            raise AssertionError(f"Missing application evidence in {name}")
    config = tomllib.loads((home / "toolframe.toml").read_text())
    for name in (S3, BILLING):
        if config["plugins"][name]["config"]["bucket"] != "toml-default":
            raise AssertionError(f"{name} persisted a deployment override in TOML")


@dataclass(repr=False)
class Application:
    core: Path
    home: Path
    wheels: dict[str, Path]
    environment: dict[str, str]
    markers: list[bytes]

    def request(self, route, *, post=False):
        endpoint = json.loads((self.home / ".toolframe/endpoint.json").read_text())
        if endpoint["host"] != "127.0.0.1" or not endpoint["port"]:
            raise ConnectionError("Waiting for the loopback application port")
        origin = f"http://127.0.0.1:{endpoint['port']}"
        headers = {"Origin": origin, "Content-Type": "application/json"}
        if route.startswith(MANAGEMENT):
            token = (self.home / ".toolframe/management.token").read_text().strip()
            headers["Authorization"] = "Bearer " + token
        response = httpx.request(
            "POST" if post else "GET",
            origin + route,
            headers=headers,
            json={} if post else None,
            trust_env=False,
            timeout=15,
        )
        assert_private(response.content, self.markers, route)
        return response.status_code, response.json()

    def startup(self, process):
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Core exited during startup ({process.returncode})")
            try:
                code, status = self.request(MANAGEMENT + "/status")
            except FileNotFoundError, ConnectionError, httpx.ConnectError:
                time.sleep(0.1)
                continue
            if code != 200 or status["pid"] != process.pid:
                raise RuntimeError("Unexpected Core status endpoint")
            ops = status["operations"]
            if (
                ops
                and ops[0]["kind"] == "apply"
                and ops[0]["status"] not in {"running", "queued"}
            ):
                return status, ops[0]
            time.sleep(0.1)
        raise TimeoutError("Core did not finish its startup apply within 180 seconds")

    @contextmanager
    def serve(self, private):
        # Each restart selects a new port. Only this disposable home is touched.
        (self.home / ".toolframe/endpoint.json").unlink(missing_ok=True)
        env = {
            **self.environment,
            **scope(S3, private[S3]),
            **scope(BILLING, private[BILLING]),
        }
        with (self.home / "console.log").open("ab") as log:
            process = subprocess.Popen(
                [self.core, "--home", self.home, "serve"],
                cwd=self.home,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                yield self.startup(process)
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=35)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise
                if process.returncode and sys.exception() is None:
                    raise RuntimeError(f"Core exited with status {process.returncode}")


def check_workers(app, status, private):
    if not status["ready"] or status["degraded"]:
        raise AssertionError("Both plugins must be healthy in the same application")
    plugins = {item["id"]: item for item in status["plugins"]}
    for name, other in ((S3, BILLING), (BILLING, S3)):
        plugin = plugins[name]
        digest = sha256(app.wheels[name].read_bytes()).hexdigest()
        if not plugin["healthy"] or plugin["active_status"]["artifact_hash"] != digest:
            raise AssertionError(f"{name} did not activate the supplied wheel")
        worker = psutil.Process(plugin["runtime"]["pid"])
        if worker.ppid() != status["pid"]:
            raise AssertionError(f"{name} must be a child of this Core process")
        environment = worker.environ()
        scoped = {
            k: v for k, v in environment.items() if k.startswith("TOOLFRAME_PLUGIN__")
        }
        expected = scope(name, private[name])
        if scoped != expected:
            different = sorted(
                k
                for k in scoped.keys() | expected.keys()
                if scoped.get(k) != expected.get(k)
            )
            raise AssertionError(
                f"{name} received incorrect scoped variables: {', '.join(different)}"
            )
        native_keys = (
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
        )
        if any(environment.get(k) != app.environment[k] for k in native_keys):
            raise AssertionError(f"{name} received different ambient AWS credentials")
        if any(
            value in entry
            for entry in environment.values()
            for value in private[other].values()
        ):
            raise AssertionError(f"{name} can see its peer's private AWS setting")


def run_case(
    app, server, label, media, billing, *, invalid_setting=None, bad_signature=False
):
    media_identity, media_settings = media
    billing_identity, billing_settings = billing
    server.media, server.billing = media_identity, billing_identity
    server.events.clear()
    private = {S3: media_settings, BILLING: billing_settings}
    with app.serve(private) as (status, operation):
        if invalid_setting:
            error = operation.get("error") or {}
            if (
                operation["status"] != "failed"
                or error.get("code") != "config_invalid"
                or invalid_setting not in re.findall(r"\w+", error.get("message", ""))
                or status["ready"]
            ):
                raise AssertionError(
                    f"Expected config_invalid naming {invalid_setting} during S3 activation, got {error}"
                )
            expected = []
        else:
            if operation["status"] != "succeeded":
                raise RuntimeError(f"Startup apply failed: {operation['error']}")
            check_workers(app, status, private)
            code, result = app.request(
                "/api/billing-export/billing.reports/export", post=True
            )
            expected = [("bucket", "verified"), ("source", "verified")]
            if bad_signature:
                if code < 400 or result.get("error", {}).get("code") != "export_failed":
                    raise AssertionError(
                        "Billing export did not propagate the S3 rejection"
                    )
                expected.append(("report", "bad signature"))
            else:
                if code != 200 or result != {"source_bytes": len(SOURCE)}:
                    raise AssertionError(
                        f"Unexpected billing export response: {code} {result}"
                    )
                expected.append(("report", "verified"))
        for path in (
            "composition",
            "operations",
            f"plugins/{S3}/logs",
            f"plugins/{BILLING}/logs",
        ):
            if app.request(f"{MANAGEMENT}/{path}")[0] != 200:
                raise AssertionError(f"Could not inspect {path}")
        scan_home(app.home, app.markers)
    if server.events != expected:
        raise AssertionError(f"{label}: unexpected S3 requests {server.events}")
    scan_home(app.home, app.markers)
    print(f"PASS  {label}", flush=True)


def exercise(root, core, wheels, build_env, server):
    native = Identity.generate(temporary=True)
    reader, writer = Identity.generate(), Identity.generate(temporary=True)
    direct_media, direct_billing = (
        Identity.generate(temporary=True),
        Identity.generate(),
    )
    wrong_secret = replace(direct_billing, secret=secrets.token_hex(20))
    empty_profile = "no-credentials-" + secrets.token_hex(8)
    values = ["media-reader", "billing-writer", empty_profile]
    for identity in (
        native,
        reader,
        writer,
        direct_media,
        direct_billing,
        wrong_secret,
    ):
        values.extend(identity.variables().values())

    profiles = root / "profiles"
    with open(
        profiles, "x", opener=lambda path, flags: os.open(path, flags, 0o600)
    ) as f:
        for name, identity in (("media-reader", reader), ("billing-writer", writer)):
            f.write(f"[{name}]\n")
            f.writelines(
                f"{key.lower()} = {value}\n"
                for key, value in identity.variables().items()
            )

    home = root / "app"
    home.mkdir()
    write_composition(home, wheels, server.url)
    config = root / "aws-config"
    config.write_text(f"[profile {empty_profile}]\nregion = us-east-1\n")
    env = {
        **build_env,
        **native.variables(),
        **scope(S3, {"BUCKET": MEDIA_BUCKET}),
        **scope(BILLING, {"BUCKET": BILLING_BUCKET}),
        "TOOLFRAME_SDK_WHEEL": str(wheels["sdk"]),
        "UV_OFFLINE": "1",
        "AWS_SHARED_CREDENTIALS_FILE": str(profiles),
        "AWS_CONFIG_FILE": str(config),
        "BOTO_CONFIG": os.devnull,
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_ENDPOINT_URL": server.url,
        "AWS_DEFAULT_REGION": "us-east-1",
        "HTTP_PROXY": server.url,
        "HTTPS_PROXY": server.url,
        "NO_PROXY": "127.0.0.1,localhost",
    }
    media_profile = (reader, {"AWS_PROFILE": "media-reader"})
    billing_profile = (writer, {"AWS_PROFILE": "billing-writer"})
    media_keys = (direct_media, direct_media.variables())
    app = Application(
        core, home, wheels, env, [value.encode() for value in set(values)]
    )
    check = partial(run_case, app, server)
    check("two named profiles", media_profile, billing_profile)
    check(
        "S3 direct keys with token, billing keeps its profile",
        media_keys,
        billing_profile,
    )
    check("S3 direct keys with token, billing native chain", media_keys, (native, {}))
    check(
        "S3 native chain, billing direct keys without token",
        (native, {}),
        (direct_billing, direct_billing.variables()),
    )
    check(
        "credential-less S3 profile with valid ambient credentials",
        (native, {"AWS_PROFILE": empty_profile}),
        billing_profile,
        invalid_setting="TOOLFRAME_PLUGIN__OBJECT_STORE_S3__AWS_PROFILE",
    )
    check(
        "rejected explicit billing secret with valid ambient credentials",
        media_profile,
        (direct_billing, wrong_secret.variables()),
        bad_signature=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("core", "sdk", "s3"):
        parser.add_argument(
            "--" + name, type=Path, required=True, help="wheel or source directory"
        )
    parser.add_argument(
        "--workspace", type=Path, help="parent directory for a disposable child"
    )
    parser.add_argument(
        "--offline", action="store_true", help="use cached packages for preparation too"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tf-aws-", dir=args.workspace) as temporary:
        root = Path(temporary).resolve()
        empty_home = root / "home"
        empty_home.mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(empty_home),
            "UV_CACHE_DIR": subprocess.check_output(
                ["uv", "cache", "dir"], text=True
            ).strip(),
            "UV_PYTHON_DOWNLOADS": "never",
            "PYTHONNOUSERSITE": "1",
        }
        if args.offline:
            env["UV_OFFLINE"] = "1"
        core, wheels = prepare(root, args, env)
        with loopback_s3() as server:
            exercise(root, core, wheels, env, server)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    main()
