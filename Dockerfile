# Stage 1: Build the React frontend
FROM node:22-bookworm-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build


# Stage 2: Install Better Auth Node server dependencies
FROM node:22-bookworm-slim AS auth-builder

WORKDIR /auth-server
COPY auth-server/package.json ./
RUN npm install --omit=dev
COPY auth-server/auth.ts auth-server/loadEnv.ts auth-server/server.ts ./


# Stage 3: Python FastAPI + Email Agent + Node Better Auth runtime
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/app/data/email_agent.db \
    PORT=8000

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --from=auth-builder /usr/local/bin/node /usr/local/bin/node
COPY --from=auth-builder /auth-server ./auth-server/
COPY agent/ ./agent/
COPY database/__init__.py database/db.py database/models.py database/schema.sql database/schema_postgres.sql ./database/
COPY doc/ ./doc/
COPY frontend/email_templates/ ./frontend/email_templates/
COPY --from=frontend-builder /frontend/dist ./frontend/dist/

# Persistent SQLite fallback mount & pre-built ChromaDB skills index
RUN mkdir -p /app/data \
    && python -c "import sys; sys.path.insert(0, 'agent'); from rag import ensure_skills_indexed; print(ensure_skills_indexed())"

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8000\")}/api/health', timeout=3)" || exit 1

CMD ["sh", "-c", "python agent/main.py serve --host 0.0.0.0 --port ${PORT:-8000}"]
