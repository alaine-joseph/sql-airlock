"""Copy the package into docs/, so the pages run the real code. A test fails if a copy is out of date."""
import shutil
from pathlib import Path

ROOT = Path(__file__).parent
FILES = ["__init__.py", "policy.py", "worlds.py", "compare.py", "contract.py", "cost.py", "intent.py", "gate.py"]

if __name__ == "__main__":
    for name in FILES:
        shutil.copy(ROOT / "airlock" / name, ROOT / "docs/airlock" / name)
