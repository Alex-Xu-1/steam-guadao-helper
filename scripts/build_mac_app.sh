#!/bin/bash
# 生成 挂刀助手.app（放在项目根目录，可以拖到程序坞或“应用程序”文件夹）。
# 用法：bash scripts/build_mac_app.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/挂刀助手.app"
PY="$(command -v python3)"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>挂刀助手</string>
  <key>CFBundleDisplayName</key><string>挂刀助手</string>
  <key>CFBundleIdentifier</key><string>local.guadao.helper</string>
  <key>CFBundleVersion</key><string>0.3.0</string>
  <key>CFBundleShortVersionString</key><string>0.3.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>launcher</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST

cat > "$APP/Contents/MacOS/launcher" <<LAUNCH
#!/bin/bash
# 由 scripts/build_mac_app.sh 生成。项目目录移动后需要重新生成。
cd "$ROOT" || exit 1
mkdir -p data
PY="$PY"
[ -x "\$PY" ] || PY="\$(command -v python3 || echo /usr/bin/python3)"
# 服务放到后台，启动脚本立即退出：这样每次双击都会重新执行，已有实例时直接打开窗口
nohup "\$PY" -m guadao.app >> data/app.log 2>&1 &
exit 0
LAUNCH
chmod +x "$APP/Contents/MacOS/launcher"

# 图标：用 Python 画一张 1024px PNG，再用 sips / iconutil 转成 icns；失败就用默认图标
TMP="$(mktemp -d)"
if "$PY" "$ROOT/scripts/make_icon.py" "$TMP/icon.png" 2>/dev/null; then
  ICONSET="$TMP/AppIcon.iconset"; mkdir -p "$ICONSET"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$TMP/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
    d=$((s*2)); sips -z $d $d "$TMP/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns" || true
fi
rm -rf "$TMP"
touch "$APP"
echo "已生成：$APP"
