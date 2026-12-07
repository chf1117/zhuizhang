# Ubuntu-friendly image. The VPS timezone may be Asia/Jakarta.
# Log timestamps still come from Asia/Shanghai inside the process.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    TZ=Asia/Jakarta \
    LANG=C.UTF-8

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY altmomentum ./altmomentum
COPY config ./config
COPY docs ./docs
COPY tests/fixtures ./tests/fixtures
COPY README.md .

CMD ["python", "-m", "altmomentum", "paper", "--config", "config/default.yaml"]
