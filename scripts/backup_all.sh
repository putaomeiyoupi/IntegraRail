#!/usr/bin/env bash
# 一键备份：PostgreSQL 库 + 上传附件目录（uploads/）
# 需在项目根目录运行（脚本会自动 cd 到上级目录），且 docker compose 已启动。
#
# 恢复方法见《部署到云指南.md》"备份与恢复"一节。
set -euo pipefail

# 切到项目根（脚本位于 scripts/）
cd "$(dirname "$0")/.."

# 过期备份轮转用项目 venv 的解释器（理由同 scripts/git_backup.sh）
PY="$(dirname "$0")/../.venv/Scripts/python.exe"
[ -x "$PY" ] || PY="python"
# 🔴 强制 UTF-8：否则 Python 管道 stdout 走 cp936、而本脚本 echo 是 UTF-8
#   ⇒ 同一条输出流编码不一致，连未改动的行也会显示成乱码（2026-10-03 实测）。
export PYTHONIOENCODING=utf-8

# 读取 .env（含 POSTGRES_USER / POSTGRES_PASSWORD / POSTGRES_DB）
set -a
if [ -f .env ]; then
  # shellcheck disable=SC1091
  . ./.env
fi
set +a

PG_USER="${POSTGRES_USER:-ssr}"
PG_DB="${POSTGRES_DB:-sunshinerose}"
STORAGE_BACKEND="${STORAGE_BACKEND:-local}"

# 存储后端感知：切到对象存储后，附件字节不再落在 uploads/ 卷，
# 本脚本打包的 uploads 只会含 material_import_results / print_templates 等残留目录
# —— 即「静默漏备附件」。此时附件的备份责任必须转移到桶侧（版本化 / 生命周期 / 跨区复制）。
if [ "$STORAGE_BACKEND" != "local" ]; then
  echo ""
  echo "⚠️  检测到 STORAGE_BACKEND=${STORAGE_BACKEND}（非 local）"
  echo "⚠️  附件已迁至对象存储 —— 本次 uploads 打包【不含附件】，不能作为附件的备份！"
  echo "⚠️  请确认桶已开启版本化 / 生命周期 / 跨区复制，否则附件处于无备份状态。"
  echo "    回滚要点：把 .env 的 STORAGE_BACKEND 改回 local 并重启即可；"
  echo "    若曾用 --prune-local 删过本地源，须先从桶同步回 UPLOAD_DIR 再改回 local。"
  echo ""
fi

BACKUP_DIR="./backups"
mkdir -p "$BACKUP_DIR"
STAMP=$(date +%Y%m%d_%H%M%S)

echo "[backup] 导出 PostgreSQL（自定义格式，可用 pg_restore 恢复）..."
docker compose exec -T db \
  pg_dump -U "$PG_USER" -d "$PG_DB" -Fc \
  > "$BACKUP_DIR/pg_${STAMP}.dump"

echo "[backup] 打包上传目录 /app/uploads（存储后端=${STORAGE_BACKEND}；非 local 时不含附件）..."
docker compose exec -T web \
  tar czf - -C /app uploads \
  > "$BACKUP_DIR/uploads_${STAMP}.tgz"

echo "[backup] 完成，保留最近 7 天："
# 🔴 审计 P6 #40（2026-10-03 修复）：原写法是
#     find "$BACKUP_DIR" -type f -mtime +7 -delete || true
#   `-delete` 与 `rm` 同属**真删** ⇒ 撞本环境 safe-delete 雷区（被劫持成逐对象送回收站）
#   ⇒ 改走 `_rotate_backups.py`（`os.rename` 隔离 + 回读校验 + 恢复清单，不真删）。
# ⚠️ 两脚本作用于**同一 `backups/` 目录**（本脚本 `./backups`，`git_backup.sh` `backups/git`）
#   ⇒ 轮转器只处理**本层**普通文件、跳过 `_trash/` 与清单 ⇒ 两边不会互相踩。
# ⚠️ 清理失败**只告警不影响退出码**（`|| true` 语义保留）：备份已打好，
#   不能因为清理被拦截就让整条脚本报「失败」（那正是原 #40 的第二个问题）。
# ⇒ 2026-12-20（P6-补 #41）：隔离区补保留期 `--trash-max-age 7`（真删见 `_purge_backup_trash.py`）。
"$PY" scripts/_rotate_backups.py --dir "$BACKUP_DIR" --older-than-days 7 --trash-max-age 7 || \
  echo "[backup] WARN: 过期备份隔离失败（**不影响本次备份**）" >&2
ls -lh "$BACKUP_DIR" | tail -n 5

echo ""
echo "提示：可用 cron 每日自动备份，例如（每天 04:00）："
echo "  0 4 * * * cd $(pwd) && bash scripts/backup_all.sh >> backups/cron.log 2>&1"
