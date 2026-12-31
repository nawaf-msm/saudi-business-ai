# Design System — Graphite / Sand / Signal Teal

Original direction for Saudi Business AI: an engineering operations
console, not a generic AI SaaS template.

- **Surfaces:** graphite `#0C0F0D`, panels `#141815`, raised `#1A1F1B`.
- **Signal:** teal `#0F766E` / `#2DD4BF` for primary action and focus.
- **Identity accent:** sand `#D6C48F` for the brand mark, hero rule and
  operations kicker — a restrained Saudi desert reference.
- **Text:** warm off-white `#F4F1E8`; muted `#B8B4A6`.
- **Geometry:** squared 6–8px radii, flat surfaces, blueprint grid
  background, tabular numerals for operational data.
- **Typography:** IBM Plex Sans Arabic first, then Segoe UI/Tahoma/Arial
  and Noto Sans SC for Simplified Chinese.
- **Motion:** existing staged reveal/text motion retained, capped at
  380ms, fully disabled under `prefers-reduced-motion`.
- **States:** semantic success/warning/error colors, visible focus,
  status tags with squared corners, empty/loading/error copy in the
  existing journeys.
- **Responsive:** navigation collapses under 820px; operations metrics
  use two columns on small phones; tables scroll horizontally.
- **RTL/LTR:** logical properties (`inset-inline`, `margin-inline`)
  throughout; Arabic is first-class, English and Chinese retained.

The system is injected by `ui_design.inject_design` into every HTML
page, so public, customer, provider, admin, agent-workspace and
operations-command-center surfaces share one identity. Presentation
only: no business logic lives in `ui_design.py`.
