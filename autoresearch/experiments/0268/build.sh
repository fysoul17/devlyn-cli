#!/usr/bin/env bash
# Build the 0268 image: 0232's Dockerfile, unchanged, with Claude Code 2.1.348 and Codex 0.177.3 (linux-arm64).
# Each CLI's sha256 was computed from a download whose sha512 equalled npm's integrity value:
#   codex-0.177.3-linux-arm64.tgz        sha512-UKpOueFYuSQzb9g004tLHgrGbTTBSQ9NVU5AOLxI+urQkaXayKKrEUj5SJtnmdmm8ADSboSICNIT3EUplwoXPA==
#   claude-code-linux-arm64-2.1.348.tgz  sha512-Kpsvt0sh+f5D6ooHtRpGaAMXiwgVCu1Kit99ru10BvZJ1AI/8Q5Od0GmBiGzPnr4Z82S+7ZfZ9Ts4NGU4e/i7A==
# build.sh <cache-dir> <task-sources-dir>
set -euo pipefail
here=$(cd "$(dirname "$0")/../0232" && pwd)
ctx=$1 sources=$2
mkdir -p "$ctx" && cd "$ctx"
fetch() {  # name url sha256
  [ -f "$1" ] || curl -fsSL -o "$1" "$2"
  echo "$3  $1" | shasum -a 256 -c -
}
fetch node-v22.23.2-linux-arm64.tar.xz https://nodejs.org/dist/v22.23.2/node-v22.23.2-linux-arm64.tar.xz fff4078c5def658577f92c88db7db3bc0072924bfb93fe52c1e744a54e94abb8
fetch codex.tgz https://registry.npmjs.org/@openai/codex/-/codex-0.177.3-linux-arm64.tgz b0e25a0111b6302ede307ce9736daa7623c88cfe174dab345d0a94f6840a91dd
fetch claude.tgz https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-2.1.348.tgz 953f18df616c414cd6f86b1894bbaa7fbf6dab6c149f1b6ff20f490202cde4a1
rm -rf codex claude commander pyright && mkdir codex claude commander pyright
tar -xzf codex.tgz -C codex && tar -xzf claude.tgz -C claude
git -C "$sources/commander" show ba6d13ddb4243e5913367734f8c159089ffe7834:package.json > commander/package.json
git -C "$sources/commander" show ba6d13ddb4243e5913367734f8c159089ffe7834:package-lock.json > commander/package-lock.json
git -C "$sources/click" show 3cbaa76b6014be7427d1ab06b4af40f01e7c278e:uv.lock | python3 "$here/py_tools.py" > py-tools.txt
cp "$here/pyright/package.json" "$here/pyright/package-lock.json" pyright/
docker build -q -f "$here/Dockerfile" -t devlyn-0268 "$ctx"
rm -rf codex claude  # the unpacked CLIs live in the image; the pinned tarballs stay for a rebuild
docker run --rm --network none devlyn-0268 bash -lc 'command -v less codex rg claude node mypy pyright tsc tsd eslint prettier && codex --version && claude --version && python --version && python -m pytest --version'
docker image inspect devlyn-0268 --format '{{.Id}}'
