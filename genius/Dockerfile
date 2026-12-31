# The service. It holds the keys, so it carries almost nothing else.
FROM python:3.14-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "cryptography>=50" "python-dateutil>=2.9" "graphql-core>=3.2.15,<3.3" "h11>=0.16,<1" "wsproto>=1.3.2,<2"
COPY genius /app/genius
COPY connectors /connectors
WORKDIR /app
CMD ["python3", "-u", "-m", "genius"]
