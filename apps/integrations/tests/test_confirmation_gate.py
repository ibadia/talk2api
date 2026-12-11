from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from django.db import close_old_connections, connection
from django.utils import timezone

from apps.integrations.models import (
    ApiIntegration,
    ConfirmationStatus,
    OperationConfirmation,
)
from apps.integrations.services.confirmation_service import (
    ConfirmationError,
    compute_arguments_digest,
    consume_confirmation,
    create_confirmation,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization


def _setup_confirmation_fixtures(prefix: str = "conf"):
    ws = Organization.objects.create(name=f"{prefix} WS")
    actor = UserFactory.create(email=f"{prefix}-actor@example.com")
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name=f"{prefix} API",
        upstream_origin="https://api.acme-analytics.example",
    )
    return ws, actor, integration


def test_create_and_atomic_consume_confirmation_succeeds():
    ws, actor, integration = _setup_confirmation_fixtures("ok")
    args_a = {"path": {"report_id": "rpt-9"}, "query": {"force": True, "a": 1}}
    args_reordered = {"query": {"a": 1, "force": True}, "path": {"report_id": "rpt-9"}}
    assert compute_arguments_digest(args_a) == compute_arguments_digest(args_reordered)

    conf = create_confirmation(
        workspace=ws,
        actor=actor,
        integration=integration,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments=args_a,
        target_summary="Delete report rpt-9",
        ttl_seconds=120,
    )
    assert conf.status == ConfirmationStatus.PENDING
    assert conf.consumed_at is None

    consumed = consume_confirmation(
        confirmation_id=conf.id,
        workspace_id=ws.id,
        actor_id=actor.id,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments=args_reordered,
    )
    assert consumed.status == ConfirmationStatus.CONSUMED
    assert consumed.consumed_at is not None


def test_expired_confirmation_is_rejected_and_marked_expired():
    ws, actor, integration = _setup_confirmation_fixtures("exp")
    conf = create_confirmation(
        workspace=ws,
        actor=actor,
        integration=integration,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments={"path": {"report_id": "rpt-exp"}},
        target_summary="Delete expired report",
        ttl_seconds=60,
    )
    OperationConfirmation.objects.filter(pk=conf.pk).update(
        expires_at=timezone.now() - timedelta(seconds=5)
    )

    with pytest.raises(ConfirmationError) as exc_info:
        consume_confirmation(
            confirmation_id=conf.id,
            workspace_id=ws.id,
            actor_id=actor.id,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={"path": {"report_id": "rpt-exp"}},
        )
    assert exc_info.value.error_code == "CONFIRMATION_EXPIRED"

    conf.refresh_from_db()
    assert conf.status == ConfirmationStatus.EXPIRED


def test_argument_operation_and_actor_mismatch_rejected():
    ws, actor, integration = _setup_confirmation_fixtures("mismatch")
    other_actor = UserFactory.create(email="other-actor@example.com")
    other_ws = Organization.objects.create(name="Other WS")

    with pytest.raises(ConfirmationError) as cross_create:
        create_confirmation(
            workspace=other_ws,
            actor=actor,
            integration=integration,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={},
            target_summary="Cross workspace",
        )
    assert cross_create.value.error_code == "CONFIRMATION_MISMATCH"

    conf = create_confirmation(
        workspace=ws,
        actor=actor,
        integration=integration,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments={"path": {"report_id": "rpt-1"}},
        target_summary="Delete rpt-1",
    )

    # Wrong arguments
    with pytest.raises(ConfirmationError) as bad_args:
        consume_confirmation(
            confirmation_id=conf.id,
            workspace_id=ws.id,
            actor_id=actor.id,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={"path": {"report_id": "rpt-2"}},
        )
    assert bad_args.value.error_code == "CONFIRMATION_MISMATCH"

    # Wrong operation key
    with pytest.raises(ConfirmationError) as bad_op:
        consume_confirmation(
            confirmation_id=conf.id,
            workspace_id=ws.id,
            actor_id=actor.id,
            operation_key="POST /api/v1/reports",
            arguments={"path": {"report_id": "rpt-1"}},
        )
    assert bad_op.value.error_code == "CONFIRMATION_MISMATCH"

    # Wrong actor
    with pytest.raises(ConfirmationError) as bad_actor:
        consume_confirmation(
            confirmation_id=conf.id,
            workspace_id=ws.id,
            actor_id=other_actor.id,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={"path": {"report_id": "rpt-1"}},
        )
    assert bad_actor.value.error_code == "CONFIRMATION_MISMATCH"

    # Cross workspace appears as not found
    with pytest.raises(ConfirmationError) as bad_ws:
        consume_confirmation(
            confirmation_id=conf.id,
            workspace_id=other_ws.id,
            actor_id=actor.id,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={"path": {"report_id": "rpt-1"}},
        )
    assert bad_ws.value.error_code == "CONFIRMATION_NOT_FOUND"


def test_replay_double_consume_and_cancelled_confirmation_rejected():
    ws, actor, integration = _setup_confirmation_fixtures("replay")
    conf = create_confirmation(
        workspace=ws,
        actor=actor,
        integration=integration,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments={"path": {"report_id": "rpt-10"}},
        target_summary="Delete rpt-10",
    )
    consume_confirmation(
        confirmation_id=conf.id,
        workspace_id=ws.id,
        actor_id=actor.id,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments={"path": {"report_id": "rpt-10"}},
    )

    with pytest.raises(ConfirmationError) as replay_exc:
        consume_confirmation(
            confirmation_id=conf.id,
            workspace_id=ws.id,
            actor_id=actor.id,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={"path": {"report_id": "rpt-10"}},
        )
    assert replay_exc.value.error_code == "CONFIRMATION_ALREADY_CONSUMED"

    cancelled = create_confirmation(
        workspace=ws,
        actor=actor,
        integration=integration,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments={"path": {"report_id": "rpt-11"}},
        target_summary="Delete rpt-11",
    )
    OperationConfirmation.objects.filter(pk=cancelled.pk).update(
        status=ConfirmationStatus.CANCELLED
    )
    with pytest.raises(ConfirmationError) as cancel_exc:
        consume_confirmation(
            confirmation_id=cancelled.id,
            workspace_id=ws.id,
            actor_id=actor.id,
            operation_key="DELETE /api/v1/reports/{report_id}",
            arguments={"path": {"report_id": "rpt-11"}},
        )
    assert cancel_exc.value.error_code == "CONFIRMATION_CANCELLED"


@pytest.mark.django_db(transaction=True)
def test_eight_thread_concurrent_consume_allows_exactly_one_winner():
    ws, actor, integration = _setup_confirmation_fixtures("race")
    args = {"path": {"report_id": "rpt-race"}}
    conf = create_confirmation(
        workspace=ws,
        actor=actor,
        integration=integration,
        operation_key="DELETE /api/v1/reports/{report_id}",
        arguments=args,
        target_summary="Race delete rpt-race",
    )

    # Ensure SQLite shared-memory or file connection is usable across threads
    is_memory_sqlite = connection.vendor == "sqlite" and connection.settings_dict.get(
        "NAME"
    ) in (":memory:", "")
    if is_memory_sqlite:
        # On in-memory SQLite, Django shares the same single connection across threads
        # only when allow_thread_sharing is enabled.
        connection.inc_thread_sharing()

    barrier = threading.Barrier(8)
    winners: list[int] = []
    errors: list[str] = []
    lock = threading.Lock()

    def _worker(idx: int):
        try:
            barrier.wait(timeout=5)
            try:
                consume_confirmation(
                    confirmation_id=conf.id,
                    workspace_id=ws.id,
                    actor_id=actor.id,
                    operation_key="DELETE /api/v1/reports/{report_id}",
                    arguments=args,
                )
                with lock:
                    winners.append(idx)
            except ConfirmationError as exc:
                with lock:
                    errors.append(exc.error_code)
        finally:
            if not is_memory_sqlite:
                close_old_connections()

    try:
        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
    finally:
        if is_memory_sqlite:
            connection.dec_thread_sharing()

    assert len(winners) == 1
    assert len(errors) == 7
    assert all(code == "CONFIRMATION_ALREADY_CONSUMED" for code in errors)
