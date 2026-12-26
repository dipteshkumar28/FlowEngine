FROM scratch AS python_wheels

FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d AS runtime
WORKDIR /app
COPY requirements.txt .
# A named build context can supply wheels where the builder cannot reach PyPI.
RUN --mount=from=python_wheels,target=/wheels \
    --mount=type=cache,target=/root/.cache/pip \
    if [ -n "$(ls -A /wheels)" ]; then \
        pip install --no-index --find-links=/wheels -r requirements.txt; \
    else \
        pip install --retries 8 -r requirements.txt; \
    fi
COPY app app
COPY alembic alembic
COPY alembic.ini .
EXPOSE 8100
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100", "--no-access-log"]

FROM runtime AS production
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health/ready', timeout=4)"]

FROM runtime AS development
