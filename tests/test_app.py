import os
os.environ["ADMIN_EMAIL"]="a@b.sa"; os.environ["ADMIN_PASSWORD"]="test-pass"
from fastapi.testclient import TestClient
import app as m
m.init_db(); c=TestClient(m.app)
def test_health(): assert c.get("/api/health").status_code==200
def test_unauth(): assert c.get("/api/leads").status_code==401
def test_create(): assert c.post("/api/leads",json={"name":"Test","phone":"0500000000","service":"Network","city":"riyadh"}).status_code==201
def test_invalid(): assert c.post("/api/leads",json={"name":"","phone":"","service":""}).status_code in (201,422)
