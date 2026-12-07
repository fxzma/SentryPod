# SentryPod F50 Windows PowerShell 一键安装器
# 用法（无需下载文件，直接粘贴进 PowerShell）：
#   irm https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main/scripts/install-f50.ps1 | iex
# 或使用本地 .run 安装包：
#   .\install-f50.ps1 -RunFile .\sentrypod-26.6.6.run -HostIp 192.168.77.1
param(
    [string]$RunFile = "",
    [string]$HostIp = "",
    [string]$User = "",
    [int]$WizardPort = 8088
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  SentryPod F50 Windows 一键安装器" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

$sshCmd = Get-Command ssh.exe -ErrorAction SilentlyContinue
if (-not $sshCmd) {
    Write-Host "[错误] 未检测到系统自带的 OpenSSH 客户端（ssh.exe）。" -ForegroundColor Red
    Write-Host "请在 Windows「设置 -> 应用 -> 可选功能」中安装「OpenSSH 客户端」后重试。"
    return
}

function Get-LatestSentryPodRun {
    $mirrors = @(
        'https://ghfast.top/',
        'https://gh-proxy.org/',
        'https://gh-proxy.com/',
        ''
    )
    $ver = $null
    foreach ($m in $mirrors) {
        try {
            $verUrl = $m + 'https://raw.githubusercontent.com/fxzma/SentryPod/main/version.json'
            $meta = Invoke-RestMethod -Uri $verUrl -TimeoutSec 12
            if ($meta -and $meta.version) {
                $ver = [string]$meta.version
                break
            }
        } catch {}
    }
    if (-not $ver) {
        throw "无法获取最新版本信息，请检查网络或手动从 GitHub Releases 下载 sentrypod-*.run。"
    }
    $name = "sentrypod-$ver.run"
    $dlDir = Join-Path $env:USERPROFILE 'Downloads'
    if (-not (Test-Path -LiteralPath $dlDir)) { $dlDir = $env:TEMP }
    $dst = Join-Path $dlDir $name
    $part = "$dst.part"

    Write-Host "正在下载 SentryPod v$ver 安装包（自动优选国内镜像并校验 SHA-256）..."
    foreach ($m in $mirrors) {
        $label = if ($m) { ([Uri]$m).Host } else { 'github.com' }
        try {
            $runUrl = $m + "https://github.com/fxzma/SentryPod/releases/download/v$ver/$name"
            $shaUrl = "$runUrl.sha256"
            Write-Host "  尝试镜像：$label ..."
            Invoke-WebRequest -UseBasicParsing -Uri $runUrl -OutFile $part -TimeoutSec 90
            $shaText = (Invoke-WebRequest -UseBasicParsing -Uri $shaUrl -TimeoutSec 20).Content.Trim()
            $expected = ($shaText -split '\s+')[0].ToLower()
            $actual = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash.ToLower()
            if ($expected -and $actual -ne $expected) {
                throw "SHA-256 校验不匹配（期望 $expected，实际 $actual）"
            }
            Move-Item -LiteralPath $part -Destination $dst -Force
            Write-Host "  下载与校验完成：$dst" -ForegroundColor Green
            return $dst
        } catch {
            if (Test-Path -LiteralPath $part) {
                Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
            }
            Write-Host "  镜像 $label 不可用，切换下一个..." -ForegroundColor Yellow
        }
    }
    throw "所有下载源均不可用，请手动从 GitHub Releases 下载 .run 后通过 -RunFile 参数指定。"
}

if (-not $RunFile) {
    $candidates = @()
    $searchDirs = @((Get-Location).Path, (Join-Path $env:USERPROFILE 'Downloads')) | Select-Object -Unique
    foreach ($d in $searchDirs) {
        if ($d -and (Test-Path -LiteralPath $d)) {
            $candidates += Get-ChildItem -LiteralPath $d -Filter 'sentrypod-*.run' -File -ErrorAction SilentlyContinue
        }
    }
    $latestLocal = $candidates | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($latestLocal) {
        Write-Host "检测到本地安装包：$($latestLocal.FullName)"
        $ans = Read-Host "直接使用该安装包？[Y/n]（回车确认，输入 n 自动下载最新版）"
        if (-not $ans -or $ans -match '^(?i)y(es)?$') {
            $RunFile = $latestLocal.FullName
        }
    }
}

if (-not $RunFile) {
    $RunFile = Get-LatestSentryPodRun
}

if (-not (Test-Path -LiteralPath $RunFile)) {
    Write-Host "[错误] 找不到安装包文件：$RunFile" -ForegroundColor Red
    return
}
$RunFile = (Resolve-Path -LiteralPath $RunFile).Path
Write-Host ""
Write-Host "[1/3] 使用安装包：$RunFile" -ForegroundColor Green

while ($true) {
    if (-not $HostIp) {
        $HostIp = (Read-Host "请输入 F50 设备 IP 地址（如 192.168.77.1 或 192.168.0.1）").Trim()
    }
    if (-not $HostIp) { continue }
    if (-not $User) {
        $uIn = (Read-Host "请输入 SSH 用户名（直接回车默认 root）").Trim()
        $User = if ($uIn) { $uIn } else { 'root' }
    }

    Write-Host ""
    Write-Host "[2/3] 正在检测 ${HostIp}:22 连通性..."
    $tcp = New-Object Net.Sockets.TcpClient
    $ar = $tcp.BeginConnect($HostIp, 22, $null, $null)
    $reachable = $false
    if ($ar.AsyncWaitHandle.WaitOne(3500, $false)) {
        try { $tcp.EndConnect($ar); $reachable = $true } catch {}
    }
    $tcp.Close()
    if ($reachable) { break }
    Write-Host "[提示] 无法连接到 ${HostIp}:22，请检查是否已连上 F50 Wi-Fi/USB 网卡以及 IP 是否正确。" -ForegroundColor Yellow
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

    # 通过 cmd.exe 原生二进制重定向 `<` 管道传文件，避免 PowerShell 文本管线破坏 .run 二进制数据
    $env:TSF_SSH_TARGET = "${User}@${HostIp}"
    $env:TSF_REMOTE_CMD = $remoteCmd
    $env:TSF_LOCAL_RUN = $RunFile
    cmd.exe /c 'ssh.exe -T -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL -o ConnectTimeout=15 -o ServerAliveInterval=15 "%TSF_SSH_TARGET%" "%TSF_REMOTE_CMD%" < "%TSF_LOCAL_RUN%"'
    $rc = $LASTEXITCODE
    if ($rc -eq 0) { break }

    Write-Host ""
    Write-Host "[错误] 上传或启动失败（可能是密码有误或网络中断，退出码 $rc）。" -ForegroundColor Red
    $retry = Read-Host "是否重新输入密码重试？[Y/n]（回车重试）"
    if ($retry -match '^(?i)n') { return }
}

$wizardUrl = "http://${HostIp}:${WizardPort}/"
$tcpWiz = New-Object Net.Sockets.TcpClient
$wizReady = $false
try {
    $arW = $tcpWiz.BeginConnect($HostIp, $WizardPort, $null, $null)
    if ($arW.AsyncWaitHandle.WaitOne(3000, $false)) { $tcpWiz.EndConnect($arW); $wizReady = $true }
} catch {} finally { try { $tcpWiz.Close() } catch {} }
if (-not $wizReady) {
    Write-Host "[警告] 命令已返回，但暂未检测到 ${HostIp}:${WizardPort} 端口监听，请查看上方输出。" -ForegroundColor Yellow
    return
}
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  安装向导已启动！正在打开浏览器：" -ForegroundColor Green
Write-Host "    $wizardUrl" -ForegroundColor Cyan
Write-Host "  （关闭此窗口不影响 F50 后台安装向导运行）" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
try { Start-Process $wizardUrl } catch {}
