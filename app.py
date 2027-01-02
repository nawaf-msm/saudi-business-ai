from __future__ import annotations

import csv
import io
import threading
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Request, Form, UploadFile
from fastapi.responses import RedirectResponse
import hashlib, hmac, re, secrets, time
from collections import defaultdict, deque
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
from ai_service import analyze_document, analyze_lead, answer_consultation  # noqa: E402
import tenancy  # noqa: E402
import payments  # noqa: E402
import platform_features  # noqa: E402
import orchestration  # noqa: E402
import platform_ops  # noqa: E402
from ui_design import inject_design  # noqa: E402
DB_PATH = Path(os.getenv("DATABASE_PATH", APP_DIR / "leads.db"))

def __getattr__(name):
    # smtplib pulls in ssl/email machinery (~35 ms locally); only the
    # rare admin-notification path needs it, so import on first use.
    if name == "smtplib":
        import smtplib as _smtplib
        globals()["smtplib"] = _smtplib
        return _smtplib
    raise AttributeError(name)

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
def _db_key() -> str:
    """Identity of the configured database, for once-per-process init.

    The URL itself is never stored, only its hash. For SQLite the
    inode is included so a replaced file at the same path re-inits.
    """
    if DATABASE_URL:
        return "pg:" + hashlib.sha256(DATABASE_URL.encode()).hexdigest()
    try:
        inode = DB_PATH.stat().st_ino
    except OSError:
        inode = "new"
    return f"sqlite:{DB_PATH.resolve()}:{inode}"

class Conn:
 def __init__(self):
  self._schema_key = _db_key()
  if DATABASE_URL:
   import psycopg
   from psycopg.rows import dict_row
   # Bounded connect so a sleeping Neon branch cannot hang function
   # init indefinitely; prepare_threshold=None avoids prepared-
   # statement round-trips through Neon's transaction pooler.
   self.raw=psycopg.connect(DATABASE_URL,row_factory=dict_row,
                            connect_timeout=10,prepare_threshold=None)
   self.pg=True
  else:
   self.raw=sqlite3.connect(DB_PATH); self.raw.row_factory=sqlite3.Row; self.pg=False
   self.raw.execute("PRAGMA foreign_keys=ON")
 def execute(self,q,params=()):
  if self.pg:
   q=q.replace("INTEGER PRIMARY KEY AUTOINCREMENT","SERIAL PRIMARY KEY").replace("?","%s")
   cur=self.raw.execute(q,params)
   inserted_id=None
   if q.strip().upper().startswith("INSERT"):
    # q already executed above without RETURNING; fetch id via lastval()
    try:
     row=self.raw.execute("SELECT lastval() AS id").fetchone()
     inserted_id=dict(row)["id"] if row else None
    except Exception:
     inserted_id=None
   return Cur(cur,inserted_id)
  return Cur(self.raw.execute(q,params))
 def execute_script(self,statements):
  """Run parameter-free DDL as one round-trip on PostgreSQL.

  Previously every CREATE/ALTER was its own query; against a remote
  Neon branch that was hundreds of sequential round-trips during
  startup / first request, which timed out Preview init.
  """
  stmts=[q.strip().rstrip(";") for q in statements if q and q.strip()]
  if not stmts: return
  if self.pg:
   script=";\n".join(stmts).replace(
       "INTEGER PRIMARY KEY AUTOINCREMENT","SERIAL PRIMARY KEY")
   self.raw.execute(script)
  else:
   for q in stmts: self.raw.execute(q)
 def commit(self): self.raw.commit()
 def rollback(self): self.raw.rollback()
 def close(self): self.raw.close()
@contextmanager
def db(_ensure_schema: bool = True):
    # Lazy schema init: importing the app / function init must not
    # touch the database (that is what timed out on Preview). The
    # first DB-backed request initializes once per process; later
    # requests only check an in-memory set.
    if _ensure_schema:
        ensure_db_initialized()
    conn = Conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        try: conn.rollback()
        except Exception: pass
        raise
    finally:
        conn.close()


# Bump whenever the additive migrations below / in tenancy.py /
# payments.py / platform_features.py change. A database already at
# this version skips every CREATE/ALTER/seed on cold start: one
# indexed lookup instead of hundreds of round-trips to Neon.
SCHEMA_VERSION = "2027-01-01-platform-ops-v4"
_DB_READY_KEYS: set[str] = set()
_DB_INIT_LOCK = threading.Lock()
_CONSULTATION_READY_KEYS: set[str] = set()


def _mark_db_ready(*keys: str) -> None:
    for key in keys:
        if key:
            _DB_READY_KEYS.add(key)
            tenancy.mark_initialized(key)
            payments.mark_initialized(key)
            platform_features.mark_initialized(key)
            orchestration.mark_initialized(key)
            platform_ops.mark_initialized(key)
            _CONSULTATION_READY_KEYS.add(key)


def _schema_is_current(conn) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = ?",
            ("schema_version",)).fetchone()
    except Exception:
        # Missing table (fresh / pre-versioning database). Roll back
        # so PostgreSQL leaves the aborted-transaction state.
        try: conn.rollback()
        except Exception: pass
        return False
    return bool(row) and dict(row).get("value") == SCHEMA_VERSION


def ensure_db_initialized() -> None:
    if _db_key() not in _DB_READY_KEYS:
        init_db()


def init_db(force: bool = False) -> None:
    """Idempotent additive migrations, once per process/database.

    Safe to call repeatedly: after the first success (or when the
    stored schema version is current) this is a no-op. ``force``
    re-runs the full additive migration, e.g. after manual repair.
    """
    key = _db_key()
    if not force and key in _DB_READY_KEYS:
        return
    with _DB_INIT_LOCK:
        key = _db_key()
        if not force and key in _DB_READY_KEYS:
            return
        with db(_ensure_schema=False) as conn:
            if not force and _schema_is_current(conn):
                _mark_db_ready(key, _db_key())
                return
            conn.execute_script([
                """CREATE TABLE IF NOT EXISTS leads (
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
                )""",
                """CREATE TABLE IF NOT EXISTS visits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL DEFAULT '/',
                    visited_at TEXT NOT NULL
                )""",
                """CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )""",
            ])
            # Migration for existing databases (Neon / SQLite).
            if getattr(conn, 'pg', False):
                conn.execute("ALTER TABLE leads ADD COLUMN IF NOT EXISTS ai_analysis TEXT DEFAULT ''")
            else:
                cols = [r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()]
                if 'ai_analysis' not in cols:
                    conn.execute("ALTER TABLE leads ADD COLUMN ai_analysis TEXT DEFAULT ''")
            tenancy.init_tenancy(conn, force=True)
            payments.init_payments(conn, force=True)
            platform_features.init_platform_features(conn, force=True)
            orchestration.init_orchestration(conn, force=True)
            platform_ops.init_platform_ops(conn, force=True)
            _init_consultation_followups(conn, _cache=False)
            conn.execute_script([
                "CREATE INDEX IF NOT EXISTS idx_leads_created ON leads(created_at)",
                "CREATE INDEX IF NOT EXISTS idx_leads_city_type ON leads(city, request_type)",
                "CREATE INDEX IF NOT EXISTS idx_leads_customer ON leads(customer_id)",
                "CREATE INDEX IF NOT EXISTS idx_assignments_company_status ON lead_assignments(company_id, status)",
                "CREATE INDEX IF NOT EXISTS idx_assignments_lead ON lead_assignments(lead_id)",
                "CREATE INDEX IF NOT EXISTS idx_users_company ON users(company_id)",
                "CREATE INDEX IF NOT EXISTS idx_companies_status_sub ON companies(status, subscription_status)",
                "CREATE INDEX IF NOT EXISTS idx_invoices_company_status ON invoices(company_id, status)",
                "CREATE INDEX IF NOT EXISTS idx_transactions_company_status ON payment_transactions(company_id, status)",
                "CREATE INDEX IF NOT EXISTS idx_audit_created ON admin_audit_log(created_at)",
            ])
            conn.execute(
                "INSERT INTO schema_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                ("schema_version", SCHEMA_VERSION))
        # Mark only after the init transaction has committed, so a
        # failed/rolled-back migration is retried on the next request
        # instead of being cached as ready. Both keys: creating a
        # fresh SQLite file changes its inode-based key.
        _mark_db_ready(key, _db_key())


def record_visit(path: str = "/") -> None:
    """Count one homepage visit. Never breaks the page if the DB is down."""
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO visits (path, visited_at) VALUES (?, ?)",
                (path, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
    except Exception:
        pass


def total_visits() -> int:
    with db() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM visits").fetchone()
    return int(dict(row)["total"])


ADMIN_EMAIL=os.getenv("ADMIN_EMAIL","admin@saudi-business-ai.sa")
ADMIN_PASSWORD=os.getenv("ADMIN_PASSWORD","")
SESSION_TTL_SECONDS=12*60*60
_EPHEMERAL_SESSION_SECRET = secrets.token_bytes(32)
def _session_secret() -> bytes:
    # Stateless signed session. SESSION_SECRET is required for stable
    # multi-instance sessions; admin-password derivation preserves the
    # existing deployment. With neither configured, use an unguessable
    # per-process secret -- never a known constant an attacker can use
    # to forge a platform_admin token.
    secret=os.getenv("SESSION_SECRET","")
    if secret: return secret.encode()
    if ADMIN_PASSWORD:
        return hashlib.sha256(("saudi-business-ai-session:"+ADMIN_PASSWORD).encode()).digest()
    return _EPHEMERAL_SESSION_SECRET
def make_session_token(identity=None) -> str:
    # Signed session carrying user/company/role. Legacy admin tokens
    # (expiry.signature) remain valid as platform_admin.
    import base64 as _b64
    payload=dict(identity or {"user_id":None,"company_id":None,"role":"platform_admin"})
    payload["exp"]=int(time.time())+SESSION_TTL_SECONDS
    body=_b64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig=hmac.new(_session_secret(),body.encode(),hashlib.sha256).hexdigest()
    return f"v2.{body}.{sig}"
def session_identity(request):
    token=request.cookies.get("session") or ""
    if token.startswith("v2."):
        try:
            _,body,sig=token.split(".",2)
            expected=hmac.new(_session_secret(),body.encode(),hashlib.sha256).hexdigest()
            if not secrets.compare_digest(sig,expected): return None
            payload=json.loads(__import__("base64").urlsafe_b64decode(body+"="*(-len(body)%4)))
            if int(payload["exp"])<int(time.time()): return None
            role=payload.get("role") or "company"
            if role not in ("platform_admin","company","company_admin","customer"): return None
            uid,cid=payload.get("user_id"),payload.get("company_id")
            if uid is not None and not isinstance(uid,int): return None
            if cid is not None and not isinstance(cid,int): return None
            if role in ("company","company_admin") and not cid: return None
            if role=="customer" and not uid: return None
            return {"user_id":uid,"company_id":cid if role!="customer" else None,"role":role}
        except (ValueError,TypeError,KeyError):
            return None
    try:
        expiry,sig=token.rsplit(".",1)
        if int(expiry)<int(time.time()): return None
    except (ValueError,TypeError):
        return None
    expected=hmac.new(_session_secret(),expiry.encode(),hashlib.sha256).hexdigest()
    if bool(ADMIN_PASSWORD) and secrets.compare_digest(sig,expected):
        return {"user_id":None,"company_id":None,"role":"platform_admin"}
    return None
def logged_in(request):
    return session_identity(request) is not None
def require_identity(request):
    identity=session_identity(request)
    if identity is None: raise HTTPException(401, "Unauthorized")
    return identity
def lead_visible(conn, identity, lead_id) -> bool:
    # Platform admin sees everything; a company only its assignments.
    # Company id always comes from the session, never client input.
    if identity["role"]=="platform_admin": return True
    if not identity.get("company_id"): return False
    row=conn.execute("SELECT 1 AS ok FROM lead_assignments WHERE lead_id = ? AND company_id = ?",
                     (lead_id, identity["company_id"])).fetchone()
    return row is not None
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
    # Only trust proxy headers behind a known proxy (Vercel sets VERCEL,
    # or TRUST_PROXY=true is set deliberately); otherwise a client could
    # spoof X-Forwarded-For to evade rate limits.
    if os.getenv("VERCEL") or os.getenv("TRUST_PROXY","").lower()=="true":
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
<h2 id="msg">بيانات الدخول غير صحيحة</h2><a id="retry" href="/login">حاول مرة أخرى</a>
<script>
const M={ar:['بيانات الدخول غير صحيحة','حاول مرة أخرى','rtl'],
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
    identity=None
    if ADMIN_PASSWORD and email.strip().lower()==ADMIN_EMAIL.lower() and secrets.compare_digest(password, ADMIN_PASSWORD):
        identity={"user_id":None,"company_id":None,"role":"platform_admin"}
    else:
        try:
            with db() as conn:
                tenancy.init_tenancy(conn)
                user=tenancy.authenticate_user(conn, email, password)
            if user:
                identity={"user_id":user["id"],"company_id":user.get("company_id"),
                          "role":user.get("role") or "company"}
        except Exception:
            identity=None
    if identity:
        r=RedirectResponse("/dashboard", status_code=303)
        secure=os.getenv("APP_ENV","").lower()=="production" or request.headers.get("x-forwarded-proto")=="https"
        r.set_cookie("session", make_session_token(identity), httponly=True, samesite="lax",
                     secure=secure, max_age=SESSION_TTL_SECONDS, path="/")
        return r
    rate_limited(f"login:{client_ip(request)}", 5, 300)  # count failures only
    return HTMLResponse(LOGIN_ERROR_HTML, status_code=401)
@app.post("/logout")
def logout():
    r=RedirectResponse("/", status_code=303)
    r.delete_cookie("session", path="/")
    return r

# --- Company registration / login / profile (Phase 3) ----------------
_CITY_I18N = {
 "riyadh":("Riyadh","利雅得"),"jeddah":("Jeddah","吉达"),"makkah":("Makkah","麦加"),
 "madinah":("Madinah","麦地那"),"dammam":("Dammam","达曼"),"khobar":("Khobar","胡拜尔"),
 "dhahran":("Dhahran","宰赫兰"),"jubail":("Jubail","朱拜勒"),"abha":("Abha","艾卜哈"),
 "khamis-mushait":("Khamis Mushait","海米斯穆谢特"),"yanbu":("Yanbu","延布"),
 "tabuk":("Tabuk","塔布克"),"hail":("Hail","哈伊勒"),"qassim":("Qassim","盖西姆"),
 "ahsa":("Al Ahsa","哈萨"),"taif":("Taif","塔伊夫"),"jazan":("Jazan","吉赞"),
 "najran":("Najran","纳季兰"),"baha":("Al Baha","巴哈"),"jouf":("Al Jouf","焦夫"),
 "northern-borders":("Northern Borders","北部边境"),"all-kingdom":("All Kingdom","全国"),
}
_SPEC_ZH = {"telecom-networks":"电信与网络","technical-support":"技术支持",
 "security-surveillance":"安防与监控","automation-smart":"自动化与智能系统",
 "maintenance-operations":"维护与运营","contracting-infrastructure":"承包与基础设施",
 "billing-admin":"账单与行政服务","other":"其他"}

def _checkboxes(field, items):
    out=[]
    for slug,ar,en,zh in items:
        out.append(f'<label style="display:inline-block;margin:4px 8px 4px 0;font-size:13px">'
                   f'<input type="checkbox" name="{field}" value="{slug}"> '
                   f'<span data-ar="{ar}" data-en="{en}" data-zh="{zh}">{ar}</span></label>')
    return "".join(out)

def _company_form_page(mode, error=False, profile=None):
    import html as _html
    profile={k:(_html.escape(str(v),quote=True) if isinstance(v,str) else v)
             for k,v in (profile or {}).items()}
    specs=[(s[0],s[1],s[2],_SPEC_ZH.get(s[0],s[2])) for s in tenancy.SPECIALTIES]
    cities=[(c[0],c[1],_CITY_I18N.get(c[0],(c[1],c[1]))[0],_CITY_I18N.get(c[0],(c[1],c[1]))[1]) for c in tenancy.CITIES]
    p=profile or {}
    action={"/company/register":"/company/register","/company/login":"/company/login",
            "/company/profile":"/company/profile"}[mode]
    pw='' if mode=="/company/profile" else '<input id="f-password" name="password" type="password" required minlength="10" style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">'
    extra=''
    if mode!="/company/login":
        extra=(f'<input id="f-name" name="name" required value="{p.get("name","")}" style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">'
               f'<input id="f-phone" name="phone" required value="{p.get("phone","")}" placeholder="05xxxxxxxx" style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">'
               f'<textarea id="f-bio" name="bio" maxlength="1000" style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">{p.get("bio","")}</textarea>'
               f'<div id="f-specs-label"></div><div>{_checkboxes("specialties",specs)}</div>'
               f'<div id="f-cities-label"></div><div>{_checkboxes("cities",cities)}</div>')
    status_line=''
    if mode=="/company/profile" and p:
        status_line=f'<p id="f-status" data-status="{p.get("status","")}"></p>'
    err='<p id="f-error" style="color:#b54b16"></p>' if error else ''
    checked=json.dumps({"specialties":p.get("specialties",[]),"cities":p.get("cities",[])})
    return f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><rect width=%22100%22 height=%22100%22 rx=%2224%22 fill=%22%230B1F3A%22/><path d=%22M25 70 L50 25 L75 70 L62 70 L50 48 L38 70Z%22 fill=%22%2310B981%22/></svg>">
<title id="t">Saudi Business AI</title></head>
<body style="font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0">
<form method="post" action="{action}" style="background:#fff;padding:32px;border-radius:16px;width:min(560px,94vw);box-sizing:border-box">
<div style="display:flex;justify-content:space-between;align-items:center;gap:10px"><h2 style="margin:0">Saudi Business AI</h2>
<select id="langSwitch" onchange="setLang(this.value)" aria-label="Language">
<option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select></div>
<p id="sub"></p>{status_line}{err}
<input id="f-email" name="email" type="email" required value="{p.get("email","")}" style="width:100%;padding:12px;margin:8px 0;box-sizing:border-box">
{pw}{extra}
<button id="btn" style="width:100%;padding:12px;background:#0B1F3A;color:#fff;border:0;border-radius:8px;cursor:pointer;margin-top:12px"></button>
<p style="font-size:12px"><a id="alt-link" href="#"></a></p>
</form>
<script>
const MODE="{mode}",CHECKED={checked};
const I18N={{
ar:{{register:'تسجيل شركة',login:'دخول الشركات',profile:'ملف الشركة',subscription:'اشتراكي',name:'اسم الشركة',email:'البريد الإلكتروني',phone:'رقم الجوال',bio:'نبذة عن الشركة',password:'كلمة المرور (10 أحرف على الأقل، حرف ورقم)',specs:'التخصصات',cities:'المدن التي تخدمها',btnRegister:'إنشاء الحساب',btnLogin:'دخول',btnSave:'حفظ',error:'تعذر إتمام الطلب. تحقق من البيانات وحاول مرة أخرى.',altRegister:'ليس لديك حساب؟ سجل شركتك',altLogin:'لديك حساب؟ سجل الدخول',pending:'الحالة: قيد المراجعة',active:'الحالة: مفعّلة',suspended:'الحالة: موقوفة',rejected:'الحالة: مرفوضة'}},
en:{{register:'Company Registration',login:'Company Login',profile:'Company Profile',subscription:'My Subscription',name:'Company Name',email:'Email',phone:'Mobile Number',bio:'About the Company',password:'Password (at least 10 characters, a letter and a digit)',specs:'Specialties',cities:'Cities Served',btnRegister:'Create Account',btnLogin:'Login',btnSave:'Save',error:'Could not complete the request. Check the data and try again.',altRegister:'No account? Register your company',altLogin:'Have an account? Login',pending:'Status: Under Review',active:'Status: Active',suspended:'Status: Suspended',rejected:'Status: Rejected'}},
zh:{{register:'企业注册',login:'企业登录',profile:'企业资料',subscription:'我的订阅',name:'企业名称',email:'电子邮件',phone:'手机号码',bio:'企业简介',password:'密码（至少10个字符，含字母和数字）',specs:'专业领域',cities:'服务城市',btnRegister:'创建账户',btnLogin:'登录',btnSave:'保存',error:'无法完成请求。请检查数据后重试。',altRegister:'没有账户？注册企业',altLogin:'已有账户？登录',pending:'状态：审核中',active:'状态：已启用',suspended:'状态：已停用',rejected:'状态：已拒绝'}}}};
function setLang(l){{if(!I18N[l])l='ar';localStorage.setItem('lang',l);
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';
document.getElementById('langSwitch').value=l;let t=I18N[l];
let title=MODE.endsWith('register')?t.register:MODE.endsWith('login')?t.login:t.profile;
document.getElementById('t').textContent=title;document.title=title;
document.getElementById('sub').textContent=title;
let ph={{'f-name':t.name,'f-email':t.email,'f-phone':t.phone,'f-bio':t.bio,'f-password':t.password}};
for(let id in ph){{let e=document.getElementById(id);if(e)e.placeholder=ph[id];}}
let sl=document.getElementById('f-specs-label');if(sl)sl.textContent=t.specs;
let cl=document.getElementById('f-cities-label');if(cl)cl.textContent=t.cities;
document.querySelectorAll('[data-ar]').forEach(e=>e.textContent=e.dataset[l]);
let err=document.getElementById('f-error');if(err)err.textContent=t.error;
let st=document.getElementById('f-status');if(st)st.textContent=t[st.dataset.status]||st.dataset.status;
document.getElementById('btn').textContent=MODE.endsWith('register')?t.btnRegister:MODE.endsWith('login')?t.btnLogin:t.btnSave;
let alt=document.getElementById('alt-link');
if(MODE.endsWith('login')){{alt.href='/company/register';alt.textContent=t.altRegister;}}
else if(MODE.endsWith('register')){{alt.href='/company/login';alt.textContent=t.altLogin;}}
else{{alt.href='/company/dashboard';alt.textContent='لوحة تحكم الشركة';}}}}
document.querySelectorAll('input[type=checkbox]').forEach(cb=>{{
 if((CHECKED[cb.name]||[]).includes(cb.value))cb.checked=true;}});
setLang(localStorage.getItem('lang')||'ar');
</script></body></html>"""

def _set_session_cookie(response, request, identity):
    secure=os.getenv("APP_ENV","").lower()=="production" or request.headers.get("x-forwarded-proto")=="https"
    response.set_cookie("session", make_session_token(identity), httponly=True,
                        samesite="lax", secure=secure,
                        max_age=SESSION_TTL_SECONDS, path="/")
    return response

@app.get("/company/register", response_class=HTMLResponse)
def company_register_page():
    return _company_form_page("/company/register")

@app.post("/company/register")
async def company_register(request: Request):
    if rate_limited(f"register:{client_ip(request)}", 20, 3600):
        return HTMLResponse(_company_form_page("/company/register", error=True), status_code=429)
    form=await request.form()
    with db() as conn:
        tenancy.init_tenancy(conn)
        company_id=tenancy.register_company(
            conn, name=form.get("name",""), email=form.get("email",""),
            phone=form.get("phone",""), bio=form.get("bio",""),
            password=form.get("password",""),
            specialties=form.getlist("specialties"),
            cities=form.getlist("cities"))
        if company_id is not None:
            _record_platform_event(
                conn, "provider_registered", entity_type="company",
                entity_id=company_id, summary="Provider registered; verification review required.",
                idempotency_key=f"provider_registered:{company_id}", actor="registration")
    if company_id is None:
        # Generic error: never reveals whether the email exists.
        return HTMLResponse(_company_form_page("/company/register", error=True), status_code=400)
    return RedirectResponse("/company/login?registered=1", status_code=303)

@app.get("/company/login", response_class=HTMLResponse)
def company_login_page():
    return _company_form_page("/company/login")

@app.post("/company/login")
def company_login(request: Request, email: str = Form(...), password: str = Form(...)):
    if rate_limited(f"login:{client_ip(request)}", 5, 300, record=False):
        return HTMLResponse(_company_form_page("/company/login", error=True), status_code=429)
    user=None
    try:
        with db() as conn:
            tenancy.init_tenancy(conn)
            user=tenancy.authenticate_user(conn, email, password)
    except Exception:
        user=None
    if not user or not user.get("company_id"):
        rate_limited(f"login:{client_ip(request)}", 5, 300)
        return HTMLResponse(_company_form_page("/company/login", error=True), status_code=401)
    identity={"user_id":user["id"],"company_id":user["company_id"],
              "role":user.get("role") or "company"}
    return _set_session_cookie(
        RedirectResponse("/company/dashboard", status_code=303), request, identity)

def _require_company(request):
    identity=require_identity(request)
    if identity["role"]=="platform_admin" or not identity.get("company_id"):
        raise HTTPException(403, "Forbidden")
    return identity

@app.get("/company/profile", response_class=HTMLResponse)
def company_profile_page(request: Request):
    identity=session_identity(request)
    if not identity or not identity.get("company_id"):
        return RedirectResponse("/company/login", status_code=303)
    with db() as conn:
        tenancy.init_tenancy(conn)
        profile=tenancy.company_profile(conn, identity["company_id"])
    if profile is None:
        return RedirectResponse("/company/login", status_code=303)
    return _company_form_page("/company/profile", profile=profile)

@app.post("/company/profile")
async def company_profile_update(request: Request):
    identity=_require_company(request)
    form=await request.form()
    with db() as conn:
        tenancy.init_tenancy(conn)
        ok=tenancy.update_company_profile(
            conn, identity["company_id"], name=form.get("name",""),
            email=form.get("email",""), phone=form.get("phone",""),
            bio=form.get("bio",""), specialties=form.getlist("specialties"),
            cities=form.getlist("cities"))
        profile=tenancy.company_profile(conn, identity["company_id"])
    return HTMLResponse(_company_form_page("/company/profile", error=not ok,
                                           profile=profile),
                        status_code=200 if ok else 400)

class CompanyProfileUpdate(BaseModel):
    name: str = Field(max_length=120)
    email: str = Field(max_length=200)
    phone: str = Field(max_length=25)
    bio: str = Field(default="", max_length=1000)
    specialties: list[str] = Field(default_factory=list)
    cities: list[str] = Field(default_factory=list)
    # Extra/forged fields (status, subscription, company_id...) are
    # ignored by pydantic and never reach the update.

@app.get("/api/company/profile")
def api_company_profile(request: Request):
    identity=_require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        profile=tenancy.company_profile(conn, identity["company_id"])
    if profile is None:
        raise HTTPException(404, "Company not found")
    return profile

@app.put("/api/company/profile")
def api_company_profile_update(payload: CompanyProfileUpdate, request: Request):
    identity=_require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        ok=tenancy.update_company_profile(
            conn, identity["company_id"], name=payload.name,
            email=payload.email, phone=payload.phone, bio=payload.bio,
            specialties=payload.specialties, cities=payload.cities)
        profile=tenancy.company_profile(conn, identity["company_id"])
    if not ok:
        raise HTTPException(400, "Invalid profile data")
    return profile


# --- Company dashboard (Phase 6) --------------------------------------
# Live data only: every figure/list below is read from lead_assignments
# joined to leads for the signed-in company; every action writes back
# to the database with a timestamp and an assignment_events row.
def _company_lead_rows(conn, company_id):
    rows = conn.execute(
        "SELECT l.*, la.status AS assignment_status, "
        "la.sent_at AS assignment_sent_at, "
        "la.received_at AS assignment_received_at, "
        "la.responded_at AS assignment_responded_at, "
        "la.alert_priority AS alert_priority, "
        "la.processing_status AS processing_status, "
        "la.processing_updated_at AS processing_updated_at, "
        "la.rejection_reason AS rejection_reason "
        "FROM leads l JOIN lead_assignments la ON la.lead_id = l.id "
        "WHERE la.company_id = ? "
        "ORDER BY la.alert_priority DESC, la.sent_at DESC, l.id DESC",
        (company_id,)).fetchall()
    leads = []
    for row in rows:
        lead = row_to_lead(row)
        lead["specialty"] = (lead.get("distribution_specialty")
            or tenancy.CATEGORY_TO_SPECIALTY.get(lead.get("category") or "", "other"))
        leads.append(lead)
    return leads

@app.get("/api/company/dashboard")
def api_company_dashboard(request: Request):
    identity = _require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        profile = tenancy.company_profile(conn, identity["company_id"])
        if profile is None:
            raise HTTPException(404, "Company not found")
        notifications = tenancy.company_notifications(conn, identity["company_id"])
        return {
            "company": {k: profile.get(k) for k in
                        ("id", "name", "status", "subscription_status",
                         "subscription_expires_at")},
            "stats": tenancy.company_stats(conn, identity["company_id"]),
            "leads": _company_lead_rows(conn, identity["company_id"]),
            "notifications": notifications,
            "unread_notifications": sum(1 for n in notifications if not n["is_read"]),
        }

@app.get("/api/company/notifications")
def api_company_notifications(request: Request):
    identity = _require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.company_notifications(conn, identity["company_id"])

@app.post("/api/company/notifications/read-all")
def api_company_notifications_read_all(request: Request):
    identity = _require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"marked_read": tenancy.mark_all_notifications_read(
            conn, identity["company_id"])}

@app.post("/api/company/notifications/{notification_id}/read")
def api_company_notification_read(notification_id: int, request: Request):
    identity = _require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not tenancy.mark_notification_read(conn, identity["company_id"],
                                              notification_id):
            raise HTTPException(404, "Notification not found")
    return {"ok": True}

@app.post("/api/company/leads/{lead_id}/processing")
def api_company_processing(lead_id: int, payload: dict, request: Request):
    """Advance processing after acceptance (logical sequence only)."""
    identity = _require_company(request)
    new_status = str(payload.get("status") or "").strip()
    if new_status not in tenancy.PROCESSING_STATUSES:
        raise HTTPException(422, "Unknown processing status")
    with db() as conn:
        tenancy.init_tenancy(conn)
        assignment = tenancy.assignment_for(conn, lead_id, identity["company_id"])
        if assignment is None:
            raise HTTPException(404, "Lead not found")
        if not tenancy.update_processing_status(
                conn, lead_id, identity["company_id"], new_status):
            raise HTTPException(409, "Invalid processing transition")
        return tenancy.assignment_for(conn, lead_id, identity["company_id"])

@app.get("/company/dashboard", response_class=HTMLResponse)
def company_dashboard_page(request: Request):
    identity = session_identity(request)
    if not identity or not identity.get("company_id"):
        return RedirectResponse("/company/login", status_code=303)
    return COMPANY_DASHBOARD_HTML

COMPANY_DASHBOARD_HTML = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Saudi Business AI</title>
<style>
*{box-sizing:border-box}body{margin:0;font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;background:#f4f6fa;color:#172033}
.wrap{max-width:1120px;margin:0 auto;padding:20px 16px 48px}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.brand{font-size:22px;font-weight:800;color:#0B1F3A}.sub{color:#687386;font-size:13px;margin-top:4px}
.card{background:#fff;border:1px solid #e5e9f0;border-radius:16px;padding:18px;margin-top:16px;box-shadow:0 5px 20px #16213a08}
.card h2{font-size:16px;margin:0 0 12px}
.stats{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}
.stat{background:#f7f9fc;border-radius:11px;padding:13px;text-align:center}
.stat strong{display:block;font-size:22px}.stat span{font-size:11px;color:#687386}
button,.btn{border:0;border-radius:9px;padding:9px 13px;background:#0B1F3A;color:#fff;font:inherit;font-size:13px;cursor:pointer;text-decoration:none;display:inline-block}
button.alt,.btn.alt{background:#eaf0f8;color:#183d70}button.danger{background:#b54b16}
input{border:1px solid #dce2eb;border-radius:9px;padding:9px;font:inherit;font-size:13px;width:100%}
.lead{border:1px solid #e8ecf2;border-radius:12px;padding:13px;margin-top:10px}
.lead.urgent{border-color:#f0b48a;background:#fff8f2}
.head{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center}
.meta{font-size:12px;color:#596579;margin-top:7px;line-height:1.9}
.tag{font-size:11px;padding:4px 9px;border-radius:20px;background:#edf2f8;display:inline-block}
.tag.urgent{background:#ffe3d1;color:#b54b16;font-weight:700}
.actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px;align-items:center}
.notif{border-inline-start:4px solid #10B981;background:#f7fbf9;border-radius:8px;padding:10px 12px;margin-top:8px;font-size:13px}
.notif.urgent{border-inline-start-color:#e06a1b;background:#fff6ef}
.notif.read{opacity:.55}.empty{color:#8490a2;text-align:center;padding:24px;font-size:13px}
.detail{background:#f7f9fc;border-radius:10px;padding:12px;margin-top:10px;font-size:13px;line-height:1.9;white-space:pre-wrap;word-break:break-word}
@media(max-width:800px){.stats{grid-template-columns:repeat(3,1fr)}}
@media(max-width:480px){.stats{grid-template-columns:repeat(2,1fr)}.wrap{padding:14px 10px 40px}}
</style></head><body><main class="wrap">
<header class="top"><div><div class="brand">◆ Saudi Business AI</div>
<div class="sub" id="companyName"></div></div>
<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
<select id="langSwitch" onchange="setLang(this.value)" aria-label="Language">
<option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select>
<a class="btn alt" href="/company/profile" id="profileLink"></a>
<a class="btn alt" href="/company/subscription" id="subscriptionLink"></a>
<form method="post" action="/logout" style="margin:0"><button class="alt" id="logoutBtn"></button></form>
</div></header>
<section class="card"><h2 id="statsTitle"></h2><div class="stats" id="stats"></div></section>
<section class="card"><div class="head"><h2 id="notifTitle" style="margin:0"></h2>
<button class="alt" id="readAllBtn" onclick="readAll()"></button></div>
<div id="notifications"></div></section>
<section class="card"><h2 id="leadsTitle"></h2><div id="leads"></div></section>
</main><script>
const I18N={
ar:{title:'لوحة تحكم الشركة',profile:'ملف الشركة',subscription:'اشتراكي',logout:'تسجيل الخروج',stats:'إحصائيات الشركة',total:'إجمالي المسند',new:'جديد',accepted:'مقبول',rejected:'مرفوض',inProgress:'قيد التنفيذ',completed:'مكتمل',notifs:'الإشعارات',readAll:'تعليم الكل كمقروء',markRead:'تعليم كمقروء',newRequest:'طلب جديد وصل شركتك',arrivalNote:'إشعار الوصول ليس قبولاً — القبول إجراء صريح منك',leads:'طلبات العملاء المسندة',empty:'لا طلبات مسندة بعد',urgent:'عاجل',service:'طلب خدمة',complaint:'شكوى',consultation:'استشارة',specialty:'التخصص',city:'المدينة',priority:'الأولوية',received:'وقت الاستلام',sent:'وقت الإرسال',status:'الحالة',details:'التفاصيل',accept:'قبول الطلب',reject:'رفض',rejectReason:'سبب الرفض (إلزامي)',reasonRequired:'اكتب سبب الرفض أولاً',contacted:'تم التواصل مع العميل',startWork:'بدء التنفيذ',complete:'مكتمل',unable:'تعذر التنفيذ',customer:'العميل',phone:'الجوال',request:'الطلب',history:'سجل الحالات',pendingReview:'قيد المراجعة',active:'مفعّلة',suspended:'موقوفة',rejectedCo:'مرفوضة',st_sent:'جديد — بانتظار القبول أو الرفض',st_accepted:'مقبول',st_rejected:'مرفوض',ps_accepted:'مقبول',ps_contacted:'تم التواصل',ps_in_progress:'قيد التنفيذ',ps_completed:'مكتمل',ps_unable:'تعذر التنفيذ',error:'تعذر تنفيذ الإجراء'},
en:{title:'Company Dashboard',profile:'Company Profile',subscription:'My Subscription',logout:'Logout',stats:'Company Statistics',total:'Total Assigned',new:'New',accepted:'Accepted',rejected:'Rejected',inProgress:'In Progress',completed:'Completed',notifs:'Notifications',readAll:'Mark All Read',markRead:'Mark Read',newRequest:'A new request arrived for your company',arrivalNote:'Arrival notification is not acceptance — acceptance is your explicit action',leads:'Assigned Customer Requests',empty:'No assigned requests yet',urgent:'Urgent',service:'Service Request',complaint:'Complaint',consultation:'Consultation',specialty:'Specialty',city:'City',priority:'Priority',received:'Received At',sent:'Sent At',status:'Status',details:'Details',accept:'Accept Request',reject:'Reject',rejectReason:'Rejection reason (required)',reasonRequired:'Enter a rejection reason first',contacted:'Customer Contacted',startWork:'Start Work',complete:'Completed',unable:'Unable to Complete',customer:'Customer',phone:'Mobile',request:'Request',history:'Status History',pendingReview:'Under Review',active:'Active',suspended:'Suspended',rejectedCo:'Rejected',st_sent:'New — awaiting accept or reject',st_accepted:'Accepted',st_rejected:'Rejected',ps_accepted:'Accepted',ps_contacted:'Contacted',ps_in_progress:'In Progress',ps_completed:'Completed',ps_unable:'Unable',error:'Action failed'},
zh:{title:'企业仪表板',profile:'企业资料',subscription:'我的订阅',logout:'退出登录',stats:'企业统计',total:'分配总数',new:'新建',accepted:'已接受',rejected:'已拒绝',inProgress:'进行中',completed:'已完成',notifs:'通知',readAll:'全部标为已读',markRead:'标为已读',newRequest:'您的企业收到一个新请求',arrivalNote:'到达通知不等于接受——接受需要您的明确操作',leads:'已分配的客户请求',empty:'尚无已分配请求',urgent:'紧急',service:'服务请求',complaint:'投诉',consultation:'咨询',specialty:'专业',city:'城市',priority:'优先级',received:'接收时间',sent:'发送时间',status:'状态',details:'详情',accept:'接受请求',reject:'拒绝',rejectReason:'拒绝原因（必填）',reasonRequired:'请先填写拒绝原因',contacted:'已联系客户',startWork:'开始处理',complete:'已完成',unable:'无法完成',customer:'客户',phone:'手机',request:'请求',history:'状态记录',pendingReview:'审核中',active:'已启用',suspended:'已停用',rejectedCo:'已拒绝',st_sent:'新建——等待接受或拒绝',st_accepted:'已接受',st_rejected:'已拒绝',ps_accepted:'已接受',ps_contacted:'已联系',ps_in_progress:'进行中',ps_completed:'已完成',ps_unable:'无法完成',error:'操作失败'}};
let LANG='ar',DATA=null;
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const T=k=>(I18N[LANG]||I18N.ar)[k]||k;
function setLang(l){if(!I18N[l])l='ar';LANG=l;localStorage.setItem('lang',l);
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';
$('langSwitch').value=l;document.title=T('title');
$('profileLink').textContent=T('profile');$('subscriptionLink').textContent=T('subscription');$('logoutBtn').textContent=T('logout');
$('statsTitle').textContent=T('stats');$('notifTitle').textContent=T('notifs');
$('readAllBtn').textContent=T('readAll');$('leadsTitle').textContent=T('leads');
if(DATA)render();}
async function load(){let r=await fetch('/api/company/dashboard');
if(!r.ok){location.href='/company/login';return;}DATA=await r.json();render();}
function statusLabel(x){if(x.assignment_status==='accepted'&&x.processing_status)return T('ps_'+x.processing_status);
return T('st_'+x.assignment_status);}
function render(){let c=DATA.company,s=DATA.stats;
$('companyName').textContent=c.name+' · '+(c.status==='pending'?T('pendingReview'):c.status==='active'?T('active'):c.status==='suspended'?T('suspended'):T('rejectedCo'));
$('stats').innerHTML=[['total',s.total],['new',s.new],['accepted',s.accepted],['rejected',s.rejected],['inProgress',s.in_progress],['completed',s.completed]]
.map(([k,v])=>`<div class="stat"><strong>${v}</strong><span>${T(k)}</span></div>`).join('');
$('notifTitle').textContent=T('notifs')+(DATA.unread_notifications?' ('+DATA.unread_notifications+')':'');
$('notifications').innerHTML=DATA.notifications.length?DATA.notifications.map(n=>
`<div class="notif ${n.alert_priority?'urgent':''} ${n.is_read?'read':''}">
${n.alert_priority?'<span class="tag urgent">⚠ '+T('urgent')+'</span> ':''}
<b>${T('newRequest')}</b> · #${n.lead_id} · ${esc(n.service||'')} · ${esc(n.created_at)}
<div class="meta">${T('arrivalNote')}</div>
${n.is_read?'':`<button class="alt" onclick="markRead(${n.id})">${T('markRead')}</button>`}
</div>`).join(''):'<div class="empty">'+T('empty')+'</div>';
$('leads').innerHTML=DATA.leads.length?DATA.leads.map(x=>
`<article class="lead ${x.alert_priority?'urgent':''}">
<div class="head"><b>#${x.id} · ${esc(x.service)}</b>
<span>${x.alert_priority?'<span class="tag urgent">⚠ '+T('urgent')+'</span> ':''}
<span class="tag">${esc(statusLabel(x))}</span></span></div>
<div class="meta">${T(x.request_type||'service')} · ${T('specialty')}: ${esc(x.specialty||x.category||'')}
· ${T('city')}: ${esc(x.city||'-')} · ${T('priority')}: ${esc(x.priority||'-')}<br>
${T('sent')}: ${esc(x.assignment_sent_at||'-')} · ${T('received')}: ${esc(x.assignment_received_at||'-')}
${x.rejection_reason?'<br>'+T('reject')+': '+esc(x.rejection_reason):''}</div>
<div class="actions"><button class="alt" onclick="toggleDetail(${x.id})">${T('details')}</button>
${x.assignment_status==='sent'?`<button onclick="respond(${x.id},true)">${T('accept')}</button>
<input id="reason-${x.id}" placeholder="${T('rejectReason')}" style="flex:1;min-width:160px;width:auto">
<button class="danger" onclick="respond(${x.id},false)">${T('reject')}</button>`:''}
${x.assignment_status==='accepted'?processingButtons(x):''}
</div><div id="detail-${x.id}"></div></article>`).join('')
:'<div class="empty">'+T('empty')+'</div>';}
function processingButtons(x){let p=x.processing_status||'accepted';
if(p==='accepted')return `<button onclick="processing(${x.id},'contacted')">${T('contacted')}</button>`;
if(p==='contacted')return `<button onclick="processing(${x.id},'in_progress')">${T('startWork')}</button>
<button class="danger" onclick="processing(${x.id},'unable')">${T('unable')}</button>`;
if(p==='in_progress')return `<button onclick="processing(${x.id},'completed')">${T('complete')}</button>
<button class="danger" onclick="processing(${x.id},'unable')">${T('unable')}</button>`;
return '';}
async function toggleDetail(id){let el=$('detail-'+id);
if(el.innerHTML){el.innerHTML='';return;}
let r=await fetch('/api/company/leads/'+id);if(!r.ok){alert(T('error'));return;}
let x=await r.json();
el.innerHTML=`<div class="detail">${T('customer')}: ${esc(x.name)} · ${T('phone')}: ${esc(x.phone)}
${T('request')}: ${esc(x.details||x.service)}
${T('history')}: ${(x.events||[]).map(e=>esc(e.created_at)+' · '+esc(e.event_type)+' · '+esc(e.from_status||'')+' → '+esc(e.to_status||'')+(e.note?' · '+esc(e.note):'')).join('\\n')}</div>`;}
async function respond(id,accept){let body={accept};
if(!accept){let reason=($('reason-'+id).value||'').trim();
if(!reason){alert(T('reasonRequired'));return;}body.reason=reason;}
let r=await fetch('/api/company/leads/'+id+'/respond',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
if(!r.ok)alert(T('error'));load();}
async function processing(id,status){
let r=await fetch('/api/company/leads/'+id+'/processing',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({status})});
if(!r.ok)alert(T('error'));load();}
async function markRead(id){await fetch('/api/company/notifications/'+id+'/read',{method:'POST'});load();}
async function readAll(){await fetch('/api/company/notifications/read-all',{method:'POST'});load();}
setLang(localStorage.getItem('lang')||'ar');load();
</script></body></html>"""

# --- Platform admin dashboard (Phase 7) -------------------------------
# Central admin only. Real database data; every important admin
# action is audit-logged with a timestamp. No payment/gateway here.
def _require_platform_admin(request):
    identity=require_identity(request)
    if identity["role"]!="platform_admin":
        raise HTTPException(403, "Forbidden")
    return identity

def _record_platform_event(conn, event_type, **kwargs):
    """Best-effort operational event; never breaks the business flow."""
    try:
        return platform_ops.record_event(conn, event_type, **kwargs)
    except Exception:
        return None

@app.get("/api/admin/dashboard")
def api_admin_dashboard(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"stats": tenancy.platform_stats(conn),
                "companies": tenancy.admin_companies(conn),
                "subscriptions": tenancy.admin_subscriptions(conn),
                "audit_log": tenancy.admin_audit_log(conn, 50)}

@app.get("/api/admin/stats")
def api_admin_stats(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.platform_stats(conn)

@app.get("/api/admin/companies")
def api_admin_companies(request: Request, status: str = ""):
    _require_platform_admin(request)
    if status and status not in tenancy.COMPANY_STATUSES:
        raise HTTPException(422, "Unknown company status")
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.admin_companies(conn, status=status or None)

@app.get("/api/admin/companies/{company_id}")
def api_admin_company_detail(company_id: int, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        profile=tenancy.admin_company_detail(conn, company_id)
    if profile is None:
        raise HTTPException(404, "Company not found")
    return profile

@app.post("/api/admin/companies/{company_id}/status")
def api_admin_company_status(company_id: int, payload: dict, request: Request):
    _require_platform_admin(request)
    status=str(payload.get("status",""))
    with db() as conn:
        tenancy.init_tenancy(conn)
        ok=tenancy.set_company_status(conn, company_id, status)
        profile=tenancy.admin_company_detail(conn, company_id)
    if not ok:
        raise HTTPException(400, "Invalid status or company")
    return profile

@app.get("/api/admin/subscriptions")
def api_admin_subscriptions(request: Request, status: str = "",
                            plan: str = ""):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.admin_subscriptions(
            conn, status=status or None, plan=plan or None)

@app.post("/api/admin/companies/{company_id}/subscription")
def api_admin_company_subscription(company_id: int, payload: dict, request: Request):
    """Manual subscription management (Phase 8). Platform admin
    only; no payment is taken and no gateway is contacted."""
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if tenancy.company_profile(conn, company_id) is None:
            raise HTTPException(404, "Company not found")
        ok=tenancy.manage_company_subscription(
            conn, company_id, action=payload.get("action") or "update",
            plan=payload.get("plan"), status=payload.get("status"),
            started_at=payload.get("started_at"),
            expires_at=payload.get("expires_at"),
            reason=payload.get("reason") or "", actor=ADMIN_EMAIL)
        profile=tenancy.admin_company_detail(conn, company_id)
        view=tenancy.company_subscription_view(conn, company_id)
    if not ok:
        raise HTTPException(422, "Invalid subscription update")
    profile["subscription"]=view
    return profile

@app.get("/api/admin/plans")
def api_admin_plans(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.list_subscription_plans(conn)

@app.post("/api/admin/plans")
def api_admin_plan_create(payload: dict, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        plan=tenancy.create_subscription_plan(conn, payload, actor=ADMIN_EMAIL)
    if plan is None:
        raise HTTPException(422, "Invalid plan")
    return plan

@app.put("/api/admin/plans/{code}")
@app.patch("/api/admin/plans/{code}")
def api_admin_plan_update(code: str, payload: dict, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        plan=tenancy.update_subscription_plan(conn, code, payload, actor=ADMIN_EMAIL)
    if plan is None:
        raise HTTPException(422, "Invalid plan")
    return plan

@app.post("/api/admin/plans/{code}/deactivate")
def api_admin_plan_deactivate(code: str, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        plan=tenancy.update_subscription_plan(
            conn, code, {"is_active": False}, actor=ADMIN_EMAIL)
    if plan is None:
        raise HTTPException(404, "Plan not found")
    return plan

@app.get("/api/admin/companies/{company_id}/subscription-history")
def api_admin_subscription_history(company_id: int, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if tenancy.company_profile(conn, company_id) is None:
            raise HTTPException(404, "Company not found")
        return tenancy.subscription_history(conn, company_id)

@app.get("/api/admin/invoices")
def api_admin_invoices(request: Request, status: str = "",
                       company_id: int = 0):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"invoices": tenancy.list_invoices(
                    conn, status=status or None,
                    company_id=company_id or None),
                "revenue_recorded": tenancy.recorded_revenue(conn),
                "revenue_note": "manual_admin_records_not_electronic_collection"}

@app.post("/api/admin/invoices")
def api_admin_invoice_create(payload: dict, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        invoice=tenancy.create_invoice(conn, payload, actor=ADMIN_EMAIL)
    if invoice is None:
        raise HTTPException(422, "Invalid invoice")
    return invoice

@app.post("/api/admin/invoices/{invoice_id}/payment")
def api_admin_invoice_payment(invoice_id: int, payload: dict, request: Request):
    """Record a manual payment administratively. No gateway and no
    real financial operation is performed."""
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        invoice=tenancy.update_invoice(
            conn, invoice_id, {**payload, "status": "paid"}, actor=ADMIN_EMAIL)
    if invoice is None:
        raise HTTPException(422, "Invalid payment record")
    return invoice

@app.post("/api/admin/invoices/{invoice_id}/status")
def api_admin_invoice_status(invoice_id: int, payload: dict, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        invoice=tenancy.update_invoice(conn, invoice_id, payload, actor=ADMIN_EMAIL)
    if invoice is None:
        raise HTTPException(422, "Invalid invoice status")
    return invoice

@app.get("/api/company/subscription")
def api_company_subscription(request: Request):
    # Own subscription/invoices only, from the session company id.
    # There is deliberately no company write endpoint here.
    identity=_require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        view=tenancy.company_subscription_view(conn, identity["company_id"])
    if view is None:
        raise HTTPException(404, "Company not found")
    return view

@app.get("/company/subscription", response_class=HTMLResponse)
def company_subscription_page(request: Request):
    identity=session_identity(request)
    if not identity or not identity.get("company_id"):
        return RedirectResponse("/company/login", status_code=303)
    return COMPANY_SUBSCRIPTION_HTML

COMPANY_SUBSCRIPTION_HTML = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>اشتراكي — Saudi Business AI</title>
<style>
body{font-family:Tahoma,Arial,'Noto Sans SC',sans-serif;background:#f4f6fa;color:#172033;margin:0;padding:20px}
.wrap{max-width:900px;margin:auto}.card{background:#fff;border-radius:14px;padding:18px;margin:14px 0;box-shadow:0 2px 10px #0001}
.top{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center}
.tag{display:inline-block;background:#e8f5ee;color:#0b6b4a;border-radius:99px;padding:3px 10px;font-size:12px}
.warn{background:#fff4e5;border:1px solid #f0c36d;border-radius:10px;padding:12px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:8px;border-bottom:1px solid #e5e9f0;text-align:start}
@media(max-width:640px){body{padding:10px}table{font-size:12px}}
</style></head><body><div class="wrap">
<div class="top"><h1 id="title">اشتراكي</h1>
<select id="langSwitch" onchange="setLang(this.value)" aria-label="Language">
<option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select>
<a href="/company/dashboard" id="back">لوحة الشركة</a></div>
<div id="warn"></div><section class="card" id="main">…</section>
<section class="card"><h2 id="invTitle">الفواتير</h2><div id="invoices"></div></section>
<section class="card"><h2 id="payTitle">الدفع والاشتراك</h2><div id="billing">…</div></section>
<section class="card"><h2 id="txTitle">عمليات الدفع</h2><div id="transactions"></div></section>
</div><script>
const I18N={ar:{title:'اشتراكي',back:'لوحة الشركة',inv:'الفواتير',plan:'الباقة',status:'الحالة',started:'البداية',expires:'الانتهاء',used:'طلبات مستقبلة',limit:'الحد المسموح',remaining:'المتبقي',users:'المستخدمون',features:'المزايا',cities:'المدن المتاحة',specs:'التخصصات المتاحة',soon:'تنبيه: اشتراكك قريب من الانتهاء',expired:'تنبيه: اشتراكك منتهٍ، لن تستقبل طلبات جديدة',none:'لا توجد فواتير',unlimited:'غير محدد',manual:'الفواتير وسجل السداد اليدوي تدار من إدارة المنصة',pay:'الدفع والاشتراك',tx:'عمليات الدفع',nextRenewal:'التجديد القادم',method:'وسيلة الدفع',free:'استخدام العملاء وطلبات الخدمة والاستشارات مجانية، والشركات تدفع اشتراك المنصة فقط',terms:'أوافق على شروط الاشتراك والتجديد',monthly:'شهري',annual:'سنوي',subscribe:'اشترك وادفع بأمان',noPlans:'لا توجد باقات معتمدة متاحة للشراء حالياً',refund:'طلب استرداد',refundReason:'سبب الاسترداد',alerts:'تنبيهات الدفع',pdf:'تحميل PDF',print:'عرض وطباعة',providerStatus:'حالة مزود الدفع',cancelRenewal:'إلغاء التجديد',cancelNote:'يبقى الوصول حتى نهاية الفترة المدفوعة',madaNote:'ملاحظة تشغيلية: يجب تأكيد دعم التجديد التلقائي عبر مدى مع Moyasar لحساب التاجر قبل الإطلاق'},
en:{title:'My Subscription',back:'Company Dashboard',inv:'Invoices',plan:'Plan',status:'Status',started:'Started',expires:'Expires',used:'Requests received',limit:'Allowed limit',remaining:'Remaining',users:'Users',features:'Features',cities:'Available cities',specs:'Available specialties',soon:'Warning: your subscription is expiring soon',expired:'Warning: your subscription has expired; no new requests will arrive',none:'No invoices',unlimited:'Not set',manual:'Invoices and manual payment records are managed by the platform admin',pay:'Payment & Subscription',tx:'Payment Transactions',nextRenewal:'Next renewal',method:'Payment method',free:'Customers, service requests and consultations are free; companies pay platform subscriptions only',terms:'I agree to the subscription and renewal terms',monthly:'Monthly',annual:'Annual',subscribe:'Subscribe & Pay Securely',noPlans:'No approved plans are available to buy yet',refund:'Request Refund',refundReason:'Refund reason',alerts:'Payment alerts',pdf:'Download PDF',print:'View & Print',providerStatus:'Provider status',cancelRenewal:'Cancel renewal',cancelNote:'Access remains until the paid period ends',madaNote:'Operational note: confirm automatic renewal support via mada with Moyasar for the merchant account before launch'},
zh:{title:'我的订阅',back:'企业仪表板',inv:'发票',plan:'套餐',status:'状态',started:'开始',expires:'到期',used:'已接收请求',limit:'允许上限',remaining:'剩余',users:'用户',features:'功能',cities:'可用城市',specs:'可用专业',soon:'提醒：您的订阅即将到期',expired:'提醒：您的订阅已过期，不会收到新请求',none:'暂无发票',unlimited:'未设定',manual:'发票和手动付款记录由平台管理员管理',pay:'付款与订阅',tx:'付款记录',nextRenewal:'下次续订',method:'付款方式',free:'客户、服务请求和咨询免费；企业仅支付平台订阅费',terms:'我同意订阅和续订条款',monthly:'月度',annual:'年度',subscribe:'订阅并安全付款',noPlans:'暂无可购买的已批准套餐',refund:'申请退款',refundReason:'退款原因',alerts:'付款提醒',pdf:'下载 PDF',print:'查看并打印',providerStatus:'服务商状态',cancelRenewal:'取消续订',cancelNote:'访问保留至已付期限结束',madaNote:'运营提示：上线前必须与 Moyasar 确认商户账户的 mada 自动续订支持'}};
let LANG='ar',DATA=null;const $=id=>document.getElementById(id);
const T=k=>(I18N[LANG]||I18N.ar)[k]||k;
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function setLang(l){if(!I18N[l])l='ar';LANG=l;localStorage.setItem('lang',l);
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';
$('langSwitch').value=l;$('title').textContent=T('title');$('back').textContent=T('back');
$('invTitle').textContent=T('inv');$('payTitle').textContent=T('pay');
$('txTitle').textContent=T('tx');render();renderBilling();}
function planName(p){if(!p)return '-';return LANG==='ar'?p.name_ar:LANG==='zh'?(p.name_zh||p.name_en):p.name_en;}
function render(){if(!DATA)return;let d=DATA,p=d.plan||{};
$('warn').innerHTML=d.expired?`<div class="warn">${T('expired')}</div>`:d.expiring_soon?`<div class="warn">${T('soon')}</div>`:'';
$('main').innerHTML=`<p><b>${T('plan')}:</b> ${esc(planName(p))} <span class="tag">${esc(d.subscription_status)}</span></p>
<p>${T('started')}: ${esc(d.started_at||'-')} · ${T('expires')}: ${esc(d.expires_at||'-')}</p>
<p>${T('used')}: ${d.requests_received} / ${T('limit')}: ${d.requests_limit??T('unlimited')} · ${T('remaining')}: ${d.requests_remaining??T('unlimited')}</p>
<p>${T('users')}: ${d.users_count} / ${d.users_limit??T('unlimited')}</p>
<p>${T('features')}: ${esc((p.features||[]).join('، ')||'-')}</p>
<p>${T('cities')}: ${esc((p.allowed_cities||[]).join('، ')||T('unlimited'))}</p>
<p>${T('specs')}: ${esc((p.allowed_specialties||[]).join('، ')||T('unlimited'))}</p>
<p>${T('manual')}</p>`;
$('invoices').innerHTML=d.invoices.length?`<table><tr><th>#</th><th>${T('status')}</th><th></th><th></th></tr>`+
d.invoices.map(i=>`<tr><td>${esc(i.invoice_number)}</td><td>${esc(i.status)}</td><td>${esc(i.amount)} ${esc(i.currency)}</td><td>${esc(i.due_at||i.issued_at||'')}</td></tr>`).join('')+'</table>':T('none');}
let BILLING=null;
function renderBilling(){if(!BILLING)return;let b=BILLING;
let plans=b.available_plans||[];
$('billing').innerHTML=`<p>${T('free')}</p><p>${T('madaNote')}</p>
<p>${T('providerStatus')}: ${esc(b.provider_subscription_status||'-')} · ${T('status')}: ${esc(b.subscription_status||'-')}</p>
${b.auto_renew?`<button onclick="cancelRenewal()">${T('cancelRenewal')}</button> <span>${T('cancelNote')}</span>`:''}
<p>${T('nextRenewal')}: ${esc(b.next_renewal_at||'-')} · ${T('method')}: ${esc(b.payment_method_label||'-')}</p>
${(b.payment_notifications||[]).length?'<p><b>'+T('alerts')+':</b> '+b.payment_notifications.slice(0,5).map(n=>esc(n.kind)).join(' · ')+'</p>':''}
${plans.length?plans.map(p=>`<div style="border:1px solid #e5e9f0;border-radius:10px;padding:12px;margin:8px 0">
<b>${esc(planName(p))}</b> ${Object.entries(p.periods).map(([per,price])=>`<span class="tag">${T(per)}: ${esc(price)} SAR</span>`).join(' ')}
<div style="margin-top:8px"><select id="per-${p.code}">${Object.keys(p.periods).map(per=>`<option value="${per}">${T(per)}</option>`).join('')}</select>
<label><input type="checkbox" id="terms-${p.code}"> ${T('terms')}</label>
<button onclick="checkout('${p.code}')">${T('subscribe')}</button></div></div>`).join(''):T('noPlans')}`;
$('transactions').innerHTML=(b.transactions||[]).length?'<table><tr><th>#</th><th>'+T('status')+'</th><th></th><th></th><th></th></tr>'+
b.transactions.map(t=>`<tr><td>${t.id}</td><td>${esc(t.status)}</td><td>${(t.amount_halalas/100)} ${esc(t.currency)}</td>
<td>${esc(t.plan_code)} · ${T(t.billing_period)||esc(t.billing_period)}</td>
<td>${t.status==='paid'||t.status==='partially_refunded'?`<button onclick="refund(${t.id})">${T('refund')}</button>`:''}</td></tr>`).join('')+'</table>':T('none');
let inv=$('invoices');if(DATA&&DATA.invoices.length){inv.innerHTML='<table><tr><th>#</th><th>'+T('status')+'</th><th></th><th></th></tr>'+
DATA.invoices.map(i=>`<tr><td>${esc(i.invoice_number)}</td><td>${esc(i.status)}</td><td>${esc(i.amount)} ${esc(i.currency)}</td>
<td><a href="/company/invoices/${i.id}?lang=${LANG}">${T('print')}</a> · <a href="/api/company/invoices/${i.id}/pdf?lang=${LANG}">${T('pdf')}</a></td></tr>`).join('')+'</table>';}}
async function checkout(code){let per=$('per-'+code).value;
let r=await fetch('/api/company/checkout',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({plan_code:code,billing_period:per,terms_accepted:$('terms-'+code).checked})});
let d=await r.json().catch(()=>({}));if(r.ok&&d.checkout_url)location.href=d.checkout_url;else alert(d.detail||'error');}
async function cancelRenewal(){let r=await fetch('/api/company/subscription/cancel-renewal',{method:'POST'});if(!r.ok)alert('error');load();}
async function refund(txId){let reason=prompt(T('refundReason'))||'';
let r=await fetch('/api/company/refund-requests',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({transaction_id:txId,reason})});if(!r.ok)alert('error');load();}
async function load(){let r=await fetch('/api/company/subscription');if(r.ok){DATA=await r.json();render();}
let b=await fetch('/api/company/billing');if(b.ok){BILLING=await b.json();renderBilling();}}
setLang(localStorage.getItem('lang')||'ar');load();
</script></body></html>"""


# --- Phase 9: Moyasar payments / subscriptions / invoicing ----------
# Sandbox/local first. Customers are free; companies pay platform
# subscriptions only. Activation only after server-side verification
# (webhook secret_token + provider re-fetch, or return-page re-fetch).
PAYMENT_PROVIDER_OVERRIDE = None

def _payment_provider():
    if PAYMENT_PROVIDER_OVERRIDE is not None:
        return PAYMENT_PROVIDER_OVERRIDE
    return payments.default_provider()

def _payments_ready(conn):
    payments.init_payments(conn)

def _payment_http_error(exc):
    status = 401 if exc.code == "webhook_unauthorized" else 422
    if exc.code in ("provider_unavailable", "provider_not_configured",
                    "provider_plan_not_configured"):
        status = 503
    if exc.code.endswith("_not_found"):
        status = 404
    return HTTPException(status, exc.code)

@app.get("/api/company/billing")
def api_company_billing(request: Request):
    identity = _require_company(request)
    with db() as conn:
        _payments_ready(conn)
        payments.check_expiring_subscriptions(conn)
        view = payments.company_billing_view(conn, identity["company_id"])
    if view is None:
        raise HTTPException(404, "Company not found")
    # Never expose provider secret keys; publishable key only, and
    # only when configured for the selected environment.
    try:
        publishable, _secret = payments.moyasar_keys()
    except payments.PaymentError:
        publishable = ""
    view["publishable_key"] = publishable
    view["payment_environment"] = payments.moyasar_env()
    return view

@app.post("/api/company/checkout")
def api_company_checkout(payload: dict, request: Request):
    identity = _require_company(request)
    if rate_limited(f"checkout:{identity['company_id']}", 20, 3600):
        raise HTTPException(429, "Too many checkout attempts")
    base_url = os.getenv("APP_BASE_URL", str(request.base_url).rstrip("/"))
    try:
        with db() as conn:
            _payments_ready(conn)
            # Amount/currency in the payload are deliberately ignored:
            # price comes from the database on the server.
            result = payments.create_checkout(
                conn, identity["company_id"],
                plan_code=str(payload.get("plan_code") or ""),
                billing_period=str(payload.get("billing_period") or ""),
                terms_accepted=bool(payload.get("terms_accepted")),
                provider=_payment_provider(), base_url=base_url)
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)
    return result

@app.get("/company/checkout/return", response_class=HTMLResponse)
def company_checkout_return(request: Request, session: int = 0):
    identity = session_identity(request)
    if not identity or not identity.get("company_id"):
        return RedirectResponse("/company/login", status_code=303)
    return CHECKOUT_RETURN_HTML.replace("__SESSION__", str(int(session or 0)))

CHECKOUT_RETURN_HTML = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Saudi Business AI</title>
<style>body{font-family:Tahoma,Arial,'Noto Sans SC',sans-serif;background:#f4f6fa;margin:0;padding:24px;color:#172033}
.card{max-width:560px;margin:40px auto;background:#fff;border-radius:16px;padding:26px;box-shadow:0 4px 20px #0001}
a{color:#0b6b4a}@media(max-width:640px){body{padding:10px}}</style></head>
<body><div class="card">
<select id="langSwitch" onchange="setLang(this.value)" aria-label="Language">
<option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select>
<h1 id="title">التحقق من الدفع</h1><p id="msg">…</p>
<p><a href="/company/subscription" id="back">اشتراكي</a></p></div>
<script>
const I18N={ar:{title:'التحقق من الدفع',back:'اشتراكي',checking:'نتحقق من نتيجة الدفع من الخادم…',paid:'تم تأكيد الدفع وتفعيل الاشتراك بنجاح.',failed:'لم ينجح الدفع، ولم يتم تفعيل الاشتراك.',pending:'الدفع قيد المعالجة، سيظهر التفعيل بعد تأكيد مزود الدفع.',error:'تعذر التحقق الآن، حاول لاحقاً من صفحة اشتراكي.'},
en:{title:'Payment Verification',back:'My Subscription',checking:'Verifying the payment result on the server…',paid:'Payment confirmed and subscription activated.',failed:'Payment did not succeed; the subscription was not activated.',pending:'Payment is being processed; activation appears after provider confirmation.',error:'Verification failed for now; try again from My Subscription.'},
zh:{title:'付款验证',back:'我的订阅',checking:'正在服务器端验证付款结果…',paid:'付款已确认，订阅已激活。',failed:'付款未成功，订阅未激活。',pending:'付款处理中，服务商确认后将显示激活。',error:'暂时无法验证，请稍后在我的订阅中重试。'}};
let LANG='ar',STATE='checking';const $=id=>document.getElementById(id);
function setLang(l){if(!I18N[l])l='ar';LANG=l;localStorage.setItem('lang',l);
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';
$('langSwitch').value=l;$('title').textContent=I18N[l].title;$('back').textContent=I18N[l].back;
$('msg').textContent=I18N[l][STATE];}
setLang(localStorage.getItem('lang')||'ar');
fetch('/api/company/checkout/__SESSION__/verify',{method:'POST'})
.then(async r=>{let d=await r.json().catch(()=>({}));
STATE=!r.ok?'error':(d.status==='paid'?'paid':d.status==='failed'?'failed':'pending');setLang(LANG);})
.catch(()=>{STATE='error';setLang(LANG);});
</script></body></html>"""

@app.post("/api/company/checkout/{session_id}/verify")
def api_company_checkout_verify(session_id: int, request: Request):
    identity = _require_company(request)
    try:
        with db() as conn:
            _payments_ready(conn)
            return payments.verify_checkout_session(
                conn, identity["company_id"], session_id,
                _payment_provider())
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)

@app.post("/api/payments/webhook/moyasar")
async def api_moyasar_webhook(request: Request):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid webhook payload")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid webhook payload")
    try:
        with db() as conn:
            _payments_ready(conn)
            return payments.handle_webhook(
                conn, payload, _payment_provider())
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)

@app.post("/api/company/refund-requests")
def api_company_refund_request(payload: dict, request: Request):
    identity = _require_company(request)
    try:
        transaction_id = int(payload.get("transaction_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "transaction_id required")
    amount = payload.get("amount_halalas")
    try:
        with db() as conn:
            _payments_ready(conn)
            return payments.request_refund(
                conn, identity["company_id"], transaction_id,
                amount_halalas=int(amount) if amount else None,
                reason=str(payload.get("reason") or ""))
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)

@app.post("/api/company/subscription/cancel-renewal")
def api_company_cancel_renewal(request: Request):
    identity = _require_company(request)
    try:
        with db() as conn:
            _payments_ready(conn)
            return payments.cancel_renewal(
                conn, identity["company_id"], _payment_provider(),
                actor="company")
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)

@app.get("/api/admin/payments")
def api_admin_payments(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        _payments_ready(conn)
        payments.check_expiring_subscriptions(conn)
        return payments.admin_payments(conn)

@app.post("/api/admin/refunds/{refund_id}/review")
def api_admin_refund_review(refund_id: int, payload: dict, request: Request):
    _require_platform_admin(request)
    try:
        with db() as conn:
            _payments_ready(conn)
            return payments.review_refund(
                conn, refund_id, approve=bool(payload.get("approve")),
                actor=ADMIN_EMAIL, reason=str(payload.get("reason") or ""),
                provider=_payment_provider())
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)

@app.get("/api/admin/payment-settings")
def api_admin_payment_settings(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        _payments_ready(conn)
        return payments.get_settings(conn)

@app.put("/api/admin/payment-settings")
def api_admin_payment_settings_update(payload: dict, request: Request):
    _require_platform_admin(request)
    try:
        with db() as conn:
            _payments_ready(conn)
            return payments.update_settings(conn, payload, actor=ADMIN_EMAIL)
    except payments.PaymentError as exc:
        raise _payment_http_error(exc)

def _invoice_or_404(conn, invoice_id, company_id=None):
    invoice = payments.invoice_detail(conn, invoice_id,
                                      company_id=company_id)
    if invoice is None:
        raise HTTPException(404, "Invoice not found")
    return invoice

@app.get("/api/company/invoices/{invoice_id}")
def api_company_invoice(invoice_id: int, request: Request):
    identity = _require_company(request)
    with db() as conn:
        _payments_ready(conn)
        return _invoice_or_404(conn, invoice_id, identity["company_id"])

@app.get("/api/company/invoices/{invoice_id}/pdf")
def api_company_invoice_pdf(invoice_id: int, request: Request,
                            lang: str = "ar"):
    identity = _require_company(request)
    with db() as conn:
        _payments_ready(conn)
        invoice = _invoice_or_404(conn, invoice_id, identity["company_id"])
    return Response(payments.invoice_pdf(invoice, lang),
                    media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{invoice["invoice_number"]}.pdf"'})

@app.get("/api/admin/invoices/{invoice_id}/pdf")
def api_admin_invoice_pdf(invoice_id: int, request: Request,
                          lang: str = "ar"):
    _require_platform_admin(request)
    with db() as conn:
        _payments_ready(conn)
        invoice = _invoice_or_404(conn, invoice_id)
    return Response(payments.invoice_pdf(invoice, lang),
                    media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{invoice["invoice_number"]}.pdf"'})

@app.get("/company/invoices/{invoice_id}", response_class=HTMLResponse)
def company_invoice_page(invoice_id: int, request: Request, lang: str = "ar"):
    identity = session_identity(request)
    if not identity or not identity.get("company_id"):
        return RedirectResponse("/company/login", status_code=303)
    with db() as conn:
        _payments_ready(conn)
        invoice = _invoice_or_404(conn, invoice_id, identity["company_id"])
    return _invoice_print_html(invoice, lang)

def _invoice_print_html(invoice, lang):
    labels = {
        "ar": ("فاتورة", "طباعة", "الشركة", "الباقة", "المدة", "قبل الضريبة",
               "الضريبة", "الإجمالي", "الحالة", "طريقة الدفع", "المرجع",
               "ليست فاتورة ضريبية معتمدة من زاتكا ما لم تُهيأ لاحقاً", "rtl"),
        "en": ("Invoice", "Print", "Company", "Plan", "Period", "Subtotal",
               "Tax", "Total", "Status", "Payment method", "Reference",
               "Not a ZATCA tax invoice unless separately configured", "ltr"),
        "zh": ("发票", "打印", "企业", "套餐", "期限", "税前金额",
               "税额", "总计", "状态", "付款方式", "参考号",
               "除非另行配置，否则不是 ZATCA 税务发票", "ltr"),
    }
    t = labels.get(lang, labels["ar"])
    esc = lambda v: str(v if v is not None else "-").replace(
        "&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    rows = [(t[2], invoice.get("buyer_name") or invoice.get("company_name")),
            (t[3], invoice.get("plan_code")),
            (t[4], f"{invoice.get('billing_period') or '-'} "
                   f"({invoice.get('duration_days') or '-'}d)"),
            (t[5], f"{invoice.get('subtotal_amount')} {invoice.get('currency')}"),
            (t[6], f"{invoice.get('tax_amount')} "
                   f"({invoice.get('tax_rate_percent')})"),
            (t[7], f"{invoice.get('amount')} {invoice.get('currency')}"),
            (t[8], invoice.get("status")),
            (t[9], invoice.get("payment_method")),
            (t[10], invoice.get("payment_reference"))]
    body = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>"
                   for k, v in rows)
    return (f'<!doctype html><html lang="{esc(lang)}" dir="{t[12]}">'
            f'<head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(t[0])} {esc(invoice.get("invoice_number"))}</title>'
            f'<style>body{{font-family:Tahoma,Arial,"Noto Sans SC",sans-serif;'
            f'padding:24px;color:#172033}}table{{border-collapse:collapse;'
            f'width:min(640px,100%)}}td,th{{border-bottom:1px solid #ddd;'
            f'padding:10px;text-align:start}}@media print{{button{{display:none}}}}'
            f'@media(max-width:640px){{body{{padding:12px}}}}</style></head>'
            f'<body><h1>{esc(t[0])} {esc(invoice.get("invoice_number"))}</h1>'
            f'<table>{body}</table><p>{esc(t[11])}</p>'
            f'<button onclick="window.print()">{esc(t[1])}</button>'
            f'</body></html>')


@app.get("/api/admin/leads")
def api_admin_leads(request: Request, search: str = "", city: str = "",
                    specialty: str = "", request_type: str = "",
                    priority: str = "", status: str = "",
                    date_from: str = "", date_to: str = ""):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.admin_leads(
            conn, search=search, city=city, specialty=specialty,
            request_type=request_type, priority=priority, status=status,
            date_from=date_from, date_to=date_to)

@app.get("/api/admin/leads/{lead_id}")
def api_admin_lead_detail(lead_id: int, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        lead=tenancy.admin_lead_detail(conn, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    return lead

@app.get("/api/admin/audit-log")
def api_admin_audit_log(request: Request, limit: int = 200):
    _require_platform_admin(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return tenancy.admin_audit_log(conn, limit)

@app.get("/admin", response_class=HTMLResponse)
@app.get("/admin/dashboard", response_class=HTMLResponse)
@app.get("/admin/companies", response_class=HTMLResponse)
def admin_dashboard_page(request: Request):
    identity=session_identity(request)
    if not identity or identity["role"]!="platform_admin":
        return RedirectResponse("/login", status_code=303)
    return ADMIN_DASHBOARD_HTML

ADMIN_DASHBOARD_HTML = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Saudi Business AI</title>
<style>
*{box-sizing:border-box}body{margin:0;font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;background:#f4f6fa;color:#172033}
.wrap{max-width:1180px;margin:0 auto;padding:20px 16px 48px}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.brand{font-size:22px;font-weight:800;color:#0B1F3A}.sub{color:#687386;font-size:13px;margin-top:4px}
.card{background:#fff;border:1px solid #e5e9f0;border-radius:16px;padding:18px;margin-top:16px;box-shadow:0 5px 20px #16213a08}
.card h2{font-size:16px;margin:0 0 12px}
.stats{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}
.stat{background:#f7f9fc;border-radius:11px;padding:13px;text-align:center}
.stat strong{display:block;font-size:21px}.stat span{font-size:11px;color:#687386}
button,.btn{border:0;border-radius:9px;padding:8px 12px;background:#0B1F3A;color:#fff;font:inherit;font-size:12px;cursor:pointer;text-decoration:none;display:inline-block}
button.alt{background:#eaf0f8;color:#183d70}button.danger{background:#b54b16}button.on{background:#10B981}
input,select{border:1px solid #dce2eb;border-radius:9px;padding:9px;font:inherit;font-size:13px;background:#fff}
.filters{display:flex;gap:8px;flex-wrap:wrap}.filters input,.filters select{flex:1;min-width:130px}
.row{border:1px solid #e8ecf2;border-radius:12px;padding:13px;margin-top:10px}
.row.urgent{border-color:#f0b48a;background:#fff8f2}
.head{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:center}
.meta{font-size:12px;color:#596579;margin-top:7px;line-height:1.9;word-break:break-word}
.tag{font-size:11px;padding:4px 9px;border-radius:20px;background:#edf2f8;display:inline-block}
.tag.urgent{background:#ffe3d1;color:#b54b16;font-weight:700}
.actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px;align-items:center}
.empty{color:#8490a2;text-align:center;padding:24px;font-size:13px}
.detail{background:#f7f9fc;border-radius:10px;padding:12px;margin-top:10px;font-size:12px;line-height:1.9;white-space:pre-wrap;word-break:break-word}
.tabs{display:flex;gap:7px;flex-wrap:wrap;margin-top:14px}
@media(max-width:900px){.stats{grid-template-columns:repeat(3,1fr)}}
@media(max-width:520px){.stats{grid-template-columns:repeat(2,1fr)}.wrap{padding:14px 10px 40px}}
</style></head><body><main class="wrap">
<header class="top"><div><div class="brand">◆ Saudi Business AI</div>
<div class="sub" id="subtitle"></div></div>
<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
<select id="langSwitch" onchange="setLang(this.value)" aria-label="Language">
<option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select>
<form method="post" action="/logout" style="margin:0"><button class="alt" id="logoutBtn"></button></form>
</div></header>
<section class="card"><h2 id="statsTitle"></h2><div class="stats" id="stats"></div>
<div class="meta" id="statsDetail"></div></section>
<nav class="tabs" id="tabs"></nav>
<section class="card" id="companiesCard"><h2 id="companiesTitle"></h2>
<div class="actions" id="companyFilters"></div><div id="companies"></div></section>
<section class="card" id="leadsCard"><h2 id="leadsTitle"></h2>
<div class="filters">
<input id="fSearch" oninput="loadLeads()">
<select id="fCity" onchange="loadLeads()"></select>
<select id="fSpecialty" onchange="loadLeads()"></select>
<select id="fType" onchange="loadLeads()"></select>
<select id="fPriority" onchange="loadLeads()"></select>
<select id="fStatus" onchange="loadLeads()"></select>
<input id="fFrom" type="date" onchange="loadLeads()">
<input id="fTo" type="date" onchange="loadLeads()">
</div><div id="leads"></div></section>
<section class="card" id="subsCard"><h2 id="subsTitle"></h2><div id="subs"></div></section>
<section class="card" id="paymentsCard"><h2 id="paymentsTitle"></h2><div id="payments"></div></section>
<section class="card" id="consultFollowupsCard"><h2>متابعة الاستشارات الخاصة</h2><div id="consultFollowups"></div></section>
<section class="card" id="auditCard"><h2 id="auditTitle"></h2><div id="audit"></div></section>
</main><script>
const I18N={
ar:{title:'لوحة إدارة المنصة',logout:'تسجيل الخروج',stats:'إحصائيات المنصة',companies:'إدارة الشركات',leads:'طلبات العملاء',subs:'الاشتراكات والفوترة',audit:'سجل تدقيق العمليات',all:'الكل',pending:'قيد المراجعة',active:'معتمدة ونشطة',rejected:'مرفوضة',suspended:'موقوفة',approve:'اعتماد وتفعيل',suspend:'إيقاف',reject:'رفض',empty:'لا بيانات بعد',search:'بحث بالاسم أو الجوال أو الخدمة',city:'المدينة',specialty:'التخصص',type:'النوع',priority:'الأولوية',status:'الحالة',service:'طلب خدمة',complaint:'شكوى',consultation:'استشارة',details:'التفاصيل',redistribute:'إعادة توزيع',reviewSpecialty:'اختر التخصص المعتمد للمراجعة',consent:'موافقة العميل',scope:'نطاق الموافقة',assignments:'الشركات المسندة',ai:'تحليل الذكاء الاصطناعي',plan:'الباقة',subStatus:'حالة الاشتراك',started:'البداية',expires:'الانتهاء',expired:'منتهية',expiring:'قريبة الانتهاء',saveSub:'حفظ الاشتراك يدوياً',noPayment:'إدارة يدوية فقط — لا دفع ولا بوابة في هذه المرحلة',companiesTotal:'إجمالي الشركات',leadsTotal:'إجمالي الطلبات',distributed:'موزعة',undistributed:'غير موزعة',acceptRate:'معدل القبول',rejectRate:'معدل الرفض',avgResponse:'متوسط الاستجابة (ثانية)',completed:'مكتملة',inProgress:'قيد التنفيذ',bySpecialty:'حسب التخصص',byCity:'حسب المدينة',byPriority:'حسب الأولوية',contact:'التواصل',error:'تعذر تنفيذ الإجراء',urgent:'عاجل',customer:'العميل',phone:'الجوال',request:'الطلب',created:'تاريخ الطلب',assigned:'مسند',accepted:'مقبول',rejectedA:'مرفوض',reason:'السبب',trial:'تجريبية',monthly:'شهرية',annual:'سنوية',cancelled:'ملغاة',expiring_soon:'قريبة الانتهاء',none:'بدون',pendingReview:'بانتظار مراجعة يدوية',billing:'الاشتراكات والفوترة اليدوية',payments:'المدفوعات الإلكترونية',paySuccess:'مدفوعات ناجحة',payFailed:'فاشلة',payPending:'معلقة',payRefunded:'مستردة',renewOk:'تجديدات ناجحة',renewFail:'تجديدات فاشلة',refund:'طلب استرداد',approveRefund:'اعتماد الاسترداد',rejectRefund:'رفض الاسترداد',collected:'المحصلة من مدفوعات ناجحة فقط',plans:'الباقات',invoices:'الفواتير',revenue:'الإيرادات المسجلة يدوياً',revenueNote:'بيانات مسجلة إدارياً وليست تحصيلات إلكترونية',starter:'الأساسية',business:'الأعمال',enterprise:'المؤسسات',paused:'معلّق',activate:'تفعيل',renew:'تجديد',pause:'تعليق',changePlan:'تغيير الباقة',createInvoice:'إنشاء فاتورة',recordPayment:'تسجيل سداد يدوي',amount:'المبلغ',used:'المستخدم',inactive:'غير نشطة',notApproved:'غير معتمدة بعد'},
en:{title:'Platform Admin Dashboard',logout:'Logout',stats:'Platform Statistics',companies:'Company Management',leads:'Customer Requests',subs:'Subscriptions & Billing',audit:'Admin Audit Log',all:'All',pending:'Under Review',active:'Approved & Active',rejected:'Rejected',suspended:'Suspended',approve:'Approve & Activate',suspend:'Suspend',reject:'Reject',empty:'No data yet',search:'Search name, mobile or service',city:'City',specialty:'Specialty',type:'Type',priority:'Priority',status:'Status',service:'Service Request',complaint:'Complaint',consultation:'Consultation',details:'Details',redistribute:'Redistribute',reviewSpecialty:'Choose reviewed specialty',consent:'Customer Consent',scope:'Consent Scope',assignments:'Assigned Companies',ai:'AI Analysis',plan:'Plan',subStatus:'Subscription Status',started:'Started',expires:'Expires',expired:'Expired',expiring:'Expiring Soon',saveSub:'Save Subscription Manually',noPayment:'Manual management only — no payment or gateway in this phase',companiesTotal:'Total Companies',leadsTotal:'Total Requests',distributed:'Distributed',undistributed:'Undistributed',acceptRate:'Acceptance Rate',rejectRate:'Rejection Rate',avgResponse:'Avg Response (sec)',completed:'Completed',inProgress:'In Progress',bySpecialty:'By Specialty',byCity:'By City',byPriority:'By Priority',contact:'Contact',error:'Action failed',urgent:'Urgent',customer:'Customer',phone:'Mobile',request:'Request',created:'Created',assigned:'Assigned',accepted:'Accepted',rejectedA:'Rejected',reason:'Reason',trial:'Trial',monthly:'Monthly',annual:'Annual',cancelled:'Cancelled',expiring_soon:'Expiring Soon',none:'None',pendingReview:'Pending manual review',billing:'Subscriptions & Manual Billing',payments:'Electronic Payments',paySuccess:'Successful payments',payFailed:'Failed',payPending:'Pending',payRefunded:'Refunded',renewOk:'Renewals succeeded',renewFail:'Renewals failed',refund:'Refund request',approveRefund:'Approve refund',rejectRefund:'Reject refund',collected:'Collected from successful payments only',plans:'Plans',invoices:'Invoices',revenue:'Manually Recorded Revenue',revenueNote:'Administrative records, not electronic collection',starter:'Starter',business:'Business',enterprise:'Enterprise',paused:'Paused',activate:'Activate',renew:'Renew',pause:'Pause',changePlan:'Change Plan',createInvoice:'Create Invoice',recordPayment:'Record Manual Payment',amount:'Amount',used:'Used',inactive:'Inactive',notApproved:'Not approved yet'},
zh:{title:'平台管理仪表板',logout:'退出登录',stats:'平台统计',companies:'企业管理',leads:'客户请求',subs:'订阅与账单',audit:'管理审计日志',all:'全部',pending:'审核中',active:'已批准并启用',rejected:'已拒绝',suspended:'已停用',approve:'批准并启用',suspend:'停用',reject:'拒绝',empty:'暂无数据',search:'按姓名、手机或服务搜索',city:'城市',specialty:'专业',type:'类型',priority:'优先级',status:'状态',service:'服务请求',complaint:'投诉',consultation:'咨询',details:'详情',redistribute:'重新分配',reviewSpecialty:'选择审核后的专业',consent:'客户同意',scope:'同意范围',assignments:'已分配企业',ai:'人工智能分析',plan:'套餐',subStatus:'订阅状态',started:'开始',expires:'到期',expired:'已过期',expiring:'即将到期',saveSub:'手动保存订阅',noPayment:'仅手动管理——本阶段无支付或支付网关',companiesTotal:'企业总数',leadsTotal:'请求总数',distributed:'已分配',undistributed:'未分配',acceptRate:'接受率',rejectRate:'拒绝率',avgResponse:'平均响应（秒）',completed:'已完成',inProgress:'进行中',bySpecialty:'按专业',byCity:'按城市',byPriority:'按优先级',contact:'联系方式',error:'操作失败',urgent:'紧急',customer:'客户',phone:'手机',request:'请求',created:'创建时间',assigned:'已分配',accepted:'已接受',rejectedA:'已拒绝',reason:'原因',trial:'试用',monthly:'月度',annual:'年度',cancelled:'已取消',expiring_soon:'即将到期',none:'无',pendingReview:'等待人工审核',billing:'订阅与手动账单',payments:'电子付款',paySuccess:'成功付款',payFailed:'失败',payPending:'待处理',payRefunded:'已退款',renewOk:'续订成功',renewFail:'续订失败',refund:'退款申请',approveRefund:'批准退款',rejectRefund:'拒绝退款',collected:'仅来自成功付款',plans:'套餐',invoices:'发票',revenue:'手动记录收入',revenueNote:'行政记录，并非电子收款',starter:'入门版',business:'商务版',enterprise:'企业版',paused:'已暂停',activate:'启用',renew:'续订',pause:'暂停',changePlan:'更换套餐',createInvoice:'创建发票',recordPayment:'记录手动付款',amount:'金额',used:'已用',inactive:'未启用',notApproved:'尚未批准'}};
const CITIES=['riyadh','jeddah','makkah','madinah','dammam','khobar','dhahran','jubail','abha','khamis-mushait','yanbu','tabuk','hail','qassim','ahsa','taif','jazan','najran','baha','jouf','northern-borders'];
const SPECS=['telecom-networks','technical-support','security-surveillance','automation-smart','maintenance-operations','contracting-infrastructure','billing-admin','other'];
let LANG='ar',DATA=null,LEADS=[],COMPANY_FILTER='',PAYMENTS=null;
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const T=k=>(I18N[LANG]||I18N.ar)[k]||k;
function options(id,label,values){let el=$(id),v=el.value;
el.innerHTML=`<option value="">${T(label)}</option>`+values.map(x=>`<option value="${x}">${T(x)||x}</option>`).join('');
el.value=v;}
function setLang(l){if(!I18N[l])l='ar';LANG=l;localStorage.setItem('lang',l);
document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';
$('langSwitch').value=l;document.title=T('title');$('subtitle').textContent=T('title');
$('logoutBtn').textContent=T('logout');$('statsTitle').textContent=T('stats');
$('companiesTitle').textContent=T('companies');$('leadsTitle').textContent=T('leads');
$('subsTitle').textContent=T('subs');$('auditTitle').textContent=T('audit');
$('paymentsTitle').textContent=T('payments');if(PAYMENTS)renderPayments();
$('fSearch').placeholder=T('search');
options('fCity','city',CITIES);options('fSpecialty','specialty',SPECS);
options('fType','type',['service','complaint','consultation']);
options('fPriority','priority',['High','Normal','Low']);
options('fStatus','status',['New','In Progress','Waiting','Closed','distributed','saved_no_matching_company','pending_manual_review','not_shared_no_consent','private_consultation']);
if(DATA)render();}
async function loadConsultFollowups(){let r=await fetch('/api/admin/consultation-followups');if(!r.ok)return;let d=await r.json();let el=document.getElementById('consultFollowups');if(!el)return;el.innerHTML=d.followups.length?d.followups.map(x=>`<article><strong>#${x.id} · ${esc(x.status)} · email: ${esc(x.email_status)}</strong><p>${esc(x.question)}</p><p>${esc(x.reason||'')} · ${esc(x.contact_email||'')}</p><select id="cf-${x.id}">${['new','in_progress','waiting_visitor','resolved','closed'].map(v=>`<option ${v===x.status?'selected':''}>${v}</option>`).join('')}</select> <button onclick="updateConsultFollowup(${x.id})">حفظ الحالة</button></article>`).join(''):'لا طلبات متابعة استشارة.';}
async function updateConsultFollowup(id){await fetch('/api/admin/consultation-followups/'+id,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({status:document.getElementById('cf-'+id).value})});loadConsultFollowups();}
async function load(){loadConsultFollowups();let r=await fetch('/api/admin/dashboard');
if(!r.ok){location.href='/login';return;}DATA=await r.json();
let pr=await fetch('/api/admin/payments');if(pr.ok)PAYMENTS=await pr.json();
await loadLeads(false);render();renderPayments();}
function renderPayments(){if(!PAYMENTS)return;let d=PAYMENTS,s=d.stats;
$('payments').innerHTML=`<div class="meta">${esc((d.mada_renewal_note||{})[LANG]||'')}</div><div class="meta">${T('collected')}: ${s.successful_total_sar} SAR (${T('paySuccess')}: ${s.successful_count})
· ${T('payFailed')}: ${s.failed_count} · ${T('payPending')}: ${s.pending_count} (${s.pending_total_sar} SAR)
· ${T('payRefunded')}: ${s.refunded_total_sar} SAR · ${T('renewOk')}: ${s.renewals_succeeded}
· ${T('renewFail')}: ${s.renewals_failed} · ${T('expiring')}: ${s.expiring_soon.length}</div>`+
(d.transactions.length?d.transactions.map(t=>`<article class="row"><div class="head">
<b>#${t.id} · ${esc(t.company_name)}</b><span class="tag">${esc(t.status)}</span></div>
<div class="meta">${esc(t.plan_code)} · ${esc(t.billing_period)} · ${(t.amount_halalas/100)} ${esc(t.currency)}
· ${esc(t.provider_payment_id||'')} · ${esc(t.created_at)}${t.failure_reason?' · '+esc(t.failure_reason):''}</div></article>`).join('')
:'<div class="empty">'+T('empty')+'</div>')+
(d.refund_requests||[]).filter(r=>r.status==='requested').map(r=>`<article class="row">
<div class="head"><b>${T('refund')||'Refund'} #${r.id} · ${esc(r.company_name)}</b>
<span class="tag">${(r.amount_halalas/100)} SAR</span></div>
<div class="meta">${esc(r.reason||'')}</div>
<div class="actions"><button onclick="reviewRefund(${r.id},true)">${T('approveRefund')}</button>
<button class="danger" onclick="reviewRefund(${r.id},false)">${T('rejectRefund')}</button></div></article>`).join('');}
async function reviewRefund(id,approve){let r=await fetch('/api/admin/refunds/'+id+'/review',
{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({approve})});
if(!r.ok)alert(T('error'));load();}
async function loadLeads(renderAfter=true){let q=new URLSearchParams({search:$('fSearch').value,city:$('fCity').value,specialty:$('fSpecialty').value,request_type:$('fType').value,priority:$('fPriority').value,status:$('fStatus').value,date_from:$('fFrom').value,date_to:$('fTo').value});
let r=await fetch('/api/admin/leads?'+q);if(r.ok)LEADS=await r.json();
if(renderAfter&&DATA)renderLeads();}
function pct(v){return v===null||v===undefined?'-':Math.round(v*100)+'%';}
function render(){let s=DATA.stats;
$('stats').innerHTML=[['companiesTotal',s.companies_total],['leadsTotal',s.leads_total],['distributed',s.leads_distributed],['undistributed',s.leads_undistributed],['acceptRate',pct(s.acceptance_rate)],['rejectRate',pct(s.rejection_rate)],['avgResponse',s.avg_response_seconds??'-'],['completed',s.processing_completed],['inProgress',s.processing_in_progress],['pending',s.companies_by_status.pending||0],['active',s.companies_by_status.active||0],['pendingReview',s.pending_manual_review]]
.map(([k,v])=>`<div class="stat"><strong>${esc(v)}</strong><span>${T(k)}</span></div>`).join('');
$('statsDetail').innerHTML=`${T('bySpecialty')}: ${esc(JSON.stringify(s.leads_by_specialty))}<br>${T('byCity')}: ${esc(JSON.stringify(s.leads_by_city))}<br>${T('byPriority')}: ${esc(JSON.stringify(s.leads_by_priority))}`;
$('companyFilters').innerHTML=['','pending','active','rejected','suspended'].map(x=>
`<button class="${COMPANY_FILTER===x?'on':'alt'}" onclick="filterCompanies('${x}')">${x?T(x):T('all')}</button>`).join('');
renderCompanies();renderLeads();renderSubs();renderAudit();}
function filterCompanies(x){COMPANY_FILTER=x;render();}
function renderCompanies(){let list=DATA.companies.filter(c=>!COMPANY_FILTER||c.status===COMPANY_FILTER);
$('companies').innerHTML=list.length?list.map(c=>`<article class="row">
<div class="head"><b>${esc(c.name)}</b><span class="tag">${T(c.status)}</span></div>
<div class="meta">${T('contact')}: ${esc(c.email||'')} · ${esc(c.phone||'')}<br>
${esc(c.bio||'')}<br>${T('specialty')}: ${esc((c.specialties||[]).join(', '))}<br>
${T('city')}: ${esc((c.cities||[]).join(', '))}<br>
${T('plan')}: ${T(c.subscription_plan||'trial')} · ${T('subStatus')}: ${esc(c.subscription_status)} (${T(c.subscription_state)||c.subscription_state})<br>
${T('started')}: ${esc(c.subscription_started_at||'-')} · ${T('expires')}: ${esc(c.subscription_expires_at||'-')}<br>
${T('assigned')}: ${c.assignment_stats.assigned} · ${T('accepted')}: ${c.assignment_stats.accepted} · ${T('rejectedA')}: ${c.assignment_stats.rejected}</div>
<div class="actions"><button onclick="setStatus(${c.id},'active')">${T('approve')}</button>
<button class="alt" onclick="setStatus(${c.id},'suspended')">${T('suspend')}</button>
<button class="danger" onclick="setStatus(${c.id},'rejected')">${T('reject')}</button></div>
</article>`).join(''):'<div class="empty">'+T('empty')+'</div>';}
function renderLeads(){$('leads').innerHTML=LEADS.length?LEADS.map(x=>{
let urgent=x.priority==='High';
return `<article class="row ${urgent?'urgent':''}">
<div class="head"><b>#${x.id} · ${esc(x.service)}</b>
<span>${urgent?'<span class="tag urgent">⚠ '+T('urgent')+'</span> ':''}
<span class="tag">${esc(x.distribution_status||x.status||'')}</span></span></div>
<div class="meta">${T(x.request_type||'service')} · ${T('specialty')}: ${esc(x.specialty)} · ${T('city')}: ${esc(x.city||'-')} · ${T('priority')}: ${esc(x.priority)} · ${T('created')}: ${esc(x.created_at)}<br>
${T('customer')}: ${esc(x.name)} · ${T('phone')}: ${esc(x.phone)}<br>
${T('consent')}: ${x.consent_given?'✓':'✗'} · ${T('scope')}: ${esc(x.consent_scope)} · ${esc(x.consent_at||'')} · ${esc(x.consent_text_version||'')}<br>
${T('assignments')}: ${(x.assignments||[]).map(a=>esc(a.company_name)+' ['+esc(a.status)+(a.processing_status?' / '+esc(a.processing_status):'')+(a.rejection_reason?' · '+T('reason')+': '+esc(a.rejection_reason):'')+']').join(' · ')||'-'}</div>
<div class="actions"><button class="alt" onclick="toggleLead(${x.id})">${T('details')}</button>
<select id="spec-${x.id}"><option value="">${T('reviewSpecialty')}</option>
${SPECS.filter(s=>s!=='other').map(s=>`<option value="${s}">${s}</option>`).join('')}</select>
<button onclick="redistribute(${x.id})">${T('redistribute')}</button></div>
<div id="lead-${x.id}"></div></article>`;}).join('')
:'<div class="empty">'+T('empty')+'</div>';}
function renderSubs(){let d=DATA.subscriptions;
let rev=(d.revenue_recorded||[]).map(r=>esc(r.total)+' '+esc(r.currency)).join(' · ')||'0';
$('subs').innerHTML=`<div class="meta">${T('billing')} · ${T('noPayment')}<br>
${T('expired')}: ${d.expired.length} · ${T('expiring')}: ${d.expiring_soon.length}<br>
${T('revenue')}: ${rev} — ${T('revenueNote')}</div>
<h3>${T('plans')}</h3>`+d.plans.map(p=>`<article class="row"><div class="head">
<b>${esc(LANG==='ar'?p.name_ar:LANG==='zh'?(p.name_zh||p.name_en):p.name_en)}</b>
<span class="tag">${p.is_active?T('active'):T('inactive')+' · '+T('notApproved')}</span></div>
<div class="meta">${esc(p.code)} · ${T('amount')}: ${p.price_monthly_sar??'-'} / ${p.price_annual_sar??'-'}
· ${T('used')}: ${p.max_requests??'-'} · ${esc((p.features||[]).join(', '))}</div>
<div class="actions"><button class="alt" onclick="togglePlan('${p.code}',${p.is_active?0:1})">${p.is_active?T('suspend'):T('activate')}</button></div></article>`).join('')
+`<h3>${T('subs')}</h3>`+d.companies.map(c=>`<article class="row"><div class="head"><b>${esc(c.name)}</b>
<span class="tag">${T(c.subscription_state)||esc(c.subscription_state)}</span></div>
<div class="meta">${T('plan')}: ${T(c.subscription_plan)||esc(c.subscription_plan)} · ${T('subStatus')}: ${esc(c.subscription_status)} · ${T('used')}: ${c.requests_used??0}<br>
${T('started')}: ${esc(c.subscription_started_at||'-')} · ${T('expires')}: ${esc(c.subscription_expires_at||'-')}</div>
<div class="actions"><select id="plan-${c.id}">${d.plans.map(p=>`<option value="${p.code}" ${p.code===c.subscription_plan?'selected':''}>${T(p.code)||esc(p.code)}</option>`).join('')}</select>
<select id="substatus-${c.id}">${['trial','active','expired','suspended','paused','cancelled'].map(x=>`<option value="${x}" ${x===c.subscription_status?'selected':''}>${T(x)||x}</option>`).join('')}</select>
<input id="expires-${c.id}" type="date" value="${esc((c.subscription_expires_at||'').slice(0,10))}">
<input id="subreason-${c.id}" placeholder="${T('reason')}">
<button onclick="saveSub(${c.id},'update')">${T('saveSub')}</button>
<button class="alt" onclick="saveSub(${c.id},'activate')">${T('activate')}</button>
<button class="alt" onclick="saveSub(${c.id},'renew')">${T('renew')}</button>
<button class="alt" onclick="saveSub(${c.id},'pause')">${T('pause')}</button>
<button class="alt" onclick="saveSub(${c.id},'change_plan')">${T('changePlan')}</button></div>
<div class="actions"><input id="invamount-${c.id}" type="number" min="0" placeholder="${T('amount')}">
<button class="alt" onclick="createInvoice(${c.id})">${T('createInvoice')}</button></div></article>`).join('')
+`<h3>${T('invoices')}</h3>`+((d.invoices||[]).length?d.invoices.map(i=>`<article class="row">
<div class="head"><b>${esc(i.invoice_number)}</b><span class="tag">${esc(i.status)}</span></div>
<div class="meta">${esc(i.company_name||'')} · ${esc(i.amount)} ${esc(i.currency)} · ${esc(i.issued_at)} · ${esc(i.due_at||'')}</div>
${i.status!=='paid'&&i.status!=='cancelled'?`<div class="actions"><input id="paymethod-${i.id}" placeholder="bank_transfer"><input id="payref-${i.id}" placeholder="reference"><button onclick="recordPayment(${i.id})">${T('recordPayment')}</button></div>`:''}
</article>`).join(''):'<div class="empty">'+T('empty')+'</div>');}
async function togglePlan(code,active){let r=await fetch('/api/admin/plans/'+code,
{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({is_active:!!active})});
if(!r.ok)alert(T('error'));load();}
async function createInvoice(companyId){let amount=parseFloat($('invamount-'+companyId).value);
let r=await fetch('/api/admin/invoices',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({company_id:companyId,amount:amount,status:'due'})});
if(!r.ok)alert(T('error'));load();}
async function recordPayment(id){let r=await fetch('/api/admin/invoices/'+id+'/payment',
{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({payment_method:$('paymethod-'+id).value,payment_reference:$('payref-'+id).value})});
if(!r.ok)alert(T('error'));load();}
function renderAudit(){$('audit').innerHTML=DATA.audit_log.length?DATA.audit_log.map(a=>
`<div class="row"><b>${esc(a.action)}</b> · ${esc(a.entity_type)} #${esc(a.entity_id??'')}
<div class="meta">${esc(a.created_at)} · ${esc(a.actor)} · ${esc(a.details||'')}</div></div>`).join('')
:'<div class="empty">'+T('empty')+'</div>';}
async function toggleLead(id){let el=$('lead-'+id);if(el.innerHTML){el.innerHTML='';return;}
let r=await fetch('/api/admin/leads/'+id);if(!r.ok){alert(T('error'));return;}
let x=await r.json();
el.innerHTML=`<div class="detail">${T('request')}: ${esc(x.details||x.service)}
${T('consent')}: ${esc(x.consent_text||'-')}
${T('ai')}: ${esc(JSON.stringify(x.ai_analysis||{},null,2))}</div>`;}
async function setStatus(id,status){let r=await fetch('/api/admin/companies/'+id+'/status',
{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status})});
if(!r.ok)alert(T('error'));load();}
async function redistribute(id){let specialty=$('spec-'+id).value;
let r=await fetch('/api/admin/leads/'+id+'/redistribute',
{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify(specialty?{specialty}:{})});
if(!r.ok)alert(T('error'));load();}
async function saveSub(id,action){let body={action:action||'update',plan:$('plan-'+id).value,status:$('substatus-'+id).value,reason:($('subreason-'+id)||{}).value||''};
let exp=$('expires-'+id).value;if(exp)body.expires_at=exp+'T00:00:00+00:00';
let r=await fetch('/api/admin/companies/'+id+'/subscription',
{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
if(!r.ok)alert(T('error'));load();}
setLang(localStorage.getItem('lang')||'ar');load();
</script></body></html>"""


@app.middleware("http")
async def security_headers(request, call_next):
    # CSRF defense in depth for cookie-authenticated writes: browsers
    # send Origin/Sec-Fetch-Site; reject explicit cross-site writes.
    # The Moyasar webhook is exempt (secret-token authenticated, no cookie).
    if request.method in ("POST","PUT","PATCH","DELETE") and request.cookies.get("session") \
            and not request.url.path.startswith("/api/payments/webhook"):
        origin=request.headers.get("origin","")
        fetch_site=request.headers.get("sec-fetch-site","")
        host=request.headers.get("host","")
        if fetch_site=="cross-site" or (origin and host and not origin.endswith("://"+host)):
            return JSONResponse({"detail":"Cross-site request rejected"}, status_code=403)
    response=await call_next(request)
    # Premium Dark UI: presentation-only injection into HTML pages.
    if "text/html" in response.headers.get("content-type","") and response.status_code < 400 and not request.url.path.startswith("/company/invoices/"):
        body=b"".join([chunk async for chunk in response.body_iterator])
        try:
            identity=session_identity(request) or {}
            role=identity.get("role") or ("company" if identity.get("company_id") else "public")
            html=inject_design(body.decode("utf-8","replace"), role)
            headers=dict(response.headers); headers.pop("content-length",None)
            response=Response(html, status_code=response.status_code, headers=headers,
                              media_type="text/html; charset=utf-8")
        except Exception:
            headers=dict(response.headers); headers.pop("content-length",None)
            response=Response(body, status_code=response.status_code, headers=headers,
                              media_type="text/html; charset=utf-8")
    response.headers.setdefault("X-Content-Type-Options","nosniff")
    response.headers.setdefault("X-Frame-Options","DENY")
    response.headers.setdefault("Referrer-Policy","no-referrer")
    response.headers.setdefault("Content-Security-Policy","frame-ancestors 'none'; base-uri 'self'")
    response.headers.setdefault("Permissions-Policy","camera=(), microphone=(), geolocation=(self)")
    if os.getenv("APP_ENV","").lower()=="production" or request.headers.get("x-forwarded-proto")=="https":
        response.headers.setdefault("Strict-Transport-Security","max-age=31536000; includeSubDomains")
    if request.url.path.startswith(("/dashboard","/login","/company/","/admin/","/api/leads","/api/export","/api/stats","/api/company","/api/admin","/api/payments","/company/invoices")):
        response.headers["Cache-Control"]="no-store"
    return response

# No startup DB init: on serverless, startup is function init, and
# running migrations there timed out Preview (500). Schema init is
# lazy + once-per-process via db()/ensure_db_initialized().


class LeadCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field(min_length=7, max_length=25)
    company: str = Field(default="", max_length=120)
    service: str = Field(min_length=2, max_length=120)
    details: str = Field(default="", max_length=1500)
    city: str = Field(default="", max_length=60)
    consent_given: bool = False  # unchecked by default; never assumed
    consent_language: Literal["ar", "en", "zh"] = "ar"
    request_type: Literal["service", "complaint", "consultation"] = "service"
    target_company_id: int | None = None
    website: str = Field(default="", max_length=200)  # honeypot; humans leave empty

    @field_validator("name","company","service","details","city","website",mode="before")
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
    # Phase 4: city is mandatory for service/complaint requests and
    # must be an approved customer city; consultations stay private.
    consent = bool(payload.consent_given) and payload.request_type != "consultation"
    _identity = session_identity(request)
    customer_id = (_identity["user_id"] if _identity
                   and _identity.get("role") == "customer" else None)
    target_company_id = payload.target_company_id if payload.request_type == "complaint" else None
    with db() as conn:
        tenancy.init_tenancy(conn)
        city_row = tenancy.resolve_customer_city(conn, payload.city)
    if payload.request_type in ("service", "complaint") and city_row is None:
        raise HTTPException(422, "city is required and must be an approved city")
    if payload.city and city_row is None:
        raise HTTPException(422, "city must be an approved city")
    city_slug = city_row["slug"] if city_row else ""
    category, priority = classify(payload.service, payload.details)
    follow_up = make_follow_up(payload.name, payload.service, priority)
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        tenancy.init_tenancy(conn)
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, category, priority, status, follow_up, created_at, city, consent_given, consent_at, consent_text_version, consent_text, request_type, target_company_id, customer_id) VALUES (?, ?, ?, ?, ?, ?, ?, 'New', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (payload.name, payload.phone, payload.company, payload.service, payload.details, category, priority, follow_up, created_at,
             city_slug, 1 if consent else 0,
             created_at if consent else None,
             tenancy.CONSENT_TEXT_VERSION if consent else "",
             tenancy.CONSENT_TEXTS[payload.consent_language] if consent else "",
             payload.request_type, target_company_id, customer_id),
        )
        lead_id = cur.lastrowid
        try:
            analyze_and_store(conn, lead_id, name=payload.name, phone=payload.phone,
                              company=payload.company, service=payload.service, details=payload.details)
        except Exception:
            # Never lose a customer request because analysis failed; the
            # initial keyword classification above stays stored.
            pass
        distribution = {"assigned": [], "reason": "not_distributed"}
        try:
            distribution = tenancy.distribute_lead(conn, lead_id)
        except Exception:
            pass  # distribution failure never loses the request
        _record_platform_event(
            conn, "business_request_created", entity_type="lead",
            entity_id=lead_id,
            summary=f"{payload.request_type} request in {city_slug or 'unspecified city'}; category {category}.",
            payload={"request_type": payload.request_type, "city": city_slug,
                     "category": category, "consent_given": consent},
            idempotency_key=f"business_request_created:{lead_id}", actor="intake")
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    result = row_to_lead(row)
    assigned_count = len(distribution.get("assigned", []))
    result["distribution"] = {"assigned_count": assigned_count,
                              "status": distribution.get("status", ""),
                              "reason": distribution.get("reason", "")}
    # Customer-facing summary after analysis: specialty, type, priority,
    # clear summary, status and sharing consent -- never company ids/names.
    analysis = result.get("ai_analysis") or {}
    extracted = analysis.get("extracted_information") or {}
    summary_text = (extracted.get("problem_description") or payload.details
                    or payload.service or "").strip()[:500]
    result["customer_summary"] = {
        "specialty": result.get("category") or analysis.get("category") or "",
        "request_type": payload.request_type,
        "priority": (analysis.get("urgency") or {}).get("level")
                    or result.get("priority") or "Normal",
        "summary": summary_text,
        "status": result.get("status") or "New",
        "city": city_slug,
        "consent_given": consent,
        "shared": assigned_count > 0,
        "shared_with_count": assigned_count,
        "max_companies": 3,
        "distribution_status": distribution.get("status", ""),
        "distribution_reason": distribution.get("reason", ""),
        "analysis_source": analysis.get("source") or "fallback_keyword",
        "is_ai": bool(analysis.get("is_ai")),
    }
    # Honest customer notice: no promise that a company will respond.
    if payload.request_type == "consultation":
        result["customer_notice"] = "consultation_private"
    elif consent and assigned_count > 0:
        result["customer_notice"] = "shared_with_matching_companies"
    elif consent and distribution.get("reason") == "no_matching_company":
        # Consented, but no suitable company exists yet: saved with
        # platform management, honestly not shared with anyone.
        result["customer_notice"] = "saved_no_matching_company"
    elif consent:
        result["customer_notice"] = "saved_pending_review"
    else:
        result["customer_notice"] = "not_shared_platform_only"
    return result


@app.get("/api/leads")
def list_leads(request: Request):
    identity = require_identity(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if identity["role"] == "platform_admin":
            rows = conn.execute(
                "SELECT l.*, (SELECT COUNT(*) FROM lead_assignments la "
                "WHERE la.lead_id = l.id) AS assigned_count "
                "FROM leads l ORDER BY l.id DESC").fetchall()
        elif identity.get("company_id"):
            # First dashboard view records receipt for own assignments.
            # Receipt/notification is NOT acceptance: status stays 'sent'
            # until the explicit accept/reject action.
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            pending = conn.execute(
                "SELECT lead_id FROM lead_assignments "
                "WHERE company_id = ? AND received_at IS NULL",
                (identity["company_id"],)).fetchall()
            for pending_row in pending:
                tenancy.mark_assignment_received(
                    conn, dict(pending_row)["lead_id"],
                    identity["company_id"], now=stamp)
            return _company_lead_rows(conn, identity["company_id"])
        else:
            rows = []
        leads = [row_to_lead(row) for row in rows]
        if identity["role"] == "platform_admin":
            # Platform admin follows every assignment's response and
            # processing state per company, with timestamps.
            by_lead = {}
            for a in conn.execute(
                    "SELECT la.*, c.name AS company_name "
                    "FROM lead_assignments la "
                    "JOIN companies c ON c.id = la.company_id "
                    "ORDER BY la.lead_id DESC, la.id ASC").fetchall():
                a = dict(a)
                by_lead.setdefault(a["lead_id"], []).append(a)
            for lead in leads:
                lead["assignments"] = by_lead.get(lead["id"], [])
        return leads


@app.get("/api/company/leads/{lead_id}")
def api_company_lead(lead_id: int, request: Request):
    """Open one assigned request; records received_at on first open.
    Another company's request is indistinguishable from missing."""
    identity=_require_company(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not tenancy.mark_assignment_received(conn, lead_id, identity["company_id"]):
            raise HTTPException(404, "Lead not found")
        row=conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        result=row_to_lead(row)
        result["assignment"]=tenancy.assignment_for(conn, lead_id, identity["company_id"])
        result["events"]=tenancy.assignment_events(conn, lead_id, identity["company_id"])
    return result

@app.post("/api/company/leads/{lead_id}/respond")
def api_company_respond(lead_id: int, payload: dict, request: Request):
    """Accept/reject own assignment only, with timestamps."""
    identity=_require_company(request)
    if not isinstance(payload.get("accept"), bool):
        raise HTTPException(422, "accept must be true or false")
    with db() as conn:
        tenancy.init_tenancy(conn)
        assignment=tenancy.assignment_for(conn, lead_id, identity["company_id"])
        if assignment is None:
            raise HTTPException(404, "Lead not found")
        if assignment["status"] != "sent":
            raise HTTPException(409, "Already responded")
        reason=str(payload.get("reason") or "").strip()
        if not payload["accept"] and not reason:
            raise HTTPException(422, "Rejection reason is required")
        tenancy.respond_assignment(conn, lead_id, identity["company_id"],
                                   accept=payload["accept"], reason=reason)
        return tenancy.assignment_for(conn, lead_id, identity["company_id"])

@app.post("/api/admin/leads/{lead_id}/redistribute")
def api_admin_redistribute(lead_id: int, payload: dict, request: Request):
    """Manual redistribution after review (e.g. an "other" request
    assigned a reviewed specialty). Same rules, never duplicates."""
    _require_platform_admin(request)
    specialty=str(payload.get("specialty") or "").strip() or None
    with db() as conn:
        tenancy.init_tenancy(conn)
        result=tenancy.redistribute_lead(conn, lead_id,
                                         reviewed_specialty=specialty)
        if result["reason"] != "lead_not_found":
            tenancy.log_admin_action(
                conn, "lead_redistribute", "lead", lead_id,
                {"specialty": specialty, "reason": result["reason"],
                 "assigned_count": len(result["assigned"])})
    if result["reason"] == "lead_not_found":
        raise HTTPException(404, "Lead not found")
    if result["reason"] == "unknown_specialty":
        raise HTTPException(400, "Unknown or review-only specialty")
    return {"assigned_count": len(result["assigned"]),
            "status": result.get("status", ""),
            "reason": result["reason"], "urgent": bool(result.get("urgent"))}

@app.patch("/api/leads/{lead_id}/status")
def update_status(lead_id: int, payload: StatusUpdate, request: Request):
    identity = require_identity(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not lead_visible(conn, identity, lead_id):
            raise HTTPException(status_code=404, detail="Lead not found")
        cur = conn.execute("UPDATE leads SET status = ? WHERE id = ?", (payload.status, lead_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return row_to_lead(row)


@app.post("/api/leads/{lead_id}/analyze")
def reanalyze_lead(lead_id: int, request: Request):
    """Re-run Smart Lead analysis (auth only). Draft only -- human approval
    is required before any message is sent; nothing is auto-sent."""
    identity = require_identity(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not lead_visible(conn, identity, lead_id):
            raise HTTPException(status_code=404, detail="Lead not found")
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
    identity = require_identity(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if identity["role"] == "platform_admin":
            rows = conn.execute("SELECT id, name, phone, company, service, category, priority, status, created_at FROM leads ORDER BY id DESC").fetchall()
        elif identity.get("company_id"):
            rows = conn.execute(
                "SELECT l.id, l.name, l.phone, l.company, l.service, l.category, l.priority, l.status, l.created_at "
                "FROM leads l JOIN lead_assignments la ON la.lead_id = l.id "
                "WHERE la.company_id = ? ORDER BY l.id DESC",
                (identity["company_id"],)).fetchall()
        else:
            rows = []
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
    identity = require_identity(request)
    if identity["role"] != "platform_admin":
        raise HTTPException(403, "Forbidden")
    return {"total_visits": total_visits()}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    record_visit("/")
    return PUBLIC_HTML
@app.get("/showcase.html", response_class=HTMLResponse)
def showcase():
    path = APP_DIR / "public" / "showcase.html"
    if not path.is_file():
        raise HTTPException(404, "Not Found")
    return HTMLResponse(path.read_text(encoding="utf-8"))
@app.get("/dashboard", response_class=HTMLResponse)
def company_dashboard(request: Request):
    if not logged_in(request): return RedirectResponse("/login", status_code=303)
    identity=session_identity(request)
    if identity and identity.get("company_id"):
        return RedirectResponse("/company/dashboard", status_code=303)
    return DASHBOARD_HTML


HTML = r'''<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><rect width=%22100%22 height=%22100%22 rx=%2224%22 fill=%22%230B1F3A%22/><path d=%22M25 70 L50 25 L75 70 L62 70 L50 48 L38 70Z%22 fill=%22%2310B981%22/></svg>"><title>Saudi Business AI | لوحة التحكم</title>
<style>
:root{font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;color:#172033;background:#f4f6fa}*{box-sizing:border-box}body{margin:0}.wrap{max-width:1120px;margin:34px auto;padding:0 18px}.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}.brand{font-size:24px;font-weight:800}.sub{color:#687386;margin-top:7px;font-size:13px}@keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-8px)}}@keyframes fade{from{opacity:0;transform:translateY(14px)}to{opacity:1}}.card{animation:fade .6s ease both}.brand{background:linear-gradient(90deg,#0B1F3A,#10B981);-webkit-background-clip:text;color:transparent}.hero{background:linear-gradient(135deg,#102a4c,#10B981);color:#fff;border-radius:20px;padding:28px;margin-top:20px;animation:fade .7s}.hero h1{margin:0 0 8px;font-size:28px}.services{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:16px}.svc{background:#ffffff22;border:1px solid #ffffff33;border-radius:14px;padding:14px;animation:float 4s ease-in-out infinite}.pill{background:#e4f5ed;color:#16764b;padding:8px 12px;border-radius:30px;font-size:12px}.grid{display:grid;grid-template-columns:350px 1fr;gap:18px;margin-top:24px}.card{background:white;border:1px solid #e5e9f0;border-radius:16px;padding:20px;box-shadow:0 5px 20px #16213a08}.card h2{font-size:17px;margin:0 0 16px}label{display:block;font-size:12px;color:#596579;margin:12px 0 6px}input,textarea{width:100%;border:1px solid #dce2eb;border-radius:9px;padding:11px;font:inherit;font-size:13px;background:#fff}textarea{min-height:75px;resize:vertical}button,.btn{border:0;border-radius:9px;padding:11px 14px;background:#0B1F3A;color:white;font:inherit;font-size:13px;cursor:pointer;text-decoration:none;display:inline-block}button:hover,.btn:hover{opacity:.9}.submit{width:100%;margin-top:15px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:15px}.stat{background:#f7f9fc;border-radius:11px;padding:13px}.stat strong{display:block;font-size:22px;margin-bottom:4px}.stat span{font-size:11px;color:#687386}.lead{border:1px solid #e8ecf2;border-radius:12px;padding:13px;margin-top:10px}.leadhead{display:flex;justify-content:space-between;gap:10px;align-items:center}.name{font-weight:700}.meta{font-size:11px;color:#718096;margin-top:7px;line-height:1.8}.tag{font-size:10px;padding:5px 8px;border-radius:20px;background:#edf2f8;display:inline-block}.high{background:#fff0e8;color:#b54b16}.normal{background:#eaf4ff;color:#245d9a}.actions{display:flex;gap:7px;align-items:center;margin-top:10px;flex-wrap:wrap}.actions select{width:auto;border:1px solid #dce2eb;border-radius:8px;padding:7px;font:inherit;font-size:11px}.copy{background:#eaf0f8;color:#183d70}.empty{text-align:center;color:#8490a2;padding:35px 10px;font-size:13px}.note{font-size:11px;color:#8993a2;margin-top:15px;line-height:1.7}.toast{margin-top:10px;color:#16764b;font-size:12px;min-height:18px}@media(max-width:800px){.grid{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}}
</style></head><body><main class="wrap">
<header class="top"><div><div class="brand">◆ Saudi Business AI</div><div class="sub">Intelligent Automation Solutions</div><div class="sub" data-i18n="brandSub">مساعد ذكي لإدارة العملاء ومتابعة الطلبات</div></div><select id="langSwitch" onchange="setLang(this.value)"><option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select><span class="pill" data-i18n="mvp">منصة عاملة · إصدار 0.1</span></header>
<section class="hero"><h1 data-i18n="welcome"></h1><h1 data-i18n="hero">نربط العميل بالشركة… ونسرّع العمل</h1><p data-i18n="heroP">استشارات ذكية، تحليل الاحتياجات التقنية، تقديم طلبات الخدمات والشكاوى، ربطها بالشركات المناسبة بموافقة العميل، ومتابعتها وإدارتها.</p><div class="services"><div class="svc" data-i18n="svcAgents">🤖 استشارات ذكية داخل الموقع</div><div class="svc" data-i18n="svcAuto">⚙️ أتمتة الأعمال</div><div class="svc" data-i18n="svcCust">👥 إدارة العملاء</div><div class="svc" data-i18n="svcReports">📊 ذكاء أعمال من بيانات فعلية</div><div class="svc" data-i18n="svcEng">🏗️ حلول للشركات الهندسية</div><div class="svc" data-i18n="svcIntegrate">🔗 ربط الأنظمة والتطبيقات</div><div class="svc" data-i18n="svcData">🗄️ تخزين وإدارة بيانات العملاء</div><div class="svc" data-i18n="svcCustAuto">🤝 أتمتة إجراءات العميل</div></div></section><section class="grid"><div class="card"><h2 data-i18n="addLead">إضافة طلب عميل جديد</h2><form id="leadForm">
<label data-i18n="name">اسم العميل *</label><input name="name" required minlength="2" placeholder="مثال: أحمد محمد" data-i18n-ph="phName">
<label data-i18n="phone">رقم التواصل *</label><input name="phone" required placeholder="05xxxxxxxx" data-i18n-ph="phPhone">
<label data-i18n="company">الشركة</label><input name="company" placeholder="اسم الشركة (اختياري)" data-i18n-ph="phCompany">
<label data-i18n="service">الخدمة المطلوبة *</label><input name="service" required placeholder="مثال: تمديد ألياف / صيانة شبكة" data-i18n-ph="phService">
<label data-i18n="details">تفاصيل الطلب</label><textarea name="details" placeholder="اكتب وصفاً مختصراً للطلب، وهل يوجد انقطاع أو حالة عاجلة؟" data-i18n-ph="phDetails"></textarea>

<label data-i18n="reqType">نوع الطلب *</label><select id="requestType" name="request_type" required style="width:100%;border:1px solid #dce2eb;border-radius:9px;padding:11px;font:inherit;font-size:13px;background:#fff"><option value="service" data-i18n="reqService">طلب خدمة</option><option value="complaint" data-i18n="reqComplaint">شكوى</option><option value="consultation" data-i18n="reqConsult">استشارة عامة خاصة</option></select>
<label data-i18n="city">المدينة *</label><select id="citySelect" name="city" required style="width:100%;border:1px solid #dce2eb;border-radius:9px;padding:11px;font:inherit;font-size:13px;background:#fff"><option value="" data-i18n="cityPick">اختر المدينة</option><option value="riyadh" data-city="riyadh">الرياض</option><option value="jeddah" data-city="jeddah">جدة</option><option value="makkah" data-city="makkah">مكة</option><option value="madinah" data-city="madinah">المدينة المنورة</option><option value="dammam" data-city="dammam">الدمام</option><option value="khobar" data-city="khobar">الخبر</option><option value="dhahran" data-city="dhahran">الظهران</option><option value="jubail" data-city="jubail">الجبيل</option><option value="abha" data-city="abha">أبها</option><option value="khamis-mushait" data-city="khamis-mushait">خميس مشيط</option><option value="yanbu" data-city="yanbu">ينبع</option><option value="tabuk" data-city="tabuk">تبوك</option><option value="hail" data-city="hail">حائل</option><option value="qassim" data-city="qassim">القصيم</option><option value="ahsa" data-city="ahsa">الأحساء</option><option value="taif" data-city="taif">الطائف</option><option value="jazan" data-city="jazan">جازان</option><option value="najran" data-city="najran">نجران</option><option value="baha" data-city="baha">الباحة</option><option value="jouf" data-city="jouf">الجوف</option><option value="northern-borders" data-city="northern-borders">الحدود الشمالية</option></select>
<div id="consentBox" style="border:1px solid #dce2eb;border-radius:9px;padding:12px;margin-top:14px;background:#f7f9fc"><label style="display:flex;gap:9px;align-items:flex-start;font-size:12px;line-height:1.8;color:#344054;margin:0"><input id="consentCheck" type="checkbox" name="consent_given" style="width:auto;margin-top:4px"><span><b data-i18n="consentTitle">موافقة مشاركة البيانات (اختيارية)</b><br><span data-i18n="consentText">أوافق على مشاركة اسمي ورقم جوالي وتفاصيل طلبي مع الشركات مقدمة الخدمة المناسبة لتخصص الطلب ومدينتي، ليتواصلوا معي بشأن تقديم الخدمة. أفهم أن الخدمة مجانية لي، وأن لي حق طلب حذف بياناتي في أي وقت.</span> <span class="tag">v1</span><br><span data-i18n="consentNote">بدون هذه الموافقة لن يُرسل طلبك لأي شركة، وسيبقى لدى إدارة المنصة فقط.</span></span></label></div>
<p class="note" id="consultNote" style="display:none" data-i18n="consultNote">الاستشارة العامة خاصة: لا تُشارك بياناتها مع الشركات ولا تتحول إلى طلب شركة.</p>
<input name="website" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px" aria-hidden="true"><button class="submit" type="submit" data-i18n="submit">تحليل الطلب وتسجيله</button><div id="summaryBox" style="display:none;border:1px solid #dce2eb;border-radius:9px;padding:12px;margin-top:14px;background:#f7f9fc;font-size:13px;line-height:1.9"></div><div class="toast" id="toast"></div></form>
<p class="note" data-i18n="formNote">يتم تصنيف الطلب وتحديد أولويته وإنشاء مسودة متابعة عربية تلقائياً. لا يتم إرسال أي رسالة للعميل.</p></div>
<div class="card"><div class="leadhead"><h2 data-i18n="leads">طلبات العملاء</h2><a class="btn" href="/api/export.csv" data-i18n="export">تصدير CSV</a></div>
<input id="search" placeholder="ابحث بالاسم أو الخدمة أو الشركة…" data-i18n-ph="phSearch" oninput="load()" style="margin-bottom:12px"><div class="stats"><div class="stat"><strong id="total">—</strong><span data-i18n="total">كل الطلبات</span></div><div class="stat"><strong id="high">—</strong><span data-i18n="high">أولوية عالية</span></div><div class="stat"><strong id="open">—</strong><span data-i18n="open">طلبات مفتوحة</span></div><div class="stat"><strong id="visits">—</strong><span data-i18n="visits">زوار الموقع</span></div></div><div id="leads"><div class="empty" data-i18n="empty">لا توجد طلبات بعد. أضف أول طلب لتجربة النظام.</div></div></div></section>


<section class="card" style="margin-top:18px"><h2>عمليات وكلاء حقيقية، بموافقة بشرية</h2><p>تستقبل المنصة الطلب، تحلله، تحدد المعلومات الناقصة، تجهز نطاق عمل أولياً، تطابق المزودين من بيانات موثقة، ثم تتوقف عند موافقتك قبل أي تنفيذ. كل خطوة مسجلة وقابلة للتتبع.</p><p dir="ltr" lang="en">Real agent operations with human approval: analysis, missing-information detection, preliminary scope, explainable provider matching, then execution only after approval.</p><div class="actions"><a class="btn" href="/agent-workspace">مساحة الوكلاء</a><a class="btn" href="/consultation">استشارة ذكية</a><a class="btn" href="/company/register">تسجيل شركة مزودة</a></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="how">كيف يعمل؟</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how1">1️⃣ العميل يرسل طلبه</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how2">2️⃣ نصنفه تلقائياً</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how3">3️⃣ يصل إلى الشركة جاهزاً</div><div class="svc" style="background:#f7f9fc;color:#172033" data-i18n="how4">4️⃣ تراجع الإدارة الطلب وتتابع حالته</div></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="faq">أسئلة شائعة</h2><p data-i18n="faq1">هل التجربة مجانية؟ نعم أسبوع بدون التزام.</p><p data-i18n="faq2">لمن المنصة؟ للزوار والعملاء مجاناً، وللشركات مقدمة الخدمة بالاشتراك.</p><p data-i18n="faq3">كيف أبدأ؟ ابدأ الاستشارة الذكية أو قدم طلب خدمة من داخل الموقع.</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="plans">خطط الاشتراك للشركات</h2><div class="services"><div class="svc" style="background:#eaf7f0;color:#172033"><b data-i18n="planFreeT">تجربة مجانية</b><br><span data-i18n="planFree1">أسبوع كامل</span><br><span data-i18n="planFree2">بدون التزام</span></div><div class="svc" style="background:#eaf4ff;color:#172033"><b data-i18n="planBasicT">الأساسية</b><br><span data-i18n="planBasic1">149 ريالاً شهرياً أو 1,490 سنوياً</span><br><span data-i18n="planBasic2">50 طلباً · 3 مستخدمين · مدينتان · تخصصان</span></div><div class="svc" style="background:#fff4e5;color:#172033"><b data-i18n="planProT">الأعمال</b><br><span data-i18n="planPro1">349 ريالاً شهرياً أو 3,490 سنوياً</span><br><span data-i18n="planPro2">200 طلب · 10 مستخدمين · 5 مدن · 4 تخصصات</span></div><div class="svc" style="background:#f3e8ff;color:#172033"><b data-i18n="planEntT">المؤسسات</b><br><span data-i18n="planEnt1">799 ريالاً شهرياً أو 7,990 سنوياً</span><br><span data-i18n="planEnt2">1,000 طلب · 25 مستخدماً · كل المملكة والتخصصات</span></div></div><p class="note" data-i18n="plansNote">الخطط معتمدة ومفعلة: الأساسية 149 ريالاً شهرياً، والأعمال 349، والمؤسسات 799؛ السنوي بسعر عشرة أشهر، ولم يحسم شمول ضريبة القيمة المضافة.</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="satH">رضا العميل هو الأهم 💚</h2><p><span data-i18n="satP">عميلنا العزيز، رضاك هدفنا الأول، وملاحظاتك تساعدنا نطوّر خدمتنا. للشكاوى تواصل مباشرة: </span><a href="tel:+966502575887">0502575887</a></p></section><section class="card" style="margin-top:18px"><h2 data-i18n="contact">ابدأ من داخل المنصة</h2><p data-i18n="contactP">الاستشارة الذكية وطلب الحل التقني وطلبات الخدمة تتم داخل الموقع فقط. الواتساب والإيميل للشكاوى والاقتراحات فقط.</p><div class="actions"><a class="btn" href="/consultation">استشارة ذكية داخل الموقع</a><a class="btn" href="#leadForm">طلب حل تقني / خدمة</a><a class="btn" href="/customer/register">حساب عميل ومتابعة الطلبات</a></div><p class="note" data-i18n="founder">المهندس نواف محمد سعد — مؤسس Saudi Business AI</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="privacy">خصوصيتك محفوظة 🔒</h2><p data-i18n="privacyP">بياناتك تستخدم فقط لمتابعة طلبك والتواصل معك، وتُحفظ لدى مزودي الاستضافة وقاعدة البيانات لتشغيل الخدمة، وقد يُحلَّل طلبك عبر مزود ذكاء اصطناعي خارجي (Groq) عند تفعيله، ولا نبيعها أو نشاركها لأغراض تسويقية.</p></section><section class="card" style="margin-top:18px"><h2 data-i18n="rateH">قيّم خدمتنا ⭐</h2><p><span data-i18n="rateP">رأيك يهمنا: شكاوى واقتراحات على رقمي </span><a href="tel:+966502575887">0502575887</a><span data-i18n="rateP2"> أو واتساب.</span></p><div class="actions"><a class="btn" href="https://wa.me/966502575887?text=عندي%20اقتراح" data-i18n="btnSuggest">اقتراح عبر واتساب</a><a class="btn" href="https://wa.me/966502575887?text=عندي%20شكوى" data-i18n="btnComplaint">شكوى عبر واتساب</a><a class="btn" href="mailto:nawafmsm18@gmail.com?subject=شكوى%20أو%20اقتراح">شكوى أو اقتراح عبر الإيميل</a></div></section>
<section class="card" style="margin-top:18px"><h2>مساعد عربي وإنجليزي — متاح الآن</h2><p data-i18n="assistantP">محادثة استشارة خاصة داخل الموقع تجيب عن استفساراتك، وإن تعذرت إجابة موثوقة تنشئ طلب متابعة داخلياً لدى إدارة المنصة دون مشاركته مع الشركات.</p><a class="btn" href="/consultation">اسأل المساعد داخل الموقع</a></section>

<section class="card" style="margin-top:18px"><h2 data-i18n="valueH">أدوات المنصة المتاحة الآن</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033"><b>AI Assistant</b><br><span data-i18n="valAssistantD">متاح الآن: استشارة خاصة داخل الموقع</span></div><a class="svc" href="/automation-studio" style="background:#f7f9fc;color:#172033;text-decoration:none"><b>Automation Studio</b><br><span data-i18n="valStudioD">متاح الآن: قواعد أتمتة محفوظة قابلة للتشغيل على الطلبات</span></a><a class="svc" href="/business-intelligence" style="background:#f7f9fc;color:#172033;text-decoration:none"><b>Business Intelligence</b><br><span data-i18n="valBiD">متاح الآن: مؤشرات ورسوم من بيانات طلباتك الفعلية</span></a><a class="svc" href="/document-intelligence" style="background:#f7f9fc;color:#172033;text-decoration:none"><b>Document Intelligence</b><br><span data-i18n="valDocD">متاح الآن: تحليل نص أو ملف نصي أو PDF وحفظه خاصاً</span></a><a class="svc" href="/developer-portal" style="background:#f7f9fc;color:#172033;text-decoration:none"><b>Developer Portal</b><br><span data-i18n="valDevD">متاح الآن: مفاتيح واجهة برمجية وتوثيق ونقطة اختبار</span></a><div class="svc" style="background:#f7f9fc;color:#172033"><b>Client Portal</b><br><span data-i18n="valClientD">متاح الآن: حساب عميل ومتابعة الطلبات</span></div></div></section>

</main><script>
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
async function respondLead(id,accept){let body={accept};if(!accept){let reason=prompt('سبب الرفض (إلزامي)');if(!reason||!reason.trim())return;body.reason=reason.trim();}let r=await fetch(`/api/company/leads/${id}/respond`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(r.ok)load();}
async function loadStats(){let el=document.getElementById('visits');if(!el)return;for(let i=0;i<3;i++){try{let r=await fetch('/api/stats');if(r.ok){let s=await r.json();el.textContent=s.total_visits;return;}}catch(e){}await new Promise(res=>setTimeout(res,800*(i+1)));}el.textContent='—';}
async function load(){if(!document.getElementById('leads'))return;loadStats();let r;for(let i=0;i<3;i++){try{r=await fetch('/api/leads');if(r.ok)break;}catch(e){r=null;}await new Promise(res=>setTimeout(res,800*(i+1)));}if(!r||!r.ok)return;let a=await r.json();LEADS=a;let q=($('#search')?.value||'').trim();if(q)a=a.filter(x=>(x.name+x.service+(x.company||'')).includes(q));$('#total').textContent=a.length;$('#high').textContent=a.filter(x=>x.priority==='High').length;$('#open').textContent=a.filter(x=>x.status!=='Closed').length;if(!a.length){$('#leads').innerHTML='<div class="empty">'+T('empty')+'</div>';return;}$('#leads').innerHTML=a.map(x=>`<article class="lead"><div class="leadhead"><span class="name">${esc(x.name)} · ${esc(x.service)}</span><span class="tag ${x.priority==='High'?'high':'normal'}">${x.priority==='High'?T('high'):T('normal')}</span>${x.alert_priority?'<span class="tag high">⚠ عاجل</span>':''}</div><div class="meta">${esc(x.phone)} · ${esc(x.company||T('noCompany'))}<br>${T('category')}: ${esc(x.category)} · ${T('statusLabel')}: ${esc(x.status)}</div><div class="actions"><select aria-label="${T('changeStatus')}" onchange="setStatus(${x.id},this.value)"><option ${x.status==='New'?'selected':''} value="New">${T('stNew')}</option><option ${x.status==='In Progress'?'selected':''} value="In Progress">${T('stProgress')}</option><option ${x.status==='Waiting'?'selected':''} value="Waiting">${T('stWaiting')}</option><option ${x.status==='Closed'?'selected':''} value="Closed">${T('stClosed')}</option></select><button class="copy" onclick="copyFollowUp(${x.id})">${T('copyDraft')}</button>${x.distribution_status?`<span class="tag">التوزيع: ${{distributed:'موزع على شركات',saved_no_matching_company:'محفوظ — لا توجد شركة مناسبة بعد',pending_manual_review:'بانتظار مراجعة يدوية',not_shared_no_consent:'غير مشارك — بلا موافقة',private_consultation:'استشارة خاصة'}[x.distribution_status]||esc(x.distribution_status)}${x.assigned_count!=null?' ('+x.assigned_count+'/3)':''}</span>`:''}${x.assignment_status==='sent'?`<span class="tag">مستلم — بانتظار القبول أو الرفض</span><button onclick="respondLead(${x.id},true)">قبول الطلب</button><button class="copy" onclick="respondLead(${x.id},false)">رفض</button>`:x.assignment_status?`<span class="tag">${x.assignment_status==='accepted'?'مقبول':'مرفوض'}</span>`:''}${(x.assignments||[]).map(a=>`<span class="tag">${esc(a.company_name)}: ${a.status==='sent'?'بانتظار القبول أو الرفض':a.status==='accepted'?'مقبول':'مرفوض'}${a.processing_status?' · '+esc(a.processing_status):''}${a.rejection_reason?' · '+esc(a.rejection_reason):''}${a.processing_updated_at?' · '+esc(a.processing_updated_at):''}</span>`).join('')}</div>${aiSection(x)}</article>`).join('');}
async function setStatus(id,status){await fetch(`/api/leads/${id}/status`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({status})});load();}
async function copyText(t){try{await navigator.clipboard.writeText(t);alert(T('copied'));}catch(e){alert(t);}}
function syncReqType(){let t=$('#requestType').value;let consult=t==='consultation';$('#citySelect').required=!consult;$('#consentBox').style.display=consult?'none':'';$('#consultNote').style.display=consult?'':'none';if(consult)$('#consentCheck').checked=false;}
$('#requestType').addEventListener('change',syncReqType);syncReqType();
$('#leadForm').addEventListener('submit',async e=>{e.preventDefault();let btn=e.target.querySelector('button[type=submit]');if(btn.disabled)return;btn.disabled=true;try{let data=Object.fromEntries(new FormData(e.target));data.consent_given=$('#consentCheck').checked;data.consent_language=localStorage.getItem('lang')||'ar';let r=await fetch('/api/leads',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});if(!r.ok){$('#toast').textContent=T('toastErr');return;}let out=await r.json();e.target.reset();syncReqType();$('#toast').textContent=T(out.customer_notice==='consultation_private'?'toastConsult':out.customer_notice==='shared_with_matching_companies'?'toastShared':out.customer_notice==='saved_no_matching_company'?'toastNoMatch':out.customer_notice==='saved_pending_review'?'toastPendingReview':'toastNotShared');let cs=out.customer_summary||{};let sb=$('#summaryBox');sb.style.display='';sb.textContent=[T('sumTitle'),T('sumSpecialty')+': '+(cs.specialty||'-'),T('sumType')+': '+T(cs.request_type==='complaint'?'reqComplaint':cs.request_type==='consultation'?'reqConsult':'reqService'),T('sumPriority')+': '+(cs.priority||'-'),T('sumSummary')+': '+(cs.summary||'-'),T('sumStatus')+': '+(cs.status||'-'),T('sumSharing')+': '+(!cs.consent_given?T('sumNotShared'):cs.shared?T('sumShared')+' ('+(cs.shared_with_count||0)+'/'+(cs.max_companies||3)+')':cs.distribution_reason==='no_matching_company'?T('sumNoMatch'):T('sumPendingReview'))].join(' | ');load();}finally{btn.disabled=false;}});load();
const I18N={
ar:{welcome:'',hero:'نربط العميل بالشركة… ونسرّع العمل',home:'الرئيسية',services:'الخدمات',products:'منتجاتنا',projects:'المشاريع',contact:'تواصل معنا',req:'طلباتي',plans:'خطط الاشتراك للشركات',addLead:'إضافة طلب عميل جديد',leads:'طلبات العملاء',name:'اسم العميل *',phone:'رقم التواصل *',company:'الشركة',service:'الخدمة المطلوبة *',details:'تفاصيل الطلب',submit:'تحليل الطلب وتسجيله',consult:'اطلب استشارة مجانية',export:'تصدير CSV',total:'كل الطلبات',high:'أولوية عالية',open:'طلبات مفتوحة',how:'كيف يعمل؟',faq:'أسئلة شائعة',privacy:'خصوصيتك محفوظة 🔒',login:'تسجيل دخول الشركات',brandSub:"مساعد ذكي لإدارة العملاء ومتابعة الطلبات",mvp:"منصة عاملة · إصدار 0.1",heroP:"استشارات ذكية، تحليل الاحتياجات التقنية، تقديم طلبات الخدمات والشكاوى، ربطها بالشركات المناسبة بموافقة العميل، ومتابعتها وإدارتها.",svcAgents:"🤖 استشارات ذكية داخل الموقع",svcAuto:"⚙️ أتمتة الأعمال",svcCust:"👥 إدارة العملاء",svcReports:"📊 ذكاء أعمال من بيانات فعلية",svcEng:"🏗️ حلول للشركات الهندسية",svcIntegrate:"🔗 ربط الأنظمة والتطبيقات",svcData:"🗄️ تخزين وإدارة بيانات العملاء",svcCustAuto:"🤝 أتمتة إجراءات العميل",homeP:"شركة تقنية متخصصة في حلول الذكاء الاصطناعي وأتمتة الأعمال للشركات السعودية: خدماتنا وحلولنا تقلل العمل اليدوي وتسرّع العمليات وتحسّن خدمة العملاء.",srvAuto:"أتمتة العمليات",srvDev:"تطوير الأنظمة",srvApi:"ربط API",productsP:" — وكيل ذكي يستقبل طلبات العملاء ويصنفها ويساعد الإدارة في متابعتها، أول أنظمتنا والقادم أكثر.",projectsP:" يستقبل الطلب، يصنفه حسب النوع والأولوية، يصل للإدارة لمراجعته والتواصل مع العميل. التقنيات: Python، FastAPI، ذكاء اصطناعي، قواعد بيانات.",projectsT:"نظام إدارة طلبات العملاء الذكي:",formNote:"يتم تصنيف الطلب وتحديد أولويته وإنشاء مسودة متابعة عربية تلقائياً. لا يتم إرسال أي رسالة للعميل.",reqP:"طلباتك المسجلة تظهر هنا وفي قائمة الطلبات أعلاه، وتقدر تتابع حالتها أول بأول.",how1:"1️⃣ العميل يرسل طلبه",how2:"2️⃣ نصنفه تلقائياً",how3:"3️⃣ يصل إلى الشركة جاهزاً",how4:"4️⃣ تراجع الإدارة الطلب وتتابع حالته",faq1:"هل التجربة مجانية؟ نعم أسبوع بدون التزام.",faq2:"لمن المنصة؟ للزوار والعملاء مجاناً، وللشركات مقدمة الخدمة بالاشتراك.",faq3:"كيف أبدأ؟ ابدأ الاستشارة الذكية أو قدم طلب خدمة من داخل الموقع.",planFreeT:"تجربة مجانية",planFree1:"أسبوع كامل",planFree2:"بدون التزام",planBasicT:"الأساسية",planBasic1:"149 ريالاً شهرياً أو 1,490 سنوياً",planBasic2:"50 طلباً · 3 مستخدمين · مدينتان · تخصصان",planProT:"الأعمال",planPro1:"349 ريالاً شهرياً أو 3,490 سنوياً",planPro2:"200 طلب · 10 مستخدمين · 5 مدن · 4 تخصصات",planEntT:"المؤسسات",planEnt1:"799 ريالاً شهرياً أو 7,990 سنوياً",planEnt2:"1,000 طلب · 25 مستخدماً · كل المملكة والتخصصات",plansNote:"الخطط معتمدة ومفعلة: الأساسية 149 ريالاً شهرياً، والأعمال 349، والمؤسسات 799؛ السنوي بسعر عشرة أشهر، ولم يحسم شمول ضريبة القيمة المضافة.",satH:"رضا العميل هو الأهم 💚",satP:"عميلنا العزيز، رضاك هدفنا الأول، وملاحظاتك تساعدنا نطوّر خدمتنا. للشكاوى تواصل مباشرة: ",contactP:"الاستشارة وطلب الخدمة داخل الموقع فقط؛ الواتساب والإيميل للشكاوى والاقتراحات فقط.",btnWhats:"واتساب",btnEmail:"الإيميل",btnCall:"اتصال",btnLinked:"لينكدإن",founder:"المهندس نواف محمد سعد — مؤسس Saudi Business AI",privacyP:"بياناتك تستخدم فقط لمتابعة طلبك والتواصل معك، وتُحفظ لدى مزودي الاستضافة وقاعدة البيانات لتشغيل الخدمة، وقد يُحلَّل طلبك عبر مزود ذكاء اصطناعي خارجي (Groq) عند تفعيله، ولا نبيعها أو نشاركها لأغراض تسويقية.",rateH:"قيّم خدمتنا ⭐",rateP:"رأيك يهمنا: شكاوى واقتراحات على رقمي ",rateP2:" أو واتساب.",btnSuggest:"إرسال اقتراح",btnComplaint:"إرسال شكوى",tryH:"جرّب النظام بنفسك",tryP:"أضف طلباً من النموذج وسيظهر تصنيفه ومتابعته في لوحة تحكم الإدارة.",calcNLabel:"طلبات يومياً",calcMLabel:"دقائق لكل طلب يدوياً",calcBtn:"احسب الوقت الموفر",calcSave:"توفر تقريباً",calcHours:"ساعة شهرياً",assistantP:"مساعد عربي وإنجليزي فعلي داخل الموقع يجاوب عن الخدمات والأسعار المعتمدة وطريقة البدء، مع طلب متابعة داخلي عند تعذر إجابة موثوقة.",caseP:"مثال توضيحي: طلبات صيانة تضيع بين المكالمات. الحل المقترح: استقبال وتصنيف ولوحة متابعة للإدارة.",apiP:"بوابة مطورين متاحة الآن بمفاتيح ملخصة وتوثيق ونقطة اختبار مصادقة.",labH:"AI Lab 🧪 المختبر التقني",labNote:"تجارب تقنية ننفذها ونطوّرها باستمرار.",valueH:"أدوات المنصة المتاحة الآن",valAssistantD:"متاح الآن: مساعد عربي وإنجليزي للخدمات والأسعار المعتمدة وطريقة البدء",valStudioD:"متاح الآن: قواعد أتمتة محفوظة قابلة للتشغيل على الطلبات",valBiD:"متاح الآن: مؤشرات ورسوم من بيانات طلباتك الفعلية",valDocD:"متاح الآن: تحليل نص أو ملف نصي أو PDF وحفظه خاصاً",valDevD:"متاح الآن: مفاتيح واجهة برمجية وتوثيق ونقطة اختبار",valClientD:"متاح الآن: حساب عميل ومتابعة الطلبات",commercialH:"إضافات تجارية",blogTag:"مدونة تقنية",skillsH:"مهاراتنا عملياً (تجارب قيد التطوير)",labsP:"مختبر مفتوح لتجاربنا في AI Agents وFDE والأتمتة — واجهتنا التقنية أمام العملاء ومسؤولي التوظيف.",tagReadyLead:"جاهز للتجربة: Smart Lead Management Agent",tagReadySite:"جاهز: الموقع والهوية واللغات الثلاث",tagDevAssistant:"متاح الآن: AI Assistant",tagDevPortal:"متاح الآن: Developer Portal",tagDevClient:"متاح الآن: Client Portal",tagLaterPay:"الخطط معتمدة ومفعلة؛ الدفع الإلكتروني بانتظار اختبار Sandbox",roadmapNote:"وكالة تقنية ومنصة SaaS — للشركات الصغيرة والمتوسطة أولاً، ثم الاتصالات والمقاولات والهندسة.",revH:"نموذج الدخل",revAgency:" رسوم تنفيذ وتخصيص الحلول للشركات.",revSaas:" اشتراكات شهرية أو سنوية للمنتجات.",revNote:"الأسعار المعتمدة 149 و349 و799 ريالاً شهرياً؛ السنوي عشرة أشهر، وضريبة القيمة المضافة غير محسومة.",phName:"مثال: أحمد محمد",phPhone:"05xxxxxxxx",phCompany:"اسم الشركة (اختياري)",phService:"مثال: تمديد ألياف / صيانة شبكة",phDetails:"اكتب وصفاً مختصراً للطلب، وهل يوجد انقطاع أو حالة عاجلة؟",phSearch:"ابحث بالاسم أو الخدمة أو الشركة…",empty:"لا توجد طلبات بعد. أضف أول طلب لتجربة النظام.",normal:"عادي",noCompany:"بدون شركة",category:"التصنيف",statusLabel:"الحالة",changeStatus:"تغيير الحالة",stNew:"جديد",stProgress:"قيد المعالجة",stWaiting:"بانتظار العميل",stClosed:"مغلق",copyDraft:"نسخ مسودة المتابعة",copied:"تم نسخ مسودة المتابعة",toastErr:"تعذر حفظ الطلب. تحقق من البيانات.",toastOk:"تم تحليل الطلب وتسجيله بنجاح."},
en:{welcome:'',hero:'We connect customers to companies and speed up work',home:'Home',services:'Services',products:'Products',projects:'Projects',contact:'Contact',req:'My Requests',plans:'Subscription Plans',addLead:'Add a New Customer Request',leads:'Customer Requests',name:'Customer Name *',phone:'Phone *',company:'Company',service:'Requested Service *',details:'Request Details',submit:'Analyze and Save Request',consult:'Request a Free Consultation',export:'Export CSV',total:'All Requests',high:'High Priority',open:'Open Requests',how:'How It Works',faq:'FAQ',privacy:'Your Privacy Is Protected 🔒',login:'Company Login',brandSub:"Smart assistant for customer management and request follow-up",mvp:"Working platform · Version 0.1",heroP:"Smart consultations, technical-needs analysis, service requests and complaints, routing to suitable companies with customer consent, and request tracking and management.",svcAgents:"🤖 In-site AI consultations",svcAuto:"⚙️ Business Automation",svcCust:"👥 Customer Management",svcReports:"📊 Business intelligence from real data",svcEng:"🏗️ Solutions for Engineering Companies",svcIntegrate:"🔗 Systems and App Integration",svcData:"🗄️ Customer Data Storage and Management",svcCustAuto:"🤝 Customer Process Automation",homeP:"A technology company specializing in AI solutions and business automation for Saudi companies: our services and solutions reduce manual work, speed up operations, and improve customer service.",srvAuto:"Process Automation",srvDev:"Systems Development",srvApi:"API Integration",productsP:" — a smart agent that receives and classifies customer requests and helps the admin follow them up; our first system, with more to come.",projectsP:" Receives the request, classifies it by type and priority, delivers it to the admin for review and customer follow-up. Technologies: Python, FastAPI, AI, databases.",projectsT:"Smart Customer Request Management System:",formNote:"The request is classified, prioritized, and an Arabic follow-up draft is created automatically. No message is sent to the customer.",reqP:"Your registered requests appear here and in the requests list above, and you can track their status as it updates.",how1:"1️⃣ The customer sends the request",how2:"2️⃣ We classify it automatically",how3:"3️⃣ It reaches the company ready",how4:"4️⃣ The admin reviews and follows up",faq1:"Is the trial free? Yes, one week with no commitment.",faq2:"Who is the platform for? Visitors and customers for free, and service-provider companies by subscription.",faq3:"How do I start? Start the smart consultation or submit a service request inside the site.",planFreeT:"Free Trial",planFree1:"One full week",planFree2:"No commitment",planBasicT:"Basic",planBasic1:"SAR 149/month or SAR 1,490/year",planBasic2:"50 requests · 3 users · 2 cities · 2 specialties",planProT:"Business",planPro1:"SAR 349/month or SAR 3,490/year",planPro2:"200 requests · 10 users · 5 cities · 4 specialties",planEntT:"Enterprise",planEnt1:"SAR 799/month or SAR 7,990/year",planEnt2:"1,000 requests · 25 users · all Kingdom and specialties",plansNote:"Approved active plans: Starter SAR 149/month, Business SAR 349, Enterprise SAR 799; annual equals ten monthly payments; VAT treatment is undecided.",satH:"Customer Satisfaction Comes First 💚",satP:"Dear customer, your satisfaction is our first goal, and your feedback helps us improve our service. For complaints, contact us directly: ",contactP:"Consultations and service requests are inside the site only; WhatsApp and email are only for complaints and suggestions.",btnWhats:"WhatsApp",btnEmail:"Email",btnCall:"Call",btnLinked:"LinkedIn",founder:"Eng. Nawaf Mohammed Saad — Founder of Saudi Business AI",privacyP:"Your data is used only to follow up your request and contact you; it is stored with our hosting and database providers to run the service, your request may be analyzed via an external AI provider (Groq) when enabled, and we do not sell it or share it for marketing.",rateH:"Rate Our Service ⭐",rateP:"Your opinion matters: complaints and suggestions on my number ",rateP2:" or WhatsApp.",btnSuggest:"Send a Suggestion",btnComplaint:"Send a Complaint",tryH:"Try the System Yourself",tryP:"Add a request from the form and its classification and follow-up will appear in the admin dashboard.",calcNLabel:"Requests per day",calcMLabel:"Minutes per manual request",calcBtn:"Calculate Time Saved",calcSave:"You save approximately",calcHours:"hours per month",assistantP:"A working Arabic and English in-site assistant for services, approved prices and how to start, with an internal follow-up when a reliable answer is unavailable.",caseP:"Illustrative example: maintenance requests get lost between calls. Proposed solution: intake, classification, and an admin follow-up dashboard.",apiP:"Developer Portal is available now with hashed API keys, documentation, and an authenticated test endpoint.",labH:"AI Lab 🧪 Technology Lab",labNote:"Technical experiments we build and continuously develop.",valueH:"Platform Tools Available Now",valAssistantD:"Available now: Arabic and English assistant for services, approved prices and how to start",valStudioD:"Available now: saved automation rules you can run on requests",valBiD:"Available now: metrics and charts from your actual request data",valDocD:"Available now: analyze text, TXT, or PDF and keep it private",valDevD:"Available now: API keys, documentation, and a test endpoint",valClientD:"Available now: customer account and request tracking",commercialH:"Commercial Additions",blogTag:"Tech Blog",skillsH:"Our Skills in Practice (experiments in development)",labsP:"An open lab for our experiments in AI Agents, FDE, and automation — our technical front for customers and recruiters.",tagReadyLead:"Ready to try: Smart Lead Management Agent",tagReadySite:"Ready: website, identity, and three languages",tagDevAssistant:"Available now: AI Assistant",tagDevPortal:"Available now: Developer Portal",tagDevClient:"Available now: Client Portal",tagLaterPay:"Plans approved and active; electronic payment awaits Sandbox testing",roadmapNote:"A tech agency and SaaS platform — for small and medium companies first, then telecommunications, contracting, and engineering.",revH:"Revenue Model",revAgency:" Implementation and customization fees for company solutions.",revSaas:" Monthly or annual product subscriptions.",revNote:"Approved prices are SAR 149, 349 and 799 monthly; annual is ten months; VAT treatment is undecided.",phName:"e.g. Ahmed Mohammed",phPhone:"05xxxxxxxx",phCompany:"Company name (optional)",phService:"e.g. Fiber installation / Network maintenance",phDetails:"Write a brief description of the request; is there an outage or urgent case?",phSearch:"Search by name, service, or company…",empty:"No requests yet. Add the first request to try the system.",normal:"Normal",noCompany:"No company",category:"Category",statusLabel:"Status",changeStatus:"Change status",stNew:"New",stProgress:"In Progress",stWaiting:"Waiting for Customer",stClosed:"Closed",copyDraft:"Copy Follow-up Draft",copied:"Follow-up draft copied",toastErr:"Could not save the request. Check the data.",toastOk:"Request analyzed and saved successfully."},
zh:{welcome:'',hero:'连接客户与公司，加快工作',home:'首页',services:'服务',products:'我们的产品',projects:'项目',contact:'联系我们',req:'我的请求',plans:'订阅计划',addLead:'添加新客户请求',leads:'客户请求',name:'客户姓名 *',phone:'联系电话 *',company:'公司',service:'所需服务 *',details:'请求详情',submit:'分析并保存请求',consult:'申请免费咨询',export:'导出 CSV',total:'全部请求',high:'高优先级',open:'未关闭请求',how:'如何运作？',faq:'常见问题',privacy:'您的隐私受到保护 🔒',login:'企业登录',brandSub:"用于客户管理和请求跟进的智能助手",mvp:"运行中的平台 · 0.1 版",heroP:"智能咨询、技术需求分析、服务请求和投诉、经客户同意后分配给合适的企业，以及请求跟踪和管理。",svcAgents:"🤖 站内 AI 咨询",svcAuto:"⚙️ 业务自动化",svcCust:"👥 客户管理",svcReports:"📊 基于真实数据的商业智能",svcEng:"🏗️ 工程公司解决方案",svcIntegrate:"🔗 系统与应用集成",svcData:"🗄️ 客户数据存储与管理",svcCustAuto:"🤝 客户流程自动化",homeP:"一家专注于为沙特公司提供 AI 解决方案和业务自动化的科技公司：我们的服务和解决方案可减少手工工作、加快运营并提升客户服务。",srvAuto:"流程自动化",srvDev:"系统开发",srvApi:"API 集成",productsP:" — 一个自动接收、分类并跟进客户请求的智能体；这是我们的第一个系统，未来还会有更多。",projectsP:" 接收请求，按类型和优先级分类，交付给管理员审核并跟进客户。技术：Python、FastAPI、AI、数据库。",projectsT:"智能客户请求管理系统：",formNote:"系统会自动对请求分类、确定优先级并生成阿拉伯语跟进草稿。不会向客户发送任何消息。",reqP:"您已登记的请求会显示在这里和上方的请求列表中，您可以随时跟踪其状态。",how1:"1️⃣ 客户发送请求",how2:"2️⃣ 我们自动分类",how3:"3️⃣ 以就绪状态送达公司",how4:"4️⃣ 管理员审核并跟进",faq1:"试用免费吗？是的，一周且无任何承诺。",faq2:"平台面向谁？访客和客户免费使用，服务提供企业通过订阅使用。",faq3:"如何开始？在站内开始智能咨询或提交服务请求。",planFreeT:"免费试用",planFree1:"整整一周",planFree2:"无承诺",planBasicT:"基础版",planBasic1:"每月149沙特里亚尔或每年1,490里亚尔",planBasic2:"50个请求 · 3名用户 · 2个城市 · 2个专业",planProT:"商务版",planPro1:"每月349沙特里亚尔或每年3,490里亚尔",planPro2:"200个请求 · 10名用户 · 5个城市 · 4个专业",planEntT:"企业版",planEnt1:"每月799沙特里亚尔或每年7,990里亚尔",planEnt2:"1,000个请求 · 25名用户 · 全国和全部专业",plansNote:"已批准并启用的套餐：基础版每月149沙特里亚尔，商务版349，企业版799；年付等于十个月价格，增值税处理尚未决定。",satH:"客户满意最重要 💚",satP:"亲爱的客户，您的满意是我们的首要目标，您的反馈有助于我们改进服务。如有投诉，请直接联系：",contactP:"咨询和服务请求仅在站内进行；WhatsApp 和电子邮件仅用于投诉和建议。",btnWhats:"WhatsApp",btnEmail:"电子邮件",btnCall:"致电",btnLinked:"领英",founder:"工程师 Nawaf Mohammed Saad — Saudi Business AI 创始人",privacyP:"您的数据仅用于跟进您的请求并与您联系；数据存储于我们的托管和数据库服务商处以运行服务，启用时您的请求可能通过外部 AI 服务商（Groq）进行分析，我们不会出售或将其用于营销。",rateH:"评价我们的服务 ⭐",rateP:"您的意见很重要：投诉和建议请拨打我的号码 ",rateP2:" 或通过 WhatsApp。",btnSuggest:"发送建议",btnComplaint:"发送投诉",tryH:"亲自试用系统",tryP:"通过表单添加请求，其分类和跟进情况将显示在管理仪表板中。",calcNLabel:"每日请求数",calcMLabel:"每个手动请求的分钟数",calcBtn:"计算节省的时间",calcSave:"您大约可节省",calcHours:"小时/月",assistantP:"站内私人咨询聊天；无法可靠回答时创建内部跟进。",caseP:"问题：维护请求在通话之间丢失。解决方案：自动接收与分类、跟进仪表板和实时指标与图表。",apiP:"开发者门户现已可用，提供哈希存储的 API 密钥、文档和带身份验证的测试端点。",labH:"AI Lab 🧪 技术实验室",labNote:"我们持续构建和开发的技术实验。",valueH:"现已可用的平台工具",valAssistantD:"现已可用：站内私人咨询",valStudioD:"现已可用：可保存并对请求运行的自动化规则",valBiD:"现已可用：基于实际请求数据的指标与图表",valDocD:"现已可用：分析文本、TXT 或 PDF 并私密保存",valDevD:"现已可用：API 密钥、文档和测试端点",valClientD:"现已可用：客户账户和请求跟踪",commercialH:"商业附加功能",blogTag:"技术博客",skillsH:"我们的实践技能",labsP:"一个开放实验室，展示我们在 AI 智能体、FDE 和自动化方面的实验——我们面向客户和招聘人员的科技窗口。",tagReadyLead:"已就绪：Smart Lead Management Agent",tagReadySite:"已就绪：网站、品牌形象和三种语言",tagDevAssistant:"现已可用：AI Assistant",tagDevPortal:"现已可用：Developer Portal",tagDevClient:"现已可用：Client Portal",tagLaterPay:"套餐已批准并启用；电子支付等待 Sandbox 测试",roadmapNote:"一家科技机构和 SaaS 平台——先服务中小企业，然后扩展到电信、承包和工程领域。",revH:"收入模式",revAgency:" 为公司解决方案收取实施和定制费用。",revSaas:" 产品的月度或年度订阅。",revNote:"已批准价格为每月149、349和799沙特里亚尔；年付为十个月；增值税处理尚未决定。",phName:"例如：Ahmed Mohammed",phPhone:"05xxxxxxxx",phCompany:"公司名称（可选）",phService:"例如：光纤安装 / 网络维护",phDetails:"请简要描述请求；是否有中断或紧急情况？",phSearch:"按姓名、服务或公司搜索…",empty:"暂无请求。添加第一个请求来试用系统。",normal:"普通",noCompany:"无公司",category:"分类",statusLabel:"状态",changeStatus:"更改状态",stNew:"新建",stProgress:"处理中",stWaiting:"等待客户",stClosed:"已关闭",copyDraft:"复制跟进草稿",copied:"跟进草稿已复制",toastErr:"无法保存请求。请检查数据。",toastOk:"请求已成功分析并保存。"}};
Object.assign(I18N.ar,{aiAnalysis:'تحليل الذكاء الاصطناعي',suggestedResponse:'الرد المقترح',urgencyExplanation:'تفسير الأولوية',extractedInfo:'المعلومات المستخرجة',analyzeAgain:'إعادة التحليل',humanApproval:'مسودة فقط — يلزم اعتماد بشري قبل الإرسال، لا يُرسل شيء تلقائياً.',fallbackLabel:'تصنيف احتياطي بالكلمات المفتاحية (ليس ذكاءً اصطناعياً)',visits:'زوار الموقع'});
Object.assign(I18N.en,{aiAnalysis:'AI Analysis',suggestedResponse:'Suggested Response',urgencyExplanation:'Urgency Explanation',extractedInfo:'Extracted Information',analyzeAgain:'Analyze Again',humanApproval:'Draft only — human approval is required before sending; nothing is auto-sent.',fallbackLabel:'Keyword fallback (not AI)',visits:'Site Visits'});
Object.assign(I18N.zh,{aiAnalysis:'AI 分析',suggestedResponse:'建议回复',urgencyExplanation:'紧急程度说明',extractedInfo:'提取的信息',analyzeAgain:'重新分析',humanApproval:'仅为草稿——发送前需要人工批准，不会自动发送。',fallbackLabel:'关键词备用分类（非人工智能）',visits:'网站访问量'});
Object.assign(I18N.ar,{reqType:'نوع الطلب *',reqService:'طلب خدمة',reqComplaint:'شكوى',reqConsult:'استشارة عامة خاصة',city:'المدينة *',cityPick:'اختر المدينة',consentTitle:'موافقة مشاركة البيانات (اختيارية)',consentText:'أوافق على مشاركة اسمي ورقم جوالي وتفاصيل طلبي مع الشركات مقدمة الخدمة المناسبة لتخصص الطلب ومدينتي، ليتواصلوا معي بشأن تقديم الخدمة. أفهم أن الخدمة مجانية لي، وأن لي حق طلب حذف بياناتي في أي وقت.',consentNote:'بدون هذه الموافقة لن يُرسل طلبك لأي شركة، وسيبقى لدى إدارة المنصة فقط.',consultNote:'الاستشارة العامة خاصة: لا تُشارك بياناتها مع الشركات ولا تتحول إلى طلب شركة.',toastShared:'تم تسجيل طلبك، ووافقت على مشاركته مع الشركات المناسبة لتخصصه ومدينتك.',toastNotShared:'تم تسجيل طلبك لدى إدارة المنصة فقط، ولم يُرسل لأي شركة لأنك لم توافق على المشاركة.',toastConsult:'تم تسجيل استشارتك بشكل خاص، ولن تُشارك مع أي شركة.',sumTitle:'ملخص طلبك',sumSpecialty:'التخصص',sumType:'النوع',sumPriority:'الأولوية',sumSummary:'الملخص',sumStatus:'الحالة',sumSharing:'المشاركة',sumShared:'وافقت على المشاركة مع شركات مناسبة',sumNotShared:'لم توافق على المشاركة',toastNoMatch:'تم تسجيل طلبك وحفظه لدى إدارة المنصة، ولا توجد حالياً شركة مناسبة لتخصصه ومدينتك، فلم يُرسل لأي شركة بعد.',toastPendingReview:'تم تسجيل طلبك وحفظه، وهو بانتظار مراجعة إدارة المنصة قبل أي مشاركة.',sumNoMatch:'وافقت على المشاركة، لكن لا توجد شركة مناسبة بعد فحُفظ الطلب دون إرسال',sumPendingReview:'وافقت على المشاركة، والطلب بانتظار المراجعة قبل الإرسال'});
Object.assign(I18N.en,{reqType:'Request Type *',reqService:'Service Request',reqComplaint:'Complaint',reqConsult:'Private General Consultation',city:'City *',cityPick:'Choose your city',consentTitle:'Data Sharing Consent (optional)',consentText:'I agree to share my name, mobile number and request details with service companies matching my request specialty and city, so they can contact me about providing the service. I understand the service is free for me and I may request deletion of my data at any time.',consentNote:'Without this consent your request will not be sent to any company and stays with platform management only.',consultNote:'General consultations are private: their data is not shared with companies and they never become company requests.',toastShared:'Your request is saved, and you agreed to share it with companies matching its specialty and your city.',toastNotShared:'Your request is saved with platform management only and was not sent to any company because you did not consent to sharing.',toastConsult:'Your consultation is saved privately and will not be shared with any company.',sumTitle:'Your request summary',sumSpecialty:'Specialty',sumType:'Type',sumPriority:'Priority',sumSummary:'Summary',sumStatus:'Status',sumSharing:'Sharing',sumShared:'You agreed to share with matching companies',sumNotShared:'You did not agree to sharing',toastNoMatch:'Your request is saved with platform management; no company currently matches its specialty and your city, so it has not been sent to any company yet.',toastPendingReview:'Your request is saved and awaiting platform review before any sharing.',sumNoMatch:'You agreed to share, but no matching company exists yet, so the request is saved unsent',sumPendingReview:'You agreed to share; the request awaits review before sending'});
Object.assign(I18N.zh,{reqType:'请求类型 *',reqService:'服务请求',reqComplaint:'投诉',reqConsult:'私人一般咨询',city:'城市 *',cityPick:'请选择城市',consentTitle:'数据共享同意（可选）',consentText:'我同意将我的姓名、手机号码和请求详情分享给与我的请求专业和城市匹配的服务公司，以便他们就提供服务与我联系。我理解该服务对我免费，并且我可以随时要求删除我的数据。',consentNote:'没有此同意，您的请求不会发送给任何公司，仅由平台管理方保留。',consultNote:'一般咨询是私密的：其数据不会与公司共享，也不会变成公司请求。',toastShared:'您的请求已保存，您已同意将其分享给与专业和城市匹配的公司。',toastNotShared:'您的请求仅保存在平台管理方，未发送给任何公司，因为您未同意共享。',toastConsult:'您的咨询已私密保存，不会与任何公司共享。',sumTitle:'您的请求摘要',sumSpecialty:'专业',sumType:'类型',sumPriority:'优先级',sumSummary:'摘要',sumStatus:'状态',sumSharing:'共享',sumShared:'您已同意与匹配的公司共享',sumNotShared:'您未同意共享',toastNoMatch:'您的请求已保存在平台管理方；目前没有与专业和城市匹配的公司，因此尚未发送给任何公司。',toastPendingReview:'您的请求已保存，正在等待平台审核后共享。',sumNoMatch:'您已同意共享，但尚无匹配公司，请求已保存未发送',sumPendingReview:'您已同意共享；请求等待审核后发送'});
const CITY_LABELS={ar:{},en:{riyadh:'Riyadh',jeddah:'Jeddah',makkah:'Makkah',madinah:'Madinah',dammam:'Dammam',khobar:'Khobar',dhahran:'Dhahran',jubail:'Jubail',abha:'Abha','khamis-mushait':'Khamis Mushait',yanbu:'Yanbu',tabuk:'Tabuk',hail:'Hail',qassim:'Qassim',ahsa:'Al Ahsa',taif:'Taif',jazan:'Jazan',najran:'Najran',baha:'Al Baha',jouf:'Al Jouf','northern-borders':'Northern Borders'},zh:{riyadh:'利雅得',jeddah:'吉达',makkah:'麦加',madinah:'麦地那',dammam:'达曼',khobar:'胡拜尔',dhahran:'宰赫兰',jubail:'朱拜勒',abha:'艾卜哈','khamis-mushait':'海米斯穆谢特',yanbu:'延布',tabuk:'塔布克',hail:'哈伊勒',qassim:'盖西姆',ahsa:'哈萨',taif:'塔伊夫',jazan:'吉赞',najran:'纳季兰',baha:'巴哈',jouf:'焦夫','northern-borders':'北部边境'}};
function T(k){let l=localStorage.getItem('lang')||'ar';return (I18N[l]||I18N.ar)[k]||I18N.ar[k]||k;}
function setLang(l){localStorage.setItem('lang',l);document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';let sw=document.getElementById('langSwitch');if(sw)sw.value=l;let t=I18N[l]||I18N.ar;document.querySelectorAll('[data-i18n]').forEach(e=>{let k=e.getAttribute('data-i18n');if(t[k])e.textContent=t[k];});document.querySelectorAll('[data-i18n-ph]').forEach(e=>{let k=e.getAttribute('data-i18n-ph');if(t[k])e.placeholder=t[k];});document.querySelectorAll('option[data-city]').forEach(o=>{let c=o.getAttribute('data-city');if(!o.dataset.ar)o.dataset.ar=o.textContent;o.textContent=(CITY_LABELS[l]||{})[c]||o.dataset.ar;});if(document.getElementById('leads'))load();}
setLang(localStorage.getItem('lang')||'ar');
</script></body></html>'''

DASHBOARD_HTML = HTML
# Public homepage: company/product info + request form only; no customer list/data.
import re as _re
PUBLIC_HTML = _re.sub(r'<div class="card"><div class="leadhead"><h2[^>]*>طلبات العملاء</h2>.*?</div></section>', '</section>', HTML, flags=_re.S)
PUBLIC_HTML = _re.sub(r'<section class="card" style="margin-top:18px"><h2[^>]*>طلباتي</h2>.*?</section>', '', PUBLIC_HTML, flags=_re.S)

PUBLIC_HTML = PUBLIC_HTML.replace('<title>Saudi Business AI | لوحة التحكم</title>', '<title>Saudi Business AI</title>')
PUBLIC_HTML = PUBLIC_HTML.replace('<span class="pill">', '<a class="btn" href="/login" data-i18n="login">تسجيل دخول الشركات</a><span class="pill">', 1)

# --- Phase 10 gate 1: public policy pages, SEO files, private consultation ---
_POLICY_PAGES = {
 "privacy": {
  "ar": ("سياسة الخصوصية", "نجمع فقط البيانات اللازمة لاستقبال طلبك ومتابعته. لا تُشارك بياناتك مع أي شركة إلا بموافقتك الصريحة المسجلة، ولثلاث شركات مناسبة كحد أقصى، أو مع الشركة المعنية وحدها في الشكوى الموجهة. الاستشارة الخاصة لا تُحوّل إلى طلب شركة ولا تُشارك؛ ولا تُحفظ إلا إذا تعذرت إجابة موثوقة، عندها يُنشأ طلب متابعة داخلي خاص لدى إدارة المنصة. قد يُحلّل طلبك عبر مزود ذكاء اصطناعي خارجي (Groq) عند تفعيله، وتُحفظ البيانات لدى مزودي الاستضافة وقاعدة البيانات لتشغيل الخدمة. لا نبيع بياناتك. يمكنك طلب حذف بياناتك أو تصحيحها أو سحب موافقة المشاركة عبر التواصل معنا، مع الاحتفاظ بالسجلات المالية أو النظامية الواجبة."),
  "en": ("Privacy Policy", "We collect only the data needed to receive and follow up your request. Your data is shared with companies only with your explicit recorded consent, with at most three suitable companies, or only the named company for a directed complaint. Private consultations are never converted into company requests or shared; they are stored only if a reliable answer is unavailable, as a private internal platform follow-up. Your request may be analyzed by an external AI provider (Groq) when enabled, and data is stored with hosting and database providers to run the service. We do not sell your data. You may request deletion, correction, or withdrawal of sharing consent by contacting us, subject to legally required financial or regulatory records."),
  "zh": ("隐私政策", "我们仅收集接收和跟进您的请求所需的数据。只有在您明确同意并记录后，才会与最多三家合适的公司共享您的数据；定向投诉仅与被投诉公司共享。私人咨询绝不会转换为企业请求或被共享。启用时，您的请求可能由外部 AI 服务商 (Groq) 分析，数据存储于托管和数据库服务商处以运行服务。我们不会出售您的数据。您可以联系我们要求删除、更正或撤回共享同意，但法律要求保留的财务或监管记录除外。")},
 "terms": {
  "ar": ("الشروط والأحكام", "استخدام المنصة وطلب الخدمات والاستشارات العامة مجاني للعملاء. الشركات مقدمة الخدمة تدفع اشتراك المنصة فقط؛ لا تستقبل المنصة أموال العملاء نيابة عن الشركات ولا تأخذ عمولة على قيمة خدماتها في هذه المرحلة. المنصة وسيط تقني للاستقبال والتصنيف والتوجيه، وتنفيذ الخدمة واتفاقها مسؤولية العميل والشركة. لا تُباع باقة إلا بعد اعتماد سعرها وحدودها من إدارة المنصة. تحليل الذكاء الاصطناعي مساعد وقد يخطئ، وعند تعذر النموذج يُستخدم تصنيف احتياطي موضح. سياسة الإلغاء والاسترداد تخضع لشروط الاشتراك المعتمدة ومراجعة الإدارة."),
  "en": ("Terms and Conditions", "Platform use, service requests, and general consultations are free for customers. Service-provider companies pay only the platform subscription; the platform does not receive customer money on behalf of companies and takes no commission on service value at this stage. The platform is a technical intermediary for intake, classification, and routing; service delivery and its agreement are the customer and company responsibility. No plan is sold before its price and limits are approved by platform management. AI analysis is assistive and may err; when the model is unavailable a labelled fallback is used. Cancellation and refunds follow the approved subscription terms and management review."),
  "zh": ("条款和条件", "客户使用平台、服务请求和一般咨询均免费。服务提供商企业仅支付平台订阅费；平台不代表企业接收客户资金，现阶段也不收取服务价值佣金。平台是用于接收、分类和路由的技术中介；服务交付及其协议由客户和企业负责。任何套餐在价格和限额经平台管理批准前均不出售。AI 分析仅作辅助，可能出错；模型不可用时会使用明确标注的备用分类。取消和退款遵循已批准的订阅条款和管理审核。")},
 "contact": {
  "ar": ("التواصل والدعم", "الاستشارة وطلبات الخدمة داخل الموقع فقط. الواتساب والبريد الموضحان في الصفحة الرئيسية للشكاوى والاقتراحات فقط، ومنها طلب حذف البيانات أو تصحيحها أو سحب موافقة المشاركة. لا ترسل كلمات مرور أو مفاتيح سرية أو بيانات بطاقة عبر أي قناة تواصل."),
  "en": ("Contact and Support", "Consultations and service requests are inside the site only. WhatsApp and email shown on the homepage are only for complaints and suggestions, including data deletion, correction, or consent withdrawal. Never send passwords, secret keys, or card data through any contact channel."),
  "zh": ("联系与支持", "咨询和服务请求仅在站内进行。主页显示的 WhatsApp 和电子邮件仅用于投诉和建议，包括数据删除、更正或撤回同意。切勿通过任何联系渠道发送密码、密钥或银行卡数据。")},
}

def _policy_page(slug: str, lang: str) -> str:
    import html as _html
    if lang not in ("ar", "en", "zh"): lang = "ar"
    title, body = _POLICY_PAGES[slug][lang]
    direction = "rtl" if lang == "ar" else "ltr"
    return (f'<!doctype html><html lang="{lang}" dir="{direction}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{_html.escape(title)} | Saudi Business AI</title></head>'
            f'<body style="font-family:Tahoma,Arial,sans-serif;max-width:820px;margin:40px auto;padding:0 20px;line-height:1.9">'
            f'<h1>{_html.escape(title)}</h1><p>{_html.escape(body)}</p>'
            f'<p><a href="/">Saudi Business AI</a> · <a href="/privacy?lang={lang}">Privacy</a> · '
            f'<a href="/terms?lang={lang}">Terms</a> · <a href="/contact?lang={lang}">Contact</a></p>'
            f'</body></html>')

@app.get("/privacy", response_class=HTMLResponse)
def privacy_page(lang: str = "ar"): return _policy_page("privacy", lang)
@app.get("/terms", response_class=HTMLResponse)
def terms_page(lang: str = "ar"): return _policy_page("terms", lang)
@app.get("/contact", response_class=HTMLResponse)
def contact_page(lang: str = "ar"): return _policy_page("contact", lang)

@app.get("/robots.txt")
def robots_txt():
    return Response("User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /dashboard\nDisallow: /company/\nDisallow: /customer/\nDisallow: /api/\n",
                    media_type="text/plain")

@app.get("/sitemap.xml")
def sitemap_xml(request: Request):
    base = str(request.base_url).rstrip("/")
    urls = "".join(f"<url><loc>{base}{path}</loc></url>" for path in
                   ("/", "/privacy", "/terms", "/contact", "/company/register", "/company/login", "/customer/register", "/customer/login", "/consultation"))
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                    media_type="application/xml")


# --- Private consultation follow-ups (homepage correction) -------------
# Only an unreliable/unavailable AI answer creates this private internal
# record. It is never a lead, never assigned, and never shown to companies.
def _init_consultation_followups(conn, _cache=True):
    key = getattr(conn, "_schema_key", None)
    if key and key in _CONSULTATION_READY_KEYS:
        return
    conn.execute("""CREATE TABLE IF NOT EXISTS consultation_followups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        language TEXT NOT NULL DEFAULT 'ar', question TEXT NOT NULL,
        answer TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
        is_ai INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new', contact_name TEXT NOT NULL DEFAULT '',
        contact_email TEXT NOT NULL DEFAULT '', customer_id INTEGER,
        email_status TEXT NOT NULL DEFAULT 'not_configured',
        email_error TEXT NOT NULL DEFAULT '')""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_consult_followups_status ON consultation_followups(status, created_at)")
    if key and _cache:
        _CONSULTATION_READY_KEYS.add(key)

def _send_admin_followup_email(followup_id, question, reason, contact_email=""):
    """SMTP notification if configured; returns (status, safe_error).

    Never claims sent unless SMTP accepted it. Local tests monkeypatch
    smtplib.SMTP; production values come only from environment variables.
    """
    host=os.getenv("SMTP_HOST","").strip()
    sender=os.getenv("SMTP_FROM","").strip()
    recipient=(os.getenv("ADMIN_NOTIFICATION_EMAIL","").strip() or ADMIN_EMAIL).strip()
    if not host or not sender or not recipient:
        return "not_configured", "SMTP_HOST, SMTP_FROM and admin recipient are not configured"
    import smtplib
    from email.message import EmailMessage
    msg=EmailMessage()
    msg["Subject"]=f"Saudi Business AI consultation follow-up #{followup_id}"
    msg["From"]=sender; msg["To"]=recipient
    msg.set_content(
        "A private consultation needs platform follow-up.\n"
        f"Follow-up ID: {followup_id}\nReason: {reason or 'unreliable_answer'}\n"
        f"Visitor contact email: {contact_email or 'not provided'}\n\nQuestion:\n{question}\n\n"
        "This consultation is private and must not be shared with companies.")
    try:
        port=int(os.getenv("SMTP_PORT","587"))
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            if os.getenv("SMTP_STARTTLS","true").lower()=="true":
                smtp.starttls()
            username=os.getenv("SMTP_USERNAME","").strip()
            password=os.getenv("SMTP_PASSWORD","")
            if username:
                smtp.login(username, password)
            smtp.send_message(msg)
        return "sent", ""
    except Exception as exc:
        return "failed", type(exc).__name__

def _create_consultation_followup(result, payload, request):
    now=datetime.now(timezone.utc).isoformat(timespec="seconds")
    identity=session_identity(request)
    customer_id=(identity["user_id"] if identity and identity.get("role")=="customer" else None)
    with db() as conn:
        _init_consultation_followups(conn)
        cur=conn.execute(
            "INSERT INTO consultation_followups (created_at,updated_at,language,question,answer,source,is_ai,reason,status,contact_name,contact_email,customer_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (now,now,payload.language,payload.message.strip(),result.get("answer",""),
             result.get("source",""),1 if result.get("is_ai") else 0,
             result.get("reason") or result.get("fallback_reason") or "unreliable_answer",
             "new",payload.contact_name.strip(),payload.contact_email.strip(),customer_id))
        followup_id=cur.lastrowid
    email_status,email_error=_send_admin_followup_email(
        followup_id,payload.message.strip(),result.get("reason") or "unreliable_answer",
        payload.contact_email.strip())
    with db() as conn:
        _init_consultation_followups(conn)
        conn.execute("UPDATE consultation_followups SET email_status=?,email_error=?,updated_at=? WHERE id=?",
                     (email_status,email_error,datetime.now(timezone.utc).isoformat(timespec="seconds"),followup_id))
    return followup_id,email_status

@app.get("/api/admin/consultation-followups")
def api_admin_consultation_followups(request: Request, status: str = ""):
    _require_platform_admin(request)
    with db() as conn:
        _init_consultation_followups(conn)
        if status:
            rows=conn.execute("SELECT * FROM consultation_followups WHERE status=? ORDER BY id DESC LIMIT 200",(status,)).fetchall()
        else:
            rows=conn.execute("SELECT * FROM consultation_followups ORDER BY id DESC LIMIT 200").fetchall()
    return {"followups":[dict(r) for r in rows]}

class ConsultationFollowupUpdate(BaseModel):
    status: Literal["new","in_progress","waiting_visitor","resolved","closed"]

@app.patch("/api/admin/consultation-followups/{followup_id}")
def api_admin_consultation_followup_update(followup_id: int, payload: ConsultationFollowupUpdate, request: Request):
    _require_platform_admin(request)
    now=datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        _init_consultation_followups(conn)
        cur=conn.execute("UPDATE consultation_followups SET status=?,updated_at=? WHERE id=?",
                         (payload.status,now,followup_id))
        if not cur.rowcount:
            raise HTTPException(404,"Follow-up not found")
        row=conn.execute("SELECT * FROM consultation_followups WHERE id=?",(followup_id,)).fetchone()
    return dict(row)

class ConsultationTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1000)

class ConsultationCreate(BaseModel):
    message: str = Field(min_length=1, max_length=1500)
    history: list[ConsultationTurn] = Field(default_factory=list, max_length=12)
    language: Literal["ar", "en", "zh"] = "ar"
    contact_name: str = Field(default="", max_length=120)
    contact_email: str = Field(default="", max_length=200)
    @field_validator("contact_email", mode="before")
    @classmethod
    def _email(cls, v):
        v=v.strip() if isinstance(v,str) else ""
        if v and not re.fullmatch(r"[\w.+-]+@[\w-]+\.[\w.-]+", v):
            raise ValueError("invalid email")
        return v

@app.post("/api/consultation")
def private_consultation(payload: ConsultationCreate, request: Request):
    """Private AI chat. Reliable answers are not stored/shared. Only an
    unreliable/unavailable answer creates a private admin follow-up."""
    if rate_limited(f"consult:{client_ip(request)}", 20, 3600):
        raise HTTPException(429, "Too many requests; please try again later")
    result=answer_consultation(payload.message.strip(), language=payload.language, history=[h.model_dump() for h in payload.history])
    followup_id=None; email_status=None
    if result.get("needs_followup") or not result.get("reliable"):
        followup_id,email_status=_create_consultation_followup(result,payload,request)
    return {"private": True, "stored": followup_id is not None,
            "shared_with_companies": False, "answer": result.get("answer",""),
            "reliable": bool(result.get("reliable")),
            "needs_followup": bool(result.get("needs_followup")),
            "followup_id": followup_id, "followup_status": "new" if followup_id else None,
            "admin_email_status": email_status,
            "source": result.get("source"), "model": result.get("model"),
            "is_ai": result.get("is_ai"), "fallback_reason": result.get("fallback_reason")}

@app.post("/api/consultation/stream")
def private_consultation_stream(payload: ConsultationCreate, request: Request):
    """Progressive chat stream (SSE): thinking event first, then the answer
    in chunks, then final metadata. The model reply itself is a reliability-
    checked JSON object, so chunks are progressive display of the completed
    answer, not raw model tokens. Follow-up/escalation rules are identical
    to /api/consultation."""
    if rate_limited(f"consult:{client_ip(request)}", 20, 3600):
        raise HTTPException(429, "Too many requests; please try again later")
    def events():
        yield "event: thinking\ndata: {}\n\n"
        try:
            result=answer_consultation(payload.message.strip(), language=payload.language,
                                       history=[h.model_dump() for h in payload.history])
        except Exception:
            yield "event: error\ndata: "+json.dumps({"error":"consultation_failed"})+"\n\n"
            return
        followup_id=None; email_status=None
        if result.get("needs_followup") or not result.get("reliable"):
            followup_id,email_status=_create_consultation_followup(result,payload,request)
        answer=result.get("answer","")
        words=answer.split(" ")
        for i in range(0, len(words), 6):
            chunk=" ".join(words[i:i+6]) + (" " if i+6 < len(words) else "")
            yield "event: chunk\ndata: "+json.dumps({"text":chunk}, ensure_ascii=False)+"\n\n"
        meta={"private": True, "stored": followup_id is not None,
              "shared_with_companies": False, "answer": answer,
              "reliable": bool(result.get("reliable")),
              "needs_followup": bool(result.get("needs_followup")),
              "followup_id": followup_id, "followup_status": "new" if followup_id else None,
              "admin_email_status": email_status,
              "source": result.get("source"), "model": result.get("model"),
              "is_ai": result.get("is_ai"), "fallback_reason": result.get("fallback_reason")}
        yield "event: done\ndata: "+json.dumps(meta, ensure_ascii=False)+"\n\n"
    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control":"no-store", "X-Accel-Buffering":"no"})


PUBLIC_HTML = PUBLIC_HTML.replace(
    "</body>",
    '<footer style="text-align:center;padding:24px"><a href="/privacy">سياسة الخصوصية</a> · '
    '<a href="/terms">الشروط والأحكام</a> · <a href="/contact">التواصل والدعم</a> · '
    '<a href="/company/register">تسجيل شركة</a> · '
    '<a href="/customer/register">حساب عميل</a> · '
    '<a href="/consultation">استشارة خاصة</a></footer></body>', 1)

# --- Customer accounts + private consultation UI (Phase 10) ----------
# Customers are free. A customer session can only see its own requests;
# it has no company_id and every company/admin guard rejects it.
_CUSTOMER_I18N = {
 "ar": {"dir":"rtl","register":"إنشاء حساب عميل","login":"دخول العميل","name":"الاسم","email":"البريد الإلكتروني","phone":"رقم الجوال السعودي","password":"كلمة المرور (10 أحرف على الأقل، حرف ورقم)","submit_r":"إنشاء الحساب","submit_l":"دخول","error":"تعذر إتمام العملية، تحقق من البيانات وحاول مرة أخرى","have":"لديك حساب؟ سجل الدخول","none":"ليس لديك حساب؟ أنشئ حساباً","my":"طلباتي","empty":"لا طلبات مرتبطة بحسابك بعد","new":"تقديم طلب خدمة أو شكوى","consult":"استشارة خاصة بالذكاء الاصطناعي","logout":"تسجيل الخروج","free":"حساب العميل وطلبات الخدمة والاستشارات مجانية. الشركات تدفع اشتراك المنصة فقط."},
 "en": {"dir":"ltr","register":"Create Customer Account","login":"Customer Login","name":"Name","email":"Email","phone":"Saudi mobile number","password":"Password (at least 10 characters, letter and digit)","submit_r":"Create Account","submit_l":"Login","error":"Could not complete this, check your details and try again","have":"Already have an account? Login","none":"No account yet? Create one","my":"My Requests","empty":"No requests linked to your account yet","new":"Submit a service request or complaint","consult":"Private AI Consultation","logout":"Logout","free":"Customer accounts, service requests and consultations are free. Companies pay only the platform subscription."},
 "zh": {"dir":"ltr","register":"创建客户账户","login":"客户登录","name":"姓名","email":"电子邮件","phone":"沙特手机号码","password":"密码（至少10个字符，含字母和数字）","submit_r":"创建账户","submit_l":"登录","error":"无法完成，请检查信息后重试","have":"已有账户？登录","none":"还没有账户？创建一个","my":"我的请求","empty":"尚无与您的账户关联的请求","new":"提交服务请求或投诉","consult":"私人 AI 咨询","logout":"退出登录","free":"客户账户、服务请求和咨询均免费。企业仅支付平台订阅费。"},
}

def _customer_page(mode: str, lang: str = "ar", error: bool = False) -> str:
    lang = lang if lang in _CUSTOMER_I18N else "ar"
    t = _CUSTOMER_I18N[lang]
    title = t["register"] if mode == "register" else t["login"]
    fields = ""
    if mode == "register":
        fields += f'<input name="name" placeholder="{t["name"]}" required maxlength="120">'
    fields += f'<input name="email" type="email" placeholder="{t["email"]}" required>'
    if mode == "register":
        fields += f'<input name="phone" placeholder="{t["phone"]}" required>'
    fields += f'<input name="password" type="password" placeholder="{t["password"]}" required>'
    other = (f'<a href="/customer/login?lang={lang}">{t["have"]}</a>' if mode == "register"
             else f'<a href="/customer/register?lang={lang}">{t["none"]}</a>')
    err = f'<p role="alert" style="color:#b91c1c">{t["error"]}</p>' if error else ""
    links = " · ".join(f'<a href="/customer/{mode}?lang={c}">{c.upper()}</a>' for c in ("ar","en","zh"))
    return f"""<!doctype html><html lang="{'zh-CN' if lang=='zh' else lang}" dir="{t['dir']}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | Saudi Business AI</title>
<style>body{{font-family:Tahoma,Arial,'Noto Sans SC',sans-serif;background:#f4f6fa;display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box}}
form{{background:#fff;padding:28px;border-radius:16px;width:min(420px,94vw);box-sizing:border-box}}
input{{width:100%;padding:12px;margin:8px 0;box-sizing:border-box}}button{{width:100%;padding:12px;background:#0B1F3A;color:#fff;border:0;border-radius:8px;cursor:pointer}}</style></head>
<body><form method="post"><p>{links}</p><h2>Saudi Business AI</h2><h3>{title}</h3>
<p>{t['free']}</p>{err}{fields}
<button>{t['submit_r'] if mode=='register' else t['submit_l']}</button>
<p>{other} · <a href="/consultation?lang={lang}">{t['consult']}</a> · <a href="/">Saudi Business AI</a></p>
</form></body></html>"""

def _require_customer(request):
    identity = require_identity(request)
    if identity["role"] != "customer" or not identity.get("user_id"):
        raise HTTPException(403, "Forbidden")
    return identity

@app.get("/customer/register", response_class=HTMLResponse)
def customer_register_page(lang: str = "ar"):
    return _customer_page("register", lang)

@app.post("/customer/register")
def customer_register(request: Request, name: str = Form(...), email: str = Form(...),
                      phone: str = Form(...), password: str = Form(...), lang: str = "ar"):
    if rate_limited(f"customer-register:{client_ip(request)}", 20, 3600):
        return HTMLResponse(_customer_page("register", lang, error=True), status_code=429)
    with db() as conn:
        tenancy.init_tenancy(conn)
        customer_id = tenancy.register_customer(
            conn, name=name, email=email, phone=phone, password=password)
        if customer_id is not None:
            _record_platform_event(
                conn, "customer_registered", entity_type="customer",
                entity_id=customer_id, summary="Customer registered.",
                idempotency_key=f"customer_registered:{customer_id}",
                actor="registration")
    if customer_id is None:
        return HTMLResponse(_customer_page("register", lang, error=True), status_code=400)
    return RedirectResponse(f"/customer/login?lang={lang}&registered=1", status_code=303)

@app.get("/customer/login", response_class=HTMLResponse)
def customer_login_page(lang: str = "ar"):
    return _customer_page("login", lang)

@app.post("/customer/login")
def customer_login(request: Request, email: str = Form(...), password: str = Form(...), lang: str = "ar"):
    if rate_limited(f"customer-login:{client_ip(request)}", 5, 300, record=False):
        return HTMLResponse(_customer_page("login", lang, error=True), status_code=429)
    customer = None
    try:
        with db() as conn:
            tenancy.init_tenancy(conn)
            customer = tenancy.authenticate_customer(conn, email, password)
    except Exception:
        customer = None
    if not customer:
        rate_limited(f"customer-login:{client_ip(request)}", 5, 300)
        return HTMLResponse(_customer_page("login", lang, error=True), status_code=401)
    identity = {"user_id": customer["id"], "company_id": None, "role": "customer"}
    return _set_session_cookie(
        RedirectResponse(f"/customer/requests?lang={lang}", status_code=303), request, identity)

@app.get("/api/customer/requests")
def api_customer_requests(request: Request):
    identity = _require_customer(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"requests": tenancy.customer_requests(conn, identity["user_id"])}

@app.get("/customer/requests", response_class=HTMLResponse)
def customer_requests_page(request: Request, lang: str = "ar"):
    identity = session_identity(request)
    if not identity or identity.get("role") != "customer":
        return RedirectResponse(f"/customer/login?lang={lang}", status_code=303)
    lang = lang if lang in _CUSTOMER_I18N else "ar"
    t = _CUSTOMER_I18N[lang]
    with db() as conn:
        tenancy.init_tenancy(conn)
        rows = tenancy.customer_requests(conn, identity["user_id"])
    import html as _html
    cards = "".join(
        f'<article style="background:#fff;padding:16px;border-radius:12px;margin:12px 0">'
        f'<strong>#{r["id"]} · {_html.escape(str(r["service"]))}</strong>'
        f'<p>{_html.escape(str(r["request_type"]))} · {_html.escape(str(r["city"] or ""))} · '
        f'{_html.escape(str(r["priority"]))} · {_html.escape(str(r["created_at"]))}</p>'
        f'<p>{_html.escape(str(r["distribution_status"] or r["status"]))} · '
        f'{int(r["assigned_count"] or 0)}/3 · accepted {int(r["accepted_count"] or 0)} · '
        f'completed {int(r["completed_count"] or 0)}</p></article>' for r in rows)
    if not cards:
        cards = f"<p>{t['empty']}</p>"
    return f"""<!doctype html><html lang="{'zh-CN' if lang=='zh' else lang}" dir="{t['dir']}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{t['my']} | Saudi Business AI</title></head>
<body style="font-family:Tahoma,Arial,'Noto Sans SC',sans-serif;background:#f4f6fa;margin:0;padding:20px">
<main style="max-width:820px;margin:auto"><h2>{t['my']}</h2><p>{t['free']}</p>
<p><a href="/">{t['new']}</a> · <a href="/consultation?lang={lang}">{t['consult']}</a></p>
{cards}<form method="post" action="/logout"><button>{t['logout']}</button></form>
</main></body></html>"""

_CONSULT_I18N = {
 "ar": {"dir":"rtl","title":"مساعد عربي وإنجليزي داخل الموقع","note":"استشارة عامة مجانية وخاصة داخل الموقع: لا تُشارك مع أي شركة ولا تتحول إلى طلب خدمة. لا تُحفظ إلا إذا تعذرت إجابة موثوقة، عندها يُنشأ طلب متابعة داخلي خاص لدى إدارة المنصة. لتحويلها لطلب، قدم طلب خدمة منفصلاً ووافق صراحة على مشاركة بياناتك.","placeholder":"اكتب سؤالك العام هنا","send":"إرسال الاستشارة","loading":"جارٍ التحليل…","error":"تعذر إتمام الاستشارة، حاول مرة أخرى","source":"مصدر التحليل","fallback":"استخدم البديل الاحتياطي الموسوم لتعذر النموذج","answerTitle":"إجابة المساعد","qServices":"ما الخدمات المتاحة؟","qPrices":"ما الأسعار المعتمدة؟","qStart":"كيف أبدأ؟","namePh":"الاسم (اختياري للمتابعة)","emailPh":"البريد الإلكتروني (اختياري للمتابعة)"},
 "en": {"dir":"ltr","title":"Arabic & English In-Site AI Assistant","note":"A free, private in-site general consultation: never shared with any company and never becomes a service request. It is stored only if a reliable answer is unavailable, as a private internal platform follow-up. To make it a request, submit a separate service request and explicitly consent to sharing.","placeholder":"Write your general question here","send":"Send Consultation","loading":"Analyzing…","error":"Could not complete the consultation, please retry","source":"Analysis source","fallback":"Labelled fallback used because the model was unavailable","answerTitle":"Assistant answer","qServices":"What services are available?","qPrices":"What are the approved prices?","qStart":"How do I start?","namePh":"Name (optional for follow-up)","emailPh":"Email (optional for follow-up)"},
 "zh": {"dir":"ltr","title":"私人 AI 咨询","note":"站内免费私人通用咨询：绝不与任何企业共享，也不会变成服务请求。仅当无法可靠回答时，才会作为平台内部私人跟进保存。如需转为请求，请另行提交服务请求并明确同意共享。","placeholder":"在此写下您的通用问题","send":"发送咨询","loading":"分析中…","error":"无法完成咨询，请重试","source":"分析来源","fallback":"模型不可用，已使用明确标注的备用方案","answerTitle":"助手答复","qServices":"提供哪些服务？","qPrices":"提议价格是多少？","qStart":"如何开始？","namePh":"姓名（可选，用于跟进）","emailPh":"电子邮件（可选，用于跟进）"},
}

@app.get("/consultation", response_class=HTMLResponse)
def consultation_page(lang: str = "ar"):
    lang = lang if lang in _CONSULT_I18N else "ar"
    t = _CONSULT_I18N[lang]
    links = " · ".join(f'<a href="/consultation?lang={c}">{c.upper()}</a>' for c in ("ar","en","zh"))
    extra = {
     "ar": {"welcome":"مرحباً، أنا مساعد Saudi Business AI. اسألني عن الخدمات أو الأسعار المعتمدة أو طريقة البدء أو أي سؤال تقني عام.","thinking":"المساعد يفكر…","you":"أنت","assistant":"المساعد","sendBtn":"إرسال","retry":"إعادة المحاولة","followup":"تعذرت إجابة موثوقة، فأنشأت طلب متابعة داخلياً خاصاً لدى إدارة المنصة","status":"الحالة","email":"إشعار بريد الإدارة","private":"محادثة خاصة: لا تُشارك مع الشركات ولا تتحول تلقائياً إلى طلب خدمة.","contact":"بيانات تواصل اختيارية للمتابعة عند تعذر الإجابة"},
     "en": {"welcome":"Hello, I am the Saudi Business AI assistant. Ask me about services, approved prices, how to start, or a general technical question.","thinking":"Assistant is thinking…","you":"You","assistant":"Assistant","sendBtn":"Send","retry":"Retry","followup":"A reliable answer was unavailable, so a private internal follow-up was created for platform management","status":"Status","email":"Admin email notification","private":"Private chat: never shared with companies and never automatically converted into a service request.","contact":"Optional contact details for follow-up if an answer is unavailable"},
     "zh": {"welcome":"您好，我是 Saudi Business AI 助手。您可以询问服务、提议价格、如何开始，或一般技术问题。","thinking":"助手思考中…","you":"您","assistant":"助手","sendBtn":"发送","retry":"重试","followup":"无法提供可靠答复，已为平台管理方创建私人内部跟进请求","status":"状态","email":"管理方邮件通知","private":"私人对话：绝不与企业共享，也不会自动转为服务请求。","contact":"可选联系方式（无法回答时用于跟进）"},
    }[lang]
    return f"""<!doctype html><html lang="{'zh-CN' if lang=='zh' else lang}" dir="{t['dir']}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{t['title']} | Saudi Business AI</title>
<style>
*{{box-sizing:border-box}}body{{font-family:'IBM Plex Sans Arabic',Tahoma,Arial,'Noto Sans SC',sans-serif;background:#090F1E;color:#F3F6FC;margin:0}}
.chat-shell{{max-width:860px;margin:0 auto;height:100dvh;display:flex;flex-direction:column;background:#0B1428}}
.chat-head{{padding:16px 20px;border-bottom:1px solid #22314D;background:#111827}}
.chat-head h2{{margin:4px 0;color:#F3F6FC}}.chat-head p{{color:#A9BAD2;margin:4px 0;font-size:14px;line-height:1.7}}
.chat-head a{{color:#60A5FA}}
#messages{{flex:1;overflow-y:auto;padding:20px;display:flex;flex-direction:column;gap:14px}}
.msg{{max-width:82%;padding:12px 16px;border-radius:18px;line-height:1.8;white-space:pre-wrap;word-break:break-word}}
.msg .who{{display:block;font-size:12px;opacity:.75;margin-bottom:4px}}
.msg.user{{align-self:flex-end;background:#2563EB;color:#fff;border-end-end-radius:6px}}
[dir=rtl] .msg.user{{align-self:flex-start}}
.msg.assistant{{align-self:flex-start;background:#151F32;color:#F3F6FC;border:1px solid #22314D;border-end-start-radius:6px}}
[dir=rtl] .msg.assistant{{align-self:flex-end}}
.msg.error{{background:#3B1420;border:1px solid #7F1D2D;color:#FECDD3;align-self:center;max-width:92%}}
.msg .meta{{display:block;margin-top:8px;font-size:12px;color:#93A7C4}}
.typing span{{display:inline-block;width:7px;height:7px;border-radius:50%;background:#60A5FA;margin-inline-end:4px;animation:blink 1.2s infinite}}
.typing span:nth-child(2){{animation-delay:.2s}}.typing span:nth-child(3){{animation-delay:.4s}}
@keyframes blink{{0%,80%,100%{{opacity:.25}}40%{{opacity:1}}}}
@media (prefers-reduced-motion:reduce){{.typing span{{animation:none}}}}
.quick{{display:flex;flex-wrap:wrap;gap:8px;padding:10px 20px 0}}
.quick button{{background:#151F32;color:#DCE7F7;border:1px solid #2B4B7A;border-radius:999px;padding:9px 14px;cursor:pointer;font:inherit}}
details.contact{{padding:8px 20px;color:#A9BAD2;font-size:14px}}
details.contact input{{width:100%;padding:11px;margin-top:8px;background:#0B1428;color:#F3F6FC;border:1px solid #22314D;border-radius:10px}}
.composer{{position:sticky;bottom:0;display:flex;gap:10px;padding:14px 20px calc(14px + env(safe-area-inset-bottom));background:#111827;border-top:1px solid #22314D}}
.composer textarea{{flex:1;resize:none;min-height:52px;max-height:140px;padding:13px;background:#0B1428;color:#F3F6FC;border:1px solid #2B4B7A;border-radius:14px;font:inherit}}
.composer button{{background:#2563EB;color:#fff;border:0;border-radius:14px;padding:0 24px;cursor:pointer;font:inherit;min-height:52px}}
.composer button:disabled{{opacity:.55;cursor:wait}}
@media (max-width:640px){{.msg{{max-width:92%}}.chat-head{{padding:12px 14px}}#messages{{padding:14px}}}}
</style></head>
<body><main class="chat-shell">
<header class="chat-head"><p>{links} · <a href="/">Saudi Business AI</a></p>
<h2>{t['title']}</h2><p>{extra['private']}</p></header>
<div id="messages" role="log" aria-live="polite"></div>
<div class="quick" id="quick">
<button type="button">{t['qServices']}</button><button type="button">{t['qPrices']}</button><button type="button">{t['qStart']}</button>
</div>
<details class="contact"><summary>{extra['contact']}</summary>
<input id="contactName" maxlength="120" placeholder="{t['namePh']}">
<input id="contactEmail" type="email" maxlength="200" placeholder="{t['emailPh']}"></details>
<form class="composer" id="composer">
<textarea id="msg" maxlength="1500" placeholder="{t['placeholder']}" aria-label="{t['placeholder']}"></textarea>
<button id="send" type="submit">{extra['sendBtn']}</button></form>
</main>
<script>
const LANG={json.dumps(lang)}, T={json.dumps(extra, ensure_ascii=False)},
 SRC={json.dumps(t['source'])}, FB={json.dumps(t['fallback'])}, ERR={json.dumps(t['error'])};
const box=document.getElementById('messages'), input=document.getElementById('msg'),
 sendBtn=document.getElementById('send');
let history=[];
try{{history=JSON.parse(sessionStorage.getItem('sbai-chat-'+LANG)||'[]');}}catch(e){{history=[];}}
function save(){{try{{sessionStorage.setItem('sbai-chat-'+LANG,JSON.stringify(history.slice(-24)));}}catch(e){{}}}}
function bubble(role,text){{
 const d=document.createElement('div');d.className='msg '+role;d.dir='auto';
 const w=document.createElement('span');w.className='who';w.textContent=role==='user'?T.you:T.assistant;
 const b=document.createElement('span');b.className='body';b.textContent=text;
 d.appendChild(w);d.appendChild(b);box.appendChild(d);box.scrollTop=box.scrollHeight;return d;
}}
function metaLine(d,meta){{
 const m=document.createElement('span');m.className='meta';
 m.textContent=SRC+': '+(meta.source||'')+(meta.is_ai?'':' — '+FB);
 d.appendChild(m);
 if(meta.followup_id){{const f=document.createElement('span');f.className='meta';
  f.textContent=T.followup+' #'+meta.followup_id+' · '+T.status+': '+meta.followup_status+
   ' · '+T.email+': '+meta.admin_email_status;d.appendChild(f);}}
}}
if(history.length){{history.forEach(h=>bubble(h.role,h.content));}}
else{{bubble('assistant',T.welcome);}}
async function ask(text){{
 bubble('user',text);
 const pending=bubble('assistant','');
 const body=pending.querySelector('.body');
 body.innerHTML='<span class="typing" aria-label="'+T.thinking+'"><span></span><span></span><span></span></span> '+T.thinking;
 sendBtn.disabled=true;let answer='',meta=null,failed=false;
 try{{
  const r=await fetch('/api/consultation/stream',{{method:'POST',
   headers:{{'Content-Type':'application/json'}},
   body:JSON.stringify({{message:text,language:LANG,history:history.slice(-12),
    contact_name:document.getElementById('contactName').value,
    contact_email:document.getElementById('contactEmail').value}})}});
  if(!r.ok||!r.body)throw new Error('bad');
  const reader=r.body.getReader(),dec=new TextDecoder();let buf='';
  while(true){{const {{done,value}}=await reader.read();if(done)break;
   buf+=dec.decode(value,{{stream:true}});
   let idx;while((idx=buf.indexOf('\\n\\n'))>=0){{const raw=buf.slice(0,idx);buf=buf.slice(idx+2);
    const ev=(raw.match(/^event: (.+)$/m)||[])[1];
    const data=(raw.match(/^data: (.+)$/m)||[])[1];
    if(!data)continue;const parsed=JSON.parse(data);
    if(ev==='chunk'){{answer+=parsed.text;body.textContent=answer;box.scrollTop=box.scrollHeight;}}
    else if(ev==='done'){{meta=parsed;}}
    else if(ev==='error'){{failed=true;}}
   }}}}
  if(failed||!meta)throw new Error('stream');
  body.textContent=meta.answer||answer;metaLine(pending,meta);
  history.push({{role:'user',content:text}},{{role:'assistant',content:meta.answer||answer}});
  history=history.slice(-24);save();
 }}catch(e){{
  pending.className='msg error';body.textContent=ERR+' ';
  const rb=document.createElement('button');rb.type='button';rb.textContent=T.retry;
  rb.onclick=()=>{{pending.remove();ask(text);}};pending.appendChild(rb);
 }}finally{{sendBtn.disabled=false;input.focus();box.scrollTop=box.scrollHeight;}}
}}
document.getElementById('composer').addEventListener('submit',e=>{{
 e.preventDefault();const text=input.value.trim();if(!text||sendBtn.disabled)return;
 input.value='';ask(text);
}});
input.addEventListener('keydown',e=>{{
 if(e.key==='Enter'&&!e.shiftKey){{e.preventDefault();document.getElementById('composer').requestSubmit();}}
}});
document.querySelectorAll('#quick button').forEach(b=>b.addEventListener('click',()=>{{
 if(!sendBtn.disabled)ask(b.textContent.trim());
}}));
</script></body></html>"""


# --- Available-now platform tools -----------------------------------
# Automation Studio, Business Intelligence, Document Intelligence, and
# Developer Portal. Company/admin sessions only; every record is scoped
# to the session owner and companies only see their assigned requests.
def _require_tool_owner(request):
    identity = require_identity(request)
    owner = platform_features.owner_for_identity(identity)
    if owner is None:
        raise HTTPException(403, "Forbidden")
    return identity, owner


_TOOL_TEXT = {
    "automation": {
        "ar": ("استوديو الأتمتة", "أنشئ قاعدة محفوظة وشغّلها على طلبات شركتك المسندة إليها فقط."),
        "en": ("Automation Studio", "Create a saved rule and run it only on requests assigned to your company."),
        "zh": ("自动化工作室", "创建已保存的规则，并仅对分配给贵公司的请求运行。")},
    "bi": {
        "ar": ("ذكاء الأعمال", "مؤشرات ورسوم محسوبة مباشرة من بيانات الطلبات الفعلية."),
        "en": ("Business Intelligence", "Metrics and charts calculated directly from actual request data."),
        "zh": ("商业智能", "直接根据实际请求数据计算的指标与图表。")},
    "document": {
        "ar": ("ذكاء المستندات", "الصق نصاً أو ارفع ملفاً نصياً أو PDF نصياً حتى 2 ميغابايت. يحفظ التحليل خاصاً بحسابك."),
        "en": ("Document Intelligence", "Paste text or upload TXT/Markdown/text-based PDF up to 2 MB. Analysis stays private to your account."),
        "zh": ("文档智能", "粘贴文本或上传不超过 2 MB 的 TXT、Markdown 或文本型 PDF。分析结果仅保存在您的账户中。")},
    "developer": {
        "ar": ("بوابة المطورين", "أنشئ مفتاح واجهة برمجية يظهر مرة واحدة ويحفظ ملخصاً فقط، ثم اختبره."),
        "en": ("Developer Portal", "Create an API key shown once and stored only as a hash, then test it."),
        "zh": ("开发者门户", "创建仅显示一次且仅以哈希形式存储的 API 密钥，然后进行测试。")},
}


def _tool_page(tool: str, lang: str = "ar") -> str:
    lang = lang if lang in ("ar", "en", "zh") else "ar"
    title, note = _TOOL_TEXT[tool][lang]
    direction = "rtl" if lang == "ar" else "ltr"
    links = " · ".join(
        f'<a href="{href}?lang={lang}">{label}</a>' for href, label in (
            ("/automation-studio", "Automation Studio"),
            ("/business-intelligence", "Business Intelligence"),
            ("/document-intelligence", "Document Intelligence"),
            ("/developer-portal", "Developer Portal"),
            ("/company/dashboard", "Dashboard"), ("/", "Saudi Business AI")))
    controls = {
        "automation": """<form id="f"><input name="name" required maxlength="120" placeholder="Rule name">
<select name="condition_field"><option>category</option><option>priority</option><option>status</option><option>city</option><option>request_type</option><option>keyword</option></select>
<select name="condition_operator"><option>equals</option><option>contains</option></select>
<input name="condition_value" required maxlength="200" placeholder="Value, e.g. High">
<select name="action"><option>notify</option><option>mark_contacted</option><option>add_note</option></select>
<input name="action_value" maxlength="500" placeholder="Note (for add_note)">
<button>Create rule</button></form><div id="list"></div>""",
        "bi": """<div id="cards"></div><div id="charts"></div>""",
        "document": """<form id="f"><textarea name="text" maxlength="120000" placeholder="Paste document text"></textarea>
<input type="file" name="file" accept=".txt,.md,.pdf,text/plain,text/markdown,application/pdf">
<button>Analyze document</button></form><div id="list"></div>""",
        "developer": """<form id="f"><input name="name" required maxlength="120" placeholder="Key name">
<input name="expires_days" type="number" min="1" max="365" value="90"><button>Create API key</button></form>
<p><code>GET /api/developer/v1/ping</code> · <code>GET /api/developer/v1/summary</code><br>
Header: <code>Authorization: Bearer sbai_…</code> or <code>X-API-Key: sbai_…</code><br>
Scope: <code>read:summary</code>. Keys expire, can be revoked, and are stored only as SHA-256 hashes.</p>
<div id="list"></div>""",
    }[tool]
    script = {
        "automation": """async function load(){const d=await (await fetch('/api/tools/automation/rules')).json();
list.innerHTML=d.rules.map(r=>`<p><b>${esc(r.name)}</b> — ${esc(r.condition_field)} ${esc(r.condition_operator)} ${esc(r.condition_value)} → ${esc(r.action)} (${r.enabled?'enabled':'disabled'})
<button onclick="runRule(${r.id})">Run</button> <button onclick="toggleRule(${r.id},${!r.enabled})">${r.enabled?'Disable':'Enable'}</button>
<button onclick="deleteRule(${r.id})">Delete</button></p>`).join('')||'<p>No rules yet.</p>'}
async function runRule(id){show(await (await fetch(`/api/tools/automation/rules/${id}/run`,{method:'POST'})).json());load()}
async function toggleRule(id,enabled){await fetch(`/api/tools/automation/rules/${id}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled})});load()}
async function deleteRule(id){await fetch(`/api/tools/automation/rules/${id}`,{method:'DELETE'});load()}
f.onsubmit=async e=>{e.preventDefault();const body=Object.fromEntries(new FormData(f));
const r=await fetch('/api/tools/automation/rules',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
show(await r.json());load()};load();""",
        "bi": """(async()=>{const d=await (await fetch('/api/tools/business-intelligence')).json();show(d);
cards.innerHTML=['total_requests','high_priority','accepted','completed','acceptance_rate','completion_rate'].map(k=>`<div class="card"><b>${d[k]??'—'}</b><br>${k}</div>`).join('');
charts.innerHTML=['by_status','by_category','by_city','by_priority','by_day'].map(k=>{const entries=Object.entries(d[k]||{});const max=Math.max(1,...entries.map(x=>x[1]));
return `<section class="card"><h3>${k}</h3>${entries.map(([label,v])=>`<p>${esc(label)} <span class="bar" style="width:${Math.round(v*100/max)}%"></span> ${v}</p>`).join('')||'<p>No data yet.</p>'}</section>`}).join('')})();""",
        "document": """async function load(){const d=await (await fetch('/api/tools/documents')).json();
list.innerHTML=d.documents.map(x=>`<p><b>${esc(x.filename)}</b> — ${esc(x.source)}${x.is_ai?'':' (fallback)'}<br>${esc(x.analysis.summary||'')}
<button onclick="deleteDoc(${x.id})">Delete</button></p>`).join('')||'<p>No documents yet.</p>'}
async function deleteDoc(id){await fetch(`/api/tools/documents/${id}`,{method:'DELETE'});load()}
f.onsubmit=async e=>{e.preventDefault();const fd=new FormData(f);fd.append('language',document.documentElement.lang.slice(0,2));
const r=await fetch('/api/tools/documents/analyze',{method:'POST',body:fd});show(await r.json());load()};load();""",
        "developer": """async function load(){const d=await (await fetch('/api/tools/developer/keys')).json();
list.innerHTML=d.keys.map(k=>`<p><b>${esc(k.name)}</b> ${esc(k.key_prefix)}… expires ${esc(k.expires_at||'')} ${k.revoked_at?'revoked':`<button onclick="revokeKey(${k.id})">Revoke</button>`}</p>`).join('')||'<p>No keys yet.</p>'}
async function revokeKey(id){await fetch(`/api/tools/developer/keys/${id}/revoke`,{method:'POST'});load()}
f.onsubmit=async e=>{e.preventDefault();const body=Object.fromEntries(new FormData(f));body.expires_days=Number(body.expires_days);
const r=await fetch('/api/tools/developer/keys',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
show(await r.json());load()};load();""",
    }[tool]
    return f"""<!doctype html><html lang="{'zh-CN' if lang == 'zh' else lang}" dir="{direction}">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | Saudi Business AI</title><style>
body{{font-family:Tahoma,Arial,'Noto Sans SC',sans-serif;background:#090F1E;color:#F8FAFC;margin:0}}
main{{max-width:960px;margin:auto;padding:24px}}a{{color:#60A5FA}}input,select,textarea,button{{padding:11px;margin:5px;border-radius:8px}}
textarea{{width:100%;min-height:150px;box-sizing:border-box}}.card{{background:#111827;border:1px solid #24324d;border-radius:14px;padding:16px;margin:12px 0}}
#cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}}.bar{{display:inline-block;height:12px;background:#2563EB;vertical-align:middle;min-width:2px}}
pre{{white-space:pre-wrap;word-break:break-word;background:#0B1220;padding:14px;border-radius:10px}}</style></head>
<body><main><nav>{links}</nav><h1>{title}</h1><p>{note}</p>{controls}<pre id="out" aria-live="polite"></pre></main>
<script>const out=document.getElementById('out'),list=document.getElementById('list'),f=document.getElementById('f');
const cards=document.getElementById('cards'),charts=document.getElementById('charts');
function esc(v){{const d=document.createElement('div');d.textContent=String(v??'');return d.innerHTML}}
function show(v){{out.textContent=JSON.stringify(v,null,2)}}
{script}</script></body></html>"""


def _tool_page_response(request, tool, lang):
    identity = session_identity(request)
    if not identity or platform_features.owner_for_identity(identity) is None:
        return RedirectResponse("/company/login", status_code=303)
    return HTMLResponse(_tool_page(tool, lang))


@app.get("/automation-studio", response_class=HTMLResponse)
def automation_studio_page(request: Request, lang: str = "ar"):
    return _tool_page_response(request, "automation", lang)


@app.get("/business-intelligence", response_class=HTMLResponse)
def business_intelligence_page(request: Request, lang: str = "ar"):
    return _tool_page_response(request, "bi", lang)


@app.get("/document-intelligence", response_class=HTMLResponse)
def document_intelligence_page(request: Request, lang: str = "ar"):
    return _tool_page_response(request, "document", lang)


@app.get("/developer-portal", response_class=HTMLResponse)
def developer_portal_page(request: Request, lang: str = "ar"):
    return _tool_page_response(request, "developer", lang)



# --- Saudi Business Orchestration Engine (additive, approval-gated) ---
class AgentTaskCreate(BaseModel):
    title: str = Field(default="", max_length=160)
    request_text: str = Field(min_length=10, max_length=8000)
    language: Literal["ar", "en", "zh"] = "ar"
    lead_id: int | None = None
    idempotency_key: str = Field(min_length=8, max_length=160)
    background: bool = False

class AgentClarification(BaseModel):
    text: str = Field(min_length=2, max_length=2000)
    background: bool = False

class AgentApprovalDecision(BaseModel):
    approve: bool
    background: bool = False

class AgentKnowledgeCreate(BaseModel):
    title: str = Field(min_length=2, max_length=160)
    body: str = Field(min_length=10, max_length=20000)
    source_url: str = Field(default="", max_length=500)
    tags: list[str] = Field(default_factory=list, max_length=20)

def _agent_owner(request):
    identity = require_identity(request)
    owner = orchestration.owner_for_identity(identity)
    if owner is None:
        raise HTTPException(403, "Forbidden")
    return identity, owner

def _agent_analyzer(text, *, language):
    return analyze_lead(text)  # language is detected by ai_service

@app.post("/api/agent/tasks", status_code=201)
def api_agent_task_create(payload: AgentTaskCreate, request: Request):
    identity, owner = _agent_owner(request)
    if rate_limited(f"agent:{owner[0]}:{owner[1]}:{client_ip(request)}", 20, 3600):
        raise HTTPException(429, "Too many agent tasks")
    with db() as conn:
        if payload.lead_id is not None and not lead_visible(conn, identity, payload.lead_id):
            raise HTTPException(404, "Lead not found")
        try:
            task, created = orchestration.create_task(
                conn, owner, title=payload.title,
                request_text=payload.request_text, language=payload.language,
                lead_id=payload.lead_id,
                idempotency_key=payload.idempotency_key,
                analyzer=_agent_analyzer, defer=payload.background)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        if created:
            _record_platform_event(
                conn, "business_request_created", entity_type="agent_task",
                entity_id=task["id"], summary=f"Agent task status {task['status']}.",
                payload={"status": task["status"], "owner_type": owner[0]},
                idempotency_key=f"agent_task_created:{task['id']}",
                actor=f"{owner[0]}:{owner[1]}")
            if task["status"] == "awaiting_approval":
                _record_platform_event(
                    conn, "approval_submitted", entity_type="agent_task",
                    entity_id=task["id"], summary="Agent task awaits human approval.",
                    idempotency_key=f"approval_submitted:{task['id']}",
                    actor="orchestrator")
            if task["status"] == "clarification_required":
                _record_platform_event(
                    conn, "missing_information", entity_type="agent_task",
                    entity_id=task["id"], summary="Agent task needs clarification.",
                    idempotency_key=f"missing_information:{task['id']}",
                    actor="orchestrator")
    return JSONResponse(task, status_code=201 if created else 200)

@app.get("/api/agent/tasks")
def api_agent_tasks(request: Request, status: str = ""):
    identity, owner = _agent_owner(request)
    with db() as conn:
        return {"tasks": orchestration.list_tasks(
            conn, owner, admin=identity["role"] == "platform_admin",
            status=status)}

@app.get("/api/agent/tasks/{task_id}")
def api_agent_task(task_id: int, request: Request):
    identity, owner = _agent_owner(request)
    with db() as conn:
        task = orchestration.get_task(
            conn, owner, task_id,
            admin=identity["role"] == "platform_admin")
    if not task:
        raise HTTPException(404, "Task not found")
    return task

@app.post("/api/agent/tasks/{task_id}/clarify")
def api_agent_task_clarify(task_id: int, payload: AgentClarification,
                           request: Request):
    identity, owner = _agent_owner(request)
    with db() as conn:
        try:
            task = orchestration.clarify(
                conn, owner, task_id, payload.text, _agent_analyzer,
                defer=payload.background)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
    if not task:
        raise HTTPException(404, "Task not found")
    return task

@app.post("/api/agent/tasks/{task_id}/approval")
def api_agent_task_approval(task_id: int, payload: AgentApprovalDecision,
                            request: Request):
    identity, owner = _agent_owner(request)
    with db() as conn:
        try:
            task = orchestration.decide_approval(
                conn, owner, task_id, approve=payload.approve,
                actor=f"{owner[0]}:{owner[1]}", analyzer=_agent_analyzer,
                defer=payload.background)
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        if task and not payload.approve:
            _record_platform_event(
                conn, "approval_rejected", entity_type="agent_task",
                entity_id=task_id, summary="Human rejected the proposed agent action.",
                idempotency_key=f"approval_rejected:{task_id}",
                actor=f"{owner[0]}:{owner[1]}")
    if not task:
        raise HTTPException(404, "Task not found")
    return task

@app.post("/api/agent/tasks/{task_id}/cancel")
def api_agent_task_cancel(task_id: int, request: Request):
    identity, owner = _agent_owner(request)
    with db() as conn:
        task = orchestration.cancel(conn, owner, task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return task

@app.post("/api/agent/knowledge", status_code=201)
def api_agent_knowledge_create(payload: AgentKnowledgeCreate, request: Request):
    _, owner = _agent_owner(request)
    if rate_limited(f"knowledge:{owner[0]}:{owner[1]}:{client_ip(request)}", 60, 3600):
        raise HTTPException(429, "Too many knowledge entries")
    with db() as conn:
        try:
            item = orchestration.create_knowledge(
                conn, owner, title=payload.title, body=payload.body,
                source_url=payload.source_url, tags=payload.tags)
            _record_platform_event(
                conn, "knowledge_updated", entity_type="agent_knowledge",
                entity_id=item["id"], summary="Owner knowledge item created.",
                payload={"owner_type": owner[0]},
                idempotency_key=f"knowledge_created:{item['id']}",
                actor=f"{owner[0]}:{owner[1]}")
            return item
        except ValueError as exc:
            raise HTTPException(422, str(exc))

@app.get("/api/agent/knowledge")
def api_agent_knowledge(request: Request, q: str = ""):
    _, owner = _agent_owner(request)
    with db() as conn:
        return {"knowledge": orchestration.list_knowledge(conn, owner, query=q)}

@app.delete("/api/agent/knowledge/{knowledge_id}")
def api_agent_knowledge_delete(knowledge_id: int, request: Request):
    _, owner = _agent_owner(request)
    with db() as conn:
        if not orchestration.delete_knowledge(conn, owner, knowledge_id):
            raise HTTPException(404, "Knowledge not found")
    return {"deleted": True, "knowledge_id": knowledge_id}

@app.get("/api/admin/agent-operations")
def api_admin_agent_operations(request: Request, status: str = "",
                               owner_type: str = "", agent: str = "",
                               error: str = "", date_from: str = "",
                               date_to: str = ""):
    _require_platform_admin(request)
    with db() as conn:
        return orchestration.operations(
            conn, status=status, owner_type=owner_type, agent=agent,
            error=error, date_from=date_from, date_to=date_to)

@app.post("/api/admin/agent-worker/run-once")
def api_admin_agent_worker_run_once(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        result = orchestration.run_job(
            conn, _agent_analyzer, worker_id="admin-run-once")
    if not result:
        return {"ran": False, "job": None}
    return {"ran": True, "job": result["job"],
            "task_id": result["task"]["id"] if result["task"] else None,
            "error": result["error"]}


@app.get("/api/admin/platform-operations")
def api_admin_platform_operations(request: Request):
    _require_platform_admin(request)
    with db() as conn:
        return platform_ops.snapshot(conn)

@app.post("/api/admin/platform-operations/agents/{agent}/control")
def api_admin_platform_agent_control(agent: str, payload: dict, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        try:
            return platform_ops.set_control(
                conn, agent, paused=payload.get("paused"),
                autonomy_level=payload.get("autonomy_level"),
                disabled_tools=payload.get("disabled_tools"),
                actor="platform_admin")
        except ValueError as exc:
            raise HTTPException(422, str(exc))

@app.post("/api/admin/platform-operations/events", status_code=201)
def api_admin_platform_event(payload: dict, request: Request):
    _require_platform_admin(request)
    with db() as conn:
        try:
            return platform_ops.record_event(
                conn, str(payload.get("event_type", "")),
                entity_type=str(payload.get("entity_type", "")),
                entity_id=str(payload.get("entity_id", "")),
                summary=str(payload.get("summary", ""))[:500],
                payload=payload.get("payload") or {},
                idempotency_key=payload.get("idempotency_key"),
                actor="platform_admin")
        except ValueError as exc:
            raise HTTPException(422, str(exc))

@app.get("/admin/operations", response_class=HTMLResponse)
def admin_operations_page(request: Request, lang: str = "ar"):
    identity = session_identity(request)
    if not identity or identity.get("role") != "platform_admin":
        return RedirectResponse("/login", status_code=303)
    ar = lang != "en"
    title = "مركز قيادة عمليات المنصة" if ar else "Platform Operations Command Center"
    return HTMLResponse(f"""<!doctype html><html lang="{'ar' if ar else 'en'}"
dir="{'rtl' if ar else 'ltr'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | Saudi Business AI</title></head><body>
<main class="wrap ops-shell"><header class="ops-head"><div>
<p class="ops-kicker">SAUDI BUSINESS AI · OPERATIONS</p><h1>{title}</h1>
<p>{'وكلاء يراقبون ويوصون ويجهزون. الإجراءات الحساسة بموافقة بشرية صريحة.' if ar else 'Agents observe, recommend and prepare. Sensitive actions require explicit human approval.'}</p></div>
<nav><a class="btn" href="/admin/dashboard">{'لوحة الإدارة' if ar else 'Admin dashboard'}</a>
<a class="btn" href="/agent-workspace?lang={'ar' if ar else 'en'}">{'مساحة الوكلاء' if ar else 'Agent workspace'}</a>
<a class="btn" href="/admin/operations?lang={'en' if ar else 'ar'}">{'English' if ar else 'العربية'}</a></nav></header>
<section id="alerts" aria-live="polite"></section>
<section class="ops-grid" id="metrics"></section>
<section class="card"><h2>{'الوكلاء وحدود الاستقلالية' if ar else 'Agents and autonomy limits'}</h2>
<div id="agents" class="ops-agents"></div></section>
<section class="card"><h2>{'أحدث الأحداث والتوصيات' if ar else 'Latest events and recommendations'}</h2>
<div id="events"></div></section>
<section class="card"><h2>{'الحواجز الأمنية' if ar else 'Guardrails'}</h2><ul id="guardrails"></ul>
<p id="usage"></p></section></main><script>
const ar={str(ar).lower()};
function esc(v){{const d=document.createElement('div');d.textContent=String(v??'');return d.innerHTML}}
async function load(){{const r=await fetch('/api/admin/platform-operations');
if(!r.ok){{document.getElementById('alerts').textContent='HTTP '+r.status;return}}
const d=await r.json(),m=d.measured;
document.getElementById('alerts').innerHTML=d.alerts.map(a=>
`<div class="warn">${{esc(a.severity)}} · ${{esc(a.code)}} · ${{esc(a.count)}}</div>`).join('');
const cards=[[ar?'الطلبات':'Requests',m.leads],[ar?'الشركات':'Companies',m.companies],
[ar?'العملاء':'Customers',m.customers],[ar?'موافقات معلقة':'Pending approvals',m.pending_approvals],
[ar?'مهام متأخرة':'Stalled tasks',m.stalled_agent_tasks],
[ar?'عناصر معرفة':'Knowledge items',m.knowledge_items]];
document.getElementById('metrics').innerHTML=cards.map(c=>
`<article class="stat"><strong>${{esc(c[1]??'—')}}</strong><span>${{esc(c[0])}}</span></article>`).join('');
document.getElementById('agents').innerHTML=d.agents.map(a=>`<article class="ops-agent">
<h3>${{esc(ar?a.name_ar:a.name_en)}}</h3><p>${{esc(a.responsibility)}}</p>
<p><span class="tag">${{a.paused?(ar?'متوقف':'Paused'):(ar?'نشط':'Active')}}</span>
<span class="tag">${{ar?'الاستقلالية':'Autonomy'}} ${{a.autonomy_level}}/${{a.max_autonomy}}</span></p>
<p class="meta">${{esc(a.tools.join(' · '))}}</p>
<label>${{ar?'مستوى الاستقلالية':'Autonomy level'}}
<select id="level-${{a.agent}}">${{Array.from({{length:a.max_autonomy+1}},(_,i)=>
`<option value="${{i}}" ${{i===a.autonomy_level?'selected':''}}>${{i}}</option>`).join('')}}</select></label>
<button onclick="control('${{a.agent}}',${{!a.paused}})">${{a.paused?(ar?'استئناف':'Resume'):(ar?'إيقاف مؤقت':'Pause')}}</button>
<button onclick="control('${{a.agent}}',${{a.paused}})">${{ar?'حفظ المستوى':'Save level'}}</button></article>`).join('');
document.getElementById('events').innerHTML=d.events.length?d.events.map(e=>
`<article class="lead"><b>${{esc(e.event_type)}}</b> · ${{esc(e.agent)}} · ${{esc(e.status)}}
<p>${{esc(e.summary)}}</p><p class="meta">${{esc(e.recommendation)}} · ${{esc(e.created_at)}}</p></article>`).join('')
:`<p>${{ar?'لا أحداث مسجلة بعد.':'No events recorded yet.'}}</p>`;
document.getElementById('guardrails').innerHTML=d.guardrails.map(g=>`<li>${{esc(g)}}</li>`).join('');
document.getElementById('usage').textContent=(ar?'استهلاك الرموز والتكلفة: غير متاح موثوقاً بعد (null).':'Token usage and cost: no reliable accounting yet (null).');}}
async function control(agent,paused){{const level=Number(document.getElementById('level-'+agent).value);
await fetch('/api/admin/platform-operations/agents/'+agent+'/control',
{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify({{paused,autonomy_level:level}})}});load();}}
load();</script></body></html>""")

@app.get("/agent-workspace", response_class=HTMLResponse)
def agent_workspace_page(request: Request, lang: str = "ar"):
    identity = session_identity(request)
    if not identity or orchestration.owner_for_identity(identity) is None:
        return RedirectResponse("/company/login", status_code=303)
    ar = lang != "en"
    title = "مساحة وكلاء الأعمال" if ar else "AI Agent Workspace"
    note = ("صف هدف العمل. ستخطط المنصة وتطلب موافقتك قبل أي تنفيذ."
            if ar else
            "Describe the business objective. The platform plans first and asks approval before execution.")
    return HTMLResponse(f"""<!doctype html><html lang="{'ar' if ar else 'en'}"
dir="{'rtl' if ar else 'ltr'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | Saudi Business AI</title><style>
body{{font-family:Tahoma,Arial,sans-serif;background:#090F1E;color:#F8FAFC;margin:0}}
main{{max-width:960px;margin:auto;padding:24px}}textarea,input,button{{padding:12px;margin:6px;border-radius:9px}}
textarea{{width:100%;min-height:150px;box-sizing:border-box}}.card{{background:#111827;border:1px solid #24324d;border-radius:14px;padding:16px;margin:12px 0}}
pre{{white-space:pre-wrap;word-break:break-word}}a{{color:#60A5FA}}</style></head>
<body><main><a href="/">Saudi Business AI</a><h1>{title}</h1><p>{note}</p>
<form id="f" class="card"><input name="title" maxlength="160" placeholder="Title / العنوان">
<textarea name="request_text" required minlength="10" maxlength="8000"
placeholder="Engineering, network, security or business request / طلب هندسي أو تجاري"></textarea>
<button>{'إنشاء مهمة' if ar else 'Create task'}</button></form>
<div id="tasks"></div>
<form id="kf" class="card"><h2>{'ذاكرة المعرفة' if ar else 'Knowledge memory'}</h2>
<input name="title" required maxlength="160" placeholder="Title / العنوان">
<input name="source_url" maxlength="500" placeholder="Source URL / رابط المصدر">
<input name="tags" maxlength="200" placeholder="Tags, comma separated / وسوم">
<textarea name="body" required minlength="10" maxlength="20000"
placeholder="Company knowledge / معرفة الشركة"></textarea>
<button>{'حفظ المعرفة' if ar else 'Save knowledge'}</button></form>
<div id="knowledge"></div><pre id="out" aria-live="polite"></pre></main><script>
const out=document.getElementById('out'),tasks=document.getElementById('tasks'),
knowledge=document.getElementById('knowledge');
function esc(v){{const d=document.createElement('div');d.textContent=String(v??'');return d.innerHTML}}
async function load(){{const d=await (await fetch('/api/agent/tasks')).json();
tasks.innerHTML=d.tasks.map(t=>{{const c=t.context||{{}},r=t.result||{{}};
const missing=(c.missing_information||[]).map(esc).join(', ');
const matches=(r.matches||[]).map(m=>`<li>${{esc(m.company_name)}} · ${{esc(m.score)}} · ${{esc((m.reasons||[]).join(', '))}}</li>`).join('');
const cites=(c.knowledge_citations||[]).map(x=>`<li>${{esc(x.title)}} ${{x.source_url?`<a href="${{esc(x.source_url)}}" rel="noopener noreferrer">${{esc(x.source_url)}}</a>`:''}}</li>`).join('');
return `<section class="card"><b>#${{t.id}} ${{esc(t.title)}}</b>
<p>${{esc(t.status)}} · ${{esc(t.current_step)}} · ${{esc(c.agent_version||'')}}</p>
${{missing?`<p>Missing / ناقص: ${{missing}}</p>`:''}}
<details><summary>Plan, matches & sources / الخطة والمطابقات والمصادر</summary>
<pre>${{esc(JSON.stringify(r.plan||[],null,2))}}</pre>
${{matches?`<ul>${{matches}}</ul>`:''}}${{cites?`<ul>${{cites}}</ul>`:''}}</details>
${{t.status==='awaiting_approval'?`<button onclick="decide(${{t.id}},true)">Approve / موافقة</button>
<button onclick="decide(${{t.id}},false)">Reject / رفض</button>`:''}}
${{t.status==='clarification_required'?`<input id="clarify-${{t.id}}" maxlength="2000" placeholder="Clarification / التوضيح">
<button onclick="clarifyTask(${{t.id}})">Send / إرسال</button>`:''}}
${{!['completed','canceled'].includes(t.status)?`<button onclick="cancelTask(${{t.id}})">Cancel / إلغاء</button>`:''}}
</section>`}}).join('')}}
async function show(r){{out.textContent=JSON.stringify(await r.json(),null,2);load();loadKnowledge()}}
async function decide(id,approve){{show(await fetch(`/api/agent/tasks/${{id}}/approval`,
{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{approve}})}}))}}
async function clarifyTask(id){{const text=document.getElementById('clarify-'+id).value;
show(await fetch(`/api/agent/tasks/${{id}}/clarify`,{{method:'POST',
headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{text}})}}))}}
async function cancelTask(id){{show(await fetch(`/api/agent/tasks/${{id}}/cancel`,{{method:'POST'}}))}}
async function loadKnowledge(){{const d=await (await fetch('/api/agent/knowledge')).json();
knowledge.innerHTML=(d.knowledge||[]).map(k=>`<section class="card"><b>${{esc(k.title)}}</b>
<p>${{esc((k.tags||[]).join(', '))}}</p><p>${{esc(k.body.slice(0,300))}}</p>
<button onclick="deleteKnowledge(${{k.id}})">Delete / حذف</button></section>`).join('')}}
async function deleteKnowledge(id){{show(await fetch('/api/agent/knowledge/'+id,{{method:'DELETE'}}))}}
document.getElementById('f').onsubmit=async e=>{{e.preventDefault();
const body=Object.fromEntries(new FormData(e.target));body.language='{ 'ar' if ar else 'en'}';
body.idempotency_key='web-'+Date.now()+'-'+Math.random().toString(16).slice(2);
show(await fetch('/api/agent/tasks',{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify(body)}}))}};
document.getElementById('kf').onsubmit=async e=>{{e.preventDefault();
const body=Object.fromEntries(new FormData(e.target));
body.tags=body.tags.split(',').map(x=>x.trim()).filter(Boolean);
show(await fetch('/api/agent/knowledge',{{method:'POST',headers:{{'Content-Type':'application/json'}},
body:JSON.stringify(body)}}))}};
load();loadKnowledge();</script></body></html>""")

@app.get("/api/tools/automation/rules")
def api_automation_rules(request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"rules": platform_features.list_rules(conn, owner)}


@app.post("/api/tools/automation/rules", status_code=201)
def api_automation_rule_create(payload: dict, request: Request):
    _, owner = _require_tool_owner(request)
    if rate_limited(f"automation:{owner}", 60, 3600):
        raise HTTPException(429, "Too many requests")
    try:
        with db() as conn:
            tenancy.init_tenancy(conn)
            return platform_features.create_rule(conn, owner, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.patch("/api/tools/automation/rules/{rule_id}")
def api_automation_rule_update(rule_id: int, payload: dict, request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        rule = platform_features.set_rule_enabled(
            conn, owner, rule_id, payload.get("enabled") is True)
    if rule is None:
        raise HTTPException(404, "Rule not found")
    return rule


@app.delete("/api/tools/automation/rules/{rule_id}")
def api_automation_rule_delete(rule_id: int, request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not platform_features.delete_rule(conn, owner, rule_id):
            raise HTTPException(404, "Rule not found")
    return {"ok": True}


@app.post("/api/tools/automation/rules/{rule_id}/run")
def api_automation_rule_run(rule_id: int, request: Request):
    _, owner = _require_tool_owner(request)
    if rate_limited(f"automation-run:{owner}", 120, 3600):
        raise HTTPException(429, "Too many requests")
    try:
        with db() as conn:
            tenancy.init_tenancy(conn)
            result = platform_features.run_rule(conn, owner, rule_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if result is None:
        raise HTTPException(404, "Rule not found")
    return result


@app.get("/api/tools/business-intelligence")
def api_business_intelligence(request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return platform_features.business_intelligence(conn, owner)


@app.get("/api/tools/documents")
def api_documents(request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"documents": platform_features.list_documents(conn, owner)}


@app.post("/api/tools/documents/analyze", status_code=201)
async def api_document_analyze(request: Request, text: str = Form(""),
                               language: str = Form("ar"),
                               file: UploadFile | None = File(None)):
    _, owner = _require_tool_owner(request)
    if rate_limited(f"documents:{owner}", 30, 3600):
        raise HTTPException(429, "Too many requests")
    filename, content_type = "pasted-text.txt", "text/plain"
    if file is not None and file.filename:
        data = await file.read(platform_features.MAX_DOCUMENT_BYTES + 1)
        filename, content_type = file.filename, file.content_type or ""
        try:
            extracted = platform_features.extract_document(filename, content_type, data)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
    else:
        extracted = (text or "").strip()
        if not extracted:
            raise HTTPException(422, "Provide document text or a file")
        if len(extracted) > platform_features.MAX_DOCUMENT_CHARS:
            raise HTTPException(422, "Document text is too long")
    analysis = analyze_document(extracted, language=language)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return platform_features.save_document(
            conn, owner, filename, content_type, extracted, analysis)


@app.get("/api/tools/documents/{document_id}")
def api_document_detail(document_id: int, request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        document = platform_features.get_document(conn, owner, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    return document


@app.delete("/api/tools/documents/{document_id}")
def api_document_delete(document_id: int, request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not platform_features.delete_document(conn, owner, document_id):
            raise HTTPException(404, "Document not found")
    return {"ok": True}


@app.get("/api/tools/developer/keys")
def api_developer_keys(request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return {"keys": platform_features.list_api_keys(conn, owner)}


@app.post("/api/tools/developer/keys", status_code=201)
def api_developer_key_create(payload: dict, request: Request):
    _, owner = _require_tool_owner(request)
    if rate_limited(f"api-keys:{owner}", 20, 3600):
        raise HTTPException(429, "Too many requests")
    try:
        with db() as conn:
            tenancy.init_tenancy(conn)
            return platform_features.create_api_key(
                conn, owner, payload.get("name"), payload.get("scopes"),
                payload.get("expires_days", 90))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.post("/api/tools/developer/keys/{key_id}/revoke")
def api_developer_key_revoke(key_id: int, request: Request):
    _, owner = _require_tool_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        if not platform_features.revoke_api_key(conn, owner, key_id):
            raise HTTPException(404, "API key not found")
    return {"ok": True}


def _developer_api_owner(request):
    raw = request.headers.get("x-api-key", "")
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    if rate_limited(f"developer-api:{client_ip(request)}", 300, 3600):
        raise HTTPException(429, "Too many requests")
    with db() as conn:
        tenancy.init_tenancy(conn)
        key = platform_features.authenticate_api_key(conn, raw)
    if key is None or "read:summary" not in key["scopes"]:
        raise HTTPException(401, "Invalid or revoked API key")
    return (key["owner_type"], int(key["owner_id"]))


@app.get("/api/developer/v1/ping")
def api_developer_ping(request: Request):
    owner = _developer_api_owner(request)
    return {"ok": True, "scope": owner[0], "service": "Saudi Business AI Developer API"}


@app.get("/api/developer/v1/summary")
def api_developer_summary(request: Request):
    owner = _developer_api_owner(request)
    with db() as conn:
        tenancy.init_tenancy(conn)
        return platform_features.business_intelligence(conn, owner)
