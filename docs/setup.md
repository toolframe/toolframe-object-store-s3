# Configure an S3-compatible bucket

Create a private bucket first. Use a Toolframe Core release that supports
`x-toolframe-env` to configure the provider from the environment that starts Core.

Declare the provider in `toolframe.toml` with the bucket and any desired options.
You can also supply the required bucket through the environment.

```toml
[plugins.object-store-s3]
source = "pypi:toolframe-object-store-s3>=0.3,<0.4"
enabled = false

[plugins.object-store-s3.config]
bucket = "toolframe-images"
endpoint_url = "http://127.0.0.1:9000"
region = "us-east-1"
prefix = "toolframe"
addressing_style = "path"
max_object_bytes = 67108864
```

## Public settings

Each environment variable uses the prefix `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__`
followed by the suffix shown below. For each field, Core uses the environment
value first, then the value in `toolframe.toml`. Omitted fields use the listed
defaults. An invalid override fails validation or activation.

| TOML field | Environment suffix | Default and accepted values |
| --- | --- | --- |
| `bucket` | `BUCKET` | Required. Supply the name of an existing accessible bucket, 3–63 characters. |
| `endpoint_url` | `ENDPOINT_URL` | Omit to use the AWS SDK endpoint. Supply an HTTP(S) origin of up to 2,048 characters, with an optional port. HTTPS verifies the server certificate. |
| `region` | `REGION` | `us-east-1`. Supply an AWS signing region, 1–64 characters. |
| `prefix` | `PREFIX` | `toolframe`. Supply a relative object key prefix of 1–128 characters. The provider trims bounding slashes and rejects empty, dot and parent segments. |
| `addressing_style` | `ADDRESSING_STYLE` | `path`. Accepts `path`, `virtual` or `auto`. |
| `max_object_bytes` | `MAX_OBJECT_BYTES` | 67,108,864 bytes (64 MiB). Supply an integer from 1 through 67,108,864. |

For example, these overrides select a bucket and limit objects to 1 MiB while
keeping the other TOML settings.

```sh
export TOOLFRAME_PLUGIN__OBJECT_STORE_S3__BUCKET=toolframe-uploads
export TOOLFRAME_PLUGIN__OBJECT_STORE_S3__MAX_OBJECT_BYTES=1048576
```

When upgrading, rename all existing S3 deployment variables before starting
Core. Preserve their values to keep using the same data. The provider rejects
each retired name it finds, including empty values and mixed old and new names.

| Retired variable | Replacement |
| --- | --- |
| `TOOLFRAME_S3_BUCKET` | `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__BUCKET` |
| `TOOLFRAME_S3_ENDPOINT` | `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__ENDPOINT_URL` |
| `TOOLFRAME_S3_REGION` | `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__REGION` |
| `TOOLFRAME_S3_PREFIX` | `TOOLFRAME_PLUGIN__OBJECT_STORE_S3__PREFIX` |

## Activate the provider

Set credentials through the standard AWS environment or a supported AWS
profile or role. Apply the configuration, then enable S3.

```sh
toolframe --home APP apply
toolframe --home APP plugin enable object-store-s3
```

Disable the local object-store provider before enabling S3; each application
selects one provider. Existing local files do not migrate automatically.
Business code continues to use `self.context.object_store()` unchanged.

## Storage and permissions

Objects live under `<prefix>/<sha256(application-id)>/<plugin-id>/<key>`. The
provider only accesses the existing bucket; it never creates buckets, changes
ACLs or enables public access. Grant ListBucket on the configured prefix and
GetObject, PutObject and DeleteObject for its objects. Keep application IDs and
prefixes stable across restarts. Use bucket backup/versioning policies for recovery.

Core inherits the AWS environment into trusted workers. Use an application-scoped
credential/profile; this is not a credential sandbox between untrusted plugins.
`head_bucket` checks access during activation. Service errors do not return SDK
exception text, credentials or endpoints to callers.

Uploads stage in bounded local temporary files before one atomic `PutObject`.
Content type and SHA-256 metadata are retained. Range reads use S3 conditional
requests to reject concurrent replacement. The common limit is 64 MiB per object,
256 KiB per wire chunk, 32 unfinished uploads and 256 MiB staging per worker;
`max_object_bytes` may lower the object limit. Sessions expire after ten minutes.
Completed data survives plugin removal; unfinished uploads do not survive restart.
There is no cross-resource transaction, durable upload resumption, presigned URL,
public download endpoint or automatic migration in this version.
