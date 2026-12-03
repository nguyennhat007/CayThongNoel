@echo off
cd /d "%~dp0"
title Chia se link Web Noel 3D (Cong khai HTTPS)

netstat -ano | findstr /R /C:"127\.0\.0\.1:8765 .*LISTENING" >nul
if errorlevel 1 (
    echo Khoi dong server Python o cong 8765...
    start "ChristmasTree3D Server" cmd /c "python server.py"
    timeout /t 2 /nobreak >nul
) else (
    echo Server dang chay san o cong 8765, bo qua buoc khoi dong lai.
)

where cloudflared >nul 2>nul
if not errorlevel 1 (
    echo.
    echo Dang tao link chia se qua Cloudflare Tunnel ^(HTTPS^)...
    echo Khi thay dong https://....trycloudflare.com thi copy link do gui cho ban be!
    echo ^(Giu cua so nay mo khi dang chia se; nhan Ctrl+C de dung^)
    echo.
    cloudflared tunnel --protocol http2 --url http://127.0.0.1:8765
    echo.
    echo [!] Cloudflare Tunnel vua ngung hoac bi gioi han 429. Dang chuyen sang Pinggy SSH Tunnel...
)

where ssh >nul 2>nul
if errorlevel 1 (
    echo [!] Khong tim thay cloudflared hoac ssh tren Windows de tao link cong khai.
    pause
    exit /b 1
)

echo.
echo Dang tao link chia se qua Pinggy Tunnel ^(HTTPS, dung duoc 60 phut/phien^)...
echo Khi thay dong https://....free.pinggy.net thi copy link do gui cho ban be!
echo ^(Giu cua so nay mo trong suot luc ban be truy cap; nhan Ctrl+C de dung^)
echo.
ssh -T -p 443 -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -R0:127.0.0.1:8765 a.pinggy.io
pause
