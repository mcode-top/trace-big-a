#!/usr/bin/env bash
set -euo pipefail

# 服务器一键部署：
#   APP_DIR=/opt/trace-big-a PORT=3000 bash deploy.sh
#
# 首次运行会在 APP_DIR 克隆 GitHub 仓库；后续运行使用
# fast-forward 更新，不使用 git reset，避免覆盖服务器侧修改。

APP_DIR="${APP_DIR:-/opt/trace-big-a}"
REPO_URL="${REPO_URL:-https://github.com/mcode-top/trace-big-a.git}"
BRANCH="${BRANCH:-master}"
PORT="${PORT:-3000}"
OLD_CONTAINER="${OLD_CONTAINER:-btc-15m-spread-monitor}"

log() {
  printf '[deploy] %s\n' "$*"
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "请使用 root 或 sudo 运行" >&2
    exit 1
  fi
}

ensure_docker() {
  command -v docker >/dev/null 2>&1 || {
    echo "未安装 Docker" >&2
    exit 1
  }
  docker compose version >/dev/null 2>&1 || {
    echo "缺少 Docker Compose 插件" >&2
    exit 1
  }
}

prepare_source() {
  if [ -d "$APP_DIR/.git" ]; then
    log "更新代码：$APP_DIR"
    git -C "$APP_DIR" fetch origin "$BRANCH"
    git -C "$APP_DIR" merge --ff-only "origin/$BRANCH"
    return
  fi

  if [ -e "$APP_DIR" ] && [ -n "$(find "$APP_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "目录存在但不是 Git 仓库：$APP_DIR" >&2
    echo "请先确认并移走该目录，避免覆盖数据。" >&2
    exit 1
  fi

  log "克隆仓库：$REPO_URL"
  mkdir -p "$(dirname "$APP_DIR")"
  git clone --branch "$BRANCH" --depth 1 "$REPO_URL" "$APP_DIR"
}

prepare_env() {
  cd "$APP_DIR"
  if [ ! -f .env ]; then
    cp .env.example .env
    secret="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
    sed -i "s|^TRACE_SECRET=.*|TRACE_SECRET=${secret}|" .env
    sed -i "s|^TRACE_ADMIN_PASSWORD=.*|TRACE_ADMIN_PASSWORD=${password}|" .env
    chmod 600 .env
    log "已生成初始管理员密码：${password}"
    log "请立即保存该密码；后续可在 $APP_DIR/.env 修改。"
  fi

  mkdir -p data
  chown -R 10001:10001 data
}

stop_old_container() {
  if docker container inspect "$OLD_CONTAINER" >/dev/null 2>&1; then
    log "停止旧容器：$OLD_CONTAINER（保留容器和数据）"
    docker update --restart=no "$OLD_CONTAINER" >/dev/null
    docker stop "$OLD_CONTAINER" >/dev/null 2>&1 || true
  fi
}

deploy() {
  cd "$APP_DIR"
  export TRACE_HTTP_PORT="$PORT"
  log "构建并启动容器，端口：$PORT"
  docker compose up -d --build --remove-orphans

  log "等待健康检查"
  for _ in $(seq 1 30); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' trace-big-a 2>/dev/null || true)"
    if [ "$status" = "healthy" ]; then
      log "部署成功：http://$(hostname -I | awk '{print $1}'):${PORT}"
      return
    fi
    sleep 2
  done

  echo "健康检查未通过，最近日志：" >&2
  docker logs --tail 80 trace-big-a >&2 || true
  exit 1
}

require_root
ensure_docker
prepare_source
prepare_env
stop_old_container
deploy

