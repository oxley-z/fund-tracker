#!/usr/bin/env bash
# ============================================================================
# 统一的 GitHub Pages（gh-pages 分支）白名单发布脚本
#
# 只复制前端静态站点实际需要的文件，避免把 .github/、.workbuddy/、*.py、
# requirements.txt 以及抓取缓存推到公开的 gh-pages 分支。
#
# 用法:
#   GITHUB_TOKEN=... GITHUB_REPOSITORY=... bash .github/scripts/publish_gh_pages.sh [label]
# ============================================================================
set -euo pipefail

label="${1:-snapshot}"
if [ -z "${GITHUB_TOKEN:-}" ] || [ -z "${GITHUB_REPOSITORY:-}" ]; then
  echo "::error::缺少 GITHUB_TOKEN 或 GITHUB_REPOSITORY 环境变量"
  exit 2
fi

SITE=/tmp/site
rm -rf "$SITE"
mkdir -p "$SITE"

# 1. 根目录静态页面与分片数据 JS
for f in index.html live.html fund_dashboard_*.js; do
  if [ -f "$f" ]; then
    cp -a "$f" "$SITE/"
  fi
done

# 2. web/（CFTC 面板、ETF 份额看板、前端 vendor 依赖等）
if [ -d "web" ]; then
  mkdir -p "$SITE/web"
  rsync -a --exclude='*.tmp' --exclude='__pycache__' web/ "$SITE/web/"
fi

# 3. report/ 仅携带 HTML 周报（页面日历链接目标），不带中间缓存
if [ -d "report" ]; then
  mkdir -p "$SITE/report"
  find report -maxdepth 1 -type f -name '*.html' -exec cp -a {} "$SITE/report/" \;
fi

# 4. data/ 仅携带盘中行情快照 live_quotes.json
if [ -f "data/live_quotes.json" ]; then
  mkdir -p "$SITE/data"
  cp -a "data/live_quotes.json" "$SITE/data/"
fi

if [ ! -f "$SITE/index.html" ]; then
  echo "::error::发布目录缺少 index.html，中止发布"
  exit 1
fi

# 关掉 Jekyll：分支部署默认会跑 Jekyll 构建，纯静态产物无需构建
touch "$SITE/.nojekyll"

cd "$SITE"
git init -q
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git checkout -q -b gh-pages
git add -A
git commit -q -m "deploy: ${label} $(date -u +%Y-%m-%dT%H:%M:%SZ)"
git push -f "https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" gh-pages
echo "✅ 已发布到 gh-pages（$(du -sh "$SITE" | cut -f1)）"
