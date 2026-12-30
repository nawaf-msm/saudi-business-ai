from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Form
from fastapi.responses import RedirectResponse
import hashlib, hmac, re, secrets, time
from collections import defaultdict, deque
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
from ai_service import analyze_lead  # noqa: E402
DB_PATH = Path(os.getenv("DATABASE_PATH", APP_DIR / "leads.db"))

app = FastAPI(
    title="Saudi Business AI",
    description="A lightweight lead-management and follow-up assistant for Saudi SMEs and engineering service providers.",
    version="0.1.0",
)


DATABASE_URL=os.getenv("DATABASE_URL","")
class Cur:
 def __init__(self,c,inserted_id=None): self.c=c; self._inserted_id=inserted_id
 def fetchone(self): return self.c.fetchone()
 def fetchall(self): return self.c.fetchall()
 @property
 def lastrowid(self):
  # psycopg3 cursors have no lastrowid; the id comes from RETURNING id.
  if self._inserted_id is not None: return self._inserted_id
  return getattr(self.c,'lastrowid',None)
 @property
 def rowcount(self): return self.c.rowcount
class Conn:
 def __init__(self):
  if DATABASE_URL:
   import psycopg
   from psycopg.rows import dict_row
   self.raw=psycopg.connect(DATABASE_URL,row_factory=dict_row); self.pg=True
  else:
   self.raw=sqlite3.connect(DB_PATH); self.raw.row_factory=sqlite3.Row; self.pg=False
 def execute(self,q,params=()):
  if self.pg:
   q=q.replace("INTEGER PRIMARY KEY AUTOINCREMENT","SERIAL PRIMARY KEY").replace("?","%s")
   cur=self.raw.execute(q,params)
   inserted_id=None
   if q.strip().upper().startswith("INSERT"):
    # q already executed above without RETURNING; fetch id via lastval()
    row=self.raw.execute("SELECT lastval() AS id").fetchone()
    inserted_id=dict(row)["id"] if row else None
   return Cur(cur,inserted_id)
  return Cur(self.raw.execute(q,params))
 def commit(self): self.raw.commit()
 def close(self): self.raw.close()
@contextmanager
def db():
    conn = Conn()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            company TEXT DEFAULT '',
            service TEXT NOT NULL,
            details TEXT DEFAULT '',
            category TEXT NOT NULL,
            priority TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'New',
            follow_up TEXT NOT NULL,
            created_at TEXT NOT NULL,
            ai_analysis TEXT DEFAULT ''
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL DEFAULT '/',
            visited_at TEXT NOT NULL
        )""")
        # Migration for existing databases (Neon PostgreSQL / SQLite).
        if getattr(conn, 'pg', False):
            conn.execute("ALTER TABLE leads ADD COLUMN IF NOT EXISTS ai_analysis TEXT DEFAULT ''")
        else:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()]
            if 'ai_analysis' not in cols:
                conn.execute("ALTER TABLE leads ADD COLUMN ai_analysis TEXT DEFAULT ''")



def record_visit(path: str = "/") -> None:
    """Count one homepage visit. Never breaks the page if the DB is down."""
    try:
        with db() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS visits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL DEFAULT '/',
                visited_at TEXT NOT NULL
            )""")
            conn.execute(
                "INSERT INTO visits (path, visited_at) VALUES (?, ?)",
                (path, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
    except Exception:
        pass


def total_visits() -> int:
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            path TEXT NOT NULL DEFAULT '/',
            visited_at TEXT NOT NULL
        )""")
        row = conn.execute("SELECT COUNT(*) AS total FROM visits").fetchone()
    return int(dict(row)["total"])


ADMIN_EMAIL=os.getenv("ADMIN_EMAIL","admin@saudi-business-ai.sa")
ADMIN_PASSWORD=os.getenv("ADMIN_PASSWORD","")
SESSION_TTL_SECONDS=12*60*60
def _session_secret() -> bytes:
    # Stateless signed session: survives serverless instance changes.
    # SESSION_SECRET is preferred; falls back to a key derived from the
    # admin password so existing deployments keep working.
    secret=os.getenv("SESSION_SECRET","")
    if secret: return secret.encode()
    return hashlib.sha256(("saudi-business-ai-session:"+ADMIN_PASSWORD).encode()).digest()
def make_session_token() -> str:
    expiry=str(int(time.time())+SESSION_TTL_SECONDS)
    sig=hmac.new(_session_secret(),expiry.encode(),hashlib.sha256).hexdigest()
    return f"{expiry}.{sig}"
def logged_in(request):
    token=request.cookies.get("session") or ""
    try:
        expiry,sig=token.rsplit(".",1)
        if int(expiry)<int(time.time()): return False
    except (ValueError,TypeError):
        return False
    expected=hmac.new(_session_secret(),expiry.encode(),hashlib.sha256).hexdigest()
    return bool(ADMIN_PASSWORD) and secrets.compare_digest(sig,expected)
# Best-effort per-IP rate limiting (in-memory; resets per serverless
# instance, so it slows abuse but is not a hard guarantee).
_RATE_BUCKETS: dict[str, deque]=defaultdict(deque)
def rate_limited(key: str, limit: int, window_seconds: int, record: bool=True) -> bool:
    now=time.time(); bucket=_RATE_BUCKETS[key]
    while bucket and bucket[0]<=now-window_seconds: bucket.popleft()
    if len(bucket)>=limit: return True
    if record: bucket.append(now)
    return False
def client_ip(request) -> str:
    forwarded=request.headers.get("x-forwarded-for","")
    if forwarded: return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
LOGIN_HTML = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><rect width=%22100%22 height=%22100%22 rx=%2224%22 fill=%22%230B1F3A%22/><path d=%22M25 70 L50 25 L75 70 L62 70 L50 48 L38 70Z%22 fill=%22%2310B981%22/></svg>">
<title id="t">تسجيل الدخول</title></head>
<body style="font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0">
<form method="post" style="background:#fff;padding:32px;border-radius:16px;width:min(340px,90vw);box-sizing:border-box">
<div style="display:flex;justify-content:space-between;align-items:center;gap:10px"><h2 style="margin:0">Saudi Business AI</h2>
<select id="langSwitch" onchange="setLang(this.value)" aria-label="Language">
<option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select></div>
<p id="sub">دخول الشركات</p>
<input id="email" name="email" type="email" placeholder="البريد الإلكتروني" required style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">
<input id="password" name="password" type="password" placeholder="كلمة المرور" required style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">
<button id="btn" style="width:100%;padding:12px;background:#0B1F3A;color:#fff;border:0;border-radius:8px;cursor:pointer">دخول</button>
</form>
<script>
const I18N={ar:{title:'تسجيل الدخول',sub:'دخول الشركات',email:'البريد الإلكتروني',password:'كلمة المرور',btn:'دخول'},
en:{title:'Login',sub:'Company Login',email:'Email',password:'Password',btn:'Login'},
zh:{title:'登录',sub:'企业登录',email:'电子邮件',password:'密码',btn:'登录'}};
function setLang(l){if(!I18N[l])l='ar';localStorage.setItem('lang',l);
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';
document.getElementById('langSwitch').value=l;let t=I18N[l];
document.getElementById('t').textContent=t.title;document.title=t.title;
document.getElementById('sub').textContent=t.sub;
document.getElementById('email').placeholder=t.email;
document.getElementById('password').placeholder=t.password;
document.getElementById('btn').textContent=t.btn;}
setLang(localStorage.getItem('lang')||'ar');
</script></body></html>"""
LOGIN_ERROR_HTML = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>Saudi Business AI</title></head>
<body style="font-family:Tahoma,Arial,'Noto Sans SC',sans-serif;text-align:center;padding:40px">
<h2 id="msg">بيانات الدخول غير صحيحة</h2><a id="retry" href="/login">حاول مرة ثانية</a>
<script>
const M={ar:['بيانات الدخول غير صحيحة','حاول مرة ثانية','rtl'],
en:['Incorrect login details','Try again','ltr'],
zh:['登录信息不正确','重试','ltr']};
let l=localStorage.getItem('lang')||'ar';if(!M[l])l='ar';
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=M[l][2];
document.getElementById('msg').textContent=M[l][0];
document.getElementById('retry').textContent=M[l][1];
</script></body></html>"""
@app.get("/login", response_class=HTMLResponse)
def login_page():
    return LOGIN_HTML
@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    if rate_limited(f"login:{client_ip(request)}", 5, 300, record=False):
        return HTMLResponse(LOGIN_ERROR_HTML, status_code=429)
    if ADMIN_PASSWORD and email.strip().lower()==ADMIN_EMAIL.lower() and secrets.compare_digest(password, ADMIN_PASSWORD):
        r=RedirectResponse("/dashboard", status_code=303)
        secure=os.getenv("APP_ENV","").lower()=="production" or request.headers.get("x-forwarded-proto")=="https"
        r.set_cookie("session", make_session_token(), httponly=True, samesite="lax",
                     secure=secure, max_age=SESSION_TTL_SECONDS, path="/")
        return r
    rate_limited(f"login:{client_ip(request)}", 5, 300)  # count failures only
    return HTMLResponse(LOGIN_ERROR_HTML, status_code=401)
@app.post("/logout")
def logout():
    r=RedirectResponse("/", status_code=303)
    r.delete_cookie("session", path="/")
    return r

@app.middleware("http")
async def security_headers(request, call_next):
    response=await call_next(request)
    response.headers.setdefault("X-Content-Type-Options","nosniff")
    response.headers.setdefault("X-Frame-Options","DENY")
    response.headers.setdefault("Referrer-Policy","no-referrer")
    response.headers.setdefault("Content-Security-Policy","frame-ancestors 'none'; base-uri 'self'")
    if request.url.path.startswith(("/dashboard","/login","/api/leads","/api/export","/api/stats")):
        response.headers["Cache-Control"]="no-store"
    return response

@app.on_event("startup")
def startup():
    try: init_db()
    except Exception: pass


class LeadCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field(min_length=7, max_length=25)
    company: str = Field(default="", max_length=120)
    service: str = Field(min_length=2, max_length=120)
    details: str = Field(default="", max_length=1500)
    website: str = Field(default="", max_length=200)  # honeypot; humans leave empty

    @field_validator("name","company","service","details","website",mode="before")
    @classmethod
    def _strip(cls,v):
        return v.strip() if isinstance(v,str) else v

    @field_validator("phone",mode="before")
    @classmethod
    def _phone(cls,v):
        if not isinstance(v,str): return v
        v=re.sub(r"[\s\-()]+","",v.strip())
        if not re.fullmatch(r"\+?\d{9,15}",v):
            raise ValueError("invalid phone number")
        return v


class StatusUpdate(BaseModel):
    status: Literal["New", "In Progress", "Waiting", "Closed"]


def classify(service: str, details: str) -> tuple[str, str]:
    text = f"{service} {details}".lower()
    rules = {
        "Telecommunications": ["fiber", "fibre", "ftth", "شبكة", "اتصالات", "ألياف", "فايبر", "إنترنت", "internet", "network", "راوتر", "router", "5g", "موقع", "برج"],
        "Maintenance": ["maintenance", "repair", "صيانة", "عطل", "بلاغ", "إصلاح", "انقطاع"],
        "Construction": ["contract", "construction", "مقاولات", "مشروع", "تنفيذ", "تمديد", "تركيب"],
        "Other": [],
    }
    category = "Other"
    for label, keywords in rules.items():
        if any(word in text for word in keywords):
            category = label
            break
    urgent_words = ["urgent", "asap", "outage", "down", "emergency", "عاجل", "طارئ", "انقطاع", "متوقف", "توقف"]
    priority = "High" if any(word in text for word in urgent_words) else "Normal"
    return category, priority


def make_follow_up(name: str, service: str, priority: str) -> str:
    opening = "نشكركم على تواصلكم معنا."
    urgency = "ونظراً لأولوية طلبكم، سيعمل فريقنا على مراجعته بشكل عاجل." if priority == "High" else "سيقوم فريقنا بمراجعة طلبكم والتواصل معكم بالتحديثات."
    return f"السلام عليكم {name}،\n{opening}\nاستلمنا طلبكم بخصوص: {service}. {urgency}\nنرجو تزويدنا بأي تفاصيل إضافية تساعدنا في خدمتك.\nمع التحية."


def row_to_lead(row) -> dict:
    lead = dict(row)
    raw = lead.get("ai_analysis")
    if isinstance(raw, str) and raw:
        try:
            lead["ai_analysis"] = json.loads(raw)
        except (ValueError, TypeError):
            lead["ai_analysis"] = None
    elif not raw:
        lead["ai_analysis"] = None
    return lead


def analyze_and_store(conn, lead_id: int, *, name: str, phone: str, company: str,
                      service: str, details: str) -> dict:
    """Run Smart Lead analysis and persist it. Draft only -- never auto-sent."""
    analysis = analyze_lead(details or service, name=name, phone=phone,
                            company=company, service=service)
    conn.execute(
        "UPDATE leads SET category = ?, priority = ?, follow_up = ?, ai_analysis = ? WHERE id = ?",
        (analysis["category"], analysis["priority"], analysis["suggested_response"],
         json.dumps(analysis, ensure_ascii=False), lead_id),
    )
    return analysis


@app.get("/api/health")
def health():
    try:
        with db() as conn:
            conn.execute("SELECT 1").fetchone()
        database="ok"
    except Exception:
        database="unavailable"
    body={"status":"ok" if database=="ok" else "degraded",
          "service":"Saudi Business AI","version":app.version,"database":database}
    return JSONResponse(body, status_code=200 if database=="ok" else 503)


@app.post("/api/leads", status_code=201)
def create_lead(payload: LeadCreate, request: Request):
    if payload.website:
        raise HTTPException(400, "Invalid submission")
    if rate_limited(f"lead:{client_ip(request)}", 20, 3600):
        raise HTTPException(429, "Too many requests; please try again later")
    category, priority = classify(payload.service, payload.details)
    follow_up = make_follow_up(payload.name, payload.service, priority)
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, category, priority, status, follow_up, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'New', ?, ?)",
            (payload.name, payload.phone, payload.company, payload.service, payload.details, category, priority, follow_up, created_at),
        )
        lead_id = cur.lastrowid
        try:
            analyze_and_store(conn, lead_id, name=payload.name, phone=payload.phone,
                              company=payload.company, service=payload.service, details=payload.details)
        except Exception:
            # Never lose a customer request because analysis failed; the
            # initial keyword classification above stays stored.
            pass
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return row_to_lead(row)


@app.get("/api/leads")
def list_leads(request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        rows = conn.execute("SELECT * FROM leads ORDER BY id DESC").fetchall()
    return [row_to_lead(row) for row in rows]


@app.patch("/api/leads/{lead_id}/status")
def update_status(lead_id: int, payload: StatusUpdate, request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        cur = conn.execute("UPDATE leads SET status = ? WHERE id = ?", (payload.status, lead_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return row_to_lead(row)


@app.post("/api/leads/{lead_id}/analyze")
def reanalyze_lead(lead_id: int, request: Request):
    """Re-run Smart Lead analysis (auth only). Draft only -- human approval
    is required before any message is sent; nothing is auto-sent."""
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Lead not found")
        lead = dict(row)
        analyze_and_store(conn, lead_id, name=lead["name"], phone=lead["phone"],
                          company=lead.get("company") or "", service=lead["service"],
                          details=lead.get("details") or "")
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return row_to_lead(row)


@app.get("/api/export.csv")
def export_csv(request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        rows = conn.execute("SELECT id, name, phone, company, service, category, priority, status, created_at FROM leads ORDER BY id DESC").fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "name", "phone", "company", "service", "category", "priority", "status", "created_at"])
    for row in rows:
        writer.writerow([("'"+str(v)) if isinstance(v,str) and v[:1] in ("=","+","-","@","\t","\r") else v
                         for v in list(row)])
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=leads.csv"})


@app.get("/api/stats")
def stats(request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    return {"total_visits": total_visits()}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    record_visit("/")
    return PUBLIC_HTML
@app.get("/dashboard", response_class=HTMLResponse)
def company_dashboard(request: Request):
    if not logged_in(request): return RedirectResponse("/login", status_code=303)
    return DASHBOARD_HTML


HTML = r'''<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><rect width=%22100%22 height=%22100%22 rx=%2224%22 fill=%22%230B1F3A%22/><path d=%22M25 70 L50 25 L75 70 L62 70 L50 48 L38 70Z%22 fill=%22%2310B981%22/></svg>"><title>Saudi Business AI | لوحة التحكم</title>
<style>
:root{font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;color:#172033;background:#f4f6fa}*{box-sizing:border-box}body{margin:0}.wrap{max-width:1120px;margin:34px auto;padding:0 18px}.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}.brand{font-size:24px;font-weight:800}.sub{color:#687386;margin-top:7px;font-size:13px}@keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-8px)}}@keyframes fade{from{opacity:0;transform:translateY(14px)}to{opacity:1}}.card{animation:fade .6s ease both}.brand{background:linear-gradient(90deg,#0B1F3A,#10B981);-webkit-background-clip:text;color:transparent}.hero{background:linear-gradient(135deg,#102a4c,#10B981);color:#fff;border-radius:20px;padding:28px;margin-top:20px;animation:fade .7s}.hero h1{margin:0 0 8px;font-size:28px}.services{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:16px}.svc{background:#ffffff22;border:1px solid #ffffff33;border-radius:14px;padding:14px;animation:float 4s ease-in-out infinite}.pill{background:#e4f5ed;color:#16764b;padding:8px 12px;border-radius:30px;font-size:12px}.grid{display:grid;grid-template-columns:350px 1fr;gap:18px;margin-top:24px}.card{background:white;border:1px solid #e5e9f0;border-radius:16px;padding:20px;box-shadow:0 5px 20px #16213a08}.card h2{font-size:17px;margin:0 0 16px}label{display:block;font-size:12px;color:#596579;margin:12px 0 6px}input,textarea{width:100%;border:1px solid #dce2eb;border-radius:9px;padding:11px;font:inherit;font-size:13px;background:#fff}textarea{min-height:75px;resize:vertical}button,.btn{border:0;border-radius:9px;padding:11px 14px;background:#0B1F3A;color:white;font:inherit;font-size:13px;cursor:pointer;text-decoration:none;display:inline-block}button:hover,.btn:hover{opacity:.9}.submit{width:100%;margin-top:15px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:15px}.stat{background:#f7f9fc;border-radius:11px;padding:13px}.stat strong{display:block;font-size:22px;margin-bottom:4px}.stat span{font-size:11px;color:#687386}.lead{border:1px solid #e8ecf2;border-radius:12px;padding:13px;margin-top:10px}.leadhead{display:flex;justify-content:space-between;gap:10px;align-items:center}.name{font-weight:700}.meta{font-size:11px;color:#718096;margin-top:7px;line-height:1.8}.tag{font-size:10px;padding:5px 8px;border-radius:20px;background:#edf2f8;display:inline-block}.high{background:#fff0e8;color:#b54b16}.normal{background:#eaf4ff;color:#245d9a}.actions{display:flex;gap:7px;align-items:center;margin-top:10px;flex-wrap:wrap}.actions select{width:auto;border:1px solid #dce2eb;border-radius:8px;padding:7px;font:inherit;font-size:11px}.copy{background:#eaf0f8;color:#183d70}.empty{text-align:center;color:#8490a2;padding:35px 10px;font-size:13px}.note{font-size:11px;color:#8993a2;margin-top:15px;line-height:1.7}.toast{margin-top:10px;color:#16764b;font-size:12px;min-height:18px}@media(max-width:800px){.grid{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}}
</style></head><body><main class="wrap">
<header class="top"><div><div class="brand">◆ Saudi Business AI</div><div class="sub">Intelligent Automation Solutions</div><div class="sub" data-i18n="brandSub">مساعد ذكي لإدارة العملاء ومتابعة الطلبات</div></div><select id="langSwitch" onchange="setLang(this.value)"><option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select><span class="pill" data-i18n="mvp">نسخة تجريبية · MVP 0.1</span></header>
<section class="hero"><h1 data-i18n="welcome">أهلاً وسهلاً بك 👋</h1><h1 data-i18n="hero">نربط العميل بالشركة… ونسرّع العمل</h1><p data-i18n="heroP">استقبال الطلبات والشكاوى، تصنيفها تلقائياً، ومتابعتها من لوحة تحكم الإدارة. نسخة أولية قابلة للتطوير — أول الشركات لها تجربة مجانية أسبوع بدون التزام.</p><div class="services"><div class="svc" data-i18n="svcAgents">🤖 وكلاء ذكاء اصطناعي (تجريبي)</div><div class="svc" data-i18n="svcAuto">⚙️ أتمتة الأعمال</div><div class="svc" data-i18n="svcCust">👥 إدارة العملاء</div><div class="svc" data-i18n="svcReports">📊 تقارير ذكية (قيد التطوير)</div><div class="svc" data-i18n="svcEng">🏗️ حلول للشركات الهندسية</div><div class="svc" data-i18n="svcIntegrate">🔗 ربط الأنظمة والتطبيقات</div><div class="svc" data-i18n="svcData">🗄️ تخزين وإدارة بيانات العملاء</div><div class="svc" data-i18n="svcCustAuto">🤝 أتمتة إجراءات العميل</div></div></section><section class="card" style="margin-top:18px"><h2 data-i18n="home">الرئيسية – Home</h2><p data-i18n="homeP">شركة تقنية متخصصة في حلول الذكاء الاصطناعي وأتمتة الأعمال للشركات السعودية: خدماتنا وحلولنا تقلل العمل اليدوي وتسرّع العمليات وتحسّن خدمة العملاء.</p><a class="btn" href="https://wa.me/966502575887?text=أطلب%20استشارة" data-i18n="consult">اطلب استشارة مجانية</a></section><section class="card" style="margin-top:18px"><h2 data-i18n="services">الخدمات – Services</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033">AI Agents</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="srvAuto">أتمتة العمليات</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="srvDev">تطوير الأنظمة</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="srvApi">ربط API</div></div></section><section class="card" style="margin-top:18px"><h2 data-i18n="products">منتجاتنا – Products</h2><p><b>Smart Lead Management Agent</b><span data-i18n="productsP"> — وكيل ذكي يستقبل طلبات العملاء ويصنفها ويساعد الإدارة في متابعتها، أول أنظمتنا والقادم أكثر.</span></p></section><section class="card" style="margin-top:18px"><h2 data-i18n="projects">المشاريع – Projects</h2><p><b data-i18n="projectsT">نظام إدارة طلبات العملاء الذكي:</b><span data-i18n="projectsP"> يستقبل الطلب، يصنفه حسب النوع والأولوية، يصل للإدارة لمراجعته والتواصل مع العميل. التقنيات: Python، FastAPI، ذكاء اصطناعي، قواعد بيانات.</span></p></section><section class="grid"><div class="card"><h2 data-i18n="addLead">إضافة طلب عميل جديد</h2><form id="leadForm">
<label data-i18n="name">اسم العميل *</label><input name="name" required minlength="2" placeholder="مثال: أحمد محمد" data-i18n-ph="phName">
<label data-i18n="phone">رقم التواصل *</label><input name="phone" required placeholder="05xxxxxxxx" data-i18n-ph="phPhone">
<label data-i18n="company">الشركة</label><input name="company" placeholder="اسم الشركة (اختياري)" data-i18n-ph="phCompany">
<label data-i18n="service">الخدمة المطلوبة *</label><input name="service" required placeholder="مثال: تمديد ألياف / صيانة شبكة" data-i18n-ph="phService">
<label data-i18n="details">تفاصيل الطلب</label><textarea name="details" placeholder="اكتب وصفاً مختصراً للطلب، وهل يوجد انقطاع أو حالة عاجلة؟" data-i18n-ph="phDetails"></textarea>
<input name="website" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px" aria-hidden="true"><button class="submit" type="submit" data-i18n="submit">تحليل الطلب وتسجيله</button><div class="toast" id="toast"></div></form>
<p class="note" data-i18n="formNote">يتم تصنيف الطلب وتحديد أولويته وإنشاء مسودة متابعة عربية تلقائياً. لا يتم إرسال أي رسالة للعميل.</p></div>
<div class="card"><div class="leadhead"><h2 data-i18n="leads">طلبات العملاء</h2><a class="btn" href="/api/export.csv" data-i18n="export">تصدير CSV</a></div>
<input id="search" placeholder="ابحث بالاسم أو الخدمة أو الشركة…" data-i18n-ph="phSearch" oninput="load()" style="margin-bottom:12px"><div class="stats"><div class="stat"><strong id="total">0</strong><span data-i18n="total">كل الطلبات</span></div><div class="stat"><strong id="high">0</strong><span data-i18n="high">أولوية عالية</span></div><div class="stat"><strong id="open">0</strong><span data-i18n="open">طلبات مفتوحة</span></div><div class="stat"><strong id="visits">0</strong><span data-i18n="visits">زوار الموقع</span></div></div><div id="leads"><div class="empty" data-i18n="empty">لا توجد طلبات بعد. أضف أول طلب لتجربة النظام.</div></div></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="req">طلباتي</h2><p class="sub" data-i18n="reqP">طلباتك المسجلة تظهر هنا وفي قائمة الطلبات أعلاه، وتقدر تتابع حالتها أول بأول.</p></section>

<section class="card" style="margin-top:18px"><h2 data-i18n="how">كيف يشتغل؟</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how1">1️⃣ العميل يرسل طلبه</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how2">2️⃣ نصنفه تلقائياً</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how3">3️⃣ يوصل الشركة جاهز</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how4">4️⃣ الإدارة تراجع وتتواصل</div></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="faq">أسئلة شائعة</h2><p data-i18n="faq1">هل التجربة مجانية؟ نعم أسبوع بدون التزام.</p><p data-i18n="faq2">لمن الخدمة؟ للشركات وأصحاب الشركات.</p><p data-i18n="faq3">كيف أبدأ؟ تواصل واتساب ونبدأ التجربة معك.</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="plans">خطط الاشتراك للشركات</h2><div class="services"><div class="svc" style="background:#eaf7f0;color:#172033"><b data-i18n="planFreeT">تجربة مجانية</b><br><span data-i18n="planFree1">أسبوع كامل</span><br><span data-i18n="planFree2">بدون التزام</span></div><div class="svc" style="background:#eaf4ff;color:#172033"><b data-i18n="planBasicT">الأساسية</b><br><span data-i18n="planBasic1">استقبال وتصنيف الطلبات</span><br><span data-i18n="planBasic2">لوحة متابعة</span></div><div class="svc" style="background:#fff4e5;color:#172033"><b data-i18n="planProT">الاحترافية</b><br><span data-i18n="planPro1">تقارير يومية</span><br><span data-i18n="planPro2">أتمتة متقدمة</span></div></div><p class="note" data-i18n="plansNote">للاشتراك تواصل معنا واتساب، والدفع الإلكتروني قريباً.</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="satH">رضا العميل هو الأهم 💚</h2><p><span data-i18n="satP">عميلنا العزيز، رضاك هدفنا الأول، وملاحظاتك تساعدنا نطوّر خدمتنا. للشكاوى تواصل مباشرة: </span><a href="tel:+966502575887">0502575887</a></p></section><section class="card" style="margin-top:18px"><h2 data-i18n="contact">تواصل معنا – Contact</h2><p data-i18n="contactP">اطلب خدمة أو استشارة لشركتك عبر النموذج أعلاه أو واتساب.</p><div class="actions"><a class="btn" href="https://wa.me/966502575887" data-i18n="btnWhats">واتساب</a><a class="btn" href="mailto:nawafmsm18@gmail.com" data-i18n="btnEmail">الإيميل</a><a class="btn" href="tel:+966502575887" data-i18n="btnCall">اتصال</a><a class="btn" href="https://www.linkedin.com/in/nawaf-mohammed-alsaad-%F0%9F%87%B8%F0%9F%87%A6-52760629b" data-i18n="btnLinked">لينكدإن</a></div><p class="note" data-i18n="founder">المهندس نواف محمد سعد — مؤسس Saudi Business AI</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="privacy">خصوصيتك محفوظة 🔒</h2><p data-i18n="privacyP">بياناتك تستخدم فقط لمتابعة طلبك والتواصل معك، وتُحفظ لدى مزودي الاستضافة وقاعدة البيانات لتشغيل الخدمة، وقد يُحلَّل طلبك عبر مزود ذكاء اصطناعي خارجي (Groq) عند تفعيله، ولا نبيعها أو نشاركها لأغراض تسويقية.</p></section><section class="card" style="margin-top:18px"><h2 data-i18n="rateH">قيّم خدمتنا ⭐</h2><p><span data-i18n="rateP">رأيك يهمنا: شكاوى واقتراحات على رقمي </span><a href="tel:+966502575887">0502575887</a><span data-i18n="rateP2"> أو واتساب.</span></p><div class="actions"><a class="btn" href="https://wa.me/966502575887?text=عندي%20اقتراح" data-i18n="btnSuggest">إرسال اقتراح</a><a class="btn" href="https://wa.me/966502575887?text=عندي%20شكوى" data-i18n="btnComplaint">إرسال شكوى</a></div></section><section class="card" style="margin-top:18px"><h2 data-i18n="tryH">جرّب النظام بنفسك</h2><p data-i18n="tryP">أضف طلباً من النموذج وسيظهر تصنيفه ومتابعته في لوحة تحكم الإدارة.</p><h3>Automation Calculator</h3><label data-i18n="calcNLabel">طلبات يومياً</label><input id="calcN" type="number" value="20"><label data-i18n="calcMLabel">دقائق لكل طلب يدوياً</label><input id="calcM" type="number" value="10"><button onclick="document.getElementById('calcR').textContent=T('calcSave')+' '+Math.round(document.getElementById('calcN').value*document.getElementById('calcM').value*22/60*0.7)+' '+T('calcHours')" data-i18n="calcBtn">احسب الوقت الموفر</button><p id="calcR"></p></section>
<section class="card" style="margin-top:18px"><h2>Arabic AI Assistant</h2><p data-i18n="assistantP">مساعد عربي يجاوب زوار الموقع عن الخدمات والأسعار وطريقة البدء — قريباً، وحالياً جاوبنا واتساب.</p></section>
<section class="card" style="margin-top:18px"><h2>Case Studies</h2><p data-i18n="caseP">مثال توضيحي: طلبات صيانة تضيع بين المكالمات. الحل المقترح: استقبال وتصنيف ولوحة متابعة للإدارة.</p></section>
<section class="card" style="margin-top:18px"><h2>API Integrations</h2><p data-i18n="apiP">ربط مع واتساب والإيميل وأنظمة الشركات عبر API — قيد التطوير، غير متاح حالياً.</p></section><section class="card" style="margin-top:18px"><h2 data-i18n="labH">AI Lab 🧪 المختبر التقني</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033">AI Customer Support Agent</div><div class="svc" style="background:#f7f9fc;color:#172033">Smart Lead Classification</div><div class="svc" style="background:#f7f9fc;color:#172033">Network Incident Reporting Assistant</div><div class="svc" style="background:#f7f9fc;color:#172033">Automated Technical Reports</div><div class="svc" style="background:#f7f9fc;color:#172033">AI Document Analyzer</div></div><p class="note" data-i18n="labNote">تجارب تقنية ننفذها ونطوّرها باستمرار.</p></section><section class="card" style="margin-top:18px"><h2 data-i18n="valueH">أقسام ترفع قيمة الموقع</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033"><b>AI Assistant</b><br><span data-i18n="valAssistantD">يجاوب الزوار ويستقبل الطلبات</span></div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Automation Studio</b><br><span data-i18n="valStudioD">بناء تدفقات الأتمتة وربط الأنظمة</span></div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Business Intelligence</b><br><span data-i18n="valBiD">لوحات تحليل ومؤشرات أداء</span></div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Document Intelligence</b><br><span data-i18n="valDocD">تحليل المستندات وتلخيص التقارير</span></div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Developer Portal</b><br><span data-i18n="valDevD">توثيق APIs والتكاملات</span></div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Client Portal</b><br><span data-i18n="valClientD">متابعة الطلبات والمشاريع والتقارير</span></div></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="commercialH">إضافات تجارية</h2><div class="actions"><a class="btn" href="https://wa.me/966502575887?text=أطلب%20حل%20تقني">Request a Solution</a><span class="tag">ROI Calculator</span><span class="tag">Pricing</span><span class="tag">Industries</span><span class="tag">Careers</span><span class="tag" data-i18n="blogTag">مدونة تقنية</span></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="skillsH">مهاراتنا عملياً (تجارب قيد التطوير)</h2><div class="services"><div class="svc" style="background:#eaf7f0;color:#172033">AI Agent Playground</div><div class="svc" style="background:#eaf7f0;color:#172033">API Integration Demo</div><div class="svc" style="background:#eaf7f0;color:#172033">Workflow Builder</div><div class="svc" style="background:#eaf7f0;color:#172033">Technical Case Studies</div><div class="svc" style="background:#eaf7f0;color:#172033">System Architecture</div><div class="svc" style="background:#eaf7f0;color:#172033">Live Demo</div></div></section><section class="card" style="margin-top:18px"><h2>Saudi Business AI Labs 🧪</h2><p data-i18n="labsP">مختبر مفتوح لتجاربنا في AI Agents وFDE والأتمتة — واجهتنا التقنية أمام العملاء ومسؤولي التوظيف.</p><p><span class="tag" data-i18n="tagReadyLead">جاهز للتجربة: Smart Lead Management Agent</span> <span class="tag" data-i18n="tagReadySite">جاهز: الموقع والهوية واللغات الثلاث</span> <span class="tag" data-i18n="tagDevAssistant">قيد التطوير: AI Assistant</span> <span class="tag" data-i18n="tagDevPortal">قيد التطوير: Developer Portal</span> <span class="tag" data-i18n="tagDevClient">قيد التطوير: Client Portal</span> <span class="tag" data-i18n="tagLaterPay">لاحقاً: الاشتراكات والدفع</span></p></section><section class="card" style="margin-top:18px"><h2>Intelligent Solutions. Real Business Impact.</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033"><b>01 Company</b><br>Home · About · Services · Industries · Contact</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>02 Products</b><br>Lead Management · AI Assistant · Document Intelligence · Business Analytics</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>03 AI Lab</b><br>AI Agents · Automation · Experiments · Live Demos</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>04 Platform</b><br>Client Portal · Developer Portal · Documentation · Account</div></div><p class="note" data-i18n="roadmapNote">وكالة تقنية ومنصة SaaS — للشركات الصغيرة والمتوسطة أولاً، ثم الاتصالات والمقاولات والهندسة.</p></section><section class="card" style="margin-top:18px"><h2 data-i18n="revH">نموذج الدخل</h2><p><b>AI Agency:</b><span data-i18n="revAgency"> رسوم تنفيذ وتخصيص الحلول للشركات.</span></p><p><b>SaaS Platform:</b><span data-i18n="revSaas"> اشتراكات شهرية أو سنوية للمنتجات.</span></p><p class="note" data-i18n="revNote">الأسعار النهائية بعد اختبار المنتج ومعرفة تكلفة التشغيل وقيمته للعملاء.</p></section></main><script>
const $=s=>document.querySelector(s);
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
let LEADS=[];function copyFollowUp(id){let x=LEADS.find(l=>l.id===id);if(x)copyText(x.follow_up||'');}function copySuggested(id){let x=LEADS.find(l=>l.id===id);let ai=x&&x.ai_analysis;if(typeof ai==='string'){try{ai=JSON.parse(ai);}catch(e){ai=null;}}if(ai)copyText(ai.suggested_response||'');}
function aiSection(x){let ai=x.ai_analysis;if(typeof ai==='string'){try{ai=JSON.parse(ai);}catch(e){ai=null;}}
let btn=`<div class="actions"><button class="copy" onclick="analyzeAgain(${x.id})">${T('analyzeAgain')}</button></div>`;
if(!ai)return btn;
let ex=ai.extracted_information||{},cl=ai.classification||{},ug=ai.urgency||{};
let src=ai.is_ai?('AI · '+esc(ai.model||'')):(T('fallbackLabel')+(ai.fallback_reason?(' — '+esc(ai.fallback_reason)):''));
return `<div class="meta" style="border-top:1px solid #e8ecf2;margin-top:10px;padding-top:10px">
<b>${T('aiAnalysis')}</b> <span class="tag">${esc(src)}</span><br>
${T('category')}: ${esc(cl.category||ai.category||'')} — ${esc(cl.explanation||'')}<br>
<b>${T('urgencyExplanation')}</b>: ${esc(ug.level||'')} — ${esc(ug.reason||'')}<br>
<b>${T('extractedInfo')}</b>:<pre style="white-space:pre-wrap;font:inherit;margin:4px 0">${esc(JSON.stringify(ex,null,2))}</pre>
<b>${T('suggestedResponse')}</b>:<div style="white-space:pre-wrap">${esc(ai.suggested_response||'')}</div>
<div class="note">${T('humanApproval')}</div>
<div class="actions"><button class="copy" onclick="copySuggested(${x.id})">${T('copyDraft')}</button>
<button class="copy" onclick="analyzeAgain(${x.id})">${T('analyzeAgain')}</button></div></div>`;}
async function analyzeAgain(id){let r=await fetch(`/api/leads/${id}/analyze`,{method:'POST'});if(r.ok)load();}
async function loadStats(){let el=document.getElementById('visits');if(!el)return;let r=await fetch('/api/stats');if(!r.ok)return;let s=await r.json();el.textContent=s.total_visits;}
async function load(){if(!document.getElementById('leads'))return;loadStats();let r=await fetch('/api/leads');if(!r.ok)return;let a=await r.json();LEADS=a;let q=($('#search')?.value||'').trim();if(q)a=a.filter(x=>(x.name+x.service+(x.company||'')).includes(q));$('#total').textContent=a.length;$('#high').textContent=a.filter(x=>x.priority==='High').length;$('#open').textContent=a.filter(x=>x.status!=='Closed').length;if(!a.length){$('#leads').innerHTML='<div class="empty">'+T('empty')+'</div>';return;}$('#leads').innerHTML=a.map(x=>`<article class="lead"><div class="leadhead"><span class="name">${esc(x.name)} · ${esc(x.service)}</span><span class="tag ${x.priority==='High'?'high':'normal'}">${x.priority==='High'?T('high'):T('normal')}</span></div><div class="meta">${esc(x.phone)} · ${esc(x.company||T('noCompany'))}<br>${T('category')}: ${esc(x.category)} · ${T('statusLabel')}: ${esc(x.status)}</div><div class="actions"><select aria-label="${T('changeStatus')}" onchange="setStatus(${x.id},this.value)"><option ${x.status==='New'?'selected':''} value="New">${T('stNew')}</option><option ${x.status==='In Progress'?'selected':''} value="In Progress">${T('stProgress')}</option><option ${x.status==='Waiting'?'selected':''} value="Waiting">${T('stWaiting')}</option><option ${x.status==='Closed'?'selected':''} value="Closed">${T('stClosed')}</option></select><button class="copy" onclick="copyFollowUp(${x.id})">${T('copyDraft')}</button></div>${aiSection(x)}</article>`).join('');}
async function setStatus(id,status){await fetch(`/api/leads/${id}/status`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({status})});load();}
async function copyText(t){try{await navigator.clipboard.writeText(t);alert(T('copied'));}catch(e){alert(t);}}
$('#leadForm').addEventListener('submit',async e=>{e.preventDefault();let btn=e.target.querySelector('button[type=submit]');if(btn.disabled)return;btn.disabled=true;try{let data=Object.fromEntries(new FormData(e.target));let r=await fetch('/api/leads',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});if(!r.ok){$('#toast').textContent=T('toastErr');return;}e.target.reset();$('#toast').textContent=T('toastOk');load();}finally{btn.disabled=false;}});load();
const I18N={
ar:{welcome:'أهلاً وسهلاً بك 👋',hero:'نربط العميل بالشركة… ونسرّع العمل',home:'الرئيسية',services:'الخدمات',products:'منتجاتنا',projects:'المشاريع',contact:'تواصل معنا',req:'طلباتي',plans:'خطط الاشتراك للشركات',addLead:'إضافة طلب عميل جديد',leads:'طلبات العملاء',name:'اسم العميل *',phone:'رقم التواصل *',company:'الشركة',service:'الخدمة المطلوبة *',details:'تفاصيل الطلب',submit:'تحليل الطلب وتسجيله',consult:'اطلب استشارة مجانية',export:'تصدير CSV',total:'كل الطلبات',high:'أولوية عالية',open:'طلبات مفتوحة',how:'كيف يشتغل؟',faq:'أسئلة شائعة',privacy:'خصوصيتك محفوظة 🔒',login:'تسجيل دخول الشركات',brandSub:"مساعد ذكي لإدارة العملاء ومتابعة الطلبات",mvp:"نسخة تجريبية · MVP 0.1",heroP:"استقبال الطلبات والشكاوى، تصنيفها تلقائياً، ومتابعتها من لوحة تحكم الإدارة. نسخة أولية قابلة للتطوير — أول الشركات لها تجربة مجانية أسبوع بدون التزام.",svcAgents:"🤖 وكلاء ذكاء اصطناعي (تجريبي)",svcAuto:"⚙️ أتمتة الأعمال",svcCust:"👥 إدارة العملاء",svcReports:"📊 تقارير ذكية (قيد التطوير)",svcEng:"🏗️ حلول للشركات الهندسية",svcIntegrate:"🔗 ربط الأنظمة والتطبيقات",svcData:"🗄️ تخزين وإدارة بيانات العملاء",svcCustAuto:"🤝 أتمتة إجراءات العميل",homeP:"شركة تقنية متخصصة في حلول الذكاء الاصطناعي وأتمتة الأعمال للشركات السعودية: خدماتنا وحلولنا تقلل العمل اليدوي وتسرّع العمليات وتحسّن خدمة العملاء.",srvAuto:"أتمتة العمليات",srvDev:"تطوير الأنظمة",srvApi:"ربط API",productsP:" — وكيل ذكي يستقبل طلبات العملاء ويصنفها ويساعد الإدارة في متابعتها، أول أنظمتنا والقادم أكثر.",projectsP:" يستقبل الطلب، يصنفه حسب النوع والأولوية، يصل للإدارة لمراجعته والتواصل مع العميل. التقنيات: Python، FastAPI، ذكاء اصطناعي، قواعد بيانات.",projectsT:"نظام إدارة طلبات العملاء الذكي:",formNote:"يتم تصنيف الطلب وتحديد أولويته وإنشاء مسودة متابعة عربية تلقائياً. لا يتم إرسال أي رسالة للعميل.",reqP:"طلباتك المسجلة تظهر هنا وفي قائمة الطلبات أعلاه، وتقدر تتابع حالتها أول بأول.",how1:"1️⃣ العميل يرسل طلبه",how2:"2️⃣ نصنفه تلقائياً",how3:"3️⃣ يوصل الشركة جاهز",how4:"4️⃣ الإدارة تراجع وتتواصل",faq1:"هل التجربة مجانية؟ نعم أسبوع بدون التزام.",faq2:"لمن الخدمة؟ للشركات وأصحاب الشركات.",faq3:"كيف أبدأ؟ تواصل واتساب ونبدأ التجربة معك.",planFreeT:"تجربة مجانية",planFree1:"أسبوع كامل",planFree2:"بدون التزام",planBasicT:"الأساسية",planBasic1:"استقبال وتصنيف الطلبات",planBasic2:"لوحة متابعة",planProT:"الاحترافية",planPro1:"تقارير يومية (قيد التطوير)",planPro2:"أتمتة متقدمة",plansNote:"للاشتراك تواصل معنا واتساب، والدفع الإلكتروني قريباً.",satH:"رضا العميل هو الأهم 💚",satP:"عميلنا العزيز، رضاك هدفنا الأول، وملاحظاتك تساعدنا نطوّر خدمتنا. للشكاوى تواصل مباشرة: ",contactP:"اطلب خدمة أو استشارة لشركتك عبر النموذج أعلاه أو واتساب.",btnWhats:"واتساب",btnEmail:"الإيميل",btnCall:"اتصال",btnLinked:"لينكدإن",founder:"المهندس نواف محمد سعد — مؤسس Saudi Business AI",privacyP:"بياناتك تستخدم فقط لمتابعة طلبك والتواصل معك، وتُحفظ لدى مزودي الاستضافة وقاعدة البيانات لتشغيل الخدمة، وقد يُحلَّل طلبك عبر مزود ذكاء اصطناعي خارجي (Groq) عند تفعيله، ولا نبيعها أو نشاركها لأغراض تسويقية.",rateH:"قيّم خدمتنا ⭐",rateP:"رأيك يهمنا: شكاوى واقتراحات على رقمي ",rateP2:" أو واتساب.",btnSuggest:"إرسال اقتراح",btnComplaint:"إرسال شكوى",tryH:"جرّب النظام بنفسك",tryP:"أضف طلباً من النموذج وسيظهر تصنيفه ومتابعته في لوحة تحكم الإدارة.",calcNLabel:"طلبات يومياً",calcMLabel:"دقائق لكل طلب يدوياً",calcBtn:"احسب الوقت الموفر",calcSave:"توفر تقريباً",calcHours:"ساعة شهرياً",assistantP:"مساعد عربي يجاوب زوار الموقع عن الخدمات والأسعار وطريقة البدء — قريباً، وحالياً جاوبنا واتساب.",caseP:"مثال توضيحي: طلبات صيانة تضيع بين المكالمات. الحل المقترح: استقبال وتصنيف ولوحة متابعة للإدارة.",apiP:"ربط مع واتساب والإيميل وأنظمة الشركات عبر API — قيد التطوير، غير متاح حالياً.",labH:"AI Lab 🧪 المختبر التقني",labNote:"تجارب تقنية ننفذها ونطوّرها باستمرار.",valueH:"أقسام ترفع قيمة الموقع",valAssistantD:"يجاوب الزوار ويستقبل الطلبات",valStudioD:"بناء تدفقات الأتمتة وربط الأنظمة",valBiD:"لوحات تحليل ومؤشرات أداء",valDocD:"تحليل المستندات وتلخيص التقارير",valDevD:"توثيق APIs والتكاملات",valClientD:"متابعة الطلبات والمشاريع والتقارير",commercialH:"إضافات تجارية",blogTag:"مدونة تقنية",skillsH:"مهاراتنا عملياً (تجارب قيد التطوير)",labsP:"مختبر مفتوح لتجاربنا في AI Agents وFDE والأتمتة — واجهتنا التقنية أمام العملاء ومسؤولي التوظيف.",tagReadyLead:"جاهز للتجربة: Smart Lead Management Agent",tagReadySite:"جاهز: الموقع والهوية واللغات الثلاث",tagDevAssistant:"قيد التطوير: AI Assistant",tagDevPortal:"قيد التطوير: Developer Portal",tagDevClient:"قيد التطوير: Client Portal",tagLaterPay:"لاحقاً: الاشتراكات والدفع",roadmapNote:"وكالة تقنية ومنصة SaaS — للشركات الصغيرة والمتوسطة أولاً، ثم الاتصالات والمقاولات والهندسة.",revH:"نموذج الدخل",revAgency:" رسوم تنفيذ وتخصيص الحلول للشركات.",revSaas:" اشتراكات شهرية أو سنوية للمنتجات.",revNote:"الأسعار النهائية بعد اختبار المنتج ومعرفة تكلفة التشغيل وقيمته للعملاء.",phName:"مثال: أحمد محمد",phPhone:"05xxxxxxxx",phCompany:"اسم الشركة (اختياري)",phService:"مثال: تمديد ألياف / صيانة شبكة",phDetails:"اكتب وصفاً مختصراً للطلب، وهل يوجد انقطاع أو حالة عاجلة؟",phSearch:"ابحث بالاسم أو الخدمة أو الشركة…",empty:"لا توجد طلبات بعد. أضف أول طلب لتجربة النظام.",normal:"عادي",noCompany:"بدون شركة",category:"التصنيف",statusLabel:"الحالة",changeStatus:"تغيير الحالة",stNew:"جديد",stProgress:"قيد المعالجة",stWaiting:"بانتظار العميل",stClosed:"مغلق",copyDraft:"نسخ مسودة المتابعة",copied:"تم نسخ مسودة المتابعة",toastErr:"تعذر حفظ الطلب. تحقق من البيانات.",toastOk:"تم تحليل الطلب وتسجيله بنجاح."},
en:{welcome:'Welcome 👋',hero:'We connect customers to companies and speed up work',home:'Home',services:'Services',products:'Products',projects:'Projects',contact:'Contact',req:'My Requests',plans:'Subscription Plans',addLead:'Add a New Customer Request',leads:'Customer Requests',name:'Customer Name *',phone:'Phone *',company:'Company',service:'Requested Service *',details:'Request Details',submit:'Analyze and Save Request',consult:'Request a Free Consultation',export:'Export CSV',total:'All Requests',high:'High Priority',open:'Open Requests',how:'How It Works',faq:'FAQ',privacy:'Your Privacy Is Protected 🔒',login:'Company Login',brandSub:"Smart assistant for customer management and request follow-up",mvp:"Trial version · MVP 0.1",heroP:"Receive requests and complaints, classify them automatically, and follow up from the admin dashboard. An early version open to development — first companies get a free one-week trial with no commitment.",svcAgents:"🤖 AI Agents (experimental)",svcAuto:"⚙️ Business Automation",svcCust:"👥 Customer Management",svcReports:"📊 Smart Reports (in development)",svcEng:"🏗️ Solutions for Engineering Companies",svcIntegrate:"🔗 Systems and App Integration",svcData:"🗄️ Customer Data Storage and Management",svcCustAuto:"🤝 Customer Process Automation",homeP:"A technology company specializing in AI solutions and business automation for Saudi companies: our services and solutions reduce manual work, speed up operations, and improve customer service.",srvAuto:"Process Automation",srvDev:"Systems Development",srvApi:"API Integration",productsP:" — a smart agent that receives and classifies customer requests and helps the admin follow them up; our first system, with more to come.",projectsP:" Receives the request, classifies it by type and priority, delivers it to the admin for review and customer follow-up. Technologies: Python, FastAPI, AI, databases.",projectsT:"Smart Customer Request Management System:",formNote:"The request is classified, prioritized, and an Arabic follow-up draft is created automatically. No message is sent to the customer.",reqP:"Your registered requests appear here and in the requests list above, and you can track their status as it updates.",how1:"1️⃣ The customer sends the request",how2:"2️⃣ We classify it automatically",how3:"3️⃣ It reaches the company ready",how4:"4️⃣ The admin reviews and follows up",faq1:"Is the trial free? Yes, one week with no commitment.",faq2:"Who is the service for? Companies and company owners.",faq3:"How do I start? Contact us on WhatsApp and we will start the trial with you.",planFreeT:"Free Trial",planFree1:"One full week",planFree2:"No commitment",planBasicT:"Basic",planBasic1:"Receive and classify requests",planBasic2:"Follow-up dashboard",planProT:"Professional",planPro1:"Daily reports (in development)",planPro2:"Advanced automation",plansNote:"To subscribe, contact us on WhatsApp; electronic payment is coming soon.",satH:"Customer Satisfaction Comes First 💚",satP:"Dear customer, your satisfaction is our first goal, and your feedback helps us improve our service. For complaints, contact us directly: ",contactP:"Request a service or consultation for your company via the form above or WhatsApp.",btnWhats:"WhatsApp",btnEmail:"Email",btnCall:"Call",btnLinked:"LinkedIn",founder:"Eng. Nawaf Mohammed Saad — Founder of Saudi Business AI",privacyP:"Your data is used only to follow up your request and contact you; it is stored with our hosting and database providers to run the service, your request may be analyzed via an external AI provider (Groq) when enabled, and we do not sell it or share it for marketing.",rateH:"Rate Our Service ⭐",rateP:"Your opinion matters: complaints and suggestions on my number ",rateP2:" or WhatsApp.",btnSuggest:"Send a Suggestion",btnComplaint:"Send a Complaint",tryH:"Try the System Yourself",tryP:"Add a request from the form and its classification and follow-up will appear in the admin dashboard.",calcNLabel:"Requests per day",calcMLabel:"Minutes per manual request",calcBtn:"Calculate Time Saved",calcSave:"You save approximately",calcHours:"hours per month",assistantP:"An Arabic assistant that answers website visitors about services, pricing, and how to start — coming soon; for now, reach us on WhatsApp.",caseP:"Illustrative example: maintenance requests get lost between calls. Proposed solution: intake, classification, and an admin follow-up dashboard.",apiP:"Integration with WhatsApp, email, and company systems via API — in development, not available yet.",labH:"AI Lab 🧪 Technology Lab",labNote:"Technical experiments we build and continuously develop.",valueH:"Sections That Raise the Site Value",valAssistantD:"Answers visitors and receives requests",valStudioD:"Build automation flows and connect systems",valBiD:"Analytics dashboards and KPIs",valDocD:"Document analysis and report summarization",valDevD:"API and integration documentation",valClientD:"Track requests, projects, and reports",commercialH:"Commercial Additions",blogTag:"Tech Blog",skillsH:"Our Skills in Practice (experiments in development)",labsP:"An open lab for our experiments in AI Agents, FDE, and automation — our technical front for customers and recruiters.",tagReadyLead:"Ready to try: Smart Lead Management Agent",tagReadySite:"Ready: website, identity, and three languages",tagDevAssistant:"In development: AI Assistant",tagDevPortal:"In development: Developer Portal",tagDevClient:"In development: Client Portal",tagLaterPay:"Later: subscriptions and payment",roadmapNote:"A tech agency and SaaS platform — for small and medium companies first, then telecommunications, contracting, and engineering.",revH:"Revenue Model",revAgency:" Implementation and customization fees for company solutions.",revSaas:" Monthly or annual product subscriptions.",revNote:"Final pricing comes after testing the product and knowing its operating cost and value to customers.",phName:"e.g. Ahmed Mohammed",phPhone:"05xxxxxxxx",phCompany:"Company name (optional)",phService:"e.g. Fiber installation / Network maintenance",phDetails:"Write a brief description of the request; is there an outage or urgent case?",phSearch:"Search by name, service, or company…",empty:"No requests yet. Add the first request to try the system.",normal:"Normal",noCompany:"No company",category:"Category",statusLabel:"Status",changeStatus:"Change status",stNew:"New",stProgress:"In Progress",stWaiting:"Waiting for Customer",stClosed:"Closed",copyDraft:"Copy Follow-up Draft",copied:"Follow-up draft copied",toastErr:"Could not save the request. Check the data.",toastOk:"Request analyzed and saved successfully."},
zh:{welcome:'欢迎 👋',hero:'连接客户与公司，加快工作',home:'首页',services:'服务',products:'我们的产品',projects:'项目',contact:'联系我们',req:'我的请求',plans:'订阅计划',addLead:'添加新客户请求',leads:'客户请求',name:'客户姓名 *',phone:'联系电话 *',company:'公司',service:'所需服务 *',details:'请求详情',submit:'分析并保存请求',consult:'申请免费咨询',export:'导出 CSV',total:'全部请求',high:'高优先级',open:'未关闭请求',how:'如何运作？',faq:'常见问题',privacy:'您的隐私受到保护 🔒',login:'企业登录',brandSub:"用于客户管理和请求跟进的智能助手",mvp:"试用版 · MVP 0.1",heroP:"接收请求和投诉，自动分类，并通过管理仪表板跟进。这是可继续开发的初期版本——首批公司可免费试用一周，无任何承诺。",svcAgents:"🤖 AI 智能体（实验性）",svcAuto:"⚙️ 业务自动化",svcCust:"👥 客户管理",svcReports:"📊 智能报告",svcEng:"🏗️ 工程公司解决方案",svcIntegrate:"🔗 系统与应用集成",svcData:"🗄️ 客户数据存储与管理",svcCustAuto:"🤝 客户流程自动化",homeP:"一家专注于为沙特公司提供 AI 解决方案和业务自动化的科技公司：我们的服务和解决方案可减少手工工作、加快运营并提升客户服务。",srvAuto:"流程自动化",srvDev:"系统开发",srvApi:"API 集成",productsP:" — 一个自动接收、分类并跟进客户请求的智能体；这是我们的第一个系统，未来还会有更多。",projectsP:" 接收请求，按类型和优先级分类，交付给管理员审核并跟进客户。技术：Python、FastAPI、AI、数据库。",projectsT:"智能客户请求管理系统：",formNote:"系统会自动对请求分类、确定优先级并生成阿拉伯语跟进草稿。不会向客户发送任何消息。",reqP:"您已登记的请求会显示在这里和上方的请求列表中，您可以随时跟踪其状态。",how1:"1️⃣ 客户发送请求",how2:"2️⃣ 我们自动分类",how3:"3️⃣ 以就绪状态送达公司",how4:"4️⃣ 管理员审核并跟进",faq1:"试用免费吗？是的，一周且无任何承诺。",faq2:"服务面向谁？公司和公司所有者。",faq3:"如何开始？通过 WhatsApp 联系我们，我们将为您开启试用。",planFreeT:"免费试用",planFree1:"整整一周",planFree2:"无承诺",planBasicT:"基础版",planBasic1:"接收并分类请求",planBasic2:"跟进仪表板",planProT:"专业版",planPro1:"每日报告",planPro2:"高级自动化",plansNote:"如需订阅，请通过 WhatsApp 联系我们；电子支付即将推出。",satH:"客户满意最重要 💚",satP:"亲爱的客户，您的满意是我们的首要目标，您的反馈有助于我们改进服务。如有投诉，请直接联系：",contactP:"通过上方表单或 WhatsApp 为您的公司申请服务或咨询。",btnWhats:"WhatsApp",btnEmail:"电子邮件",btnCall:"致电",btnLinked:"领英",founder:"工程师 Nawaf Mohammed Saad — Saudi Business AI 创始人",privacyP:"您的数据仅用于跟进您的请求并与您联系；数据存储于我们的托管和数据库服务商处以运行服务，启用时您的请求可能通过外部 AI 服务商（Groq）进行分析，我们不会出售或将其用于营销。",rateH:"评价我们的服务 ⭐",rateP:"您的意见很重要：投诉和建议请拨打我的号码 ",rateP2:" 或通过 WhatsApp。",btnSuggest:"发送建议",btnComplaint:"发送投诉",tryH:"亲自试用系统",tryP:"通过表单添加请求，其分类和跟进情况将显示在管理仪表板中。",calcNLabel:"每日请求数",calcMLabel:"每个手动请求的分钟数",calcBtn:"计算节省的时间",calcSave:"您大约可节省",calcHours:"小时/月",assistantP:"一个阿拉伯语助手，可回答网站访客关于服务、价格和如何开始的问题——即将推出；目前请通过 WhatsApp 联系我们。",caseP:"问题：维护请求在通话之间丢失。解决方案：自动接收与分类、跟进仪表板和每日报告。",apiP:"通过 API 与 WhatsApp、电子邮件和公司系统集成。",labH:"AI Lab 🧪 技术实验室",labNote:"我们持续构建和开发的技术实验。",valueH:"提升网站价值的板块",valAssistantD:"回答访客并接收请求",valStudioD:"构建自动化流程并连接系统",valBiD:"分析仪表板和关键绩效指标",valDocD:"文档分析和报告摘要",valDevD:"API 和集成文档",valClientD:"跟踪请求、项目和报告",commercialH:"商业附加功能",blogTag:"技术博客",skillsH:"我们的实践技能",labsP:"一个开放实验室，展示我们在 AI 智能体、FDE 和自动化方面的实验——我们面向客户和招聘人员的科技窗口。",tagReadyLead:"已就绪：Smart Lead Management Agent",tagReadySite:"已就绪：网站、品牌形象和三种语言",tagDevAssistant:"开发中：AI Assistant",tagDevPortal:"开发中：Developer Portal",tagDevClient:"开发中：Client Portal",tagLaterPay:"稍后：订阅和支付",roadmapNote:"一家科技机构和 SaaS 平台——先服务中小企业，然后扩展到电信、承包和工程领域。",revH:"收入模式",revAgency:" 为公司解决方案收取实施和定制费用。",revSaas:" 产品的月度或年度订阅。",revNote:"最终定价将在产品测试并了解其运营成本和客户价值后确定。",phName:"例如：Ahmed Mohammed",phPhone:"05xxxxxxxx",phCompany:"公司名称（可选）",phService:"例如：光纤安装 / 网络维护",phDetails:"请简要描述请求；是否有中断或紧急情况？",phSearch:"按姓名、服务或公司搜索…",empty:"暂无请求。添加第一个请求来试用系统。",normal:"普通",noCompany:"无公司",category:"分类",statusLabel:"状态",changeStatus:"更改状态",stNew:"新建",stProgress:"处理中",stWaiting:"等待客户",stClosed:"已关闭",copyDraft:"复制跟进草稿",copied:"跟进草稿已复制",toastErr:"无法保存请求。请检查数据。",toastOk:"请求已成功分析并保存。"}};
Object.assign(I18N.ar,{aiAnalysis:'تحليل الذكاء الاصطناعي',suggestedResponse:'الرد المقترح',urgencyExplanation:'تفسير الأولوية',extractedInfo:'المعلومات المستخرجة',analyzeAgain:'إعادة التحليل',humanApproval:'مسودة فقط — يلزم اعتماد بشري قبل الإرسال، لا يُرسل شيء تلقائياً.',fallbackLabel:'تصنيف احتياطي بالكلمات المفتاحية (ليس ذكاءً اصطناعياً)',visits:'زوار الموقع'});
Object.assign(I18N.en,{aiAnalysis:'AI Analysis',suggestedResponse:'Suggested Response',urgencyExplanation:'Urgency Explanation',extractedInfo:'Extracted Information',analyzeAgain:'Analyze Again',humanApproval:'Draft only — human approval is required before sending; nothing is auto-sent.',fallbackLabel:'Keyword fallback (not AI)',visits:'Site Visits'});
Object.assign(I18N.zh,{aiAnalysis:'AI 分析',suggestedResponse:'建议回复',urgencyExplanation:'紧急程度说明',extractedInfo:'提取的信息',analyzeAgain:'重新分析',humanApproval:'仅为草稿——发送前需要人工批准，不会自动发送。',fallbackLabel:'关键词备用分类（非人工智能）',visits:'网站访问量'});
function T(k){let l=localStorage.getItem('lang')||'ar';return (I18N[l]||I18N.ar)[k]||I18N.ar[k]||k;}
function setLang(l){localStorage.setItem('lang',l);document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';let sw=document.getElementById('langSwitch');if(sw)sw.value=l;let t=I18N[l]||I18N.ar;document.querySelectorAll('[data-i18n]').forEach(e=>{let k=e.getAttribute('data-i18n');if(t[k])e.textContent=t[k];});document.querySelectorAll('[data-i18n-ph]').forEach(e=>{let k=e.getAttribute('data-i18n-ph');if(t[k])e.placeholder=t[k];});if(document.getElementById('leads'))load();}
setLang(localStorage.getItem('lang')||'ar');
</script></body></html>'''

DASHBOARD_HTML = HTML
# Public homepage: company/product info + request form only; no customer list/data.
import re as _re
PUBLIC_HTML = _re.sub(r'<div class="card"><div class="leadhead"><h2[^>]*>طلبات العملاء</h2>.*?</div></section>', '</section>', HTML, flags=_re.S)
PUBLIC_HTML = _re.sub(r'<section class="card" style="margin-top:18px"><h2[^>]*>طلباتي</h2>.*?</section>', '', PUBLIC_HTML, flags=_re.S)
PUBLIC_HTML = PUBLIC_HTML.replace('<title>Saudi Business AI | لوحة التحكم</title>', '<title>Saudi Business AI</title>')
PUBLIC_HTML = PUBLIC_HTML.replace('<span class="pill">', '<a class="btn" href="/login" data-i18n="login">تسجيل دخول الشركات</a><span class="pill">', 1)
