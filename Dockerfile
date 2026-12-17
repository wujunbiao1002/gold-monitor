FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY LICENSE ./
COPY app/ ./app/

VOLUME ["/app/data", "/app/logs"]

CMD ["python", "-m", "app.main"]
