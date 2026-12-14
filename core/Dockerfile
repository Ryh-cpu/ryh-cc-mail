FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Schrift mit vietnamesischen Zeichen für Vertrags-PDFs (reportlab)
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
RUN useradd -r -u 10001 ccm
WORKDIR /app
COPY requirements.txt requirements-test.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-test.txt
COPY ccm ./ccm
COPY sql ./sql
COPY tests ./tests
USER ccm
# API: uvicorn ccm.app:app; Worker: python -m ccm.worker (in compose festgelegt)
CMD ["uvicorn", "ccm.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "3", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
