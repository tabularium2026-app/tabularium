# Tabularium per Windows - installazione e aggiornamento
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Radice  = 'C:\Tabularium'
$Porta   = 8080
$Sorgente = Split-Path -Parent $PSScriptRoot      # cartella dove e' stato estratto lo zip
$Versione = (Get-Content (Join-Path $Sorgente 'VERSIONE.txt') -TotalCount 1)

function Titolo($t) { Write-Host ''; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t)     { Write-Host "   $t" -ForegroundColor Green }
function Esegui($exe, $argomenti) {
    & $exe @argomenti
    if ($LASTEXITCODE -ne 0) { throw "Comando fallito ($LASTEXITCODE): $exe" }
}
function Casuale($n) { $b = New-Object byte[] ($n / 2); [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); (($b | ForEach-Object { $_.ToString('x2') }) -join '') }
function Cerca($lista) { foreach ($p in $lista) { $r = Get-Item $p -ErrorAction SilentlyContinue | Select-Object -Last 1; if ($r) { return $r.FullName } }; return $null }

New-Item -ItemType Directory -Force -Path "$Radice\log" | Out-Null
Start-Transcript -Path "$Radice\log\installa.log" -Append | Out-Null

try {
    Write-Host ''
    Write-Host "  TABULARIUM - $Versione" -ForegroundColor Yellow
    Write-Host '  Installazione guidata: non serve fare nulla, solo aspettare.' 
    Write-Host '  Ci vogliono 10-15 minuti e serve la connessione a Internet.'

    $aggiorna = Test-Path "$Radice\config.env"
    if ($aggiorna) { Write-Host '  Trovata una installazione esistente: la aggiorno senza toccare i documenti.' -ForegroundColor Yellow }

    # ---------------------------------------------------------- 1. programmi necessari
    Titolo '1/8  Controllo i programmi necessari'
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "Manca 'winget' (Programma di installazione app di Windows). Apri il Microsoft Store, cerca 'Programma di installazione app', aggiornalo e rilancia INSTALLA.BAT."
    }
    $comuni = @('-e', '--silent', '--accept-package-agreements', '--accept-source-agreements')

    $pyPercorsi = @('C:\Program Files\Python312\python.exe', 'C:\Program Files\Python313\python.exe',
                    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe")
    $python = Cerca $pyPercorsi
    if (-not $python) {
        Write-Host '   Installo Python...'
        & winget install --id Python.Python.3.12 --scope machine @comuni | Out-Null
        $python = Cerca $pyPercorsi
        if (-not $python) { throw 'Python non risulta installato. Riprova a lanciare INSTALLA.BAT.' }
    }
    Ok "Python: $python"

    $pgBin = Cerca @('C:\Program Files\PostgreSQL\17\bin', 'C:\Program Files\PostgreSQL\18\bin', 'C:\Program Files\PostgreSQL\16\bin')
    $serviziPg = Get-Service -Name 'postgresql-tabularium' -ErrorAction SilentlyContinue
    $pgPassSuper = $null
    if (-not $serviziPg) {
        Write-Host '   Installo il database (PostgreSQL)... ci vuole qualche minuto.'
        $pgPassSuper = Casuale 24
        Set-Content "$Radice\pgsuper.txt" -Value $pgPassSuper -Encoding ASCII
        & icacls "$Radice\pgsuper.txt" /inheritance:r /grant:r 'SYSTEM:(F)' 'Administrators:(F)' | Out-Null
        $override = "--mode unattended --unattendedmodeui none --superpassword $pgPassSuper --serverport 5433 --servicename postgresql-tabularium --enable-components server,commandlinetools"
        & winget install --id PostgreSQL.PostgreSQL.17 @comuni --override $override | Out-Null
        $serviziPg = Get-Service -Name 'postgresql-tabularium' -ErrorAction SilentlyContinue
        if (-not $serviziPg) { throw 'PostgreSQL non risulta installato. Guarda il file C:\Tabularium\log\installa.log e riprova.' }
        $pgBin = Cerca @('C:\Program Files\PostgreSQL\17\bin')
    }
    if (-not $pgBin) { $pgBin = Cerca @('C:\Program Files\PostgreSQL\*\bin') }
    if (-not $pgBin) { throw 'Non trovo la cartella di PostgreSQL.' }
    Ok "PostgreSQL: $pgBin"

    $tess = Cerca @('C:\Program Files\Tesseract-OCR\tesseract.exe', 'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe')
    if (-not $tess) {
        Write-Host '   Installo il programma di lettura dei testi (Tesseract)...'
        & winget install --id UB-Mannheim.TesseractOCR @comuni | Out-Null
        $tess = Cerca @('C:\Program Files\Tesseract-OCR\tesseract.exe', 'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe')
        if (-not $tess) { throw 'Tesseract non risulta installato. Riprova a lanciare INSTALLA.BAT.' }
    }
    Ok "Tesseract: $tess"

    # ---------------------------------------------------------- 2. cartelle e lingua italiana
    Titolo '2/8  Preparo le cartelle e la lingua italiana'
    foreach ($d in 'app', 'dati\archivio', 'dati\cache', 'dati\backup', 'dati\in-arrivo', 'log', 'tessdata') {
        New-Item -ItemType Directory -Force -Path "$Radice\$d" | Out-Null
    }
    foreach ($lingua in 'ita', 'eng') {
        $f = "$Radice\tessdata\$lingua.traineddata"
        if (-not (Test-Path $f) -or (Get-Item $f).Length -lt 1000000) {
            Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/tesseract-ocr/tessdata_fast/raw/main/$lingua.traineddata" -OutFile $f
        }
    }
    Ok 'Lingua italiana pronta.'

    # ---------------------------------------------------------- 3. fermo la vecchia versione
    Titolo '3/8  Copio il programma'
    Stop-ScheduledTask -TaskName 'Tabularium' -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -like "$Radice\venv\*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Start-Sleep -Seconds 2
    $stessa = ([IO.Path]::GetFullPath($Sorgente).TrimEnd('\') -ieq [IO.Path]::GetFullPath($Radice).TrimEnd('\'))
    if ($stessa) {
        Write-Host '   (Lo zip e'' stato estratto gia'' in C:\Tabularium: non copio il programma.)'
        New-Item -ItemType Directory -Force -Path "$Radice\app\windows" | Out-Null
        Copy-Item "$Sorgente\windows\*" "$Radice\app\windows\" -Force
    } else {
        & robocopy "$Sorgente\app" "$Radice\app" /MIR /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
        New-Item -ItemType Directory -Force -Path "$Radice\app\windows" | Out-Null
        Copy-Item "$Sorgente\windows\*" "$Radice\app\windows\" -Force
        Copy-Item "$Sorgente\VERSIONE.txt" "$Radice\VERSIONE.txt" -Force
    }
    foreach ($f in 'LICENSE.txt', 'TERZE-PARTI.txt') {
        if ((Test-Path "$Sorgente\$f") -and -not $stessa) { Copy-Item "$Sorgente\$f" "$Radice\$f" -Force }
    }
    Ok 'Programma copiato.'

    # ---------------------------------------------------------- 4. ambiente Python
    Titolo '4/8  Preparo Python (qualche minuto)'
    if (-not (Test-Path "$Radice\venv\Scripts\pythonw.exe")) { Esegui $python @('-m', 'venv', "$Radice\venv") }
    $pip = "$Radice\venv\Scripts\python.exe"
    $riuscito = $false
    foreach ($tentativo in 1..3) {
        & $pip -m pip install --disable-pip-version-check -q -r "$Radice\app\requirements.txt"
        if ($LASTEXITCODE -eq 0) { $riuscito = $true; break }
        Write-Host "   Riprovo ($tentativo)..." -ForegroundColor Yellow
        Start-Sleep -Seconds 5
    }
    if (-not $riuscito) { throw 'Non riesco a scaricare i componenti di Python. Controlla la connessione a Internet e rilancia INSTALLA.BAT.' }
    Ok 'Componenti installati.'

    # ---------------------------------------------------------- 5. database e impostazioni
    if (-not $aggiorna) {
        Titolo '5/8  Creo il database e le impostazioni'
        if (-not $pgPassSuper -and (Test-Path "$Radice\pgsuper.txt")) { $pgPassSuper = (Get-Content "$Radice\pgsuper.txt" -TotalCount 1).Trim() }
        if (-not $pgPassSuper) {
            $pgPassSuper = Read-Host 'Il database esisteva gia'': scrivi la sua password di amministratore (utente postgres)'
        }
        $env:PGPASSWORD = $pgPassSuper
        $psql = "$pgBin\psql.exe"
        $dbPass = Casuale 24
        $base = @('-h', '127.0.0.1', '-p', '5433', '-U', 'postgres', '-v', 'ON_ERROR_STOP=1')
        Esegui $psql ($base + @('-c', 'DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = ''tabularium'') THEN CREATE ROLE tabularium LOGIN; END IF; END $$'))
        Esegui $psql ($base + @('-c', "ALTER ROLE tabularium PASSWORD '$dbPass'"))
        $esiste = & $psql ($base + @('-t', '-A', '-c', "SELECT 1 FROM pg_database WHERE datname = 'tabularium'"))
        if (-not $esiste) { Esegui $psql ($base + @('-c', 'CREATE DATABASE tabularium OWNER tabularium')) }
        Esegui $psql @('-h', '127.0.0.1', '-p', '5433', '-U', 'postgres', '-c', "ALTER SYSTEM SET listen_addresses = 'localhost'")
        Restart-Service 'postgresql-tabularium'
        Remove-Item Env:\PGPASSWORD

        Write-Host ''
        Write-Host '   Scegli la password per entrare in Tabularium (utente: admin).' -ForegroundColor Yellow
        Write-Host '   Almeno 8 caratteri. Scrivila su un foglio e conservala.'
        while ($true) {
            $p1 = Read-Host '   Password' -AsSecureString
            $p2 = Read-Host '   Ripeti la password' -AsSecureString
            $a = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p1))
            $b = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p2))
            if ($a.Length -lt 8) { Write-Host '   Troppo corta, riprova.' -ForegroundColor Red; continue }
            if ($a -ne $b)       { Write-Host '   Le due password non coincidono, riprova.' -ForegroundColor Red; continue }
            break
        }
        $segreto = Casuale 48
        $cfg = @(
            '# Impostazioni di Tabularium - non condividere questo file',
            "DATABASE_URL=postgresql://tabularium:$dbPass@127.0.0.1:5433/tabularium",
            "DB_PASSWORD=$dbPass",
            "ARCHIVIO_PATH=$Radice\dati\archivio",
            "CACHE_PATH=$Radice\dati\cache",
            'TAB_USER=admin',
            "TAB_PASSWORD=$a",
            "TAB_SECRET=$segreto",
            "TAB_PORT=$Porta",
            "TESSERACT_CMD=$tess",
            "TESSDATA_PREFIX=$Radice\tessdata",
            "PG_BIN=$pgBin",
            '# Cartella di una chiavetta o disco esterno per una seconda copia dei backup (facoltativo)',
            'BACKUP_EXTRA='
        )
        [IO.File]::WriteAllLines("$Radice\config.env", $cfg, (New-Object Text.UTF8Encoding($false)))
        & icacls "$Radice\config.env" /inheritance:r /grant:r 'SYSTEM:(F)' 'Administrators:(F)' | Out-Null
        Ok 'Database e impostazioni pronti.'
    } else {
        Titolo '5/8  Impostazioni esistenti mantenute'
    }

    # ---------------------------------------------------------- 6. firewall
    Titolo '6/8  Apro la porta per il telefono'
    Get-NetFirewallRule -DisplayName 'Tabularium' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName 'Tabularium' -Direction Inbound -Protocol TCP -LocalPort $Porta -Action Allow -Profile Any | Out-Null
    Ok "Porta $Porta aperta nella rete di casa."

    # ---------------------------------------------------------- 7. avvio automatico e backup
    Titolo '7/8  Imposto l''avvio automatico e i backup'
    $impo = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $utenteSistema = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest

    $az = New-ScheduledTaskAction -Execute "$Radice\venv\Scripts\pythonw.exe" -Argument "`"$Radice\app\run.py`"" -WorkingDirectory "$Radice\app"
    Register-ScheduledTask -TaskName 'Tabularium' -Action $az -Trigger (New-ScheduledTaskTrigger -AtStartup) `
        -Principal $utenteSistema -Settings $impo -Force | Out-Null

    $azB = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Radice\app\windows\backup.ps1`""
    Register-ScheduledTask -TaskName 'Tabularium Backup' -Action $azB -Trigger (New-ScheduledTaskTrigger -Daily -At '12:30') `
        -Principal $utenteSistema -Settings $impo -Force | Out-Null
    Ok 'Avvio automatico con Windows attivo. Backup ogni giorno alle 12:30.'

    # ---------------------------------------------------------- 8. avvio e collegamenti
    Titolo '8/8  Avvio Tabularium'
    Start-ScheduledTask -TaskName 'Tabularium'
    $pronto = $false
    foreach ($i in 1..60) {
        try {
            $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Porta/healthz" -TimeoutSec 3
            if ($r.StatusCode -eq 200) { $pronto = $true; break }
        } catch { }
        Start-Sleep -Seconds 2
    }
    if (-not $pronto) {
        Write-Host '   Tabularium non risponde. Ultime righe del registro:' -ForegroundColor Red
        if (Test-Path "$Radice\log\tabularium.log") { Get-Content "$Radice\log\tabularium.log" -Tail 25 }
        throw 'Tabularium non e'' partito. Mandami le righe qui sopra.'
    }

    $desk = [Environment]::GetFolderPath('CommonDesktopDirectory')
    $ico = "$Radice\app\static\favicon.ico"
    Set-Content "$desk\Tabularium.url" -Encoding ASCII -Value "[InternetShortcut]`r`nURL=http://localhost:$Porta/`r`nIconFile=$ico`r`nIconIndex=0"
    Set-Content "$desk\Tabularium - collega il telefono.url" -Encoding ASCII -Value "[InternetShortcut]`r`nURL=http://localhost:$Porta/telefono`r`nIconFile=$ico`r`nIconIndex=0"

    Write-Host ''
    Write-Host '  ===================================================' -ForegroundColor Green
    Write-Host "   FATTO! Tabularium $Versione e' installato." -ForegroundColor Green
    Write-Host '   Sul desktop trovi l''icona "Tabularium".' -ForegroundColor Green
    Write-Host '   Parte da solo ogni volta che accendi il computer.' -ForegroundColor Green
    Write-Host '  ===================================================' -ForegroundColor Green
    Start-Process "http://localhost:$Porta/"
}
catch {
    Write-Host ''
    Write-Host "ERRORE: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Il registro completo e' in $Radice\log\installa.log" -ForegroundColor Red
}
finally {
    Stop-Transcript | Out-Null
}
