"""Kontrola portálů bez scrapingu: py healthcheck.py [--notify] [--known PORTÁL ...]

Jako ostrý běh, jen bez Notionu a detailů: na každém portálu jeden dotaz z každého oboru profese.json
(střídají se po dnech) × každé město, 1. stránka výpisu (core.check_portal_full). Nic nezapisuje do Notionu.
- HTML portálu s chybou webu uloží do logs/health/<portál>.html (podklad pro návrh opravy).
- V GitHub Actions zapíše do GITHUB_OUTPUT `web_broken` (portály s chybou webu, oddělené mezerou).
- --notify pošle varování do Telegramu; portály z --known (oprava už čeká na schválení) vynechá.
Návratový kód: 0 vše ok, 1 nějaký problém.
"""
import argparse
import os

import httpx

import core


def main() -> int:
    ap = argparse.ArgumentParser(description="Kontrola, že portály odpovídají a parser jim rozumí.")
    ap.add_argument("--notify", action="store_true", help="při problému poslat varování do Telegramu")
    ap.add_argument("--known", nargs="*", default=[], help="portály, na jejichž opravu už čeká pull request")
    args = ap.parse_args()

    problems, web_broken = {}, []
    out_dir = core.LOG_DIR / "health"
    keywords = core.daily_keywords()
    print("Dnešní kontrolní dotazy: " + ", ".join(keywords))
    with httpx.Client(headers={"User-Agent": core.USER_AGENT}, timeout=30, follow_redirects=True) as client:
        for name in core.PORTALS:
            state, info, page = core.check_portal_full(client, name, keywords)
            print(f"[{name}] {state}: {info}")
            if state == "ok":
                continue
            problems[name] = f"{state} ({info})"
            if state in core.WEB_PROBLEMS:
                web_broken.append(name)
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{name}.html").write_text(page, encoding="utf-8")
                (out_dir / f"{name}.txt").write_text(f"{state}: {info}", encoding="utf-8")  # pro návrh opravy (url_broken)

    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"web_broken={' '.join(web_broken)}\n")

    to_send = {n: s for n, s in problems.items() if n not in args.known}
    if args.notify and to_send:
        if not core.telegram_configured():
            print("Telegram: chybí TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        else:
            try:
                core.notify_problems(to_send)
                print("Telegram: varování odesláno")
            except (RuntimeError, httpx.HTTPError) as e:
                print(f"Telegram: varování selhalo ({e if isinstance(e, RuntimeError) else type(e).__name__})")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
