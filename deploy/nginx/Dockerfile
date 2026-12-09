# 生产 Web 镜像：Node 构建前端静态资源，Nginx 托管 dist 并反代后端
# 构建上下文为仓库根目录：
#   docker build -f deploy/nginx/Dockerfile -t gams-web:0.1.0 .

ARG NODE_VERSION=22

# ---------- 前端构建 ----------
FROM node:${NODE_VERSION}-alpine AS web-builder

WORKDIR /web

# 先只拷依赖清单，依赖层可缓存
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# ---------- 运行阶段 ----------
FROM nginx:1.27-alpine

COPY deploy/nginx/gams.conf /etc/nginx/conf.d/default.conf:ro
COPY --from=web-builder /web/dist /usr/share/nginx/html
