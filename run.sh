#!/usr/bin/env bash
# اجرای دستی ویجت اوقات شرعی
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$PROJECT_DIR/azan_widget.py"