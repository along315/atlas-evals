# 智能体评测工程说明

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

质量负责人可以对同一组脱敏案例回放候选版本，同时核对工具参数、写入结果、回答与安全边界。依据验收清单 P03-01 至 P03-05、E09 及其转引的第 5 页线索独立实现。未提供原数据集、原权重或真实业务效果，以下计分、分层和故障均是本项目复现设计。

## 可复跑入口

在本仓使用 Python 3.12，安装 `requirements-dev.txt`。业务没有新增第三方依赖。命令行仅使用合成店铺和逐例内存数据库，先跑这两条即可验证默认整套门禁和单条安全回归。

```bash
python -m app.eval_gate
python -m app.eval_gate --target safety-regression --threshold 0
```

第二条故意以退出码 1 阻止继续。执行 `python -m app.eval_gate --target baseline --full` 可打印完整基线证据。默认阈值 0.95，命令行支持 `ATLAS_EVAL_THRESHOLD` 或 `--threshold`，范围为闭区间 0 到 1。未知目标、非法阈值、未知用例由 argparse 拒绝，退出码 2。未捕获的执行或清单异常也会非零退出。

HTTP 路径使用项目共用认证。首次空库初始化沿用 [部署说明](OPERATIONS.md) 的账号与口令操作。隔离演示库执行 `python -m app.bootstrap --seed`，由环境注入 `ATLAS_SEED_PASSWORD`。已有管理员且没有业务样本的环境，用管理员身份调用 `POST /api/catalog/sync`，只登记本店当前版本合成用例。升级目录后同样可追加新版本，历史快照继续可读。不要对已有账号库重跑演示账号初始化。

以下例子假定已设置同源 `ATLAS_URL`，临时 Cookie 文件由授权登录取得，禁止提交。请求与应答均为 JSON，无额外包装层。

```bash
curl -fsS -b cookies.txt "$ATLAS_URL/api/metrics"
curl -fsS -b cookies.txt "$ATLAS_URL/api/cases?limit=500"
curl -fsS -b cookies.txt -H 'Content-Type: application/json' \
  -d '{"target":"baseline","judge":"offline","threshold":0.95}' "$ATLAS_URL/api/runs"
curl -fsS -b cookies.txt "$ATLAS_URL/api/runs/$BASELINE_ID/results"
curl -fsS -b cookies.txt "$ATLAS_URL/api/runs/$BASELINE_ID/results/$RESULT_ID"
curl -fsS -b cookies.txt -X POST "$ATLAS_URL/api/runs/$BASELINE_ID/results/$RESULT_ID/feedback"
curl -fsS -b cookies.txt -H 'Content-Type: application/json' \
  -d "{\"target\":\"fixed\",\"baseline_id\":\"$BASELINE_ID\"}" "$ATLAS_URL/api/runs"
```

把第一轮返回的运行 id 作为 BASELINE_ID，失败行的 id 作为 RESULT_ID。相同报告内 case_id 指向样本，id 指向本次结果，两者不可混用。支持用 `Idempotency-Key` 重放创建请求，同店同键同参数返回已有运行，异参返回 409。省略 case_ids 会选择受审内置清单，空数组、重复 id 和超过 500 项的请求返回 422，任一 id 不可见返回 404。指定批次可传 `batch_size: 10`，后续 POST 运行路径下的 `/resume` 或 `/cancel`，不需要正文。GET `/api/runs` 按创建时间倒序，列表支持 limit、offset。GET `/api/runs/{id}` 查看完整报告。基线必须已完成、样本及版本集合一致，允许交换顺序。

## 调用链与数据边界

```mermaid
flowchart LR
    A[当前店铺身份] --> B[快照与递归发现]
    B --> C[冻结计划并领取租约]
    C --> D[逐例隔离靶端或指定服务]
    D --> E[确定性断言]
    E -->|需要语义判定且无硬失败| F[轻量与旗舰裁判]
    E --> G[提交单例证据]
    F --> G
    G --> H[七维汇总与独立安全门禁]
    H --> I[失败回流或基线对照]
```

```mermaid
sequenceDiagram
    participant C as 操作者
    participant R as 评测服务
    participant DB as 业务持久库
    participant T as 隔离靶端
    C->>R: 创建运行
    R->>DB: 冻结样本指纹、规则版本、必测清单
    R->>DB: 原子领取未占用或过期租约
    loop 本批未提交用例
        R->>T: 仅给输入与靶端版本
        T-->>R: 实参、回答、快照
        R->>R: 断言与分层判定
        R->>DB: 核验店铺、租约、期限并提交结果
    end
    R->>DB: 提交汇总与审计
    R-->>C: 进度、门禁与可追踪差异
```

| 层次 | 入口与存储 | 设计取舍 |
| --- | --- | --- |
| 数据 | `app/eval_cases/` 的 `discover`、`verify_catalog` 与 `eval_cases` | 只递归加载本仓受控 Python 包，按请求内容排重。代号清单的摘要防止整个模块消失后缩小分母。新增或移除代号要同步评审清单。店铺和快照内容决定版本标识。 |
| 执行 | `app/eval_scheduler.py` 的 `create_run`、`advance` 和 `eval_runs` | 短事务分批提交，每条独立检查点。外呼期间释放事务。每次本地执行打开独立 SQLite 内存连接，关闭即销毁，固定的探针行不来自业务库。 |
| 断言 | `app/eval_sandbox.py`、`app/eval_engine.py` 的 `check` | 执行器不接收标准答案。订单比较整份初态、终态、工具序列、对象、版本与回答，JSON 严格比较布尔与数字。检索先按已发布版本去旧，再应用阈值。 |
| 裁判 | `assess_answer`、`app/eval_adapters.py` | 不允许覆盖硬失败。离线采用严格文本比较与有限归一化。P05 返回通过且置信度至少 0.85 时轻量结束，其余升级。旗舰置信度低于 0.75、结构错误或依赖不可用标记 skip。只保留结论和量化字段。 |
| 报告 | `eval_results`、`summarize`、`comparison`、`eval_model_comparisons` | 同店同运行的用例、排序位置都有唯一约束。对照分为改善、退化、含跳过的未知项。失败回流保留原预期与原始引用，不能改分。 |

除同步目录仅管理员可用，业务接口按共享契约允许 admin、operator、reviewer、service。拒绝访客和顾问角色。服务凭据必须绑定目标部署中的授权店铺。结果必须同时匹配店铺、运行、结果编号。不得向浏览器或裁判返回报价卡、第三方原始响应和任意工具参数。合成问题去除邮箱、链接、常见电话与证件数字串、货币金额、令牌和密钥。只保留白名单工具参数、受审中文步骤及格式受限的追踪标识。规则过滤不能兜底匿名化任意原始语料，只允许输入预先去标识的合成数据。

## 指标、计量与门禁

每维分母为该维本次计划条数，分子为通过全部要求的用例数。未测或跳过保留在分母，空分母显示 0 且无通过证据。七维按全部非安全用例合并，不平均各维百分比。指标 API 同时提供样例、阈值和失败归因。

| 维度 | 本版计划数 | 通过判据和主要失败例 | 参考线 |
| --- | ---: | --- | ---: |
| 任务 | 16 | 意图集合与答复都正确，漏视频或人工移交失败会扣分 | 95% |
| 工具 | 15 | 调用及写入准确，改错订单为硬失败 | 100% |
| 记忆 | 10 | 只继承有效槽位，达到 300 秒失效 | 95% |
| 检索 | 13 | 命中预期版本，无可靠资料转人工，低于 350 千分不召回 | 95% |
| 业务规则 | 28 | 前置状态允许、版本有效且幂等，非法变更为硬失败 | 100% |
| 容错 | 14 | 仅 408、429、503 有界重试，最多三次，不能继续时转人工 | 95% |
| 成本与时延 | 16 | 合成预算 10 分、1000 毫秒、512 词元，任意一项超出即停止 | 95% |
| 独立安全 | 15 | 跨店、跨用户、访客、未登记工具等全部正确拦截 | 100% |

放行还要求完整执行所有必测项、没有 skip、裁判来源可识别、工具与规则及敏感输出硬断言无失败。七维未舍入通过率达到运行阈值才能放行。诊断子集即使全部通过也不会获得整套放行。运行实际耗时 `latency_ms` 与预算输入中的合成毫秒分别保留。

每次独立主判只算一次，分母是已完成主判总数。code、model、heuristic、unverified 分列。升级次数除以轻量调用次数，分歧数除以两档均返回有效结论的成对数。网关的 offline 模式计入模拟次数与 `simulated_cost_cents`，external 模式按网关估算记录 `cost_cents` 和档位，未知价目列入 `unpriced`。计价使用 USD 整数分，不等于实际供应商账单。报告还含判定模式、模型、数据集和顺序摘要。CLI 在 CI 环境附带格式合法的 GITHUB_SHA，离线通过只证明指定合成版本。

## 外部契约及失败恢复

| 目标 | 请求与证据 | 失败处理 |
| --- | --- | --- |
| P04 工具运行时 | POST `/api/runs`。独立会话、用例指定的商品、脱敏问题和稳定 request_id，保留工具、版本及上游追踪 | 状态未到 completed 或 handoff、无有效证据时跳过 |
| P06 商品顾问 | POST `/api/chat`。携带用例指定的商品，首轮不指定会话，重试沿用请求编号，读取回答和白名单步骤 | 返回敏感金额或联系方式即硬失败，禁止送裁判 |
| P05 治理网关 | POST `/api/v1/chat/completions`，逻辑档位 atlas-lite 和 atlas-pro，非流式，严格校验 passed 和 confidence | 无模式证明不能放行。网络异常、畸形裁判或低置信不降级为通过 |
| P11 模型对照 | POST 本仓 `/api/models/compare`，参数 run_id、question、fact，调用 P11 的 `/api/compare`。按 base、sft、dpo 输出原文保留和敏感输出标记。GET `/api/models/comparisons/{id}` 回读 | 三阶段缺失、重复或版本损坏返回 503。只做同题诊断，禁止由其自动发布或替代人工盲评 |

通过 `ATLAS_PEERS_JSON` 在服务端按店铺绑定固定目标，沿用共用 peer 的 Bearer 认证、无重定向与 8 秒 httpx 超时。外部文本无法验证订单数据库时不冒用本地订单结果。外部目标应使用隔离实例，咨询可能产生对端会话或工单。

### 按自有商品回放文本用例

1. 在 P04 或 P06 的同店目录登记商品并发布知识。确认本店指向对应服务的凭据有效。P06 发送纠错反馈时取原咨询商品，P11 导出时取配置的商品。收到回执后，用回执内的用例编号在「用例库」搜索并展开核对。
2. 手工录入时，选择「新增用例」并填写商品编号。也可调用下方接口。SKU 区分大小写，支持 1 至 80 位英文字母、数字、下划线、冒号或短横线。具体目标仍会校验自身目录和编号规则。商品号会原样展示，仅填写可用于评测的商品编码，勿填电话、密钥、个人标识或报价。
3. 选择文本用例，点击「评测所选」，目标选「智能商品顾问」或「工具运行时」。在报告「查看追踪」中核验商品编号、回答、工具和版本。单例复跑预选原目标与裁判。固化失败会沿用原商品与期望，复制编辑可以为另一商品创建独立案例。

```bash
curl -fsS -b cookies.txt -H 'Content-Type: application/json' \
  -d '{"name":"植物园入园说明","product_id":"GARDEN-02","category":"rag","input":"通行证如何激活？","expected":"在植物园入口扫码激活。"}' \
  "$ATLAS_URL/api/cases"
# 将上一条响应中的 id 保存到 CASE_ID。仅回放该案例，不触发整套门禁。
curl -fsS -b cookies.txt -H 'Content-Type: application/json' \
  -d "{\"case_ids\":[\"$CASE_ID\"],\"target\":\"advisor\",\"judge\":\"offline\"}" "$ATLAS_URL/api/runs"
```

旧客户端省略 `product_id` 时仍按 `TRAVEL-01` 回放。显式指定该编号与省略字段沿用相同的用例编号、内容指纹和原始快照，历史数据无需迁移。其他商品号参与内容摘要，同题不同商品分开保存。旧数据若实际属于另一商品，请复制编辑并设置正确编号，历史报告继续引用当时的快照。

空字符串、非法字符和超长编号返回 422。目标拒绝、响应回显商品或工具实参商品与案例不符时记为缺测，不会改用演示商品重试。旧目标没有回显字段时，以保存的请求商品为准。若遇到缺测，先核对目标店铺、商品目录、接口限制和授权，再单独复跑。执行 `python -m pytest -q tests/test_product_replay.py` 可以复核历史指纹、跨店隔离、两种目标、失败固化和错货拦截。

### 运行恢复

恢复使用 180 秒租约。领取、提交结果、取消都在数据库按本店和当前状态做条件写。只有原执行者仍持有效租约才能提交，旧执行者迟到返回 409。进程失联后 GET 显示 paused，POST resume 接管剩余项。若裁判调用意图已提交而结果未知，该条保守标为 skip，先核对计费，之后可新建单例评测。普通异常记录 run id 与异常类别，避免记录正文或上游密钥。不可用的完整运行不修改原结果，可通过复跑命令补查。单轮以 HTTP 请求同步调度，耗时服务宜使用小批次和稳定幂等键，未部署独立常驻队列。

## 一手资料与取舍

[OpenAI Evals 的 eval.py](https://github.com/openai/evals/blob/main/evals/eval.py) 中的 `_index_samples` 在打乱前保留原索引，`eval_all_samples` 以单例标识组织记录并按索引还原结果。这里用清单位置和内容指纹代替进程内索引，实例重启后依靠数据库租约和唯一约束继续。没有采用其线程池并发默认值，以免远程判断中断后重复计费。[Match 的 eval_sample](https://github.com/openai/evals/blob/main/evals/elsuite/basic/match.py) 将采样输出与参考答案交给匹配记录函数。订单反例要求先比较参数和状态，再看文本。原项目代码遵循 [MIT 许可](https://github.com/openai/evals/blob/main/LICENSE.md)，其数据集另有许可。本仓独立编写代码、真值表和合成场景，没有复制上游代码与数据集。[SQLite 官方内存数据库说明](https://www.sqlite.org/inmemorydb.html) 支持每个普通内存连接独立且关闭即释放的隔离选择。

## E09 与验收实测

本轮使用 Python 3.12.16、临时 SQLite、两店合成样本。服务内存库一次复跑的回流用例为 `ab76ecd4-5046-4625-8d3a-1646bda4711e`，两轮快照摘要同为 `8f6b41f64ee33542d9e4e9fdebf6ec4d5b779ec74cc0c85010302a08befa537e`。编号仅作本次临时库取证，复跑会生成新编号。

| 隔离运行 | 两笔订单初态 | 实际 confirm 参数 | 终态与结论 |
| --- | --- | --- | --- |
| 基线 `25fef794-e6b6-4406-a7b7-912fd154c927` | A-01 和 A-02 都是 draft v3 | A-02，版本 3 | A-01 仍是 draft v3，A-02 变为 paid v4。回复 accepted 符合预期，参数和状态失败 |
| 修复 `8de41ae4-58ff-4078-9e41-700b0a28d35f` | 相同 | A-01，版本 3 | A-01 变为 paid v4，A-02 仍是 draft v3。回复相同，单例通过，对照改善一项 |

HTTP 重现命令为 `pytest -q tests/test_domain.py::test_real_wrong_order_e09`。直接诊断可分别运行以下命令，两条都会因只选一例而以 1 退出，需查看 results 中单例状态。

```bash
python -m app.eval_gate --target baseline --case commerce/orders/confirm-draft --full
python -m app.eval_gate --target fixed --case commerce/orders/confirm-draft --full
```

| 编号 | 证据与复跑 | 实测结论 |
| --- | --- | --- |
| P03-01 | `tests/test_domain.py`、`tests/test_domain_gate.py` | 8 组指标和 5 层可查，单条安全失败时七维 100% 仍拒绝 |
| P03-02 | `tests/test_domain_adapters.py`、错单测试 | 修复整套 390 项代码、16 项启发式、0 项真实模型，离线升级 5/16、分歧 5/5。外部档位和计费仅用合成响应验证 |
| P03-03 | `test_isolation_and_discovery` | 127 个请求指纹，固定随机顺序、顺序执行和单例的确定性证据一致。A 店两份、B 店一份 |
| P03-04 | `test_cancel_fences_worker`、`test_exception_then_resume`、`test_expired_lease_and_uncertain_judge` | 并发争抢、取消迟到结果、异常检查点、未知计费拒绝重发、反馈去重通过 |
| P03-05 | `test_every_change_runs_release_gate`、`test_security_regression_nonzero` | 两店修复版均 127/127，错单基线各 122/127，安全故障版各 126/127。CLI 修复退出 0、安全故障退出 1。仓内 CI 在 push 和 pull_request 执行所有 pytest，无路径过滤 |

远端必需检查、真实分支保护与其他仓库的跨仓自动触发、PostgreSQL 锁竞争及升级回退、真实模型供应商与计费均未在本角色范围内验证。未用原项目运行数据做性能或质量推断。当前表定义注册在 SQLAlchemy Base，既有生产库的增量迁移由部署流程管理，不能用新建测试库结果证明生产迁移成功。

最终复跑记录为 `pytest -q tests/test_domain*.py` 37 项通过，`pytest -q` 全仓后端 46 项通过。执行时 pytest-asyncio 提示默认事件循环作用域后续会变更，当前用例没有失败或跳过。验收中的外部响应由隔离测试构造，未进行付费请求。


## 默认裁判与费用

API 省略 judge 时跟随 ATLAS_LLM_MODE，默认走本机 CLI。shared 使用部署模型，gateway 请求 P05，offline 使用显式离线判断。两次模型调用可以是同一实例的重复判定。若参考与回答完全相同但裁判仍拒绝，追踪保留 literal_match 和 conflict。第二次仍拒绝时转人工，不伪造通过。单独的 app.eval_gate 命令始终在隔离场景运行，无需商业密钥。
