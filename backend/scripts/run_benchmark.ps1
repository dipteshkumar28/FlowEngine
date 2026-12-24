param(
  [ValidateRange(15, 120)][int]$DurationSeconds = 40,
  [ValidateRange(2, 12)][int]$Users = 8
)
$ErrorActionPreference = 'Stop'
$backend = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$root = (Resolve-Path (Join-Path $backend '..')).Path
$composePath = Join-Path $backend 'infrastructure/benchmark/compose.yml'
$localRoot = Join-Path $backend 'infrastructure/local'
$pythonPath = Join-Path $backend '.venv/Scripts/python.exe'
$locustPath = Join-Path $PSScriptRoot 'locustfile.py'
$seedPath = Join-Path $PSScriptRoot 'seed_benchmark.py'
$reports = Join-Path $localRoot ('benchmark-' + [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss'))
$drive = (Get-Item -LiteralPath $root).PSDrive.Name

function Assert-Resources {
  if ((Get-PSDrive -Name $drive).Free -lt 6GB) {
    throw 'Benchmark stopped because the workspace drive has less than 6 GiB free.'
  }
  $machine = Get-CimInstance Win32_OperatingSystem
  if ($machine.FreePhysicalMemory -lt 786432) {
    throw 'Benchmark stopped because the host has less than 768 MiB free RAM.'
  }
}

function Compose-Benchmark {
  & docker compose -f $composePath @args
  if ($LASTEXITCODE -ne 0) { throw 'The isolated benchmark Compose command failed.' }
}

function Read-RunStats($prefix, $started, $ended, $samples, $workers) {
  $workerSamples = @($samples | Where-Object { $_.Kind -eq 'worker' })
  $workerCpu = @($workerSamples | Group-Object At | ForEach-Object { ($_.Group | Measure-Object -Property CPU -Sum).Sum })
  $workerMem = @($workerSamples | Group-Object At | ForEach-Object { ($_.Group | Measure-Object -Property MiB -Sum).Sum })
  $apiSamples = @($samples | Where-Object { $_.Kind -eq 'backend' })
  $queueSamples = @($samples | Where-Object { $_.Kind -eq 'queue' })
  $stats = Import-Csv -LiteralPath ($prefix + '_stats.csv')
  $flow = $stats | Where-Object { $_.Name -eq 'Workflow end-to-end' } | Select-Object -First 1
  $submit = $stats | Where-Object { $_.Name -eq 'Submit execution' } | Select-Object -First 1
  if (-not $flow -or -not $submit) { throw 'Locust produced no workflow samples.' }
  $successful = [int]$flow.'Request Count' - [int]$flow.'Failure Count'
  [PSCustomObject]@{
    Workers = $workers
    Successful = $successful
    Attempts = [int]$flow.'Request Count'
    Failures = [int]$flow.'Failure Count'
    FailurePercent = [math]::Round(100 * [int]$flow.'Failure Count' / [int]$flow.'Request Count', 2)
    WorkflowPerSecond = [math]::Round($successful / ($ended - $started).TotalSeconds, 3)
    WorkflowP50ms = [double]$flow.'50%'
    WorkflowP95ms = [double]$flow.'95%'
    WorkflowP99ms = [double]$flow.'99%'
    SubmitP50ms = [double]$submit.'50%'
    SubmitP95ms = [double]$submit.'95%'
    SubmitP99ms = [double]$submit.'99%'
    OutboxPeak = ($queueSamples | Measure-Object -Property Outbox -Maximum).Maximum
    StreamPeak = ($queueSamples | Measure-Object -Property Stream -Maximum).Maximum
    WorkerAverageCpuPercent = [math]::Round(($workerCpu | Measure-Object -Average).Average, 2)
    WorkerPeakMemoryMiB = [math]::Round(($workerMem | Measure-Object -Maximum).Maximum, 2)
    ApiAverageCpuPercent = [math]::Round(($apiSamples | Measure-Object -Property CPU -Average).Average, 2)
    ApiPeakMemoryMiB = [math]::Round(($apiSamples | Measure-Object -Property MiB -Maximum).Maximum, 2)
    Samples = @($queueSamples).Count
  }
}

function Memory-MiB($notation) {
  $first = ($notation -split '/')[0].Trim()
  if ($first -match '^([0-9.]+)(GiB|MiB|KiB|B)$') {
    $value = [double]$Matches[1]
    switch ($Matches[2]) { 'GiB' { return 1024 * $value }; 'MiB' { return $value }; 'KiB' { return $value / 1024 }; 'B' { return $value / 1MB } }
  }
  throw "Unexpected Docker memory unit."
}

Assert-Resources
New-Item -ItemType Directory -Path $reports -ErrorAction Stop | Out-Null
& $pythonPath $seedPath --prepare
if ($LASTEXITCODE -ne 0) { throw 'Could not configure the isolated benchmark.' }
$results = @()
try {
  Compose-Benchmark up -d --wait --wait-timeout 90 --scale worker=1
  foreach ($workers in @(1, 2)) {
    Assert-Resources
    Compose-Benchmark up -d --wait --wait-timeout 90 --scale "worker=$workers"
    & $pythonPath $seedPath
    if ($LASTEXITCODE -ne 0) { throw 'Could not seed the isolated benchmark workflow.' }
    $credentials = Get-Content (Join-Path $localRoot 'benchmark-session.json') -Raw | ConvertFrom-Json
    $prefix = Join-Path $reports ("workers-" + $workers)
    $argsText = "-m locust -f `"$locustPath`" --headless --users $Users --spawn-rate 4 --run-time ${DurationSeconds}s --stop-timeout 12 --csv `"$prefix`" --only-summary"
    $started = [DateTime]::UtcNow
    $load = Start-Process -FilePath $pythonPath -ArgumentList $argsText -PassThru -WindowStyle Hidden -RedirectStandardOutput ($prefix + '.log') -RedirectStandardError ($prefix + '.err')
    $samples = @()
    try {
      $ids = Compose-Benchmark ps -q backend worker
      while (-not $load.HasExited) {
        Assert-Resources
        if (([DateTime]::UtcNow - $started).TotalSeconds -gt ($DurationSeconds + 30)) { throw 'Benchmark exceeded its time limit.' }
        $stamp = [DateTime]::UtcNow.ToString('o')
        foreach ($line in (& docker stats --no-stream --format '{{json .}}' @ids)) {
          $stat = $line | ConvertFrom-Json
          $kind = if ($stat.Name -match '-worker-') { 'worker' } else { 'backend' }
          $samples += [PSCustomObject]@{ Kind=$kind; At=$stamp; CPU=[double]($stat.CPUPerc.TrimEnd('%')); MiB=Memory-MiB $stat.MemUsage }
        }
        $response = Invoke-WebRequest -UseBasicParsing -Uri 'http://localhost:18100/metrics' -Headers @{Authorization=('Bearer ' + $credentials.metrics_token)} -TimeoutSec 6
        if ($response.Content -notmatch '(?m)^flowengine_dependency_up\{dependency="postgres"\} 1\.0$' -or
          $response.Content -notmatch '(?m)^flowengine_dependency_up\{dependency="redis"\} 1\.0$') {
          throw 'A benchmark dependency became unavailable.'
        }
        $outboxLine = [regex]::Match($response.Content, '(?m)^flowengine_outbox_pending ([0-9.]+)$')
        $streamLine = [regex]::Match($response.Content, '(?m)^flowengine_redis_stream_length\{stream="tasks"\} ([0-9.]+)$')
        if ($outboxLine.Success -and $streamLine.Success) {
          $samples += [PSCustomObject]@{ Kind='queue'; At=$stamp; Outbox=[double]$outboxLine.Groups[1].Value; Stream=[double]$streamLine.Groups[1].Value }
        }
        Start-Sleep -Milliseconds 600
        $load.Refresh()
      }
    } finally {
      $load.Refresh()
      if (-not $load.HasExited) { Stop-Process -Id $load.Id }
    }
    $ended = [DateTime]::UtcNow
    $samples | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath ($prefix + '-resources.json')
    $result = Read-RunStats $prefix $started $ended $samples $workers
    $results += $result
    $result | ConvertTo-Json -Compress
    if ($result.FailurePercent -gt 10) { throw 'The isolated workflow load exceeded its failure budget.' }
  }
  $results | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $reports 'summary.json')

  # Use only the disposable PostgreSQL container and its temporary filesystem.
  Compose-Benchmark exec -T postgres pg_dump -U flowengine -d flowengine -Fc -f /tmp/flowengine-benchmark.dump
  Compose-Benchmark exec -T postgres createdb -U flowengine flowengine_restored
  Compose-Benchmark exec -T postgres pg_restore -U flowengine --exit-on-error -d flowengine_restored /tmp/flowengine-benchmark.dump
  $query = "SELECT (SELECT version_num FROM alembic_version) || '/' || (SELECT count(*) FROM workflows) || '/' || (SELECT count(*) FROM executions);"
  $original = Compose-Benchmark exec -T postgres psql -U flowengine -d flowengine -Atc $query
  $restored = Compose-Benchmark exec -T postgres psql -U flowengine -d flowengine_restored -Atc $query
  if ($original -ne $restored) { throw 'Backup and restore verification did not match.' }
  "Backup/restore revision/workflows/executions: $restored" | Tee-Object -FilePath (Join-Path $reports 'restore.txt')
  "Benchmark evidence: $reports"
} finally {
  Compose-Benchmark stop
}

