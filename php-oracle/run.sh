#!/bin/bash
# Usage: ./run.sh script.php [args]
# Starts MariaDB (once) and runs a PHP 8.5 script against the real REDCap classes (source mounted read-only).
cd "$(dirname "$0")"
docker-compose up -d --wait db >/dev/null 2>&1
docker-compose run --rm -T php "/work/$@"
