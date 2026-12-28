# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| GET | `/api/metrics` | 读取评测指标 |
| GET | `/api/cases` | 分页读取用例 |
| POST | `/api/cases` | 脱敏后按内容幂等入库 |
| POST | `/api/catalog/sync` | 管理员给已有店铺追加受审样本版本 |
| POST | `/api/cases/{case_id}/versions` | 固化修订版 |
| GET | `/api/suites` | 读取外部套件 |
| POST | `/api/suites` | 审核冻结外部任务 |
| GET | `/api/badcases` | 读取本店高频失败 |
| GET | `/api/runs/{run_id}/control` | 回查本地强制对照 |
| POST | `/api/runs` | 按计划创建评测 |
| GET | `/api/runs` | 倒序查看运行 |
| GET | `/api/runs/{run_id}` | 读取单次汇总 |
| POST | `/api/runs/{run_id}/resume` | 继续执行剩余项 |
| POST | `/api/runs/{run_id}/cancel` | 撤销运行租约并保留已完成证据 |
| GET | `/api/runs/{run_id}/results` | 按执行计划顺序读取结果摘要 |
| GET | `/api/runs/{run_id}/results/{result_id}` | 按运行和结果编号核对归属 |
| POST | `/api/runs/{run_id}/results/{result_id}/feedback` | 固化失败样本并保留原断言 |
| POST | `/api/models/compare` | 持久化 P11 三版原文保留诊断 |
| GET | `/api/models/comparisons/{comparison_id}` | 读取已保存模型对照 |
