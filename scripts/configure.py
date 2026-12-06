"""Configure self-hosted services, preserving existing Telegram/BBB secrets."""

import argparse
import getpass
import json
import os
import secrets
from pathlib import Path

from dotenv import dotenv_values


def main():
    path = Path(__file__).resolve().parents[1] / ".env"
    parser = argparse.ArgumentParser(description="Configure local Vexa recording capacity")
    parser.add_argument(
        "--workers", type=int, choices=range(1, 9), help="Number of isolated Vexa instances (1-8)"
    )
    args = parser.parse_args()
    values = dict(dotenv_values(path.with_name(".env.example")))
    existing = dotenv_values(path) if path.exists() else {}
    values.update({k: v for k, v in existing.items() if not k.startswith("RECALL_")})
    if not values.get("TELEGRAM_BOT_TOKEN"):
        values["TELEGRAM_BOT_TOKEN"] = getpass.getpass("Telegram BotFather token: ").strip()
    if not values.get("TELEGRAM_ALLOWED_USER_IDS"):
        values["TELEGRAM_ALLOWED_USER_IDS"] = input("Дозволені Telegram user IDs через кому: ").strip()
    if not values.get("SCHEDULE_API_BASE"):
        values["SCHEDULE_API_BASE"] = input("Student Schedule API base URL: ").strip()
    if not values.get("SCHEDULE_ORIGIN"):
        values["SCHEDULE_ORIGIN"] = input("Student Schedule site origin: ").strip()
    for key in (
        "VEXA_WORKER_TOKEN",
        "VEXA_ADMIN_TOKEN",
        "VEXA_INTERNAL_SECRET",
        "VEXA_DB_PASSWORD",
        "VEXA_STORAGE_PASSWORD",
    ):
        if not values.get(key):
            values[key] = secrets.token_hex(32)
    values["VEXA_WORKER_URL"] = values.get("VEXA_WORKER_URL") or "http://vexa:8095"
    count = args.workers or int(values.get("VEXA_WORKER_COUNT") or "1")
    if not 1 <= count <= 8:
        raise SystemExit("VEXA_WORKER_COUNT must be between 1 and 8")
    values["VEXA_WORKER_COUNT"] = str(count)
    values["COMPOSE_FILE"] = "compose.yaml:compose.workers.yaml"
    urls = [values["VEXA_WORKER_URL"]] + [f"http://vexa-{i}:8095" for i in range(2, count + 1)]
    values["VEXA_WORKER_URLS"] = ",".join(urls)
    if args.workers is not None:
        values["MAX_ACTIVE_JOBS"] = str(count)
        values["MAX_USER_JOBS"] = str(count)
    else:
        values.setdefault("MAX_ACTIVE_JOBS", str(count))
        values.setdefault("MAX_USER_JOBS", str(count))

    # JSON is valid YAML. Generate only the additional isolated workers; keep the
    # existing primary's database, API key, recordings and service address intact.
    services = {"bot": {"depends_on": {}}}
    volumes = {}
    if count > 1:
        services["vexa-db-init"] = {
            "image": (
                "postgres:17-alpine@sha256:18cfe3ef5e6815560c98237d6216d1e5119702fb0f3894c8785dd58b8bbe5d73"
            ),
            "restart": "no",
            "environment": {
                "PGHOST": "vexa-db",
                "PGUSER": "vexa",
                "PGDATABASE": "vexa",
                "PGPASSWORD": "${VEXA_DB_PASSWORD}",
                "VEXA_WORKER_COUNT": str(count),
            },
            "volumes": ["./scripts/init_vexa_databases.sh:/init.sh:ro"],
            "entrypoint": ["/bin/sh", "/init.sh"],
            "depends_on": {"vexa-db": {"condition": "service_healthy"}},
        }
    for i in range(2, count + 1):
        name = f"vexa-{i}"
        services[name] = {
            "extends": {"file": "compose.yaml", "service": "vexa"},
            "environment": {"DB_NAME": f"vexa_{i}", "MINIO_BUCKET": name},
            "volumes": [f"vexa_{i}_recordings:/recordings", f"vexa_{i}_redis:/var/lib/redis"],
            "depends_on": {"vexa-db-init": {"condition": "service_completed_successfully"}},
        }
        services["bot"]["depends_on"][name] = {"condition": "service_healthy"}
        volumes[f"vexa_{i}_recordings"] = {}
        volumes[f"vexa_{i}_redis"] = {}
    override = path.with_name("compose.workers.yaml")
    override_temp = override.with_suffix(".tmp")
    override_temp.write_text(json.dumps({"services": services, "volumes": volumes}, indent=2) + "\n")
    override_temp.replace(override)
    temporary = path.with_name(".env.tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
        for key, value in values.items():
            output.write(f"{key}={json.dumps(value or '', ensure_ascii=False)}\n")
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)
    print(".env оновлено (0600). Telegram збережено. Локальні ключі Vexa створено автоматично.")
    print(f"Налаштовано ізольованих Vexa workers: {count}. Конфігурація: compose.workers.yaml")


if __name__ == "__main__":
    main()
