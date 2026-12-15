#!/bin/sh
set -eu
chromium --headless --no-sandbox --disable-gpu --disable-dev-shm-usage \
    --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 \
    --user-data-dir=/tmp/bayline-chromium about:blank >/dev/null 2>&1 &
for attempt in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:9222/json/version >/dev/null 2>&1; then
        exec python /usr/local/lib/bayline-eigent-driver.py
    fi
    sleep 1
done
exit 1
