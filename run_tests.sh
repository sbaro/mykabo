#!/bin/sh
set -e

# Backend (FastAPI + SQLite)
.venv/bin/pytest tests/test_backend.py tests/test_mcp.py -v

# Browser tests (Playwright + Chromium): skipped automatically if playwright is missing.
# Point PLAYWRIGHT_CHROMIUM at a binary to use it instead of Playwright's own.
.venv/bin/pytest tests/ui -v

# Frontend unit tests (Jest)
cd tests && npm test
