# Known Issues & Deferred Work

Items marked ✅ are fixed; the rest are open. The "Fixed" sections keep the history.

---

## 🔴 High priority

*(none open)*

### ~~1. Sessions lost on restart~~ ✅
Sessions live in the `sessions` table; "Se souvenir de moi" extends the TTL to 30 days.

### ~~2. `secure=True` missing from session cookie~~ ✅
`COOKIE_SECURE=1` forces the flag; by default it is on whenever `MYKABO_PUBLIC_URL` starts
with `https://`. Behind an HTTPS reverse proxy, set one of the two.

### ~~3. `passlib` may not be installed~~ ✅

---

## 🟠 Medium priority

### ~~4. No health endpoint~~ ✅
`GET /api/version` is public and answers 200; `Dockerfile` and `compose.yml` use it as the
health check.

### ~~5. `IntegrityError` on `(stack_id, stack_pos)` not caught~~ ✅
Stack creation and renumbering roll back and answer **409** instead of a 500; renumbering
goes through a negative pass so the unique index never trips on an intermediate duplicate.

### 6. `archiveAll` and partial stacks — not applicable
A stack cannot straddle columns: `create_stack` aligns its members on one column,
`move_stack` moves them together, and moving tasks to the other workspace takes them out of
their stack. Kept here as a note.

### ~~7. No pagination on `/api/tasks/archived`~~ ✅
`limit` / `offset` with a `X-Total-Count` header; the Archives drawer loads 50 at a time.

### ~~8. Block reasons resolved with one query per blocked task~~ ✅
One query for the whole board (latest 🚧 comment per task via a window function).

---

## 🟡 Low priority / Quality of life

### ~~9. Transitive dependencies not pinned~~ ✅
`requirements.txt` pins every package from a clean Python 3.12 install.

### ~~10. No input length validation~~ ✅
Title 1–200, description 5000, comment 1–2000, checklist item 1–200 (API **422**); category
name 50 (API 400, as before). The UI mirrors them with `maxlength`.

### ~~11. `move_stack` position ignored~~ ✅
The endpoint always applied `position`; the board sent 0. Dropping a stack now computes its
slot like a single card and renumbers the column.

### 12. Stack representative changes are not surfaced to the user
When a task is ejected from a stack, the next task (new `stack_pos=0`) becomes the
representative silently.

### 13. No offline / PWA support
A service worker with a cache-first strategy for the page would let the UI load offline.

### ~~14. Mobile drag & drop is unsupported~~ ✅ (worked around)
Touch screens get always-visible card actions, a single tap to open, and a 📂 action that
opens the column chooser; the table view's reorder handle also works by touch. True touch
drag and drop on the board is still absent.

### 15. No multi-language support
All UI strings are hardcoded in French (column names stay in English by choice).

### 16. Table view on phones
The table keeps a 900 px minimum width and scrolls horizontally; a stacked "list" layout
would read better on a phone.

### 17. Multi-user (GitHub #16)
Accounts, rights and per-user data would touch authentication, access tokens, OAuth and the
data model; to be scoped before starting.

---

## ✅ Fixed in later sessions

- Full-text search, keyboard shortcuts, checklists (edit, reorder, auto-comment), task
  dependencies with cycle detection, JSON export/import, Perso/Pro workspaces, table view,
  move-to-top, Claude connector (MCP + OAuth).
- UX pass: phone layout and touch support, ⋯ header menu, tabbed autosaving task sheet,
  fluid columns, clearer card cues, due-date quick filters, empty state, undo toasts,
  in-app confirmations, keyboard and screen-reader support, dark theme.
- Browser (Playwright) tests of the UI in `tests/ui/`.

## ✅ Fixed during initial development session

- ~~Silent `catch {}` in all API calls~~ → replaced with `apiFetch` + toast
- ~~Duplicate `loadBoard` declaration~~ → removed
- ~~N+1 requests for block reasons~~ → resolved inline in `GET /api/tasks`
- ~~Drag state not reset on out-of-bounds drop~~ → `resetDragState()` in `dragend`
- ~~`stackHoverTimer` dead code~~ → removed
- ~~`esc(0)` returning `""`~~ → fixed null-check
- ~~SQL injection via dict keys~~ → `_TASK_WRITABLE` / `_STACK_MOVE_WRITABLE` allowlists
- ~~Unsalted SHA-256 password hashing~~ → `passlib[bcrypt]` with fallback
- ~~No CORS policy~~ → `CORSMiddleware` with `ALLOWED_ORIGINS` env var
- ~~Session memory leak~~ → `_purge_sessions()` on every login
- ~~No brute-force protection~~ → per-IP rate limiting with lockout
- ~~`SECRET_KEY` unused and misleading~~ → removed
- ~~No unique constraint on `(stack_id, stack_pos)`~~ → partial unique index added
- ~~Stack drag ignores block/unblock logic~~ → `move_stack` returns `prev_cols`/`new_col`
- ~~Archiving stack members leaves orphans~~ → `archive_task` dissolves stacks
- ~~Drop-to-first-position bug~~ → leading `drop-indicator` added per column
- ~~Ambiguous drag zones (reorder vs stack)~~ → three-zone system (top/middle/bottom thirds)
