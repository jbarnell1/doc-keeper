# Publish Doc Keeper on the tailnet (tailnet only, nothing on Funnel).
# Needs an ELEVATED PowerShell (or an admin SSH session from Termius): tailscale refuses serve
# changes from a normal shell on this box because the existing config serves static files.
#
#   powershell -ExecutionPolicy Bypass -File C:\doc_keeper\deploy\owner\tailscale-serve.ps1
#
# Safe to re-run. Leaves /studio, /listener, :10000-10012 and the :8443 Funnel untouched.
$ErrorActionPreference = 'Stop'

# Phone app: https://gpu-desktop.example.ts.net/docs/  (Tailscale strips /docs; ADR-002)
tailscale serve --bg --https=443 --set-path /docs http://127.0.0.1:8021

# Vault desktop UI: https://gpu-desktop.example.ts.net:10020  (ADR-011, ADR-017)
tailscale serve --bg --https=10020 http://127.0.0.1:8020

# Launcher: https://gpu-desktop.example.ts.net/  lists every app (ADR-040). A plain file
# served by Tailscale itself: no app process to run, and no manifest, so it never claims the
# other apps' links. /docs, /studio and /listener keep their own, longer, paths.
tailscale serve --bg --https=443 --set-path / "C:\doc_keeper\deploy\launcher\index.html"

tailscale serve status
