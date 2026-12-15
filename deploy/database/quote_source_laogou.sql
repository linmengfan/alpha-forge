-- 将行情服务指向老狗数据广州腾讯云后端（可在已有库上执行）。
-- 注册 / API Key：仍走正规门面域名 https://www.laogoudata.cn/
-- HTTP 调用：origin + /api/v2/... → http://134.175.45.143:9000/api/v2/...（直连，不绕 CF）
-- base_url 存站点根（不要写 /api）；新代码会兼容尾部 /api，旧代码直接拼接 /api/v2。
BEGIN;
INSERT INTO public.quote_source(id, base_url, updated_at)
VALUES (1, 'http://134.175.45.143:9000', CURRENT_TIMESTAMP)
ON CONFLICT (id) DO UPDATE SET base_url=EXCLUDED.base_url, updated_at=EXCLUDED.updated_at;
COMMIT;
