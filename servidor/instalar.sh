#!/usr/bin/env bash
# Instala la versión web de Messages AI en un servidor Ubuntu o Debian (x86 o ARM).
#   curl -fsSL https://raw.githubusercontent.com/TVALEJO/messages-ai/main/servidor/instalar.sh -o instalar.sh
#   sudo bash instalar.sh
# Volver a ejecutarlo actualiza la app y conserva los datos.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Ejecútalo con sudo: sudo bash instalar.sh"; exit 1; }
DIR=/opt/messages-ai

echo "1/4 Instalando Docker..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git curl docker.io >/dev/null
docker compose version >/dev/null 2>&1 || apt-get install -y -qq docker-compose-v2 docker-buildx >/dev/null

echo "2/4 Descargando Messages AI..."
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q --ff-only; else git clone -q https://github.com/TVALEJO/messages-ai "$DIR"; fi
cd "$DIR"

if [ ! -f .env ]; then
  IP=$(curl -4fsS https://checkip.amazonaws.com)
  DEF="${IP//./-}.sslip.io"
  read -rp "Dominio de la web [$DEF]: " DOMAIN </dev/tty; DOMAIN=${DOMAIN:-$DEF}
  read -rp "Tu usuario de Kick (el único que podrá entrar): " OWNER </dev/tty
  read -rp "Client ID de tu app de Kick: " ID </dev/tty
  read -rsp "Client Secret (no se ve al pegarlo): " SECRET </dev/tty; echo
  for v in "$DOMAIN" "$OWNER" "$ID" "$SECRET"; do
    [[ "$v" =~ ^[A-Za-z0-9._@-]+$ ]] || { echo "Hay un dato vacío o con caracteres no válidos. Vuelve a ejecutar el instalador."; exit 1; }
  done
  (umask 077; printf 'DOMAIN=%s\nWEB_OWNER=%s\nKICK_CLIENT_ID=%s\nKICK_CLIENT_SECRET=%s\n' "$DOMAIN" "$OWNER" "$ID" "$SECRET" > .env)
fi
DOMAIN=$(sed -n 's/^DOMAIN=//p' .env)

echo "3/4 Abriendo los puertos 80 y 443..."
# Las imágenes de Oracle traen un cortafuegos propio que lo bloquea casi todo
for p in 80 443; do
  iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport $p -j ACCEPT
done
command -v netfilter-persistent >/dev/null && netfilter-persistent save >/dev/null 2>&1 || true

echo "4/4 Construyendo y arrancando (la primera vez tarda unos minutos)..."
docker compose up -d --build --remove-orphans
docker image prune -f >/dev/null

for _ in $(seq 60); do
  if curl -fsS -m 5 "https://$DOMAIN/healthz" >/dev/null 2>&1; then
    echo; echo "Listo: https://$DOMAIN"
    echo "En kick.com/settings/developer añade esta Redirect URL a tu app: https://$DOMAIN/callback"
    exit 0
  fi
  sleep 3
done
echo "La app está instalada, pero https://$DOMAIN aún no responde."
echo "Comprueba que los puertos 80 y 443 están abiertos en el panel de tu proveedor. Registro: cd $DIR && docker compose logs"
exit 1
