import sys
from unittest.mock import Mock

import pytest
from jsonschema import ValidationError
from toolframe_sdk import PluginError, RuntimeContext
from toolframe_sdk.contracts import validate
from toolframe_sdk.worker import Worker

from toolframe_object_store_s3.plugin import S3ObjectStore, plugin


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


@pytest.mark.parametrize(
    "field",
    ["aws_profile", "aws_access_key_id", "aws_secret_access_key", "aws_session_token"],
)
def test_private_aws_settings_are_rejected_in_toml(field):
    with pytest.raises(ValidationError):
        validate(plugin.config_schema, {"bucket": "test-bucket", field: "private"})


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


@pytest.fixture
def session_factory(monkeypatch):
    factory = Mock()
    monkeypatch.setattr("toolframe_object_store_s3.plugin.session_for_plugin", factory)
    return factory


def provider_for(config):
    return S3ObjectStore(
        RuntimeContext(None, plugin_id="media-storage", generation="s", config=config)
    )


@pytest.mark.parametrize(
    "supplied,expected",
    [
        (("AWS_ACCESS_KEY_ID",), ("AWS_SECRET_ACCESS_KEY",)),
        (
            ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"),
            ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"),
        ),
    ],
    ids=["missing-secret", "profile-with-keys"],
)
def test_invalid_identity_reports_scoped_names_without_values(
    monkeypatch, supplied, expected
):
    prefix = "TOOLFRAME_PLUGIN__MEDIA_STORAGE__"
    for name in (
        "AWS_PROFILE",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    ):
        if name in supplied:
            monkeypatch.setenv(prefix + name, "private-identity-canary")
        else:
            monkeypatch.delenv(prefix + name, raising=False)
    provider = provider_for(
        {"bucket": "test-bucket", "endpoint_url": "http://127.0.0.1:9"}
    )
    with pytest.raises(PluginError) as error:
        provider.open_backend()
    assert error.value.code == "config_invalid"
    for name in expected:
        assert prefix + name in error.value.message
    assert "private-identity-canary" not in str(error.value.as_dict())


@pytest.mark.parametrize(
    "settings,endpoint,region,prefix,style",
    [
        ({}, None, "us-east-1", "toolframe", "path"),
        (
            {
                "endpoint_url": "https://s3.example.test",
                "region": "eu-west-2",
                "prefix": "/media/",
                "addressing_style": "virtual",
            },
            "https://s3.example.test",
            "eu-west-2",
            "media",
            "virtual",
        ),
    ],
)
def test_backend_uses_the_registered_plugin_session(
    session_factory, settings, endpoint, region, prefix, style
):
    provider = provider_for({"bucket": "test-bucket", **settings})
    provider.open_backend()
    session_factory.assert_called_once_with("media-storage")
    create = session_factory.return_value.client
    create.assert_called_once()
    args, options = create.call_args
    assert args == ("s3",)
    assert options["endpoint_url"] == endpoint
    assert options["region_name"] == region
    assert options["config"].s3["addressing_style"] == style
    assert options["config"].signature_version == "s3v4"
    assert provider.prefix == prefix
    create.return_value.head_bucket.assert_called_once_with(Bucket="test-bucket")
    assert provider.client is create.return_value
    provider.close_backend()
    create.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("phase", ["session", "client", "head_bucket"])
def test_failed_activation_sanitizes_errors_and_uses_one_identity(
    session_factory, phase
):
    create = session_factory.return_value.client
    client = create.return_value
    operation = {
        "session": session_factory,
        "client": create,
        "head_bucket": client.head_bucket,
    }[phase]
    operation.side_effect = ValueError("private-identity-marker")
    provider = provider_for({"bucket": "test-bucket"})
    with pytest.raises(PluginError) as error:
        provider.open_backend()
    assert error.value.code == "object_store_unavailable"
    assert "private-identity-marker" not in str(error.value.as_dict())
    session_factory.assert_called_once_with("media-storage")
    operation.assert_called_once()
    provider.close_backend()
    if phase == "head_bucket":
        client.close.assert_called_once_with()
