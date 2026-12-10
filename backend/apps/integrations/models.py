from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from chatbot_core.importer.types import SupportStatus, ToolDescriptor
from utils.choices.choices import BaseChoices
from utils.db.models import BaseModel


class IntegrationAuthMode(BaseChoices):
    USER_BEARER = "user_bearer", _("User Bearer")
    NONE = "none", _("None")


class SpecSourceType(BaseChoices):
    JSON = "json", _("JSON")
    YAML = "yaml", _("YAML")
    SWAGGER_HTML = "swagger_html", _("Swagger HTML")
    URL = "url", _("URL")


class OperationSupportStatus(BaseChoices):
    SUPPORTED = "supported", _("Supported")
    UNSUPPORTED = "unsupported", _("Unsupported")


class OperationExposureMode(BaseChoices):
    DIRECT = "direct", _("Direct")
    WORKFLOW_ONLY = "workflow_only", _("Workflow Only")


class OperationActionPolicy(BaseChoices):
    READ = "read", _("Read")
    WRITE = "write", _("Write")
    DESTRUCTIVE = "destructive", _("Destructive")


class ConfirmationStatus(BaseChoices):
    PENDING = "pending", _("Pending")
    CONSUMED = "consumed", _("Consumed")
    EXPIRED = "expired", _("Expired")
    CANCELLED = "cancelled", _("Cancelled")


class AttemptStatus(BaseChoices):
    CLAIMED = "claimed", _("Claimed")
    SUCCEEDED = "succeeded", _("Succeeded")
    FAILED = "failed", _("Failed")
    REAUTH_REQUIRED = "reauth_required", _("Reauth Required")
    UNKNOWN_OUTCOME = "unknown_outcome", _("Unknown Outcome")
    DENIED = "denied", _("Denied")


class ApiIntegration(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="api_integrations",
    )
    display_name = models.CharField(max_length=255)
    upstream_origin = models.URLField(max_length=500)
    auth_mode = models.CharField(
        max_length=32,
        choices=IntegrationAuthMode.choices,
        default=IntegrationAuthMode.USER_BEARER,
    )
    import_metadata = models.JSONField(default=dict, blank=True)
    active_spec_revision = models.ForeignKey(
        "SpecRevision",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at", "id"]

    def __str__(self) -> str:
        return f"{self.display_name} ({self.upstream_origin})"

    def clean(self) -> None:
        super().clean()
        from apps.integrations.services.ssrf_guard import canonicalize_origin

        try:
            self.upstream_origin = canonicalize_origin(self.upstream_origin)
        except ValueError as exc:
            raise ValidationError({"upstream_origin": str(exc)}) from exc

    def save(self, *args, **kwargs) -> None:
        update_fields = kwargs.get("update_fields")
        if update_fields is None or "upstream_origin" in update_fields:
            from apps.integrations.services.ssrf_guard import canonicalize_origin

            self.upstream_origin = canonicalize_origin(self.upstream_origin)
        super().save(*args, **kwargs)


class SpecRevision(BaseModel):
    integration = models.ForeignKey(
        ApiIntegration,
        on_delete=models.CASCADE,
        related_name="spec_revisions",
    )
    source_type = models.CharField(
        max_length=32,
        choices=SpecSourceType.choices,
    )
    sanitized_source_locator = models.CharField(
        max_length=1000,
        blank=True,
        default="",
    )
    openapi_version = models.CharField(max_length=32)
    sha256_digest = models.CharField(max_length=64, db_index=True)
    normalized_spec = models.JSONField()
    import_summary = models.JSONField(default=dict)
    created_by = models.ForeignKey(
        "users.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imported_spec_revisions",
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"SpecRevision #{self.pk} ({self.sha256_digest[:12]})"

    def save(self, *args, **kwargs) -> None:
        if self.pk is not None and (
            not self._state.adding or SpecRevision.objects.filter(pk=self.pk).exists()
        ):
            raise ValidationError("SpecRevision is immutable after creation.")
        super().save(*args, **kwargs)


class ImportedOperation(BaseModel):
    revision = models.ForeignKey(
        SpecRevision,
        on_delete=models.CASCADE,
        related_name="operations",
    )
    format_version = models.CharField(max_length=16, default="1.0")
    operation_key = models.CharField(max_length=512)
    operation_id = models.CharField(max_length=255, blank=True, default="")
    public_name = models.CharField(max_length=128)
    summary = models.CharField(max_length=512, blank=True, default="")
    description = models.TextField(blank=True, default="")
    argument_schema = models.JSONField(default=dict)
    private_http_mapping = models.JSONField(default=dict)
    support_status = models.CharField(
        max_length=32,
        choices=OperationSupportStatus.choices,
        default=OperationSupportStatus.SUPPORTED,
    )
    support_reason = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "operation_key"],
                name="unique_revision_operation_key",
            ),
            models.UniqueConstraint(
                fields=["revision", "public_name"],
                name="unique_revision_public_name",
            ),
        ]
        ordering = ["operation_key", "id"]

    def __str__(self) -> str:
        return f"{self.operation_key} [{self.public_name}]"

    def to_tool_descriptor(self) -> ToolDescriptor:
        return ToolDescriptor(
            format_version=self.format_version,
            operation_key=self.operation_key,
            operation_id=self.operation_id or None,
            public_name=self.public_name,
            summary=self.summary,
            description=self.description,
            argument_schema=self.argument_schema,
            private_http_mapping=self.private_http_mapping,
            support_status=SupportStatus(self.support_status),
            support_reason=self.support_reason or None,
        )


class Assistant(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="assistants",
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    active_revision = models.ForeignKey(
        "AssistantRevision",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at", "id"]

    def __str__(self) -> str:
        return f"{self.name} (workspace={self.workspace_id})"


class AssistantRevision(BaseModel):
    assistant = models.ForeignKey(
        Assistant,
        on_delete=models.CASCADE,
        related_name="revisions",
    )
    version_number = models.PositiveIntegerField()
    system_prompt = models.TextField(blank=True, default="")
    model_settings = models.JSONField(default=dict, blank=True)
    published_by = models.ForeignKey(
        "users.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_assistant_revisions",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    is_published = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assistant", "version_number"],
                name="unique_assistant_version_number",
            ),
        ]
        ordering = ["-version_number", "-id"]

    def __str__(self) -> str:
        return f"{self.assistant.name} v{self.version_number}"


class OperationGrant(BaseModel):
    assistant_revision = models.ForeignKey(
        AssistantRevision,
        on_delete=models.CASCADE,
        related_name="operation_grants",
    )
    imported_operation = models.ForeignKey(
        ImportedOperation,
        on_delete=models.PROTECT,
        related_name="grants",
    )
    exposure_mode = models.CharField(
        max_length=32,
        choices=OperationExposureMode.choices,
        default=OperationExposureMode.DIRECT,
    )
    action_policy = models.CharField(
        max_length=32,
        choices=OperationActionPolicy.choices,
        default=OperationActionPolicy.READ,
    )
    require_confirmation = models.BooleanField(default=False)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assistant_revision", "imported_operation"],
                name="unique_grant_per_revision_op",
            ),
        ]
        ordering = ["id"]

    def __str__(self) -> str:
        return (
            f"Grant({self.imported_operation.operation_key}, "
            f"{self.exposure_mode}, {self.action_policy})"
        )

    def save(self, *args, **kwargs) -> None:
        if self.action_policy == OperationActionPolicy.DESTRUCTIVE:
            self.require_confirmation = True
        super().save(*args, **kwargs)

    @property
    def effective_require_confirmation(self) -> bool:
        return bool(
            self.require_confirmation
            or self.action_policy == OperationActionPolicy.DESTRUCTIVE
        )


class OperationConfirmation(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="operation_confirmations",
    )
    actor = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="operation_confirmations",
    )
    integration = models.ForeignKey(
        ApiIntegration,
        on_delete=models.CASCADE,
        related_name="confirmations",
    )
    operation_key = models.CharField(max_length=512)
    arguments_digest = models.CharField(max_length=64)
    target_summary = models.TextField()
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=32,
        choices=ConfirmationStatus.choices,
        default=ConfirmationStatus.PENDING,
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Confirmation #{self.pk} ({self.operation_key}, {self.status})"


class OperationAttempt(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="operation_attempts",
    )
    actor = models.ForeignKey(
        "users.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="operation_attempts",
    )
    integration = models.ForeignKey(
        ApiIntegration,
        on_delete=models.CASCADE,
        related_name="attempts",
    )
    imported_operation = models.ForeignKey(
        ImportedOperation,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attempts",
    )
    operation_key = models.CharField(max_length=512)
    arguments_digest = models.CharField(max_length=64)
    deduplication_key = models.CharField(max_length=128, null=True, blank=True)
    idempotency_key = models.CharField(max_length=128, blank=True, default="")
    status = models.CharField(
        max_length=32,
        choices=AttemptStatus.choices,
    )
    http_status = models.IntegerField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True, default="")
    trace_id = models.CharField(max_length=64, db_index=True)
    sanitized_outcome = models.JSONField(default=dict, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "deduplication_key"],
                condition=Q(deduplication_key__isnull=False),
                name="unique_workspace_attempt_dedup_key",
            ),
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Attempt #{self.pk} ({self.operation_key}, {self.status})"
