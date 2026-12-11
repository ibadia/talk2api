from __future__ import annotations

import logging
import socket
from pathlib import Path

import httpx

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
from apps.integrations.services.confirmation_service import create_confirmation
from apps.integrations.services.executor_service import (
    ExecutionContext,
    execute_operation,
    sanitize_for_audit,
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


def _setup_published_assistant(prefix: str):
    ws = Organization.objects.create(name=f"{prefix} WS")
    user = UserFactory.create(email=f"{prefix}@example.com")
    ensure_workspace_membership(user, ws, role=WorkspaceRole.ADMIN)
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name=f"{prefix} Acme Analytics",
        upstream_origin="https://api.acme-analytics.example",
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
                imported_operation_id=ops["list_channels"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["create_report"].id,
                exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                action_policy=OperationActionPolicy.WRITE,
            ),
            GrantSpec(
                imported_operation_id=ops["delete_report"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.DESTRUCTIVE,
            ),
        ],
    )
    return ws, user, integration, ops, assistant


def test_direct_operation_executes_with_bearer_token_idempotency_key_and_projections():
    ws, user, _integration, _ops, assistant = _setup_published_assistant("exec-ok")
    captured_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.method == "GET" and request.url.path == "/api/v1/campaigns":
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "camp-1", "name": "Summer Sale"}],
                    "meta": {"total": 1},
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/reports":
            return httpx.Response(
                202,
                json={"job": {"id": "rpt-42", "status": "queued"}},
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        # 1. GET with query params and RFC 6901 response projections
        res_get = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="direct_chat",
                upstream_bearer_token="bearer-user-abc",
                trace_id="trace-get-1",
                response_projections={
                    "campaigns": "/data",
                    "total": "/meta/total",
                },
            ),
            operation_key_or_id="list_campaigns",
            arguments={"query": {"search": "Summer", "status": "active"}},
            http_client=client,
            resolver=_public_resolver,
        )
        assert res_get.ok is True
        assert res_get.status == AttemptStatus.SUCCEEDED
        assert res_get.http_status == 200
        assert res_get.data == {
            "campaigns": [{"id": "camp-1", "name": "Summer Sale"}],
            "total": 1,
        }
        req_get = captured_requests[0]
        assert req_get.headers["authorization"] == "Bearer bearer-user-abc"
        assert req_get.headers["x-trace-id"] == "trace-get-1"
        assert "idempotency-key" not in req_get.headers
        assert req_get.url.params["search"] == "Summer"
        assert req_get.url.params["status"] == "active"

        # 2. POST mutation attaches Idempotency-Key
        res_post = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="workflow_runner",
                upstream_bearer_token="bearer-user-abc",
                deduplication_key="dedup-report-1",
                trace_id="trace-post-1",
                response_projections={"report_id": "/job/id"},
            ),
            operation_key_or_id="POST /api/v1/reports",
            arguments={
                "body": {
                    "campaign_id": "camp-1",
                    "channel_ids": ["ch-1"],
                    "date_range": {
                        "start_date": "2026-01-01",
                        "end_date": "2026-01-31",
                    },
                }
            },
            http_client=client,
            resolver=_public_resolver,
        )
        assert res_post.ok is True
        assert res_post.http_status == 202
        assert res_post.data == {"report_id": "rpt-42"}
        req_post = captured_requests[1]
        assert req_post.headers["idempotency-key"] == "dedup-report-1"
        assert req_post.headers["authorization"] == "Bearer bearer-user-abc"


def test_workflow_only_operation_rejected_from_direct_chat_but_allowed_in_workflow():
    ws, user, _integration, _ops, assistant = _setup_published_assistant("wf-only")
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(202, json={"report_id": "rpt-99"})

    valid_body = {
        "body": {
            "campaign_id": "camp-1",
            "channel_ids": ["ch-1"],
            "date_range": {"start_date": "2026-01-01", "end_date": "2026-01-15"},
        }
    }

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        denied = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="direct_chat",
                upstream_bearer_token="tok-wf",
            ),
            operation_key_or_id="POST /api/v1/reports",
            arguments=valid_body,
            http_client=client,
            resolver=_public_resolver,
        )
        assert denied.ok is False
        assert denied.status == AttemptStatus.DENIED
        assert denied.error_code == "WORKFLOW_ONLY_OPERATION"
        assert call_count == 0

        allowed = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="workflow_runner",
                upstream_bearer_token="tok-wf",
            ),
            operation_key_or_id="POST /api/v1/reports",
            arguments=valid_body,
            http_client=client,
            resolver=_public_resolver,
        )
        assert allowed.ok is True
        assert call_count == 1


def test_destructive_operation_requires_and_consumes_server_confirmation():
    ws, user, integration, _ops, assistant = _setup_published_assistant("destr")
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(204)

    args = {"path": {"report_id": "rpt-del-1"}}
    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        # 1. Rejected without confirmation
        no_conf = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="direct_chat",
                upstream_bearer_token="tok-del",
            ),
            operation_key_or_id="delete_report",
            arguments=args,
            http_client=client,
            resolver=_public_resolver,
        )
        assert no_conf.ok is False
        assert no_conf.status == AttemptStatus.DENIED
        assert no_conf.error_code == "CONFIRMATION_REQUIRED"
        assert call_count == 0

        # 2. Succeeds with matching confirmation
        conf = create_confirmation(
            workspace=ws,
            actor=user,
            integration=integration,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments=args,
            target_summary="Delete report rpt-del-1",
        )
        ok_res = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="direct_chat",
                upstream_bearer_token="tok-del",
                confirmation_id=conf.id,
            ),
            operation_key_or_id="delete_report",
            arguments=args,
            http_client=client,
            resolver=_public_resolver,
        )
        assert ok_res.ok is True
        assert ok_res.http_status == 204
        assert call_count == 1

        # 3. Replay of consumed confirmation is blocked
        replay_res = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="direct_chat",
                upstream_bearer_token="tok-del",
                confirmation_id=conf.id,
            ),
            operation_key_or_id="delete_report",
            arguments=args,
            http_client=client,
            resolver=_public_resolver,
        )
        assert replay_res.ok is False
        assert replay_res.error_code == "CONFIRMATION_ALREADY_CONSUMED"
        assert call_count == 1


def test_upstream_401_reauth_and_mutation_timeout_unknown_outcome_and_error_mappings():
    ws, user, _integration, _ops, assistant = _setup_published_assistant("errors")

    # Missing bearer token -> REAUTH_REQUIRED without network call
    no_token = execute_operation(
        ExecutionContext(
            workspace_id=ws.id,
            actor=user,
            assistant=assistant,
            caller_context="direct_chat",
            upstream_bearer_token=None,
        ),
        operation_key_or_id="list_campaigns",
        arguments={},
        resolver=_public_resolver,
    )
    assert no_token.status == AttemptStatus.REAUTH_REQUIRED
    assert no_token.error_code == "UPSTREAM_AUTH_REQUIRED"

    # Upstream HTTP 401 -> REAUTH_REQUIRED
    def _status_handler(status_code: int):
        return httpx.MockTransport(lambda req: httpx.Response(status_code))

    with httpx.Client(transport=_status_handler(401)) as c401:
        res_401 = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="expired-tok",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c401,
            resolver=_public_resolver,
        )
        assert res_401.status == AttemptStatus.REAUTH_REQUIRED
        assert res_401.http_status == 401
        assert res_401.error_code == "UPSTREAM_AUTH_REQUIRED"

    with httpx.Client(transport=_status_handler(404)) as c404:
        res_404 = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="valid-tok",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c404,
            resolver=_public_resolver,
        )
        assert res_404.status == AttemptStatus.FAILED
        assert res_404.error_code == "UPSTREAM_NOT_FOUND"

    with httpx.Client(transport=_status_handler(422)) as c422:
        res_422 = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="valid-tok",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c422,
            resolver=_public_resolver,
        )
        assert res_422.status == AttemptStatus.FAILED
        assert res_422.error_code == "UPSTREAM_VALIDATION_ERROR"

    # Timeout on mutation -> UNKNOWN_OUTCOME; timeout on GET -> FAILED
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream timed out", request=request)

    with httpx.Client(transport=httpx.MockTransport(_timeout_handler)) as c_to:
        res_mut_to = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="workflow_runner",
                upstream_bearer_token="valid-tok",
                deduplication_key="mut-timeout-1",
            ),
            operation_key_or_id="POST /api/v1/reports",
            arguments={
                "body": {
                    "campaign_id": "camp-1",
                    "channel_ids": ["ch-1"],
                    "date_range": {
                        "start_date": "2026-01-01",
                        "end_date": "2026-01-10",
                    },
                }
            },
            http_client=c_to,
            resolver=_public_resolver,
        )
        assert res_mut_to.status == AttemptStatus.UNKNOWN_OUTCOME
        assert res_mut_to.error_code == "MUTATION_TIMEOUT_AMBIGUOUS"
        attempt = OperationAttempt.objects.get(pk=res_mut_to.attempt_id)
        assert attempt.status == AttemptStatus.UNKNOWN_OUTCOME
        assert attempt.sanitized_outcome["recoverable"] is True

        res_get_to = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="valid-tok",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c_to,
            resolver=_public_resolver,
        )
        assert res_get_to.status == AttemptStatus.FAILED
        assert res_get_to.error_code == "UPSTREAM_TIMEOUT"

    # HTTP 500 -> UPSTREAM_HTTP_ERROR
    with httpx.Client(transport=_status_handler(500)) as c500:
        res_500 = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                upstream_bearer_token="valid-tok",
            ),
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=c500,
            resolver=_public_resolver,
        )
        assert res_500.status == AttemptStatus.FAILED
        assert res_500.error_code == "UPSTREAM_HTTP_ERROR"

    # Transport error -> UNKNOWN_OUTCOME on mutation, FAILED on GET
    def _transport_err(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection reset", request=request)

    with httpx.Client(transport=httpx.MockTransport(_transport_err)) as c_err:
        res_mut_err = execute_operation(
            ExecutionContext(
                workspace_id=ws.id,
                actor=user,
                assistant=assistant,
                caller_context="workflow_runner",
                upstream_bearer_token="valid-tok",
            ),
            operation_key_or_id="POST /api/v1/reports",
            arguments={
                "body": {
                    "campaign_id": "camp-1",
                    "channel_ids": ["ch-1"],
                    "date_range": {
                        "start_date": "2026-01-01",
                        "end_date": "2026-01-10",
                    },
                }
            },
            http_client=c_err,
            resolver=_public_resolver,
        )
        assert res_mut_err.status == AttemptStatus.UNKNOWN_OUTCOME
        assert res_mut_err.error_code == "MUTATION_TRANSPORT_AMBIGUOUS"

    # Ungranted operation denied cleanly
    ungranted = execute_operation(
        ExecutionContext(
            workspace_id=ws.id,
            actor=user,
            assistant=assistant,
            upstream_bearer_token="valid-tok",
        ),
        operation_key_or_id="nonexistent_op",
        arguments={},
    )
    assert ungranted.ok is False
    assert ungranted.error_code == "OPERATION_NOT_GRANTED"


def test_secret_redaction_in_audit_attempts_and_logs(caplog):
    ws, user, _integration, _ops, assistant = _setup_published_assistant("redact")
    secret_token = "secret-bearer-token-xyz-999"

    # Verify helper directly
    scrubbed = sanitize_for_audit(
        {
            "Authorization": f"Bearer {secret_token}",
            "nested": {
                "api_key": "sk-1234",
                "password": "pw",
                "note": f"echo {secret_token}",
            },
        },
        secrets_to_strip=[secret_token],
    )
    assert scrubbed["Authorization"] == "[REDACTED]"
    assert scrubbed["nested"]["api_key"] == "[REDACTED]"
    assert scrubbed["nested"]["password"] == "[REDACTED]"
    assert secret_token not in scrubbed["nested"]["note"]

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "echo": f"received Bearer {secret_token}",
                "api_key": "raw-api-key",
                "token": secret_token,
                "safe": "ok",
            },
        )

    caplog.set_level(logging.DEBUG)
    ctx = ExecutionContext(
        workspace_id=ws.id,
        actor=user,
        assistant=assistant,
        upstream_bearer_token=secret_token,
        trace_id="trace-redact-1",
    )
    assert secret_token not in repr(ctx)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        result = execute_operation(
            ctx,
            operation_key_or_id="list_campaigns",
            arguments={},
            http_client=client,
            resolver=_public_resolver,
        )

    assert result.ok is True
    assert result.data["api_key"] == "[REDACTED]"
    assert result.data["token"] == "[REDACTED]"
    assert secret_token not in result.data["echo"]

    # Scan EVERY persisted OperationAttempt row and EVERY captured log record
    for attempt in OperationAttempt.objects.filter(workspace=ws):
        serialized_row = (
            f"{attempt.operation_key} {attempt.idempotency_key} "
            f"{attempt.error_code} {attempt.sanitized_outcome}"
        )
        assert secret_token not in serialized_row
        assert "raw-api-key" not in serialized_row

    for record in caplog.records:
        assert secret_token not in record.getMessage()
