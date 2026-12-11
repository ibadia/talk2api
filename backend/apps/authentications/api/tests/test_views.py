from rest_framework.reverse import reverse


def test_login_with_correct_cred(user, secret_pwd, api_client):
    data = {
        "email": user.email,
        "password": secret_pwd,
    }
    url = reverse("login_api")
    response = api_client.post(url, data)
    assert response.status_code == 200

    json_resp = response.json()
    assert json_resp["data"]["user"]["id"] == user.id
    assert json_resp["data"]["user"]["name"] == user.name
    assert json_resp["data"]["user"]["email"] == user.email


def test_login_with_incorrect_cred(user, api_client):
    data = {
        "email": user.email,
        "password": "invalid_cred",
    }
    url = reverse("login_api")
    response = api_client.post(url, data)
    assert response.status_code == 401


def test_login_unknown_email_does_not_enumerate_accounts(api_client):
    url = reverse("login_api")
    response = api_client.post(
        url,
        {"email": "nonexistent@example.com", "password": "SomePassword123!"},
    )
    assert response.status_code == 401


def test_login_with_validation_error(user, secret_pwd, api_client):
    data = {
        "email": user.email,
        "passwordd": secret_pwd,
    }
    url = reverse("login_api")
    response = api_client.post(url, data)
    assert response.status_code == 400


def test_change_password_verifies_current_password_and_strength(
    user, secret_pwd, api_client
):
    url = reverse("change_password")
    api_client.force_authenticate(user=user)

    wrong_current = api_client.post(
        url,
        {
            "current_password": "wrong_password",
            "new_password": "NewStrongPassword987!",
            "confirm_password": "NewStrongPassword987!",
        },
    )
    assert wrong_current.status_code == 400

    weak_new = api_client.post(
        url,
        {
            "current_password": secret_pwd,
            "new_password": "123",
            "confirm_password": "123",
        },
    )
    assert weak_new.status_code == 400

    ok_resp = api_client.post(
        url,
        {
            "current_password": secret_pwd,
            "new_password": "NewStrongPassword987!",
            "confirm_password": "NewStrongPassword987!",
        },
    )
    assert ok_resp.status_code == 200
    user.refresh_from_db()
    assert user.check_password("NewStrongPassword987!") is True
