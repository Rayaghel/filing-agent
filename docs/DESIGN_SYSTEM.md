# Design system

All visual values live as CSS custom properties (tokens) at the top of
[`web/design-system.css`](../web/design-system.css). Components reference tokens
only — never raw hex — so re-theming means editing one block.

## Principles
1. **Numbers first.** Tabular figures in tables, generous whitespace, quiet chrome.
2. **Colour has a job.** Copper accent = interactive things (links, buttons, selected
   state). Series colours = data identity. Status colours = good / watch / bad.
   They never stand in for each other.
3. **Status is never colour alone.** Every flag carries an icon (▲ ▼ ●) and text.
4. **Every metric is explainable.** Any metric label is a `.term` — hover shows the
   definition and why it matters for miners (from `src/glossary.py`).
5. **Light and dark are both designed.** Dark values are their own steps, not an inversion.

## Tokens
| Group | Tokens |
|---|---|
| Surfaces | `--page`, `--surface-1`, `--surface-2`, `--border`, `--border-strong` |
| Ink | `--text-primary`, `--text-secondary`, `--text-tertiary` |
| Accent | `--accent`, `--accent-hover`, `--accent-soft` |
| Status | `--good*`, `--warning*`, `--critical*` (`-ink` for text, `-soft` for backgrounds) |
| Data series | `--series-1` … `--series-8` (fixed order, colour-blind validated), `--band` |
| Chart chrome | `--grid`, `--axis` |
| Type | `--font-sans`, `--font-mono`, `--text-xs` … `--text-2xl` |
| Space | `--s-1` (4px) … `--s-7` (48px) — 4px grid |
| Shape | `--radius-sm/md/lg`, `--shadow-1`, `--shadow-pop` |

## Components
| Class | Use |
|---|---|
| `.card`, `.card-head` | Every content block |
| `.stat` (`.stat-label`, `.stat-value`, `.stat-sub`) | KPI tiles |
| `.badge` (`.good`, `.bad`, `.watch`, `.accent`) | Flags and signals |
| `.score` (`.hi`, `.lo`) | Fundamental score pill |
| `.btn` (`.primary`), `.seg` | Actions, segmented toggles |
| `table.data` (`.clickable`, `.selected`, `.section`, `td.neg`) | Financial tables |
| `.term` + `#tip` | Glossary hover tooltips |
| `.chart` (`.tall`) | ECharts containers; charts read tokens at render time |
| `.callout`, `.quote`, `.chip` | Notes, LLM quotes, small labels |

## Charts
- One y-axis per chart; never dual axes.
- Series colours are assigned in fixed order (`--series-1` first).
- Bars: max 28px wide, 4px rounded top. Lines: 2px. Forecast uncertainty: `--band`.
- Negative bars use `--critical` (paired with the "−" sign in tables).
