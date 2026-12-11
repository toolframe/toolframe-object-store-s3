# Verify two AWS identities in one Toolframe app

This example runs the S3 object store and a small billing export plugin in
separate Toolframe workers. A request to the public billing API reads object
metadata through the S3 provider and writes a CSV report through the billing
plugin's own Boto3 session. A loopback S3 fixture verifies the signer, SigV4
signature, session token and payload of each request.

## Run

Use macOS or Linux, Python 3.14 and uv. Supply compatible Core, SDK and S3
wheels, or their source directories. Core must support `x-toolframe-env`, the
SDK must provide `toolframe_sdk.aws.session_for_plugin` (0.4.3 or later), and
the S3 provider must support plugin-scoped identities.

The following command uses sibling development checkouts. Run it from the S3 repository.

```sh
uv run --no-project --python 3.14 scripts/aws_identity/verify.py \
  --core ../toolframe-core --sdk ../toolframe-sdk --s3 .
```

The runner builds the [billing fixture](billing_export/src/billing_export/__init__.py),
installs Core in a new virtual environment, and primes uv's cache for the
plugins. Core then starts from the installed wheel, resolves the two worker
environments offline and serves on a dynamically assigned loopback port.
To run entirely from a populated uv cache, pass `--offline` to both `uv run`
and `verify.py`.

Use `--workspace DIRECTORY` to choose the parent of the temporary directory.
Each run creates and removes its own application, virtual environments, fake
AWS profile file and logs. The Core process receives an empty user home, a
generated ambient key and explicit paths to the fixture's AWS configuration.
AWS endpoints and HTTP proxies point to loopback, and instance metadata is
disabled. The profile file is readable only by the current user.

## What a passing run checks

Each row restarts the same application and uses the same two installed plugin
wheels. Both `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__BUCKET` and
`TOOLFRAME_PLUGIN__BILLING_EXPORT__BUCKET` override a shared TOML fallback.

| S3 identity | Billing identity | Expected result |
| --- | --- | --- |
| Profile `media-reader` | Profile `billing-writer` | Each bucket receives a request signed by its designated profile. |
| Scoped direct keys and session token | Profile `billing-writer` | The media signer changes. The billing profile still signs the report. |
| Scoped direct keys and session token | Native chain | The media requests carry the scoped token. The report uses the ambient identity. |
| Native chain | Scoped direct keys | The media requests use the ambient identity. The billing request uses the direct key pair without a token. |
| Explicit profile containing only a region | Profile `billing-writer` | S3 activation reports `config_invalid` and names `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__AWS_PROFILE`. The fixture receives zero requests, even with valid ambient credentials available. |
| Profile `media-reader` | Scoped key with an incorrect secret | The media read succeeds. S3 receives one report request with an invalid signature and the public API reports failure. |

For healthy workers, the runner checks the active wheel hashes and reads the
environment of each child PID reported by Core. It checks that each worker
received its own scoped private variables and the intended ambient credentials.
Both workers can read the shared AWS profile file under the same OS account.
The billing fixture also checks its public `context.config` keys.

The runner looks for the generated credential values and selected profile names
in HTTP responses, exported composition, worker logs and mutable application
files, including TOML, locks, the SQLite journal and WAL, and console and file
logs. It scans the files during operation and after shutdown. Installed package
code, wheel archives, bundled skills and the temporary AWS profile input sit
outside the persistence check. The runner prints the wheel hashes and a `PASS`
for each successful case. A failed check exits nonzero.

The loopback fixture verifies signatures for `HeadBucket`, `HeadObject` and
`PutObject`. To verify workload credentials and IAM permissions, run the app
against a test S3 bucket on AWS from an ECS task with a task role or an EC2
instance with an instance profile.
