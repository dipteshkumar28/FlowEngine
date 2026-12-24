FROM scratch AS python_wheels

FROM python:3.11-slim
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
