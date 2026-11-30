#!/bin/sh
# Build a writable REDCap root (once, in a volume) from the read-only source, then run php.
v=redcap_v16.0.56
if [ ! -f /redcap/.populated ]; then
  mkdir -p /redcap && cp -r /src/$v /redcap/$v && touch /redcap/.populated
fi
cp /work/database.php /redcap/database.php
# Freeze the clock (default 2024-02-29 12:00:00 UTC) so "today" is reproducible; set ORACLE_NOW='' to use the real clock.
lib=$(ls /usr/lib/*/faketime/libfaketime.so.1 | head -1)
now="${ORACLE_NOW-2024-02-29 12:00:00}"
if [ -n "$now" ]; then export LD_PRELOAD="$lib" FAKETIME="$now" FAKETIME_DONT_RESET=1; fi
exec php -d memory_limit=1G "$@"
