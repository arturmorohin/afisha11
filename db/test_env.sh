#!/bin/bash
# локальный стенд для проверки (порт 5433, пользователь postgres без пароля)
export PGHOST=/tmp PGPORT=5433
psql -U postgres -q -c "DROP DATABASE IF EXISTS afisha11" 2>/dev/null
psql -U postgres -v ON_ERROR_STOP=1 -q -v owner_password=o1 -v app_password=a1 -v readonly_password=r1 -v backup_password=b1 -f 00_init_database.sql
