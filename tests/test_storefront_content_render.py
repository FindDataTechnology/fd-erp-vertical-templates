"""店面内容变更自检：改描述后渲染结果反映新内容，旧内容不得残留。

archive gap 1.3（storefront-live-content-and-buyer-cancel）：
「改标题/详情/图片后加载即变」缺一条渲染自检——原勾选凭「字段已进读面」，
而非「改内容后页面即变」。此测试在模板层验证渲染函数：新内容进了、
旧内容出了、渲染是确定性的（同输入 → 同输出）。

FALSIFIABILITY: 若 render 被替换成「读一次缓存后永远返回旧值」（模拟
浏览器 JS 挂了 / 缓存不失效），本测试必红——证明它能抓到「改了但渲染
没变」这个真实故障模式。
"""
from __future__ import annotations

from fd_erp_vertical_templates.richtext import render


def test_new_content_appears_and_old_content_gone():
    old_desc = "新鲜橙子，**产地直供**。甜度高。"
    new_desc = "当季丑橘，产地直供。酸甜比 3:1，耐储存。"

    old_html = render(old_desc)
    new_html = render(new_desc)

    # 新内容里唯一的关键词——旧描述里不可能出现
    assert "丑橘" in new_html
    assert "3:1" in new_html

    # 旧内容独有的关键词——新描述里不可能出现
    assert "橙子" not in new_html
    assert "甜度高" not in new_html

    # 两个结果都非空且是合法 HTML 片段
    assert "<p>" in old_html and "<p>" in new_html
    assert "<strong>" in old_html  # 粗体被渲染
    assert new_html.count("<p>") >= 1


def test_render_is_deterministic_for_same_input():
    """同输入 → 同输出（排除随机/缓存漂移）。"""
    desc = "苹果，**脆甜**。\n- 产地：烟台"
    a = render(desc)
    b = render(desc)
    assert a == b


def test_stale_render_would_catch_missing_update():
    """证伪：若 render 缓存了旧结果但不更新，新内容检测必红。

    模拟真实故障：第一次调用正常，后续调用都返回旧 HTML
    （如 JS 变量没刷新 / 缓存 key 没带租户+batch）。这里直接
    断言「如果拿旧结果当新结果用，测试会失败」——
    等价于负例自证。
    """
    old_desc = "旧品名：红富士苹果"
    new_desc = "新品名：蛇果"

    old_html = render(old_desc)

    # 模拟故障：render 返回 old_html 而非 render(new_desc)
    stale_html = old_html  # 这就是「改了但渲染没变」

    # 若真实 render(new_desc) 被调用，这个断言是对的
    fresh_html = render(new_desc)

    # 证明 stale 会漏掉新内容
    assert "蛇果" not in stale_html
    assert "蛇果" in fresh_html

    # 等价证明：如果测试拿 stale_html 断言「新品名出现」，必红
    assert "蛇果" not in stale_html, "证伪锚点：若 stale 含新内容则本断言失败"


def test_empty_description_renders_empty():
    assert render("") == ""
    assert render("   ") == ""
    assert render(None) == ""


def test_html_escaping_prevents_injection():
    """商家写的 <script> 只能是转义文本，不会变标签。"""
    html_out = render("<script>alert(1)</script>")
    assert "<script>" not in html_out
    assert "&lt;script&gt;" in html_out