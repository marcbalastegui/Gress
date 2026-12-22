#!/usr/bin/env bash
# Prueba de restauración: baja la última copia cifrada de Google Drive, la descifra en una
# carpeta temporal y comprueba que la BD está entera. No toca la BD en uso.
# Uso: sudo -u gress /opt/gress/app/scripts/probar_restauracion.sh
set -euo pipefail
cd /
umask 077

DESTINO="/opt/gress/backups"
RCLONE_CONF="/opt/gress/rclone/rclone.conf"
REMOTO="gress-cripto:"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# El nombre lleva la fecha, así que el último por orden alfabético es el más reciente
ULTIMA="$(rclone --config "$RCLONE_CONF" lsf "$REMOTO" --files-only --include 'gress-*.db.gz' | sort | tail -n 1)"
if [[ -z "$ULTIMA" ]]; then
    echo "No hay ninguna copia en $REMOTO" >&2
    exit 1
fi

rclone --config "$RCLONE_CONF" copy "$REMOTO$ULTIMA" "$TMP"
echo "Descargada y descifrada: $ULTIMA"

if [[ -f "$DESTINO/$ULTIMA" ]]; then
    cmp "$DESTINO/$ULTIMA" "$TMP/$ULTIMA"
    echo "Idéntica a la copia local: OK"
else
    echo "Ya no hay copia local con ese nombre: no se compara"
fi

BD="$TMP/restaurada.db"
gunzip -c "$TMP/$ULTIMA" > "$BD"

INTEGRIDAD="$(sqlite3 "$BD" 'PRAGMA integrity_check;')"
if [[ "$INTEGRIDAD" != "ok" ]]; then
    echo "La base de datos restaurada está dañada: $INTEGRIDAD" >&2
    exit 1
fi
echo "Integridad de SQLite: OK"

TABLAS="$(sqlite3 "$BD" "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;")"
if [[ -z "$TABLAS" ]]; then
    echo "La base de datos restaurada no tiene tablas" >&2
    exit 1
fi
echo "Filas por tabla:"
while IFS= read -r t; do
    echo "  $t: $(sqlite3 "$BD" "SELECT count(*) FROM \"$t\";")"
done <<< "$TABLAS"

echo "Restauración de prueba: OK"
