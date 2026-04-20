#!/bin/bash
# 在将本目录复制到独立路径后执行：初始化 git 并打发布标签（推送到 OpenRaiser/SeqStudio 前）
set -e
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")"/.. && pwd)"
cd "$ROOT"
if [ -d .git ]; then
  echo "已存在 .git，跳过 git init"
else
  git init
  git add -A
  if git diff --cached --quiet; then
    echo "无暂存变更，跳过 commit"
  else
    git commit -m "Initial public SeqStudio release"
  fi
  git branch -M main 2>/dev/null || true
fi
VER="$(tr -d '[:space:]' < RELEASE_VERSION 2>/dev/null || echo v1.0.0)"
if git rev-parse "$VER" >/dev/null 2>&1; then
  echo "标签 $VER 已存在"
else
  git tag -a "$VER" -m "SeqStudio release ($VER)"
  echo "已创建附注标签: $VER"
fi
echo "下一步: git remote add origin https://github.com/OpenRaiser/SeqStudio.git && git push -u origin main && git push origin $VER"
