FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY config ./config
COPY src ./src
COPY ui ./ui
RUN useradd --create-home appuser && mkdir -p artifacts && chown -R appuser /app
USER appuser
EXPOSE 8100
# Set AUDIT_SALT and AUDIT_KEY at run time (or DEMO_MODE=1 for the synthetic demo).
CMD ["python", "-m", "uvicorn", "bookkeeper.api.app:app", "--host", "0.0.0.0", "--port", "8100"]
