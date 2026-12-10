from __future__ import annotations

from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.integrations.api.serializers import (
    ApiIntegrationCreateSerializer,
    ApiIntegrationSerializer,
    AssistantCreateSerializer,
    AssistantDetailSerializer,
    AssistantPublishRequestSerializer,
    AssistantRevisionSerializer,
    AssistantSummarySerializer,
    ImportedOperationSerializer,
    OperationConfirmationCreateSerializer,
    OperationConfirmationSerializer,
    SpecImportRequestSerializer,
    SpecRevisionSerializer,
)
from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    AssistantRevision,
    ImportedOperation,
)
from apps.integrations.services.assistant_service import (
    AssistantServiceError,
    create_assistant_for_workspace,
    get_assistant_detail_for_user,
    list_assistants_for_user,
)
from apps.integrations.services.confirmation_service import (
    ConfirmationError,
    create_confirmation,
)
from apps.integrations.services.import_service import (
    IntegrationImportError,
    import_spec_for_integration,
)
from apps.integrations.services.publish_service import (
    CrossWorkspacePublicationError,
    IncompatiblePublishError,
    publish_assistant_revision,
)
from apps.users.models import Organization
from apps.users.permissions import IsWorkspaceAdmin, IsWorkspaceMember
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces
from utils.pagination import CorePagination
from utils.response.resp import APIResponse


class IntegrationListCreateAPIView(APIView):
    """List workspace-scoped API integrations or register a new API integration."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsWorkspaceAdmin()]
        return [IsAuthenticated(), IsWorkspaceMember()]

    def get_workspace_id(self, request):
        if request.method == "POST":
            return request.data.get("workspace_id")
        return request.query_params.get("workspace_id")

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. List paginated API integrations accessible to the "
            "authenticated workspace member. Optionally filter by workspace_id."
        ),
        manual_parameters=[
            openapi.Parameter(
                "workspace_id",
                openapi.IN_QUERY,
                description="Optional workspace ID to filter integrations.",
                type=openapi.TYPE_INTEGER,
                required=False,
            )
        ],
        responses={
            200: ApiIntegrationSerializer(many=True),
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the requested workspace.",
        },
        tags=["integrations"],
    )
    def get(self, request):
        workspace_id = request.query_params.get("workspace_id")
        qs = filter_queryset_for_user_workspaces(
            ApiIntegration.objects.select_related("workspace", "active_spec_revision"),
            request.user,
            workspace_field="workspace_id",
            workspace_id=workspace_id,
        ).order_by("-created_at", "id")
        paginator = CorePagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = ApiIntegrationSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Create a workspace-owned API integration with a "
            "canonicalized upstream origin. Requires workspace OWNER or ADMIN role."
        ),
        request_body=ApiIntegrationCreateSerializer,
        responses={
            201: ApiIntegrationSerializer,
            400: "Validation error.",
            401: "Authentication credentials were not provided.",
            403: "Caller does not have workspace admin permissions.",
            404: "Workspace not found.",
        },
        tags=["integrations"],
    )
    def post(self, request):
        serializer = ApiIntegrationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        workspace = Organization.objects.filter(pk=data["workspace_id"]).first()
        if workspace is None:
            return Response(
                APIResponse.get_response(
                    message="Workspace not found.",
                    error={"code": "WORKSPACE_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        integration = ApiIntegration.objects.create(
            workspace=workspace,
            display_name=data["display_name"],
            upstream_origin=data["upstream_origin"],
            auth_mode=data["auth_mode"],
        )
        return Response(
            APIResponse.get_response(
                message="API integration created successfully.",
                data=ApiIntegrationSerializer(integration).data,
            ),
            status=status.HTTP_201_CREATED,
        )


class IntegrationSpecImportAPIView(APIView):
    """Import an OpenAPI 3.0/3.1 JSON, YAML, Swagger HTML, or remote URL spec into an integration."""

    permission_classes = (IsAuthenticated, IsWorkspaceAdmin)
    parser_classes = (JSONParser, MultiPartParser, FormParser)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Import an OpenAPI 3.0/3.1 spec from uploaded file, "
            "pasted JSON/YAML/Swagger HTML, or SSRF-validated remote URL. Deduplicates "
            "identical SHA-256 revisions, computes a pre-activation diff against the "
            "integration's active revision, and requires workspace admin permissions."
        ),
        request_body=SpecImportRequestSerializer,
        responses={
            201: "New SpecRevision created with diff preview.",
            200: "Deduplicated existing SpecRevision returned with diff preview.",
            400: "Invalid specification or SSRF policy violation.",
            401: "Authentication credentials were not provided.",
            403: "Caller is not an admin of the integration's workspace.",
            404: "Integration not found.",
        },
        tags=["integrations"],
    )
    def post(self, request, integration_id: int):
        integration = (
            filter_queryset_for_user_workspaces(
                ApiIntegration.objects.select_related(
                    "workspace", "active_spec_revision"
                ),
                request.user,
                workspace_field="workspace_id",
            )
            .filter(pk=integration_id)
            .first()
        )
        if integration is None:
            return Response(
                APIResponse.get_response(
                    message="API integration not found.",
                    error={"code": "INTEGRATION_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        self.check_object_permissions(request, integration)

        serializer = SpecImportRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        spec_file = validated.get("spec_file")
        raw_content = (
            spec_file.read()
            if spec_file is not None
            else (validated.get("content") or None)
        )

        try:
            spec_revision, spec_diff, created = import_spec_for_integration(
                integration,
                actor=request.user,
                source_type=validated["source_type"],
                content=raw_content,
                source_url=validated.get("source_url") or None,
                source_base_url=validated.get("source_base_url") or None,
                activate=validated["activate"],
                convert_swagger2=validated["convert_swagger2"],
            )
        except IntegrationImportError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code, "detail": exc.message},
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            APIResponse.get_response(
                message=(
                    "Specification imported successfully."
                    if created
                    else "Identical specification already imported; returning existing revision."
                ),
                data={
                    "created": created,
                    "spec_revision": SpecRevisionSerializer(spec_revision).data,
                    "diff": spec_diff.to_dict(),
                },
            ),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class IntegrationOperationsListAPIView(APIView):
    """List paginated imported operations for an integration's active spec revision."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. List paginated ImportedOperation descriptors on an "
            "integration's active SpecRevision with constant SQL query count. Requires "
            "workspace membership."
        ),
        responses={
            200: ImportedOperationSerializer(many=True),
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the integration's workspace.",
            404: "Integration not found.",
        },
        tags=["integrations"],
    )
    def get(self, request, integration_id: int):
        integration = (
            filter_queryset_for_user_workspaces(
                ApiIntegration.objects.select_related("active_spec_revision"),
                request.user,
                workspace_field="workspace_id",
            )
            .filter(pk=integration_id)
            .first()
        )
        if integration is None:
            return Response(
                APIResponse.get_response(
                    message="API integration not found.",
                    error={"code": "INTEGRATION_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        paginator = CorePagination()
        if integration.active_spec_revision_id is None:
            empty_qs = ImportedOperation.objects.none()
            page = paginator.paginate_queryset(empty_qs, request, view=self)
            return paginator.get_paginated_response(
                ImportedOperationSerializer(page, many=True).data
            )

        ops_qs = (
            ImportedOperation.objects.filter(
                revision_id=integration.active_spec_revision_id
            )
            .select_related("revision")
            .order_by("operation_key", "id")
        )
        page = paginator.paginate_queryset(ops_qs, request, view=self)
        serializer = ImportedOperationSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class AssistantListCreateAPIView(APIView):
    """List workspace-scoped assistants or create a new assistant."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    def get_workspace_id(self, request):
        if request.method == "POST":
            return request.data.get("workspace_id")
        return request.query_params.get("workspace_id")

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. List paginated assistants accessible to the "
            "authenticated workspace member, including active revision summary, "
            "enabled operation grant count, and published workflow keys/versions. "
            "Optionally filter by workspace_id."
        ),
        manual_parameters=[
            openapi.Parameter(
                "workspace_id",
                openapi.IN_QUERY,
                description="Optional workspace ID to filter assistants.",
                type=openapi.TYPE_INTEGER,
                required=False,
            )
        ],
        responses={
            200: AssistantSummarySerializer(many=True),
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the requested workspace.",
        },
        tags=["integrations"],
    )
    def get(self, request):
        workspace_id = request.query_params.get("workspace_id")
        qs = list_assistants_for_user(request.user, workspace_id=workspace_id)
        paginator = CorePagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        serializer = AssistantSummarySerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Create a workspace-owned assistant. Requires "
            "authentication and membership in the target workspace."
        ),
        request_body=AssistantCreateSerializer,
        responses={
            201: AssistantSummarySerializer,
            400: "Validation error.",
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the requested workspace.",
            404: "Workspace not found.",
        },
        tags=["integrations"],
    )
    def post(self, request):
        serializer = AssistantCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        try:
            assistant = create_assistant_for_workspace(
                workspace_id=validated["workspace_id"],
                name=validated["name"],
                description=validated.get("description", ""),
            )
        except AssistantServiceError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code},
                ),
                status=exc.status_code,
            )

        return Response(
            APIResponse.get_response(
                message="Assistant created successfully.",
                data=AssistantSummarySerializer(assistant).data,
            ),
            status=status.HTTP_201_CREATED,
        )


class AssistantDetailAPIView(APIView):
    """Retrieve full detail for a workspace-scoped assistant, its active grants, and workflows."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Retrieve full details for an assistant accessible "
            "to the authenticated workspace member, including active revision metadata, "
            "all operation grants on the active revision, and published workflow definitions."
        ),
        responses={
            200: AssistantDetailSerializer,
            401: "Authentication credentials were not provided.",
            404: "Assistant not found or not accessible to the caller.",
        },
        tags=["integrations"],
    )
    def get(self, request, assistant_id: int):
        assistant = get_assistant_detail_for_user(request.user, assistant_id)
        if assistant is None:
            return Response(
                APIResponse.get_response(
                    message="Assistant not found.",
                    error={"code": "ASSISTANT_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            APIResponse.get_response(
                message="Assistant retrieved.",
                data=AssistantDetailSerializer(assistant).data,
            ),
            status=status.HTTP_200_OK,
        )


class AssistantPublishAPIView(APIView):
    """Atomically publish a new AssistantRevision with validated OperationGrants."""

    permission_classes = (IsAuthenticated, IsWorkspaceAdmin)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Atomically validate operation grants, enforce "
            "workspace isolation and compatibility checks, create a new AssistantRevision, "
            "and flip assistant.active_revision. Requires workspace admin permissions."
        ),
        request_body=AssistantPublishRequestSerializer,
        responses={
            201: AssistantRevisionSerializer,
            400: "Incompatible publish (unsupported, stale, or breaking operations).",
            401: "Authentication credentials were not provided.",
            403: "Cross-workspace grant attempt or insufficient workspace permissions.",
            404: "Assistant not found.",
        },
        tags=["integrations"],
    )
    def post(self, request, assistant_id: int):
        assistant = (
            filter_queryset_for_user_workspaces(
                Assistant.objects.select_related("workspace", "active_revision"),
                request.user,
                workspace_field="workspace_id",
            )
            .filter(pk=assistant_id)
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

        self.check_object_permissions(request, assistant)

        serializer = AssistantPublishRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        try:
            revision = publish_assistant_revision(
                assistant,
                actor=request.user,
                system_prompt=validated["system_prompt"],
                model_settings=validated["model_settings"],
                grant_specs=validated["grants"],
                workflow_operation_keys=validated["workflow_operation_keys"],
                allow_breaking=validated["allow_breaking"],
            )
        except CrossWorkspacePublicationError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code, "details": exc.details},
                ),
                status=status.HTTP_403_FORBIDDEN,
            )
        except IncompatiblePublishError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code, "details": exc.details},
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        revision_with_grants = AssistantRevision.objects.prefetch_related(
            "operation_grants__imported_operation__revision"
        ).get(pk=revision.pk)
        return Response(
            APIResponse.get_response(
                message="Assistant revision published successfully.",
                data=AssistantRevisionSerializer(revision_with_grants).data,
            ),
            status=status.HTTP_201_CREATED,
        )


class OperationConfirmationCreateAPIView(APIView):
    """Create a pending server-side OperationConfirmation bound to actor, operation, and arguments."""

    permission_classes = (IsAuthenticated, IsWorkspaceMember)

    @swagger_auto_schema(
        operation_description=(
            "Synchronous endpoint. Create a pending server-enforced OperationConfirmation "
            "bound to the authenticated actor, workspace, integration, operation_key, "
            "and canonical SHA-256 digest of arguments. Requires workspace membership."
        ),
        request_body=OperationConfirmationCreateSerializer,
        responses={
            201: OperationConfirmationSerializer,
            400: "Validation error or confirmation mismatch.",
            401: "Authentication credentials were not provided.",
            403: "Caller is not a member of the integration's workspace.",
            404: "Integration not found.",
        },
        tags=["integrations"],
    )
    def post(self, request):
        serializer = OperationConfirmationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        integration = (
            filter_queryset_for_user_workspaces(
                ApiIntegration.objects.select_related("workspace"),
                request.user,
                workspace_field="workspace_id",
            )
            .filter(pk=validated["integration_id"])
            .first()
        )
        if integration is None:
            return Response(
                APIResponse.get_response(
                    message="API integration not found.",
                    error={"code": "INTEGRATION_NOT_FOUND"},
                ),
                status=status.HTTP_404_NOT_FOUND,
            )

        self.check_object_permissions(request, integration)

        try:
            confirmation = create_confirmation(
                workspace=integration.workspace,
                actor=request.user,
                integration=integration,
                operation_key=validated["operation_key"],
                arguments=validated["arguments"],
                target_summary=validated["target_summary"],
                ttl_seconds=validated.get("ttl_seconds"),
            )
        except ConfirmationError as exc:
            return Response(
                APIResponse.get_response(
                    message=exc.message,
                    error={"code": exc.error_code, "detail": exc.message},
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            APIResponse.get_response(
                message="Operation confirmation created.",
                data=OperationConfirmationSerializer(confirmation).data,
            ),
            status=status.HTTP_201_CREATED,
        )
