"""Launch the per-store browser task on the interactive DEUSM2 desktop."""
import os
from pathlib import Path
import re
import subprocess
from threading import Lock
import time

import requests

TASKS = {
    'shopee': 'NeveTracker-DEUSM2-Shopee',
    'mercado_livre': 'NeveTracker-DEUSM2-MercadoLivre',
}
PROFILE_ROOT = Path(r'C:\Users\DEUSM2\AppData\Local\NeveTracker\Browsers')
_launch_locks = {store: Lock() for store in TASKS}
_last_failure = {}
_setup_lock = Lock()
SETUP_SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'registrar_navegadores_vm.ps1'


class DesktopUnavailable(ValueError):
    pass


def endpoint(store):
    if store not in TASKS or os.name != 'nt':
        return None
    try:
        port_text, path = (PROFILE_ROOT / store / 'DevToolsActivePort').read_text('ascii').splitlines()
        port = int(port_text)
        if not 1 <= port <= 65535 or not re.fullmatch(r'/devtools/browser/[0-9a-fA-F-]{36}', path):
            return None
        address = f'127.0.0.1:{port}'
        with requests.Session() as client:
            client.trust_env = False
            response = client.get(f'http://{address}/json/version', timeout=1, allow_redirects=False)
            if response.status_code == 200 and response.json().get('webSocketDebuggerUrl') == f'ws://{address}{path}':
                return f'http://{address}'
    except (OSError, ValueError, requests.RequestException):
        pass
    return None


def launch(store, background=False):
    if os.name != 'nt' or store not in TASKS:
        raise DesktopUnavailable('A sessão de DEUSM2 requer um servidor Windows.')
    with _launch_locks[store]:
        address = endpoint(store)
        if address:
            return address
        failed_at, message = _last_failure.get(store, (float('-inf'), ''))
        if background and time.monotonic() - failed_at < 60:
            raise DesktopUnavailable(message)
        try:
            return _start_task(store, prepare=not background)
        except DesktopUnavailable as exc:
            _last_failure[store] = time.monotonic(), str(exc)
            raise


def _on_target_desktop():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    flags = (wintypes.DWORD * 3)()
    required = wintypes.DWORD()
    station = wintypes.HANDLE(user32.GetProcessWindowStation())
    if not user32.GetUserObjectInformationW(station, 1, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(required)) or not flags[2] & 1:
        return False
    profile = ctypes.create_unicode_buffer(260)
    return (ctypes.windll.shell32.SHGetFolderPathW(None, 0x28, None, 0, profile) == 0
            and Path(profile.value) == Path(r'C:\Users\DEUSM2'))


def _wait_for_browser(store, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        address = endpoint(store)
        if address:
            return address
        time.sleep(.25)
    return None


def _open_on_current_desktop(store):
    from services.marketplace_session import browser_options
    executable = browser_options().get('executable_path')
    if not executable:
        return None
    try:
        subprocess.Popen([executable, f'--user-data-dir={PROFILE_ROOT / store}',
                          '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
                          '--no-first-run', '--no-default-browser-check', 'about:blank'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    return _wait_for_browser(store, 10)


def _prepare_task(store):
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    with _setup_lock:
        try:
            result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                     'RemoteSigned', '-File', str(SETUP_SCRIPT), '-Automatico', '-Loja', store],
                                    timeout=35, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DesktopUnavailable('O preparo do navegador na VM não respondeu. Tente conectar novamente.') from exc
    if result.returncode in (0, 24):
        return
    errors = {
        21: 'A conta do servidor não tem permissão para preparar esta sessão.',
        22: 'Entre no Windows da VM como DEUSM2 pela primeira vez e tente conectar novamente.',
        23: 'A tarefa do navegador está desativada no Windows. Peça à TI para habilitá-la.',
    }
    message = errors.get(result.returncode, 'O Windows impediu o preparo automático do navegador.')
    if result.returncode not in (22, 23):
        message += ' Peça à TI para abrir preparar_navegadores_vm.bat como administrador na VM. Depois, tente conectar novamente.'
    raise DesktopUnavailable(message)


def _start_task(store, prepare=False):
    if _on_target_desktop():
        address = _open_on_current_desktop(store)
        if address:
            return address
    scheduler = Path(os.environ['SystemRoot']) / 'System32' / 'schtasks.exe'
    command = [str(scheduler), '/Run', '/TN', TASKS[store]]
    def trigger():
        return subprocess.run(command, timeout=8, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        started = trigger()
        if started.returncode and prepare:
            _prepare_task(store)
            started = trigger()
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DesktopUnavailable('O Agendador de Tarefas da VM não respondeu.') from exc
    if started.returncode:
        raise DesktopUnavailable(f'O Windows não iniciou a tarefa {TASKS[store]}. Entre na VM como DEUSM2 e tente novamente. Se a recusa continuar, peça à TI para abrir preparar_navegadores_vm.bat como administrador na VM.')
    address = _wait_for_browser(store, 20)
    if address:
        return address
    raise DesktopUnavailable('A tarefa foi acionada, mas o navegador não respondeu. Entre na VM como DEUSM2, confira se Chrome ou Edge está instalado e tente conectar novamente.')
