#!/bin/bash
# 在临时副本里验证 Pi 工作树，退出时回收依赖。不会连接模型或商城。
set -eu
here=$(cd "$(dirname "$0")" && pwd)
pi=${1:-"$here/../../../../pi-mono"}
lib="$pi/packages/agent"
test -f "$lib/src/agent-loop.ts" || { echo '请传入 pi-mono 根目录' >&2; exit 1; }
tmp=$(mktemp -d "${TMPDIR:-/tmp}/salegent-pi.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
cp -R "$lib/src" "$lib/test" "$here/salegent.mjs" "$tmp/"
cd "$tmp"
printf '%s\n' '{"private":true,"type":"module"}' > package.json
npm install --ignore-scripts --no-audit --no-fund --prefer-offline @earendil-works/pi-ai@1.4.0 typebox@1.3.27 vitest@4.1.12
node node_modules/vitest/dist/cli.js --run test/agent-loop.test.ts test/agent.test.ts
node salegent.mjs
