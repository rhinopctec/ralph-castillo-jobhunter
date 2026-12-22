FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --no-create-home jobhunter
COPY app ./app
COPY candidate/facts.json ./candidate/facts.json
# Readable even when the files were downloaded with strict permissions
RUN chmod -R a+rX app candidate
USER jobhunter
EXPOSE 8080
CMD ["sh", "-c", "python -c 'from app.db import ensure_schema; ensure_schema()' && exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers --forwarded-allow-ips=* --no-server-header"]
