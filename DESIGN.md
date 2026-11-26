# Dashboard design

A focused job-review workspace, with scan monitoring alongside the decisions it supports. Use a warm, quiet paper surface, dark ink and a restrained teal accent. Prioritize readable role rows, plain language, clear status and evidence. Keep the existing routes and controls; collapse dense layouts on smaller screens. Unknown eligibility remains explicitly unknown.

## Colors

Use the named colors in `tokens.css`: warm paper (`--color-paper`), white surfaces (`--color-paper-2`), dark green ink (`--color-ink`), teal actions (`--color-accent`), and status colors for success, warning and error.

## Typography

Use Outfit for headings and body text and JetBrains Mono for compact data labels, with the fallbacks in `tokens.css`. Keep headings upright and job information readable at mobile sizes.

## Components

Use job rows for review, clear source and score labels, a status strip for scan health, and a dialog linking to the original listing. Forms, filters and navigation must have keyboard focus and clear empty and error states. Unknown eligibility must remain explicitly unknown.
