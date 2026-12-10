from django.urls import path

from apps.conversations.api.views import (
    AssistantWorkflowListCreateAPIView,
    AssistantWorkflowValidateAPIView,
    ConversationCreateAPIView,
    ConversationDetailAPIView,
    ConversationTurnAPIView,
    WorkflowRunDetailAPIView,
    WorkflowRunStatusCheckAPIView,
)

urlpatterns = [
    path(
        "assistants/<int:assistant_id>/workflows/",
        AssistantWorkflowListCreateAPIView.as_view(),
        name="assistant-workflow-list-create",
    ),
    path(
        "assistants/<int:assistant_id>/workflows/validate/",
        AssistantWorkflowValidateAPIView.as_view(),
        name="assistant-workflow-validate",
    ),
    path(
        "conversations/",
        ConversationCreateAPIView.as_view(),
        name="conversation-create",
    ),
    path(
        "conversations/<int:conversation_id>/",
        ConversationDetailAPIView.as_view(),
        name="conversation-detail",
    ),
    path(
        "conversations/<int:conversation_id>/turns/",
        ConversationTurnAPIView.as_view(),
        name="conversation-turn",
    ),
    path(
        "workflow-runs/<int:run_id>/",
        WorkflowRunDetailAPIView.as_view(),
        name="workflow-run-detail",
    ),
    path(
        "workflow-runs/<int:run_id>/status-check/",
        WorkflowRunStatusCheckAPIView.as_view(),
        name="workflow-run-status-check",
    ),
]
