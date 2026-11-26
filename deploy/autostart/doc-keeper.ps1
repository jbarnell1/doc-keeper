# Doc Keeper boot step. Dot-sourced by C:\pwa-autostart\start-pwas.ps1 (which defines Log) so it
# runs from the existing "Scripture PWAs (boot)" task, before anyone logs in. Idempotent.
#   1. Vault: `pl.sh up` (a no-op until Docker runs inside WSL; Docker Desktop starts at login).
#   2. Keeper: `keeper.sh up` is the one launch path (ADR-010); it skips if already healthy.
function DocKeeper-Up {
    (wsl -d Ubuntu -e bash -lc "curl -fsS -m 3 http://127.0.0.1:8021/healthz >/dev/null && echo up" 2>$null) -eq 'up'
}

wsl -d Ubuntu -e bash -lc "/mnt/c/doc_keeper/deploy/paperless/pl.sh up >/dev/null 2>&1" 2>$null
$dkOk = $false
for ($i = 1; $i -le 5; $i++) {
    if (DocKeeper-Up) { Log "Doc Keeper: up (try $i)"; $dkOk = $true; break }
    wsl -d Ubuntu -e bash -lc "/mnt/c/doc_keeper/deploy/keeper.sh up >/dev/null 2>&1" 2>$null
    Start-Sleep -Seconds 4
    if (DocKeeper-Up) { Log "Doc Keeper: launched (try $i)"; $dkOk = $true; break }
    Log "Doc Keeper: not up yet (try $i) - retrying"
    Start-Sleep -Seconds 8
}
if (-not $dkOk) { Log 'Doc Keeper: FAILED after retries' }
