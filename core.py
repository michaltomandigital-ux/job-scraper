"""Scraper pracovních nabídek: hledá, parsuje, ukládá do Notionu.

NIKDY neodesílá reakce na inzeráty. POST jde jen na api.notion.com a api.telegram.org.
"""
import csv
import html
import json
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# ---------------------------------------------------------------- konstanty
CITIES = ["Hradec Králové", "Pardubice", "Rychnov nad Kněžnou", "Kostelec nad Orlicí"]
MAX_POSTED_DAYS = 14
MAX_PAGES = 5
REQUEST_PAUSE = 2.0  # min. pauza mezi požadavky na jeden portál (s)
USER_AGENT = "JobScraperPersonal/1.0 (personal non-commercial job search; GET only)"

NOTION_VERSION = "2025-09-03"
COL_TITLE = "Název pozice"
COL_COMPANY = "Firma"
COL_PLACE = "Místo výkonu práce"
COL_PORTAL = "Pracovní portál"
COL_URL = "URL pozice"
COL_STATUS = "Stav"
COL_NOTE = "Poznámka"  # volitelný textový sloupec; když existuje, zapíše se do něj štítek MANUAL_LABEL
STATUS_NEW = "Nový"
MANUAL_LABEL = "ručně ověřit"  # štítek do COL_NOTE, když nešlo ověřit detail
# Další volitelné sloupce (API je nevytvoří, přidej ručně): bez nich se příslušná hodnota prostě nezapíše.
COL_CATEGORY = "Kategorie"  # select
COL_SOURCE = "Nalezeno z"  # select: "název" / "detail"
COL_DATE = "Date"  # date: datum zveřejnění inzerátu (zadání 2026-12-14); hrubý odhad portálu se nezapisuje
OPTIONAL_COLS = {COL_CATEGORY: "select", COL_SOURCE: "select", COL_DATE: "date"}

# Kontrola portálů (check_portal): kontrolní dotaz se každý den střídá podle oborů z profese.json
# (canary_keywords). Když dnešní dotaz vrátí málo nabídek, zkusí se záložní CANARY_FALLBACK, který má
# v CANARY_CITY vždy výsledky; teprve když selže i ten, je to layout_changed.
CANARY_FALLBACK = "prodavač"
CANARY_CITY = "Hradec Králové"
HEALTH_MIN_CARDS = 3  # méně karet na kontrolním dotazu = layout_changed
HEALTH_MIN_FILLED = 0.8  # podíl karet s firmou i místem; méně = degraded (selektory polí se rozbily)
HEALTH_MIN_DATED = 0.5  # podíl karet s přečteným datem (jobs.cz má u části karet "Končí za…")
HEALTH_URL_SAMPLES = 3  # kolik odkazů na detail kontrola otevře (víc než polovina nefunkčních = url_broken)
DETAIL_ALERT_MIN = 5  # ostrý běh: od kolika stažení detailu se hlídá podíl nedostupných
WEB_PROBLEMS = ("layout_changed", "degraded", "url_broken")  # chyba v našem parseru -> návrh opravy
# ostatní stavy kromě "ok" (server_error, robots_disallowed, error) = problém na straně portálu -> jen upozornění

ALLOWED_POST_HOSTS = {"api.notion.com", "api.telegram.org"}
LOCK_FILE = Path(__file__).with_name(".run.lock")
LOCK_MAX_AGE = 3 * 3600  # s; starší zámek je po spadlém běhu (běh podle profilů trvá i přes hodinu, timeout v Actions 90 min)

# --- selektory portálů (při změně layoutu upravit jen zde)
JOBS_CZ = {
    "name": "jobs.cz",
    "base": "https://www.jobs.cz",
    "search": "https://www.jobs.cz/prace/{city_slug}/?q%5B%5D={kw}&page={page}",
    # od 12/2026 Next.js, hashované třídy -> data-testid / id; starý layout (SearchResultCard) zůstává jako záloha
    "card": "article[id^=advert-], article.SearchResultCard",
    "link": "a[data-testid=advert-link], a.SearchResultCard__titleLink",
    "status": "[class*=StatusNote], footer li, .SearchResultCard__status",  # 12/2026: "Méně než 2 týdny" v div.*_StatusNote
    "footer_items": "li.SearchResultCard__footerItem",
    "fields": "li:has(> .accessibility-hidden)",  # <li><span skrytý popisek>Lokalita:</span><span>hodnota</span></li>
}

JENPRACE_CZ = {
    "name": "jenprace.cz",
    "base": "https://www.jenprace.cz",
    # ID lokalit jsou z kanonických URL portálu (filtr města)
    "city_ids": {"Hradec Králové": "732549", "Pardubice": "733145",
                 "Rychnov nad Kněžnou": "732882", "Kostelec nad Orlicí": "732850"},
    "search": "https://www.jenprace.cz/nabidky?locations%5B0%5D={city_id}&subjects%5B0%5D={kw}&page={page}",
    "card": "article.item",
    "link": "a[data-cy=offer-link-label]",
    "title": ".offer-link",
    "company": "[data-cy=offer-ownership-company]",
    "locality": "[data-cy=offer-locality]",
    "date": "[data-cy=offer-date-created]",
    "stop_heading": "Podívejte se i na jiné nabídky",  # za tímto nadpisem jsou jen doporučené nabídky
}

# Pravidla rozhodování (viz decide()):
# - blacklist.txt: výrazy v NÁZVU, které nabídku vyřadí vždy; profese.json: whitelist oborů, synonyma, signály z detailu.
# - Tvrdá pravidla (název i detail): jakákoli zmínka o řidičském oprávnění, VZV, noční směny, nepřetržitý a třísměnný provoz.
#   Dvousměnný provoz je v pořádku.
# VZV (vysokozdvižný vozík): jakákoli zmínka vyřadí, i "VZV výhodou" a "bez nutnosti VZV".
# Od 2026-12-14 i manipulační vozíky a retrak (obsluha vyžaduje průkaz řidiče motorového vozíku).
VZV_RE = re.compile(r"\bVZV\b|vysokozdvižn|manipulační\w*\s+vozík|retrak", re.I)
# Noční směny: "nočn" jen na začátku slova, ať "vánoční" neprojde jako noční.
NIGHT_RE = re.compile(r"\bnočn", re.I)
# Zápor na STEJNÉM řádku ruší noční směnu / nepřetržitý / třísměnný provoz ("bez nočních", "není nepřetržitý provoz").
NIGHT_NEG_RE = re.compile(r"\bbez\b|\bnení\b|\bnejsou\b|\bnebud|\bžádn|\bnemus|vyhn", re.I)
LICENCE_OK_RE = re.compile(r"výhod|vítán|není\s+(podmínk|nutn|nezbytn|vyžadov)|nepožadujeme|nemusíte", re.I)
NONSTOP_RE = re.compile(
    r"nepřetržit\w*\s+(provoz|směn)|"  # nepřetržitý provoz / nepřetržité směny
    r"(provoz\w*|směn\w*)\W{0,12}(24\s*/\s*7|non-?stop)|(24\s*/\s*7|non-?stop)\W{0,3}(provoz|směn)|"  # provoz 24/7, nonstop provoz
    r"provoz\w*\s+24\s*hod|24\s*hodin\w*\s+provoz", re.I)  # holé „Hotline 24/7“ / „nonstop poradna“ jsou benefity, ne směny
THREE_SHIFT_RE = re.compile(r"třísměnn|tří\s*směnn|\b3\s*směn|tři\s+směn|ve\s+třech\s+směnách", re.I)
# Řidičské oprávnění: JAKÁKOLIV zmínka vyřadí nabídku (i "výhodou", "vítán", "není podmínkou").
LICENCE_RE = re.compile(r"řidičsk\w*\s+(průkaz\w*|oprávnění)|řidičák|\bŘP\b|oprávnění\s+k\s+řízení", re.I)

# Místo výkonu práce: nabídka se uloží, jen když místo obsahuje některý z těchto výrazů
# (bez ohledu na velikost písmen; část města např. "Pardubice – Polabiny" projde). Prázdné místo projde.
# Kraje a "Celá ČR" neprojdou. Okolí Rychnova a Kostelce nad Orlicí: obce kolem nich.
PLACE_WORDS = [
    "hradec králové", "pardubice", "rychnov nad kněžnou", "kostelec nad orlicí",
    "solnice", "vamberk", "častolovice", "doudleby nad orlicí", "albrechtice nad orlicí",
    "týniště nad orlicí", "borohrádek", "opočno", "dobruška",
    "holice", "býšť",  # 24. 11. na zadání: okolí Pardubic
]
# Home office: nabídka s místem jen na úrovni kraje / celé ČR projde, když to říká název (poloha je tu vedlejší)
HOME_OFFICE_RE = re.compile(r"home\s*-?\s*office|práce\s+z\s+domova|\bremote\b|na\s+dálku", re.I)
REGION_PLACE_RE = re.compile(r"kraj|česká\s+republika|celá\s+čr", re.I)

# Datové soubory a rozhodování
ROOT = Path(__file__).parent
PROFILES_FILE = ROOT / "profese.json"
BLACKLIST_FILE = ROOT / "blacklist.txt"
LOG_DIR = ROOT / "logs"  # v .gitignore
MIN_SIGNALS = 2  # kolik RŮZNÝCH signálů v detailu stačí k nalezení pozice bez shody v názvu
TITLE_SCORE = 10  # základ skóre při shodě v názvu
REASON_LABELS = {
    "lokalita": "lokalita", "blacklist": "blacklist", "ridicak": "řidičské oprávnění", "vzv": "VZV",
    "noc": "noční směny", "nepretrzity": "nepřetržitý provoz", "trismenny": "třísměnný provoz",
    "pravidlo": "pravidlo kategorie", "bez_shody": "bez shody s obory", "detail_nedostupny": "detail nedostupný",
    "url_nesedi": "URL neodpovídá názvu",
}
# dočasné: nelogovat do skip-listu, příště se vyhodnotí znovu (url_nesedi: špatná URL patří jiné, třeba chtěné nabídce)
TRANSIENT_REASONS = {"detail_nedostupny", "url_nesedi"}
TITLE_MATCH_MIN = 0.75  # podíl slov názvu (bez slov z místa), která musí být v detailu newsletterové nabídky

# newslettery z Gmailu (vstup ze souboru, `--vstup`): jen detaily těchto portálů
INPUT_HOSTS = {"www.jobs.cz": "jobs.cz", "www.jenprace.cz": "jenprace.cz", "www.prace.cz": "prace.cz",
               "www.jenfirmy.cz": "jenfirmy.cz"}
# sledovací odkazy newsletterů: přečte se jen hlavička Location (přesměrování se NIKDY nenásleduje)
REDIRECT_LINKS = {"www.jenprace.cz": "/newsletter/go", "www.jenfirmy.cz": "/newsletter/go", "r.emailing2.prace.cz": "/tr/cl/"}
OFFER_PATH_RE = re.compile(r"^/(rpd/\d+|nabidka/[\w-]+)")  # jen detail inzerátu (ne odhlášení apod.)

# učení blacklistu (`--blacklist`): Notion stav "Vyřazeno" = nechci, ostatní stavy kromě "Nový" + reakce z Gmailu = chci
STATUS_REJECTED = "Vyřazeno"
# chtěné nabídky (ULOHA.md, krok 3b); ostatní stavy („Claude Code miss“ = chyba bota) se do učení nepočítají
STATUS_WANTED = {"Poslán", "Pohovor", "Další kolo", "Nepřijat", "Přijat", "50/50"}
BL_LEARNED_HEADER = "# --- naučeno z Notionu (stav Vyřazeno); spravuje core.learn_blacklist, ručně neupravovat ---"
BL_MIN_PHRASE, BL_MIN_WORD = 5, 8  # kolik vyřazených nabídek (které filtr pustí) musí výraz mít; jedno slovo je riskantnější

# ladění oborů podle reakcí (reakce.json, `--obory`)
REACTIONS_FILE = ROOT / "reakce.json"
LEARN_ADD_DAYS, LEARN_ADD_MIN, LEARN_ADD_WEEKS = 60, 3, 2  # nový obor: >= 3 reakce za 60 dní ve >= 2 různých týdnech
LEARN_OFF_GAP = 30  # vypnout obor, když od jeho poslední reakce přišlo >= 30 reakcí do jiných oborů (kalendář nehraje roli)
LEARN_NEVER_OFF = {1, 2}  # hlavní obory (číslo v názvu) se automaticky nevypínají nikdy
# ruční odklad vypnutí: reakce jinam se oboru počítají až od tohoto data (zadání uživatele 2026-12-02: Marketing nechat)
LEARN_OFF_FROM = {"7 Marketing a e-commerce": "2026-12-02"}

CZ_MONTHS = {
    "ledna": 1, "února": 2, "března": 3, "dubna": 4, "května": 5, "června": 6,
    "července": 7, "srpna": 8, "září": 9, "října": 10, "listopadu": 11, "prosince": 12,
}


@dataclass
class Job:
    title: str
    company: str
    place: str
    portal: str
    url: str
    posted: date | None = None
    posted_exact: bool = True  # False = jen hrubý štítek portálu („Méně než 2 týdny“): pro filtr stáří ano, do Notionu ne
    category: str = ""  # vyplní run() z decide()
    source: str = ""  # "název" / "detail"
    from_newsletter: bool = False  # název a URL sepsal e-mail/agent, ne parser portálu: detail se musí shodovat s názvem


class LayoutChanged(Exception):
    pass


class RobotsDisallowed(Exception):
    pass


# ---------------------------------------------------------------- pomocné
def slugify(city: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", city).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", "-", s.strip().lower())


_AGE_UNIT_DAYS = {"min": 0, "hod": 0, "den": 1, "dn": 1, "dní": 1, "týd": 7, "měsíc": 30}


def parse_cz_date(text: str, today: date | None = None) -> date | None:
    """'Přidáno dnes' / 'Přidáno včera' / '22. října' -> date, jinak None."""
    today = today or date.today()
    t = text.lower()
    if re.search(r"dne[sš]", t):
        return today
    if re.search(r"včera|včerejš", t):
        return today - timedelta(days=1)
    unit = r"(min|hod|den|dn|dní|týd|měsíc)"
    m = re.search(r"(méně|více)\s+než\s+(\d+)?\s*" + unit, t)  # jobs.cz od 12/2026: jen hrubé stáří
    if m:
        days = int(m.group(2) or 1) * _AGE_UNIT_DAYS.get(m.group(3), 1)
        if m.group(1) == "méně":  # horní mez; "méně než hodinu / 24 hodin / den" = dnes
            return today - timedelta(days=max(days - 1, 0))
        return today - timedelta(days=days + 1)  # více = starší
    m = re.search(r"před\s+(\d+)?\s*" + unit, t)  # "Přidáno před 3 hodinami / 2 dny"
    if m:
        return today - timedelta(days=int(m.group(1) or 1) * _AGE_UNIT_DAYS.get(m.group(2), 1))
    m = re.search(r"(\d{1,2})\.\s*([a-zěščřžýáíéúůťďňó]+)", t)
    if m and m.group(2) in CZ_MONTHS:
        try:
            d = date(today.year, CZ_MONTHS[m.group(2)], int(m.group(1)))
        except ValueError:  # 29. února v nepřestupném roce: jinak by spadl celý portál
            return None
        return d if d <= today else d.replace(year=today.year - 1)
    return None


def place_ok(place: str) -> bool:
    """True, když je místo výkonu práce v povolené lokalitě (PLACE_WORDS); prázdné místo projde."""
    p = place.lower().strip()
    return not p or any(w in p for w in PLACE_WORDS)


def _line_hit(text: str, pos: re.Pattern, neg: re.Pattern) -> str | None:
    """První řádek, který odpovídá `pos` a není na něm zápor `neg` (zkrácený na 120 znaků), jinak None."""
    for line in text.split("\n"):
        m = pos.search(line)
        if m and not neg.search(line):
            start = max(0, m.start() - 50)
            return line[start:start + 120].strip()
    return None


@dataclass
class Decision:
    keep: bool
    reason: str  # kód z REASON_LABELS, "ok" nebo "detail_neovereno"
    category: str = ""
    score: int = 0
    source: str = ""  # "název" / "detail"
    note: str = ""  # upřesnění důvodu (zasažený výraz blacklistu apod.)


def _licence_hit(text: str) -> str | None:
    """Úryvek s řidičským oprávněním jako POŽADAVKEM, jinak None. Zmínka s „výhodou/vítán/není podmínkou“ v téže větě
    (nebo pod nadpisem „Výhodou:“) se nepočítá."""
    text = re.sub(r"\bsk\.", "sk", text, flags=re.I)  # „sk. B“ nesmí rozdělit větu
    delims = "\n.!?;•|"
    for m in LICENCE_RE.finditer(text):
        start = max(text.rfind(ch, 0, m.start()) for ch in delims) + 1
        ends = [i for i in (text.find(ch, m.end()) for ch in delims) if i != -1]
        segment = text[start:min(ends) if ends else len(text)]
        if LICENCE_OK_RE.search(segment):
            continue
        line_start = text.rfind("\n", 0, m.start()) + 1
        header_ok = False
        for prev in reversed(text[:line_start].split("\n")[-8:]):  # nejbližší nadpis končící „:“
            prev = prev.strip()
            if prev.endswith(":"):
                header_ok = bool(LICENCE_OK_RE.search(prev))
                break
        if header_ok:
            continue
        return text[max(0, m.start() - 50):m.start() + 70].replace("\n", " ").strip()
    return None


GENDER_RE = re.compile(r"/\s*-?\w*(?:ka|ky|ce|ice|kyně|ová)\b|/(?:ho|á|ní)\b|\((?:ka|ky|ce)\)", re.I)


def norm_title(title: str) -> str:
    """Název pro shodu s obory a blacklistem: bez přechýlení („Asistent/ka“, „vedoucí/ho“, „Zástupce / zástupkyně“,
    „Referent(ka)“), jinak regexy čekající mezeru za slovem nesedí."""
    return re.sub(r"\s+", " ", GENDER_RE.sub("", title)).lower()


def title_matches(title: str, place: str, text: str) -> bool:
    """Patří detail k nabídce s tímto názvem? Slova názvu (>= 4 znaky, bez slov z místa: „Hradec Králové“ je v každém
    detailu z okolí) musí být v detailu aspoň z TITLE_MATCH_MIN. Bez porovnatelných slov = shoda."""
    skip = set(re.findall(r"\w{4,}", place.lower()))
    words = {w for w in re.findall(r"\w{4,}", norm_title(title)) if w not in skip}
    if not words:
        return True
    hay = text.lower()
    return sum(1 for w in words if w in hay) / len(words) >= TITLE_MATCH_MIN


def hard_hit(text: str) -> tuple[str, str] | None:
    """(kód důvodu, zasažený úryvek) podle tvrdých pravidel (název i detail), jinak None. Dvousměnný provoz projde."""
    snippet = _licence_hit(text)
    if snippet:
        return "ridicak", snippet
    if (m := VZV_RE.search(text)):
        return "vzv", text[max(0, m.start() - 50):m.start() + 70].replace("\n", " ").strip()
    for code, pos in (("noc", NIGHT_RE), ("nepretrzity", NONSTOP_RE), ("trismenny", THREE_SHIFT_RE)):
        snippet = _line_hit(text, pos, NIGHT_NEG_RE)
        if snippet:
            return code, snippet
    return None


def hard_reason(text: str) -> str | None:
    """Jen kód důvodu z `hard_hit` (nebo None)."""
    hit = hard_hit(text)
    return hit[0] if hit else None


def load_profiles(path: Path = PROFILES_FILE, vypnute: bool = False) -> list[dict]:
    """Kategorie z profese.json (pořadí = priorita) s předkompilovanými výrazy.
    `vypnute=True` přidá na konec i `kategorie_vypnuto` (jen pro ladění oborů, `classify`)."""
    comp = lambda items: [re.compile(p, re.I) for p in items]
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cats = data["kategorie"] + (data.get("kategorie_vypnuto", []) if vypnute else [])
    return [{"nazev": c["nazev"], "search": c["search"], "title": comp(c["title"]),
             "signaly": comp(c.get("signaly", [])),
             "signaly_vse": comp(c.get("signaly", []) + c.get("signaly_vypnuto", [])),
             "pravidla": [{"title": re.compile(r["title"], re.I), "vyradit": comp(r["vyradit_pokud_detail"])}
                          for r in c.get("pravidla", [])]}
            for c in cats]


def load_blacklist(path: Path = BLACKLIST_FILE) -> list[str]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [w.strip().lower() for w in lines if w.strip() and not w.lstrip().startswith("#")]


def search_keywords(profiles: list[dict]) -> list[str]:
    """Dotazy na portály ze všech kategorií (bez duplicit, v pořadí priority)."""
    return list(dict.fromkeys(k for c in profiles for k in c["search"]))


def _signal_hits(text: str, cat: dict) -> int:
    return sum(1 for p in cat["signaly"] if p.search(text))


def decide(job: "Job", fetch, profiles: list[dict] | None = None, blacklist=()) -> Decision:
    """JEDINÉ místo, kde se rozhoduje o nabídce: zařadit/vyřadit + důvod.

    `fetch()` vrací text detailu (nebo None = nelze ověřit); volá se nejvýš jednou a jen když je detail potřeba.
    `profiles=None` = ruční hledání zadaných slov: bez whitelistu oborů, platí blacklist, lokalita a tvrdá pravidla.
    """
    title = norm_title(job.title)
    if not place_ok(job.place) and not (HOME_OFFICE_RE.search(job.title) and REGION_PLACE_RE.search(job.place)):
        return Decision(False, "lokalita")
    hit = next((w for w in blacklist if w in title), None)
    if hit:
        return Decision(False, "blacklist", note=hit)
    hard = hard_hit(job.title)
    if hard:
        return Decision(False, hard[0], note=f"název: {hard[1]}")
    cat = next((c for c in profiles or [] if any(p.search(title) for p in c["title"])), None)
    if profiles and not cat and not any(c["signaly"] for c in profiles):
        return Decision(False, "bez_shody")  # signály vypnuté: detail by nic nezměnil, nestahuje se
    text = fetch()
    if text is not None and job.from_newsletter and not title_matches(job.title, job.place, text):
        return Decision(False, "url_nesedi", note="detail neodpovídá názvu")  # posunuté/špatně spárované URL
    if text is None:  # detail nešlo ověřit: shoda v názvu / ruční hledání se uloží (a počítá se), jinak nelze rozhodnout
        if cat or not profiles:
            return Decision(True, "detail_neovereno", cat["nazev"] if cat else "", TITLE_SCORE if cat else 0,
                            "název" if cat else "")
        return Decision(False, "detail_nedostupny")
    hard = hard_hit(text)
    if hard:
        return Decision(False, hard[0], note=f"detail: {hard[1]}")
    if not profiles:
        return Decision(True, "ok")
    if cat:
        for rule in cat["pravidla"]:
            if rule["title"].search(title):
                m = next((m for m in (p.search(text) for p in rule["vyradit"]) if m), None)
                if m:
                    return Decision(False, "pravidlo", note=f"detail: {text[max(0, m.start() - 50):m.start() + 70]}".replace("\n", " "))
        return Decision(True, "ok", cat["nazev"], TITLE_SCORE + min(_signal_hits(text, cat), 5), "název")
    hits, best = max(((_signal_hits(text, c), c) for c in profiles), key=lambda x: x[0])  # shoda -> vyšší priorita
    if hits >= MIN_SIGNALS:
        return Decision(True, "ok", best["nazev"], hits, "detail")
    return Decision(False, "bez_shody")


# ---------------------------------------------------------------- ladění oborů podle reakcí
def classify(title: str, text: str | None, profiles: list[dict]) -> str:
    """Obor reakce: shoda v názvu, jinak aspoň MIN_SIGNALS signálů v detailu (i vypnutých), jinak ""."""
    cat = next((c for c in profiles if any(p.search(norm_title(title)) for p in c["title"])), None)
    if cat:
        return cat["nazev"]
    if not text:
        return ""
    hits, best = max(((sum(1 for p in c["signaly_vse"] if p.search(text)), c) for c in profiles), key=lambda x: x[0])
    return best["nazev"] if hits >= MIN_SIGNALS else ""


def obory_zmeny(reakce: list[dict], aktivni: list[str], vypnute: list[str], today: date | None = None) -> dict:
    """Deterministická pravidla nad reakcemi -> {"pridat": [...], "zapnout": [...], "vypnout": [...]}.

    Přidat: návrh oboru s >= LEARN_ADD_MIN reakcemi za LEARN_ADD_DAYS dní ve >= LEARN_ADD_WEEKS různých týdnech
    (jeden večer rozesílání = jeden signál). Vypnout: od poslední reakce oboru přišlo >= LEARN_OFF_GAP jiných
    reakcí; počítá se v reakcích, ne ve dnech, takže pauza v hledání práce nic nevypne. Obory LEARN_NEVER_OFF nikdy."""
    today = today or date.today()
    since = (today - timedelta(days=LEARN_ADD_DAYS)).isoformat()
    recent_add = [r for r in reakce if r["datum"] >= since]
    navrhy: dict[str, list[str]] = {}
    for r in recent_add:
        if not r.get("kategorie") and r.get("navrh_oboru"):
            navrhy.setdefault(r["navrh_oboru"], []).append(r["datum"])
    week = lambda d: date.fromisoformat(d).isocalendar()[:2]
    ordered = sorted(reakce, key=lambda r: r["datum"])

    def gap(c: str) -> int:  # počet reakcí po poslední reakci oboru c (bez reakce vůbec = všechny)
        last = max((i for i, r in enumerate(ordered) if r.get("kategorie") == c), default=-1)
        return sum(1 for r in ordered[last + 1:] if r["datum"] >= LEARN_OFF_FROM.get(c, ""))

    protected = lambda c: int(c.split()[0]) in LEARN_NEVER_OFF if c.split()[0].isdigit() else False
    return {
        "pridat": [{"obor": k, "pocet": len(v)} for k, v in navrhy.items()
                   if len(v) >= LEARN_ADD_MIN and len({week(d) for d in v}) >= LEARN_ADD_WEEKS],
        # zapnout jen když by obor podle stejného pravidla nebyl hned zase vypnut (jinak kmitá zap/vyp každý běh)
        "zapnout": [c for c in vypnute if any(r.get("kategorie") == c for r in ordered) and gap(c) < LEARN_OFF_GAP],
        "vypnout": [c for c in aktivni if not protected(c) and gap(c) >= LEARN_OFF_GAP],
    }


def apply_obory(zmeny: dict, path: Path = PROFILES_FILE) -> bool:
    """Přesune kategorie mezi `kategorie` a `kategorie_vypnuto` (vratné). Nové obory píše agent ručně. True = změna."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    on, off = data["kategorie"], data.setdefault("kategorie_vypnuto", [])
    moved = False
    for src, dst, names in ((on, off, zmeny.get("vypnout", [])), (off, on, zmeny.get("zapnout", []))):
        for c in [c for c in src if c["nazev"] in names]:
            src.remove(c)
            dst.append(c)
            moved = True
    if not moved:
        return False
    on.sort(key=lambda c: int(c["nazev"].split()[0]))  # pořadí = priorita (číslo v názvu)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


REACTION_KEYS = ("datum", "typ", "kategorie", "navrh_oboru")  # jediné, co jde do veřejného repa (žádná firma ani pozice)


def learn(nove_path: str | None, zapsat: bool) -> dict:
    """Ladění oborů. `nove_path` = nové reakce z Gmailu [{datum, typ, nazev, url, ...}] v souboru MIMO repo:
    nezařazeným se stáhne detail (jednou) a určí obor, výsledek se zapíše zpět do souboru (agent pak doplní
    `kategorie` ručně nebo `navrh_oboru`). `zapsat` = připsat je anonymně do reakce.json a vypnout/zapnout obory."""
    stored = json.loads(REACTIONS_FILE.read_text(encoding="utf-8")) if REACTIONS_FILE.exists() else []
    nove = json.loads(Path(nove_path).read_text(encoding="utf-8")) if nove_path else []
    profiles = load_profiles(vypnute=True)
    names = [c["nazev"] for c in profiles]
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as c:
        cache: dict = {}
        for r in nove:
            if "kategorie" not in r:  # detail se stahuje jen jednou
                text = fetch_detail_text(c, Job("", "", "", "", r["url"]), cache) if r.get("url") else None
                r["kategorie"], r["zdroj"] = classify(r["nazev"], text, profiles), "detail" if text else "název"
            elif not r["kategorie"]:  # mezitím mohl přibýt obor
                r["kategorie"] = classify(r["nazev"], None, profiles)
    for r in stored:  # uložené reakce nemají název: navržený obor se přiřadí podle jména kategorie
        if not r["kategorie"] and r.get("navrh_oboru"):
            r["kategorie"] = next((n for n in names if r["navrh_oboru"] in n), "")
    if nove_path:
        Path(nove_path).write_text(json.dumps(nove, ensure_ascii=False, indent=1), encoding="utf-8")
    reakce = stored + [{k: r.get(k, "") for k in REACTION_KEYS} for r in nove]
    aktivni = [c["nazev"] for c in load_profiles()]
    zmeny = obory_zmeny(reakce, aktivni, [n for n in names if n not in aktivni])
    zmeny["bez_navrhu"] = [r["nazev"] for r in nove if not r["kategorie"] and not r.get("navrh_oboru")]
    # kontrola po přidání oboru: reakce, kvůli kterým vznikl, musí jeho `title` zachytit (jinak chybný regex)
    zmeny["nesedi"] = [r["nazev"] for r in nove if not r["kategorie"] and any(r.get("navrh_oboru") and r["navrh_oboru"] in n for n in names)]
    zmeny["zapsano"] = False
    if zapsat:
        reakce.sort(key=lambda r: r["datum"])
        REACTIONS_FILE.write_text(json.dumps(reakce, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        zmeny["zapsano"] = apply_obory(zmeny)
    return zmeny


def _common_prefix(words: list[str]) -> str:
    p = words[0]
    for w in words[1:]:
        while not w.startswith(p):
            p = p[:-1]
    return p


def blacklist_navrhy(neg: list[str], pos: list[str], blacklist: list[str], learned: list[str]) -> dict:
    """Výrazy k blacklistu z názvů (už normalizovaných, `norm_title`).

    `neg` = vyřazené nabídky, které filtr pustí; `pos` = chtěné. Kandidát je dvouslovná fráze (>= BL_MIN_PHRASE
    nabídek) nebo slovo (>= BL_MIN_WORD), který se NEOBJEVÍ v žádném chtěném názvu. `odebrat` = naučené výrazy,
    které se mezitím objevily v chtěném názvu (ruční položky blacklistu se nikdy neodebírají)."""
    words = lambda t: re.findall(r"[^\W\d_]+", t)
    groups: dict[tuple, list[tuple]] = {}  # (kmen1, kmen2) nebo (kmen,) -> skutečné tvary v názvech
    for t in neg:
        w = words(t)
        seen = set()
        for a, b in zip(w, w[1:]):
            if len(a) >= 3 and len(b) >= 4 and f"{a} {b}" in t and (k := (a[:6], b[:6])) not in seen:
                seen.add(k); groups.setdefault(k, []).append((a, b))
        for a in w:
            if len(a) >= 5 and (k := (a[:6],)) not in seen:
                seen.add(k); groups.setdefault(k, []).append((a,))
    covered = lambda v: any(b in v or v in b for b in blacklist)
    pridat = []
    for k, forms in groups.items():
        if len(forms) < (BL_MIN_PHRASE if len(k) == 2 else BL_MIN_WORD):
            continue
        if len(k) == 2:
            first = {f[0] for f in forms}
            v = f"{_common_prefix(sorted(first))} {_common_prefix([f[1] for f in forms])}"
            if len(v.split()[0]) < 3 or len(v.split()[1]) < 4:
                continue
        else:
            v = _common_prefix([f[0] for f in forms])
            if len(v) < 5:
                continue
        if not covered(v) and not any(v in t for t in pos):
            pridat.append({"vyraz": v, "pocet": len(forms)})
    return {"pridat": sorted(pridat, key=lambda x: -x["pocet"]),
            "odebrat": [v for v in learned if any(v in t for t in pos)]}


def learned_blacklist(path: Path = BLACKLIST_FILE) -> list[str]:
    _, _, part = Path(path).read_text(encoding="utf-8").partition(BL_LEARNED_HEADER)
    return [w.strip() for w in part.splitlines() if w.strip() and not w.startswith("#")]


def learn_blacklist(nove_path: str | None) -> dict:
    """NÁVRHY do blacklistu z Notionu (stav Vyřazeno vs. chtěné stavy); nic nezapisuje, blacklist.txt se mění
    jen ručně po potvrzení uživatele (zadání 2026-11-24, znovu 2026-12-04). `nove_path` = JSON [{"nazev"}] chtěných názvů
    z Gmailu (reakce, mimo repo): výraz, který se v nich objeví, se nepřidá a naučený se odebere."""
    load_dotenv()
    token, db_id = os.getenv("NOTION_TOKEN"), os.getenv("NOTION_DATABASE_ID")
    if not token or not db_id:
        raise SystemExit("Chybí NOTION_TOKEN nebo NOTION_DATABASE_ID")
    notion = Notion(token, db_id)
    try:
        rows = notion.load_rows()
    finally:
        notion.close()
    profiles, blacklist = load_profiles(), load_blacklist()
    learned = learned_blacklist()
    manual = [b for b in blacklist if b not in learned]
    passes = lambda t: decide(Job(t, "F", "", "", ""), lambda: None, profiles, manual).keep  # bez naučených: jinak by se nic nenašlo
    neg = [norm_title(r["key"][0]) for r in rows if r["status"] == STATUS_REJECTED and passes(r["key"][0])]
    pos = [norm_title(r["key"][0]) for r in rows if r["status"] in STATUS_WANTED]
    if nove_path:
        pos += [norm_title(r["nazev"]) for r in json.loads(Path(nove_path).read_text(encoding="utf-8"))]
    navrhy = blacklist_navrhy(neg, pos, manual, learned)
    # výraz, který sám odpovídá oboru, by blokoval typ práce ze zadání: o oborech rozhodují reakce (learn), ne blacklist
    navrhy["rozpor_s_oborem"] = [p for p in navrhy["pridat"] if classify(p["vyraz"], None, profiles)]
    navrhy["pridat"] = [p for p in navrhy["pridat"] if p not in navrhy["rozpor_s_oborem"]]
    navrhy["vyrazenych_k_uceni"], navrhy["chtenych"] = len(neg), len(pos)
    return navrhy


# ---------------------------------------------------------------- newslettery (vstup ze souboru)
def _jobs_from_items(items) -> tuple[list[Job], list[str]]:
    jobs, dropped = [], []
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not all(isinstance(it.get(k), str) for k in ("title", "company", "place", "url")):
            dropped.append(f"#{i}: chybí pole")
            continue
        u = urlparse(it["url"])
        host = u.hostname or ""
        if u.scheme != "https" or (host not in INPUT_HOSTS and host not in REDIRECT_LINKS):
            dropped.append(f"#{i}: nepovolený odkaz ({host})")
            continue
        jobs.append(Job(it["title"].strip(), it["company"].strip(), it["place"].strip(),
                        INPUT_HOSTS.get(host, "newsletter"), it["url"], from_newsletter=True))
    return jobs, dropped


def load_input_jobs(path: Path) -> tuple[list[Job], list[str]]:
    """JSON [{title, company, place, url}] od agenta (hranice důvěry) -> (nabídky, důvody zahozených položek)."""
    return _jobs_from_items(json.loads(Path(path).read_text(encoding="utf-8")))


def parse_prace_newsletter(html_text: str) -> list[dict]:
    """Nabídky z HTML newsletteru prace.cz (Brevo): název a odkaz jsou ve STEJNÉM <a data-msys-linkname="agent-jd">, pod ním
    řádek „místo • firma • úvazek“. Jiné odkazy (odhlášení, kritéria, patička) se nikdy nevezmou, takže se neotevřou."""
    soup = BeautifulSoup(html_text, "html.parser")
    out = []
    for a in soup.select('a[data-msys-linkname="agent-jd"][href]'):
        row = a.find_parent("div")
        row = row.find_next_sibling("div") if row else None
        parts = [p.strip() for p in row.get_text(" ", strip=True).split("•")] if row else []
        out.append({"title": a.get_text(" ", strip=True), "place": parts[0] if parts else "",
                    "company": parts[1] if len(parts) > 1 else "", "url": a["href"]})
    return out


def load_newsletter_jobs(path: Path) -> tuple[list[Job], list[str]]:
    """Soubor s HTML newsletteru prace.cz (nebo JSON z Gmail konektoru s polem htmlBody) -> (nabídky, zahozené).
    Párování název ↔ odkaz dělá kód, ne agent (agent ho jednou posunul o kartu)."""
    text = Path(path).read_text(encoding="utf-8")
    if text.lstrip().startswith("{"):
        text = json.loads(text).get("htmlBody", "")
    items = parse_prace_newsletter(text)
    if not items:
        return [], ["newsletter: žádná nabídka (změnil se formát e-mailu?)"]
    return _jobs_from_items(items)


def resolve_offer_url(client: httpx.Client, url: str) -> str | None:
    """Sledovací odkaz newsletteru -> čistá URL detailu (bez query). Přímý odkaz jen očistí. None = nepoužitelné."""
    u = urlparse(url)
    if u.hostname in REDIRECT_LINKS and u.path.startswith(REDIRECT_LINKS[u.hostname]):
        # bez robots: osobní odkaz z e-mailu uživatele = klik (r.emailing2.prace.cz má Disallow: /); detail robots hlídá
        try:
            time.sleep(REQUEST_PAUSE)
            r = client.get(url, follow_redirects=False)  # jen Location; cíl (i případné odhlášení) se neotevírá
        except httpx.HTTPError:
            return None
        u = urlparse(urljoin(url, r.headers.get("location", "")))
    if u.scheme != "https" or u.hostname not in INPUT_HOSTS or not OFFER_PATH_RE.match(u.path):
        return None
    m = re.match(r"/rpd/(\d+)", u.path)
    path = f"/rpd/{m.group(1)}/" if m else u.path  # stejný tvar jako parse_jobs_cz (deduplikace podle URL)
    return f"https://{u.hostname}{path}"  # query nese osobní tokeny (emailToken, sid)


JOBS_CZ_ID_RE = re.compile(r"^/(?:rpd|pd)/(\d+)")


def canonical_url(url: str) -> str:
    """Jeden tvar URL pro deduplikaci. jobs.cz od 12/2026 dává i firemní subdoménu
    (t-mobile.jobs.cz/pd/<id>?originJobAdUuid=…) místo www.jobs.cz/rpd/<id>/: obojí = www.jobs.cz/rpd/<id>/."""
    u = urlparse(url)
    m = JOBS_CZ_ID_RE.match(u.path)
    if m and (u.hostname or "").endswith("jobs.cz"):
        return f"https://www.jobs.cz/rpd/{m.group(1)}/"
    return url


def load_recent_rejects(today: date | None = None) -> set[str]:
    """URL nabídek vyřazených PODLE DETAILU v posledních MAX_POSTED_DAYS dnech (logs/vyrazene.csv): detail se
    nestahuje znovu. Vyřazení podle názvu/místa (bez shody, blacklist, lokalita) se nepřeskakují: rozhodnutí je bez
    detailu zadarmo a po změně oborů (nové synonymum z úlohy) se musí vyhodnotit znovu (audit 2026-12-14)."""
    cutoff = ((today or date.today()) - timedelta(days=MAX_POSTED_DAYS)).isoformat()
    try:
        with open(LOG_DIR / "vyrazene.csv", encoding="utf-8-sig", newline="") as f:
            return {canonical_url(row[2]) for row in csv.reader(f, delimiter=";")
                    if len(row) > 7 and row[0] >= cutoff and row[7].startswith("detail:")}
    except OSError:
        return set()


def write_reject_log(rows: list[list[str]], dry_run: bool) -> None:
    """Ostrý běh přidává do logs/vyrazene.csv (skip-list + audit), --dry-run přepíše logs/vyrazene_dryrun.csv."""
    LOG_DIR.mkdir(exist_ok=True)
    path = LOG_DIR / ("vyrazene_dryrun.csv" if dry_run else "vyrazene.csv")
    new_file = dry_run or not path.exists()
    with open(path, "w" if dry_run else "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        if new_file:
            w.writerow(["datum", "portál", "url", "název", "firma", "místo", "důvod", "upřesnění"])
        w.writerows(rows)


def fetch_detail_text(client: httpx.Client, job: "Job", robots_cache: dict) -> str | None:
    """Stáhne detail nabídky (GET, s pauzou, po kontrole robots.txt) jako text. None = nelze ověřit."""
    u = urlparse(job.url)
    try:
        if u.netloc not in robots_cache:  # detail může být na jiném hostiteli než výpis
            robots_cache[u.netloc] = robots_parser(client, f"{u.scheme}://{u.netloc}")
        if not robots_cache[u.netloc].can_fetch(USER_AGENT, job.url):
            return None
        time.sleep(REQUEST_PAUSE)
        r = client.get(job.url)
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, "html.parser")
        for el in soup.select("header, nav, footer"):  # menu/patička portálu (jenprace.cz: "Top profese" s VZV, řidičem)
            el.decompose()
        return soup.get_text("\n", strip=True)
    except httpx.HTTPError:
        return None


def broken_detail_urls(client: httpx.Client, jobs: list["Job"]) -> tuple[int, list[str]]:
    """Otevře detail prvních HEALTH_URL_SAMPLES nabídek (robots hlídá, pauza jako vždy). Vrací (kolik ověřeno, URL,
    které nevedou na inzerát: ne 200 nebo detail neodpovídá názvu). Odkaz zakázaný robots.txt se neověřuje."""
    robots_cache: dict = {}
    checked, bad = 0, []
    for j in jobs:
        if checked >= HEALTH_URL_SAMPLES:
            break
        u = urlparse(j.url)
        try:
            if u.netloc not in robots_cache:
                robots_cache[u.netloc] = robots_parser(client, f"{u.scheme}://{u.netloc}")
        except httpx.HTTPError:
            break  # robots.txt detailu nedostupný: problém serveru, ne odkazu
        if not robots_cache[u.netloc].can_fetch(USER_AGENT, j.url):
            continue
        checked += 1
        text = fetch_detail_text(client, j, robots_cache)
        if text is None or not title_matches(j.title, j.place, text):
            bad.append(j.url)
    return checked, bad


def _urls_broken(checked: int, bad: list[str]) -> str:
    """Popis pro stav url_broken, nebo "" když odkazy fungují (stačí jeden neověřený vzorek navíc pro shodu)."""
    if checked >= 2 and len(bad) * 2 > checked:
        return f"odkazy na detail nevedou na inzerát ({len(bad)} z {checked}): {', '.join(bad)}"
    return ""


def _fetch_counted(client: httpx.Client, job: "Job", robots_cache: dict, stats: dict) -> str | None:
    """fetch_detail_text + počítání nedostupných detailů po portálech (zákaz robots.txt se nepočítá)."""
    text = fetch_detail_text(client, job, robots_cache)
    rp = robots_cache.get(urlparse(job.url).netloc)
    if text is not None or (rp and rp.can_fetch(USER_AGENT, job.url)):
        s = stats.setdefault(job.portal, [0, 0])
        s[0] += 1
        s[1] += text is None
    return text


# ---------------------------------------------------------------- portály
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# jobs.cz 12/2026: karta odkazuje na /nabidka/<uuid>/, ta ale vrací 404 („Na tuhle stránku nevede žádná značená
# cesta“). Funkční je /rpd/<číselné ID>/; dvojici uuid -> ID nese JSON ve stránce (i s escapovanými uvozovkami).
JOBS_CZ_ITEM_RE = re.compile(rf'item_id\\?"\s*:\s*\\?"(\d+)\\?"\s*,\s*\\?"item_uuid\\?"\s*:\s*\\?"({_UUID})')
JOBS_CZ_ADVERT_RE = re.compile(
    rf'advertId\\?"\s*:\s*\\?"({_UUID})(?:(?!advertId).){{0,20000}}?recruitmentId\\?"\s*:\s*\\?"?(\d+)', re.S)


# přesné datum zveřejnění z JSON ve stránce výpisu: "advertId":"<uuid>","publishedAt":"RRRR-MM-DDT…"
JOBS_CZ_PUBLISHED_RE = re.compile(
    rf'advertId\\?"\s*:\s*\\?"({_UUID})\\?"\s*,\s*\\?"publishedAt\\?"\s*:\s*\\?"(\d{{4}}-\d{{2}}-\d{{2}})')
ROUGH_AGE_RE = re.compile(r"(méně|více)\s+než", re.I)  # „Méně než 2 týdny“ = jen odhad stáří


def jobs_cz_published(html: str) -> dict[str, date]:
    """uuid inzerátu -> datum zveřejnění z JSON ve stránce výpisu (přesné, na rozdíl od štítku na kartě)."""
    out = {}
    for u, d in JOBS_CZ_PUBLISHED_RE.findall(html):
        try:
            out[u.lower()] = date.fromisoformat(d)
        except ValueError:
            pass
    return out


def jobs_cz_ids(html: str) -> dict[str, str]:
    """uuid inzerátu -> číselné ID z JSON ve stránce výpisu."""
    ids = {u: i for u, i in JOBS_CZ_ADVERT_RE.findall(html)}
    ids.update({u: i for i, u in JOBS_CZ_ITEM_RE.findall(html)})
    return ids


def parse_jobs_cz(html: str, today: date | None = None) -> list[Job]:
    soup = BeautifulSoup(html, "html.parser")
    ids = jobs_cz_ids(html)
    published = jobs_cz_published(html)
    jobs: list[Job] = []
    for card in soup.select(JOBS_CZ["card"]):
        a = card.select_one(JOBS_CZ["link"])
        if not a or not a.get("href"):
            continue
        href = urljoin(JOBS_CZ["base"], a["href"])
        m = re.search(r"/(rpd|pd|nabidka)/([\w-]+)", href)  # /pd/ = firemní subdoména (t-mobile.jobs.cz/pd/<id>)
        if m and m.group(1) == "nabidka":
            rid = ids.get(m.group(2).lower())
            if not rid:  # bez číselného ID by URL vedla na 404 -> karta se nepoužije (celá stránka bez ID = layout_changed)
                continue
            url = f"{JOBS_CZ['base']}/rpd/{rid}/"
        else:
            url = f"{JOBS_CZ['base']}/rpd/{m.group(2)}/" if m else href  # bez /rpd/ zůstává query (nese ID)
        items = [li.get_text(" ", strip=True) for li in card.select(JOBS_CZ["footer_items"])]
        fields = {}
        for li in card.select(JOBS_CZ["fields"]):
            spans = li.find_all("span", recursive=False)
            if len(spans) > 1:
                fields[spans[0].get_text(strip=True).rstrip(":")] = spans[1].get_text(" ", strip=True)
        # první štítek, ze kterého jde datum: karta může mít i "Odpověď do 2 týdnů", hodnocení firmy apod.
        exact = published.get(m.group(2).lower()) if m and m.group(1) == "nabidka" else None
        labels = [e.get_text(" ", strip=True) for e in card.select(JOBS_CZ["status"])]
        label = next((t for t in labels if parse_cz_date(t, today)), "")
        posted = exact or parse_cz_date(label, today)
        jobs.append(Job(
            title=a.get_text(strip=True),
            company=fields.get("Název firmy") or (items[0] if items else ""),
            place=fields.get("Lokalita") or (items[1] if len(items) > 1 else ""),
            portal=JOBS_CZ["name"],
            url=url,
            posted=posted,
            posted_exact=bool(exact) or not ROUGH_AGE_RE.search(label),
        ))
    return jobs


def parse_jenprace_cz(html: str, today: date | None = None) -> list[Job]:
    cfg = JENPRACE_CZ
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[Job] = []
    first = soup.select_one(cfg["card"])
    container = first.parent if first else None
    if container is None:
        return []
    h1 = soup.select_one("h1")
    if h1 and re.search(r"\(0 inzerát", h1.get_text()):
        return []  # portál přesto ukazuje doporučené nabídky, ty nechceme
    clean = lambda s: re.sub(r"\s+", " ", s).strip()
    for el in container.find_all(recursive=False):
        if el.name in ("h2", "h3") and cfg["stop_heading"] in el.get_text():
            break
        if el.name != "article":
            continue
        a = el.select_one(cfg["link"])
        if not a or not a.get("href"):
            continue
        title = el.select_one(cfg["title"])
        comp = el.select_one(cfg["company"])
        loc = el.select_one(cfg["locality"])
        dt = el.select_one(cfg["date"])
        jobs.append(Job(
            title=clean(title.get_text()) if title else clean(a.get_text()),
            company=clean(comp.get_text()).rstrip("| ").strip() if comp else "",
            place=re.sub(r"\s*\(\d+\s*km\)", "", clean(loc.get_text())) if loc else "",
            portal=cfg["name"],
            url=urljoin(cfg["base"], a["href"]).split("?")[0],
            posted=parse_cz_date(dt.get_text(" ", strip=True), today) if dt else None,
        ))
    return jobs


# portál -> (konfigurace, parser). Další portály se přidají sem.
PORTALS = {
    "jobs.cz": (JOBS_CZ, parse_jobs_cz),
    "jenprace.cz": (JENPRACE_CZ, parse_jenprace_cz),
}


def robots_parser(client: httpx.Client, base: str) -> RobotFileParser:
    rp = RobotFileParser()
    r = client.get(urljoin(base, "/robots.txt"))
    if r.status_code in (401, 403) or r.status_code >= 500:  # nelze ověřit = zakázáno
        rp.disallow_all = True
    else:
        rp.parse(r.text.splitlines() if r.status_code == 200 else [])
    return rp


def search_portal(client: httpx.Client, name: str, keywords: list[str]) -> tuple[list[Job], int]:
    """Vrací (nabídky, počet selhaných dotazů)."""
    cfg, parser = PORTALS[name]
    robots = robots_parser(client, cfg["base"])  # robots.txt jednou na portál, před hledáním; platí pro každé URL
    found: dict[str, Job] = {}
    any_allowed = False
    saw_cards = empty_200 = False
    failed, last_error = 0, None
    cutoff = date.today() - timedelta(days=MAX_POSTED_DAYS)
    for kw in keywords:
        for city in CITIES:
            for page in range(1, MAX_PAGES + 1):
                url = cfg["search"].format(city_slug=slugify(city), kw=quote_plus(kw), page=page,
                                           city_id=cfg.get("city_ids", {}).get(city, ""))
                if not robots.can_fetch(USER_AGENT, url):  # zakázané URL se přeskočí, nikdy neobchází
                    break
                any_allowed = True
                time.sleep(REQUEST_PAUSE)
                try:
                    r = client.get(url)
                    if r.status_code == 404:  # portál lokalitu nezná (např. jobs.cz Kostelec nad Orlicí) -> jen tato lokalita je prázdná
                        break
                    r.raise_for_status()
                    jobs = parser(r.text)
                    if not jobs and page == 1 and not found:
                        time.sleep(REQUEST_PAUSE)  # jeden opakovaný pokus (občasná prázdná stránka)
                        r = client.get(url)
                        r.raise_for_status()
                        jobs = parser(r.text)
                except httpx.HTTPError as e:  # chyba jednoho dotazu nezahodí ostatní výsledky portálu
                    failed, last_error = failed + 1, e
                    break
                if not jobs:
                    empty_200 = empty_200 or page == 1
                    break
                saw_cards = True
                new = [j for j in jobs if j.url not in found]
                all_dated_old = all(j.posted and j.posted < cutoff for j in jobs)
                for j in new:
                    if j.posted is None or j.posted >= cutoff:
                        found[j.url] = j
                if all_dated_old:  # další stránky už budou jen starší (opakované nabídky z jiného dotazu nevadí, MAX_PAGES strop drží)
                    break
    if not any_allowed:
        raise RobotsDisallowed(name)
    if not found and last_error:
        raise last_error
    if not found and not saw_cards and empty_200:  # HTTP 200, ale žádné karty nikde = podezření na změnu layoutu
        raise LayoutChanged(name)
    return list(found.values()), failed


def quality(jobs: list[Job]) -> tuple[str, str]:
    """Stejné měřítko pro kontrolu i ostrý běh: ok / degraded (karty se čtou, ale chybí firma, místo nebo datum)."""
    if not jobs:
        return "ok", "0 nabídek"
    filled = sum(bool(j.company and j.place) for j in jobs) / len(jobs)
    dated = sum(j.posted is not None for j in jobs) / len(jobs)
    if filled < HEALTH_MIN_FILLED or dated < HEALTH_MIN_DATED:
        return "degraded", f"{len(jobs)} nabídek, firma+místo u {filled:.0%}, datum u {dated:.0%}"
    return "ok", f"{len(jobs)} nabídek"


def daily_keywords(today: date | None = None) -> list[str]:
    """Pro denní kontrolu: jeden dotaz z KAŽDÉHO oboru profese.json; v rámci oboru se dotazy střídají po dnech."""
    day = (today or date.today()).toordinal()
    return [c["search"][day % len(c["search"])] for c in load_profiles() if c.get("search")]


def check_portal_full(client: httpx.Client, name: str, keywords: list[str]) -> tuple[str, str, str]:
    """Denní kontrola jako ostrý běh: každý dotaz × každé město (CITIES), jen 1. stránka výpisu.

    Stejná pravidla jako search_portal: robots pro každé URL, 404 = lokalitu portál nezná, nula karet při
    HTTP 200 všude = layout_changed; navíc quality() nad všemi kartami. Vrací (stav, popis, html)."""
    cfg, parser = PORTALS[name]
    try:
        robots = robots_parser(client, cfg["base"])
    except httpx.HTTPError as e:
        return "server_error", f"robots.txt: {type(e).__name__}", ""
    cards: dict[str, Job] = {}
    asked = ok_pages = failed = 0
    empty_combos, empty_page, card_page = [], "", ""  # HTML pro návrh opravy
    for kw in keywords:
        for city in CITIES:
            url = cfg["search"].format(city_slug=slugify(city), kw=quote_plus(kw), page=1,
                                       city_id=cfg.get("city_ids", {}).get(city, ""))
            if not robots.can_fetch(USER_AGENT, url):
                continue
            asked += 1
            time.sleep(REQUEST_PAUSE)
            try:
                r = client.get(url)
                if r.status_code == 404:
                    continue
                r.raise_for_status()
            except httpx.HTTPError:
                failed += 1
                continue
            ok_pages += 1
            jobs = parser(r.text)
            if not jobs:
                empty_combos.append(f"{kw} / {city}")
                empty_page = empty_page or r.text
            elif not card_page:
                card_page = r.text
            for j in jobs:
                cards.setdefault(j.url, j)
    if not asked:
        return "robots_disallowed", "robots.txt zakazuje všechny kontrolní dotazy", ""
    if not ok_pages:
        return "server_error", f"všech {failed} dotazů selhalo", ""
    tail = (f"; bez výsledků: {len(empty_combos)} z {ok_pages}" if empty_combos else "") + \
           (f"; selhalo {failed} dotazů" if failed else "")
    if not cards:
        return "layout_changed", f"{len(keywords)} oborů × {len(CITIES)} měst, nikde žádná nabídka{tail}", empty_page
    state, info = quality(list(cards.values()))
    if state == "degraded":
        return state, info + tail, card_page
    if failed * 2 > asked:  # víc než polovina dotazů selhala: problém serveru, i když něco prošlo
        return "server_error", info + tail, ""
    if (why := _urls_broken(*broken_detail_urls(client, list(cards.values())))):  # karty sedí, ale odkaz vede do prázdna
        return "url_broken", why, card_page
    return "ok", info + tail, ""


def canary_keywords(today: date | None = None) -> list[str]:
    """Kontrolní dotazy na dnešek: [dotaz dnešního oboru, CANARY_FALLBACK].

    Obor se střídá po dnech (1, 2, … 6, 1, …) a v rámci oboru se postupně berou jeho dotazy `search`,
    takže se za pár týdnů vystřídají všechny."""
    day = (today or date.today()).toordinal()
    cats = [c["search"] for c in load_profiles() if c.get("search")]
    if not cats:
        return [CANARY_FALLBACK, CANARY_FALLBACK]
    search = cats[day % len(cats)]
    return [search[(day // len(cats)) % len(search)], CANARY_FALLBACK]


def check_portal(client: httpx.Client, name: str, today: date | None = None) -> tuple[str, str, str]:
    """Kontrola portálu před hledáním: (stav, popis, html stránky při chybě layoutu, jinak "").

    Stav: ok / degraded / layout_changed / server_error / robots_disallowed. Nejdřív dnešní dotaz
    (canary_keywords), při málo nabídkách záložní dotaz (pokryje i nahodile prázdnou stránku jobs.cz)."""
    cfg, parser = PORTALS[name]
    kws = canary_keywords(today)
    urls = [cfg["search"].format(city_slug=slugify(CANARY_CITY), kw=quote_plus(kw), page=1,
                                 city_id=cfg.get("city_ids", {}).get(CANARY_CITY, "")) for kw in kws]
    try:
        robots = robots_parser(client, cfg["base"])
    except httpx.HTTPError as e:
        return "server_error", f"robots.txt: {type(e).__name__}", ""
    if robots.disallow_all:
        return "robots_disallowed", "robots.txt nedostupný nebo zakazuje vše", ""
    if not all(robots.can_fetch(USER_AGENT, u) for u in urls):
        return "robots_disallowed", "robots.txt zakazuje výpis", ""
    last = ("server_error", "", "")
    for kw, url in zip(kws, urls):
        time.sleep(REQUEST_PAUSE)
        try:
            r = client.get(url)
        except httpx.HTTPError as e:  # jen typ: text chyby nese URL
            last = ("server_error", type(e).__name__, "")
            continue
        if r.status_code >= 400:
            last = ("server_error", f"HTTP {r.status_code}", "")
            continue
        jobs = parser(r.text)
        if len(jobs) < HEALTH_MIN_CARDS:
            last = ("layout_changed", f"kontrolní dotazy „{'“, „'.join(dict.fromkeys(kws))}“ vrátily "
                                      f"nejvýš {len(jobs)} nabídek", r.text)
            continue
        state, info = quality(jobs)
        if state == "ok" and (why := _urls_broken(*broken_detail_urls(client, jobs))):
            return "url_broken", f"„{kw}“: {why}", r.text
        return state, f"„{kw}“: {info}", r.text if state == "degraded" else ""
    return last


def portal_problems(res: dict) -> dict[str, str]:
    """Portály, které neskončily "ok": {portál: stav}."""
    return {n: s for n, s in res["portals"].items() if not s.startswith("ok")}


def problems_text(problems: dict[str, str]) -> str:
    """Prostý text varování (Telegram ho escapuje). Rozlišuje chybu webu (oprava parseru) a chybu serveru."""
    lines = []
    for name, state in problems.items():
        # "portál změnil web" čte scrape.yml (spustí opravu parseru), text proto neměnit
        if state.startswith("degraded"):
            lines.append(f"{name}: portál změnil web ({state}). Nabídky se stáhly a zpracovaly, ale u části chybí "
                         "firma, místo nebo datum; nabídka bez data obchází limit stáří, může projít i starší inzerát. "
                         "Opravu parseru navrhne denní kontrola portálů jako pull request.")
        elif state.startswith("url_broken"):
            lines.append(f"{name}: portál změnil web ({state}). Odkazy na inzeráty z výpisu nevedou na detail, "
                         "nabídky z něj se proto nezapisují. Opravu navrhne denní kontrola portálů jako pull request.")
        elif state.startswith(WEB_PROBLEMS):
            lines.append(f"{name}: portál změnil web ({state}). Nabídky z něj chybí, dokud se neopraví parser. "
                         "Opravu parseru navrhne denní kontrola portálů jako pull request.")
        else:
            lines.append(f"{name}: problém na straně portálu ({state}). V kódu není co opravovat, "
                         "pokud to trvá, zkontroluj portál ručně.")
    return "\n".join(lines)


def notify_problems(problems: dict[str, str]) -> None:
    telegram_send("<b>⚠️ Problém s portálem</b>\n" + html.escape(problems_text(problems), quote=False))


# ---------------------------------------------------------------- Notion
def _send(client: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    """Jediné místo, odkud jde POST/PATCH. POST jen na api.notion.com a api.telegram.org, PATCH jen na Notion."""
    allowed = ALLOWED_POST_HOSTS if method == "POST" else {"api.notion.com"}
    if method not in ("POST", "PATCH") or urlparse(url).hostname not in allowed:
        raise RuntimeError(f"{method} na {urlparse(url).hostname} je zakázán")  # bez celé URL: Telegram má token v cestě
    for attempt in range(5):  # rate limit (429): počkat podle Retry-After a zkusit znovu
        r = client.request(method, url, **kw)
        if r.status_code != 429:
            break
        time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
    return r


class Notion:
    optional: frozenset = frozenset()  # volitelné sloupce, které v databázi opravdu jsou (OPTIONAL_COLS)

    def __init__(self, token: str, database_id: str):
        self.c = httpx.Client(
            base_url="https://api.notion.com/v1",
            headers={"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION},
            timeout=30,
        )
        db = self.c.get(f"/databases/{database_id}")
        if db.status_code != 200:
            raise SystemExit(f"Notion: databázi {database_id} nelze načíst ({db.status_code}): "
                             f"{db.text[:200]} (ověř ID databáze, ne pohledu, a sdílení integrace)")
        sources = db.json().get("data_sources") or []
        if not sources:
            raise SystemExit("Notion: databáze nemá žádný data source")
        self.ds_id = sources[0]["id"]
        ds = self.c.get(f"/data_sources/{self.ds_id}")
        if ds.status_code != 200:
            raise SystemExit(f"Notion: data source nelze načíst ({ds.status_code}), ověř sdílení integrace")
        props = ds.json().get("properties", {})
        self._check_schema(props)
        self.has_note = COL_NOTE in props
        self.optional = frozenset(c for c, t in OPTIONAL_COLS.items() if props.get(c, {}).get("type") == t)

    @staticmethod
    def _check_schema(props: dict):
        for col in (COL_TITLE, COL_COMPANY, COL_PLACE, COL_PORTAL, COL_URL, COL_STATUS):
            if col not in props:
                raise SystemExit(f"Notion: chybí sloupec '{col}'")
        opts = [o["name"] for o in props[COL_STATUS].get("status", {}).get("options", [])]
        if STATUS_NEW not in opts:
            raise SystemExit(f"Notion: ve sloupci '{COL_STATUS}' neexistuje hodnota '{STATUS_NEW}' "
                             f"(API ji nevytvoří, přidej ji ručně). Existující: {opts}")

    def load_rows(self) -> list[dict]:
        """Všechny řádky databáze: id, url, klíč (název, firma, místo), čas vytvoření."""
        rows, cursor = [], None
        while True:
            body = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            r = _send(self.c, "POST", f"https://api.notion.com/v1/data_sources/{self.ds_id}/query", json=body)
            r.raise_for_status()
            data = r.json()
            for p in data["results"]:
                props = p["properties"]
                text = lambda col: "".join(x.get("plain_text", "") for x in props.get(col, {}).get("title")
                                           or props.get(col, {}).get("rich_text") or [])
                key = _key(text(COL_TITLE), text(COL_COMPANY), text(COL_PLACE))
                status = (props.get(COL_STATUS, {}).get("status") or {}).get("name", "")
                rows.append({"id": p["id"], "url": props.get(COL_URL, {}).get("url") or "",
                             "key": key, "created": p.get("created_time", ""), "status": status})
            if not data.get("has_more"):
                return rows
            cursor = data["next_cursor"]

    def close(self):
        self.c.close()

    def archive(self, page_id: str):
        """Přesune řádek do koše Notionu (lze obnovit)."""
        r = _send(self.c, "PATCH", f"https://api.notion.com/v1/pages/{page_id}", json={"archived": True})
        r.raise_for_status()

    def create(self, j: Job, note: str = ""):
        txt = lambda s: [{"text": {"content": s[:2000]}}]
        body = {
            "parent": {"type": "data_source_id", "data_source_id": self.ds_id},
            "properties": {
                COL_TITLE: {"title": txt(j.title)},
                COL_COMPANY: {"rich_text": txt(j.company)},
                COL_PLACE: {"rich_text": txt(j.place)},
                COL_PORTAL: {"select": {"name": j.portal}},
                COL_URL: {"url": j.url},
                COL_STATUS: {"status": {"name": STATUS_NEW}},
            }}
        if note and self.has_note:
            body["properties"][COL_NOTE] = {"rich_text": txt(note)}
        extra = {}
        if j.category:
            extra = {COL_CATEGORY: {"select": {"name": j.category}}, COL_SOURCE: {"select": {"name": j.source}}}
        if j.posted and j.posted_exact:
            extra[COL_DATE] = {"date": {"start": j.posted.isoformat()}}
        body["properties"].update({k: v for k, v in extra.items() if k in self.optional})
        r = _send(self.c, "POST", "https://api.notion.com/v1/pages", json=body)
        r.raise_for_status()


# ---------------------------------------------------------------- hlídání výpadků plánovaného scrapingu
# Zadání 2026-12-14: GitHub mezi 5. a 9. 12. nespustil žádný plánovaný běh a nikdo o tom nevěděl. Plánovaná úloha
# v claude.ai (běží mimo plánovač GitHubu) proto každý běh pošle historii scrape.yml (`gh api`) do scrape_outage().
SCRAPE_CRON = "17 5 * * 1,3,5"  # UTC; musí sedět s cron ve scrape.yml (hlídá test)
SCRAPE_WORKFLOW_URL = "https://github.com/michaltomandigital-ux/job-scraper/actions/workflows/scrape.yml"
OUTAGE_GRACE = timedelta(hours=26)  # GitHub plánované běhy zpožďuje až o ~24 h; dřív by hlídač plašil zbytečně
SCRAPE_EVENTS = {"schedule", "workflow_dispatch", "pull_request"}  # spouštěče scrape.yml
CZ_DAYS = ["Po", "Út", "St", "Čt", "Pá", "So", "Ne"]


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def last_due_slot(now: datetime, cron: str = SCRAPE_CRON, grace: timedelta = OUTAGE_GRACE) -> datetime:
    """Poslední plánovaný termín scrapingu, u kterého už uplynula tolerance (termín + grace <= now)."""
    minute, hour, _, _, dows = cron.split()
    days = {int(d) % 7 for d in dows.split(",")}  # cron: 0/7 = neděle, 1 = pondělí
    for back in range(15):
        d = (now - timedelta(days=back)).date()
        slot = datetime(d.year, d.month, d.day, int(hour), int(minute), tzinfo=timezone.utc)
        if d.isoweekday() % 7 in days and slot + grace <= now:
            return slot
    raise ValueError(f"cron bez termínu: {cron}")


def scrape_outage(runs: list[dict], now: datetime | None = None) -> dict:
    """Výpadek = od posledního termínu (Po/St/Pá) do uplynutí tolerance nezačal žádný běh scrape.yml.
    `runs` = workflow_runs z GitHub API. Nepočítají se přeskočené (merge PR bez štítku), zrušené a záznamy „push“:
    scrape.yml push nemá, takový záznam je jen chyba souboru workflowu bez jediného jobu (5.–9. 12.)."""
    now = now or datetime.now(timezone.utc)
    slot = last_due_slot(now)
    real = sorted((_utc(r["created_at"]) for r in runs if r.get("event") in SCRAPE_EVENTS
                   and r.get("conclusion") not in ("skipped", "cancelled", "startup_failure")), reverse=True)
    last = real[0] if real else None
    out = {"vypadek": not (last and last >= slot), "termin": slot.isoformat(),
           "posledni_beh": last.isoformat() if last else None, "zprava": ""}
    if out["vypadek"]:
        kdy = f"{CZ_DAYS[slot.weekday()]} {slot.day}. {slot.month}."
        posl = f"{CZ_DAYS[last.weekday()]} {last.day}. {last.month}." if last else "žádný v historii"
        out["zprava"] = (f"Výpadek: plánovaný scraping za {kdy} neproběhl ani do {OUTAGE_GRACE.days * 24 + OUTAGE_GRACE.seconds // 3600} h "
                         f"(GitHub ho nespustil). Poslední běh: {posl.rstrip('.')}. Ruční spuštění: {SCRAPE_WORKFLOW_URL} → Run workflow.")
    return out


# ---------------------------------------------------------------- Telegram
def telegram_configured() -> bool:
    load_dotenv()
    return bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))


def telegram_send(text: str) -> None:
    """Pošle zprávu (dělí na kusy do 4000 znaků) do TELEGRAM_CHAT_ID."""
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > 3999:  # jeden dlouhý řádek: jinak prázdný kus nebo kus přes limit Telegramu (4096)
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:3999] + "\n")
            line = line[3999:]
        if cur and len(cur) + len(line) + 1 > 4000:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        chunks.append(cur)
    with httpx.Client(timeout=30) as c:
        for ch in chunks:
            r = _send(c, "POST", f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": ch, "disable_web_page_preview": True,
                            "parse_mode": "HTML"})
            if r.status_code != 200:  # bez raise_for_status: jeho zpráva by obsahovala token v URL
                try:
                    why = r.json().get("description", "")
                except ValueError:
                    why = ""
                raise RuntimeError(f"Telegram sendMessage selhal ({r.status_code}): {why}")


def summary(res: dict, dry_run: bool = False) -> str:
    """Prostý text shrnutí běhu (CLI, MCP, Telegram). Pro Telegram escapovat (notify_done)."""
    g = lambda k: res.get(k, 0)
    verb = "by se uložilo" if dry_run else "uloženo"
    portals = "; ".join(f"{n}: {s}" for n, s in res["portals"].items())
    first = f" (první: {res['first_write_error']})" if res.get("first_write_error") else ""
    exc = res.get("excluded") or {}
    why = ", ".join(f"{REASON_LABELS.get(k, k)} {v}" for k, v in sorted(exc.items(), key=lambda kv: -kv[1]))
    out = (f"Nových nabídek ({verb}): {len(res['new'])}, už existuje: {res['skipped_existing']}, "
           f"vyřazeno: {sum(exc.values())}" + (f" ({why})" if why else "") + f", "
           f"ručně ověřit (detail neověřen): {g('manual_check')}, "
           f"duplicit {'k archivaci' if dry_run else 'archivováno'}: {g('duplicates_archived')}, "
           f"chyby zápisu: {g('write_errors')}{first}")
    if g("from_detail"):
        out += f"\nZ nových nalezeno z detailu (bez shody v názvu): {g('from_detail')}"
    if g("skipped_rejected"):
        out += f"\nPřeskočeno (nedávno vyřazeno): {g('skipped_rejected')}"
    if res.get("missing_columns"):
        out += f"\nV Notionu chybí sloupce (nezapsáno): {', '.join(res['missing_columns'])}"
    return out + f"\nPortály: {portals}"


def notify_done(res: dict) -> None:
    """Oznámení o dokončení scrapingu do Telegramu (posílá se i při 0 nových)."""
    telegram_send("<b>Scraping dokončen</b>\n" + html.escape(summary(res), quote=False))


# ---------------------------------------------------------------- hlavní běh
def _key(title: str, company: str, place: str) -> tuple:
    """Klíč duplicity. Portál v něm schválně NENÍ: stejná pozice na dvou portálech je jeden řádek."""
    # pomlčka s mezerami i bez („Hradec Králové – Věkoše“ / „Hradec Králové-Věkoše“, jobs.cz 12/2026) = stejné místo
    return tuple(" ".join(re.sub(r"\s*[-–—]\s*", "-", s).split()).lower() for s in (title, company, place))


def _dedupable(key: tuple) -> bool:
    """Klíč bez firmy i místa nic neodlišuje (rozbitý selektor) -> podle něj se nededuplikuje."""
    return bool(key[1] or key[2])


def _supersedes(old: dict | None, j: Job) -> bool:
    """True, když inzerát j je novější verze pozice z řádku `old` (stav „Nový“, zapsaný před datem zveřejnění j).
    Datum se porovnává, aby se stejná pozice na dvou portálech nepřepisovala při každém běhu dokola."""
    return bool(old and old["status"] == STATUS_NEW and j.posted and old["created"][:10] < j.posted.isoformat())


def split_duplicates(rows: list[dict]) -> tuple[dict, list[str]]:
    """Řádky -> ({klíč: ponechaný řádek}, [ID duplicit k archivaci]). Nejnovější zůstává, starší se archivují."""
    keep, dups = {}, []
    # řádky s jiným stavem než "Nový" (uživatel s nimi pracoval) se nikdy nearchivují a mají přednost
    newest_first = sorted(rows, key=lambda r: r["created"], reverse=True)
    for row in sorted(newest_first, key=lambda r: r["status"] == STATUS_NEW):  # stabilní: rozpracované první, uvnitř nejnovější
        if not _dedupable(row["key"]):
            continue
        if row["key"] in keep:
            if row["status"] == STATUS_NEW:
                dups.append(row["id"])
        else:
            keep[row["key"]] = row
    return keep, dups


@contextmanager
def _run_lock():
    """Zámek proti dvěma souběžným ostrým během (CLI + bot): jinak by oba zapsali stejnou nabídku."""
    try:
        if time.time() - LOCK_FILE.stat().st_mtime > LOCK_MAX_AGE:
            LOCK_FILE.unlink()  # zámek po spadlém běhu
    except FileNotFoundError:
        pass
    try:
        os.close(os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        raise SystemExit("Jiný běh už probíhá (soubor .run.lock), zkus to za chvíli")
    try:
        yield
    finally:
        LOCK_FILE.unlink(missing_ok=True)


def run(keywords: list[str] | None, dry_run: bool = False, jobs: list[Job] | None = None) -> dict:
    """Vrací {'new': [Job], 'skipped_existing': int, 'excluded': {důvod: počet}, 'portals': {name: stav}, ...}.

    Ostrý běh drží zámek. Bez klíčových slov se hledá podle profese.json (whitelist oborů, signály z detailu);
    se zadanými slovy se hledá jen podle nich a whitelist se neuplatní (blacklist, lokalita a tvrdá pravidla platí vždy).
    `jobs` = nabídky z newsletteru: portály se neprohledávají, rozhoduje se podle profese.json stejně jako u scrapingu."""
    if dry_run:  # jen čtení, zámek netřeba
        return _run(keywords, dry_run, jobs)
    with _run_lock():
        return _run(keywords, dry_run, jobs)


def _run(keywords: list[str] | None, dry_run: bool, jobs: list[Job] | None = None) -> dict:
    load_dotenv()
    token, db_id = os.getenv("NOTION_TOKEN"), os.getenv("NOTION_DATABASE_ID")
    if not token or not db_id:
        raise SystemExit("Chybí NOTION_TOKEN nebo NOTION_DATABASE_ID v .env")
    notion = Notion(token, db_id)  # kontrola schématu i ve --dry-run (jen čtení)
    try:
        return _process(notion, keywords, dry_run, jobs)
    finally:
        notion.close()


def _process(notion: Notion, keywords: list[str] | None, dry_run: bool, jobs: list[Job] | None = None) -> dict:
    profiles = None if keywords and jobs is None else load_profiles()
    keywords = keywords or search_keywords(profiles)
    blacklist = load_blacklist()
    result = {"new": [], "skipped_existing": 0, "skipped_rejected": 0, "excluded": {}, "from_detail": 0,
              "manual_check": 0, "write_errors": 0, "first_write_error": "",
              "missing_columns": [c for c in OPTIONAL_COLS if c not in getattr(notion, "optional", OPTIONAL_COLS)]
              + ([] if getattr(notion, "has_note", True) else [COL_NOTE]),  # bez něj se štítek „ručně ověřit“ ztratí
              "portals": {}}
    candidates: dict[str, Job] = {}
    robots_cache: dict = {}
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as client:
        if jobs is not None:  # newsletter: sledovací odkazy -> čisté URL detailu, portály se neprohledávají
            bad = 0
            for j in jobs:
                url = resolve_offer_url(client, j.url)
                if url:
                    j.url, j.portal = url, INPUT_HOSTS[urlparse(url).hostname]
                    candidates[url] = j
                else:
                    bad += 1
            # žádný použitelný odkaz = portál změnil sledovací odkazy; stav nesmí začínat „ok“, jinak by se nehlásil
            result["portals"]["newsletter"] = (f"error (žádný z {bad} odkazů nešel převést na inzerát)" if bad and not candidates
                                               else f"ok ({len(candidates)})" + (f", {bad} odkazů nepoužitelných" if bad else ""))
        for name in PORTALS if jobs is None else ():
            state, info, _ = check_portal(client, name)  # nejdřív kontrola, rozbitý portál se neprochází
            if state not in ("ok", "degraded"):
                result["portals"][name] = f"{state} (kontrola: {info})"
                continue
            try:
                jobs, failed = search_portal(client, name, keywords)
                q_state, q_info = quality(jobs)  # stejné měřítko jako kontrola, ale nad všemi dotazy a městy
                if "degraded" in (state, q_state):  # karty se čtou, ale část polí chybí: scrapuje se a hlásí
                    why = q_info if q_state == "degraded" else info
                    result["portals"][name] = f"degraded ({why}), {len(jobs)} nabídek"
                    candidates.update({j.url: j for j in jobs})
                    continue
                result["portals"][name] = f"ok ({len(jobs)})" + (f", {failed} dotazů selhalo" if failed else "")
                candidates.update({j.url: j for j in jobs})
            except RobotsDisallowed:
                result["portals"][name] = "robots_disallowed"
            except LayoutChanged:
                result["portals"][name] = "layout_changed"
            except Exception as e:  # jedna chyba portálu nesmí shodit ostatní
                result["portals"][name] = f"error: {type(e).__name__}: {e}"

    # 1) existující řádky: duplicity (stejný název+firma+místo, na portálu nezáleží) se archivují, nejnovější zůstává
    rows = notion.load_rows()
    keep, dups = split_duplicates(rows)
    result["duplicates_archived"] = 0
    for page_id in dups:
        if not dry_run:
            try:
                notion.archive(page_id)
            except httpx.HTTPError:  # výpadek Notionu u jedné duplicity nesmí zahodit celý běh
                result["write_errors"] += 1
                continue
        result["duplicates_archived"] += 1
    existing_urls = {canonical_url(row["url"]) for row in rows}

    # 2) nové kandidáty: o každém rozhoduje jediná funkce decide() (detail se stahuje jen když je potřeba)
    # --dry-run vyhodnotí vše znovu (ladění pravidel); ostrý běh přeskočí nedávno vyřazené (nestahuje detail znovu)
    recent_rejects = set() if dry_run else load_recent_rejects()
    reject_rows: list[list[str]] = []
    detail_stats: dict[str, list[int]] = {}  # portál -> [stažení detailu, nedostupných]
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as client:
        for j in candidates.values():
            key = _key(j.title, j.company, j.place)
            old = keep.get(key)  # řádek z Notionu; None = pozice se zapsala už v tomto běhu
            if canonical_url(j.url) in existing_urls or (_dedupable(key) and key in keep and not _supersedes(old, j)):
                result["skipped_existing"] += 1
                continue
            if canonical_url(j.url) in recent_rejects:
                result["skipped_rejected"] += 1
                continue
            d = decide(j, lambda: _fetch_counted(client, j, robots_cache, detail_stats), profiles, blacklist)
            if not d.keep:
                result["excluded"][d.reason] = result["excluded"].get(d.reason, 0) + 1
                if d.reason not in TRANSIENT_REASONS:
                    reject_rows.append([date.today().isoformat(), j.portal, j.url, j.title, j.company, j.place,
                                        REASON_LABELS.get(d.reason, d.reason), d.note])
                continue
            note = ""
            if d.reason == "detail_neovereno":  # detail nešlo ověřit -> nabídka se uloží se štítkem a počítá se
                note = MANUAL_LABEL
                result["manual_check"] += 1
            j.category, j.source = d.category, d.source
            if not dry_run:
                try:
                    notion.create(j, note)
                except httpx.HTTPError as e:  # už zapsané nabídky se musí dostat do výsledku
                    result["write_errors"] += 1
                    # jen stavový kód / typ chyby, ne text (URL)
                    result["first_write_error"] = result["first_write_error"] or (
                        str(e.response.status_code) if isinstance(e, httpx.HTTPStatusError) else type(e).__name__)
                    continue
            if _supersedes(old, j) and _dedupable(key):  # novější inzerát zapsán -> starší řádek pryč (až po úspěšném zápisu)
                try:
                    if not dry_run:
                        notion.archive(old["id"])
                    result["duplicates_archived"] += 1
                except httpx.HTTPError:
                    result["write_errors"] += 1
            if d.source == "detail":
                result["from_detail"] += 1
            keep[key] = None  # stejná pozice se v tomto běhu nezapíše dvakrát
            result["new"].append(j)
    # většina detailů nedostupná = odkazy z výpisu vedou do prázdna (12/2026: jobs.cz /nabidka/<uuid>/ = 404); jinak by
    # se nabídky jen tiše ukládaly se štítkem „ručně ověřit“. Stav url_broken spustí návrh opravy.
    for name, (n, failed) in detail_stats.items():
        if n >= DETAIL_ALERT_MIN and failed * 2 > n and not result["portals"].get(name, "").startswith("url_broken"):
            result["portals"][name] = f"url_broken (detail nešel stáhnout u {failed} z {n} nabídek)"
    if reject_rows or dry_run:
        write_reject_log(reject_rows, dry_run)
    return result
