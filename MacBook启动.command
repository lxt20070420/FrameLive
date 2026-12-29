#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/Library/Frameworks/Python.framework/Versions/3.12/bin:$PATH"
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
    echo "请在 Apple 芯片 Mac 的原生终端中运行。"
    exit 1
fi
if [ "$(sw_vers -productVersion | cut -d. -f1)" -lt 14 ]; then
    echo "需要 macOS 14 或更新版本。"
    exit 1
fi
if ! command -v python3.12 >/dev/null; then
    echo "请安装 Python 3.12 的 macOS universal2 版本，再重新双击。"
    exit 1
fi
if [ ! -x .venv-mac/bin/python ]; then
    python3.12 -m venv .venv-mac
fi
py=.venv-mac/bin/python
"$py" -c 'import platform,sys; sys.exit(0 if platform.machine()=="arm64" else "需要原生 arm64 Python")'
if [ "${1:-}" != "--bench" ]; then
    "$py" -B src/maintenance.py start || echo "自动更新未完成，使用本地版本。"
fi
if [ "${1:-}" = "--repair" ]; then
    "$py" -m pip install --disable-pip-version-check --force-reinstall -r requirements-mac.txt
    cp requirements-mac.txt .venv-mac/installed.txt
elif ! cmp -s requirements-mac.txt .venv-mac/installed.txt; then
    "$py" -m pip install --disable-pip-version-check -r requirements-mac.txt
    cp requirements-mac.txt .venv-mac/installed.txt
fi
if [ "$#" -gt 0 ] && [ "$1" = "--bench" ]; then
    shift
    exec "$py" -B -u src/benchmark.py "$@"
fi
stamp=$(shasum -a 256 src/*.py FrameLive.spec requirements-mac.txt MacBook启动.command | shasum -a 256)
if [ "${1:-}" != "--repair" ] && [ -x FrameLive.app/Contents/MacOS/FrameLive ] &&
   [ -f .venv-mac/build.sha256 ] && [ "$(cat .venv-mac/build.sha256)" = "$stamp" ]; then
    exec open ./FrameLive.app
fi
echo "正在本机构建 FrameLive.app …"
"$py" -m PyInstaller --noconfirm --distpath .venv-mac/dist --workpath .venv-mac/build FrameLive.spec
old=".venv-mac/FrameLive-$(date +%Y%m%d-%H%M%S)-$$.app"
if [ -e FrameLive.app ]; then mv ./FrameLive.app "$old"; fi
if ! mv .venv-mac/dist/FrameLive.app ./FrameLive.app; then
    if [ -e "$old" ]; then mv "$old" ./FrameLive.app; fi
    exit 1
fi
printf '%s\n' "$stamp" > .venv-mac/build.sha256
open ./FrameLive.app
