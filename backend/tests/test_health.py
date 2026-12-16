from fastapi.testclient import TestClient

from uniboot.main import create_app


def test_liveness() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "uniboot-ai"
    assert response.headers["x-request-id"]


def test_unknown_route_is_404() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
