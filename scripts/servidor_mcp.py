"""Arranca el servidor MCP desde cualquier carpeta (es lo que se registra en Claude)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor.mcp_servidor import main  # noqa: E402

main()
