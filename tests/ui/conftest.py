"""
Browser (Playwright) tests of the UI.

Each test module gets its own server: a fresh database seeded by `seed.py`, served by
uvicorn on a free port in a subprocess. The browser is Chromium; set
`PLAYWRIGHT_CHROMIUM=/path/to/chromium` to use a specific binary (otherwise Playwright's
own install is used: `playwright install chromium`).

Run:  pytest tests/ui -v          Skip them:  pytest tests -m "not ui"
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.dirname(os.path.abspath(__file__))
USER, PASSWORD = "admin", "changeme"


def pytest_collection_modifyitems(items):
    for item in items:
        if HERE in str(item.fspath):
            item.add_marker(pytest.mark.ui)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    """Base URL of a freshly seeded app; torn down with the module."""
    fd, db = tempfile.mkstemp(suffix="-ui.db")
    os.close(fd)
    os.remove(db)
    env = {**os.environ, "DB_PATH": db, "KANBAN_USER": USER, "KANBAN_PASS": PASSWORD}
    subprocess.run([sys.executable, os.path.join(HERE, "seed.py"), db], check=True, env=env,
                   capture_output=True, cwd=ROOT)
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--log-level", "warning"],
                            env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            with urllib.request.urlopen(url + "/api/version", timeout=1) as r:
                if json.load(r).get("name") == "mykabo":
                    break
        except Exception:
            if proc.poll() is not None:
                raise RuntimeError("server died: " + proc.stderr.read().decode(errors="replace"))
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError("server did not start")
    yield url
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(db + suffix)
        except FileNotFoundError:
            pass


@pytest.fixture(scope="session")
def browser():
    with playwright_api.sync_playwright() as p:
        kw = {}
        exe = os.environ.get("PLAYWRIGHT_CHROMIUM")
        if exe:
            kw["executable_path"] = exe
        try:
            b = p.chromium.launch(**kw)
        except Exception as e:  # no browser binary: skip the UI suite rather than fail it
            pytest.skip(f"Chromium unavailable: {e}")
        yield b
        b.close()


class Pages:
    """One desktop page and lazily created phone / laptop pages on the same server."""

    def __init__(self, browser, url):
        self.browser, self.url, self.errors, self._ctx = browser, url, [], []
        self.desktop = self.new(width=1440, height=900)

    def new(self, *, width, height, mobile=False, locale="fr-FR"):
        kw = {"viewport": {"width": width, "height": height}, "locale": locale}
        if mobile:
            kw.update(is_mobile=True, has_touch=True, device_scale_factor=2)
        ctx = self.browser.new_context(**kw)
        self._ctx.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(self.url)
        page.fill("#l-user", USER)
        page.fill("#l-pass", PASSWORD)
        page.click("#login-screen button")
        page.wait_for_selector(".board .column")
        page.wait_for_timeout(300)
        return page

    def api(self, path):
        return self._ctx[0].request.get(self.url + path).json()

    def tasks(self):
        return self.api("/api/tasks")

    def col_of(self, title):
        return next((c for c, ts in self.tasks().items() for t in ts if t["title"] == title), None)

    def task_id(self, title):
        return next(t["id"] for ts in self.tasks().values() for t in ts if t["title"] == title)

    def close(self):
        for c in self._ctx:
            c.close()


@pytest.fixture(scope="module")
def pages(browser, server):
    p = Pages(browser, server)
    yield p
    errors = list(p.errors)
    p.close()
    assert not errors, "JavaScript errors: " + "; ".join(errors[:5])


@pytest.fixture
def page(pages):
    return pages.desktop
