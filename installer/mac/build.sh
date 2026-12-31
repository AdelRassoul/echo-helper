#!/bin/bash
# dist/Echo.app (from PyInstaller) -> dist/Echo.pkg. Not signed by Apple, so macOS asks once before opening it.
set -e
root=$(mktemp -d); scripts=$(mktemp -d)
mkdir -p "$root/Applications" "$root/Library/LaunchAgents"
cp -R dist/Echo.app "$root/Applications/Echo.app"
# starts quietly at sign-in
cat > "$root/Library/LaunchAgents/app.echo.helper.plist" <<D
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>app.echo.helper</string>
  <key>ProgramArguments</key><array><string>/Applications/Echo.app/Contents/MacOS/EchoHelper</string><string>--background</string></array>
  <key>RunAtLoad</key><true/>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
</dict></plist>
D
cat > "$scripts/preinstall" <<'D'
#!/bin/sh
who=$(stat -f %Su /dev/console)
[ "$who" != root ] && launchctl bootout "gui/$(id -u "$who")/app.echo.helper" 2>/dev/null
pkill -x EchoHelper
exit 0
D
# The writer's work is in ~/Echo, which installing never touches.
cat > "$scripts/postinstall" <<'D'
#!/bin/sh
chown root:wheel /Library/LaunchAgents/app.echo.helper.plist
chmod 644 /Library/LaunchAgents/app.echo.helper.plist
who=$(stat -f %Su /dev/console)
[ "$who" != root ] && launchctl bootstrap "gui/$(id -u "$who")" /Library/LaunchAgents/app.echo.helper.plist
exit 0
D
chmod 755 "$scripts"/*
# Always in Applications, even when another copy of the app is somewhere else.
pkgbuild --analyze --root "$root" /tmp/parts.plist
/usr/libexec/PlistBuddy -c "Set :0:BundleIsRelocatable false" /tmp/parts.plist
pkgbuild --root "$root" --component-plist /tmp/parts.plist --scripts "$scripts" --identifier app.echo.helper --version "$ECHO_VERSION" --install-location / dist/Echo.pkg
