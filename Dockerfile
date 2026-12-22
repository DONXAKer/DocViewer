FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend
WORKDIR /build
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /opt/docviewer
COPY requirements.txt requirements-scanner.txt ./
RUN pip install --no-cache-dir -r requirements-scanner.txt
COPY app app
COPY scanner scanner
COPY migrations migrations
COPY alembic.ini .
COPY examples examples
COPY --from=frontend /build/dist web/dist
EXPOSE 8000
CMD ["sh","-c","alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
