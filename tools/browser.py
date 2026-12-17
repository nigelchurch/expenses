"""Test the PWA in real Edge with a mock Supabase backend.

  python tools/browser.py --check      run automated checks + screenshots (tools/screenshots/)
  python tools/browser.py              serve on http://127.0.0.1:8765 and open Edge (real config.js)

The --check mode serves a test config.js pointing at a fake Supabase that Playwright answers,
so it needs no real project and touches no real data.
"""
import argparse, datetime, http.server, json, re, socketserver, sys, tempfile, threading, time, uuid
from functools import partial
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent.parent
SHOTS = Path(__file__).resolve().parent / "screenshots"
PORT = 8765
MOCK = "https://mock-project.supabase.co"
APP_FILES = ["./", "index.html", "styles.css", "app.js", "config.js", "manifest.webmanifest",
             "icons/icon-192.png", "icons/icon-512.png", "icons/icon-maskable-512.png", "icons/nova.png"]
SIZES = {"iphone13": (390, 844), "fold7-outer": (411, 960), "fold7-inner": (750, 832), "fold5-outer": (344, 882), "desktop": (1100, 800)}


class Handler(http.server.SimpleHTTPRequestHandler):
    test_mode = False

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.test_mode and self.path.split("?")[0] == "/config.js":
            src = (ROOT / "config.js").read_text(encoding="utf-8")
            src = re.sub(r"SUPABASE_URL: '[^']*'", f"SUPABASE_URL: '{MOCK}'", src)
            src = re.sub(r"SUPABASE_ANON_KEY: '[^']*'", "SUPABASE_ANON_KEY: 'test-anon'", src)
            body = src.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *a):
        pass


def serve(test_mode):
    Handler.test_mode = test_mode
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", PORT), partial(Handler, directory=str(ROOT)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class MockSupabase:
    def __init__(self):
        self.rows, self.offline, self.next_id = [], False, 1
        self.phones = {}  # push_subscriptions, by endpoint
        self.kitty = [{"kind": "opening", "amount": 72966, "note": "Starting float", "created_by": "setup",
                       "created_at": "2026-11-01T00:00:00+00:00"}]
        cfg = (ROOT / "config.js").read_text(encoding="utf-8").split("BUDGETS: {")[1].split("}")[0]
        self.budgets = [{"category": c, "amount": float(v), "from_month": "2020-02-01"}
                        for c, v in re.findall(r"'([^']+)':\s*([\d.]+)", cfg)]
        cats = ["Groceries (food)", "Eating Out", "Beer", "Car Expenses", "Digital", "Cat expenses"]
        xlsx = ROOT / "history.xlsx"
        if xlsx.exists():  # the real history (6.6k rows) via the import script's own row builder
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from import_history import build_rows
            for r in build_rows(xlsx)[0]:
                self.add(r)
            cats = []
        # otherwise 1,150 made-up rows over ~2 years so paging (1,000-row pages) is exercised
        for i in range(1150 if cats else 0):
            y, m = 2026, 10 - (i % 24)
            while m < 1:
                m += 12; y -= 1
            self.add({"month": f"{y}-{m:02d}-01", "category": cats[i % len(cats)], "amount": round(5 + (i * 7.31) % 120, 2),
                      "comment": f"seed {i}", "created_by": "seed", "client_id": str(uuid.uuid4())})
        self.add({"month": "2026-11-01", "category": "Beer", "amount": 12.5, "comment": "Pub quiz", "created_by": "jo", "client_id": str(uuid.uuid4()),
                  "created_at": "2026-11-03T10:00:00+00:00"})

    def add(self, r):
        if any(x["client_id"] == r["client_id"] for x in self.rows if r.get("client_id")):
            return
        self.rows.append({"approved_at": "2026-11-01T00:00:00+00:00", "updated_at": None, "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(), **r, "id": self.next_id})
        self.next_id += 1

    @staticmethod
    def approval(req):  # like the trigger in supabase/approval.sql
        nigel = req.headers.get("authorization") == "Bearer tokN"
        return datetime.datetime.now(datetime.timezone.utc).isoformat() if nigel else None

    def handle(self, route):
        req = route.request
        cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*",
                "Access-Control-Allow-Methods": "GET,POST,PATCH,DELETE,OPTIONS", "Access-Control-Expose-Headers": "Content-Range"}
        if self.offline:
            return route.abort("internetdisconnected")
        if req.method == "OPTIONS":
            return route.fulfill(status=204, headers=cors)
        u = urlparse(req.url)
        q = parse_qs(u.query)

        def ok(data, status=200):
            route.fulfill(status=status, headers={**cors, "Content-Type": "application/json"},
                          body=json.dumps(data) if data is not None else "")

        if u.path == "/auth/v1/token":
            body = json.loads(req.post_data or "{}")
            if q.get("grant_type") == ["password"]:
                if body.get("email") == "jop@expenses.local" and body.get("password") == "secret":
                    return ok({"access_token": "tok", "refresh_token": "ref", "expires_in": 3600})
                if body.get("email") == "nigel@expenses.local" and body.get("password") == "secret":
                    return ok({"access_token": "tokN", "refresh_token": "refN", "expires_in": 3600})
                return ok({"error": "invalid_grant", "error_description": "Invalid login credentials"}, 400)
            return ok({"access_token": "tok2", "refresh_token": "ref2", "expires_in": 3600})
        if u.path == "/auth/v1/logout":
            return ok(None, 204)
        if u.path == "/rest/v1/expenses":
            if req.headers.get("authorization", "") not in ("Bearer tok", "Bearer tok2", "Bearer tokN"):
                return ok({"message": "JWT invalid"}, 401)
            if req.method == "POST":
                for r in json.loads(req.post_data):
                    self.add({**r, "approved_at": self.approval(req)})
                return ok(None, 201)
            if req.method in ("PATCH", "DELETE"):
                rid = int(q["id"][0].removeprefix("eq."))
                if req.method == "DELETE":
                    self.rows = [r for r in self.rows if r["id"] != rid]
                else:
                    hit = [r for r in self.rows if r["id"] == rid]
                    if "updated_at" in q:  # only if unchanged since it was loaded
                        want = q["updated_at"][0]
                        hit = [r for r in hit if (want == "is.null" and r["updated_at"] is None) or want == f"eq.{r['updated_at']}"]
                    for r in hit:
                        r.update(json.loads(req.post_data), approved_at=self.approval(req))
                    if "representation" in req.headers.get("prefer", ""):
                        return ok([{"id": r["id"], "approved_at": r["approved_at"]} for r in hit])
                return ok(None, 204)
            rows = sorted(self.rows, key=lambda r: (r["month"], r["id"]), reverse=True)
            a, b = map(int, req.headers.get("range", f"0-{len(rows)}").split("-"))
            cols = q.get("select", ["*"])[0].split(",")  # like the real database: only the columns asked for
            return ok([r if cols == ["*"] else {c: r.get(c) for c in cols} for r in rows[a:b + 1]])
        if u.path == "/rest/v1/kitty":
            authz = req.headers.get("authorization", "")
            if authz not in ("Bearer tok", "Bearer tok2", "Bearer tokN"):
                return ok({"message": "JWT invalid"}, 401)
            if req.method == "POST":
                rows_in = json.loads(req.post_data)
                if authz != "Bearer tokN" and any(r.get("kind") != "transfer" for r in rows_in):
                    return ok({"message": "new row violates row-level security policy"}, 403)
                for r in rows_in:
                    self.kitty.append({**r, "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
                return ok(None, 201)
            return ok(sorted(self.kitty, key=lambda k: k["created_at"]))
        if u.path == "/rest/v1/push_subscriptions":
            if req.headers.get("authorization", "") != "Bearer tokN":
                return ok({"message": "new row violates row-level security policy"}, 403)
            if req.method == "POST":
                self.phones.update({r["endpoint"]: r for r in json.loads(req.post_data)})
                return ok(None, 201)
            self.phones.pop(q["endpoint"][0].removeprefix("eq."), None)
            return ok(None, 204)
        if u.path == "/rest/v1/budgets":
            authz = req.headers.get("authorization", "")
            if authz not in ("Bearer tok", "Bearer tok2", "Bearer tokN"):
                return ok({"message": "JWT invalid"}, 401)
            if req.method == "POST":
                if authz != "Bearer tokN":  # only nigel (row-level security in the real database)
                    return ok({"message": "new row violates row-level security policy"}, 403)
                for r in json.loads(req.post_data):
                    self.budgets = [b for b in self.budgets if not (b["category"] == r["category"] and b["from_month"] == r["from_month"])]
                    self.budgets.append({k: r[k] for k in ("category", "amount", "from_month")})
                return ok(None, 201)
            return ok(sorted(self.budgets, key=lambda b: b["from_month"]))
        return ok({"message": "not found"}, 404)


# Deprecated / problem markup that Edge only reports with DevTools open, so check the files directly.
LINT_RULES = [
    ("index.html", lambda s: 'name="apple-mobile-web-app-capable"' in s and 'name="mobile-web-app-capable"' not in s,
     'apple-mobile-web-app-capable without the standard <meta name="mobile-web-app-capable" content="yes">'),
    ("index.html", lambda s: 'name="viewport"' not in s, "missing viewport meta"),
    ("index.html", lambda s: 'rel="manifest"' not in s, "missing manifest link"),
]


def rec_lint(rec):
    problems = [msg for f, bad, msg in LINT_RULES if bad((ROOT / f).read_text(encoding="utf-8"))]
    rec("no deprecated / missing page tags", not problems, "; ".join(problems))


def tick(page, list_id, value, on=True):
    """Filter page tick-lists: open the list, set one box, close it again."""
    if not page.evaluate(f"document.querySelector('#{list_id}').open"):
        page.click(f"#{list_id} summary")
    box = page.locator(f"#{list_id} input[value='{value}']")
    if box.is_checked() != on:
        box.click()
    page.click(f"#{list_id} summary")


def check():
    from playwright.sync_api import sync_playwright
    SHOTS.mkdir(exist_ok=True)
    httpd = serve(test_mode=True)
    mock = MockSupabase()
    results, errors = [], []

    def rec(name, passed, detail=""):
        results.append((name, passed, detail))
        print(f"[{'PASS' if passed else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))

    with sync_playwright() as p, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
        ctx = p.chromium.launch_persistent_context(prof, channel="msedge", headless=True,
                                                   viewport={"width": 411, "height": 960}, device_scale_factor=2,
                                                   permissions=["clipboard-read", "clipboard-write"])
        # The checks are written around November 2026: pin the pages' clock there (time still runs)
        ctx.clock.install(time=datetime.datetime(2026, 11, 28, 15, 0))
        ctx.route(f"{MOCK}/**", mock.handle)
        fx_rates = {"THB": 1, "GBP": 0.0225, "MYR": 0.12, "KES": 3.8, "EUR": 0.027, "USD": 0.0294, "AUD": 0.044, "JPY": 4.4, "ZAR": 0.5,
                    "SGD": 0.039, "HKD": 0.23, "TWD": 0.93, "CHF": 0.026}
        ctx.route("https://open.er-api.com/**", lambda route: route.abort("internetdisconnected") if mock.offline else route.fulfill(
            status=200, headers={"Access-Control-Allow-Origin": "*", "Content-Type": "application/json"},
            body=json.dumps({"result": "success", "base_code": "THB", "time_last_update_unix": 1795478400, "rates": fx_rates})))
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        # Collect errors AND warnings from every channel: page console, browser log, DevTools "Issues"
        page.on("console", lambda m: m.type in ("error", "warning") and errors.append(f"console {m.type}: {m.text}"))
        page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
        logcdp = ctx.new_cdp_session(page)
        logcdp.on("Log.entryAdded", lambda e: e["entry"]["level"] in ("error", "warning")
                  and errors.append(f"browser {e['entry']['level']}: {e['entry']['text']}"))
        logcdp.on("Audits.issueAdded", lambda e: errors.append(f"DevTools issue: {e['issue']['code']} {json.dumps(e['issue'].get('details', {}))[:200]}"))
        logcdp.send("Log.enable"); logcdp.send("Audits.enable")
        rec_lint(rec)
        base = f"http://127.0.0.1:{PORT}/?sw"  # ?sw = keep the service worker on for the checks

        page.goto(base)
        page.wait_for_selector("#login:not([hidden])")
        page.wait_for_function("document.querySelector('#login .maker').naturalWidth > 0")
        page.screenshot(path=str(SHOTS / "01-login.png"))
        vp = page.get_attribute('meta[name="viewport"]', "content")
        rec("zoom turned off (page setting + touch rule)", "user-scalable=no" in vp and "maximum-scale=1" in vp
            and page.evaluate("getComputedStyle(document.documentElement).touchAction") == "pan-x pan-y", vp)

        page.fill("#login-name", "jop"); page.fill("#login-pass", "wrong"); page.click("#login-form button")
        page.wait_for_function("document.querySelector('#login-error').textContent.length > 0")
        rec("wrong password rejected", "Wrong name or password" in page.text_content("#login-error"))

        page.fill("#login-pass", "secret"); page.click("#login-form button")
        page.wait_for_selector("#app:not([hidden])")
        rec("login with name + password", True)

        # Add: one entry form; "+ New line" moves it into a list below; upload sends list + form
        n0 = len(mock.rows)
        rec("form starts on Groceries", page.input_value("#entry .l-cat") == "Groceries (food)")
        # Default comments: follow the category, never overwrite typed text
        want = {"Groceries (food)": "around nova", "Eating Out": "in bangkok", "Beer": "tins around nova", "Cat expenses": "pet food",
                "Health expenses": "general meds", "Quintara": "mortgage", "Pocket Money (JOP)": "salary",
                "Pocket Money (NIG)": "lazada", "Car Expenses": "fuel"}
        hint = lambda: page.get_attribute("#entry .l-comment", "placeholder")
        typed = lambda: page.input_value("#entry .l-comment")
        GENERIC = "Comment / detail"
        rec("Groceries default comment shown greyed, box itself empty", hint() == "around nova" and typed() == "")
        got = {}
        for c in page.eval_on_selector_all("#entry .l-cat option", "os => os.map(o => o.value)"):
            page.select_option("#entry .l-cat", c); got[c] = hint()
        rec("each category shows its own default (others the usual hint)", all(v == want.get(c, GENERIC) for c, v in got.items()) and want.keys() <= got.keys(), str(got))
        grey = page.eval_on_selector("#entry .l-comment", "e => [getComputedStyle(e, '::placeholder').color, getComputedStyle(e).color]")
        rec("default is a different (greyer) colour than typed text", grey[0] != grey[1], str(grey))
        page.fill("#entry .l-comment", "my own text"); page.select_option("#entry .l-cat", "Beer")
        rec("typed comment kept when category changes", typed() == "my own text")
        page.fill("#entry .l-comment", "")
        rec("clearing it brings the greyed default back", hint() == "tins around nova" and typed() == "")
        page.click("#entry .l-type")
        rec("no default comment on income", hint() == GENERIC)
        page.click("#entry .l-type")
        rec("default back on expense", hint() == "tins around nova")
        page.click("#add-line")
        rec("default comment alone isn't treated as an entry", page.locator("#staged .staged").count() == 0 and page.locator("#entry.invalid").count() == 0)
        page.fill("#entry .l-amount", "5"); page.click("#add-line")
        rec("untouched default is saved with the entry", "tins around nova" in page.text_content("#staged .staged:first-child"))
        page.click("#staged .staged:first-child .s-edit")
        rec("editing it shows the default greyed again", hint() == "tins around nova" and typed() == "" and page.input_value("#entry .l-amount") == "5")
        page.fill("#entry .l-amount", ""); page.select_option("#entry .l-cat", "Groceries (food)")
        order = page.eval_on_selector_all("#entry .l-cat option", "os => os.map(o => o.value)")
        rec("drop-down in new order", order[:3] == ["Groceries (food)", "Eating Out", "Domestic"] and order[10] == "Pocket Money (JOP)", str(order))
        page.fill("#entry .l-amount", "54.20"); page.fill("#entry .l-comment", "Tesco weekly shop")
        page.click("#add-line")
        rec("new line moves entry to list, form cleared",
            page.locator("#staged .staged").count() == 1 and page.input_value("#entry .l-amount") == ""
            and page.input_value("#entry .l-cat") == "Groceries (food)")
        page.select_option("#entry .l-cat", "Beer"); page.fill("#entry .l-amount", "9"); page.fill("#entry .l-comment", "beer edit me")
        page.click("#add-line")
        rec("newest entry at top of list", "beer edit me" in page.text_content("#staged .staged:first-child"))
        page.click("#staged .staged:first-child .s-edit")
        rec("Edit puts entry back in form", page.input_value("#entry .l-comment") == "beer edit me"
            and page.locator("#staged .staged").count() == 1)
        rec("kitty ticked by default for jop", page.is_checked("#entry .l-kittybox"))
        page.fill("#entry .l-amount", ""); page.fill("#entry .l-comment", ""); page.select_option("#entry .l-cat", "Groceries (food)")
        page.select_option("#entry .l-cat", "Investment (+/-)")
        rec("type button starts on Expense", page.text_content("#entry .l-type") == "Expense")
        page.fill("#entry .l-amount", "250"); page.click("#entry .l-type")
        rec("type button switches to Income", page.text_content("#entry .l-type") == "Income")
        page.fill("#entry .l-comment", "Fund withdrawal")
        page.reload(); page.wait_for_selector("#app:not([hidden])")
        rec("list and half-filled form (Income) kept after reopening", page.locator("#staged .staged").count() == 1
            and page.input_value("#entry .l-amount") == "250" and page.text_content("#entry .l-type") == "Income")
        page.click("#add-line")
        card = page.locator("#staged .staged:first-child .s-amt")
        rec("income shown green without minus", card.text_content() == "\u0e3f250.00" and card.locator(".inc").count() == 1,
            card.text_content())
        page.click("#staged .staged:first-child .s-edit")
        page.screenshot(path=str(SHOTS / "02-add.png"))
        page.click("#upload")
        page.wait_for_function("document.querySelector('#add-msg').textContent.includes('uploaded')")
        new = mock.rows[n0:]
        rec("upload sends list + form (2 rows)", len(new) == 2, f"{len(new)} new")
        rec("month stored as 1st of month", all(r["month"] == "2026-11-01" for r in new), str([r["month"] for r in new]))
        rec("negative amount kept", any(r["amount"] == -250 for r in new))
        rec("list emptied after upload", page.locator("#staged .staged").count() == 0)

        # Validation + defaults after reopening
        page.fill("#entry .l-comment", "no amount given")
        page.click("#add-line")
        rec("entry without amount is flagged", page.locator("#entry.invalid").count() == 1)
        page.fill("#entry .l-comment", "")
        page.select_option("#entry .l-cat", "Beer")  # blank form, category changed
        page.reload(); page.wait_for_selector("#app:not([hidden])")
        rec("blank form back to Groceries after reopening", page.input_value("#entry .l-cat") == "Groceries (food)"
            and hint() == "around nova" and typed() == "")

        # History
        total_rows = len(mock.rows)
        page.click(".tabs button[data-page=history]")
        page.wait_for_function("document.querySelectorAll('#history-list details').length > 0")
        page.wait_for_function(f"cache.rows.length === {total_rows}", timeout=10000)
        info = page.text_content("#history-info")
        rec("history top shows only 'Last synced'", info.startswith("Last synced") and "expenses" not in info, info)
        opened = page.eval_on_selector_all("#history-list details[open]", "els => els.map(e => e.dataset.month)")
        rec(f"all {total_rows} rows loaded (paging past 1000)", True)
        ms = page.evaluate("(() => { const t = performance.now(); renderHistory(); return performance.now() - t; })()")
        rec("history redraw is fast", ms < 150, f"{ms:.0f} ms, {page.locator('#history-list .row').count()} rows in page")
        rec("only current month expanded", opened == ["2026-11-01"], str(opened))
        main = ["Pocket Money (NIG)", "Pocket Money (JOP)", "Groceries (food)", "Eating Out", "Domestic", "Beer", "Car Expenses",
                "Cat expenses", "Health expenses", "Digital", "Travel and Holiday", "One-off expenses", "Quintara"]
        exp_nov = sum(r["amount"] for r in mock.rows if r["month"] == "2026-11-01" and r["category"] in main)
        meta = page.text_content("#history-list details[data-month='2026-11-01'] .m-meta")
        rec("month total = main categories only", f"{abs(exp_nov):,.2f}" in meta, f"{meta} expected {exp_nov:,.2f}")
        pq = page.locator("#history-list .row:has-text('Pub quiz') .r-sub")
        rec("history shows the date keyed in after the comment", pq.count() == 1 and pq.text_content() == "Pub quiz [3 Nov]",
            pq.text_content() if pq.count() else "row not found")
        rec("filter page has no keyed date", "[" not in page.evaluate("document.querySelector('#f-list')?.textContent || ''"))
        page.screenshot(path=str(SHOTS / "03-history.png"))
        page.click("#history-list details[data-month='2026-10-01'] summary")
        page.screenshot(path=str(SHOTS / "04-history-oct-open.png"))

        # Filter
        page.click(".tabs button[data-page=filter]")
        tick(page, "f-cat", "Beer")
        tick(page, "f-month", "2026-11-01")
        summ = page.text_content("#f-summary")
        exp = [r for r in mock.rows if r["category"] == "Beer" and r["month"] == "2026-11-01"]
        exp_total = f"{int(abs(sum(r['amount'] for r in exp)) + 0.5):,}"  # round half up, like the app
        rec("filter category + month", summ.startswith(f"{len(exp)} item") and exp_total in summ, f"{summ} (expected {len(exp)}, {exp_total})")
        rec("filter: whole baht, button says Copy", ".00" not in summ and page.text_content("#f-copy") == "Copy"
            and ".00" not in page.text_content("#f-list"), summ)
        rec("amounts shown in baht", "฿" in summ)
        # several months and categories at once
        tick(page, "f-month", "2026-10-01")
        tick(page, "f-cat", "Eating Out")
        want = [r for r in mock.rows if r["category"] in ("Beer", "Eating Out") and r["month"] in ("2026-10-01", "2026-11-01")]
        summ = page.text_content("#f-summary")
        rec("filter: 2 categories x 2 months", summ.startswith(f"{len(want)} item"), f"{summ} (expected {len(want)})")
        rec("tick-list boxes say '2 categories' / '2 months'", page.text_content("#f-cat summary") == "2 categories"
            and page.text_content("#f-month summary") == "2 months", page.text_content("#f-cat summary") + " | " + page.text_content("#f-month summary"))
        page.click("#f-month summary")
        page.screenshot(path=str(SHOTS / "05b-filter-months-open.png"))
        rec("'All months' unticked while months are ticked", not page.locator("#f-month input[value='']").is_checked())
        page.click("#f-summary")  # tap elsewhere closes it
        rec("tapping elsewhere closes the list", not page.evaluate("document.querySelector('#f-month').open"))
        tick(page, "f-cat", "Eating Out", False)
        tick(page, "f-month", "")
        # Reset clears both lists
        tick(page, "f-month", "2026-10-01")
        page.click("#f-reset")
        rec("Reset clears category and month ticks", page.text_content("#f-cat summary") == "All categories"
            and page.text_content("#f-month summary") == "All months" and page.is_disabled("#f-reset"),
            page.text_content("#f-cat summary") + " | " + page.text_content("#f-month summary"))
        fs = page.evaluate("""(() => { const s = document.querySelector('.filter-summary'), r = s.getBoundingClientRect();
            return [s.scrollWidth <= s.clientWidth, [...s.querySelectorAll('button')].every(b => { const q = b.getBoundingClientRect(); return q.right <= r.right + 0.5 && q.height < 60; })]; })()""")
        rec("Reset + Copy fit on one line", all(fs), str(fs))
        tick(page, "f-cat", "Beer")
        rec("'All months' clears the month ticks", page.text_content("#f-month summary") == "All months"
            and page.locator("#f-month input:checked").count() == 1)
        page.screenshot(path=str(SHOTS / "05-filter.png"))
        tick(page, "f-cat", "")
        rec("filter list capped at 300 with note", page.locator("#f-list .row").count() == 300 and page.is_visible("#f-more"),
            page.text_content("#f-more"))
        tick(page, "f-month", "2026-11-01")
        page.click("#f-copy")
        clip = page.evaluate("navigator.clipboard.readText()")
        rec("copy for Excel (TSV, '1 NOV 26' dates)", clip.splitlines()[1].startswith("1 NOV 26\t"), clip.splitlines()[1])

        # Budget tab + % in Add drop-down
        groc = sum(r["amount"] for r in mock.rows if r["month"] == "2026-11-01" and r["category"] == "Groceries (food)")
        exp_pct = round(groc / 14000 * 100)
        page.click(".tabs button[data-page=budget]")
        page.wait_for_selector("#b-list .b-row")
        first = page.text_content("#b-list .b-row:first-child")
        rec("budget tab: Groceries % for this month", f"{exp_pct}%" in first and "Groceries" in first, f"{first.split()[:6]} expected {exp_pct}%")
        rec("budget tab lists 13 budgeted categories", page.locator("#b-list .b-row").count() == 13)
        btxt = page.text_content("#b-total") + page.text_content("#b-list")
        rec("budget page: no decimals, no 'Budgeted categories' label", ".00" not in btxt and "Budgeted" not in btxt,
            page.text_content("#b-total"))
        lefts = page.eval_on_selector_all("#b-list .b-row", "rs => rs.map(r => r.querySelector('.b-today')?.style.left)")
        rec("month marker on every bar at day 28 of 30 (93.33%)", len(lefts) == 13 and set(lefts) == {"93.33%"}, str(set(lefts)))
        mk = page.evaluate("""(() => { const t = document.querySelector('#b-list .b-track').getBoundingClientRect(),
            m = document.querySelector('#b-list .b-today').getBoundingClientRect();
            return [m.top < t.top, m.bottom > t.bottom, Math.round((m.left + m.width / 2 - t.left) / t.width * 100)]; })()""")
        rec("marker crosses the bar, a little above and below", mk[0] and mk[1] and mk[2] == 93, str(mk))
        tot = page.text_content("#b-total"); tpct = re.search(r"\((\d+)%\)", tot).group(1)
        allbar = page.evaluate("[document.querySelector('#b-all .b-fill')?.style.width, document.querySelector('#b-all .b-today')?.style.left, !!document.querySelector('#b-list #b-all, #b-list .b-all')]")
        rec("total bar above the categories, own box, with marker", allbar[0] == f"{tpct}%" and allbar[1] == "93.33%" and not allbar[2], f"{allbar} total {tpct}%")
        page.screenshot(path=str(SHOTS / "09-budget.png"), full_page=True)
        page.click("#b-prev")
        rec("budget month back to October", page.text_content("#b-month") == "October 2026")
        rec("no month marker on a past month", page.locator("#page-budget .b-today").count() == 0 and page.locator("#b-all .b-fill").count() == 1)
        page.click("#b-next")
        # tap a category: its line items for that month, editable
        page.click("#b-list .b-row:first-child")
        n_groc = sum(1 for r in mock.rows if r["month"] == "2026-11-01" and r["category"] == "Groceries (food)")
        rec("tap a budget category: its items this month", page.text_content("#page-title") == "Groceries (food)"
            and page.locator("#cm-list .row").count() == n_groc and page.text_content("#cm-month") == "November 2026",
            f"{page.locator('#cm-list .row').count()} vs {n_groc}")
        page.screenshot(path=str(SHOTS / "18-category-month.png"))
        page.click("#cm-list .row:first-child")
        rec("items there are editable", page.is_visible("#edit-dlg"))
        small = page.evaluate("""[...document.querySelectorAll('input:not([type=checkbox]), select, textarea')]
            .filter(e => parseFloat(getComputedStyle(e).fontSize) < 16).map(e => e.id || e.className)""")
        rec("every typing box is at least 16px (no iPhone zoom)", not small, str(small))
        page.click("#e-cancel")
        page.click("#cm-back")
        rec("back to Budget", page.text_content("#page-title") == "Budget")
        page.click(".b-orow:has-text('Planned expenses')")
        rec("unbudgeted categories open too", page.text_content("#page-title") == "Planned expenses"
            and page.locator("#cm-list .row").count() >= 1)
        page.click("#cm-back")
        page.click(".tabs button[data-page=add]")
        lbl = page.eval_on_selector("#entry .l-cat", "s => s.options[s.selectedIndex].textContent")
        rec("Add drop-down shows % used", lbl == f"Groceries (food) · {exp_pct}%", lbl)
        page.click(".tabs button[data-page=filter]")

        # Kitty: everything jop enters comes off (spend) / adds to (income) the kitty
        def kitty_expected():
            start = [k for k in mock.kitty if k["kind"] == "opening"][-1]
            t0 = start["created_at"]
            bal = start["amount"] + sum(k["amount"] for k in mock.kitty if k["kind"] == "transfer" and k["created_at"] >= t0)
            in_k = lambda r: r["kitty"] if r.get("kitty") is not None else str(r.get("created_by", "")).lower() == "jop"
            bal -= sum(r["amount"] for r in mock.rows if in_k(r) and r["created_at"] >= t0)
            return bal
        page.wait_for_function("document.querySelector('#kitty-pill').textContent.startsWith('\u0e3f')")
        exp_k = kitty_expected()
        pill = page.text_content("#kitty-pill")
        rec("kitty pill = 72,966 - jop's spending + jop's income (number only)", pill == f"\u0e3f{int(exp_k + 0.5):,}", f"{pill} expected {exp_k:,.2f}")
        # jop unticks Kitty on one entry: it then doesn't touch the kitty
        page.click(".tabs button[data-page=add]")
        page.fill("#entry .l-amount", "700"); page.fill("#entry .l-comment", "paid by card, not kitty"); page.uncheck("#entry .l-kittybox")
        page.click("#upload")
        page.wait_for_function("document.querySelector('#add-msg').textContent.includes('uploaded')")
        page.wait_for_timeout(500)
        rec("jop's entry with Kitty unticked leaves the kitty alone", page.text_content("#kitty-pill") == pill
            and mock.rows[-1]["kitty"] is False, page.text_content("#kitty-pill"))
        rec("tick back on for jop's next entry", page.is_checked("#entry .l-kittybox"))

        # Foreign currency on the Add page
        page.wait_for_function("document.querySelectorAll('#entry .l-cur option').length > 6")
        opts = page.eval_on_selector_all("#entry .l-cur option", "os => os.map(o => o.value)")
        top = ["THB", "GBP", "MYR", "KES", "EUR", "USD", "SGD", "HKD", "TWD", "JPY"]
        rec("currency list: THB, favourites, then A-Z", opts[:10] == top and opts[11:] == sorted(opts[11:])
            and page.input_value("#entry .l-cur") == "THB", str(opts))
        rec("THB shows no conversion line", not page.is_visible("#entry .l-fx"))
        page.select_option("#entry .l-cur", "EUR"); page.fill("#entry .l-amount", "45"); page.fill("#entry .l-comment", "Paris lunch")
        exp_thb = round(45 / 0.027 * 1.02, 2)
        fxline = page.text_content("#entry .l-fx")
        rec("live THB equivalent incl. 2%", f"\u0e3f{exp_thb:,.2f}" in fxline, fxline)
        rec("rate credit on its own line", page.eval_on_selector("#entry .l-fx", "p => p.innerHTML.includes('<br><a')"))
        page.screenshot(path=str(SHOTS / "17-currency.png"))
        page.click("#upload")
        page.wait_for_function("document.querySelector('#add-msg').textContent.includes('uploaded')")
        last = mock.rows[-1]
        rec("saved in THB with original amount, currency and rate", last["amount"] == exp_thb and last["orig_amount"] == 45
            and last["currency"] == "EUR" and abs(last["fx_rate"] - 1 / 0.027 * 1.02) < 1e-4, str({k: last[k] for k in ("amount", "orig_amount", "currency", "fx_rate")}))
        rec("currency stays on EUR for the next line", page.input_value("#entry .l-cur") == "EUR")
        page.click(".tabs button[data-page=history]")
        rec("history shows the original amount", "45.00 EUR" in page.text_content("#history-list .row:has-text('Paris lunch')"))
        page.click(".tabs button[data-page=add]")
        page.select_option("#entry .l-cur", "THB")
        page.click(".tabs button[data-page=history]")
        note_row = page.locator("#history-list .row:has-text('paid by card, not kitty') .r-note")
        rec("history labels jop's entry 'not from kitty'", note_row.count() == 1 and note_row.text_content() == "not from kitty")
        rec("normal entries have no kitty label", page.locator("#history-list .row:has-text('Fund withdrawal') .r-note").count() == 0)
        page.screenshot(path=str(SHOTS / "16-history-kitty-note.png"))
        rec("history rows don't touch the kitty", all(str(r.get("created_by")) != "jop" for r in mock.rows[:6600]))
        page.click("#kitty-pill")
        klist = page.text_content("#k-list")
        rec("pill opens the kitty page", page.text_content("#page-title") == "Jop's kitty" and "Starting balance" in klist)
        rec("statement: spending one line per month, income on its own",
            klist.count("Spending · November 2026") == 1 and "Investment (+/-) · Fund withdrawal" in klist, klist[:160])
        page.screenshot(path=str(SHOTS / "13-kitty.png"))
        page.click(".tabs button[data-page=filter]")

        # Edit + delete synced rows (from Filter, Nov 2026)
        page.click("#f-list .row:has-text('Fund withdrawal')")
        page.wait_for_selector("#edit-dlg[open]")
        page.screenshot(path=str(SHOTS / "08-edit-dialog.png"))
        rec("edit dialog shows Income for money in", page.text_content("#e-type") == "Income"
            and page.input_value("#e-amount") == "250.00")
        # On-screen keyboard (Android shrinks only the visual viewport): fake one 340px tall at each phone size
        for w, h, tag in ((411, 960, "fold-outer"), (344, 882, "fold5-outer"), (750, 832, "fold-inner")):
            page.set_viewport_size({"width": w, "height": h})
            kb_top = h - 340
            page.evaluate("""t => { Object.defineProperty(visualViewport, 'height', { configurable: true, get: () => t });
                                    visualViewport.dispatchEvent(new Event('resize')); }""", kb_top)
            page.wait_for_timeout(100)
            b = page.locator("#e-save").bounding_box(); top = page.locator("#edit-dlg").bounding_box()["y"]
            rec(f"edit buttons above keyboard ({tag})", b["y"] + b["height"] <= kb_top and top >= 0, f"save bottom {b['y'] + b['height']:.0f}, keyboard top {kb_top}")
            page.screenshot(path=str(SHOTS / f"08b-edit-keyboard-{tag}.png"))
        page.evaluate("""() => { delete visualViewport.height; visualViewport.dispatchEvent(new Event('resize')); }""")
        page.set_viewport_size({"width": 411, "height": 960})
        rec("edit sheet back at the bottom without keyboard", page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--kb')") == "0px")
        page.fill("#e-amount", "300")
        page.select_option("#e-cat", "Planned expenses")
        page.fill("#e-comment", "Fund withdrawal (fixed)")
        page.click("#e-save")
        page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        fw = [r for r in mock.rows if r["comment"].startswith("Fund withdrawal")]
        rec("edit saves to database", bool(fw) and fw[0]["amount"] == -300 and fw[0]["category"] == "Planned expenses", str(fw[:1]))
        rec("edited row shown", page.locator("#f-list .row:has-text('Fund withdrawal (fixed)')").count() == 1)
        n_before = len(mock.rows)
        page.once("dialog", lambda d: d.accept())
        page.click("#f-list .row:has-text('Tesco weekly shop')")
        page.click("#e-del")
        page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        rec("delete removes from database", len(mock.rows) == n_before - 1 and not any(r["comment"] == "Tesco weekly shop" for r in mock.rows))
        rec("deleted row gone from list", page.locator("#f-list .row:has-text('Tesco weekly shop')").count() == 0)

        # Service worker / cache / installability
        page.wait_for_function("navigator.serviceWorker.controller !== null || (navigator.serviceWorker.ready && true)")
        page.evaluate("navigator.serviceWorker.ready")
        sw_active = page.evaluate("navigator.serviceWorker.ready.then(r => !!r.active)")
        rec("service worker active", sw_active)
        cached = page.evaluate("caches.keys().then(ks => caches.open(ks[0])).then(c => c.keys()).then(rs => rs.map(r => new URL(r.url).pathname))")
        missing = [f for f in APP_FILES if "/" + f.lstrip("./") not in cached]
        rec("cache holds every app file", not missing, f"missing {missing}" if missing else f"{len(cached)} files")
        cdp = ctx.new_cdp_session(page)
        inst = cdp.send("Page.getInstallabilityErrors")["installabilityErrors"]
        rec("installable", not inst, str(inst))
        man = cdp.send("Page.getAppManifest")
        orient = json.loads(man.get("data") or "{}").get("orientation")
        rec("manifest locks portrait", orient == "portrait" and not man.get("errors"), f"{orient} {man.get('errors')}")
        swv = re.search(r"VERSION = '([^']+)'", (ROOT / "sw.js").read_text(encoding="utf-8")).group(1)
        page.click("#menu-btn")
        page.wait_for_function(f"document.querySelector('#app-ver').textContent === '{swv}'", timeout=5000)
        rec("menu shows the installed version", page.text_content("#app-ver") == swv, page.text_content("#app-ver"))
        rec("menu has Update app", page.is_visible("#menu button[data-action=update]"))
        page.click("#menu-btn")

        # Offline: reload, add, then reconnect
        page.reload(); page.wait_for_selector("#app:not([hidden])")
        mock.offline = True
        ctx.set_offline(True)
        page.reload(); page.wait_for_selector("#app:not([hidden])")
        page.wait_for_function("document.querySelector('#net-status').textContent === 'Offline'", timeout=5000)
        rec("app opens offline and shows Offline", True)
        page.click(".tabs button[data-page=add]")
        page.select_option("#entry .l-cat", "Cat expenses")
        page.fill("#entry .l-amount", "18.99")
        page.fill("#entry .l-comment", "Litter")
        n1 = len(mock.rows)
        page.click("#upload")
        page.wait_for_selector("#outbox-banner:not([hidden])")
        page.screenshot(path=str(SHOTS / "06-offline-queued.png"))
        rec("offline upload is queued on phone", len(mock.rows) == n1 and "1 expense" in page.text_content("#outbox-banner"))
        page.click(".tabs button[data-page=history]")
        rec("history works offline (saved copy + pending)", page.locator(".row.pending").count() == 1)
        page.click(".row.pending")
        page.fill("#e-amount", "21.50"); page.click("#e-save")
        page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        ob = page.evaluate("JSON.parse(localStorage.getItem('exp.outbox'))")
        rec("edit waiting (offline) expense on phone", bool(ob) and ob[0]["amount"] == 21.5, str(ob))
        page.click("#history-list .row:not(.pending)")
        page.fill("#e-amount", "1"); page.click("#e-save")
        page.wait_for_function("document.querySelector('#e-msg').textContent.includes('needs the internet')")
        rec("offline edit of uploaded expense explains it needs connection", True)
        page.click("#e-cancel")
        mock.offline = False
        ctx.set_offline(False)
        page.wait_for_selector("#outbox-banner[hidden]", state="attached", timeout=30000)
        rec("queued expense uploads on reconnect", len(mock.rows) == n1 + 1 and mock.rows[-1]["amount"] == 21.5)

        # Import
        page.click("#menu-btn"); page.click("#menu button[data-action=import]")
        page.fill("#imp-text", "Date\tCategory\tAmount\tComment\n1 Oct 25\tBeer\t9.80\tLocal\n01/09/2025\tdigital\t7,99\tNetflix\nAug-25\tEating Out\t£45.00\tBirthday\n45870\tDomestic\t20\tExcel serial date")
        page.click("#imp-check")
        page.wait_for_function("!document.querySelector('#imp-go').disabled")
        n2 = len(mock.rows)
        page.click("#imp-go")
        page.wait_for_function("document.querySelector('#imp-result').textContent.includes('uploaded')")
        imp = mock.rows[n2:]
        rec("import 4 pasted rows", len(imp) == 4, str([(r["month"], r["category"], r["amount"]) for r in imp]))
        rec("import parses date formats", [r["month"] for r in imp] == ["2025-10-01", "2025-09-01", "2025-08-01", "2025-08-01"])
        page.fill("#imp-text", "Date\tCategory\tAmount\tComment\n1 Oct 25\tBeer\t9.80\tLocal\n01/09/2025\tdigital\t7,99\tNetflix\nAug-25\tEating Out\t£45.00\tBirthday\n45870\tDomestic\t20\tExcel serial date")
        page.click("#imp-check"); page.wait_for_function("!document.querySelector('#imp-go').disabled")
        page.click("#imp-go"); page.wait_for_function("document.querySelector('#imp-result').textContent.includes('uploaded')")
        rec("re-importing same paste adds no duplicates", len(mock.rows) == n2 + 4)
        page.screenshot(path=str(SHOTS / "07-import.png"))

        # Swipe between tabs (touch, page follows the finger)
        page.click(".tabs button[data-page=add]")
        cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})

        def swipe(x0, x1, y=700, steps=8, check_mid=False):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y}]})
            mid = None
            for k in range(1, steps + 1):
                cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x0 + (x1 - x0) * k / steps, "y": y}]})
                if check_mid and k == steps // 2:
                    page.screenshot(path=str(SHOTS / "10-mid-swipe.png"))
                    mid = page.evaluate("[document.querySelector('#page-add').style.transform, !document.querySelector('#page-history').hidden]")
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            page.wait_for_timeout(400)
            return mid

        mid = swipe(330, 60, check_mid=True)
        rec("page follows the finger mid-swipe", mid and mid[0].startswith("translateX(-") and mid[1], str(mid))
        rec("swipe left: Add -> History", page.text_content("#page-title") == "History")
        swipe(60, 330)
        rec("swipe right: History -> Add", page.text_content("#page-title") == "Add expenses")
        swipe(300, 260)
        rec("short drag springs back", page.text_content("#page-title") == "Add expenses"
            and page.evaluate("document.querySelector('#page-history').hidden"))
        swipe(60, 330)
        rec("no page before Add (stays put)", page.text_content("#page-title") == "Add expenses")
        box = page.locator("#entry .l-comment").bounding_box()
        swipe(box["x"] + box["width"] - 10, 40, y=box["y"] + box["height"] / 2)
        rec("swipe starting on a text box is ignored", page.text_content("#page-title") == "Add expenses")
        swipe(330, 60); swipe(330, 60)
        rec("swipe order Add > History > Budget", page.text_content("#page-title") == "Budget")
        swipe(330, 60)
        rec("then Filter (last)", page.text_content("#page-title") == "Filter")
        rec("tab buttons in order Add, History, Budget, Filter (no Pending for jop)",
            page.eval_on_selector_all(".tabs button:not([hidden])", "bs => bs.map(b => b.textContent)") == ["Add", "History", "Budget", "Filter"])
        cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": False})

        # Screen sizes
        for name, (w, h) in SIZES.items():
            page.set_viewport_size({"width": w, "height": h})
            for tab in ["add", "history", "filter", "budget"]:
                page.click(f".tabs button[data-page={tab}]")
                page.wait_for_timeout(150)
                page.screenshot(path=str(SHOTS / f"size-{name}-{tab}.png"))
            page.click(".tabs button[data-page=history]")
            page.click("#history-list details[open] .row")
            page.wait_for_selector("#edit-dlg[open]")
            page.screenshot(path=str(SHOTS / f"size-{name}-edit.png"))
            page.click("#e-cancel")
            overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
            rec(f"no sideways scroll at {name} {w}x{h}", not overflow)

        # Edit budgets: hidden for jo, available to nigel
        page.click("#menu-btn")
        rec("Edit budgets hidden for jo", not page.is_visible("#menu button[data-action=budgets]"))
        rec("Transfer to kitty shown for jop too", page.is_visible("#menu button[data-action=transfer]"))
        k_before = kitty_expected()
        page.click("#menu button[data-action=transfer]")
        page.fill("#t-amount", "1000"); page.fill("#t-note", "from savings"); page.click("#t-save")
        page.wait_for_selector("#kitty-dlg:not([open])", state="attached")
        rec("jop's transfer adds to the kitty", page.text_content("#kitty-pill") == f"\u0e3f{int(k_before + 1000 + 0.5):,}",
            page.text_content("#kitty-pill"))
        page.click("#menu-btn")
        page.click("#menu button[data-action=logout]")
        page.wait_for_selector("#login:not([hidden])")
        rec("sign out", True)
        page.fill("#login-name", "nigel"); page.fill("#login-pass", "secret"); page.click("#login-form button")
        page.wait_for_selector("#app:not([hidden])")
        page.click("#menu-btn")
        rec("Edit budgets shown for nigel", page.is_visible("#menu button[data-action=budgets]"))
        page.click("#menu button[data-action=budgets]")
        page.wait_for_selector("#be-list .be-row")
        rec("edit list has the 13 categories with averages", page.locator("#be-list .be-row").count() == 13
            and "3-mo" in page.text_content("#be-list .be-row:first-child"))
        page.screenshot(path=str(SHOTS / "11-edit-budgets-list.png"))
        page.click("#be-list .be-row:first-child .be-edit")
        rec("Edit opens a page for just that category", page.locator("#be-list .be-row").count() == 0
            and page.text_content("#page-title") == "Groceries (food)" and page.locator("#be-list .be-m").count() == 12)
        rec("no 'use average' button", page.locator("#be-avg").count() == 0)
        page.screenshot(path=str(SHOTS / "12-edit-budget-one.png"))
        page.click("#be-back")
        rec("back returns to all 13", page.locator("#be-list .be-row").count() == 13)
        page.click("#be-list .be-row:first-child .be-edit")
        page.fill("#be-amount", "16000")
        page.click("#be-save")
        page.wait_for_function("!document.querySelector('#be-list .be-detail')")
        saved = [b for b in mock.budgets if b["category"] == "Groceries (food)"]
        rec("budget change saved with its start month", any(b["amount"] == 16000 and b["from_month"] == "2026-11-01" for b in saved), str(saved))
        page.click(".tabs button[data-page=budget]")
        nov = page.text_content("#b-list .b-row:first-child")
        page.click("#b-prev")
        octo = page.text_content("#b-list .b-row:first-child")
        rec("new budget from Nov; October keeps the old one", "of ฿16,000" in nov and "of ฿14,000" in octo, f"{nov[-40:]} | {octo[-40:]}")
        # Kitty transfer by nigel; nigel's own entries don't touch the kitty
        before_k = kitty_expected()
        page.click(".tabs button[data-page=add]")
        rec("nigel's form opens on Pocket Money (NIG) with 'lazada'", page.input_value("#entry .l-cat") == "Pocket Money (NIG)"
            and hint() == "lazada" and typed() == "")
        page.screenshot(path=str(SHOTS / "16-add-nigel.png"))
        page.reload(); page.wait_for_selector("#app:not([hidden])")
        page.wait_for_load_state("load"); page.wait_for_timeout(500)
        rec("logo not loaded at launch", not page.evaluate("performance.getEntriesByType('resource').some(r => r.name.includes('nova.png'))"))
        for name, (w, h) in SIZES.items():
            page.set_viewport_size({"width": w, "height": h})
            page.click("#menu-btn")
            page.wait_for_function("document.querySelector('#menu .maker').naturalWidth > 0")
            box = page.locator("#menu").bounding_box()
            rec(f"menu with logo fits on {name}", box["y"] + box["height"] <= h and box["x"] >= 0, str(box))
            page.screenshot(path=str(SHOTS / f"size-{name}-menu.png"))
            page.click("#menu-btn")
        ctx.set_offline(True); page.reload(); page.wait_for_selector("#app:not([hidden])"); page.click("#menu-btn")
        page.wait_for_function("document.querySelector('#menu .maker').naturalWidth > 0")
        rec("logo shows offline", True)
        ctx.set_offline(False); page.reload(); page.wait_for_selector("#app:not([hidden])")
        rec("...and again after reopening", page.input_value("#entry .l-cat") == "Pocket Money (NIG)"
            and hint() == "lazada" and typed() == "")
        page.click(".tabs button[data-page=add]")
        page.fill("#entry .l-amount", "500"); page.fill("#entry .l-comment", "nigel lunch"); page.click("#upload")
        page.wait_for_function("document.querySelector('#add-msg').textContent.includes('uploaded')")
        page.wait_for_timeout(500)
        rec("nigel's own spending leaves the kitty alone", page.text_content("#kitty-pill") == f"\u0e3f{int(before_k + 0.5):,}",
            page.text_content("#kitty-pill"))
        rec("kitty unticked by default for nigel", not page.is_checked("#entry .l-kittybox"))
        page.fill("#entry .l-amount", "300"); page.fill("#entry .l-comment", "paid for jop"); page.check("#entry .l-kittybox")
        page.click("#upload")
        page.wait_for_function("document.querySelector('#add-msg').textContent.includes('uploaded')")
        page.wait_for_timeout(500)
        rec("nigel's entry with Kitty ticked comes off the kitty", page.text_content("#kitty-pill") == f"\u0e3f{int(before_k - 300 + 0.5):,}"
            and mock.rows[-1]["kitty"] is True, page.text_content("#kitty-pill"))
        before_k = kitty_expected()
        page.click(".tabs button[data-page=history]")
        rec("nigel's ticked entry has no label", page.locator("#history-list .row:has-text('paid for jop') .r-note").count() == 0)
        n3 = page.locator("#history-list .row:has-text('nigel lunch') .r-note")
        rec("nigel's unticked entry says 'not from kitty'", n3.count() == 1 and n3.text_content() == "not from kitty")
        page.click("#menu-btn")
        rec("Transfer to kitty shown for nigel", page.is_visible("#menu button[data-action=transfer]"))
        page.click("#menu button[data-action=transfer]")
        page.fill("#t-amount", "20000"); page.fill("#t-note", "top up")
        page.screenshot(path=str(SHOTS / "14-transfer.png"))
        page.click("#t-save")
        page.wait_for_selector("#kitty-dlg:not([open])", state="attached")
        rec("transfer saved", any(k["kind"] == "transfer" and k["amount"] == 20000 for k in mock.kitty))
        rec("transfer adds to the kitty", page.text_content("#kitty-pill") == f"\u0e3f{int(before_k + 20000 + 0.5):,}",
            page.text_content("#kitty-pill"))
        page.click("#kitty-pill")
        rec("transfer on the statement, newest first", "Transfer from nigel · top up" in page.text_content("#k-list .k-row:first-child"))
        page.screenshot(path=str(SHOTS / "15-kitty-statement.png"))

        # Approval: jop's entries wait for nigel
        def sign_in(name):
            page.click("#menu-btn"); page.click("#menu button[data-action=logout]")
            page.wait_for_selector("#login:not([hidden])")
            page.fill("#login-name", name); page.fill("#login-pass", "secret"); page.click("#login-form button")
            page.wait_for_selector("#app:not([hidden])"); page.wait_for_timeout(1200)

        def add(amount, comment):
            page.click(".tabs button[data-page=add]")
            page.fill("#entry .l-amount", amount); page.fill("#entry .l-comment", comment); page.click("#upload")
            page.wait_for_function("document.querySelector('#add-msg').textContent.includes('uploaded')"); page.wait_for_timeout(900)

        by = lambda c: next((r for r in mock.rows if r["comment"] == c), None)
        hist = lambda c: page.locator(f"#history-list .row:has-text('{c}')")
        prow = lambda c: page.locator(f"#p-list .p-row:has-text('{c}')")
        waiting = lambda: sum(r["approved_at"] is None for r in mock.rows)
        pill = lambda: page.text_content("#kitty-pill")
        pill_ok = lambda: pill() == f"\u0e3f{int(kitty_expected() + 0.5):,}"
        page.set_viewport_size({"width": 411, "height": 960})
        rec("nigel's own entry is approved at once", by("nigel lunch")["approved_at"] is not None)
        sign_in("jop")
        rec("no Pending tab for jop", page.is_hidden(".tabs button[data-page=pending]"))
        for amt, c in [("111", "appr one"), ("222", "appr two"), ("333", "appr three"), ("444", "appr four")]:
            add(amt, c)
        rec("jop's entries need approval, but count in the kitty", by("appr one")["approved_at"] is None and pill_ok(), pill())
        page.click(".tabs button[data-page=history]")
        rec("jop sees them marked", "unapproved" in hist("appr one").get_attribute("class"))
        page.screenshot(path=str(SHOTS / "20-unapproved-jop.png"))
        sign_in("nigel")
        rec("Pending tab shows the count", page.text_content("#p-count") == str(waiting()), page.text_content("#p-count"))
        page.click(".tabs button[data-page=history]")
        rec("nigel sees them marked too", "unapproved" in hist("appr one").get_attribute("class"))
        for name, (w, h) in SIZES.items():
            page.set_viewport_size({"width": w, "height": h})
            page.click(".tabs button[data-page=pending]"); page.wait_for_timeout(150)
            page.screenshot(path=str(SHOTS / f"size-{name}-pending.png"))
            rec(f"five tabs and Pending fit on {name}", page.evaluate(
                "document.documentElement.scrollWidth <= document.documentElement.clientWidth && "
                "[...document.querySelectorAll('.tabs button')].every(b => b.scrollWidth <= b.clientWidth)"))
        page.set_viewport_size({"width": 411, "height": 960})
        before = waiting()
        prow("appr one").locator(".p-ok").click()
        page.wait_for_function("document.querySelector('#p-msg').textContent.includes('1 approved')")
        rec("Approve approves just that one", by("appr one")["approved_at"] is not None and waiting() == before - 1 and prow("appr one").count() == 0)
        prow("appr two").locator(".p-edit").click()
        rec("edit button says Save & approve", page.text_content("#e-save") == "Save & approve")
        page.click("#e-cancel")
        rec("Cancel doesn't approve", by("appr two")["approved_at"] is None and prow("appr two").count() == 1)
        prow("appr two").locator(".p-edit").click()
        page.fill("#e-amount", "220"); page.click("#e-save"); page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        rec("saving an edit approves it", by("appr two")["approved_at"] is not None and by("appr two")["amount"] == 220 and prow("appr two").count() == 0)
        page.evaluate("window.confirm = () => true")
        prow("appr three").locator(".p-edit").click(); page.click("#e-del")
        page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        rec("deleting a pending one removes it, kitty goes back", by("appr three") is None and prow("appr three").count() == 0 and pill_ok(), pill())
        page.click(".tabs button[data-page=budget]")
        cat = by("appr four")["category"]
        exp_b = sum(r["amount"] for r in mock.rows if r["category"] == cat and r["month"] == "2026-11-01")
        got_b = page.evaluate("c => spending()['2026-11-01'][c]", cat)
        rec("...and leaves the budget", abs(exp_b - got_b) < 0.005, f"{got_b} expected {exp_b}")
        page.click(".tabs button[data-page=pending]")
        by("appr four").update(amount=999, updated_at="2026-11-28T09:00:00.123456+00:00")  # jop changes it meanwhile
        prow("appr four").locator(".p-ok").click()
        page.wait_for_function("document.querySelector('#p-msg').textContent.includes('check again')"); page.wait_for_timeout(1200)
        rec("not approved if changed since loading; new amount shown", by("appr four")["approved_at"] is None and "999" in prow("appr four").text_content())
        page.evaluate("window.confirm = () => false"); page.click("#p-all")
        rec("Approve all: saying no does nothing", waiting() > 0)
        page.evaluate("window.confirm = () => true"); page.click("#p-all")
        page.wait_for_function("document.querySelector('#p-list').childElementCount === 0", timeout=15000)
        rec("Approve all clears the list", waiting() == 0 and page.is_hidden("#p-count") and page.is_hidden("#p-all"))
        page.screenshot(path=str(SHOTS / "21-pending-empty.png"))
        sign_in("jop")
        rec("jop isn't left on the Pending page", page.is_hidden("#page-pending"))
        page.click(".tabs button[data-page=history]")
        rec("approved ones are no longer marked", "unapproved" not in hist("appr one").get_attribute("class"))
        hist("appr one").click(); page.fill("#e-amount", "112"); page.click("#e-save")
        page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        rec("jop changing an approved one needs approval again", by("appr one")["approved_at"] is None
            and "unapproved" in hist("appr one").get_attribute("class"))
        page.evaluate("window.confirm = () => true")
        hist("appr two").click(); page.click("#e-del"); page.wait_for_selector("#edit-dlg:not([open])", state="attached")
        rec("jop can delete an approved one", by("appr two") is None)
        sign_in("nigel")

        # Notifications: one per waiting expense. The push itself is simulated (CDP); the service worker is the real one.
        push_item = "#menu button[data-action=push]"
        ctx.grant_permissions(["notifications"], origin=f"http://127.0.0.1:{PORT}")
        # Edge started by a test can't reach a push service: stand in for the browser's subscription only
        page.add_init_script("""(() => {
          const P = window.PushManager?.prototype; if (!P) return;
          const sub = () => ({ endpoint: 'https://push.example/phone1', toJSON: () => ({ endpoint: 'https://push.example/phone1', keys: { p256dh: 'pk', auth: 'au' } }),
            unsubscribe: async () => { localStorage.removeItem('test-sub'); return true; } });
          P.getSubscription = async () => (localStorage.getItem('test-sub') ? sub() : null);
          P.subscribe = async o => { window.subOptions = o; localStorage.setItem('test-sub', '1'); return sub(); };
        })()""")
        regs = {}
        swcdp = ctx.new_cdp_session(page)
        swcdp.on("ServiceWorker.workerRegistrationUpdated", lambda e: regs.update({r["scopeURL"]: r["registrationId"] for r in e["registrations"] if not r["isDeleted"]}))
        swcdp.send("ServiceWorker.enable")
        page.reload(); page.wait_for_selector("#app:not([hidden])"); page.wait_for_timeout(1000)
        notes = lambda: page.evaluate("navigator.serviceWorker.ready.then(r => r.getNotifications()).then(ns => ns.map(n => ({ tag: n.tag, title: n.title, body: n.body, silent: n.silent })))")
        def tags():
            return sorted(n["tag"] for n in notes())
        def waiting_tags():
            return sorted(f"expense-{r['id']}" for r in mock.rows if r["approved_at"] is None)
        def push():  # what supabase/push.sql + the function send
            w = sorted((r for r in mock.rows if r["approved_at"] is None), key=lambda r: r["id"], reverse=True)
            data = {"total": len(w), "changed": [w[0]["id"]], "items": [{"id": r["id"], "who": r["created_by"], "category": r["category"],
                    "amount": r["amount"], "comment": r["comment"], "at": r["created_at"]} for r in w[:20]]}
            swcdp.send("ServiceWorker.deliverPushMessage", {"origin": f"http://127.0.0.1:{PORT}", "registrationId": next(iter(regs.values())), "data": json.dumps(data)})
            page.wait_for_timeout(700)
        page.click("#menu-btn")
        rec("nigel can turn on notifications", page.is_visible(push_item) and page.text_content(push_item) == "Turn on notifications")
        rec("none shown before that", notes() == [])
        page.screenshot(path=str(SHOTS / "22-menu-notifications.png"))
        page.click(push_item); page.wait_for_timeout(1000)
        rec("turning on registers this phone with the app's key", list(mock.phones) == ["https://push.example/phone1"]
            and page.evaluate("window.subOptions?.applicationServerKey === CFG.PUSH_PUBLIC_KEY && window.subOptions.userVisibleOnly"), str(mock.phones))
        rec("what is already waiting shows at once", tags() == waiting_tags() and len(tags()) > 0, f"{tags()} {waiting_tags()}")
        for c, a in [("push one", 540), ("push two", -75)]:  # jop adds two while the app sits there
            mock.add({"month": "2026-11-01", "category": "Beer", "amount": a, "comment": c, "created_by": "jop", "client_id": str(uuid.uuid4()), "approved_at": None})
        push()
        got_n = {n["tag"]: n for n in notes()}
        one, two = got_n.get(f"expense-{by('push one')['id']}"), got_n.get(f"expense-{by('push two')['id']}")
        rec("push: one notification per waiting expense", tags() == waiting_tags(), f"{tags()} {waiting_tags()}")
        rec("push: text and total", bool(one and two) and one["title"] == "Beer \u0e3f540.00" and two["title"] == "Beer \u0e3f75.00 income"
            and one["body"] == f"jop \u00b7 push one\n{waiting()} awaiting approval", str(one))
        rec("push: only the newest makes a sound", bool(two) and [t for t, n in got_n.items() if not n["silent"]] == [two["tag"]], str(got_n))
        rec("every notification has the same, right total", all(f"{waiting()} awaiting" in n["body"] for n in got_n.values()))
        page.evaluate("sync()"); page.wait_for_timeout(1500)
        page.click(".tabs button[data-page=pending]"); prow("push one").locator(".p-ok").click()
        page.wait_for_function("document.querySelector('#p-msg').textContent.includes('approved')"); page.wait_for_timeout(700)
        rec("approving removes that notification, the rest show the new total", tags() == waiting_tags()
            and all(f"{waiting()} awaiting" in n["body"] for n in notes()), str(notes()))
        page.evaluate("navigator.serviceWorker.ready.then(r => r.getNotifications()).then(ns => ns.forEach(n => n.close()))")
        page.evaluate("sync()"); page.wait_for_timeout(1500)
        rec("swiped away: back (silently) when the app next syncs", tags() == waiting_tags() and all(n["silent"] for n in notes()), str(notes()))
        page.click(".tabs button[data-page=add]")
        page.evaluate("navigator.serviceWorker.dispatchEvent(new MessageEvent('message', { data: { type: 'open-pending' } }))")
        rec("tapping a notification (app open) shows Pending", page.evaluate("currentPage") == "pending")
        page.goto(base + "&page=pending"); page.wait_for_selector("#app:not([hidden])"); page.wait_for_timeout(800)
        rec("tapping a notification (app closed) opens on Pending", page.is_visible("#page-pending") and "page=" not in page.url, page.url)
        page.click("#menu-btn")
        rec("menu now offers to turn them off", page.text_content(push_item) == "Turn off notifications")
        page.click("#menu-btn"); page.wait_for_timeout(250)
        sign_in("jop")
        rec("signing out stops pushes and clears notifications", not mock.phones and notes() == [], f"{mock.phones} {notes()}")
        page.click("#menu-btn")
        rec("jop isn't offered notifications", page.is_hidden(push_item))
        page.click("#menu-btn"); page.wait_for_timeout(250)
        sign_in("nigel"); page.wait_for_timeout(800)
        rec("nigel signing back in turns them on again", len(mock.phones) == 1 and tags() == waiting_tags(), f"{mock.phones} {tags()}")
        page.click("#menu-btn"); page.click(push_item); page.wait_for_timeout(1000)
        rec("turning off stops pushes and clears notifications", not mock.phones and notes() == [], f"{mock.phones} {notes()}")

        # Back button: closes menu/dialog/list; from a budget category back to Budget; anywhere else closes the app
        shown = lambda: page.evaluate("currentPage")
        idx = lambda: page.evaluate("history.state?.idx ?? 0")
        back = lambda: (page.go_back(), page.wait_for_timeout(250))
        settle = lambda: page.wait_for_timeout(250)
        page.click(".tabs button[data-page=budget]")
        page.click("#b-list .b-row:first-child")
        back()
        rec("back from a budget category returns to Budget", shown() == "budget" and page.is_visible("#page-budget") and idx() == 0, shown())
        page.click("#menu-btn"); back()
        rec("back closes the menu first", page.is_hidden("#menu") and shown() == "budget" and idx() == 0, shown())
        page.click("#menu-btn"); settle(); page.click("#menu-btn"); settle()
        rec("menu closed by tapping leaves no back step", idx() == 0, str(idx()))
        page.click("#b-list .b-row:first-child")
        page.click("#cm-list .row:first-child"); page.wait_for_selector("#edit-dlg[open]")
        back()
        rec("back closes the edit dialog, stays on the category", page.locator("#edit-dlg[open]").count() == 0 and shown() == "catmonth", shown())
        page.click("#cm-list .row:first-child"); page.wait_for_selector("#edit-dlg[open]")
        page.click("#e-cancel"); settle()
        page.click("#cm-back"); settle()
        rec("'< Budget' button goes back to Budget, no steps left", shown() == "budget" and idx() == 0, f"{shown()} {idx()}")
        page.click("#b-list .b-row:first-child"); page.click(".tabs button[data-page=filter]"); settle()
        rec("leaving a category by a tab leaves no back step", shown() == "filter" and idx() == 0, f"{shown()} {idx()}")
        page.click("#f-month summary"); settle(); back()
        rec("back closes an open tick-list, stays on Filter", not page.evaluate("document.querySelector('#f-month').open") and shown() == "filter" and idx() == 0, shown())
        page.click("#f-month summary"); settle(); page.click(".tabs button[data-page=history]"); page.wait_for_timeout(400)
        rec("tab tapped with a list open: no back step left", shown() == "history" and idx() == 0 and not page.evaluate("document.querySelector('#f-month').open"), f"{shown()} {idx()}")
        # fresh tab (clean history): several tabs, then one back closes the app
        app_url = page.url
        p2 = ctx.new_page(); p2.set_viewport_size({"width": 411, "height": 960})
        p2.goto(app_url); p2.wait_for_selector("#app:not([hidden])")
        for tab in ["history", "budget", "filter"]:
            p2.click(f".tabs button[data-page={tab}]")
        p2.go_back(); p2.wait_for_timeout(500)
        rec("one back closes the app (after switching tabs)", p2.url == "about:blank", p2.url)
        p2.goto(app_url); p2.wait_for_selector("#app:not([hidden])")
        p2.click(".tabs button[data-page=budget]"); p2.click("#b-list .b-row:first-child")
        p2.go_back(); p2.wait_for_timeout(300)
        rec("from a category: back to Budget...", p2.evaluate("currentPage") == "budget", p2.evaluate("currentPage"))
        p2.go_back(); p2.wait_for_timeout(500)
        rec("...then one more back closes the app", p2.url.startswith("about:blank") or p2.url != app_url or not p2.is_visible("#app"), p2.url)
        p2.close()
        page.click("#menu-btn"); page.click("#menu button[data-action=logout]")
        page.wait_for_selector("#login:not([hidden])")

        expected = ("internetdisconnected", "err_internet_disconnected",  # the deliberate offline tests
                    "status of 400")                                      # the deliberate wrong-password test
        errs = list(dict.fromkeys(e for e in errors if not any(x in e.lower() for x in expected)))
        rec("no console errors or warnings (page, browser log, DevTools issues)", not errs, " | ".join(errs[:8]))
        ctx.close()
    httpd.shutdown()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed. Screenshots in {SHOTS}")
    return 1 if failed else 0


def demo():
    """Visible Edge with the mock backend (real history.xlsx if present). Sign in as jo / secret."""
    from playwright.sync_api import sync_playwright
    httpd = serve(test_mode=True)
    mock = MockSupabase()
    with sync_playwright() as p, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
        ctx = p.chromium.launch_persistent_context(prof, channel="msedge", headless=False, no_viewport=True,
                                                   args=["--window-size=460,980"])
        ctx.route(f"{MOCK}/**", mock.handle)
        fx_rates = {"THB": 1, "GBP": 0.0225, "MYR": 0.12, "KES": 3.8, "EUR": 0.027, "USD": 0.0294, "AUD": 0.044, "JPY": 4.4, "ZAR": 0.5,
                    "SGD": 0.039, "HKD": 0.23, "TWD": 0.93, "CHF": 0.026}
        ctx.route("https://open.er-api.com/**", lambda route: route.abort("internetdisconnected") if mock.offline else route.fulfill(
            status=200, headers={"Access-Control-Allow-Origin": "*", "Content-Type": "application/json"},
            body=json.dumps({"result": "success", "base_code": "THB", "time_last_update_unix": 1795478400, "rates": fx_rates})))
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(f"http://127.0.0.1:{PORT}/")
        print(f"Demo running with {len(mock.rows)} expenses (nothing is saved anywhere real).")
        print("Sign in with name: jo   password: secret")
        print("Close the Edge window to stop.")
        try:
            while ctx.pages:
                ctx.pages[0].wait_for_timeout(500)
        except Exception:
            pass
    httpd.shutdown()


def interactive():
    from playwright.sync_api import sync_playwright
    httpd = serve(test_mode=False)
    with sync_playwright() as p, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
        ctx = p.chromium.launch_persistent_context(prof, channel="msedge", headless=False, viewport={"width": 411, "height": 860})
        (ctx.pages[0] if ctx.pages else ctx.new_page()).goto(f"http://127.0.0.1:{PORT}/")
        print(f"Serving http://127.0.0.1:{PORT}/ - close the browser window to stop.")
        while ctx.pages:
            time.sleep(0.5)
    httpd.shutdown()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--demo", action="store_true", help="try the app with a fake backend (jo / secret)")
    a = ap.parse_args()
    sys.exit(check() if a.check else demo() if a.demo else interactive())
