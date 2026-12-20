#!/bin/sh
# Starts gluetun with the key and country picked in the admin page (/vpn/active.env).
# When that file changes, stop gluetun and exit: Docker's restart policy starts the container again with the new pick.
f=/vpn/active.env
if [ -f "$f" ]; then set -a; . "$f"; set +a; fi
sig() { cksum "$f" 2>/dev/null; }
before=$(sig)
/gluetun-entrypoint &
pid=$!
trap 'kill $pid 2>/dev/null' TERM INT
while kill -0 $pid 2>/dev/null; do
  sleep 2
  if [ "$(sig)" != "$before" ]; then kill $pid; wait $pid; exit 0; fi
done
wait $pid
