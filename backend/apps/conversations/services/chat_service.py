"""Conversation lifecycle, atomic turn deduplication, workflow routing, and direct-tool chat loop."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

import httpx
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max, OuterRef, QuerySet, Subquery
from django.utils import timezone

from apps.conversations.models import (
    Conversation,
    ConversationStatus,
    ConversationTurn,
    TERMINAL_WORKFLOW_RUN_STATUSES,
    TurnExecutionStatus,
    WorkflowRevision,
    WorkflowRun,
    WorkflowRunStatus,
)
from apps.conversations.providers.openai_adapter import (
    OpenAIProviderAdapter,
    ProviderError,
    build_openai_tools_for_revision,
)
from apps.conversations.services.workflow_runner_service import (
    start_or_resume_workflow_run,
)
from apps.integrations.models import Assistant, AttemptStatus
from apps.integrations.services.executor_service import (
    ExecutionContext,
    execute_operation,
    sanitize_for_audit,
)
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces

logger = logging.getLogger(__name__)

_MAX_DIRECT_TOOL_ITERATIONS = 5
_REPORT_INTENT_RE = re.compile(
    r"(?i)\b(create|generate|build|run|make|start)\b.*\b(report|workflow)\b"
)
_CONFIRM_WORDS = frozenset({"confirm", "yes", "approve", "approved", "submit", "ok"})
_CANCEL_WORDS = frozenset({"cancel", "no", "abort", "stop", "reject"})


class ConversationError(Exception):
    """Domain error raised by conversation services."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "CONVERSATION_ERROR",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code


def create_conversation(
    *,
    workspace,
    owner,
    assistant: Assistant,
    title: str = "",
) -> Conversation:
    """Create a workspace-scoped Conversation pinned to the assistant's active revision."""
    if assistant.workspace_id != workspace.pk:
        raise ConversationError(
            "Assistant does not belong to the requested workspace.",
            error_code="WORKSPACE_MISMATCH",
            status_code=403,
        )

    if assistant.active_revision_id is None:
        raise ConversationError(
            "Assistant does not have an active published revision.",
            error_code="ASSISTANT_NOT_PUBLISHED",
            status_code=400,
        )

    return Conversation.objects.create(
        workspace=workspace,
        owner=owner,
        assistant=assistant,
        assistant_revision_id=assistant.active_revision_id,
        title=(title or "").strip()[:255],
        status=ConversationStatus.ACTIVE,
    )


def list_conversations_for_user(
    user,
    *,
    workspace_id: Optional[int | str] = None,
    assistant_id: Optional[int | str] = None,
) -> QuerySet[Conversation]:
    """List workspace-scoped conversations owned by the caller with annotated active_run_status."""
    active_run_subquery = (
        WorkflowRun.objects.filter(conversation_id=OuterRef("pk"))
        .exclude(status__in=TERMINAL_WORKFLOW_RUN_STATUSES)
        .order_by("-created_at", "-id")
        .values("status")[:1]
    )
    qs = filter_queryset_for_user_workspaces(
        Conversation.objects.select_related("workspace", "assistant").annotate(
            active_run_status=Subquery(active_run_subquery)
        ),
        user,
        workspace_field="workspace_id",
        workspace_id=workspace_id,
    )
    if not getattr(user, "is_superuser", False):
        qs = qs.filter(owner_id=user.pk)
    if assistant_id is not None and str(assistant_id).strip() != "":
        qs = qs.filter(assistant_id=assistant_id)
    return qs.order_by("-updated_at", "-id")


def get_conversation_state(conversation: Conversation) -> dict[str, Any]:
    """Load full reload state for a conversation with minimal constant queries."""
    conv = (
        Conversation.objects.select_related(
            "workspace",
            "owner",
            "assistant",
            "assistant_revision",
        )
        .filter(pk=conversation.pk)
        .first()
    )
    if conv is None:
        raise ConversationError(
            "Conversation not found.",
            error_code="CONVERSATION_NOT_FOUND",
            status_code=404,
        )

    turns = list(
        ConversationTurn.objects.filter(conversation_id=conv.pk).order_by(
            "sequence_number", "id"
        )
    )
    runs = list(
        WorkflowRun.objects.select_related(
            "workflow_revision",
            "pending_confirmation",
        )
        .filter(conversation_id=conv.pk)
        .order_by("-created_at", "-id")[:10]
    )
    active_run = next(
        (r for r in runs if r.status not in TERMINAL_WORKFLOW_RUN_STATUSES),
        None,
    )
    latest_run = active_run or (runs[0] if runs else None)

    pending_confirmation_data: Optional[dict[str, Any]] = None
    if active_run is not None and active_run.pending_confirmation is not None:
        conf = active_run.pending_confirmation
        pending_confirmation_data = {
            "id": conf.id,
            "operation_key": conf.operation_key,
            "status": conf.status,
            "target_summary": conf.target_summary,
            "expires_at": conf.expires_at.isoformat(),
        }

    return {
        "conversation": conv,
        "turns": turns,
        "active_workflow_run": active_run,
        "latest_workflow_run": latest_run,
        "pending_prompt": active_run.pending_prompt if active_run is not None else None,
        "pending_confirmation": pending_confirmation_data,
    }


def _find_matching_published_workflow(
    conversation: Conversation,
    message: Optional[str],
) -> Optional[str]:
    if not message or not _REPORT_INTENT_RE.search(message):
        return None
    published = (
        WorkflowRevision.objects.filter(
            workspace_id=conversation.workspace_id,
            assistant_id=conversation.assistant_id,
            is_published=True,
        )
        .order_by("-version_number", "-id")
        .first()
    )
    return published.workflow_key if published is not None else None


def _coerce_message_to_workflow_selection(
    active_run: WorkflowRun,
    message: Optional[str],
) -> Optional[dict[str, Any]]:
    """Allow plain single-field text answers when a workflow is WAITING_INPUT."""
    if not message or not message.strip():
        return None
    prompt = active_run.pending_prompt or {}
    fields = prompt.get("fields") or []
    if len(fields) == 1 and isinstance(fields[0], dict) and fields[0].get("name"):
        return {fields[0]["name"]: message.strip()}
    return None


def _coerce_message_to_confirmation(message: Optional[str]) -> Optional[str]:
    if not message or not message.strip():
        return None
    lowered = message.strip().lower()
    if lowered in _CONFIRM_WORDS:
        return "confirm"
    if lowered in _CANCEL_WORDS:
        return "cancel"
    return message.strip()


def _build_prior_chat_messages(
    conversation: Conversation,
    exclude_turn_id: int,
    current_message: str,
    secrets_to_strip: list[str],
) -> list[dict[str, Any]]:
    prior_turns = (
        ConversationTurn.objects.filter(
            conversation_id=conversation.id,
            execution_status=TurnExecutionStatus.COMPLETED,
        )
        .exclude(id=exclude_turn_id)
        .order_by("sequence_number", "id")[:20]
    )
    messages: list[dict[str, Any]] = []
    for prior in prior_turns:
        prior_msg = (prior.user_input or {}).get("message")
        if prior_msg:
            messages.append(
                {
                    "role": "user",
                    "content": sanitize_for_audit(str(prior_msg), secrets_to_strip),
                }
            )
        if prior.assistant_text:
            messages.append(
                {
                    "role": "assistant",
                    "content": sanitize_for_audit(
                        prior.assistant_text, secrets_to_strip
                    ),
                }
            )
    messages.append(
        {
            "role": "user",
            "content": sanitize_for_audit(current_message, secrets_to_strip),
        }
    )
    return messages


def _build_secrets_to_strip(
    *,
    upstream_bearer_token: Optional[str] = None,
    provider_api_key: Optional[str] = None,
) -> list[str]:
    """Collect request-scoped and configured secrets that must never be persisted or logged."""
    secrets: list[str] = []
    for candidate in (
        upstream_bearer_token,
        provider_api_key,
        getattr(settings, "OPENAI_API_KEY", ""),
    ):
        if candidate and isinstance(candidate, str) and candidate.strip():
            cleaned = candidate.strip()
            if cleaned not in secrets:
                secrets.append(cleaned)
    return secrets


def _run_direct_tool_chat_loop(
    conversation: Conversation,
    *,
    turn: ConversationTurn,
    actor,
    message: str,
    upstream_bearer_token: Optional[str],
    provider_api_key: Optional[str] = None,
    provider_base_url: Optional[str] = None,
    model_override: Optional[str] = None,
    provider: Optional[OpenAIProviderAdapter],
    http_client: Optional[httpx.Client],
    resolver=None,
) -> tuple[str, list[dict[str, Any]], str, str]:
    """Run the bounded OpenAI direct-tool loop enforcing DIRECT-only server tool dispatch."""
    secrets_to_strip = _build_secrets_to_strip(
        upstream_bearer_token=upstream_bearer_token,
        provider_api_key=provider_api_key,
    )
    if provider is not None:
        adapter = provider
    elif provider_api_key is not None or provider_base_url is not None:
        adapter = OpenAIProviderAdapter(
            api_key=provider_api_key,
            base_url=provider_base_url,
        )
    else:
        adapter = OpenAIProviderAdapter()

    assistant = (
        Assistant.objects.select_related("active_revision")
        .filter(pk=conversation.assistant_id)
        .first()
    )
    active_revision = (
        assistant.active_revision
        if assistant is not None and assistant.active_revision_id is not None
        else conversation.assistant_revision
    )
    tools = build_openai_tools_for_revision(active_revision)
    effective_model_settings = dict(active_revision.model_settings or {})
    if model_override and model_override.strip():
        effective_model_settings["model"] = model_override.strip()

    messages = _build_prior_chat_messages(
        conversation,
        exclude_turn_id=turn.id,
        current_message=message,
        secrets_to_strip=secrets_to_strip,
    )

    events: list[dict[str, Any]] = []
    assistant_text = ""
    execution_status = TurnExecutionStatus.COMPLETED
    error_code = ""

    for _iteration in range(_MAX_DIRECT_TOOL_ITERATIONS):
        try:
            response = adapter.run_completion(
                system_prompt=active_revision.system_prompt,
                messages=messages,
                tools=tools,
                model_settings=effective_model_settings,
                secrets_to_strip=secrets_to_strip,
            )
        except ProviderError as exc:
            safe_message = sanitize_for_audit(exc.message, secrets_to_strip)
            events.append(
                {
                    "type": "error",
                    "code": exc.error_code,
                    "message": safe_message,
                }
            )
            assistant_text = safe_message
            execution_status = TurnExecutionStatus.FAILED
            error_code = exc.error_code
            return assistant_text, events, execution_status, error_code

        if not response.tool_calls:
            assistant_text = response.text
            if assistant_text:
                events.append({"type": "message.delta", "content": assistant_text})
            return assistant_text, events, execution_status, error_code

        # Record the assistant's tool call request in message history.
        messages.append(
            {
                "role": "assistant",
                "content": response.text or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": tc.raw_arguments
                            or json.dumps(tc.arguments, sort_keys=True),
                        },
                    }
                    for tc in response.tool_calls
                ],
            }
        )

        for tc in response.tool_calls:
            events.append(
                {
                    "type": "tool.called",
                    "call_id": tc.id,
                    "tool_name": tc.name,
                }
            )
            exec_result = execute_operation(
                ExecutionContext(
                    workspace_id=conversation.workspace_id,
                    actor=actor,
                    assistant=conversation.assistant,
                    caller_context="direct_chat",
                    upstream_bearer_token=upstream_bearer_token,
                    deduplication_key=f"turn:{turn.id}:call:{tc.id}"[:128],
                ),
                operation_key_or_id=tc.name,
                arguments=tc.arguments,
                http_client=http_client,
                resolver=resolver,
            )

            if exec_result.status == AttemptStatus.REAUTH_REQUIRED:
                events.append(
                    {
                        "type": "error",
                        "code": "UPSTREAM_AUTH_REQUIRED",
                        "message": exec_result.message,
                        "tool_name": tc.name,
                        "trace_id": exec_result.trace_id,
                    }
                )
                assistant_text = exec_result.message
                execution_status = TurnExecutionStatus.REAUTH_REQUIRED
                error_code = "UPSTREAM_AUTH_REQUIRED"
                return assistant_text, events, execution_status, error_code

            events.append(
                {
                    "type": "tool.result",
                    "call_id": tc.id,
                    "tool_name": tc.name,
                    "ok": exec_result.ok,
                    "error_code": exec_result.error_code,
                    "trace_id": exec_result.trace_id,
                }
            )
            tool_payload = (
                {"ok": True, "data": exec_result.data}
                if exec_result.ok
                else {
                    "ok": False,
                    "error_code": exec_result.error_code,
                    "message": exec_result.message,
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": json.dumps(
                        sanitize_for_audit(tool_payload, secrets_to_strip),
                        sort_keys=True,
                        default=str,
                    ),
                }
            )

    # Exceeded bounded tool call iterations.
    fallback_msg = (
        "Reached maximum tool-call iterations for a single turn without a final reply."
    )
    events.append(
        {
            "type": "error",
            "code": "MAX_TOOL_ITERATIONS_EXCEEDED",
            "message": fallback_msg,
        }
    )
    return (
        fallback_msg,
        events,
        TurnExecutionStatus.FAILED,
        "MAX_TOOL_ITERATIONS_EXCEEDED",
    )


def handle_conversation_turn(
    conversation: Conversation,
    *,
    actor,
    client_turn_id: str,
    message: Optional[str] = None,
    workflow_key: Optional[str] = None,
    selection: Optional[dict[str, Any]] = None,
    confirmation_action: Optional[str] = None,
    upstream_bearer_token: Optional[str] = None,
    provider_api_key: Optional[str] = None,
    provider_base_url: Optional[str] = None,
    model_override: Optional[str] = None,
    provider: Optional[OpenAIProviderAdapter] = None,
    http_client: Optional[httpx.Client] = None,
    resolver=None,
) -> tuple[ConversationTurn, bool]:
    """Execute or deduplicate a single conversation turn and persist its final outcome.

    Returns (turn, is_duplicate). Final ConversationTurn state is persisted before returning
    so SSE client disconnects never lose state or replay mutations on retry.
    """
    cleaned_turn_id = (client_turn_id or "").strip()
    if not cleaned_turn_id:
        raise ConversationError(
            "client_turn_id is required.",
            error_code="MISSING_CLIENT_TURN_ID",
            status_code=400,
        )

    secrets_to_strip = _build_secrets_to_strip(
        upstream_bearer_token=upstream_bearer_token,
        provider_api_key=provider_api_key,
    )
    sanitized_user_input = sanitize_for_audit(
        {
            "message": message or "",
            "workflow_key": workflow_key or "",
            "selection": selection,
            "confirmation_action": confirmation_action or "",
        },
        secrets_to_strip,
    )

    try:
        with transaction.atomic():
            max_seq = (
                ConversationTurn.objects.filter(conversation=conversation).aggregate(
                    max_s=Max("sequence_number")
                )["max_s"]
                or 0
            )
            turn = ConversationTurn.objects.create(
                conversation=conversation,
                owner=actor,
                client_turn_id=cleaned_turn_id,
                sequence_number=max_seq + 1,
                user_input=sanitized_user_input,
                execution_status=TurnExecutionStatus.PENDING,
            )
    except IntegrityError:
        existing = ConversationTurn.objects.get(
            conversation=conversation,
            client_turn_id=cleaned_turn_id,
        )
        return existing, True

    events: list[dict[str, Any]] = []
    assistant_text = ""
    execution_status = TurnExecutionStatus.COMPLETED
    error_code = ""

    active_run = (
        WorkflowRun.objects.select_related(
            "workflow_revision",
            "pending_confirmation",
        )
        .filter(conversation=conversation)
        .exclude(status__in=TERMINAL_WORKFLOW_RUN_STATUSES)
        .order_by("-created_at", "-id")
        .first()
    )

    should_route_workflow = False
    target_run: Optional[WorkflowRun] = None
    target_workflow_key = (workflow_key or "").strip() or None

    if target_workflow_key is not None:
        should_route_workflow = True
        if (
            active_run is not None
            and active_run.workflow_revision.workflow_key == target_workflow_key
            and active_run.status != WorkflowRunStatus.QUEUED
        ):
            target_run = active_run
    elif active_run is not None and active_run.status != WorkflowRunStatus.QUEUED:
        should_route_workflow = True
        target_run = active_run
    elif active_run is None:
        inferred_key = _find_matching_published_workflow(conversation, message)
        if inferred_key is not None:
            should_route_workflow = True
            target_workflow_key = inferred_key

    try:
        if should_route_workflow:
            effective_selection = selection
            effective_confirmation = confirmation_action

            if target_run is not None:
                if (
                    target_run.status == WorkflowRunStatus.WAITING_INPUT
                    and effective_selection is None
                ):
                    effective_selection = _coerce_message_to_workflow_selection(
                        target_run, message
                    )
                elif (
                    target_run.status == WorkflowRunStatus.WAITING_CONFIRMATION
                    and effective_confirmation is None
                ):
                    effective_confirmation = _coerce_message_to_confirmation(message)

            outcome = start_or_resume_workflow_run(
                conversation,
                actor=actor,
                workflow_key=target_workflow_key,
                run=target_run,
                user_input=effective_selection,
                confirmation_decision=effective_confirmation,
                upstream_bearer_token=upstream_bearer_token,
                client_turn_id=cleaned_turn_id,
                http_client=http_client,
                resolver=resolver,
            )
            events = list(outcome.events)
            assistant_text = outcome.assistant_text
            execution_status = outcome.execution_status
            error_code = outcome.error_code
            if assistant_text:
                events.append({"type": "message.delta", "content": assistant_text})
        else:
            if not (message or "").strip():
                assistant_text = "Please enter a message or select a workflow."
                events.append({"type": "message.delta", "content": assistant_text})
            else:
                (
                    assistant_text,
                    events,
                    execution_status,
                    error_code,
                ) = _run_direct_tool_chat_loop(
                    conversation,
                    turn=turn,
                    actor=actor,
                    message=message or "",
                    upstream_bearer_token=upstream_bearer_token,
                    provider_api_key=provider_api_key,
                    provider_base_url=provider_base_url,
                    model_override=model_override,
                    provider=provider,
                    http_client=http_client,
                    resolver=resolver,
                )
    except Exception as exc:
        # Persist failed turn state cleanly before re-raising domain/concurrency errors.
        err_code_val = getattr(exc, "error_code", "TURN_EXECUTION_ERROR")
        err_msg_val = sanitize_for_audit(
            getattr(exc, "message", str(exc)),
            secrets_to_strip,
        )
        turn.assistant_text = err_msg_val
        turn.structured_events = [
            {"type": "error", "code": err_code_val, "message": err_msg_val},
            {
                "type": "turn.completed",
                "turn_id": turn.id,
                "client_turn_id": turn.client_turn_id,
                "execution_status": TurnExecutionStatus.FAILED,
            },
        ]
        turn.execution_status = TurnExecutionStatus.FAILED
        turn.error_code = err_code_val
        turn.finished_at = timezone.now()
        turn.save(
            update_fields=[
                "assistant_text",
                "structured_events",
                "execution_status",
                "error_code",
                "finished_at",
                "updated_at",
            ]
        )
        raise

    events.append(
        {
            "type": "turn.completed",
            "turn_id": turn.id,
            "client_turn_id": turn.client_turn_id,
            "execution_status": execution_status,
        }
    )

    sanitized_text = sanitize_for_audit(assistant_text, secrets_to_strip)
    sanitized_events = sanitize_for_audit(events, secrets_to_strip)

    turn.assistant_text = sanitized_text
    turn.structured_events = sanitized_events
    turn.execution_status = execution_status
    turn.error_code = error_code
    turn.finished_at = timezone.now()
    turn.save(
        update_fields=[
            "assistant_text",
            "structured_events",
            "execution_status",
            "error_code",
            "finished_at",
            "updated_at",
        ]
    )
    return turn, False
