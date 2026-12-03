#!/usr/bin/env bash
# نصب و راه‌اندازی ویجت اوقات شرعی
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FONT_SRC="$PROJECT_DIR/fonts"
FONT_DST="$HOME/.local/share/fonts/vazirmatn"
AUTOSTART_DIR="$HOME/.config/autostart"
AUTOSTART_FILE="$AUTOSTART_DIR/azan-widget.desktop"

echo "==> پروژه: $PROJECT_DIR"

# 1) وابستگی‌های سیستم
install_deps() {
  if command -v apt >/dev/null 2>&1; then
    echo "==> نصب وابستگی‌ها با apt ..."
    sudo apt update -y
    sudo apt install -y python3 python3-gi gir1.2-gtk-3.0 curl fontconfig
  elif command -v dnf >/dev/null 2>&1; then
    echo "==> نصب وابستگی‌ها با dnf ..."
    sudo dnf install -y python3 python3-gobject gtk3 curl fontconfig
  elif command -v pacman >/dev/null 2>&1; then
    echo "==> نصب وابستگی‌ها با pacman ..."
    sudo pacman -Sy --noconfirm python python-gobject gtk3 curl fontconfig
  else
    echo "!! مدیر بستهٔ پشتیبانی‌شده پیدا نشد. لطفاً دستی نصب کنید:"
    echo "   python3-gi (PyGObject)، GTK3، curl، fontconfig"
    return 1
  fi
}
install_deps

# 2) فونت وزیر
echo "==> نصب فونت وزیر ..."
mkdir -p "$FONT_DST"
cp -f "$FONT_SRC"/Vazirmatn-*.ttf "$FONT_DST"/
fc-cache -f "$FONT_DST" >/dev/null 2>&1 || true

# 3) اجرای خودکار
echo "==> ساخت اجرای خودکار ..."
mkdir -p "$AUTOSTART_DIR"
cat > "$AUTOSTART_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Azan Widget
Comment=Desktop prayer times widget (bahesab.ir)
Exec=/usr/bin/env python3 $PROJECT_DIR/azan_widget.py
Path=$PROJECT_DIR
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
chmod +x "$AUTOSTART_FILE"

# 4) اجرا
echo "==> اجرای ویجت ..."
python3 "$PROJECT_DIR/azan_widget.py" >/dev/null 2>&1 &
echo "==> تمام شد. ویجت اجرا شد و در شروع میزکار خودکار بالا می‌آید."