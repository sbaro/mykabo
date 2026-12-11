"""
Tests of the Claude (MCP) connector: access tokens, the `/mcp` endpoint served by
the app, OAuth for custom connectors, and the assistant's tools.

Run from the project root:
    pytest tests/test_mcp.py -v
"""
import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

import main  # imported after conftest.py has set env vars
import assistant as asst

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "MCP-Protocol-Version": "2025-06-18"}
needs_mcp = pytest.mark.skipif(not main.app.state.mcp, reason="paquet mcp absent")


# ─── Fixtures & helpers ───────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def clean_db():
    conn = main.get_db()
    for table in ("comments", "checklist_items", "task_dependencies", "tasks", "sessions",
                  "categories", "config", "wip_limits", "api_tokens"):
        conn.execute(f"DELETE FROM {table}")
    for table in ("oauth_clients", "oauth_codes"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            conn.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.close()
    main._failed.clear()
    main.USERNAME = "admin"
    main.PASS_HASH = main.hash_pass("changeme")


@pytest.fixture
def app():
    # No open port in tests: the assistant calls the app back in memory.
    main.app.state.mcp_client = lambda headers: TestClient(main.app, base_url="http://localhost", headers=headers)
    yield main.app
    main.app.state.mcp_client = None


@pytest.fixture
def server(app):
    """Client with the app's lifespan running (MCP session managers started)."""
    with TestClient(app, base_url="http://localhost") as c:
        yield c


@pytest.fixture
def user(app):
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/login", json={"username": "admin", "password": "changeme"}).status_code == 200
    return c


def bearer(user, name="Claude", read_only=False) -> dict:
    r = user.post("/api/tokens", json={"name": name, "read_only": read_only})
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def rpc(client, method, params=None, headers=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", content=json.dumps(body), headers={**MCP_HEADERS, **(headers or {})})


def call(client, name, args=None, headers=None) -> dict:
    r = rpc(client, "tools/call", {"name": name, "arguments": args or {}}, headers)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def text(result) -> str:
    return result["content"][0]["text"]


def tool_names(client, headers) -> set[str]:
    return {t["name"] for t in rpc(client, "tools/list", headers=headers).json()["result"]["tools"]}


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


# ─── Access tokens ────────────────────────────────────────────────────────────

class TestTokens:
    def test_create_list_revoke(self, user):
        r = user.post("/api/tokens", json={"name": "Claude"})
        assert r.status_code == 201
        tok = r.json()
        assert tok["token"].startswith("mkb_") and tok["read_only"] is False
        listed = user.get("/api/tokens").json()
        assert [t["name"] for t in listed] == ["Claude"] and "token" not in listed[0]
        assert user.delete(f"/api/tokens/{tok['id']}").status_code == 204
        assert user.delete(f"/api/tokens/{tok['id']}").status_code == 404
        assert user.get("/api/tokens").json() == []

    def test_only_the_hash_is_stored(self, user):
        raw = user.post("/api/tokens", json={"name": "x"}).json()["token"]
        conn = main.get_db()
        stored = conn.execute("SELECT token_hash FROM api_tokens").fetchone()[0]
        conn.close()
        assert raw not in stored and stored == hashlib.sha256(raw.encode()).hexdigest()

    def test_name_required(self, user):
        assert user.post("/api/tokens", json={"name": "  "}).status_code == 400

    def test_token_grants_access(self, app, user):
        h = bearer(user)
        anon = TestClient(app)
        assert anon.get("/api/tasks").status_code == 401
        assert anon.get("/api/tasks", headers=h).status_code == 200
        assert anon.post("/api/tasks", json={"title": "via jeton"}, headers=h).status_code == 201
        assert user.get("/api/tokens").json()[0]["last_used"] is not None

    def test_read_only_token_cannot_write(self, app, user):
        h = bearer(user, read_only=True)
        anon = TestClient(app)
        assert anon.get("/api/tasks", headers=h).status_code == 200
        r = anon.post("/api/tasks", json={"title": "x"}, headers=h)
        assert r.status_code == 403 and "lecture seule" in r.json()["detail"]

    def test_unknown_or_revoked_token_is_refused(self, app, user):
        anon = TestClient(app)
        assert anon.get("/api/tasks", headers={"Authorization": "Bearer mkb_faux"}).status_code == 401
        h = bearer(user)
        user.delete(f"/api/tokens/{user.get('/api/tokens').json()[0]['id']}")
        assert anon.get("/api/tasks", headers=h).status_code == 401

    def test_token_cannot_manage_tokens_or_credentials(self, app, user):
        h = bearer(user)
        anon = TestClient(app)
        assert anon.get("/api/tokens", headers=h).status_code == 403
        assert anon.post("/api/tokens", json={"name": "y"}, headers=h).status_code == 403
        r = anon.patch("/api/credentials", json={"current_password": "changeme", "new_password": "nouveau1"}, headers=h)
        assert r.status_code == 403

    def test_version_is_public(self, app):
        info = TestClient(app).get("/api/version").json()
        assert info["name"] == "mykabo" and info["mcp"] is bool(main.app.state.mcp)


class TestWorkspaceHeader:
    def test_header_targets_a_workspace_without_switching_the_ui(self, app, user):
        h = bearer(user)
        user.put("/api/workspace", json={"workspace": "perso"})
        anon = TestClient(app)
        anon.post("/api/tasks", json={"title": "Pro"}, headers={**h, "X-Workspace": "pro"})
        pro = anon.get("/api/tasks", headers={**h, "X-Workspace": "pro"}).json()
        perso = user.get("/api/tasks").json()
        assert [t["title"] for t in pro["backlog"]] == ["Pro"] and perso["backlog"] == []
        assert user.get("/api/workspace").json()["active"] == "perso"

    def test_unknown_workspace_header_is_ignored(self, app, user):
        h = bearer(user)
        user.put("/api/workspace", json={"workspace": "pro"})
        TestClient(app).post("/api/tasks", json={"title": "T"}, headers={**h, "X-Workspace": "autre"})
        assert [t["title"] for t in user.get("/api/tasks").json()["backlog"]] == ["T"]


class TestClearingOptionalFields:
    def test_empty_string_clears_due_date_and_recurrence(self, user):
        t = user.post("/api/tasks", json={"title": "T", "due_date": "2026-12-31", "recurrence": "weekly"}).json()
        out = user.patch(f"/api/tasks/{t['id']}", json={"due_date": "", "recurrence": ""}).json()
        assert out["due_date"] is None and out["recurrence"] is None

    def test_unknown_recurrence_is_ignored(self, user):
        t = user.post("/api/tasks", json={"title": "T", "recurrence": "weekly"}).json()
        assert user.patch(f"/api/tasks/{t['id']}", json={"recurrence": "parfois"}).json()["recurrence"] == "weekly"


# ─── /mcp endpoint ────────────────────────────────────────────────────────────

@needs_mcp
class TestMcpEndpoint:
    def test_requires_a_token_and_points_to_oauth(self, server):
        r = rpc(server, "tools/list")
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == \
            'Bearer resource_metadata="http://localhost/.well-known/oauth-protected-resource/mcp"'
        assert rpc(server, "tools/list", headers={"Authorization": "Bearer mkb_faux"}).status_code == 401

    def test_other_origins_are_refused(self, server, user):
        h = bearer(user)
        assert rpc(server, "tools/list", headers={**h, "Origin": "https://evil.example"}).status_code == 403
        assert rpc(server, "tools/list", headers={**h, "Origin": "http://localhost"}).status_code == 200

    def test_read_only_token_gets_read_tools_only(self, server, user):
        rw, ro = bearer(user), bearer(user, "Lecture", read_only=True)
        full, reading = tool_names(server, rw), tool_names(server, ro)
        assert {"lire_tableau", "ajouter_tache", "deplacer_tache", "supprimer_tache"} <= full
        assert "lire_tableau" in reading and "ajouter_tache" not in reading
        assert call(server, "ajouter_tache", {"titre": "X"}, headers=ro).get("isError")

    def test_writes_go_through_the_api(self, server, user):
        h = bearer(user)
        out = call(server, "ajouter_tache", {"titre": "Écrire le rapport", "priorite": "haute"}, headers=h)
        assert not out.get("isError") and "Écrire le rapport" in text(out)
        backlog = user.get("/api/tasks").json()["backlog"]
        assert [(t["title"], t["priority"]) for t in backlog] == [("Écrire le rapport", "high")]

    def test_default_workspace_is_remembered_per_token(self, server, user):
        a, b = bearer(user, "A"), bearer(user, "B")
        user.put("/api/workspace", json={"workspace": "perso"})
        call(server, "choisir_espace", {"espace": "pro"}, headers=a)
        call(server, "ajouter_tache", {"titre": "Côté pro"}, headers=a)
        assert "Côté pro" in text(call(server, "lire_tableau", headers=a))
        assert "Côté pro" not in text(call(server, "lire_tableau", headers=b))  # B: UI workspace
        assert user.get("/api/workspace").json()["active"] == "perso"

    def test_blocking_needs_a_reason_and_is_commented(self, server, user):
        h = bearer(user)
        call(server, "ajouter_tache", {"titre": "Peindre"}, headers=h)
        err = call(server, "deplacer_tache", {"tache": "Peindre", "colonne": "blocked"}, headers=h)
        assert err.get("isError") and "cause" in text(err)
        call(server, "deplacer_tache", {"tache": "Peindre", "colonne": "bloquée", "raison": "attente du devis"}, headers=h)
        call(server, "deplacer_tache", {"tache": "Peindre", "colonne": "en cours"}, headers=h)
        tid = user.get("/api/tasks").json()["inprogress"][0]["id"]
        comments = [c["content"] for c in user.get(f"/api/tasks/{tid}").json()["comments"]]
        assert comments[0].startswith("🚧 [BLOQUÉ le ") and comments[0].endswith("— Cause : attente du devis")
        assert comments[1].startswith("✅ [DÉBLOQUÉ le ") and comments[1].endswith('— Déplacé vers "In Progress"')

    def test_finishing_a_prerequisite_is_reported(self, server, user):
        h = bearer(user)
        call(server, "ajouter_tache", {"titre": "Budget"}, headers=h)
        call(server, "ajouter_tache", {"titre": "Démo"}, headers=h)
        call(server, "definir_prerequis", {"tache": "Démo", "prerequis": ["Budget"]}, headers=h)
        out = text(call(server, "deplacer_tache", {"tache": "Budget", "colonne": "done"}, headers=h))
        assert "Plus aucun prérequis en attente pour" in out and "Démo" in out

    def test_deletion_needs_confirmation(self, server, user):
        h = bearer(user)
        call(server, "ajouter_tache", {"titre": "Jetable"}, headers=h)
        refused = call(server, "supprimer_tache", {"tache": "Jetable"}, headers=h)
        assert refused.get("isError") and user.get("/api/tasks").json()["backlog"]
        call(server, "supprimer_tache", {"tache": "Jetable", "confirmer": True}, headers=h)
        assert user.get("/api/tasks").json()["backlog"] == []


# ─── OAuth ────────────────────────────────────────────────────────────────────

@needs_mcp
class TestOAuth:
    def register(self, c, uris=(REDIRECT,)):
        return c.post("/oauth/register", json={"client_name": "Claude", "redirect_uris": list(uris)})

    def grant(self, user, client_id, challenge, read_only=False, state="xyz"):
        r = user.post("/oauth/consent", json={"client_id": client_id, "redirect_uri": REDIRECT, "state": state,
                                              "code_challenge": challenge, "approve": True, "read_only": read_only})
        assert r.status_code == 200, r.text
        q = parse_qs(urlsplit(r.json()["redirect"]).query)
        assert q["state"] == [state]
        return q["code"][0]

    def exchange(self, c, client_id, code, verifier):
        return c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client_id,
                                            "redirect_uri": REDIRECT, "code_verifier": verifier})

    def test_helpers(self):
        from oauth import pkce_ok, valid_redirect
        assert valid_redirect("https://claude.ai/cb") and valid_redirect("http://localhost:33418/callback")
        for bad in ("http://evil.example/cb", "javascript:alert(1)", "https://a.example/cb#frag", ""):
            assert not valid_redirect(bad)
        v, ch = pkce()
        assert pkce_ok(v, ch) and not pkce_ok(v + "x", ch) and not pkce_ok("court", ch)

    def test_discovery(self, server):
        res = server.get("/.well-known/oauth-protected-resource/mcp").json()
        assert res["resource"] == "http://localhost/mcp" and res["authorization_servers"] == ["http://localhost"]
        meta = server.get("/.well-known/oauth-authorization-server").json()
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert meta["authorization_endpoint"] == "http://localhost/oauth/authorize"

    def test_public_address(self, server, monkeypatch):
        h = {"X-Forwarded-Proto": "https"}
        assert server.get("/.well-known/oauth-authorization-server", headers=h).json()["issuer"] == "https://localhost"
        monkeypatch.setenv("MYKABO_PUBLIC_URL", "https://kanban.example.com/")
        assert server.get("/.well-known/oauth-authorization-server").json()["issuer"] == "https://kanban.example.com"

    def test_register_validates_redirects(self, server):
        assert self.register(server, ("http://evil.example/cb",)).status_code == 400
        r = self.register(server)
        assert r.status_code == 201 and r.json()["client_id"].startswith("mkc_")

    def test_authorize_page(self, server):
        cid = self.register(server).json()["client_id"]
        _v, ch = pkce()
        r = server.get("/oauth/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT,
                                                   "code_challenge": ch, "code_challenge_method": "S256"})
        assert r.status_code == 200 and r.headers["x-frame-options"] == "DENY" and "Autoriser" in r.text
        unknown = server.get("/oauth/authorize", params={"client_id": "mkc_inconnu", "redirect_uri": REDIRECT})
        assert unknown.status_code == 400
        no_pkce = server.get("/oauth/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT},
                             follow_redirects=False)
        assert no_pkce.status_code == 302 and "error=invalid_request" in no_pkce.headers["location"]

    def test_consent_needs_a_password_session(self, server, user):
        cid = self.register(server).json()["client_id"]
        _v, ch = pkce()
        ask = {"client_id": cid, "redirect_uri": REDIRECT, "code_challenge": ch, "approve": True}
        assert server.post("/oauth/consent", json=ask).status_code == 401
        assert server.post("/oauth/consent", json=ask, headers=bearer(user)).status_code == 401
        assert user.post("/oauth/consent", json=ask, headers={"Origin": "https://evil.example"}).status_code == 403

    def test_full_flow_gives_a_working_token(self, server, user):
        cid = self.register(server).json()["client_id"]
        v, ch = pkce()
        code = self.grant(user, cid, ch)
        assert self.exchange(server, cid, code, "x" * 50).json()["error"] == "invalid_grant"  # code burnt
        code = self.grant(user, cid, ch)
        tok = self.exchange(server, cid, code, v).json()
        assert tok["token_type"] == "Bearer" and tok["access_token"].startswith("mkb_")
        assert self.exchange(server, cid, code, v).json()["error"] == "invalid_grant"  # single use
        h = {"Authorization": "Bearer " + tok["access_token"]}
        assert "ajouter_tache" in tool_names(server, h)
        assert [t["name"] for t in user.get("/api/tokens").json()] == ["Claude (connecteur)"]

    def test_read_only_consent(self, server, user):
        cid = self.register(server).json()["client_id"]
        v, ch = pkce()
        tok = self.exchange(server, cid, self.grant(user, cid, ch, read_only=True), v).json()
        assert "ajouter_tache" not in tool_names(server, {"Authorization": "Bearer " + tok["access_token"]})

    def test_denial_redirects_with_access_denied(self, server, user):
        cid = self.register(server).json()["client_id"]
        _v, ch = pkce()
        r = user.post("/oauth/consent", json={"client_id": cid, "redirect_uri": REDIRECT, "state": "s",
                                              "code_challenge": ch, "approve": False})
        assert "error=access_denied" in r.json()["redirect"]


# ─── Assistant helpers ────────────────────────────────────────────────────────

class TestAssistantHelpers:
    def test_columns_accept_french_and_english(self):
        assert asst.column_of("En cours") == "inprogress" and asst.column_of("à faire") == "todo"
        assert asst.column_of("terminée") == "done" and asst.column_of("Discarded") == "abandoned"
        with pytest.raises(asst.AssistantError):
            asst.column_of("ailleurs")

    def test_dates(self):
        assert asst.parse_date("31/12/2026") == "2026-12-31" and asst.parse_date("2026-12-31") == "2026-12-31"
        assert asst.parse_date("") == ""
        with pytest.raises(asst.AssistantError):
            asst.parse_date("demain")


# ─── Tech-debt pass: API limits, cookie flag, stack moves ─────────────────────

class TestApiLimits:
    def test_title_and_description_length(self, user):
        assert user.post("/api/tasks", json={"title": "x" * 201}).status_code == 422
        assert user.post("/api/tasks", json={"title": ""}).status_code == 422
        assert user.post("/api/tasks", json={"title": "ok", "description": "d" * 5001}).status_code == 422
        t = user.post("/api/tasks", json={"title": "x" * 200, "description": "d" * 5000}).json()
        assert user.patch(f"/api/tasks/{t['id']}", json={"title": "y" * 201}).status_code == 422

    def test_comment_and_checklist_length(self, user):
        t = user.post("/api/tasks", json={"title": "T"}).json()
        assert user.post(f"/api/tasks/{t['id']}/comments", json={"content": "c" * 2001}).status_code == 422
        assert user.post(f"/api/tasks/{t['id']}/comments", json={"content": ""}).status_code == 422
        assert user.post(f"/api/tasks/{t['id']}/checklist", json={"text": "c" * 201}).status_code == 422

    def test_category_too_long_keeps_its_400(self, user):
        r = user.post("/api/categories", json={"name": "n" * 51})
        assert r.status_code == 400 and "50" in r.json()["detail"]


class TestSessionCookie:
    def test_secure_flag_follows_config(self, app, monkeypatch):
        c = TestClient(app)
        r = c.post("/api/login", json={"username": "admin", "password": "changeme"})
        assert ("Secure" in r.headers["set-cookie"]) is main.COOKIE_SECURE
        monkeypatch.setattr(main, "COOKIE_SECURE", True)
        r = TestClient(app).post("/api/login", json={"username": "admin", "password": "changeme"})
        assert "Secure" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]


class TestStackPosition:
    def test_move_keeps_the_requested_position(self, user):
        ids = [user.post("/api/tasks", json={"title": n, "column": "todo"}).json()["id"] for n in "ABC"]
        sid = user.post("/api/stacks", json={"task_ids": ids[:2]}).json()["stack_id"]
        user.patch(f"/api/stacks/{sid}/move", json={"column": "done", "position": 7})
        moved = [t for t in user.get("/api/tasks").json()["done"]]
        assert {t["position"] for t in moved} == {7} and {t["id"] for t in moved} == set(ids[:2])

    def test_remove_from_stack_renumbers_without_tripping_the_unique_index(self, user):
        ids = [user.post("/api/tasks", json={"title": n}).json()["id"] for n in "ABCD"]
        sid = user.post("/api/stacks", json={"task_ids": ids}).json()["stack_id"]
        assert user.delete(f"/api/stacks/{sid}/tasks/{ids[0]}").status_code == 200
        rest = sorted((t["stack_pos"], t["id"]) for t in user.get("/api/tasks").json()["backlog"] if t.get("stack_id") == sid)
        assert rest == [(0, ids[1]), (1, ids[2]), (2, ids[3])]


class TestArchivePagination:
    def test_pages_and_total(self, user):
        ids = [user.post("/api/tasks", json={"title": f"T{i:02d}", "column": "done"}).json()["id"] for i in range(7)]
        for i in ids:
            user.post(f"/api/tasks/{i}/archive")
        r = user.get("/api/tasks/archived?limit=3")
        assert r.status_code == 200 and r.headers["x-total-count"] == "7" and len(r.json()) == 3
        page2 = user.get("/api/tasks/archived?limit=3&offset=3").json()
        page3 = user.get("/api/tasks/archived?limit=3&offset=6").json()
        seen = [t["id"] for t in r.json() + page2 + page3]
        assert len(seen) == 7 and set(seen) == set(ids)            # every task once, no overlap
        assert user.get("/api/tasks/archived?limit=0").status_code == 422
        assert len(user.get("/api/tasks/archived").json()) == 7      # default page is 50

    def test_most_recent_first(self, user):
        a = user.post("/api/tasks", json={"title": "ancienne", "column": "done"}).json()["id"]
        b = user.post("/api/tasks", json={"title": "récente", "column": "done"}).json()["id"]
        user.post(f"/api/tasks/{a}/archive"); user.post(f"/api/tasks/{b}/archive")
        assert [t["title"] for t in user.get("/api/tasks/archived?limit=1").json()] == ["récente"]


class TestBlockReasons:
    def test_latest_reason_per_task_in_one_board_load(self, user):
        ids = [user.post("/api/tasks", json={"title": n, "column": "blocked"}).json()["id"] for n in "AB"]
        user.post(f"/api/tasks/{ids[0]}/comments", json={"content": "🚧 [BLOQUÉ le 01/01/2026 10:00:00] — Cause : première"})
        user.post(f"/api/tasks/{ids[0]}/comments", json={"content": "note libre"})
        user.post(f"/api/tasks/{ids[0]}/comments", json={"content": "🚧 [BLOQUÉ le 02/01/2026 10:00:00] — Cause : seconde"})
        user.post(f"/api/tasks/{ids[1]}/comments", json={"content": "🚧 [BLOQUÉ le 03/01/2026 10:00:00] — Pile déplacée vers Blocked"})
        blocked = {t["id"]: t.get("block_reason") for t in user.get("/api/tasks").json()["blocked"]}
        assert blocked[ids[0]] == "seconde"
        assert blocked[ids[1]].startswith("🚧 [BLOQUÉ")   # no "Cause :" → the whole comment
