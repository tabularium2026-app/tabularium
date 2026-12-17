"""Avvio di Tabularium su Windows (usato dall'avvio automatico di Windows)."""
import os
import sys
import time
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent          # C:\Tabularium
LOG = RADICE / "log" / "tabularium.log"
LOG.parent.mkdir(exist_ok=True)
if len(LOG.read_bytes() if LOG.exists() else b"") > 5_000_000:   # log troppo lungo: ricomincia
    LOG.replace(LOG.with_suffix(".vecchio"))
_f = open(LOG, "a", buffering=1, encoding="utf-8")
sys.stdout = sys.stderr = _f


def carica_config():
    p = RADICE / "config.env"
    for riga in p.read_text(encoding="utf-8").splitlines():
        riga = riga.strip()
        if riga and not riga.startswith("#") and "=" in riga:
            k, v = riga.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def attendi_database():
    import psycopg
    for _ in range(90):                                   # al boot il database può metterci un po'
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3):
                return
        except Exception as e:
            print(time.strftime("%F %T"), "attendo il database:", str(e)[:120])
            time.sleep(2)


if __name__ == "__main__":
    print(time.strftime("%F %T"), "avvio Tabularium")
    carica_config()
    os.chdir(Path(__file__).resolve().parent)
    sys.path.insert(0, os.getcwd())
    attendi_database()
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("TAB_PORT", "8080")),
                log_config=None, access_log=False)
