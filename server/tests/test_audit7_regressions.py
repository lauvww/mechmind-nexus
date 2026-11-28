"""审计 7 回归：限速、密钥、供应商默认、邮箱唯一、目录与媒体生命周期。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.config import Settings, settings
from app.models import AssetCategory, LLMProvider, MediaFile, User
from app.services.assets3d import catalog


def test_login_lockout_does_not_block_correct_password(
    client: TestClient, teacher
):
    """账号被错误尝试锁定时，正确密码仍能登录（避免知道账号就能锁死管理员）。"""
    for _ in range(5):
        response = client.post(
            "/api/auth/login",
            json={"identifier": teacher.email, "password": "wrong-password"},
        )
        assert response.status_code == 401
    blocked = client.post(
        "/api/auth/login",
        json={"identifier": teacher.email, "password": "wrong-password"},
    )
    assert blocked.status_code == 429

    ok = client.post(
        "/api/auth/login",
        json={"identifier": teacher.email, "password": "pass12345"},
    )
    assert ok.status_code == 200


def test_register_email_is_case_insensitive(client: TestClient):
    first = client.post(
        "/api/auth/register",
        json={"email": "Case@Test.edu.cn", "password": "pass12345"},
    )
    assert first.status_code == 200
    second = client.post(
        "/api/auth/register",
        json={"email": "case@test.edu.cn", "password": "pass12345"},
    )
    assert second.status_code == 409


def test_only_one_default_provider(client: TestClient, admin_headers):
    first = client.post(
        "/api/v1/mechmind/admin/llm/providers",
        json={
            "name": "默认一",
            "base_url": "https://api.openai.com/v1",
            "is_default": True,
        },
        headers=admin_headers,
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/api/v1/mechmind/admin/llm/providers",
        json={
            "name": "默认二",
            "base_url": "https://api.openai.com/v1",
            "is_default": True,
        },
        headers=admin_headers,
    )
    assert second.status_code == 200, second.text

    listing = client.get(
        "/api/v1/mechmind/admin/llm/providers", headers=admin_headers
    ).json()
    defaults = [row for row in listing["providers"] if row["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["name"] == "默认二"


def test_media_delete_removes_metadata_and_file(
    client: TestClient, session: Session, student_headers
):
    payload = b"media lifecycle regression"
    created = client.post(
        "/api/media",
        files={"file": ("a.txt", payload, "text/plain")},
        headers=student_headers,
    )
    assert created.status_code == 200
    media_uuid = created.json()["media_uuid"]
    row = session.exec(select(MediaFile).where(MediaFile.media_uuid == media_uuid)).first()
    assert row is not None
    path = Path(settings.upload_path) / row.stored_path
    assert path.is_file()

    deleted = client.delete(f"/api/media/{media_uuid}", headers=student_headers)
    assert deleted.status_code == 200
    session.expire_all()
    assert session.exec(
        select(MediaFile).where(MediaFile.media_uuid == media_uuid)
    ).first() is None
    assert not path.exists()


def test_category_seed_does_not_resurrect_deleted_directory(session: Session):
    root = session.exec(
        select(AssetCategory).where(AssetCategory.parent_id.is_(None))
    ).first()
    assert root is not None
    before = len(session.exec(select(AssetCategory)).all())
    session.delete(root)
    session.commit()
    created = catalog.seed_categories(session)
    assert created == 0
    assert len(session.exec(select(AssetCategory)).all()) == before - 1


def test_cors_wildcard_is_rejected():
    with pytest.raises(ValueError):
        Settings(
            cors_origins="*",
            jwt_secret="x" * 48,
            _env_file=None,
        )