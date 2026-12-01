# Deník a technické poznámky (mimo CLAUDE.md)

Zadání a pravidla jsou v `CLAUDE.md`. Tady je historie a to, co se ověřilo na živých portálech.

## 2026-11-24: profese, decide(), vyřazení podle zadání
- Whitelist oborů a signály z detailu v `profese.json`; blacklist v `blacklist.txt` (sloučené dřívější `BLACKLIST` a `BLACKLIST_HARD`); jedna rozhodovací funkce `decide()`; důvody vyřazení v `logs/vyrazene*.csv`.
- Nahradilo dřívější filtr: `BLACKLIST`/`BLACKLIST_HARD`/`WHITELIST`, `is_excluded()`, relevanci `TARGET`/`is_relevant()`/`STATE_RE` a klasifikaci prodejních × servisních signálů (`classify_description()`, `REVIEW_TITLE_RE`).
- Převzato jako data: pravidlo „provize / IČO / odchozí hovory vyřadí“ (prodej, call centrum) v `profese.json`; slova z BLACKLIST/BLACKLIST_HARD.
- Změny chování: řidičské oprávnění vyřazuje i „výhodou“; nově nepřetržitý a třísměnný provoz; „řidič“ vyřadí vždy (WHITELIST „skladn“ zrušen); whitelist se neuplatní u ručně zadaných slov. Nehledají se už finance/pojištění ani státní zaměstnavatelé (dřív `TARGET`/`STATE_RE`), jen obory z `profese.json`.
- Opravená chyba: regex řidičského průkazu nechytal skloňování („řidičského průkazu“).
- Starší řádky v Notionu zůstávají (např. s „řidičský průkaz výhodou“).

## Evidence změn blacklistu
- 2026-11-25: `blacklist.txt` +stavbyvedouc, tech lead, disponent, dokumentarist (šum z dry-runu v GitHub Actions, např. „Stavbyvedoucí senior“, „Tech Lead Product Security“, „Disponent MKD“, „Dokumentarista IPS“; na pokyn uživatele). `nákupč` NEPŘIDÁNO: koliduje s „asistent nákupčího“ v `profese.json`.

## Newslettery (od 2026-12-01)
- 2026-12-01: první ostrý běh úlohy zapsal 6 nabídek bez firmy a místa (agent je z newsletteru nevyčetl); prázdné místo prošlo lokalitou, všech 6 bylo mimo region (Bohumín, Děčín, Polná, Praha, Opatovice). Oprava: chybějící firma/místo se doplní z JSON-LD JobPosting na stránce inzerátu (stáhne se jednou, text poslouží i `decide`), neznámé místo = `lokalita`.
- Rozvrh úlohy: 2× denně ve 12 a 21 h (newslettery chodí ve vlnách 9–11 h a 18–20 h, ~3,7/den; odpovědi HR ~1,8/den). Původně každou hodinu, většina běhů by byla prázdná. Když newslettery přinesou víc nabídek do Notionu, četnost zvýšit (např. 8, 12, 19, 21 h).
- jenprace.cz: odkaz `newsletter/go?id=<číslo>&src=job` vrací 302 na `/nabidka/<kód>/<slug>` (stačí `id`, bez `mid`/`sid`). prace.cz: nabídky jen přes Brevo `r.emailing2.prace.cz/tr/cl/...` → 302 na `prace.cz/nabidka/<uuid>?emailToken=…` (token se zahodí). Ověřeno živě 2026-12-01.
- Dry-run 3 nabídek z newsletteru: Skladník už v Notionu (URL shodná se scrapingem), Koordinátor distribuce vyřazen (ŘP je nutností), Řidič sk. C blacklist.

## Portály
- 2026-11-30: jobs.cz hlásí `layout_changed` (plánovaný běh 30. 11. načetl jen jenprace.cz). Přidána kontrola portálů před během, denní `healthcheck.yml`, varování do Telegramu, nenulový návratový kód a automatický návrh opravy parseru jako PR ke schválení. Denní kontrola: jeden dotaz z každého oboru × všechna města, 1. stránka (asi 48 požadavků, 2 min). Rychlá kontrola před ostrým během: jeden dotaz v Hradci Králové, záloha „prodavač“. Částečnou změnu (jen některé dotazy nebo města prázdné) nejde odlišit od „žádné nabídky“, poplach je jen při nule všude nebo při chybějících polích.
- jobs.cz: parser přes CSS (ve výpisu není JSON-LD; parsery JSON-LD nečtou, jen CSS), stránkování `&page=N`. Občas nahodile vrátí prázdnou stránku (`layout_changed`); je jeden retry, případně běh zopakovat. Kostelec nad Orlicí portál nezná (404 = jen tato lokalita prázdná).
- jenprace.cz: filtr `?locations[0]=<ID>&subjects[0]=<slovo>`; ID měst v `JENPRACE_CZ["city_ids"]` (Rychnov nad Kněžnou 732882, Kostelec nad Orlicí 732850, Hradec Králové 732549, Pardubice 733145; z `data-locations.json`). Za nadpisem „Podívejte se i na jiné nabídky“ jsou jen doporučené nabídky (parser je vynechává); „(0 inzerátů)“ = prázdný výsledek. Filtr podle slova propouští i nesouvisející obory.
- Portály vracejí k lokalitám i široké okolí (Kolín, Havlíčkův Brod…), proto se filtruje místo výkonu práce (`PLACE_WORDS`, `place_ok()`: čtyři města + Solnice, Vamberk, Častolovice, Doudleby n. Orl., Albrechtice n. Orl., Týniště n. Orl., Borohrádek, Opočno, Dobruška). Chrudim, Lázně Bohdaneč, kraje a „Celá ČR“ neprojdou; prázdné místo projde.
- `fetch_detail_text` odstraní `header`, `nav`, `footer`: patička jenprace.cz má „Top profese“ s „Obsluha vysokozdvižných vozíků“ a „Řidič / Řidička“, jinak by se vyřadila každá nabídka (ověřeno živě 2026-11-11).
- Stránkování nekončí na „stránka bez nových nabídek“ (překryv měst), jen na prázdné stránce, starých nabídkách nebo `MAX_PAGES`.

## Notion, Telegram
- Archivace duplicit jde přes `core._send(..., "PATCH", ...)` (jen `api.notion.com`), výběr duplicit je `split_duplicates()`.
- Telegram: `--notify` a bot ověřeny; bot musí od uživatele dostat `/start`. Zprávy jdou jako HTML, první řádek tučně, texty se escapují. Shrnutí skládá jen `core.summary()` (CLI, MCP, bot), do Telegramu jde přes `core.notify_done()`; seznam nabídek se neposílá. Selhání Telegramu nesmí shodit CLI.
- Rate limit: HTTP 429 z Notionu/Telegramu se opakuje (`_send`, `Retry-After`, max 5 pokusů).
- Zámek `.run.lock` starší než hodina se ignoruje (po spadlém běhu).

## Evidence změn slovníku (nejnovější nahoře)
- 2026-12-01 (komentář uživatele v Notionu): VZV nově i retrak, čelní/frontální vozík (`VZV_RE`). Důvod: „Skladník/retrakář Týniště n. O.“ prošel, komentář „Zkušenosti s řízením retraku podmínkou“. Komentáře u řádků jsou připnuté ke sloupci Stav; API integrace je nevrací (403), úloha je čte Notion konektorem.
- 2026-12-01 (na zadání): zpětná vazba z námatkové kontroly přes stav „Claude Code miss“ v Notionu: úloha najde příčinu, opraví pravidlo, přidá regresní test a řádek přepne na „Vyřazeno“ (`--misses`).
- 2026-12-01 (na podnět uživatele): řidičák jako požadavek nově i „aktivní řidič/em“ (`LICENCE_RE`). Důvod: jenprace 0d8c66 „Jste aktivním řidičem“ v požadavcích prošlo; „aktivní řidič výhodou“ dál projde.
- 2026-12-01 (oprava po plném dry-runu: 8 nových místo 1): pravidlo `\bIČO\b` vyřazovalo každý detail jobs.cz (patička „provozuje Alma Career …, IČO …“) i IČO zaměstnavatele (12 ze 13 vyřazení „pravidlem“ falešných: osobní bankéři, call centrum, B2B obchodník) → jen práce NA IČO / přes živnost / OSVČ / živnostenský list. Kat. 3 `vedoucí oddělení` bez konstrukce/techniky/kvality/nákupu (falešný zásah průmyslu), +`manažer prodejny`, `store manager`; kat. 4 +`prodejní specialista`.
- 2026-12-01 (na zadání): učení blacklistu z Notionu (`--blacklist`). Rozbor: 552 „Vyřazeno“, z toho 156 by filtr pustil; jednotlivá slova se s chtěnými (46 + reakce) překrývají, signál nesou jen fráze. Kat. 4 −`obchodní zástupc` (přidán v #16, ale 18× vyřazen, 0× chtěný); učení ho přidá do naučené sekce blacklistu.
- 2026-12-01 (na zadání, podle 57 přihlášek z Gmailu: názvem prošlo jen 29): název se před shodou normalizuje bez přechýlení (`core.norm_title`: „Asistent/ka“, „vedoucí/ho“, „Zástupce / zástupkyně“, „Referent(ka)“); kat. 1 +`klientské péče`, `telefonist`; kat. 2 `administrativn`→`administrativ`, +`podpora obchodu`; kat. 3 +`zástupce / vedoucího`, `vedoucí oddělení` (ne výroba/vývoj/IT); kat. 4 +obchodník, obchodní konzultant/zástupce/specialista/poradce, specialista/konzultant prodeje, sales manager, klientský poradce (ne investiční/finanční/pojišťovací/reality; detail s IČO/živností vyřadí), search +`obchodník`, `sales manager`; kat. 5 +`ve skladu`. Výsledek: 46/57 přihlášek, z dřívějších „bez shody“ nově projde 1 (marketing). ULOHA.md: ručně přiřazená reakce = doplnit synonymum do oboru.
- 2026-12-01 (ladění oborů, oprava prvního běhu úlohy): +kat. 9 Bankovnictví (5 reakcí za 60 dní; title `bankéř|bankovní poradc/specialist/úředn` bez investičních bankéřů, pravidlo IČO/živnost). Reakce +6. První běh úlohy je nezapočítal (odhadl duplicity z anonymního reakce.json), ULOHA.md upřesněna: duplicita jen podle štítku v Gmailu.
- 2026-12-01 (ladění oborů, první běh nad historií Gmailu 6/2026–11/2026, 54 reakcí): +kat. 7 Marketing a e-commerce (2 reakce za 60 dní), +kat. 8 Logistika a spedice (3 reakce). Nic nevypnuto (všechny kat. 1–6 mají reakce za 90 dní). Pozn.: regexy v názvu nechytly řadu obchodních pozic (13 reakcí přiřazeno ke kat. 4 ručně podle e-mailu); prodavač 2 reakce, ale jen 1 za 60 dní → nepřidán.
- 2026-11-26 (na zadání): nová kat. 6 Práce s AI, title `\bai\b|uměl\w* inteligenc`, search `AI`, `umělá inteligence`. Důvod: zaujala nabídka „Koordinátor/ka marketingu a nákupu (práce s AI)“ (jobs.cz/rpd/2001537758), uživatel umí s AI. Zařazena na konec, aby neměnila prioritu kat. 1–5.
- 2026-11-24 (na zadání, podle dry-runu 4): `PLACE_WORDS` +Holice, Býšť; home office v názvu pustí místo na úrovni kraje/ČR; kat. 1 title +`customer care/service`, `klientský servis/podpora`, `infocentr` (search +3 dotazy); kat. 2 +`sekretář`, `metodická podpora … fakturace` (search +`sekretářka`); kat. 4 +`prodejce mobilních telefonů / ICT` (search +1). `NONSTOP_RE` zúžen: holé „Hotline 24/7“ a „nonstop poradna“ už nevyřazují (Kaufland, motopůjčovna).\n- 2026-11-24 (na zadání): kat. 1 +IT podpora jen L1/L2 (title `IT podpor|support|helpdesk`, nebo `L1/L2` + podpora; vyloučeno L3/senior/expert/architekt/vývojář/vedoucí/manažer), search +`IT podpora`; kat. 2 +asistent nákupčího, project administrator / projektový administrátor (hraniční, CV schvaluje a odesílá uživatel), search +2 dotazy. Řidičák: vyřazuje jen požadavek, „výhodou“ projde (`LICENCE_OK_RE`, `_licence_hit` v core.py). Důvod: filtr bral zajímavé nabídky, kde ŘP není podmínka (v dry-runu 3 bylo 56 vyřazení kvůli ŘP).\n- 2026-11-24: nálezy z detailu VYPNUTY (`signaly` → `signaly_vypnuto` v kat. 1–4). Důvod: dry-run 2 a 3 (po zúžení) znovu 4 z 4 šum (SERVISBAL, Foxconn ×3), 0 užitečných. Bez diagnostiky (která signály zasáhly) se ladí naslepo. Zapnutí: přejmenovat klíč zpět; testy mají pomocníka `_profiles_with_detail_discovery`.
- 2026-11-24: `profese.json` po prvním plném dry-runu (šum: Foxconn, SERVISBAL, Manuvia, 5× prodavač, revizní technik): kat. 4 −`prodavač` (není v zadání), signály kat. 4 −`elektronik`, `tarif` jen jako slovo; kat. 1 title „technická podpora“ ne před „projekt/realizac“. Detail zůstává zapnutý (MIN_SIGNALS=2), ověřit dalším během.
- 2026-11-24: `blacklist.txt` = sloučené `BLACKLIST` + `BLACKLIST_HARD` beze změny obsahu (+ viz výše).
- 2026-11-20: `BLACKLIST` +zámečník, svářeč, autoklempíř, instalatér, topenář, montér, elektromontáž, plynovod, realit, makléř, investiční specialist, systémový inženýr, informačních systémů (šum z ostrého běhu; na pokyn uživatele). Už zapsané řádky v Notionu zůstávají.
- 2026-11-20: `prodavač` odebráno z `BLACKLIST_HARD` (přání uživatele).
- 2026-11-19: přejmenování seznamů na `BLACKLIST` / `BLACKLIST_HARD` / `WHITELIST`, obsah beze změny.

## Běhy
- 2026-11-24 (dry-run 4, po db21c28): 758 vyřazeno (lokalita 584, bez shody 66, řidičák 53, blacklist 27, VZV 12, noc 10, nepřetržitý 5, pravidlo 1). Zdroje chyb viz Známé věci a evidence výše.
- 2026-11-24 (dry-run 3, po zúžení šumu, commit d3f2c85): 899 kandidátů, 14 nových, 152 existovalo, 733 vyřazeno (lokalita 566, bez shody 57, řidičák 56, blacklist 27, VZV 11, noc 10, nepřetržitý 5, pravidlo 1). Z detailu 4 (všechny šum). Pozn.: dry-run 2 běžel na staré verzi (spuštěn před git pull).
- 2026-11-24 (první plný dry-run podle profesí, před úpravou signálů): 898 kandidátů (jobs.cz 550, jenprace.cz 348), 21 nových, 154 už existovalo, 723 vyřazeno (lokalita 565, řidičák 54, bez shody 50, blacklist 27, VZV 11, noc 10, nepřetržitý 5, pravidlo 1). Nálezy z detailu: 5, všech 5 šum.
- 2026-11-06 (první): 289 nově zapsaných, 1195 už existovalo.
- 2026-11-06 (s archivací duplicit): 5 nově zapsaných, 1448 už existovalo, 35 vyřazeno filtrem oborů, 17 duplicit archivováno.

## Známé věci
- Falešné VZV z bloků „podobné nabídky“/příbuzné profese na jenprace.cz (dry-run 4: 4 řádky). Čeká na HTML detailu k úpravě `fetch_detail_text`.
- Název „bez nočních směn“ nepřebíjí tabulku příplatků v detailu agentur (dry-run 4: Technik výstupního měření). Neřešeno, čeká na rozhodnutí.
- Detail celé stránky může obsahovat bloky „podobné nabídky“; zmínka VZV/noční tam může vyřadit nabídku zbytečně. Ověřit v `logs/vyrazene_dryrun.csv`.
- Dřívější zkušenost: relevance „jen podle detailu“ (krátký/chybějící detail nebo obecné zásahy) pouštěla šum (montér plynovodů, autoklempíř). Nálezy z detailu proto vyžadují `MIN_SIGNALS` různých signálů, kategorie 5 se z detailu nehledá vůbec a blacklist platí vždy. Signály ladit podle `logs/vyrazene_dryrun.csv`.
