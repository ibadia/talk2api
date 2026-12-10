from __future__ import annotations

from django.db import models
from django.utils.translation import gettext_lazy as _

from utils.choices.choices import BaseChoices
from utils.db.models import BaseModel


class ConversationStatus(BaseChoices):
    ACTIVE = "active", _("Active")
    ARCHIVED = "archived", _("Archived")


class TurnExecutionStatus(BaseChoices):
    PENDING = "pending", _("Pending")
    COMPLETED = "completed", _("Completed")
    FAILED = "failed", _("Failed")
    REAUTH_REQUIRED = "reauth_required", _("Reauth Required")


class WorkflowRunStatus(BaseChoices):
    RUNNING = "running", _("Running")
    WAITING_INPUT = "waiting_input", _("Waiting Input")
    WAITING_CONFIRMATION = "waiting_confirmation", _("Waiting Confirmation")
    QUEUED = "queued", _("Queued")
    REAUTH_REQUIRED = "reauth_required", _("Reauth Required")
    UNKNOWN_OUTCOME = "unknown_outcome", _("Unknown Outcome")
    COMPLETED = "completed", _("Completed")
    FAILED = "failed", _("Failed")
    CANCELLED = "cancelled", _("Cancelled")


TERMINAL_WORKFLOW_RUN_STATUSES = frozenset(
    {
        WorkflowRunStatus.COMPLETED,
        WorkflowRunStatus.FAILED,
        WorkflowRunStatus.CANCELLED,
    }
)


class WorkflowRevision(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="workflow_revisions",
    )
    assistant = models.ForeignKey(
        "integrations.Assistant",
        on_delete=models.CASCADE,
        related_name="workflow_revisions",
    )
    workflow_key = models.CharField(max_length=128)
    format_version = models.CharField(max_length=16, default="1.0")
    version_number = models.PositiveIntegerField()
    definition = models.JSONField()
    referenced_operation_keys = models.JSONField(default=list, blank=True)
    is_published = models.BooleanField(default=False)
    published_by = models.ForeignKey(
        "users.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_workflow_revisions",
    )
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assistant", "workflow_key", "version_number"],
                name="unique_workflow_revision_version",
            ),
        ]
        ordering = ["-version_number", "-id"]

    def __str__(self) -> str:
        return f"{self.workflow_key} v{self.version_number} (assistant={self.assistant_id})"


class Conversation(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="conversations",
    )
    owner = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="conversations",
    )
    assistant = models.ForeignKey(
        "integrations.Assistant",
        on_delete=models.PROTECT,
        related_name="conversations",
    )
    assistant_revision = models.ForeignKey(
        "integrations.AssistantRevision",
        on_delete=models.PROTECT,
        related_name="conversations",
    )
    title = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=32,
        choices=ConversationStatus.choices,
        default=ConversationStatus.ACTIVE,
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Conversation #{self.pk} ({self.title or self.status})"


class ConversationTurn(BaseModel):
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="turns",
    )
    owner = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="conversation_turns",
    )
    client_turn_id = models.CharField(max_length=128)
    sequence_number = models.PositiveIntegerField()
    user_input = models.JSONField(default=dict, blank=True)
    assistant_text = models.TextField(blank=True, default="")
    structured_events = models.JSONField(default=list, blank=True)
    execution_status = models.CharField(
        max_length=32,
        choices=TurnExecutionStatus.choices,
        default=TurnExecutionStatus.PENDING,
    )
    error_code = models.CharField(max_length=64, blank=True, default="")
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "client_turn_id"],
                name="unique_conversation_client_turn_id",
            ),
        ]
        ordering = ["sequence_number", "id"]

    def __str__(self) -> str:
        return f"Turn #{self.sequence_number} (conv={self.conversation_id}, {self.execution_status})"


class WorkflowRun(BaseModel):
    workspace = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        related_name="workflow_runs",
    )
    owner = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="workflow_runs",
    )
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="workflow_runs",
    )
    workflow_revision = models.ForeignKey(
        WorkflowRevision,
        on_delete=models.PROTECT,
        related_name="runs",
    )
    current_step = models.CharField(max_length=128)
    status = models.CharField(
        max_length=32,
        choices=WorkflowRunStatus.choices,
        default=WorkflowRunStatus.RUNNING,
    )
    typed_state = models.JSONField(default=dict, blank=True)
    pending_prompt = models.JSONField(null=True, blank=True)
    pending_confirmation = models.ForeignKey(
        "integrations.OperationConfirmation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="workflow_runs",
    )
    upstream_job_id = models.CharField(max_length=255, blank=True, default="")
    result_data = models.JSONField(null=True, blank=True)
    error_data = models.JSONField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    claim_token = models.CharField(max_length=64, null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    next_check_after = models.DateTimeField(null=True, blank=True)
    check_attempts = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return (
            f"WorkflowRun #{self.pk} ({self.workflow_revision.workflow_key}, "
            f"step={self.current_step}, status={self.status}, v={self.version})"
        )

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_WORKFLOW_RUN_STATUSES
