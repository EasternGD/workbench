FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir 'fastapi>=0.115' 'jinja2>=3' 'uvicorn>=0.30' 'python-multipart>=0.0.9' 'croniter>=3' \
   'markdown-it-py>=3' 'linkify-it-py>=2' 'nh3>=0.2.18'

ENV PYTHONUNBUFFERED=1
WORKDIR /srv
COPY app ./app
CMD ["python", "-m", "app.main"]
