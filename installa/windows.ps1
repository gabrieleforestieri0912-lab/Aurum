# Installazione di Aurum su Windows. In PowerShell incolla:
#   irm https://raw.githubusercontent.com/gabrieleforestieri0912-lab/Aurum/main/installa/windows.ps1 | iex
#
# Scarica Aurum in Documenti\Aurum con git (cosi' si aggiorna da solo), prepara Python e le librerie,
# crea il file .env da compilare e il collegamento "Aurum" sul Desktop. Se mancano Git o Python li
# installa con winget, chiedendo conferma. Rilanciarlo non cancella nulla: aggiorna e ripara.
# Solo caratteri ASCII: Windows PowerShell 5.1 legge male gli accenti in un file senza BOM.

function Install-Aurum {
    $repo = "https://github.com/gabrieleforestieri0912-lab/Aurum.git"
    $dest = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "Aurum"
    # MetaTrader5 esiste solo per queste versioni di Python e solo per x64 (no 32 bit, no ARM).
    # shortcut: elenco a mano, aggiungi 3.15 quando esce su https://pypi.org/project/MetaTrader5/#files
    $versions = @("3.12", "3.13", "3.11", "3.14", "3.10")
    $check = "import sys, sysconfig; ok = '%d.%d' % sys.version_info[:2] in '$versions'.split() and " +
             "sysconfig.get_platform() == 'win-amd64'; print(sys.executable if ok else '')"

    function Update-SessionPath {  # dopo winget: i programmi nuovi si vedono senza riaprire PowerShell
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                    [Environment]::GetEnvironmentVariable("Path", "User")
    }

    function Install-Program($id, $name, $options = @()) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host "Manca $name e winget non c'e': installalo a mano e rilancia questo comando." -ForegroundColor Red
            return
        }
        Write-Host "Installo $name con winget (conferma se te lo chiede)..."
        winget install --id $id -e --source winget @options
        Update-SessionPath
    }

    function Test-Python($cmd, $pre = @()) {  # percorso di python.exe se va bene per MetaTrader5, altrimenti niente
        if (Get-Command $cmd -ErrorAction SilentlyContinue) { & $cmd @pre -c $check 2>$null }
    }

    function Find-Python {  # non basta "py -3": prende il Python piu' recente, anche se MetaTrader5 non c'e' ancora
        foreach ($v in $versions) {
            $dir = "Python" + $v.Replace(".", "")
            foreach ($found in @((Test-Python "py" @("-$v")),
                                 (Test-Python "$env:LOCALAPPDATA\Programs\Python\$dir\python.exe"),
                                 (Test-Python "$env:ProgramFiles\$dir\python.exe"))) {
                if ($found) { return $found }
            }
        }
        return (Test-Python "python")
    }

    Write-Host "== Installazione di Aurum in $dest" -ForegroundColor Yellow

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Install-Program "Git.Git" "Git" }
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host "Git non trovato. Installalo da https://git-scm.com/download/win e rilancia." -ForegroundColor Red
        return
    }
    $py = Find-Python
    if (-not $py) { Install-Program "Python.Python.3.12" "Python 3.12" @("--architecture", "x64"); $py = Find-Python }
    if (-not $py) {
        Write-Host "Serve Python 3.12 (Windows installer 64-bit): https://www.python.org/downloads/release/python-31210/" -ForegroundColor Red
        Write-Host "Installalo e rilancia questo comando. Puo' stare insieme agli altri Python gia' presenti." -ForegroundColor Red
        return
    }

    if (Test-Path (Join-Path $dest ".git")) {
        Write-Host "Aurum e' gia' installato: lo aggiorno."
        git -C $dest pull --ff-only
    } elseif (Test-Path $dest) {
        Write-Host "Esiste gia' una cartella $dest non scaricata con git: rinominala e rilancia." -ForegroundColor Red
        return
    } else {
        git clone $repo $dest
        if ($LASTEXITCODE -ne 0) { Write-Host "Download da GitHub non riuscito: controlla la connessione e rilancia." -ForegroundColor Red; return }
    }

    $venvPy = Join-Path $dest ".venv\Scripts\python.exe"
    if (-not (Test-Python $venvPy)) {  # manca, o e' stato creato con un Python senza MetaTrader5: si rifa'
        Write-Host "Preparo l'ambiente Python di Aurum con $py..."
        & $py -m venv --clear (Join-Path $dest ".venv")
        if ($LASTEXITCODE -ne 0) { Write-Host "Ambiente Python non creato: chiudi Aurum se e' aperto e rilancia." -ForegroundColor Red; return }
    }
    Write-Host "Installo le librerie (qualche minuto la prima volta)..."
    & $venvPy -m pip install -q -r (Join-Path $dest "requirements.txt")
    if ($LASTEXITCODE -ne 0) { Write-Host "Installazione delle librerie non riuscita: rilancia questo comando." -ForegroundColor Red; return }

    $envFile = Join-Path $dest ".env"
    if (-not (Test-Path $envFile)) { Copy-Item (Join-Path $dest ".env.example") $envFile }

    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "Aurum.lnk"))
    $link.TargetPath = Join-Path $dest "Avvia Aurum.bat"
    $link.WorkingDirectory = $dest
    $link.IconLocation = Join-Path $dest "gui\aurum.ico"
    $link.Save()

    Write-Host ""
    Write-Host "== Aurum e' installato." -ForegroundColor Green
    Write-Host "1. Si apre il file .env: metti le tue chiavi e salva (Ctrl+S). Senza MetaTrader 5 servono"
    Write-Host "   almeno TWELVEDATA_API_KEY, CAPITALE_CONTO e FONTE_DATI=online; per l'AI XKIRO_API_KEY."
    Write-Host "   Telegram e' facoltativo: crea un bot tuo con @BotFather, non usare quello di un altro."
    Write-Host "2. Avvia Aurum con il collegamento 'Aurum' sul Desktop. Si aggiorna da solo da GitHub."
    Start-Process notepad $envFile
}

Install-Aurum
