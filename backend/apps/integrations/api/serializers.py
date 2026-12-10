from __future__ import annotations

from rest_framework import serializers

from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    AssistantRevision,
    ImportedOperation,
    IntegrationAuthMode,
    OperationActionPolicy,
    OperationConfirmation,
    OperationExposureMode,
    OperationGrant,
    SpecRevision,
    SpecSourceType,
)
from apps.integrations.services.ssrf_guard import SsrfBlockedError, canonicalize_origin


class ApiIntegrationSerializer(serializers.ModelSerializer):
    workspace_id = serializers.IntegerField(read_only=True)
    active_spec_revision_id = serializers.IntegerField(read_only=True, allow_null=True)

    class Meta:
        model = ApiIntegration
        fields = [
            "id",
            "workspace_id",
            "display_name",
            "upstream_origin",
            "auth_mode",
            "active_spec_revision_id",
            "import_metadata",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ApiIntegrationCreateSerializer(serializers.Serializer):
    workspace_id = serializers.IntegerField()
    display_name = serializers.CharField(max_length=255)
    upstream_origin = serializers.CharField(max_length=500)
    auth_mode = serializers.ChoiceField(
        choices=IntegrationAuthMode.choices,
        default=IntegrationAuthMode.USER_BEARER,
        required=False,
    )

    def validate_upstream_origin(self, value: str) -> str:
        try:
            return canonicalize_origin(value)
        except SsrfBlockedError as exc:
            raise serializers.ValidationError(exc.message) from exc


class SpecRevisionSerializer(serializers.ModelSerializer):
    integration_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = SpecRevision
        fields = [
            "id",
            "integration_id",
            "source_type",
            "sanitized_source_locator",
            "openapi_version",
            "sha256_digest",
            "import_summary",
            "created_at",
        ]
        read_only_fields = fields


class SpecImportRequestSerializer(serializers.Serializer):
    source_type = serializers.ChoiceField(choices=SpecSourceType.choices)
    content = serializers.CharField(required=False, allow_blank=True, default="")
    spec_file = serializers.FileField(required=False, allow_null=True)
    source_url = serializers.URLField(required=False, allow_blank=True, default="")
    source_base_url = serializers.URLField(required=False, allow_blank=True, default="")
    activate = serializers.BooleanField(required=False, default=False)
    convert_swagger2 = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        source_type = attrs["source_type"]
        has_file = attrs.get("spec_file") is not None
        has_content = bool((attrs.get("content") or "").strip())
        has_url = bool((attrs.get("source_url") or "").strip())

        if source_type == SpecSourceType.URL and not has_url:
            raise serializers.ValidationError(
                {"source_url": "source_url is required when source_type is 'url'."}
            )
        if source_type != SpecSourceType.URL and not (has_file or has_content):
            raise serializers.ValidationError(
                {
                    "content": "Provide either 'content' or 'spec_file' for this source_type."
                }
            )
        return attrs


class ImportedOperationSerializer(serializers.ModelSerializer):
    revision_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = ImportedOperation
        fields = [
            "id",
            "revision_id",
            "format_version",
            "operation_key",
            "operation_id",
            "public_name",
            "summary",
            "description",
            "argument_schema",
            "private_http_mapping",
            "support_status",
            "support_reason",
            "created_at",
        ]
        read_only_fields = fields


class OperationGrantInputSerializer(serializers.Serializer):
    imported_operation_id = serializers.IntegerField()
    exposure_mode = serializers.ChoiceField(
        choices=OperationExposureMode.choices,
        default=OperationExposureMode.DIRECT,
        required=False,
    )
    action_policy = serializers.ChoiceField(
        choices=OperationActionPolicy.choices,
        default=OperationActionPolicy.READ,
        required=False,
    )
    require_confirmation = serializers.BooleanField(required=False, default=False)
    is_enabled = serializers.BooleanField(required=False, default=True)


class OperationGrantSerializer(serializers.ModelSerializer):
    imported_operation_id = serializers.IntegerField(read_only=True)
    operation_key = serializers.CharField(
        source="imported_operation.operation_key",
        read_only=True,
    )
    public_name = serializers.CharField(
        source="imported_operation.public_name",
        read_only=True,
    )
    integration_id = serializers.IntegerField(
        source="imported_operation.revision.integration_id",
        read_only=True,
    )

    class Meta:
        model = OperationGrant
        fields = [
            "id",
            "imported_operation_id",
            "operation_key",
            "public_name",
            "exposure_mode",
            "action_policy",
            "require_confirmation",
            "is_enabled",
            "integration_id",
        ]
        read_only_fields = fields


def _latest_published_workflows(assistant: Assistant) -> list:
    raw = getattr(assistant, "published_workflows", None)
    if raw is None:
        return []
    seen_keys: set[str] = set()
    latest: list = []
    for wf in raw:
        if wf.workflow_key not in seen_keys:
            seen_keys.add(wf.workflow_key)
            latest.append(wf)
    return latest


class AssistantCreateSerializer(serializers.Serializer):
    workspace_id = serializers.IntegerField(min_value=1)
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(required=False, allow_blank=True, default="")


class AssistantSummarySerializer(serializers.ModelSerializer):
    workspace_id = serializers.IntegerField(read_only=True)
    active_revision_id = serializers.IntegerField(read_only=True, allow_null=True)
    active_revision_version = serializers.SerializerMethodField()
    system_prompt = serializers.SerializerMethodField()
    model_settings = serializers.SerializerMethodField()
    grants_count = serializers.SerializerMethodField()
    workflows = serializers.SerializerMethodField()

    class Meta:
        model = Assistant
        fields = [
            "id",
            "workspace_id",
            "name",
            "description",
            "active_revision_id",
            "active_revision_version",
            "system_prompt",
            "model_settings",
            "grants_count",
            "workflows",
        ]
        read_only_fields = fields

    def get_active_revision_version(self, obj: Assistant):
        return obj.active_revision.version_number if obj.active_revision else None

    def get_system_prompt(self, obj: Assistant) -> str:
        return obj.active_revision.system_prompt if obj.active_revision else ""

    def get_model_settings(self, obj: Assistant) -> dict:
        return obj.active_revision.model_settings if obj.active_revision else {}

    def get_grants_count(self, obj: Assistant) -> int:
        annotated = getattr(obj, "grants_count", None)
        if annotated is not None:
            return int(annotated)
        return 0

    def get_workflows(self, obj: Assistant) -> list[dict]:
        return [
            {
                "id": wf.id,
                "workflow_key": wf.workflow_key,
                "version_number": wf.version_number,
            }
            for wf in _latest_published_workflows(obj)
        ]


class AssistantActiveRevisionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AssistantRevision
        fields = [
            "id",
            "version_number",
            "system_prompt",
            "model_settings",
            "published_at",
        ]
        read_only_fields = fields


class AssistantDetailSerializer(serializers.ModelSerializer):
    workspace_id = serializers.IntegerField(read_only=True)
    active_revision_id = serializers.IntegerField(read_only=True, allow_null=True)
    active_revision = AssistantActiveRevisionSerializer(read_only=True)
    operation_grants = serializers.SerializerMethodField()
    workflows = serializers.SerializerMethodField()

    class Meta:
        model = Assistant
        fields = [
            "id",
            "workspace_id",
            "name",
            "description",
            "active_revision_id",
            "active_revision",
            "operation_grants",
            "workflows",
        ]
        read_only_fields = fields

    def get_operation_grants(self, obj: Assistant) -> list[dict]:
        if obj.active_revision is None:
            return []
        grants = getattr(obj.active_revision, "prefetched_operation_grants", None)
        if grants is None:
            grants = list(
                obj.active_revision.operation_grants.select_related(
                    "imported_operation",
                    "imported_operation__revision",
                ).order_by("id")
            )
        return OperationGrantSerializer(grants, many=True).data

    def get_workflows(self, obj: Assistant) -> list[dict]:
        return [
            {
                "id": wf.id,
                "workflow_key": wf.workflow_key,
                "version_number": wf.version_number,
                "definition": wf.definition,
            }
            for wf in _latest_published_workflows(obj)
        ]


class AssistantPublishRequestSerializer(serializers.Serializer):
    system_prompt = serializers.CharField(required=False, allow_blank=True, default="")
    model_settings = serializers.DictField(required=False, default=dict)
    grants = OperationGrantInputSerializer(many=True, required=False, default=list)
    workflow_operation_keys = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        allow_null=True,
        default=None,
    )
    allow_breaking = serializers.BooleanField(required=False, default=False)


class AssistantRevisionSerializer(serializers.ModelSerializer):
    assistant_id = serializers.IntegerField(read_only=True)
    grants = OperationGrantSerializer(
        source="operation_grants",
        many=True,
        read_only=True,
    )

    class Meta:
        model = AssistantRevision
        fields = [
            "id",
            "assistant_id",
            "version_number",
            "system_prompt",
            "model_settings",
            "is_published",
            "published_at",
            "grants",
            "created_at",
        ]
        read_only_fields = fields


class OperationConfirmationCreateSerializer(serializers.Serializer):
    integration_id = serializers.IntegerField()
    operation_key = serializers.CharField(max_length=512)
    arguments = serializers.DictField(required=False, default=dict)
    target_summary = serializers.CharField(min_length=1)
    ttl_seconds = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=3600
    )


class OperationConfirmationSerializer(serializers.ModelSerializer):
    workspace_id = serializers.IntegerField(read_only=True)
    integration_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = OperationConfirmation
        fields = [
            "id",
            "workspace_id",
            "integration_id",
            "operation_key",
            "arguments_digest",
            "target_summary",
            "status",
            "expires_at",
            "consumed_at",
            "created_at",
        ]
        read_only_fields = fields
