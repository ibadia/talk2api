import pytest
from rest_framework.reverse import reverse
from rest_framework.test import APIClient

from apps.jobs.tasks import sample_job
from apps.users.factories import UserFactory


class FakeTask:
    id = "sample-task-id"
    status = "PENDING"


class FakeAsyncResult:
    status = "SUCCESS"
    result = {"message": "done"}

    def __init__(self, task_id):
        self.task_id = task_id

    def successful(self):
        return True

    def failed(self):
        return False


@pytest.mark.django_db
def test_job_endpoints_require_admin_user():
    anon_client = APIClient()
    assert anon_client.post(reverse("job-trigger"), {"name": "demo"}).status_code == 401
    assert (
        anon_client.get(
            reverse("job-status", kwargs={"task_id": "sample-task-id"})
        ).status_code
        == 401
    )

    member = UserFactory.create(
        email="non-staff-jobs@example.com",
        is_staff=False,
        is_superuser=False,
    )
    member_client = APIClient()
    member_client.force_authenticate(user=member)
    assert (
        member_client.post(reverse("job-trigger"), {"name": "demo"}).status_code == 403
    )
    assert (
        member_client.get(
            reverse("job-status", kwargs={"task_id": "sample-task-id"})
        ).status_code
        == 403
    )


@pytest.mark.django_db
def test_trigger_job_returns_task_id(monkeypatch):
    monkeypatch.setattr(sample_job, "delay", lambda name: FakeTask())
    admin = UserFactory.create(email="staff-trigger@example.com", is_staff=True)
    client = APIClient()
    client.force_authenticate(user=admin)

    response = client.post(reverse("job-trigger"), {"name": "demo"})

    assert response.status_code == 202
    json_resp = response.json()
    assert json_resp["message"] == "Job queued successfully."
    assert json_resp["data"]["task_id"] == "sample-task-id"
    assert json_resp["data"]["status"] == "PENDING"


@pytest.mark.django_db
def test_job_status_returns_result(monkeypatch):
    monkeypatch.setattr("apps.jobs.api.views.AsyncResult", FakeAsyncResult)
    admin = UserFactory.create(email="staff-status@example.com", is_staff=True)
    client = APIClient()
    client.force_authenticate(user=admin)

    response = client.get(reverse("job-status", kwargs={"task_id": "sample-task-id"}))

    assert response.status_code == 200
    json_resp = response.json()
    assert json_resp["data"]["task_id"] == "sample-task-id"
    assert json_resp["data"]["status"] == "SUCCESS"
    assert json_resp["data"]["result"] == {"message": "done"}
