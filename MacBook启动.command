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
if [ "$#" -eq 0 ] && [ -d FrameLive.app ]; then
    exec open ./FrameLive.app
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
if ! cmp -s requirements-mac.txt .venv-mac/installed.txt; then
    "$py" -m pip install --disable-pip-version-check -r requirements-mac.txt
    cp requirements-mac.txt .venv-mac/installed.txt
fi
if [ "$#" -gt 0 ] && [ "$1" = "--bench" ]; then
    shift
    exec "$py" -B -u src/benchmark.py "$@"
fi
echo "首次启动正在本机构建 FrameLive.app …"
"$py" -m PyInstaller --noconfirm --distpath .venv-mac/dist --workpath .venv-mac/build FrameLive.spec
mv .venv-mac/dist/FrameLive.app ./FrameLive.app
open ./FrameLive.app
