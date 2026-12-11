from __future__ import annotations

import json

from django import forms
from django.contrib import admin
from django.db.models import Max
from django.utils import timezone

from apps.conversations.models import (
    Conversation,
    ConversationTurn,
    WorkflowRevision,
    WorkflowRun,
)
from apps.conversations.services.workflow_publish_service import (
    WorkflowValidationError,
    validate_workflow_for_assistant,
)
from apps.integrations.admin import WorkspaceScopedAdminMixin
from apps.integrations.models import Assistant, OperationConfirmation
from apps.users.models import Organization
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces


class ConversationWorkspaceScopedAdminMixin(WorkspaceScopedAdminMixin):
    """Extend workspace FK scoping for conversation & workflow models."""

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        extra_scope_map = {
            "conversation": (Conversation.objects.all(), "workspace_id"),
            "workflow_revision": (WorkflowRevision.objects.all(), "workspace_id"),
            "pending_confirmation": (
                OperationConfirmation.objects.all(),
                "workspace_id",
            ),
            "workspace": (Organization.objects.all(), "id"),
            "assistant": (Assistant.objects.all(), "workspace_id"),
        }
        if db_field.name in extra_scope_map:
            base_qs, ws_field = extra_scope_map[db_field.name]
            kwargs["queryset"] = filter_queryset_for_user_workspaces(
                base_qs,
                request.user,
                workspace_field=ws_field,
            )
            return admin.ModelAdmin.formfield_for_foreignkey(
                self, db_field, request, **kwargs
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class WorkflowRevisionAdminForm(forms.ModelForm):
    """Admin form with immediate publish-time static validation of workflow JSON."""

    workflow_key = forms.CharField(required=False, max_length=128)
    format_version = forms.CharField(required=False, max_length=16, initial="1.0")
    version_number = forms.IntegerField(required=False, min_value=1)

    class Meta:
        model = WorkflowRevision
        fields = [
            "workspace",
            "assistant",
            "workflow_key",
            "format_version",
            "version_number",
            "definition",
            "is_published",
        ]
        widgets = {
            "definition": forms.Textarea(
                attrs={"rows": 20, "cols": 100, "style": "font-family:monospace;"}
            )
        }

    def clean(self):
        cleaned = super().clean()
        assistant = cleaned.get("assistant")
        workspace = cleaned.get("workspace")
        raw_definition = cleaned.get("definition")

        if assistant is None:
            return cleaned

        if workspace is not None and assistant.workspace_id != workspace.pk:
            raise forms.ValidationError(
                {
                    "assistant": (
                        "Selected assistant does not belong to the chosen workspace."
                    )
                }
            )
        if workspace is None:
            cleaned["workspace"] = assistant.workspace

        if isinstance(raw_definition, str):
            try:
                raw_definition = json.loads(raw_definition)
            except ValueError as exc:
                raise forms.ValidationError(
                    {"definition": f"Invalid JSON: {exc}"}
                ) from exc

        if not isinstance(raw_definition, dict):
            raise forms.ValidationError(
                {"definition": "Workflow definition must be a valid JSON object."}
            )

        try:
            parsed_def, referenced_keys = validate_workflow_for_assistant(
                assistant,
                raw_definition,
            )
        except WorkflowValidationError as exc:
            error_lines = [
                f"[{err.get('path') or 'root'}] ({err.get('code')}): {err.get('message')}"
                for err in exc.errors
            ]
            raise forms.ValidationError(
                {
                    "definition": (
                        f"{exc.message} " + "; ".join(error_lines)
                        if error_lines
                        else exc.message
                    )
                }
            ) from exc

        cleaned["definition"] = raw_definition
        cleaned["workflow_key"] = parsed_def.workflow_key
        cleaned["format_version"] = parsed_def.format_version
        cleaned["_referenced_operation_keys"] = referenced_keys

        if not cleaned.get("version_number"):
            max_ver = (
                WorkflowRevision.objects.filter(
                    assistant=assistant,
                    workflow_key=parsed_def.workflow_key,
                ).aggregate(max_v=Max("version_number"))["max_v"]
                or 0
            )
            cleaned["version_number"] = max_ver + 1

        return cleaned

    def save(self, commit=True):
        instance: WorkflowRevision = super().save(commit=False)
        instance.workspace_id = instance.assistant.workspace_id
        instance.workflow_key = self.cleaned_data["workflow_key"]
        instance.format_version = self.cleaned_data["format_version"]
        instance.version_number = self.cleaned_data["version_number"]
        instance.referenced_operation_keys = self.cleaned_data.get(
            "_referenced_operation_keys", []
        )
        if instance.is_published and instance.published_at is None:
            instance.published_at = timezone.now()
        if commit:
            instance.save()
        return instance


@admin.register(WorkflowRevision)
class WorkflowRevisionAdmin(ConversationWorkspaceScopedAdminMixin, admin.ModelAdmin):
    form = WorkflowRevisionAdminForm
    workspace_field = "workspace_id"
    select_related_fields = ("workspace", "assistant", "published_by")
    list_display = (
        "id",
        "workflow_key",
        "version_number",
        "assistant",
        "workspace",
        "is_published",
        "published_by",
        "published_at",
    )
    list_filter = ("is_published", "workspace", "format_version")
    search_fields = ("workflow_key", "assistant__name")
    readonly_fields = (
        "referenced_operation_keys",
        "published_by",
        "published_at",
        "created_at",
        "updated_at",
    )

    def save_model(self, request, obj, form, change):
        if obj.is_published and obj.published_by_id is None:
            obj.published_by = request.user
            obj.published_at = obj.published_at or timezone.now()
        super().save_model(request, obj, form, change)


@admin.register(Conversation)
class ConversationAdmin(ConversationWorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "workspace_id"
    select_related_fields = ("workspace", "owner", "assistant", "assistant_revision")
    list_display = (
        "id",
        "title",
        "workspace",
        "owner",
        "assistant",
        "status",
        "created_at",
    )
    list_filter = ("status", "workspace")
    search_fields = ("title", "owner__email", "assistant__name")
    readonly_fields = ("created_at", "updated_at")


@admin.register(ConversationTurn)
class ConversationTurnAdmin(ConversationWorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "conversation__workspace_id"
    select_related_fields = ("conversation", "conversation__workspace", "owner")
    list_display = (
        "id",
        "conversation",
        "sequence_number",
        "client_turn_id",
        "owner",
        "execution_status",
        "error_code",
        "finished_at",
    )
    list_filter = ("execution_status", "error_code")
    search_fields = ("client_turn_id", "owner__email", "assistant_text")
    readonly_fields = (
        "conversation",
        "owner",
        "client_turn_id",
        "sequence_number",
        "user_input",
        "assistant_text",
        "structured_events",
        "execution_status",
        "error_code",
        "created_at",
        "finished_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(WorkflowRun)
class WorkflowRunAdmin(ConversationWorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "workspace_id"
    select_related_fields = (
        "workspace",
        "owner",
        "conversation",
        "workflow_revision",
        "pending_confirmation",
    )
    list_display = (
        "id",
        "workflow_revision",
        "workspace",
        "owner",
        "current_step",
        "status",
        "version",
        "upstream_job_id",
        "check_attempts",
        "last_checked_at",
        "updated_at",
    )
    list_filter = ("status", "workspace")
    search_fields = (
        "upstream_job_id",
        "current_step",
        "owner__email",
        "workflow_revision__workflow_key",
    )
    readonly_fields = (
        "workspace",
        "owner",
        "conversation",
        "workflow_revision",
        "current_step",
        "status",
        "version",
        "claim_token",
        "claimed_at",
        "upstream_job_id",
        "typed_state",
        "pending_prompt",
        "pending_confirmation",
        "result_data",
        "error_data",
        "last_checked_at",
        "next_check_after",
        "check_attempts",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
