#!/bin/bash
# Keep the sbndpro production bearer token fresh on THIS node (/tmp is node-local).
# Tokens live 3h; migrations run much longer and SAM writes fail with
# "TooManyRedirects" once the token expires. Run in its own screen on each gpvm
# that runs a migration:  screen -dmS token_refresh bash refresh_token_loop.sh
# Uses the vault token (/tmp/vt_u$(id -u)-sbnd_production), so no browser login needed.

uid=$(id -u)
out=/tmp/bt_u${uid}_production
while true; do
  echo "$(date '+%F %T') refreshing $out on $(hostname -s)"
  # same options as HTGETTOKENOPTS in ~/.profile (not loaded in non-login shells)
  htgettoken --credkey=sbndpro/managedtokens/fifeutilgpvm01.fnal.gov \
    -a htvaultprod.fnal.gov -i sbnd -r production --nooidc --nokerberos --nossh \
    --vaulttokenfile=/tmp/vt_u${uid}-sbnd_production -o "$out" < /dev/null \
    || echo "$(date '+%F %T') WARNING: token refresh FAILED (vault token expired? run htgettoken interactively)"
  sleep 1800
done
