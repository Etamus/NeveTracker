@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\registrar_navegadores_vm.ps1" -Assistido
if errorlevel 1 (
    echo Nao foi possivel preparar os navegadores. Confira a mensagem acima.
    pause
    exit /b 1
)
echo Pronto. Clique em Conectar conta no NeveTracker.
pause
