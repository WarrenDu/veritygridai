from fastapi.testclient import TestClient

from app.main import app


def test_playground_serves_the_policy_preview_form():
    response = TestClient(app).get("/playground")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<form id="preview"' in response.text
    assert 'Run policy preview' in response.text
