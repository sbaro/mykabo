"""The task sheet: tabs, autosave, column change through the block flow, prerequisites, creation."""


def test_edit_mode_layout(page, pages):
    page.dblclick(".card:has-text('Peindre le salon')")
    page.wait_for_selector("#overlay.open")
    page.wait_for_timeout(300)
    assert page.is_visible("#sheet-tabs") and page.is_visible("#btn-close") and not page.is_visible("#btn-create")
    assert page.inner_text("#tab-n-checklist") == "1/3" and page.inner_text("#tab-n-deps") == "1"
    assert page.evaluate("document.querySelector('.sheet-foot').getBoundingClientRect().bottom<=innerHeight")


def test_fields_save_themselves(page, pages):
    pid = pages.task_id("Peindre le salon")
    page.fill("#f-title", "Peindre le salon et le couloir")
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)
    assert pages.api(f"/api/tasks/{pid}")["title"] == "Peindre le salon et le couloir"
    assert "Enregistré" in page.inner_text("#save-state")
    page.select_option("#f-priority", "high")
    page.wait_for_timeout(500)
    assert pages.api(f"/api/tasks/{pid}")["priority"] == "high"
    page.click("#f-due ~ .chip-btn.clear")
    page.wait_for_timeout(500)
    assert pages.api(f"/api/tasks/{pid}")["due_date"] is None
    page.click("#f-due ~ .chip-btn:has-text('Demain')")
    page.wait_for_timeout(500)
    assert pages.api(f"/api/tasks/{pid}")["due_date"] is not None
    page.select_option("#f-recurrence", "weekly")
    page.wait_for_timeout(400)
    page.select_option("#f-recurrence", "")
    page.wait_for_timeout(500)
    assert pages.api(f"/api/tasks/{pid}")["recurrence"] is None
    page.fill("#f-title", "   ")
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    assert page.input_value("#f-title") == "Peindre le salon et le couloir"   # empty title refused, value restored


def test_column_change_uses_the_block_flow(page, pages):
    pid = pages.task_id("Peindre le salon et le couloir")
    page.select_option("#f-col", "blocked")
    page.wait_for_selector("#block-overlay.open")
    assert page.evaluate("document.getElementById('overlay').classList.contains('open')")
    page.click("#block-overlay button:has-text('Annuler')")
    page.wait_for_timeout(700)
    assert page.input_value("#f-col") == "backlog" and pages.api(f"/api/tasks/{pid}")["column"] == "backlog"
    page.select_option("#f-col", "blocked")
    page.wait_for_selector("#block-overlay.open")
    page.fill("#block-reason", "attente peinture")
    page.click("#block-overlay button:has-text('Confirmer')")
    page.wait_for_timeout(700)
    assert pages.api(f"/api/tasks/{pid}")["column"] == "blocked" and page.inner_text("#tab-n-comments") == "2"
    page.select_option("#f-col", "inprogress")
    page.wait_for_timeout(800)
    assert page.inner_text("#tab-n-comments") == "3"
    comments = [c["content"] for c in pages.api(f"/api/tasks/{pid}")["comments"]]
    assert comments[-2].startswith("🚧 [BLOQUÉ le ") and comments[-1].startswith("✅ [DÉBLOQUÉ le ")


def test_prerequisites_save_at_once_and_refuse_cycles(page, pages):
    pid, aid = pages.task_id("Peindre le salon et le couloir"), pages.task_id("Acheter la peinture")
    page.click("#sheet-tabs [data-tab=deps]")
    page.wait_for_timeout(200)
    page.click("#dep-selected .dep-chip button")
    page.wait_for_timeout(600)
    assert pages.api(f"/api/tasks/{pid}")["depends_on"] == [] and page.inner_text("#tab-n-deps") == ""
    page.select_option("#dep-add-select", str(aid))
    page.wait_for_timeout(600)
    assert [x["id"] for x in pages.api(f"/api/tasks/{pid}")["depends_on"]] == [aid]
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    page.dblclick(".card:has-text('Acheter la peinture')")
    page.wait_for_selector("#overlay.open")
    page.wait_for_timeout(300)
    page.click("#sheet-tabs [data-tab=deps]")
    page.select_option("#dep-add-select", str(pid))
    page.wait_for_timeout(800)
    assert pages.api(f"/api/tasks/{aid}")["depends_on"] == [] and page.evaluate("editDeps.length") == 0
    assert "Non enregistré" in page.inner_text("#save-state")


def test_escape_saves_the_field_being_edited(page, pages):
    aid = pages.task_id("Acheter la peinture")
    page.click("#sheet-tabs [data-tab=details]")
    page.fill("#f-title", "Acheter la peinture blanche")
    page.keyboard.press("Escape")
    page.wait_for_timeout(700)
    assert pages.api(f"/api/tasks/{aid}")["title"] == "Acheter la peinture blanche"


def test_create_mode(page, pages):
    page.click(".add-task-btn")
    page.wait_for_timeout(300)
    assert not page.is_visible("#sheet-tabs") and page.is_visible("#btn-create") and not page.is_visible("#btn-close")
    page.fill("#f-title", "Nouvelle via fiche")
    page.click("#btn-create")
    page.wait_for_timeout(700)
    assert pages.col_of("Nouvelle via fiche") == "backlog"
    assert not page.evaluate("document.getElementById('overlay').classList.contains('open')")
