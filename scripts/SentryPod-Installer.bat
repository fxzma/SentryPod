@echo off
chcp 65001 >nul
setlocal EnableExtensions
title SentryPod F50 安装器

echo.
echo ============================================================
echo   SentryPod F50 Windows 一键安装器
echo   支持把 sentrypod-*.run 拖到此图标上，或直接双击运行
echo ============================================================
echo.

where ssh.exe >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到系统自带的 OpenSSH 客户端（ssh.exe）。
    echo 请在 Windows「设置 - 应用 - 可选功能」中安装「OpenSSH 客户端」后重试。
    goto :fail
)

set "RUN_FILE=%~1"
set "WIZARD_PORT=8088"
set "TSF_TMP=%TEMP%\tsf-installer-path-%RANDOM%.txt"

if not "%RUN_FILE%"=="" goto :check_dragged

:: 未拖入文件：自动在脚本同目录与当前用户 Downloads 查找最新的 sentrypod-*.run
set "TSF_SCRIPT_DIR=%~dp0"
set "FOUND_RUN="
powershell -NoProfile -Command "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $dirs=@($env:TSF_SCRIPT_DIR, (Join-Path $env:USERPROFILE 'Downloads')) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }; $f=$dirs | ForEach-Object { Get-ChildItem -LiteralPath $_ -Filter 'sentrypod-*.run' -File -ErrorAction SilentlyContinue } | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if($f){ Write-Output $f.FullName }" > "%TSF_TMP%" 2>nul
if exist "%TSF_TMP%" (
    set /p "FOUND_RUN="<"%TSF_TMP%"
    del /f /q "%TSF_TMP%" >nul 2>&1
)

if defined FOUND_RUN (
    echo 检测到本地安装包：
    echo   %FOUND_RUN%
    set "USE_FOUND="
    set /p "USE_FOUND=直接使用该安装包？[Y/n]（直接回车确认，输入 n 下载最新版）: "
    if /i "%USE_FOUND%"=="" set "RUN_FILE=%FOUND_RUN%"
    if /i "%USE_FOUND%"=="y" set "RUN_FILE=%FOUND_RUN%"
    if /i "%USE_FOUND%"=="yes" set "RUN_FILE=%FOUND_RUN%"
)

if not "%RUN_FILE%"=="" goto :check_dragged

echo.
echo 正在从国内镜像获取最新正式版安装包（自动校验 SHA-256）...
set "TSF_SAVE_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $mirrors=@('https://ghfast.top/','https://gh-proxy.org/','https://gh-proxy.com/',''); $ver=$null; foreach($m in $mirrors){ try{ $u=$m+'https://raw.githubusercontent.com/fxzma/SentryPod/main/version.json'; $j=Invoke-RestMethod -Uri $u -TimeoutSec 12; if($j.version){ $ver=[string]$j.version; break } }catch{} }; if(-not $ver){ Write-Host '[错误] 无法获取最新版本号，请手动下载 .run 后拖到本文件上。' -ForegroundColor Red; exit 1 }; $name='sentrypod-'+$ver+'.run'; $saveDir=$env:TSF_SAVE_DIR; try{ $probe=Join-Path $saveDir '.tsf_wtest'; [IO.File]::WriteAllText($probe,'1'); Remove-Item -LiteralPath $probe -Force }catch{ $saveDir=Join-Path $env:USERPROFILE 'Downloads' }; $dst=Join-Path $saveDir $name; $part=$dst+'.part'; $ok=$false; foreach($m in $mirrors){ $hostLabel=if($m){([Uri]$m).Host}else{'github.com'}; try{ Write-Host ('  下载 SentryPod v'+$ver+'（源：'+$hostLabel+'）...'); $runUrl=$m+'https://github.com/fxzma/SentryPod/releases/download/v'+$ver+'/'+$name; $shaUrl=$runUrl+'.sha256'; Invoke-WebRequest -UseBasicParsing -Uri $runUrl -OutFile $part -TimeoutSec 90; $shaText=(Invoke-WebRequest -UseBasicParsing -Uri $shaUrl -TimeoutSec 20).Content.Trim(); $exp=($shaText -split '\s+')[0].ToLower(); $act=(Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash.ToLower(); if($exp -and $act -ne $exp){ throw ('SHA-256 不匹配: '+$act) }; Move-Item -LiteralPath $part -Destination $dst -Force; Write-Host ('  校验通过：'+$dst) -ForegroundColor Green; $ok=$true; break }catch{ if(Test-Path -LiteralPath $part){ Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }; Write-Host ('  源 '+$hostLabel+' 不可用，切换下一镜像...') -ForegroundColor Yellow } }; if(-not $ok){ Write-Host '[错误] 自动下载失败，请手动从 GitHub Releases 下载 .run 后拖到此图标上。' -ForegroundColor Red; exit 1 }; Write-Output $dst" > "%TSF_TMP%"
if exist "%TSF_TMP%" (
    set /p "RUN_FILE="<"%TSF_TMP%"
    del /f /q "%TSF_TMP%" >nul 2>&1
)

if "%RUN_FILE%"=="" (
    echo [错误] 未能获取安装包，请手动下载 sentrypod-*.run 后拖到本文件图标上重试。
    goto :fail
)

:check_dragged
if not exist "%RUN_FILE%" (
    echo [错误] 找不到安装包文件：
    echo   %RUN_FILE%
    goto :fail
)

echo.
echo [1/3] 已选定安装包：
echo   %RUN_FILE%
echo.

:ask_target
set "F50_HOST="
set /p "F50_HOST=请输入 F50 设备 IP 地址（如 192.168.77.1 或 192.168.0.1）: "
if "%F50_HOST%"=="" (
    echo IP 地址不能为空，请重新输入。
    goto :ask_target
)
for /f "tokens=1" %%H in ("%F50_HOST%") do set "F50_HOST=%%H"

set "F50_USER="
set /p "F50_USER=请输入 SSH 用户名（直接回车默认 root）: "
if "%F50_USER%"=="" set "F50_USER=root"
for /f "tokens=1" %%U in ("%F50_USER%") do set "F50_USER=%%U"

echo.
echo [2/3] 正在检测 %F50_HOST%:22 连通性...
set "TSF_HOST=%F50_HOST%"
powershell -NoProfile -Command "$c=New-Object Net.Sockets.TcpClient; $ar=$c.BeginConnect($env:TSF_HOST,22,$null,$null); if($ar.AsyncWaitHandle.WaitOne(3500,$false)){ try{$c.EndConnect($ar); $c.Close(); exit 0}catch{exit 1} } else { $c.Close(); exit 1 }" >nul 2>&1
if errorlevel 1 (
    echo [提示] 无法连接到 %F50_HOST% 的 22 端口。
    echo 请检查：1. 电脑是否已连上 F50 的 Wi-Fi 或 USB 网卡；2. IP 地址是否正确；3. F50 是否已开启 SSH。
    set "RETRY_IP="
    set /p "RETRY_IP=重新输入 IP 地址？[Y/n]（直接回车重试）: "
    if /i "%RETRY_IP%"=="n" goto :fail
    goto :ask_target
)

:do_upload
echo.
echo [3/3] 正在连接 %F50_USER%@%F50_HOST% 上传并启动网页安装向导...
echo ------------------------------------------------------------
echo   请在下方输入 F50 的 SSH 密码（输入时不显示字符，输完按回车）
echo   提示：全新 F50 首次安装 Python 依赖约需 1 分钟，请耐心等待
echo ------------------------------------------------------------
echo.

ssh.exe -T -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL -o ConnectTimeout=15 -o ServerAliveInterval=15 "%F50_USER%@%F50_HOST%" "cat > /tmp/sentrypod.run && chmod +x /tmp/sentrypod.run && if sh /tmp/sentrypod.run --help 2>/dev/null | grep -q -- --wizard-daemon; then sh /tmp/sentrypod.run --wizard-daemon --wizard-port %WIZARD_PORT%; else sh /tmp/sentrypod.run --wizard-port %WIZARD_PORT%; fi" < "%RUN_FILE%"
if errorlevel 1 (
    echo.
    echo [错误] 上传或启动失败（可能是密码输入有误或连接中断）。
    set "RETRY_SSH="
    set /p "RETRY_SSH=是否重新输入密码重试？[Y/n]（直接回车重试）: "
    if /i "%RETRY_SSH%"=="n" goto :fail
    goto :do_upload
)

echo.
echo ============================================================
echo   安装向导已启动！正在为你打开浏览器：
echo     http://%F50_HOST%:%WIZARD_PORT%/
echo   接下来在浏览器中按页面步骤点击完成安装即可。
echo   （关闭本窗口不影响 F50 后台安装向导运行）
echo ============================================================
echo.
start "" "http://%F50_HOST%:%WIZARD_PORT%/"
pause
exit /b 0

:fail
echo.
pause
exit /b 1
