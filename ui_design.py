"""Premium Dark UI/UX design system (Phase 10).

Presentation only: CSS variables, navigation, sidebar, motion and
components injected into existing HTML pages. No business logic, API,
database, payment or AI behaviour lives here.
"""

DESIGN_CSS = r"""
<style id="pd-design-system">
:root{
 --pd-bg:#090F1E;--pd-card:#111827;--pd-surface:#151F32;--pd-primary:#2563EB;
 --pd-sky:#60A5FA;--pd-text:#F3F6FC;--pd-muted:#9FB0C7;--pd-border:#22314D;
 --pd-success:#22C55E;--pd-error:#F87171;--pd-warning:#FACC15;
 --pd-radius:16px;--pd-radius-sm:10px;--pd-space:18px;
 --pd-shadow:0 18px 45px rgba(0,0,0,.38);
 --pd-font:"IBM Plex Sans Arabic","Segoe UI",Tahoma,Arial,"Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif;
 color-scheme:dark;
}
html{scroll-behavior:smooth}
body{background:radial-gradient(900px 480px at 85% -10%,rgba(37,99,235,.28),transparent 60%),radial-gradient(700px 420px at 0% 0%,rgba(96,165,250,.14),transparent 55%),var(--pd-bg)!important;color:var(--pd-text)!important;font-family:var(--pd-font)!important;line-height:1.7}
*{box-sizing:border-box}
a{color:var(--pd-sky)}
.wrap,.container,main{max-width:1180px}
.card,form,section.card,.row,.lead,.stat,.svc,.detail{
 background:linear-gradient(180deg,var(--pd-surface),var(--pd-card))!important;
 border:1px solid var(--pd-border)!important;border-radius:var(--pd-radius)!important;
 box-shadow:var(--pd-shadow);color:var(--pd-text)!important}
.card,.row,.lead,.stat{transition:transform .25s ease,border-color .25s ease,box-shadow .25s ease}
.card:hover,.row:hover,.lead:hover{transform:translateY(-3px);border-color:rgba(96,165,250,.55)!important}
.hero{background:linear-gradient(135deg,#0B1B3A,#123B7A 55%,#2563EB)!important;border:1px solid rgba(96,165,250,.45);border-radius:24px!important;box-shadow:var(--pd-shadow)}
.hero h1{font-size:clamp(28px,5vw,46px);line-height:1.35}
.brand{background:linear-gradient(90deg,#fff,var(--pd-sky))!important;-webkit-background-clip:text;background-clip:text;color:transparent!important}
.sub,.meta,.note,label,p{color:var(--pd-muted)}
h1,h2,h3,b,strong{color:var(--pd-text)}
input,textarea,select{background:#0B1428!important;color:var(--pd-text)!important;border:1px solid var(--pd-border)!important;border-radius:var(--pd-radius-sm)!important;padding:12px 14px!important;font-family:var(--pd-font)!important;min-height:46px}
input:focus,textarea:focus,select:focus{outline:2px solid var(--pd-sky);outline-offset:1px;border-color:var(--pd-primary)!important}
input::placeholder,textarea::placeholder{color:#7286A3}
button,.btn{background:linear-gradient(135deg,var(--pd-primary),#1D4ED8)!important;color:#fff!important;border:1px solid rgba(96,165,250,.5)!important;border-radius:var(--pd-radius-sm)!important;padding:12px 18px!important;font-family:var(--pd-font)!important;cursor:pointer;transition:transform .15s ease,filter .15s ease;min-height:46px;display:inline-flex;align-items:center;justify-content:center;gap:8px;text-decoration:none}
button:hover,.btn:hover{filter:brightness(1.15)}
button:active,.btn:active{transform:scale(.97)}
button:disabled{opacity:.55;cursor:not-allowed}
.pd-btn-ghost{background:transparent!important;border-color:var(--pd-border)!important;color:var(--pd-text)!important}
table{width:100%;border-collapse:collapse;display:block;overflow-x:auto}
th,td{padding:11px 12px;border-bottom:1px solid var(--pd-border);text-align:start;white-space:nowrap}
th{color:var(--pd-sky);font-size:12px;letter-spacing:.02em}
.tag,.pill{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:4px 11px;font-size:11px;font-weight:700;border:1px solid var(--pd-border);background:var(--pd-surface)!important;color:var(--pd-text)!important}
.pd-status-new{border-color:var(--pd-sky)!important}.pd-status-urgent,.high{border-color:var(--pd-error)!important;color:#FCA5A5!important}
.pd-status-review,.pd-status-pending{border-color:var(--pd-warning)!important;color:#FDE68A!important}
.pd-status-accepted,.pd-status-completed{border-color:var(--pd-success)!important;color:#86EFAC!important}
.pd-status-rejected,.pd-status-suspended,.pd-status-expired{border-color:var(--pd-error)!important;color:#FCA5A5!important}
.pd-status-progress{border-color:var(--pd-primary)!important;color:#93C5FD!important}
.warn{background:rgba(250,204,21,.12)!important;border:1px solid var(--pd-warning);color:#FDE68A!important;border-radius:var(--pd-radius-sm);padding:12px}
.toast{border-radius:var(--pd-radius-sm)}
/* Navigation */
.pd-nav{position:sticky;top:0;z-index:60;backdrop-filter:blur(14px);background:rgba(9,15,30,.86);border-bottom:1px solid var(--pd-border)}
.pd-nav-inner{max-width:1180px;margin:auto;display:flex;align-items:center;gap:14px;padding:12px 18px}
.pd-logo{display:flex;align-items:center;gap:10px;font-weight:900;color:#fff;text-decoration:none;white-space:nowrap}
.pd-logo-mark{width:38px;height:38px;border-radius:11px;background:linear-gradient(135deg,var(--pd-primary),var(--pd-sky));display:grid;place-items:center;color:#fff;font-size:19px}
.pd-links{display:flex;align-items:center;gap:4px;margin-inline-start:auto;flex-wrap:wrap}
.pd-links a,.pd-drop>button{background:none!important;border:0!important;color:var(--pd-muted)!important;text-decoration:none;padding:9px 11px!important;min-height:42px;font-size:14px}
.pd-links a:hover,.pd-drop>button:hover{color:#fff!important}
.pd-drop{position:relative}
.pd-menu{position:absolute;top:calc(100% + 8px);inset-inline-start:0;min-width:220px;background:var(--pd-card);border:1px solid var(--pd-border);border-radius:14px;box-shadow:var(--pd-shadow);padding:8px;display:none;z-index:70}
.pd-drop.open .pd-menu{display:block;animation:pdFade .18s ease both}
.pd-menu a{display:flex;padding:10px 12px;border-radius:9px;color:var(--pd-text)!important}
.pd-menu a:hover{background:var(--pd-surface)}
.pd-cta{background:linear-gradient(135deg,var(--pd-primary),#1D4ED8)!important;color:#fff!important;border-radius:10px!important}
.pd-burger{display:none;margin-inline-start:auto}
.pd-lang{background:#0B1428!important;color:var(--pd-text)!important;border:1px solid var(--pd-border);border-radius:10px;min-height:42px;padding:8px!important}
/* Homepage sections */
.pd-section{margin-top:22px;padding:28px}
.pd-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin-top:16px}
.pd-feature{background:var(--pd-card);border:1px solid var(--pd-border);border-radius:var(--pd-radius);padding:20px;transition:transform .25s ease,border-color .25s ease}
.pd-feature:hover{transform:translateY(-4px);border-color:rgba(96,165,250,.6)}
.pd-icon{width:46px;height:46px;border-radius:13px;background:rgba(37,99,235,.18);border:1px solid rgba(96,165,250,.4);display:grid;place-items:center;font-size:21px;margin-bottom:12px}
.pd-steps{counter-reset:pdstep}
.pd-step{position:relative;padding-inline-start:58px}
.pd-step::before{counter-increment:pdstep;content:counter(pdstep);position:absolute;inset-inline-start:16px;top:18px;width:32px;height:32px;border-radius:50%;background:var(--pd-primary);color:#fff;display:grid;place-items:center;font-weight:800}
details.pd-faq{background:var(--pd-card);border:1px solid var(--pd-border);border-radius:14px;padding:16px 18px;margin-top:10px}
details.pd-faq summary{cursor:pointer;font-weight:800;color:var(--pd-text)}
.pd-footer{margin-top:28px;padding:30px 18px;border-top:1px solid var(--pd-border);color:var(--pd-muted)}
.pd-footer-inner{max-width:1180px;margin:auto;display:flex;gap:22px;flex-wrap:wrap;justify-content:space-between}
.pd-footer a{color:var(--pd-muted);text-decoration:none;margin-inline-end:14px}
.pd-footer a:hover{color:#fff}
/* Sidebar dashboards */
.pd-sidebar{position:fixed;inset-block:0;inset-inline-start:0;width:248px;z-index:55;background:rgba(13,22,40,.97);border-inline-end:1px solid var(--pd-border);padding:20px 14px;overflow-y:auto}
.pd-sidebar a{display:flex;gap:10px;align-items:center;color:var(--pd-muted);text-decoration:none;padding:11px 12px;border-radius:11px;margin-top:4px}
.pd-sidebar a:hover,.pd-sidebar a.pd-active{background:var(--pd-surface);color:#fff}
body.pd-has-sidebar{padding-inline-start:248px}
body.pd-has-sidebar .pd-nav{top:0}
.pd-skeleton{border-radius:12px;min-height:74px;background:linear-gradient(100deg,var(--pd-card) 40%,var(--pd-surface) 50%,var(--pd-card) 60%);background-size:200% 100%;animation:pdShimmer 1.3s infinite;margin:12px 0}
@keyframes pdShimmer{to{background-position:-200% 0}}
@keyframes pdFade{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.pd-reveal{animation:pdFade .55s ease both}
.pd-toast{position:fixed;bottom:22px;inset-inline-start:50%;transform:translateX(-50%);z-index:100;background:var(--pd-card);border:1px solid var(--pd-border);color:var(--pd-text);border-radius:13px;padding:13px 18px;box-shadow:var(--pd-shadow);display:none;max-width:92vw}
[dir="rtl"] .pd-toast{transform:translateX(50%)}
.pd-toast.show{display:block;animation:pdFade .2s ease both}
.pd-modal-back{position:fixed;inset:0;background:rgba(3,7,17,.72);z-index:110;display:none;place-items:center;padding:18px}
.pd-modal-back.show{display:grid}
.pd-modal{background:var(--pd-card);border:1px solid var(--pd-border);border-radius:20px;box-shadow:var(--pd-shadow);padding:26px;max-width:440px;width:100%;animation:pdFade .2s ease both}
:focus-visible{outline:2px solid var(--pd-sky);outline-offset:2px}
@media(max-width:1024px){
 body.pd-has-sidebar{padding-inline-start:0}
 .pd-sidebar{transform:translateX(-105%);transition:transform .25s ease;width:min(300px,86vw)}
 [dir="rtl"] .pd-sidebar{transform:translateX(105%)}
 .pd-sidebar.open{transform:none!important;box-shadow:var(--pd-shadow)}
}
@media(max-width:820px){
 .pd-links{display:none;position:absolute;top:100%;inset-inline:0;background:rgba(9,15,30,.98);border-bottom:1px solid var(--pd-border);padding:12px 16px;flex-direction:column;align-items:stretch}
 .pd-links.open{display:flex}
 .pd-links a,.pd-drop>button{width:100%;justify-content:flex-start;font-size:16px}
 .pd-menu{position:static;box-shadow:none;border:0;background:transparent}
 .pd-burger{display:inline-flex}
 .pd-nav-inner{flex-wrap:wrap}
 .grid{grid-template-columns:1fr!important}
 .stats{grid-template-columns:repeat(2,1fr)!important}
 .pd-section{padding:20px}
 button,.btn{min-height:48px}
}
@media(max-width:480px){.stats{grid-template-columns:1fr!important}.hero{padding:22px!important}.pd-logo span{display:none}}
@media(prefers-reduced-motion:reduce){
 *,*::before,*::after{animation-duration:.001s!important;transition-duration:.001s!important;scroll-behavior:auto!important}
}
</style>
"""

DESIGN_JS = r"""
<script id="pd-design-js">
(function(){
"use strict";
var path=location.pathname;
var role=document.body.dataset.pdRole||"public";
function lang(){var l=localStorage.getItem('lang')||document.documentElement.lang||'ar';return ['ar','en','zh'].includes(l)?l:'ar';}
var T={
 ar:{home:'الرئيسية',how:'كيف تعمل المنصة',spec:'التخصصات والخدمات',consult:'الاستشارة الذكية',request:'طلب خدمة',companies:'للشركات',about:'من نحن',login:'تسجيل الدخول',customer:'عميل',company:'شركة',registerCompany:'تسجيل شركة',companyLogin:'دخول الشركات',customerLogin:'دخول العملاء',myRequests:'طلباتي',dashboard:'لوحة التحكم',profile:'ملف الشركة',subscription:'الاشتراك والفواتير',admin:'إدارة المنصة',logout:'تسجيل الخروج',menu:'القائمة',automation:'استوديو الأتمتة',bi:'ذكاء الأعمال',documents:'ذكاء المستندات',developer:'بوابة المطورين',
 heroBadge:'منصة سعودية للذكاء الاصطناعي وأتمتة الأعمال',features:'ماذا تقدم المنصة؟',aiT:'تحليل ذكي للطلبات',aiP:'يحلّل الذكاء الاصطناعي طلبك ويصنّف تخصصه وأولويته ونوعه قبل توجيهه.',consentT:'مشاركة بموافقتك فقط',consentP:'لا تُشارك بياناتك مع أي شركة إلا بموافقتك الصريحة المسجلة، ولثلاث شركات مناسبة كحد أقصى.',freeT:'مجاني للعميل',freeP:'طلب الخدمة والشكوى والاستشارة الخاصة مجانية للعملاء؛ الشركات تدفع اشتراك المنصة.',howT:'كيف تعمل المنصة؟',s1:'أرسل طلبك',s1p:'اختر نوع الطلب والمدينة واكتب التفاصيل.',s2:'التحليل والتصنيف',s2p:'يُصنّف الطلب حسب التخصص والأولوية.',s3:'الموافقة والتوجيه',s3p:'بموافقتك يوجَّه لشركات مناسبة لتخصصه ومدينتك.',s4:'المتابعة',s4p:'تتابع حالة طلبك من حسابك خطوة بخطوة.',specT:'التخصصات والخدمات',compT:'مزايا للشركات',compP:'طلبات مصنفة حسب التخصص والمدينة، لوحة مستقلة لإدارة الطلبات والإشعارات، واشتراكات وفواتير واضحة.',faqT:'أسئلة شائعة',q1:'هل طلب الخدمة مجاني؟',a1:'نعم، العميل لا يدفع رسوماً للمنصة مقابل طلب الخدمة أو الشكوى أو الاستشارة.',q2:'هل تُشارك بياناتي تلقائياً؟',a2:'لا. المشاركة تتطلب موافقتك الصريحة، والاستشارة الخاصة لا تُشارك أبداً.',q3:'كيف تستقبل الشركات الطلبات؟',a3:'بعد التسجيل واعتماد إدارة المنصة وتفعيل الاشتراك، تصلها الطلبات المناسبة لتخصصها ومدينتها.',privacy:'سياسة الخصوصية',terms:'الشروط والأحكام',contact:'التواصل والدعم',rights:'Saudi Business AI — منصة ذكاء اصطناعي وأتمتة أعمال سعودية',confirm:'تأكيد',cancel:'إلغاء'},
 en:{home:'Home',how:'How It Works',spec:'Specialties & Services',consult:'Smart Consultation',request:'Request a Service',companies:'For Companies',about:'About Us',login:'Login',customer:'Customer',company:'Company',registerCompany:'Register a Company',companyLogin:'Company Login',customerLogin:'Customer Login',myRequests:'My Requests',dashboard:'Dashboard',profile:'Company Profile',subscription:'Subscription & Invoices',admin:'Platform Admin',logout:'Logout',menu:'Menu',automation:'Automation Studio',bi:'Business Intelligence',documents:'Document Intelligence',developer:'Developer Portal',
 heroBadge:'A Saudi AI and business automation platform',features:'What the platform offers',aiT:'Smart request analysis',aiP:'AI analyses your request and classifies its specialty, priority and type before routing.',consentT:'Sharing only with your consent',consentP:'Your data is never shared with any company without your explicit recorded consent, to at most three suitable companies.',freeT:'Free for customers',freeP:'Service requests, complaints and private consultations are free for customers; companies pay the platform subscription.',howT:'How it works',s1:'Send your request',s1p:'Choose the request type and city and write the details.',s2:'Analysis & classification',s2p:'The request is classified by specialty and priority.',s3:'Consent & routing',s3p:'With your consent it is routed to companies matching its specialty and your city.',s4:'Tracking',s4p:'Follow your request status from your account.',specT:'Specialties & Services',compT:'Benefits for companies',compP:'Requests classified by specialty and city, an independent dashboard for requests and notifications, and clear subscriptions and invoices.',faqT:'Frequently Asked Questions',q1:'Is requesting a service free?',a1:'Yes. Customers pay no platform fee for service requests, complaints or consultations.',q2:'Is my data shared automatically?',a2:'No. Sharing requires your explicit consent, and private consultations are never shared.',q3:'How do companies receive requests?',a3:'After registration, platform approval and an active subscription, they receive requests matching their specialty and city.',privacy:'Privacy Policy',terms:'Terms & Conditions',contact:'Contact & Support',rights:'Saudi Business AI — a Saudi AI and business automation platform',confirm:'Confirm',cancel:'Cancel'},
 zh:{home:'首页',how:'平台如何运作',spec:'专业与服务',consult:'智能咨询',request:'申请服务',companies:'企业专区',about:'关于我们',login:'登录',customer:'客户',company:'企业',registerCompany:'注册企业',companyLogin:'企业登录',customerLogin:'客户登录',myRequests:'我的申请',dashboard:'控制台',profile:'企业资料',subscription:'订阅与发票',admin:'平台管理',logout:'退出登录',menu:'菜单',automation:'自动化工作室',bi:'商业智能',documents:'文档智能',developer:'开发者门户',
 heroBadge:'沙特人工智能与业务自动化平台',features:'平台提供什么',aiT:'智能分析申请',aiP:'人工智能分析您的申请，并在分配前分类其专业、优先级和类型。',consentT:'仅经您同意共享',consentP:'未经您明确记录的同意，绝不与任何企业共享您的数据，最多三家合适的企业。',freeT:'客户免费',freeP:'服务申请、投诉和私人咨询对客户免费；企业支付平台订阅费。',howT:'平台如何运作',s1:'提交申请',s1p:'选择申请类型和城市并填写详情。',s2:'分析与分类',s2p:'按专业和优先级对申请分类。',s3:'同意与分配',s3p:'经您同意后，分配给符合专业和城市的企业。',s4:'跟踪进度',s4p:'在账户中跟踪申请状态。',specT:'专业与服务',compT:'企业优势',compP:'按专业和城市分类的申请、独立的申请与通知控制台，以及清晰的订阅与发票。',faqT:'常见问题',q1:'申请服务免费吗？',a1:'是的。客户无需为服务申请、投诉或咨询支付平台费用。',q2:'我的数据会自动共享吗？',a2:'不会。共享需要您的明确同意，私人咨询永不共享。',q3:'企业如何接收申请？',a3:'注册、平台审核并订阅生效后，接收符合其专业和城市的申请。',privacy:'隐私政策',terms:'条款与条件',contact:'联系与支持',rights:'Saudi Business AI — 沙特人工智能与业务自动化平台',confirm:'确认',cancel:'取消'}
};
var SPECS={ar:['الاتصالات والشبكات','الدعم الفني','الأمن والمراقبة','الأتمتة والأنظمة الذكية','الصيانة والتشغيل','المقاولات والبنية التحتية','الفوترة والخدمات الإدارية','أخرى'],
en:['Telecommunications & Networks','Technical Support','Security & Surveillance','Automation & Smart Systems','Maintenance & Operations','Contracting & Infrastructure','Billing & Admin Services','Other'],
zh:['电信与网络','技术支持','安防与监控','自动化与智能系统','维护与运营','承包与基础设施','账单与行政服务','其他']};
function el(html){var d=document.createElement('div');d.innerHTML=html;return d.firstElementChild;}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function roleLinks(t){
 if(role==='customer')return '<a href="/customer/requests">'+t.myRequests+'</a><a href="/consultation">'+t.consult+'</a>';
 if(role==='company'||role==='company_admin')return '<a href="/company/dashboard">'+t.dashboard+'</a><a href="/company/profile">'+t.profile+'</a><a href="/company/subscription">'+t.subscription+'</a>';
 if(role==='platform_admin')return '<a href="/admin/dashboard">'+t.admin+'</a>';
 return '';
}
function buildNav(){
 if(document.querySelector('.pd-nav'))return;
 var t=T[lang()];
 var logged=role!=='public';
 var nav=el('<nav class="pd-nav" aria-label="Main"><div class="pd-nav-inner">'
 +'<a class="pd-logo" href="/"><span class="pd-logo-mark">◆</span><span>Saudi Business AI</span></a>'
 +'<button class="pd-burger" type="button" aria-label="'+t.menu+'" aria-expanded="false">☰</button>'
 +'<div class="pd-links">'
 +'<a href="/">'+t.home+'</a><a href="/#how">'+t.how+'</a><a href="/#specialties">'+t.spec+'</a>'
 +'<a href="/consultation">'+t.consult+'</a><a href="/#request">'+t.request+'</a>'
 +'<span class="pd-drop"><button type="button" aria-haspopup="true" aria-expanded="false">'+t.companies+' ▾</button><span class="pd-menu">'
 +'<a href="/company/register">'+t.registerCompany+'</a><a href="/company/login">'+t.companyLogin+'</a>'
 +(role==='company'||role==='company_admin'?'<a href="/company/dashboard">'+t.dashboard+'</a><a href="/company/subscription">'+t.subscription+'</a>':'')
 +'</span></span><a href="/#about">'+t.about+'</a>'+roleLinks(t)
 +(logged?'<form method="post" action="/logout" style="margin:0"><button type="submit" class="pd-btn-ghost">'+t.logout+'</button></form>'
   :'<span class="pd-drop"><button type="button" aria-haspopup="true" aria-expanded="false">'+t.login+' ▾</button><span class="pd-menu">'
    +'<a href="/customer/login">'+t.customerLogin+'</a><a href="/company/login">'+t.companyLogin+'</a></span></span>')
 +'<select class="pd-lang" aria-label="Language"><option value="ar">العربية</option><option value="en">English</option><option value="zh">中文</option></select>'
 +'<a class="pd-cta" href="/#request">'+t.request+'</a>'
 +'</div></div></nav>');
 document.body.prepend(nav);
 var burger=nav.querySelector('.pd-burger'),links=nav.querySelector('.pd-links');
 burger.addEventListener('click',function(){var open=links.classList.toggle('open');burger.setAttribute('aria-expanded',open);});
 nav.querySelectorAll('.pd-drop>button').forEach(function(b){b.addEventListener('click',function(e){e.stopPropagation();var d=b.parentElement,open=d.classList.toggle('open');b.setAttribute('aria-expanded',open);});});
 document.addEventListener('click',function(){nav.querySelectorAll('.pd-drop.open').forEach(function(d){d.classList.remove('open');});});
 var sel=nav.querySelector('.pd-lang');sel.value=lang();
 sel.addEventListener('change',function(){
   localStorage.setItem('lang',sel.value);
   var existing=document.getElementById('langSwitch');
   if(existing&&typeof window.setLang==='function'){existing.value=sel.value;window.setLang(sel.value);refresh();}
   else{var u=new URL(location.href);u.searchParams.set('lang',sel.value);location.href=u.toString();}
 });
}
function buildSidebar(){
 var dash=path.startsWith('/company/dashboard')||path.startsWith('/company/subscription')||path.startsWith('/company/profile')||path==='/automation-studio'||path==='/business-intelligence'||path==='/document-intelligence'||path==='/developer-portal'||path.startsWith('/admin')||path.startsWith('/customer/requests')||path==='/dashboard';
 if(!dash||document.querySelector('.pd-sidebar'))return;
 var t=T[lang()],items=[];
 if(role==='customer')items=[['/customer/requests','▦',t.myRequests],['/#request','＋',t.request],['/consultation','✦',t.consult],['/privacy','🔒',t.privacy]];
 else if(role==='platform_admin')items=[['/admin/dashboard','▦',t.admin],['/admin/companies','🏢',t.companies],['/#request','＋',t.request],['/consultation','✦',t.consult]];
 else items=[['/company/dashboard','▦',t.dashboard],['/company/profile','🏢',t.profile],['/company/subscription','▤',t.subscription],['/automation-studio','⚙',t.automation],['/business-intelligence','▥',t.bi],['/document-intelligence','▧',t.documents],['/developer-portal','⌘',t.developer],['/consultation','✦',t.consult]];
 var side=el('<aside class="pd-sidebar" aria-label="Dashboard"><a class="pd-logo" href="/"><span class="pd-logo-mark">◆</span>Saudi Business AI</a>'
  +items.map(function(i){return '<a href="'+i[0]+'"'+(path===i[0]?' class="pd-active"':'')+'><span aria-hidden="true">'+i[1]+'</span>'+esc(i[2])+'</a>';}).join('')
  +'<form method="post" action="/logout"><button type="submit" class="pd-btn-ghost" style="width:100%;margin-top:14px">'+t.logout+'</button></form></aside>');
 document.body.prepend(side);document.body.classList.add('pd-has-sidebar');
 var burger=document.querySelector('.pd-burger');
 if(burger)burger.addEventListener('click',function(){side.classList.toggle('open');});
}
function homeSections(){
 if(path!=='/')return;
 var t=T[lang()];
 var form=document.getElementById('leadForm');
 if(form){var card=form.closest('.card')||form.parentElement;card.id='request';}
 var hero=document.querySelector('.hero');
 if(hero&&!document.getElementById('pd-home-sections')){
  var badge=el('<p class="tag pd-status-progress">✦ '+esc(t.heroBadge)+'</p>');hero.prepend(badge);
  var cta=el('<div class="actions" style="margin-top:18px"><a class="btn" href="#request">'+esc(t.request)+'</a><a class="btn pd-btn-ghost" href="/company/register">'+esc(t.registerCompany)+'</a><a class="btn pd-btn-ghost" href="/consultation">'+esc(t.consult)+'</a></div>');
  hero.appendChild(cta);
 }
 if(document.getElementById('pd-home-sections'))return;
 var wrap=document.querySelector('.wrap')||document.body;
 var specs=SPECS[lang()].map(function(s){return '<div class="pd-feature"><div class="pd-icon">◆</div><b>'+esc(s)+'</b></div>';}).join('');
 var sec=el('<div id="pd-home-sections">'
 +'<section class="card pd-section pd-reveal" id="about"><h2>'+esc(t.features)+'</h2><div class="pd-grid">'
 +'<div class="pd-feature"><div class="pd-icon">✦</div><b>'+esc(t.aiT)+'</b><p>'+esc(t.aiP)+'</p></div>'
 +'<div class="pd-feature"><div class="pd-icon">🔒</div><b>'+esc(t.consentT)+'</b><p>'+esc(t.consentP)+'</p></div>'
 +'<div class="pd-feature"><div class="pd-icon">✓</div><b>'+esc(t.freeT)+'</b><p>'+esc(t.freeP)+'</p></div></div></section>'
 +'<section class="card pd-section pd-reveal" id="how"><h2>'+esc(t.howT)+'</h2><div class="pd-grid pd-steps">'
 +[['s1','s1p'],['s2','s2p'],['s3','s3p'],['s4','s4p']].map(function(k){return '<div class="pd-feature pd-step"><b>'+esc(t[k[0]])+'</b><p>'+esc(t[k[1]])+'</p></div>';}).join('')
 +'</div></section>'
 +'<section class="card pd-section pd-reveal" id="specialties"><h2>'+esc(t.specT)+'</h2><div class="pd-grid">'+specs+'</div></section>'
 +'<section class="card pd-section pd-reveal"><h2>'+esc(t.compT)+'</h2><p>'+esc(t.compP)+'</p><a class="btn" href="/company/register">'+esc(t.registerCompany)+'</a></section>'
 +'<section class="card pd-section pd-reveal"><h2>'+esc(t.faqT)+'</h2>'
 +[['q1','a1'],['q2','a2'],['q3','a3']].map(function(k){return '<details class="pd-faq"><summary>'+esc(t[k[0]])+'</summary><p>'+esc(t[k[1]])+'</p></details>';}).join('')
 +'</section></div>');
 wrap.appendChild(sec);
 var footer=el('<footer class="pd-footer"><div class="pd-footer-inner"><div><b>Saudi Business AI</b><p>'+esc(t.rights)+'</p></div><div>'
  +'<a href="/privacy">'+esc(t.privacy)+'</a><a href="/terms">'+esc(t.terms)+'</a><a href="/contact">'+esc(t.contact)+'</a>'
  +'<a href="/consultation">'+esc(t.consult)+'</a><a href="/company/register">'+esc(t.registerCompany)+'</a></div></div></footer>');
 document.body.appendChild(footer);
}
var STATUS=[[/عاجل|urgent|紧急/i,'⚠','pd-status-urgent'],[/جديد|new|新/i,'●','pd-status-new'],
[/قيد المراجعة|under review|审核/i,'◐','pd-status-review'],[/مقبول|accepted|已接受/i,'✓','pd-status-accepted'],
[/مرفوض|rejected|已拒绝/i,'✕','pd-status-rejected'],[/قيد التنفيذ|in progress|进行/i,'▶','pd-status-progress'],
[/مكتمل|completed|已完成/i,'✓','pd-status-completed'],[/منتهي|expired|已过期/i,'◷','pd-status-expired'],
[/موقوف|suspended|已暂停/i,'⏸','pd-status-suspended'],[/معلق|pending|待处理/i,'◐','pd-status-pending']];
function decorateStatus(root){
 (root||document).querySelectorAll('.tag,.pill').forEach(function(n){
  if(n.dataset.pdDone)return;var txt=n.textContent.trim();
  for(var i=0;i<STATUS.length;i++){if(STATUS[i][0].test(txt)){n.classList.add(STATUS[i][2]);n.textContent=STATUS[i][1]+' '+txt;break;}}
  n.dataset.pdDone='1';
 });
}
window.pdToast=function(msg,ok){var t=document.querySelector('.pd-toast');if(!t){t=el('<div class="pd-toast" role="status"></div>');document.body.appendChild(t);}t.textContent=(ok===false?'✕ ':'✓ ')+msg;t.style.borderColor=ok===false?'var(--pd-error)':'var(--pd-success)';t.classList.add('show');setTimeout(function(){t.classList.remove('show');},3600);};
window.pdConfirm=function(msg){return new Promise(function(resolve){var t=T[lang()];
 var back=el('<div class="pd-modal-back show" role="dialog" aria-modal="true"><div class="pd-modal"><p>'+esc(msg)+'</p><div class="actions"><button type="button" data-yes>'+esc(t.confirm)+'</button><button type="button" class="pd-btn-ghost" data-no>'+esc(t.cancel)+'</button></div></div></div>');
 document.body.appendChild(back);
 back.querySelector('[data-yes]').onclick=function(){back.remove();resolve(true);};
 back.querySelector('[data-no]').onclick=function(){back.remove();resolve(false);};
 back.addEventListener('click',function(e){if(e.target===back){back.remove();resolve(false);}});
});};
function skeletons(){
 if(!/dashboard|admin|customer\/requests/.test(path))return;
 ['stats','leads','companies','notifications'].forEach(function(id){var n=document.getElementById(id);
  if(n&&!n.children.length&&!n.textContent.trim())n.innerHTML='<div class="pd-skeleton" aria-hidden="true"></div>';});
}
function refresh(){
 document.querySelectorAll('.pd-nav,.pd-sidebar,.pd-footer,#pd-home-sections').forEach(function(n){n.remove();});
 document.body.classList.remove('pd-has-sidebar');
 buildNav();buildSidebar();homeSections();decorateStatus();skeletons();
}
document.addEventListener('DOMContentLoaded',refresh);
if(document.readyState!=='loading')refresh();
new MutationObserver(function(m){m.forEach(function(x){x.addedNodes.forEach(function(n){if(n.nodeType===1)decorateStatus(n.parentElement||document);});});})
 .observe(document.documentElement,{childList:true,subtree:true});
})();
</script>
"""


def inject_design(html: str, role: str = "public") -> str:
    """Inject the design system into an existing HTML page (idempotent)."""
    if "pd-design-system" in html or "<html" not in html:
        return html
    if "</head>" in html:
        html = html.replace("</head>", DESIGN_CSS + "</head>", 1)
    # expose role for role-aware navigation; never grants any permission
    if "<body" in html and "data-pd-role" not in html:
        html = html.replace("<body", f'<body data-pd-role="{role}"', 1)
    if "</body>" in html:
        html = html.replace("</body>", DESIGN_JS + "</body>", 1)
    return html
