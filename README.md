# MyKaBo — My Kanban Board

A self-hosted, single-user Kanban board for personal task management. Lightweight, no external services required — just Docker.

## Features

- **Perso / Pro workspaces**: a global toggle switches between two fully separate, watertight sets of tasks, categories and WIP limits; the app reopens on the last selected workspace (existing data from before this feature is migrated into the **Pro** workspace)
- **6 columns**: Backlog, To Do, In Progress, Blocked, Done, Abandoned
- **Two views**: the Kanban board, and a **table view** built for working through a long backlog — sortable columns, inline editing (title, priority, category, due date, column), drag-to-reorder, bulk selection and a sticky header. Toggle with the header switch or <kbd>V</kbd>; the chosen view and column are remembered
- **Drag-and-drop** cards between columns, plus a ⬆️ button to send a card (or a whole stack) straight to the top of its column
- **Rich task metadata**: title, description, color, category, priority, due date
- **Recurring tasks**: daily, weekly, monthly, yearly
- **Task stacking**: group related cards into a single representative card
- **Task dependencies**: mark a task as "blocked by" one or more others; cards show a lock until every prerequisite is Done (circular dependencies are rejected server-side)
- **Block/unblock system**: mark tasks as blocked with a reason; status changes are automatically logged as comments
- **Checklists**: sub-tasks per card — click the text to rename inline, drag the handle to reorder; ticking one logs a comment automatically
- **Comments**: free-form notes plus automatic system notifications
- **Archive**: completed or discarded tasks can be archived and restored
- **WIP limits**: set work-in-progress limits per column
- **Categories**: custom labels with user-defined ordering
- **Dark theme**: follows the system, or pick it in the ⋯ menu
- **Keyboard and screen-reader friendly**: focusable cards, dialogs that trap and return focus, labelled icon buttons, `N` / `/` / `F` / `S` / `V` / `?` shortcuts
- **Undo instead of nagging**: archiving or promoting a card shows a toast with *Annuler*; only destructive actions ask for confirmation
- **Persistent sessions**: survive container restarts; optional "remember me" (30 days)
- **Brute-force protection**: IP-based rate limiting on login (10 attempts / 5 min)
- **Claude assistant (MCP)**: Claude can read and update the board in natural language ("add a task to chase the quote", "what is overdue?") — see [Connect Claude](#connect-claude-mcp)

## Requirements

- [Docker](https://docs.docker.com/get-docker/) with the Compose plugin (v2)

## Quick Start

```bash
git clone https://github.com/sbaro/mykabo.git
cd mykabo
docker compose up -d
```

Then open http://localhost:8000 in your browser.

**Default credentials**: `admin` / `changeme`  
Change them immediately via *Settings* in the app, or via the environment variables below.

To stop the app:

```bash
docker compose down
```

Data is stored in `./kanban_data/` and persists across restarts.

## Reset credentials from the command line

If you need to reset the login or password without access to the web interface, run the following command directly in the container:

```bash
# Change both username and password
docker compose exec kanban python main.py reset-credentials -u <new_login> -p <new_password>

# Change password only
docker compose exec kanban python main.py reset-credentials -p <new_password>

# Change username only
docker compose exec kanban python main.py reset-credentials -u <new_login>
```

Changes are persisted in the database and take effect on the next server restart:

```bash
docker compose restart kanban
```

Constraints: username ≥ 3 characters, password ≥ 6 characters.

## Connect Claude (MCP)

Claude Code, claude.ai or Claude Desktop can read and update the board in natural language
("add a task to chase the quote", "move the report to In Progress", "what is overdue?") through
the MCP protocol. The assistant goes through the app's own API, so every rule still applies
(strict categories, no circular dependencies, WIP limits, stacks, watertight workspaces), and
blocking/unblocking or ticking a sub-task is logged as a comment exactly as in the UI.

### Direct connection (the simplest)

The app serves an MCP endpoint itself at `/mcp` — nothing to install on the computer. In the app,
**Compte › Connecter Claude…** creates an access token and gives the command ready to copy. With
Claude Code:

```bash
claude mcp add --transport http mykabo https://kanban.example.com/mcp --header "Authorization: Bearer mkb_…"
```

- A token acts with your rights, or **read-only** (then only the reading tools are offered).
  It is shown once; tokens are listed in *Compte*, with their last use, and revoked there.
- **Custom connector, no token to copy (OAuth)**: add `https://kanban.example.com/mcp` as a
  *custom connector* in claude.ai or Claude Desktop (*Settings › Connectors*). A MyKaBo page opens:
  sign in, then *Autoriser* (read-only possible). The access then appears among the tokens in
  *Compte*. claude.ai connects from Anthropic's servers, so the app must be reachable from the
  Internet over **HTTPS**, behind a proxy that keeps the original `Host` header and sends
  `X-Forwarded-Proto` (or set `MYKABO_PUBLIC_URL`).
- The Docker image includes this endpoint. Elsewhere it needs the `mcp` and `httpx` packages
  (in `requirements.txt`); without them the app runs normally, just without `/mcp`.

### Local program `mcp_server.py` (stdio)

For a client that can only launch a local program, such as Claude Desktop's
`claude_desktop_config.json`. It goes through the app's API, which must be running. It needs
[uv](https://docs.astral.sh/uv/) and a copy of this repository:

```json
{
  "mcpServers": {
    "mykabo": {
      "command": "uv",
      "args": ["run", "--with", "mcp>=2.3,<3", "--with", "httpx", "/full/path/to/mykabo/mcp_server.py"],
      "env": { "MYKABO_URL": "https://kanban.example.com", "MYKABO_TOKEN": "mkb_…" }
    }
  }
}
```

The path must be absolute (Claude Desktop runs the command without a shell, so `~` is not
expanded). Options: `--url` (or `MYKABO_URL`, default `http://127.0.0.1:8000`), and
`--lecture-seule` to expose the reading tools only.

### Tools (19)

- reading: `lire_tableau`, `lire_tache`, `chercher_taches`, `lister_categories`, `lister_archives`, `choisir_espace`;
- tasks: `ajouter_tache`, `modifier_tache`, `deplacer_tache` (a cause is required to move to
  Blocked), `remonter_tache`, `commenter_tache`, `gerer_checklist`, `definir_prerequis`,
  `archiver_tache`, `restaurer_tache`, `supprimer_tache` (asks for confirmation);
- board: `gerer_categories`, `regler_limite_wip`, `changer_espace`.

Without an `espace` parameter, tools work on the workspace chosen with `choisir_espace`, otherwise
on the one shown in the UI. Choosing a workspace for the assistant never switches the one you are
looking at.

## Configuration

All settings are passed as environment variables. Edit `compose.yml` to override the defaults.

| Variable | Default | Description |
|---|---|---|
| `KANBAN_USER` | `admin` | Login username |
| `KANBAN_PASS` | `changeme` | Login password (hashed at startup) |
| `SESSION_TTL_HOURS` | `24` | Session lifetime in hours |
| `REMEMBER_TTL_HOURS` | `720` | "Remember me" session lifetime (30 days) |
| `ALLOWED_ORIGINS` | `http://localhost:8000` | Comma-separated CORS whitelist |
| `DB_PATH` | `/data/kanban.db` | Path to the SQLite database inside the container |
| `COOKIE_SECURE` | *(auto)* | Mark the session cookie `Secure`; on by default when `MYKABO_PUBLIC_URL` is https |
| `MYKABO_PUBLIC_URL` | *(derived)* | Public address announced to MCP clients (OAuth), if not derived correctly: `https://kanban.example.com` |

Example `compose.yml` override:

```yaml
services:
  kanban:
    build: .
    container_name: kanban
    restart: unless-stopped
    ports:
      - "80:8000"
    volumes:
      - ./kanban_data:/data
    environment:
      - KANBAN_USER=alice
      - KANBAN_PASS=my-secret-password
      - SESSION_TTL_HOURS=48
```

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn |
| Assistant | MCP (`mcp` Python SDK), OAuth 2.1 with PKCE |
| Database | SQLite (WAL mode) |
| Frontend | Vanilla HTML / CSS / JavaScript (no build step) |
| Container | Docker, Docker Compose |

## License

This project is licensed under the [GNU General Public License v2.0](LICENSE).
