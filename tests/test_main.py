from fastapi.testclient import TestClient
from sqlalchemy import event

from app.core.database import engine
from app.main import app

client = TestClient(app)


def test_unknown_path_returns_404() -> None:
    response = client.get("/not-exists")

    assert response.status_code == 404


def test_health_without_login() -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_db_connections_are_closed_on_shutdown() -> None:
    disposed: list[object] = []

    def on_disposed(target: object) -> None:
        disposed.append(target)

    event.listen(engine.sync_engine, "engine_disposed", on_disposed)
    try:
        with TestClient(app):
            assert disposed == []  # 서버가 켜져 있는 동안에는 닫지 않는다
    finally:
        event.remove(engine.sync_engine, "engine_disposed", on_disposed)

    assert len(disposed) == 1
