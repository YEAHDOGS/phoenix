$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
$data = Join-Path $env:ProgramData 'Phoenix'
$logs = Join-Path $data 'logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$log = Join-Path $logs 'firstboot-setup.log'
$statePath = Join-Path $data 'firstboot.json'
function Write-SetupLog([string]$m) {
  $line = '{0:s} {1}' -f (Get-Date), $m
  Add-Content -LiteralPath $log -Value $line
  Write-Host $line
}
$state = [ordered]@{ started = (Get-Date).ToUniversalTime().ToString('s') + 'Z'; finished = $null; ok = $false; network = $false; chocolatey = $null; apps = @(); harden = $null; error = $null }
function Save-SetupState {
  $json = ConvertTo-Json -InputObject $state -Depth 6
  [IO.File]::WriteAllText($statePath, $json, (New-Object Text.UTF8Encoding $false))
  if (-not $reportUrl) { return }
  # Tell whoever asked how it is going. Never holds the setup up for long.
  try {
    $body = [Text.Encoding]::UTF8.GetBytes($json)
    $req = [Net.WebRequest]::Create($reportUrl)
    $req.Method = 'POST'; $req.ContentType = 'application/json'; $req.Timeout = 5000; $req.ContentLength = $body.Length
    $stream = $req.GetRequestStream(); $stream.Write($body, 0, $body.Length); $stream.Close()
    $req.GetResponse().Close()
  } catch { }
}
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  if ($PSCommandPath) {
    Write-Host 'Asking for administrator rights...'
    Start-Process -FilePath powershell.exe -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $PSCommandPath + '"'))
    return
  }
  $state.error = 'Not run as administrator.'; Save-SetupState
  Write-SetupLog 'This script has to run as administrator. Nothing was done.'
  return
}
Save-SetupState
try {
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072
  $deadline = (Get-Date).AddMinutes($waitMinutes)
  while ($true) {
    try {
      $tcp = New-Object Net.Sockets.TcpClient
      $tcp.Connect('community.chocolatey.org', 443)
      $tcp.Close()
      $state.network = $true
      break
    } catch {
      if ((Get-Date) -gt $deadline) { break }
      Write-SetupLog 'Waiting for the internet...'
      Start-Sleep -Seconds 10
    }
  }
  if (-not $state.network) { throw "No internet after $waitMinutes minutes. Connect, then run this script again." }

  $choco = Join-Path $env:ProgramData 'chocolatey\bin\choco.exe'
  if (-not (Test-Path -LiteralPath $choco)) {
    Write-SetupLog 'Installing Chocolatey.'
    $installer = (New-Object Net.WebClient).DownloadString('https://community.chocolatey.org/install.ps1')
    Invoke-Expression $installer *>&1 | ForEach-Object { Add-Content -LiteralPath $log -Value ([string]$_) }
  }
  if (-not (Test-Path -LiteralPath $choco)) { throw 'Chocolatey did not install. See the log.' }
  $state.chocolatey = ((& $choco --version) | Select-Object -First 1)
  Write-SetupLog "Chocolatey $($state.chocolatey) is ready."
  Save-SetupState

  $done = New-Object System.Collections.ArrayList
  foreach ($app in $apps) {
    Write-SetupLog "Installing $app."
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $out = & $choco install $app -y --no-progress --limit-output 2>&1
    $code = $LASTEXITCODE
    $sw.Stop()
    foreach ($l in @($out | Select-Object -Last 12)) { Add-Content -LiteralPath $log -Value "  [$app] $l" }
    # 1641 and 3010 mean "installed, restart wanted".
    $ok = ($code -eq 0 -or $code -eq 1641 -or $code -eq 3010)
    $version = $null
    $listed = & $choco list --limit-output --exact $app 2>$null
    foreach ($l in @($listed)) { if ([string]$l -match '^[^|]+\|(.+)$') { $version = $Matches[1] } }
    [void]$done.Add([ordered]@{ id = $app; ok = $ok; exit = $code; version = $version; seconds = [int]$sw.Elapsed.TotalSeconds; restart = ($code -eq 1641 -or $code -eq 3010) })
    $state.apps = @($done.ToArray())
    Save-SetupState
    Write-SetupLog "$app $(if ($ok) { 'installed' } else { 'FAILED' }) (exit $code, $([int]$sw.Elapsed.TotalSeconds) s)."
  }

  if ($harden) {
    $on = @($harden.Options.Keys | Where-Object { $harden.Options[$_] })
    Write-SetupLog "Hardening: $($harden.Repo) at $($harden.Commit), $($on.Count) parts."
    $h = [ordered]@{ repo = $harden.Repo; commit = $harden.Commit; ok = $false; options = $on; error = $null }
    try {
      $work = Join-Path $data 'sources'
      New-Item -ItemType Directory -Force -Path $work | Out-Null
      $zip = Join-Path $work 'harden.zip'
      (New-Object Net.WebClient).DownloadFile("https://github.com/$($harden.Repo)/archive/$($harden.Commit).zip", $zip)
      $got = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
      if ($got -ne $harden.ZipSha256) { throw "The download does not match the pinned copy (got $got). Not running it." }
      $dest = Join-Path $work 'harden'
      if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
      Expand-Archive -LiteralPath $zip -DestinationPath $dest -Force
      $entry = Get-ChildItem -LiteralPath $dest -Recurse -Filter $harden.Script | Select-Object -First 1
      if (-not $entry) { throw "$($harden.Script) is not in the download." }
      # -Command, not -File: Windows PowerShell 5.1 hands -File arguments over as text,
      # and the script's [bool] parameters refuse the text "$false".
      $call = "& '" + $entry.FullName.Replace("'", "''") + "'"
      foreach ($k in $harden.Options.Keys) { $call += (' -{0}:${1}' -f $k, ([string]$harden.Options[$k]).ToLower()) }
      $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', ('"' + $call + '; exit $LASTEXITCODE"'))
      $hlog = Join-Path $logs 'firstboot-harden.log'
      $p = Start-Process -FilePath powershell.exe -ArgumentList $argList -WorkingDirectory $entry.DirectoryName -Wait -PassThru -RedirectStandardOutput $hlog -WindowStyle Hidden
      $h.ok = ($p.ExitCode -eq 0)
      if (-not $h.ok) { $h.error = "exit $($p.ExitCode)" }
      Write-SetupLog "Hardening finished (exit $($p.ExitCode)). Its output: $hlog. Restart the PC for all of it to apply."
    } catch {
      $h.error = $_.Exception.Message
      Write-SetupLog "Hardening did not run: $($h.error)"
    }
    $state.harden = $h
  }
  $state.ok = (@($state.apps | Where-Object { -not $_.ok }).Count -eq 0) -and (-not $state.harden -or $state.harden.ok)
} catch {
  $state.error = $_.Exception.Message
  Write-SetupLog "Stopped: $($state.error)"
}
$state.finished = (Get-Date).ToUniversalTime().ToString('s') + 'Z'
Save-SetupState
Write-SetupLog "Done. $(@($state.apps | Where-Object { $_.ok }).Count) of $($apps.Count) apps installed."
