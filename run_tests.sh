#!/bin/sh

# Backend
.venv/bin/pytest tests/test_backend.py tests/test_mcp.py -v

# Frontend
cd tests && npm test
