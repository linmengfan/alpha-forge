# 砺金

A 股研究工作台：行情看板、自选、选股、回测、财务，以及趋势对话。程序先用本地行情算出证据和分数，模型只负责解释。

趋势对话可以查看当前股票的主力净流入，判断近端涨幅是一日游还是主力经常做，并在研究模型为 DeepSeek 时搜索该股票的新闻、公告和涨跌原因。搜索摘要不改变趋势分数，也不构成投资建议。

许可为 MIT：代码可自由用于任何目的，包括商用、闭源、修改和再分发，无需额外授权，仅需保留版权声明。上游说明与授权边界见 [NOTICE](NOTICE)。

## 别人拿到仓库后怎么跑

需要 Docker，以及两个可选密钥：

- 行情：[老狗数据](https://www.laogoudata.cn/) 的 API Key。没有密钥时页面能打开，实时行情拉不下来。
- 趋势对话：兼容 OpenAI 的接口。要使用网页搜索，研究模型填 DeepSeek，地址使用 `https://api.deepseek.com`。

在仓库根目录：

```bash
cp .env.example .env
```

编辑 `.env`，至少改掉 `AUTH_PASSWORD`，并填上 `STOCK_QUOTE_API_KEY`。然后：

```bash
docker compose up -d --build
```

浏览器打开 http://127.0.0.1:3018 ，用 `.env` 里的 `AUTH_PASSWORD` 登录。这个密码只在第一次启动、还没有 `data/user_data/auth.json` 时写入；之后改密码在页面里进行，再改环境变量不会覆盖已有密码。

行情密钥也可以登录后在设置页保存，保存在数据卷里，不必写进镜像。研究模型同样在设置页配置。DeepSeek 的网页搜索使用这一份研究模型密钥，调用官方 `https://api.deepseek.com/v1/tools/search`。

数据在两个 Docker 卷里：`lijin-pg` 是 PostgreSQL，`lijin-data` 是行情文件和登录、模型配置。删除卷会清掉本机数据。

这是给你自己电脑或自己的服务器用的。默认数据库口令只适合本机。端口不要直接暴露到公网；若要对外，请先改掉 `.env` 和 `docker-compose.yml` 里的数据库口令，并在前面加一层 HTTPS 反向代理。

查看状态和日志：

```bash
docker compose ps
docker compose logs -f web
```

健康检查：`curl -fsS http://127.0.0.1:3018/health`。

## 不用 Docker，在本机分别启动

需要 Python 3.12、[uv](https://docs.astral.sh/uv/)、Node.js 20、pnpm 9.10.0，以及一个空的 PostgreSQL 16 数据库。

```bash
createdb lijin
psql -d lijin -v ON_ERROR_STOP=1 -f deploy/database/standalone_public.sql
```

数据库角色需要对 `public` 有 `CREATE`。不手动执行 SQL 也可以：保持 `AF_SCHEMA_MODE=standalone`（默认值），程序启动时会自己建表。

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ../backend
uv sync --frozen --extra dev
```

```bash
export STOCK_SHARED_DSN='postgresql://lijin:口令@127.0.0.1:5432/lijin'
export AF_SCHEMA_MODE=standalone
export DATA_DIR="$PWD/../data"
export AUTH_PASSWORD='换成你的登录密码'
export STOCK_QUOTE_API_KEY='老狗的 Key'
export AI_BASE_URL='https://api.deepseek.com'
export AI_MODEL='deepseek-chat'
export AI_API_KEY='DeepSeek 的 Key'
uv run uvicorn app.main:app --host 127.0.0.1 --port 3018
```

打开 http://127.0.0.1:3018 。Windows PowerShell 把 `export` 换成 `$env:变量名 = '值'`。

改前端时另开一个终端，不必每次都重新构建：

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm exec vite --host 127.0.0.1 --port 3011
```

开发地址是 http://127.0.0.1:3011 ，接口会代理到 `127.0.0.1:3018`。后端不在本机时设置 `BACKEND_PORT`。

后端测试：

```bash
cd backend
uv run pytest tests/test_trend_agent.py tests/test_overview_indices.py -q
```

## 环境变量

| 变量 | 作用 |
| --- | --- |
| `STOCK_SHARED_DSN` | PostgreSQL 连接串。独立部署只使用这一个库的 `public` |
| `AF_SCHEMA_MODE` | 默认 `standalone`，表名是 `af_*`。只有和旧的 Java 系统共用已有库时才设为 `shared` |
| `DATA_DIR` | 行情文件、登录和模型配置的目录 |
| `AUTH_PASSWORD` | 首次启动的登录密码 |
| `STOCK_QUOTE_API_KEY` | 老狗行情密钥。页面里保存的值优先于环境变量 |
| `STOCK_QUOTE_BASE_URL` | 默认 `http://134.175.45.143:9000`（广州后端直连）；注册/API Key 仍走 `https://www.laogoudata.cn/` |
| `AI_BASE_URL` / `AI_MODEL` / `AI_API_KEY` | 趋势对话模型。网页搜索要求这是 DeepSeek |

示例见 [.env.example](.env.example)。`.env`、`data/` 和 `.private/` 已在 `.gitignore` 中，不要提交。

## 仓库里不要公开的内容

维护者自己的服务器记录（机器地址、SSH 登录方式、发布步骤、真实凭据）不属于本仓库，请勿提交到公开仓库。给使用者的启动文件是根目录的 `docker-compose.yml`，示例配置是 `.env.example`；`.env`、`.private/`、`data/` 均已在 `.gitignore` 中忽略。任何真实密码、API Key 和服务器路径只应保存在本机私密目录，不要写入本仓库的任一提交。
