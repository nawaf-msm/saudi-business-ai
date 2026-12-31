import json
from pathlib import Path
from fastapi.testclient import TestClient
import app as app_module

ROOT = Path(__file__).resolve().parents[1]

def test_showcase_route_serves_public_file():
    client = TestClient(app_module.app)
    r = client.get("/showcase.html")
    assert r.status_code == 200
    assert "Saudi Business AI" in r.text
    assert "Project Showcase" in r.text

def test_other_routes_still_work():
    client = TestClient(app_module.app)
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200

def test_vercel_bundles_showcase_and_keeps_catchall():
    cfg = json.loads((ROOT / "vercel.json").read_text())
    assert cfg["functions"]["api/index.py"]["includeFiles"] == "public/showcase.html"
    assert cfg["rewrites"] == [{"source": "/(.*)", "destination": "/api/index"}]
    assert (ROOT / "public" / "showcase.html").is_file()
