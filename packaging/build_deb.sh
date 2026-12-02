#!/bin/bash
# えがき窓 の DEB パッケージを作るスクリプト
# 使い方: リポジトリのいちばん上のフォルダで  bash packaging/build_deb.sh
set -e

cd "$(dirname "$0")/.."
VERSION=$(grep -m1 '^APP_VERSION' egakimado.py | sed 's/.*"\(.*\)".*/\1/')
PKG=egakimado
B=build/${PKG}

rm -rf build
mkdir -p $B/DEBIAN $B/usr/bin $B/usr/share/$PKG $B/usr/share/applications \
         $B/usr/share/icons/hicolor/scalable/apps $B/usr/share/doc/$PKG

install -m 755 egakimado.py $B/usr/share/$PKG/egakimado.py
install -m 644 packaging/egakimado.desktop $B/usr/share/applications/egakimado.desktop
install -m 644 packaging/egakimado.svg $B/usr/share/icons/hicolor/scalable/apps/egakimado.svg
install -m 644 LICENSE $B/usr/share/doc/$PKG/copyright

cat > $B/usr/bin/egakimado <<'EOF'
#!/bin/sh
exec python3 /usr/share/egakimado/egakimado.py "$@"
EOF
chmod 755 $B/usr/bin/egakimado

# アプリセンターで文字化けしないよう、説明文は英語
cat > $B/DEBIAN/control <<EOF
Package: $PKG
Version: $VERSION
Section: graphics
Priority: optional
Architecture: all
Depends: python3, python3-pyside6.qtcore, python3-pyside6.qtgui, python3-pyside6.qtwidgets, python3-pyside6.qtnetwork, xdg-utils
Recommends: libnotify-bin
Conflicts: sd-gui
Replaces: sd-gui
Maintainer: Kenji Iida <kenjiiida-commits@users.noreply.github.com>
Homepage: https://github.com/kenjiiida-commits/EgakiMado
Description: EgakiMado - image generation GUI for stable-diffusion.cpp
 A Japanese GUI for stable-diffusion.cpp (sd-cli) on Ubuntu.
 Japanese prompts can be converted to English with a local LM Studio server.
 Pick any model from your models folder; settings are remembered per model.
 Progress bar with time estimate and a desktop notification when done.
 Favorites, delete to trash and side-by-side compare in the history.
 Prompt helper buttons, templates, image-to-image and LoRA support.
 sd-cli and model files are not included.
EOF

for f in postinst postrm; do
cat > $B/DEBIAN/$f <<'EOF'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q /usr/share/icons/hicolor || true
exit 0
EOF
chmod 755 $B/DEBIAN/$f
done

dpkg-deb --root-owner-group --build $B ${PKG}_${VERSION}_all.deb
echo "作成しました: ${PKG}_${VERSION}_all.deb"
