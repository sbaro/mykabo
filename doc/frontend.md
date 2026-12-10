# Frontend Architecture

The entire frontend lives in `index.html` — one file, no build step, no framework.

---

## Global state

```js
tasks          // Object: { colId: [task, ...] } — mirrors GET /api/tasks response
categories     // Array<{id, name, position}> — mirrors GET /api/categories
activeFilters  // {priority: Set, category: Set} — chips selected in the filter bar
selectedColor  // String: current color swatch selection (single task modal)
currentTaskId  // Int|null: task being edited in the modal
currentUsername // String: logged-in username, set on login and after credential change
selectMode     // Bool: multi-select mode active
selectedIds    // Set<int>: IDs of selected tasks
bulkField      // String|null: current bulk-edit field type
browsingStackId // String|null: stack_id of the stack drawer currently open
draggedId      // Int|null: task ID being dragged (null if dragging a stack)
draggedStackId // String|null: stack_id being dragged (null if dragging a task)
draggedFromCol // String|null: source column of the current drag
stackHoverTarget // Int|null: card ID currently highlighted for stacking
pendingBlock   // {taskId, previousCol}|null: awaiting block reason input
```

---

## API layer

All fetch calls go through `apiFetch(url, opts)` which:
- Handles HTTP 401 → calls `showLogin()`
- Handles HTTP 429 → shows a rate-limit toast
- Handles non-ok responses → extracts `detail` from JSON and shows a toast
- Returns `null` for 204 No Content
- Throws on error (message is `"unauth"` or `"ratelimit"` for special cases)

Convenience wrappers: `api.get`, `api.post`, `api.patch`, `api.del`.

---

## Toast notifications

```js
toast(message, isError = false)
```

A fixed `#toast` div at the bottom of the screen. Auto-dismisses after 3 seconds.
Error toasts have a red background. Used everywhere instead of `alert()` or silent failures.

---

## Board rendering pipeline

```
loadBoard()
  └─ GET /api/tasks          (includes block_reason for blocked tasks)
  └─ renderBoard()
       └─ for each column:
            getStackRepresentatives(colTasks)
              // filters to stack_pos=0 only; hides other stack members
            for each visible task:
              makeCard(t, colId)       // standalone task
              makeStackCard(t, colId)  // stack representative
            setupColDrop(body, colId)  // attaches dragover/drop handlers
```

`loadBoard()` is the single reload function — called after every mutation.
There is no optimistic UI; the board always reflects server state.

---

## Card anatomy

### Standalone card (`makeCard`)
```
┌──────────────────────────────────┐
│ [✓ checkbox, select mode only]   │ ← .card-check (absolute, top-right)
│ Title                [✏️] [🗄️]  │ ← .card-top + .card-actions (hover)
│ [Priority] [Category] [♻️]       │ ← .card-meta (♻️ only when recurrence set)
│ 📅 Due date (red if overdue)     │
│ Description excerpt…             │
│ 🚧 Block reason sticker          │ ← only when column === "blocked"
└──────────────────────────────────┘
[drop-indicator div]                ← 3px blue line between cards
```

Double-clicking a card (outside the action buttons) opens the edit modal. In select mode, double-click is ignored.
On touch screens (`(hover: none)`) a single tap opens it instead, the action buttons are always
visible and finger-sized, and a 📂 action (`.touch-only`) opens the column chooser, since HTML5
drag and drop does not exist there.

### Stack card (`makeStackCard`)
Same as above, plus:
- Wrapped in `.stack-wrapper` (CSS `::before`/`::after` pseudo-elements for stacked visual)
- `.stack-badge` (purple `×N` badge, top-left)
- `.stack-controls` row at bottom: "📋 Voir la pile (N)" + "🗂️ Désempiler"

---

## Header and phone layout

The header keeps the everyday actions (`.hdr-primary`: selection, categories, snoozed tasks,
archives — icon-only below 1180 px) and a **⋯ menu** (`#more-btn` / `#hdr-menu`, rendered on open
by `renderHeaderMenu()`) with export, import, account, keyboard shortcuts and logout. Below 700 px
the primary actions move into that menu too, and the two switches take a second header row.

Sticky offsets (`.filter-bar`, `.col-nav`, `.board` min-height) use the `--header-h` CSS
variable, set by a `ResizeObserver` on the header, so a wrapped header never hides content.

Below 700 px the board becomes a horizontal, scroll-snapped list of full-width columns, with a
sticky column strip (`#col-nav`, `renderColNav()` / `syncColNav()`) showing each column's count
and jumping to it. Sheets (`.modal`) take the whole screen; the block modal docks at the bottom.
`prefers-reduced-motion` turns transitions and animations off.

## Drag & drop detail

Each column body has a leading `.drop-indicator` (enables drop-to-position-0).
Each card fragment appends a trailing `.drop-indicator`.

**`dragover` logic (per card, top-to-bottom scan):**
```
relY = e.clientY - card.getBoundingClientRect().top
third = card.height / 3

if relY <= third        → highlight indicator BEFORE card (upper third)
if relY >= 2*third      → highlight indicator AFTER card (lower third)
if third < relY < 2*third AND not self AND not selectMode
                        → stack hover: add .stack-target class to card
```

**`drop` logic:**
1. If `wasStackHover` → call `stackTwoTasks(targetId, draggedId)`
2. If `draggedStackId` → call `PATCH /api/stacks/{id}/move`, then handle block/unblock comments from `prev_cols`
3. Otherwise → normal reorder: patch column if changed, then patch positions for all cards in the target column

**`dragend`** always calls `resetDragState()` to clear `draggedId`, `draggedStackId`, `draggedFromCol` — even if the drop landed outside the board.

---

## Multi-select mode

Activated by the **☑️ Sélection** header button. In select mode:
- `.card-check` checkboxes are shown on all cards
- Clicking a card toggles its ID in `selectedIds`
- Drag & drop is disabled (`e.preventDefault()` in `dragstart`)
- The floating `.multi-toolbar` appears when `selectedIds.size > 0`

**Toolbar actions:**
- **📚 Empiler** — visible only when ≥ 2 tasks selected; calls `POST /api/stacks`
- **🎨 Couleur / 🏷️ Catégorie / ⚡ Priorité / 📅 Échéance / 📂 Colonne** — open `#bulk-overlay` modal
- **✕** — cancel selection

**Bulk apply (`applyBulk`)** patches all selected task IDs in parallel. For column moves, block/unblock system comments are posted per task.

---

## Modal conventions

| Modal / Panel | ID | Trigger |
|---------------|----|---------|
| New/edit task | `#overlay` | `openNew()` / `openEdit(id)` |
| Bulk edit | `#bulk-overlay` | `openBulkModal(field)` |
| Block reason | `#block-overlay` | `openBlockModal(taskId, prevCol)` |
| Stack browse | `#stack-panel` | `openStackPanel(stackId)` |
| Archive browse | `#archive-panel` | `openArchive()` |
| Categories | `#categories-panel` | `openCategoriesPanel()` |
| Account / credentials | `#account-overlay` | `openAccountModal()` (from the ⋯ header menu) |

**Account modal** (`openAccountModal` / `closeAccountModal` / `saveCredentials`): lets the user
change their username and/or password. Requires the current password to be confirmed. Validates
client-side that at least one field is filled and that the new-password confirmation matches
before calling `PATCH /api/credentials`. On success, `currentUsername` is updated in memory and
a success toast is shown. The placeholder of the "new username" field is pre-filled with the
current username as a visual hint.

All modals close on background click. Stack, archive and categories panels are right-side drawers (`.side-panel` + `.side-drawer`).

**Categories drawer**: lists every entry from `categories` with its current task count
(`countTasksByCategory(name)`). Inline rename uses `startEditCategory(id)` →
`saveCategoryEdit(id)` (validations: trimmed, ≤ 50 chars, unique); deletion confirms via
`confirm()` and silently clears the field on affected tasks server-side. The category field
in the task modal (`#f-category`) and bulk modal (`#bulk-category`) are populated by
`populateCategorySelect(el, current)` — which renders `— Aucune —` plus one option per
category, and preserves stale legacy values as a `(obsolète)` fallback option.

**New task modal**: `#col-field` is hidden and `#f-col` is explicitly set to `"backlog"` before opening. The column selector is only visible when editing an existing task.

**Recurrence field** (`#f-recurrence`): a `<select>` with options `daily`, `weekly`, `monthly`, `yearly`, or empty (none). Included in the `saveTask` payload as `recurrence` (null when empty). When a recurring task is archived, the frontend checks `response.next_task` and shows a toast `♻️ Nouvelle occurrence créée dans le backlog.` This check applies in `archiveCurrentTask`, `quickArchive`, `quickArchiveStack`, and `archiveAll`.

---

## Color palette

10 fixed colors available as swatches:
```js
["#fef08a","#bbf7d0","#bfdbfe","#fecaca","#e9d5ff",
 "#fed7aa","#f0fdf4","#fff","#fce7f3","#cffafe"]
```

The `darken(hex)` helper subtracts 40 from each RGB channel for the card's left border accent.

---

## System comments

Comments whose `content` starts with `🚧` or `✅` are **system comments**:
- Rendered with a yellow/amber left border and italic style (`.comment-item.system`)
- The delete button is **not** rendered for system comments
- Generated automatically by the frontend (never by the backend)

Block comment format: `🚧 [BLOQUÉ le {locale datetime}] — Cause : {reason}`
Unblock comment format: `✅ [DÉBLOQUÉ le {locale datetime}] — Déplacé vers "{column label}"`
