# Adhara Engine — Web UI

React 19 + TypeScript + Vite + Tailwind CSS v4 + TanStack Query.

```bash
npm install
npm run dev      # http://localhost:5173, proxies /api and /health to API_BACKEND (default http://localhost:8000)
npm run build    # type-check and build to dist/
```

## Look and feel ("Celestial Gold")

All styling decisions live in two files. Components use only the names they
define, so the brand can change without touching pages.

| File | What it holds | Change it to… |
|------|---------------|---------------|
| `src/styles/theme.css` | Color scales by role (`accent`, `success`, `warning`, `danger`, `gray`), light/dark role tokens (`surface`, `ink`, `line`, …), fonts, radii | rebrand: new accent color, neutrals, typefaces, roundness |
| `src/styles/components.css` | Shared classes: buttons, inputs, cards, tables, badges, tabs, nav, callouts, brand effects | change how a kind of element looks everywhere |

`src/components/brand/BrandMark.tsx` is the logo (gold star) and wordmark;
`public/favicon.svg` is the matching favicon.

### Rules of thumb

- **Use role names, not hues.** `bg-accent-500`, `text-danger-700`, never
  `bg-blue-500`. Tailwind's default palette is switched off in `theme.css`, so
  hue classes produce no CSS.
- **Prefer the shared classes** over long utility strings:

  | Need | Use |
  |------|-----|
  | Main action | `btn-primary` (gold, dark text) |
  | Other actions | `btn-secondary`, `btn-ghost` |
  | Destructive | `btn-danger`, `btn-danger-outline` |
  | Size | add `btn-sm` / `btn-lg` |
  | Text field / select | bare `<input>` is already styled; add `input` for full width |
  | Panel | `card` (+ `card-pad`), `panel-inset` |
  | Status pill | `<StatusBadge status=… />` or `badge badge-success` … |
  | Notice | `callout-info` / `-success` / `-warning` / `-danger` |
  | Page heading | `page-title`, `page-subtitle` |
  | Text tones | `text-heading`, `text-body`, `text-muted`, `text-faint`, `link` |
  | Tables | `thead`, `tbody`, `trow` |
  | Tabs | `tab-bar` + `tab` (`active`) |

- **Theme-aware tokens instead of light/dark pairs**: `bg-surface text-ink
  border-line` switches with the theme on its own; you rarely need `dark:`.
- **Contrast**: gold text on light backgrounds uses shade 700+ (≥ 5:1 on
  white); on dark, 300–400. Solid gold buttons use near-black text (≥ 7:1).
  Warnings are orange so they never read as the gold accent.
- The sidebar, sign-in and landing pages are always dark; they set the `dark`
  class on their root, so the shared classes pick up dark tokens there too.
