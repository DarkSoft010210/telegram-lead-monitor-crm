FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config/ config/
COPY docs/sample.json docs/sample.json
COPY scripts/ scripts/

CMD ["python", "scripts/review_demo.py"]
