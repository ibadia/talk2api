"""Shared test helpers, synthetic fixtures, and fake OpenAI client for apps.conversations tests."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from apps.conversations.services.workflow_publish_service import (
    publish_workflow_revision,
)
from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    ImportedOperation,
    OperationActionPolicy,
    OperationExposureMode,
    SpecSourceType,
)
from apps.integrations.services.import_service import import_spec_for_integration
from apps.integrations.services.publish_service import (
    GrantSpec,
    publish_assistant_revision,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "fixtures" / "portable"
OPENAPI_FIXTURE_PATH = FIXTURES_DIR / "demo_analytics_openapi_31.json"
WORKFLOW_FIXTURE_PATH = FIXTURES_DIR / "demo_report_workflow_v1.json"


def public_resolver(hostname, port, type=socket.SOCK_STREAM):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def load_workflow_fixture() -> dict[str, Any]:
    return json.loads(WORKFLOW_FIXTURE_PATH.read_text(encoding="utf-8"))


def setup_demo_workspace(
    prefix: str,
    *,
    include_workflow: bool = True,
    require_confirm_on_create: bool = True,
    upstream_origin: str = "https://api.acme-analytics.example",
):
    """Create a workspace, admin user, Acme Analytics integration, published assistant, and workflow."""
    workspace = Organization.objects.create(name=f"{prefix} Workspace")
    user = UserFactory.create(email=f"{prefix}@example.com")
    ensure_workspace_membership(user, workspace, role=WorkspaceRole.ADMIN)

    integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name=f"{prefix} Acme Analytics",
        upstream_origin=upstream_origin,
    )
    spec_rev, _, _ = import_spec_for_integration(
        integration,
        actor=user,
        source_type=SpecSourceType.JSON,
        content=OPENAPI_FIXTURE_PATH.read_text(encoding="utf-8"),
        activate=True,
    )
    ops = {
        op.public_name: op for op in ImportedOperation.objects.filter(revision=spec_rev)
    }
    assistant = Assistant.objects.create(
        workspace=workspace,
        name=f"{prefix} Assistant",
        description="Demo Acme Analytics assistant",
    )
    assistant_rev = publish_assistant_revision(
        assistant,
        actor=user,
        system_prompt="You are a helpful Acme Analytics assistant.",
        model_settings={"model": "gpt-4o-mini", "temperature": 0.1},
        grant_specs=[
            GrantSpec(
                imported_operation_id=ops["list_campaigns"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["list_channels"].id,
                exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["create_report"].id,
                exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                action_policy=OperationActionPolicy.WRITE,
                require_confirmation=require_confirm_on_create,
            ),
            GrantSpec(
                imported_operation_id=ops["get_report_status"].id,
                exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["delete_report"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.DESTRUCTIVE,
                require_confirmation=True,
            ),
        ],
    )
    workflow_rev = None
    if include_workflow:
        workflow_rev = publish_workflow_revision(
            assistant,
            actor=user,
            definition_dict=load_workflow_fixture(),
        )
    return {
        "workspace": workspace,
        "user": user,
        "integration": integration,
        "spec_revision": spec_rev,
        "ops": ops,
        "assistant": assistant,
        "assistant_revision": assistant_rev,
        "workflow_revision": workflow_rev,
    }


def collect_async_stream(response) -> list[bytes]:
    """Consume all bytes chunks from an async Django StreamingHttpResponse."""

    async def _consume() -> list[bytes]:
        chunks: list[bytes] = []
        async for chunk in response.streaming_content:
            chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
        return chunks

    return asyncio.run(_consume())


def make_openai_completion(
    *,
    content: str = "",
    tool_calls: Optional[list[dict[str, Any]]] = None,
    model: str = "gpt-4o-mini",
):
    """Build an OpenAI-SDK-compatible completion object for unit tests."""
    parsed_tcs = []
    for tc in tool_calls or []:
        args = tc.get("arguments", {})
        args_str = args if isinstance(args, str) else json.dumps(args, sort_keys=True)
        parsed_tcs.append(
            SimpleNamespace(
                id=tc.get("id", "call_1"),
                type="function",
                function=SimpleNamespace(name=tc["name"], arguments=args_str),
            )
        )
    message = SimpleNamespace(content=content, tool_calls=parsed_tcs or None)
    choice = SimpleNamespace(index=0, message=message, finish_reason="stop")
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return SimpleNamespace(model=model, choices=[choice], usage=usage)


class FakeOpenAIClient:
    """Deterministic fake OpenAI client that records outbound payloads."""

    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.recorded_requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.recorded_requests.append(kwargs)
        if not self._outcomes:
            return make_openai_completion(content="Done.")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(**kwargs)
        return outcome
