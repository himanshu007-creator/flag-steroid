#!/bin/sh
# One postgres container, two databases. Runs once on first start (docker-entrypoint-initdb.d).
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE DATABASE steroid;"
