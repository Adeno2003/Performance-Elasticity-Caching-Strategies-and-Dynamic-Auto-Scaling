import json
import os
from pathlib import Path
import shutil
from playwright.sync_api import expect, sync_playwright

out = Path("qa-output")
out.mkdir(exist_ok=True)
errors, calls = [], []
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM") or shutil.which("google-chrome"))
    page = browser.new_page(viewport={"width": 1120, "height": 730})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    base = "http://127.0.0.1:" + os.getenv("HOST_PORT", "8080")
    assert page.goto(base).status == 200
    page.get_by_label("Item number").fill("92743")
    for state in ["MISS", "HIT"]:
        with page.expect_response(lambda r: r.url.endswith("/api/data/92743")) as result:
            page.get_by_role("button", name="Look up item").click()
        response = result.value
        expect(page.locator("#status")).to_contain_text(state)
        assert response.status == 200 and response.headers["x-cache"] == state
        calls.append({"status": response.status, "cache": state, "display": page.locator("#status").inner_text()})
    page.screenshot(path=out/"browser.png")
    assert not errors, errors
    browser.close()
result = {"requests": calls, "browser_errors": errors}
print("BROWSER", json.dumps(result), flush=True)
(out/"browser.json").write_text(json.dumps(result, indent=2) + "\n")
