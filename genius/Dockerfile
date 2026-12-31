# The service. It holds the keys, so it carries almost nothing else.
FROM python:3.14-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.10.11 \
    && uv sync --locked --no-dev --no-install-project --no-cache --no-python-downloads \
    && pip uninstall -y uv
ENV PATH=/app/.venv/bin:$PATH
COPY genius /app/genius
COPY connectors /connectors
CMD ["python3", "-u", "-m", "genius"]
