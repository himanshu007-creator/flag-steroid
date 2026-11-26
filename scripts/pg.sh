#!/bin/sh
# psql into the demo stack. Usage: scripts/pg.sh [steroid|flagsmith] "select 1"
DB=${1:-steroid}; shift
exec docker compose -p flag-steroid exec -T postgres psql -U postgres -d "$DB" -At -c "$1"
