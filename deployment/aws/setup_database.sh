#!/usr/bin/env bash
set -euo pipefail

# Stage 17: Provision MySQL database and least-privilege user
DB_NAME="${DB_NAME:-deployease}"
DB_USER="${DB_USER:-deployease_user}"
DB_PASS="${DB_PASS:?Set DB_PASS environment variable before running setup_database.sh}"

mysql -e "CREATE DATABASE IF NOT EXISTS \`${DB_NAME}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
mysql -e "CREATE USER IF NOT EXISTS '${DB_USER}'@'127.0.0.1' IDENTIFIED BY '${DB_PASS}';"
mysql -e "GRANT ALL PRIVILEGES ON \`${DB_NAME}\`.* TO '${DB_USER}'@'127.0.0.1'; FLUSH PRIVILEGES;"
echo "MySQL database '${DB_NAME}' and user '${DB_USER}' configured."
