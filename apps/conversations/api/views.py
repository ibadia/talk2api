"""Thin DRF API views for conversations, ASGI SSE turns, workflow runs, and OpenAI adapter."""

from __future__ import annotations

import time
import uuid
from typing import Optional

from django.conf import settings
from django.http import StreamingHttpResponse
from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.conversations.api.renderers import EventStreamRenderer
from apps.conversations.api.serializers import (
    ConversationCreateSerializer,
    ConversationListItemSerializer,
    ConversationSerializer,
    ConversationTurnRequestSerializer,
    ConversationTurnSerializer,
    OpenAIChatCompletionsRequestSerializer,
    WorkflowDefinitionRequestSerializer,
    WorkflowRevisionDetailSerializer,
    WorkflowRunSerializer,
    WorkflowStatusCheckRequestSerializer,
    WorkflowValidationResponseSerializer,
)
from apps.conversations.api.sse import (
    stream_events_async,
    stream_openai_chat_chunks_async,
)
from apps.conversations.models import Conversation, WorkflowRun
from apps.conversations.services.chat_service import (
    ConversationError,
    create_conversation,
    get_conversation_state,
    handle_conversation_turn,
    list_conversations_for_user,
)
from apps.conversations.services.workflow_publish_service import (
    WorkflowValidationError,
    dry_run_validate_workflow_for_assistant,
    get_accessible_assistant_for_user,
    list_published_workflows_for_assistant,
    publish_workflow_revision,
)
from apps.conversations.services.workflow_runner_service import (
    ConcurrentRunClaimError,
    WorkflowAccessDeniedError,
    WorkflowNotFoundError,
    WorkflowRunnerError,
    check_workflow_run_status,
)
from apps.integrations.models import Assistant
from apps.users.models import Organization
from apps.users.permissions import IsWorkspaceAdmin, IsWorkspaceMember
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces
from utils.pagination import CorePagination
from utils.response.resp import APIResponse

_UPSTREAM_AUTH_SWAGGER_PARAM = openapi.Parameter(
    "X-Upstream-Authorization",
    openapi.IN_HEADER,
    description=(
        "Optional caller upstream bearer token (e.g. 'Bearer <token>') forwarded only to "
        "approved integration origins and never logged, persisted, or sent to the LLM provider."
    ),
    type=openapi.TYPE_STRING,
    required=False,
)
_PROVIDER_API_KEY_SWAGGER_PARAM = openapi.Parameter(
    "X-Provider-Api-Key",
    openapi.IN_HEADER,
    description=(
        "Optional request-scoped OpenAI/OpenRouter API key used in memory for this turn only "
        "and never persisted or logged."
    ),
    type=openapi.TYPE_STRING,
    required=False,
)
_PROVIDER_BASE_URL_SWAGGER_PARAM = openapi.Parameter(
    "X-Provider-Base-Url",
    openapi.IN_HEADER,
    description=(
        "Optional request-scoped LLM provider base URL override (must match "
        "CHATBOT_ALLOWED_PROVIDER_BASE_URLS, e.g. https://openrouter.ai/api/v1)."
    ),
    type=openapi.TYPE_STRING,
    required=False,
)
_PROVIDER_MODEL_SWAGGER_PARAM = openapi.Parameter(
    "X-Provider-Model",
    openapi.IN_HEADER,
    description=(
        "Optional request-scoped LLM model override (e.g. openai/gpt-4o or openai/gpt-5). "
        "Overridden by body 'model' when both are supplied."
    ),
    type=openapi.TYPE_STRING,
    required=False,
)


def extract_upstream_bearer_token(request) -> Optional[str]:
    """Extract optional upstream bearer token from configured request header without persisting it."""
    header_key = getattr(
        settings,
        "CHATBOT_UPSTREAM_AUTH_HEADER",
        "HTTP_X_UPSTREAM_AUTHORIZATION",
    )
    raw = request.META.get(header_key, "")
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned or None


def extract_provider_api_key(request) -> Optional[str]:
    """Extract optional request-scoped LLM provider API key from header without persisting it."""
    raw = request.META.get("HTTP_X_PROVIDER_API_KEY", "")
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned or None


def extract_provider_base_url(request) -> Optional[str]:
    """Extract optional request-scoped LLM provider base URL from header."""
    raw = request.META.get("HTTP_X_PROVIDER_BASE_URL", "")
    if not raw or not isinstance(raw, str):
        return None
    return raw.strip() or None


def extract_provider_model(request) -> Optional[str]:
    """Extract optional request-scoped LLM model override from header."""
    raw = request.META.get("HTTP_X_PROVIDER_MODEL", "")
    if not raw or not isinstance(raw, str):
        return None
    return raw.strip() or None


def _wants_sse(request) -> bool:
    stream_param = str(request.query_params.get("stream", "")).strip().lower()
    if stream_param in ("1", "true", "yes"):
        return True
    accept_header = str(request.META.get("HTTP_ACCEPT", "")).lower()
    return "text/event-stream" in accept_header


def _get_owned_conversation(request, conversation_id: int) -> Optional[Conversation]:
    qs = filter_queryset_for_user_workspaces(
        Conversation.objects.select_related(
            "workspace",
            "owner",
            "assistant",
            "assistant_revision",
        ),
        request.user,
        workspace_field="workspace_id",
    ).filter(pk=conversation_id)
    if not getattr(request.user, "is_superuser", False):
        qs = qs.filter(owner_id=request.user.pk)
    return qs.first()


def _get_owned_workflow_run(request, run_id: int) -> Optional[WorkflowRun]:
    qs = filter_queryset_for_user_workspaces(
        WorkflowRun.objects.select_related(
            "workspace",
            "owner",
            "conversation",
            "conversation__assistant",
            "workflow_revision",
            "pending_confirmation",
        ),
        request.user,
        workspace_field="workspace_id",
    ).filter(pk=run_id)
    if not getattr(request.user, "is_superuser", False):
        qs = qs.filter(owner_id=request.user.pk)
    return qs.first()


class AssistantWorkflowListCreateAPIView(APIView):
    """List published workflows for an assistant or validate and publish a new revision."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsWorkspaceAdmin()]
        return [IsAuthenticated(), IsWorkspaceMember()]

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. List paginated published WorkflowRevisions for an "
            "assistant accessible to the authenticated workspace member, ordered by "
            "workflow_key and newest version_number first."
        ),
        responses={
            200: WorkflowRevisionDetailSerializer(many=True),
            401: "Authentication credentials were not provided.",
            404: "Assistant not found or not accessible to the caller.",
        },
        tags=["workflows"],
    )
    def get(self, request, assistant_id: int):
        assistant = get_accessible_assistant_for_user(request.user, assistant_id)
        if assistant is None:
            return Response(
                APIResponse.get_response(
                    message="Assistant not found.",
                    error={"code": "ASSISTANT_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        qs = list_published_workflows_for_assistant(assistant)
        paginator = CorePagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = WorkflowRevisionDetailSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Statically validate a declarative format_version '1.0' "
            "workflow definition against the assistant's active published OperationGrants "
            "and atomically publish a new versioned WorkflowRevision. Requires workspace "
            "OWNER or ADMIN role."
        ),
        request_body=WorkflowDefinitionRequestSerializer,
        responses={
            201: WorkflowRevisionDetailSerializer,
            400: "Workflow schema or static validation error.",
            401: "Authentication credentials were not provided.",
            403: "Caller does not have workspace admin permissions.",
            404: "Assistant not found or not accessible to the caller.",
        },
        tags=["workflows"],
    )
    def post(self, request, assistant_id: int):
        assistant = get_accessible_assistant_for_user(request.user, assistant_id)
        if assistant is None:
            return Response(
                APIResponse.get_response(
                    message="Assistant not found.",
                    error={"code": "ASSISTANT_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        self.check_object_permissions(request, assistant)

        serializer = WorkflowDefinitionRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        definition_dict = serializer.validated_data["definition"]

        try:
            revision = publish_workflow_revision(
                assistant,
                actor=request.user,
                definition_dict=definition_dict,
            )
        except WorkflowValidationError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={
                        "code": exc.error_code,
                        "errors": exc.errors,
                    },
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            APIResponse.get_response(
                message="Workflow revision published successfully.",
                data=WorkflowRevisionDetailSerializer(revision).data,
            ),
            status=status.HTTP_201_CREATED,
        )


class AssistantWorkflowValidateAPIView(APIView):
    """Dry-run static validation for a declarative workflow definition against an assistant."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Run dry-run schema and static grant validation on a "
            "declarative format_version '1.0' workflow definition against the assistant's "
            "active published revision without persisting a WorkflowRevision. Requires "
            "workspace membership."
        ),
        request_body=WorkflowDefinitionRequestSerializer,
        responses={
            200: WorkflowValidationResponseSerializer,
            400: "Malformed request payload.",
            401: "Authentication credentials were not provided.",
            404: "Assistant not found or not accessible to the caller.",
        },
        tags=["workflows"],
    )
    def post(self, request, assistant_id: int):
        assistant = get_accessible_assistant_for_user(request.user, assistant_id)
        if assistant is None:
            return Response(
                APIResponse.get_response(
                    message="Assistant not found.",
                    error={"code": "ASSISTANT_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = WorkflowDefinitionRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = dry_run_validate_workflow_for_assistant(
            assistant,
            serializer.validated_data["definition"],
        )
        return Response(
            APIResponse.get_response(
                message=(
                    "Workflow definition is valid."
                    if result["valid"]
                    else "Workflow definition failed validation."
                ),
                data=result,
            ),
            status=status.HTTP_200_OK,
        )


class ConversationCreateAPIView(APIView):
    """List caller's conversations or create a new workspace-scoped conversation."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    def get_workspace_id(self, request):
        if request.method == "POST":
            return request.data.get("workspace_id")
        return request.query_params.get("workspace_id")

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. List paginated conversations owned by the "
            "authenticated workspace member in their accessible workspaces, ordered "
            "by most recently updated first, with assistant metadata and active "
            "workflow run status. Optionally filter by workspace_id or assistant_id."
        ),
        manual_parameters=[
            openapi.Parameter(
                "workspace_id",
                openapi.IN_QUERY,
                description="Optional workspace ID to filter conversations.",
                type=openapi.TYPE_INTEGER,
                required=False,
            ),
            openapi.Parameter(
                "assistant_id",
                openapi.IN_QUERY,
                description="Optional assistant ID to filter conversations.",
                type=openapi.TYPE_INTEGER,
                required=False,
            ),
        ],
        responses={
            200: ConversationListItemSerializer(many=True),
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the requested workspace.",
        },
        tags=["conversations"],
    )
    def get(self, request):
        workspace_id = request.query_params.get("workspace_id")
        assistant_id = request.query_params.get("assistant_id")
        qs = list_conversations_for_user(
            request.user,
            workspace_id=workspace_id,
            assistant_id=assistant_id,
        )
        paginator = CorePagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = ConversationListItemSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Create a new conversation owned by the authenticated "
            "workspace member and pinned to the target assistant's active published revision. "
            "Requires JWT/session authentication and workspace membership."
        ),
        request_body=ConversationCreateSerializer,
        responses={
            201: ConversationSerializer,
            400: "Validation error or assistant has no active published revision.",
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the requested workspace or cross-workspace assistant.",
            404: "Workspace or assistant not found.",
        },
        tags=["conversations"],
    )
    def post(self, request):
        serializer = ConversationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        workspace = Organization.objects.filter(pk=validated["workspace_id"]).first()
        if workspace is None:
            return Response(
                APIResponse.get_response(
                    message="Workspace not found.",
                    error={"code": "WORKSPACE_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        assistant = (
            Assistant.objects.select_related("active_revision")
            .filter(pk=validated["assistant_id"])
            .first()
        )
        if assistant is None:
            return Response(
                APIResponse.get_response(
                    message="Assistant not found.",
                    error={"code": "ASSISTANT_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            conversation = create_conversation(
                workspace=workspace,
                owner=request.user,
                assistant=assistant,
                title=validated.get("title", ""),
            )
        except ConversationError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=exc.status_code,
            )

        return Response(
            APIResponse.get_response(
                message="Conversation created successfully.",
                data=ConversationSerializer(conversation).data,
            ),
            status=status.HTTP_201_CREATED,
        )


class ConversationDetailAPIView(APIView):
    """Retrieve full persisted conversation history and active workflow reload state."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Retrieve a conversation owned by the authenticated "
            "workspace member, including ordered turn history, active workflow run state, "
            "pending input prompts, and pending confirmations for client reload."
        ),
        responses={
            200: "Conversation state including turns and active workflow run.",
            401: "Authentication credentials were not provided.",
            404: "Conversation not found or not accessible to the caller.",
        },
        tags=["conversations"],
    )
    def get(self, request, conversation_id: int):
        conversation = _get_owned_conversation(request, conversation_id)
        if conversation is None:
            return Response(
                APIResponse.get_response(
                    message="Conversation not found.",
                    error={"code": "CONVERSATION_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        state = get_conversation_state(conversation)
        active_run = state["active_workflow_run"]
        latest_run = state["latest_workflow_run"]
        return Response(
            APIResponse.get_response(
                message="Conversation state retrieved.",
                data={
                    "conversation": ConversationSerializer(state["conversation"]).data,
                    "turns": ConversationTurnSerializer(state["turns"], many=True).data,
                    "active_workflow_run": (
                        WorkflowRunSerializer(active_run).data if active_run else None
                    ),
                    "latest_workflow_run": (
                        WorkflowRunSerializer(latest_run).data if latest_run else None
                    ),
                    "pending_prompt": state["pending_prompt"],
                    "pending_confirmation": state["pending_confirmation"],
                },
            ),
            status=status.HTTP_200_OK,
        )


class ConversationTurnAPIView(APIView):
    """Submit a deduplicated conversation turn returning ASGI SSE frames or JSON."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)
    renderer_classes = [EventStreamRenderer, JSONRenderer]

    @swagger_auto_schema(
        operation_description=(
            "Synchronous turn execution endpoint (workflow jobs transition to QUEUED and "
            "are tracked asynchronously via POST /api/v1/workflow-runs/{run_id}/status-check/). "
            "Deduplicates (conversation_id, client_turn_id) atomically so retries and stream "
            "disconnects never replay mutations. Pass Accept: text/event-stream or ?stream=true "
            "for incremental ASGI SSE frames; otherwise returns standard JSON envelope."
        ),
        request_body=ConversationTurnRequestSerializer,
        manual_parameters=[
            openapi.Parameter(
                "stream",
                openapi.IN_QUERY,
                description="Set to 'true' to stream structured SSE events instead of JSON.",
                type=openapi.TYPE_BOOLEAN,
                required=False,
            ),
            _UPSTREAM_AUTH_SWAGGER_PARAM,
            _PROVIDER_API_KEY_SWAGGER_PARAM,
            _PROVIDER_BASE_URL_SWAGGER_PARAM,
            _PROVIDER_MODEL_SWAGGER_PARAM,
        ],
        responses={
            200: "Turn executed (or deduplicated) returning JSON envelope or text/event-stream.",
            400: "Validation error.",
            401: "Authentication credentials were not provided.",
            404: "Conversation or workflow not found.",
            409: "Concurrent workflow step claim in progress; retry shortly.",
        },
        tags=["conversations"],
    )
    def post(self, request, conversation_id: int):
        conversation = _get_owned_conversation(request, conversation_id)
        if conversation is None:
            return Response(
                APIResponse.get_response(
                    message="Conversation not found.",
                    error={"code": "CONVERSATION_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = ConversationTurnRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        upstream_token = extract_upstream_bearer_token(request)
        provider_api_key = extract_provider_api_key(request)
        provider_base_url = extract_provider_base_url(request)
        model_override = (
            (validated.get("model") or "").strip()
            or extract_provider_model(request)
            or None
        )

        try:
            turn, is_duplicate = handle_conversation_turn(
                conversation,
                actor=request.user,
                client_turn_id=validated["client_turn_id"],
                message=validated.get("message") or "",
                workflow_key=validated.get("workflow_key"),
                selection=validated.get("selection"),
                confirmation_action=validated.get("confirmation_action"),
                upstream_bearer_token=upstream_token,
                provider_api_key=provider_api_key,
                provider_base_url=provider_base_url,
                model_override=model_override,
            )
        except ConcurrentRunClaimError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=status.HTTP_409_CONFLICT,
            )
        except (
            WorkflowNotFoundError,
            WorkflowAccessDeniedError,
            WorkflowRunnerError,
        ) as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=exc.status_code,
            )
        except ConversationError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=exc.status_code,
            )

        if _wants_sse(request):
            response = StreamingHttpResponse(
                stream_events_async(turn.structured_events),
                content_type="text/event-stream",
            )
            response["Cache-Control"] = "no-cache"
            response["X-Accel-Buffering"] = "no"
            return response

        latest_run = (
            WorkflowRun.objects.select_related(
                "workflow_revision",
                "pending_confirmation",
            )
            .filter(conversation=conversation)
            .order_by("-created_at", "-id")
            .first()
        )
        return Response(
            APIResponse.get_response(
                message=(
                    "Duplicate client_turn_id returned stored turn outcome."
                    if is_duplicate
                    else "Conversation turn processed."
                ),
                data={
                    "deduplicated": is_duplicate,
                    "turn": ConversationTurnSerializer(turn).data,
                    "workflow_run": (
                        WorkflowRunSerializer(latest_run).data if latest_run else None
                    ),
                },
            ),
            status=status.HTTP_200_OK,
        )


class WorkflowRunDetailAPIView(APIView):
    """Retrieve persisted state for a workspace-owned WorkflowRun."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Retrieve persisted state, current step, typed state, "
            "pending prompt/confirmation, upstream job ID, and result/error payload for a "
            "WorkflowRun owned by the authenticated workspace member."
        ),
        responses={
            200: WorkflowRunSerializer,
            401: "Authentication credentials were not provided.",
            404: "Workflow run not found or not accessible to the caller.",
        },
        tags=["workflow-runs"],
    )
    def get(self, request, run_id: int):
        run = _get_owned_workflow_run(request, run_id)
        if run is None:
            return Response(
                APIResponse.get_response(
                    message="Workflow run not found.",
                    error={"code": "WORKFLOW_RUN_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            APIResponse.get_response(
                message="Workflow run retrieved.",
                data=WorkflowRunSerializer(run).data,
            ),
            status=status.HTTP_200_OK,
        )


class WorkflowRunStatusCheckAPIView(APIView):
    """Poll the upstream job status for a QUEUED WorkflowRun with backoff and CAS locking."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous status-check polling endpoint for asynchronous QUEUED workflow runs. "
            "Enforces workspace + owner isolation, polling window caps, exponential backoff "
            "(unless force=true), and optimistic CAS step claims. Returns terminal result data "
            "when ready or updated backoff timing when still pending."
        ),
        request_body=WorkflowStatusCheckRequestSerializer,
        manual_parameters=[_UPSTREAM_AUTH_SWAGGER_PARAM],
        responses={
            200: "Updated workflow run state and emitted events.",
            400: "Workflow run is not on a status-check step.",
            401: "Authentication credentials were not provided.",
            404: "Workflow run not found or not accessible to the caller.",
            409: "Concurrent claim in progress on this workflow run.",
        },
        tags=["workflow-runs"],
    )
    def post(self, request, run_id: int):
        run = _get_owned_workflow_run(request, run_id)
        if run is None:
            return Response(
                APIResponse.get_response(
                    message="Workflow run not found.",
                    error={"code": "WORKFLOW_RUN_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = WorkflowStatusCheckRequestSerializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        force = bool(serializer.validated_data.get("force", False))
        upstream_token = extract_upstream_bearer_token(request)

        try:
            outcome = check_workflow_run_status(
                run,
                actor=request.user,
                upstream_bearer_token=upstream_token,
                force=force,
            )
        except ConcurrentRunClaimError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=status.HTTP_409_CONFLICT,
            )
        except WorkflowRunnerError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=exc.status_code,
            )

        return Response(
            APIResponse.get_response(
                message=(
                    "Status check throttled by polling backoff."
                    if outcome.throttled
                    else "Workflow run status checked."
                ),
                data={
                    "checked": outcome.checked,
                    "throttled": outcome.throttled,
                    "retry_after_seconds": outcome.retry_after_seconds,
                    "events": outcome.events,
                    "workflow_run": WorkflowRunSerializer(outcome.run).data,
                },
            ),
            status=status.HTTP_200_OK,
        )


class OpenAIChatCompletionsAdapterAPIView(APIView):
    """Thin documented OpenAI-compatible /v1/chat/completions text adapter."""

    permission_classes = (IsAuthenticated,)
    renderer_classes = [JSONRenderer, EventStreamRenderer]

    @swagger_auto_schema(
        operation_description=(
            "Thin OpenAI-compatible text adapter (synchronous; supports stream=true ASGI SSE "
            "chat.completion.chunk or JSON chat.completion). Requires JWT/session authentication. "
            "Supported subset: text messages (system/user/assistant), stream boolean, optional "
            "assistant_id, conversation_id, and client_turn_id. Raw client-supplied tool "
            "definitions are intentionally unsupported; all tool execution stays strictly bound "
            "to server-published AssistantRevision DIRECT grants. Forward optional upstream "
            "bearer tokens via X-Upstream-Authorization."
        ),
        request_body=OpenAIChatCompletionsRequestSerializer,
        manual_parameters=[
            _UPSTREAM_AUTH_SWAGGER_PARAM,
            _PROVIDER_API_KEY_SWAGGER_PARAM,
            _PROVIDER_BASE_URL_SWAGGER_PARAM,
            _PROVIDER_MODEL_SWAGGER_PARAM,
        ],
        responses={
            200: "OpenAI-compatible chat.completion JSON or text/event-stream chunks.",
            400: "Validation error or no published assistant available in caller workspace.",
            401: "Authentication credentials were not provided.",
            404: "Requested conversation or assistant not found in caller workspace.",
        },
        tags=["openai-adapter"],
    )
    def post(self, request):
        serializer = OpenAIChatCompletionsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        conversation_id = validated.get("conversation_id")
        assistant_id = validated.get("assistant_id")

        if conversation_id is not None:
            conversation = _get_owned_conversation(request, conversation_id)
            if conversation is None:
                return Response(
                    APIResponse.get_response(
                        message="Conversation not found.",
                        error={"code": "CONVERSATION_NOT_FOUND"},
                    ),
                    status=status.HTTP_404_NOT_FOUND,
                )
        else:
            assistants_qs = filter_queryset_for_user_workspaces(
                Assistant.objects.select_related("workspace", "active_revision"),
                request.user,
                workspace_field="workspace_id",
            ).filter(active_revision__isnull=False)

            if assistant_id is not None:
                assistant = assistants_qs.filter(pk=assistant_id).first()
                if assistant is None:
                    return Response(
                        APIResponse.get_response(
                            message="Published assistant not found in caller workspace.",
                            error={"code": "ASSISTANT_NOT_FOUND"},
                        ),
                        status=status.HTTP_404_NOT_FOUND,
                    )
            else:
                assistant = assistants_qs.order_by("id").first()
                if assistant is None:
                    return Response(
                        APIResponse.get_response(
                            message="No published assistant is available in your workspace.",
                            error={"code": "ASSISTANT_NOT_FOUND"},
                        ),
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            conversation = create_conversation(
                workspace=assistant.workspace,
                owner=request.user,
                assistant=assistant,
                title="OpenAI Adapter Session",
            )

        user_messages = [
            m["content"] for m in validated["messages"] if m["role"] == "user"
        ]
        latest_message = (
            user_messages[-1] if user_messages else validated["messages"][-1]["content"]
        )
        client_turn_id = (validated.get("client_turn_id") or "").strip() or (
            f"oai-{uuid.uuid4().hex}"
        )
        upstream_token = extract_upstream_bearer_token(request)
        provider_api_key = extract_provider_api_key(request)
        provider_base_url = extract_provider_base_url(request)
        model_override = (
            (validated.get("model") or "").strip()
            or extract_provider_model(request)
            or None
        )

        try:
            turn, _is_dup = handle_conversation_turn(
                conversation,
                actor=request.user,
                client_turn_id=client_turn_id,
                message=latest_message,
                upstream_bearer_token=upstream_token,
                provider_api_key=provider_api_key,
                provider_base_url=provider_base_url,
                model_override=model_override,
            )
        except ConcurrentRunClaimError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=status.HTTP_409_CONFLICT,
            )
        except (WorkflowRunnerError, ConversationError) as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=exc.status_code,
            )

        completion_id = f"chatcmpl-{turn.id}"
        created_ts = int(time.time())
        model_name = model_override or getattr(
            settings, "OPENAI_DEFAULT_MODEL", "gpt-4o-mini"
        )

        if validated.get("stream"):
            response = StreamingHttpResponse(
                stream_openai_chat_chunks_async(
                    completion_id=completion_id,
                    created=created_ts,
                    model=model_name,
                    text=turn.assistant_text,
                ),
                content_type="text/event-stream",
            )
            response["Cache-Control"] = "no-cache"
            response["X-Accel-Buffering"] = "no"
            return response

        return Response(
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created_ts,
                "model": model_name,
                "conversation_id": conversation.id,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": turn.assistant_text,
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            },
            status=status.HTTP_200_OK,
        )
