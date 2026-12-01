"""Refresh and persist the rolling 60-day Asian football results database."""
from pathlib import Path
import sys

# Make the repository root importable when this file is executed by Actions.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bot


def main():
    rows = bot.refresh_asia_results_database()
    print(f"Asia database refresh complete: {len(rows)} completed matches stored.")


if __name__ == "__main__":
    main()
