"""Local development launcher for DeployEase (Web + Background Worker).

Uses a local SQLite database when no MySQL server is configured in .env,
applies Alembic migrations, seeds default templates & pricing, creates
local development accounts if missing, and runs both worker.py and Flask.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def main() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT_DIR / ".env")
    except Exception:
        pass

    os.environ.setdefault("FLASK_ENV", "development")
    os.environ.setdefault("FLASK_APP", str(BACKEND_DIR / "wsgi.py"))
    os.environ.setdefault("SECRET_KEY", "local-dev-secret-key-at-least-32-chars")
    os.environ.setdefault("DATABASE_URL", "sqlite:///deployease_local.db")

    instance_dir = BACKEND_DIR / "instance"
    instance_dir.mkdir(parents=True, exist_ok=True)

    # 1. Run Alembic migrations
    subprocess.check_call(
        [sys.executable, "-m", "flask", "db", "upgrade"],
        cwd=str(ROOT_DIR),
        env=os.environ.copy(),
    )

    # 2. Seed default templates, pricing, and local test accounts
    from app import create_app
    from app.extensions import db
    from app.models import User
    from app.services.seed_service import seed_default_pricing, seed_default_templates

    app = create_app("development")
    with app.app_context():
        seed_default_templates()
        seed_default_pricing()

        for old_email, new_email in (
            ("admin@deployease.local", "admin@deployease.com"),
            ("dev@deployease.local", "dev@deployease.com"),
        ):
            legacy = User.query.filter_by(email=old_email).first()
            if legacy and not User.query.filter_by(email=new_email).first():
                legacy.email = new_email

        if not User.query.filter_by(email="admin@deployease.com").first():
            admin = User(
                name="Local Admin",
                email="admin@deployease.com",
                role="admin",
                is_active=True,
            )
            admin.set_password("AdminPass@123")
            db.session.add(admin)

        if not User.query.filter_by(email="dev@deployease.com").first():
            dev = User(
                name="Local Developer",
                email="dev@deployease.com",
                role="developer",
                is_active=True,
            )
            dev.set_password("DevPass@123")
            db.session.add(dev)

        db.session.commit()

    # 3. Start background worker alongside Flask web server
    worker_proc = subprocess.Popen(
        [sys.executable, str(BACKEND_DIR / "worker.py")],
        cwd=str(BACKEND_DIR),
        env=os.environ.copy(),
    )
    print("DeployEase background worker started (PID:", worker_proc.pid, ")", flush=True)
    print("Starting DeployEase web server at http://127.0.0.1:5000 ...", flush=True)

    try:
        app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)
    finally:
        worker_proc.terminate()
        worker_proc.wait(timeout=5)


if __name__ == "__main__":
    main()
