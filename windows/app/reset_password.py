"""Rimette la password di un utente di Tabularium (se è stata dimenticata).

Uso, su Windows:
    RESET-PASSWORD.BAT (doppio clic)
"""
import sys

import main

if len(sys.argv) != 3 or len(sys.argv[2]) < 8:
    sys.exit("Uso: python reset_password.py NOME_UTENTE NUOVA_PASSWORD (almeno 8 caratteri)")
main.pool.open()
with main.pool.connection() as c:
    r = c.execute("UPDATE users SET pw_hash=%s, active=TRUE WHERE lower(username)=%s RETURNING id",
                  (main.hash_pw(sys.argv[2]), sys.argv[1].lower())).fetchone()
print("Password cambiata." if r else "Utente non trovato.")
