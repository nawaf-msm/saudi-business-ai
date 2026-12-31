# Design pattern adaptation

Source post: https://x.com/cnemalek/status/2138334722484850945

The project is FastAPI with server-rendered HTML and vanilla CSS/JS, so
React libraries were analysed as interaction patterns rather than added
as dependencies. This preserves performance, deployment simplicity and
the existing Premium Dark identity.

## Adopted

- Magic UI: restrained scroll progress, reusable progress bars with
  `progressbar` semantics, and copy buttons for code/copyable values.
- Motion: shared duration scale, staged reveal, modal/menu transitions,
  and purposeful hover/press feedback.
- NumberFlow: locale-aware animated statistics with tabular numerals;
  final values render immediately under reduced motion.
- Cubic-bezier easing: `--pd-ease` and `--pd-ease-out` tokens used
  consistently instead of unrelated per-component curves.
- Animate UI: animated FAQ disclosure, status components, toast and
  modal patterns.
- Icon system: one inline SVG stroke set replaces emoji and miscellaneous
  glyphs in navigation, sidebars, homepage features and statuses.

## Rejected

- dnd-kit: no current workflow requires drag-and-drop; adding it would
  create accessibility and accidental-action risk without user value.
- Liquid glass: conflicts with the solid Premium Dark identity and can
  reduce text contrast.
- React Bits-style random decorative effects: rejected where they do not
  communicate state, hierarchy or progress.
- Heavy React/runtime dependencies: incompatible with the current stack
  and unnecessary for the adopted patterns.

## Accessibility

- `prefers-reduced-motion` disables reveal/scroll animation and renders
  statistics at their final values.
- Skip-to-content link, visible focus, labelled copy/menu controls,
  progressbar values, status text plus icon (never colour alone), and
  minimum practical touch targets are included.
- Arabic RTL, English LTR and Simplified Chinese LTR remain supported.

No prices, APIs, database behaviour or business functions were changed.
