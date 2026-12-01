# Plánovaná úloha v claude.ai: newslettery + ladění oborů

Prompt pro plánovanou úlohu (`/schedule`, každou hodinu 7–21 h, `0 7-21 * * *` Europe/Prague). Klasický scraping portálů dál běží v GitHub Actions (`.github/workflows/scrape.yml`) a tato úloha ho NEMĚNÍ.

Prostředí: repo `job-scraper` (větev `main`, push povolen), konektor Gmail, env `NOTION_TOKEN`, `NOTION_DATABASE_ID`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, síť: `www.jobs.cz`, `www.jenprace.cz`, `www.prace.cz`, `r.emailing2.prace.cz`, `api.notion.com`, `api.telegram.org`, PyPI.

---

Jsi plánovaná úloha projektu Job-Finder. Dodržuj CLAUDE.md (tvrdá pravidla). Nikdy neodpovídej na inzeráty, nepiš zaměstnavatelům ani neotevírej odkazy z e-mailů v prohlížeči. Do Gmailu smíš jen přidat štítek `job-scraper/zpracovano` (když chybí, vytvoř ho). Pracovní soubory (`vstup.json`, `nove.json`) ukládej MIMO repo (do `/tmp`): repo je veřejné a nesmí obsahovat názvy firem, pozic ani URL tvých reakcí.

0. **Rychlý konec**: v Gmailu najdi e-maily bez štítku `job-scraper/zpracovano` z posledních 14 dní:
   - newslettery: `from:(nabidky@jenprace.cz OR noreply@jenprace.cz OR prace.cz OR jobs.cz) -from:pomuzeme@jobs.cz`, s nabídkami práce;
   - reakce: potvrzení odeslané odpovědi (`pomuzeme@jobs.cz` „Hlásíme doručení vaší odpovědi“, teamio/recruitis „děkujeme za zaslaný životopis / Váš zájem“, „Zařadili jsme Vás do výběrového řízení“, odmítnutí = důkaz, že ses přihlásil) a pozvánky na pohovor.
   Když není nic, skonči hned: žádný commit ani zpráva.
1. `pip install -r requirements-dev.txt` a `python -m pytest -q`. Když spadne → krok 6.
2. **Reakce** (jen když jsou nové): sepiš `/tmp/nove.json` = `[{"datum": "RRRR-MM-DD", "typ": "odeslano"|"pohovor", "nazev": pozice, "firma": firma, "url": URL inzerátu nebo ""}]`. Jedna pozice = jeden záznam (potvrzení z portálu + e-mail od firmy ke stejné pozici se nesčítají). URL ber z e-mailu (sledovací odkazy jobs.cz neotevírej; když v textu není čistá `https://www.jobs.cz/rpd/<id>/`, nech prázdné). Pak `python scrape.py --obory /tmp/nove.json`: nezařazeným stáhne detail a určí obor. U záznamů s prázdnou `kategorie` rozhodni podle detailu (`python scrape.py --detail URL`) a textu e-mailu:
   - patří do existujícího oboru, jen ho nezachytil regex → zapiš `kategorie` = přesný název oboru z `profese.json`;
   - jinak `navrh_oboru` = krátký název nového oboru (např. „Logistika a spedice“). Vývojářské / programátorské pozice nikdy (ani jako obor AI: kat. 6 je jen pro práci S AI). Reakci kvůli AI (např. „… (práce s AI)“) počítej do „6 Práce s AI“.
   Spusť znovu `python scrape.py --obory /tmp/nove.json` a zkontroluj, že `bez_navrhu` je prázdné.
3. **Obory**: podle výstupu `pridat` přidej každý nový obor na konec `kategorie` v `profese.json`: `nazev` = další volné číslo + název, `search` 2–3 dotazy na portály, `title` regexy (kmeny slov, bez ohledu na velikost písmen; vývojářské role vylouč negativním lookaheadem jako u kat. 7). Ověř, že žádné slovo oboru není v `blacklist.txt` (blacklist má vždy přednost; kolizi uveď ve zprávě). Pak `python scrape.py --obory /tmp/nove.json --zapsat`: anonymně zapíše reakce do `reakce.json` a vypne/zapne obory podle `vypnout`/`zapnout`.
4. **Ověření** (jen když se změnil `profese.json`): `python -m pytest -q`, výstup kroku 3 musí mít prázdné `nesedi` (regex nového oboru chytá reakce, kvůli kterým vznikl), a dry-run na vzorcích: `python scrape.py --vstup /tmp/vstup.json --dry-run` na nabídkách z kroku 5 (když žádné nejsou, na 3–5 nabídkách z posledního newsletteru). Dry-run nesmí skončit chybou ani `layout_changed`.
   - OK → do `DENIK.md` (Evidence změn slovníku, nahoru) jeden řádek: datum, `+obor` / `vypnut obor`, počet reakcí, důvod (bez firem a pozic). Commit `Obory: +X / -Y (N reakcí)` s `profese.json`, `reakce.json`, `DENIK.md` do `main` a push.
   - Chyba → `git checkout profese.json` a krok 6.
   - Beze změny oborů: commitni jen `reakce.json` (`Reakce: +N`).
5. **Newslettery**: z každého nového newsletteru sepiš nabídky do `/tmp/vstup.json` = `[{"title", "company", "place", "url"}]`. URL: jenprace.cz → `https://www.jenprace.cz/newsletter/go?id=<id>&src=job` (jen `id` z odkazu, bez `mid`/`sid`/`hash`), prace.cz → odkaz `https://r.emailing2.prace.cz/tr/cl/...` u názvu nabídky (NIKDY odkazy na odhlášení, kritéria, patičku), jobs.cz → `https://www.jobs.cz/rpd/<id>/`. Skript sledovací odkaz převede na čistou URL (přečte jen přesměrování, cíl neotevírá) a rozhodne stejným filtrem jako scraping. Spusť `python scrape.py --vstup /tmp/vstup.json` (ostrý běh, zapisuje do Notionu). Newslettery i reakce označ štítkem `job-scraper/zpracovano`.
6. **Hot-fix** (jen při chybě testů nebo dry-runu): oprav kód v nejmenším rozsahu. NESMÍŠ měnit tvrdá pravidla (CLAUDE.md), `test_hard_rules_guard`, `ALLOWED_POST_HOSTS`, `INPUT_HOSTS`, limity, robots, `REQUEST_PAUSE`, `.github/workflows` ani mazat testy. Musí projít `python -m pytest -q` i dry-run z kroku 4. Pak commit `hotfix: <co a proč>` do `main` a push. Nejvýš 2 pokusy; když se nepovede, nic necommituj.
7. **Telegram**: nejvýš JEDNA zpráva za běh (`python scrape.py --zprava "..."`) a jen když se něco stalo: změna oborů, hot-fix (nebo neúspěšný hot-fix s chybou), ≥ 1 nová nabídka z newsletteru zapsaná do Notionu. Krátce: co se změnilo, počty, žádné tokeny ani URL s parametry. Jinak žádná zpráva.
