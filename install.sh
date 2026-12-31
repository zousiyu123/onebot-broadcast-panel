#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# 群发面板 v2.1 一键安装脚本（不依赖 Docker）
# 适用：Debian / Ubuntu / Armbian，x86_64 / arm64 / armv7(armhf) 通用，只需要 python3 >= 3.8
#
# 用法：
#   bash install.sh                                  # 装到 /opt/snowluma/panel，端口 8090，systemd 服务 snowluma-panel
#   PANEL_PORT=8091 bash install.sh                  # 换端口
#   PANEL_PASS=xxxx PANEL_USER=admin bash install.sh # 换账号密码
#   PREFIX=/opt/snowluma/panel bash install.sh       # 换安装目录
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${PREFIX:-/opt/snowluma/panel}"
PORT="${PANEL_PORT:-8090}"
HOST="${PANEL_HOST:-0.0.0.0}"
PUSER="${PANEL_USER:-admin}"
PPASS="${PANEL_PASS:-admin}"
SERVICE="${SERVICE_NAME:-snowluma-panel}"
PY="${PYTHON:-python3}"

die() { echo "错误: $*" >&2; exit 1; }
[ -f "$SRC_DIR/server.py" ] && [ -f "$SRC_DIR/index.html" ] || die "请在包含 server.py 与 index.html 的目录里运行本脚本"

if ! command -v "$PY" >/dev/null 2>&1; then
  if [ "$(id -u)" = 0 ] && command -v apt-get >/dev/null 2>&1; then
    echo "未找到 python3，尝试 apt 安装 ..."
    apt-get update -qq && apt-get install -y python3 >/dev/null
  else
    die "未找到 python3，请先安装：apt-get install -y python3"
  fi
fi
PYBIN="$(command -v "$PY")"

"$PYBIN" -c 'import sys, sqlite3; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
  || die "需要 Python 3.8+ 且带 sqlite3 模块（apt-get install -y python3）"
echo "Python $("$PYBIN" -c 'import sys;print(sys.version.split()[0])') / sqlite $("$PYBIN" -c 'import sqlite3;print(sqlite3.sqlite_version)') / 架构 $(uname -m)"

mkdir -p "$PREFIX"
if [ "$(cd "$PREFIX" && pwd)" != "$SRC_DIR" ]; then
  install -m 755 "$SRC_DIR/server.py" "$PREFIX/server.py"
  install -m 644 "$SRC_DIR/index.html" "$PREFIX/index.html"
  if [ -f "$SRC_DIR/README.md" ]; then install -m 644 "$SRC_DIR/README.md" "$PREFIX/README.md"; fi
fi
echo "已安装到 $PREFIX"

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  UNIT="/etc/systemd/system/$SERVICE.service"
  cat > "$UNIT" <<EOF
[Unit]
Description=SnowLuma Broadcast Panel v2.1
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$PREFIX
Environment="PANEL_PORT=$PORT" "PANEL_HOST=$HOST" "PANEL_USER=$PUSER" "PANEL_PASS=$PPASS"
ExecStart=$PYBIN $PREFIX/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  chmod 600 "$UNIT"
  systemctl daemon-reload
  systemctl enable "$SERVICE" >/dev/null 2>&1 || true
  systemctl restart "$SERVICE"
  sleep 1
  if ! systemctl is-active --quiet "$SERVICE"; then
    journalctl -u "$SERVICE" -n 20 --no-pager || true
    die "systemd 服务 $SERVICE 启动失败"
  fi
  echo "systemd 服务已启动: $SERVICE（日志 journalctl -u $SERVICE -f）"
else
  pkill -f "$PREFIX/server.py" 2>/dev/null || true
  sleep 0.3
  LOG=/var/log/snowluma-panel.log
  (touch "$LOG" 2>/dev/null) || LOG="$PREFIX/panel.log"
  nohup env PANEL_PORT="$PORT" PANEL_HOST="$HOST" PANEL_USER="$PUSER" PANEL_PASS="$PPASS" \
    "$PYBIN" "$PREFIX/server.py" >>"$LOG" 2>&1 &
  sleep 1
  echo "没有 systemd，已用 nohup 后台启动，日志: $LOG"
fi

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "安装完成："
echo "  地址  http://${IP:-<本机IP>}:$PORT"
echo "  账号  $PUSER    密码  $PPASS"
