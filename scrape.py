"""CLI: py scrape.py [--dry-run] [--notify]  (podle profese.json)  nebo  py scrape.py "python" "analytik" [--dry-run] [--notify]

Plánovaná úloha (ULOHA.md): --vstup vstup.json (nabídky z newsletteru), --detail URL, --obory [NOVE] [--zapsat], --blacklist [NOVE], --zprava TEXT."""
import argparse
import html
import json

import httpx

import core


def main():
    ap = argparse.ArgumentParser(description="Hledá pracovní nabídky a ukládá je do Notionu.")
    ap.add_argument("keywords", nargs="*", help="klíčová slova (hledá se každé zvlášť); bez nich se hledá podle profese.json")
    ap.add_argument("--dry-run", action="store_true", help="nic nezapisovat, jen vypsat")
    ap.add_argument("--notify", action="store_true", help="po dokončení poslat do Telegramu oznámení se shrnutím")
    ap.add_argument("--vstup", metavar="SOUBOR", help="nabídky z newsletteru (JSON [{title, company, place, url}]) místo portálů")
    ap.add_argument("--newsletter", action="append", metavar="SOUBOR", help="HTML newsletteru prace.cz (nebo JSON z Gmailu "
                    "s htmlBody); název i odkaz páruje kód. Lze opakovat a kombinovat s --vstup")
    ap.add_argument("--detail", metavar="URL", help="jen vypsat text detailu inzerátu (robots + pauza)")
    ap.add_argument("--obory", nargs="?", const="", metavar="NOVE", help="ladění oborů: zařadí nové reakce ze souboru NOVE "
                    "(JSON, mimo repo) a vypíše změny oborů; s --zapsat je anonymně připíše do reakce.json")
    ap.add_argument("--zapsat", action="store_true", help="s --obory: zapsat reakce a vypnout/zapnout obory v profese.json")
    ap.add_argument("--blacklist", nargs="?", const="", metavar="NOVE", help="učení blacklistu z Notionu (stav Vyřazeno); "
                    "NOVE = reakce z Gmailu (pojistka); jen návrhy, blacklist.txt se mění ručně po potvrzení")
    ap.add_argument("--zprava", metavar="TEXT", help="jen poslat zprávu do Telegramu")
    ap.add_argument("--hlidac", metavar="SOUBOR", help="hlídání výpadků: JSON z `gh api .../actions/workflows/scrape.yml/runs`; "
                    "vypíše, jestli plánovaný scraping neproběhl (text pro zprávu úlohy)")
    args = ap.parse_args()

    if args.detail:
        with httpx.Client(headers={"User-Agent": core.USER_AGENT}, timeout=30, follow_redirects=True) as c:
            print(core.fetch_detail_text(c, core.Job("", "", "", "", args.detail), {}) or "(detail nedostupný)")
        return
    if args.blacklist is not None:
        if args.zapsat:
            raise SystemExit("--blacklist nic nezapisuje: návrhy přidá do blacklist.txt ručně Claude po potvrzení uživatele")
        print(json.dumps(core.learn_blacklist(args.blacklist or None), ensure_ascii=False, indent=1))
        return
    if args.obory is not None:
        print(json.dumps(core.learn(args.obory or None, args.zapsat), ensure_ascii=False, indent=1))
        return
    if args.hlidac:
        with open(args.hlidac, encoding="utf-8") as f:
            data = json.load(f)
        print(json.dumps(core.scrape_outage(data.get("workflow_runs", [])), ensure_ascii=False, indent=1))
        return
    if args.zprava:
        core.load_dotenv()
        core.telegram_send(html.escape(args.zprava, quote=False))
        print("Telegram: odesláno")
        return

    jobs = None
    empty_newsletters = []  # newsletter bez jediné nabídky = změnil se formát e-mailu -> nenulový kód (úloha navrhne opravu)
    if args.vstup or args.newsletter:
        jobs = []
        sources = ([(core.load_input_jobs, args.vstup)] if args.vstup else []) + \
                  [(core.load_newsletter_jobs, p) for p in args.newsletter or []]
        for load, path in sources:
            got, dropped = load(path)
            jobs += got
            if load is core.load_newsletter_jobs and not got:
                empty_newsletters.append(str(path))
            for why in dropped:
                print(f"vstup zahozen {why}")
        if args.newsletter and not jobs:
            print("VAROVÁNÍ: z newsletteru nevzešla žádná použitelná nabídka")
            return 1
    try:
        res = core.run(args.keywords, dry_run=args.dry_run, jobs=jobs)
    except (Exception, SystemExit) as e:  # pád běhu se musí ohlásit (dřív se hlásily jen problémy portálů)
        if args.notify and not args.dry_run and core.telegram_configured():
            why = str(e) if isinstance(e, SystemExit) else type(e).__name__  # text httpx chyb může nést URL s tokenem
            try:
                core.telegram_send("<b>⚠️ Scraping selhal</b>\n" + html.escape(why, quote=False))
            except (RuntimeError, httpx.HTTPError):
                pass
        raise
    problems = core.portal_problems(res)
    for name, state in res["portals"].items():
        print(f"[{name}] {state}")
    print("\n" + core.summary(res, args.dry_run))
    for j in res["new"]:
        print(f"- {j.title} | {j.company} | {j.place} | {j.url}" + (f" | {j.category}" if j.category else ""))
    if args.dry_run:
        print(f"\nDůvody vyřazení: {core.LOG_DIR / 'vyrazene_dryrun.csv'}")

    if args.notify:
        if args.dry_run:
            print("Telegram: --dry-run, nic se neposílá")
        elif not core.telegram_configured():
            print("Telegram: chybí TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID v .env")
        else:
            try:
                core.notify_done(res)
                print("Telegram: oznámení o dokončení odesláno")
                if problems:
                    core.notify_problems(problems)
                    print("Telegram: varování o portálu odesláno")
            except (RuntimeError, httpx.HTTPError) as e:  # data v Notionu už jsou; text httpx chyby může nést URL s tokenem
                print(f"Telegram: oznámení selhalo ({e if isinstance(e, RuntimeError) else type(e).__name__})")

    if empty_newsletters:
        print("\nVAROVÁNÍ: z newsletteru nevzešla žádná použitelná nabídka (změnil se formát e-mailu?): "
              + ", ".join(empty_newsletters))
    if problems:  # nenulový kód: workflow v GitHub Actions zčervená a GitHub pošle e-mail
        print("\nVAROVÁNÍ:\n" + core.problems_text(problems))
        return 1
    return 1 if empty_newsletters else 0


if __name__ == "__main__":
    raise SystemExit(main())
