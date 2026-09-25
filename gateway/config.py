import yaml
import os
from pydantic import BaseModel
from typing import Dict

# Modele konfiguracji serwerów backendowych MCP
class ServerConfig(BaseModel):
    url: str

class GatewayConfig(BaseModel):
    servers: Dict[str, ServerConfig]

def load_config(config_path: str = "config.yaml") -> GatewayConfig:
    """Wczytuje konfigurację serwerów bramy z pliku YAML lub zmiennej środowiskowej."""
    # Ścieżka może zostać nadpisana przez zmienną środowiskową (używane m.in. w kontenerze Docker)
    config_path = os.getenv("GATEWAY_CONFIG_PATH", config_path)
    if not os.path.exists(config_path):
        return GatewayConfig(servers={})
        
    with open(config_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    
    return GatewayConfig(**data)
