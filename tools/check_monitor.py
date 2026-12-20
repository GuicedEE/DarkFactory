"""Exercise the generated dashboard on localhost with synthetic, browser-only archive data."""
import re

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
        calls = [dict(id="c1", run_id="a", kind="MODEL", ts=NOW, state="FAILED", ms=30000,
                      organization="Example", project=1, issue="Example/repo-1#1",
                      tokens_in=30, tokens_out=15, cached=8, cache_write=2, aic=2.5, cost_usd=0.25),
                 dict(id="c2", run_id="b", kind="MODEL", ts=NOW, state="DONE", ms=60000,
                      organization="Example", project=2, issue="Example/repo-1#1", aic=1, cost_usd=0.5)]
        route.fulfill(json={"events": [], "calls": calls}, headers={"X-GitHub-History": "enabled", "X-Monitor-Role": "owner"})
    elif url.endswith("/projects"):
        route.fulfill(json={
            "reports": [{"issue_id": "1", "ts": NOW, "seconds": 90, "tokens": 145},
                        {"issue_id": "1", "ts": NOW, "outcome": "failed"},
                        {"issue_id": "1", "ts": OLD, "seconds": 3600}],
            "execution": [
                dict(organization="Example", project=1, issue="Example/repo-1#1", ts=NOW,
                     run_id="a", seconds=30, tokens=55, aic=2.5, usd=0.25, failed=True),
                dict(organization="Example", project=1, issue="Example/repo-1#1", ts=NOW,
                     run_id="a", failed=True),
                dict(organization="Example", project=2, issue="Example/repo-1#1", ts=NOW,
                     run_id="b", seconds=60, aic=1, usd=0.50)
            ],
            "boards": [board(1, "OPEN"), board(2, "CLOSED"), board(3, "CLOSED", "Other")],
            "issues": [issue(1, 1, "OPEN"), issue(1, 2, "OPEN"), issue(2, 1, "CLOSED"),
                       issue(3, 1, "OPEN", OLD)]
        })
    else:
        route.fulfill(json={"created": OLD, "body": "## Example\n\n**Testing**\n\n<img src='bad' onerror='alert(1)'>", "work": [
            {"id": "1", "kind": "Comment", "createdAt": NOW, "body": "Recent work"},
            {"id": "2", "kind": "Comment", "createdAt": OLD, "body": "Earlier work"}
        ]})


def check(page):
    page.clock.set_fixed_time(NOW)
    page.route(URL + "/api/monitor/**", fixture)
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.locator("h1")).to_have_count(1)
    expect(page.locator("header h1")).to_have_text("00-Darkness")
    expect(page.locator("header wa-icon[name=user-secret] svg")).to_be_visible()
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
    amounts = page.locator(".project-focus .amount")
    expect(amounts).to_have_text(["0 closures", "2 failed · 0 blocked", "3m 0s", "200", re.compile(r"^3[.,]5$"), "$0.75"])
    expect(page.locator("wa-chart canvas")).to_have_count(6)
    expect(page.locator(".sections wa-button[aria-pressed=true]")).to_have_attribute("variant", "brand")
    expect(page.locator(".presets wa-button[aria-pressed=true]")).to_have_attribute("variant", "brand")
    # Verify that both the dashboard and Web Awesome canvas follow the active theme.
    root = page.locator("html")
    original = root.get_attribute("class") or ""
    try:
        colors = set()
        for mode in ("wa-light", "wa-dark"):
            root.evaluate("""(el, mode) => {
                el.classList.remove('wa-light', 'wa-dark');
                el.classList.add(mode);
            }""", mode)
            page.wait_for_function("""() => {
                const chart = document.querySelector('wa-chart');
                const caption = document.querySelector('.metric .sub');
                return chart.chart?.scales.x.options.ticks.color === getComputedStyle(caption).color;
            }""")
            colors.add(page.locator(".metric .sub").first.evaluate("el => getComputedStyle(el).color"))
        assert len(colors) == 2
    finally:
        root.evaluate("(el, original) => el.className = original", original)
    choose("Repository", "Example/repo-2")
    expect(amounts).to_have_text(["0 closures", "0 failed · 0 blocked", "—", "—", "—", "—"])
    choose("Repository", "")
    choose("Group by", "organization")
    expect(page.locator(".project-group")).to_have_count(2)
    choose("Project state", "CLOSED")
    expect(tiles).to_have_count(2)
    tiles.filter(has_text="Board 3").click()
    expect(page.locator(".project-focus h2")).to_have_text("Board 3")
    click("View issues")
    expect(rows).to_have_count(0)
    click("← Projects")
    choose("Project state", "OPEN")
    expect(tiles).to_have_count(1)
    tiles.click()
    expect(amounts).to_have_text(["0 closures", "2 failed · 0 blocked", "2m 0s", "200", re.compile(r"^2[.,]5$"), "$0.25"])
    click("View issues")
    expect(rows).to_have_count(2)
    expect(page.locator(".work")).to_have_count(1)
    expect(page.locator("wa-markdown h2")).to_have_text("Example")
    expect(page.locator("wa-markdown strong")).to_have_text("Testing")
    expect(page.locator("wa-markdown img")).to_have_count(0)
    click("Source")
    expect(page.locator(".brief pre")).to_contain_text("## Example")
    click("Preview")
    expect(page.locator("wa-markdown")).to_be_visible()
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
    click("3M")
    click("Runs")
    amounts = page.locator(".graph .amount")
    expect(amounts).to_have_text(["1 failed · 0 blocked", "1m 30s", "55", re.compile(r"^3[.,]5$"), "$0.75"])
    click("Calls")
    click("Failed only")
    expect(amounts).to_have_text(["1 failed · 0 blocked", "30s", "55", re.compile(r"^2[.,]5$"), "$0.25"])
    choose("Project state", "CLOSED")
    expect(amounts).to_have_text(["0 failed · 0 blocked", "—", "—", "—", "—"])
    click("Issues")
    page.set_viewport_size({"width": 375, "height": 800})
    assert page.evaluate("document.body.scrollWidth") == 375


def check_hosted(page):
    page.clock.set_fixed_time(NOW)
    page.set_default_timeout(6000)
    page.route(URL + "/api/monitor/**", fixture)
    page.route(URL + "/api/monitor/history", lambda r: r.fulfill(
        json={"events": [], "calls": []}, headers={"X-GitHub-History": "enabled",
            "X-Monitor-Role": "member", "X-Monitor-User": "hosted-admin", "X-Board-Admin": "enabled"}))
    row = dict(organization="Example", project=1, title="Board 1", mode="MONITOR",
        revision=0, minutes=30, concurrency=1, enabled=False, polling=False, label="ready",
        agents=[dict(name="Builder", role="IMPLEMENTER", effort="Light", model="Astra63",
                     options=[dict(id="Astra63", label="Astra")])])
    actions = []
    def settings(route):
        if route.request.method == "POST":
            data = route.request.post_data_json
            actions.append(data["action"])
            if data["action"] == "configure":
                assert data["agents"][0]["effort"] == "High" and data["minutes"] == 12
                row.update(minutes=12, revision=1)
                row["agents"][0]["effort"] = "High"
            else:
                row["enabled"] = row["polling"] = data["action"] == "start"
        route.fulfill(json={"boards": [row], "capacity": 4})
    page.route(URL + "/api/monitor/admin/**", settings)
    page.goto(URL, wait_until="domcontentloaded")
    def click(name):
        page.get_by_role("button", name=name, exact=True).click()
    click("Administration")
    expect(page.locator("header h1")).to_have_text("00-Darkness Administration")
    click("Configure Board 1")
    page.get_by_label("Fallback interval (minutes)").fill("12")
    page.locator(".hosted .agent-card select").last.select_option("High")
    page.set_viewport_size({"width": 375, "height": 800})
    assert page.evaluate("document.body.scrollWidth") == 375
    click("Save configuration")
    expect(page.locator(".board-row")).to_contain_text("12 min")
    click("Start Board 1")
    expect(page.locator(".board-row")).to_contain_text("Listening")
    click("Stop Board 1")
    expect(page.locator(".board-row")).to_contain_text("Stopped")
    assert actions == ["configure", "start", "stop"]
    assert page.evaluate("document.body.scrollWidth") == 375


def check_admin(page):
    page.clock.set_fixed_time(NOW)
    page.set_default_timeout(5000)
    page.route(URL + "/api/monitor/**", fixture)
    page.route(URL + "/api/monitor/history", lambda r: r.fulfill(
        json={"events": [], "calls": []}, headers={"X-GitHub-History": "enabled",
            "X-Monitor-Role": "owner", "X-Monitor-User": "operator", "X-Monitor-Admin": "enabled"}))
    page.route(URL + "/api/monitor/activity", lambda r: r.fulfill(json={
        "admin": True, "scans": 1, "issues": 1, "agents": 1, "state": "Running",
        "recent": [{"state": "STARTED", "ts": NOW, "organization": "Example", "project": 1}],
        "hours": [1, 2, 3, 4, 0, 1] * 4,
        "tasks": [{"id": "a", "board": "Example #2", "title": "Example task", "issue": "Example/repo#1"}],
        "workers": [{"run": "a", "agent": "Builder", "role": "IMPLEMENTER", "model": "Example"}]}))
    page.route(URL + "/api/monitor/projects", lambda r: r.fulfill(json={
        "boards": [dict(board(9, "OPEN"), createdAt=OLD), board(2, "CLOSED"),
                   dict(board(1, "OPEN"), createdAt=NOW)], "issues": []}))
    settings = dict(github=True, teams=[dict(organization="Example", project=2, enabled=True)], users=[dict(username="operator", organizations=["*"], enabled=True, administrator=True)])
    settings.update(webhook=True, defaultRunner="Codex", maxIssues=2, maxAgents=4, gitAuth="Test",
        models=[dict(id="Astra63", name="Astra", provider="ChatGPT", runners=["REST", "Codex"]),
                dict(id="Sonnet55", name="Sonnet", provider="Claude", runners=["REST", "Freehand", "Claude"])],
        template=dict(mode="MONITOR", label="dark-factory", concurrency=1, pollMinutes=30, harness="", repositories=[],
            agents=[dict(name=role, role=role, model="Astra63", effort="Light", harness="", instructions="Test")
                    for role in ["IMPLEMENTER", "REVIEWER"]]))
    controls = []
    requests = []

    def control(route):
        action = route.request.url.split("/")[-1]
        if action != "settings":
            assert route.request.headers["x-factory-admin"] == "1"
            data = route.request.post_data_json
            if action == "users":
                assert data["organizations"] == ["Example"]
                settings["users"].append(dict(username=data["username"], organizations=data["organizations"], enabled=True))
            elif action == "boards":
                settings["teams"] = [dict(data, mode="MONITOR")]
            elif action == "board-control":
                assert data["organization"] == "Example" and data["project"] == 1
                controls.append(data["action"])
                settings["teams"][0]["enabled"] = data["action"] == "start"
                settings["teams"][0]["polling"] = data["action"] == "start"
            elif action == "execution":
                plan = data["plan"]
                agent = plan["agents"][0]
                assert data["revision"] == 0 and plan["mode"] == "RUN"
                assert plan["pollMinutes"] == 12
                assert (agent["model"], agent["effort"], agent["harness"]) == ("Sonnet55", "High", "Claude")
                assert plan["repositories"][0]["issues"] == [dict(number="4", paths="src/Example.java")]
                settings["teams"][0].update(plan=plan, mode="RUN", revision=1)
            elif action == "run":
                raise AssertionError("Saving must never launch work")
            elif action == "requests":
                requests.append(data)
                route.fulfill(json={"url": "https://github.com/Example/repo/issues/4"})
                return
        route.fulfill(json=settings)

    page.route(URL + "/api/monitor/admin/**", control)
    page.goto(URL, wait_until="domcontentloaded")

    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    expect(page.locator("wa-ambiance.live-panel:state(loaded) .live-band")).to_be_visible()
    viewport = page.viewport_size
    for width in (1280, 375):
        page.set_viewport_size({"width": width, "height": 800})
        gap = page.locator(".live-band").evaluate("""bar =>
            bar.getBoundingClientRect().top - document.querySelector('header.mast').getBoundingClientRect().bottom
        """)
        assert abs(gap) < 1, (width, gap)
    page.set_viewport_size(viewport)
    click("View activity")
    expect(page.locator(".live-feed")).to_contain_text("Builder")
    click("Hide activity")
    click("Administration")
    page.get_by_label("Username", exact=True).fill("reader")
    page.get_by_label("Password", exact=True).fill("synthetic-test-only")
    page.get_by_label("Example", exact=True).check()
    click("Create account")
    expect(page.locator(".feedback")).to_contain_text("Saved reader")
    click("Project boards")
    expect(page.locator(".board-row a")).to_have_text(["Board 1", "Board 9"])
    click("Select Board 1")
    click("Stop Board 1")
    click("Start Board 1")
    expect(page.get_by_role("button", name="Stop Board 1")).to_be_visible()
    expect(page.get_by_role("button", name="Start Board 1")).to_be_disabled()
    expect(page.locator(".board-row").first).to_contain_text("Listening")
    expect(page.locator(".hook-state")).to_contain_text("Webhook receiver enabled")
    expect(page.locator(".board-row a")).to_have_text(["Board 1", "Board 9"])
    expect(page.locator(".board-row a").first).to_have_attribute("href", "https://github.com/orgs/Example/projects/1")
    assert controls == ["stop", "start"]
    click("Configure Board 1")
    page.set_viewport_size({"width": 375, "height": 800})
    page.locator(".exec-options select").first.select_option("RUN")
    interval = page.get_by_label("Fallback interval (minutes)")
    expect(interval).to_have_value("30")
    interval.fill("12")
    selects = page.locator(".agent-card").first.locator(".model-line select")
    selects.nth(0).select_option("Sonnet55")
    selects.nth(1).select_option("High")
    expect(selects.nth(2)).to_have_value("Claude")
    assert page.evaluate("document.body.scrollWidth") == 375
    click("Next · Workspaces")
    click("Add repository")
    page.locator(".repo-card input").first.fill("Example/repo-1")
    page.locator(".repo-card input").nth(1).fill("/checkout")
    page.locator(".repo-card textarea").fill("mvn\nverify")
    click("Add issue")
    page.locator(".scope-line input").fill("4")
    page.locator(".scope-line textarea").fill("src/Example.java")
    assert page.evaluate("document.body.scrollWidth") == 375
    click("Review settings")
    expect(page.locator(".exec-review")).to_contain_text("High · Claude")
    assert page.evaluate("document.body.scrollWidth") == 375
    click("Save configuration")
    expect(page.locator(".feedback")).to_contain_text("Saved Example #1")
    click("Configure Board 1")
    expect(interval).to_have_value("12")
    expect(selects.nth(1)).to_have_value("High")
    click("Back to boards")
    expect(page.locator(".board-row").first).to_contain_text("12 min")
    click("Stop Board 1")
    expect(page.get_by_role("button", name="Start Board 1")).to_be_enabled()
    page.set_viewport_size({"width": 1280, "height": 800})
    click("Requests")
    page.get_by_label("Repository", exact=True).fill("Example/repo")
    page.get_by_label("Title", exact=True).fill("Example request")
    page.locator("textarea").fill("Acceptance criteria")
    click("Review request")
    assert not requests
    click("Create on GitHub")
    expect(page.locator(".feedback")).to_contain_text("Open on GitHub")
    assert len(requests) == 1 and requests[0]["confirmed"]
    page.set_viewport_size({"width": 375, "height": 800})
    for tab in ["Users", "Project boards", "Requests"]:
        click(tab)
        assert page.evaluate("document.body.scrollWidth") == 375, tab


def check_login(page):
    page.clock.set_fixed_time(NOW)
    page.route(URL + "/api/monitor/**", fixture)
    page.route(URL + "/api/monitor/history", lambda route: route.fulfill(
        json={"events": [], "calls": []}, headers={"X-GitHub-History": "enabled", "X-Monitor-Role": "guest"}))
    page.route(URL + "/api/monitor/login", lambda route: route.fulfill(status=401, body="denied"))
    page.goto(URL, wait_until="domcontentloaded")
    page.get_by_role("button", name="Sign in").click()
    username = page.get_by_label("Username", exact=True)
    password = page.get_by_label("Password")
    expect(page.get_by_role("button", name="Administration")).to_have_count(0)
    expect(username).to_have_value("")
    expect(password).to_have_attribute("type", "password")
    username.fill("gedmarc")
    password.fill("test-only")
    with page.expect_request(URL + "/api/monitor/login", timeout=4000) as sent:
        page.get_by_role("button", name="Continue").click()
    assert sent.value.post_data_json == {"username": "gedmarc", "password": "test-only"}
    expect(page.get_by_role("alert")).to_be_visible()
    expect(password).to_have_value("")
    expect(page.get_by_role("button", name="Calls")).to_have_count(0)

    # Full repository visibility alone must not display administration.
    page.route(URL + "/api/monitor/history", lambda route: route.fulfill(
        json={"events": [], "calls": []}, headers={"X-GitHub-History": "enabled",
            "X-Monitor-Role": "owner", "X-Monitor-User": "gedmarc"}))
    page.reload()
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    expect(page.get_by_role("button", name="Administration")).to_have_count(0)


def check_owners(page):
    page.clock.set_fixed_time(NOW)
    private = dict(issue(2, 1, "OPEN"), repository="OtherOrg/repo-2",
                   issue="OtherOrg/repo-2#2", visibility="PRIVATE")
    page.route(URL + "/api/monitor/**", fixture)
    page.route(URL + "/api/monitor/history", lambda route: route.fulfill(
        json={"events": [], "calls": []}, headers={"X-GitHub-History": "enabled",
            "X-Monitor-Role": "member", "X-Monitor-User": "reader"}))
    page.route(URL + "/api/monitor/projects", lambda route: route.fulfill(
        json={"boards": [board(1, "OPEN")], "issues": [issue(1, 1, "OPEN"), private]}))
    page.goto(URL, wait_until="domcontentloaded")
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    expect(page.get_by_role("button", name="Administration")).to_have_count(0)
    if page.locator(".eyebrow").count():
        expect(page.locator(".eyebrow")).to_contain_text("reader")
    expect(page.get_by_role("button", name="Calls")).to_have_count(0)
    expect(page.get_by_label("Organization", exact=True).locator("option")).to_have_text(
        ["All", "Example", "OtherOrg"])
    expect(page.get_by_label("Repository", exact=True)).to_contain_text("OtherOrg/repo-2 · Private")
    page.get_by_label("Group by", exact=True).select_option(value="organization")
    expect(page.locator(".project-group")).to_have_count(2)
    page.locator(".project-tile").filter(has_text="OtherOrg").click()
    page.get_by_role("button", name="View issues").click()
    expect(page.locator(".record")).to_have_count(1)
    expect(page.locator(".record")).to_contain_text("Private repository")
    expect(page.locator(".archive .restricted")).to_have_text("Private repository")


def check_estimates(page):
    page.clock.set_fixed_time(NOW)
    usage = dict(ts=NOW, tokens_in=1_000_000, cached=2_000_000, tokens_out=100_000)
    reports = [dict(usage, issue_id="1", model="gpt-6.1-terra"),
               dict(usage, issue_id="2", model="gpt-6.2-sol", usd=0.75),
               dict(usage, issue_id="3", model="unsupported"),
               dict(usage, issue_id="4", model="gpt-6.3-astra", cached=None)]
    call = dict(usage, id="c", run_id="r", state="DONE", kind="MODEL", provider="ChatGPT",
                harness="Codex", model="gpt-6.3-astra", organization="Example", project=1,
                issue="Example/repo-1#1", aic=0)
    page.route(URL + "/api/monitor/history", lambda route: route.fulfill(
        json={"events": [], "calls": [call]}, headers={"X-GitHub-History": "enabled", "X-Monitor-Role": "owner"}))
    page.route(URL + "/api/monitor/projects", lambda route: route.fulfill(
        json={"reports": reports, "boards": [board(1, "OPEN")],
              "issues": [issue(i, 1, "OPEN") for i in range(1, 5)]}))
    page.goto(URL, wait_until="domcontentloaded")
    amounts = page.locator(".graph .amount")
    expect(amounts.nth(-2)).to_have_text("Est. 120")
    expect(amounts.last).to_have_text("Est. $2.35")
    expect(page.locator(".tile-stats")).to_contain_text("Est. $2.35")
    page.get_by_label("Repository", exact=True).select_option(value="Example/repo-4")
    expect(amounts.last).to_have_text("—")
    page.get_by_role("button", name="Calls", exact=True).click()
    expect(amounts.nth(-2)).to_have_text("0")
    expect(amounts.last).to_have_text("Est. $12.80")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        try:
            check(browser.new_page(locale="en-US", timezone_id="Africa/Johannesburg"))
            check_admin(browser.new_page(locale="en-US", timezone_id="Africa/Johannesburg"))
            check_hosted(browser.new_page(locale="en-US", timezone_id="Africa/Johannesburg"))
            check_login(browser.new_page(locale="en-US", timezone_id="Africa/Johannesburg"))
            check_owners(browser.new_page(locale="en-US", timezone_id="Africa/Johannesburg"))
            check_estimates(browser.new_page(locale="en-US", timezone_id="Africa/Johannesburg"))
        finally:
            browser.close()
