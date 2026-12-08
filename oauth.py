"""Autorisation OAuth 2.1 du point d'accès MCP.

Permet d'ajouter MyKaBo à un client MCP par sa seule adresse (connecteur personnalisé de
claude.ai ou Claude Desktop) : le client découvre le serveur d'autorisation, s'enregistre, ouvre
une page où la personne se connecte et donne son accord, puis reçoit un jeton.

Ce qui est servi, d'après les spécifications publiques (RFC 9728, 8414, 7591, 7636, OAuth 2.1) :

    /.well-known/oauth-protected-resource[/mcp]   où trouver le serveur d'autorisation
    /.well-known/oauth-authorization-server       ses adresses et ce qu'il accepte
    POST /oauth/register                          enregistrement d'un client (public, sans secret)
    GET  /oauth/authorize                         page d'accord (connexion si besoin)
    POST /oauth/consent                           accord donné : code à usage unique
    POST /oauth/token                             code + vérificateur PKCE → jeton

Le jeton remis est un jeton d'accès ordinaire de MyKaBo (table `api_tokens`) : il apparaît dans
« Compte › Jetons d'accès » et s'y révoque. PKCE (S256) est obligatoire ; les adresses de retour
doivent être enregistrées à l'identique.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

CODE_TTL = timedelta(minutes=10)
MAX_CLIENTS = 500  # enregistrements gardés ; les plus anciens sans jeton sont retirés au-delà
MAX_REDIRECTS = 10
LOCAL = {"localhost", "127.0.0.1", "::1", "[::1]"}
MCP_PATH = "/mcp"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def valid_redirect(uri: str) -> bool:
    """Adresse de retour acceptable : https, ou http vers la machine locale (client de bureau)."""
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    if u.fragment or not u.hostname or len(uri) > 2000:
        return False
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in LOCAL)


def pkce_ok(verifier: str, challenge: str) -> bool:
    if not 43 <= len(verifier or "") <= 128:
        return False
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return secrets.compare_digest(digest, challenge or "")


class OAuthStore:
    """Clients enregistrés et codes d'autorisation, dans la base de l'application."""

    def __init__(self, get_db):
        self.get_db = get_db
        conn = get_db()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS oauth_clients (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                redirect_uris TEXT NOT NULL,
                created_at TEXT NOT NULL,
                used_at TEXT
            );
            CREATE TABLE IF NOT EXISTS oauth_codes (
                code TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                challenge TEXT NOT NULL,
                read_only INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
        conn.close()

    def register(self, name: str, redirect_uris: list[str]) -> dict:
        cid = "mkc_" + secrets.token_urlsafe(18)
        conn = self.get_db()
        conn.execute("INSERT INTO oauth_clients (id, name, redirect_uris, created_at) VALUES (?, ?, ?, ?)",
                     (cid, name, json.dumps(redirect_uris), _now().isoformat()))
        # L'enregistrement est ouvert à tous : on borne la table en retirant les plus anciens
        # clients qui n'ont jamais servi.
        conn.execute(
            "DELETE FROM oauth_clients WHERE used_at IS NULL AND id IN ("
            "SELECT id FROM oauth_clients WHERE used_at IS NULL ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
            (MAX_CLIENTS,))
        conn.commit()
        conn.close()
        return {"client_id": cid, "client_name": name, "redirect_uris": redirect_uris}

    def client(self, cid: str) -> dict | None:
        conn = self.get_db()
        row = conn.execute("SELECT id, name, redirect_uris FROM oauth_clients WHERE id = ?", (cid or "",)).fetchone()
        conn.close()
        return {"client_id": row[0], "client_name": row[1], "redirect_uris": json.loads(row[2])} if row else None

    def new_code(self, client_id: str, redirect_uri: str, challenge: str, read_only: bool) -> str:
        code = secrets.token_urlsafe(32)
        conn = self.get_db()
        conn.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (_now().isoformat(),))
        conn.execute(
            "INSERT INTO oauth_codes (code, client_id, redirect_uri, challenge, read_only, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (_digest(code), client_id, redirect_uri, challenge, int(read_only), (_now() + CODE_TTL).isoformat()))
        conn.commit()
        conn.close()
        return code

    def take_code(self, code: str) -> dict | None:
        """Code à usage unique : lu et supprimé dans le même geste."""
        conn = self.get_db()
        row = conn.execute(
            "SELECT client_id, redirect_uri, challenge, read_only, expires_at FROM oauth_codes WHERE code = ?",
            (_digest(code or ""),)).fetchone()
        conn.execute("DELETE FROM oauth_codes WHERE code = ?", (_digest(code or ""),))
        conn.commit()
        conn.close()
        if not row or datetime.fromisoformat(row[4]) < _now():
            return None
        return {"client_id": row[0], "redirect_uri": row[1], "challenge": row[2], "read_only": bool(row[3])}

    def mark_used(self, cid: str) -> None:
        conn = self.get_db()
        conn.execute("UPDATE oauth_clients SET used_at = ? WHERE id = ?", (_now().isoformat(), cid))
        conn.commit()
        conn.close()


def base_url(request: Request) -> str:
    """Adresse publique du serveur, annoncée aux clients (découverte, 401 de /mcp).

    `MYKABO_PUBLIC_URL` l'impose. Sinon, c'est l'adresse par laquelle le client a joint le
    serveur ; derrière un proxy HTTPS, `X-Forwarded-Proto: https` est pris en compte : une
    adresse annoncée en « http:// » ferait échouer la connexion, et cet en-tête ne change ici que
    la réponse faite à celui qui l'envoie (aucun droit n'en dépend)."""
    fixed = os.environ.get("MYKABO_PUBLIC_URL", "").strip().rstrip("/")
    if fixed.startswith(("https://", "http://")):
        return fixed
    url = str(request.base_url).rstrip("/")
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto == "https" and url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def challenge_header(request: Request) -> str:
    """En-tête WWW-Authenticate d'un 401 sur /mcp : dit au client où découvrir l'autorisation."""
    return f'Bearer resource_metadata="{base_url(request)}/.well-known/oauth-protected-resource{MCP_PATH}"'


def _error(code: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": code, "error_description": description}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def mount(app, get_db, session_ok, create_token) -> None:
    """Ajoute les routes OAuth.

    `session_ok(request)` : la personne est connectée par mot de passe (cookie de session) ;
    `create_token(name, read_only)` : crée un jeton d'accès et renvoie (infos, jeton)."""
    store = OAuthStore(get_db)
    app.state.oauth = store
    app.state.mcp_challenge = challenge_header

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    @app.get("/.well-known/oauth-protected-resource" + MCP_PATH, include_in_schema=False)
    def protected_resource(request: Request):
        base = base_url(request)
        return {"resource": base + MCP_PATH, "authorization_servers": [base],
                "bearer_methods_supported": ["header"], "resource_name": "MyKaBo"}

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    @app.get("/.well-known/oauth-authorization-server" + MCP_PATH, include_in_schema=False)
    def authorization_server(request: Request):
        base = base_url(request)
        return {
            "issuer": base,
            "authorization_endpoint": base + "/oauth/authorize",
            "token_endpoint": base + "/oauth/token",
            "registration_endpoint": base + "/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": ["mcp"],
        }

    @app.post("/oauth/register", include_in_schema=False)
    async def register(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return _error("invalid_client_metadata", "JSON attendu")
        uris = body.get("redirect_uris") if isinstance(body, dict) else None
        if (not isinstance(uris, list) or not 1 <= len(uris) <= MAX_REDIRECTS
                or not all(isinstance(u, str) and valid_redirect(u) for u in uris)):
            return _error("invalid_redirect_uri", "redirect_uris : adresses https, ou http vers la machine locale")
        name = str(body.get("client_name") or "")[:80].strip() or "Client MCP"
        client = store.register(name, uris)
        return JSONResponse({**client, "token_endpoint_auth_method": "none",
                             "grant_types": ["authorization_code"], "response_types": ["code"]},
                            status_code=201, headers={"Cache-Control": "no-store"})

    def checked(params) -> tuple[dict, str] | str:
        """Client et adresse de retour d'une demande d'autorisation, ou le texte de l'erreur. Tant
        que ces deux-là ne sont pas sûrs, on ne redirige nulle part : l'erreur s'affiche ici."""
        client = store.client(params.get("client_id"))
        if not client:
            return "Application inconnue : recommencez la connexion depuis l'assistant."
        uri = params.get("redirect_uri") or (client["redirect_uris"][0] if len(client["redirect_uris"]) == 1 else "")
        if uri not in client["redirect_uris"]:
            return "Adresse de retour non enregistrée pour cette application."
        return client, uri

    def back(uri: str, **params) -> str:
        sep = "&" if urlsplit(uri).query else "?"
        return uri + sep + urlencode({k: v for k, v in params.items() if v})

    @app.get("/oauth/authorize", include_in_schema=False)
    def authorize(request: Request):
        q = request.query_params
        found = checked(q)
        if isinstance(found, str):
            return HTMLResponse(_page("Autorisation impossible", f"<p>{html.escape(found)}</p>"), status_code=400)
        client, uri = found
        if q.get("response_type") != "code":
            return Response(status_code=302, headers={"Location": back(uri, error="unsupported_response_type", state=q.get("state"))})
        if not q.get("code_challenge") or q.get("code_challenge_method", "plain") != "S256":
            return Response(status_code=302, headers={"Location": back(
                uri, error="invalid_request", error_description="PKCE S256 requis", state=q.get("state"))})
        ask = {"client_id": client["client_id"], "redirect_uri": uri, "state": q.get("state") or "",
               "code_challenge": q.get("code_challenge")}
        return HTMLResponse(_consent_page(client, uri, ask), headers={
            "Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "frame-ancestors 'none'"})

    @app.post("/oauth/consent", include_in_schema=False)
    async def consent(request: Request):
        """Accord (ou refus) donné sur la page d'autorisation, par la personne connectée."""
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower():
            raise HTTPException(403, "Origine non autorisée.")
        if not session_ok(request):
            raise HTTPException(401, "Connexion requise.")
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "JSON attendu")
        found = checked(body)
        if isinstance(found, str):
            raise HTTPException(400, found)
        client, uri = found
        state = str(body.get("state") or "")
        if not body.get("approve"):
            return {"redirect": back(uri, error="access_denied", state=state)}
        challenge = str(body.get("code_challenge") or "")
        if not challenge:
            raise HTTPException(400, "PKCE")
        code = store.new_code(client["client_id"], uri, challenge, bool(body.get("read_only")))
        return {"redirect": back(uri, code=code, state=state)}

    @app.post("/oauth/token", include_in_schema=False)
    async def token(request: Request):
        form = await request.form()
        if form.get("grant_type") != "authorization_code":
            return _error("unsupported_grant_type", "authorization_code seulement")
        grant = store.take_code(str(form.get("code") or ""))
        if (not grant or grant["client_id"] != form.get("client_id")
                or grant["redirect_uri"] != (form.get("redirect_uri") or grant["redirect_uri"])
                or not pkce_ok(str(form.get("code_verifier") or ""), grant["challenge"])):
            return _error("invalid_grant", "code invalide, expiré ou déjà utilisé")
        client = store.client(grant["client_id"])
        if not client:
            return _error("invalid_grant", "application indisponible")
        _info, access = create_token(f"{client['client_name']} (connecteur)", grant["read_only"])
        store.mark_used(client["client_id"])
        return JSONResponse({"access_token": access, "token_type": "Bearer", "scope": "mcp"},
                            headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


# ---------- Page d'accord ----------
_STYLE = """
:root{--accent:#6366f1;--text:#18181b;--muted:#71717a;--border:#e4e4e7;--danger:#dc2626}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px;
  background:#f4f4f5;color:var(--text);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.card{background:#fff;border-radius:14px;box-shadow:0 10px 40px rgba(0,0,0,.08);padding:28px 30px;width:100%;max-width:440px}
.brand{font-weight:800;letter-spacing:.3px;margin-bottom:6px;color:var(--accent)}
h1{font-size:1.2rem;margin:0 0 14px}
ul{padding-left:18px;margin:12px 0}li{margin:5px 0;font-size:.9rem}
label{display:block;font-size:.85rem;font-weight:600;margin:10px 0 4px}
input[type=text],input[type=password]{width:100%;padding:9px 11px;border:1.5px solid var(--border);border-radius:8px;font:inherit}
input:focus{outline:none;border-color:var(--accent)}
.check{display:flex;gap:8px;align-items:center;font-weight:500;margin:14px 0}
.actions{display:flex;gap:10px;justify-content:flex-end;margin-top:18px}
button{border:none;border-radius:8px;padding:9px 16px;font:inherit;font-weight:600;cursor:pointer;background:#f4f4f5;color:var(--text)}
button.primary{background:var(--accent);color:#fff}
.error{color:var(--danger);font-size:.85rem;margin-top:8px}
.muted{color:var(--muted);font-size:.82rem}
code{background:#f4f4f5;border-radius:4px;padding:1px 5px}
"""


def _page(title: str, body: str, script: str = "") -> str:
    return f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{html.escape(title)} · MyKaBo</title>
<style>{_STYLE}</style>
</head>
<body>
<main class="card">
<div class="brand">MyKaBo</div>
<h1>{html.escape(title)}</h1>
{body}
</main>
{script}
</body>
</html>"""


def _consent_page(client: dict, uri: str, ask: dict) -> str:
    host = urlsplit(uri).netloc
    e = html.escape
    body = f"""
<div data-login hidden>
  <p>Connectez-vous pour autoriser cette application.</p>
  <form data-login-form novalidate>
    <label>Nom d'utilisateur<input type="text" name="username" autocomplete="username" autofocus></label>
    <label>Mot de passe<input type="password" name="password" autocomplete="current-password"></label>
    <p class="error" data-login-error hidden></p>
    <div class="actions"><button class="primary">Se connecter</button></div>
  </form>
</div>
<div data-consent hidden>
  <p><strong>{e(client['client_name'])}</strong> demande à accéder à votre tableau MyKaBo.</p>
  <ul>
    <li>Compte : <strong data-user></strong></li>
    <li>Après votre accord, vous serez renvoyé vers <code>{e(host)}</code>.</li>
    <li>L'application pourra lire et modifier vos tâches (espaces Perso et Pro). L'accès se révoque
      dans « Compte › Jetons d'accès ».</li>
  </ul>
  <label class="check"><input type="checkbox" data-read-only> Lecture seule : consulter sans rien modifier</label>
  <p class="error" data-error hidden></p>
  <div class="actions">
    <button type="button" data-deny>Refuser</button>
    <button type="button" class="primary" data-allow>Autoriser</button>
  </div>
</div>
<p class="muted" data-wait>Chargement…</p>"""
    # Les données de la demande sont du JSON dans un bloc de données, lu par le script (jamais
    # interpolées dans du code) ; « < » y est échappé.
    data = json.dumps(ask).replace("<", "\\u003c")
    script = f"""<script type="application/json" id="ask">{data}</script>
<script>
(() => {{
  const ask = JSON.parse(document.getElementById("ask").textContent);
  const $ = (s) => document.querySelector(s);
  const post = (url, body) => fetch(url, {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify(body || {{}}) }});
  const show = (which) => {{ $("[data-wait]").hidden = true; $("[data-login]").hidden = which !== "login"; $("[data-consent]").hidden = which !== "consent"; }};
  async function refresh() {{
    const r = await fetch("/api/me");
    if (r.ok) {{ $("[data-user]").textContent = (await r.json()).username; show("consent"); }} else show("login");
  }}
  $("[data-login-form]").addEventListener("submit", async (e) => {{
    e.preventDefault();
    const f = e.target, err = $("[data-login-error]");
    const r = await post("/api/login", {{ username: f.username.value, password: f.password.value }});
    if (r.ok) {{ f.password.value = ""; err.hidden = true; return refresh(); }}
    err.textContent = (await r.json().catch(() => ({{}}))).detail || r.status;
    err.hidden = false;
  }});
  async function decide(approve) {{
    const r = await post("/oauth/consent", {{ ...ask, approve, read_only: $("[data-read-only]").checked }});
    const data = await r.json().catch(() => ({{}}));
    if (r.ok && data.redirect) {{ location.href = data.redirect; return; }}
    if (r.status === 401) return refresh();
    const err = $("[data-error]");
    err.textContent = data.detail || r.status;
    err.hidden = false;
  }}
  $("[data-allow]").addEventListener("click", () => decide(true));
  $("[data-deny]").addEventListener("click", () => decide(false));
  refresh();
}})();
</script>"""
    return _page("Autoriser l'accès à votre tableau", body, script)
