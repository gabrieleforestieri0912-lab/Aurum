#!/bin/bash
# Installazione di Aurum su Mac. Nel Terminale incolla:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/gabrieleforestieri0912-lab/Aurum/main/installa/mac.sh)"
#
# Scarica Aurum in Documenti/Aurum con git (cosi' si aggiorna da solo), prepara Python e le librerie,
# crea il file .env da compilare e il collegamento "Aurum" sulla Scrivania.
# Rilanciarlo non cancella nulla: aggiorna e ripara.

REPO="https://github.com/gabrieleforestieri0912-lab/Aurum.git"
DEST="$HOME/Documents/Aurum"

rosso() { printf '\033[31m%s\033[0m\n' "$*"; }

installa() {
  echo "== Installazione di Aurum in $DEST"

  if ! xcode-select -p >/dev/null 2>&1; then  # contengono git
    rosso "Servono gli strumenti per sviluppatori di Apple: si apre la finestra per installarli."
    xcode-select --install
    rosso "Finita quell'installazione, rilancia questo comando."
    return 1
  fi

  PY=""
  for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
      PY="$(command -v "$c")"
      break
    fi
  done
  if [ -z "$PY" ] && command -v brew >/dev/null 2>&1; then
    echo "Installo Python con Homebrew..."
    brew install python && PY="$(brew --prefix)/bin/python3"
  fi
  if [ -z "$PY" ]; then
    rosso "Serve Python 3.10 o piu' recente: scaricalo da https://www.python.org/downloads/macos/,"
    rosso "installalo e rilancia questo comando."
    return 1
  fi

  if [ -d "$DEST/.git" ]; then
    echo "Aurum e' gia' installato: lo aggiorno."
    git -C "$DEST" pull --ff-only
  elif [ -e "$DEST" ]; then
    rosso "Esiste gia' una cartella $DEST non scaricata con git: rinominala e rilancia."
    return 1
  else
    git clone "$REPO" "$DEST" || { rosso "Download da GitHub non riuscito: controlla la connessione e rilancia."; return 1; }
  fi
  cd "$DEST" || return 1

  if [ ! -x .venv/bin/python ]; then
    echo "Preparo l'ambiente Python di Aurum..."
    "$PY" -m venv .venv || return 1
  fi
  echo "Installo le librerie (qualche minuto la prima volta)..."
  .venv/bin/python -m pip install -q -r requirements.txt || { rosso "Installazione delle librerie non riuscita: rilancia."; return 1; }

  [ -f .env ] || cp .env.example .env
  chmod +x "Avvia Aurum.command"
  # un .command non puo' avere un'icona propria: sulla Scrivania va una piccola app che lo apre nel Terminale
  APP="$HOME/Desktop/Aurum.app"
  mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  cp gui/aurum.icns "$APP/Contents/Resources/aurum.icns"
  cat > "$APP/Contents/MacOS/Aurum" <<'FINE'
#!/bin/bash
exec open -a Terminal "$HOME/Documents/Aurum/Avvia Aurum.command"
FINE
  chmod +x "$APP/Contents/MacOS/Aurum"
  cat > "$APP/Contents/Info.plist" <<'FINE'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Aurum</string>
  <key>CFBundleIdentifier</key><string>local.aurum.avvio</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>Aurum</string>
  <key>CFBundleIconFile</key><string>aurum</string>
</dict></plist>
FINE
  touch "$APP"  # il Finder rilegge l'icona
  [ -L "$HOME/Desktop/Aurum.command" ] && rm "$HOME/Desktop/Aurum.command"  # vecchio collegamento senza icona

  echo
  printf '\033[32m%s\033[0m\n' "== Aurum e' installato."
  echo "1. Si apre il file .env: metti le tue chiavi e salva (Cmd+S). Su Mac servono almeno"
  echo "   TWELVEDATA_API_KEY e CAPITALE_CONTO; per l'AI XKIRO_API_KEY."
  echo "   Telegram e' facoltativo: crea un bot tuo con @BotFather, non usare quello di un altro."
  echo "2. Avvia Aurum con doppio clic su 'Aurum' sulla Scrivania. Si aggiorna da solo da GitHub."
  open -e .env
}

installa
