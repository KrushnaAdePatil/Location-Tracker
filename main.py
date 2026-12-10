"""Root entry point for running Location Tracker CLI or web dashboard."""

from pathlib import Path
import sys

# Ensure src/ is importable when executed directly via `python main.py`
SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from location_tracker.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
