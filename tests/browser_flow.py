"""Playwright smoke check for a fresh running LeafProfile desk."""

import os

from playwright.sync_api import expect, sync_playwright


def draw_with_pointer(page):
    page.click("#blank")
    svg = page.locator("#drawing")

    def click(x, y):
        client_x, client_y = svg.evaluate(
            "(svg, point) => { const p = new DOMPoint(...point).matrixTransform(svg.getScreenCTM()); return [p.x, p.y]; }",
            [x, y],
        )
        page.mouse.click(client_x, client_y)

    points = [(120, 200), (175, 158), (240, 144), (325, 150), (400, 174), (495, 200),
              (405, 231), (320, 252), (240, 248), (165, 228)]
    for x, y in points:
        click(x, y)
    page.locator('[data-tool="base"]').click()
    click(*points[0])
    page.locator('[data-tool="tip"]').click()
    click(*points[5])
    page.locator('[data-tool="midrib"]').click()
    click(120, 200)
    click(495, 200)
    page.click("#commit-stroke")
    page.locator('[data-tool="branch"]').click()
    click(240, 200)
    click(275, 165)
    page.click("#commit-stroke")
    expect(page.locator("#draw-note")).to_contain_text("外缘 10 点，脉线 2 笔")
    page.fill("#title", "浏览器逐点录入")
    page.click("#submit")
    expect(page.locator("#draw-note")).to_have_text("正在查看存档原图。")
    page.locator('[data-channel="veins"]').click()
    expect(page.locator('#drawing [stroke="#9c4e26"]')).to_have_count(1)


def main():
    url = os.environ.get("LEAFPROFILE_URL", "http://127.0.0.1:8080")
    with sync_playwright() as runner:
        browser = runner.chromium.launch(executable_path=os.environ.get("LEAFPROFILE_CHROMIUM"),
                                         args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1200, "height": 900})
        page.goto(url)
        expect(page.locator("#ref-count")).to_have_text("8 张馆内参照")
        page.select_option("#sample", "outside")
        page.click("#submit")
        expect(page.locator("#outcome")).to_contain_text("拒识")
        first_verdict = page.locator("#verdict-list").input_value()
        page.locator('[data-channel="margin"]').click()
        expect(page.locator("#evidence")).to_contain_text("粗细叶缘")
        expect(page.locator('#drawing [stroke="#9c4e26"]')).to_have_count(2)
        page.select_option("#taxon", "fan")
        page.click("#add-ref")
        expect(page.locator("#ref-count")).to_have_text("9 张馆内参照")
        page.click("#rerun")
        expect(page.locator("#outcome")).to_contain_text("候选建议 · 圆幕叶")
        page.select_option("#verdict-list", first_verdict)
        expect(page.locator("#outcome")).to_contain_text("拒识")
        page.reload()
        page.locator("#case-list option").nth(1).wait_for(state="attached")
        page.select_option("#case-list", index=1)
        expect(page.locator("#outcome")).to_contain_text("候选建议 · 圆幕叶")
        # Cabinet-scoped re-judgement: shared taxon names, each cabinet's own originals.
        page.locator("#cabinets-panel").evaluate("node => node.open = true")
        expect(page.locator("#scope-list input")).to_have_count(2)
        page.locator("#scope-list input").nth(0).check()
        page.click("#rerun")
        expect(page.locator("#verdict-scope")).to_contain_text("林缘细叶主题柜")
        expect(page.locator("#verdict-scope")).to_contain_text("采用参照原图 4 张")
        expect(page.locator("#candidates .candidate span").first).to_contain_text("澄针叶")
        # A fresh empty cabinet has no usable originals, so the judgement is refused.
        page.fill("#cabinet-title", "临展空柜")
        page.locator("#cabinet-create button").click()
        page.locator("#scope-list input").nth(2).wait_for(state="attached")
        page.locator("#scope-list input").nth(0).uncheck()
        page.locator("#scope-list input").nth(2).check()
        page.click("#rerun")
        expect(page.locator("#outcome")).to_contain_text("参考库为空")
        # Roster edits never rewrite the scope snapshot of the saved run above.
        page.select_option("#verdict-list", index=1)
        expect(page.locator("#verdict-scope")).to_contain_text("林缘细叶主题柜")
        if screenshot := os.environ.get("LEAFPROFILE_SCREENSHOT"):
            page.screenshot(path=screenshot, full_page=True)
        draw_with_pointer(page)
        browser.close()
    print("browser flow: refused → evidence → enrollment → rejudged → history → cabinet scope → empty refusal → pointer drawing")


if __name__ == "__main__":
    main()
