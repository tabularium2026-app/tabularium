# Condivide in rete la cartella «in-arrivo» di Tabularium (v3.3), per salvarci file dagli altri PC
# di casa o dallo scanner («scansione su cartella»). Accesso solo all'utente Windows indicato.
$ErrorActionPreference = 'Stop'
$Cartella = 'C:\Tabularium\dati\in-arrivo'
$Nome = 'Tabularium-in-arrivo'
New-Item -ItemType Directory -Force -Path $Cartella | Out-Null
$utente = (Get-CimInstance Win32_ComputerSystem).UserName
if (-not $utente) { $utente = "$env:USERDOMAIN\$env:USERNAME" }
Write-Host ''
Write-Host "Condivido $Cartella come \\$env:COMPUTERNAME\$Nome" -ForegroundColor Cyan
Write-Host "Potra' scriverci solo l'utente: $utente (con la sua password di Windows)."
$r = Read-Host 'Confermi? (S/N)'
if ($r -notmatch '^[sSyY]') { Write-Host 'Annullato.'; return }
try {
    if (Get-SmbShare -Name $Nome -ErrorAction SilentlyContinue) { Remove-SmbShare -Name $Nome -Force }
    New-SmbShare -Name $Nome -Path $Cartella -ChangeAccess $utente -Description 'Tabularium: documenti in arrivo' | Out-Null
    & icacls $Cartella /grant "${utente}:(OI)(CI)M" | Out-Null
    Enable-NetFirewallRule -DisplayGroup 'Condivisione file e stampanti' -ErrorAction SilentlyContinue
    Enable-NetFirewallRule -DisplayGroup 'File and Printer Sharing' -ErrorAction SilentlyContinue
    Write-Host ''
    Write-Host 'Fatto.' -ForegroundColor Green
    Write-Host "Dagli altri PC: Esplora file, barra dell'indirizzo:  \\$env:COMPUTERNAME\$Nome"
    Write-Host "Se il nome non funziona, usa l'indirizzo IP del PC (per esempio \\192.168.1.200\$Nome)."
    Write-Host "I file salvati li' entrano in Tabularium entro un minuto."
} catch {
    Write-Host "ERRORE: $($_.Exception.Message)" -ForegroundColor Red
}
