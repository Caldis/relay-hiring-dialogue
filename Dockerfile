FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
COPY requirements.txt ./
RUN python -m pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
COPY app/ app/
COPY fixtures/policies.csv fixtures/
COPY openapi.json ./

FROM base AS tests
COPY tests/ tests/
COPY fixtures/*.jsonl fixtures/
COPY scripts/ scripts/
USER 10001:10001
CMD ["sh", "-ec", "python -m unittest discover -v && python scripts/evaluate.py"]

FROM base AS runtime
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
