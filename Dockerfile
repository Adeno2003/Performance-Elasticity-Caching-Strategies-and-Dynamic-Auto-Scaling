FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./
USER 65532:65532
EXPOSE 8080
CMD ["gunicorn","--bind=0.0.0.0:8080","--workers=1","--threads=8","--timeout=30","--worker-tmp-dir=/tmp","server:app"]
