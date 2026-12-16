FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app/ /app/app/
ENV LV_BIND=0.0.0.0 \
    LV_PORT=8765 \
    LV_SSH_DIR=/ssh \
    LV_GCP_ADC=/gcloud/adc.json \
    PYTHONUNBUFFERED=1
EXPOSE 8765
CMD ["python3", "/app/app/server.py"]
