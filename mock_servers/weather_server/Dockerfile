FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mock_servers/weather_server/ /app/mock_servers/weather_server/

EXPOSE 8001

# Serwer udostępniany przez starszy transport HTTP+SSE (endpoint /sse)
CMD ["python", "-m", "mock_servers.weather_server.main", "--port", "8001", "--transport", "sse"]
