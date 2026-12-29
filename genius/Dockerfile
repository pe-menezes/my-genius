# The service. It holds the keys, so it carries almost nothing else.
FROM python:3.14-slim
RUN pip install --no-cache-dir "cryptography>=50"
COPY genius /app/genius
COPY connectors /connectors
WORKDIR /app
CMD ["python3", "-u", "-m", "genius"]
