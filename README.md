# OneBot 群发面板

给 [OneBot v11](https://github.com/botuniverse/onebot-11) 用的自托管群发面板：浏览器里勾选 QQ 群和好友，批量发送文本消息，带模板、任务队列、发送记录。

纯 Python 标准库实现，零第三方依赖，单文件 SQLite，电脑 / 手机浏览器都能用，x86_64、arm64、armv7（如玩客云）都能跑。

![界面截图](docs/screenshot.png)

## 功能

- **目标管理**：从 OneBot 一键同步群列表和好友列表，按群 / 好友分组勾选，支持搜索、全选
- **群发任务**：逐条发送，可设每条间隔；随时停止（剩余项标为跳过）；实时进度和逐条结果（retcode）
- **模板**：保存常用文案，一键填入发送框
- **发送记录**：历史任务列表 + 明细，可删除、可清空
- **设置**：面板里直接改 OneBot HTTP 地址和 token，「测试连接」看当前登录 QQ
- **独立后台**：不再依赖某个具体实现，任何 OneBot v11 HTTP 服务都能接（NapCat、Lagrange、SnowLuma 等）
- **多架构**：纯 Python，无架构相关代码；官方 Dockerfile 支持 amd64 / arm64 / armv7

## 快速开始

需要 Python 3.8+。

### 方式一：一键安装脚本（Linux / Armbian）

```bash
bash install.sh                                 # 默认装到 /opt/snowluma/panel，端口 8090，systemd 服务 snowluma-panel
PANEL_PORT=8091 PANEL_PASS=你的密码 bash install.sh
```

没有 systemd 时会用 nohup 后台启动，日志在 `/var/log/snowluma-panel.log`。

### 方式二：Docker

```bash
docker compose up -d --build
# 或者
docker build -t onebot-broadcast-panel .
docker run -d --name onebot-panel -p 8090:8090 -v $PWD/data:/data \
  -e PANEL_PASS=你的密码 onebot-broadcast-panel
```

armv7 设备上直接 `docker build` 即可（基础镜像 `python:3.11-slim-bookworm` 自带 `linux/arm/v7`）；在 x86 上交叉构建：`docker build --platform linux/arm/v7 -t onebot-broadcast-panel:armv7 .`

### 方式三：直接运行

```bash
PANEL_PORT=8090 PANEL_PASS=你的密码 python3 server.py
```

然后打开 `http://<主机IP>:8090`，默认账号 `admin`。

## 使用流程

1. **设置**：填 OneBot HTTP 地址（如 `http://127.0.0.1:3000`）和 access token → 保存 → 测试连接
2. **目标**：点「同步名单」→ 勾选要发的群 / 好友
3. **发送**：写内容（或从模板填入）→ 设间隔 → 开始群发，可随时停止
4. **记录**：回看每次任务和逐条结果

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| PANEL_PORT | 8090 | 监听端口 |
| PANEL_HOST | 0.0.0.0 | 监听地址 |
| PANEL_USER | admin | HTTP Basic 用户名 |
| PANEL_PASS | admin | HTTP Basic 密码（**部署后请务必修改**） |
| PANEL_DB | 脚本目录/panel.db | SQLite 数据库路径 |
| PANEL_HTML | 脚本目录/index.html | 前端页面路径 |

## 接口

全部接口走 HTTP Basic 认证，JSON。前端就是这套接口的第一个客户端。

### GET

| 路径 | 返回 |
|---|---|
| `/api/overview` | `{ok, groups, friends, last_sync, running_task, onebot_url, has_token, version, arch}` |
| `/api/settings` | `{ok, onebot_url, onebot_token}` |
| `/api/targets` | `{ok, groups:[{id,kind,target_id,name,sub}], friends:[...], last_sync}` |
| `/api/templates` | `{ok, templates:[{id,title,content,updated_at}]}` |
| `/api/tasks?limit=50` | `{ok, tasks:[...]}` 时间倒序 |
| `/api/tasks/<id>` | `{ok, task:{...}, items:[...]}` |
| `/api/active` | `{ok, task_id}` 运行中任务 id 或 null |

### POST（body 为 JSON）

| 路径 | body | 说明 |
|---|---|---|
| `/api/settings` | `{onebot_url, onebot_token}` | 保存 OneBot 地址与 token |
| `/api/settings/test` | `{onebot_url?, onebot_token?}` | 不传用已存值；调 `get_login_info`，返回 `{ok,user_id,nickname}` |
| `/api/sync` | `{}` | 调 `get_group_list` + `get_friend_list` 全量覆盖联系人 |
| `/api/send` | `{content, delay, targets:["g:111","f:222"]}` | 建任务入队，返回 `{ok, task_id, total}`；后台逐条发送，`delay` 为间隔秒数 |
| `/api/tasks/<id>/stop` | `{}` | 停止任务，剩余 pending 项置 skipped |
| `/api/tasks/<id>/delete` | `{}` | 删除任务及明细 |
| `/api/templates/save` | `{id?, title, content}` | 无 id 新建，有 id 更新，返回 `{ok, id}` |
| `/api/templates/delete` | `{id}` | 删除模板 |
| `/api/history/clear` | `{}` | 清空任务记录 |

示例：

```bash
# 发一条：给群 123456 和好友 10001
curl -u admin:你的密码 -X POST http://127.0.0.1:8090/api/send \
  -H 'Content-Type: application/json' \
  -d '{"content":"今晚八点开黑","delay":1,"targets":["g:123456","f:10001"]}'
```

## OneBot 兼容性

只用到 OneBot v11 HTTP 的 5 个接口：`get_login_info`、`get_group_list`、`get_friend_list`、`send_group_msg`、`send_private_msg`。

请求为 `POST {onebot_url}/{action}`，带 `Authorization: Bearer <token>`（token 为空则不带），返回 `{status, retcode, data}`，`retcode == 0` 视为成功。

## 注意

- 面板只做「按 OneBot 接口发送」，账号风控、限速等由后端和发送间隔决定，别一次发太猛
- 面板默认没有 HTTPS，别把 Basic 密码裸奔在公网上：放内网、加防火墙 / 反代，或至少改掉默认密码
- armv7 设备只能跑面板本身；QQ 协议端（基于 Linux QQ 的一套）没有 armhf 版本，需要部署在别的机器上，在设置页填它的地址

## 许可

本项目采用 [CC BY 4.0](LICENSE) 许可：可以自由复制、修改、商用、再分发，只要保留署名。

作者：<your-github-name>
