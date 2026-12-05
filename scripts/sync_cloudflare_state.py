#!/usr/bin/env python3
"""Entry point that works when executed directly from the repository root."""
from pathlib import Path
import sys

# Python puts scripts/ (not the repository root) on sys.path when this file
# is invoked as `python scripts/sync_cloudflare_state.py`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from cloudflare_state import main

if __name__ == "__main__":
    main()
