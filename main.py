from fastapi import FastAPI, HTTPException, Depends, Response, Cookie, Request, Query
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Annotated
from typing import Optional, Any
from contextvars import ContextVar
import hashlib
import json
import sqlite3
import os
import secrets
import time
import re
import calendar
from datetime import datetime, timezone, date, timedelta

try:
    from passlib.context import CryptContext
    pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
    def hash_pass(p: str) -> str: return pwd_ctx.hash(p)
    def verify_pass(p: str, h: str) -> bool: return pwd_ctx.verify(p, h)
except ImportError:
    # Fallback if passlib not installed — still salted via hmac
    import hashlib
    import hmac
    _SALT = os.environ.get("PASSWORD_SALT", secrets.token_hex(16))
    def hash_pass(p: str) -> str:
        return hmac.new(_SALT.encode(), p.encode(), hashlib.sha256).hexdigest()
    def verify_pass(p: str, h: str) -> bool:
        return hmac.compare_digest(hash_pass(p), h)

import mcp_http
import oauth

# The lifespan runs the MCP session managers alongside the app (no-op without `mcp`).
app = FastAPI(title="MyKaBo", lifespan=mcp_http.lifespan)

# ─── CORS ─────────────────────────────────────────────────────────────────────
_ALLOWED_ORIGINS = [o.strip() for o in
    os.environ.get("ALLOWED_ORIGINS", "http://localhost:8000").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DB = os.environ.get("DB_PATH", "kanban.db")

# ─── AUTH CONFIG ──────────────────────────────────────────────────────────────
USERNAME    = os.environ.get("KANBAN_USER", "admin")
_RAW_PASS   = os.environ.get("KANBAN_PASS", "changeme")
PASS_HASH   = hash_pass(_RAW_PASS)
SESSION_TTL   = int(os.environ.get("SESSION_TTL_HOURS", "24"))
# Secure cookie: forced by COOKIE_SECURE=1/0, otherwise on when the public address is https.
_cs = os.environ.get("COOKIE_SECURE", "").strip().lower()
COOKIE_SECURE = (_cs in ("1", "true", "yes")) if _cs else os.environ.get("MYKABO_PUBLIC_URL", "").lower().startswith("https://")
REMEMBER_TTL  = int(os.environ.get("REMEMBER_TTL_HOURS", str(30 * 24)))

# Brute-force protection: track failed attempts per IP
_failed: dict[str, list[float]] = {}   # ip -> list of epoch timestamps
_MAX_ATTEMPTS  = 10
_WINDOW_SECS   = 300   # 5 min window


def _is_locked(ip: str) -> bool:
    now = time.time()
    attempts = [t for t in _failed.get(ip, []) if now - t < _WINDOW_SECS]
    _failed[ip] = attempts
    return len(attempts) >= _MAX_ATTEMPTS

def _record_failure(ip: str):
    _failed.setdefault(ip, []).append(time.time())

def _clear_failures(ip: str):
    _failed.pop(ip, None)

def create_session(remember: bool = False) -> tuple[str, int]:
    """Returns (token, ttl_hours). Cleans up expired sessions as a side-effect."""
    ttl = REMEMBER_TTL if remember else SESSION_TTL
    tok = secrets.token_urlsafe(32)
    expires = time.time() + ttl * 3600
    conn = get_db()
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
    conn.execute("INSERT INTO sessions (token, expires_at) VALUES (?, ?)", (tok, expires))
    conn.commit()
    conn.close()
    return tok, ttl

# ─── ACCESS TOKENS (assistant MCP) ────────────────────────────────────────────
# A token lets an assistant (Claude over MCP) act on the board, or only read it.
# It is sent as `Authorization: Bearer mkb_…`; only its SHA-256 is stored.
TOKEN_PREFIX = "mkb_"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()

def create_api_token(name: str, read_only: bool = False) -> tuple[dict, str]:
    """Returns (public info, raw token). The raw token is never stored."""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    info = {"id": secrets.token_urlsafe(8), "name": name, "read_only": read_only,
            "created_at": datetime.now(timezone.utc).isoformat(), "last_used": None}
    conn = get_db()
    conn.execute(
        "INSERT INTO api_tokens (id, name, token_hash, read_only, created_at) VALUES (?,?,?,?,?)",
        (info["id"], name, _hash_token(raw), int(read_only), info["created_at"]),
    )
    conn.commit()
    conn.close()
    return info, raw

def token_info(raw: str) -> Optional[dict]:
    """The token's record (and `last_used` refreshed), or None if unknown."""
    if not raw.startswith(TOKEN_PREFIX):
        return None
    conn = get_db()
    row = conn.execute("SELECT id, read_only FROM api_tokens WHERE token_hash = ?",
                       (_hash_token(raw),)).fetchone()
    if row:
        conn.execute("UPDATE api_tokens SET last_used = ? WHERE id = ?",
                     (datetime.now(timezone.utc).isoformat(), row["id"]))
        conn.commit()
    conn.close()
    return {"id": row["id"], "read_only": bool(row["read_only"])} if row else None

def require_auth(request: Request, session: Optional[str] = Cookie(default=None)) -> str:
    request.state.via_token = False
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        tok = token_info(header[7:].strip())
        if not tok:
            raise HTTPException(401, "Jeton d'accès invalide ou révoqué")
        if tok["read_only"] and request.method not in SAFE_METHODS:
            raise HTTPException(403, "Jeton en lecture seule : modification impossible.")
        request.state.via_token = True
        return "token:" + tok["id"]
    if not session:
        raise HTTPException(401, "Non authentifié")
    conn = get_db()
    row = conn.execute(
        "SELECT expires_at FROM sessions WHERE token = ?", (session,)
    ).fetchone()
    conn.close()
    if not row:
        raise HTTPException(401, "Non authentifié")
    if time.time() > row["expires_at"]:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token = ?", (session,))
        conn.commit()
        conn.close()
        raise HTTPException(401, "Session expirée")
    return session

def require_session(request: Request, session: str = Depends(require_auth)) -> str:
    """Actions reserved to the person signed in with their password (never via a token):
    changing credentials, managing access tokens."""
    if getattr(request.state, "via_token", False):
        raise HTTPException(403, "Action réservée à l'interface : connectez-vous avec votre mot de passe.")
    return session

# Explicit allowlists to prevent SQL-injection via field names
_TASK_WRITABLE = frozenset({
    "title","description","column","color","category",
    "priority","due_date","position","stack_id","stack_pos","recurrence",
    "snooze_until",
})
_STACK_MOVE_WRITABLE = frozenset({"column","position"})

# ─── DB ───────────────────────────────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")   # safer concurrent reads
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS tasks (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        title       TEXT NOT NULL,
        description TEXT DEFAULT '',
        column      TEXT NOT NULL DEFAULT 'backlog',
        color       TEXT DEFAULT '#fef08a',
        category    TEXT DEFAULT '',
        priority    TEXT DEFAULT 'normal',
        due_date    TEXT DEFAULT NULL,
        position    INTEGER DEFAULT 0,
        archived    INTEGER DEFAULT 0,
        archived_at TEXT DEFAULT NULL,
        stack_id    TEXT DEFAULT NULL,
        stack_pos   INTEGER DEFAULT 0,
        workspace   TEXT NOT NULL DEFAULT 'perso',
        created_at  TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS comments (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id    INTEGER NOT NULL,
        content    TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS checklist_items (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id  INTEGER NOT NULL,
        text     TEXT NOT NULL,
        checked  INTEGER DEFAULT 0,
        position INTEGER DEFAULT 0,
        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS task_dependencies (
        task_id       INTEGER NOT NULL,
        depends_on_id INTEGER NOT NULL,
        PRIMARY KEY (task_id, depends_on_id),
        FOREIGN KEY (task_id)       REFERENCES tasks(id) ON DELETE CASCADE,
        FOREIGN KEY (depends_on_id) REFERENCES tasks(id) ON DELETE CASCADE
    )""")
    # Unique constraint on (stack_id, stack_pos) — apply only if not exists
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS
        uq_stack_pos ON tasks(stack_id, stack_pos)
        WHERE stack_id IS NOT NULL""")
    # Migrations
    existing = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    # An existing DB that predates workspaces: all its data is migrated to 'pro'
    # (the user's pre-existing board), leaving 'perso' empty for new use.
    migrating_to_workspaces = "workspace" not in existing
    legacy_ws = "pro" if migrating_to_workspaces else "perso"
    for col, defn in [
        ("archived",     "INTEGER DEFAULT 0"),
        ("archived_at",  "TEXT DEFAULT NULL"),
        ("stack_id",     "TEXT DEFAULT NULL"),
        ("stack_pos",    "INTEGER DEFAULT 0"),
        ("recurrence",   "TEXT DEFAULT NULL"),
        ("snooze_until", "TEXT DEFAULT NULL"),
        ("workspace",    "TEXT NOT NULL DEFAULT 'perso'"),
    ]:
        if col not in existing:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {defn}")
    if migrating_to_workspaces:
        conn.execute("UPDATE tasks SET workspace='pro'")
    c.execute("""CREATE TABLE IF NOT EXISTS sessions (
        token      TEXT PRIMARY KEY,
        expires_at REAL NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS wip_limits (
        workspace TEXT NOT NULL DEFAULT 'perso',
        col_id    TEXT NOT NULL,
        max_tasks INTEGER NOT NULL CHECK(max_tasks > 0),
        PRIMARY KEY (workspace, col_id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS categories (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        name      TEXT NOT NULL,
        position  INTEGER NOT NULL DEFAULT 0,
        workspace TEXT NOT NULL DEFAULT 'perso',
        UNIQUE (workspace, name)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS config (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS api_tokens (
        id         TEXT PRIMARY KEY,
        name       TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,
        read_only  INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        last_used  TEXT
    )""")
    # Structural migrations: add workspace scoping to pre-existing tables.
    # CREATE TABLE IF NOT EXISTS above is a no-op on old DBs, so rebuild here.
    wip_cols = {r[1] for r in conn.execute("PRAGMA table_info(wip_limits)").fetchall()}
    if "workspace" not in wip_cols:
        conn.execute("ALTER TABLE wip_limits RENAME TO wip_limits_old")
        conn.execute("""CREATE TABLE wip_limits (
            workspace TEXT NOT NULL DEFAULT 'perso',
            col_id    TEXT NOT NULL,
            max_tasks INTEGER NOT NULL CHECK(max_tasks > 0),
            PRIMARY KEY (workspace, col_id)
        )""")
        conn.execute("INSERT INTO wip_limits (workspace, col_id, max_tasks) "
                     "SELECT ?, col_id, max_tasks FROM wip_limits_old", (legacy_ws,))
        conn.execute("DROP TABLE wip_limits_old")
    cat_cols = {r[1] for r in conn.execute("PRAGMA table_info(categories)").fetchall()}
    if "workspace" not in cat_cols:
        conn.execute("ALTER TABLE categories RENAME TO categories_old")
        conn.execute("""CREATE TABLE categories (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            name      TEXT NOT NULL,
            position  INTEGER NOT NULL DEFAULT 0,
            workspace TEXT NOT NULL DEFAULT 'perso',
            UNIQUE (workspace, name)
        )""")
        conn.execute("INSERT INTO categories (id, name, position, workspace) "
                     "SELECT id, name, position, ? FROM categories_old", (legacy_ws,))
        conn.execute("DROP TABLE categories_old")
    # One-time seed: import distinct categories from existing tasks
    if conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 0:
        distinct = conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM tasks "
            "WHERE category IS NOT NULL AND category != '' "
            "GROUP BY category ORDER BY cnt DESC, category"
        ).fetchall()
        for i, row in enumerate(distinct):
            conn.execute(
                "INSERT OR IGNORE INTO categories (name, position, workspace) VALUES (?, ?, ?)",
                (row["category"], i, legacy_ws)
            )
    # Land the user on their migrated board (pro) instead of the empty perso one.
    if migrating_to_workspaces:
        conn.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES ('active_workspace', 'pro')"
        )
    conn.commit()
    conn.close()

init_db()

def _load_stored_credentials():
    global USERNAME, PASS_HASH
    conn = get_db()
    rows = conn.execute(
        "SELECT key, value FROM config WHERE key IN ('username','pass_hash')"
    ).fetchall()
    conn.close()
    for row in rows:
        if row["key"] == "username":
            USERNAME = row["value"]
        elif row["key"] == "pass_hash":
            PASS_HASH = row["value"]

_load_stored_credentials()

# ─── MODELS ───────────────────────────────────────────────────────────────────
COLUMNS = ["backlog","todo","inprogress","blocked","done","abandoned"]
WORKSPACES = ("perso", "pro")
DEFAULT_WORKSPACE = "perso"

# A request may name its workspace with an `X-Workspace` header (the MCP assistant
# does): it then works on that workspace without switching the one shown in the UI.
_workspace_override: ContextVar[Optional[str]] = ContextVar("mykabo_workspace", default=None)

class WorkspaceHeaderMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        ws = None
        if scope["type"] == "http":
            for key, value in scope.get("headers", []):
                if key == b"x-workspace":
                    ws = value.decode("latin-1").strip().lower()
                    break
        token = _workspace_override.set(ws if ws in WORKSPACES else None)
        try:
            await self.app(scope, receive, send)
        finally:
            _workspace_override.reset(token)

app.add_middleware(WorkspaceHeaderMiddleware)

def get_active_workspace(conn) -> str:
    override = _workspace_override.get()
    if override:
        return override
    row = conn.execute(
        "SELECT value FROM config WHERE key='active_workspace'"
    ).fetchone()
    if row and row["value"] in WORKSPACES:
        return row["value"]
    return DEFAULT_WORKSPACE

def set_active_workspace(conn, ws: str):
    conn.execute(
        "INSERT OR REPLACE INTO config (key, value) VALUES ('active_workspace', ?)",
        (ws,),
    )

class WorkspaceUpdate(BaseModel):
    workspace: str

class MoveWorkspaceRequest(BaseModel):
    task_ids: list[int]
    workspace: str

class LoginRequest(BaseModel):
    username: str
    password: str
    remember: bool = False

# Length limits enforced by the API (the UI mirrors them); a longer value is a 422.
Title       = Annotated[str, Field(min_length=1, max_length=200)]
Description = Annotated[str, Field(max_length=5000)]
Category    = Annotated[str, Field(max_length=50)]

class TaskCreate(BaseModel):
    title:        Title
    description:  Optional[Description] = ""
    column:       Optional[str] = "backlog"
    color:        Optional[str] = "#fef08a"
    category:     Optional[Category] = ""
    priority:     Optional[str] = "normal"
    due_date:     Optional[str] = None
    recurrence:   Optional[str] = None
    snooze_until: Optional[str] = None

class TaskUpdate(BaseModel):
    title:        Optional[Title] = None
    description:  Optional[Description] = None
    column:       Optional[str] = None
    color:        Optional[str] = None
    category:     Optional[Category] = None
    priority:     Optional[str] = None
    due_date:     Optional[str] = None
    position:     Optional[int] = None
    stack_id:     Optional[str] = None
    stack_pos:    Optional[int] = None
    recurrence:   Optional[str] = None
    snooze_until: Optional[str] = None

class CommentCreate(BaseModel):
    content: Annotated[str, Field(min_length=1, max_length=2000)]

class ChecklistItemCreate(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=200)]

class ChecklistItemUpdate(BaseModel):
    text:     Optional[str] = None
    checked:  Optional[int] = None
    position: Optional[int] = None

class ChecklistReorder(BaseModel):
    item_ids: list[int]   # full list of item ids in their new order

class DependencyUpdate(BaseModel):
    depends_on: list[int] = []

class StackCreate(BaseModel):
    task_ids: list[int]

class WipLimitUpdate(BaseModel):
    max_tasks: Optional[int] = None   # None or ≤0  removes the limit

class TokenCreate(BaseModel):
    name: str
    read_only: bool = False

class ChangeCredentials(BaseModel):
    current_password: str
    new_username: Optional[str] = None
    new_password: Optional[str] = None

class CategoryCreate(BaseModel):
    name: str   # length checked in the handler (400 with a message), kept for the UI

class CategoryUpdate(BaseModel):
    name:     Optional[str] = None
    position: Optional[int] = None

class ImportRequest(BaseModel):
    mode: str   # "merge" | "replace"
    data: Any

RECURRENCES = {"daily", "weekly", "monthly", "yearly"}

def _next_due(due_str: str | None, recurrence: str) -> str | None:
    if not due_str:
        return None
    d = date.fromisoformat(due_str)
    if recurrence == "daily":
        return (d + timedelta(days=1)).isoformat()
    if recurrence == "weekly":
        return (d + timedelta(weeks=1)).isoformat()
    if recurrence == "monthly":
        month = d.month % 12 + 1
        year  = d.year + (1 if d.month == 12 else 0)
        day   = min(d.day, calendar.monthrange(year, month)[1])
        return date(year, month, day).isoformat()
    if recurrence == "yearly":
        year = d.year + 1
        day  = min(d.day, calendar.monthrange(year, d.month)[1])
        return date(year, d.month, day).isoformat()
    return due_str

def row_to_dict(r): return dict(r)

# Detect a cycle in a directed graph expressed as {node: set(neighbours)}.
# Edge a -> b means "task a is blocked by task b" (a depends on b).
def _has_cycle(edges: dict[int, set[int]]) -> bool:
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[int, int] = {}
    def visit(u: int) -> bool:
        color[u] = GRAY
        for v in edges.get(u, ()):
            cv = color.get(v, WHITE)
            if cv == GRAY:
                return True
            if cv == WHITE and visit(v):
                return True
        color[u] = BLACK
        return False
    for node in list(edges.keys()):
        if color.get(node, WHITE) == WHITE and visit(node):
            return True
    return False

# Returns the canonical category value. Empty/None clears it; otherwise it must
# match an existing category name in the categories table (strict mode).
def _validate_category(conn, value, ws) -> str:
    if value is None or value == "":
        return ""
    name = value.strip()
    if not name:
        return ""
    if not conn.execute(
        "SELECT 1 FROM categories WHERE name=? AND workspace=?", (name, ws)
    ).fetchone():
        raise HTTPException(
            400,
            f"Cat\u00e9gorie inconnue : \u00ab\u00a0{name}\u00a0\u00bb. Cr\u00e9ez-la d'abord via la gestion des cat\u00e9gories."
        )
    return name

# ─── AUTH ─────────────────────────────────────────────────────────────────────
@app.post("/api/login")
def login(req: LoginRequest, request: Request, response: Response):
    ip = request.client.host if request.client else "unknown"
    if _is_locked(ip):
        raise HTTPException(429, "Trop de tentatives. Réessayez dans quelques minutes.")
    if req.username != USERNAME or not verify_pass(req.password, PASS_HASH):
        _record_failure(ip)
        raise HTTPException(401, "Identifiants incorrects")
    _clear_failures(ip)
    tok, ttl = create_session(req.remember)
    response.set_cookie("session", tok, httponly=True, samesite="lax", secure=COOKIE_SECURE,
                        max_age=ttl * 3600)
    return {"ok": True}

@app.post("/api/logout")
def logout(response: Response, session: Optional[str] = Cookie(default=None)):
    if session:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token = ?", (session,))
        conn.commit()
        conn.close()
    response.delete_cookie("session")
    return {"ok": True}

@app.get("/api/me")
def me(session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    conn.close()
    return {"username": USERNAME, "workspace": ws}

# ─── WORKSPACE ────────────────────────────────────────────────────────────────
@app.get("/api/workspace")
def get_workspace(session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    conn.close()
    return {"active": ws, "available": list(WORKSPACES)}

@app.put("/api/workspace")
def put_workspace(body: WorkspaceUpdate, session: str = Depends(require_auth)):
    if body.workspace not in WORKSPACES:
        raise HTTPException(400, "Espace de travail inconnu")
    conn = get_db()
    set_active_workspace(conn, body.workspace)
    conn.commit()
    conn.close()
    return {"active": body.workspace}

@app.patch("/api/credentials")
def change_credentials(body: ChangeCredentials, session: str = Depends(require_session)):
    global USERNAME, PASS_HASH
    if not verify_pass(body.current_password, PASS_HASH):
        raise HTTPException(401, "Mot de passe actuel incorrect")
    new_username = body.new_username.strip() if body.new_username else None
    new_password = body.new_password
    if not new_username and not new_password:
        raise HTTPException(400, "Aucune modification demandée")
    if new_username and len(new_username) < 3:
        raise HTTPException(400, "Le nom d'utilisateur doit comporter au moins 3 caractères")
    if new_password and len(new_password) < 6:
        raise HTTPException(400, "Le mot de passe doit comporter au moins 6 caractères")
    conn = get_db()
    if new_username:
        USERNAME = new_username
        conn.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES ('username', ?)", (new_username,)
        )
    if new_password:
        PASS_HASH = hash_pass(new_password)
        conn.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES ('pass_hash', ?)", (PASS_HASH,)
        )
    conn.commit()
    conn.close()
    return {"ok": True, "username": USERNAME}

@app.get("/api/version")
def version():
    """Public: lets the MCP assistant recognise the server, and serves as a health check.
    `mcp`: the `/mcp` endpoint is available; `oauth`: a client can connect by address alone."""
    return {"name": "mykabo", "mcp": bool(getattr(app.state, "mcp", False)),
            "oauth": bool(getattr(app.state, "oauth", None))}

# ─── ACCESS TOKENS ────────────────────────────────────────────────────────────
@app.get("/api/tokens")
def list_tokens(session: str = Depends(require_session)):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, name, read_only, created_at, last_used FROM api_tokens ORDER BY created_at"
    ).fetchall()
    conn.close()
    return [{**row_to_dict(r), "read_only": bool(r["read_only"])} for r in rows]

@app.post("/api/tokens", status_code=201)
def create_token(body: TokenCreate, session: str = Depends(require_session)):
    name = body.name.strip()[:80]
    if not name:
        raise HTTPException(400, "Le nom du jeton est requis.")
    info, raw = create_api_token(name, body.read_only)
    return {**info, "token": raw}

@app.delete("/api/tokens/{token_id}", status_code=204)
def delete_token(token_id: str, session: str = Depends(require_session)):
    conn = get_db()
    cur = conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(404, "Jeton introuvable")

# ─── TASKS ────────────────────────────────────────────────────────────────────
@app.get("/api/tasks")
def get_tasks(session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    rows = conn.execute(
        "SELECT * FROM tasks WHERE archived=0 AND workspace=? ORDER BY column, position, id",
        (ws,),
    ).fetchall()
    # Latest block reason of every blocked task, in a single query (window function)
    block_reasons: dict[int, str] = {}
    blocked_ids = [r["id"] for r in rows if r["column"] == "blocked"]
    if blocked_ids:
        ph = ",".join("?" * len(blocked_ids))
        for last in conn.execute(
            f"""SELECT task_id, content FROM (
                    SELECT task_id, content,
                           ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY created_at DESC, id DESC) AS rn
                    FROM comments
                    WHERE task_id IN ({ph}) AND content LIKE '🚧 [BLOQUÉ%'
                ) WHERE rn = 1""", blocked_ids,
        ).fetchall():
            m = re.search(r"Cause : (.+)$", last["content"])
            block_reasons[last["task_id"]] = m.group(1) if m else last["content"]
    # Batch checklist progress counts
    all_ids = [r["id"] for r in rows]
    checklist_counts: dict[int, dict] = {}
    if all_ids:
        ph = ",".join("?" * len(all_ids))
        for r in conn.execute(
            f"SELECT task_id, COUNT(*) AS total, SUM(checked) AS done "
            f"FROM checklist_items WHERE task_id IN ({ph}) GROUP BY task_id",
            all_ids,
        ).fetchall():
            checklist_counts[r["task_id"]] = {"total": r["total"], "done": r["done"] or 0}
    # Batch dependency info ("blocked by" relationships)
    deps_map: dict[int, list[int]] = {}
    for r in conn.execute(
        "SELECT task_id, depends_on_id FROM task_dependencies"
    ).fetchall():
        deps_map.setdefault(r["task_id"], []).append(r["depends_on_id"])
    # A prerequisite is considered satisfied once it reaches a terminal column
    # ('done' = completed, 'abandoned' = discarded — either way it won't block).
    _RESOLVED_COLS = {"done", "abandoned"}
    status_map = {
        r["id"]: (r["column"], r["title"])
        for r in conn.execute("SELECT id, column, title FROM tasks").fetchall()
    }
    result = {col: [] for col in COLUMNS}
    for t in rows:
        d = row_to_dict(t)
        if d["column"] == "blocked" and d["id"] in block_reasons:
            d["block_reason"] = block_reasons[d["id"]]
        if d["id"] in checklist_counts:
            d["checklist_count"] = checklist_counts[d["id"]]
        if d["id"] in deps_map:
            dep_ids = deps_map[d["id"]]
            waiting = [pid for pid in dep_ids
                       if status_map.get(pid, ("", ""))[0] not in _RESOLVED_COLS]
            # `waiting`: titles of the unfinished prerequisites, for the card's sticker
            d["deps"] = {"total": len(dep_ids), "open": len(waiting),
                         "waiting": [status_map[pid][1] for pid in waiting if pid in status_map]}
        col = d["column"]
        if col in result:
            result[col].append(d)
    conn.close()
    return result

@app.get("/api/tasks/archived")
def get_archived(response: Response,
                 limit: int = Query(50, ge=1, le=500),
                 offset: int = Query(0, ge=0),
                 session: str = Depends(require_auth)):
    """Most recent first. `X-Total-Count` carries the total, so a client can page."""
    conn = get_db()
    ws = get_active_workspace(conn)
    total = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE archived=1 AND workspace=?", (ws,)
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT * FROM tasks WHERE archived=1 AND workspace=? "
        "ORDER BY archived_at DESC, id DESC LIMIT ? OFFSET ?",
        (ws, limit, offset),
    ).fetchall()
    conn.close()
    response.headers["X-Total-Count"] = str(total)
    return [row_to_dict(r) for r in rows]

@app.post("/api/tasks", status_code=201)
def create_task(task: TaskCreate, session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    category = _validate_category(conn, task.category, ws)
    mp = conn.execute(
        "SELECT COALESCE(MAX(position),0) FROM tasks WHERE column=? AND workspace=?",
        (task.column, ws),
    ).fetchone()[0]
    recurrence = task.recurrence if task.recurrence in RECURRENCES else None
    c = conn.cursor()
    c.execute(
        "INSERT INTO tasks (title,description,column,color,category,priority,due_date,position,recurrence,snooze_until,workspace)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (task.title, task.description, task.column, task.color,
         category, task.priority, task.due_date, mp + 1, recurrence,
         task.snooze_until or None, ws)
    )
    tid = c.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.get("/api/tasks/{task_id}")
def get_task(task_id: int, session: str = Depends(require_auth)):
    conn = get_db()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Task not found")
    d = row_to_dict(row)
    d["comments"] = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM comments WHERE task_id=? ORDER BY created_at", (task_id,)
    ).fetchall()]
    d["checklist"] = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM checklist_items WHERE task_id=? ORDER BY position, id", (task_id,)
    ).fetchall()]
    d["depends_on"] = [row_to_dict(r) for r in conn.execute(
        "SELECT t.id, t.title, t.column FROM task_dependencies dp "
        "JOIN tasks t ON t.id = dp.depends_on_id "
        "WHERE dp.task_id=? ORDER BY t.title", (task_id,)
    ).fetchall()]
    conn.close()
    return d

@app.patch("/api/tasks/{task_id}")
def update_task(task_id: int, update: TaskUpdate, session: str = Depends(require_auth)):
    conn = get_db()
    if not conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Task not found")
    fields = {k: v for k, v in update.model_dump().items()
              if v is not None and k in _TASK_WRITABLE}
    if "category" in fields:
        fields["category"] = _validate_category(
            conn, fields["category"], get_active_workspace(conn))
    # An empty string clears these optional fields (stored as NULL); an unknown
    # recurrence value is ignored.
    if "recurrence" in fields and fields["recurrence"] not in RECURRENCES:
        if fields["recurrence"] == "":
            fields["recurrence"] = None
        else:
            fields.pop("recurrence")
    for key in ("snooze_until", "due_date"):
        if key in fields and not fields[key]:
            fields[key] = None
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE tasks SET {sets} WHERE id=?", (*fields.values(), task_id))
        conn.commit()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.post("/api/tasks/{task_id}/archive")
def archive_task(task_id: int, session: str = Depends(require_auth)):
    conn = get_db()
    task_row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not task_row:
        conn.close()
        raise HTTPException(404, "Task not found")
    task_data = row_to_dict(task_row)
    sid = task_data.get("stack_id")
    conn.execute(
        "UPDATE tasks SET archived=1, archived_at=?, stack_id=NULL WHERE id=?",
        (datetime.now(timezone.utc).isoformat(), task_id)
    )
    conn.commit()
    if sid:
        remaining = conn.execute(
            "SELECT id FROM tasks WHERE stack_id=? AND archived=0", (sid,)
        ).fetchall()
        if len(remaining) < 2:
            for r in remaining:
                conn.execute("UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE id=?", (r["id"],))
            conn.commit()
    # Spawn next occurrence for recurring tasks
    next_task = None
    if task_data.get("recurrence") in RECURRENCES:
        next_due = _next_due(task_data.get("due_date"), task_data["recurrence"])
        ws = task_data.get("workspace") or DEFAULT_WORKSPACE
        mp = conn.execute(
            "SELECT COALESCE(MAX(position),0) FROM tasks WHERE column='backlog' AND workspace=?",
            (ws,),
        ).fetchone()[0]
        c = conn.cursor()
        c.execute(
            "INSERT INTO tasks (title,description,column,color,category,priority,"
            "due_date,position,recurrence,workspace) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task_data["title"], task_data["description"], "backlog",
             task_data["color"], task_data["category"], task_data["priority"],
             next_due, mp + 1, task_data["recurrence"], ws)
        )
        new_id = c.lastrowid
        conn.commit()
        next_task = row_to_dict(conn.execute("SELECT * FROM tasks WHERE id=?", (new_id,)).fetchone())
    conn.close()
    return {"ok": True, "next_task": next_task}

@app.post("/api/tasks/{task_id}/unarchive")
def unarchive_task(task_id: int, session: str = Depends(require_auth)):
    conn = get_db()
    if not conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Task not found")
    conn.execute(
        "UPDATE tasks SET archived=0, archived_at=NULL WHERE id=?", (task_id,)
    )
    conn.commit()
    conn.close()
    return {"ok": True}

@app.post("/api/tasks/{task_id}/move-top")
def move_task_to_top(task_id: int, session: str = Depends(require_auth)):
    """Send a card (or its whole stack) to the top of its column."""
    conn = get_db()
    row = conn.execute(
        "SELECT column, workspace, stack_id, archived FROM tasks WHERE id=?", (task_id,)
    ).fetchone()
    if not row or row["archived"]:
        conn.close()
        raise HTTPException(404, "Task not found")
    min_pos = conn.execute(
        "SELECT COALESCE(MIN(position),0) FROM tasks "
        "WHERE column=? AND workspace=? AND archived=0",
        (row["column"], row["workspace"]),
    ).fetchone()[0]
    # Ordering is relative, so one below the current minimum is enough.
    # Stacked cards share a single position, so the stack moves as one unit.
    new_pos = min_pos - 1
    if row["stack_id"]:
        conn.execute("UPDATE tasks SET position=? WHERE stack_id=?",
                     (new_pos, row["stack_id"]))
    else:
        conn.execute("UPDATE tasks SET position=? WHERE id=?", (new_pos, task_id))
    conn.commit()
    conn.close()
    return {"ok": True, "position": new_pos}

@app.delete("/api/tasks/{task_id}", status_code=204)
def delete_task(task_id: int, session: str = Depends(require_auth)):
    conn = get_db()
    # Dissolve stack if needed before deleting
    row = conn.execute("SELECT stack_id FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row and row["stack_id"]:
        sid = row["stack_id"]
        conn.execute("UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE id=?", (task_id,))
        remaining = conn.execute(
            "SELECT id FROM tasks WHERE stack_id=?", (sid,)
        ).fetchall()
        if len(remaining) < 2:
            for r in remaining:
                conn.execute("UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE id=?", (r["id"],))
    conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    conn.commit()
    conn.close()

@app.post("/api/tasks/move-workspace")
def move_tasks_workspace(body: MoveWorkspaceRequest,
                         session: str = Depends(require_auth)):
    if body.workspace not in WORKSPACES:
        raise HTTPException(400, "Espace de travail inconnu")
    conn = get_db()
    moved_ids: list[int] = []
    dropped_category = 0
    source_stacks: set[str] = set()
    for tid in body.task_ids:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row or row["workspace"] == body.workspace:
            continue
        # Place at the end of the same column in the target workspace
        mp = conn.execute(
            "SELECT COALESCE(MAX(position),0) FROM tasks WHERE column=? AND workspace=?",
            (row["column"], body.workspace),
        ).fetchone()[0]
        # Categories are workspace-scoped: keep the label only if it exists there
        cat = row["category"] or ""
        if cat and not conn.execute(
            "SELECT 1 FROM categories WHERE name=? AND workspace=?", (cat, body.workspace)
        ).fetchone():
            cat = ""
            dropped_category += 1
        if row["stack_id"]:
            source_stacks.add(row["stack_id"])
        conn.execute(
            "UPDATE tasks SET workspace=?, position=?, category=?, stack_id=NULL, stack_pos=0 "
            "WHERE id=?",
            (body.workspace, mp + 1, cat, tid),
        )
        moved_ids.append(tid)
    # Cross-workspace dependencies are not allowed: drop any link touching a moved task
    if moved_ids:
        ph = ",".join("?" * len(moved_ids))
        conn.execute(
            f"DELETE FROM task_dependencies "
            f"WHERE task_id IN ({ph}) OR depends_on_id IN ({ph})",
            moved_ids + moved_ids,
        )
    # Dissolve source stacks that are left with fewer than 2 members
    for sid in source_stacks:
        remaining = conn.execute(
            "SELECT id FROM tasks WHERE stack_id=? AND archived=0", (sid,)
        ).fetchall()
        if len(remaining) < 2:
            for r in remaining:
                conn.execute(
                    "UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE id=?", (r["id"],)
                )
    conn.commit()
    conn.close()
    return {"ok": True, "moved": len(moved_ids), "dropped_category": dropped_category}

# ─── WIP LIMITS ───────────────────────────────────────────────────────────────
@app.get("/api/wip_limits")
def get_wip_limits(session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    rows = conn.execute(
        "SELECT col_id, max_tasks FROM wip_limits WHERE workspace=?", (ws,)
    ).fetchall()
    conn.close()
    return {r["col_id"]: r["max_tasks"] for r in rows}

@app.patch("/api/wip_limits/{col_id}")
def set_wip_limit(col_id: str, body: WipLimitUpdate,
                  session: str = Depends(require_auth)):
    if col_id not in COLUMNS:
        raise HTTPException(400, f"Colonne inconnue : {col_id}")
    conn = get_db()
    ws = get_active_workspace(conn)
    if body.max_tasks is None or body.max_tasks <= 0:
        conn.execute("DELETE FROM wip_limits WHERE col_id=? AND workspace=?",
                     (col_id, ws))
    else:
        conn.execute(
            "INSERT OR REPLACE INTO wip_limits (workspace, col_id, max_tasks) VALUES (?, ?, ?)",
            (ws, col_id, body.max_tasks),
        )
    conn.commit()
    rows = conn.execute(
        "SELECT col_id, max_tasks FROM wip_limits WHERE workspace=?", (ws,)
    ).fetchall()
    conn.close()
    return {r["col_id"]: r["max_tasks"] for r in rows}

# ─── CATEGORIES ───────────────────────────────────────────────────────────────
@app.get("/api/categories")
def list_categories(session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    rows = conn.execute(
        "SELECT * FROM categories WHERE workspace=? ORDER BY position, name", (ws,)
    ).fetchall()
    conn.close()
    return [row_to_dict(r) for r in rows]

@app.post("/api/categories", status_code=201)
def create_category(body: CategoryCreate, session: str = Depends(require_auth)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Le nom est requis.")
    if len(name) > 50:
        raise HTTPException(400, "Nom trop long (50 caractères max).")
    conn = get_db()
    ws = get_active_workspace(conn)
    if conn.execute(
        "SELECT 1 FROM categories WHERE name=? AND workspace=?", (name, ws)
    ).fetchone():
        conn.close()
        raise HTTPException(409, f"« {name} » existe déjà.")
    max_pos = conn.execute(
        "SELECT COALESCE(MAX(position), -1) FROM categories WHERE workspace=?", (ws,)
    ).fetchone()[0]
    c = conn.cursor()
    c.execute("INSERT INTO categories (name, position, workspace) VALUES (?, ?, ?)",
              (name, max_pos + 1, ws))
    cid = c.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.patch("/api/categories/{cat_id}")
def update_category(cat_id: int, update: CategoryUpdate,
                    session: str = Depends(require_auth)):
    conn = get_db()
    row = conn.execute("SELECT * FROM categories WHERE id=?", (cat_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Catégorie introuvable")
    ws = row["workspace"]
    old_name = row["name"]
    if update.name is not None:
        new_name = update.name.strip()
        if not new_name:
            conn.close()
            raise HTTPException(400, "Le nom est requis.")
        if len(new_name) > 50:
            conn.close()
            raise HTTPException(400, "Nom trop long (50 caractères max).")
        if new_name != old_name:
            dup = conn.execute(
                "SELECT 1 FROM categories WHERE name=? AND workspace=? AND id!=?",
                (new_name, ws, cat_id)
            ).fetchone()
            if dup:
                conn.close()
                raise HTTPException(409, f"« {new_name} » existe déjà.")
            conn.execute("UPDATE categories SET name=? WHERE id=?", (new_name, cat_id))
            # Propagate rename to all tasks using this category (same workspace)
            conn.execute("UPDATE tasks SET category=? WHERE category=? AND workspace=?",
                         (new_name, old_name, ws))
    if update.position is not None:
        conn.execute("UPDATE categories SET position=? WHERE id=?",
                     (update.position, cat_id))
    conn.commit()
    row = conn.execute("SELECT * FROM categories WHERE id=?", (cat_id,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.delete("/api/categories/{cat_id}", status_code=204)
def delete_category(cat_id: int, session: str = Depends(require_auth)):
    conn = get_db()
    row = conn.execute(
        "SELECT name, workspace FROM categories WHERE id=?", (cat_id,)
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Catégorie introuvable")
    # Silently clear the category on all affected tasks (same workspace), then delete.
    conn.execute("UPDATE tasks SET category='' WHERE category=? AND workspace=?",
                 (row["name"], row["workspace"]))
    conn.execute("DELETE FROM categories WHERE id=?", (cat_id,))
    conn.commit()
    conn.close()

# ─── COMMENTS ─────────────────────────────────────────────────────────────────
@app.post("/api/tasks/{task_id}/comments", status_code=201)
def add_comment(task_id: int, comment: CommentCreate,
                session: str = Depends(require_auth)):
    conn = get_db()
    if not conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Task not found")
    c = conn.cursor()
    c.execute("INSERT INTO comments (task_id, content) VALUES (?,?)",
              (task_id, comment.content))
    cid = c.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM comments WHERE id=?", (cid,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.delete("/api/tasks/{task_id}/comments/{comment_id}", status_code=204)
def delete_comment(task_id: int, comment_id: int,
                   session: str = Depends(require_auth)):
    conn = get_db()
    conn.execute("DELETE FROM comments WHERE id=? AND task_id=?",
                 (comment_id, task_id))
    conn.commit()
    conn.close()

# ─── CHECKLIST ────────────────────────────────────────────────────────────────
@app.post("/api/tasks/{task_id}/checklist", status_code=201)
def add_checklist_item(task_id: int, body: ChecklistItemCreate,
                       session: str = Depends(require_auth)):
    conn = get_db()
    if not conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Task not found")
    max_pos = conn.execute(
        "SELECT COALESCE(MAX(position),0) FROM checklist_items WHERE task_id=?", (task_id,)
    ).fetchone()[0]
    c = conn.cursor()
    c.execute("INSERT INTO checklist_items (task_id, text, position) VALUES (?,?,?)",
              (task_id, body.text.strip(), max_pos + 1))
    cid = c.lastrowid
    conn.commit()
    row = conn.execute("SELECT * FROM checklist_items WHERE id=?", (cid,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.patch("/api/tasks/{task_id}/checklist/{item_id}")
def update_checklist_item(task_id: int, item_id: int, body: ChecklistItemUpdate,
                          session: str = Depends(require_auth)):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM checklist_items WHERE id=? AND task_id=?", (item_id, task_id)
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Checklist item not found")
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if "text" in fields:
        text = fields["text"].strip()
        if not text:
            conn.close()
            raise HTTPException(400, "Le texte de la sous-tâche ne peut pas être vide.")
        if len(text) > 200:
            conn.close()
            raise HTTPException(400, "Texte trop long (200 caractères max).")
        fields["text"] = text
    was_checked = bool(row["checked"])
    now_checked = bool(fields.get("checked", was_checked))
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE checklist_items SET {sets} WHERE id=?",
                     (*fields.values(), item_id))
    # Auto-comment when an item transitions unchecked → checked
    if not was_checked and now_checked:
        item_text = fields.get("text", row["text"])
        conn.execute(
            "INSERT INTO comments (task_id, content) VALUES (?,?)",
            (task_id, f"☑️ Sous-tâche réalisée : {item_text}")
        )
    conn.commit()
    row = conn.execute("SELECT * FROM checklist_items WHERE id=?", (item_id,)).fetchone()
    conn.close()
    return row_to_dict(row)

@app.put("/api/tasks/{task_id}/checklist/reorder")
def reorder_checklist(task_id: int, body: ChecklistReorder,
                      session: str = Depends(require_auth)):
    conn = get_db()
    if not conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Task not found")
    owned = {r["id"] for r in conn.execute(
        "SELECT id FROM checklist_items WHERE task_id=?", (task_id,)
    ).fetchall()}
    # Apply the requested order, ignoring ids that don't belong to this task.
    # Any item omitted from the payload keeps its relative order at the end.
    seen: set[int] = set()
    pos = 0
    for iid in body.item_ids:
        if iid not in owned or iid in seen:
            continue
        seen.add(iid)
        pos += 1
        conn.execute("UPDATE checklist_items SET position=? WHERE id=?", (pos, iid))
    for iid in [r["id"] for r in conn.execute(
        "SELECT id FROM checklist_items WHERE task_id=? ORDER BY position, id", (task_id,)
    ).fetchall() if r["id"] not in seen]:
        pos += 1
        conn.execute("UPDATE checklist_items SET position=? WHERE id=?", (pos, iid))
    conn.commit()
    rows = conn.execute(
        "SELECT * FROM checklist_items WHERE task_id=? ORDER BY position, id", (task_id,)
    ).fetchall()
    conn.close()
    return [row_to_dict(r) for r in rows]

@app.delete("/api/tasks/{task_id}/checklist/{item_id}", status_code=204)
def delete_checklist_item(task_id: int, item_id: int,
                          session: str = Depends(require_auth)):
    conn = get_db()
    conn.execute("DELETE FROM checklist_items WHERE id=? AND task_id=?", (item_id, task_id))
    conn.commit()
    conn.close()

# ─── DEPENDENCIES ─────────────────────────────────────────────────────────────
@app.put("/api/tasks/{task_id}/dependencies")
def set_dependencies(task_id: int, body: DependencyUpdate,
                     session: str = Depends(require_auth)):
    conn = get_db()
    trow = conn.execute("SELECT workspace FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not trow:
        conn.close()
        raise HTTPException(404, "Task not found")
    ws = trow["workspace"]
    # Sanitise: drop self-references and duplicates, validate existence.
    # Dependencies must live in the same workspace (watertight separation).
    deps: list[int] = []
    seen: set[int] = set()
    for dep in body.depends_on:
        if dep == task_id or dep in seen:
            continue
        if not conn.execute(
            "SELECT id FROM tasks WHERE id=? AND archived=0 AND workspace=?", (dep, ws)
        ).fetchone():
            conn.close()
            raise HTTPException(400, f"Tâche {dep} introuvable")
        seen.add(dep)
        deps.append(dep)
    # Build the proposed graph (all edges except this task's, plus the new ones)
    edges: dict[int, set[int]] = {}
    for r in conn.execute(
        "SELECT task_id, depends_on_id FROM task_dependencies WHERE task_id!=?",
        (task_id,),
    ).fetchall():
        edges.setdefault(r["task_id"], set()).add(r["depends_on_id"])
    edges[task_id] = set(deps)
    if _has_cycle(edges):
        conn.close()
        raise HTTPException(400, "Dépendance circulaire détectée")
    conn.execute("DELETE FROM task_dependencies WHERE task_id=?", (task_id,))
    for dep in deps:
        conn.execute(
            "INSERT INTO task_dependencies (task_id, depends_on_id) VALUES (?,?)",
            (task_id, dep),
        )
    conn.commit()
    conn.close()
    return {"ok": True, "depends_on": deps}

# ─── STACKS ───────────────────────────────────────────────────────────────────
@app.post("/api/stacks", status_code=201)
def create_stack(body: StackCreate, session: str = Depends(require_auth)):
    if len(body.task_ids) < 2:
        raise HTTPException(400, "A stack needs at least 2 tasks")
    conn = get_db()
    for tid in body.task_ids:
        row = conn.execute(
            "SELECT id, archived FROM tasks WHERE id=?", (tid,)
        ).fetchone()
        if not row or row["archived"]:
            conn.close()
            raise HTTPException(404, f"Task {tid} not found or archived")
    # All tasks in a stack must share the same column (the representative's column).
    # This ensures that unstacking puts every task back in the right column,
    # even when the pile was created by dragging across columns.
    target_col = conn.execute(
        "SELECT column FROM tasks WHERE id=?", (body.task_ids[0],)
    ).fetchone()["column"]
    sid = secrets.token_urlsafe(8)
    try:
        for i, tid in enumerate(body.task_ids):
            conn.execute("UPDATE tasks SET stack_id=?, stack_pos=?, column=? WHERE id=?",
                         (sid, i, target_col, tid))
        conn.commit()
    except sqlite3.IntegrityError:
        # Two writers reordered the same stack at once: let the client reload and retry.
        conn.rollback(); conn.close()
        raise HTTPException(409, "La pile a changé entre-temps : rechargez et réessayez.")
    rows = conn.execute(
        "SELECT * FROM tasks WHERE stack_id=? ORDER BY stack_pos", (sid,)
    ).fetchall()
    conn.close()
    return {"stack_id": sid, "tasks": [row_to_dict(r) for r in rows]}

@app.get("/api/stacks/{stack_id}")
def get_stack(stack_id: str, session: str = Depends(require_auth)):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM tasks WHERE stack_id=? ORDER BY stack_pos", (stack_id,)
    ).fetchall()
    if not rows:
        conn.close()
        raise HTTPException(404, "Stack not found")
    tasks = []
    for r in rows:
        d = row_to_dict(r)
        d["comments"] = [row_to_dict(c) for c in conn.execute(
            "SELECT * FROM comments WHERE task_id=? ORDER BY created_at", (d["id"],)
        ).fetchall()]
        tasks.append(d)
    conn.close()
    return {"stack_id": stack_id, "tasks": tasks}

@app.delete("/api/stacks/{stack_id}", status_code=200)
def unstack(stack_id: str, session: str = Depends(require_auth)):
    conn = get_db()
    conn.execute(
        "UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE stack_id=?", (stack_id,)
    )
    conn.commit()
    conn.close()
    return {"ok": True}

@app.delete("/api/stacks/{stack_id}/tasks/{task_id}", status_code=200)
def remove_from_stack(stack_id: str, task_id: int,
                      session: str = Depends(require_auth)):
    conn = get_db()
    conn.execute(
        "UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE id=? AND stack_id=?",
        (task_id, stack_id)
    )
    remaining = conn.execute(
        "SELECT id FROM tasks WHERE stack_id=?", (stack_id,)
    ).fetchall()
    if len(remaining) < 2:
        for r in remaining:
            conn.execute(
                "UPDATE tasks SET stack_id=NULL, stack_pos=0 WHERE id=?", (r["id"],)
            )
    else:
        try:
            # Two passes: the unique index on (stack_id, stack_pos) would otherwise trip
            # on an intermediate duplicate while renumbering.
            for i, r in enumerate(remaining):
                conn.execute("UPDATE tasks SET stack_pos=? WHERE id=?", (-1 - i, r["id"]))
            for i, r in enumerate(remaining):
                conn.execute("UPDATE tasks SET stack_pos=? WHERE id=?", (i, r["id"]))
        except sqlite3.IntegrityError:
            conn.rollback(); conn.close()
            raise HTTPException(409, "La pile a changé entre-temps : rechargez et réessayez.")
    conn.commit()
    conn.close()
    return {"ok": True}

@app.patch("/api/stacks/{stack_id}/move")
def move_stack(stack_id: str, update: TaskUpdate,
               session: str = Depends(require_auth)):
    conn = get_db()
    fields = {k: v for k, v in update.model_dump().items()
              if v is not None and k in _STACK_MOVE_WRITABLE}
    if not fields:
        conn.close()
        raise HTTPException(400, "Nothing to update")

    new_col = fields.get("column")
    if new_col:
        # Handle block/unblock side-effects for stacks
        reps = conn.execute(
            "SELECT id, column FROM tasks WHERE stack_id=?", (stack_id,)
        ).fetchall()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE tasks SET {sets} WHERE stack_id=?",
                     (*fields.values(), stack_id))
        conn.commit()
        # Return info needed by frontend for comments
        prev_cols = {r["id"]: r["column"] for r in reps}
        rows = conn.execute(
            "SELECT * FROM tasks WHERE stack_id=? ORDER BY stack_pos", (stack_id,)
        ).fetchall()
        conn.close()
        return {
            "tasks": [row_to_dict(r) for r in rows],
            "prev_cols": prev_cols,
            "new_col": new_col,
        }
    else:
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE tasks SET {sets} WHERE stack_id=?",
                     (*fields.values(), stack_id))
        conn.commit()
        rows = conn.execute(
            "SELECT * FROM tasks WHERE stack_id=? ORDER BY stack_pos", (stack_id,)
        ).fetchall()
        conn.close()
        return {"tasks": [row_to_dict(r) for r in rows]}

# ─── EXPORT / IMPORT ─────────────────────────────────────────────────────────
@app.get("/api/export")
def export_data(session: str = Depends(require_auth)):
    conn = get_db()
    ws = get_active_workspace(conn)
    rows      = conn.execute("SELECT * FROM tasks WHERE workspace=? ORDER BY id", (ws,)).fetchall()
    cats      = conn.execute("SELECT * FROM categories WHERE workspace=? ORDER BY position, name", (ws,)).fetchall()
    wip_rows  = conn.execute("SELECT col_id, max_tasks FROM wip_limits WHERE workspace=?", (ws,)).fetchall()
    task_list = []
    for t in rows:
        d = row_to_dict(t)
        d["comments"] = [row_to_dict(c) for c in conn.execute(
            "SELECT content, created_at FROM comments WHERE task_id=? ORDER BY created_at",
            (d["id"],)
        ).fetchall()]
        d["depends_on"] = [r["depends_on_id"] for r in conn.execute(
            "SELECT depends_on_id FROM task_dependencies WHERE task_id=?", (d["id"],)
        ).fetchall()]
        task_list.append(d)
    conn.close()
    payload = {
        "schema_version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "workspace": ws,
        "categories": [row_to_dict(c) for c in cats],
        "wip_limits": {r["col_id"]: r["max_tasks"] for r in wip_rows},
        "tasks": task_list,
    }
    filename = f"mykabo-export-{ws}-{date.today().isoformat()}.json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

@app.post("/api/import")
def import_data(body: ImportRequest, session: str = Depends(require_auth)):
    if body.mode not in ("merge", "replace"):
        raise HTTPException(400, "Mode invalide : utilisez 'merge' ou 'replace'")
    data = body.data
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise HTTPException(400, "Fichier invalide ou version de schéma non supportée")
    conn = get_db()
    ws = get_active_workspace(conn)
    try:
        if body.mode == "replace":
            # Replace only the active workspace; the other workspace is untouched.
            # Deleting tasks cascades to comments, checklist items and dependencies.
            conn.execute("DELETE FROM tasks WHERE workspace=?", (ws,))
            conn.execute("DELETE FROM categories WHERE workspace=?", (ws,))
            conn.execute("DELETE FROM wip_limits WHERE workspace=?", (ws,))
        # Categories
        for cat in data.get("categories", []):
            name = (cat.get("name") or "").strip()
            if not name:
                continue
            if not conn.execute(
                "SELECT 1 FROM categories WHERE name=? AND workspace=?", (name, ws)
            ).fetchone():
                max_pos = conn.execute(
                    "SELECT COALESCE(MAX(position),-1) FROM categories WHERE workspace=?", (ws,)
                ).fetchone()[0]
                conn.execute("INSERT INTO categories (name, position, workspace) VALUES (?,?,?)",
                             (name, max_pos + 1, ws))
        # WIP limits
        for col_id, max_tasks in data.get("wip_limits", {}).items():
            if col_id in COLUMNS and isinstance(max_tasks, int) and max_tasks > 0:
                conn.execute(
                    "INSERT OR REPLACE INTO wip_limits (workspace, col_id, max_tasks) VALUES (?,?,?)",
                    (ws, col_id, max_tasks),
                )
        # Tasks — remap IDs and stack_ids to avoid collisions
        stack_id_map: dict[str, str] = {}
        id_map: dict[int, int] = {}   # old task id -> new task id
        imported = 0
        for t in data.get("tasks", []):
            old_sid = t.get("stack_id")
            new_sid = None
            if old_sid:
                if old_sid not in stack_id_map:
                    stack_id_map[old_sid] = secrets.token_urlsafe(8)
                new_sid = stack_id_map[old_sid]
            category = t.get("category") or ""
            if category and not conn.execute(
                "SELECT 1 FROM categories WHERE name=? AND workspace=?", (category, ws)
            ).fetchone():
                category = ""
            recurrence = t.get("recurrence")
            if recurrence not in RECURRENCES:
                recurrence = None
            c = conn.cursor()
            c.execute(
                "INSERT INTO tasks (title,description,column,color,category,priority,"
                "due_date,position,archived,archived_at,stack_id,stack_pos,"
                "recurrence,snooze_until,workspace,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    t.get("title",""), t.get("description",""),
                    t.get("column","backlog"), t.get("color","#fef08a"),
                    category, t.get("priority","normal"),
                    t.get("due_date"), t.get("position",0),
                    int(bool(t.get("archived",0))), t.get("archived_at"),
                    new_sid, t.get("stack_pos",0),
                    recurrence, t.get("snooze_until"), ws,
                    t.get("created_at", datetime.now(timezone.utc).isoformat()),
                ),
            )
            new_id = c.lastrowid
            old_id = t.get("id")
            if old_id is not None:
                id_map[old_id] = new_id
            for comment in t.get("comments", []):
                conn.execute(
                    "INSERT INTO comments (task_id, content, created_at) VALUES (?,?,?)",
                    (new_id, comment.get("content",""),
                     comment.get("created_at", datetime.now(timezone.utc).isoformat())),
                )
            imported += 1
        # Dependencies — remap old ids; skip any that didn't survive the import
        for t in data.get("tasks", []):
            src = id_map.get(t.get("id"))
            if src is None:
                continue
            for old_dep in t.get("depends_on", []) or []:
                tgt = id_map.get(old_dep)
                if tgt is None or tgt == src:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO task_dependencies (task_id, depends_on_id) "
                    "VALUES (?,?)", (src, tgt),
                )
        conn.commit()
        conn.close()
        return {"ok": True, "tasks_imported": imported}
    except HTTPException:
        conn.close()
        raise
    except Exception as e:
        conn.close()
        raise HTTPException(500, f"Erreur lors de l'import : {e}")

# ─── FRONTEND ─────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
def index():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()

# ─── ASSISTANT MCP ────────────────────────────────────────────────────────────
# `/mcp` lets Claude read and change the board (mcp_http.py), and OAuth lets a client
# connect by address alone (oauth.py). Both need the optional `mcp` package.
def _password_session(request: Request) -> bool:
    """The request carries a valid session cookie (signed in with the password, not a token)."""
    if request.headers.get("authorization"):
        return False
    try:
        require_auth(request, request.cookies.get("session"))
    except HTTPException:
        return False
    return True

app.state.mcp = mcp_http.mount(app, token_info)
app.state.oauth = None
if app.state.mcp:
    oauth.mount(app, get_db, _password_session, create_api_token)

# ─── CLI ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse, sys

    parser = argparse.ArgumentParser(
        prog="python main.py",
        description="MyKaBo — outils d'administration en ligne de commande",
    )
    sub = parser.add_subparsers(dest="command")

    rc = sub.add_parser(
        "reset-credentials",
        help="Réinitialiser le nom d'utilisateur et/ou le mot de passe",
    )
    rc.add_argument("-u", "--username", metavar="LOGIN",
                    help="Nouveau nom d'utilisateur (min. 3 caractères)")
    rc.add_argument("-p", "--password", metavar="PASS",
                    help="Nouveau mot de passe (min. 6 caractères)")

    args = parser.parse_args()

    if args.command == "reset-credentials":
        if not args.username and not args.password:
            parser.error("Spécifiez au moins --username ou --password.")

        conn = get_db()
        errors = []

        if args.username:
            u = args.username.strip()
            if len(u) < 3:
                errors.append("Le nom d'utilisateur doit comporter au moins 3 caractères.")
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO config (key, value) VALUES ('username', ?)", (u,)
                )
                print(f"✓ Nom d'utilisateur mis à jour : {u}")

        if args.password:
            if len(args.password) < 6:
                errors.append("Le mot de passe doit comporter au moins 6 caractères.")
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO config (key, value) VALUES ('pass_hash', ?)",
                    (hash_pass(args.password),),
                )
                print("✓ Mot de passe mis à jour.")

        if errors:
            for e in errors:
                print(f"Erreur : {e}", file=sys.stderr)
            conn.close()
            sys.exit(1)

        conn.commit()
        conn.close()
        print("Les modifications seront prises en compte au prochain démarrage du serveur.")
    else:
        parser.print_help()
        sys.exit(0)
