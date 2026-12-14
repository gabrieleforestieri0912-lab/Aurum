"""Aggiornamento automatico da GitHub.

  python aggiorna.py     lo usano "Avvia Aurum.bat" e "Avvia Aurum.command": scarica l'ultima versione,
                         apre Aurum (gui.py) e lo riapre quando Aurum si aggiorna da solo mentre gira

Si segue solo il ramo main di origin, e solo con un avanzamento semplice (fast-forward): modifiche
locali ai file di Aurum o commit propri bloccano l'aggiornamento invece di essere sovrascritti.
Le impostazioni personali vanno in config.local.yaml e .env, che git ignora.
Mentre Aurum gira, ogni config.yaml -> auto_update.check_hours ore gui.py chiama update() tra
un'analisi e l'altra: se il codice e' cambiato esce con il codice RESTART e questo file lo riapre.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import settings

HERE = Path(__file__).parent
BRANCH = "main"
RESTART = 3  # codice d'uscita di gui.py: "riaprimi, ho scaricato una versione nuova"


def git(*args, cwd=HERE):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")  # mai fermarsi ad aspettare una password
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def version(cwd=HERE):
    """Commit e data della versione in uso, es. "62543af del 14/12/2026"."""
    try:
        r = git("log", "-1", "--format=%h del %cd", "--date=format:%d/%m/%Y", cwd=cwd)
    except (OSError, subprocess.SubprocessError):
        return "sconosciuta"
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "sconosciuta"


def install_requirements(cwd=HERE):
    """Librerie di requirements.txt nel Python che sta girando (quello di .venv se c'e')."""
    print("Installo le librerie nuove di Aurum...")
    return subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"],
                          cwd=cwd).returncode == 0


def update(cwd=HERE, branch=BRANCH):
    """Porta la cartella all'ultima versione di origin/branch. (True, messaggio) se il codice e' cambiato."""
    if shutil.which("git") is None:
        return False, "Git non installato: aggiornamento automatico non disponibile"
    if not (Path(cwd) / ".git").exists():
        return False, "Cartella non scaricata con git: aggiornamento automatico non disponibile"
    try:
        here = git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd).stdout.strip()
        if here != branch:
            return False, f"Sei sul ramo {here}: l'aggiornamento automatico segue solo {branch}"
        if git("fetch", "--quiet", "origin", branch, cwd=cwd).returncode:
            return False, f"GitHub non raggiungibile: resta la versione {version(cwd)}"
        old = git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
        new = git("rev-parse", "FETCH_HEAD", cwd=cwd).stdout.strip()
        if old == new:
            return False, f"Versione {version(cwd)}, gia' aggiornata"
        if git("merge-base", "--is-ancestor", old, new, cwd=cwd).returncode:
            return False, "Ci sono commit locali che non sono su GitHub: aggiornamento saltato"
        m = git("merge", "--ff-only", "--quiet", new, cwd=cwd)
        if m.returncode:
            files = [line.strip() for line in m.stderr.splitlines() if line.startswith("\t")]
            if not files:
                return False, f"Aggiornamento non riuscito: {m.stderr.strip()[:200]}"
            return False, ("Aggiornamento bloccato da modifiche locali a " + ", ".join(files) +
                           ". Le impostazioni personali vanno in config.local.yaml; per annullare le modifiche: "
                           "git checkout -- " + " ".join(files))
        msg = f"Aggiornato alla versione {version(cwd)}"
        if git("diff", "--quiet", old, new, "--", "requirements.txt", cwd=cwd).returncode == 1 \
                and not install_requirements(cwd):
            msg += ". Librerie nuove non installate: esegui pip install -r requirements.txt"
        return True, msg
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Aggiornamento non riuscito: {e}"


def enabled():
    try:
        return (settings.load(HERE / "config.yaml").get("auto_update") or {}).get("enabled", True)
    except Exception as e:  # config illeggibile: Aurum lo dira' all'avvio, l'aggiornamento puo' ripararlo
        print(f"config.yaml non leggibile ({e}): provo comunque ad aggiornare")
        return True


def main():
    """Aggiorna, apre Aurum e lo riapre ogni volta che esce con RESTART."""
    sys.stdout.reconfigure(encoding="utf-8")
    os.environ["AURUM_AVVIO"] = "1"  # gui.py: aggiornamenti anche mentre gira
    restarted = False
    while True:
        # niente a video: l'esito arriva alla pagina di Aurum (in fondo, e come notifica se conta)
        if restarted:  # gui.py ha appena scaricato la versione nuova
            msg = f"Aggiornato alla versione {version()}"
        elif enabled():
            msg = update()[1]
        else:
            msg = f"Versione {version()}, aggiornamento automatico spento in config.local.yaml"
        os.environ["AURUM_AGGIORNAMENTO"] = msg
        try:
            code = subprocess.call([sys.executable, str(HERE / "gui.py")], cwd=HERE)
        except KeyboardInterrupt:
            return 0
        if code != RESTART:
            return code
        print("Aurum si riapre con la versione nuova.")
        restarted = True
        os.environ["AURUM_RIAPERTO"] = "1"  # gui.py: la scheda del browser e' gia' aperta, non aprirne un'altra


if __name__ == "__main__":
    sys.exit(main())
