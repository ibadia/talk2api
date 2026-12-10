"""Idempotent local development seed command for Chatbotify workspaces, integrations, and assistants."""

from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.conversations.models import WorkflowRevision
from apps.conversations.services.workflow_publish_service import (
    publish_workflow_revision,
)
from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    ImportedOperation,
    IntegrationAuthMode,
    OperationActionPolicy,
    OperationExposureMode,
    SpecSourceType,
)
from apps.integrations.services.import_service import import_spec_for_integration
from apps.integrations.services.publish_service import (
    GrantSpec,
    publish_assistant_revision,
)
from apps.users.models import Organization, User, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership

DEV_ADMIN_EMAIL = "admin@chatbotify.local"
DEV_ADMIN_PASSWORD = "admin123"
DEV_WORKSPACE_NAME = "Demo Workspace"

DEMO_INTEGRATION_NAME = "Acme Analytics Demo API"
DEMO_ORIGIN = "https://api.acme-analytics.example"
DEMO_ASSISTANT_NAME = "Acme Analytics Assistant"


class Command(BaseCommand):
    help = "Idempotently seed a local dev superuser, demo workspace, integration, assistant, and workflow."

    def handle(self, *args, **options):
        base_dir = Path(settings.BASE_DIR)

        # 1. Superuser
        admin_user, user_created = User.objects.get_or_create(
            email=DEV_ADMIN_EMAIL,
            defaults={
                "name": "Local Admin",
                "is_staff": True,
                "is_superuser": True,
                "is_active": True,
            },
        )
        if user_created:
            admin_user.set_password(DEV_ADMIN_PASSWORD)
            admin_user.save(update_fields=["password"])
        else:
            changed = False
            for field_name in ("is_staff", "is_superuser", "is_active"):
                if not getattr(admin_user, field_name):
                    setattr(admin_user, field_name, True)
                    changed = True
            if changed:
                admin_user.save(
                    update_fields=[
                        "is_staff",
                        "is_superuser",
                        "is_active",
                        "updated_at",
                    ]
                )

        # 2. Workspace + OWNER membership
        workspace, ws_created = Organization.objects.get_or_create(
            name=DEV_WORKSPACE_NAME
        )
        ensure_workspace_membership(admin_user, workspace, role=WorkspaceRole.OWNER)
        if admin_user.organization_id is None:
            admin_user.organization = workspace
            admin_user.save(update_fields=["organization", "updated_at"])

        # 3. Demo integration: Acme Analytics Demo API
        demo_spec_path = (
            base_dir / "fixtures" / "portable" / "demo_analytics_openapi_31.json"
        )
        demo_wf_path = (
            base_dir / "fixtures" / "portable" / "demo_report_workflow_v1.json"
        )

        demo_integration, _ = ApiIntegration.objects.get_or_create(
            workspace=workspace,
            display_name=DEMO_INTEGRATION_NAME,
            defaults={
                "upstream_origin": DEMO_ORIGIN,
                "auth_mode": IntegrationAuthMode.USER_BEARER,
            },
        )
        demo_rev, _, _ = import_spec_for_integration(
            demo_integration,
            actor=admin_user,
            source_type=SpecSourceType.JSON,
            content=demo_spec_path.read_text(encoding="utf-8"),
            activate=True,
        )

        demo_assistant, _ = Assistant.objects.get_or_create(
            workspace=workspace,
            name=DEMO_ASSISTANT_NAME,
            defaults={
                "description": (
                    "Demo Acme Analytics assistant pre-configured with portable "
                    "campaigns, channels, and a 6-step report creation workflow."
                )
            },
        )
        if demo_assistant.active_revision_id is None:
            ops = {
                op.operation_key: op
                for op in ImportedOperation.objects.filter(revision=demo_rev)
            }
            grant_specs = [
                GrantSpec(
                    imported_operation_id=ops["GET /api/v1/campaigns"].id,
                    exposure_mode=OperationExposureMode.DIRECT,
                    action_policy=OperationActionPolicy.READ,
                ),
                GrantSpec(
                    imported_operation_id=ops[
                        "GET /api/v1/campaigns/{campaign_id}/channels"
                    ].id,
                    exposure_mode=OperationExposureMode.DIRECT,
                    action_policy=OperationActionPolicy.READ,
                ),
                GrantSpec(
                    imported_operation_id=ops["POST /api/v1/reports"].id,
                    exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                    action_policy=OperationActionPolicy.WRITE,
                    require_confirmation=True,
                ),
                GrantSpec(
                    imported_operation_id=ops["GET /api/v1/reports/{report_id}"].id,
                    exposure_mode=OperationExposureMode.DIRECT,
                    action_policy=OperationActionPolicy.READ,
                ),
                GrantSpec(
                    imported_operation_id=ops["DELETE /api/v1/reports/{report_id}"].id,
                    exposure_mode=OperationExposureMode.DIRECT,
                    action_policy=OperationActionPolicy.DESTRUCTIVE,
                    require_confirmation=True,
                ),
            ]
            publish_assistant_revision(
                demo_assistant,
                actor=admin_user,
                system_prompt=(
                    "You are the Acme Analytics Assistant. Help users browse "
                    "campaigns and channels, and guide them through creating and "
                    "tracking reports safely."
                ),
                model_settings={"model": "openai/gpt-4o", "temperature": 0.2},
                grant_specs=grant_specs,
            )

        demo_wf_def = json.loads(demo_wf_path.read_text(encoding="utf-8"))
        if not WorkflowRevision.objects.filter(
            assistant=demo_assistant,
            workflow_key=demo_wf_def["workflow_key"],
            is_published=True,
        ).exists():
            publish_workflow_revision(
                demo_assistant,
                actor=admin_user,
                definition_dict=demo_wf_def,
            )

        self.stdout.write(
            self.style.SUCCESS("Seeded local dev workspace successfully:")
        )
        self.stdout.write(
            f"  Superuser:   id={admin_user.id} email={DEV_ADMIN_EMAIL} "
            f"(created={user_created})"
        )
        self.stdout.write(
            f"  Workspace:   id={workspace.id} name='{workspace.name}' "
            f"(created={ws_created})"
        )
        self.stdout.write(
            f"  Integration: id={demo_integration.id} name='{demo_integration.display_name}' "
            f"active_rev={demo_integration.active_spec_revision_id}"
        )
        self.stdout.write(
            f"  Assistant:   id={demo_assistant.id} name='{demo_assistant.name}' "
            f"active_rev={demo_assistant.active_revision_id} "
            f"workflow={demo_wf_def['workflow_key']}"
        )
