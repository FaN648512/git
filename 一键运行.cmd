@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY=C:\Users\Administrator\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo ============================================================
echo   知乎课程「小节资料」PDF 批量下载
echo ============================================================
echo.
echo   [1] 预览目录（不登录、不下载）
echo   [2] 开始下载（会弹浏览器，用购课账号扫码登录）
echo   [3] 静默下载（已登录过才可用）
echo.
set /p CHOICE=请输入序号后回车：

if "%CHOICE%"=="1" (
    "%PY%" zhihu_course_pdf.py --no-login --list
) else if "%CHOICE%"=="2" (
    "%PY%" zhihu_course_pdf.py --out ".\downloads"
) else if "%CHOICE%"=="3" (
    "%PY%" zhihu_course_pdf.py --headless --out ".\downloads"
) else (
    echo 无效输入。
)

echo.
pause
