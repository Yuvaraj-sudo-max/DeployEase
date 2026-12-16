# DeployEase — Installation Guide (Local & Development)

## Prerequisites
* Python 3.11+
* MySQL 8.x (local service or Docker: `docker run -d --name deployease-mysql -p 3306:3306 -e MYSQL_ROOT_PASSWORD=root -e MYSQL_DATABASE=deployease -e MYSQL_USER=deployease_user -e MYSQL_PASSWORD=change_me mysql:8.0`)
* Git

## Setup Steps

1. **Create and activate virtual environment:**
   ```bash
   python -m venv backend/.venv
   # Windows: backend\.venv\Scripts\activate
   # Linux/macOS: source backend/.venv/bin/activate
   pip install -r backend/requirements.txt
   ```
2. **Configure environment variables:**
   Copy `.env.example` to `.env` and set `SECRET_KEY`, `DEPLOYEASE_MASTER_KEY` (valid Fernet base64 key), and `DATABASE_URL`.
3. **Run database migrations and seed defaults:**
   ```bash
   cd backend
   set FLASK_APP=wsgi.py
   flask db upgrade
   flask seed-defaults
   flask create-admin --name "Platform Admin" --email "admin@example.com"
   ```
4. **Start the Flask web app and background worker (two terminals):**
   ```bash
   # Terminal 1 (Web Control Plane)
   python -m flask --app wsgi:app run --host 127.0.0.1 --port 5000

   # Terminal 2 (Background Deployment & Monitoring Worker)
   python worker.py
   ```
