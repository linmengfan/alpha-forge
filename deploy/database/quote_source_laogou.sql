-- 将行情服务指向老狗数据（可在已有库上执行）。
-- 注册 / API Key：https://www.laogoudata.cn/
-- HTTP 调用：origin + /api/v2/... → https://www.laogoudata.cn/api/v2/...
-- base_url 存站点根（不要写 /api）；新代码会兼容尾部 /api，旧代码直接拼接 /api/v2。
BEGIN;
INSERT INTO public.quote_source(id, base_url, updated_at)
VALUES (1, 'https://www.laogoudata.cn', CURRENT_TIMESTAMP)
ON CONFLICT (id) DO UPDATE SET base_url=EXCLUDED.base_url, updated_at=EXCLUDED.updated_at;
COMMIT;
