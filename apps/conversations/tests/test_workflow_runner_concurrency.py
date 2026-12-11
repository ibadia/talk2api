from __future__ import annotations

import threading
import time
from datetime import timedelta

import httpx
import pytest
from django.contrib.admin.sites import AdminSite
from django.db import close_old_connections, connection
from django.test import RequestFactory
from django.utils import timezone

from apps.conversations.admin import (
    WorkflowRevisionAdmin,
    WorkflowRevisionAdminForm,
    WorkflowRunAdmin,
)
from apps.conversations.models import WorkflowRevision, WorkflowRun, WorkflowRunStatus
from apps.conversations.services.chat_service import create_conversation
from apps.conversations.services.workflow_runner_service import (
    ConcurrentRunClaimError,
    check_workflow_run_status,
    start_or_resume_workflow_run,
)
from apps.conversations.tests.helpers import (
    load_workflow_fixture,
    public_resolver,
    setup_demo_workspace,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership


@pytest.mark.django_db(transaction=True)
def test_eight_thread_concurrent_resume_cas_claim_submits_report_at_most_once():
    setup = setup_demo_workspace("wf-cas", require_confirm_on_create=True)
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    submit_calls = 0
    in_atomic_during_http: list[bool] = []
    lock = threading.Lock()

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal submit_calls
        if request.url.path == "/api/v1/campaigns":
            return httpx.Response(200, json={"data": [{"id": "cmp_1", "name": "C1"}]})
        if request.url.path == "/api/v1/campaigns/cmp_1/channels":
            return httpx.Response(200, json={"data": [{"id": "ch_1", "name": "Meta"}]})
        if request.method == "POST" and request.url.path == "/api/v1/reports":
            with lock:
                submit_calls += 1
                in_atomic_during_http.append(connection.in_atomic_block)
            time.sleep(0.05)
            return httpx.Response(
                202, json={"data": {"report_id": "rep_cas_1", "status": "queued"}}
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as setup_http:
        o1 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            workflow_key="demo_create_report_v1",
            upstream_bearer_token="tok-cas",
            http_client=setup_http,
            resolver=public_resolver,
        )
        o2 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o1.run,
            user_input={"campaign_id": "cmp_1"},
            upstream_bearer_token="tok-cas",
            http_client=setup_http,
            resolver=public_resolver,
        )
        o3 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o2.run,
            user_input={
                "channel_ids": ["ch_1"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "pdf",
            },
            upstream_bearer_token="tok-cas",
            http_client=setup_http,
            resolver=public_resolver,
        )

    assert o3.run.status == WorkflowRunStatus.WAITING_CONFIRMATION
    target_run_id = o3.run.id
    snapshot_version = o3.run.version

    is_memory_sqlite = connection.vendor == "sqlite" and connection.settings_dict.get(
        "NAME"
    ) in (":memory:", "")
    if is_memory_sqlite:
        connection.inc_thread_sharing()

    barrier = threading.Barrier(8)
    winners = []
    conflicts = []
    res_lock = threading.Lock()

    def _worker():
        try:
            # Each thread reads the same run snapshot at snapshot_version before racing
            thread_run = WorkflowRun.objects.select_related(
                "workflow_revision", "pending_confirmation"
            ).get(pk=target_run_id)
            assert thread_run.version == snapshot_version
            with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
                barrier.wait(timeout=5)
                try:
                    outcome = start_or_resume_workflow_run(
                        conv,
                        actor=setup["user"],
                        run=thread_run,
                        confirmation_decision="confirm",
                        upstream_bearer_token="tok-cas",
                        http_client=client,
                        resolver=public_resolver,
                    )
                    with res_lock:
                        winners.append(outcome)
                except ConcurrentRunClaimError as exc:
                    with res_lock:
                        conflicts.append(exc)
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

    assert len(winners) == 1
    assert len(conflicts) == 7
    assert submit_calls == 1
    assert in_atomic_during_http == [False]
    refreshed = WorkflowRun.objects.get(pk=target_run_id)
    assert refreshed.status == WorkflowRunStatus.QUEUED
    assert refreshed.upstream_job_id == "rep_cas_1"
    assert refreshed.claim_token is None


@pytest.mark.django_db
def test_status_check_enforces_backoff_polling_window_and_upstream_failure_path(
    settings,
):
    settings.CHATBOT_WORKFLOW_POLL_BASE_SECONDS = 5
    settings.CHATBOT_WORKFLOW_POLL_MAX_SECONDS = 60
    settings.CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS = 600

    setup = setup_demo_workspace("wf-poll-edge")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )
    run = WorkflowRun.objects.create(
        workspace=setup["workspace"],
        owner=setup["user"],
        conversation=conv,
        workflow_revision=setup["workflow_revision"],
        current_step="check_report_status",
        status=WorkflowRunStatus.QUEUED,
        typed_state={"report_id": "rep_edge_1"},
        upstream_job_id="rep_edge_1",
        next_check_after=timezone.now() + timedelta(seconds=30),
        check_attempts=0,
    )

    upstream_hits = 0

    def _fail_job_handler(request: httpx.Request) -> httpx.Response:
        nonlocal upstream_hits
        upstream_hits += 1
        return httpx.Response(
            200,
            json={
                "data": {
                    "report_id": "rep_edge_1",
                    "status": "failed",
                    "error_message": "Warehouse query timed out",
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_fail_job_handler)) as http_client:
        # 1. Throttled when next_check_after is in the future and force=False
        throttled = check_workflow_run_status(
            run,
            actor=setup["user"],
            upstream_bearer_token="tok-edge",
            force=False,
            http_client=http_client,
            resolver=public_resolver,
        )
        assert throttled.checked is False
        assert throttled.throttled is True
        assert throttled.retry_after_seconds is not None
        assert upstream_hits == 0

        # 2. Forced check hits upstream and transitions to FAILED with sanitized reason
        failed_out = check_workflow_run_status(
            run,
            actor=setup["user"],
            upstream_bearer_token="tok-edge",
            force=True,
            http_client=http_client,
            resolver=public_resolver,
        )
        assert failed_out.checked is True
        assert failed_out.run.status == WorkflowRunStatus.FAILED
        assert failed_out.run.result_data["job_error"] == "Warehouse query timed out"
        assert upstream_hits == 1

    # 3. Poll window exceeded transitions QUEUED run to FAILED without calling upstream
    expired_run = WorkflowRun.objects.create(
        workspace=setup["workspace"],
        owner=setup["user"],
        conversation=conv,
        workflow_revision=setup["workflow_revision"],
        current_step="check_report_status",
        status=WorkflowRunStatus.QUEUED,
        typed_state={"report_id": "rep_expired"},
        upstream_job_id="rep_expired",
        next_check_after=timezone.now() - timedelta(seconds=5),
    )
    WorkflowRun.objects.filter(pk=expired_run.pk).update(
        created_at=timezone.now() - timedelta(seconds=900)
    )
    expired_run.refresh_from_db()

    window_out = check_workflow_run_status(
        expired_run,
        actor=setup["user"],
        upstream_bearer_token="tok-edge",
        force=True,
    )
    assert window_out.checked is False
    assert window_out.run.status == WorkflowRunStatus.FAILED
    assert window_out.run.error_data["code"] == "POLL_WINDOW_EXCEEDED"


@pytest.mark.django_db
def test_status_check_handles_upstream_401_reauth_and_resumes_with_fresh_token():
    setup = setup_demo_workspace("wf-poll-401")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )
    run = WorkflowRun.objects.create(
        workspace=setup["workspace"],
        owner=setup["user"],
        conversation=conv,
        workflow_revision=setup["workflow_revision"],
        current_step="check_report_status",
        status=WorkflowRunStatus.QUEUED,
        typed_state={
            "campaign_id": "cmp_101",
            "channel_ids": ["ch_meta"],
            "format": "pdf",
            "report_id": "rep_401",
        },
        upstream_job_id="rep_401",
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") == "Bearer stale-tok":
            return httpx.Response(401, json={"error": "expired"})
        return httpx.Response(
            200,
            json={
                "data": {
                    "report_id": "rep_401",
                    "status": "completed",
                    "download_url": "https://api.acme-analytics.example/downloads/rep_401.pdf",
                    "completed_at": "2026-12-09T19:00:00Z",
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http_client:
        out_401 = check_workflow_run_status(
            run,
            actor=setup["user"],
            upstream_bearer_token="stale-tok",
            force=True,
            http_client=http_client,
            resolver=public_resolver,
        )
        assert out_401.run.status == WorkflowRunStatus.REAUTH_REQUIRED
        assert out_401.run.upstream_job_id == "rep_401"

        out_ok = check_workflow_run_status(
            out_401.run,
            actor=setup["user"],
            upstream_bearer_token="fresh-tok",
            force=True,
            http_client=http_client,
            resolver=public_resolver,
        )
        assert out_ok.run.status == WorkflowRunStatus.COMPLETED
        assert (
            out_ok.run.result_data["download_url"]
            == "https://api.acme-analytics.example/downloads/rep_401.pdf"
        )


@pytest.mark.django_db
def test_django_admin_validates_workflow_json_and_enforces_workspace_isolation():
    setup_a = setup_demo_workspace("admin-a")
    setup_b = setup_demo_workspace("admin-b")

    # 1. WorkflowRevisionAdminForm rejects invalid workflow JSON on clean
    bad_def = load_workflow_fixture()
    bad_def["steps"]["list_campaigns"]["next_step"] = "missing_target"
    bad_form = WorkflowRevisionAdminForm(
        data={
            "workspace": setup_a["workspace"].id,
            "assistant": setup_a["assistant"].id,
            "definition": bad_def,
            "is_published": True,
        }
    )
    assert bad_form.is_valid() is False
    assert "definition" in bad_form.errors

    # 2. WorkflowRevisionAdminForm accepts valid workflow JSON and populates metadata
    good_form = WorkflowRevisionAdminForm(
        data={
            "workspace": setup_a["workspace"].id,
            "assistant": setup_a["assistant"].id,
            "definition": load_workflow_fixture(),
            "is_published": True,
        }
    )
    assert good_form.is_valid(), good_form.errors
    saved_rev = good_form.save()
    assert saved_rev.workflow_key == "demo_create_report_v1"
    assert saved_rev.version_number == 2
    assert "POST /api/v1/reports" in saved_rev.referenced_operation_keys

    # 3. Workspace-scoped Django Admin querysets isolate Workspace A staff from Workspace B
    staff_a = UserFactory.create(email="staff-a@example.com", is_staff=True)
    ensure_workspace_membership(staff_a, setup_a["workspace"], role=WorkspaceRole.ADMIN)

    conv_a = create_conversation(
        workspace=setup_a["workspace"],
        owner=setup_a["user"],
        assistant=setup_a["assistant"],
    )
    conv_b = create_conversation(
        workspace=setup_b["workspace"],
        owner=setup_b["user"],
        assistant=setup_b["assistant"],
    )
    run_a = WorkflowRun.objects.create(
        workspace=setup_a["workspace"],
        owner=setup_a["user"],
        conversation=conv_a,
        workflow_revision=setup_a["workflow_revision"],
        current_step="list_campaigns",
        status=WorkflowRunStatus.RUNNING,
    )
    run_b = WorkflowRun.objects.create(
        workspace=setup_b["workspace"],
        owner=setup_b["user"],
        conversation=conv_b,
        workflow_revision=setup_b["workflow_revision"],
        current_step="list_campaigns",
        status=WorkflowRunStatus.RUNNING,
    )

    rf = RequestFactory()
    req = rf.get("/admin/conversations/workflowrun/")
    req.user = staff_a

    site = AdminSite()
    rev_admin = WorkflowRevisionAdmin(WorkflowRevision, site)
    run_admin = WorkflowRunAdmin(WorkflowRun, site)

    visible_rev_ws = set(
        rev_admin.get_queryset(req).values_list("workspace_id", flat=True)
    )
    assert visible_rev_ws == {setup_a["workspace"].id}

    visible_run_ids = set(run_admin.get_queryset(req).values_list("id", flat=True))
    assert visible_run_ids == {run_a.id}
    assert run_b.id not in visible_run_ids
    assert run_admin.has_add_permission(req) is False
    assert run_admin.has_change_permission(req, run_a) is False
    assert run_admin.has_delete_permission(req, run_a) is False

    # Verify 409 Conflict returned when WorkflowRun is already claimed via status-check API
    claimed_run = WorkflowRun.objects.create(
        workspace=setup_a["workspace"],
        owner=setup_a["user"],
        conversation=conv_a,
        workflow_revision=setup_a["workflow_revision"],
        current_step="check_report_status",
        status=WorkflowRunStatus.QUEUED,
        typed_state={"report_id": "rep_locked"},
        upstream_job_id="rep_locked",
        claim_token="already-locked-token",
    )
    from rest_framework.test import APIClient

    api_client = APIClient()
    api_client.force_authenticate(user=setup_a["user"])
    conflict_resp = api_client.post(
        f"/api/v1/workflow-runs/{claimed_run.id}/status-check/",
        {"force": True},
    )
    assert conflict_resp.status_code == 409
    assert conflict_resp.data["error"]["code"] == "CONCURRENT_RUN_CLAIM"

    # Non-status-check step returns 400
    bad_step_resp = api_client.post(
        f"/api/v1/workflow-runs/{run_a.id}/status-check/",
        {"force": True},
    )
    assert bad_step_resp.status_code == 400
    assert bad_step_resp.data["error"]["code"] == "NOT_A_STATUS_CHECK_STEP"

    # Confirm Organization FK scoping excludes Workspace B for staff_a
    ws_field = WorkflowRevision._meta.get_field("workspace")
    ws_formfield = rev_admin.formfield_for_foreignkey(ws_field, req)
    assert list(ws_formfield.queryset.values_list("id", flat=True)) == [
        setup_a["workspace"].id
    ]
    assert Organization.objects.count() >= 2
