from django.urls import path

from apps.integrations.api.views import (
    AssistantDetailAPIView,
    AssistantListCreateAPIView,
    AssistantPublishAPIView,
    IntegrationListCreateAPIView,
    IntegrationOperationsListAPIView,
    IntegrationSpecImportAPIView,
    OperationConfirmationCreateAPIView,
)

urlpatterns = [
    path("", IntegrationListCreateAPIView.as_view(), name="integrations-list-create"),
    path(
        "<int:integration_id>/import-spec/",
        IntegrationSpecImportAPIView.as_view(),
        name="integrations-import-spec",
    ),
    path(
        "<int:integration_id>/operations/",
        IntegrationOperationsListAPIView.as_view(),
        name="integrations-operations-list",
    ),
    path(
        "assistants/",
        AssistantListCreateAPIView.as_view(),
        name="integrations-assistant-list-create",
    ),
    path(
        "assistants/<int:assistant_id>/",
        AssistantDetailAPIView.as_view(),
        name="integrations-assistant-detail",
    ),
    path(
        "assistants/<int:assistant_id>/publish/",
        AssistantPublishAPIView.as_view(),
        name="integrations-assistant-publish",
    ),
    path(
        "confirmations/",
        OperationConfirmationCreateAPIView.as_view(),
        name="integrations-confirmation-create",
    ),
]
