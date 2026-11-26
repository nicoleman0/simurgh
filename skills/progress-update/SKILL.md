---
name: progress-update
description: Give a concise status report on current work when the user asks for progress, a status update, or /progress-update.
---

Open with one sentence summarizing overall progress. Follow it with a Markdown table using exactly these columns, in order.

| ID | Status | Brief details |
|---|---|---|

Use one row per item in the requested scope. Link the ID to its issue or evidence when available. Use a short status such as Building, In review, Awaiting CI, Merged or Blocked. Give one concrete detail per row. For blocked work, name the missing prerequisite or decision.

Check the latest available evidence before reporting. If the current state is unknown, say so. End after the table.
