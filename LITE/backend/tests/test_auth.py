from sqlalchemy import select

from app.models import LoginSession, User
from app.security import verify_password
from .conftest import register


def test_registration_creates_session_and_hashes_password(client, app):
    response = register(client, "  ANNA@example.com  ", "  Анна  ")
    assert response.status_code == 201
    assert response.json()["email"] == "anna@example.com"
    assert response.json()["name"] == "Анна"
    assert "ai_secretary_session" in response.cookies
    with app.state.session_factory() as db:
        user = db.scalar(select(User))
        assert user.password_hash != "password123"
        assert verify_password("password123", user.password_hash)
        assert db.scalar(select(LoginSession)).is_active


def test_registration_validates_fields_and_unique_email(client):
    assert register(client).status_code == 201
    duplicate = register(client, "ANNA@example.com")
    assert duplicate.status_code == 409
    short = client.post("/api/auth/register", json={"name": "", "email": "bad", "password": "1", "password_repeat": "2"})
    assert short.status_code == 422


def test_login_logout_and_session_persistence(client):
    register(client)
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    bad = client.post("/api/auth/login", json={"email": "anna@example.com", "password": "wrong-password"})
    assert bad.status_code == 401
    assert bad.json()["detail"] == "Неверный email или пароль"
    good = client.post("/api/auth/login", json={"email": "anna@example.com", "password": "password123"})
    assert good.status_code == 200
    assert client.get("/api/auth/me").status_code == 200
