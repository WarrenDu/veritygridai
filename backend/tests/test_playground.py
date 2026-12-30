from fastapi.testclient import TestClient

from app.main import app


def test_playground_serves_the_policy_preview_form():
    response = TestClient(app).get("/playground")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<form id="preview"' in response.text
    assert 'Run policy preview' in response.text


def test_development_retains_docs_and_local_dashboard_cors():
    client = TestClient(app)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 200
    origin = "http://localhost:3000"
    response = client.options("/health", headers={"Origin": origin, "Access-Control-Request-Method": "GET"})
    assert response.headers["access-control-allow-origin"] == origin
