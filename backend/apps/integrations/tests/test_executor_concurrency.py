from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
from django.db import close_old_connections, connection

from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    AttemptStatus,
    ImportedOperation,
    OperationActionPolicy,
    OperationAttempt,
    OperationExposureMode,
    SpecSourceType,
)
from apps.integrations.services.executor_service import (
    ExecutionContext,
    execute_operation,
)
from apps.integrations.services.import_service import import_spec_for_integration
from apps.integrations.services.publish_service import (
    GrantSpec,
    publish_assistant_revision,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership

FIXTURE_PATH = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "portable"
    / "demo_analytics_openapi_31.json"
)


def _public_resolver(hostname, port, type=socket.SOCK_STREAM):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _setup_assistant(
    prefix: str, upstream_origin: str = "https://api.acme-analytics.example"
):
    ws = Organization.objects.create(name=f"{prefix} WS")
    user = UserFactory.create(email=f"{prefix}@example.com")
    ensure_workspace_membership(user, ws, role=WorkspaceRole.ADMIN)
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name=f"{prefix} API",
        upstream_origin=upstream_origin,
    )
    rev, _, _ = import_spec_for_integration(
        integration,
        actor=user,
        source_type=SpecSourceType.JSON,
        content=FIXTURE_PATH.read_text(encoding="utf-8"),
        activate=True,
    )
    ops = {op.public_name: op for op in ImportedOperation.objects.filter(revision=rev)}
    assistant = Assistant.objects.create(workspace=ws, name=f"{prefix} Bot")
    publish_assistant_revision(
        assistant,
        actor=user,
        grant_specs=[
            GrantSpec(
                imported_operation_id=ops["list_campaigns"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["create_report"].id,
                exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                action_policy=OperationActionPolicy.WRITE,
            ),
        ],
    )
    return ws, user, integration, assistant


@pytest.mark.django_db(transaction=True)
def test_eight_thread_concurrent_duplicate_dedup_key_fires_outbound_http_once():
    ws, user, _integration, assistant = _setup_assistant("conc-dedup")
    http_calls = 0
    in_atomic_during_http: list[bool] = []
    counter_lock = threading.Lock()

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        with counter_lock:
            http_calls += 1
            in_atomic_during_http.append(connection.in_atomic_block)
        time.sleep(0.05)
        return httpx.Response(202, json={"report_id": "rpt-once"})

    is_memory_sqlite = connection.vendor == "sqlite" and connection.settings_dict.get(
        "NAME"
    ) in (":memory:", "")
    if is_memory_sqlite:
        connection.inc_thread_sharing()

    barrier = threading.Barrier(8)
    results = []
    res_lock = threading.Lock()
    valid_args = {
        "body": {
            "campaign_id": "camp-1",
            "channel_ids": ["ch-1"],
            "date_range": {"start_date": "2026-01-01", "end_date": "2026-01-31"},
        }
    }

    def _worker():
        try:
            with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
                barrier.wait(timeout=5)
                res = execute_operation(
                    ExecutionContext(
                        workspace_id=ws.id,
                        actor=user,
                        assistant=assistant,
                        caller_context="workflow_runner",
                        upstream_bearer_token="tok-conc",
                        deduplication_key="concurrent-submit-1",
                    ),
                    operation_key_or_id="POST /api/v1/reports",
                    arguments=valid_args,
                    http_client=client,
                    resolver=_public_resolver,
                )
                with res_lock:
                    results.append(res)
        finally:
            if not is_memory_sqlite:
                close_old_connections()

    try:
        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
    finally:
        if is_memory_sqlite:
            connection.dec_thread_sharing()

    assert http_calls == 1
    assert in_atomic_during_http == [False]
    assert len(results) == 8
    succeeded = [r for r in results if r.ok]
    duplicates = [r for r in results if r.error_code == "DUPLICATE_IN_FLIGHT"]
    assert len(succeeded) == 1
    assert len(duplicates) == 7
    assert (
        OperationAttempt.objects.filter(
            workspace=ws, deduplication_key="concurrent-submit-1"
        ).count()
        == 1
    )


def test_executor_enforces_response_size_cap_and_disables_redirects(settings):
    settings.CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES = 128
    ws, user, _integration, assistant = _setup_assistant("cap-redir")

    def _oversize_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 512)

    with httpx.Client(transport=httpx.MockTransport(_oversize_handler)) as c_big:
        big_res = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="tok-cap",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c_big,
            resolver=_public_resolver,
        )
        assert big_res.ok is False
        assert big_res.status == AttemptStatus.FAILED
        assert big_res.error_code == "RESPONSE_TOO_LARGE"

    redirect_targets_hit: list[str] = []

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        redirect_targets_hit.append(str(request.url))
        return httpx.Response(
            302,
            headers={"location": "http://169.254.169.254/latest/meta-data/"},
        )

    with httpx.Client(transport=httpx.MockTransport(_redirect_handler)) as c_redir:
        redir_res = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="tok-redir",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c_redir,
            resolver=_public_resolver,
        )
        assert redir_res.ok is False
        assert redir_res.status == AttemptStatus.FAILED
        assert redir_res.error_code == "REDIRECT_NOT_ALLOWED"
        assert len(redirect_targets_hit) == 1


def test_executor_blocks_ssrf_and_invalid_arguments_before_network_io():
    ws, user, _integration, assistant = _setup_assistant(
        "ssrf-exec", upstream_origin="https://169.254.169.254"
    )
    called = False

    def _never_called(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(_never_called)) as client:
        # 1. Invalid arguments blocked before claim/HTTP
        invalid_res = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="tok-1",
            ),
            operation_key_or_id="list_campaigns",
            arguments={"query": {"status": "nonexistent_enum"}},
            http_client=client,
        )
        assert invalid_res.ok is False
        assert invalid_res.error_code == "INVALID_ARGUMENTS"
        assert called is False

        # 2. SSRF metadata IP blocked before HTTP
        ssrf_res = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="tok-1",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=client,
        )
        assert ssrf_res.ok is False
        assert ssrf_res.status == AttemptStatus.DENIED
        assert ssrf_res.error_code == "SSRF_BLOCKED"
        assert called is False
