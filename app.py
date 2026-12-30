from __future__ import annotations

import csv
import io
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Form
from fastapi.responses import RedirectResponse
import hashlib, secrets
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

APP_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DATABASE_PATH", APP_DIR / "leads.db"))

app = FastAPI(
    title="Saudi Business AI",
    description="A lightweight lead-management and follow-up assistant for Saudi SMEs and engineering service providers.",
    version="0.1.0",
)


DATABASE_URL=os.getenv("DATABASE_URL","")
class Cur:
 def __init__(self,c): self.c=c
 def fetchone(self): return self.c.fetchone()
 def fetchall(self): return self.c.fetchall()
 @property
 def lastrowid(self):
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
   if q.strip().upper().startswith("INSERT"): q+=" RETURNING id"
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
            created_at TEXT NOT NULL
        )""")



ADMIN_EMAIL=os.getenv("ADMIN_EMAIL","admin@saudi-business-ai.sa")
ADMIN_PASSWORD=os.getenv("ADMIN_PASSWORD","change-me")
SESSIONS=set()
def logged_in(request):
    return request.cookies.get("session") in SESSIONS
@app.get("/login", response_class=HTMLResponse)
def login_page():
    return """<html lang=ar dir=rtl><meta charset=utf-8><link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><rect width=%22100%22 height=%22100%22 rx=%2224%22 fill=%22%230B1F3A%22/><path d=%22M25 70 L50 25 L75 70 L62 70 L50 48 L38 70Z%22 fill=%22%2310B981%22/></svg>"><title>تسجيل الدخول</title><body style='font-family:Tahoma;background:#f4f6fa;display:grid;place-items:center;height:100vh'><form method=post style='background:#fff;padding:32px;border-radius:16px;width:320px'><h2>Saudi Business AI</h2><p>دخول الشركات</p><input name=email type=email placeholder='البريد الإلكتروني' required style='width:100%;padding:12px;margin:8px 0'><input name=password type=password placeholder='كلمة المرور' required style='width:100%;padding:12px;margin:8px 0'><button style='width:100%;padding:12px;background:#172033;color:#fff;border:0;border-radius:8px'>دخول</button></form></body></html>"""
@app.post("/login")
def login(email: str = Form(...), password: str = Form(...)):
    if email.strip().lower()==ADMIN_EMAIL.lower() and secrets.compare_digest(password, ADMIN_PASSWORD):
        token=secrets.token_urlsafe(32); SESSIONS.add(token)
        r=RedirectResponse("/dashboard", status_code=303); r.set_cookie("session", token, httponly=True); return r
    return HTMLResponse("<meta charset=utf-8><body dir=rtl style='font-family:Tahoma;text-align:center;padding:40px'><h2>بيانات الدخول غير صحيحة</h2><a href=/login>حاول مرة ثانية</a></body>",status_code=401)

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


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "Saudi Business AI", "version": app.version}


@app.post("/api/leads", status_code=201)
def create_lead(payload: LeadCreate):
    category, priority = classify(payload.service, payload.details)
    follow_up = make_follow_up(payload.name, payload.service, priority)
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO leads (name, phone, company, service, details, category, priority, status, follow_up, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'New', ?, ?)",
            (payload.name, payload.phone, payload.company, payload.service, payload.details, category, priority, follow_up, created_at),
        )
        lead_id = cur.lastrowid
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return dict(row)


@app.get("/api/leads")
def list_leads(request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        rows = conn.execute("SELECT * FROM leads ORDER BY id DESC").fetchall()
    return [dict(row) for row in rows]


@app.patch("/api/leads/{lead_id}/status")
def update_status(lead_id: int, payload: StatusUpdate, request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        cur = conn.execute("UPDATE leads SET status = ? WHERE id = ?", (payload.status, lead_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return dict(row)


@app.get("/api/export.csv")
def export_csv(request: Request):
    if not logged_in(request): raise HTTPException(401, "Unauthorized")
    with db() as conn:
        rows = conn.execute("SELECT id, name, phone, company, service, category, priority, status, created_at FROM leads ORDER BY id DESC").fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "name", "phone", "company", "service", "category", "priority", "status", "created_at"])
    for row in rows:
        writer.writerow(list(row))
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=leads.csv"})


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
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
:root{font-family:Tahoma,Arial,'Noto Sans SC','PingFang SC','Microsoft YaHei',sans-serif;color:#172033;background:#f4f6fa}*{box-sizing:border-box}body{margin:0}.wrap{max-width:1120px;margin:34px auto;padding:0 18px}.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}.brand{font-size:24px;font-weight:800}.sub{color:#687386;margin-top:7px;font-size:13px}@keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-8px)}}@keyframes fade{from{opacity:0;transform:translateY(14px)}to{opacity:1}}.card{animation:fade .6s ease both}.brand{background:linear-gradient(90deg,#0B1F3A,#10B981);-webkit-background-clip:text;color:transparent}.hero{background:linear-gradient(135deg,#102a4c,#10B981);color:#fff;border-radius:20px;padding:28px;margin-top:20px;animation:fade .7s}.hero h1{margin:0 0 8px;font-size:28px}.services{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:16px}.svc{background:#ffffff22;border:1px solid #ffffff33;border-radius:14px;padding:14px;animation:float 4s ease-in-out infinite}.pill{background:#e4f5ed;color:#16764b;padding:8px 12px;border-radius:30px;font-size:12px}.grid{display:grid;grid-template-columns:350px 1fr;gap:18px;margin-top:24px}.card{background:white;border:1px solid #e5e9f0;border-radius:16px;padding:20px;box-shadow:0 5px 20px #16213a08}.card h2{font-size:17px;margin:0 0 16px}label{display:block;font-size:12px;color:#596579;margin:12px 0 6px}input,textarea{width:100%;border:1px solid #dce2eb;border-radius:9px;padding:11px;font:inherit;font-size:13px;background:#fff}textarea{min-height:75px;resize:vertical}button,.btn{border:0;border-radius:9px;padding:11px 14px;background:#0B1F3A;color:white;font:inherit;font-size:13px;cursor:pointer;text-decoration:none;display:inline-block}button:hover,.btn:hover{opacity:.9}.submit{width:100%;margin-top:15px}.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:15px}.stat{background:#f7f9fc;border-radius:11px;padding:13px}.stat strong{display:block;font-size:22px;margin-bottom:4px}.stat span{font-size:11px;color:#687386}.lead{border:1px solid #e8ecf2;border-radius:12px;padding:13px;margin-top:10px}.leadhead{display:flex;justify-content:space-between;gap:10px;align-items:center}.name{font-weight:700}.meta{font-size:11px;color:#718096;margin-top:7px;line-height:1.8}.tag{font-size:10px;padding:5px 8px;border-radius:20px;background:#edf2f8;display:inline-block}.high{background:#fff0e8;color:#b54b16}.normal{background:#eaf4ff;color:#245d9a}.actions{display:flex;gap:7px;align-items:center;margin-top:10px;flex-wrap:wrap}.actions select{width:auto;border:1px solid #dce2eb;border-radius:8px;padding:7px;font:inherit;font-size:11px}.copy{background:#eaf0f8;color:#183d70}.empty{text-align:center;color:#8490a2;padding:35px 10px;font-size:13px}.note{font-size:11px;color:#8993a2;margin-top:15px;line-height:1.7}.toast{margin-top:10px;color:#16764b;font-size:12px;min-height:18px}@media(max-width:800px){.grid{grid-template-columns:1fr}.stats{grid-template-columns:repeat(3,1fr)}}
</style></head><body><main class="wrap">
<header class="top"><div><div class="brand">◆ Saudi Business AI</div><div class="sub">Intelligent Automation Solutions</div><div class="sub">مساعد ذكي لإدارة العملاء ومتابعة الطلبات</div></div><select id="langSwitch" onchange="setLang(this.value)"><option value="ar">AR العربية</option><option value="en">EN English</option><option value="zh">中文 简体中文</option></select><span class="pill">نسخة تجريبية · MVP 0.1</span></header>
<section class="hero"><h1 data-i18n="welcome">أهلاً وسهلاً بك 👋</h1><h1 data-i18n="hero">نربط العميل بالشركة… ونسرّع العمل</h1><p>استقبال الطلبات والشكاوى، تصنيفها تلقائياً، ومتابعتها بلوحة واحدة وتقرير يومي. نسخة أولية قابلة للتطوير — أول الشركات لها تجربة مجانية أسبوع بدون التزام.</p><div class="services"><div class="svc">🤖 وكلاء ذكاء اصطناعي (تجريبي)</div><div class="svc">⚙️ أتمتة الأعمال</div><div class="svc">👥 إدارة العملاء</div><div class="svc">📊 تقارير ذكية</div><div class="svc">🏗️ حلول للشركات الهندسية</div><div class="svc">🔗 ربط الأنظمة والتطبيقات</div><div class="svc">🗄️ تخزين وإدارة بيانات العملاء</div><div class="svc">🤝 أتمتة إجراءات العميل</div></div></section><section class="card" style="margin-top:18px"><h2 data-i18n="home">الرئيسية – Home</h2><p>شركة تقنية متخصصة في حلول الذكاء الاصطناعي وأتمتة الأعمال للشركات السعودية: خدماتنا وحلولنا تقلل العمل اليدوي وتسرّع العمليات وتحسّن خدمة العملاء.</p><a class="btn" href="https://wa.me/966502575887?text=أطلب%20استشارة" data-i18n="consult">اطلب استشارة مجانية</a></section><section class="card" style="margin-top:18px"><h2 data-i18n="services">الخدمات – Services</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033">AI Agents</div><div class="svc" style="background:#f7f9fc;color:#172033">أتمتة العمليات</div><div class="svc" style="background:#f7f9fc;color:#172033">تطوير الأنظمة</div><div class="svc" style="background:#f7f9fc;color:#172033">ربط API</div></div></section><section class="card" style="margin-top:18px"><h2 data-i18n="products">منتجاتنا – Products</h2><p><b>Smart Lead Management Agent</b> — وكيل ذكي يستقبل طلبات العملاء ويصنفها ويتابعها تلقائياً، أول أنظمتنا والقادم أكثر.</p></section><section class="card" style="margin-top:18px"><h2 data-i18n="projects">المشاريع – Projects</h2><p><b>نظام إدارة طلبات العملاء الذكي:</b> يستقبل الطلب، يصنفه حسب النوع والأولوية، يوصله للشركة، والعميل يتابع حالته. التقنيات: Python، FastAPI، ذكاء اصطناعي، قواعد بيانات.</p></section><section class="grid"><div class="card"><h2 data-i18n="addLead">إضافة طلب عميل جديد</h2><form id="leadForm">
<label data-i18n="name">اسم العميل *</label><input name="name" required minlength="2" placeholder="مثال: أحمد محمد">
<label data-i18n="phone">رقم التواصل *</label><input name="phone" required placeholder="05xxxxxxxx">
<label data-i18n="company">الشركة</label><input name="company" placeholder="اسم الشركة (اختياري)">
<label data-i18n="service">الخدمة المطلوبة *</label><input name="service" required placeholder="مثال: تمديد ألياف / صيانة شبكة">
<label data-i18n="details">تفاصيل الطلب</label><textarea name="details" placeholder="اكتب وصفاً مختصراً للطلب، وهل يوجد انقطاع أو حالة عاجلة؟"></textarea>
<button class="submit" type="submit" data-i18n="submit">تحليل الطلب وتسجيله</button><div class="toast" id="toast"></div></form>
<p class="note">يتم تصنيف الطلب وتحديد أولويته وإنشاء مسودة متابعة عربية تلقائياً. لا يتم إرسال أي رسالة للعميل.</p></div>
<div class="card"><div class="leadhead"><h2 data-i18n="leads">طلبات العملاء</h2><a class="btn" href="/api/export.csv" data-i18n="export">تصدير CSV</a></div>
<input id="search" placeholder="ابحث بالاسم أو الخدمة أو الشركة…" oninput="load()" style="margin-bottom:12px"><div class="stats"><div class="stat"><strong id="total">0</strong><span data-i18n="total">كل الطلبات</span></div><div class="stat"><strong id="high">0</strong><span data-i18n="high">أولوية عالية</span></div><div class="stat"><strong id="open">0</strong><span data-i18n="open">طلبات مفتوحة</span></div></div><div id="leads"><div class="empty">لا توجد طلبات بعد. أضف أول طلب لتجربة النظام.</div></div></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="req">طلباتي</h2><p class="sub">طلباتك المسجلة تظهر هنا وفي قائمة الطلبات أعلاه، وتقدر تتابع حالتها أول بأول.</p></section>

<section class="card" style="margin-top:18px"><h2 data-i18n="how">كيف يشتغل؟</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033">1️⃣ العميل يرسل طلبه</div><div class="svc" style="background:#f7f9fc;color:#172033">2️⃣ نصنفه تلقائياً</div><div class="svc" style="background:#f7f9fc;color:#172033">3️⃣ يوصل الشركة جاهز</div><div class="svc" style="background:#f7f9fc;color:#172033">4️⃣ العميل يتابع حالته</div></div></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="faq">أسئلة شائعة</h2><p><b>هل التجربة مجانية؟</b> نعم أسبوع بدون التزام.</p><p><b>لمن الخدمة؟</b> للشركات وأصحاب الشركات.</p><p><b>كيف أبدأ؟</b> تواصل واتساب ونفعّل حسابك.</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="plans">خطط الاشتراك للشركات</h2><div class="services"><div class="svc" style="background:#eaf7f0;color:#172033"><b>تجربة مجانية</b><br>أسبوع كامل<br>بدون التزام</div><div class="svc" style="background:#eaf4ff;color:#172033"><b>الأساسية</b><br>استقبال وتصنيف الطلبات<br>لوحة متابعة</div><div class="svc" style="background:#fff4e5;color:#172033"><b>الاحترافية</b><br>تقارير يومية<br>أتمتة متقدمة</div></div><p class="note">للاشتراك تواصل معنا واتساب، والدفع الإلكتروني قريباً.</p></section>
<section class="card" style="margin-top:18px"><h2>رضا العميل هو الأهم 💚</h2><p>عميلنا العزيز، رضاك هدفنا الأول، وملاحظاتك تساعدنا نطوّر خدمتنا. للشكاوى تواصل مباشرة: <a href="tel:+966502575887">0502575887</a></p></section><section class="card" style="margin-top:18px"><h2 data-i18n="contact">تواصل معنا – Contact</h2><p>اطلب خدمة أو استشارة لشركتك عبر النموذج أعلاه أو واتساب.</p><div class="actions"><a class="btn" href="https://wa.me/966502575887">واتساب</a><a class="btn" href="mailto:nawafmsm18@gmail.com">الإيميل</a><a class="btn" href="tel:+966502575887">اتصال</a><a class="btn" href="https://www.linkedin.com/in/nawaf-mohammed-alsaad-%F0%9F%87%B8%F0%9F%87%A6-52760629b">لينكدإن</a></div><p class="note">المهندس نواف محمد سعد — مؤسس Saudi Business AI</p></section>
<section class="card" style="margin-top:18px"><h2 data-i18n="privacy">خصوصيتك محفوظة 🔒</h2><p>بياناتك تستخدم فقط لمتابعة طلبك وتوصيله للشركة، ولا نشاركها مع أي طرف آخر.</p></section><section class="card" style="margin-top:18px"><h2>قيّم خدمتنا ⭐</h2><p>رأيك يهمنا: شكاوى واقتراحات على رقمي <a href="tel:+966502575887">0502575887</a> أو واتساب.</p><div class="actions"><a class="btn" href="https://wa.me/966502575887?text=عندي%20اقتراح">إرسال اقتراح</a><a class="btn" href="https://wa.me/966502575887?text=عندي%20شكوى">إرسال شكوى</a></div></section><section class="card" style="margin-top:18px"><h2>جرّب النظام بنفسك</h2><p>أضف طلباً من النموذج وشوف تصنيفه ومتابعته مباشرة في Client Dashboard.</p><h3>Automation Calculator</h3><label>طلبات يومياً</label><input id="calcN" type="number" value="20"><label>دقائق لكل طلب يدوياً</label><input id="calcM" type="number" value="10"><button onclick="document.getElementById('calcR').textContent='توفر تقريباً '+Math.round(document.getElementById('calcN').value*document.getElementById('calcM').value*22/60*0.7)+' ساعة شهرياً'">احسب الوقت الموفر</button><p id="calcR"></p></section>
<section class="card" style="margin-top:18px"><h2>Arabic AI Assistant</h2><p>مساعد عربي يجاوب زوار الموقع عن الخدمات والأسعار وطريقة البدء — قريباً، وحالياً جاوبنا واتساب.</p></section>
<section class="card" style="margin-top:18px"><h2>Case Studies</h2><p>مشكلة: طلبات صيانة تضيع بين المكالمات. الحل: استقبال وتصنيف تلقائي ولوحة متابعة وتقرير يومي.</p></section>
<section class="card" style="margin-top:18px"><h2>API Integrations</h2><p>ربط مع واتساب والإيميل وأنظمة الشركات عبر API.</p></section><section class="card" style="margin-top:18px"><h2>AI Lab 🧪 المختبر التقني</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033">AI Customer Support Agent</div><div class="svc" style="background:#f7f9fc;color:#172033">Smart Lead Classification</div><div class="svc" style="background:#f7f9fc;color:#172033">Network Incident Reporting Assistant</div><div class="svc" style="background:#f7f9fc;color:#172033">Automated Technical Reports</div><div class="svc" style="background:#f7f9fc;color:#172033">AI Document Analyzer</div></div><p class="note">تجارب تقنية ننفذها ونطوّرها باستمرار.</p></section><section class="card" style="margin-top:18px"><h2>أقسام ترفع قيمة الموقع</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033"><b>AI Assistant</b><br>يجاوب الزوار ويستقبل الطلبات</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Automation Studio</b><br>بناء تدفقات الأتمتة وربط الأنظمة</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Business Intelligence</b><br>لوحات تحليل ومؤشرات أداء</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Document Intelligence</b><br>تحليل المستندات وتلخيص التقارير</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Developer Portal</b><br>توثيق APIs والتكاملات</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>Client Portal</b><br>متابعة الطلبات والمشاريع والتقارير</div></div></section>
<section class="card" style="margin-top:18px"><h2>إضافات تجارية</h2><div class="actions"><a class="btn" href="https://wa.me/966502575887?text=أطلب%20حل%20تقني">Request a Solution</a><span class="tag">ROI Calculator</span><span class="tag">Pricing</span><span class="tag">Industries</span><span class="tag">Careers</span><span class="tag">مدونة تقنية</span></div></section>
<section class="card" style="margin-top:18px"><h2>مهاراتنا عملياً</h2><div class="services"><div class="svc" style="background:#eaf7f0;color:#172033">AI Agent Playground</div><div class="svc" style="background:#eaf7f0;color:#172033">API Integration Demo</div><div class="svc" style="background:#eaf7f0;color:#172033">Workflow Builder</div><div class="svc" style="background:#eaf7f0;color:#172033">Technical Case Studies</div><div class="svc" style="background:#eaf7f0;color:#172033">System Architecture</div><div class="svc" style="background:#eaf7f0;color:#172033">Live Demo</div></div></section><section class="card" style="margin-top:18px"><h2>Saudi Business AI Labs 🧪</h2><p>مختبر مفتوح لتجاربنا في AI Agents وFDE والأتمتة — واجهتنا التقنية أمام العملاء ومسؤولي التوظيف.</p><p><span class="tag">جاهز: Smart Lead Management Agent</span> <span class="tag">جاهز: الموقع والهوية واللغات الثلاث</span> <span class="tag">قيد التطوير: AI Assistant</span> <span class="tag">قيد التطوير: Developer Portal</span> <span class="tag">قيد التطوير: Client Portal</span> <span class="tag">لاحقاً: الاشتراكات والدفع</span></p></section><section class="card" style="margin-top:18px"><h2>Intelligent Solutions. Real Business Impact.</h2><div class="services"><div class="svc" style="background:#f7f9fc;color:#172033"><b>01 Company</b><br>Home · About · Services · Industries · Contact</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>02 Products</b><br>Lead Management · AI Assistant · Document Intelligence · Business Analytics</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>03 AI Lab</b><br>AI Agents · Automation · Experiments · Live Demos</div><div class="svc" style="background:#f7f9fc;color:#172033"><b>04 Platform</b><br>Client Portal · Developer Portal · Documentation · Account</div></div><p class="note">وكالة تقنية ومنصة SaaS — للشركات الصغيرة والمتوسطة أولاً، ثم الاتصالات والمقاولات والهندسة.</p></section><section class="card" style="margin-top:18px"><h2>نموذج الدخل</h2><p><b>AI Agency:</b> رسوم تنفيذ وتخصيص الحلول للشركات.</p><p><b>SaaS Platform:</b> اشتراكات شهرية أو سنوية للمنتجات.</p><p class="note">الأسعار النهائية بعد اختبار المنتج ومعرفة تكلفة التشغيل وقيمته للعملاء.</p></section></main><script>
const $=s=>document.querySelector(s);
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function load(){if(!document.getElementById('leads'))return;let r=await fetch('/api/leads');if(!r.ok)return;let a=await r.json();let q=($('#search')?.value||'').trim();if(q)a=a.filter(x=>(x.name+x.service+(x.company||'')).includes(q));$('#total').textContent=a.length;$('#high').textContent=a.filter(x=>x.priority==='High').length;$('#open').textContent=a.filter(x=>x.status!=='Closed').length;if(!a.length){$('#leads').innerHTML='<div class="empty">لا توجد طلبات بعد. أضف أول طلب لتجربة النظام.</div>';return;}$('#leads').innerHTML=a.map(x=>`<article class="lead"><div class="leadhead"><span class="name">${esc(x.name)} · ${esc(x.service)}</span><span class="tag ${x.priority==='High'?'high':'normal'}">${x.priority==='High'?'أولوية عالية':'عادي'}</span></div><div class="meta">${esc(x.phone)} · ${esc(x.company||'بدون شركة')}<br>التصنيف: ${esc(x.category)} · الحالة: ${esc(x.status)}</div><div class="actions"><select aria-label="تغيير الحالة" onchange="setStatus(${x.id},this.value)"><option ${x.status==='New'?'selected':''} value="New">جديد</option><option ${x.status==='In Progress'?'selected':''} value="In Progress">قيد المعالجة</option><option ${x.status==='Waiting'?'selected':''} value="Waiting">بانتظار العميل</option><option ${x.status==='Closed'?'selected':''} value="Closed">مغلق</option></select><button class="copy" onclick="copyText(${JSON.stringify(x.follow_up)})">نسخ مسودة المتابعة</button></div></article>`).join('');}
async function setStatus(id,status){await fetch(`/api/leads/${id}/status`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({status})});load();}
async function copyText(t){try{await navigator.clipboard.writeText(t);alert('تم نسخ مسودة المتابعة');}catch(e){alert(t);}}
$('#leadForm').addEventListener('submit',async e=>{e.preventDefault();let data=Object.fromEntries(new FormData(e.target));let r=await fetch('/api/leads',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});if(!r.ok){$('#toast').textContent='تعذر حفظ الطلب. تحقق من البيانات.';return;}e.target.reset();$('#toast').textContent='تم تحليل الطلب وتسجيله بنجاح.';load();});load();
const I18N={
ar:{welcome:'أهلاً وسهلاً بك 👋',hero:'نربط العميل بالشركة… ونسرّع العمل',home:'الرئيسية',services:'الخدمات',products:'منتجاتنا',projects:'المشاريع',contact:'تواصل معنا',req:'طلباتي',plans:'خطط الاشتراك للشركات',addLead:'إضافة طلب عميل جديد',leads:'طلبات العملاء',name:'اسم العميل *',phone:'رقم التواصل *',company:'الشركة',service:'الخدمة المطلوبة *',details:'تفاصيل الطلب',submit:'تحليل الطلب وتسجيله',consult:'اطلب استشارة مجانية',export:'تصدير CSV',total:'كل الطلبات',high:'أولوية عالية',open:'طلبات مفتوحة',how:'كيف يشتغل؟',faq:'أسئلة شائعة',privacy:'خصوصيتك محفوظة 🔒',login:'تسجيل دخول الشركات'},
en:{welcome:'Welcome 👋',hero:'We connect customers to companies and speed up work',home:'Home',services:'Services',products:'Products',projects:'Projects',contact:'Contact',req:'My Requests',plans:'Subscription Plans',addLead:'Add a New Customer Request',leads:'Customer Requests',name:'Customer Name *',phone:'Phone *',company:'Company',service:'Requested Service *',details:'Request Details',submit:'Analyze and Save Request',consult:'Request a Free Consultation',export:'Export CSV',total:'All Requests',high:'High Priority',open:'Open Requests',how:'How It Works',faq:'FAQ',privacy:'Your Privacy Is Protected 🔒',login:'Company Login'},
zh:{welcome:'欢迎 👋',hero:'连接客户与公司，加快工作',home:'首页',services:'服务',products:'我们的产品',projects:'项目',contact:'联系我们',req:'我的请求',plans:'订阅计划',addLead:'添加新客户请求',leads:'客户请求',name:'客户姓名 *',phone:'联系电话 *',company:'公司',service:'所需服务 *',details:'请求详情',submit:'分析并保存请求',consult:'申请免费咨询',export:'导出 CSV',total:'全部请求',high:'高优先级',open:'未关闭请求',how:'如何运作？',faq:'常见问题',privacy:'您的隐私受到保护 🔒',login:'企业登录'}};
function setLang(l){localStorage.setItem('lang',l);document.documentElement.lang=l==='zh'?'zh-CN':l;document.documentElement.dir=l==='ar'?'rtl':'ltr';let sw=document.getElementById('langSwitch');if(sw)sw.value=l;let t=I18N[l]||I18N.ar;document.querySelectorAll('[data-i18n]').forEach(e=>{let k=e.getAttribute('data-i18n');if(t[k])e.textContent=t[k];});}
setLang(localStorage.getItem('lang')||'ar');
</script></body></html>'''

DASHBOARD_HTML = HTML
# Public homepage: company/product info + request form only; no customer list/data.
import re as _re
PUBLIC_HTML = _re.sub(r'<div class="card"><div class="leadhead"><h2[^>]*>طلبات العملاء</h2>.*?</div></section>', '</section>', HTML, flags=_re.S)
PUBLIC_HTML = _re.sub(r'<section class="card" style="margin-top:18px"><h2[^>]*>طلباتي</h2>.*?</section>', '', PUBLIC_HTML, flags=_re.S)
PUBLIC_HTML = PUBLIC_HTML.replace('<title>Saudi Business AI | لوحة التحكم</title>', '<title>Saudi Business AI</title>')
PUBLIC_HTML = PUBLIC_HTML.replace('<span class="pill">', '<a class="btn" href="/login" data-i18n="login">تسجيل دخول الشركات</a><span class="pill">', 1)
