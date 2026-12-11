"""Write a billing report using an AWS identity owned by this plugin."""

from asyncio import to_thread
from contextlib import closing

from botocore.config import Config
from botocore.exceptions import ClientError
from toolframe_sdk import (
    AuthorizationSpec,
    MethodSpec,
    Plugin,
    PluginDefinition,
    PluginError,
    Requirement,
    ScopeSpec,
    ServiceSpec,
)
from toolframe_sdk.aws import session_for_plugin
from toolframe_sdk.object_store import OBJECT_STORE_SERVICE


class BillingExport(Plugin):
    async def activate(self):
        if set(self.context.config) != {"bucket", "endpoint_url"}:
            raise PluginError("unexpected_config", "Unexpected public billing settings")

    async def invoke(self, service, method, params):
        if (service, method) != ("billing.reports", "export"):
            return await super().invoke(service, method, params)
        media = await self.context.object_store().head("source.csv")
        await to_thread(self.write_report, media["size"])
        return {"source_bytes": media["size"]}

    def write_report(self, size):
        session = session_for_plugin(self.context.plugin_id)
        client = session.client(
            "s3",
            endpoint_url=self.context.config["endpoint_url"],
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                retries={"total_max_attempts": 1},
            ),
        )
        with closing(client):
            try:
                client.put_object(
                    Bucket=self.context.config["bucket"],
                    Key="report.csv",
                    Body=f"source_bytes\n{size}\n".encode(),
                )
            except ClientError:
                raise PluginError("export_failed", "S3 rejected the report") from None


plugin = PluginDefinition(
    id="billing-export",
    factory="billing_export:BillingExport",
    authorization=AuthorizationSpec(
        scopes={"billing-export.export": ScopeSpec(title="Export a billing report")}
    ),
    config_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["bucket", "endpoint_url"],
        "properties": {
            "bucket": {"type": "string", "minLength": 3, "x-toolframe-env": True},
            "endpoint_url": {"type": "string"},
        },
    },
    requires={"objects": Requirement(service=OBJECT_STORE_SERVICE)},
    services={
        "billing.reports": ServiceSpec(
            methods={
                "export": MethodSpec(
                    audience="business",
                    public_api=True,
                    required_scopes=("billing-export.export",),
                    input_schema={"type": "object", "additionalProperties": False},
                )
            }
        )
    },
)
