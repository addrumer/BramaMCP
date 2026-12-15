FROM python:3.11-slim

WORKDIR /app

# Kopiujemy wymagania
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Kopiujemy kod bramy
COPY gateway/ /app/gateway/

# Serwery uruchamiane przez bramę w trybie stdio (procesy potomne) muszą być w jej obrazie
COPY mock_servers/math_server/ /app/mock_servers/math_server/
COPY mock_servers/legacy_server/ /app/mock_servers/legacy_server/

# Kopiujemy konfigurację (może być nadpisana przez wolumen lub docker-compose)
COPY config-docker.yaml /app/config.yaml

ENV GATEWAY_CONFIG_PATH=/app/config.yaml
EXPOSE 8000

CMD ["python", "-m", "gateway.main"]
