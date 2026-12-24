@echo off
rem Starts the whole project: MQTT broker, gateway and dashboard. Close both windows to stop it.

rem ESP32 A's port (Device Manager, Ports). Change it here if it is different on your PC.
set COM_PORT=COM10

cd /d "%~dp0gateway"
set /p MQTT_PASSWORD=<mosquitto\gateway_password.txt

start "MQTT broker" /d mosquitto "%ProgramFiles%\mosquitto\mosquitto.exe" -c mosquitto.conf -v
start http://localhost:8081
python gateway.py --serial %COM_PORT% --http-port 8081 --mqtt 127.0.0.1 --ui-dir ..\src\static
pause
