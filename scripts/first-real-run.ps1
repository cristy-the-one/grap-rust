<#
.SYNOPSIS
    Run docs/runbook-first-real-run.md sections 1 to 5 and write the section 7 report.

.DESCRIPTION
    Checks the run's rules first, then builds the graph (stub and local), generates
    the specification, and judges one recording. Every step's full output goes to
    <run>\logs\<step>.log. <run>\report.md gets only the lines the runbook says can
    be shared: step lines, status lines, counts, exit codes and durations.

    Nothing is written inside a git repository: the run folder is refused if it is
    in one. The model must be on this machine: a GRAP_LLM_BASE_URL whose host is not
    localhost, 127.0.0.1 or ::1 is refused.

    -From restarts at a later step of an existing run, e.g. after fixing the model
    server: -From generate reuses graph-out and the workspace.

.EXAMPLE
    .\scripts\first-real-run.ps1 -RunId p17-1 -ReqIf D:\corpus\spec.reqif -Dbc D:\corpus\bus.dbc `
        -Release R1 -ScopeIds REQ-A,REQ-B -Model qwen3-8b -Recording D:\logs\drive.asc
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern("^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")][string]$RunId,
    [string]$RunsRoot = "D:\grap-runs",
    [string[]]$ReqIf = @(),
    [string[]]$Dbc = @(),
    [string[]]$Arxml = @(),
    [string]$Aliases,
    [string]$JUnit,
    [string[]]$TestSource = @(),
    [switch]$KeepRejected,
    [Parameter(Mandatory)][string]$Release,
    [Parameter(Mandatory)][string[]]$ScopeIds,
    [string]$Recording,
    [string]$Model,
    [string]$BaseUrl,
    [string]$LoomJudge,
    [string]$SignalLoom = "D:\projects\signal-loom",
    [string]$Python,
    [ValidateSet("local", "stub")][string]$Provider = "local",
    [string]$StubReply,
    [ValidateSet("check", "build", "generate", "judge")][string]$From = "check",
    [switch]$SkipStubBuild
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Run = Join-Path $RunsRoot $RunId
$Order = @{ check = 0; build = 1; generate = 2; judge = 3 }
$Start = $Order[$From]

$Phase = "check"

function Stop-Run([string]$why) {
    if ($script:Phase -eq "check" -and $Start -eq 0 -and (Test-Path $Run)) {
        # Only the report and empty directories created by this invocation.
        Remove-Item -LiteralPath (Join-Path $Run "report.md") -Force -ErrorAction SilentlyContinue
        foreach ($folder in @((Join-Path $Run "logs"), (Join-Path $Run "in"), $Run)) {
            try { [System.IO.Directory]::Delete($folder) } catch { } # Leave nonempty folders alone.
        }
    }
    Add-Report "**Stopped:** $why"
    if ($script:Phase -eq "run") { Add-Scorecard }
    Write-Host "STOPPED: $why" -ForegroundColor Red
    exit 1
}

# What the run is for: generated tests that reach a pass or fail on a recording.
# A passed validation only lets a case in; it is not a result.
$Validation = "not-run"
$Judged = $false

function Add-Scorecard {
    $spec = Join-Path $Run "spec-out\specification.json"
    $verdictFile = Join-Path $Run "judge-out\verdict.json"
    $nCases = 0; $nChecked = 0
    if ($script:Validation -ne "failed" -and (Test-Path $spec)) {
        $cases = @((Get-Content $spec -Raw | ConvertFrom-Json).cases)
        $nCases = $cases.Count
        $nChecked = @($cases | Where-Object { @($_.checks).Count -gt 0 }).Count
    }
    $lines = @()
    if ($script:Judged -and (Test-Path $verdictFile)) {
        $verdict = Get-Content $verdictFile -Raw | ConvertFrom-Json
        $c = $verdict.counts
        # A case counts only when every one of its checks is approved for its sha256.
        # review_checks.py owns that hash. A missing approvals file reviews nothing.
        $reviewScript = Join-Path $Repo "scripts\review_checks.py"
        $reviewed = @(& $Py $reviewScript --run $Run --scorecard | Where-Object { $_ -ne "" })
        if ($LASTEXITCODE -ne 0) { throw "review_checks.py --scorecard failed for $Run" }
        $lines += $reviewed[0]
        $lines += $reviewed[1]
        # SL-22: an eventually pass whose expect already held before the trigger
        # did not depend on it. A loom-judge before SL-22 writes no such key.
        $checks = @($verdict.cases | ForEach-Object { @($_.checks) })
        $passes = ($checks | Measure-Object -Property pass -Sum).Sum
        if (@($checks | Where-Object { $null -eq $_.pass_already_held }).Count -gt 0) {
            $lines += "pass_already_held=n/a of $([int]$passes) check passes (loom-judge before SL-22)"
        } else {
            $held = ($checks | Measure-Object -Property pass_already_held -Sum).Sum
            $lines += "pass_already_held=$([int]$held) of $([int]$passes) check passes"
        }
        $lines += "cases_with_checks=$nChecked of $nCases"
        $lines += "not_exercised=$($c.not_exercised) not_judgeable=$($c.not_judgeable) inconclusive=$($c.inconclusive)"
    } elseif ($nCases -gt 0) {
        $lines += "verdicts=0 of $nCases cases (not judged)"
        $lines += "cases_with_checks=$nChecked of $nCases"
    } else {
        $lines += "verdicts=0 (no specification; scope $(@($settings.scope).Count) requirements)"
    }
    $lines += "validation=$($script:Validation)"
    Add-Report ""
    Add-Report "### scorecard"
    Add-Report '```'
    $lines | ForEach-Object { Add-Report $_ }
    Add-Report '```'
    Write-Host ""
    $lines | ForEach-Object { Write-Host $_ -ForegroundColor Yellow }
}

function Add-ModelHint([string]$log) {
    # grap's own error text, never requirement text: safe to match and report.
    if ((Test-Path $log) -and (Select-String -Path $log -Pattern "finish_reason='?length" -Quiet)) {
        Add-Report "The model hit its output cap (finish_reason=length), so grap refused the cut-off reply. For a reasoning model, set GRAP_LLM_EXTRA_BODY='{`"chat_template_kwargs`": {`"enable_thinking`": false}}'. Otherwise raise GRAP_LLM_MAX_TOKENS (now $(if ($env:GRAP_LLM_MAX_TOKENS) { $env:GRAP_LLM_MAX_TOKENS } else { '2048, the default' }))."
    }
}

function Add-Report([string]$text) {
    if (Test-Path $Run) { Add-Content -Path (Join-Path $Run "report.md") -Value $text -Encoding utf8 }
}

function Invoke-Step([string]$name, [string[]]$arguments, [string]$exe = $script:Py) {
    $ErrorActionPreference = "Continue"   # a native tool's stderr is output, not a terminating error
    $log = Join-Path $Run "logs\$name.log"
    Write-Host "--- $name" -ForegroundColor Cyan
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $lines = & $exe @arguments 2>&1 | ForEach-Object { "$_" }
    $code = $LASTEXITCODE
    $watch.Stop()
    $lines | Set-Content -Path $log -Encoding utf8
    $lines | ForEach-Object { Write-Host $_ }
    $secs = [math]::Round($watch.Elapsed.TotalSeconds, 1)
    return [pscustomobject]@{ Code = $code; Lines = @($lines); Seconds = $secs; Log = $log }
}

function Get-Sha([string]$path) { (Get-FileHash -Algorithm SHA256 $path).Hash.ToLower() }

function Split-Channel([string]$spec) {
    # FILE@CHANNEL -> file, "@CHANNEL" (or "")
    $at = $spec.LastIndexOf("@")
    if ($at -gt 1 -and $spec.Substring($at + 1) -match '^\d+$') {
        return @($spec.Substring(0, $at), $spec.Substring($at))
    }
    return @($spec, "")
}

# ---------------------------------------------------------------- 0. checks
if ($Python) { $Py = $Python }
elseif (Test-Path (Join-Path $Repo ".venv\Scripts\python.exe")) { $Py = Join-Path $Repo ".venv\Scripts\python.exe" }
else { $Py = "python" }

if ($Model) { $env:GRAP_LLM_MODEL = $Model }
if ($BaseUrl) { $env:GRAP_LLM_BASE_URL = $BaseUrl }

if ($Start -eq 0) {
    if (Test-Path -LiteralPath $Run) {
        Write-Host "Run $RunId already exists at $Run. Use a new -RunId, or -From to resume." -ForegroundColor Red
        exit 1
    }
    New-Item -ItemType Directory -Force (Join-Path $Run "in"), (Join-Path $Run "logs") | Out-Null
} elseif (-not (Test-Path (Join-Path $Run "report.md"))) {
    Write-Host "No run $RunId at $Run to resume." -ForegroundColor Red
    exit 1
}

Add-Report ""
Add-Report "## $RunId — $(Get-Date -Format 'yyyy-MM-dd HH:mm') (from $From)"
Add-Report ""

# The run folder must not be inside any git repository.
& git -C $Run rev-parse --show-toplevel 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { Stop-Run "the run folder $Run is inside a git repository. Use a -RunsRoot outside every repository." }

$grapCommit = (& git -C $Repo rev-parse --short HEAD).Trim()
foreach ($needed in "build_automotive_graph.py", "generate_test_spec.py", "judge_recording.py") {
    if (-not (Test-Path (Join-Path $Repo "scripts\$needed"))) { Stop-Run "scripts\$needed is missing. Pull grap-rust master." }
}
& $Py -c "import pygrap" 2>$null
if ($LASTEXITCODE -ne 0) { Stop-Run "pygrap does not import with $Py. Use the grap-rust venv (-Python)." }
$pyVersion = (& $Py --version 2>&1 | Out-String).Trim()

if ($Start -eq 0) {
    if ($ReqIf.Count -eq 0) { Stop-Run "give at least one -ReqIf." }
    if ($Dbc.Count -eq 0) { Stop-Run "give at least one -Dbc." }
    if ($TestSource.Count -and -not $JUnit) { Stop-Run "-TestSource requires -JUnit." }
    $files = @($ReqIf + $Arxml + $TestSource + @($Dbc | ForEach-Object { (Split-Channel $_)[0] }))
    foreach ($optional in $Recording, $Aliases, $JUnit) { if ($optional) { $files += $optional } }
    $names = @{}
    foreach ($f in $files) {
        if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Stop-Run "input not found: $f" }
        $name = Split-Path -Leaf $f
        if ($names.ContainsKey($name)) { Stop-Run "Input files need distinct file names." }
        $names[$name] = $true
    }
}

$modelLine = "stub (no model)"
if ($Provider -eq "local" -and $Start -le 2) {
    $base = $env:GRAP_LLM_BASE_URL
    if (-not $base) { $base = "http://127.0.0.1:11434/v1" }
    $base = $base.TrimEnd("/")
    $hostName = ([uri]$base).Host
    if ($hostName -notin @("localhost", "127.0.0.1", "::1", "[::1]")) {
        Stop-Run "the model server $hostName is not on this machine. Requirement text must not leave it."
    }
    $modelId = $env:GRAP_LLM_MODEL
    if (-not $modelId) { $modelId = "llama3.1" }
    try { $listed = @((Invoke-RestMethod "$base/models" -TimeoutSec 10).data | ForEach-Object { $_.id }) }
    catch { Stop-Run "no model server answers at $base/models. Start it (scripts\serve-bonsai.ps1) and retry." }
    if ($modelId -notin $listed) { Stop-Run "model '$modelId' is not served at $base. It lists: $($listed -join ', '). Pass -Model." }
    $maxTokens = $env:GRAP_LLM_MAX_TOKENS
    if (-not $maxTokens) { $maxTokens = "2048 (default)" }
    $modelLine = "$modelId at $hostName, max_tokens $maxTokens"
}

if ($Start -le 3 -and ($Recording -or $Start -eq 3)) {
    if (-not $LoomJudge) { $LoomJudge = Join-Path $SignalLoom "target\release\loom-judge.exe" }
    if (-not (Test-Path $LoomJudge)) {
        $manifest = Join-Path $SignalLoom "Cargo.toml"
        if (-not (Test-Path (Join-Path $SignalLoom "crates\loom-judge"))) { Stop-Run "no crates\loom-judge in $SignalLoom. Pull signal-loom main." }
        Write-Host "--- building loom-judge (once)" -ForegroundColor Cyan
        $ErrorActionPreference = "Continue"
        & cargo build --release -p loom-judge --manifest-path $manifest
        $ErrorActionPreference = "Stop"
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $LoomJudge)) { Stop-Run "loom-judge did not build." }
    }
}

# Inputs are copied into the run folder, so the run is self-contained.
if ($Start -eq 0) {
    foreach ($f in $files) { Copy-Item -LiteralPath $f -Destination (Join-Path $Run "in") }
    $settings = [ordered]@{
        reqif = @($ReqIf | ForEach-Object { Split-Path -Leaf $_ })
        arxml = @($Arxml | ForEach-Object { Split-Path -Leaf $_ })
        dbc = @($Dbc | ForEach-Object { $p = Split-Channel $_; (Split-Path -Leaf $p[0]) + $p[1] })
        recording = $(if ($Recording) { Split-Path -Leaf $Recording } else { $null })
        aliases = $(if ($Aliases) { Split-Path -Leaf $Aliases })
        junit = $(if ($JUnit) { Split-Path -Leaf $JUnit })
        testSource = @($TestSource | ForEach-Object { Split-Path -Leaf $_ })
        release = $Release
        scope = @($ScopeIds | ForEach-Object { $_ -split "," } | Where-Object { $_ })
    }
    $settings | ConvertTo-Json | Set-Content (Join-Path $Run "run.json") -Encoding utf8
}
$settings = Get-Content (Join-Path $Run "run.json") -Raw | ConvertFrom-Json
$in = Join-Path $Run "in"

$Phase = "run"
Add-Report "- grap-rust $grapCommit, $pyVersion, model: $modelLine"
if ($Start -eq 0) {
    Add-Report "- inputs: $(@($settings.reqif).Count) ReqIF, $(@($settings.dbc).Count) DBC, $(@($settings.arxml).Count) ARXML, recording: $(if ($settings.recording) { 'yes' } else { 'no' }); scope: $(@($settings.scope).Count) requirements"
    foreach ($file in $files) {
        $name = Split-Path -Leaf $file
        if ($name) { Add-Content (Join-Path $Run "inputs.sha256") "$(Get-Sha (Join-Path $in $name))  $name" -Encoding utf8 }
    }
}

# ---------------------------------------------------------------- 3. build
function Build-Args([string]$out, [string]$provider) {
    $a = @((Join-Path $Repo "scripts\build_automotive_graph.py"))
    foreach ($n in @($settings.reqif)) { if ($n) { $a += @("--reqif", (Join-Path $in $n)) } }
    foreach ($n in @($settings.arxml)) { if ($n) { $a += @("--arxml", (Join-Path $in $n)) } }
    foreach ($n in @($settings.dbc)) { if ($n) { $a += @("--dbc", (Join-Path $in (Split-Channel $n)[0])) } }
    if ($settings.aliases) { $a += @("--aliases", (Join-Path $in $settings.aliases)) }
    if ($settings.junit) { $a += @("--junit", (Join-Path $in $settings.junit)) }
    foreach ($n in $settings.testSource) { $a += @("--test-source", (Join-Path $in $n)) }
    $a += @("--release", $settings.release, "--out", (Join-Path $Run $out), "--provider", $provider)
    return $a
}

function Report-Build($result, [string]$label) {
    Add-Report ""
    Add-Report "### build ($label): exit $($result.Code), $($result.Seconds) s"
    Add-Report '```'
    $result.Lines | Where-Object { $_ -match '^step \d' } | ForEach-Object { Add-Report $_ }
    Add-Report '```'
}

if ($Start -le 1) {
    if ($Provider -eq "local" -and -not $SkipStubBuild) {
        $r = Invoke-Step "build-stub" (Build-Args "graph-stub" "stub")
        Report-Build $r "stub"
        if ($r.Code -ne 0) { Stop-Run "the stub build failed. See logs\build-stub.log." }
        $check = Invoke-Step "preflight" @((Join-Path $Repo "scripts\generate_test_spec.py"),
            "--preflight", "--graph", (Join-Path $Run "graph-stub"),
            "--scope-ids", (@($settings.scope) -join ","))
        Add-Report "Stub context check exit $($check.Code)"
        if ($check.Code -ne 0) { Stop-Run "Check the selected requirements in logs\preflight.log." }
    }
    $r = Invoke-Step "build" (Build-Args "graph-out" $Provider)
    Report-Build $r $Provider
    if ($r.Code -ne 0) { Add-ModelHint $r.Log; Stop-Run "the $Provider build failed. See logs\build.log." }
}

# ---------------------------------------------------------------- 4. generate
$specPath = Join-Path $Run "spec-out\specification.json"
if ($Start -le 2) {
    if ($Provider -eq "stub" -and -not $StubReply) { Stop-Run "the stub provider needs -StubReply to generate. Resume with -From generate." }
    $a = @((Join-Path $Repo "scripts\generate_test_spec.py"),
        "--graph", (Join-Path $Run "graph-out"), "--workspace", (Join-Path $Run "ws"),
        "--run-id", $RunId, "--scope-ids", (@($settings.scope) -join ","),
        "--provider", $Provider, "--out", (Join-Path $Run "spec-out"))
    if ($Provider -eq "stub") { $a += @("--stub-reply", $StubReply) }
    if ($KeepRejected) { $a += @("--keep-rejected", (Join-Path $Run "rejected")) }
    $r = Invoke-Step "generate" $a
    Add-Report ""
    Add-Report "### generate: exit $($r.Code), $($r.Seconds) s"
    # The summary lines are lower-case key=value counts. A traceback line starts with a
    # capital or a space, and a line with a quote could carry text: neither is kept.
    $status = $r.Lines |
        Where-Object { $_ -notmatch '^(scope|case)=' } |
        Where-Object { ($_ -cmatch '^[a-z_][a-z_0-9-]*[ =]' -or $_ -match "^$([regex]::Escape($RunId)) ") -and $_ -notmatch "[`"']" } |
        ForEach-Object { $_ -replace [regex]::Escape($Run), '<run>' }
    Add-Report '```'
    $status | ForEach-Object { Add-Report $_ }
    Add-Report '```'
    $Validation = $(if ($r.Code -eq 0) { "passed" } else { "failed" })
    if ($r.Code -ne 0) {
        if (-not $status) { Add-Report "The script crashed. The last line of logs\generate.log names the error: read it before sharing it." }
        Add-ModelHint $r.Log
        Stop-Run "generation did not produce a specification."
    }
}

# ---------------------------------------------------------------- 5. judge
if ($Start -le 3) {
    if (-not $settings.recording) {
        Add-Report ""
        Add-Report "No recording given, so section 5 was not run."
    } else {
        $a = @((Join-Path $Repo "scripts\judge_recording.py"),
            "--spec", $specPath, "--spec-id", $RunId,
            "--log", (Join-Path $in $settings.recording))
        foreach ($n in @($settings.dbc)) { $p = Split-Channel $n; $a += @("--dbc", ((Join-Path $in $p[0]) + $p[1])) }
        $a += @("--loom-judge", $LoomJudge, "--run-id", $RunId,
            "--workspace", (Join-Path $Run "ws"), "--out", (Join-Path $Run "judge-out"))
        $r = Invoke-Step "judge" $a
        Add-Report ""
        Add-Report "### judge: exit $($r.Code), $($r.Seconds) s"
        Add-Report '```'
        $shown = $r.Lines | Where-Object { $_ -notmatch '^\s*(Traceback|File ")' }
        $shown | ForEach-Object { Add-Report ($_ -replace [regex]::Escape($Run), '<run>') }
        Add-Report '```'
        $Judged = ($r.Code -eq 0)
        if ($r.Code -ne 0) { Stop-Run "judging exited $($r.Code). Exit 2 is loom-judge refusing; 1 is a start, crash or import failure." }
    }
}

if ($Start -gt 2) { $Validation = "passed-earlier" }
Add-Scorecard
Add-Report ""
Add-Report "Done."
Write-Host ""
Write-Host "Report: $(Join-Path $Run 'report.md')" -ForegroundColor Green
