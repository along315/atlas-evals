# 智能体评测

用同一批案例回放两个版本。逐例比对工具参数、操作前后状态、回答和安全断言，追踪表面答对但订单写错的故障。

[查看实机操作视频 · 27.9 秒](docs/media/walkthrough.mp4)　[五轮复审与复验](docs/RELEASE.md)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![智能体评测的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。公开仓库可以直接克隆。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-evals.git
cd atlas-evals
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8613/health
```

打开 [本机工作台](http://127.0.0.1:8613/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

## 把一条本店问答变成可回放的用例

1. 运营或管理员进入「用例库」→「新增用例」。用例名称填“通行证激活”，评测维度选「知识检索」，商品编号填 `GARDEN-PASS`，业务模块填 `garden/entry`。
2. 用户输入填“植物园通行证如何激活？”，期望回答填“在植物园入口扫码激活。”。点击「保存用例」，按「外部自建」筛选并搜索名称，展开核对商品编号、输入和期望。
3. 回放前，在同店商品顾问 P06 登记商品并发布这条知识，分别在本端 `ATLAS_PEERS_JSON` 和对端 `ATLAS_SERVICES_JSON` 配好相互匹配的服务身份。勾选用例点「评测所选」，目标选「智能商品顾问」，回答裁判选「离线裁判」并开始评测。核对实际回复、来源与跳过原因。单例结果仅供诊断。
4. 默认文字 CLI 可供「共享模型裁判」使用，无法代替被测服务。若暂时没有对端，由管理员单独「同步内置用例」，从「新建评测」选「修复版」和「离线裁判」检查隔离流程。内置场景不会回放刚才的本店问答。

## 冻结评测套件与候选门禁

原有隔离回归与外部目标混跑会造成缺测。现在冻结人工审核的案例，同时核验隔离安全回归和实际候选的两档回答。缺测会阻止签收。

本地合成集仅用于回归。上线须依据目标商品的独立样本、风险阈值与模型版本重新签收。

[业务复核](docs/BUSINESS_REVIEW.md) · [页面复核](docs/FRONTEND_REVIEW.md) · [部署与账号](docs/DEPLOYMENT_REVIEW.md) · [升级和回退](docs/UPGRADE.md) · [就绪检查](docs/READINESS.md)

下图来自本机 HTTPS 配置，使用独立空库创建管理员后登录。没有导入演练数据。部署时先用 `/health` 确认进程存活，再检查 `/ready` 和管理员接口 `/api/admin/readiness`。上游凭据及模型效果另行验收。

![智能体评测首次登录](docs/media/production.png)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 新建评测，选择「故障基线」、全部内置用例和离线裁判，将通过阈值设为 100% 并开始评测。
2. 查看门禁拦截，点击「定位失败」和「查看追踪」，对照预期、实际、断言及写入前后的订单状态。
3. 返回报告并选择「与修复版对照」，沿用原基线和用例，保持 100% 阈值再次回放。检查放行状态及改善、退化数量。

两轮评测都在隔离环境中回放内置案例，不接入生产订单或付费裁判。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![智能体评测的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | 隔离场景执行器、分级判定、CI 退出码、持久化评测计划 |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["冻结案例与基线"] --> B["回放、硬断言与分级裁判"] --> C["差异、复核和放行门禁"]
    B --> D["本店业务记录与审计"]
```

新建评测选择跟随部署设置时默认使用 CLI。也可显式指定离线规则或 P05。字面一致却被模型拒绝时记录冲突，第二次仍矛盾就转人工复核。两档使用同一模型时不得把它们当作两个独立裁判。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/verify-release.sh fresh` | 用正式配置从版本 SQL 建立独立空库，检查两店权限、会话与本仓业务 |
| `./scripts/verify-release.sh upgrade` | 通过 Git 历史恢复上版结构，带数据升级并执行相同检查 |
| `./scripts/atlas.sh account create editor shop-a operator 运营` | 交互创建独立岗位账号 |
| `./scripts/atlas.sh account revoke editor shop-a operator` | 撤销该账号已有会话 |
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

内置数据只覆盖本仓定义的合成业务。引入真实候选前需补业务黄金集、校准误判并复核支出。离线门禁不能证明远端模型的质量。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-evals/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[工具运行时](https://github.com/along315/atlas-harness) · [模型治理网关](https://github.com/along315/atlas-gateway) · [智能商品顾问](https://github.com/along315/atlas-advisor) · [模型训练与对齐](https://github.com/along315/atlas-tuning)
- 实现参考　[evals](https://github.com/openai/evals)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
