#!/usr/bin/env bash
# 一键为 CentOS 7.9 注册 cron 定时任务（默认每 30 分钟检查一次）
# 用法：bash setup_cron.sh [间隔分钟数，默认30]

set -euo pipefail

INTERVAL="${1:-30}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PY_BIN="$(command -v python3 || true)"

if [ -z "$PY_BIN" ]; then
    echo "[ERROR] 未检测到 python3，请先执行：sudo yum install -y python3"
    exit 1
fi

chmod +x "${SCRIPT_DIR}/crac_monitor.py"

CRON_TAG="# CRAC_CLASSB_EXAM_MONITOR"
CRON_CMD="*/${INTERVAL} * * * * LANG=en_US.UTF-8 PYTHONIOENCODING=utf-8 ${PY_BIN} ${SCRIPT_DIR}/crac_monitor.py --once >> ${SCRIPT_DIR}/cron.log 2>&1 ${CRON_TAG}"

# 先移除旧的同名任务，再追加新任务
(crontab -l 2>/dev/null | grep -v "${CRON_TAG}" || true; echo "${CRON_CMD}") | crontab -

echo "[OK] 已成功注册 cron 定时任务（每 ${INTERVAL} 分钟执行一次）："
crontab -l | grep "${CRON_TAG}"
echo ""
echo "如需取消定时任务，可执行："
echo "  crontab -l | grep -v '${CRON_TAG}' | crontab -"
