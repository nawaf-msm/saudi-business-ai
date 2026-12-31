from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "ui_design.py").read_text(encoding="utf-8")


def test_all_text_motion_patterns_present():
    for marker in (
        "pd-flow-text", "@keyframes pdFlow",          # intelligence flow
        "pd-wordwheel", "pd-wheel-track", "@keyframes pdWheel",  # word wheel
        "filter:blur(5px)", "filter:blur(0)",          # soft reveal
        "pd-scroll-fill", "--pd-fill",                 # scroll fill
        "background-size:0% 2px", "background-size:100% 2px",  # link underline
        "button::before", ".pd-btn-ghost::before",     # button fill
    ):
        assert marker in UI, marker


def test_arabic_words_never_split_into_letters():
    # Whole Arabic phrases rotate; no per-letter splitting that would
    # break Arabic joining or clip diacritics.
    for phrase in ("تحلّل الطلب", "تصنّف الأولوية", "توجّه بموافقتك", "تتابع حتى الإغلاق"):
        assert phrase in UI
    assert "split('')" not in UI and 'split("")' not in UI
    assert "line-height:1.9em" in UI  # room for Arabic diacritics


def test_rtl_direction_respected():
    assert '[dir="rtl"] .pd-scroll-fill' in UI
    assert '[dir="rtl"] .pd-links a' in UI
    assert '[dir="rtl"] button::before' in UI


def test_reduced_motion_disables_text_motion():
    block = UI.split("prefers-reduced-motion:reduce")[-1]
    assert ".pd-flow-text{animation:none" in block
    assert ".pd-wheel-track{animation:none" in block
    assert "filter:none" in block
    assert "--pd-fill:100%" in block
    assert "button::before,.btn::before{display:none}" in block
    assert "if(reducedMotion)" in UI  # scroll fill completes instantly


def test_hover_transitions_within_380ms():
    assert "--pd-dur-slow:380ms" in UI
    assert "transition:transform var(--pd-dur-slow)" in UI


def test_prices_unchanged():
    tenancy = (ROOT / "tenancy.py").read_text(encoding="utf-8")
    for price in (149, 349, 799):
        assert f'"price_monthly_sar": {price}' in tenancy


def test_inject_design_idempotent_with_text_motion():
    from ui_design import inject_design

    html = '<html><head></head><body><section class="hero"><h1 data-i18n="hero">x</h1></section></body></html>'
    once = inject_design(html)
    assert once.count("pd-design-system") == 1
    assert "pd-wordwheel" in once and "textMotion" in once
    assert inject_design(once) == once
