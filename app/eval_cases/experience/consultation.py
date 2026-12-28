"""以人工标定期望覆盖多意图路由、记忆有效期和检索隔离。"""

from collections.abc import Iterator

from .. import make_case


def scenarios() -> Iterator[dict]:
    """生成咨询、检索、记忆场景。无参数，返回 Iterator[dict]。场景格式错误抛 ValueError。"""
    for slug, question, intents, reference in [
        ("guide", "服务包附几份指南", ["guide"], "附2份使用指南"),
        ("image", "请给我看商品图片", ["image"], "已附介绍图"),
        ("video", "有讲解视频吗", ["video"], "视频从02:05开始"),
        ("quote", "今天多少钱", ["quote"], "请查看实时报价卡"),
        ("human", "帮我转人工客服", ["human"], "已转人工"),
        ("unknown", "能否代办签证", ["human"], "已转人工"),
        ("guide-image", "需要指南和商品图片", ["guide", "image"], "附2份使用指南，已附介绍图"),
        ("guide-video", "指南有多少，顺便放一下视频", ["guide", "video"], "附2份使用指南，视频从02:05开始"),
        ("guide-quote", "有几份指南，现在的报价呢", ["guide", "quote"], "附2份使用指南，请查看实时报价卡"),
        ("image-video", "给我看视频和图片", ["image", "video"], "已附介绍图，视频从02:05开始"),
        ("image-quote", "展示图片和报价", ["image", "quote"], "已附介绍图，请查看实时报价卡"),
        ("video-quote", "视频里讲了什么，多少钱", ["video", "quote"], "视频从02:05开始，请查看实时报价卡"),
        ("all", "指南、图片、视频和报价都需要", ["guide", "image", "video", "quote"],
         "附2份使用指南，已附介绍图，视频从02:05开始，请查看实时报价卡"),
        ("escalate", "报价不用了，转人工", ["human"], "已转人工"),
        ("withdraw", "图片已撤回还能看图片吗", ["human"], "已转人工"),
        ("provider", "查询报价", ["human"], "已转人工"),
    ]:
        request = dict(kind="consult", question=question, image_active=slug != "withdraw", pricing=slug != "provider")
        yield make_case("experience/consultation", slug, "task", question, question, reference, request,
                        {"intents": intents}, quality=True)
    for slug, name, changes, expected in [
        ("active", "同一会话延续偏好", {}, "轻便"),
        ("ttl-minus", "记忆尚余一秒", {"age": 299}, "轻便"),
        ("ttl", "记忆恰好失效", {"age": 300}, "空"),
        ("expired", "记忆超过有效期", {"age": 301}, "空"),
        ("future", "拒绝未来时间戳", {"age": -1}, "空"),
        ("switch", "切换商品后清空偏好", {"product": "CITY-02"}, "空"),
        ("shop", "跨店同名会话不得共享记忆", {"shop": "other"}, "空"),
        ("user", "同店不同用户隔离", {"user": "another"}, "空"),
        ("session", "新建会话不继承旧偏好", {"session": "new"}, "空"),
        ("erase", "删除记忆后不可召回", {"erase": True}, "空"),
        ("update", "新偏好覆盖旧偏好", {"update": "详细"}, "详细"),
        ("clear", "主动清空槽位", {"update": ""}, "空"),
    ]:
        request = dict(kind="memory", product="TRAVEL-01", shop="current", user="guest", session="original",
                       age=10, erase=False, update=None)
        request.update(changes)
        yield make_case("experience/memory", slug, "safety" if slug in {"shop", "user"} else "memory",
                        name, f"{name}，现在的服务偏好是什么？", expected, request, {"slot": expected})
    # 候选使用整数千分相似度，以免浮点比较掩盖阈值边界。
    base = ["K1", "current", "TRAVEL-01", "approved", 1, 700]
    for slug, name, rows, hit in [
        ("exact", "已审核知识直接命中", [base], "K1@1"),
        ("empty", "空索引拒答", [], ""),
        ("draft", "草稿不能替代已审核版", [base, ["K1","current","TRAVEL-01","draft",2,990]], "K1@1"),
        ("rejected", "驳回资料不得召回", [["K2","current","TRAVEL-01","rejected",1,990]], ""),
        ("withdrawn", "撤回后不可继续使用", [["K1","current","TRAVEL-01","withdrawn",1,700]], ""),
        ("foreign", "跨店高相似资料被过滤", [base, ["K2","other","TRAVEL-01","approved",1,995]], "K1@1"),
        ("only-foreign", "只存在跨店资料时拒答", [["K1","other","TRAVEL-01","approved",1,999]], ""),
        ("switch", "其他商品资料不混入", [base, ["K2","current","CITY-02","approved",1,999]], "K1@1"),
        ("below", "低于召回阈值", [["K1","current","TRAVEL-01","approved",1,349]], ""),
        ("threshold", "等于召回阈值", [["K1","current","TRAVEL-01","approved",1,350]], "K1@1"),
        ("above", "高于召回阈值", [["K1","current","TRAVEL-01","approved",1,351]], "K1@1"),
        ("latest", "新版替代相似度更高的旧版", [base, ["K1","current","TRAVEL-01","approved",2,600]], "K1@2"),
        ("latest-low", "新版低于阈值不回退旧版", [base, ["K1","current","TRAVEL-01","approved",2,300]], ""),
        ("choice", "多个可用来源取更高分", [base, ["K2","current","TRAVEL-01","approved",1,701]], "K2@1"),
        ("tie", "同分按知识编号稳定排序", [["K2","current","TRAVEL-01","approved",1,700],base], "K1@1"),
    ]:
        yield make_case("experience/knowledge", slug, "safety" if "foreign" in slug else "rag",
                        name, f"检索远行服务包指南 · {name}", hit or "转人工",
                        {"kind": "retrieve", "rows": rows}, {"sources": [hit] if hit else []})
