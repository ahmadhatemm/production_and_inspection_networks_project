@echo off
rem The dashboard and the real gateway with two simulated boards, for when the ESP32s are not here.
rem In the window "Simulated boards", type a or b and press Enter to unplug that board.
rem Close start.bat's windows first: both use the same ports.
rem --b-host 127.0.0.1 keeps a real ESP32 B on the Wi-Fi from taking the simulated one's place.

cd /d "%~dp0gateway"
set /p MQTT_PASSWORD=<mosquitto\gateway_password.txt

start "MQTT broker" /d mosquitto "%ProgramFiles%\mosquitto\mosquitto.exe" -c mosquitto.conf
timeout /t 1 >nul
start "Simulated boards" python tests\demo_boards.py
timeout /t 1 >nul
start http://localhost:8081
python gateway.py --serial socket://127.0.0.1:7000 --http-port 8081 --mqtt 127.0.0.1 --b-host 127.0.0.1 --set bench_modbus_port=5020 --ui-dir ..\src\static
pause
