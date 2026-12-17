# Copia di sicurezza di Tabularium (database + documenti)
$ErrorActionPreference = 'Stop'
$Radice = 'C:\Tabularium'
$cfg = @{}
Get-Content "$Radice\config.env" | Where-Object { $_ -match '^[A-Za-z_]+=' } | ForEach-Object {
    $k, $v = $_ -split '=', 2; $cfg[$k.Trim()] = $v.Trim() }
$dest = "$Radice\dati\backup"
New-Item -ItemType Directory -Force -Path "$dest\db", "$dest\archivio" | Out-Null
$log = "$Radice\log\backup.log"
function Scrivi($t) { Add-Content $log ("{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm'), $t) }
try {
    $env:PGPASSWORD = $cfg['DB_PASSWORD']
    $file = "$dest\db\tabularium_{0}.dump" -f (Get-Date -Format 'yyyy-MM-dd_HHmm')
    & "$($cfg['PG_BIN'])\pg_dump.exe" -h 127.0.0.1 -p 5433 -U tabularium -Fc -f $file tabularium
    if ($LASTEXITCODE -ne 0) { throw 'pg_dump fallito' }
    Get-ChildItem "$dest\db\tabularium_*.dump" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 14 | Remove-Item -Force
    & robocopy $cfg['ARCHIVIO_PATH'] "$dest\archivio" /E /XO /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw 'copia documenti fallita' }
    $extra = $cfg['BACKUP_EXTRA']
    if ($extra -and (Test-Path (Split-Path $extra -Qualifier -ErrorAction SilentlyContinue))) {
        New-Item -ItemType Directory -Force -Path $extra | Out-Null
        & robocopy $dest $extra /E /XO /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw 'copia sul disco esterno fallita' }
        Scrivi "backup ok, copiato anche in $extra"
    } else {
        Scrivi 'backup ok'
    }
    Write-Host 'Backup completato.' -ForegroundColor Green
} catch {
    Scrivi "ERRORE: $($_.Exception.Message)"
    Write-Host "ERRORE: $($_.Exception.Message)" -ForegroundColor Red
}
