import re
import secrets
from pathlib import Path

import bcrypt

BACKEND = Path(__file__).resolve().parents[1]
LOCAL = BACKEND / "infrastructure" / "local"


def private_file(path, value):
    if not path.exists():
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(value)
        except FileExistsError:
            pass
    return path.read_text(encoding="utf-8")


def configure():
    target = BACKEND / ".env"
    if not target.is_file():
        raise SystemExit("Create backend/.env before configuring local monitoring")
    LOCAL.mkdir(parents=True, exist_ok=True)
    config = target.read_text(encoding="utf-8")
    entry = re.search(r"(?m)^FLOWENGINE_METRICS_TOKEN=([^\r\n]+)", config)
    if entry:
        token = entry[1].strip("\"'")
    else:
        token = secrets.token_urlsafe(32)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(f"\nFLOWENGINE_METRICS_TOKEN={token}\n")
    existing = private_file(LOCAL / "metrics-token", token + "\n")
    if not secrets.compare_digest(existing.strip(), token):
        raise SystemExit("Metrics token mismatch between backend/.env and the existing operator file")
    operator = private_file(LOCAL / "prometheus-password", secrets.token_urlsafe(24) + "\n").strip()
    grafana = private_file(LOCAL / "grafana-password", secrets.token_urlsafe(24) + "\n").strip()
    hashed = bcrypt.hashpw(operator.encode(), bcrypt.gensalt()).decode()
    private_file(LOCAL / "prometheus-web.yml", f"basic_auth_users:\n  operator: '{hashed}'\n")
    private_file(LOCAL / "grafana.env", f"FLOWENGINE_PROMETHEUS_PASSWORD={operator}\nGF_SECURITY_ADMIN_PASSWORD={grafana}\n")
    print("Local monitoring credentials are configured in backend/infrastructure/local.")


if __name__ == "__main__":
    configure()
