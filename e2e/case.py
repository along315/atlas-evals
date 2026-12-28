"""录制同一批内置案例在故障基线和修复版上的真实评测与门禁对照。"""

from collections.abc import Callable

from playwright.sync_api import Page, expect


def run(page: Page, shot: Callable[[str], None]) -> None:
    """使用已登录的 Page、截图回调 shot(str) 运行两次离线评测，返回 None。

    页面操作超时抛 Playwright TimeoutError，断言、基线关联或评测门禁不符抛
    AssertionError，截图回调异常原样传递。
    """
    expect(page.get_by_role("heading", name="发布门禁")).to_be_visible()
    page.wait_for_timeout(800)
    page.get_by_role("button", name="新建评测", exact=True).click()
    page.locator("select[name=target]").select_option("baseline")
    # 部署默认值可以指向外部模型，合成验收固定两轮都走内置离线裁判。
    page.locator("select[name=judge]").select_option("offline")
    expect(page.locator("select[name=judge]")).to_have_value("offline")
    # 固定两次运行的目标通过率和案例范围，排除降低门槛导致的伪改善。
    page.locator("input[name=threshold]").fill("100")
    page.wait_for_timeout(900)
    with page.expect_response("**/api/runs", timeout=30_000) as baseline_call:
        page.get_by_role("button", name="开始评测").click()
    assert baseline_call.value.ok, "故障基线回放失败"
    baseline = baseline_call.value.json()
    assert baseline["judge"] == "offline"
    assert baseline["target"] == "baseline" and baseline["failed"] > 0
    expect(page.get_by_text("门禁拦截", exact=True)).to_be_visible()
    expect(page.locator(".matrix .fail").first).to_be_visible()
    page.get_by_role("button", name="关闭提示").click()
    page.wait_for_timeout(900)
    shot("overview")

    page.get_by_role("button", name="定位失败").click()
    expect(page.get_by_label("执行结果")).to_have_value("fail")
    page.wait_for_timeout(800)
    page.get_by_role("button", name="查看追踪").first.click()
    trace = page.get_by_role("dialog", name="单例追踪")
    expect(trace.get_by_role("heading", name="断言明细")).to_be_visible()
    expect(trace.locator(".notice.danger")).to_be_visible()
    page.wait_for_timeout(1_800)
    trace.get_by_role("heading", name="执行后").scroll_into_view_if_needed()
    page.wait_for_timeout(1_100)
    trace.get_by_role("button", name="关闭追踪").click()
    page.keyboard.press("Home")
    page.wait_for_timeout(800)

    page.get_by_role("button", name="与修复版对照").click()
    expect(page.locator("select[name=target]")).to_have_value("fixed")
    page.locator("select[name=judge]").select_option("offline")
    expect(page.locator("select[name=judge]")).to_have_value("offline")
    expect(page.locator("select[name=baseline]")).to_have_value(baseline["id"])
    expect(page.locator("select[name=scope]")).to_have_value("selected")
    page.locator("input[name=threshold]").fill("100")
    page.wait_for_timeout(1_050)
    with page.expect_response("**/api/runs", timeout=30_000) as fixed_call:
        page.get_by_role("button", name="开始评测").click()
    assert fixed_call.value.ok, "修复版回放失败"
    fixed = fixed_call.value.json()
    assert fixed["judge"] == "offline"
    assert fixed["baseline_id"] == baseline["id"] and fixed["total"] == baseline["total"]
    assert fixed["comparison"]["improvements"] and not fixed["comparison"]["regressions"]
    expect(page.get_by_text("允许放行", exact=True)).to_be_visible()
    expect(page.get_by_text("与基线", exact=False)).to_be_visible()
    page.get_by_role("button", name="关闭提示").click()
    page.wait_for_timeout(1_000)
    shot("result")
    page.wait_for_timeout(900)
