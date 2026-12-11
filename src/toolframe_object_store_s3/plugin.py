"""Private S3 objects partitioned by application and owning plugin."""

from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

from botocore.config import Config
from botocore.exceptions import ClientError
from toolframe_sdk import AuthorizationSpec, PluginDefinition, PluginError
from toolframe_sdk.aws import PluginAwsIdentityError, session_for_plugin
from toolframe_sdk.object_store import (
    MAX_OBJECT_BYTES,
    OBJECT_STORE_SERVICE,
    object_store_service,
)
from toolframe_sdk.object_store_provider import ObjectStoreProvider, check_key


class S3ObjectStore(ObjectStoreProvider):
    def open_backend(self):
        config = self.context.config
        endpoint = config.get("endpoint_url")
        if endpoint is not None:
            try:
                parsed = urlsplit(endpoint)
                valid = (
                    parsed.scheme in {"https", "http"}
                    and parsed.hostname
                    and parsed.username is None
                    and parsed.password is None
                    and not parsed.query
                    and not parsed.fragment
                    and parsed.path in {"", "/"}
                )
            except ValueError:
                valid = False
            if not valid:
                raise PluginError(
                    "invalid_endpoint",
                    "S3 endpoint must be an HTTP(S) origin without credentials",
                )
        self.prefix = config.get("prefix", "toolframe").strip("/")
        check_key(self.prefix)
        self.bucket = config["bucket"]
        client = None
        try:
            client = session_for_plugin(self.context.plugin_id).client(
                "s3",
                endpoint_url=endpoint,
                region_name=config.get("region", "us-east-1"),
                config=Config(
                    signature_version="s3v4",
                    connect_timeout=5,
                    read_timeout=15,
                    retries={"max_attempts": 2, "mode": "standard"},
                    s3={"addressing_style": config.get("addressing_style", "path")},
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                ),
            )
            client.head_bucket(Bucket=self.bucket)
        except Exception as error:  # noqa: BLE001
            if client is not None:
                client.close()
            if isinstance(error, PluginAwsIdentityError):
                raise PluginError("config_invalid", str(error)) from None
            # Other credential provider and endpoint errors can include private data.
            raise PluginError(
                "object_store_unavailable",
                "Cannot access the configured S3 bucket. Check the endpoint, AWS identity and bucket permissions.",
            ) from None
        self.client = client

    def close_backend(self):
        if hasattr(self, "client"):
            self.client.close()
            del self.client

    def key(self, namespace, key=""):
        return f"{self.prefix}/{namespace}/{key}"

    def request(self, method, **params):
        try:
            return getattr(self.client, method)(Bucket=self.bucket, **params)
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code in {"NoSuchKey", "NotFound", "404"}:
                raise PluginError("object_missing", "Object does not exist") from None
            if code in {"PreconditionFailed", "412"}:
                raise PluginError(
                    "object_changed", "Object changed; read its metadata again"
                ) from None
            raise PluginError("object_store_unavailable", "S3 request failed") from None

    def put(self, namespace, metadata, stream):
        self.request(
            "put_object",
            Key=self.key(namespace, metadata["key"]),
            Body=stream,
            ContentLength=metadata["size"],
            ContentType=metadata["content_type"],
            Metadata={
                "sha256": metadata["etag"],
                "modified-at": str(metadata["modified_at"]),
            },
        )

    def metadata(self, key, response):
        etag = response.get("Metadata", {}).get("sha256", "")
        if not re.fullmatch(r"[a-f0-9]{64}", etag):
            raise PluginError(
                "object_corrupt", "Object is missing Toolframe checksum metadata"
            )
        return {
            "key": key,
            "size": response["ContentLength"],
            "content_type": response.get("ContentType", "application/octet-stream"),
            "etag": etag,
            "modified_at": float(response["Metadata"]["modified-at"]),
        }

    def head(self, namespace, key):
        return self.metadata(
            key, self.request("head_object", Key=self.key(namespace, key))
        )

    def read(self, namespace, key, offset, length, etag):
        response = self.request("head_object", Key=self.key(namespace, key))
        metadata = self.metadata(key, response)
        if metadata["etag"] != etag:
            raise PluginError(
                "object_changed", "Object changed; read its metadata again"
            )
        if offset > metadata["size"]:
            raise PluginError("invalid_range", "Offset exceeds the object size")
        if offset == metadata["size"]:
            return b""
        result = self.request(
            "get_object",
            Key=self.key(namespace, key),
            IfMatch=response["ETag"],
            Range=f"bytes={offset}-{min(offset + length, metadata['size']) - 1}",
        )
        try:
            return result["Body"].read(length)
        finally:
            result["Body"].close()

    def list(self, namespace, prefix, after, limit):
        base = self.key(namespace)
        result = self.request(
            "list_objects_v2",
            Prefix=base + prefix,
            StartAfter=base + after,
            MaxKeys=limit + 1,
        )
        entries = result.get("Contents", [])
        items = [
            self.head(namespace, item["Key"][len(base) :]) for item in entries[:limit]
        ]
        more = len(entries) > limit or result.get("IsTruncated", False)
        return {
            "objects": items,
            "next_after": items[-1]["key"] if more and items else None,
        }

    def delete(self, namespace, key):
        self.request("delete_object", Key=self.key(namespace, key))


def _reject_retired_environment():
    replacements = {
        "TOOLFRAME_S3_BUCKET": "BUCKET",
        "TOOLFRAME_S3_ENDPOINT": "ENDPOINT_URL",
        "TOOLFRAME_S3_REGION": "REGION",
        "TOOLFRAME_S3_PREFIX": "PREFIX",
    }
    renames = [
        f"{old} to TOOLFRAME_PLUGIN__OBJECT_STORE_S3__{new}"
        for old, new in replacements.items()
        if old in os.environ
    ]
    if renames:
        raise PluginError(
            "config_invalid", "Rename " + ", ".join(renames) + " for object-store-s3"
        )


# Preflight imports the entry point before Core validates the required bucket.
_reject_retired_environment()
plugin = PluginDefinition(
    id="object-store-s3",
    kind="provider",
    provider_kind="object-store",
    factory="toolframe_object_store_s3.plugin:S3ObjectStore",
    authorization=AuthorizationSpec(),
    runtime_validation="separate_application",
    config_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["bucket"],
        "properties": {
            "bucket": {
                "type": "string",
                "minLength": 3,
                "maxLength": 63,
                "x-toolframe-env": True,
            },
            "endpoint_url": {
                "type": "string",
                "pattern": r"^[Hh][Tt][Tt][Pp][Ss]?://[^\s/@?#]+/?$",
                "maxLength": 2048,
                "x-toolframe-env": True,
            },
            "region": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "x-toolframe-env": True,
            },
            "prefix": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "x-toolframe-env": True,
            },
            "addressing_style": {
                "type": "string",
                "enum": ["path", "virtual", "auto"],
                "x-toolframe-env": True,
            },
            "max_object_bytes": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_OBJECT_BYTES,
                "x-toolframe-env": True,
            },
        },
    },
    services={OBJECT_STORE_SERVICE: object_store_service()},
)
