"""Serveur MCP de MyKaBo : permet à Claude (Desktop, Code…) de lire et modifier le tableau Kanban.

Le plus simple est le point d'accès `/mcp` servi par l'application elle-même (voir mcp_http.py).
Ce fichier sert aussi de programme local, lancé par le client MCP en stdio :

    uv run --with "mcp>=2.3,<3" --with httpx /chemin/vers/mykabo/mcp_server.py [--url URL] [--lecture-seule]

L'application doit être lancée : le serveur passe par son API, avec un jeton d'accès (MYKABO_TOKEN).
"""

import argparse
import functools
import logging
import os
import sys
from typing import Annotated

from pydantic import Field

# Lancé comme script (uv run …/mcp_server.py), le dossier du fichier est déjà dans sys.path ;
# importé depuis l'application aussi. assistant.py est toujours à côté.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from assistant import Assistant, AssistantError  # noqa: E402

INSTRUCTIONS = """\
Outils pour le tableau Kanban MyKaBo de l'utilisateur.
- Colonnes : backlog, todo (To Do), inprogress (In Progress), blocked, done, abandoned (Discarded).
- Deux espaces étanches, « perso » et « pro » : sans paramètre « espace », l'espace par défaut
  (choisir_espace) est utilisé, sinon celui affiché dans l'interface.
- Les tâches se désignent par leur numéro (« 12 » ou « #12 ») ou leur titre.
- Dates au format AAAA-MM-JJ.
- Commencer par lire_tableau pour connaître les tâches avant de modifier.
- Passer une tâche en Blocked demande une cause ; le blocage et le déblocage sont commentés
  automatiquement sur la tâche, comme dans l'interface.
- Une tâche dont un prérequis n'est pas terminé (done ou abandoned) est « bloquée par » lui.
- Préférer archiver (réversible) à supprimer ; avant une suppression définitive, demander l'accord
  de l'utilisateur.
"""

Espace = Annotated[str | None, Field(description="perso ou pro ; vide = espace par défaut.")]
Tache = Annotated[str, Field(description="Numéro (12 ou #12) ou titre de la tâche.")]
Colonne = Annotated[str, Field(description="backlog, todo, inprogress, blocked, done ou abandoned (ou « à faire », « en cours », « terminée »…).")]


def build_server(url: str | None = None, read_only: bool = False, assistant: Assistant | None = None,
                 factory=None):
    """Serveur MCP et ses outils. `factory` (point d'accès HTTP) fournit l'assistant de la requête
    en cours ; sinon un seul assistant est connecté à l'application à la première demande."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    server = MCPServer("mykabo", instructions=INSTRUCTIONS)
    state: dict[str, Assistant] = {}
    if assistant:
        state["a"] = assistant

    def kb() -> Assistant:
        if factory:
            return factory()
        # Connexion paresseuse : le serveur MCP démarre même si l'application n'est pas encore lancée.
        if "a" not in state:
            state["a"] = Assistant.connect(url or os.environ.get("MYKABO_URL"))
        return state["a"]

    def tool(*, write: bool = False, destructive: bool = False):
        def deco(fn):
            if write and read_only:
                return fn

            @functools.wraps(fn)
            def wrapper(*args, **kwargs):
                try:
                    return fn(*args, **kwargs)
                except AssistantError as e:
                    raise ToolError(str(e)) from e  # message renvoyé tel quel à l'assistant

            ann = ToolAnnotations(readOnlyHint=not write, destructiveHint=destructive if write else None,
                                  openWorldHint=False)
            return server.tool(annotations=ann)(wrapper)
        return deco

    # ---------- Consultation ----------
    @tool()
    def lire_tableau(espace: Espace = None,
                     colonne: Annotated[str | None, Field(description="Ne montrer que cette colonne.")] = None,
                     inclure_masquees: Annotated[bool, Field(description="Lister aussi les tâches masquées du Backlog.")] = False) -> str:
        """Le tableau : chaque colonne avec ses tâches (numéro, titre, priorité, catégorie, échéance,
        retard, checklist, prérequis en attente, pile, récurrence, cause de blocage) et les limites WIP."""
        return kb().lire_tableau(espace, colonne, inclure_masquees)

    @tool()
    def lire_tache(tache: Tache, espace: Espace = None) -> str:
        """Détail d'une tâche : description, prérequis, checklist, commentaires (dont l'historique
        des blocages), récurrence, masquage."""
        return kb().lire_tache(tache, espace)

    @tool()
    def chercher_taches(
        espace: Espace = None,
        texte: Annotated[str | None, Field(description="Texte cherché dans le titre ou la description.")] = None,
        colonne: Annotated[str | None, Field(description="Colonne.")] = None,
        priorite: Annotated[str | None, Field(description="basse, normale ou haute.")] = None,
        categorie: Annotated[str | None, Field(description="Nom de la catégorie.")] = None,
        en_retard: Annotated[bool, Field(description="Échéance passée et pas terminée.")] = False,
        echeance_avant: Annotated[str | None, Field(description="Échéance au plus tard le (AAAA-MM-JJ).")] = None,
        bloquees: Annotated[bool, Field(description="En Blocked, ou avec un prérequis non terminé.")] = False,
    ) -> str:
        """Recherche des tâches selon des critères combinables."""
        return kb().chercher_taches(espace, texte, colonne, priorite, categorie, en_retard, echeance_avant, bloquees)

    @tool()
    def lister_categories(espace: Espace = None) -> str:
        """Catégories de l'espace et nombre de tâches de chacune."""
        return kb().lister_categories(espace)

    @tool()
    def lister_archives(espace: Espace = None,
                        limite: Annotated[int, Field(description="Nombre de tâches, les plus récentes d'abord.", ge=1, le=200)] = 30) -> str:
        """Tâches archivées (restaurables avec restaurer_tache)."""
        return kb().lister_archives(espace, limite)

    @tool()
    def choisir_espace(espace: Annotated[str, Field(description="perso ou pro.")]) -> str:
        """Choisit l'espace utilisé quand le paramètre « espace » est omis (sans changer celui
        affiché dans l'interface)."""
        return kb().choisir_espace(espace)

    # ---------- Modification ----------
    @tool(write=True)
    def ajouter_tache(
        titre: str,
        espace: Espace = None,
        description: str = "",
        colonne: Annotated[str, Field(description="Colonne de départ (backlog par défaut).")] = "backlog",
        priorite: Annotated[str, Field(description="basse, normale ou haute.")] = "normale",
        categorie: Annotated[str | None, Field(description="Catégorie existante (voir lister_categories).")] = None,
        echeance: Annotated[str | None, Field(description="AAAA-MM-JJ.")] = None,
        recurrence: Annotated[str | None, Field(description="quotidienne, hebdomadaire, mensuelle ou annuelle.")] = None,
        masquer_jusqu_au: Annotated[str | None, Field(description="Masquer la tâche du Backlog jusqu'à cette date (AAAA-MM-JJ).")] = None,
        couleur: Annotated[str | None, Field(description="Couleur du post-it, #rrggbb.")] = None,
        raison_blocage: Annotated[str | None, Field(description="Obligatoire si colonne = blocked.")] = None,
    ) -> str:
        """Ajoute une tâche (dans le Backlog par défaut)."""
        return kb().ajouter_tache(titre, espace, description, colonne, priorite, categorie, echeance,
                                  recurrence, masquer_jusqu_au, couleur, raison_blocage)

    @tool(write=True)
    def modifier_tache(
        tache: Tache,
        espace: Espace = None,
        titre: str | None = None,
        description: str | None = None,
        priorite: Annotated[str | None, Field(description="basse, normale ou haute.")] = None,
        categorie: Annotated[str | None, Field(description="Catégorie existante ; chaîne vide = aucune.")] = None,
        echeance: Annotated[str | None, Field(description="AAAA-MM-JJ ; chaîne vide = la retirer.")] = None,
        recurrence: Annotated[str | None, Field(description="quotidienne, hebdomadaire, mensuelle, annuelle ; chaîne vide = la retirer.")] = None,
        masquer_jusqu_au: Annotated[str | None, Field(description="AAAA-MM-JJ ; chaîne vide = ne plus masquer.")] = None,
        couleur: Annotated[str | None, Field(description="#rrggbb.")] = None,
    ) -> str:
        """Modifie une tâche : seuls les champs fournis changent. Pour changer de colonne, utiliser
        deplacer_tache."""
        return kb().modifier_tache(tache, espace, titre, description, priorite, categorie, echeance,
                                   recurrence, masquer_jusqu_au, couleur)

    @tool(write=True)
    def deplacer_tache(
        tache: Tache,
        colonne: Colonne,
        espace: Espace = None,
        raison: Annotated[str | None, Field(description="Cause du blocage : obligatoire pour passer en blocked.")] = None,
        en_haut: Annotated[bool, Field(description="Placer en haut de la colonne (sinon en bas).")] = False,
    ) -> str:
        """Déplace une tâche (ou toute sa pile) vers une colonne. Le blocage et le déblocage sont
        commentés sur la tâche ; la réponse signale les prérequis levés et les limites WIP dépassées."""
        return kb().deplacer_tache(tache, colonne, espace, raison, en_haut)

    @tool(write=True)
    def remonter_tache(tache: Tache, espace: Espace = None) -> str:
        """Remonte une tâche (ou sa pile) en haut de sa colonne."""
        return kb().remonter_tache(tache, espace)

    @tool(write=True)
    def commenter_tache(tache: Tache, texte: str, espace: Espace = None) -> str:
        """Ajoute un commentaire sur une tâche."""
        return kb().commenter_tache(tache, texte, espace)

    @tool(write=True)
    def gerer_checklist(
        tache: Tache,
        action: Annotated[str, Field(description="ajouter, cocher, decocher, renommer ou supprimer.")],
        espace: Espace = None,
        element: Annotated[str | None, Field(description="Texte de la sous-tâche à ajouter, ou numéro (1, 2…) / texte d'une sous-tâche existante.")] = None,
        nouveau_texte: Annotated[str | None, Field(description="Avec action=renommer.")] = None,
    ) -> str:
        """Gère la checklist (sous-tâches) d'une tâche. Cocher une sous-tâche ajoute un commentaire
        « sous-tâche réalisée » sur la tâche."""
        return kb().gerer_checklist(tache, action, espace, element, nouveau_texte)

    @tool(write=True)
    def definir_prerequis(
        tache: Tache,
        prerequis: Annotated[list[str], Field(description="Tâches dont celle-ci dépend (numéros ou titres) ; liste vide = aucune. Remplace la liste actuelle.")],
        espace: Espace = None,
    ) -> str:
        """Définit les prérequis d'une tâche (« bloquée par ») ; les dépendances circulaires sont refusées."""
        return kb().definir_prerequis(tache, prerequis, espace)

    @tool(write=True)
    def archiver_tache(tache: Tache, espace: Espace = None) -> str:
        """Archive une tâche (réversible avec restaurer_tache). Une tâche récurrente crée alors sa
        prochaine occurrence dans le Backlog."""
        return kb().archiver_tache(tache, espace)

    @tool(write=True)
    def restaurer_tache(tache: Annotated[str, Field(description="Numéro ou titre d'une tâche archivée.")],
                        espace: Espace = None) -> str:
        """Ramène une tâche archivée sur le tableau, dans sa colonne d'origine."""
        return kb().restaurer_tache(tache, espace)

    @tool(write=True, destructive=True)
    def supprimer_tache(tache: Tache, espace: Espace = None,
                        confirmer: Annotated[bool, Field(description="Obligatoire : l'utilisateur a donné son accord.")] = False) -> str:
        """Supprime définitivement une tâche, ses commentaires, sa checklist et ses liens (irréversible)."""
        return kb().supprimer_tache(tache, espace, confirmer)

    @tool(write=True, destructive=True)
    def gerer_categories(action: Annotated[str, Field(description="creer, renommer ou supprimer.")],
                         nom: str, espace: Espace = None, nouveau_nom: str | None = None) -> str:
        """Crée, renomme (les tâches suivent) ou supprime (les tâches perdent leur catégorie) une catégorie."""
        return kb().gerer_categories(action, nom, espace, nouveau_nom)

    @tool(write=True)
    def regler_limite_wip(colonne: Colonne,
                          limite: Annotated[int | None, Field(description="Nombre maximal de tâches ; vide ou 0 = sans limite.", ge=0, le=999)] = None,
                          espace: Espace = None) -> str:
        """Fixe (ou retire) la limite WIP d'une colonne."""
        return kb().regler_limite_wip(colonne, limite, espace)

    @tool(write=True)
    def changer_espace(taches: Annotated[list[str], Field(description="Tâches à basculer (numéros ou titres).")],
                       vers: Annotated[str, Field(description="Espace cible : perso ou pro.")],
                       espace: Annotated[str | None, Field(description="Espace d'origine ; vide = espace par défaut.")] = None) -> str:
        """Bascule des tâches vers l'autre espace. Elles quittent leur pile, et leurs dépendances
        sont supprimées ; une catégorie absente de l'espace cible est retirée."""
        return kb().changer_espace(taches, vers, espace)

    return server


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="mcp_server.py", description="Serveur MCP de MyKaBo (stdio).")
    ap.add_argument("--url", help="Adresse de l'application (défaut : MYKABO_URL, sinon http://127.0.0.1:8000).")
    ap.add_argument("--lecture-seule", action="store_true", help="N'exposer que les outils de consultation.")
    args = ap.parse_args(argv)
    # stdout sert au protocole ; les journaux de requêtes HTTP ne feraient que du bruit sur stderr.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        server = build_server(args.url, args.lecture_seule)
    except ModuleNotFoundError as e:
        raise SystemExit("Le paquet « mcp » manque : lancez avec "
                         "« uv run --with \"mcp>=2.3,<3\" --with httpx mcp_server.py ».") from e
    server.run("stdio")


if __name__ == "__main__":
    main()
