"""Opérations de haut niveau sur MyKaBo pour un assistant (serveur MCP).

Tout passe par l'API REST de l'application en cours d'exécution : les règles (catégories
strictes, dépendances sans cycle, limites WIP, piles, espaces étanches) restent celles de
l'interface, et les commentaires automatiques (blocage, déblocage, sous-tâche réalisée)
sont écrits dans le même format.

Les méthodes publiques renvoient du texte lisible destiné au modèle ; les erreurs
prévisibles lèvent `AssistantError` avec un message en français.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime

import httpx

DEFAULT_URLS = ("http://127.0.0.1:8000",)

COLUMNS = ["backlog", "todo", "inprogress", "blocked", "done", "abandoned"]
COLUMN_LABELS = {"backlog": "Backlog", "todo": "To Do", "inprogress": "In Progress",
                 "blocked": "Blocked", "done": "Done", "abandoned": "Discarded"}
# Ce que l'assistant (ou la personne) peut écrire pour désigner une colonne.
COLUMN_ALIASES = {
    "backlog": "backlog", "a faire": "todo", "à faire": "todo", "todo": "todo", "to do": "todo",
    "en cours": "inprogress", "in progress": "inprogress", "inprogress": "inprogress",
    "bloquee": "blocked", "bloquée": "blocked", "bloque": "blocked", "bloqué": "blocked", "blocked": "blocked",
    "terminee": "done", "terminée": "done", "termine": "done", "terminé": "done", "fait": "done", "done": "done",
    "abandonnee": "abandoned", "abandonnée": "abandoned", "abandonne": "abandoned", "abandonné": "abandoned",
    "abandoned": "abandoned", "discarded": "abandoned", "rejetee": "abandoned", "rejetée": "abandoned",
}
RESOLVED = {"done", "abandoned"}  # un prérequis dans ces colonnes ne bloque plus
PRIORITIES = {"basse": "low", "low": "low", "normale": "normal", "normal": "normal",
              "haute": "high", "high": "high"}
PRIORITY_LABELS = {"low": "basse", "normal": "normale", "high": "haute"}
RECURRENCES = {"quotidienne": "daily", "daily": "daily", "hebdomadaire": "weekly", "weekly": "weekly",
               "mensuelle": "monthly", "monthly": "monthly", "annuelle": "yearly", "yearly": "yearly"}
RECURRENCE_LABELS = {"daily": "quotidienne", "weekly": "hebdomadaire", "monthly": "mensuelle", "yearly": "annuelle"}
WORKSPACES = ("perso", "pro")
CHECKLIST_ACTIONS = ("ajouter", "cocher", "decocher", "renommer", "supprimer")
CATEGORY_ACTIONS = ("creer", "renommer", "supprimer")


class AssistantError(Exception):
    """Erreur à renvoyer telle quelle à l'assistant."""


# ---------- Connexion ----------

def find_server(url: str | None = None, timeout: float = 2.0) -> str:
    """Adresse de l'application : celle donnée, sinon le port local par défaut."""
    for base in ([url] if url else DEFAULT_URLS):
        try:
            r = httpx.get(f"{base.rstrip('/')}/api/version", timeout=timeout)
            if r.status_code == 200 and r.json().get("name") == "mykabo":
                return base.rstrip("/")
        except (httpx.HTTPError, ValueError):
            continue
    raise AssistantError(
        "MyKaBo ne répond pas" + (f" à l'adresse {url}" if url else " (port 8000)")
        + " : lancez l'application, ou indiquez son adresse avec --url / MYKABO_URL."
    )


# ---------- Utilitaires ----------

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def parse_date(text: str | None) -> str | None:
    """Date ISO (AAAA-MM-JJ), ou None pour une chaîne vide."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    raise AssistantError(f"Date illisible : « {text} » (attendu AAAA-MM-JJ ou JJ/MM/AAAA).")


def column_of(text: str) -> str:
    col = COLUMN_ALIASES.get(_norm(text))
    if not col:
        raise AssistantError(f"Colonne inconnue : « {text} ». Colonnes : "
                             + ", ".join(f"{c} ({COLUMN_LABELS[c]})" for c in COLUMNS) + ".")
    return col


def priority_of(text: str) -> str:
    p = PRIORITIES.get(_norm(text))
    if not p:
        raise AssistantError(f"Priorité inconnue : « {text} » (basse, normale ou haute).")
    return p


def workspace_of(text: str) -> str:
    ws = _norm(text)
    if ws not in WORKSPACES:
        raise AssistantError(f"Espace inconnu : « {text} » (perso ou pro).")
    return ws


def _now_fr() -> str:
    """Horodatage des commentaires automatiques, au format de l'interface."""
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def _hex(color: str) -> str:
    c = color.strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3}", c):
        raise AssistantError(f"Couleur invalide : « {color} » (attendu #rrggbb).")
    return c.lower()


class Assistant:
    def __init__(self, http: httpx.Client):
        self.http = http
        self.default_workspace: str | None = None

    @classmethod
    def connect(cls, url: str | None = None, token: str | None = None) -> "Assistant":
        """Connexion à l'application. `token` (ou MYKABO_TOKEN) est un jeton d'accès créé dans
        « Compte » : l'assistant agit avec ses droits (lecture seule ou complets)."""
        token = (token or os.environ.get("MYKABO_TOKEN") or "").strip()
        if not token:
            raise AssistantError(
                "Jeton d'accès manquant : dans MyKaBo, ouvrez « Compte » › « Connecter Claude » pour en "
                "créer un, puis donnez-le dans MYKABO_TOKEN.")
        headers = {"Authorization": f"Bearer {token}"}
        return cls(httpx.Client(base_url=find_server(url or os.environ.get("MYKABO_URL")),
                                timeout=30, headers=headers))

    # ---------- HTTP ----------
    def _call(self, method: str, path: str, espace: str | None = None, **kw):
        ws = workspace_of(espace) if espace else self.default_workspace
        headers = {"X-Workspace": ws} if ws else {}
        try:
            r = self.http.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise AssistantError(f"MyKaBo ne répond plus ({e.__class__.__name__}) : l'application est-elle lancée ?") from e
        if r.status_code == 401:
            raise AssistantError("Jeton d'accès refusé (invalide ou révoqué) : créez-en un dans « Compte » › « Connecter Claude ».")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            if isinstance(detail, list):  # erreur de validation FastAPI
                detail = "; ".join(str(d.get("msg", d)) for d in detail)
            raise AssistantError(str(detail or f"Erreur {r.status_code}"))
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    def _ws_label(self, espace: str | None) -> str:
        if espace:
            return workspace_of(espace).capitalize()
        if self.default_workspace:
            return self.default_workspace.capitalize()
        return str(self._call("GET", "/api/workspace").get("active", "?")).capitalize()

    # ---------- Recherche des tâches ----------
    def _board(self, espace=None) -> dict[str, list[dict]]:
        return self._call("GET", "/api/tasks", espace)

    @staticmethod
    def _flat(board: dict) -> list[dict]:
        return [t for col in COLUMNS for t in board.get(col, [])]

    def _find(self, ref, espace=None, pool: list[dict] | None = None, archived=False) -> dict:
        """Tâche désignée par son numéro (« 12 », « #12 ») ou son titre (exact, sinon partiel unique)."""
        tasks = pool if pool is not None else (
            self._call("GET", "/api/tasks/archived?limit=500", espace) if archived else self._flat(self._board(espace)))
        s = str(ref).strip()
        m = re.fullmatch(r"#?\s*(\d+)", s)
        if m:
            for t in tasks:
                if t["id"] == int(m[1]):
                    return t
            where = "dans les archives" if archived else "sur le tableau de cet espace"
            raise AssistantError(f"Aucune tâche #{m[1]} {where}.")
        key = _norm(s)
        exact = [t for t in tasks if _norm(t["title"]) == key]
        if len(exact) == 1:
            return exact[0]
        found = exact or [t for t in tasks if key and key in _norm(t["title"])]
        if len(found) == 1:
            return found[0]
        if not found:
            raise AssistantError(f"Aucune tâche ne correspond à « {ref} ».")
        names = ", ".join(f"#{t['id']} {t['title']}" for t in found[:8])
        raise AssistantError(f"« {ref} » est ambigu ({len(found)} tâches : {names}) : précisez le numéro.")

    # ---------- Mise en forme ----------
    @staticmethod
    def _line(t: dict, today: str, stack_sizes: dict[str, int]) -> str:
        bits = [f"#{t['id']} {t['title']}", PRIORITY_LABELS.get(t.get("priority"), t.get("priority") or "")]
        if t.get("category"):
            bits.append(t["category"])
        due = t.get("due_date")
        if due:
            late = due < today and t.get("column") not in RESOLVED
            bits.append(f"échéance {due}" + (" (EN RETARD)" if late else ""))
        cl = t.get("checklist_count")
        if cl and cl.get("total"):
            bits.append(f"checklist {cl['done']}/{cl['total']}")
        deps = t.get("deps")
        if deps and deps.get("open"):
            bits.append(f"bloquée par {deps['open']} prérequis non terminé(s)")
        if t.get("stack_id"):
            bits.append(f"pile de {stack_sizes.get(t['stack_id'], 1)}")
        if t.get("recurrence"):
            bits.append(f"récurrente ({RECURRENCE_LABELS.get(t['recurrence'], t['recurrence'])})")
        if t.get("snooze_until") and t["snooze_until"] > today:
            bits.append(f"masquée jusqu'au {t['snooze_until']}")
        if t.get("block_reason"):
            bits.append(f"cause du blocage : {t['block_reason']}")
        return "- " + " · ".join(b for b in bits if b)

    def _summary(self, t: dict) -> str:
        today = date.today().isoformat()
        return self._line(t, today, {})[2:] + f" — colonne {COLUMN_LABELS.get(t.get('column'), t.get('column'))}"

    # ---------- Consultation ----------
    def lire_tableau(self, espace=None, colonne=None, inclure_masquees=False) -> str:
        board = self._board(espace)
        wip = self._call("GET", "/api/wip_limits", espace) or {}
        today = date.today().isoformat()
        flat = self._flat(board)
        stack_sizes: dict[str, int] = {}
        for t in flat:
            if t.get("stack_id"):
                stack_sizes[t["stack_id"]] = stack_sizes.get(t["stack_id"], 0) + 1
        cols = [column_of(colonne)] if colonne else COLUMNS
        snoozed = [t for t in board.get("backlog", []) if t.get("snooze_until") and t["snooze_until"] > today]
        out = [f"Espace {self._ws_label(espace)} — {len(flat)} tâche(s)"
               + (f", dont {len(snoozed)} masquée(s) dans le Backlog" if snoozed else "")]
        for col in cols:
            items = board.get(col, [])
            if col == "backlog" and not inclure_masquees:
                items = [t for t in items if t not in snoozed]
            limit = wip.get(col)
            head = f"## {COLUMN_LABELS[col]} ({len(board.get(col, []))}"
            head += f" / limite WIP {limit}" + (" — DÉPASSÉE" if len(board.get(col, [])) > limit else "") if limit else ""
            out.append(head + ")")
            out += [self._line(t, today, stack_sizes) for t in items] or ["(vide)"]
        if snoozed and not inclure_masquees and "backlog" in cols:
            out.append(f"({len(snoozed)} tâche(s) masquée(s) non listée(s) : inclure_masquees=true pour les voir.)")
        return "\n".join(out)

    def lire_tache(self, tache, espace=None) -> str:
        t = self._find(tache, espace)
        d = self._call("GET", f"/api/tasks/{t['id']}", espace)
        today = date.today().isoformat()
        out = [f"#{d['id']} {d['title']}",
               f"Colonne : {COLUMN_LABELS.get(d['column'], d['column'])}",
               f"Priorité : {PRIORITY_LABELS.get(d.get('priority'), d.get('priority'))}",
               f"Catégorie : {d.get('category') or '—'}",
               f"Échéance : {d.get('due_date') or '—'}"
               + (" (EN RETARD)" if d.get("due_date") and d["due_date"] < today and d["column"] not in RESOLVED else ""),
               f"Récurrence : {RECURRENCE_LABELS.get(d.get('recurrence'), '—') if d.get('recurrence') else '—'}",
               f"Couleur : {d.get('color') or '—'}",
               f"Créée le : {str(d.get('created_at') or '')[:10]}"]
        if d.get("snooze_until"):
            out.append(f"Masquée jusqu'au : {d['snooze_until']}")
        if t.get("block_reason"):
            out.append(f"Cause du blocage : {t['block_reason']}")
        if d.get("stack_id"):
            out.append("Fait partie d'une pile (elle se déplace d'un bloc).")
        out.append("Description : " + (d.get("description") or "—"))
        deps = d.get("depends_on") or []
        if deps:
            out.append("Prérequis (bloquée par) :")
            out += [f"  - #{p['id']} {p['title']} — {COLUMN_LABELS.get(p['column'], p['column'])}"
                    + (" ✓" if p["column"] in RESOLVED else " (non terminé)") for p in deps]
        cl = d.get("checklist") or []
        if cl:
            out.append(f"Checklist ({sum(1 for i in cl if i['checked'])}/{len(cl)}) :")
            out += [f"  {n}. [{'x' if i['checked'] else ' '}] {i['text']}" for n, i in enumerate(cl, 1)]
        comments = d.get("comments") or []
        if comments:
            out.append(f"Commentaires ({len(comments)}) :")
            out += [f"  - {str(c.get('created_at') or '')[:16]} {c['content']}" for c in comments]
        return "\n".join(out)

    def chercher_taches(self, espace=None, texte=None, colonne=None, priorite=None, categorie=None,
                        en_retard=False, echeance_avant=None, bloquees=False) -> str:
        board = self._board(espace)
        today = date.today().isoformat()
        tasks = self._flat(board)
        if colonne:
            col = column_of(colonne)
            tasks = [t for t in tasks if t["column"] == col]
        if texte:
            q = _norm(texte)
            tasks = [t for t in tasks if q in _norm(t["title"]) or q in _norm(t.get("description"))]
        if priorite:
            p = priority_of(priorite)
            tasks = [t for t in tasks if t.get("priority") == p]
        if categorie:
            c = _norm(categorie)
            tasks = [t for t in tasks if _norm(t.get("category")) == c]
        if en_retard:
            tasks = [t for t in tasks if t.get("due_date") and t["due_date"] < today and t["column"] not in RESOLVED]
        if echeance_avant:
            limit = parse_date(echeance_avant)
            tasks = [t for t in tasks if t.get("due_date") and t["due_date"] <= limit]
        if bloquees:
            tasks = [t for t in tasks if t["column"] == "blocked" or (t.get("deps") or {}).get("open")]
        if not tasks:
            return "Aucune tâche ne correspond."
        stack_sizes: dict[str, int] = {}
        for t in self._flat(board):
            if t.get("stack_id"):
                stack_sizes[t["stack_id"]] = stack_sizes.get(t["stack_id"], 0) + 1
        lines = [self._line(t, today, stack_sizes) + f" — {COLUMN_LABELS[t['column']]}" for t in tasks]
        return f"{len(tasks)} tâche(s) :\n" + "\n".join(lines)

    def lister_categories(self, espace=None) -> str:
        cats = self._call("GET", "/api/categories", espace)
        if not cats:
            return f"Aucune catégorie dans l'espace {self._ws_label(espace)}."
        counts: dict[str, int] = {}
        for t in self._flat(self._board(espace)):
            if t.get("category"):
                counts[t["category"]] = counts.get(t["category"], 0) + 1
        return f"Catégories de l'espace {self._ws_label(espace)} :\n" + "\n".join(
            f"- {c['name']} ({counts.get(c['name'], 0)} tâche(s))" for c in cats)

    def lister_archives(self, espace=None, limite=30) -> str:
        items = self._call("GET", "/api/tasks/archived?limit=500", espace) or []
        if not items:
            return "Aucune tâche archivée."
        lines = [f"- #{t['id']} {t['title']} — {COLUMN_LABELS.get(t['column'], t['column'])}, archivée le "
                 f"{str(t.get('archived_at') or '')[:10]}" for t in items[:limite]]
        more = f"\n… et {len(items) - limite} de plus." if len(items) > limite else ""
        return f"{len(items)} tâche(s) archivée(s), les plus récentes d'abord :\n" + "\n".join(lines) + more

    def choisir_espace(self, espace) -> str:
        self.default_workspace = workspace_of(espace)
        return (f"Espace par défaut : {self.default_workspace.capitalize()}. Les prochains outils "
                "l'utiliseront sans changer l'espace affiché dans l'interface.")

    # ---------- Effets d'un déplacement ----------
    def _effects(self, before: dict, after: dict, espace=None) -> list[str]:
        """Prérequis levés et limites WIP dépassées après une modification."""
        out = []
        was_blocked = {t["id"] for t in self._flat(before) if (t.get("deps") or {}).get("open")}
        freed = [t for t in self._flat(after) if t["id"] in was_blocked and not (t.get("deps") or {}).get("open")]
        if freed:
            out.append("Plus aucun prérequis en attente pour : " + ", ".join(f"#{t['id']} {t['title']}" for t in freed) + ".")
        wip = self._call("GET", "/api/wip_limits", espace) or {}
        for col, limit in wip.items():
            n = len(after.get(col, []))
            if n > limit and n > len(before.get(col, [])):
                out.append(f"⚠ Limite WIP dépassée en {COLUMN_LABELS.get(col, col)} : {n} tâches pour {limit}.")
        return out

    def _comment(self, task_id: int, text: str, espace=None):
        self._call("POST", f"/api/tasks/{task_id}/comments", espace, json={"content": text})

    # ---------- Modification des tâches ----------
    def ajouter_tache(self, titre, espace=None, description="", colonne="backlog", priorite="normale",
                      categorie=None, echeance=None, recurrence=None, masquer_jusqu_au=None,
                      couleur=None, raison_blocage=None) -> str:
        if not str(titre or "").strip():
            raise AssistantError("Le titre est requis.")
        col = column_of(colonne or "backlog")
        if col == "blocked" and not (raison_blocage or "").strip():
            raise AssistantError("Une tâche créée dans Blocked demande une cause : précisez raison_blocage.")
        body = {"title": str(titre).strip(), "description": description or "", "column": col,
                "priority": priority_of(priorite or "normale"), "category": categorie or ""}
        if echeance:
            body["due_date"] = parse_date(echeance)
        if recurrence:
            rec = RECURRENCES.get(_norm(recurrence))
            if not rec:
                raise AssistantError("Récurrence inconnue (quotidienne, hebdomadaire, mensuelle ou annuelle).")
            body["recurrence"] = rec
        if masquer_jusqu_au:
            body["snooze_until"] = parse_date(masquer_jusqu_au)
        if couleur:
            body["color"] = _hex(couleur)
        before = self._board(espace)
        t = self._call("POST", "/api/tasks", espace, json=body)
        if col == "blocked":
            self._comment(t["id"], f"🚧 [BLOQUÉ le {_now_fr()}] — Cause : {raison_blocage.strip()}", espace)
        effects = self._effects(before, self._board(espace), espace)
        return "\n".join([f"Tâche ajoutée : {self._summary(t)}", *effects])

    def modifier_tache(self, tache, espace=None, titre=None, description=None, priorite=None,
                       categorie=None, echeance=None, recurrence=None, masquer_jusqu_au=None,
                       couleur=None) -> str:
        t = self._find(tache, espace)
        body: dict = {}
        if titre is not None:
            if not titre.strip():
                raise AssistantError("Le titre ne peut pas être vide.")
            body["title"] = titre.strip()
        if description is not None:
            body["description"] = description
        if priorite is not None:
            body["priority"] = priority_of(priorite)
        if categorie is not None:
            body["category"] = categorie
        if echeance is not None:
            body["due_date"] = parse_date(echeance)
        if recurrence is not None:
            if recurrence == "":
                body["recurrence"] = ""
            else:
                rec = RECURRENCES.get(_norm(recurrence))
                if not rec:
                    raise AssistantError("Récurrence inconnue (quotidienne, hebdomadaire, mensuelle ou annuelle ; vide pour la retirer).")
                body["recurrence"] = rec
        if masquer_jusqu_au is not None:
            body["snooze_until"] = parse_date(masquer_jusqu_au)
        if couleur is not None:
            body["color"] = _hex(couleur)
        if not body:
            raise AssistantError("Rien à modifier : précisez au moins un champ.")
        updated = self._call("PATCH", f"/api/tasks/{t['id']}", espace, json=body)
        return f"Tâche modifiée ({', '.join(body)}) : {self._summary(updated)}"

    def deplacer_tache(self, tache, colonne, espace=None, raison=None, en_haut=False) -> str:
        t = self._find(tache, espace)
        col = column_of(colonne)
        prev = t["column"]
        if col == prev and not en_haut:
            return f"#{t['id']} {t['title']} est déjà en {COLUMN_LABELS[col]}."
        if col == "blocked" and prev != "blocked" and not (raison or "").strip():
            raise AssistantError("Passer une tâche en Blocked demande une cause : précisez « raison ».")
        before = self._board(espace)
        if col != prev:
            if t.get("stack_id"):
                # Une pile se déplace d'un bloc, comme dans l'interface.
                res = self._call("PATCH", f"/api/stacks/{t['stack_id']}/move", espace,
                                 json={"column": col, "position": 0})
                members = [int(i) for i in (res.get("prev_cols") or {})] or [t["id"]]
            else:
                end = max((x.get("position") or 0 for x in before.get(col, [])), default=0) + 1
                self._call("PATCH", f"/api/tasks/{t['id']}", espace, json={"column": col, "position": end})
                members = [t["id"]]
            for tid in members:
                if col == "blocked":
                    self._comment(tid, f"🚧 [BLOQUÉ le {_now_fr()}] — Cause : {raison.strip()}", espace)
                elif prev == "blocked":
                    self._comment(tid, f"✅ [DÉBLOQUÉ le {_now_fr()}] — Déplacé vers \"{COLUMN_LABELS[col]}\"", espace)
        if en_haut:
            self._call("POST", f"/api/tasks/{t['id']}/move-top", espace)
        after = self._board(espace)
        moved = next((x for x in self._flat(after) if x["id"] == t["id"]), t)
        what = "La pile" if t.get("stack_id") else "La tâche"
        lines = [f"{what} #{t['id']} {t['title']} : {COLUMN_LABELS[prev]} → {COLUMN_LABELS[col]}"
                 + (", en haut de la colonne" if en_haut else "") + f". {self._summary(moved)}"]
        return "\n".join(lines + self._effects(before, after, espace))

    def remonter_tache(self, tache, espace=None) -> str:
        t = self._find(tache, espace)
        self._call("POST", f"/api/tasks/{t['id']}/move-top", espace)
        what = "La pile de" if t.get("stack_id") else ""
        return f"{what} #{t['id']} {t['title']} est en haut de la colonne {COLUMN_LABELS[t['column']]}.".strip()

    def commenter_tache(self, tache, texte, espace=None) -> str:
        if not str(texte or "").strip():
            raise AssistantError("Le commentaire est vide.")
        t = self._find(tache, espace)
        self._comment(t["id"], str(texte).strip(), espace)
        return f"Commentaire ajouté sur #{t['id']} {t['title']}."

    def gerer_checklist(self, tache, action, espace=None, element=None, nouveau_texte=None) -> str:
        act = _norm(action).replace("é", "e")
        if act not in CHECKLIST_ACTIONS:
            raise AssistantError(f"Action inconnue : « {action} » ({', '.join(CHECKLIST_ACTIONS)}).")
        t = self._find(tache, espace)
        base = f"/api/tasks/{t['id']}/checklist"
        if act == "ajouter":
            text = (element or nouveau_texte or "").strip()
            if not text:
                raise AssistantError("Précisez le texte de la sous-tâche dans « element ».")
            self._call("POST", base, espace, json={"text": text})
        else:
            items = self._call("GET", f"/api/tasks/{t['id']}", espace).get("checklist") or []
            item = self._checklist_item(items, element)
            if act in ("cocher", "decocher"):
                self._call("PATCH", f"{base}/{item['id']}", espace, json={"checked": 1 if act == "cocher" else 0})
            elif act == "renommer":
                if not (nouveau_texte or "").strip():
                    raise AssistantError("Précisez « nouveau_texte ».")
                self._call("PATCH", f"{base}/{item['id']}", espace, json={"text": nouveau_texte.strip()})
            else:
                self._call("DELETE", f"{base}/{item['id']}", espace)
        items = self._call("GET", f"/api/tasks/{t['id']}", espace).get("checklist") or []
        done = sum(1 for i in items if i["checked"])
        lines = [f"Checklist de #{t['id']} {t['title']} ({done}/{len(items)}) :"]
        lines += [f"  {n}. [{'x' if i['checked'] else ' '}] {i['text']}" for n, i in enumerate(items, 1)] or ["  (vide)"]
        return "\n".join(lines)

    @staticmethod
    def _checklist_item(items: list[dict], ref) -> dict:
        if not items:
            raise AssistantError("La checklist est vide.")
        s = str(ref or "").strip()
        if re.fullmatch(r"\d+", s):
            n = int(s)
            if 1 <= n <= len(items):
                return items[n - 1]
            raise AssistantError(f"Pas d'élément n°{n} : la checklist en a {len(items)}.")
        found = [i for i in items if _norm(i["text"]) == _norm(s)] or [i for i in items if _norm(s) and _norm(s) in _norm(i["text"])]
        if len(found) == 1:
            return found[0]
        if not found:
            raise AssistantError(f"Aucun élément de la checklist ne correspond à « {ref} » (numéro ou texte).")
        raise AssistantError(f"« {ref} » désigne plusieurs éléments : donnez son numéro.")

    def definir_prerequis(self, tache, prerequis, espace=None) -> str:
        board = self._flat(self._board(espace))
        t = self._find(tache, espace, pool=board)
        ids = [self._find(p, espace, pool=board)["id"] for p in (prerequis or [])]
        self._call("PUT", f"/api/tasks/{t['id']}/dependencies", espace, json={"depends_on": ids})
        if not ids:
            return f"#{t['id']} {t['title']} n'a plus de prérequis."
        d = self._call("GET", f"/api/tasks/{t['id']}", espace)
        lines = [f"#{t['id']} {t['title']} est bloquée par :"]
        lines += [f"  - #{p['id']} {p['title']} — {COLUMN_LABELS.get(p['column'], p['column'])}"
                  + (" ✓" if p["column"] in RESOLVED else " (non terminé)") for p in d.get("depends_on") or []]
        return "\n".join(lines)

    def archiver_tache(self, tache, espace=None) -> str:
        t = self._find(tache, espace)
        res = self._call("POST", f"/api/tasks/{t['id']}/archive", espace) or {}
        out = f"#{t['id']} {t['title']} archivée."
        nxt = res.get("next_task")
        if nxt:
            out += f" Tâche récurrente : prochaine occurrence #{nxt['id']} créée dans le Backlog" + (
                f", échéance {nxt['due_date']}" if nxt.get("due_date") else "") + "."
        return out

    def restaurer_tache(self, tache, espace=None) -> str:
        t = self._find(tache, espace, archived=True)
        self._call("POST", f"/api/tasks/{t['id']}/unarchive", espace)
        return f"#{t['id']} {t['title']} restaurée en {COLUMN_LABELS.get(t['column'], t['column'])}."

    def supprimer_tache(self, tache, espace=None, confirmer=False) -> str:
        t = self._find(tache, espace)
        if not confirmer:
            raise AssistantError(f"Suppression définitive de #{t['id']} {t['title']} (commentaires, checklist et "
                                 "liens compris) : demandez l'accord de l'utilisateur, puis rappelez avec confirmer=true. "
                                 "Archiver est réversible, supprimer ne l'est pas.")
        self._call("DELETE", f"/api/tasks/{t['id']}", espace)
        return f"#{t['id']} {t['title']} supprimée définitivement."

    def gerer_categories(self, action, nom, espace=None, nouveau_nom=None) -> str:
        act = _norm(action).replace("é", "e")
        if act not in CATEGORY_ACTIONS:
            raise AssistantError(f"Action inconnue : « {action} » ({', '.join(CATEGORY_ACTIONS)}).")
        if act == "creer":
            c = self._call("POST", "/api/categories", espace, json={"name": nom})
            return f"Catégorie « {c['name']} » créée."
        cats = self._call("GET", "/api/categories", espace) or []
        cat = next((c for c in cats if _norm(c["name"]) == _norm(nom)), None)
        if not cat:
            raise AssistantError(f"Catégorie inconnue : « {nom} ».")
        if act == "renommer":
            if not (nouveau_nom or "").strip():
                raise AssistantError("Précisez « nouveau_nom ».")
            c = self._call("PATCH", f"/api/categories/{cat['id']}", espace, json={"name": nouveau_nom})
            return f"Catégorie « {cat['name']} » renommée « {c['name']} » (tâches mises à jour)."
        self._call("DELETE", f"/api/categories/{cat['id']}", espace)
        return f"Catégorie « {cat['name']} » supprimée ; ses tâches n'ont plus de catégorie."

    def regler_limite_wip(self, colonne, limite, espace=None) -> str:
        col = column_of(colonne)
        self._call("PATCH", f"/api/wip_limits/{col}", espace, json={"max_tasks": limite or None})
        return (f"Limite WIP de {COLUMN_LABELS[col]} : {limite}." if limite
                else f"Limite WIP de {COLUMN_LABELS[col]} retirée.")

    def changer_espace(self, taches, vers, espace=None) -> str:
        target = workspace_of(vers)
        board = self._flat(self._board(espace))
        found = [self._find(x, espace, pool=board) for x in (taches or [])]
        if not found:
            raise AssistantError("Précisez au moins une tâche.")
        res = self._call("POST", "/api/tasks/move-workspace", espace,
                         json={"task_ids": [t["id"] for t in found], "workspace": target})
        out = f"{res.get('moved', 0)} tâche(s) basculée(s) dans l'espace {target.capitalize()} : " + ", ".join(
            f"#{t['id']} {t['title']}" for t in found) + "."
        if res.get("dropped_category"):
            out += f" {res['dropped_category']} catégorie(s) absente(s) de l'espace cible ont été retirées."
        out += " Leurs éventuels prérequis et dépendants ont été déliés (pas de lien entre espaces)."
        return out
