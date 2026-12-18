"""Generate local credentials without embedding them in the image or Compose file."""
import hashlib
import json
import secrets
from pathlib import Path

root = Path(".local")
root.mkdir(mode=0o700, exist_ok=False)
db_key = secrets.token_hex(32)
(root / "database.env").write_text(
    f"POSTGRES_PASSWORD={secrets.token_hex(32)}\nLEDGER_PASSWORD={db_key}\n"
)
(root / "api.env").write_text(f"DATABASE_URL=postgresql://meter:{db_key}@db:5432/cost\n")
tokens = {scope: secrets.token_hex(32) for scope in ["meter", "finance", "reader"]}
(root / "tokens.json").write_text(json.dumps(tokens))
keys = {hashlib.sha256(value.encode()).hexdigest(): role for role, value in tokens.items()}
(root / "keys.json").write_text(json.dumps({"tenants": [
    {"name": "demo", "daily_budget": 1_000_000_000, "tolerance": 100, "keys": keys}
]}))
# The non-root container sees this single file. The parent directory stays private.
(root / "keys.json").chmod(0o644)
for file in ["api.env", "database.env", "tokens.json"]:
    (root / file).chmod(0o600)
