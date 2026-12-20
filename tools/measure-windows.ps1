# 仅在本机运行可信版本，测量独立宿主的端到端启动和峰值工作集。
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PreviousZip,
    [Parameter(Mandatory = $true)][string]$CurrentZip,
    [ValidateRange(3,31)][ValidateScript({ $_ % 2 -eq 1 })][int]$Runs = 7,
    [string]$OutputPath = ''
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$root = (New-Item -ItemType Directory -Force -Path (Join-Path (Split-Path -Parent $PSScriptRoot) 'target')).FullName
$work = Join-Path $root ('2RPM 测量 ' + [guid]::NewGuid().ToString('N'))
$originalWeb = $env:WEBVIEW2_USER_DATA_FOLDER
$originalPath = $env:Path

# 统计单个 Windows 进程，排除独立的 WebView2 浏览器和子程序。
function Measure-RpmProcess([string]$File, [string]$Arguments) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $File
    $start.WorkingDirectory = $work
    $start.Arguments = $Arguments
    $start.UseShellExecute = $false
    $start.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $app = [Diagnostics.Process]::Start($start)
    try {
        $peak = 0L
        while (-not $app.WaitForExit(1)) {
            $app.Refresh()
            if (-not $app.HasExited) { $peak = [Math]::Max($peak, $app.PeakWorkingSet64) }
            if ($watch.Elapsed.TotalSeconds -gt 40) { $app.Kill(); throw '测试超时。' }
        }
        $watch.Stop()
        if ($app.ExitCode -ne 0) { throw "测试退出码 $($app.ExitCode)" }
        return [pscustomobject]@{ Milliseconds = $watch.Elapsed.TotalMilliseconds; PeakBytes = $peak }
    } finally {
        $app.Dispose()
    }
}

try {
    $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
    $results = foreach ($label in @('before', 'after')) {
        $zip = if ($label -eq 'before') { $PreviousZip } else { $CurrentZip }
        $zip = (Resolve-Path -LiteralPath $zip).Path
        $folder = Join-Path $work $label
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $folder)
        $env:WEBVIEW2_USER_DATA_FOLDER = Join-Path $work "web-$label"
        $size = (Get-ChildItem -LiteralPath $folder -Recurse -File -Force | Measure-Object Length -Sum).Sum
        $config = Join-Path $folder 'config.yaml'
        [IO.File]::WriteAllText($config, 'monitor: {target: sandbox-only.exe}')
        $cli = Join-Path $folder 'current\2RPM.exe'
        $gui = Join-Path $folder 'current\2RPM-GUI.exe'
        $cases = @(
            @{Name = 'version'; File = $cli; Args = '--version'},
            @{Name = 'check'; File = $cli; Args = '--check'},
            @{Name = 'gui'; File = $gui; Args = '--smoke-test'}
        )
        $launcher = Join-Path $folder '2RPM.exe'
        if (Test-Path -LiteralPath $launcher) { $cases += @{ Name = 'launcher'; File = $launcher; Args = '--check' } }
        foreach ($case in $cases) {
            $cold = Measure-RpmProcess $case.File $case.Args
            $samples = @(1..$Runs | ForEach-Object { Measure-RpmProcess $case.File $case.Args })
            $index = [Math]::Floor($Runs / 2)
            [pscustomobject]@{
                Build = $label
                Case = $case.Name
                ZipBytes = (Get-Item -LiteralPath $zip).Length
                ExtractedBytes = $size
                FirstMs = [Math]::Round($cold.Milliseconds, 2)
                MedianMs = [Math]::Round(($samples.Milliseconds | Sort-Object)[$index], 2)
                PeakBytes = ($samples.PeakBytes | Measure-Object -Maximum).Maximum
            }
        }
    }
    if ($OutputPath) { $results | ConvertTo-Json | Set-Content -LiteralPath $OutputPath -Encoding UTF8 }
    $results | Format-Table -AutoSize
} finally {
    $env:WEBVIEW2_USER_DATA_FOLDER = $originalWeb
    $env:Path = $originalPath
    if (Test-Path -LiteralPath $work) {
        $resolved = (Resolve-Path -LiteralPath $work).Path
        if ((Split-Path -Parent $resolved).TrimEnd('\') -eq $root -and (Split-Path -Leaf $resolved) -match '^2RPM 测量 [0-9a-f]{32}$') {
            # WebView2 会在宿主退出后短暂持有缓存文件。
            $deadline = [DateTime]::UtcNow.AddSeconds(20)
            while (Test-Path -LiteralPath $resolved) {
                try { Remove-Item -LiteralPath $resolved -Recurse -Force }
                catch {
                    if ([DateTime]::UtcNow -gt $deadline) { throw }
                    Start-Sleep -Milliseconds 400
                }
            }
        }
    }
}
