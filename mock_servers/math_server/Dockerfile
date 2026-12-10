FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mock_servers/math_server/ /app/mock_servers/math_server/

EXPOSE 8002

# Serwer udostępniany przez transport Streamable HTTP (endpoint /mcp)
CMD ["python", "-m", "mock_servers.math_server.main", "--port", "8002", "--transport", "streamable-http"]
