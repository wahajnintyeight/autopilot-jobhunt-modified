# Dashboard design

A job-search workspace based on the supplied workflow-editor reference: a pale gray canvas, compact white top bar, narrow icon navigation, and white panels with softly rounded corners and fine dividers. The overview balances recent matches and scan health in two columns on desktop, stacking them on smaller screens.

## Colors

Use the named `--workspace-*` tokens in `ui/src/workspace.css`: neutral canvas and surfaces, charcoal text and controls, muted gray secondary copy, and subtle warm-gray icon backgrounds. Use textual status labels along with color.

## Typography

DM Sans with system sans-serif fallback. Headings are compact and upright; rows use readable body text and wrap long titles, names, and messages.

## Components

Mantine supplies controls, panels, tables, dialogs, forms, and navigation. Preserve keyboard focus, original listing links, all existing dashboard views, and explicit unknown eligibility states. No action or source status is implied without backend evidence.

## Responsive behavior

Desktop uses a narrow icon rail; mobile uses a fixed bottom navigation bar. Panels and filters stack on narrow screens, and company tables scroll within their own container. Respect reduced motion.
