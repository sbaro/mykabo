"""Confirmations, undo toasts, selection, keyboard and screen-reader support, theme, archive drawer."""
import pytest


@pytest.fixture(scope="module")
def dialogs(pages):
    """Collects native dialogs: none is expected since window.confirm is gone."""
    seen = []
    pages.desktop.on("dialog", lambda d: (seen.append(d.message), d.dismiss()))
    return seen


class TestConfirmAndUndo:
    def test_in_app_confirmation(self, page, pages, dialogs):
        page.dblclick(".card:has-text('Vidange voiture')")
        page.wait_for_selector("#overlay.open")
        page.wait_for_timeout(300)
        page.click("#btn-delete")
        page.wait_for_selector("#confirm-overlay.open")
        assert "Vidange voiture" in page.inner_text("#confirm-title")
        assert page.evaluate("document.getElementById('confirm-yes').classList.contains('btn-danger')")
        assert page.evaluate("document.activeElement.id") == "confirm-no"
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        assert not page.evaluate("document.getElementById('confirm-overlay').classList.contains('open')")
        assert page.evaluate("document.getElementById('overlay').classList.contains('open')")
        assert pages.col_of("Vidange voiture") == "backlog"
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert not dialogs

    def test_archive_has_undo_instead_of_a_question(self, page, pages):
        page.hover(".card:has-text('Trier les photos')")
        page.click(".card:has-text('Trier les photos') button[title='Archiver']")
        page.wait_for_timeout(700)
        assert pages.col_of("Trier les photos") is None and page.is_visible(".toast button:has-text('Annuler')")
        page.click(".toast button:has-text('Annuler')")
        page.wait_for_timeout(800)
        assert pages.col_of("Trier les photos") == "done"

    def test_promotion_has_undo(self, page, pages):
        page.hover(".card:has-text('RDV dentiste')")
        page.click(".card:has-text('RDV dentiste') button[title='→ In Progress']")
        page.wait_for_timeout(700)
        assert pages.col_of("RDV dentiste") == "inprogress"
        page.click(".toast button:has-text('Annuler')")
        page.wait_for_timeout(800)
        assert pages.col_of("RDV dentiste") == "todo"

    def test_bulk_archive_confirms_then_undoes(self, page, pages):
        page.click(".col-done .archive-all-btn")
        page.wait_for_selector("#confirm-overlay.open")
        assert "1 tâche de Done" in page.inner_text("#confirm-title")
        page.keyboard.press("Enter")
        page.wait_for_timeout(800)
        assert pages.col_of("Trier les photos") is None
        page.click(".toast button:has-text('Annuler')")
        page.wait_for_timeout(800)
        assert pages.col_of("Trier les photos") == "done"


class TestSelection:
    def test_column_select_all_and_ranges(self, page):
        page.evaluate("toggleSelectMode()")
        page.wait_for_timeout(300)
        assert page.is_visible(".col-backlog .col-select-all")
        page.click(".col-backlog .col-select-all")
        page.wait_for_timeout(300)
        n = page.evaluate("selectedIds.size")
        assert n >= 20 and page.inner_text("#sel-count") == str(n)
        assert page.inner_text(".col-backlog .col-select-all") == "Aucune"
        page.click(".col-backlog .col-select-all")
        page.wait_for_timeout(300)
        assert page.evaluate("selectedIds.size") == 0
        page.click(".card:has-text('n°12')")
        page.click(".card:has-text('n°17')", modifiers=["Shift"])
        page.wait_for_timeout(300)
        assert page.evaluate("selectedIds.size") >= 3
        assert page.evaluate("parseInt(getComputedStyle(document.getElementById('board')).paddingBottom)") >= 100
        page.evaluate("cancelSelectMode()")
        page.wait_for_timeout(300)


class TestAccessibility:
    def test_cards_and_dialogs(self, page):
        assert page.evaluate("document.querySelector('.card').tabIndex") == 0
        assert page.evaluate("[...document.querySelectorAll('.card-actions button')].every(b=>b.tabIndex===-1)")
        assert page.evaluate("[...document.querySelectorAll('button[title]')].every(b=>b.getAttribute('aria-label'))")
        page.focus(".card:has-text('Acheter la peinture')")
        page.keyboard.press("Enter")
        page.wait_for_selector("#overlay.open")
        page.wait_for_timeout(300)
        assert page.evaluate("const m=document.getElementById('sheet');m.getAttribute('role')==='dialog'&&m.getAttribute('aria-modal')==='true'&&!!m.getAttribute('aria-labelledby')")
        assert page.evaluate("document.getElementById('overlay').contains(document.activeElement)")
        for _ in range(40):
            page.keyboard.press("Tab")
        assert page.evaluate("document.getElementById('overlay').contains(document.activeElement)")
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        assert page.evaluate("document.activeElement.classList.contains('card')&&document.activeElement.textContent.includes('Acheter')")
        assert page.evaluate("document.getElementById('toasts').getAttribute('aria-live')") == "polite"


class TestTheme:
    def test_dark_theme(self, page):
        light = page.evaluate("getComputedStyle(document.body).backgroundColor")
        page.evaluate("cycleTheme();cycleTheme()")   # auto → light → dark
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert page.evaluate("getComputedStyle(document.body).backgroundColor") != light
        assert page.evaluate("getComputedStyle(document.body).color") == "rgb(244, 244, 245)"
        assert page.evaluate("getComputedStyle(document.querySelector('.card-title')).color") == "rgb(24, 24, 27)"
        assert page.evaluate("getComputedStyle(document.querySelector('.col-backlog .col-header')).backgroundColor") == "rgb(63, 63, 70)"
        page.reload()
        page.wait_for_selector(".board .column")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        page.evaluate("cycleTheme()")
        assert page.evaluate("!document.documentElement.dataset.theme")


class TestArchiveDrawer:
    def test_pages_of_fifty(self, page, pages):
        ids = [pages._ctx[0].request.post(pages.url + "/api/tasks", data={"title": f"Archivée {i:02d}", "column": "done"}).json()["id"] for i in range(55)]
        for i in ids:
            pages._ctx[0].request.post(pages.url + f"/api/tasks/{i}/archive")
        page.click("#archive-btn")
        page.wait_for_selector(".archive-more")
        assert page.inner_text(".archive-more").startswith("50 sur 55")
        page.click(".archive-more button")
        page.wait_for_timeout(600)
        assert page.inner_text(".archive-more").startswith("55 sur 55") and not page.query_selector(".archive-more button")
        page.keyboard.press("Escape")
