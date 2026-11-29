#!/bin/sh
# Lo ejecuta gress-estado.service como root cada 10 min.
# Deja datos de Fail2ban en un JSON que Gress (sin privilegios) puede leer.
set -eu
DEST=/var/lib/gress-estado/fail2ban.json
SALIDA=$(fail2ban-client status sshd 2>/dev/null || true)
AHORA=$(echo "$SALIDA" | sed -n 's/.*Currently banned:[[:space:]]*//p')
TOTAL=$(echo "$SALIDA" | sed -n 's/.*Total banned:[[:space:]]*//p')
FALLOS=$(echo "$SALIDA" | sed -n 's/.*Total failed:[[:space:]]*//p')
TMP=$(mktemp "$DEST.XXXXXX")
printf '{"baneadas_ahora": %s, "baneadas_total": %s, "fallos_total": %s, "fecha": "%s"}\n' \
  "${AHORA:-null}" "${TOTAL:-null}" "${FALLOS:-null}" "$(date -Iseconds)" > "$TMP"
chmod 644 "$TMP"
mv "$TMP" "$DEST"
