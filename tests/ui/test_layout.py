"""Header, phone layout and touch support (UX lot A), fluid columns and card cues (lot B)."""
import json

import pytest


class TestDesktop:
    def test_six_columns_fit_without_scrolling(self, page):
        sw, cw = page.evaluate("[document.getElementById('board').scrollWidth, document.getElementById('board').clientWidth]")
        assert sw <= cw and page.is_visible(".col-abandoned .col-header")

    def test_header_fits_and_rare_actions_live_in_the_menu(self, pages):
        laptop = pages.new(width=1024, height=700)
        assert laptop.evaluate("document.querySelector('header').scrollWidth") <= 1024
        assert not laptop.query_selector("#export-btn")
        laptop.click("#more-btn")
        menu = laptop.inner_text("#hdr-menu")
        assert "Exporter" in menu and "Compte" in menu and "Raccourcis" in menu and "Déconnexion" in menu
        laptop.keyboard.press("Escape")
        assert laptop.evaluate("document.getElementById('hdr-menu').hidden")

    def test_date_sits_in_the_filter_bar(self, page):
        assert page.is_visible("#today") and len(page.inner_text("#today")) > 8

    def test_card_cues(self, page):
        # no "Normale" pill, waiting-on-prerequisite sticker, due soon, overdue
        assert page.evaluate("[...document.querySelectorAll('.card .tag')].every(t=>t.textContent.trim()!=='Normale')")
        assert page.query_selector(".card .priority-high") and page.query_selector(".card .priority-low")
        assert "Attend : Acheter la peinture" in page.inner_text(".card:has-text('Peindre le salon') .dep-sticker")
        assert page.evaluate("getComputedStyle(document.querySelector('.card.dep-locked')).opacity") == "1"
        assert "Dans 2 jours" in page.inner_text(".card:has-text('RDV dentiste') .due-date")
        assert "⚠️" in page.inner_text(".card:has-text('Renouveler') .due-date")

    def test_mouse_keeps_hover_and_double_click(self, page):
        assert page.evaluate("getComputedStyle(document.querySelector('.card-actions')).opacity") == "0.3"
        assert not page.is_visible(".card .touch-only")
        page.click(".card:has-text('Vidange') .card-title")
        assert not page.evaluate("document.getElementById('overlay').classList.contains('open')")
        page.dblclick(".card:has-text('Vidange')")
        page.wait_for_selector("#overlay.open")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

    def test_due_quick_filters(self, page):
        page.click("#filter-toggle-btn")
        page.click("#filter-due-group .filter-chip:has-text('En retard')")
        page.wait_for_timeout(200)
        assert page.inner_text("#filter-matches").startswith("1") and page.inner_text("#filter-toggle-badge") == "1"
        page.click("#filter-due-group .filter-chip:has-text('Cette semaine')")
        page.wait_for_timeout(200)
        assert page.inner_text("#filter-toggle-badge") == "1"          # single choice
        page.click("#filter-clear-btn")
        page.wait_for_timeout(200)
        assert page.evaluate("activeFilters.due===null")
        page.click("#filter-toggle-btn")

    def test_help_button_and_empty_workspace(self, page):
        page.click(".help-btn")
        assert page.evaluate("document.getElementById('kbd-overlay').classList.contains('open')")
        page.keyboard.press("Escape")
        page.click("#ws-pro")
        page.wait_for_timeout(500)
        assert page.is_visible("#board-empty") and "Pro est vide" in page.inner_text("#board-empty-title")
        page.click("#ws-perso")
        page.wait_for_timeout(500)
        assert not page.is_visible("#board-empty")


@pytest.fixture(scope="module")
def phone(pages):
    return pages.new(width=390, height=844, mobile=True)


class TestPhone:
    def test_no_horizontal_overflow(self, phone):
        assert phone.evaluate("document.documentElement.scrollWidth") <= 390
        assert phone.is_visible("#col-nav")
        assert abs(phone.evaluate("document.querySelector('.column').getBoundingClientRect().width") - 366) < 3

    def test_touch_actions_and_single_tap(self, phone):
        assert phone.evaluate("getComputedStyle(document.querySelector('.card-actions')).opacity") == "1"
        assert phone.is_visible(".card .touch-only")
        phone.tap(".card:has-text('Acheter la peinture') .card-title")
        phone.wait_for_timeout(400)
        assert phone.evaluate("document.getElementById('overlay').classList.contains('open')")
        r = json.loads(phone.evaluate("JSON.stringify(document.querySelector('#overlay .modal').getBoundingClientRect())"))
        assert r["x"] == 0 and r["width"] == 390 and r["y"] == 0          # full-screen sheet, on screen
        foot = json.loads(phone.evaluate("JSON.stringify(document.querySelector('.sheet-foot').getBoundingClientRect())"))
        assert 0 < foot["top"] and foot["bottom"] <= 844
        phone.keyboard.press("Escape")
        phone.wait_for_timeout(300)

    def test_column_strip_and_move_action(self, phone, pages):
        cur = pages.col_of("Écrire la doc")
        target = "todo" if cur != "todo" else "inprogress"
        phone.tap(f"#col-nav button[data-col={cur}]")
        phone.wait_for_timeout(900)
        assert phone.evaluate("document.querySelector('#col-nav button.active')?.dataset.col") == cur
        phone.tap(f".col-{cur} .card:has-text('Écrire la doc') .touch-only")
        phone.wait_for_timeout(300)
        assert phone.is_visible("#bulk-overlay.open") and "Écrire la doc" in phone.inner_text("#bulk-subtitle")
        phone.select_option("#bulk-col", target)
        phone.click("text=Appliquer")
        phone.wait_for_timeout(800)
        assert pages.col_of("Écrire la doc") == target
        assert phone.evaluate("selectMode") is False and phone.evaluate("selectedIds.size") == 0

    def test_menu_holds_every_action(self, phone):
        phone.tap("#more-btn")
        phone.wait_for_timeout(300)
        menu = phone.inner_text("#hdr-menu")
        assert all(w in menu for w in ["Sélectionner", "Catégories", "Archives", "Exporter", "Compte", "Déconnexion"])
        assert phone.evaluate("document.getElementById('hdr-menu').getBoundingClientRect().right") <= 390
        phone.tap("#hdr-menu button:has-text('Catégories')")
        phone.wait_for_timeout(400)
        assert phone.evaluate("document.getElementById('categories-panel').classList.contains('open')")
        phone.keyboard.press("Escape")
