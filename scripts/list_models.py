"""Print live model IDs without exposing provider credentials."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from services.model_discovery import main

if __name__ == "__main__":
    raise SystemExit(main())
