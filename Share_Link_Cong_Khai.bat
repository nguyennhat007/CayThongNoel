@echo off
cd /d "%~dp0"
title Chia se link Web Noel 3D (Cloudflare Tunnel)

where cloudflared >nul 2>nul
if errorlevel 1 (
    echo [!] Chua cai dat cloudflared.
    echo Hay mo PowerShell va chay lenh sau de cai dat:
    echo     winget install Cloudflare.cloudflared
    echo Sau do mo lai file nay de lay link chia se!
    pause
    exit /b 1
)

netstat -ano | findstr /R /C:"127\.0\.0\.1:8765 .*LISTENING" >nul
if errorlevel 1 (
    echo Khoi dong server Python o cong 8765...
    start "ChristmasTree3D Server" cmd /c "python server.py"
    timeout /t 2 /nobreak >nul
) else (
    echo Server dang chay san o cong 8765, bo qua buoc khoi dong lai.
)

echo.
echo Dang tao link chia se cong khai (HTTPS)...
echo Khi thay dong https://....trycloudflare.com thi copy link do gui cho ban be!
echo (Giu cua so nay mo khi dang chia se; nhan Ctrl+C de dung)
echo.
cloudflared tunnel --url http://127.0.0.1:8765
pause
