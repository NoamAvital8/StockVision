#!/bin/sh
set -eu

forum_upload_dir="/app/instance/forum_uploads"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$forum_upload_dir"
    chown stockvision:stockvision "$forum_upload_dir"
    exec setpriv \
        --reuid=stockvision \
        --regid=stockvision \
        --init-groups \
        -- "$@"
fi

exec "$@"
