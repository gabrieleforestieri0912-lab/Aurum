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
    $check = "import sys, struct; print(sys.version_info >= (3, 10) and struct.calcsize('P') == 8)"

    function Update-SessionPath {  # dopo winget: i programmi nuovi si vedono senza riaprire PowerShell
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                    [Environment]::GetEnvironmentVariable("Path", "User")
    }

    function Install-Program($id, $name) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host "Manca $name e winget non c'e': installalo a mano e rilancia questo comando." -ForegroundColor Red
            return
        }
        Write-Host "Installo $name con winget (conferma se te lo chiede)..."
        winget install --id $id -e --source winget
        Update-SessionPath
    }

    function Find-Python {  # Python 3.10+ a 64 bit (MetaTrader 5 esiste solo a 64 bit)
        foreach ($cmd in @("py", "python")) {
            if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { continue }
            $pre = @(); if ($cmd -eq "py") { $pre = @("-3") }
            $ok = & $cmd @pre -c $check 2>$null
            if ($ok -eq "True") { return (& $cmd @pre -c "import sys; print(sys.executable)") }
        }
        return $null
    }

    Write-Host "== Installazione di Aurum in $dest" -ForegroundColor Yellow

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Install-Program "Git.Git" "Git" }
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host "Git non trovato. Installalo da https://git-scm.com/download/win e rilancia." -ForegroundColor Red
        return
    }
    $py = Find-Python
    if (-not $py) { Install-Program "Python.Python.3.12" "Python 3.12"; $py = Find-Python }
    if (-not $py) {
        Write-Host "Python 3.10+ a 64 bit non trovato. Installalo da https://www.python.org/downloads/windows/" -ForegroundColor Red
        Write-Host "(spunta 'Add python.exe to PATH') e rilancia questo comando." -ForegroundColor Red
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
    if (-not (Test-Path $venvPy)) {
        Write-Host "Preparo l'ambiente Python di Aurum..."
        & $py -m venv (Join-Path $dest ".venv")
    }
    Write-Host "Installo le librerie (qualche minuto la prima volta)..."
    & $venvPy -m pip install -q -r (Join-Path $dest "requirements.txt")
    if ($LASTEXITCODE -ne 0) { Write-Host "Installazione delle librerie non riuscita: rilancia questo comando." -ForegroundColor Red; return }

    $envFile = Join-Path $dest ".env"
    if (-not (Test-Path $envFile)) { Copy-Item (Join-Path $dest ".env.example") $envFile }

    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "Aurum.lnk"))
    $link.TargetPath = Join-Path $dest "Avvia Aurum.bat"
    $link.WorkingDirectory = $dest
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
