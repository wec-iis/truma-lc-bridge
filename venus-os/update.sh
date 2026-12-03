#!/bin/sh
# Sicheres Update von truma-lc-bridge auf Venus OS (Code austauschen, Dienst neu starten).
# Räumt auch Reste einer alten Installation auf, deren Dienst-Ordner im Code lag.
#
#   sh /data/truma-lc-bridge/venus-os/update.sh          (oder vorher nach /tmp kopiert)
#
# Konfiguration und Zustand unter /data/truma-lc bleiben erhalten.
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
NAME=truma-lc-bridge
URL=${URL:-https://github.com/wec-iis/truma-lc-bridge/archive/refs/heads/main.tar.gz}
SRC=$DATA/$NAME
LINK=$SERVICE/$NAME

have_svc() { command -v svc >/dev/null 2>&1; }

echo "1/5 Neue Version laden …"
NEW=$DATA/$NAME.new
rm -rf "$NEW" "$NEW.tar.gz"
mkdir -p "$NEW"
if [ -n "${TARBALL:-}" ]; then cp "$TARBALL" "$NEW.tar.gz"; else wget -q -O "$NEW.tar.gz" "$URL"; fi
tar -xzf "$NEW.tar.gz" -C "$NEW" --strip-components=1
rm -f "$NEW.tar.gz"
[ -f "$NEW/src/truma_lc/__init__.py" ] || { echo "Download unvollständig – nichts geändert" >&2; rm -rf "$NEW"; exit 1; }

echo "2/5 Dienst anhalten …"
OLD_TARGET=""
if [ -L "$LINK" ]; then OLD_TARGET=$(readlink "$LINK"); fi
rm -f "$LINK"                      # erst Link weg, damit svscan nicht sofort neu startet
if have_svc && [ -n "$OLD_TARGET" ] && [ -d "$OLD_TARGET/supervise" ]; then
  svc -dx "$OLD_TARGET/log" 2>/dev/null || true
  svc -dx "$OLD_TARGET" 2>/dev/null || true
fi
sleep 3

echo "3/5 Verwaiste Prozesse beenden …"
# Prozesse, deren Arbeitsverzeichnis in einem (gelöschten oder alten) Dienst-/Code-Ordner
# von truma-lc-bridge liegt: supervise, multilog und der Python-Dienst selbst.
victims=""
for p in /proc/[0-9]*; do
  pid=${p#/proc/}
  [ "$pid" = "$$" ] && continue
  comm=$(cat "$p/comm" 2>/dev/null || true)
  case "$comm" in supervise|multilog|python3|python) ;; *) continue ;; esac  # nie Shells o. Ä.
  cwd=$(readlink "$p/cwd" 2>/dev/null || true)
  cmd=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null || true)
  case "$cwd" in
    *"$NAME"*"(deleted)"*|*"$NAME/venus-os/service"*|*"truma-lc/service"*) victims="$victims $pid" ;;
  esac
  case "$cmd" in
    *"python3 -m truma_lc"*) victims="$victims $pid" ;;
  esac
done
if [ -n "$victims" ]; then
  echo "   beende:$victims"
  kill $victims 2>/dev/null || true
  sleep 2
  kill -9 $victims 2>/dev/null || true
fi

echo "4/5 Code austauschen …"
rm -rf "$SRC.old"
[ -d "$SRC" ] && mv "$SRC" "$SRC.old"
mv "$NEW" "$SRC"

echo "5/5 Dienst einrichten und starten …"
DATA=$DATA SERVICE=$SERVICE sh "$SRC/venus-os/install.sh"
rm -rf "$SRC.old"
if have_svc; then
  sleep 8   # svscan prüft etwa alle 5 s auf neue Dienste
  svstat "$LINK" || true
fi
echo "Fertig. Log: tail -F /var/log/$NAME/current"
