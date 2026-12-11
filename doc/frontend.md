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

`toast(msg, isError=false, {action:{label, fn}, duration})` appends a toast to `#toasts`
(`aria-live="polite"`, up to three stacked). An `action` adds a button and keeps the toast six
seconds: it carries the **undo** of reversible actions — archiving (`archiveWithUndo`, which also
removes the next occurrence a recurring task spawned) and promoting a card (except out of
Blocked, which would need a cause again). Errors use `role="alert"`.

`confirmDialog({title, message, ok, danger})` returns a Promise and replaces `window.confirm`:
same look as the other dialogs, the task's name in the title, Enter confirms, Escape cancels,
and the focus starts on *Annuler* when the action is destructive. Archiving one card asks no
confirmation at all (undo instead); deleting, replacing a workspace on import, revoking a token
and removing a category still do.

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

## Board layout and card cues

Columns are fluid (`flex: 1 1 0; min-width: 190px`, the two terminal ones a little narrower), so
the six fit from 1280 px up; below that the board scrolls. Cards show the priority pill only for
*Haute* / *Basse*; a due date within three days reads *⏳ Demain · …* (`dueLine`), overdue stays
red. A card waiting on an unfinished prerequisite gets a dashed amber left border and a
`.dep-sticker` naming the prerequisites (`deps.waiting` from the API) — distinct from the faded
look of a card excluded by a filter. The filter bar has a single-choice due-date group
(`activeFilters.due`: overdue / week / none, `dueState(t)`). An empty workspace shows
`#board-empty` instead of six bare columns.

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

Activated by the **☑️ Sélection** header button (or `S`). In select mode:
- each card shows a checkbox; a click (or Space / Enter on a focused card) toggles it, and
  **Shift-click** selects the range since the last clicked card in the same column
  (`toggleCardSelect(id, shift)`, `lastSelectedId`);
- every column header gets a **Toutes / Aucune** button (`selectColumn`) for the cards it shows;
- the floating toolbar (`#multi-toolbar`) offers the bulk actions; the board gets bottom padding
  so it never hides the last cards;
- the board re-renders on enter/leave so headers and checkboxes follow.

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

**Task sheet** (`#overlay` › `#sheet`): two modes set as classes on the sheet. `mode-new`
(`openNew`) is a plain form with a *Créer la tâche* button (`saveTask`). `mode-edit` (`openEdit`)
has no save button: every field **saves itself** on `change` through `patchField(patch)`, which
shows the state in `#save-state` (Enregistrement… / ✓ Enregistré / Non enregistré) and reloads the
server's values on error. `fillSheet(t)` sets the fields with `sheetLoading` on so nothing saves
during the fill. Changing the column goes through `sheetChangeColumn`, which reuses the block /
unblock flow (the cause modal opens above the sheet; cancelling puts the select back). Prerequisites
save as soon as they change (`saveDeps`), and a refused cycle is reverted from the server.
The body is split in tabs (`showSheetTab`: details, checklist, prerequisites, comments) with counts
in `.tab-n`; the head and the foot (Supprimer / Archiver / Fermer) stay fixed. `closeModal` blurs
the focused field first so a pending edit is saved. Date fields have quick buttons
(`setDateQuick`); an empty value clears the date or the recurrence.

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

## Accessibility

- Cards are focusable (`tabindex=0`, `aria-label`): Enter opens the sheet, Space toggles the
  selection; a re-render keeps the focus on the same card. Their small icon buttons are
  `tabindex=-1` (mouse and touch only); keyboard users act from the sheet.
- Every icon-only button gets its `title` as `aria-label` (a `MutationObserver` labels new ones).
- Dialogs and drawers (`DIALOG_IDS`) get `role="dialog"`, `aria-modal` and `aria-labelledby`;
  opening moves the focus inside, closing gives it back to the opener (a card is found again by
  its id), and Tab cycles inside the top-most open one (`topDialog()` by z-index).
- `:focus-visible` outlines use the accent colour; `prefers-reduced-motion` is honoured.

## Theme

Colours come from variables on `:root` (`--bg`, `--surface`, `--surface-2`, `--hover`,
`--border`, `--border-2`, `--text`, `--text-2`, `--muted`, `--muted-2`, `--col-bg`,
`--col-header`). The dark palette is set on `html[data-theme=dark]` and, under
`prefers-color-scheme: dark`, on `html:not([data-theme=light])`; `color-scheme` makes native
controls follow. Cards keep their paper look: `.card` re-declares `--text` / `--muted` so their
text stays dark on the coloured post-it. The ⋯ menu's *Thème* entry cycles automatic / clair /
sombre (`cycleTheme`), stored in `localStorage` (`mykabo.theme`) since it is a device preference.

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

## Browser tests

`tests/ui/` (pytest + Playwright): `test_layout.py` (header menu, fluid columns, card cues,
quick filters, empty state, phone layout and touch actions), `test_sheet.py` (tabs, autosave,
block flow from the sheet, prerequisites, creation) and `test_feedback.py` (confirmations,
undo toasts, selection, keyboard and ARIA, theme, archive paging). Each module gets a freshly
seeded server; the `pages` fixture opens a logged-in desktop page and can open phone or
laptop pages on the same server, and fails the module if the page logged a JS error.
