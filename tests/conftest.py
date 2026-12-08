import os
import tempfile

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ["SCHEDULER_ENABLED"] = "0"
os.environ["ADMIN_PASSWORD"] = "test-pass"
os.environ["BASE_URL"] = "https://analytics.example.com"
os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"] = "dev-token"
os.environ["GOOGLE_CLIENT_ID"] = "cid"
os.environ["GOOGLE_CLIENT_SECRET"] = "csecret"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


@pytest.fixture
def session():
    with SessionLocal() as s:
        yield s


@pytest.fixture
def client():
    with TestClient(app, base_url="https://testserver") as c:
        yield c


@pytest.fixture
def auth_client(client):
    r = client.post("/login", data={"password": "test-pass"}, follow_redirects=False)
    assert r.status_code == 303
    return client


@pytest.fixture
def project(session):
    from app.models import Project

    p = Project(name="Два билета", domain="dvabileta.com.ua", currency="UAH")
    session.add(p)
    session.commit()
    return p
