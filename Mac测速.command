#!/bin/bash
set -eu
cd "$(dirname "$0")"
exec /bin/bash ./MacBook启动.command --bench "$@"
