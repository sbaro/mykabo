"""Point d'accès MCP servi par l'application elle-même (`/mcp`, transport HTTP).

Un client MCP (Claude Code, claude.ai, Claude Desktop…) s'y branche par une simple adresse, sans
rien installer sur le poste. Il s'identifie par un jeton d'accès (« Compte › Connecter Claude »,
ou obtenu par OAuth, voir oauth.py), envoyé dans l'en-tête `Authorization: Bearer …`.

Les outils sont ceux du serveur stdio (`mcp_server.build_server`). Chaque requête reçoit son
propre `Assistant`, qui rappelle l'API REST de l'application en boucle locale avec le jeton
reçu : les droits et les contrôles sont donc exactement ceux de l'API. Un jeton en lecture
seule ne se voit proposer que les outils de consultation (et l'API refuserait toute écriture).

Le paquet `mcp` est facultatif : sans lui, l'application fonctionne sans `/mcp`.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from contextvars import ContextVar
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

PATH = "/mcp"
_request: ContextVar[dict | None] = ContextVar("mykabo_mcp_request", default=None)
MAX_MEMORY = 2000  # espaces par défaut mémorisés (un par jeton)


def available() -> bool:
    try:
        import httpx  # noqa: F401
        import mcp.server.mcpserver  # noqa: F401
    except ModuleNotFoundError:
        return False
    return True


def mount(app, check_token) -> bool:
    """Ajoute la route `/mcp` à l'application ; renvoie False si le paquet `mcp` manque.

    `check_token(raw)` renvoie l'enregistrement du jeton ({"id", "read_only"}) ou None."""
    if not available():
        return False
    import httpx
    from mcp.server.transport_security import TransportSecuritySettings

    from assistant import Assistant, AssistantError
    from mcp_server import build_server

    memory: dict[str, str | None] = {}

    class RequestAssistant(Assistant):
        """Assistant d'une requête ; l'espace par défaut (choisir_espace) est retenu par jeton."""

        def __init__(self, http, key: str):
            self.http, self._key = http, key

        @property
        def default_workspace(self):
            return memory.get(self._key)

        @default_workspace.setter
        def default_workspace(self, value):
            if len(memory) > MAX_MEMORY:
                memory.clear()
            memory[self._key] = value

    def client(headers: dict, port: int):
        # Remplaçable (tests) : par défaut, l'API de l'application en boucle locale.
        make = getattr(app.state, "mcp_client", None)
        return make(headers) if make else httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30, headers=headers)

    def assistant() -> Assistant:
        ctx = _request.get()
        if ctx is None:
            raise AssistantError("Requête MCP sans contexte : réessayez.")
        if "assistant" not in ctx:
            ctx["assistant"] = RequestAssistant(client(ctx["headers"], ctx["port"]), ctx["key"])
        return ctx["assistant"]

    servers: dict = {}

    def build() -> list:
        """Construit les deux serveurs (complet, lecture seule) au démarrage de l'application : un
        gestionnaire de sessions ne tourne qu'une fois, il en faut donc de nouveaux à chaque cycle."""
        # Le contrôle d'origine est fait ci-dessous (entry) ; /mcp exige de toute façon un jeton.
        open_transport = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        for name, read_only in (("rw", False), ("ro", True)):
            server = build_server(read_only=read_only, factory=assistant)
            inner = server.streamable_http_app(streamable_http_path=PATH, stateless_http=True, json_response=True,
                                               transport_security=open_transport).routes[0].app
            servers[name] = (server, inner)
        return [server.session_manager for server, _inner in servers.values()]

    async def entry(scope, receive, send):
        if not servers:  # application servie sans son cycle de vie (ne devrait pas arriver)
            return await PlainTextResponse("MCP indisponible", status_code=503)(scope, receive, send)
        headers = Headers(scope=scope)
        # Une page web d'une autre origine ne pilote pas l'assistant (les clients MCP, eux,
        # n'envoient pas d'en-tête Origin).
        origin = headers.get("origin")
        if origin and (origin == "null" or urlsplit(origin).netloc.lower() != headers.get("host", "").lower()):
            return await PlainTextResponse("Origine non autorisée.", status_code=403)(scope, receive, send)
        auth = headers.get("authorization", "")
        raw = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        info = await run_in_threadpool(check_token, raw) if raw else None
        if not info:
            extra = {}
            challenge = getattr(app.state, "mcp_challenge", None)
            if challenge:  # le client MCP apprend ici où demander l'autorisation (OAuth)
                extra["WWW-Authenticate"] = challenge(Request(scope))
            return await JSONResponse({"detail": "Jeton d'accès requis : « Compte › Connecter Claude »."},
                                      status_code=401, headers=extra)(scope, receive, send)
        ctx = {
            "port": (scope.get("server") or (None, None))[1] or int(os.environ.get("MYKABO_PORT", "8000")),
            "key": hashlib.sha256(raw.encode()).hexdigest(),  # jamais le jeton lui-même
            "headers": {"Authorization": f"Bearer {raw}"},
        }
        _server, inner = servers["ro" if info.get("read_only") else "rw"]
        token = _request.set(ctx)
        try:
            await inner(scope, receive, send)
        finally:
            _request.reset(token)
            made = ctx.get("assistant")
            if made is not None:
                with contextlib.suppress(Exception):
                    made.http.close()

    app.router.routes.append(Route(PATH, endpoint=_Asgi(entry)))
    app.state.mcp_build = build
    return True


class _Asgi:
    """Enveloppe : Starlette traite une instance de classe comme une application ASGI."""

    def __init__(self, fn):
        self.fn = fn

    async def __call__(self, scope, receive, send):
        await self.fn(scope, receive, send)


@contextlib.asynccontextmanager
async def lifespan(app):
    """Cycle de vie de l'application : les gestionnaires de sessions MCP tournent avec elle."""
    async with contextlib.AsyncExitStack() as stack:
        build = getattr(app.state, "mcp_build", None)
        for manager in build() if build else []:
            await stack.enter_async_context(manager.run())
        yield
