FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ledger/ ledger/
USER 10001:10001
EXPOSE 8080 9090
CMD ["uvicorn", "ledger.api:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "128", "--timeout-graceful-shutdown", "20"]
