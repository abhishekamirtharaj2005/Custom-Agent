import base64
import os
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from hermclaw.dashboard.server import create_dashboard_app
from hermclaw.dashboard.service import DashboardService


@pytest.fixture
def test_app_and_file(tmp_path):
    # Create a dummy html app
    app_dir = tmp_path / "my_app"
    app_dir.mkdir()
    index_file = app_dir / "index.html"
    index_file.write_text("<!DOCTYPE html><html><body><h1>Hello Test App</h1></body></html>", encoding="utf-8")
    css_file = app_dir / "style.css"
    css_file.write_text("body { background: #000; color: #fff; }", encoding="utf-8")
    js_file = app_dir / "script.js"
    js_file.write_text("console.log('test');", encoding="utf-8")

    app = create_dashboard_app()
    client = TestClient(app, headers={"Authorization": f"Bearer {app.state.token_getter()}"})
    return client, index_file, app_dir


def test_artifacts_scan_endpoint(test_app_and_file):
    client, index_file, _ = test_app_and_file
    res = client.get("/api/artifacts")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)


def test_artifacts_resolve_endpoint(test_app_and_file):
    client, index_file, _ = test_app_and_file
    res = client.post("/api/artifacts/resolve", json={"path": str(index_file)})
    assert res.status_code == 200
    art = res.json()
    assert art["name"] == "index.html"
    assert art["type"] == "html"
    assert "token" in art
    assert "preview_url" in art

    # Non-existent file
    res_bad = client.post("/api/artifacts/resolve", json={"path": "/invalid/nonexistent/file.html"})
    assert res_bad.status_code == 404


def test_artifacts_content_endpoint(test_app_and_file):
    client, index_file, _ = test_app_and_file
    assert client.post("/api/artifacts/resolve", json={"path": str(index_file)}).status_code == 200
    res = client.get(f"/api/artifacts/content?path={index_file}")
    assert res.status_code == 200
    data = res.json()
    assert "Hello Test App" in data["content"]
    assert data["filename"] == "index.html"


def test_preview_serving_html_and_assets(test_app_and_file):
    client, index_file, app_dir = test_app_and_file
    # Resolve
    res = client.post("/api/artifacts/resolve", json={"path": str(index_file)})
    token = res.json()["token"]

    # Serve HTML
    html_res = client.get(f"/api/preview/{token}/index.html")
    assert html_res.status_code == 200
    assert "text/html" in html_res.headers["content-type"]
    assert "Hello Test App" in html_res.text

    # Serve relative CSS
    css_res = client.get(f"/api/preview/{token}/style.css")
    assert css_res.status_code == 200
    assert "text/css" in css_res.headers["content-type"]
    assert "background: #000" in css_res.text

    # Serve relative JS
    js_res = client.get(f"/api/preview/{token}/script.js")
    assert js_res.status_code == 200
    assert "application/javascript" in js_res.headers["content-type"]
    assert "console.log" in js_res.text


def test_preview_path_traversal_protection(test_app_and_file):
    client, index_file, app_dir = test_app_and_file
    res = client.post("/api/artifacts/resolve", json={"path": str(index_file)})
    token = res.json()["token"]

    # Attempt traversal out of folder
    bad_res = client.get(f"/api/preview/{token}/../../something_secret.txt")
    assert bad_res.status_code in (403, 404)
