FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PORT=8080
EXPOSE 8080

# Fargate task should run as non-root
RUN useradd --create-home appuser
USER appuser

CMD ["python", "server.py"]
