# Releasing toolframe-object-store-s3

The distribution name is `toolframe-object-store-s3`. The version is defined in `pyproject.toml`.
Release tags must exactly match `v<project.version>`. Ordinary CI never uploads
packages. The manual `publish.yml` workflow reruns validation and publishes only
artifacts produced by that successful run.

## Validate

Run from the repository with Python 3.14.7 and uv 0.12.8:

```sh
python3.14 scripts/validate_release.py --output build/release-dist \
  --resolve-selection build/pypi-selection
```

Use new or empty output directories. To test unpublished dependencies, replace
`--resolve-selection build/pypi-selection` with
`--wheelhouse /path/to/matching-wheels`. The check builds wheel and sdist, checks
metadata and licenses, runs Ruff and package tests against an installed wheel,
and installs each distribution into a separate fresh consumer environment.
The Ubuntu release check runs the installed provider against a fresh RustFS
bucket. To include this test locally, follow the [RustFS setup](development.md).
The macOS job installs the same validated wheel and checks its version, imports,
and plugin entry points.

Ubuntu resolves the latest stable SDK allowed by the candidate wheel on PyPI.
The RustFS test, wheel and sdist consumer checks, macOS, and the latest SDK
compatibility check install that same SDK wheel. The `pypi-selection` artifact
records its version, source URL, and SHA-256. The minimum SDK check resolves
the declared floor separately. A standalone weekly check selects a fresh latest SDK.

Publish any newly required SDK version before the plugin. Compatible Core or SDK
updates alone do not require a plugin release. The coordinated order and native CLI channels are documented in
[Toolframe's release guide](https://github.com/toolframe/toolframe-core/blob/main/docs/releasing.md).

## Trusted Publishers

Create a GitHub environment named `pypi`. On PyPI, configure a normal or
pending Trusted Publisher with these values:

| Field | Value |
| --- | --- |
| Project | `toolframe-object-store-s3` |
| GitHub owner | `toolframe` |
| GitHub repository | `toolframe-object-store-s3` |
| Workflow filename | `publish.yml` |
| Environment | `pypi` |

If publishing from another owner, use that actual owner in the publisher binding.
Follow [PyPI's Trusted Publishing guide](https://docs.pypi.org/trusted-publishers/using-a-publisher/).
Only the publishing job receives `id-token: write`; no PyPI API-token secret is
needed. Configure environment reviewers and release-tag protections as appropriate.

Jobs that fetch sibling repositories support the optional read-only
`TOOLFRAME_READ_TOKEN` GitHub secret. It must be able to read those repositories
while they are private. Public siblings require no extra token; secrets are not
available to untrusted fork PRs. `TOOLFRAME_REPOSITORY_OWNER` overrides the trusted
sibling owner where the workflow exposes that variable.

## Publish and verify

After the release commit and matching tag are available remotely, manually run
`publish.yml` at the matching `v<project.version>` tag to publish to PyPI.
A branch or mismatched tag is rejected. Downloaded files are the artifacts from
that run; the publishing job does not rebuild them. Published files cannot be
replaced under the same version.

After PyPI publication, verify a clean installation:

```sh
uv venv --python 3.14.7 build/consumer
version=$(uv version --short)
uv pip install --python build/consumer/bin/python "toolframe-object-store-s3==$version"
uv pip check --python build/consumer/bin/python
```

Test the specific artifact with dependencies from PyPI. Local artifact checks
alone do not demonstrate that the published package resolves correctly from
PyPI. Keep logs, hashes and exact revisions in CI artifacts or ignored local
evidence directories.
