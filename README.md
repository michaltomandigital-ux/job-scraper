# job-scraper

Osobní nástroj, který automaticky hledá pracovní nabídky na **jobs.cz** a **jenprace.cz**, vyhodnotí je podle mých pravidel a vhodné uloží do databáze v **Notionu**. Shrnutí každého běhu pošle na **Telegram**.

Projekt jsem postavil s pomocí AI (**Claude Code**): zadával jsem požadavky a pravidla, kontroloval výstupy, testoval na skutečných datech a postupně ladil logiku rozhodování.

## Co skript dělá

1. **Hledá** na portálech podle seznamu oborů a dotazů v `profese.json` (nebo podle zadaných slov) ve vybraných lokalitách, nanejvýš 14 dní staré nabídky.
2. **Rozhoduje** o každé nové nabídce v jediné funkci `core.decide()`:
   - lokalita (výjimka: home office na úrovni kraje / ČR),
   - blacklist výrazů v názvu (`blacklist.txt`),
   - tvrdá vyřazení: řidičák jako požadavek, VZV, noční směny, nepřetržitý a třísměnný provoz,
   - shoda s obory v názvu, případně pravidla podle textu detailu (např. provize, práce na IČO),
   - každé vyřazení má důvod a zapíše se do auditního logu.
3. **Ukládá** vhodné nabídky do Notionu (kategorie, datum zveřejnění, stav „Nový“) a hlídá duplicity – stejná pozice na dvou portálech je jeden řádek, novější inzerát nahradí starší.
4. **Oznamuje** výsledek běhu (počty nových, vyřazených a podle důvodu) na Telegram.

## Etika a bezpečnost

- Skript jen čte: **nikdy neodpovídá na inzeráty** ani nekontaktuje zaměstnavatele.
- Respektuje `robots.txt` portálů, mezi požadavky dělá pauzu 2 s a posílá poctivý User-Agent.
- Odesílat data smí jen na API Notionu a Telegramu (hlídáno v kódu i testem).
- Tokeny jsou jen v `.env` / GitHub Secrets, nikdy v repozitáři.

## Spouštění

```bash
pip install -r requirements.txt
cp .env.example .env            # doplnit NOTION_TOKEN, NOTION_DATABASE_ID, TELEGRAM_*
python scrape.py --dry-run      # zkušební běh, nic nezapisuje
python scrape.py --notify       # ostrý běh: zápis do Notionu + shrnutí na Telegram
python scrape.py "zákaznická podpora" --dry-run   # hledání jen zadaných slov
```

Další způsoby spuštění:
- **GitHub Actions** (`.github/workflows/scrape.yml`) – automaticky po, st, pá ráno (GitHub běh často zpozdí), ručně přes „Run workflow“.
- **Kontrola portálů** (`healthcheck.py`, `.github/workflows/healthcheck.yml`) – denně jeden dotaz z každého oboru ve všech městech (jako ostrý běh, jen 1. stránka, bez Notionu). Problém serveru = varování do Telegramu; změna webu = varování a Claude Code navrhne opravu parseru jako pull request ke schválení. Po merge se spustí ostrý scraping.
- **Telegram bot** (`telegram_bot.py`) – příkaz `/hledej <slova>`.
- **MCP server** (`mcp_server.py`) – nástroj `run_scrape` pro AI asistenty (např. Claude).
- **Plánovaná úloha v claude.ai** (`ULOHA.md`) – 2× denně (12 a 21 h) čte z Gmailu nové newslettery (nabídky proženou stejným filtrem a zapíšou do Notionu) a reakce na inzeráty; podle četnosti reakcí sama přidává a vypíná obory v `profese.json` (změny dat jen jako pull request ke schválení po testech a dry-runu, jedna zpráva do Telegramu). Historie reakcí je v `reakce.json` jen jako čísla (datum, typ, obor).

## Struktura

| Soubor | Účel |
|---|---|
| `core.py` | veškerá logika: parsery portálů, robots.txt, `decide()`, Notion, Telegram |
| `profese.json` | obory: dotazy, shoda v názvu, pravidla podle detailu |
| `blacklist.txt` | výrazy v názvu pozice, které se vždy vyřadí |
| `scrape.py` | příkazová řádka |
| `ULOHA.md` | prompt plánované úlohy (newslettery, ladění oborů) |
| `reakce.json` | anonymní historie reakcí pro ladění oborů |
| `test_core.py` | offline testy (`pytest`) nad uloženými stránkami portálů |
