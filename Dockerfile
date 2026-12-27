# Stage 1: Build the React frontend bundle
FROM node:20-alpine AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./

ARG VITE_API_BASE_URL=/api/v1
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
RUN npm run build

# Stage 2: Unified FastAPI backend + static SPA runtime
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    FRONTEND_DIST_DIR=/app/frontend/dist

WORKDIR /app

# Install system dependencies (curl is required for Docker healthcheck)
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        gcc \
        libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-only PyTorch first so sentence-transformers does not pull CUDA libraries,
# then install the unified backend Python requirements.
COPY central_server/requirements.txt ./central_server/requirements.txt
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
    && pip install --no-cache-dir -r ./central_server/requirements.txt

# Copy backend code and built React frontend bundle
COPY central_server ./central_server
COPY --from=frontend-builder /frontend/dist ./frontend/dist

# Run as a non-root user
RUN adduser --disabled-password --gecos '' --shell /bin/bash lifelog \
    && chown -R lifelog:lifelog /app
USER lifelog

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=5 \
    CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "central_server.api_service.main:app", "--host", "0.0.0.0", "--port", "8000"]
