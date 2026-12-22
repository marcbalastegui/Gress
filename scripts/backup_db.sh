#!/usr/bin/env bash
# Copia de seguridad diaria de la BD: local + copia cifrada en Google Drive
set -euo pipefail
cd /
umask 077

ORIGEN="/opt/gress/app/gress.db"
DESTINO="/opt/gress/backups"
DIAS=14            # días que se guardan en el servidor
DIAS_REMOTO=60     # días que se guardan en Google Drive
FECHA="$(date +%Y-%m-%d_%H%M)"
ARCHIVO="$DESTINO/gress-$FECHA.db"

RCLONE_CONF="/opt/gress/rclone/rclone.conf"
REMOTO="gress-cripto:"     # remoto cifrado de rclone (por encima de Google Drive)
ENV="/opt/gress/app/.env"

mkdir -p "$DESTINO"

sqlite3 "$ORIGEN" ".backup '$ARCHIVO'"
gzip "$ARCHIVO"

# Comprueba que la copia se puede leer
gzip -t "$ARCHIVO.gz"

# Borra las copias locales de más de $DIAS días
find "$DESTINO" -name "gress-*.db.gz" -mtime +"$DIAS" -delete

echo "Copia creada: $ARCHIVO.gz ($(du -h "$ARCHIVO.gz" | cut -f1))"

# --- Copia fuera del servidor ------------------------------------------------
if [[ -f "$RCLONE_CONF" ]]; then
    rclone --config "$RCLONE_CONF" copy "$ARCHIVO.gz" "$REMOTO"
    # Comprueba que el archivo ha llegado entero (compara tamaño y hash)
    rclone --config "$RCLONE_CONF" check "$DESTINO" "$REMOTO" \
        --include "$(basename "$ARCHIVO.gz")" --one-way --download
    rclone --config "$RCLONE_CONF" delete "$REMOTO" --min-age "${DIAS_REMOTO}d"
    echo "Subida a Google Drive (cifrada): OK"
else
    echo "Sin $RCLONE_CONF: no se sube copia fuera del servidor"
fi

# --- Aviso a healthchecks.io (solo si todo lo anterior ha ido bien) -----------
HC_URL="$(grep -E '^HEALTHCHECK_BACKUP_URL=' "$ENV" 2>/dev/null | cut -d= -f2- || true)"
if [[ -n "$HC_URL" ]]; then
    curl -fsS -m 10 --retry 3 "$HC_URL" > /dev/null || echo "No se pudo avisar a healthchecks.io"
fi
