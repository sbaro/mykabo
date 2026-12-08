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

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
