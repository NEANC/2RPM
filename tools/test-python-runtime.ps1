# 在独立临时目录中验证嵌入运行库，默认使用系统临时盘，可指定另一盘符。
[CmdletBinding()]
param(
    [string]$Sandbox = [IO.Path]::GetTempPath(),
    [switch]$Release
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$root = (Resolve-Path -LiteralPath $Sandbox).Path
$work = (New-Item -ItemType Directory -Path (Join-Path $root ('2RPM 中文 便携 ' + [guid]::NewGuid().ToString('N')))).FullName
$profile = if ($Release) { 'release' } else { 'debug' }
$bin = Join-Path $repo "target\$profile"
$original = @{}
Push-Location -LiteralPath $repo
try {
    $options = @('test', '--locked', '-p', 'rpm-notification', '--lib', '--no-run', '--message-format=json')
    if ($Release) { $options += '--release' }
    $outputs = & cargo @options | ForEach-Object { ConvertFrom-Json -InputObject $_ }
    if ($LASTEXITCODE) { throw '运行库测试程序编译失败。' }
    $test = ($outputs | Where-Object { $_.target.name -eq 'rpm_notification' -and $_.executable }).executable
    $exe = Join-Path $work '嵌入测试.exe'
    Copy-Item -LiteralPath $test -Destination $exe
    foreach ($item in @('python', 'python312._pth', 'python312.dll', 'python3.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')) {
        Copy-Item -LiteralPath (Join-Path $bin $item) -Destination $work -Recurse
    }
    foreach ($name in @('Path','PYTHONHOME','PYTHONPATH','VIRTUAL_ENV')) {
        $original[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:PYTHONHOME = Join-Path $work '错误的系统目录'
    $env:PYTHONPATH = $env:PYTHONHOME
    $env:VIRTUAL_ENV = $env:PYTHONHOME
    Write-Output "测试目录 $work"
    $log = Join-Path $work 'probe.txt'
    $err = Join-Path $work 'error.txt'
    $app = Start-Process -FilePath $exe -ArgumentList '--exact embedded::tests::portable_runtime --nocapture' -WorkingDirectory $root -RedirectStandardOutput $log -RedirectStandardError $err -PassThru -WindowStyle Hidden
    # Windows PowerShell 5.1 要先保留句柄，异步退出后才能可靠读取退出码。
    [void]$app.Handle
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $peak = 0L
    while (-not $app.WaitForExit(10)) {
        if ([DateTime]::UtcNow -gt $deadline) { $app.Kill(); throw '运行库加载超时。' }
        $app.Refresh()
        if (-not $app.HasExited) { $peak = [Math]::Max($peak, $app.PeakWorkingSet64) }
    }
    $app.WaitForExit()
    Write-Output "退出码 $($app.ExitCode)，峰值工作集 $peak 字节"
    $out = Get-Content -LiteralPath $log -Raw -Encoding UTF8
    Write-Output $out
    if ($app.ExitCode -ne 0 -or $out -notmatch '1 passed') {
        Get-Content -LiteralPath $err -Encoding UTF8
        throw '便携运行库验证失败。'
    }
    $size = (Get-ChildItem -LiteralPath $work -Recurse -File | Measure-Object -Property Length -Sum).Sum
    Write-Output "运行库字节数 $($size - (Get-Item -LiteralPath $exe).Length - (Get-Item -LiteralPath $log).Length - (Get-Item -LiteralPath $err).Length)"
} finally {
    foreach ($name in $original.Keys) { [Environment]::SetEnvironmentVariable($name, $original[$name]) }
    Pop-Location
    $resolved = (Resolve-Path -LiteralPath $work).Path
    if ((Split-Path -Parent $resolved) -eq $root -and (Split-Path -Leaf $resolved) -match '^2RPM 中文 便携 [0-9a-f]{32}$') {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
