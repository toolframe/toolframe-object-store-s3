import sys

import pytest
from jsonschema import ValidationError
from toolframe_sdk import PluginError
from toolframe_sdk.contracts import validate
from toolframe_sdk.worker import Worker

from toolframe_object_store_s3.plugin import plugin


def test_public_settings_support_typed_environment_overrides():
    schema = plugin.config_schema
    assert {
        key: field["type"]
        for key, field in schema["properties"].items()
        if field.get("x-toolframe-env") is True
    } == {
        "bucket": "string",
        "endpoint_url": "string",
        "region": "string",
        "prefix": "string",
        "addressing_style": "string",
        "max_object_bytes": "integer",
    }
    validate(schema, {"bucket": "test-bucket", "max_object_bytes": 1})


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"bucket": ""},
        {"bucket": "test-bucket", "endpoint_url": ""},
        {"bucket": "test-bucket", "endpoint_url": "https://user:secret@example.test"},
        {"bucket": "test-bucket", "addressing_style": "unknown"},
        {"bucket": "test-bucket", "max_object_bytes": "16"},
        {"bucket": "test-bucket", "max_object_bytes": 67108865},
    ],
)
def test_invalid_public_config_fails_schema_validation(config):
    with pytest.raises(ValidationError):
        validate(plugin.config_schema, config)


@pytest.mark.parametrize("mixed", [False, True], ids=["retired-only", "mixed"])
def test_retired_names_stop_preflight_before_bucket_validation(monkeypatch, mixed):
    old_to_new = {
        "TOOLFRAME_S3_BUCKET": "TOOLFRAME_PLUGIN__OBJECT_STORE_S3__BUCKET",
        "TOOLFRAME_S3_ENDPOINT": "TOOLFRAME_PLUGIN__OBJECT_STORE_S3__ENDPOINT_URL",
        "TOOLFRAME_S3_REGION": "TOOLFRAME_PLUGIN__OBJECT_STORE_S3__REGION",
        "TOOLFRAME_S3_PREFIX": "TOOLFRAME_PLUGIN__OBJECT_STORE_S3__PREFIX",
    }
    for old, new in old_to_new.items():
        monkeypatch.setenv(old, "" if old.endswith("_REGION") else "retired-test-value")
        if mixed:
            monkeypatch.setenv(new, "current-test-value")
        else:
            monkeypatch.delenv(new, raising=False)
    # Each Core preflight imports the entry point in a fresh worker.
    module = "toolframe_object_store_s3.plugin"
    monkeypatch.delitem(sys.modules, module)
    with pytest.raises(PluginError) as error:
        Worker(f"{module}:plugin").describe()
    assert error.value.code == "config_invalid"
    for old, new in old_to_new.items():
        assert old in error.value.message
        assert new in error.value.message
    assert "retired-test-value" not in str(error.value.as_dict())
    assert "current-test-value" not in str(error.value.as_dict())
