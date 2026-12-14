"""Servico Windows do Plift Sys.

Roda o Waitress dentro do proprio processo do servico, em 127.0.0.1:8000.
Registrado via New-Service/sc.exe apontando para este arquivo:

    python.exe service_plift.py --service

Se o Waitress cair, o processo do servico termina e o Windows reinicia o
servico pelas acoes de falha configuradas no SCM.
"""
import logging
import os
import sys
import threading

import servicemanager
import win32event
import win32service
import win32serviceutil

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = r"C:\ProgramData\PliftSys\logs"
HOST = "127.0.0.1"
PORT = 8000
THREADS = 8

APP_ENV = {
    "COOKIE_SECURE": "1",
    "TRUST_PROXY": "1",
    "TRUSTED_HOSTS": "pliftsys.muancient.net,localhost,127.0.0.1",
    # Client ID publico do Google Identity Services (PWA de clientes).
    "GOOGLE_OAUTH_CLIENT_ID": (
        "828206573197-9q07elmqg20kvifq148hg1s67klkq6nf.apps.googleusercontent.com"
    ),
}


def _rotate(path, limit=10 * 1024 * 1024):
    try:
        if os.path.exists(path) and os.path.getsize(path) > limit:
            os.replace(path, path + ".1")
    except OSError:
        pass


def _log(message, error=False):
    """Registra no Event Viewer e no arquivo service.log."""
    stamp = time_stamp()
    line = "%s %s" % (stamp, message)
    try:
        if error:
            servicemanager.LogErrorMsg(line)
        else:
            servicemanager.LogInfoMsg(line)
    except Exception:
        pass
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, "service.log"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def time_stamp():
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    err_path = os.path.join(LOG_DIR, "service.err.log")
    _rotate(err_path)
    handler = logging.FileHandler(err_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    ))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


class PliftService(win32serviceutil.ServiceFramework):
    _svc_name_ = "PliftSys"
    _svc_display_name_ = "Plift Sys - Servidor Web"
    _svc_description_ = (
        "Servidor web Plift Sys (Waitress em 127.0.0.1:8000). "
        "Inicia automaticamente com o Windows, sem exigir login."
    )

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)
        self.server = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop_event)
        server = self.server
        if server is not None:
            try:
                server.close()
            except Exception:
                pass

    def SvcDoRun(self):
        _setup_logging()
        _log("Plift Sys: servico iniciado (PID %d)" % os.getpid())
        try:
            self._serve()
        except Exception as exc:  # pragma: no cover - depende do SCM
            _log("Plift Sys: erro fatal: %s" % exc, error=True)
            raise
        finally:
            if self.server is not None:
                try:
                    self.server.close()
                except Exception:
                    pass
            _log("Plift Sys: servico encerrado")

    def _serve(self):
        # As variaveis precisam existir antes de importar wsgi (create_app).
        os.environ.update(APP_ENV)
        os.chdir(ROOT)
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)

        from waitress import create_server
        from wsgi import app as application

        self.server = create_server(
            application, host=HOST, port=PORT, threads=THREADS,
        )
        _log("Plift Sys: Waitress escutando em %s:%d" % (HOST, PORT))

        thread = threading.Thread(
            target=self.server.run, name="waitress", daemon=True,
        )
        thread.start()

        while win32event.WaitForSingleObject(self.stop_event, 1000) == win32event.WAIT_TIMEOUT:
            if not thread.is_alive():
                raise RuntimeError("Waitress parou inesperadamente")


def main():
    if "--service" in sys.argv:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(PliftService)
        servicemanager.StartServiceCtrlDispatcher()
        return
    win32serviceutil.HandleCommandLine(PliftService)


if __name__ == "__main__":
    main()
