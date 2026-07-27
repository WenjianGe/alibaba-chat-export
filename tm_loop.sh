#!/bin/bash
# tm_loop.sh — 定时批量抓取「当前 Accio Desktop 登录店」的全部聊天记录
# 每 IVL 秒 dump 一次，共跑 DUR 秒。适合挂机做增量备份。
# 特性：
#   - 带锁(LOCK)防叠加：单轮 dump 可能 >5min，没跑完就跳过本次触发，绝不堆叠卡死
#   - 每轮 rm /tmp/tm_self_id 清缓存 → 重新探测当前登录店 → 你在 Desktop 切店它自动跟进
#   - dump --out 到归档目录，按 selfAliId 自动分子目录，多店互不覆盖
#   - 完全脱离对话(nohup detached)，进度全写 loop.log，随时 tail 查看
#
# 用法:
#   nohup bash tm_loop.sh [总时长秒=3600] [间隔秒=300] >/dev/null 2>&1 &
# 可选环境变量:
#   TM_OUT=归档目录  TM_LOG=日志文件   (默认都放在脚本同级目录)

set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TM="$SCRIPT_DIR/tm.py"
OUT="${TM_OUT:-$SCRIPT_DIR/tm归档}"
LOG="${TM_LOG:-$SCRIPT_DIR/loop.log}"
LOCK="/tmp/tm_loop.lock"
PY="$(command -v python3 || echo /usr/bin/python3)"

DUR="${1:-3600}"   # 总时长秒，默认 1 小时
IVL="${2:-300}"    # 间隔秒，默认 5 分钟
END=$(( $(date +%s) + DUR ))
ROUND=0

echo "[$(date '+%F %T')] ===== 循环启动 时长${DUR}s 间隔${IVL}s PID=$$ =====" >> "$LOG"

while [ "$(date +%s)" -lt "$END" ]; do
  ROUND=$((ROUND + 1))
  TS="$(date '+%F %T')"
  if [ -f "$LOCK" ]; then
    echo "[$TS] 第${ROUND}轮: 上一轮仍在跑，跳过(防叠加)" >> "$LOG"
  else
    (
      touch "$LOCK"
      rm -f /tmp/tm_self_id          # 清缓存，支持换店
      cd "$SCRIPT_DIR" || exit 1
      RES="$("$PY" "$TM" dump --out "$OUT" 2>&1 | grep -E '^\[dump\]|^✓' | tail -2 | tr '\n' ' ')"
      SID="$(cat /tmp/tm_self_id 2>/dev/null)"
      echo "[$TS] 第${ROUND}轮 店=${SID:-?}: ${RES:-无输出}" >> "$LOG"
      rm -f "$LOCK"
    ) &
  fi
  # sleep 到下一次触发（若已到结束时间则提前退出）
  [ "$(date +%s)" -ge "$END" ] && break
  sleep "$IVL"
done

# 收尾：等最后一轮后台 dump 结束（最多再等 15min）
for _ in $(seq 1 90); do [ -f "$LOCK" ] || break; sleep 10; done
rm -f "$LOCK"
echo "[$(date '+%F %T')] ===== 循环结束(共${ROUND}轮触发) =====" >> "$LOG"
