FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY repomap_server.py .

ENV REPOMAP_REPO_ROOT=/repo
ENV REPOMAP_CACHE_DIR=/cache

ENTRYPOINT ["python3", "repomap_server.py"]
