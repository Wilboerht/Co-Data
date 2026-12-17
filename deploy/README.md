# Co-data 公网部署（Nginx + systemd）

这是一份面向 Ubuntu/Debian 的单机部署示例。应用只监听 `127.0.0.1:8501`，由 Nginx 负责 HTTPS 和公网入口。

当前生产实例：`https://infco.wilboerht.com`（Ubuntu 26.04，代码 `/opt/codata`，数据 `/opt/codata/data`，备份 `/var/backups/codata`，邮件密钥 `/etc/codata/email.key`）。

## 1. 准备服务器

安装 Python 3.11+、[uv](https://docs.astral.sh/uv/)、Node.js 22+/npm 10+、Nginx、certbot：

```bash
sudo apt update
sudo apt install -y python3 python3-venv nodejs npm git rsync curl ufw nginx certbot python3-certbot-nginx
# uv 以 codata 用户安装，见下方
```

> Ubuntu 26.04 自带的 `npm` 可能是 9.x，而前端要求 npm >= 10。安装后执行 `npm -v`，低于 10 时运行 `sudo npm install -g npm@10` 并重新登录或执行 `hash -r`。

创建一个专用系统用户：

```bash
sudo useradd --system --create-home --home-dir /opt/codata --shell /usr/sbin/nologin codata
sudo chown codata:codata /opt/codata
sudo -u codata bash -lc 'curl -LsSf https://astral.sh/uv/install.sh | sh'
sudo chown -R root:root /opt/codata
```

把项目同步到 `/opt/codata`。由于 `/opt/codata` 已经包含 `uv` 的 `.local/`，先 clone 到临时目录再同步；代码和前端构建保持 root 只读，只把运行数据与 `.env` 交给服务用户：

```bash
git clone https://github.com/Wilboerht/Co-Data.git /tmp/codata-src
sudo rsync -a /tmp/codata-src/ /opt/codata/
sudo chown -R root:root /opt/codata
rm -rf /tmp/codata-src

sudo mkdir -p /opt/codata/data
sudo chown -R codata:codata /opt/codata/data
```

服务器无法直连 GitHub 时，可在本地执行 `git bundle create codata.bundle --all`，上传后 `git clone /tmp/codata.bundle /tmp/codata-src` 再同步。

## 2. 安装依赖并构建前端

```bash
cd /opt/codata
sudo /opt/codata/.local/bin/uv sync --frozen
sudo npm --prefix /opt/codata/frontend ci
sudo npm --prefix /opt/codata/frontend run build

ls -l /opt/codata/frontend/dist/index.html
```

`index.html` 必须存在，否则后端会返回 503。`uv sync` 走 PyPI 较慢时，可临时设置 `export UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`；`npm ci` 慢时可先 `npm config set registry https://registry.npmmirror.com`。

## 3. 配置 .env

```bash
sudo cp .env.example .env
sudo chown codata:codata .env
sudo chmod 600 .env
sudo -u codata nano .env
```

至少配置一个采集服务商：

```dotenv
DATAFLOW_HOST=https://dataflowserver.org
DATAFLOW_TOKEN=你的-token
DATAFLOW_ALLOWED_HOSTS=dataflowserver.org

# 可选：Rnote 备用小红书服务商
RNOTE_HOST=https://rnote.dev
RNOTE_API_KEY=
RNOTE_ALLOWED_HOSTS=rnote.dev

# 可选：其他小红书/抖音 API（不配置则不启用）
EVERYINFRA_API_KEY=
TIKHUB_API_KEY=
JUSTONEAPI_TOKEN=
SOCIALDATAX_API_KEY=
REDFOX_API_KEY=

CODATA_ALLOWED_HOSTS=codata.example.com
CODATA_ALLOWED_ORIGINS=https://codata.example.com
CODATA_PUBLIC_URL=https://codata.example.com
CODATA_COOKIE_SECURE=true
CODATA_ENABLE_DOCS=false
CODATA_PROVIDER_TRUST_ENV=false
```

`CODATA_ALLOWED_HOSTS` 和 `CODATA_ALLOWED_ORIGINS` 必须和实际域名完全一致，否则 Host/Origin 校验会返回 400/403。`DATAFLOW_ALLOWED_HOSTS` / `RNOTE_ALLOWED_HOSTS` 是出站服务商域名白名单，不要把文档域名当成 API host。

`CODATA_ROOT` 和 `CODATA_ENV_FILE` 不是 `.env` 项：它们在进程启动时读取，必须在 `codata.service` 的 `Environment=` 中设置（示例 unit 已经包含）。`CODATA_ROOT` 写进 `.env` 不会生效。

自动发件需要独立的 SMTP 密码加密密钥（密钥文件放在 `/etc/codata/`，但 `codata-admin backup` 会自动把它复制进备份目录；备份目录同时包含数据库、`.env` 和密钥，请把它当作敏感数据整体加密保管和限制访问）：

```bash
sudo install -d -m 750 -o codata -g codata /etc/codata
sudo -u codata env CODATA_EMAIL_KEY_FILE=/etc/codata/email.key \
  /opt/codata/.venv/bin/codata-admin email-key --init
sudo chown root:codata /etc/codata /etc/codata/email.key
sudo chmod 750 /etc/codata
sudo chmod 640 /etc/codata/email.key
```

`codata.service` 已经设置 `CODATA_EMAIL_KEY_FILE`。自动发件 worker 运行在 `codata-web` 进程内，请保持单实例；服务器需要能访问所选 SMTP 的 465/587 端口，日志在 `data/logs/email_worker.log`。首次保存发件账号时如果密钥不存在会自动生成；恢复备份时会同步恢复备份中的 `email.key` 并尽量保留目标文件原有权限（例如 `root:codata 0640`）。密钥丢失后无法解密已保存的 SMTP 密码，只能恢复原密钥或重新添加发件账号。

对外发信前可以设置 `CODATA_PUBLIC_URL`（例如 `https://codata.example.com`），也可以由管理员在「自动发件」页面的「发信准备」卡片直接填写保存（写入 `data/runtime.env` 并立即生效，无需重启）；worker 会据此生成带随机令牌的退订链接、`List-Unsubscribe` 头和公司签名 Logo 的 HTTPS 地址。留空或不是有效的公网 HTTPS 地址（localhost、内网 IP、带路径/参数的地址都会被拒绝；本地 HTTP 调试需显式开启 `CODATA_ALLOW_PRIVATE_PUBLIC_URL=true`）时自动发件会被 API 和 worker 禁用。公司签名 Logo 存放在 `data/email_assets/`，备份和恢复时请一并保留。冷却分别由 `CODATA_EMAIL_COOLDOWN_DAYS`（邮箱，默认 30）和 `CODATA_EMAIL_CREATOR_COOLDOWN_DAYS`（达人，默认 90）控制。worker 心跳超过 2 分钟会显示在任务页，便于发现进程未启动或卡死。

在线更新的令牌保存到 `data/runtime.env`，启动时覆盖基础 `.env` 中的同名配置。该文件由 `codata` 用户写入，systemd 只需开放 `data/`；基础 `.env` 和代码可以保持只读。备份时必须同时包含 `.env` 与 `data/runtime.env`。

## 3.1 从已有 Windows 实例迁移数据（可选）

全新部署跳过本节。迁移前先在新服务器完成第 1、2 步（同一版本代码），停掉旧面板并确保没有运行中的采集任务，然后在旧 Windows 机器上打包：

```powershell
cd C:\Users\hongk\Desktop\Co-data
uv run codata-admin backup --out D:\codata-migrate
```

备份包含 `codata.sqlite`、`.env`、`runtime.env`（如果存在）、`cooperation_attachments/`、`email_assets/` 和 `raw/`。`email.key` 不在备份里：如果旧实例配置过 SMTP 账号，必须找到原来的密钥文件（Windows 默认在 `%APPDATA%\codata\email.key`）一并迁移；如果没有任何 SMTP 账号，可以跳过并在新服务器上按第 3 节初始化新密钥。配置过 SMTP 账号但丢失密钥时，数据库里的 SMTP 密码无法解密，只能删除账号重新添加。

在 Windows 上上传：

```powershell
scp -r "D:\codata-migrate\codata-YYYYMMDD-HHMMSS-xxxxxx" root@SERVER_IP:/tmp/
# 如果有 email.key 也一并上传：scp "实际路径\email.key" root@SERVER_IP:/tmp/email.key
```

在服务器上收紧权限并校验：

```bash
chmod -R go-rwx /tmp/codata-YYYYMMDD-HHMMSS-xxxxxx
/opt/codata/.venv/bin/codata-admin backup-verify --path /tmp/codata-YYYYMMDD-HHMMSS-xxxxxx
```

`backup-verify` 输出必须包含 `"ok": true`。恢复前先准备邮件密钥：

```bash
# 迁移了旧 email.key 时（/tmp/email.key 替换为实际路径）
sudo install -d -m 750 -o codata -g codata /etc/codata
sudo install -m 640 -o root -g codata /tmp/email.key /etc/codata/email.key
# 没有旧密钥且需要自动发件时，恢复后按第 3 节执行 email-key --init
```

恢复（服务尚未启动时无需 stop）：

```bash
sudo env CODATA_ROOT=/opt/codata \
  CODATA_ENV_FILE=/opt/codata/data/runtime.env \
  CODATA_EMAIL_KEY_FILE=/etc/codata/email.key \
  /opt/codata/.venv/bin/codata-admin restore --from /tmp/codata-YYYYMMDD-HHMMSS-xxxxxx --yes

sudo chown -R codata:codata /opt/codata/data
sudo chown codata:codata /opt/codata/.env
sudo chmod 600 /opt/codata/.env
```

`restore` 会恢复数据库、`.env`、`runtime.env`、合作附件和邮件签名资源，也会覆盖 `.env`，所以域名相关配置要在恢复之后再按第 3 节修改。如果恢复时提示“备份的邮件加密密钥指纹与当前密钥不一致”，先解决密钥再启动服务。

Windows 写出的 `.env` 是 CRLF 换行，而 systemd 的 `EnvironmentFile` 不会去掉 `\r`，会导致 token 带尾部回车、所有 API 调用失败。恢复后先转换：

```bash
sudo sed -i 's/\r$//; 1s/^\xEF\xBB\xBF//' /opt/codata/.env
sudo sed -i 's/\r$//' /opt/codata/data/runtime.env 2>/dev/null || true
sudo chown codata:codata /opt/codata/.env
sudo chmod 600 /opt/codata/.env
```

然后按第 3 节修改 `CODATA_ALLOWED_HOSTS`、`CODATA_ALLOWED_ORIGINS`、`CODATA_PUBLIC_URL`、`CODATA_COOKIE_SECURE` 等域名项。已有用户账号，跳过第 4 节，继续第 5 节启动服务。最后清理临时文件：

```bash
sudo rm -rf /tmp/codata-* /tmp/email.key
```

## 4. 创建管理员

应用没有自助注册，首个管理员通过 CLI 创建：

```bash
cd /opt/codata
sudo -u codata .venv/bin/codata-admin create-admin --username admin
```

会交互式要求输入密码（至少 8 个字符）。后续用户可以在页面「用户管理」中创建，也可以使用同一 CLI 重置密码。

## 5. 启动服务

```bash
sudo cp /opt/codata/deploy/codata.service /etc/systemd/system/codata.service
sudo systemctl daemon-reload
sudo systemctl enable --now codata
sudo systemctl status codata
```

## 6. 配置 Nginx 和证书

先用 HTTP-only 配置完成 ACME 验证，再启用完整 HTTPS 配置：

```bash
sudo mkdir -p /var/www/certbot
sudo tee /etc/nginx/conf.d/codata.conf >/dev/null <<'EOF'
server {
    listen 80;
    server_name codata.example.com;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 404; }
}
EOF
sudo nginx -t && sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/certbot -d codata.example.com \
  --deploy-hook "systemctl reload nginx"
```

证书签发后换用完整配置：

```bash
sudo cp /opt/codata/deploy/nginx-codata.conf.example /etc/nginx/conf.d/codata.conf
sudo nano /etc/nginx/conf.d/codata.conf   # 改域名和证书路径
sudo nginx -t && sudo systemctl reload nginx
sudo certbot renew --dry-run
```

确认只开放 80/443：

```bash
sudo ufw allow 'Nginx Full'
sudo ufw enable
sudo ufw status
```

不要开放 `8501`。应用的服务单元已经绑定到 `127.0.0.1`。

## 7. 账户与权限

- 所有用户共享同一批轮次、达人、关键词；个人账号用于登录、责任归属和审计。
- `admin` 可以管理用户、修改 DataFlow/Rnote token；`member` 只能使用业务功能和修改自己的密码。
- 登录后右上/侧栏用户菜单可以修改密码、退出登录。
- 用户管理页可以创建账号、切换角色、停用账号、重置密码、注销会话。
- 审计日志在 `audit_log` 表中（登录、用户管理、token 更新等）。

### 账户权限补充

- 新建用户或管理员重置密码后，用户首次登录会强制修改密码。
- 新用户默认没有发起采集权限；管理员在「用户管理」中开启“允许发起采集”。
- 新用户默认只能查看线索；需要新增或编辑线索时，管理员在「用户管理」中开启“允许维护线索”。采集权限与线索权限相互独立。
- 无采集权限的账号看不到采集任务、关键词、系统设置及轮次名称；任务、关键词、服务商和成本数据会脱敏，但轮次状态、时间等基础字段仍会返回给共享看板使用。
- 校验/转换线索需要“采集权限 + 线索权限”同时开启；只能处理自己负责或未分配的线索。
- `CODATA_MAX_ACTIVE_JOBS` 控制全局同时运行的采集任务数，默认 2。

## 8. 备份与升级

备份（使用 SQLite 在线备份，服务无需长时间停机）：

```bash
sudo install -d -m 700 -o codata -g codata /var/backups/codata
sudo -u codata env CODATA_ROOT=/opt/codata \
  CODATA_ENV_FILE=/opt/codata/data/runtime.env \
  CODATA_EMAIL_KEY_FILE=/etc/codata/email.key \
  /opt/codata/.venv/bin/codata-admin backup --out /var/backups/codata
```

合作附件存放在 `data/cooperation_attachments/`，原始响应存放在 `data/raw/`，邮箱 Logo 存放在 `data/email_assets/`；`codata-admin backup` 会同时备份数据库、`.env`、`data/runtime.env`、附件、Logo、`raw` 和邮件加密密钥 `email.key`，并生成带 SHA-256 校验和的 `manifest.json`。`codata-admin backup-verify --path <备份目录>` 可随时校验；`codata-admin status` 查看数据库/任务/备份/磁盘状态；`codata-admin config-check` 报告 Host/Origin/Cookie 的危险组合。备份目录包含完整凭据和密钥，请按敏感数据整体保护，必要时额外加密归档。

### 自动备份（cron）

```bash
sudo install -d -m 700 -o codata -g codata /var/backups/codata
sudo crontab -u codata -e
```

加入：

```cron
0 3 * * * cd /opt/codata && CODATA_ROOT=/opt/codata CODATA_ENV_FILE=/opt/codata/data/runtime.env CODATA_EMAIL_KEY_FILE=/etc/codata/email.key .venv/bin/codata-admin backup --out /var/backups/codata >> data/logs/backup.log 2>&1
0 4 * * 0 find /var/backups/codata -maxdepth 1 -mtime +30 -exec rm -rf {} +
```

cron 环境中必须显式设置 `CODATA_ENV_FILE`，否则 `data/runtime.env` 不会进入备份。配置后以 `codata` 用户手动执行一次相同命令确认备份成功；备份已自动包含 `email.key`，备份目录需限制访问权限并建议异地保管。`/var/backups/codata` 不在应用内置清理任务范围内，请保留上面的 cron 清理规则或定期人工清理。

恢复时先停服务，并使用与 systemd 相同的环境变量以 root 执行（恢复过程会保留原目录/文件属主，自动备份当前数据库、校验 manifest/schema、清理 WAL/SHM，并恢复 `codata.sqlite`、`.env`、`data/runtime.env`、`data/cooperation_attachments/` 和 `data/email_assets/`）：

```bash
sudo systemctl stop codata
sudo env CODATA_ROOT=/opt/codata \
  CODATA_ENV_FILE=/opt/codata/data/runtime.env \
  CODATA_EMAIL_KEY_FILE=/etc/codata/email.key \
  /opt/codata/.venv/bin/codata-admin restore --from /var/backups/codata/codata-YYYYMMDD-HHMMSS-xxxxxx --yes
sudo chown -R codata:codata /opt/codata/data
sudo chown codata:codata /opt/codata/.env
sudo chmod 600 /opt/codata/.env
sudo systemctl start codata
curl -fsS -H "Host: codata.example.com" http://127.0.0.1:8501/api/health
```

恢复前先运行 `codata-admin backup-verify --path <备份目录>` 确认 `"ok": true`；`/etc/codata/email.key` 也会从备份同步恢复并尽量保留原文件权限（例如 `root:codata 0640`）。数据库、`.env`、`data/runtime.env`、`data/cooperation_attachments/`、`data/email_assets/` 和邮件加密密钥必须来自同一个备份目录，避免出现“有记录、缺文件”。

升级：

```bash
cd /opt/codata

# 1. 先备份（确认没有运行中的采集任务，或先取消并等待进程退出）
sudo -u codata env CODATA_ROOT=/opt/codata \
  CODATA_ENV_FILE=/opt/codata/data/runtime.env \
  CODATA_EMAIL_KEY_FILE=/etc/codata/email.key \
  /opt/codata/.venv/bin/codata-admin backup --out /var/backups/codata

# 2. 更新代码并重建
git pull
sudo /opt/codata/.local/bin/uv sync --frozen
sudo npm --prefix /opt/codata/frontend ci
sudo npm --prefix /opt/codata/frontend run build

# 3. 重启并验证
sudo systemctl restart codata
curl -fsS -H "Host: codata.example.com" http://127.0.0.1:8501/api/health
sudo journalctl -u codata -n 50 --no-pager
```

如果 `.env` 或 systemd unit 有新增配置项，先在 `.env` / `/etc/systemd/system/codata.service` 里补上再重启；修改 unit 后需要 `sudo systemctl daemon-reload`。

应用启动时如检测到 schema 版本升级，会在 `data/` 下自动生成 `codata.sqlite.bak-schema-v*` 备份后再迁移。默认保留 90 天内且最近 10 份的应用备份，启动时自动清理；可用 `CODATA_BACKUP_RETENTION_DAYS` 和 `CODATA_BACKUP_RETENTION_COUNT` 调整，0 表示对应规则不限制。先运行 `sudo -u codata /opt/codata/.venv/bin/codata-admin backups-prune` 查看待清理文件，确认后再加 `--apply`。

不要在同一份 SQLite 上启动多个 Uvicorn worker；如果后续需要多实例/高并发，再迁移到 Postgres 并把采集任务拆到独立 worker。

## 9. 后续接 SSO

用户表已经预留 `auth_source` 和 `external_id` 字段。后续接公司 SSO 时，建议保留现有 `users` 和角色/会话模型，只把登录入口替换为 OIDC 回调：
- OIDC 回调校验 `id_token` 后，根据 `external_id` 或邮箱查找/创建用户；
- 把 `auth_source` 设为 `oidc`；
- 继续复用现有的 session cookie、CSRF、角色和用户管理；
- 可以保留密码登录作为管理员应急入口，或完全关闭。
