FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data TZ=Europe/Amsterdam
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -r -u 1000 app && mkdir -p /data && chown app /data

COPY . .
USER app
VOLUME /data
EXPOSE 8000

CMD ["gunicorn", "-b", "0.0.0.0:8000", "-w", "2", "--threads", "4", "--preload", "--access-logfile", "-", "app:app"]
