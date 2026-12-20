"""Exercise the generated dashboard on localhost with synthetic, browser-only archive data."""
from playwright.sync_api import expect, sync_playwright

URL = "http://localhost:8080"
NOW = "2026-05-31T12:00:00Z"
OLD = "2025-03-01T12:00:00Z"


def board(number, state, org="Example"):
    return dict(id=str(number), project=number, title=f"Board {number}", state=state, organization=org)


def issue(number, project, state, ts=NOW):
    repo = f"Example/repo-{number}"
    return dict(id=f"{project}:{number}", node=str(number), project=project, organization="Example",
                repository=repo, issue=f"{repo}#{number}", title=f"Task {number}", state=state,
                created=ts, ts=ts, activity=[ts], orchestrator=f"Board {project}")


def fixture(route):
    url = route.request.url
    if url.endswith("/history"):
        route.fulfill(json={"events": [], "calls": []}, headers={"X-GitHub-History": "enabled"})
    elif url.endswith("/projects"):
        route.fulfill(json={
            "boards": [board(1, "OPEN"), board(2, "CLOSED"), board(3, "CLOSED", "Other")],
            "issues": [issue(1, 1, "OPEN"), issue(1, 2, "OPEN"), issue(2, 1, "CLOSED"),
                       issue(3, 1, "OPEN", OLD)]
        })
    else:
        route.fulfill(json={"created": OLD, "body": "Example", "work": [
            {"id": "1", "kind": "Comment", "createdAt": NOW, "body": "Recent work"},
            {"id": "2", "kind": "Comment", "createdAt": OLD, "body": "Earlier work"}
        ]})


def check(page):
    page.clock.set_fixed_time(NOW)
    page.route(URL + "/api/monitor/**", fixture)
    page.goto(URL, wait_until="domcontentloaded")
    tiles = page.locator(".project-tile")
    rows = page.locator(".record")
    start = page.get_by_label("From", exact=True)
    end = page.get_by_label("To", exact=True)

    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    def choose(name, value):
        page.get_by_label(name, exact=True).select_option(value=value)

    expect(tiles).to_have_count(3)
    expect(page.locator(".value")).to_have_text(["3", "1", "2", "2"])
    expect(start).to_have_value("2026-02-28")
    choose("Group by", "organization")
    expect(page.locator(".project-group")).to_have_count(2)
    choose("Project state", "CLOSED")
    expect(tiles).to_have_count(2)
    tiles.filter(has_text="Board 3").click()
    expect(rows).to_have_count(0)
    click("← Projects")
    choose("Project state", "OPEN")
    expect(tiles).to_have_count(1)
    tiles.click()
    expect(rows).to_have_count(2)
    expect(page.locator(".work")).to_have_count(1)
    choose("Issue state", "CLOSED")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("Task 2")
    click("Reset")
    click("All")
    expect(rows).to_have_count(3)
    expect(page.locator(".work")).to_have_count(2)
    choose("Group by", "repository")
    expect(page.locator(".group-name")).to_have_count(3)
    click("7D")
    expect(start).to_have_value("2026-05-25")
    click("Zoom in")
    expect(start).to_have_value("2026-05-28")
    click("Zoom out")
    expect(start).to_have_value("2026-05-24")
    start.fill("2026-05-31")
    expect(page.locator(".zoom div")).to_have_text("1 day")
    end.fill("2026-05-30")
    expect(page.get_by_role("alert")).to_be_visible()
    click("3M")
    expect(start).to_have_value("2026-02-28")
    slider = page.locator(".window")
    slider.scroll_into_view_if_needed()
    rect = slider.bounding_box()
    x, y = rect["x"] + rect["width"]/2, rect["y"] + 10
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 90, y, steps=6)
    page.mouse.up()
    expect(rows).to_have_count(0)
    expect(page.locator(".zoom div")).to_have_text("93 days")
    page.set_viewport_size({"width": 375, "height": 800})
    assert page.evaluate("document.body.scrollWidth") == 375


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        try:
            check(browser.new_page(timezone_id="Africa/Johannesburg"))
        finally:
            browser.close()
