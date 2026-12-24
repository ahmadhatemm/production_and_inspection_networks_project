@echo off
rem Tests both boards. Close the gateway window first, because only one program can use the COM port.

set COM_PORT=COM10

cd /d "%~dp0gateway"
set /p MQTT_PASSWORD=<mosquitto\gateway_password.txt

start "MQTT broker" /d mosquitto "%ProgramFiles%\mosquitto\mosquitto.exe" -c mosquitto.conf -v
python ..\ESP32_A\test\host_check.py %COM_PORT%
echo.
python tests\check_bench.py %COM_PORT%
pause
