@echo off
setlocal
cd /d "%~dp0" || exit /b 1

set "DE_DEV=%LOCALAPPDATA%\Digital-Employee-dev"
set "DE_TOOLS=%DE_DEV%\toolchain"
set "DE_CONDA=D:\Anaconda_envs\envs\Digital-Employee"
set "PATH=%DE_TOOLS%\node-v26.12.1-win-x64;%DE_TOOLS%\pnpm-12.15.0;%DE_CONDA%;%DE_CONDA%\Library\bin;%DE_CONDA%\Scripts;%PATH%"

set "HERMES_DESKTOP_HERMES_ROOT=%CD%"
set "HERMES_DESKTOP_PYTHON=%DE_CONDA%\python.exe"
set "HERMES_HOME=%DE_DEV%\tenant-dev-home"
set "HERMES_DESKTOP_USER_DATA_DIR=%DE_DEV%\tenant-dev-electron"
set "ELECTRON_OVERRIDE_DIST_PATH=%DE_TOOLS%\electron-verified"

if not exist "apps\desktop\node_modules\electron\index.js" (
    pnpm.exe install --frozen-lockfile --trust-lockfile || exit /b 1
)
if not exist "apps\desktop\node_modules\electron\path.txt" (
    >"apps\desktop\node_modules\electron\path.txt" <nul set /p "=electron.exe"
)
pnpm.exe --dir apps/desktop run dev