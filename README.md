<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-banner-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme-banner-light.png">
  <img src="docs/assets/readme-banner-light.png" alt="Toolframe S3 Object Storage — Keep private Toolframe files in an existing S3-compatible bucket." width="720">
</picture>
</p>

# Toolframe S3 Object Storage

[![CI on main](https://github.com/toolframe/toolframe-object-store-s3/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/toolframe/toolframe-object-store-s3/actions/workflows/ci.yml?query=branch%3Amain)

Keep private Toolframe files in an existing S3-compatible bucket.
Business plugins use the same scoped object client as the local storage provider.

[Toolframe Docs](https://toolframe.github.io/toolframe-docs/) · [Connect an S3 bucket](https://toolframe.github.io/toolframe-docs/plugins/object-store-s3/)

## Quick start

Use Python 3.14+, Toolframe Core 0.9.0 or later, and
`toolframe-sdk[aws]>=0.4.3,<1` in the S3 worker.
Create a private bucket and declare the disabled provider in `APP/toolframe.toml`.
For example, to use the bucket `toolframe-images` with the AWS profile
`media-reader`, start Core with these variables.
See the [bucket setup guide](docs/setup.md).

```sh
export TOOLFRAME_PLUGIN__OBJECT_STORE_S3__BUCKET=toolframe-images
export TOOLFRAME_PLUGIN__OBJECT_STORE_S3__AWS_PROFILE=media-reader
toolframe --home APP serve
```

In another terminal, apply the configuration. Disable any other object-store
provider before enabling S3.

```sh
toolframe --home APP apply
toolframe --home APP plugin enable object-store-s3
```

**Storage:** at most 64 MiB per object. The provider never creates buckets or
public URLs. Switching providers does not copy existing files; completed data
survives plugin removal. RustFS is the integration target; AWS S3 and other
services require their own acceptance run.

## Guides

| I want to… | Start here |
| --- | --- |
| Configure credentials and permissions | [Bucket setup](docs/setup.md) |
| Use the shared client | [SDK object storage](https://github.com/toolframe/toolframe-sdk/blob/main/docs/object-storage.md) |
| Run a local S3 integration | [RustFS checks](docs/development.md) |
| Contribute or run checks | [Contributing](CONTRIBUTING.md) |
| Publish a package | [Releasing](docs/releasing.md) |

[Releases](https://github.com/toolframe/toolframe-object-store-s3/releases)

## License

[Apache 2.0](LICENSE), with [NOTICE](NOTICE).
