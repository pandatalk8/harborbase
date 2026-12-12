FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends docker.io && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY server server
COPY web web
CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "5680", "--no-access-log"]
