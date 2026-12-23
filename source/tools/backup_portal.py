"""Create a consistent live SQLite backup using Python's SQLite backup API."""
from datetime import datetime
from pathlib import Path
import os
import shutil
import sqlite3

root = Path(__file__).resolve().parents[1]
data = Path(os.environ.get("PORTAL_DATA_DIR", str(root / "data"))).resolve()
source_path = data / "portal.sqlite3"
backup_dir = data / "backups"
backup_dir.mkdir(parents=True, exist_ok=True)
if not source_path.exists():
    raise SystemExit("No portal database exists yet.")
target_path = backup_dir / ("portal-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".sqlite3")
with sqlite3.connect(source_path) as source, sqlite3.connect(target_path) as target:
    source.backup(target)
secret = data / "secret_key.txt"
if secret.exists():
    shutil.copy2(secret, target_path.with_suffix(".secret_key.txt"))
print("Created consistent backup:", target_path)
