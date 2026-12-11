"""DRF serializers for conversations, turns, workflow runs, and OpenAI chat completions adapter."""

from __future__ import annotations

from rest_framework import serializers

from apps.conversations.models import (
    Conversation,
    ConversationTurn,
    WorkflowRevision,
    WorkflowRun,
)


class ConversationCreateSerializer(serializers.Serializer):
    workspace_id = serializers.IntegerField(min_value=1)
    assistant_id = serializers.IntegerField(min_value=1)
    title = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )


class ConversationSerializer(serializers.ModelSerializer):
    workspace_id = serializers.IntegerField(read_only=True)
    owner_id = serializers.IntegerField(read_only=True)
    assistant_id = serializers.IntegerField(read_only=True)
    assistant_revision_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = Conversation
        fields = [
            "id",
            "workspace_id",
            "owner_id",
            "assistant_id",
            "assistant_revision_id",
            "title",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ConversationListItemSerializer(serializers.ModelSerializer):
    assistant_id = serializers.IntegerField(read_only=True)
    assistant_name = serializers.CharField(source="assistant.name", read_only=True)
    workspace_id = serializers.IntegerField(read_only=True)
    active_run_status = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            "id",
            "title",
            "assistant_id",
            "assistant_name",
            "workspace_id",
            "status",
            "updated_at",
            "active_run_status",
        ]
        read_only_fields = fields

    def get_active_run_status(self, obj: Conversation):
        return getattr(obj, "active_run_status", None)


class ConversationTurnSerializer(serializers.ModelSerializer):
    conversation_id = serializers.IntegerField(read_only=True)
    owner_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = ConversationTurn
        fields = [
            "id",
            "conversation_id",
            "owner_id",
            "client_turn_id",
            "sequence_number",
            "user_input",
            "assistant_text",
            "structured_events",
            "execution_status",
            "error_code",
            "created_at",
            "finished_at",
        ]
        read_only_fields = fields


class WorkflowRevisionSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkflowRevision
        fields = [
            "id",
            "workflow_key",
            "format_version",
            "version_number",
            "is_published",
            "published_at",
        ]
        read_only_fields = fields


class WorkflowRevisionDetailSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkflowRevision
        fields = [
            "id",
            "workflow_key",
            "version_number",
            "format_version",
            "definition",
            "referenced_operation_keys",
            "is_published",
            "published_at",
        ]
        read_only_fields = fields


class WorkflowDefinitionRequestSerializer(serializers.Serializer):
    definition = serializers.DictField(required=True)

    def to_internal_value(self, data):
        if (
            isinstance(data, dict)
            and "definition" not in data
            and any(
                key in data
                for key in ("format_version", "workflow_key", "steps", "start_step")
            )
        ):
            data = {"definition": data}
        return super().to_internal_value(data)


class WorkflowValidationIssueSerializer(serializers.Serializer):
    code = serializers.CharField()
    path = serializers.CharField(allow_blank=True)
    message = serializers.CharField()


class WorkflowValidationResponseSerializer(serializers.Serializer):
    valid = serializers.BooleanField()
    workflow_key = serializers.CharField(required=False, allow_null=True)
    referenced_operation_keys = serializers.ListField(
        child=serializers.CharField(),
        required=False,
    )
    errors = WorkflowValidationIssueSerializer(many=True)


class WorkflowRunSerializer(serializers.ModelSerializer):
    workspace_id = serializers.IntegerField(read_only=True)
    owner_id = serializers.IntegerField(read_only=True)
    conversation_id = serializers.IntegerField(read_only=True)
    workflow_key = serializers.CharField(
        source="workflow_revision.workflow_key", read_only=True
    )
    workflow_version = serializers.IntegerField(
        source="workflow_revision.version_number", read_only=True
    )
    pending_confirmation_id = serializers.IntegerField(read_only=True)
    pending_confirmation = serializers.SerializerMethodField()

    class Meta:
        model = WorkflowRun
        fields = [
            "id",
            "workspace_id",
            "owner_id",
            "conversation_id",
            "workflow_revision_id",
            "workflow_key",
            "workflow_version",
            "current_step",
            "status",
            "typed_state",
            "pending_prompt",
            "pending_confirmation_id",
            "pending_confirmation",
            "upstream_job_id",
            "result_data",
            "error_data",
            "version",
            "last_checked_at",
            "next_check_after",
            "check_attempts",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_pending_confirmation(self, obj: WorkflowRun):
        conf = obj.pending_confirmation
        if conf is None:
            return None
        return {
            "id": conf.id,
            "operation_key": conf.operation_key,
            "status": conf.status,
            "target_summary": conf.target_summary,
            "expires_at": conf.expires_at.isoformat(),
        }


class ConversationTurnRequestSerializer(serializers.Serializer):
    client_turn_id = serializers.CharField(max_length=128)
    message = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, default=""
    )
    workflow_key = serializers.CharField(
        max_length=128, required=False, allow_blank=True, allow_null=True, default=None
    )
    selection = serializers.DictField(required=False, allow_null=True, default=None)
    confirmation_action = serializers.ChoiceField(
        choices=["confirm", "cancel"],
        required=False,
        allow_null=True,
        default=None,
    )
    model = serializers.CharField(
        max_length=128, required=False, allow_blank=True, allow_null=True, default=None
    )

    def validate(self, attrs):
        has_message = bool((attrs.get("message") or "").strip())
        has_workflow = bool((attrs.get("workflow_key") or "").strip())
        has_selection = attrs.get("selection") is not None
        has_confirmation = attrs.get("confirmation_action") is not None
        if not (has_message or has_workflow or has_selection or has_confirmation):
            raise serializers.ValidationError(
                "Provide at least one of 'message', 'workflow_key', 'selection', or 'confirmation_action'."
            )
        return attrs


class WorkflowStatusCheckRequestSerializer(serializers.Serializer):
    force = serializers.BooleanField(required=False, default=False)


class OpenAIMessageInputSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=["system", "user", "assistant"])
    content = serializers.CharField(allow_blank=True)


class OpenAIChatCompletionsRequestSerializer(serializers.Serializer):
    model = serializers.CharField(
        max_length=128, required=False, allow_blank=True, allow_null=True, default=None
    )
    messages = OpenAIMessageInputSerializer(many=True, min_length=1)
    stream = serializers.BooleanField(required=False, default=False)
    assistant_id = serializers.IntegerField(
        min_value=1, required=False, allow_null=True
    )
    conversation_id = serializers.IntegerField(
        min_value=1, required=False, allow_null=True
    )
    client_turn_id = serializers.CharField(
        max_length=128, required=False, allow_blank=True, default=""
    )
