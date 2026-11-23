#!/bin/bash
# 生成并安装 挂刀助手.app。
#
# 有 Swift 编译器（Xcode 或命令行工具）时，编译原生 App：自带窗口、程序坞图标、⌘Q 退出，不依赖 Chrome。
# 没有时退回旧方式：启动器脚本 + Chrome 独立窗口。
#
# 默认安装到“应用程序”文件夹（/Applications 可写时装到那里，否则装到 ~/Applications），
# 之后可以在启动台、访达的“应用程序”、Spotlight 里找到它。
#
# 用法：
#   bash scripts/build_mac_app.sh            # 编译并安装
#   bash scripts/build_mac_app.sh --no-install  # 只生成到 build/，不安装
#   GUADAO_INSTALL_DIR=~/Applications bash scripts/build_mac_app.sh  # 指定安装位置
set -euo pipefail
# 变量一律写成 ${VAR}：在 C 语言环境下，bash 会把紧跟在 $VAR 后面的中文字符当成变量名的一部分

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="挂刀助手"
BUILD="${ROOT}/build"
APP="${BUILD}/${NAME}.app"
PY="$(command -v python3)"
VERSION="$("${PY}" -c "import sys; sys.path.insert(0, '${ROOT}'); import guadao; print(guadao.__version__)")"
INSTALL=1
[ "${1:-}" = "--no-install" ] && INSTALL=0

rm -rf "${APP}"
mkdir -p "${APP}/Contents/MacOS" "${APP}/Contents/Resources"

# ---------- 启动配置：Python 路径和项目目录（项目移动后重新运行本脚本即可） ----------
"${PY}" - "${PY}" "${ROOT}" "${APP}/Contents/Resources/launch.json" <<'PYCODE'
import json, sys
py, root, out = sys.argv[1:4]
with open(out, "w", encoding="utf-8") as f:
    json.dump({"python": py, "root": root}, f, ensure_ascii=False, indent=2)
PYCODE

# ---------- 可执行文件 ----------
NATIVE=0
if command -v swiftc >/dev/null 2>&1; then
  echo "编译原生 App…"
  if swiftc -O -o "${APP}/Contents/MacOS/guadao" "${ROOT}/scripts/macos/GuadaoApp.swift" \
       -framework Cocoa -framework WebKit 2> "${BUILD}/swiftc.log"; then
    NATIVE=1
  else
    echo "Swift 编译失败，改用 Chrome 窗口方式。错误见 ${BUILD}/swiftc.log"
  fi
fi

if [ "${NATIVE}" = "0" ]; then
  cat > "${APP}/Contents/MacOS/guadao" <<LAUNCH
#!/bin/bash
# 备用启动器：启动服务并用 Chrome 独立窗口打开。项目目录移动后需要重新生成。
cd "${ROOT}" || exit 1
mkdir -p data
PY="${PY}"
[ -x "\${PY}" ] || PY="\$(command -v python3 || echo /usr/bin/python3)"
nohup "\${PY}" -m guadao.app >> data/app.log 2>&1 &
exit 0
LAUNCH
  chmod +x "${APP}/Contents/MacOS/guadao"
fi

# 原生 App 常驻并显示在程序坞；备用启动器会立刻退出，所以不在程序坞显示
UI_ELEMENT=""
[ "${NATIVE}" = "0" ] && UI_ELEMENT="<key>LSUIElement</key><true/>"

cat > "${APP}/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>${NAME}</string>
  <key>CFBundleDisplayName</key><string>${NAME}</string>
  <key>CFBundleIdentifier</key><string>local.guadao.helper</string>
  <key>CFBundleVersion</key><string>${VERSION}</string>
  <key>CFBundleShortVersionString</key><string>${VERSION}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>guadao</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.finance</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>本地工具，只读公开数据</string>
  ${UI_ELEMENT}
</dict></plist>
PLIST

# ---------- 图标：Python 画 1024px PNG → sips / iconutil 转成 icns；失败就用默认图标 ----------
TMP="$(mktemp -d)"
if "${PY}" "${ROOT}/scripts/make_icon.py" "${TMP}/icon.png" 2>/dev/null; then
  ICONSET="${TMP}/AppIcon.iconset"; mkdir -p "${ICONSET}"
  for s in 16 32 128 256 512; do
    sips -z ${s} ${s} "${TMP}/icon.png" --out "${ICONSET}/icon_${s}x${s}.png" >/dev/null
    d=$((s*2)); sips -z ${d} ${d} "${TMP}/icon.png" --out "${ICONSET}/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "${ICONSET}" -o "${APP}/Contents/Resources/AppIcon.icns" || true
fi
rm -rf "${TMP}"

# 本机临时签名（ad-hoc），避免系统把它当成损坏的 App
codesign --force --deep --sign - "${APP}" >/dev/null 2>&1 || true
touch "${APP}"
echo "已生成：${APP}（$([ "${NATIVE}" = "1" ] && echo 原生窗口 || echo Chrome 窗口)）"

# ---------- 安装 ----------
if [ "${INSTALL}" = "1" ]; then
  if [ -n "${GUADAO_INSTALL_DIR:-}" ]; then
    DEST="${GUADAO_INSTALL_DIR}"
  elif [ -w /Applications ]; then
    DEST="/Applications"
  else
    DEST="${HOME}/Applications"
  fi
  mkdir -p "${DEST}"
  # 正在运行的旧版本先退出，避免替换到一半
  osascript -e "tell application id \"local.guadao.helper\" to quit" >/dev/null 2>&1 || true
  rm -rf "${DEST}/${NAME}.app"
  ditto "${APP}" "${DEST}/${NAME}.app"
  # 旧版本生成在项目根目录的 App：删掉，避免 Spotlight 里出现两个
  [ -d "${ROOT}/${NAME}.app" ] && rm -rf "${ROOT}/${NAME}.app"
  # 让启动台和 Spotlight 立即认识新 App
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "${DEST}/${NAME}.app" >/dev/null 2>&1 || true
  echo "已安装：${DEST}/${NAME}.app"
  echo "打开后在程序坞的图标上右键 → 选项 → 在程序坞中保留，以后就能一键打开。"
fi
