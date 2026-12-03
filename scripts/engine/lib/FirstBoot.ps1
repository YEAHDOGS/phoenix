# Phoenix engine: the first-boot script.
#
# Commands: setup-script, harden-options. See docs/FIRST-BOOT.md.
#
# One self-contained PowerShell 5.1 script that installs Chocolatey and the
# chosen apps, and optionally runs a pinned third-party hardening script. It
# runs three ways: by hand on any PC, from the answer file at first logon
# (config.firstBoot.enabled), or from a test VM. It needs nothing from the
# Phoenix kit, and it records what it did in C:\ProgramData\Phoenix\firstboot.json.

$script:PhxFirstBootMarker = '# phoenix-firstboot v1'

function Get-PhxSourcesRoot { Join-Path (Get-PhxKitRoot) 'config\sources' }

function Get-PhxHardenSource {
    $p = Join-Path (Get-PhxSourcesRoot) 'sos-harden.json'
    if (-not (Test-Path -LiteralPath $p)) { throw "Hardening source not found: $p" }
    $s = Read-PhxJson $p
    if (([string]$s['commit']) -notmatch '^[0-9a-f]{40}$') { throw 'sos-harden.json: commit must be a full 40-character commit id.' }
    if (([string]$s['zipSha256']) -notmatch '^[0-9a-f]{64}$') { throw 'sos-harden.json: zipSha256 must be a SHA-256.' }
    if (([string]$s['repo']) -notmatch '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$') { throw 'sos-harden.json: repo must be owner/name.' }
    if (([string]$s['script']) -notmatch '^[A-Za-z0-9._-]+\.ps1$') { throw 'sos-harden.json: script must be a .ps1 file name.' }
    foreach ($o in @($s['options'])) {
        if (([string]$o['name']) -notmatch '^[A-Za-z][A-Za-z0-9]*$') { throw "sos-harden.json: option name '$($o['name'])' is not a parameter name." }
    }
    $s
}

function Invoke-PhxHardenOptions([hashtable]$A) {
    $s = Get-PhxHardenSource
    [ordered]@{
        id = $s['id']; name = $s['name']; description = $s['description']; homepage = $s['homepage']; license = $s['license']
        repo = $s['repo']; commit = $s['commit']
        options = @($s['options'] | ForEach-Object {
                [ordered]@{ name = $_['name']; group = $_['group']; label = $_['label']; why = $_['why']; default = [bool]$_['default']; risk = $(if ($_['risk']) { $_['risk'] } else { 'safe' }) }
            })
    }
}

# A Chocolatey package id, as the community feed allows them.
function Test-PhxChocoId([string]$Id) { $Id -match '^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$' }

function ConvertTo-PhxPsLiteral([string]$Text) { "'" + $Text.Replace("'", "''") + "'" }

# The hardening choices as a full, explicit set: every option the source lists
# is passed, true or false, so the script's own "everything on" defaults never apply.
function Resolve-PhxHardenChoices($Harden) {
    if (-not ($Harden -is [System.Collections.IDictionary]) -or -not $Harden['enabled']) { return $null }
    $s = Get-PhxHardenSource
    $picked = $Harden['options']
    $out = [ordered]@{}
    foreach ($o in @($s['options'])) {
        $name = [string]$o['name']
        $val = [bool]$o['default']
        if ($picked -is [System.Collections.IDictionary]) {
            foreach ($k in @($picked.Keys)) { if ($k -ieq $name) { $val = [bool]$picked[$k] } }
        }
        $out[$name] = $val
    }
    if (@($out.Values | Where-Object { $_ }).Count -eq 0) { return $null }
    @{ source = $s; choices = $out }
}

function New-PhxFirstBootScript([string[]]$Apps, $Harden, [int]$WaitMinutes = 10, [string]$ReportUrl = '') {
    if ($ReportUrl -and $ReportUrl -notmatch '^https?://[A-Za-z0-9.\-:\[\]]+(/[A-Za-z0-9._~/\-?=&%]*)?$') { throw "reportUrl '$ReportUrl' is not a plain http or https address." }
    foreach ($a in $Apps) { if (-not (Test-PhxChocoId $a)) { throw "'$a' is not a Chocolatey package id." } }
    $appList = if ($Apps.Count -gt 0) { '@(' + ((@($Apps | ForEach-Object { ConvertTo-PhxPsLiteral $_ })) -join ', ') + ')' } else { '@()' }
    $h = Resolve-PhxHardenChoices $Harden
    $hardenBlock = "`$harden = `$null"
    if ($h) {
        $pairs = @($h.choices.Keys | ForEach-Object { "    $_ = `$$(([string]$h.choices[$_]).ToLower())" }) -join "`r`n"
        $hardenBlock = @"
`$harden = @{
  Repo = $(ConvertTo-PhxPsLiteral ([string]$h.source['repo']))
  Commit = $(ConvertTo-PhxPsLiteral ([string]$h.source['commit']))
  ZipSha256 = $(ConvertTo-PhxPsLiteral ([string]$h.source['zipSha256']))
  Script = $(ConvertTo-PhxPsLiteral ([string]$h.source['script']))
  Options = [ordered]@{
$pairs
  }
}
"@
    }
    $head = @"
$($script:PhxFirstBootMarker)
# Made by Phoenix on $((Get-Date).ToUniversalTime().ToString('yyyy-MM-dd HH:mm')) UTC.
# Installs Chocolatey, then each app below at its latest version$(if ($h) { ', then runs the pinned hardening script' }).
# Run it elevated. It can be run again: apps already installed are left alone.
# What it did: C:\ProgramData\Phoenix\firstboot.json  Log: C:\ProgramData\Phoenix\logs\firstboot-setup.log
`$apps = $appList
`$waitMinutes = $WaitMinutes
`$reportUrl = $(if ($ReportUrl) { ConvertTo-PhxPsLiteral $ReportUrl } else { '$null' })
$hardenBlock
"@
    # The body is literal: nothing below is filled in by Phoenix.
    # The body is scripts/engine/firstboot.body.ps1, kept as a file so the Linux engine
    # (phoenix.py) makes the very same script from it.
    $body = ([IO.File]::ReadAllText((Join-Path $PhxEngineRoot 'firstboot.body.ps1'), [Text.Encoding]::UTF8)).TrimEnd()
    ($head.TrimEnd() + "`r`n" + $body) -replace "(?<!`r)`n", "`r`n"
}

# The apps and hardening choices a config asks for at first boot.
function Get-PhxFirstBootPlan([hashtable]$Config) {
    $fb = $Config['firstBoot']
    if (-not ($fb -is [System.Collections.IDictionary])) { $fb = @{} }
    $apps = @()
    if (-not ($fb.Contains('choco') -and $fb['choco'] -eq $false)) {
        $src = if ($fb['apps']) { $fb['apps'] } else { $Config['apps'] }
        $apps = @($src | Where-Object { $_ } | ForEach-Object { [string]$_ } | Select-Object -Unique)
    }
    @{
        enabled = [bool]$fb['enabled']
        apps = [string[]]$apps
        harden = $fb['harden']
        waitMinutes = $(if ($fb['waitMinutes']) { [int]$fb['waitMinutes'] } else { 10 })
        reportUrl = [string]$fb['reportUrl']
    }
}

function Invoke-PhxSetupScript([hashtable]$A) {
    $apps = $null; $harden = $null; $wait = 10; $report = ''
    if ($A.Contains('apps')) {
        $apps = [string[]]@($A['apps'] | Where-Object { $_ } | ForEach-Object { [string]$_ } | Select-Object -Unique)
        $harden = $A['harden']
        if ($A['waitMinutes']) { $wait = [int]$A['waitMinutes'] }
        $report = [string]$A['reportUrl']
    } else {
        $plan = Get-PhxFirstBootPlan (Get-PhxConfig $A['configPath'])
        $apps = $plan.apps; $harden = $plan.harden; $wait = $plan.waitMinutes; $report = $plan.reportUrl
    }
    $script = New-PhxFirstBootScript $apps $harden $wait $report
    $bytes = [Text.Encoding]::UTF8.GetBytes($script)
    $sha = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-', '').ToLower()
    $out = $null
    if ($A['outPath']) {
        $out = [IO.Path]::GetFullPath([string]$A['outPath'])
        $dir = Split-Path -Parent $out
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        [IO.File]::WriteAllText($out, $script, [Text.UTF8Encoding]::new($false))
    }
    $h = Resolve-PhxHardenChoices $harden
    [ordered]@{
        script = $script; sha256 = $sha; bytes = $bytes.Length; outPath = $out
        apps = @($apps)
        harden = $(if ($h) { @($h.choices.Keys | Where-Object { $h.choices[$_] }) } else { @() })
    }
}
