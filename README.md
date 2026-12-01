# job-scraper

Osobní nástroj, který za mě hledá práci. Prochází **jobs.cz** a **jenprace.cz** a čte pracovní **newslettery z Gmailu**. Každou nabídku vyhodnotí podle mých pravidel a vhodné uloží do databáze v **Notionu**. Z toho, na co reaguji a co vyřazuji, se sám učí, co hledat a co ne. Když se něco rozbije, dá vědět na **Telegram** a pokusí se to opravit sám.

Projekt jsem postavil s pomocí AI (**Claude Code**). Zadával jsem požadavky a pravidla, kontroloval výstupy, testoval na skutečných datech a postupně ladil logiku rozhodování.

## Jak to funguje

```mermaid
flowchart LR
    P[jobs.cz, jenprace.cz] -->|scraping po, st, pá| D{core.decide}
    G[Newslettery v Gmailu] -->|úloha v claude.ai 2× denně| D
    D -->|vhodná| N[(Notion: stav Nový)]
    D -->|vyřazená + důvod| L[log vyřazených]
    N -->|já: Poslán / Pohovor / Vyřazeno| U[učení]
    R[Reakce v Gmailu] --> U
    U -->|obory, synonyma| PJ[profese.json]
    U -->|naučené fráze| BL[blacklist.txt]
    PJ --> D
    BL --> D
```

### 1. Zdroje nabídek
- **Portály:** GitHub Actions 3× týdně prohledá jobs.cz a jenprace.cz podle dotazů z `profese.json` ve vybraných lokalitách (Hradec Králové, Pardubice, Rychnov nad Kněžnou, Kostelec nad Orlicí a okolí). Bere nabídky nejvýš 14 dní staré.
- **Newslettery:** plánovaná úloha v claude.ai (`ULOHA.md`) 2× denně přečte nové newslettery z Gmailu (jenprace.cz, prace.cz, jobs.cz). Nabídky pošle stejnou cestou jako scraping (`scrape.py --vstup`). Ze sledovacích odkazů čte jen adresu přesměrování, cíl neotevírá a osobní tokeny z URL zahodí.

### 2. Rozhodnutí: jediná funkce `core.decide()`
Každou nabídku posoudí v tomto pořadí:
1. **lokalita** (výjimka: home office na úrovni kraje nebo ČR),
2. **blacklist** výrazů v názvu (`blacklist.txt`), ten má vždy přednost,
3. **tvrdá pravidla**, která se nikdy nemění: řidičák jako požadavek, VZV, noční směny, nepřetržitý a třísměnný provoz,
4. **obor** podle názvu (`profese.json`, 9 oborů, pořadí = priorita). Název se předtím normalizuje („Asistent/ka“ → „asistent“),
5. **pravidla podle detailu inzerátu**, např. práce na IČO nebo provize u prodeje.

Každé vyřazení má důvod a zapíše se do logu. Když detail nejde stáhnout, nabídka s oborem v názvu se uloží se štítkem „ručně ověřit“.

### 3. Uložení
Vhodné nabídky jdou do Notionu (kategorie, skóre, stav „Nový“). Skript hlídá duplicity: stejná pozice na dvou portálech nebo s jinak zapsaným místem je jeden řádek a novější inzerát nahradí starší. Řádků, se kterými už pracuji, se nikdy nedotkne.

### 4. Učení
Plánovaná úloha se při každém běhu učí ze dvou zdrojů:
- **Obory** se učí z mých reakcí v Gmailu (odeslané odpovědi a pozvánky na pohovor). Obor reakce se určí podle detailu inzerátu.
  - Nový obor přibude při aspoň 2 reakcích za 60 dní.
  - Obor bez reakce za 90 dní se vypne. Když na něj zase zareaguji, vrátí se.
  - Když reakce do oboru patří, ale regex ji nezachytil, doplní se synonymum.
- **Blacklist** se učí z Notionu (stav „Vyřazeno“).
  - Fráze, které opakovaně vyřazuji a nikdy se neobjevily v nabídce, na kterou jsem reagoval, přibudou do naučené sekce `blacklist.txt`.
  - Ruční položky blacklistu a tvrdá pravidla se automaticky nemění.

Každou změnu nejdřív ověří testy a zkušební běh na vzorcích. Teprve pak se commitne a přijde zpráva na Telegram.

### 5. Hlídání a samooprava
| Problém | Co se stane |
|---|---|
| Portál změní web | Denní kontrola (`healthcheck.py`) to pozná. Claude Code opraví parser, a když projdou testy a nový parser stránku přečte, oprava se sama mergne a pustí se scraping. |
| Scraping spadne na chybě v kódu | Claude Code podle logu najde příčinu, opraví ji a přidá test. Oprava se mergne a scraping se zopakuje. |
| Chyba v plánované úloze | Úloha opraví kód sama (hot-fix, nejvýš 2 pokusy). |
| Chyba prostředí (síť, token, přístup) | Jen zpráva i s návodem. Kód takovou chybu obcházet nesmí. |

Při každé chybě přijde zpráva na Telegram. Běh spuštěný po automatické opravě už další opravu nespouští, aby nevznikla smyčka.

## Etika, bezpečnost a soukromí
- Skript jen čte: **nikdy neodpovídá na inzeráty** ani nekontaktuje zaměstnavatele.
- Respektuje `robots.txt` portálů, mezi požadavky dělá pauzu 2 s a posílá poctivý User-Agent.
- Odesílat data smí jen na API Notionu a Telegramu. Hlídá to kód i test. Tvrdá pravidla a limity hlídá test `test_hard_rules_guard`, který automatické opravy nesmí změnit.
- Tokeny jsou jen v `.env`, v GitHub Secrets a v prostředí claude.ai, nikdy v repozitáři.
- Repozitář je veřejný, proto historie reakcí (`reakce.json`) obsahuje jen čísla: datum, typ a obor. Firmy, pozice ani odkazy na moje přihlášky se do repa nedostanou.

## Spouštění

```bash
pip install -r requirements.txt
cp .env.example .env            # doplnit NOTION_TOKEN, NOTION_DATABASE_ID, TELEGRAM_*
python scrape.py --dry-run      # zkušební běh, nic nezapisuje
python scrape.py --notify       # ostrý běh: zápis do Notionu + shrnutí na Telegram
python scrape.py "zákaznická podpora" --dry-run   # hledání jen zadaných slov
python -m pytest -q             # offline testy (requirements-dev.txt)
```

Příkazy pro plánovanou úlohu: `--vstup SOUBOR` (nabídky z newsletteru), `--detail URL`, `--obory [SOUBOR] [--zapsat]`, `--blacklist [SOUBOR] [--zapsat]`, `--zprava TEXT`.

Další způsoby spuštění:
- **GitHub Actions:** `scrape.yml` (scraping po, st, pá ráno, ručně přes „Run workflow“) a `healthcheck.yml` (denní kontrola portálů a oprava parseru).
- **Plánovaná úloha v claude.ai:** postup je v `ULOHA.md`. Potřebuje konektor Gmail, proměnné prostředí a povolenou síť na portály.
- **Telegram bot** (`telegram_bot.py`): příkaz `/hledej <slova>`.
- **MCP server** (`mcp_server.py`): nástroj `run_scrape` pro AI asistenty.

## Struktura

| Soubor | Účel |
|---|---|
| `core.py` | veškerá logika: parsery portálů, robots.txt, `decide()`, newslettery, učení oborů a blacklistu, Notion, Telegram |
| `profese.json` | obory: dotazy, shoda v názvu, pravidla podle detailu (mění i učení) |
| `blacklist.txt` | výrazy v názvu, které se vždy vyřadí (ruční část + naučená sekce) |
| `reakce.json` | anonymní historie reakcí pro učení oborů |
| `scrape.py` | příkazová řádka |
| `healthcheck.py` | denní kontrola portálů |
| `ULOHA.md` | postup plánované úlohy v claude.ai |
| `.github/workflows/` | `scrape.yml`, `healthcheck.yml` |
| `.github/oprava-portalu.md`, `.github/oprava-padu.md` | zadání pro Claude Code při opravě parseru a pádu |
| `telegram_bot.py`, `mcp_server.py` | další rozhraní ke scrapingu |
| `test_core.py`, `tests/fixtures/` | offline testy nad uloženými stránkami portálů |
| `DENIK.md` | historie běhů a evidence změn pravidel |
