"""Offline testy (bez sítě): parsery na HTML fixturách + hlídání POST požadavků."""
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

import core

ROOT = Path(__file__).parent
FIX = ROOT / "tests" / "fixtures"
read = lambda n: (FIX / n).read_text(encoding="utf-8")


_load_shipped = core.load_profiles  # dodávaný profese.json (jen test platnosti souboru)
_real_check_portal = core.check_portal
_real_broken_detail_urls = core.broken_detail_urls


@pytest.fixture(autouse=True)
def _tmp_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LOG_DIR", tmp_path / "logs")  # logs/vyrazene*.csv nikdy do repa
    # profese.json mění automatika (ladění oborů) -> chování se testuje na zmrazené kopii v tests/fixtures
    monkeypatch.setattr(core, "load_profiles", lambda path=FIX / "profese.json", vypnute=False: _load_shipped(path, vypnute))
    monkeypatch.setattr(core, "check_portal", lambda c, n: ("ok", "test", ""))  # běhy v testech bez sítě
    # kontroly výpisu netestují odkazy na detail (mají vlastní testy níže): vzorek detailů se neotevírá
    monkeypatch.setattr(core, "broken_detail_urls", lambda c, jobs: (0, []))


def test_parse_cz_date():
    today = date(2026, 11, 4)
    assert core.parse_cz_date("Přidáno dnes", today) == today
    assert core.parse_cz_date("Přidáno včera", today) == date(2026, 11, 3)
    assert core.parse_cz_date("dnešní", today) == today
    assert core.parse_cz_date("včerejší", today) == date(2026, 11, 3)
    assert core.parse_cz_date("Zveřejněno: 30. října", today) == date(2026, 10, 30)
    assert core.parse_cz_date("22. prosince", today) == date(2025, 12, 22)  # budoucí datum -> loni
    assert core.parse_cz_date("nesmysl", today) is None


def test_jobs_cz_parser_legacy_layout():
    # zmrazená stránka se starým layoutem (SearchResultCard); parser ho drží jako zálohu
    jobs = core.parse_jobs_cz(read("jobs_cz_list.html"), today=date(2026, 11, 4))
    assert len(jobs) == 16
    j = jobs[0]
    assert j.portal == "jobs.cz"
    assert j.title and j.company and j.place
    assert re.fullmatch(r"https://www\.jobs\.cz/rpd/\d+/", j.url)  # bez ?searchId=
    assert j.posted == date(2026, 11, 3)


NEW_JOBS_CZ_HTML = """
<article id="advert-1"><h2><a data-testid="advert-link" href="https://www.jobs.cz/rpd/123456/?rps=1">Referent/ka</a></h2>
<footer><ul>
<li>Přidáno včera</li>
<li><span class="accessibility-hidden">Název firmy:</span><span>Firma s.r.o.</span></li>
<li><span class="accessibility-hidden">Lokalita:</span><span>Hradec Králové</span></li>
</ul></footer></article>
"""


def test_jobs_cz_parser_current_page():
    jobs = core.parse_jobs_cz(read("jobs_cz_aktualni.html"), today=date(2026, 12, 3))
    assert len(jobs) == 2
    j = jobs[0]
    assert j.title == "Specialista/ka obchodní a provozní administrativy"
    assert j.company == "ABCtech s.r.o." and j.place == "Hradec Králové-Piletice"
    # /nabidka/<uuid>/ vrací 404, číselné ID z JSON ve stránce (item_id / recruitmentId)
    assert j.url == "https://www.jobs.cz/rpd/2001529443/"
    assert jobs[1].url == "https://www.jobs.cz/rpd/2001525451/"
    assert j.posted == date(2026, 11, 25) and j.posted_exact  # přesně z JSON (publishedAt), štítek je jen „Méně než 2 týdny“
    assert jobs[1].company == "Smarty CZ a.s."
    assert jobs[1].posted == date(2026, 11, 9)  # „Méně než měsíc“; přesně z JSON: mimo MAX_POSTED_DAYS (dřív None = prošlo)
    assert core.parse_cz_date("Více než měsíc", date(2026, 12, 3)) < date(2026, 11, 19)
    assert core.quality(jobs)[0] == "ok"


def test_jobs_cz_parser():
    jobs = core.parse_jobs_cz(NEW_JOBS_CZ_HTML, today=date(2026, 12, 1))
    assert len(jobs) == 1
    j = jobs[0]
    assert j.portal == "jobs.cz"
    assert j.title == "Referent/ka" and j.company == "Firma s.r.o." and j.place == "Hradec Králové"
    assert j.url == "https://www.jobs.cz/rpd/123456/"
    assert j.posted == date(2026, 11, 30)


def test_jobs_cz_parser_skips_non_date_labels():
    # karta může mít před štítkem stáří i "Odpověď do 2 týdnů" (degraded 4. 12.: datum jen u 33 % karet)
    html = NEW_JOBS_CZ_HTML.replace("<footer><ul>\n<li>Přidáno včera</li>",
                                    '<div class="x_StatusNote">Odpověď do 2\xa0týdnů</div><footer><ul>\n<li>Přidáno včera</li>')
    assert core.parse_jobs_cz(html, today=date(2026, 12, 4))[0].posted == date(2026, 12, 3)


def test_parse_cz_date_rough_age():
    t = date(2026, 12, 4)
    assert core.parse_cz_date("Méně než den", t) == t
    assert core.parse_cz_date("Méně než 24\xa0hodin", t) == t
    assert core.parse_cz_date("Přidáno před 3 hodinami", t) == t
    assert core.parse_cz_date("Přidáno před 2 dny", t) == date(2026, 12, 2)
    assert core.parse_cz_date("Méně než týden", t) == date(2026, 11, 28)
    for no_date in ("Končí za 3 dny", "Příležitost dne", "Odpověď do 2 týdnů"):
        assert core.parse_cz_date(no_date, t) is None


def test_problems_text_degraded_does_not_claim_missing_offers():
    txt = core.problems_text({"jobs.cz": "degraded (291 nabídek, firma+místo u 100%, datum u 33%), 291 nabídek",
                              "jenprace.cz": "layout_changed"})
    deg, lay = txt.splitlines()
    assert "portál změnil web" in deg and "chybí, dokud" not in deg and "zpracovaly" in deg  # scrape.yml hledá tu frázi
    assert "portál změnil web" in lay and "chybí, dokud" in lay


def test_decisions_guard(monkeypatch):
    # hlídá sekci Rozhodnutí uživatele v CLAUDE.md: jiné sezení (CLI, úloha, Actions) je nesmí potichu obejít
    root = Path(__file__).parent
    assert "## Rozhodnutí uživatele" in (root / "CLAUDE.md").read_text(encoding="utf-8")
    for wf in (root / ".github" / "workflows").glob("*.yml"):  # opravy jen jako PR, nikdy automatický merge
        text = wf.read_text(encoding="utf-8")
        assert "gh pr merge" not in text and "/merge" not in text, wf.name
    # plánovaná úloha: hot-fix jen jako PR (zadání 2026-12-06; dřív commit přímo do main)
    uloha = (root / "ULOHA.md").read_text(encoding="utf-8")
    hotfix = uloha[uloha.index("6. **Hot-fix"):uloha.index("7. **Telegram**")]
    assert "pull request" in hotfix and "NIKDY necommituj kód do `main`" in hotfix and "NIKDY nemerguj" in hotfix
    assert "do `main` a push" not in hotfix
    # data úlohy jen jako PR (zadání 2026-12-13; dřív push do main, který končil ve větvích bez PR)
    assert "do `main` a push" not in uloha and "commit `Blacklist: návrhy` do `main`" not in uloha
    data = uloha[uloha.index("4b. **Uložení dat"):uloha.index("5. **Newslettery")]
    # úloha se řídí CLAUDE.md, ULOHA.md je jen postup (zadání 2026-12-13)
    assert "přečti celý `CLAUDE.md`" in uloha and "Řídíš se jen pravidly z `CLAUDE.md`" in uloha
    assert "zadání uživatele" not in uloha.split("---", 1)[1]  # žádná vlastní rozhodnutí v postupu
    assert "data-uloha" in data and "NIKDY nemerguj" in data
    import sys
    import scrape  # blacklist jen ručně: automatika ho nesmí zapsat
    monkeypatch.setattr(sys, "argv", ["scrape.py", "--blacklist", "--zapsat"])
    with pytest.raises(SystemExit, match="nic nezapisuje"):
        scrape.main()
    assert not hasattr(core, "apply_blacklist")


def test_jobs_cz_company_subdomain_and_place_dash_dedupe():
    # 4. 12.: stejné inzeráty přišly jako t-mobile.jobs.cz/pd/<id>?… a s místem bez mezer -> duplicity v Notionu
    assert core.canonical_url("https://t-mobile.jobs.cz/pd/2001566923?originJobAdUuid=x&rps=2233") \
        == core.canonical_url("https://www.jobs.cz/rpd/2001566923/") == "https://www.jobs.cz/rpd/2001566923/"
    assert core.canonical_url("https://www.jenprace.cz/nabidka/abc/x/") == "https://www.jenprace.cz/nabidka/abc/x/"
    assert core._key("Senior specialista", "T-Mobile Czech Republic a.s.", "Hradec Králové-Věkoše") \
        == core._key("Senior specialista", "T-Mobile Czech Republic a.s.", "Hradec Králové – Věkoše")
    html = NEW_JOBS_CZ_HTML.replace('https://www.jobs.cz/rpd/123456/?rps=1', 'https://t-mobile.jobs.cz/pd/123456?originJobAdUuid=x&amp;rps=2233', 1)
    assert core.parse_jobs_cz(html, today=date(2026, 12, 4))[0].url == "https://www.jobs.cz/rpd/123456/"


def test_jenprace_parser_skips_recommended_offers():
    jobs = core.parse_jenprace_cz(read("jenprace_list.html"), today=date(2026, 11, 4))
    assert len(jobs) == 1  # stránka má 99 článků, ale jen 1 je skutečná shoda
    j = jobs[0]
    assert j.portal == "jenprace.cz"
    assert j.url.startswith("https://www.jenprace.cz/nabidka/") and "?" not in j.url
    assert "km" not in j.place
    assert j.posted == date(2026, 11, 4)


def test_empty_page_gives_no_jobs():
    assert core.parse_jobs_cz("<html><body>nic</body></html>") == []
    assert core.parse_jenprace_cz("<html><body>nic</body></html>") == []


def test_robots_disallow_and_allow():
    robots = "User-agent: *\nDisallow: /hledat/\n"
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=robots)))
    rp = core.robots_parser(client, "https://x.cz")
    assert not rp.can_fetch(core.USER_AGENT, "https://x.cz/hledat/?q=a")
    assert rp.can_fetch(core.USER_AGENT, "https://x.cz/nabidky/")


# ---------------------------------------------------------------- POST guard
def test_send_helper_blocks_foreign_hosts():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    with pytest.raises(RuntimeError):
        core._send(client, "POST", "https://www.jobs.cz/api/apply", json={})
    with pytest.raises(RuntimeError):
        core._send(client, "PATCH", "https://api.telegram.org/botX/x", json={})  # PATCH jen Notion
    with pytest.raises(RuntimeError):
        core._send(client, "DELETE", "https://api.notion.com/v1/pages/x")
    core._send(client, "POST", "https://api.notion.com/v1/pages", json={})
    core._send(client, "POST", "https://api.telegram.org/botX/sendMessage", json={})
    core._send(client, "PATCH", "https://api.notion.com/v1/pages/x", json={})


def test_code_never_posts_outside_helper():
    """Ve zdrojácích smí být `.post(`/`.patch(`/`.request(` jen v core._send (s kontrolou hostitele)."""
    offenders = []
    for f in ROOT.glob("*.py"):
        if f.name == "test_core.py":
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\.(post|put|patch|delete|request)\(", line) and "r = client.request(method, url, **kw)" not in line:  # jediné místo v _send
                offenders.append(f"{f.name}:{n}: {line.strip()}")
    assert not offenders, offenders


def test_send_urls_only_allowed_hosts():
    """Každé URL předávané do _send() musí mířit na api.notion.com / api.telegram.org."""
    for f in ROOT.glob("*.py"):
        if f.name == "test_core.py":
            continue
        for m in re.finditer(r"_send\([^,]+,\s*\"[A-Z]+\",\s*f?\"(https?://[^/\"]+)", f.read_text(encoding="utf-8")):
            assert m.group(1).split("//")[1] in core.ALLOWED_POST_HOSTS, (f.name, m.group(1))


# ---------------------------------------------------------------- Telegram / MCP
def test_bot_ignores_other_chats_and_other_commands(monkeypatch):
    import telegram_bot
    calls = []
    monkeypatch.setattr(core, "run", lambda *a, **k: calls.append("run"))
    monkeypatch.setattr(core, "telegram_send", lambda t: calls.append("send"))
    msg = lambda chat, text: {"message": {"chat": {"id": chat}, "text": text}}
    telegram_bot.handle(msg(999, "/hledej python"), "123")  # cizí chat
    telegram_bot.handle(msg(123, "ahoj"), "123")  # jiný text
    telegram_bot.handle(msg(123, "/start"), "123")  # jiný příkaz
    assert calls == []
    telegram_bot.handle(msg(123, "/hledej"), "123")  # bez slov -> jen nápověda, žádný scraping
    assert calls == ["send"]


def test_bot_runs_scrape_for_own_chat(monkeypatch):
    import telegram_bot
    seen = {}
    job = core.Job("Tajný název", "Firma", "Pardubice", "jobs.cz", "https://www.jobs.cz/rpd/1/")
    sent = []
    monkeypatch.setattr(core, "run", lambda kws, **k: seen.setdefault("kws", kws) and
                        {"new": [job], "skipped_existing": 0, "portals": {"jobs.cz": "ok (1)"}})
    monkeypatch.setattr(core, "telegram_send", sent.append)
    telegram_bot.handle({"message": {"chat": {"id": 123}, "text": "/hledej python analytik"}}, "123")
    assert seen["kws"] == ["python", "analytik"]
    assert len(sent) == 2 and sent[1].startswith("<b>Scraping dokončen</b>") and "Nových nabídek (uloženo): 1" in sent[1]
    assert "Tajný název" not in sent[1] and "rpd/1" not in sent[1]  # jen počet, žádný výčet nabídek


def test_mcp_tool_returns_short_summary(monkeypatch):
    import mcp_server
    monkeypatch.setattr(core, "run", lambda kws, dry_run: {"new": [1, 2], "skipped_existing": 3,
                                                           "portals": {"jobs.cz": "ok (5)"}})
    out = mcp_server.run_scrape(["python"], True)
    assert "2" in out and "3" in out and "jobs.cz" in out


def test_place_ok():
    assert core.place_ok("Pardubice – Polabiny")
    assert core.place_ok("Slezské Předměstí, Hradec Králové")
    assert core.place_ok("Rychnov nad Kněžnou")
    assert core.place_ok("")  # prázdné místo se nevyřazuje
    assert core.place_ok("Holice") and core.place_ok("Býšť") and core.place_ok("Svítkov, Pardubice")  # 24. 11. okolí Pardubic
    for out in ("Lázně Bohdaneč", "Chrudim", "Havlíčkův Brod", "Kolín", "Středočeský kraj", "Celá ČR"):
        assert not core.place_ok(out)


def test_parse_cz_date_feb_29_in_common_year():
    assert core.parse_cz_date("29. února", date(2027, 3, 5)) is None  # dřív ValueError -> spadl celý portál


def test_split_duplicates_keeps_newest_and_worked_rows():
    row = lambda id, status, created: {"id": id, "key": ("a", "f", "m"), "status": status, "created": created}
    rows = [row("new2", "Nový", "2026-11-03"), row("new1", "Nový", "2026-11-01"),
            row("sent", "Odesláno", "2026-11-05"), row("sent2", "Odesláno", "2026-11-06")]
    keep, dups = core.split_duplicates(rows)
    assert keep[("a", "f", "m")]["id"] == "sent2"  # řádek, se kterým uživatel pracoval, má přednost
    assert sorted(dups) == ["new1", "new2"]  # jiný stav než "Nový" se nikdy nearchivuje


def test_bot_reports_failed_run(monkeypatch):
    import telegram_bot
    sent = []
    def boom(*a, **k):
        raise httpx.ConnectError("x")
    monkeypatch.setattr(core, "run", boom)
    monkeypatch.setattr(core, "telegram_send", sent.append)
    telegram_bot.handle({"message": {"chat": {"id": 123}, "text": "/hledej python"}}, "123")
    assert sent[-1] == "Hledání selhalo: ConnectError"


# ---------------------------------------------------------------- hledání a běh (mock sítě)
def _card(n, posted="Přidáno před 30 dny"):
    return (f'<article class="SearchResultCard"><a class="SearchResultCard__titleLink" href="/rpd/{n}/">T{n}</a>'
            f'<span class="SearchResultCard__status">{posted}</span></article>')


def _search(monkeypatch, handler):
    monkeypatch.setattr(core, "REQUEST_PAUSE", 0)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return core.search_portal(client, "jobs.cz", ["x"])


def test_old_offers_and_404_city_are_not_layout_changed(monkeypatch):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if "kostelec" in req.url.path:
            return httpx.Response(404)
        return httpx.Response(200, text=f"<html>{_card(1, '1. ledna')}</html>")  # karty jsou, ale staré
    jobs, failed = _search(monkeypatch, handler)  # dřív LayoutChanged
    assert jobs == [] and failed == 0


def test_empty_200_everywhere_is_layout_changed(monkeypatch):
    handler = lambda req: httpx.Response(200, text="" if req.url.path == "/robots.txt" else "<html></html>")
    with pytest.raises(core.LayoutChanged):
        _search(monkeypatch, handler)


def test_one_failed_query_keeps_other_results(monkeypatch):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if "pardubice" in req.url.path:
            return httpx.Response(503)
        return httpx.Response(200, text=f"<html>{_card(7, 'Přidáno dnes')}</html>")
    jobs, failed = _search(monkeypatch, handler)
    assert [j.url for j in jobs] == ["https://www.jobs.cz/rpd/7/"] and failed == 1


def test_robots_5xx_means_disallowed():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert not core.robots_parser(client, "https://x.cz").can_fetch(core.USER_AGENT, "https://x.cz/nabidky/")


def test_robots_checked_for_every_url(monkeypatch):
    asked = []
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /prace/pardubice/\n")
        asked.append(req.url.path)
        return httpx.Response(200, text=f"<html>{_card(7, 'Přidáno dnes')}</html>")
    _search(monkeypatch, handler)
    assert asked and not any("pardubice" in p for p in asked)  # zakázaná lokalita se nestáhne


def test_robots_disallow_all_raises(monkeypatch):
    handler = lambda req: httpx.Response(200, text="User-agent: *\nDisallow: /\n")
    with pytest.raises(core.RobotsDisallowed):
        _search(monkeypatch, handler)


def test_jobs_cz_nabidka_uuid_maps_to_rpd():
    u1, u2 = "aaaaaaaa-1111-2222-3333-444444444444", "bbbbbbbb-1111-2222-3333-444444444444"
    card = lambda u: f'<article id="advert-{u}"><a data-testid="advert-link" href="/nabidka/{u}/?rps=2233">T</a></article>'
    # jen escapovaný JSON (RSC) s advertId ... recruitmentId; u2 ve stránce ID nemá -> karta se zahodí (404)
    js = f'<script>{{\\"metadata\\":{{\\"advertId\\":\\"{u1}\\"}},\\"deprecated\\":{{\\"recruitmentId\\":2001000001}}}}</script>'
    jobs = core.parse_jobs_cz(card(u1) + card(u2) + js)
    assert [j.url for j in jobs] == ["https://www.jobs.cz/rpd/2001000001/"]


def test_jobs_cz_link_without_rpd_keeps_query():
    h = '<article class="SearchResultCard"><a class="SearchResultCard__titleLink" href="https://f.jobs.cz/d?id=5&r=detail">T</a></article>'
    assert core.parse_jobs_cz(h)[0].url == "https://f.jobs.cz/d?id=5&r=detail"


class _FakeNotion:
    def __init__(self, fail=False, rows=()):
        self.created, self.archived, self.fail, self.rows = [], [], fail, list(rows)

    def load_rows(self):
        return self.rows

    def create(self, j, note=""):
        if self.fail:
            raise httpx.ConnectError("x")
        self.created.append(j)
        self.notes = getattr(self, "notes", []) + [note]

    def archive(self, i):
        self.archived.append(i)

    def close(self):
        self.closed = True


def _run(monkeypatch, notion, dry_run, detail="", title="Analytik", posted=None):
    job = core.Job(title, "Firma", "Pardubice", "jobs.cz", "https://www.jobs.cz/rpd/1/", posted)
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("NOTION_DATABASE_ID", "d")
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    monkeypatch.setattr(core, "Notion", lambda *a: notion)
    monkeypatch.setattr(core, "search_portal", lambda c, n, k: ([job] if n == "jobs.cz" else [], 0))
    monkeypatch.setattr(core, "fetch_detail_text", lambda *a: detail)
    return core.run(["x"], dry_run=dry_run)


def test_cli_notify_escapes_and_survives_telegram_error(monkeypatch, capsys):
    import scrape
    res = {"new": [], "skipped_existing": 2, "excluded": {"ridicak": 1}, "manual_check": 0,
           "duplicates_archived": 0, "write_errors": 0,
           "portals": {"jobs.cz": "error: HTTPStatusError: url '...?q=x&page=1' <Response>"}}
    sent = []
    monkeypatch.setattr(core, "run", lambda *a, **k: res)
    monkeypatch.setattr(core, "telegram_configured", lambda: True)
    monkeypatch.setattr(core, "telegram_send", sent.append)
    monkeypatch.setattr("sys.argv", ["scrape.py", "x", "--notify"])
    scrape.main()
    assert sent[0].startswith("<b>Scraping dokončen</b>")  # posílá se i při 0 nových
    assert "&amp;page=1" in sent[0] and "&lt;Response&gt;" in sent[0]
    def fail(t):
        raise RuntimeError("Telegram sendMessage selhal (400): bad")
    monkeypatch.setattr(core, "telegram_send", fail)
    scrape.main()  # selhání Telegramu nesmí shodit běh
    assert "oznámení selhalo" in capsys.readouterr().out


def test_night_shift_in_detail_excluded(monkeypatch):
    n = _FakeNotion()
    res = _run(monkeypatch, n, False, detail="Noční směny 22:00-6:00")
    assert res["excluded"] == {"noc": 1} and res["new"] == [] and n.created == []


def test_vzv_in_detail_excluded_even_as_advantage(monkeypatch):
    n = _FakeNotion()
    res = _run(monkeypatch, n, False, detail="Požadujeme\nOprávnění VZV výhodou")
    assert res["excluded"] == {"vzv": 1} and res["new"] == [] and n.created == []


def test_dry_run_writes_nothing(monkeypatch):
    n = _FakeNotion()
    res = _run(monkeypatch, n, True)
    assert len(res["new"]) == 1 and n.created == [] and n.archived == []


def test_failed_notion_write_does_not_abort_run(monkeypatch):
    res = _run(monkeypatch, _FakeNotion(fail=True), False)
    assert res["write_errors"] == 1 and res["new"] == []


def test_bot_escapes_user_keywords(monkeypatch):
    import telegram_bot
    sent = []
    monkeypatch.setattr(core, "run", lambda *a, **k: {"new": [], "skipped_existing": 0, "portals": {}})
    monkeypatch.setattr(core, "telegram_send", sent.append)
    telegram_bot.handle({"message": {"chat": {"id": 123}, "text": "/hledej <python>"}}, "123")
    assert "&lt;python&gt;" in sent[0] and "<python>" not in sent[0]


def test_rejected_offer_is_not_written_again(monkeypatch):
    """Řádek ve stavu "Vyřazeno" zůstává v Notionu, takže se stejný inzerát znovu nezapíše (ani se změněným názvem)."""
    url = "https://www.jobs.cz/rpd/1/"
    for title in ("Analytik", "Analytik / Analytička"):  # stejný název (klíč) i změněný (jen URL)
        row = {"id": "r1", "url": url, "key": (title.lower(), "firma", "pardubice"),
               "created": "2026-11-05T08:00:00.000Z", "status": "Vyřazeno"}
        n = _FakeNotion(rows=[row])
        res = _run(monkeypatch, n, False)
        assert n.created == [] and res["new"] == [] and res["skipped_existing"] == 1 and n.archived == []


# ---------------------------------------------------------------- opravy z auditu
def test_search_continues_when_page_is_all_repeats(monkeypatch):
    """Stránka 1 jen z už nalezených nabídek (překryv měst) nesmí zastavit čtení stránky 2."""
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        page = req.url.params.get("page")
        if "hradec" in req.url.path:
            return httpx.Response(200, text=f"<html>{_card(1, 'Přidáno dnes')}</html>" if page == "1" else "<html></html>")
        body = _card(1, "Přidáno dnes") if page == "1" else _card(2, "Přidáno dnes") if page == "2" else ""
        return httpx.Response(200, text=f"<html>{body}</html>")
    jobs, _ = _search(monkeypatch, handler)
    assert {j.url for j in jobs} == {"https://www.jobs.cz/rpd/1/", "https://www.jobs.cz/rpd/2/"}


def test_blank_company_and_place_are_not_deduplicated():
    row = lambda id: {"id": id, "key": ("skladník", "", ""), "status": "Nový", "created": id}
    keep, dups = core.split_duplicates([row("1"), row("2")])
    assert dups == [] and keep == {}


def test_write_error_reason_is_status_code_only(monkeypatch):
    def fail(j, note=""):
        raise httpx.HTTPStatusError("url s tokenem", request=httpx.Request("POST", "https://api.notion.com/v1/pages"),
                                    response=httpx.Response(400))
    n = _FakeNotion()
    n.create = fail
    res = _run(monkeypatch, n, False)
    assert res["write_errors"] == 1 and res["first_write_error"] == "400"
    assert "(první: 400)" in core.summary(res) and "token" not in core.summary(res)


def test_send_retries_after_429(monkeypatch):
    slept, calls = [], []
    monkeypatch.setattr(core.time, "sleep", slept.append)
    def handler(req):
        calls.append(1)
        return httpx.Response(429, headers={"Retry-After": "3"}) if len(calls) == 1 else httpx.Response(200)
    r = core._send(httpx.Client(transport=httpx.MockTransport(handler)), "POST", "https://api.notion.com/v1/pages")
    assert r.status_code == 200 and len(calls) == 2 and slept == [3.0]


def test_load_rows_follows_pagination():
    def handler(req):
        cursor = __import__("json").loads(req.content).get("start_cursor")
        page = lambda i: {"id": i, "created_time": "2026-11-0" + i, "properties": {core.COL_TITLE: {"title": [{"plain_text": "T" + i}]}}}
        if cursor is None:
            return httpx.Response(200, json={"results": [page("1")], "has_more": True, "next_cursor": "c2"})
        return httpx.Response(200, json={"results": [page("2")], "has_more": False})
    n = core.Notion.__new__(core.Notion)
    n.c, n.ds_id = httpx.Client(transport=httpx.MockTransport(handler)), "ds"
    assert [r["id"] for r in n.load_rows()] == ["1", "2"]


def test_second_live_run_is_refused_while_lock_is_held(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "LOCK_FILE", tmp_path / ".run.lock")
    monkeypatch.setattr(core, "_run", lambda kws, dry, jobs=None: {"ok": True})
    with core._run_lock():
        with pytest.raises(SystemExit):
            core.run(["x"])
        assert core.run(["x"], dry_run=True) == {"ok": True}  # dry-run zámek nepotřebuje
    assert core.run(["x"]) == {"ok": True} and not core.LOCK_FILE.exists()


# ---------------------------------------------------------------- opravy z druhého auditu
def _row(id, url, portal="jobs.cz", status="Nový", created="2026-11-01"):
    return {"id": id, "url": url, "key": core._key("Analytik", "Firma", "Pardubice"),
            "created": created, "status": status}


def test_archive_failure_does_not_abort_run(monkeypatch):
    class Flaky(_FakeNotion):
        def archive(self, i):
            raise httpx.ConnectError("x")  # výpadek Notionu u duplicity
    n = Flaky(rows=[_row("old", "u1"), _row("new", "u2", created="2026-11-05")])
    res = _run(monkeypatch, n, False)
    assert res["write_errors"] == 1 and res["duplicates_archived"] == 0 and "portals" in res  # běh doběhl


def test_same_offer_on_other_portal_is_not_written_again(monkeypatch):
    n = _FakeNotion(rows=[_row("r1", "https://www.jenprace.cz/nabidka/1", portal="jenprace.cz")])
    res = _run(monkeypatch, n, False)  # kandidát je jobs.cz se stejným názvem, firmou, místem -> jeden řádek
    assert n.created == [] and res["skipped_existing"] == 1 and n.archived == []


def test_same_offer_on_same_portal_is_still_skipped(monkeypatch):
    n = _FakeNotion(rows=[_row("r1", "https://www.jobs.cz/rpd/99/")])  # jiné URL (repost), stejný portál
    res = _run(monkeypatch, n, False)
    assert n.created == [] and res["skipped_existing"] == 1


def test_split_duplicates_merges_across_portals():
    keep, dups = core.split_duplicates([_row("a", "u1", "jobs.cz"), _row("b", "u2", "jenprace.cz", created="2026-11-02")])
    assert dups == ["a"] and keep[("analytik", "firma", "pardubice")]["id"] == "b"  # starší pryč, novější zůstává, na portálu nezáleží


def test_load_rows_key_ignores_portal():
    page = {"id": "1", "created_time": "t", "properties": {
        core.COL_TITLE: {"title": [{"plain_text": "Analytik "}]}, core.COL_COMPANY: {"rich_text": [{"plain_text": "Firma"}]},
        core.COL_PLACE: {"rich_text": [{"plain_text": "Pardubice"}]}, core.COL_PORTAL: {"select": {"name": "jenprace.cz"}}}}
    n = core.Notion.__new__(core.Notion)
    n.c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"results": [page], "has_more": False})))
    n.ds_id = "ds"
    assert n.load_rows()[0]["key"] == ("analytik", "firma", "pardubice")


def test_run_archives_duplicates_but_dry_run_does_not(monkeypatch):
    rows = [_row("old", "u1"), _row("newer", "u2", created="2026-11-03"), _row("worked", "u3", status="Odesláno", created="2026-11-05")]
    n = _FakeNotion(rows=rows)
    res = _run(monkeypatch, n, False)
    assert sorted(n.archived) == ["newer", "old"] and res["duplicates_archived"] == 2  # řádek se změněným stavem má přednost a zůstává
    n = _FakeNotion(rows=rows)
    res = _run(monkeypatch, n, True)
    assert n.archived == [] and res["duplicates_archived"] == 2  # dry-run jen spočítá


def test_notion_client_is_closed_after_run(monkeypatch):
    n = _FakeNotion()
    _run(monkeypatch, n, False)
    assert n.closed
    n = _FakeNotion(fail=True)
    n.load_rows = lambda: 1 / 0  # i při chybě se klient zavře
    with pytest.raises(ZeroDivisionError):
        _run(monkeypatch, n, False)
    assert n.closed


def test_telegram_send_splits_long_text_without_losing_lines(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(core, "_send", lambda c, m, u, **kw: sent.append(kw["json"]["text"]) or httpx.Response(200))
    core.telegram_send(chr(10).join(f"řádek {i} " + "x" * 90 for i in range(200)))
    assert len(sent) > 1 and all(len(t) <= 4000 for t in sent)
    assert sum(t.count(chr(10)) for t in sent) == 200  # žádný řádek se neztratil ani nezdvojil


def test_stale_lock_is_ignored_and_removed(monkeypatch, tmp_path):
    import os
    import time
    lock = tmp_path / ".run.lock"
    lock.write_text("")
    old = time.time() - core.LOCK_MAX_AGE - 10
    os.utime(lock, (old, old))
    monkeypatch.setattr(core, "LOCK_FILE", lock)
    with core._run_lock():
        assert lock.exists()  # zámek převzal tento běh
    assert not lock.exists()


def test_newer_offer_replaces_older_row(monkeypatch):
    old = _row("old", "https://www.jenprace.cz/nabidka/1", portal="jenprace.cz", created="2026-11-01T08:00:00.000Z")
    n = _FakeNotion(rows=[old])
    res = _run(monkeypatch, n, False, posted=date(2026, 11, 10))  # inzerát novější než zápis -> nový se zapíše, starý pryč
    assert len(n.created) == 1 and n.archived == ["old"] and res["duplicates_archived"] == 1
    n = _FakeNotion(rows=[old])
    res = _run(monkeypatch, n, True, posted=date(2026, 11, 10))
    assert n.created == [] and n.archived == [] and res["duplicates_archived"] == 1 and len(res["new"]) == 1  # dry-run
    n = _FakeNotion(rows=[old])
    res = _run(monkeypatch, n, False, posted=date(2026, 11, 1))  # stejný den: není novější, jinak by se přepisovalo při každém běhu
    assert n.created == [] and n.archived == [] and res["skipped_existing"] == 1
    worked = dict(old, status="Odesláno")
    n = _FakeNotion(rows=[worked])
    _run(monkeypatch, n, False, posted=date(2026, 11, 10))  # řádek, se kterým uživatel pracoval, se nearchivuje a nepřepisuje
    assert n.created == [] and n.archived == []


def test_failed_write_does_not_archive_older_row(monkeypatch):
    n = _FakeNotion(fail=True, rows=[_row("old", "u", created="2026-11-01T08:00:00.000Z")])
    res = _run(monkeypatch, n, False, posted=date(2026, 11, 10))
    assert res["write_errors"] == 1 and n.archived == []  # starý řádek zůstane, když nový nejde zapsat


# ---------------------------------------------------------------- decide(): pravidla bez profilů (ruční hledání)
def _decide(title, text="", place="Pardubice", profiles=None, fetch=None, company="Firma"):
    j = core.Job(title, company, place, "jobs.cz", "https://www.jobs.cz/rpd/1/")
    return core.decide(j, fetch or (lambda: text), profiles, core.load_blacklist())


def test_decide_title_rules_without_profiles():
    """Ruční hledání (profiles=None): blacklist, lokalita a tvrdá pravidla, žádný whitelist."""
    ok = lambda t, **k: _decide(t, **k).keep
    why = lambda t, **k: _decide(t, **k).reason
    assert why("Recepční na ubytovně") == "blacklist"
    assert why("Finanční poradce - F2F") == "blacklist"
    assert why("Obchodník door to door") == "blacklist"
    assert why("Montér/opravář plynovodů") == "blacklist"
    assert why("Ženy a reality | Rychnov") == "blacklist"
    assert why("Prodavač/ka - Choceň", place="Choceň") == "lokalita"
    assert ok("Prodavač/ka - Pardubice")  # prodavač není na blacklistu
    assert ok("Pracovník/ice pro montáž sedaček")
    assert ok("Specialista prodeje - home office") and ok("Obchodní zástupce v B2B")
    assert why("Operátor výroby - noční směny") == "noc"
    assert why("Skladník, 12h denní i noční") == "noc"
    assert ok("Skladník, bez nočních, víkendy volné")
    assert why("MUDr. / lékařka na ambulanci") == "blacklist"
    assert why("Pracovník v sociálních službách") == "blacklist"
    assert why("Pečovatelka / pečující") == "blacklist"
    assert why("Asistent péče v domově pro seniory") == "blacklist"
    assert ok("Vánoční příprava skladu")  # "vánoční" není noční
    assert why("Skladník - řidič") == "blacklist"  # řidič platí vždy, whitelist "skladn" je zrušen
    assert why("Prodavač/pokladní") == "blacklist"
    assert why("Skladník - řidič VZV") == "blacklist"
    assert why("Skladník (bez nutnosti VZV)") == "vzv"
    assert why("Obsluha vysokozdvižného vozíku") == "vzv"
    assert why("Skladník - noční směny") == "noc"
    assert why("Kuchař / kuchařka") == "blacklist"
    assert why("Stavbyvedoucí senior") == "blacklist"
    assert why("Tech Lead Product Security") == "blacklist"
    assert why("Disponent MKD s ruštinou nebo ukrajinštinou") == "blacklist"
    assert why("Dokumentarista IPS") == "blacklist"


def test_hard_reason_driving_licence_only_as_requirement():
    h = core.hard_reason
    assert h("Něco\nŘidičský průkaz B\nDalší") == "ridicak"
    assert h("Řidičské oprávnění sk. B (aktivní řidič)") == "ridicak"
    assert h("Výhodou vám bude řidičský průkaz sk. B") is None  # od 24. 11. „výhodou“ projde
    assert h("Řidičský průkaz skupiny B - vítán") is None
    assert h("Řidičský průkaz sk. B není podmínkou") is None
    assert h("Výhody:\n- řidičský průkaz\n- angličtina") is None  # pod nadpisem „Výhody:“
    assert h("Požadujeme:\n- řidičský průkaz skupiny B") == "ridicak"
    assert h("Řidičský průkaz sk. B je nutností. Výhodou je angličtina.") == "ridicak"  # výhodou v jiné větě
    assert h("Výhodou je angličtina. Řidičský průkaz skupiny B je podmínkou.") == "ridicak"
    assert h("Výhodou: znalost AJ\nPožadujeme:\n- řidičský průkaz") == "ridicak"  # nejbližší nadpis je „Požadujeme:“
    assert h("Požadujeme řidičského průkazu skupiny B") == "ridicak"  # skloňování (dřív neodchyceno)
    assert h("Máte řidičák? Super") == "ridicak"
    assert h("Platné ŘP skupiny B") == "ridicak"
    assert h("Řidič / Řidička\nPrávo") is None  # samotné slovo řidič není oprávnění
    assert h("Bude vás zajímat naše řešení zpráv") is None  # "řp" uvnitř slova nesmí chytat
    from bs4 import BeautifulSoup
    html = "<ul><li>Řidičský průkaz sk. B <strong>výhodou</strong></li><li>Angličtina</li></ul>"
    assert h(BeautifulSoup(html, "html.parser").get_text("\n", strip=True)) == "ridicak"


def test_hard_reason_shifts():
    h = core.hard_reason
    assert h("Pracovní doba\nDvousměnný provoz včetně nočních směn") == "noc"
    assert h("Noční směny 22:00-6:00") == "noc"
    assert h("Pracovní doba: bez nočních směn") is None
    assert h("Noční směny nejsou") is None
    assert h("Pracovní doba\nPraktická pomoc, žádné noční") is None
    assert h("Ranní a odpolední směny") is None
    assert h("Benefity\nVánoční odměny a firemní večírek") is None
    assert h("Noční směny 22-6\nPráce bez nutnosti praxe") == "noc"  # zápor jen na stejném řádku
    assert h("Dvousměnný provoz, pondělí až pátek") is None  # dvousměnný je v pořádku
    assert h("Práce v nepřetržitém provozu") == "nepretrzity"
    assert h("Nepřetržitý provoz 24/7") == "nepretrzity"
    assert h("Non-stop provoz") == "nepretrzity"  # holé „non-stop“ bez provozu/směn už nestačí
    assert h("Pracujeme bez nepřetržitého provozu") is None
    assert h("Třísměnný provoz") == "trismenny"
    assert h("Práce na 3 směny") == "trismenny"
    assert h("Pracovní doba: tři směny týdně střídání") == "trismenny"


# ---------------------------------------------------------------- profese.json, whitelist, detail
# zmrazená kopie: profese.json mění automatika (ladění oborů), testy chování na ní nesmí záviset
PROFILES_FIXTURE = FIX / "profese.json"
PROFILES = _load_shipped(PROFILES_FIXTURE)


def _profiles_with_detail_discovery(tmp_dir):
    """Profily se zapnutými signály (v profese.json jsou přejmenované na `signaly_vypnuto`)."""
    data = json.loads(PROFILES_FIXTURE.read_text(encoding="utf-8"))
    for c in data["kategorie"]:
        if "signaly_vypnuto" in c:
            c["signaly"] = c.pop("signaly_vypnuto")
    path = tmp_dir / "profese_detail.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return _load_shipped(path)
CAT = {c["nazev"].split()[0]: c["nazev"] for c in PROFILES}  # "1" -> "1 Zákaznická podpora"


def test_profiles_and_blacklist_files_are_valid():
    """Platnost DODÁVANÉHO profese.json (mění ho i automatika): čísla rostou = priorita, výrazy jdou zkompilovat."""
    shipped = _load_shipped()
    nums = [int(c["nazev"].split()[0]) for c in shipped]
    assert shipped and nums == sorted(nums) and len(set(nums)) == len(nums)
    every = _load_shipped(vypnute=True)
    assert len({int(c["nazev"].split()[0]) for c in every}) == len(every)  # vypnuté nesdílí číslo s aktivními
    assert all(c["search"] and c["title"] for c in every)
    kws = core.search_keywords(shipped)
    assert len(kws) == len(set(kws))
    bl = core.load_blacklist()
    for w in ("kuchař", "recepční", "řidič", "finanční poradc", "montér", "pokladní"):
        assert w in bl
    assert not any(w.startswith("#") or w != w.lower() for w in bl)


def test_whitelist_title_match_gives_category_and_priority():
    d = lambda t, text="": _decide(t, text, profiles=PROFILES)
    cases = {
        "Specialista zákaznické péče": "1", "Technická podpora L1/L2": "1", "Specialista reklamací": "1",
        "Operátor/ka infolinky": "1", "Administrátor objednávek": "2", "Koordinátor servisu": "2",
        "Asistent prodeje": "2", "Administrativní pracovník": "2", "Referent back office": "2",
        "Zástupce vedoucího prodejny": "3", "Vedoucí prodejny": "3", "Vedoucí směny / úseku": "3",
        "Prodejce elektroniky": "4", "Prodejce u operátora O2": "4", "Inside sales manager": "4",
        "Skladník": "5", "Montážní pracovník": "5",
        "Specialista IT podpory": "1", "IT helpdesk L1": "1", "L1/L2 support": "1",
        "Customer Care Specialist": "1", "Klientský servis - příchozí hovory": "1", "Pracovník infocentra": "1",
        "Sekretářka": "2", "Specialista metodické podpory, oblast fakturace": "2",
        "Prodejce mobilních telefonů junior": "4", "Prodejce / prodejkyně ICT": "4",
        "Asistent nákupčího": "2", "Project Administrator": "2", "Projektový administrátor": "2",
        "Koordinátor/ka projektů (práce s AI)": "6", "Specialista pro umělou inteligenci": "6",
        # 2026-12-01: přechýlení přes lomítko a obchodní pozice (obecné názvy, ne skutečné reakce: repo je veřejné)
        "Asistent/ka prodeje": "2", "Referent/ka obchodní administrativy": "2",
        "Specialista/ka podpory obchodu": "2", "Telefonista/ka klientské péče": "1",
        "Zástupce / zástupkyně vedoucí/ho prodejny": "3", "Zástupce / Vedoucího prodejny": "3",
        "Vedoucí oddělení drogerie": "3", "Pracovník/ce ve skladu": "5",
        "Specialista/ka prodeje": "4", "Sales manager": "4", "Obchodník/obchodnice": "4",
        "Obchodní konzultant/ka": "4", "Konzultant/ka prodeje": "4", "Klientský poradce / poradkyně": "4",
    }
    for title, num in cases.items():
        r = d(title)
        assert r.keep and r.category == CAT[num] and r.source == "název", (title, r)
    assert d("Zákaznická podpora - montáž").category == CAT["1"]  # vyšší priorita vyhrává


def test_title_normalization_and_sales_exclusions():
    assert core.norm_title("Zástupce / zástupkyně vedoucí/ho prodejny") == "zástupce vedoucí prodejny"
    assert core.norm_title("Referent(ka) logistiky") == "referent logistiky"
    assert core.norm_title("Prodej/servis kol") == "prodej/servis kol"  # jen ženské tvary, ne jiná slova
    d = lambda t, text="": _decide(t, text, profiles=PROFILES)
    for t in ("Investiční obchodník", "Finanční poradce", "Obchodník s realitami", "Vedoucí oddělení výroby"):
        assert not d(t).keep, t
    assert d("Obchodník na pobočce", "Spolupráce na IČO").reason == "pravidlo"
    assert d("Řidič/ka sk. C").reason == "blacklist"  # normalizace blacklist neobchází


def test_no_title_match_and_no_signals_is_rejected():
    r = _decide("Operátor výroby", "Obsluha stroje, balení, údržba", profiles=PROFILES)
    assert not r.keep and r.reason == "bez_shody"


def test_detail_discovery_is_off_in_shipped_profiles():
    """Nálezy z detailu daly v dry-runech jen šum (Foxconn, SERVISBAL), signály jsou vypnuté."""
    text = "Čeká vás práce s příchozími hovory a řešení reklamací zákazníků. Nabízíme benefity."
    r = _decide("Referent obsluhy klientů", text, profiles=PROFILES)
    assert not r.keep and r.reason == "bez_shody"
    assert not any(c["signaly"] for c in PROFILES)


def test_detail_discovery_needs_two_different_signals(tmp_path):
    PROFILES = _profiles_with_detail_discovery(tmp_path)
    text = "Čeká vás práce s příchozími hovory a řešení reklamací zákazníků. Nabízíme benefity."
    r = _decide("Referent obsluhy klientů", text, profiles=PROFILES)
    assert r.keep and r.source == "detail" and r.category == CAT["1"] and r.score >= 2
    r = _decide("Referent obsluhy klientů", "Řešení reklamací", profiles=PROFILES)  # jen jeden signál
    assert not r.keep and r.reason == "bez_shody"
    r = _decide("Referent obsluhy klientů", text + " Požadujeme řidičský průkaz.", profiles=PROFILES)
    assert not r.keep and r.reason == "ridicak"  # tvrdá pravidla platí i pro nalezené z detailu
    assert _decide("Kuchař - zákaznická linka", text, profiles=PROFILES).reason == "blacklist"


def test_category_5_is_never_found_from_detail():
    text = "montáž montáž sklad skladník skladové zásoby"
    assert not _decide("Referent", text, profiles=PROFILES).keep  # kat. 5 nemá signály


def test_hard_rules_apply_to_title_matches_in_detail():
    d = lambda text: _decide("Specialista zákaznické péče", text, profiles=PROFILES)
    assert d("Výhodou řidičský průkaz skupiny B").keep  # „výhodou“ projde
    assert d("Požadujeme řidičský průkaz skupiny B").reason == "ridicak"
    assert d("Noční směny").reason == "noc"
    assert d("Nepřetržitý provoz").reason == "nepretrzity"
    assert d("Třísměnný provoz").reason == "trismenny"
    assert d("Obsluha VZV").reason == "vzv"
    assert d("Dvousměnný provoz, pondělí až pátek").keep


def test_fakturant_only_basic_agenda():
    d = lambda text: _decide("Fakturant/ka", text, profiles=PROFILES)
    assert d("Vystavování faktur, kontrola plateb, komunikace s klienty").keep
    r = d("Samostatné vedení účetnictví a zpracování přiznání k DPH")
    assert not r.keep and r.reason == "pravidlo"
    assert _decide("Samostatná účetní", "vedení účetnictví", profiles=PROFILES).reason == "bez_shody"


def test_commission_ico_outbound_calls_drop_sales_and_call_centre():
    """Pravidlo převzaté z dřívějšího filtru: provize / IČO / odchozí hovory vyřadí prodej a call centrum."""
    d = lambda title, text: _decide(title, text, profiles=PROFILES)
    assert d("Prodejce elektroniky", "Provizní systém odměňování").reason == "pravidlo"
    assert d("Inside sales", "Spolupráce na IČO").reason == "pravidlo"
    assert d("Operátor/ka infolinky", "Příchozí i odchozí hovory").reason == "pravidlo"
    assert d("Prodejce elektroniky", "Fixní mzda, péče o stávající klienty").keep
    assert not d("Prodavač/ka", "Prémie a provize z prodeje").keep  # generický prodavač není v zadání (bez_shody)
    assert d("Vedoucí směny", "Prémie a provize z prodeje").keep  # retail management pod pravidlo nespadá


def test_decide_fetches_detail_at_most_once_and_only_when_needed():
    calls = []
    fetch = lambda: calls.append(1) or "Příchozí hovory, reklamace"
    _decide("Recepční", fetch=fetch, profiles=PROFILES)  # blacklist: detail netřeba
    _decide("Specialista", place="Kolín", fetch=fetch, profiles=PROFILES)  # lokalita: detail netřeba
    _decide("Noční operátor", fetch=fetch, profiles=PROFILES)  # tvrdé pravidlo v názvu
    assert calls == []
    _decide("Specialista zákaznické péče", fetch=fetch, profiles=PROFILES)
    assert calls == [1]


def test_unreachable_detail(tmp_path):
    none = lambda: None
    r = _decide("Vedoucí prodejny", fetch=none, profiles=PROFILES)
    assert r.keep and r.reason == "detail_neovereno" and r.category == CAT["3"]  # shoda v názvu se uloží
    r = _decide("Referent", fetch=none, profiles=_profiles_with_detail_discovery(tmp_path))
    assert not r.keep and r.reason == "detail_nedostupny"  # se signály: bez shody v názvu nelze rozhodnout (dočasné)
    # signály vypnuté (profese.json): bez shody v názvu se detail vůbec nestahuje
    r = _decide("Referent", fetch=lambda: pytest.fail("detail se nemá stahovat"), profiles=PROFILES)
    assert not r.keep and r.reason == "bez_shody"
    assert _decide("Analytik", fetch=none).keep  # ruční hledání: jako dřív se uloží


# ---------------------------------------------------------------- běh s profily, logy, Notion sloupce
def _run_profiles(monkeypatch, jobs, details, notion, dry_run=False, keywords=None, searched=None):
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("NOTION_DATABASE_ID", "d")
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    monkeypatch.setattr(core, "Notion", lambda *a: notion)

    def search(c, n, k):
        if searched is not None:
            searched.append(list(k))
        return (jobs if n == "jobs.cz" else [], 0)
    monkeypatch.setattr(core, "search_portal", search)
    fetched = []
    monkeypatch.setattr(core, "fetch_detail_text", lambda c, j, r: fetched.append(j.url) or details.get(j.url, ""))
    res = core.run(keywords, dry_run=dry_run)
    res["fetched"] = fetched
    return res


def _jobs():
    mk = lambda i, t: core.Job(t, "Firma", "Pardubice", "jobs.cz", f"https://www.jobs.cz/rpd/{i}/")
    return [mk(1, "Specialista zákaznické péče"), mk(2, "Operátor výroby"), mk(3, "Vedoucí prodejny"),
            mk(4, "Referent klientů")]


def test_profile_run_uses_profile_keywords_and_whitelist(monkeypatch, tmp_path):
    detail_profiles = _profiles_with_detail_discovery(tmp_path)
    monkeypatch.setattr(core, "load_profiles", lambda *a: detail_profiles)
    details = {"https://www.jobs.cz/rpd/3/": "Požadujeme řidičský průkaz skupiny B",
               "https://www.jobs.cz/rpd/4/": "příchozí hovory, helpdesk a reklamace zákazníků"}
    n, searched = _FakeNotion(), []
    res = _run_profiles(monkeypatch, _jobs(), details, n, searched=searched)  # bez klíčových slov = profily
    assert searched[0] == core.search_keywords(PROFILES)
    assert [(j.title, j.source) for j in res["new"]] == [("Specialista zákaznické péče", "název"),
                                                         ("Referent klientů", "detail")]
    assert res["from_detail"] == 1
    assert res["excluded"] == {"bez_shody": 1, "ridicak": 1}
    assert [j.title for j in n.created] == ["Specialista zákaznické péče", "Referent klientů"]
    assert n.created[0].category == CAT["1"]


def test_explicit_keywords_skip_whitelist(monkeypatch):
    n, searched = _FakeNotion(), []
    res = _run_profiles(monkeypatch, _jobs(), {}, n, keywords=["python"], searched=searched)
    assert searched[0] == ["python"] and len(res["new"]) == 4  # "Operátor výroby" projde: whitelist se neuplatní
    assert all(j.category == "" for j in res["new"])


def test_unverified_detail_is_saved_with_manual_label(monkeypatch):
    n = _FakeNotion()
    res = _run_profiles(monkeypatch, _jobs()[:1], {"https://www.jobs.cz/rpd/1/": None}, n)
    assert len(n.created) == 1 and n.notes == [core.MANUAL_LABEL] and res["manual_check"] == 1


def test_rejected_offers_are_logged_and_skipped_next_run(monkeypatch):
    details = {"https://www.jobs.cz/rpd/3/": "Požadujeme řidičský průkaz skupiny B"}
    first = _run_profiles(monkeypatch, _jobs(), details, _FakeNotion())
    assert first["excluded"] == {"bez_shody": 2, "ridicak": 1}
    rows = [r.split(";") for r in (core.LOG_DIR / "vyrazene.csv").read_text(encoding="utf-8-sig").splitlines()]
    assert rows[0][2] == "url" and {r[2] for r in rows[1:]} == {f"https://www.jobs.cz/rpd/{i}/" for i in (2, 3, 4)}
    assert sorted(r[6] for r in rows[1:]) == ["bez shody s obory"] * 2 + ["řidičské oprávnění"]  # důvod je v logu čitelně
    second = _run_profiles(monkeypatch, _jobs(), details, _FakeNotion(rows=[]))
    # přeskočí se jen vyřazení podle detailu (šetří stažení); podle názvu se vyhodnotí znovu (audit 2026-12-14:
    # nové synonymum z úlohy jinak 14 dní nezabralo) a detail se u nich ani tak nestahuje
    assert second["skipped_rejected"] == 1 and "https://www.jobs.cz/rpd/3/" not in second["fetched"]
    assert second["excluded"] == {"bez_shody": 2} and second["fetched"] == ["https://www.jobs.cz/rpd/1/"]


def test_skip_list_ignores_title_only_rejects_after_rule_change(monkeypatch, tmp_path):
    # vyřazeno „bez shody“, pak úloha přidá synonymum: příští běh nabídku musí pustit, ne přeskočit
    j = [core.Job("Vedoucí prodejny", "F", "Pardubice", "jobs.cz", "https://www.jobs.cz/rpd/7/")]
    data = json.loads(PROFILES_FIXTURE.read_text(encoding="utf-8"))
    data["kategorie"] = [c for c in data["kategorie"] if not c["nazev"].startswith("3 ")]  # obor ještě neexistuje
    narrow = tmp_path / "profese.json"
    narrow.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(core, "load_profiles", lambda *a, **k: _load_shipped(narrow))
    assert _run_profiles(monkeypatch, j, {}, _FakeNotion())["excluded"] == {"bez_shody": 1}
    monkeypatch.setattr(core, "load_profiles", lambda *a, **k: PROFILES)  # obor přidán
    res = _run_profiles(monkeypatch, j, {}, _FakeNotion())
    assert res["skipped_rejected"] == 0 and [x.title for x in res["new"]] == ["Vedoucí prodejny"]


def test_dry_run_logs_reasons_but_never_skips(monkeypatch):
    _run_profiles(monkeypatch, _jobs(), {}, _FakeNotion())  # ostrý běh zapíše skip-list
    res = _run_profiles(monkeypatch, _jobs(), {}, _FakeNotion(), dry_run=True)
    assert res["skipped_rejected"] == 0 and res["excluded"] == {"bez_shody": 2}  # dry-run vyhodnotí znovu
    assert (core.LOG_DIR / "vyrazene_dryrun.csv").exists()
    skip_before = (core.LOG_DIR / "vyrazene.csv").read_text(encoding="utf-8-sig")
    _run_profiles(monkeypatch, _jobs(), {}, _FakeNotion(), dry_run=True)
    assert (core.LOG_DIR / "vyrazene.csv").read_text(encoding="utf-8-sig") == skip_before  # dry-run skip-list nemění


def test_transient_detail_failure_is_not_logged(monkeypatch, tmp_path):
    detail_profiles = _profiles_with_detail_discovery(tmp_path)  # bez signálů by se detail vůbec nestahoval
    monkeypatch.setattr(core, "load_profiles", lambda *a: detail_profiles)
    j = [core.Job("Referent klientů", "F", "Pardubice", "jobs.cz", "https://www.jobs.cz/rpd/9/")]
    res = _run_profiles(monkeypatch, j, {"https://www.jobs.cz/rpd/9/": None}, _FakeNotion())
    assert res["excluded"] == {"detail_nedostupny": 1}
    assert not (core.LOG_DIR / "vyrazene.csv").exists()  # příště se vyhodnotí znovu


def test_notion_create_writes_optional_columns_only_when_present(monkeypatch):
    sent = []
    monkeypatch.setattr(core, "_send", lambda c, m, u, **kw: sent.append(kw["json"]) or httpx.Response(200, request=httpx.Request(m, u)))
    n = core.Notion.__new__(core.Notion)
    n.c, n.ds_id, n.has_note = None, "ds", False
    j = core.Job("Vedoucí prodejny", "F", "Pardubice", "jobs.cz", "u", posted=date(2026, 12, 3),
                 category="3 Retail management", source="název")
    n.optional = frozenset({core.COL_CATEGORY, core.COL_SOURCE, core.COL_DATE})
    n.create(j)
    props = sent[-1]["properties"]
    assert props[core.COL_CATEGORY] == {"select": {"name": "3 Retail management"}}
    assert props[core.COL_SOURCE] == {"select": {"name": "název"}} and "Skóre" not in props  # Skóre zrušeno 2026-12-14
    assert props[core.COL_DATE] == {"date": {"start": "2026-12-03"}}
    n.create(core.Job("X", "F", "P", "jobs.cz", "u2", posted=date(2026, 12, 1), posted_exact=False))
    assert core.COL_DATE not in sent[-1]["properties"]  # hrubý štítek „Méně než 2 týdny“ není datum zveřejnění
    n.optional = frozenset()  # sloupce v databázi nejsou -> zápis nesmí spadnout na neexistující vlastnosti
    n.create(j)
    assert core.COL_CATEGORY not in sent[-1]["properties"] and core.COL_URL in sent[-1]["properties"]


def test_summary_lists_reasons_and_missing_columns():
    res = {"new": [1], "skipped_existing": 2, "excluded": {"ridicak": 5, "noc": 1}, "from_detail": 1,
           "skipped_rejected": 3, "missing_columns": ["Date"], "write_errors": 0, "portals": {"jobs.cz": "ok (9)"}}
    out = core.summary(res)
    assert "vyřazeno: 6 (řidičské oprávnění 5, noční směny 1)" in out
    assert "nalezeno z detailu" in out and "Date" in out and "nedávno vyřazeno): 3" in out



def test_decide_hard_rejection_note_contains_matched_text():
    job = core.Job("Specialista", "Firma", "Pardubice", "jobs.cz", "https://x/1")
    d = core.decide(job, lambda: "Požadujeme řidičský průkaz skupiny B.\nNabízíme benefity.", None, [])
    assert (d.keep, d.reason) == (False, "ridicak")
    assert "řidičský průkaz" in d.note
    d = core.decide(job, lambda: "Provoz firmy\nPracujeme v nepřetržitém provozu 24/7.", None, [])
    assert d.reason == "nepretrzity" and "24/7" in d.note


def test_noise_regressions_from_first_full_dry_run():
    """Nabídky, které první ostrý dry-run zbytečně uložil (Foxconn, revizní technik, generický prodavač)."""
    profiles = PROFILES
    d = lambda title, text: core.decide(core.Job(title, "F", "Pardubice", "jobs.cz", "https://x/9"), lambda: text, profiles, [])
    assert not d("Technik výroby (m/ž) - herních konzolí", "Elektronika, tarifní mzda, výroba elektroniky").keep
    assert not d("Revizní technik | Technická podpora projektů a realizace", "Revize elektro").keep
    assert not d("Prodavač / prodavačka", "Prodej pečiva").keep
    assert d("Specialista technické podpory zákazníků", "Příchozí hovory, helpdesk").keep
    assert d("Prodavač/ka - vedoucí směny", "Řízení směny").keep


def test_it_support_only_l1_l2_not_expert():
    d = lambda title: _decide(title, "Běžná náplň práce", profiles=PROFILES)
    for title in ("Specialista IT podpory", "IT helpdesk L1", "Technik IT support L2", "L1 podpora uživatelů"):
        assert d(title).category == CAT["1"], title
    for title in ("Senior IT support specialist", "IT podpora L3 expert", "Vedoucí IT podpory", "IT architekt"):
        r = d(title)
        assert not r.keep or r.category != CAT["1"], (title, r)


def test_nonstop_needs_operation_context():
    h = core.hard_reason
    assert h("Hotline 24/7") is None  # služba firmy, ne směny (dry-run: motopůjčovna)
    assert h("možnost využití nonstop online lékařské poradny") is None  # benefit (dry-run: Kaufland)
    assert h("Pracujeme v nepřetržitém provozu") == "nepretrzity"
    assert h("Provoz 24/7") == "nepretrzity"
    assert h("Nonstop provoz, směny") == "nepretrzity"
    assert h("směny 24/7") == "nepretrzity"
    assert h("provoz 24 hodin denně") == "nepretrzity"


def test_home_office_passes_region_level_place():
    mk = lambda title, place: core.Job(title, "Firma", place, "jobs.cz", "https://x/7")
    d = lambda title, place: core.decide(mk(title, place), lambda: "Příchozí hovory", PROFILES, [])
    ho = "Klientský servis pro zákazníky Vodafone (příchozí hovory, plný home office)"
    assert d(ho, "Pardubický kraj").keep and d(ho, "kraj Vysočina").keep and d(ho, "Celá ČR").keep
    assert d(ho, "Pardubický kraj").category == CAT["1"]
    r = d("Klientský servis pro zákazníky Vodafone", "Pardubický kraj")  # bez home office se kraj nepouští
    assert not r.keep and r.reason == "lokalita"
    r = d(ho, "Praha")  # konkrétní město mimo lokalitu home office nezachrání
    assert not r.keep and r.reason == "lokalita"


# ---------------------------------------------------------------- newslettery a ladění oborů
def test_hard_rules_guard():
    """Strážce tvrdých pravidel z CLAUDE.md: automatický hot-fix je nesmí změnit."""
    assert core.MAX_POSTED_DAYS == 14 and core.MAX_PAGES == 5 and core.REQUEST_PAUSE >= 2
    assert core.ALLOWED_POST_HOSTS == {"api.notion.com", "api.telegram.org"}
    assert set(core.INPUT_HOSTS) == {"www.jobs.cz", "www.jenprace.cz", "www.prace.cz", "www.jenfirmy.cz"}
    assert core.USER_AGENT.isascii() and "GET only" in core.USER_AGENT


def test_load_input_jobs_validates_agent_data(tmp_path):
    f = tmp_path / "vstup.json"
    ok = {"title": "Koordinátor", "company": "MAKRO", "place": "Hradec Králové"}
    f.write_text(json.dumps([
        {**ok, "url": "https://www.jenprace.cz/newsletter/go?id=1&src=job"},
        {**ok, "url": "https://www.jobs.cz/rpd/5/"},
        {**ok, "url": "http://www.jobs.cz/rpd/6/"},           # http
        {**ok, "url": "https://evil.example/rpd/7/"},          # cizí hostitel
        {"title": "Bez URL", "company": "", "place": ""},      # chybí pole
        "nesmysl",
    ]), encoding="utf-8")
    jobs, dropped = core.load_input_jobs(f)
    assert [j.url for j in jobs] == ["https://www.jenprace.cz/newsletter/go?id=1&src=job", "https://www.jobs.cz/rpd/5/"]
    assert jobs[1].portal == "jobs.cz" and len(dropped) == 4


class _Resp:
    def __init__(self, location):
        self.headers = {"location": location}


def test_resolve_offer_url_reads_only_location(monkeypatch):
    calls = []
    loc = {"go": "https://www.jenprace.cz/nabidka/praoad/koordinator?utm_jpid=x",
           "jf": "https://www.jenfirmy.cz/nabidka/qmmmnl/skladnik?utm_jpid=x",
           "of": "https://www.prace.cz/nabidka/fd87b552-6f1f-4919-8220-8790e061dc0e?emailToken=x&rps=1",
           "cl": "https://www.prace.cz/odhlaseni?authToken=x"}

    class C:
        def get(self, url, follow_redirects=True):
            calls.append((url, follow_redirects))
            return _Resp(loc[url[-2:]])
    monkeypatch.setattr(core, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
    assert core.resolve_offer_url(C(), "https://www.jenprace.cz/newsletter/go?id=1&go") ==         "https://www.jenprace.cz/nabidka/praoad/koordinator"  # bez osobních parametrů
    assert core.resolve_offer_url(C(), "https://www.jenfirmy.cz/newsletter/go?mid=m&id=1&jf") ==         "https://www.jenfirmy.cz/nabidka/qmmmnl/skladnik"
    # r.emailing2.prace.cz má robots Disallow: /, osobní odkaz z e-mailu se přesto rozbalí (robots se nečte)
    assert core.resolve_offer_url(C(), "https://r.emailing2.prace.cz/tr/cl/abof") ==         "https://www.prace.cz/nabidka/fd87b552-6f1f-4919-8220-8790e061dc0e"
    assert core.resolve_offer_url(C(), "https://r.emailing2.prace.cz/tr/cl/abcl") is None  # odhlášení != inzerát
    assert all(not follow for _, follow in calls)  # přesměrování se nikdy nenásleduje
    assert core.resolve_offer_url(C(), "https://www.jobs.cz/rpd/123?utm=x") == "https://www.jobs.cz/rpd/123/"
    assert len(calls) == 4  # přímý odkaz se nestahuje


def test_parse_prace_newsletter_pairs_title_and_link_from_same_anchor():
    items = core.parse_prace_newsletter(read("prace_newsletter.html"))
    assert [i["title"] for i in items] == ["Pobočka Alfa Banky Hradec Králové - Privátní Bankéř",
                                           "Bankéř/ka pro svobodná povolání - Hradec Králové",
                                           "🔥 Začni kariéru v naší pobočce Gama v Hradci!"]
    assert items[0] == {"title": "Pobočka Alfa Banky Hradec Králové - Privátní Bankéř", "place": "Hradec Králové",
                        "company": "Alfa Financial Services, a.s.", "url": "https://r.emailing2.prace.cz/tr/cl/AAA-token"}
    assert [i["url"][-9:] for i in items] == ["AAA-token", "BBB-token", "CCC-token"]  # každý název má SVŮJ odkaz
    assert items[2]["place"] == "Hradec Králové - Věkoše" and items[2]["company"] == "Gama.cz s.r.o."
    # odhlášení, kritéria, „všechny nabídky“ a logo nejsou nabídky: nikdy se nevezmou, tedy ani neotevřou
    assert not any(k in i["url"] for i in items for k in ("LOGO", "ALL", "EDIT", "STOP", "UNSUB"))


def test_load_newsletter_jobs_accepts_html_and_gmail_json(tmp_path):
    html_text = read("prace_newsletter.html")
    f_html, f_json, f_empty = tmp_path / "a.html", tmp_path / "m.json", tmp_path / "e.html"
    f_html.write_text(html_text, encoding="utf-8")
    f_json.write_text(json.dumps({"id": "x", "htmlBody": html_text, "plaintextBody": "bez nabídek"}), encoding="utf-8")
    f_empty.write_text("<html><body>nic</body></html>", encoding="utf-8")
    jobs, dropped = core.load_newsletter_jobs(f_html)
    assert len(jobs) == 3 and not dropped and all(j.from_newsletter for j in jobs)
    assert [j.url for j in core.load_newsletter_jobs(f_json)[0]] == [j.url for j in jobs]
    assert core.load_newsletter_jobs(f_empty) == ([], ["newsletter: žádná nabídka (změnil se formát e-mailu?)"])
    assert all(j.from_newsletter for j in core.load_input_jobs(_write_input(tmp_path))[0])


def _write_input(tmp_path):
    f = tmp_path / "vstup.json"
    f.write_text(json.dumps([{"title": "Koordinátor", "company": "MAKRO", "place": "Hradec Králové",
                              "url": "https://www.jobs.cz/rpd/5/"}]), encoding="utf-8")
    return f


def test_decide_rejects_newsletter_url_pointing_to_another_offer():
    """Regrese 2026-12-02: URL posunutá o jednu kartu newsletteru (název A s odkazem na B, B s odkazem na C)."""
    import dataclasses
    alfa = core.Job("Pobočka Alfa Banky Hradec Králové - Privátní Bankéř", "Alfa Financial Services, a.s.",
                    "Hradec Králové", "prace.cz", "https://www.prace.cz/nabidka/aaa", from_newsletter=True)
    beta = core.Job("Bankéř/ka pro svobodná povolání - Hradec Králové", "Beta Bank", "Hradec Králové",
                    "prace.cz", "https://www.prace.cz/nabidka/bbb", from_newsletter=True)
    page_alfa = "Pobočka Alfa Banky\nPrivátní bankéř\nHradec Králové\nAlfa Financial Services, a.s."
    page_beta = "Bankéř/ka pro svobodná povolání\nBeta Bank\nHradec Králové\nPoradenství klientům"
    page_gama = "Začni kariéru v naší pobočce Gama v Hradci!\nGama.cz s.r.o.\nHradec Králové - Věkoše"
    for job, wrong in ((alfa, page_beta), (beta, page_gama)):
        r = core.decide(job, lambda: wrong, None)
        assert not r.keep and r.reason == "url_nesedi"
    assert core.decide(alfa, lambda: page_alfa, None).keep and core.decide(beta, lambda: page_beta, None).keep
    assert "url_nesedi" in core.TRANSIENT_REASONS  # špatná URL nesmí zablokovat skutečnou nabídku ve skip-listu
    # kontrola jen u newsletteru; když detail nejde stáhnout, rozhoduje se jako dřív (ručně ověřit)
    assert core.decide(dataclasses.replace(beta, from_newsletter=False), lambda: page_gama, None).keep
    assert core.decide(beta, lambda: None, None).reason == "detail_neovereno"


def test_title_matches_ignores_place_words_and_tolerates_decoration():
    assert core.title_matches("🔥 Prodavač/ka | Hradec Králové", "Hradec Králové", "Hledáme prodavače... prodavač/ka")
    assert not core.title_matches("Prodavač/ka | Hradec Králové", "Hradec Králové", "Účetní, Hradec Králové")
    assert core.title_matches("Ano", "Hradec Králové", "cokoli")  # žádné porovnatelné slovo = shoda


def test_cli_newsletter_option_uses_parser(monkeypatch, tmp_path):
    import scrape
    f = tmp_path / "n.html"
    f.write_text(read("prace_newsletter.html"), encoding="utf-8")
    seen = {}

    def fake_run(kw, dry_run=False, jobs=None):
        seen["jobs"] = jobs
        raise RuntimeError("stop")
    monkeypatch.setattr(core, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--newsletter", str(f), "--vstup", str(_write_input(tmp_path))])
    with pytest.raises(RuntimeError):
        scrape.main()
    assert [j.url[-9:] for j in seen["jobs"]] == ["cz/rpd/5/", "AAA-token", "BBB-token", "CCC-token"]  # --vstup, pak newslettery
    empty = tmp_path / "e.html"
    empty.write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr(core, "run", lambda *a, **k: pytest.fail("bez nabídek se neběží"))
    monkeypatch.setattr("sys.argv", ["scrape.py", "--newsletter", str(empty)])
    assert scrape.main() == 1
    # prázdný newsletter vedle jiných nabídek (--vstup): ty se zpracují, ale běh skončí chybou (změna formátu e-mailu)
    monkeypatch.setattr(core, "run", lambda *a, **k: {"portals": {"newsletter": "ok (1)"}, "new": [], "excluded": {}})
    monkeypatch.setattr(core, "summary", lambda res, dry=False: "")
    monkeypatch.setattr("sys.argv", ["scrape.py", "--newsletter", str(empty), "--vstup", str(_write_input(tmp_path))])
    assert scrape.main() == 1


def test_newsletter_run_skips_portals_and_uses_whitelist(monkeypatch):
    n = _FakeNotion()
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("NOTION_DATABASE_ID", "d")
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    monkeypatch.setattr(core, "Notion", lambda *a: n)
    monkeypatch.setattr(core, "search_portal", lambda *a: pytest.fail("portály se při newsletteru neprohledávají"))
    monkeypatch.setattr(core, "resolve_offer_url", lambda c, url: url)
    monkeypatch.setattr(core, "fetch_detail_text", lambda *a: "Příchozí hovory")
    mk = lambda i, t: core.Job(t, "Firma", "Hradec Králové", "newsletter", f"https://www.jobs.cz/rpd/{i}/")
    res = core.run([], jobs=[mk(1, "Specialista zákaznické péče"), mk(2, "Operátor výroby"), mk(3, "Řidič sk. C")])
    assert [j.title for j in n.created] == ["Specialista zákaznické péče"]
    assert res["excluded"] == {"bez_shody": 1, "blacklist": 1} and res["portals"] == {"newsletter": "ok (3)"}
    assert n.created[0].portal == "jobs.cz"


def test_classify_uses_title_then_detail_including_disabled_signals():
    profiles = _load_shipped(FIX / "profese.json", vypnute=True)
    assert core.classify("Specialista zákaznické péče", None, profiles) == CAT["1"]
    text = "Čeká vás práce s příchozími hovory a řešení reklamací zákazníků."
    assert core.classify("Referent obsluhy klientů", text, profiles) == CAT["1"]  # signály kat. 1 jsou vypnuté, přesto
    assert core.classify("Referent obsluhy klientů", None, profiles) == ""


def test_obory_zmeny_rules():
    today = date(2026, 12, 1)
    r = lambda d, kat="", navrh="": {"datum": d, "nazev": "X", "url": f"https://www.jobs.cz/rpd/{d}/",
                                     "kategorie": kat, "navrh_oboru": navrh}
    # přidání: 3 reakce ve 2 týdnech projdou; 3 reakce z jednoho týdne (jeden večer) ani 2 reakce ne
    reakce = [r("2026-11-10", navrh="Pojišťovnictví"), r("2026-11-20", navrh="Pojišťovnictví"),
              r("2026-11-21", navrh="Pojišťovnictví"), r("2026-11-24", navrh="HR"), r("2026-11-25", navrh="HR"),
              r("2026-11-26", navrh="HR"), r("2026-11-26", navrh="Logistika"), r("2026-11-27", navrh="Logistika"),
              r("2026-11-27", "9 Vypnutý"), r("2026-09-01", navrh="Staré")]
    z = core.obory_zmeny(reakce, [], ["9 Vypnutý"], today)
    assert z["pridat"] == [{"obor": "Pojišťovnictví", "pocet": 3}]
    assert z["zapnout"] == ["9 Vypnutý"]


def test_obory_zmeny_off_counts_reactions_not_days(monkeypatch):
    today = date(2026, 12, 1)
    r = lambda d, kat: {"datum": d, "kategorie": kat, "navrh_oboru": ""}
    old = [r("2026-01-05", "1 A"), r("2026-01-05", "2 B"), r("2026-01-05", "3 C")]
    # dlouhá pauza bez reakcí: nic se nevypne, i když je poslední reakce C rok stará
    assert core.obory_zmeny(old, ["1 A", "2 B", "3 C"], [], today)["vypnout"] == []
    # 29 reakcí jinam po poslední reakci C: ještě ne; 30.: vypnout C i obor bez reakce vůbec, hlavní obory 1 a 2 nikdy
    other = [r("2026-11-20", "4 D")] * 29
    assert core.obory_zmeny(old + other, ["1 A", "2 B", "3 C", "4 D"], [], today)["vypnout"] == []
    z = core.obory_zmeny(old + other + [r("2026-11-21", "4 D")], ["1 A", "2 B", "3 C", "4 D", "5 E"], [], today)
    assert z["vypnout"] == ["3 C", "5 E"]
    monkeypatch.setattr(core, "LEARN_OFF_FROM", {"3 C": "2026-11-21"})  # ruční odklad: počítá se až od data
    assert core.obory_zmeny(old + other + [r("2026-11-21", "4 D")], ["3 C"], [], today)["vypnout"] == []


def test_apply_obory_moves_categories_and_keeps_priority(tmp_path):
    f = tmp_path / "profese.json"
    cat = lambda n: {"nazev": n, "search": ["x"], "title": ["x"]}
    f.write_text(json.dumps({"kategorie": [cat("1 A"), cat("2 B"), cat("3 C")]}), encoding="utf-8")
    assert core.apply_obory({"vypnout": ["2 B"]}, f)
    data = json.loads(f.read_text(encoding="utf-8"))
    assert [c["nazev"] for c in data["kategorie"]] == ["1 A", "3 C"] and data["kategorie_vypnuto"][0]["nazev"] == "2 B"
    assert [c["nazev"] for c in _load_shipped(f)] == ["1 A", "3 C"]  # vypnutá se nehledá
    assert core.apply_obory({"zapnout": ["2 B"]}, f)
    assert [c["nazev"] for c in json.loads(f.read_text(encoding="utf-8"))["kategorie"]] == ["1 A", "2 B", "3 C"]
    assert not core.apply_obory({"vypnout": [], "zapnout": []}, f)


def test_learn_stores_only_anonymous_numbers(monkeypatch, tmp_path):
    """Repo je veřejné: do reakce.json nesmí jít firma, pozice, URL ani Gmail ID."""
    monkeypatch.setattr(core, "REACTIONS_FILE", tmp_path / "reakce.json")
    monkeypatch.setattr(core, "fetch_detail_text", lambda *a: "Příchozí hovory")
    nove = tmp_path / "nove.json"
    nove.write_text(json.dumps([
        {"datum": "2026-11-30", "typ": "pohovor", "nazev": "Specialista zákaznické péče", "firma": "Tajná s.r.o.",
         "url": "https://www.jobs.cz/rpd/1/", "gmail_id": "abc"},
        {"datum": "2026-11-29", "typ": "odeslano", "nazev": "Interní školitel", "firma": "X", "url": ""},
    ]), encoding="utf-8")
    z = core.learn(str(nove), zapsat=False)
    assert not core.REACTIONS_FILE.exists() and z["bez_navrhu"] == ["Interní školitel"]
    rows = json.loads(nove.read_text(encoding="utf-8"))
    assert rows[0]["kategorie"] == CAT["1"] and rows[0]["zdroj"] == "detail"
    rows[1]["navrh_oboru"] = "Školení"
    nove.write_text(json.dumps(rows), encoding="utf-8")
    core.learn(str(nove), zapsat=True)
    stored = core.REACTIONS_FILE.read_text(encoding="utf-8")
    assert "Tajná" not in stored and "jobs.cz" not in stored and "abc" not in stored and "školitel" not in stored
    assert [set(r) for r in json.loads(stored)] == [set(core.REACTION_KEYS)] * 2


# ---------------------------------------------------------------- kontrola portálů (check_portal)
def _check(monkeypatch, handler, name="jobs.cz"):
    monkeypatch.setattr(core, "REQUEST_PAUSE", 0)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return _real_check_portal(client, name)


def _page(body):
    return lambda req: httpx.Response(200, text="" if req.url.path == "/robots.txt" else body)


def test_check_portal_ok_on_real_page(monkeypatch):
    state, info, page = _check(monkeypatch, _page(read("jobs_cz_list.html")))
    assert state == "ok" and page == ""


def test_check_portal_empty_page_is_retried_then_layout_changed(monkeypatch):
    asked = []
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        asked.append(req.url)
        return httpx.Response(200, text="<html>nový web</html>")
    state, _, page = _check(monkeypatch, handler)
    assert state == "layout_changed" and len(asked) == 2  # jobs.cz občas vrátí prázdno -> jeden opakovaný pokus
    assert "nový web" in page  # HTML jde jako podklad pro návrh opravy


def test_check_portal_cards_without_fields_are_degraded(monkeypatch):
    cards = "".join(_card(n, "Přidáno dnes") for n in range(5))  # bez firmy a místa
    state, _, page = _check(monkeypatch, _page(f"<html>{cards}</html>"))
    assert state == "degraded" and page


def test_check_portal_server_error_and_robots(monkeypatch):
    def handler(req):
        return httpx.Response(200, text="") if req.url.path == "/robots.txt" else httpx.Response(503)
    assert _check(monkeypatch, handler)[0] == "server_error"
    assert _check(monkeypatch, lambda r: httpx.Response(503))[0] == "robots_disallowed"
    assert _check(monkeypatch, lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /\n"))[0] == "robots_disallowed"


def test_broken_portal_is_skipped_and_reported(monkeypatch):
    searched = []
    monkeypatch.setattr(core, "check_portal",
                        lambda c, n: ("layout_changed", "0 nabídek", "<html>") if n == "jobs.cz" else ("ok", "", ""))
    _run(monkeypatch, _FakeNotion(), True)  # nastaví mocky Notionu a prostředí
    monkeypatch.setattr(core, "search_portal", lambda c, name, k: (searched.append(name), ([], 0))[1])
    res = core.run(["x"], dry_run=True)
    assert searched == ["jenprace.cz"]  # rozbitý portál se neprochází, ostatní ano
    assert core.portal_problems(res) == {"jobs.cz": "layout_changed (kontrola: 0 nabídek)"}


def test_problems_text_separates_web_and_server():
    t = core.problems_text({"jobs.cz": "layout_changed (x)", "jenprace.cz": "server_error (HTTP 503)"})
    assert "jobs.cz: portál změnil web" in t and "pull request" in t
    assert "jenprace.cz: problém na straně portálu" in t


def test_cli_exit_code_and_warning_on_problem(monkeypatch):
    import scrape
    res = {"new": [], "skipped_existing": 0, "excluded": {}, "manual_check": 0, "duplicates_archived": 0,
           "write_errors": 0, "portals": {"jobs.cz": "layout_changed (kontrola: 0)", "jenprace.cz": "ok (3)"}}
    sent = []
    monkeypatch.setattr(core, "run", lambda *a, **k: res)
    monkeypatch.setattr(core, "telegram_configured", lambda: True)
    monkeypatch.setattr(core, "telegram_send", sent.append)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--notify"])
    assert scrape.main() == 1  # workflow zčervená
    assert sent[0].startswith("<b>Scraping dokončen</b>") and sent[1].startswith("<b>⚠️ Problém s portálem</b>")
    res["portals"]["jobs.cz"] = "ok (5)"
    assert scrape.main() == 0


def test_healthcheck_saves_html_and_github_output(monkeypatch, tmp_path):
    import healthcheck
    states = {"jobs.cz": ("layout_changed", "0 nabídek", "<html>nový</html>"), "jenprace.cz": ("ok", "5", "")}
    monkeypatch.setattr(core, "check_portal_full", lambda c, n, k: states[n])
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    sent = []
    monkeypatch.setattr(core, "telegram_configured", lambda: True)
    monkeypatch.setattr(core, "telegram_send", sent.append)
    monkeypatch.setattr("sys.argv", ["healthcheck.py", "--notify", "--known", "jobs.cz"])
    assert healthcheck.main() == 1
    assert (core.LOG_DIR / "health" / "jobs.cz.html").read_text(encoding="utf-8") == "<html>nový</html>"
    assert "web_broken=jobs.cz" in out.read_text(encoding="utf-8")
    assert sent == []  # oprava jobs.cz už čeká na schválení -> žádné opakované varování


def _jp_card(n, company="Firma s.r.o."):
    comp = f'<span data-cy="offer-ownership-company">{company}</span>' if company else ""
    return (f'<article class="item"><a data-cy="offer-link-label" href="/nabidka/{n}/">'
            f'<span class="offer-link">Prodavač {n}</span></a>{comp}'
            f'<span data-cy="offer-locality">Hradec Králové</span>'
            f'<span data-cy="offer-date-created">Přidáno dnes</span></article>')


def test_check_portal_jenprace_ok_degraded_and_layout_changed(monkeypatch):
    page = lambda cards: _page(f"<html><h1>Nabídky (3 inzeráty)</h1><div>{cards}</div></html>")
    assert _check(monkeypatch, page("".join(_jp_card(n) for n in range(3))), "jenprace.cz")[0] == "ok"
    assert _check(monkeypatch, page("".join(_jp_card(n, "") for n in range(3))), "jenprace.cz")[0] == "degraded"
    state, _, html_ = _check(monkeypatch, page('<div class="novy-layout">Prodavač</div>'), "jenprace.cz")
    assert state == "layout_changed" and "novy-layout" in html_


def test_check_portal_jenprace_uses_city_filter(monkeypatch):
    asked = []
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        asked.append(str(req.url))
        return httpx.Response(200, text="<html><div>" + "".join(_jp_card(n) for n in range(3)) + "</div></html>")
    _check(monkeypatch, handler, "jenprace.cz")
    assert asked and core.JENPRACE_CZ["city_ids"][core.CANARY_CITY] in asked[0]  # kontrola běží na skutečném filtru města


def test_canary_rotates_through_all_categories():
    from datetime import timedelta
    start = date(2026, 12, 1)
    n = len(core.load_profiles())
    week = [core.canary_keywords(start + timedelta(days=i)) for i in range(n)]
    cats = [next(i for i, c in enumerate(core.load_profiles()) if kws[0] in c["search"]) for kws in week]
    assert sorted(cats) == list(range(n))  # za n dní každý obor jednou
    assert all(kws[1] == core.CANARY_FALLBACK for kws in week)
    assert core.canary_keywords(start)[0] != core.canary_keywords(start + timedelta(days=6))[0]  # další kolo, jiný dotaz


def test_check_portal_falls_back_when_todays_query_is_rare(monkeypatch):
    full = read("jobs_cz_list.html")
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        fallback = req.url.params.get("q[]") == core.CANARY_FALLBACK
        return httpx.Response(200, text=full if fallback else "<html></html>")  # dnešní obor nic nevrátí
    state, info, _ = _check(monkeypatch, handler)
    assert state == "ok" and core.CANARY_FALLBACK in info  # vzácný obor sám poplach nespustí


# ---------------------------------------------------------------- denní kontrola jako ostrý běh (check_portal_full)
def _full(monkeypatch, handler, name="jobs.cz", keywords=("a", "b")):
    monkeypatch.setattr(core, "REQUEST_PAUSE", 0)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return core.check_portal_full(client, name, list(keywords))


def test_daily_keywords_cover_every_category_and_rotate():
    from datetime import timedelta
    profiles = core.load_profiles()
    d = date(2026, 12, 1)
    kws = core.daily_keywords(d)
    assert len(kws) == len(profiles) and all(k in p["search"] for k, p in zip(kws, profiles))  # každý obor denně
    assert core.daily_keywords(d) != core.daily_keywords(d + timedelta(days=1))  # další den jiné dotazy


def test_full_check_asks_every_keyword_in_every_city(monkeypatch):
    asked = []
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        asked.append((req.url.params.get("q[]"), req.url.path))
        return httpx.Response(200, text=read("jobs_cz_list.html"))
    state, info, _ = _full(monkeypatch, handler)
    assert state == "ok"
    assert len(asked) == 2 * len(core.CITIES) and {a[0] for a in asked} == {"a", "b"}


def test_full_check_rare_query_is_not_alarm_but_nothing_anywhere_is(monkeypatch):
    def some(req):  # jeden obor nic nenajde, druhý ano: normální stav, ne poplach
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        return httpx.Response(200, text=read("jobs_cz_list.html") if req.url.params.get("q[]") == "b" else "<html></html>")
    state, info, _ = _full(monkeypatch, some)
    assert state == "ok" and "bez výsledků" in info
    state, _, page = _full(monkeypatch, _page("<html>nový web</html>"))
    assert state == "layout_changed" and "nový web" in page


def test_full_check_404_city_and_partial_server_errors(monkeypatch):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if "kostelec" in req.url.path:
            return httpx.Response(404)  # jobs.cz Kostelec nezná, jako v ostrém běhu
        if "pardubice" in req.url.path:
            return httpx.Response(503)
        return httpx.Response(200, text=read("jobs_cz_list.html"))
    state, info, _ = _full(monkeypatch, handler)
    assert state == "ok" and "selhalo 2" in info  # menšina selhání: hlásí se v popisu, ne jako výpadek
    state, _, _ = _full(monkeypatch, lambda r: httpx.Response(200, text="") if r.url.path == "/robots.txt" else httpx.Response(503))
    assert state == "server_error"


def test_full_check_degraded_returns_page_with_cards(monkeypatch):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if req.url.params.get("q[]") == "a":
            return httpx.Response(200, text="<html></html>")
        return httpx.Response(200, text="<html>" + "".join(_card(n, "Přidáno dnes") for n in range(5)) + "</html>")
    state, _, page = _full(monkeypatch, handler)
    assert state == "degraded" and "SearchResultCard" in page  # podklad pro opravu = stránka s kartami


def test_live_run_reports_degraded_from_all_queries(monkeypatch):
    bad = [core.Job(f"T{n}", "", "", "jobs.cz", f"https://www.jobs.cz/rpd/{n}/") for n in range(5)]
    _run(monkeypatch, _FakeNotion(), True)
    monkeypatch.setattr(core, "search_portal", lambda c, n, k: (bad if n == "jobs.cz" else [], 0))
    res = core.run(["x"], dry_run=True)
    assert res["portals"]["jobs.cz"].startswith("degraded")  # kontrola prošla, ale ostrý běh rozbitá pole najde


def test_newsletter_with_no_usable_link_is_reported(monkeypatch):
    """Když portál změní sledovací odkazy, nesmí to vypadat jako „ok“ (portal_problems -> varování)."""
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("NOTION_DATABASE_ID", "d")
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    monkeypatch.setattr(core, "Notion", lambda *a: _FakeNotion())
    monkeypatch.setattr(core, "resolve_offer_url", lambda *a: None)
    jobs = [core.Job("X", "F", "Hradec Králové", "newsletter", "https://www.jenprace.cz/newsletter/go?id=1")]
    res = core.run([], dry_run=True, jobs=jobs)
    assert core.portal_problems(res) == {"newsletter": "error (žádný z 1 odkazů nešel převést na inzerát)"}


def test_cli_crash_is_reported_to_telegram(monkeypatch):
    import scrape
    sent = []
    monkeypatch.setattr(core, "run", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("https://api.telegram.org/botTAJNE")))
    monkeypatch.setattr(core, "telegram_configured", lambda: True)
    monkeypatch.setattr(core, "telegram_send", sent.append)
    monkeypatch.setattr("sys.argv", ["scrape.py", "--notify"])
    with pytest.raises(httpx.ConnectError):
        scrape.main()
    assert sent == ["<b>⚠️ Scraping selhal</b>\nConnectError"]  # jen typ chyby, URL s tokenem ne
    monkeypatch.setattr("sys.argv", ["scrape.py", "--notify", "--dry-run"])
    with pytest.raises(httpx.ConnectError):
        scrape.main()
    assert len(sent) == 1  # dry-run nic neposílá


# ---------------------------------------------------------------- učení blacklistu
def test_blacklist_navrhy_phrases_guarded_by_wanted_titles():
    neg = [f"obchodní zástupce {m}" for m in ("pro výrobu", "pro stavebniny", "v logistice", "sw řešení", "pro rádia")] \
        + ["obchodní zástupkyně pro firmy"] + ["osobní bankéř senior"] * 6
    pos = ["osobní bankéř - pardubice", "obchodní konzultant"]
    z = core.blacklist_navrhy(neg, pos, ["řidič"], [])
    assert {"vyraz": "obchodní zástup", "pocet": 6} in z["pridat"]  # zástupce i zástupkyně
    assert not any(p["vyraz"] in t for p in z["pridat"] for t in pos)  # chtěná nabídka se nikdy nezablokuje
    assert {"vyraz": "bankéř senior", "pocet": 6} in z["pridat"]  # užší fráze ano, „osobní bankéř“ ne
    assert not any(p["vyraz"] == "obchodní" for p in z["pridat"])  # slovo ve chtěném názvu
    few = core.blacklist_navrhy(neg[:4], [], [], [])
    assert not any("zástup" in p["vyraz"] for p in few["pridat"])  # pod prahem
    assert core.blacklist_navrhy([], ["obchodní zástupce pro nás"], [], ["obchodní zástup", "recepč"])["odebrat"] == ["obchodní zástup"]


def test_learned_blacklist_blocks_and_hard_rules_stay():
    assert not _decide("Obchodní zástupce pro výrobní firmu", profiles=PROFILES).keep  # kat. 4 ho už nepouští
    assert _decide("Osobní bankéř senior", profiles=PROFILES).keep
    j = core.Job("Osobní bankéř senior", "F", "Pardubice", "jobs.cz", "https://x/1")
    assert core.decide(j, lambda: "", PROFILES, ["bankéř senior"]).reason == "blacklist"  # naučený výraz platí jako ruční
    j = core.Job("Bankéř senior, noční směny", "F", "Pardubice", "jobs.cz", "https://x/1")
    assert core.decide(j, lambda: "", PROFILES, []).reason == "noc"  # tvrdá pravidla dál platí


def test_learn_blacklist_skips_terms_that_are_categories(monkeypatch, tmp_path):
    rows = [{"key": (f"asistent prodeje {i}", "f", "p"), "status": "Vyřazeno", "id": "", "url": "", "created": ""} for i in range(6)] \
        + [{"key": (f"administrativní pracovník přes agenturu {i}", "f", "p"), "status": "Vyřazeno", "id": "", "url": "", "created": ""}
           for i in range(6)]
    class N:
        def __init__(self, *a): pass
        def load_rows(self): return rows
        def close(self): pass
    monkeypatch.setattr(core, "Notion", N)
    monkeypatch.setenv("NOTION_TOKEN", "t"); monkeypatch.setenv("NOTION_DATABASE_ID", "d")
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    bl = tmp_path / "blacklist.txt"; bl.write_text("řidič\n", encoding="utf-8")
    monkeypatch.setattr(core, "BLACKLIST_FILE", bl)
    monkeypatch.setattr(core, "load_blacklist", lambda path=bl: _load_bl(path))
    monkeypatch.setattr(core, "learned_blacklist", lambda path=bl: _learned(path))
    z = core.learn_blacklist(None)
    assert any(p["vyraz"] == "asistent prodeje" for p in z["rozpor_s_oborem"])  # kat. 2: blacklist ho nesmí zabít
    assert any(p["vyraz"] == "přes agenturu" for p in z["pridat"])  # upřesnění, které obor neurčuje, se naučí


def test_learn_blacklist_counts_only_wanted_statuses(monkeypatch, tmp_path):
    # audit 2026-12-14: „Claude Code miss“ (chyba bota) se počítal jako chtěná nabídka a blokoval návrhy
    rows = [{"key": (f"skladník expedice {i}", "f", "p"), "status": "Vyřazeno", "id": "", "url": "", "created": ""}
            for i in range(10)]
    rows += [{"key": ("Skladník expedice", "f", "p"), "status": s, "id": "", "url": "", "created": ""}
             for s in ("Claude Code miss", "Nový")]
    class N:
        def __init__(self, *a): pass
        def load_rows(self): return rows
        def close(self): pass
    monkeypatch.setattr(core, "Notion", N)
    monkeypatch.setenv("NOTION_TOKEN", "t"); monkeypatch.setenv("NOTION_DATABASE_ID", "d")
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    bl = tmp_path / "blacklist.txt"; bl.write_text("řidič\n", encoding="utf-8")
    monkeypatch.setattr(core, "load_blacklist", lambda path=bl: _load_bl(path))
    monkeypatch.setattr(core, "learned_blacklist", lambda path=bl: _learned(path))
    monkeypatch.setattr(core, "load_profiles", lambda *a, **k: [])  # bez oborů: návrh nesmí skončit v rozporu s oborem
    z = core.learn_blacklist(None)
    assert z["chtenych"] == 0 and any(p["vyraz"] == "skladník" for p in z["pridat"])
    rows.append({"key": ("Skladník expedice", "f", "p"), "status": "Poslán", "id": "", "url": "", "created": ""})
    z = core.learn_blacklist(None)
    assert z["chtenych"] == 1 and not any(p["vyraz"] == "skladník" for p in z["pridat"])  # chtěný název blokuje


def test_audit_2026_12_14_category_gaps():
    d = lambda t: _decide(t, "Nabízíme práci.", profiles=PROFILES)
    for t in ("Referent/ka logistiky a dopravy", "Logistik - plánovač", "Speditér mezinárodní přepravy", "Referent expedice"):
        assert d(t).category == CAT["8"], t
    for t in ("Skladník expedice", "Operátor expedice", "Pracovník logistiky - sklad"):
        assert d(t).category != CAT["8"], t  # sklad patří do vypnutelného oboru 5, ne do logistiky
    assert d("Koordinátor/ka projektů (práce s AI)").category == CAT["6"]
    for t in ("AI Engineer", "Senior AI Architect", "AI Solutions & Innovation Lead", "Specialista/ka bezpečnosti AI",
              "Mainstreaming AI Developer", "Zástupce/Zástupkyně ředitelky pro provoz, digitalizaci a AI"):
        assert d(t).category != CAT["6"], t
    for t in ("Zástupce / zástupkyně vedoucí prodejny", "Vedoucí směny - Hradec Králové", "Vedoucí úseku pokladen"):
        assert d(t).category == CAT["3"], t
    for t in ("Zástupce vedoucího výroby", "Vedoucí směny ve výrobě"):
        assert d(t).category != CAT["3"], t
    assert core.hard_reason("Skladník, obsluha manipulačních vozíků") == "vzv"
    assert core.hard_reason("Skladník/retrakář") == "vzv"


def test_telegram_send_splits_single_overlong_line(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(core, "_send", lambda c, m, u, **kw: sent.append(kw["json"]["text"]) or httpx.Response(200))
    core.telegram_send("x" * 9000)
    assert all(0 < len(t) <= 4000 for t in sent) and "".join(sent).replace(chr(10), "") == "x" * 9000


def test_missing_note_column_is_reported(monkeypatch):
    n = _FakeNotion()
    n.has_note, n.optional = False, frozenset(core.OPTIONAL_COLS)
    res = _run(monkeypatch, n, True)
    assert res["missing_columns"] == [core.COL_NOTE]  # jinak se štítek „ručně ověřit“ tiše zahodí
    assert "Poznámka" in core.summary(res, True)


_load_bl, _learned = core.load_blacklist, core.learned_blacklist


def test_ico_rule_ignores_portal_footer_and_employer_id():
    """Dry-run 2026-12-01: \\bIČO\\b vyřazovalo každý detail jobs.cz (patička portálu) i IČO zaměstnavatele."""
    d = lambda t, text: _decide(t, text, profiles=PROFILES)
    footer = "Náplň práce: péče o klienty.\nTuto stránku vytvořila a provozuje Alma Career Czechia s.r.o., IČO 26441381"
    assert d("Osobní bankéř/ka - Dobruška", footer).keep
    assert d("Call Center Operator", footer).keep
    assert d("Osobní bankéř/ka", "Česká spořitelna, a.s., Praha, IČO: 45244782").keep
    for text in ("Spolupráce na IČO, provize z obratu.", "Nabízíme práci přes živnost.", "Vhodné pro OSVČ",
                 "Podmínkou je živnostenský list."):
        assert d("Obchodník na pobočce", text).reason == "pravidlo", text
    assert not d("Vedoucí oddělení nabídek a konstrukce", "").keep  # průmysl, ne retail
    assert d("Manažer prodejny (ž/m)", "").category == CAT["3"]
    assert d("Prodejní specialista Xiaomi", "").category == CAT["4"]


# ---------------------------------------------------------------- odkazy na detail (url_broken)
def _detail_site(detail_status=200, detail_body=None):
    """Výpis jobs.cz s 5 kartami; detail /rpd/<n>/ vrací detail_status a text s názvem (nebo detail_body)."""
    listing = "<html>" + "".join(
        f'<article id="advert-{n}"><a data-testid="advert-link" href="/rpd/{n}/">Referent zákaznické podpory {n}</a>'
        f'<div class="x_StatusNote"><span>Přidáno dnes</span></div><ul>'
        f'<li><span class="accessibility-hidden">Název firmy:</span><span>Firma {n}</span></li>'
        f'<li><span class="accessibility-hidden">Lokalita:</span><span>Hradec Králové</span></li></ul></article>'
        for n in range(1, 6)) + "</html>"
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if req.url.path.startswith("/rpd/"):
            n = req.url.path.strip("/").split("/")[1]
            body = detail_body if detail_body is not None else f"<main><h1>Referent zákaznické podpory {n}</h1></main>"
            return httpx.Response(detail_status, text=body)
        return httpx.Response(200, text=listing)
    return handler


def test_detail_url_check_ok_404_and_wrong_page(monkeypatch):
    monkeypatch.setattr(core, "broken_detail_urls", _real_broken_detail_urls)
    assert _check(monkeypatch, _detail_site())[0] == "ok"
    state, info, page = _check(monkeypatch, _detail_site(404))  # 6. 12.: /nabidka/<uuid>/ = 404
    assert state == "url_broken" and "/rpd/1/" in info and "advert-1" in page  # podklad pro opravu = výpis
    assert _check(monkeypatch, _detail_site(200, "<main>Na tuhle stránku nevede žádná značená cesta</main>"))[0] == "url_broken"
    state, _, page = _full(monkeypatch, _detail_site(404))
    assert state == "url_broken" and "advert-1" in page
    assert "url_broken" in core.WEB_PROBLEMS
    assert "portál změnil web" in core.problems_text({"jobs.cz": "url_broken (x)"})  # scrape.yml podle toho spustí opravu


def test_detail_url_check_skips_robots_disallowed(monkeypatch):
    monkeypatch.setattr(core, "broken_detail_urls", _real_broken_detail_urls)
    site = _detail_site(404)
    def handler(req):
        return httpx.Response(200, text="User-agent: *\nDisallow: /rpd/\n") if req.url.path == "/robots.txt" else site(req)
    monkeypatch.setattr(core, "REQUEST_PAUSE", 0)
    jobs = core.parse_jobs_cz(site(httpx.Request("GET", "https://www.jobs.cz/prace/")).text)
    assert core.broken_detail_urls(httpx.Client(transport=httpx.MockTransport(handler)), jobs) == (0, [])


def test_live_run_flags_mostly_unavailable_details(monkeypatch):
    # ostrý běh: většina detailů nedostupná -> url_broken (dřív jen tichý štítek „ručně ověřit“ u ~40 nabídek)
    monkeypatch.setattr(core, "REQUEST_PAUSE", 0)
    site = _detail_site(404)
    real_client = httpx.Client
    monkeypatch.setattr(core.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(site), **kw))
    jobs = core.parse_jobs_cz(site(httpx.Request("GET", "https://www.jobs.cz/prace/")).text)
    monkeypatch.setattr(core, "search_portal", lambda c, n, k: (jobs if n == "jobs.cz" else [], 0))
    res = core._process(_FakeNotion(), None, dry_run=True)
    assert res["portals"]["jobs.cz"].startswith("url_broken") and "5 z 5" in res["portals"]["jobs.cz"]
    assert core.portal_problems(res)


def test_auto_fix_agent_has_no_write_access():
    # zadání 2026-12-06: agent (Claude Code) čte cizí web a spouští testy -> v jeho jobu jen čtení repa a jediné
    # tajemství CLAUDE_CODE_OAUTH_TOKEN; PR zakládá oddělený job bez agenta a jen z povolených souborů
    root = Path(__file__).parent
    for name in ("healthcheck.yml", "scrape.yml"):
        text = (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
        jobs = re.split(r"\n  ([\w-]+):\n", text.split("\njobs:", 1)[1])
        jobs = dict(zip(jobs[1::2], jobs[2::2]))
        agent = [j for j in jobs.values() if "claude -p" in j]
        assert len(agent) == 1, name
        a = agent[0]
        assert "contents: read" in a and not re.search(r"^\s+[\w-]+: write", a, re.M), name
        assert "persist-credentials: false" in a and "cache: pip" not in a, name
        assert re.findall(r"secrets\.(\w+)", a) == ["CLAUDE_CODE_OAUTH_TOKEN"] and "github.token" not in a, name
        pr = jobs["pr"]
        assert "claude" not in pr.replace("claude_summary", "") and "pytest" not in pr, name  # kód z návrhu se nespouští
        assert "bash .github/oprava_pr.sh" in pr and "conftest" not in pr and ".github" not in re.search(r"ALLOWED: (.*)", pr)[1]
    sh = (root / ".github" / "oprava_pr.sh").read_text(encoding="utf-8")
    assert "gh pr merge" not in sh and "/merge" not in sh and "--auto" not in sh


def test_obory_zmeny_nekmita():
    """Vypnutý obor se nesmí v dalším běhu hned zapnout jen kvůli staré reakci v okně 60 dní (5 Ostatní, 12/2026)."""
    from datetime import date
    reakce = [{"datum": "2026-11-06", "typ": "odeslano", "kategorie": "5 Ostatní", "navrh_oboru": ""}]
    reakce += [{"datum": "2026-12-01", "typ": "odeslano", "kategorie": "4 Prodej", "navrh_oboru": ""}] * core.LEARN_OFF_GAP
    d = date(2026, 12, 11)
    assert core.obory_zmeny(reakce, ["4 Prodej", "5 Ostatní"], [], d)["vypnout"] == ["5 Ostatní"]
    assert core.obory_zmeny(reakce, ["4 Prodej"], ["5 Ostatní"], d)["zapnout"] == []
    nova = reakce + [{"datum": "2026-12-11", "typ": "odeslano", "kategorie": "5 Ostatní", "navrh_oboru": ""}]
    assert core.obory_zmeny(nova, ["4 Prodej"], ["5 Ostatní"], d)["zapnout"] == ["5 Ostatní"]


# ---------------------------------------------------------------- zadání 2026-12-14: Date, hlídač výpadků
def test_jobs_cz_exact_published_date_from_page_json():
    jobs = core.parse_jobs_cz((FIX / "jobs_cz_aktualni.html").read_text(encoding="utf-8"), date(2026, 12, 4))
    assert [(j.posted, j.posted_exact) for j in jobs] == [(date(2026, 11, 25), True), (date(2026, 11, 9), True)]
    # bez JSON (starší rozložení) zůstává štítek; hrubý odhad se označí, aby nešel do Notionu jako datum
    card = ('<article class="SearchResultCard"><h2><a class="SearchResultCard__titleLink" href="/rpd/5/">A</a></h2>'
            '<div class="SearchResultCard__status">Méně než 2 týdny</div></article>')
    j = core.parse_jobs_cz(card, date(2026, 12, 4))
    assert j and j[0].posted == date(2026, 11, 21) and j[0].posted_exact is False


def test_scrape_cron_matches_workflow():
    wf = (Path(__file__).parent / ".github" / "workflows" / "scrape.yml").read_text(encoding="utf-8")
    assert f'cron: "{core.SCRAPE_CRON}"' in wf  # hlídač počítá termíny ze stejného rozvrhu


def _run_rec(ts, event="schedule", conclusion="success"):
    return {"created_at": ts, "event": event, "conclusion": conclusion}


def test_scrape_outage_detects_missed_slot_and_ignores_noise():
    t = lambda s: datetime.fromisoformat(s)
    runs = [_run_rec("2026-12-04T14:00:00Z", conclusion="failure"),  # běh proběhl (selhání hlásí scrape.yml sám)
            _run_rec("2026-12-05T23:28:00Z", event="push", conclusion="failure"),  # chyba souboru workflowu
            _run_rec("2026-12-07T09:00:00Z", event="pull_request", conclusion="skipped")]  # merge bez štítku
    o = core.scrape_outage(runs, t("2026-12-08T11:00:00+00:00"))
    assert o["vypadek"] and o["termin"].startswith("2026-12-07") and o["posledni_beh"].startswith("2026-12-04")
    assert "Po 7. 12." in o["zprava"] and core.SCRAPE_WORKFLOW_URL in o["zprava"]
    assert not core.scrape_outage(runs, t("2026-12-08T06:00:00+00:00"))["vypadek"]  # tolerance 26 h ještě běží
    late = runs + [_run_rec("2026-12-08T04:30:00Z")]  # zpožděný plánovaný běh (GitHub až o ~24 h) = v pořádku
    assert not core.scrape_outage(late, t("2026-12-08T11:00:00+00:00"))["vypadek"]
    manual = runs + [_run_rec("2026-12-08T10:00:00Z", event="workflow_dispatch")]
    assert not core.scrape_outage(manual, t("2026-12-08T11:00:00+00:00"))["vypadek"]
    assert core.scrape_outage([], t("2026-12-14T12:00:00+00:00"))["vypadek"]


def test_scrape_cli_hlidac(tmp_path, capsys, monkeypatch):
    f = tmp_path / "behy.json"
    f.write_text(json.dumps({"workflow_runs": []}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["scrape.py", "--hlidac", str(f)])
    import scrape
    scrape.main()
    out = json.loads(capsys.readouterr().out)
    assert out["vypadek"] is True and out["zprava"]
