"""Seeds a demo board into a fresh database (run as a script: `python tests/ui/seed.py <db>`).

Dates are relative to today, so the "overdue" / "due soon" cues always show.
Used by the UI tests; handy too for a manual look at the app.
"""
import os
import sys
from datetime import date, timedelta

db = sys.argv[1]
os.environ["DB_PATH"] = db
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import main  # noqa: E402  (reads DB_PATH at import)
from main import (CategoryCreate, ChecklistItemCreate, ChecklistItemUpdate, CommentCreate,  # noqa: E402
                  DependencyUpdate, StackCreate, TaskCreate, WipLimitUpdate)

S = "seed"
d = lambda n: (date.today() + timedelta(days=n)).isoformat()  # noqa: E731

for name in ["Maison", "Admin", "Santé", "Projet perso"]:
    main.create_category(CategoryCreate(name=name), S)


def task(title, **kw):
    return main.create_task(TaskCreate(title=title, **kw), S)["id"]


ids = [
    task("Renouveler le passeport", category="Admin", priority="high", due_date=d(-5),
         description="Prendre RDV en mairie."),
    task("Peindre le salon", category="Maison", due_date=d(10)),
    task("Acheter la peinture", category="Maison"),
    task("Vidange voiture", category="Maison", priority="low", due_date=d(36), recurrence="yearly"),
    task("Déclaration impôts", category="Admin", priority="high", due_date=d(160), snooze_until=d(110)),
    task("RDV dentiste", category="Santé", column="todo", due_date=d(2)),
    task("Préparer la démo", category="Projet perso", priority="high", column="inprogress", due_date=d(5)),
    task("Écrire la doc", category="Projet perso", column="inprogress"),
    task("Appeler le plombier", category="Maison", column="blocked", priority="high"),
    task("Trier les photos", column="done"),
    task("Vieux projet", column="abandoned"),
]
for i in range(12, 30):
    ids.append(task(f"Tâche backlog n°{i}", priority=["low", "normal", "high"][i % 3],
                    category=["Maison", "Admin", "", ""][i % 4]))

main.set_dependencies(ids[1], DependencyUpdate(depends_on=[ids[2]]), S)
main.create_stack(StackCreate(task_ids=[ids[13], ids[14], ids[15]]), S)
for text in ["Protéger le sol", "Première couche", "Seconde couche"]:
    main.add_checklist_item(ids[1], ChecklistItemCreate(text=text), S)
main.update_checklist_item(ids[1], 1, ChecklistItemUpdate(checked=1), S)
main.add_comment(ids[8], CommentCreate(content="🚧 [BLOQUÉ le 01/12/2026 09:00:00] — Cause : attente de devis"), S)
main.set_wip_limit("inprogress", WipLimitUpdate(max_tasks=2), S)
print(f"seeded {len(ids)} tasks into {db}")
