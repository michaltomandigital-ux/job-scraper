#!/usr/bin/env bash
# Oddělený job BEZ agenta (čistý stroj, checkout main): z návrhu opravy (artefakt `oprava/` z jobu s Claude Code)
# udělá PR ke schválení a pošle zprávu do Telegramu. Agent sám token se zápisem do repa nikdy nemá.
# NIKDY nemerguje (zadání uživatele 2026-12-04 a 2026-12-06). Kód z návrhu se tady nespouští (ani testy).
#
# env: KIND (portal | pad), NAME (portál / ID běhu), ALLOWED (regex povolených souborů), GH_TOKEN,
#      TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, RUN (odkaz na běh)
set -u
d=oprava
result=$(cat "$d/result" 2>/dev/null || true)
url=""

if [ "$result" = ok ] || [ "$result" = tests_failed ]; then
  files=$(git apply --numstat "$d/fix.patch" 2>/dev/null | cut -f3)
  bad=$(printf '%s\n' "$files" | grep -vE "$ALLOWED" | grep -v '^$')
  # odkaz (symlink) nebo submodul by mohl ukázat mimo povolené soubory
  grep -qE '^(new file |deleted file |old |new )mode 1[26]0000' "$d/fix.patch" && bad="$bad (symlink/submodul)"
  if [ -z "$files" ]; then
    result=none
  elif [ -n "$bad" ]; then
    result=forbidden
    echo "Návrh mění nepovolené soubory: $bad"
  elif ! git apply --check "$d/fix.patch"; then
    result=apply_failed
  else
    git apply "$d/fix.patch"
    if [ "$KIND" = portal ]; then
      branch="oprava-portalu/$NAME"
      title="Oprava parseru $NAME (ke schválení)"
      msg="Oprava parseru $NAME po změně webu (návrh Claude Code)"
    else
      branch="oprava-padu/$NAME"
      title="hotfix: pád scrapingu (ke schválení)"
      msg="hotfix: pád scrapingu (návrh Claude Code)"
    fi
    git checkout -q -b "$branch"
    git add -A -- $files
    git -c user.name="github-actions[bot]" -c user.email="41898+github-actions[bot]@users.noreply.github.com" \
        commit -q -m "$msg"
    if ! git push --force "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" "$branch"; then
      result=push_failed
    fi
  fi
  if [ "$result" = ok ] || [ "$result" = tests_failed ]; then
    gh label create oprava-portalu --color D93F0B --description "Návrh opravy ke schválení" --force
    {
      echo "Automatický návrh opravy. **Ke schválení, nemergováno.** Před merge zkontroluj změněné soubory a ukázku."
      echo
      echo "Změněné soubory: $(echo $files)"
      echo
      [ "$result" = ok ] && echo "Testy (v prostředí agenta): prošly." || echo "⚠️ Testy: NEPROŠLY, oprava není hotová. Nemerguj."
      if [ -s "$d/sample.txt" ]; then echo; echo "### Ukázka z aktuální stránky"; echo '```'; cat "$d/sample.txt"; echo '```'; fi
      echo; echo "### Shrnutí od Claude Code"; cat "$d/claude_summary.txt" 2>/dev/null
      echo; echo "### Testy"; echo '```'; tail -20 "$d/pytest.txt" 2>/dev/null; echo '```'
      echo; echo "Po merge se automaticky spustí ostrý scraping (štítek oprava-portalu)."
      echo; echo "_Výstupy výše pocházejí z prostředí agenta (oprava pracuje s obsahem cizího webu), rozhoduje diff._"
    } > body.md
    draft=""; [ "$result" = ok ] || draft="--draft"  # s neprošlými testy jen koncept: nejde mergnout omylem
    url=$(gh pr create $draft --base main --head "$branch" --label oprava-portalu --title "$title" --body-file body.md)
  fi
fi

# --- Telegram: co se stalo, co se změnilo, odkaz na PR
summary="$d/claude_summary.txt"
reason=""
if [ ! -f "$summary" ]; then
  reason="Krok Claude Code se vůbec nespustil (např. selhal npm install), detail v logu běhu."
elif grep -q "Claude Code skončil chybou" "$summary"; then
  if grep -qiE "auth|oauth|token|401|403|expired|login|credential|subscription|usage limit|rate limit" "$summary"; then
    reason="Claude Code odmítl přihlášení nebo limit: pravděpodobně vypršel CLAUDE_CODE_OAUTH_TOKEN (předplatné Claude). Obnov token v Settings -> Secrets, detail v logu běhu."
  else
    reason="Claude Code skončil chybou, detail v logu běhu."
  fi
elif [ "$result" = none ] || [ -z "$result" ]; then
  reason="Claude Code neprovedl žádnou změnu kódu."
fi
what_fix="$([ "$KIND" = portal ] && echo "opravy $NAME" || echo "opravy pádu scrapingu")"
case "$result" in
  ok) if [ "$KIND" = portal ]; then
        [ "$(cat "$d/sample_ok" 2>/dev/null)" = 1 ] && q="nový parser přečte aktuální stránku" || q="POZOR: aktuální stránku nový parser nečte celou, viz ukázka"
        q="Testy prošly, $q."
      else q="Testy prošly."; fi
      text="🛠 Návrh $what_fix čeká na schválení. $q Zkontroluj PR a mergni ručně (po merge se spustí ostrý scraping): $url" ;;
  tests_failed) text="⚠️ Návrh $what_fix nemá prošlé testy (koncept PR), nemerguj. Nutný ruční zásah: $url" ;;
  forbidden) text="⚠️ Návrh $what_fix měnil nepovolené soubory, zahozen (žádný PR). Nutný ruční zásah: $RUN" ;;
  push_failed) text="⚠️ Návrh $what_fix se nepodařilo nahrát na GitHub (push), PR nevznikl. Nutný ruční zásah: $RUN" ;;
  apply_failed) text="⚠️ Návrh $what_fix nejde použít na aktuální main, zahozen. Nutný ruční zásah: $RUN" ;;
  *) text="⚠️ Návrh $what_fix se nepodařilo vytvořit automaticky. Důvod: ${reason:-neznámý, viz log běhu} Nutný ruční zásah: $RUN" ;;
esac
if [ -n "$url" ] && [ -f "$summary" ]; then  # co Claude Code změnil: první neprázdný řádek shrnutí
  what=$(grep -v '^[[:space:]]*#' "$summary" | grep -m1 -v '^[[:space:]]*$' | sed 's/^[#*> -]*//' | cut -c1-300)
  [ -n "$what" ] && text="$text
Co se změnilo: $what"
fi
curl -s -o /dev/null -w "Telegram HTTP %{http_code}\n" \
  "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" \
  --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=${text}" \
  --data-urlencode "disable_web_page_preview=true"
