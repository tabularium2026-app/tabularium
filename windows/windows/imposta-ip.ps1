# Imposta l'indirizzo fisso del computer nella rete di casa.
# v1.2: l'indirizzo non e' piu' fisso a 192.168.178.200 ma viene proposto nella rete del router
# (stesse prime tre cifre del router, ultima cifra 200), con la possibilita' di sceglierne un altro.
$Ultima = 200
$cfg = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } | Select-Object -First 1
if (-not $cfg) { Write-Host 'Non trovo una connessione di rete attiva con accesso al router.' -ForegroundColor Red; return }
$ip  = $cfg.IPv4Address[0]
$gw  = $cfg.IPv4DefaultGateway.NextHop
$pre = $ip.PrefixLength
if ($pre -ne 24) {
    Write-Host "La rete di casa ha una forma insolita (/$pre). Per sicurezza non cambio nulla:" -ForegroundColor Red
    Write-Host "riserva un indirizzo a questo computer direttamente dal router (DHCP statico)."
    return
}
$b = [Net.IPAddress]::Parse($gw).GetAddressBytes()
$rete = "$($b[0]).$($b[1]).$($b[2])"

function Occupato([string]$indirizzo) {
    if ($indirizzo -eq $ip.IPAddress) { return $false }
    if (Test-Connection -ComputerName $indirizzo -Count 1 -Quiet -ErrorAction SilentlyContinue) { return $true }
    $n = Get-NetNeighbor -IPAddress $indirizzo -ErrorAction SilentlyContinue |
         Where-Object { $_.State -in 'Reachable','Stale','Delay','Probe','Permanent' }
    return [bool]$n
}

Write-Host ''
Write-Host "Connessione:       $($cfg.InterfaceAlias)"
Write-Host "Indirizzo attuale: $($ip.IPAddress)"
Write-Host "Router:            $gw"
Write-Host ''
while ($true) {
    $Nuovo = "$rete.$Ultima"
    if ($Nuovo -eq $gw) { Write-Host "$Nuovo e' l'indirizzo del router." -ForegroundColor Red }
    elseif (Occupato $Nuovo) { Write-Host "$Nuovo sembra gia' usato da un altro apparecchio." -ForegroundColor Red }
    else { Write-Host "Indirizzo proposto: $Nuovo" -ForegroundColor Yellow; break }
    $r = Read-Host "Scrivi un'altra ultima cifra (2-254), oppure niente per annullare"
    if (-not $r) { Write-Host 'Annullato.'; return }
    if ($r -notmatch '^\d{1,3}$' -or [int]$r -lt 2 -or [int]$r -gt 254) { Write-Host 'Numero non valido.'; continue }
    $Ultima = [int]$r
}
Write-Host ''
Write-Host 'IMPORTANTE: nel router controlla che questo indirizzo non rientri tra quelli distribuiti in automatico (DHCP),'
Write-Host 'oppure riservalo a questo computer. Il controllo qui sopra vede solo gli apparecchi accesi in questo momento.'
$r = Read-Host "Scrivi SI per usare $Nuovo, oppure un'altra ultima cifra"
if ($r -match '^\d{1,3}$' -and [int]$r -ge 2 -and [int]$r -le 254) {
    $Nuovo = "$rete.$r"
    if ($Nuovo -eq $gw -or (Occupato $Nuovo)) { Write-Host "$Nuovo non e' libero. Non cambio nulla." -ForegroundColor Red; return }
    if ((Read-Host "Scrivi SI per usare $Nuovo") -ne 'SI') { Write-Host 'Annullato.'; return }
} elseif ($r -ne 'SI') { Write-Host 'Annullato.'; return }

$i = $cfg.InterfaceIndex
$dns = @((Get-DnsClientServerAddress -InterfaceIndex $i -AddressFamily IPv4).ServerAddresses)
if (-not $dns -or $dns.Count -eq 0) { $dns = @($gw) }
Set-NetIPInterface -InterfaceIndex $i -Dhcp Disabled
Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false
Remove-NetRoute -InterfaceIndex $i -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
New-NetIPAddress -InterfaceIndex $i -IPAddress $Nuovo -PrefixLength $pre -DefaultGateway $gw | Out-Null
Set-DnsClientServerAddress -InterfaceIndex $i -ServerAddresses $dns
Start-Sleep -Seconds 3
Write-Host ''
Write-Host "Fatto. Il computer ora risponde all'indirizzo $Nuovo" -ForegroundColor Green
Write-Host "Dal telefono: http://$($Nuovo):8080"
Write-Host "Per tornare all'indirizzo automatico: Impostazioni di Windows > Rete > Modifica assegnazione IP > Automatico (DHCP)."
