# SPDX-License-Identifier: Apache-2.0
# 群发面板 v2.1 —— 多架构镜像（amd64 / arm64 / armv7）
#
# 在 armv7 设备（如玩客云）上直接构建：
#   docker build -t snowluma-panel:2.1 .
# 在 x86 电脑上交叉构建 armv7：
#   docker build --platform linux/arm/v7 -t snowluma-panel:2.1-armv7 .
# 运行：
#   docker run -d --name snowluma-panel -p 8090:8090 -v $PWD/data:/data \
#     -e PANEL_PASS=admin snowluma-panel:2.1
#
# 基础镜像 python:3.11-slim-bookworm 自带 linux/arm/v7、linux/arm64、linux/amd64 平台；
# 本 Dockerfile 没有任何 RUN 步骤，只做文件拷贝，纯 Python 标准库，无需编译。
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PANEL_HOST=0.0.0.0 \
    PANEL_PORT=8090 \
    PANEL_DB=/data/panel.db

WORKDIR /app
COPY server.py index.html /app/

VOLUME ["/data"]
EXPOSE 8090

CMD ["python", "/app/server.py"]
