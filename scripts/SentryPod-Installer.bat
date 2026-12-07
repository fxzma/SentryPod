@echo off
setlocal EnableExtensions
set "TSF_RUN_ARG=%~1"
set "TSF_BAT_SELF=%~f0"
set "TSF_BAT_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw=[IO.File]::ReadAllText($env:TSF_BAT_SELF,[Text.Encoding]::UTF8); $m='#___TSF_'+'PS1_START___'; $i=$raw.IndexOf($m); if($i -lt 0){ exit 1 }; $sb=[ScriptBlock]::Create($raw.Substring($i+$m.Length)); & $sb -RunFile $env:TSF_RUN_ARG -ScriptDir $env:TSF_BAT_DIR"
set "TSF_RC=%errorlevel%"
echo.
pause
exit /b %TSF_RC%
#___TSF_PS1_START___
param(
    [string]$RunFile = "",
    [string]$ScriptDir = "",
    [string]$HostIp = "",
    [string]$User = "",
    [int]$WizardPort = 8088
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try { $Host.UI.RawUI.WindowTitle = 'SentryPod F50 安装器' } catch {}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  SentryPod F50 Windows 一键安装器" -ForegroundColor Cyan
Write-Host "  支持把 sentrypod-*.run 拖到此图标上，或直接双击运行" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

if (-not (Get-Command ssh.exe -ErrorAction SilentlyContinue)) {
    Write-Host "[错误] 未检测到系统自带的 OpenSSH 客户端（ssh.exe）。" -ForegroundColor Red
    Write-Host "请在 Windows「设置 -> 应用 -> 可选功能」中安装「OpenSSH 客户端」后重试。"
    exit 1
}

function Test-TcpPort {
    param([string]$TargetHost, [int]$Port, [int]$TimeoutMs = 3500)
    $tcp = New-Object Net.Sockets.TcpClient
    try {
        $ar = $tcp.BeginConnect($TargetHost, $Port, $null, $null)
        if ($ar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {
            $tcp.EndConnect($ar)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        try { $tcp.Close() } catch {}
    }
}

function Get-LatestSentryPodRun {
    param([string]$SaveDir)
    $mirrors = @('https://ghfast.top/', 'https://gh-proxy.org/', 'https://gh-proxy.com/', '')
    $ver = $null
    foreach ($m in $mirrors) {
        try {
            $u = $m + 'https://raw.githubusercontent.com/fxzma/SentryPod/main/version.json'
            $j = Invoke-RestMethod -Uri $u -TimeoutSec 12
            if ($j -and $j.version) { $ver = [string]$j.version; break }
        } catch {}
    }
    if (-not $ver) {
        throw "无法获取最新版本号，请手动从 GitHub Releases 下载 sentrypod-*.run 后拖到此图标上。"
    }
    $name = "sentrypod-$ver.run"
    $dir = if ($SaveDir) { $SaveDir } else { Join-Path $env:USERPROFILE 'Downloads' }
    try {
        $probe = Join-Path $dir '.tsf_write_probe'
        [IO.File]::WriteAllText($probe, '1')
        Remove-Item -LiteralPath $probe -Force
    } catch {
        $dir = Join-Path $env:USERPROFILE 'Downloads'
        if (-not (Test-Path -LiteralPath $dir)) { $dir = $env:TEMP }
    }
    $dst = Join-Path $dir $name
    $part = "$dst.part"
    Write-Host "正在从国内镜像获取 SentryPod v$ver 安装包（自动校验 SHA-256）..."
    foreach ($m in $mirrors) {
        $label = if ($m) { ([Uri]$m).Host } else { 'github.com' }
        try {
            Write-Host "  尝试源：$label ..."
            $runUrl = $m + "https://github.com/fxzma/SentryPod/releases/download/v$ver/$name"
            $shaUrl = "$runUrl.sha256"
            Invoke-WebRequest -UseBasicParsing -Uri $runUrl -OutFile $part -TimeoutSec 90
            $shaText = (Invoke-WebRequest -UseBasicParsing -Uri $shaUrl -TimeoutSec 20).Content.Trim()
            $exp = ($shaText -split '\s+')[0].ToLower()
            $act = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash.ToLower()
            if ($exp -and $act -ne $exp) { throw "SHA-256 校验失败（实际 $act）" }
            Move-Item -LiteralPath $part -Destination $dst -Force
            Write-Host "  下载与校验完成：$dst" -ForegroundColor Green
            return $dst
        } catch {
            if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
            Write-Host "  源 $label 不可用，切换下一镜像..." -ForegroundColor Yellow
        }
    }
    throw "所有下载源均不可用，请手动从 GitHub Releases 下载 .run 文件后拖到此图标上。"
}

if (-not $RunFile) {
    $searchDirs = @($ScriptDir, (Join-Path $env:USERPROFILE 'Downloads')) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique
    $cands = @()
    foreach ($d in $searchDirs) {
        $cands += Get-ChildItem -LiteralPath $d -Filter 'sentrypod-*.run' -File -ErrorAction SilentlyContinue
    }
    $latest = $cands | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latest) {
        Write-Host "检测到本地安装包：$($latest.FullName)"
        $ans = Read-Host "直接使用该安装包？[Y/n]（回车确认，输入 n 下载最新版）"
        if (-not $ans -or $ans -match '^(?i)y(es)?$') { $RunFile = $latest.FullName }
    }
}

if (-not $RunFile) {
    try {
        $RunFile = Get-LatestSentryPodRun -SaveDir $ScriptDir
    } catch {
        Write-Host "[错误] $($_.Exception.Message)" -ForegroundColor Red
        exit 1
    }
}

if (-not (Test-Path -LiteralPath $RunFile)) {
    Write-Host "[错误] 找不到安装包文件：$RunFile" -ForegroundColor Red
    exit 1
}
$RunFile = (Resolve-Path -LiteralPath $RunFile).Path
Write-Host ""
Write-Host "[1/3] 已选定安装包：$RunFile" -ForegroundColor Green

while ($true) {
    if (-not $HostIp) {
        $HostIp = (Read-Host "请输入 F50 设备 IP 地址（如 192.168.77.1 或 192.168.0.1）").Trim()
    }
    if (-not $HostIp) { continue }
    $HostIp = ($HostIp -split '\s+')[0]

    if (-not $User) {
        $uIn = (Read-Host "请输入 SSH 用户名（直接回车默认 root）").Trim()
        $User = if ($uIn) { ($uIn -split '\s+')[0] } else { 'root' }
    }

    Write-Host ""
    Write-Host "[2/3] 正在检测 ${HostIp}:22 连通性..."
    if (Test-TcpPort -TargetHost $HostIp -Port 22 -TimeoutMs 3500) { break }
    Write-Host "[提示] 无法连接到 ${HostIp}:22。请检查电脑是否已连上 F50 Wi-Fi / USB 网卡以及 IP 是否正确。" -ForegroundColor Yellow
    $retryIp = Read-Host "重新输入 IP 地址？[Y/n]（回车重试）"
    if ($retryIp -match '^(?i)n') { exit 1 }
    $HostIp = ""
}

$remoteCmd = "cat > /tmp/sentrypod.run && chmod +x /tmp/sentrypod.run && if sh /tmp/sentrypod.run --help 2>/dev/null | grep -q -- --wizard-daemon; then sh /tmp/sentrypod.run --wizard-daemon --wizard-port $WizardPort; else sh /tmp/sentrypod.run --wizard --wizard-port $WizardPort; fi"

while ($true) {
    Write-Host ""
    Write-Host "[3/3] 正在连接 ${User}@${HostIp} 上传并启动网页安装向导..."
    Write-Host "------------------------------------------------------------"
    Write-Host "  请在下方输入 F50 的 SSH 密码（输入时不显示字符，输完按回车）"
    Write-Host "  提示：全新 F50 首次安装 Python 依赖约需 1 分钟，请耐心等待"
    Write-Host "------------------------------------------------------------"
    Write-Host ""

    $env:TSF_SSH_TARGET = "${User}@${HostIp}"
    $env:TSF_REMOTE_CMD = $remoteCmd
    $env:TSF_LOCAL_RUN = $RunFile
    cmd.exe /c 'ssh.exe -T -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL -o ConnectTimeout=15 -o ServerAliveInterval=15 "%TSF_SSH_TARGET%" "%TSF_REMOTE_CMD%" < "%TSF_LOCAL_RUN%"'
    $rc = $LASTEXITCODE
    if ($rc -eq 0) { break }

    Write-Host ""
    Write-Host "[错误] 上传或启动失败（可能是密码输入有误或连接中断，退出码 $rc）。" -ForegroundColor Red
    $retrySsh = Read-Host "是否重新输入密码重试？[Y/n]（回车重试）"
    if ($retrySsh -match '^(?i)n') { exit $rc }
}

$wizardUrl = "http://${HostIp}:${WizardPort}/"
if (-not (Test-TcpPort -TargetHost $HostIp -Port $WizardPort -TimeoutMs 3000)) {
    Write-Host ""
    Write-Host "[警告] 命令已返回，但暂未检测到 ${HostIp}:${WizardPort} 端口监听，请查看上方输出日志。" -ForegroundColor Yellow
    exit 1
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  安装向导已启动！正在为你打开浏览器：" -ForegroundColor Green
Write-Host "    $wizardUrl" -ForegroundColor Cyan
Write-Host "  接下来在浏览器中按页面步骤点击完成安装即可。" -ForegroundColor Green
Write-Host "  （关闭本窗口不影响 F50 后台安装向导运行）" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
try { Start-Process $wizardUrl } catch {}
exit 0
