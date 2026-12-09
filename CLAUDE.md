# Job-Finder

Minimální Python scraper pracovních nabídek. Cíl je JEDNODUCHOST: žádné zbytečné vrstvy, žádný registr pluginů, žádný konfigurační framework. Jediná konfigurace jsou dva datové soubory (`profese.json`, `blacklist.txt`), stav na disku je `logs/` (audit a skip-list vyřazených), zámek `.run.lock` a anonymní historie reakcí `reakce.json` (jen datum, typ, obor; repo je VEŘEJNÉ, firmy, pozice ani URL reakcí do něj nikdy nepatří). Nepřidávej funkce, které uživatel nezadal.

Stav, historie běhů, evidence změn slovníku a technické detaily portálů jsou v `DENIK.md` (historie, ne pravidla). Co platí, říká sekce Rozhodnutí uživatele níže.

## Rozhodnutí uživatele (JEDINÝ zdroj pravdy o chování)
Platí pro všechny, kdo na projektu pracují: chat v claude.ai, Claude Code CLI na PC, plánovanou úlohu (`ULOHA.md`) i automatické opravy v GitHub Actions.
- Na začátku práce `git pull` (v Claude Code CLI to dělá hook v `.claude/settings.json` sám), aby platil aktuální seznam.
- Změna chování (co scraper, úloha nebo workflow dělá; ne oprava chyby) = ve STEJNÉM commitu/PR přidej řádek sem: datum, rozhodnutí, co ruší. Bez řádku se chování nemění. Řádek přidej jen na výslovné rozhodnutí uživatele; zrušené rozhodnutí smaž (historie je v `DENIK.md` a gitu).
- Rozpor s čímkoli jiným (`DENIK.md`, `ULOHA.md`, zbytek tohoto souboru, paměť v claude.ai, starší konverzace) → platí tento seznam. Rozpor oprav ve stejném PR, a když nejde poznat, co uživatel chce, zeptej se.
- Plánovaná úloha ani automatické opravy tuto sekci ani `CLAUDE.md` nikdy nemění (Actions to hlídají seznamem povolených souborů); hlavní zákazy hlídá `test_decisions_guard`.

| Od | Rozhodnutí |
|---|---|
| 2026-11 | Scraping portálů jen jobs.cz a jenprace.cz, v GitHub Actions Po, St, Pá (`scrape.yml`). prace.cz se neprohledává (zakazuje scraping), jen jeho newslettery. |
| 2026-11-24 | O nabídce rozhoduje jen `decide()` podle `profese.json`; hledání podle detailu (`signaly`) vypnuto; řidičák „výhodou“ projde; okolí i Holice, Býšť. |
| 2026-11-24, 2026-12-04 | Blacklist jen ručně na pokyn nebo po potvrzení. Automatika smí jen posílat návrhy do Telegramu, nikdy nezapisuje (ruší naučenou sekci z 2026-12-01). |
| 2026-12-01 | Plánovaná úloha sama přidává a vypíná obory podle reakcí v Gmailu (pravidla v části Pravidla pro Claude). |
| 2026-12-10 | Plánovaná úloha sama doplňuje výrazy (synonyma) do `title` existujícího oboru, když do něj reakci zařadí ručně (postup v `ULOHA.md`, krok 2). Ruší omezení výjimky z 2026-12-01 jen na celé obory. |
| 2026-12-02 | Obory 1 (zákaznická podpora) a 2 (back office) se automaticky nevypínají nikdy. „Marketing a e-commerce“ zatím zůstává, posoudí se podle četnosti reakcí. |
| 2026-12-01, 2026-12-04 | Selhání portálu nebo pád = zpráva do Telegramu. Opravu navrhne Claude Code automaticky, ale VŽDY jen jako PR ke schválení, nikdy automatický merge (ruší automatický merge z 2026-12-01). Zpráva říká, co se stalo, co se změnilo, a má odkaz na PR. |
| 2026-12-04 | Jediný zdroj pravdy o chování je tato sekce; obě strany (chat i CLI) ji čtou a zapisují. |

## Tvrdá pravidla (nikdy neporušit)
- Skript JEN hledá, parsuje a ukládá. NIKDY neodesílá reakce na inzeráty, nekontaktuje zaměstnavatele, nevyplňuje formuláře.
- POST jen na `api.notion.com` a `api.telegram.org` (vše přes `core._send`, který hlídá hostitele; PATCH jen `api.notion.com`). Na domény portálů nikdy POST.
- Respektovat robots.txt portálu (stáhne se jednou před hledáním, kontroluje se KAŽDÉ URL). Zakázané URL se přeskočí; když je zakázáno vše → `robots_disallowed`. Nikdy neobcházet (ani jiným User-Agentem). Výjimka: sledovací odkaz newsletteru z e-mailu uživatele (`REDIRECT_LINKS`) se rozbalí bez robots (r.emailing2.prace.cz má `Disallow: /`); detail inzerátu robots hlídá dál.
- Pauza min. 2 s mezi požadavky na portál (`REQUEST_PAUSE`), poctivý User-Agent (jen ASCII).
- Sledovací odkazy z newsletterů (`REDIRECT_LINKS`) jen GET bez následování přesměrování (čte se hlavička Location); cíl se použije jen když je to detail inzerátu na `INPUT_HOSTS`, query (osobní tokeny) se zahodí. Odkazy na odhlášení/kritéria se nikdy neotevírají.
- Tvrdá pravidla hlídá `test_hard_rules_guard`; automatický hot-fix ho nesmí měnit.
- Žádná tajemství v kódu. `NOTION_TOKEN`, `NOTION_DATABASE_ID`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` jen v `.env` (v `.gitignore`). `.env.example` zůstává BEZ hodnot. Tokeny nikdy nevypisuj do chatu ani do chyb (neloguj URL Telegramu).
- Limity `MAX_POSTED_DAYS=14` a `MAX_PAGES=5` nezvyšovat.
- Nula výsledků při HTTP 200 na všech portálových dotazech = `layout_changed` (upozornit). Jedna chyba portálu nesmí shodit ostatní.

## Zadání (co scraper dělá)
- Portály: jobs.cz, jenprace.cz (scraping v GitHub Actions Po, St, Pá). Navíc nabídky z newsletterů v Gmailu (jenprace.cz, jenfirmy.cz, prace.cz, jobs.cz): plánovaná úloha v claude.ai podle `ULOHA.md` je sepíše do JSON (prace.cz: HTML e-mailu párovaný kódem, `--newsletter`; u newsletterových nabídek `decide()` navíc ověří, že detail odpovídá názvu) a `py scrape.py --vstup soubor.json` je pošle stejnou cestou (`decide`, deduplikace, Notion) jako scraping; portály se přitom neprohledávají. Lokality (`CITIES`, `PLACE_WORDS`): Hradec Králové, Pardubice, Rychnov nad Kněžnou, Kostelec nad Orlicí a obce kolem nich (od 24. 11. i Holice, Býšť). Výjimka: v NÁZVU „home office / práce z domova / remote“ projde místo jen na úrovni kraje nebo celé ČR (`HOME_OFFICE_RE`, `REGION_PLACE_RE`). Rozšíření okolí jen na zadání.
- Obory a profese: `profese.json`, 6 kategorií, pořadí = priorita (1 zákaznická podpora, 2 back office, 3 retail management, 4 prodej, 5 ostatní – sklad, montáž, 6 práce s AI). Každá má `search` (dotazy na portály), `title` (shoda v názvu), `signaly` (shoda v detailu u pozic bez shody v názvu; stačí `MIN_SIGNALS` různých; od 24. 11. VYPNUTO, seznamy leží v `signaly_vypnuto`, zapnutí = přejmenovat zpět na `signaly`, důvod viz DENIK.md) a volitelná `pravidla` (vyřadit pozici s daným názvem, když detail obsahuje výraz: fakturant při účetních pojmech, prodej a call centrum při provizi/IČO/odchozích hovorech). Změna oborů = úprava tohoto souboru, ne kódu.
- `py scrape.py` bez slov hledá podle `profese.json` (whitelist). Se zadanými slovy (`/hledej`, MCP) hledá jen je a whitelist se neuplatní; blacklist, lokalita a tvrdá pravidla platí vždy.
- Blacklist: `blacklist.txt`, výrazy v NÁZVU, vyřadí vždy a nic ho nepřebije (kuchař, recepční, řidič, finanční poradce, f2f…). Mění se JEN ručně na pokyn nebo po potvrzení uživatele (viz Pravidla pro Claude), nikdy automaticky (zadání 2026-11-24, znovu 2026-12-04). Plánovaná úloha (`core.learn_blacklist`, `--blacklist`) jen počítá NÁVRHY z Notionu: fráze se stavem „Vyřazeno“ (>= `BL_MIN_PHRASE`, slovo >= `BL_MIN_WORD`), které se nikdy neobjevily v chtěné nabídce, a pošle je do Telegramu ke schválení. Tvrdá pravidla se automaticky nemění nikdy.
- Tvrdá vyřazení (název i detail), jakákoli zmínka: řidičské oprávnění jako POŽADAVEK (od 24. 11. zmínka s „výhodou / vítán / není podmínkou“ v téže větě nebo pod nadpisem „Výhodou:“ projde), VZV, noční směny, nepřetržitý provoz (jen ve spojení s provozem/směnami, holé „Hotline 24/7“ či „nonstop poradna“ je benefit), třísměnný provoz. Zápor na stejném řádku („bez nočních“) ruší jen noc, nepřetržitý a třísměnný provoz. Dvousměnný provoz je v pořádku.
- O každé nové nabídce rozhoduje JEDINÁ funkce `core.decide(job, fetch, profiles, blacklist)` → `Decision(keep, reason, category, score, source, note)`. Žádné další filtry jinde (nová pravidla patří do ní). Detail (GET) se stahuje jen když je potřeba, nejvýš jednou. Když detail nejde stáhnout: shoda v názvu se uloží se štítkem „ručně ověřit“ (`MANUAL_LABEL`, sloupec Poznámka), bez shody se nabídka dočasně neuloží.
- Vyřazené se do Notionu neukládají. Každé vyřazení má důvod a zapíše se do `logs/vyrazene.csv` (ostrý běh přidává; je zároveň skip-list na `MAX_POSTED_DAYS`, aby se detail nestahoval znovu); `--dry-run` přepíše `logs/vyrazene_dryrun.csv` a skip-list nečte. Po změně pravidel smazat `logs/vyrazene.csv`.
- Notion: povinné sloupce Název pozice, Firma, Místo výkonu práce, Pracovní portál, URL pozice, Stav („Nový“ musí existovat). Volitelné (přidat ručně, jinak se nezapíšou; shrnutí upozorní): Poznámka (text), Kategorie (select), Skóre (number), Nalezeno z (select: název/detail).
- Duplicity: podle URL a podle (název, firma, místo; `core._key`, portál v klíči NENÍ, takže stejná pozice na dvou portálech je jeden řádek). Zůstává NEJNOVĚJŠÍ řádek, starší se archivuje (koš Notionu); novější inzerát téže pozice (`core._supersedes`) se zapíše a starší řádek „Nový“ se archivuje až po úspěšném zápisu. Řádky s jiným stavem než „Nový“ se nikdy nearchivují ani nepřepisují. Klíč bez firmy i místa se nededuplikuje.
- Ostrý běh drží zámek `.run.lock` (`core._run_lock`), souběžný ostrý běh se odmítne; `--dry-run` zámek nepotřebuje.
- Zpětný úklid už zapsaných řádků v Notionu filtr neprovádí; jednorázový úklid (archivace do koše) jen po výslovném potvrzení uživatele, nikdy hromadně.

## Pravidla pro Claude (úprava slovníku)
- Na výslovný pokyn „přidej X na blacklist“ přidej slovo do `blacklist.txt`: malými písmeny, kmen slova, jedna položka na řádek, bez duplicit (ověř grepem; když je slovo v `profese.json` jako název oboru, upozorni na rozpor místo přidání).
- Přidej řádek s příkladem názvu do `test_decide_title_rules_without_profiles` v `test_core.py`, pusť `py -m pytest -q -k decide` a zapiš řádek do evidence v `DENIK.md` (datum, slovo, důvod).
- Změny `profese.json` (nový obor, synonymum, signál, pravidlo) a regexů jen na výslovné zadání. VÝJIMKA (zadání uživatele 2026-12-01): plánovaná úloha (`ULOHA.md`) obory sama přidává a vypíná podle reakcí v Gmailu (`core.learn`, `obory_zmeny`: nový obor při ≥ 3 reakcích za 60 dní ve ≥ 2 různých týdnech; vypnutí oboru, když od jeho poslední reakce přišlo ≥ 30 reakcí do jiných oborů (počítá se v reakcích, ne ve dnech), obory 1 a 2 se automaticky nevypínají nikdy (zadání uživatele 2026-12-02); vypnuté leží v `kategorie_vypnuto` a vrací se po nové reakci) a od 2026-12-10 doplňuje synonyma do `title` existujícího oboru, když do něj reakci zařadí ručně (výraz nesmí kolidovat s `blacklist.txt` ani pustit vývojáře, finanční/pojišťovací/investiční poradce a reality; `ULOHA.md`, krok 2). Commit do `main` jen po pytestu a dry-runu na vzorcích, jedna zpráva do Telegramu. Blacklist zůstává ruční: úloha ho nikdy nezapisuje, jen posílá návrhy.
- Návrhy: po ostrém běhu smíš z uložených nabídek navrhnout slova k blacklistu s příkladem názvu; návrhy posílá i plánovaná úloha (řádek „Návrhy blacklistu (nepotvrzeno)“ v `DENIK.md`). Přidej je ALE AŽ PO potvrzení uživatele, stejným postupem jako ruční pokyn.

## Soubory
- `core.py` – veškerá logika: konstanty/selektory, parsery portálů, robots, `decide()` + načítání `profese.json`/`blacklist.txt`, Notion klient (raw httpx, zápis pod `data_source_id`), Telegram, `run()`.
- `profese.json`, `blacklist.txt` – data rozhodování (viz Zadání).
- `scrape.py` – CLI: `py scrape.py [slova...] [--dry-run] [--notify]`; pro úlohu `--vstup SOUBOR`, `--detail URL`, `--obory [NOVE] [--zapsat]`, `--blacklist [NOVE]` (jen návrhy), `--zprava TEXT`. Návratový kód 1, když některý portál neskončil „ok“ (+ varování do Telegramu).
- `healthcheck.py` – denní kontrola portálů bez Notionu a detailů (`core.check_portal_full`): jeden dotaz z každého oboru (`daily_keywords`, střídají se po dnech) × každé město, 1. stránka, stejná pravidla jako ostrý běh. Stavy ok / degraded / layout_changed / server_error / robots_disallowed. Kvalitu (firma, místo, datum) hodnotí `core.quality()` stejně v kontrole i v ostrém běhu. `scrape.py` před hledáním dělá rychlou kontrolu `core.check_portal` (1 dotaz, záloha `CANARY_FALLBACK`) a rozbitý portál přeskočí.
- `.github/workflows/healthcheck.yml` + `.github/oprava-portalu.md` – denní kontrola; při změně webu Claude Code (secret `CLAUDE_CODE_OAUTH_TOKEN`) navrhne opravu parseru jako PR se štítkem `oprava-portalu`. Oprava se NIKDY nemerguje automaticky (zadání uživatele 2026-12-04, ruší automatický merge z 2026-12-01): vždy jen PR ke schválení (s neprošlými testy jako koncept), zpráva uvádí, jestli nový parser přečte aktuální stránku (`core.quality` = ok). Po ručním merge PR se štítkem `oprava-portalu` se spustí ostrý běh `scrape.yml`. Výsledek vždy jde do Telegramu. `scrape.yml`: při změně webu hned spustí `healthcheck.yml`, při pádu skriptu (traceback) Claude Code podle `.github/oprava-padu.md` navrhne opravu; s prošlými testy z ní udělá PR ke schválení (štítek `oprava-portalu`, po ručním merge se scraping zopakuje), nic nemerguje sám.
- `mcp_server.py` – tenký MCP server, jediný nástroj `run_scrape(keywords, dry_run)` (mcp 2.x, `MCPServer`; prázdná slova = profese).
- `telegram_bot.py` – long polling, reaguje JEN na `TELEGRAM_CHAT_ID`, jen `/hledej <slova>`; spouští pouze scraping a posílá jen shrnutí (žádný výčet nabídek).
- `test_core.py` + `tests/fixtures/` – offline testy (`py -m pytest`), vč. hlídání POST mimo povolené hosty a platnosti `profese.json`. Chování filtru se testuje na zmrazené kopii `tests/fixtures/profese.json` (dodávaný soubor mění automatika); při ručním zadání změny oborů ji aktualizuj taky.
- `ULOHA.md` – prompt plánované úlohy v claude.ai (newslettery, ladění oborů, hot-fix).
- `reakce.json` – anonymní historie reakcí pro ladění oborů (zapisuje `py scrape.py --obory NOVE --zapsat`).
- `DENIK.md` – stav, historie běhů, evidence změn slovníku, technické poznámky k portálům.

## Spouštění
- Windows: `py` místo `python`; pro výpis s diakritikou `PYTHONIOENCODING=utf-8`. Závislosti: `py -m pip install -r requirements.txt` (testy: `requirements-dev.txt`; `mcp` je připnuté na 2.x).
- Ostrý běh zapisuje do Notionu a s `--notify` pošle shrnutí na Telegram (ostrý běh se spouští vždy s `--notify`; `scrape.py` neposílá seznam nabídek, jen shrnutí z `core.summary()`). Vždy nejdřív `--dry-run`. Příkaz `/hledej` z Telegramu je ostrý běh.
- Běh podle profilů je dlouhý (desítky dotazů × lokality × stránky × pauza 2 s + detaily), první běh nejdéle.
