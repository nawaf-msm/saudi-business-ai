"""Graphite/sand/signal-teal operations design system.

Design-pattern adaptation (no React dependency): Magic UI-inspired
progress/copy affordances, Motion-style staged transitions,
NumberFlow-style animated statistics, a shared cubic-bezier easing
scale, and Animate UI-inspired accordion/status components. Drag-and-
drop, liquid-glass and decorative random effects are intentionally
rejected: they do not serve this business platform or its identity.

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
 --pd-ease:cubic-bezier(.22,1,.36,1);--pd-ease-out:cubic-bezier(.16,1,.3,1);
 --pd-dur-fast:160ms;--pd-dur:280ms;--pd-dur-slow:380ms;
 --pd-font:"IBM Plex Sans Arabic","Segoe UI",Tahoma,Arial,"Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif;
 color-scheme:dark;
}
html{scroll-behavior:smooth}
body{background:linear-gradient(180deg,#0B1529 0,var(--pd-bg) 420px)!important;color:var(--pd-text)!important;font-family:var(--pd-font)!important;line-height:1.7}
*{box-sizing:border-box}
a{color:var(--pd-sky)}
.wrap,.container,main{max-width:1180px}
.card,form,section.card,.row,.lead,.stat,.svc,.detail{
 background:linear-gradient(180deg,var(--pd-surface),var(--pd-card))!important;
 border:1px solid var(--pd-border)!important;border-radius:var(--pd-radius)!important;
 box-shadow:var(--pd-shadow);color:var(--pd-text)!important}
.card,.row,.lead,.stat{transition:transform var(--pd-dur) var(--pd-ease),border-color var(--pd-dur) var(--pd-ease),box-shadow var(--pd-dur) var(--pd-ease)}
.card:hover,.row:hover,.lead:hover{transform:translateY(-3px);border-color:rgba(96,165,250,.55)!important}
.hero{background:linear-gradient(135deg,#0B1B3A,#123B7A 55%,#2563EB)!important;border:1px solid rgba(96,165,250,.45);border-radius:24px!important;box-shadow:var(--pd-shadow)}
.hero h1{font-size:clamp(28px,5vw,46px);line-height:1.35}
.brand{background:linear-gradient(90deg,#fff,var(--pd-sky))!important;-webkit-background-clip:text;background-clip:text;color:transparent!important}
.sub,.meta,.note,label,p{color:var(--pd-muted)}
h1,h2,h3,b,strong{color:var(--pd-text)}
input,textarea,select{background:#0B1428!important;color:var(--pd-text)!important;border:1px solid var(--pd-border)!important;border-radius:var(--pd-radius-sm)!important;padding:12px 14px!important;font-family:var(--pd-font)!important;min-height:46px}
input:focus,textarea:focus,select:focus{outline:2px solid var(--pd-sky);outline-offset:1px;border-color:var(--pd-primary)!important}
input::placeholder,textarea::placeholder{color:#7286A3}
button,.btn{background:linear-gradient(135deg,var(--pd-primary),#1D4ED8)!important;color:#fff!important;border:1px solid rgba(96,165,250,.5)!important;border-radius:var(--pd-radius-sm)!important;padding:12px 18px!important;font-family:var(--pd-font)!important;cursor:pointer;transition:transform var(--pd-dur-fast) var(--pd-ease),filter var(--pd-dur-fast) var(--pd-ease),border-color var(--pd-dur-fast) var(--pd-ease);min-height:46px;display:inline-flex;align-items:center;justify-content:center;gap:8px;text-decoration:none}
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
.pd-drop.open .pd-menu{display:block;animation:pdFade var(--pd-dur) var(--pd-ease) both}
.pd-menu a{display:flex;padding:10px 12px;border-radius:9px;color:var(--pd-text)!important}
.pd-menu a:hover{background:var(--pd-surface)}
.pd-cta{background:linear-gradient(135deg,var(--pd-primary),#1D4ED8)!important;color:#fff!important;border-radius:10px!important}
.pd-burger{display:none;margin-inline-start:auto}
.pd-lang{background:#0B1428!important;color:var(--pd-text)!important;border:1px solid var(--pd-border);border-radius:10px;min-height:42px;padding:8px!important}
/* Homepage sections */
.pd-section{margin-top:22px;padding:28px}
.pd-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin-top:16px}
.pd-feature{background:var(--pd-card);border:1px solid var(--pd-border);border-radius:var(--pd-radius);padding:20px;transition:transform var(--pd-dur) var(--pd-ease),border-color var(--pd-dur) var(--pd-ease)}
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
.pd-reveal{animation:pdFade var(--pd-dur-slow) var(--pd-ease-out) both}
.pd-toast{position:fixed;bottom:22px;inset-inline-start:50%;transform:translateX(-50%);z-index:100;background:var(--pd-card);border:1px solid var(--pd-border);color:var(--pd-text);border-radius:13px;padding:13px 18px;box-shadow:var(--pd-shadow);display:none;max-width:92vw}
[dir="rtl"] .pd-toast{transform:translateX(50%)}
.pd-toast.show{display:block;animation:pdFade var(--pd-dur) var(--pd-ease) both}
.pd-modal-back{position:fixed;inset:0;background:rgba(3,7,17,.72);z-index:110;display:none;place-items:center;padding:18px}
.pd-modal-back.show{display:grid}
.pd-modal{background:var(--pd-card);border:1px solid var(--pd-border);border-radius:20px;box-shadow:var(--pd-shadow);padding:26px;max-width:440px;width:100%;animation:pdFade var(--pd-dur) var(--pd-ease) both}
:focus-visible{outline:2px solid var(--pd-sky);outline-offset:2px}
@media(max-width:1024px){
 body.pd-has-sidebar{padding-inline-start:0}
 .pd-sidebar{transform:translateX(-105%);transition:transform var(--pd-dur) var(--pd-ease);width:min(300px,86vw)}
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

/* Adapted component patterns: progress, copy, number flow, reveal */
.pd-scroll-progress{position:fixed;inset-block-start:0;inset-inline-start:0;height:3px;width:0;z-index:120;background:linear-gradient(90deg,var(--pd-primary),var(--pd-sky));transform-origin:left;pointer-events:none}
[dir="rtl"] .pd-scroll-progress{transform-origin:right}
.pd-progress{height:8px;border-radius:999px;background:#0B1428;border:1px solid var(--pd-border);overflow:hidden}
.pd-progress>span{display:block;height:100%;width:0;border-radius:inherit;background:linear-gradient(90deg,var(--pd-primary),var(--pd-sky));transition:width var(--pd-dur-slow) var(--pd-ease-out)}
.pd-copy{position:relative}
.pd-copy-btn{position:absolute;inset-block-start:8px;inset-inline-end:8px;min-height:36px;padding:6px 10px!important;font-size:12px;z-index:2}
.pd-copy-btn[data-copied="true"]{border-color:var(--pd-success)!important}
.pd-number{font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.pd-icon svg,.pd-logo-mark svg,.pd-sidebar svg,.pd-status-icon svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.pd-logo-mark svg{width:22px;height:22px}
.pd-sidebar a>span:first-child{display:grid;place-items:center;width:24px;height:24px;flex:0 0 24px}
.pd-status-icon{display:inline-grid;place-items:center;width:16px;height:16px}
.pd-status-icon svg{width:14px;height:14px}
.pd-skip{position:fixed;inset-block-start:-60px;inset-inline-start:16px;z-index:130;background:var(--pd-primary);color:#fff;padding:10px 14px;border-radius:0 0 10px 10px;transition:inset-block-start var(--pd-dur) var(--pd-ease)}
.pd-skip:focus{inset-block-start:0}
.pd-reveal{opacity:0;transform:translateY(14px);transition:opacity var(--pd-dur-slow) var(--pd-ease-out),transform var(--pd-dur-slow) var(--pd-ease-out);transition-delay:calc(var(--pd-index,0)*60ms)}
.pd-reveal.pd-inview{opacity:1;transform:none}
details.pd-faq summary{list-style:none;display:flex;justify-content:space-between;gap:14px;align-items:center}
details.pd-faq summary::-webkit-details-marker{display:none}
details.pd-faq summary::after{content:"+";color:var(--pd-sky);font-size:20px;transition:transform var(--pd-dur) var(--pd-ease)}
details.pd-faq[open] summary::after{transform:rotate(45deg)}
.pd-modal{animation:pdModal var(--pd-dur) var(--pd-ease) both}
@keyframes pdModal{from{opacity:0;transform:translateY(10px) scale(.98)}to{opacity:1;transform:none}}
@media(prefers-reduced-motion:reduce){.pd-reveal{opacity:1;transform:none}.pd-scroll-progress{display:none}}
@media(prefers-reduced-motion:reduce){
 *,*::before,*::after{animation-duration:.001s!important;transition-duration:.001s!important;scroll-behavior:auto!important}
}

/* Live sky / weather (Open-Meteo), technical SaaS identity retained */
body[data-sky="day"]{background:linear-gradient(180deg,#123B7A 0,#0B1B3A 360px,var(--pd-bg) 760px)!important}
body[data-sky="dawn"],body[data-sky="dusk"]{background:linear-gradient(180deg,#3B2A5E 0,#123B7A 380px,var(--pd-bg) 780px)!important}
body[data-sky="night"]{background:linear-gradient(180deg,#050A18 0,var(--pd-bg) 520px)!important}
.hero{position:relative;overflow:hidden}
.hero::before{content:"";position:absolute;inset:0;background:radial-gradient(circle at var(--pd-sun-x,80%) var(--pd-sun-y,10%),rgba(250,204,21,.28),transparent 34%),linear-gradient(120deg,transparent,rgba(96,165,250,.12),transparent);pointer-events:none}
.hero>*{position:relative;z-index:1}
.pd-sky{margin-top:20px;background:rgba(9,15,30,.58);border:1px solid rgba(96,165,250,.45);border-radius:18px;padding:16px;backdrop-filter:blur(10px)}
.pd-sky-top{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.pd-temp{font-size:34px;font-weight:900;color:#fff;font-variant-numeric:tabular-nums}
.pd-sky-meta{color:#DCE8FA;font-size:13px}
.pd-sky-controls{display:flex;gap:8px;flex-wrap:wrap}.pd-sky-controls select{min-height:42px}
.pd-arc{position:relative;height:92px;margin-top:8px;border-bottom:1px solid rgba(147,197,253,.45);overflow:hidden}
.pd-arc::before{content:"";position:absolute;inset:18px 4% -70px;border:1px dashed rgba(147,197,253,.55);border-radius:50%}
.pd-sun,.pd-moon{position:absolute;width:34px;height:34px;border-radius:50%;transform:translate(-50%,-50%);transition:left 380ms var(--pd-ease),top 380ms var(--pd-ease)}
.pd-sun{background:radial-gradient(circle,#FFF7CC,#FACC15 58%,#F59E0B);box-shadow:0 0 28px rgba(250,204,21,.85)}
.pd-moon{background:radial-gradient(circle at 35% 35%,#fff,#CBD5E1 65%,#94A3B8);box-shadow:0 0 22px rgba(226,232,240,.7);display:none}
.pd-stars{position:absolute;inset:0;display:none;background-image:radial-gradient(circle,#fff 1px,transparent 1.5px),radial-gradient(circle,#BFDBFE 1px,transparent 1.5px);background-size:72px 48px,113px 67px;opacity:.75}
body[data-sky="night"] .pd-stars,body[data-sky="night"] .pd-moon{display:block}
body[data-sky="night"] .pd-sun{display:none}
@media(prefers-reduced-motion:reduce){.pd-sun,.pd-moon{transition:none}}

/* Text motion: flow, word wheel, soft reveal, scroll fill, underline, button fill.
   Whole Arabic words only (never split letters, joining/diacritics preserved). */
.pd-flow-text{background:linear-gradient(90deg,#fff 0%,#BFDBFE 30%,var(--pd-sky) 50%,#fff 75%,#BFDBFE 100%);background-size:220% 100%;-webkit-background-clip:text;background-clip:text;color:transparent!important;animation:pdFlow 9s linear infinite}
@keyframes pdFlow{to{background-position:-220% 0}}
.pd-wordwheel{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:14px;font-weight:800;color:#DCE8FA}
.pd-wheel{display:inline-block;height:1.9em;overflow:hidden;vertical-align:bottom;border:1px solid rgba(96,165,250,.5);border-radius:999px;padding:0 16px;background:rgba(9,15,30,.55)}
.pd-wheel-track{display:flex;flex-direction:column;animation:pdWheel 10.4s var(--pd-ease) infinite}
.pd-wheel-track span{display:block;height:1.9em;line-height:1.9em;white-space:nowrap;color:#fff}
@keyframes pdWheel{0%,20%{transform:translateY(0)}25%,45%{transform:translateY(-1.9em)}50%,70%{transform:translateY(-3.8em)}75%,95%{transform:translateY(-5.7em)}100%{transform:translateY(-7.6em)}}
.pd-section.pd-reveal,.pd-feature.pd-reveal{filter:blur(5px);transition:opacity var(--pd-dur-slow) var(--pd-ease-out),transform var(--pd-dur-slow) var(--pd-ease-out),filter var(--pd-dur-slow) var(--pd-ease-out);transition-delay:calc(var(--pd-index,0)*60ms)}
.pd-section.pd-reveal.pd-inview,.pd-feature.pd-reveal.pd-inview{filter:blur(0)}
.pd-scroll-fill{background:linear-gradient(90deg,var(--pd-text) var(--pd-fill,0%),#5B7296 var(--pd-fill,0%));-webkit-background-clip:text;background-clip:text;color:transparent!important}
[dir="rtl"] .pd-scroll-fill{background:linear-gradient(270deg,var(--pd-text) var(--pd-fill,0%),#5B7296 var(--pd-fill,0%));-webkit-background-clip:text;background-clip:text}
.pd-links a,.pd-footer a,.pd-sidebar a{background-image:linear-gradient(currentColor,currentColor);background-repeat:no-repeat;background-size:0% 2px;background-position:0 100%;transition:background-size var(--pd-dur) var(--pd-ease),color var(--pd-dur) var(--pd-ease)}
[dir="rtl"] .pd-links a,[dir="rtl"] .pd-footer a,[dir="rtl"] .pd-sidebar a{background-position:100% 100%}
.pd-links a:hover,.pd-links a:focus-visible,.pd-footer a:hover,.pd-footer a:focus-visible,.pd-sidebar a:hover,.pd-sidebar a:focus-visible,.pd-sidebar a.pd-active{background-size:100% 2px}
button,.btn{position:relative;overflow:hidden;isolation:isolate}
button::before,.btn::before{content:"";position:absolute;inset:0;z-index:-1;background:linear-gradient(90deg,rgba(96,165,250,.0),rgba(147,197,253,.45),rgba(96,165,250,.0));transform:translateX(-101%);transition:transform var(--pd-dur-slow) var(--pd-ease)}
[dir="rtl"] button::before,[dir="rtl"] .btn::before{transform:translateX(101%)}
button:hover::before,.btn:hover::before,button:focus-visible::before,.btn:focus-visible::before{transform:translateX(0)}
.pd-btn-ghost::before{background:var(--pd-primary)}
.pd-btn-ghost:hover,.pd-btn-ghost:focus-visible{color:#fff!important}
@media(prefers-reduced-motion:reduce){
 .pd-flow-text{animation:none;background-position:0 0}
 .pd-wheel-track{animation:none;transform:none}
 .pd-section.pd-reveal,.pd-feature.pd-reveal{filter:none}
 .pd-scroll-fill{--pd-fill:100%}
 button::before,.btn::before{display:none}
 .pd-links a,.pd-footer a,.pd-sidebar a{transition:none}
}

/* Ultimate redesign: graphite / sand / signal-teal operations identity.
   Deliberately not a purple-blue SaaS template: flat surfaces, blueprint
   grid, squared geometry, tabular data, one restrained signal color. */
:root{
 --pd-bg:#0C0F0D;--pd-card:#141815;--pd-surface:#1A1F1B;--pd-primary:#0F766E;
 --pd-sky:#2DD4BF;--pd-text:#F4F1E8;--pd-muted:#B8B4A6;--pd-border:#2E352F;
 --pd-success:#4ADE80;--pd-error:#FB7185;--pd-warning:#FBBF24;
 --pd-sand:#D6C48F;--pd-radius:8px;--pd-radius-sm:6px;
 --pd-shadow:0 10px 28px rgba(0,0,0,.32);
}
body{background:
 linear-gradient(rgba(214,196,143,.035) 1px,transparent 1px),
 linear-gradient(90deg,rgba(214,196,143,.035) 1px,transparent 1px),
 var(--pd-bg)!important;background-size:44px 44px,44px 44px,auto!important}
body[data-sky]{background:
 linear-gradient(rgba(214,196,143,.035) 1px,transparent 1px),
 linear-gradient(90deg,rgba(214,196,143,.035) 1px,transparent 1px),
 var(--pd-bg)!important;background-size:44px 44px,44px 44px,auto!important}
.card,form,section.card,.row,.lead,.stat,.svc,.detail{
 background:var(--pd-card)!important;border:1px solid var(--pd-border)!important;
 border-radius:var(--pd-radius)!important;box-shadow:none}
.card:hover,.row:hover,.lead:hover{transform:none;border-color:rgba(45,212,191,.55)!important}
.hero{background:#101511!important;border:1px solid var(--pd-border)!important;
 border-inline-start:4px solid var(--pd-sand)!important;border-radius:8px!important;box-shadow:none}
.hero::before{background:linear-gradient(90deg,transparent,rgba(45,212,191,.07),transparent)}
.hero h1{font-size:clamp(27px,4.4vw,42px);letter-spacing:0}
.brand{background:none!important;color:var(--pd-text)!important;-webkit-text-fill-color:currentColor}
button,.btn{background:var(--pd-primary)!important;border:1px solid #14B8A6!important;
 border-radius:6px!important;color:#ECFDF5!important}
button:hover,.btn:hover{filter:brightness(1.12)}
.pd-btn-ghost{background:transparent!important;color:var(--pd-text)!important}
input,textarea,select{background:#0E120F!important;border-radius:6px!important}
.pd-nav{background:rgba(12,15,13,.94);border-bottom:1px solid var(--pd-border)}
.pd-logo-mark{background:var(--pd-sand);color:#141815;border-radius:6px}
.pd-cta{background:var(--pd-primary)!important;border-radius:6px!important}
.pd-feature,.pd-sky,details.pd-faq{background:var(--pd-card);border-radius:8px}
.pd-icon{background:rgba(45,212,191,.1);border-color:rgba(45,212,191,.35);border-radius:6px;color:var(--pd-sky)}
.pd-step::before{background:var(--pd-sand);color:#141815;border-radius:6px}
.tag,.pill{border-radius:4px;background:#0E120F!important}
.pd-sidebar{background:#0E120F;border-inline-end:1px solid var(--pd-border)}
.pd-sidebar a{border-radius:6px}
.pd-menu,.pd-modal,.pd-toast{border-radius:8px}
h1,h2,h3{letter-spacing:0}
.ops-shell{max-width:1180px;margin:auto;padding:28px 18px 48px}
.ops-head{display:flex;justify-content:space-between;gap:20px;flex-wrap:wrap;
 border-bottom:1px solid var(--pd-border);padding-bottom:20px;margin-bottom:20px}
.ops-head nav{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start}
.ops-kicker{color:var(--pd-sand);font-size:12px;font-weight:800;letter-spacing:.14em}
.ops-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}
.ops-agents{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}
.ops-agent{border:1px solid var(--pd-border);border-radius:8px;padding:16px;background:#101511}
.ops-agent select{margin-inline-start:8px}
@media(max-width:640px){.ops-shell{padding:18px 12px 36px}.ops-head{display:block}
 .ops-head nav{margin-top:14px}.ops-grid{grid-template-columns:repeat(2,1fr)}}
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
 heroBadge:'منصة سعودية للذكاء الاصطناعي وأتمتة الأعمال',features:'ماذا تقدم المنصة؟',aiT:'تحليل ذكي للطلبات',aiP:'يحلّل الذكاء الاصطناعي طلبك ويصنّف تخصصه وأولويته ونوعه قبل توجيهه.',consentT:'مشاركة بموافقتك فقط',consentP:'لا تُشارك بياناتك مع أي شركة إلا بموافقتك الصريحة المسجلة، ولثلاث شركات مناسبة كحد أقصى.',freeT:'مجاني للعميل',freeP:'طلب الخدمة والشكوى والاستشارة الخاصة مجانية للعملاء؛ الشركات تدفع اشتراك المنصة.',howT:'كيف تعمل المنصة؟',s1:'أرسل طلبك',s1p:'اختر نوع الطلب والمدينة واكتب التفاصيل.',s2:'التحليل والتصنيف',s2p:'يُصنّف الطلب حسب التخصص والأولوية.',s3:'الموافقة والتوجيه',s3p:'بموافقتك يوجَّه لشركات مناسبة لتخصصه ومدينتك.',s4:'المتابعة',s4p:'تتابع حالة طلبك من حسابك خطوة بخطوة.',specT:'التخصصات والخدمات',compT:'مزايا للشركات',compP:'طلبات مصنفة حسب التخصص والمدينة، لوحة مستقلة لإدارة الطلبات والإشعارات، واشتراكات وفواتير واضحة.',faqT:'أسئلة شائعة',q1:'هل طلب الخدمة مجاني؟',a1:'نعم، العميل لا يدفع رسوماً للمنصة مقابل طلب الخدمة أو الشكوى أو الاستشارة.',q2:'هل تُشارك بياناتي تلقائياً؟',a2:'لا. المشاركة تتطلب موافقتك الصريحة، والاستشارة الخاصة لا تُشارك أبداً.',q3:'كيف تستقبل الشركات الطلبات؟',a3:'بعد التسجيل واعتماد إدارة المنصة وتفعيل الاشتراك، تصلها الطلبات المناسبة لتخصصها ومدينتها.',privacy:'سياسة الخصوصية',terms:'الشروط والأحكام',contact:'التواصل والدعم',rights:'Saudi Business AI — منصة ذكاء اصطناعي وأتمتة أعمال سعودية',confirm:'تأكيد',cancel:'إلغاء',copy:'نسخ',copied:'تم النسخ',skip:'تخطي إلى المحتوى'},
 en:{home:'Home',how:'How It Works',spec:'Specialties & Services',consult:'Smart Consultation',request:'Request a Service',companies:'For Companies',about:'About Us',login:'Login',customer:'Customer',company:'Company',registerCompany:'Register a Company',companyLogin:'Company Login',customerLogin:'Customer Login',myRequests:'My Requests',dashboard:'Dashboard',profile:'Company Profile',subscription:'Subscription & Invoices',admin:'Platform Admin',logout:'Logout',menu:'Menu',automation:'Automation Studio',bi:'Business Intelligence',documents:'Document Intelligence',developer:'Developer Portal',
 heroBadge:'A Saudi AI and business automation platform',features:'What the platform offers',aiT:'Smart request analysis',aiP:'AI analyses your request and classifies its specialty, priority and type before routing.',consentT:'Sharing only with your consent',consentP:'Your data is never shared with any company without your explicit recorded consent, to at most three suitable companies.',freeT:'Free for customers',freeP:'Service requests, complaints and private consultations are free for customers; companies pay the platform subscription.',howT:'How it works',s1:'Send your request',s1p:'Choose the request type and city and write the details.',s2:'Analysis & classification',s2p:'The request is classified by specialty and priority.',s3:'Consent & routing',s3p:'With your consent it is routed to companies matching its specialty and your city.',s4:'Tracking',s4p:'Follow your request status from your account.',specT:'Specialties & Services',compT:'Benefits for companies',compP:'Requests classified by specialty and city, an independent dashboard for requests and notifications, and clear subscriptions and invoices.',faqT:'Frequently Asked Questions',q1:'Is requesting a service free?',a1:'Yes. Customers pay no platform fee for service requests, complaints or consultations.',q2:'Is my data shared automatically?',a2:'No. Sharing requires your explicit consent, and private consultations are never shared.',q3:'How do companies receive requests?',a3:'After registration, platform approval and an active subscription, they receive requests matching their specialty and city.',privacy:'Privacy Policy',terms:'Terms & Conditions',contact:'Contact & Support',rights:'Saudi Business AI — a Saudi AI and business automation platform',confirm:'Confirm',cancel:'Cancel',copy:'Copy',copied:'Copied',skip:'Skip to content'},
 zh:{home:'首页',how:'平台如何运作',spec:'专业与服务',consult:'智能咨询',request:'申请服务',companies:'企业专区',about:'关于我们',login:'登录',customer:'客户',company:'企业',registerCompany:'注册企业',companyLogin:'企业登录',customerLogin:'客户登录',myRequests:'我的申请',dashboard:'控制台',profile:'企业资料',subscription:'订阅与发票',admin:'平台管理',logout:'退出登录',menu:'菜单',automation:'自动化工作室',bi:'商业智能',documents:'文档智能',developer:'开发者门户',
 heroBadge:'沙特人工智能与业务自动化平台',features:'平台提供什么',aiT:'智能分析申请',aiP:'人工智能分析您的申请，并在分配前分类其专业、优先级和类型。',consentT:'仅经您同意共享',consentP:'未经您明确记录的同意，绝不与任何企业共享您的数据，最多三家合适的企业。',freeT:'客户免费',freeP:'服务申请、投诉和私人咨询对客户免费；企业支付平台订阅费。',howT:'平台如何运作',s1:'提交申请',s1p:'选择申请类型和城市并填写详情。',s2:'分析与分类',s2p:'按专业和优先级对申请分类。',s3:'同意与分配',s3p:'经您同意后，分配给符合专业和城市的企业。',s4:'跟踪进度',s4p:'在账户中跟踪申请状态。',specT:'专业与服务',compT:'企业优势',compP:'按专业和城市分类的申请、独立的申请与通知控制台，以及清晰的订阅与发票。',faqT:'常见问题',q1:'申请服务免费吗？',a1:'是的。客户无需为服务申请、投诉或咨询支付平台费用。',q2:'我的数据会自动共享吗？',a2:'不会。共享需要您的明确同意，私人咨询永不共享。',q3:'企业如何接收申请？',a3:'注册、平台审核并订阅生效后，接收符合其专业和城市的申请。',privacy:'隐私政策',terms:'条款与条件',contact:'联系与支持',rights:'Saudi Business AI — 沙特人工智能与业务自动化平台',confirm:'确认',cancel:'取消',copy:'复制',copied:'已复制',skip:'跳到内容'}
};
var SPECS={ar:['الاتصالات والشبكات','الدعم الفني','الأمن والمراقبة','الأتمتة والأنظمة الذكية','الصيانة والتشغيل','المقاولات والبنية التحتية','الفوترة والخدمات الإدارية','أخرى'],
en:['Telecommunications & Networks','Technical Support','Security & Surveillance','Automation & Smart Systems','Maintenance & Operations','Contracting & Infrastructure','Billing & Admin Services','Other'],
zh:['电信与网络','技术支持','安防与监控','自动化与智能系统','维护与运营','承包与基础设施','账单与行政服务','其他']};
function el(html){var d=document.createElement('div');d.innerHTML=html;return d.firstElementChild;}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}

var ICONS={
 logo:'<path d="M12 3l7 9-7 9-7-9z"/><path d="M12 8l3 4-3 4-3-4z"/>',
 menu:'<path d="M4 7h16M4 12h16M4 17h16"/>', chevron:'<path d="m6 9 6 6 6-6"/>',
 grid:'<rect x="4" y="4" width="7" height="7" rx="1"/><rect x="13" y="4" width="7" height="7" rx="1"/><rect x="4" y="13" width="7" height="7" rx="1"/><rect x="13" y="13" width="7" height="7" rx="1"/>',
 plus:'<path d="M12 5v14M5 12h14"/>', spark:'<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l3 3M15 15l3 3M18 6l-3 3M9 15l-3 3"/>',
 shield:'<path d="M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6z"/><path d="m9 12 2 2 4-4"/>',
 building:'<path d="M5 21V5a2 2 0 0 1 2-2h7a2 2 0 0 1 2 2v16"/><path d="M16 9h3v12M3 21h18M8 7h2m-2 4h2m-2 4h2"/>',
 invoice:'<path d="M7 3h10v18l-2-1.5L13 21l-1-1.5L10 21l-2-1.5L7 21z"/><path d="M10 8h4m-4 4h4"/>',
 gear:'<circle cx="12" cy="12" r="3"/><path d="M12 3v3m0 12v3M3 12h3m12 0h3M6 6l2 2m8 8 2 2m0-12-2 2M8 16l-2 2"/>',
 chart:'<path d="M4 20V10m6 10V4m6 16v-7m4 7H2"/>', doc:'<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v5h5M10 13h5m-5 4h5"/>',
 code:'<path d="m8 8-4 4 4 4m8-8 4 4-4 4M14 4l-4 16"/>',
 check:'<path d="m5 12 4 4L19 6"/>', x:'<path d="m6 6 12 12M18 6 6 18"/>',
 alert:'<path d="M12 4 3 20h18z"/><path d="M12 10v4m0 3v.1"/>', clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
 pause:'<path d="M9 5v14m6-14v14"/>', play:'<path d="m8 5 11 7-11 7z"/>',
 dot:'<circle cx="12" cy="12" r="4"/>', half:'<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z"/>'
};
function icon(name,cls){return '<span class="'+(cls||'pd-status-icon')+'" aria-hidden="true"><svg viewBox="0 0 24 24" focusable="false">'+(ICONS[name]||ICONS.dot)+'</svg></span>';}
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
 +'<a class="pd-logo" href="/"><span class="pd-logo-mark">'+icon('logo','')+'</span><span>Saudi Business AI</span></a>'
 +'<button class="pd-burger" type="button" aria-label="'+t.menu+'" aria-expanded="false">'+icon('menu','')+'</button>'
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
 if(role==='customer')items=[['/customer/requests','grid',t.myRequests],['/#request','plus',t.request],['/consultation','spark',t.consult],['/privacy','shield',t.privacy]];
 else if(role==='platform_admin')items=[['/admin/dashboard','grid',t.admin],['/admin/companies','building',t.companies],['/#request','plus',t.request],['/consultation','spark',t.consult]];
 else items=[['/company/dashboard','grid',t.dashboard],['/company/profile','building',t.profile],['/company/subscription','invoice',t.subscription],['/automation-studio','gear',t.automation],['/business-intelligence','chart',t.bi],['/document-intelligence','doc',t.documents],['/developer-portal','code',t.developer],['/consultation','spark',t.consult]];
 var side=el('<aside class="pd-sidebar" aria-label="Dashboard"><a class="pd-logo" href="/"><span class="pd-logo-mark">'+icon('logo','')+'</span>Saudi Business AI</a>'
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
  var badge=el('<p class="tag pd-status-progress">'+icon('spark')+' '+esc(t.heroBadge)+'</p>');hero.prepend(badge);
  var cta=el('<div class="actions" style="margin-top:18px"><a class="btn" href="#request">'+esc(t.request)+'</a><a class="btn pd-btn-ghost" href="/company/register">'+esc(t.registerCompany)+'</a><a class="btn pd-btn-ghost" href="/consultation">'+esc(t.consult)+'</a></div>');
  hero.appendChild(cta);
 }
 if(document.getElementById('pd-home-sections'))return;
 var wrap=document.querySelector('.wrap')||document.body;
 var specs=SPECS[lang()].map(function(s){return '<div class="pd-feature"><div class="pd-icon">'+icon('logo','')+'</div><b>'+esc(s)+'</b></div>';}).join('');
 var sec=el('<div id="pd-home-sections">'
 +'<section class="card pd-section pd-reveal" id="about"><h2>'+esc(t.features)+'</h2><div class="pd-grid">'
 +'<div class="pd-feature"><div class="pd-icon">'+icon('spark','')+'</div><b>'+esc(t.aiT)+'</b><p>'+esc(t.aiP)+'</p></div>'
 +'<div class="pd-feature"><div class="pd-icon">'+icon('shield','')+'</div><b>'+esc(t.consentT)+'</b><p>'+esc(t.consentP)+'</p></div>'
 +'<div class="pd-feature"><div class="pd-icon">'+icon('check','')+'</div><b>'+esc(t.freeT)+'</b><p>'+esc(t.freeP)+'</p></div></div></section>'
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
var STATUS=[[/عاجل|urgent|紧急/i,'alert','pd-status-urgent'],[/جديد|new|新/i,'dot','pd-status-new'],
[/قيد المراجعة|under review|审核/i,'half','pd-status-review'],[/مقبول|accepted|已接受/i,'check','pd-status-accepted'],
[/مرفوض|rejected|已拒绝/i,'x','pd-status-rejected'],[/قيد التنفيذ|in progress|进行/i,'play','pd-status-progress'],
[/مكتمل|completed|已完成/i,'check','pd-status-completed'],[/منتهي|expired|已过期/i,'clock','pd-status-expired'],
[/موقوف|suspended|已暂停/i,'pause','pd-status-suspended'],[/معلق|pending|待处理/i,'half','pd-status-pending']];
function decorateStatus(root){
 (root||document).querySelectorAll('.tag,.pill').forEach(function(n){
  if(n.dataset.pdDone)return;var txt=n.textContent.trim();
  for(var i=0;i<STATUS.length;i++){if(STATUS[i][0].test(txt)){n.classList.add(STATUS[i][2]);n.innerHTML=icon(STATUS[i][1])+'<span>'+esc(txt)+'</span>';break;}}
  n.dataset.pdDone='1';
 });
}
window.pdToast=function(msg,ok){var t=document.querySelector('.pd-toast');if(!t){t=el('<div class="pd-toast" role="status"></div>');document.body.appendChild(t);}t.innerHTML=icon(ok===false?'x':'check')+' '+esc(msg);t.style.borderColor=ok===false?'var(--pd-error)':'var(--pd-success)';t.classList.add('show');setTimeout(function(){t.classList.remove('show');},3600);};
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

var reducedMotion=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function enhancePatterns(root){
 root=root||document;var t=T[lang()];
 if(!document.querySelector('.pd-skip')){
  var main=document.querySelector('main,.wrap,.container')||document.body;
  if(!main.id)main.id='pd-main';
  var skip=el('<a class="pd-skip" href="#'+main.id+'">'+esc(t.skip)+'</a>');document.body.prepend(skip);
 }
 if(!document.querySelector('.pd-scroll-progress')){
  var bar=el('<div class="pd-scroll-progress" aria-hidden="true"></div>');document.body.appendChild(bar);
  var ticking=false;
  window.addEventListener('scroll',function(){if(ticking)return;ticking=true;requestAnimationFrame(function(){
   var max=document.documentElement.scrollHeight-innerHeight;
   bar.style.width=(max>0?Math.min(100,scrollY/max*100):0)+'%';ticking=false;});},{passive:true});
 }
 root.querySelectorAll('[data-progress],.pd-progress').forEach(function(n){
  if(n.dataset.pdProgressDone)return;n.dataset.pdProgressDone='1';
  var value=Math.max(0,Math.min(100,parseFloat(n.dataset.progress||n.getAttribute('aria-valuenow')||0)||0));
  n.classList.add('pd-progress');n.setAttribute('role','progressbar');n.setAttribute('aria-valuemin','0');
  n.setAttribute('aria-valuemax','100');n.setAttribute('aria-valuenow',String(value));
  if(!n.firstElementChild)n.innerHTML='<span></span>';
  requestAnimationFrame(function(){n.firstElementChild.style.width=value+'%';});
 });
 root.querySelectorAll('pre,[data-copy]').forEach(function(n){
  if(n.dataset.pdCopyDone||n.closest('.pd-copy'))return;n.dataset.pdCopyDone='1';
  var wrap=document.createElement('div');wrap.className='pd-copy';n.parentNode.insertBefore(wrap,n);wrap.appendChild(n);
  var btn=el('<button type="button" class="pd-copy-btn pd-btn-ghost" aria-label="'+esc(t.copy)+'">'+icon('doc')+'<span>'+esc(t.copy)+'</span></button>');
  btn.addEventListener('click',function(){
   var value=n.dataset.copy||n.innerText||n.textContent||'';
   function done(){btn.dataset.copied='true';btn.querySelector('span:last-child').textContent=t.copied;window.pdToast(t.copied,true);
    setTimeout(function(){btn.dataset.copied='false';btn.querySelector('span:last-child').textContent=t.copy;},1800);}
   if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(value).then(done,function(){window.pdToast(t.copy,false);});
   else window.pdToast(t.copy,false);
  });wrap.appendChild(btn);
 });
 var numbers=root.querySelectorAll('[data-number],.stat b,.stat strong,.pd-stat-value');
 numbers.forEach(function(n){
  if(n.dataset.pdNumberDone)return;
  var raw=(n.dataset.number||n.textContent||'').trim().replace(/,/g,'');
  var match=raw.match(/^(-?\d+(?:\.\d+)?)(.*)$/);if(!match)return;
  n.dataset.pdNumberDone='1';n.classList.add('pd-number');
  var target=parseFloat(match[1]),suffix=match[2]||'',decimals=(match[1].split('.')[1]||'').length;
  var locale=lang()==='ar'?'ar-SA':lang()==='zh'?'zh-CN':'en-US';
  function render(v){n.textContent=v.toLocaleString(locale,{minimumFractionDigits:decimals,maximumFractionDigits:decimals})+suffix;}
  if(reducedMotion||!window.IntersectionObserver){render(target);return;}
  render(0);
  var io=new IntersectionObserver(function(entries){entries.forEach(function(e){if(!e.isIntersecting)return;io.disconnect();
   var start=performance.now(),duration=360;
   function frame(now){var k=Math.min(1,(now-start)/duration);var eased=1-Math.pow(1-k,4);render(target*eased);
    if(k<1)requestAnimationFrame(frame);}requestAnimationFrame(frame);});},{threshold:.35});
  io.observe(n);
 });
 var reveals=root.querySelectorAll('.pd-reveal,.pd-feature,.card');
 reveals.forEach(function(n,i){if(n.dataset.pdRevealDone)return;n.dataset.pdRevealDone='1';
  n.classList.add('pd-reveal');n.style.setProperty('--pd-index',String(i%6));
  if(reducedMotion||!window.IntersectionObserver){n.classList.add('pd-inview');return;}
  var io=new IntersectionObserver(function(entries){entries.forEach(function(e){if(e.isIntersecting){n.classList.add('pd-inview');io.disconnect();}});},{threshold:.08});
  io.observe(n);});
 textMotion(root);
}

function weatherWidget(){
 if(path!=='/'||document.getElementById('pd-sky'))return;
 var hero=document.querySelector('.hero');if(!hero)return;
 var L=lang(),W={ar:{title:'الطقس المباشر',locate:'استخدام موقعي',manual:'اختر المدينة',loading:'جارٍ جلب الطقس الحقيقي…',err:'تعذر جلب الطقس، اختر مدينة أو حاول لاحقاً.',sunrise:'الشروق',sunset:'الغروب',source:'المصدر: Open-Meteo'},
 en:{title:'Live weather',locate:'Use my location',manual:'Choose a city',loading:'Loading real weather…',err:'Weather unavailable. Choose a city or try later.',sunrise:'Sunrise',sunset:'Sunset',source:'Source: Open-Meteo'},
 zh:{title:'实时天气',locate:'使用我的位置',manual:'选择城市',loading:'正在获取真实天气…',err:'天气暂不可用，请选择城市或稍后重试。',sunrise:'日出',sunset:'日落',source:'来源：Open-Meteo'}}[L];
 var cities=[['Riyadh',24.7136,46.6753],['Jeddah',21.4858,39.1925],['Dammam',26.4207,50.0888],['Khobar',26.2172,50.1971],['Makkah',21.3891,39.8579],['Madinah',24.5247,39.5692],['Abha',18.2164,42.5053],['Tabuk',28.3838,36.5550]];
 var box=el('<section class="pd-sky" id="pd-sky" aria-live="polite"><div class="pd-sky-top"><div><b>'+esc(W.title)+'</b><div class="pd-temp" data-temp>--°C</div><div class="pd-sky-meta" data-meta>'+esc(W.loading)+'</div></div><div class="pd-sky-controls"><select aria-label="'+esc(W.manual)+'"><option value="">'+esc(W.manual)+'</option>'+cities.map(function(c,i){return '<option value="'+i+'">'+c[0]+'</option>';}).join('')+'</select><button type="button" data-locate>'+esc(W.locate)+'</button></div></div><div class="pd-arc" aria-hidden="true"><div class="pd-stars"></div><div class="pd-sun"></div><div class="pd-moon"></div></div><div class="pd-sky-meta" data-times></div></section>');
 hero.appendChild(box);
 var codes={0:'☀',1:'🌤',2:'⛅',3:'☁',45:'🌫',48:'🌫',51:'🌦',53:'🌦',55:'🌦',61:'🌧',63:'🌧',65:'🌧',71:'❄',80:'🌦',81:'🌧',82:'⛈',95:'⛈',96:'⛈',99:'⛈'};
 function place(data){
  var now=Date.now(),sr=new Date(data.daily.sunrise[0]).getTime(),ss=new Date(data.daily.sunset[0]).getTime();
  var day=now>=sr&&now<=ss,k=day?(now-sr)/Math.max(1,ss-sr):((now<sr?now+86400000:now)-ss)/Math.max(1,(sr+86400000)-ss);
  k=Math.max(0,Math.min(1,k));var x=6+k*88,y=78-Math.sin(k*Math.PI)*58;
  var orb=box.querySelector(day?'.pd-sun':'.pd-moon');orb.style.left=x+'%';orb.style.top=y+'%';
  document.body.dataset.sky=!day?'night':(k<.12?'dawn':k>.88?'dusk':'day');
  document.documentElement.style.setProperty('--pd-sun-x',x+'%');document.documentElement.style.setProperty('--pd-sun-y',y+'%');
 }
 function show(data,label){
  box.querySelector('[data-temp]').textContent=(codes[data.current.weather_code]||'◐')+' '+Math.round(data.current.temperature_2m)+'°C';
  box.querySelector('[data-meta]').textContent=label+' • '+W.source;
  box.querySelector('[data-times]').textContent=W.sunrise+': '+data.daily.sunrise[0].slice(11,16)+' • '+W.sunset+': '+data.daily.sunset[0].slice(11,16);
  place(data);clearInterval(box._timer);box._timer=setInterval(function(){place(data);},60000);
 }
 function load(lat,lon,label){
  var key='pd-weather-'+lat.toFixed(2)+'-'+lon.toFixed(2);
  try{var c=JSON.parse(localStorage.getItem(key)||'null');if(c&&Date.now()-c.t<1800000){show(c.d,label);return;}}catch(e){}
  var url='https://api.open-meteo.com/v1/forecast?latitude='+encodeURIComponent(lat)+'&longitude='+encodeURIComponent(lon)+'&current=temperature_2m,weather_code,is_day&daily=sunrise,sunset&timezone=auto&forecast_days=1';
  fetch(url).then(function(r){if(!r.ok)throw new Error(r.status);return r.json();}).then(function(d){
   if(!d.current||!d.daily)throw new Error('bad');try{localStorage.setItem(key,JSON.stringify({t:Date.now(),d:d}));}catch(e){}show(d,label);
  }).catch(function(){box.querySelector('[data-meta]').textContent=W.err;});
 }
 box.querySelector('select').addEventListener('change',function(){var c=cities[this.value];if(c)load(c[1],c[2],c[0]);});
 box.querySelector('[data-locate]').addEventListener('click',function(){
  if(!navigator.geolocation){box.querySelector('[data-meta]').textContent=W.err;return;}
  navigator.geolocation.getCurrentPosition(function(pos){load(pos.coords.latitude,pos.coords.longitude,L==='ar'?'موقعك الحالي':'Your location');},
   function(){box.querySelector('[data-meta]').textContent=W.err;},{timeout:8000,maximumAge:1800000});
 });
 load(cities[0][1],cities[0][2],cities[0][0]);
}

function textMotion(root){
 root=root||document;
 var hero=document.querySelector('.hero');
 if(hero){
  var h1=hero.querySelector('h1[data-i18n="hero"]')||hero.querySelector('h1');
  if(h1)h1.classList.add('pd-flow-text');
  if(path==='/'&&h1&&!hero.querySelector('.pd-wordwheel')){
   var W={ar:['منصتنا',['تحلّل الطلب','تصنّف الأولوية','توجّه بموافقتك','تتابع حتى الإغلاق']],
          en:['Our platform',['analyses the request','classifies priority','routes with your consent','tracks to closure']],
          zh:['我们的平台',['分析请求','划分优先级','经您同意后分配','跟踪至完成']]}[lang()];
   var words=W[1].concat(W[1][0]);
   var wheel=el('<div class="pd-wordwheel"><span>'+esc(W[0])+'</span>'
    +'<span class="pd-wheel" role="text" aria-label="'+esc(W[1].join('، '))+'"><span class="pd-wheel-track" aria-hidden="true">'
    +words.map(function(w){return '<span>'+esc(w)+'</span>';}).join('')
    +'</span></span></div>');
   h1.insertAdjacentElement('afterend',wheel);
  }
 }
 root.querySelectorAll('.pd-section h2').forEach(function(n){n.classList.add('pd-scroll-fill');});
 if(window.__pdFillBound)return;window.__pdFillBound=true;
 var ticking=false;
 function fill(){
  document.querySelectorAll('.pd-scroll-fill').forEach(function(n){
   if(reducedMotion){n.style.setProperty('--pd-fill','100%');return;}
   var r=n.getBoundingClientRect(),vh=innerHeight||1;
   var k=Math.max(0,Math.min(1,(vh-r.top)/(vh*0.55)));
   n.style.setProperty('--pd-fill',(k*100).toFixed(1)+'%');
  });ticking=false;
 }
 window.addEventListener('scroll',function(){if(!ticking){ticking=true;requestAnimationFrame(fill);}},{passive:true});
 window.addEventListener('resize',fill);fill();
}
function refresh(){
 document.querySelectorAll('.pd-nav,.pd-sidebar,.pd-footer,#pd-home-sections,.pd-wordwheel').forEach(function(n){n.remove();});
 document.body.classList.remove('pd-has-sidebar');
 buildNav();buildSidebar();homeSections();weatherWidget();decorateStatus();skeletons();enhancePatterns();textMotion();
}
document.addEventListener('DOMContentLoaded',refresh);
if(document.readyState!=='loading')refresh();
new MutationObserver(function(m){m.forEach(function(x){x.addedNodes.forEach(function(n){if(n.nodeType===1){decorateStatus(n.parentElement||document);enhancePatterns(n.parentElement||document);}});});})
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
