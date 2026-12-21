@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo [BiliSync] 未检测到虚拟环境，正在自动创建 %VENV_DIR% ...
    where python >nul 2>nul
    if errorlevel 1 (
        echo [BiliSync] 错误：未在 PATH 中找到 python。请先安装 Python 3.10+ 并勾选 "Add Python to PATH"。
        pause
        exit /b 1
    )
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [BiliSync] 错误：创建虚拟环境失败。
        pause
        exit /b 1
    )
    echo [BiliSync] 正在安装 Python 依赖，请稍候...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [BiliSync] 错误：依赖安装失败，请检查网络连接或镜像源设置。
        pause
        exit /b 1
    )
    echo [BiliSync] 依赖安装完成！
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    if not exist "data\tools\ffmpeg.exe" if not exist "tools\ffmpeg.exe" (
        echo [BiliSync] 提示：未检测到 ffmpeg。音视频合并需要 ffmpeg，请将其加入系统 PATH 或放入 data\tools\ 目录。
    )
)

echo [BiliSync] 正在启动服务（默认 http://127.0.0.1:8010 ）...
"%VENV_PY%" run.py
pause
