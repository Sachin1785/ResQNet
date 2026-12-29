<#
ResQNet SOS mesh: compile the custom ONE classes and run every experiment x protocol x run index in ONE
batch mode, with resume and per-run logs. Windows PowerShell 5.1 or PowerShell 7 (same behaviour as
run_batch.sh).

  powershell -ExecutionPolicy Bypass -File sos-mesh-research\run_batch.ps1 [options]

Options:
  -Experiments a,b   experiments from one\experiments.tsv (default: all)
  -Protocols p,q     only these protocol files (default: as listed per experiment)
  -Runs "0-2,10"     run indices, 0-based (default: 0..ResQNet.nrofRuns-1)
  -Jobs N            parallel ONE processes (default 1)
  -Xmx 2g            JVM heap per run
  -CompileOnly / -NoCompile / -Force / -DryRun / -List

Environment: ONE_DIR (default sos-mesh-research\sim), OUT_ROOT (default results\paper-mesh\one).
A run counts as done when its ResQNetReport contains "meta,complete,1". Runs are appended to
<OUT_ROOT>\batch.log.
#>
param(
    [string[]]$Experiments = @(),
    [string[]]$Protocols = @(),
    [string]$Runs = "",
    [int]$Jobs = 1,
    [string]$Xmx = "2g",
    [switch]$CompileOnly,
    [switch]$NoCompile,
    [switch]$Force,
    [switch]$DryRun,
    [switch]$List
)
$ErrorActionPreference = "Stop"

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$OneDir = if ($env:ONE_DIR) { $env:ONE_DIR } else { Join-Path $Here "sim" }
$OutRoot = if ($env:OUT_ROOT) { $env:OUT_ROOT } else { Join-Path $Repo "results\paper-mesh\one" }
$SettingsDir = Join-Path $Here "one\settings"
$Manifest = Join-Path $Here "one\experiments.tsv"
$AllProtocols = "epidemic,flood_hop,spray_wait,prophet,maxprop,direct,gossip_v1,resqnet"
$AblationProtocols = "resqnet,resqnet_no_priorities,resqnet_no_copy_budget,resqnet_no_gateway_score,resqnet_no_priority_buffer,resqnet_no_battery_roles,resqnet_no_adaptive_density,resqnet_no_duty_cycle,resqnet_no_acks"

function Write-Log([string]$msg) { Write-Host ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg) }
function ConvertTo-JvmPath([string]$p) { return ($p -replace '\\', '/') }
function Split-List([string[]]$items) {
    $out = @()
    foreach ($i in $items) { foreach ($x in ($i -split ',')) { if ($x.Trim()) { $out += $x.Trim() } } }
    return ,$out
}

function Get-ManifestRows {
    $rows = @()
    foreach ($line in Get-Content $Manifest) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith('#')) { continue }
        $f = $t -split '\s+'
        if ($f.Count -ge 3) { $rows += ,@{ Name = $f[0]; Files = $f[1]; Protocols = $f[2] } }
    }
    return ,$rows
}

function Get-Experiment([string]$name) {
    foreach ($r in (Get-ManifestRows)) { if ($r.Name -eq $name) { return $r } }
    throw "unknown experiment '$name' (see $Manifest)"
}

function Get-ExpProtocols($row) {
    switch ($row.Protocols) {
        "all" { return ,($AllProtocols -split ',') }
        "ablations" { return ,($AblationProtocols -split ',') }
        default { return ,($row.Protocols -split ',') }
    }
}

function Get-ExpSettingsFiles($row) {
    $files = @((Join-Path $SettingsDir "common.txt"))
    foreach ($f in ($row.Files -split ',')) {
        $p = Join-Path $SettingsDir ($f -replace '/', '\')
        if (-not (Test-Path $p)) { throw "missing settings file $p" }
        $files += $p
    }
    return ,$files
}

function Get-NrofRuns($row) {
    $n = 1
    foreach ($f in (Get-ExpSettingsFiles $row)) {
        foreach ($line in Get-Content $f) {
            if ($line -match '^\s*ResQNet\.nrofRuns\s*=\s*(\d+)') { $n = [int]$Matches[1] }
        }
    }
    return $n
}

function Expand-Runs([string]$list, [int]$n) {
    $out = @()
    if (-not $list) { for ($i = 0; $i -lt $n; $i++) { $out += $i }; return ,$out }
    foreach ($part in ($list -split ',')) {
        if ($part -match '^(\d+)-(\d+)$') { $a = [int]$Matches[1]; $b = [int]$Matches[2] }
        else { $a = [int]$part; $b = $a }
        for ($i = $a; $i -le $b -and $i -lt $n; $i++) { $out += $i }
    }
    return ,$out
}

function Invoke-Compile {
    if (-not (Test-Path (Join-Path $OneDir "src\core"))) {
        throw "ONE not found at $OneDir. Clone it first: git clone https://github.com/akeranen/the-one.git `"$OneDir`""
    }
    if (-not (Get-Command javac -ErrorAction SilentlyContinue)) { throw "javac not found (install JDK 17 or 21)" }
    $target = Join-Path $OneDir "target"
    New-Item -ItemType Directory -Force $target | Out-Null
    Push-Location $OneDir
    try {
        if (-not (Test-Path (Join-Path $target ".one_compiled"))) {
            Write-Log "compiling ONE sources in $OneDir (once)"
            $srcRoot = (Resolve-Path "src").Path
            $list = Get-ChildItem -Recurse -Filter *.java -Path src |
                Where-Object { $_.FullName -notlike (Join-Path $srcRoot "test\*") } |
                ForEach-Object { '"' + (ConvertTo-JvmPath $_.FullName) + '"' }
            [System.IO.File]::WriteAllLines((Join-Path $target ".one_sources.txt"), [string[]]$list)
            & javac -nowarn -encoding UTF-8 -d target -cp "lib/*" -sourcepath src "@target/.one_sources.txt"
            if ($LASTEXITCODE -ne 0) { throw "compiling ONE failed" }
            New-Item -ItemType File -Force (Join-Path $target ".one_compiled") | Out-Null
        }
        Write-Log "compiling ResQNet classes"
        $custom = @(Get-ChildItem -Recurse -Filter *.java -Path (Join-Path $Here "one") | Sort-Object FullName |
            ForEach-Object { '"' + (ConvertTo-JvmPath $_.FullName) + '"' })
        $custom += '"' + (ConvertTo-JvmPath (Join-Path $Here "SosMeshRouter.java")) + '"'
        [System.IO.File]::WriteAllLines((Join-Path $target ".resqnet_sources.txt"), [string[]]$custom)
        & javac -encoding UTF-8 -Xlint:-options -d target -cp "target;lib/*" -sourcepath src "@target/.resqnet_sources.txt"
        if ($LASTEXITCODE -ne 0) { throw "compiling ResQNet classes failed" }
        Write-Log "compile OK"
    } finally { Pop-Location }
}

# One run as a self-contained script block (also used by background jobs).
$RunOne = {
    param($Exp, $Proto, [int]$Idx, $SettingsFiles, $ProtocolFile, $OneDir, $OutRoot, $Xmx, [bool]$Force, [bool]$DryRun)
    $tag = "run{0:D3}" -f $Idx
    $dir = Join-Path $OutRoot "$Exp\runs\$Proto\$tag"
    $scen = "${Exp}__${Proto}__${tag}"
    $report = Join-Path $dir "${scen}_ResQNetReport.txt"
    if (-not $Force -and (Test-Path $report) -and (Select-String -Path $report -Pattern '^meta,complete,1' -Quiet)) {
        return "skip  $Exp $Proto $Idx (complete)"
    }
    New-Item -ItemType Directory -Force $dir | Out-Null
    $jvmDir = ($dir -replace '\\', '/')
    $override = Join-Path $dir "override.txt"
    $lines = @("## per-run override written by run_batch.ps1", "Scenario.name = $scen",
        "Report.reportDir = $jvmDir/", "ResQNet.experiment = $Exp")
    [System.IO.File]::WriteAllLines($override, [string[]]$lines)
    $args2 = @()
    foreach ($f in $SettingsFiles) { $args2 += ($f -replace '\\', '/') }
    $args2 += ($ProtocolFile -replace '\\', '/')
    $args2 += ($override -replace '\\', '/')
    [System.IO.File]::WriteAllLines((Join-Path $dir "settings_files.txt"), [string[]]$args2)
    $b = "{0}:{0}" -f ($Idx + 1)
    $javaArgs = @("-Xmx$Xmx", "-cp", "target;lib/*", "core.DTNSim", "-b", $b) + $args2
    if ($DryRun) { return "(cd $OneDir) java " + ($javaArgs -join ' ') }
    $log = Join-Path $dir "run.log"
    $t0 = Get-Date
    $p = Start-Process -FilePath "java" -ArgumentList ($javaArgs | ForEach-Object { '"' + $_ + '"' }) `
        -WorkingDirectory $OneDir -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $log -RedirectStandardError (Join-Path $dir "run.err.log")
    $secs = [int]((Get-Date) - $t0).TotalSeconds
    $ok = ($p.ExitCode -eq 0) -and (Test-Path $report) -and (Select-String -Path $report -Pattern '^meta,complete,1' -Quiet)
    $status = if ($ok) { "ok" } else { "FAIL" }
    $line = "{0} {1} {2} {3} {4} {5}s" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:ss"), $status, $Exp, $Proto, $Idx, $secs
    $mutex = New-Object System.Threading.Mutex($false, "ResQNetBatchLog")
    [void]$mutex.WaitOne()
    try { Add-Content -Path (Join-Path $OutRoot "batch.log") -Value $line } finally { $mutex.ReleaseMutex() }
    return "$status $Exp $Proto $Idx ($secs s)"
}

# ----------------------------------------------------------------------------------------------- main
if ($List) {
    foreach ($r in (Get-ManifestRows)) {
        "{0}  runs/protocol={1}  protocols={2}  files={3}" -f $r.Name, (Get-NrofRuns $r), ((Get-ExpProtocols $r) -join ','), $r.Files
    }
    exit 0
}
if (-not $NoCompile -and -not $DryRun) { Invoke-Compile }
if ($CompileOnly) { exit 0 }
if (-not $DryRun -and -not (Get-Command java -ErrorAction SilentlyContinue)) { throw "java not found" }
New-Item -ItemType Directory -Force $OutRoot | Out-Null

$expNames = Split-List $Experiments
if ($expNames.Count -eq 0) { $expNames = @((Get-ManifestRows) | ForEach-Object { $_.Name }) }
$protoFilter = Split-List $Protocols
$tasks = @()
foreach ($e in $expNames) {
    $row = Get-Experiment $e
    $files = Get-ExpSettingsFiles $row
    $n = Get-NrofRuns $row
    foreach ($proto in (Get-ExpProtocols $row)) {
        if ($protoFilter.Count -gt 0 -and -not ($protoFilter -contains $proto)) { continue }
        $pfile = Join-Path $SettingsDir "protocols\$proto.txt"
        if (-not (Test-Path $pfile)) { throw "missing protocol file $pfile" }
        foreach ($i in (Expand-Runs $Runs $n)) {
            $tasks += ,@{ Exp = $e; Proto = $proto; Idx = $i; Files = $files; PFile = $pfile }
        }
    }
}
Write-Log ("{0} runs queued (jobs={1}, out={2})" -f $tasks.Count, $Jobs, $OutRoot)

if ($Jobs -le 1 -or $DryRun) {
    foreach ($t in $tasks) {
        & $RunOne $t.Exp $t.Proto $t.Idx $t.Files $t.PFile $OneDir $OutRoot $Xmx ([bool]$Force) ([bool]$DryRun)
    }
} else {
    $running = @()
    foreach ($t in $tasks) {
        while (@($running | Where-Object { $_.State -eq 'Running' }).Count -ge $Jobs) {
            $done = Wait-Job -Job $running -Any
            Receive-Job -Job $done
            Remove-Job -Job $done
            $running = @($running | Where-Object { $_.Id -ne $done.Id })
        }
        $running += Start-Job -ScriptBlock $RunOne -ArgumentList $t.Exp, $t.Proto, $t.Idx, $t.Files, $t.PFile, $OneDir, $OutRoot, $Xmx, ([bool]$Force), $false
    }
    if ($running.Count -gt 0) {
        Wait-Job -Job $running | Out-Null
        Receive-Job -Job $running
        Remove-Job -Job $running
    }
}
Write-Log "done. batch.log: $(Join-Path $OutRoot 'batch.log')"
