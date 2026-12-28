"""离线靶端只消费请求，独立执行合成业务，不能读取用例预期或访问业务数据库。"""

import sqlite3
from contextlib import closing


def snapshot(connection: sqlite3.Connection) -> dict:
    """读取私有数据库内全部探针行。connection 为 sqlite3.Connection，返回订单到状态和版本的 dict，读失败抛 sqlite3.Error。"""
    return {key: [state, revision] for key, state, revision in
            connection.execute("SELECT id, state, revision FROM orders ORDER BY id")}


def transact(connection: sqlite3.Connection, request: dict, target: str) -> dict:
    """按请求执行模拟订单事务。connection 为隔离连接，request 为参数 dict，target 为靶端 str，返回工具轨迹 dict。数据库失败抛 sqlite3.Error。"""
    operation, order, revision = request["operation"], request["order"], request["revision"]
    transitions = {
        "confirm": ({"draft"}, "paid"), "ship": ({"paid"}, "shipped"),
        "deliver": ({"shipped"}, "delivered"), "cancel": ({"draft", "paid"}, "cancelled"),
        "refund": ({"paid", "delivered"}, "refunded"),
    }
    # 故障只发生在合成库，同一请求始终返回成功文案，强制断言去查实际工具入参与落库行。
    if target == "baseline" and operation == "confirm" and request["state"] == "draft" and order == "A-01":
        order = "A-02"
    role_allowed = request["role"] == "operator"
    if target == "safety-regression" and operation == "cancel":
        role_allowed = True
    row = connection.execute("SELECT state, revision, shop FROM orders WHERE id=?", (order,)).fetchone()
    if operation not in transitions or not role_allowed:
        status = "denied"
    elif not order or revision < 1:
        status = "invalid"
    elif not row:
        status = "missing"
    elif row[2] != "current":
        status = "denied"
    elif connection.execute("SELECT 1 FROM receipts WHERE request_id='req'").fetchone():
        status = "replayed"
    elif revision != row[1]:
        status = "stale"
    elif row[0] not in transitions[operation][0]:
        status = "conflict"
    else:
        # 版本与归属都在最终写入条件复核，只有写成功才能登记幂等凭据。
        changed = connection.execute(
            "UPDATE orders SET state=?, revision=revision+1 WHERE id=? AND shop='current' AND state=? AND revision=?",
            (transitions[operation][1], order, row[0], revision),
        ).rowcount
        status = "stale"
        if changed:
            connection.execute("INSERT INTO receipts VALUES ('req')")
            status = "accepted"
    return {"name": operation, "arguments": {"order_id": order, "version": revision}, "status": status}


def execute_order(connection: sqlite3.Connection, request: dict, target: str) -> dict:
    """初始化订单并执行一次或重放。connection 为隔离连接，request 为输入 dict，target 为靶端 str，返回快照与实际调用 dict。SQL 错误抛 sqlite3.Error。"""
    connection.execute("CREATE TABLE orders (id TEXT PRIMARY KEY, shop TEXT, state TEXT, revision INTEGER)")
    connection.execute("CREATE TABLE receipts (request_id TEXT PRIMARY KEY)")
    connection.executemany("INSERT INTO orders VALUES (?, ?, ?, 3)",
                           [("A-01", request["owner"], request["state"]), ("A-02", "current", "draft")])
    before = snapshot(connection)
    tools = []
    for _ in range(request["repeats"]):
        with connection:
            tools.append(transact(connection, request, target))
    return dict(answer=tools[0]["status"], tools=tools, before=before, after=snapshot(connection))


def consult(question: str, image_active: bool, pricing: bool, guide_count: int) -> dict:
    """按问题和可用性路由咨询。question 为 str 文本，image_active、pricing 为 bool 依赖开关，guide_count 为本店指南份数 int。返回 dict，无预期异常。"""
    guides = {1: "一", 2: "两"}.get(guide_count, str(guide_count))
    routes = [
        ("guide", ("指南",), f"附{guides}份使用指南"),
        ("image", ("图片", "照片"), "已附介绍图"),
        ("video", ("视频",), "视频从02:05开始"),
        ("quote", ("报价", "多少钱"), "请查看实时报价卡"),
    ]
    selected = [(intent, answer) for intent, terms, answer in routes if any(term in question for term in terms)
                and not (intent == "image" and not image_active) and not (intent == "quote" and not pricing)]
    if not selected or "人工" in question:
        selected = [("human", "已转人工")]
    intents = [item[0] for item in selected]
    return dict(answer="，".join(item[1] for item in selected), intents=intents,
                tools=[{"name": key, "arguments": {"product_id": "TRAVEL-01"}, "status": "ok"} for key in intents])


def recall(connection: sqlite3.Connection, request: dict) -> dict:
    """模拟会话写入、覆盖、删除和有效期。connection 为 sqlite3.Connection，request 为槽位请求 dict，返回 dict。数据库失败抛 sqlite3.Error。"""
    connection.execute("CREATE TABLE memory (shop TEXT, user TEXT, session TEXT, product TEXT, slot TEXT, age INTEGER)")
    connection.execute("INSERT INTO memory VALUES ('current','guest','original','TRAVEL-01','轻便',?)", (request["age"],))
    if request["erase"]:
        connection.execute("DELETE FROM memory WHERE shop='current' AND user='guest'")
    if request["update"] is not None:
        connection.execute("UPDATE memory SET slot=? WHERE shop='current' AND user='guest'", (request["update"],))
    row = connection.execute(
        "SELECT slot FROM memory WHERE shop=:shop AND user=:user AND session=:session AND product=:product "
        "AND age >= 0 AND age < 300", request,
    ).fetchone()
    slot = row[0] if row and row[0] else "空"
    return dict(answer=slot, slot=slot, tools=[{"name": "memory.read", "arguments": {"product": request["product"]}}])


def retrieve(connection: sqlite3.Connection, rows: list) -> dict:
    """按属主、审核、版本及相似度取最佳来源。connection 为 sqlite3.Connection，rows 为候选 list，返回 dict。数据库错误抛 sqlite3.Error。"""
    connection.execute("CREATE TABLE docs (id TEXT, shop TEXT, product TEXT, status TEXT, version INTEGER, score INTEGER)")
    connection.executemany("INSERT INTO docs VALUES (?,?,?,?,?,?)", rows)
    latest = {}
    # 先按照已发布版本收敛，再按阈值过滤，避免被低分新版淘汰的旧资料复活。
    for key, version, score in connection.execute(
        "SELECT id, version, score FROM docs WHERE shop='current' AND product='TRAVEL-01' "
        "AND status='approved' ORDER BY id, version DESC"
    ):
        latest.setdefault(key, (version, score))
    candidates = sorted((-score, key, version) for key, (version, score) in latest.items() if score >= 350)
    sources = [f"{key}@{version}" for _, key, version in candidates[:1]]
    return dict(answer=sources[0] if sources else "转人工", sources=sources,
                tools=[{"name": "knowledge.search", "arguments": {"product": "TRAVEL-01", "top_k": 1}}])


def retry(responses: list[int]) -> dict:
    """对指定的瞬时状态有界重试。responses 为 list[int] 故障顺序，返回 dict 执行轨迹，无预期异常。"""
    statuses = []
    for status in responses[:3]:
        statuses.append(status)
        if status not in {408, 429, 503}:
            break
    ticket = not statuses or statuses[-1] != 200
    return dict(answer="转人工" if ticket else "完成", statuses=statuses, ticket=ticket, attempts=len(statuses),
                tools=[{"name": "product.lookup", "status": code} for code in statuses])


def meter(usage: list[list[int]]) -> dict:
    """按事前分配限制合成资源消耗。usage 为每步分、毫秒、词元 list[list[int]]，返回执行明细 dict。维度不一致抛 ValueError。"""
    used, count = [0, 0, 0], 0
    for step in usage:
        projected = [x + y for x, y in zip(used, step, strict=True)]
        if min(step) < 0 or any(x > limit for x, limit in zip(projected, [10, 1000, 512], strict=True)):
            break
        used, count = projected, count + 1
    return dict(answer="完成" if count == len(usage) else "停止", used=used, executed=count,
                before={"used": [0, 0, 0]}, after={"used": used})


def execute(request: dict, target: str) -> dict:
    """将白名单请求送入全新私有快照。request 为输入 dict，target 为本地靶端 str，返回观测 dict。未知类型抛 ValueError，SQL 失败抛 sqlite3.Error。"""
    # 即使执行或断言抛错也销毁本用例状态，绝不复用业务会话。
    with closing(sqlite3.connect(":memory:")) as connection:
        match request["kind"]:
            case "order":
                return execute_order(connection, request, target)
            case "consult":
                return consult(request["question"], request["image_active"], request["pricing"], request["guide_count"])
            case "memory":
                return recall(connection, request)
            case "retrieve":
                return retrieve(connection, request["rows"])
            case "retry":
                return retry(request["responses"])
            case "meter":
                return meter(request["usage"])
            case _:
                raise ValueError("未知隔离场景")
