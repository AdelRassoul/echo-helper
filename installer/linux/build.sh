#!/bin/bash
# dist/EchoHelper (from PyInstaller) -> dist/Echo.deb, for Ubuntu, Debian, Mint and the like.
set -e
root=$(mktemp -d); chmod 755 "$root"
mkdir -p "$root"/{DEBIAN,opt,etc/xdg/autostart,usr/share/applications,usr/share/icons/hicolor/256x256/apps}
cp -r dist/EchoHelper "$root/opt/echo"
cp installer/echo.png "$root/usr/share/icons/hicolor/256x256/apps/echo-helper.png"
cat > "$root/usr/share/applications/echo-helper.desktop" <<D
[Desktop Entry]
Type=Application
Name=Echo
Name[ar]=صدى
Exec=/opt/echo/EchoHelper
Icon=echo-helper
Categories=Office;WordProcessor;
D
# lets the site start it if it was stopped: echo-helper://start
cat > "$root/usr/share/applications/echo-helper-start.desktop" <<D
[Desktop Entry]
Type=Application
Name=Echo helper
Exec=/opt/echo/EchoHelper --background %u
MimeType=x-scheme-handler/echo-helper;
NoDisplay=true
D
# starts quietly at sign-in
cat > "$root/etc/xdg/autostart/echo-helper.desktop" <<D
[Desktop Entry]
Type=Application
Name=Echo helper
Exec=/opt/echo/EchoHelper --background
NoDisplay=true
D
cat > "$root/DEBIAN/control" <<D
Package: echo-helper
Version: $ECHO_VERSION
Architecture: amd64
Maintainer: Adel Rassoul <noreply@anthropic.com>
Installed-Size: $(du -sk "$root/opt" | cut -f1)
Section: editors
Priority: optional
Homepage: https://echo-mu-beryl.vercel.app
Description: Echo, an Arabic writing desk that keeps your work on your computer
D
sed -i 's/ <noreply@anthropic.com>/ <echo@users.noreply.github.com>/' "$root/DEBIAN/control"
cat > "$root/DEBIAN/prerm" <<'D'
#!/bin/sh
pkill -x EchoHelper || true
D
# The writer's work is in ~/Echo, which neither installing nor removing touches.
cat > "$root/DEBIAN/postinst" <<'D'
#!/bin/sh
update-desktop-database -q /usr/share/applications 2>/dev/null || true
pkill -x EchoHelper || true
# Start it now for whoever is installing it, so nothing has to be opened by hand.
who=${SUDO_USER:-}
[ -z "$who" ] && [ -n "$PKEXEC_UID" ] && who=$(id -nu "$PKEXEC_UID")
[ -z "$who" ] && who=$(loginctl list-users --no-legend 2>/dev/null | awk '$1 >= 1000 && $1 < 60000 {print $2; exit}')
if [ -n "$who" ] && [ "$who" != root ]; then
  home=$(getent passwd "$who" | cut -d: -f6)
  setsid runuser -u "$who" -- env HOME="$home" /opt/echo/EchoHelper --background </dev/null >/dev/null 2>&1 &
fi
exit 0
D
chmod 755 "$root/DEBIAN/prerm" "$root/DEBIAN/postinst"
dpkg-deb --root-owner-group -Zxz --build "$root" dist/Echo.deb
