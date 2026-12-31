# Text motion — local implementation

Presentation only, in `ui_design.py` (backup: `ui_design.py.bak-text-motion-20270101`).
No functions, APIs, database, payment, AI behaviour or prices changed
(149 / 349 / 799 SAR unchanged, covered by test).

## Movements applied

1. **Intelligence flow** — hero headline carries a slow blue gradient flow
   (`pd-flow-text`), keeping the technical dark identity.
2. **Arabic word wheel** — under the hero headline: «منصتنا» + rotating whole
   phrases (تحلّل الطلب / تصنّف الأولوية / توجّه بموافقتك / تتابع حتى الإغلاق),
   with English and Chinese equivalents. Whole words only — Arabic letters are
   never split, so joining and diacritics stay intact; 1.9em line-height avoids
   clipping. Screen readers get the full list via `aria-label`; the rotating
   track is `aria-hidden`.
3. **Soft reveal** — sections/features reveal with opacity + rise + blur(5px)→0
   on scroll into view (existing reveal system, staggered).
4. **Scroll fill** — section headings fill from muted to white as they enter
   the viewport (`--pd-fill`, direction-aware: 270deg gradient in RTL).
5. **Link underline** — nav/footer/sidebar links grow a 2px underline from the
   reading-start side (right in RTL), on hover and keyboard focus.
6. **Button fill** — a light sweep fills buttons on hover/focus; ghost buttons
   fill with the primary colour and turn white text. RTL sweep direction flips.

## Rules honoured

- Hover/focus transitions ≤ 380ms (existing `--pd-dur-slow` token); only the
  ambient gradient flow and word-wheel cycle loop slowly, by design.
- `prefers-reduced-motion`: flow and wheel stop (first phrase shown), blur
  removed, scroll fill shown complete, button sweep and underline transitions
  disabled.
- No new libraries, no external requests, no emoji decoration added.
- Idempotent injection; language switch rebuilds the wheel in the new language.

## Verification

- `tests/test_text_motion.py` — patterns, Arabic integrity, RTL, reduced
  motion, transition budget, prices unchanged, idempotent injection.
- Full test suite run locally (see handoff for count).
- JS syntax checked with `node --check`.
- Not verified: real-browser visual pass (parent to verify on live/preview).
