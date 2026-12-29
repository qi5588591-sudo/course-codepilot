param([ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string]$WslDistro = $env:CODEPILOT_DOCKER_WSL_DISTRO)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
if ($WslDistro) {
    wsl.exe -d $WslDistro -u root --exec /usr/bin/docker build -t course-codepilot-sandbox:0.1 sandbox
} else {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw '请启动 Docker Desktop 或指定 -WslDistro Ubuntu' }
    docker build -t course-codepilot-sandbox:0.1 sandbox
}
if ($LASTEXITCODE -ne 0) { throw '容器镜像构建失败' }
