FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer \
    libreoffice-core \
    fonts-noto-cjk \
    fonts-wqy-zenhei \
    fonts-wqy-microhei \
    python3 \
    python3-pip \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*

RUN pip3 install --no-cache-dir --break-system-packages \
    "sqlalchemy>=2.0" \
    "psycopg[binary]>=3.2" \
    "docxtpl>=0.18" \
    "pypdf>=4.0" \
    "python-dotenv>=1.0" \
    "python-docx>=1.1"

WORKDIR /app
RUN mkdir -p /reports

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    REPORT_OUTPUT_DIR=/reports

CMD ["python3", "-m", "app.workers.report_worker"]
