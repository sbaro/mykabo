FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py index.html ./
# Claude (MCP) connector: /mcp endpoint, OAuth, and the assistant's tools
COPY assistant.py mcp_server.py mcp_http.py oauth.py ./

# Data directory for the SQLite DB
RUN mkdir -p /data

ENV DB_PATH=/data/kanban.db

EXPOSE 8000

# /api/version is public and answers 200 as soon as the app is up
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/version', timeout=2).status==200 else 1)"

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
