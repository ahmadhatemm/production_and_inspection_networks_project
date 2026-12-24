@echo off
rem Run this once per PC. Windows asks for permission, because these are system settings.
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo 1. Stop the Mosquitto that Windows starts by itself. The project starts its own, with passwords.
net stop mosquitto
sc config mosquitto start= demand

echo 2. Let devices on the same network reach the gateway (5000), dashboard (8081) and MQTT broker (1883, 9001).
netsh advfirewall firewall delete rule name="MCT431" >nul
netsh advfirewall firewall add rule name="MCT431" dir=in action=allow protocol=TCP localport=5000,8081,1883,9001 remoteip=localsubnet

echo.
echo Done. You can close this window.
pause
