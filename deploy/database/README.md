# 数据库脚本

| 文件 | 用途 |
|---|---|
| `standalone_public.sql` | **开源独立部署**（推荐）：只建 `public` 行情表 + `af_*`，无多 schema。独立应用启动时也会自动执行同内容（`stock_shared/standalone_schema.sql`，已存在则跳过） |
| `quote_source_laogou.sql` | 将 `public.quote_source` 指向 `https://www.laogoudata.cn/api`（注册门户为站点根） |
| `schema.sql` / `views.sql` / `half_hour.sql` / `watch_access.sql` | 与 Java 共库现网：创建/升级 `tickflow`、`alpha_forge` |

开源安装：

独立应用在 `AF_SCHEMA_MODE=standalone`（默认）启动时会自动执行同内容 DDL（`CREATE IF NOT EXISTS`）。
应用数据库角色需要对 `public` 有 `CREATE` 权限，例如：

```sql
GRANT CONNECT ON DATABASE lijin TO app_user;
GRANT USAGE, CREATE ON SCHEMA public TO app_user;
```

也可手动预建：

```bash
psql -d lijin -v ON_ERROR_STOP=1 -f standalone_public.sql
```

运行时默认 `AF_SCHEMA_MODE=standalone`。现网共库必须设置 `AF_SCHEMA_MODE=shared`（跳过自动市场 DDL）。
