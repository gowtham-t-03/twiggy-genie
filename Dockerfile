FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY data data
ENV PORT=8000 PYTHONUNBUFFERED=1 TWIGGY_DB=/app/state/twiggy.db
RUN mkdir -p /app/state && useradd --create-home twiggy && chown -R twiggy:twiggy /app
USER twiggy
EXPOSE 8000
CMD ["sh","-c","exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
