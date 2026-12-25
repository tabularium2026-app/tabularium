"""Tabularium - gestore documentale per la casa."""
import calendar
import csv
import hashlib
import io
import json
from urllib.parse import urlencode
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import math
import urllib.parse
import unicodedata
import urllib.request
import base64
import hmac
import smtplib
import ssl
from email.message import EmailMessage
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import cv2
import fitz  # PyMuPDF
import numpy as np
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import (FileResponse, JSONResponse, RedirectResponse,
                               Response)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from starlette.background import BackgroundTask
from starlette.middleware.sessions import SessionMiddleware

DB_URL = os.environ["DATABASE_URL"]
ARCHIVIO = Path(os.environ.get("ARCHIVIO_PATH", "/dati/archivio"))
CACHE = Path(os.environ.get("CACHE_PATH", "/dati/cache"))
TAB_USER = os.environ.get("TAB_USER", "admin")
TAB_PASSWORD = os.environ["TAB_PASSWORD"]
TAB_SECRET = os.environ["TAB_SECRET"]
TESSERACT = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
SENZA_FINESTRA = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # su Windows evita le finestre nere dei programmi lanciati
VERSION = "3.7"
# Stesso codice per Windows e Linux (dalla 3.0): la piattaforma si capisce da sola o si forza con TAB_PIATTAFORMA.
PIATTAFORMA = os.environ.get("TAB_PIATTAFORMA") or ("Windows" if os.name == "nt" else "Linux")

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))
templates.env.globals["versione"] = VERSION
templates.env.globals["piattaforma"] = PIATTAFORMA
# Licenza e sostegno (v1.2). Si possono cambiare anche da config.env senza toccare il codice.
AUTORE = os.environ.get("TAB_AUTORE") or "ByMe"
SORGENTE_URL = os.environ.get("TAB_SORGENTE_URL") or "https://github.com/tabularium2026-app/tabularium"
DONA_URL = os.environ.get("TAB_DONA_URL") or "https://ko-fi.com/tabularium2026"  # "-" = nessun pulsante
if DONA_URL == "-":
    DONA_URL = ""
templates.env.globals["autore"] = AUTORE
templates.env.globals["sorgente_url"] = SORGENTE_URL
templates.env.globals["dona_url"] = DONA_URL
CONTATTO = "tabularium.2026@gmail.com"
templates.env.globals["contatto"] = CONTATTO

pool = ConnectionPool(DB_URL, min_size=1, max_size=8,
                      kwargs={"row_factory": dict_row}, open=False)

SCHEMA = """
CREATE TABLE IF NOT EXISTS families (
    id SERIAL PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    fields JSONB NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS documents (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    sha256 CHAR(64) UNIQUE NOT NULL,
    mime TEXT NOT NULL,
    size BIGINT NOT NULL,
    path TEXT NOT NULL,
    family_id INT REFERENCES families(id) ON DELETE SET NULL,
    fields JSONB NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    doc_date DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    search TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('italian'::regconfig,
            coalesce(title,'') || ' ' || coalesce(notes,'') || ' ' ||
            coalesce(ocr_text,'') || ' ' || coalesce(filename,''))
    ) STORED
);
CREATE INDEX IF NOT EXISTS documents_search_idx ON documents USING GIN (search);
CREATE INDEX IF NOT EXISTS documents_family_idx ON documents (family_id);
CREATE TABLE IF NOT EXISTS links (
    a INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    b INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (a, b),
    CHECK (a < b)
);
CREATE INDEX IF NOT EXISTS links_b_idx ON links (b);

-- versione 2: scadenze, lettura del testo, etichette
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS expiry DATE,
    ADD COLUMN IF NOT EXISTS remind_days INT NOT NULL DEFAULT 90,
    ADD COLUMN IF NOT EXISTS expiry_auto BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS expiry_off BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS ocr_state TEXT NOT NULL DEFAULT 'todo',
    ADD COLUMN IF NOT EXISTS doc_date_auto BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS ocr_note TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS ocr_ver INT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS documents_expiry_idx ON documents (expiry);
CREATE TABLE IF NOT EXISTS tags (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS tags_name_idx ON tags (lower(name));
CREATE TABLE IF NOT EXISTS doc_tags (
    doc_id INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tag_id INT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (doc_id, tag_id)
);
CREATE INDEX IF NOT EXISTS doc_tags_tag_idx ON doc_tags (tag_id);

-- versione 2.4: avvisi sul telefono (ntfy)
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- versione 2.5: utenti e ruoli, versioni, cestino, posta
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'lettore' CHECK (role IN ('admin', 'redattore', 'lettore')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS users_username_idx ON users (lower(username));
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS version INT NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS deleted_by TEXT NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS doc_versions (
    id SERIAL PRIMARY KEY,
    doc_id INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    n INT NOT NULL,
    filename TEXT NOT NULL,
    sha256 CHAR(64) NOT NULL,
    mime TEXT NOT NULL,
    size BIGINT NOT NULL,
    path TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    replaced_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS doc_versions_doc_idx ON doc_versions (doc_id);
CREATE TABLE IF NOT EXISTS mail_log (
    id SERIAL PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    by_user TEXT NOT NULL DEFAULT '',
    to_addrs TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    doc_ids INT[] NOT NULL DEFAULT '{}',
    ok BOOLEAN NOT NULL DEFAULT TRUE,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notif_sent (
    doc_id INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    expiry DATE NOT NULL,
    step INT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (doc_id, expiry, step)
);

-- versione 3.2: proposte di classificazione, scadenze ricorrenti
ALTER TABLE documents ADD COLUMN IF NOT EXISTS suggest JSONB;
CREATE TABLE IF NOT EXISTS recurring (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    next_date DATE NOT NULL,
    months INT NOT NULL DEFAULT 12,
    remind_days INT NOT NULL DEFAULT 30,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS notif_rec (
    rec_id INT NOT NULL REFERENCES recurring(id) ON DELETE CASCADE,
    due DATE NOT NULL,
    step INT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rec_id, due, step)
);

-- versione 3.3: bollette da pagare, dati letti (targa, polizza), documenti in arrivo
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS amount NUMERIC(12,2),
    ADD COLUMN IF NOT EXISTS pay_due DATE,
    ADD COLUMN IF NOT EXISTS paid BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS autopay BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS pay_auto BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS extra JSONB NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS info_ver INT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS documents_pay_idx ON documents (pay_due) WHERE NOT paid;
CREATE TABLE IF NOT EXISTS notif_pay (
    doc_id INT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    due DATE NOT NULL,
    step INT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (doc_id, due, step)
);
CREATE TABLE IF NOT EXISTS inbox_log (
    id SERIAL PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    doc_id INT REFERENCES documents(id) ON DELETE SET NULL,
    ok BOOLEAN NOT NULL DEFAULT TRUE,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS inbox_seen (key TEXT PRIMARY KEY, at TIMESTAMPTZ NOT NULL DEFAULT now());

-- versione 3.3.2: dati della bolletta, verifica («limbo»), ricette per fornitore
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS supplier TEXT,
    ADD COLUMN IF NOT EXISTS invoice_no TEXT,
    ADD COLUMN IF NOT EXISTS customer_code TEXT,
    ADD COLUMN IF NOT EXISTS issue_date DATE,
    ADD COLUMN IF NOT EXISTS supply_addr TEXT,
    ADD COLUMN IF NOT EXISTS pod TEXT,
    ADD COLUMN IF NOT EXISTS pdr TEXT,
    ADD COLUMN IF NOT EXISTS bill_state TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS bill_note TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS dup_of INT;
CREATE TABLE IF NOT EXISTS mailboxes (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    port INT NOT NULL DEFAULT 993,
    sec TEXT NOT NULL DEFAULT 'ssl',
    username TEXT NOT NULL DEFAULT '',
    password TEXT NOT NULL DEFAULT '',
    folder TEXT NOT NULL DEFAULT 'INBOX',
    senders TEXT NOT NULL DEFAULT '',
    mark_read BOOLEAN NOT NULL DEFAULT TRUE,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    last_check TEXT NOT NULL DEFAULT '',
    last_result TEXT NOT NULL DEFAULT ''
);
ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS family TEXT NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS supplier_recipes (
    supplier TEXT PRIMARY KEY,
    fields JSONB NOT NULL DEFAULT '{}',
    confirmed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- v3.5: persone di casa, case, conti e carte, rubrica, contratti (fornitore + codice cliente)
CREATE TABLE IF NOT EXISTS persons (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    short TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS houses (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS accounts (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'conto',
    last4 TEXT NOT NULL DEFAULT '',
    bank TEXT NOT NULL DEFAULT '',
    person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    linked_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    charge_day INTEGER,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS contacts (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    website TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS contracts (
    id SERIAL PRIMARY KEY,
    supplier TEXT NOT NULL,
    customer_code TEXT NOT NULL DEFAULT '',
    house_id INTEGER REFERENCES houses(id) ON DELETE SET NULL,
    person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    by_hand BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (supplier, customer_code)
);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS house_id INTEGER REFERENCES houses(id) ON DELETE SET NULL;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL;
CREATE TABLE IF NOT EXISTS saved_queries (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    spec TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS purpose TEXT NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS outflows (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    amount NUMERIC(12,2),
    months INT NOT NULL DEFAULT 1,
    next_date DATE NOT NULL,
    end_date DATE,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    house_id INTEGER REFERENCES houses(id) ON DELETE SET NULL,
    doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS card_spend (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    month DATE NOT NULL,
    amount NUMERIC(12,2) NOT NULL,
    PRIMARY KEY (account_id, month)
);
CREATE TABLE IF NOT EXISTS notif_out (
    chiave TEXT NOT NULL,
    due DATE NOT NULL,
    step INT NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chiave, due, step)
);
ALTER TABLE recurring ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT '';
ALTER TABLE recurring ADD COLUMN IF NOT EXISTS closed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE recurring ADD COLUMN IF NOT EXISTS house_id INTEGER REFERENCES houses(id) ON DELETE SET NULL;
ALTER TABLE recurring ADD COLUMN IF NOT EXISTS contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL;
ALTER TABLE recurring ADD COLUMN IF NOT EXISTS doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL;
CREATE TABLE IF NOT EXISTS rec_done (
    id SERIAL PRIMARY KEY,
    rec_id INTEGER NOT NULL REFERENCES recurring(id) ON DELETE CASCADE,
    done_on DATE NOT NULL DEFAULT CURRENT_DATE,
    contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    cost NUMERIC(12,2),
    doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE documents ADD COLUMN IF NOT EXISTS notice_days INT;
-- v3.7: garanzie, cartella 730, «cosa serve per», scheda emergenza
ALTER TABLE documents ADD COLUMN IF NOT EXISTS warranty_until DATE;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS warranty_item TEXT NOT NULL DEFAULT '';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS warranty_doc INT REFERENCES documents(id) ON DELETE SET NULL;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tax_year INT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tax_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tax_amount NUMERIC(12,2);
CREATE TABLE IF NOT EXISTS checklists (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS checklist_items (
    id SERIAL PRIMARY KEY,
    checklist_id INT NOT NULL REFERENCES checklists(id) ON DELETE CASCADE,
    pos INT NOT NULL DEFAULT 0,
    label TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '',
    doc_id INT REFERENCES documents(id) ON DELETE SET NULL,
    done BOOLEAN NOT NULL DEFAULT FALSE
);
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_blood TEXT NOT NULL DEFAULT '';
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_allergies TEXT NOT NULL DEFAULT '';
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_meds TEXT NOT NULL DEFAULT '';
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_doctor INT REFERENCES contacts(id) ON DELETE SET NULL;
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_contacts TEXT NOT NULL DEFAULT '';
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_notes TEXT NOT NULL DEFAULT '';
ALTER TABLE persons ADD COLUMN IF NOT EXISTS em_birth DATE;
"""

STOP = threading.Event()


# ---------------------------------------------------------------- scadenze
_DATA_RE = re.compile(r"(?<!\d)(\d{1,2})\s?[./\-]\s?(\d{1,2})\s?[./\-]\s?(\d{4}|\d{2})(?!\d)")
_CHIAVI_RE = re.compile(
    r"sca[dc]en[zx]a|scad\b\.?|valid[oa]\s+(?:fino|sino)|validit[àa]|expiry|expires|"
    r"expiration|valid\s+(?:until|thru|through)|date\s+of\s+expiry", re.I)
_IDENTITA_RE = re.compile(
    r"identit|identity|passaport|passport|patente|permesso di soggiorno|tessera sanitaria", re.I)


def _date_nel_testo(testo: str) -> list[tuple[int, date]]:
    trovate = []
    for m in _DATA_RE.finditer(testo):
        giorno, mese, anno = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if anno < 100:
            anno += 2000
        # errore tipico della lettura: un "1" scambiato per "4" (43.07.2026, 03.42.2036)
        if 40 <= giorno <= 49:
            giorno -= 30
        if 40 <= mese <= 49:
            mese -= 30
        if not 1990 <= anno <= 2100:
            continue
        try:
            trovate.append((m.start(), date(anno, mese, giorno)))
        except ValueError:
            pass
    return trovate


_EMISSIONE_RE = re.compile(
    r"emissione|emesso|emessa|rilascio|rilasciat[oa]|date\s+of\s+issue|issued|issue\s+date|"
    r"data\s+di\s+emiss", re.I)


def trova_data_documento(testo: str, scadenza: date | None = None) -> date | None:
    """Cerca la data di emissione/rilascio del documento. Ritorna None se non è sicura."""
    if not testo:
        return None
    oggi = date.today()
    date_trovate = [(p, d) for p, d in _date_nel_testo(testo)
                    if d <= oggi + timedelta(days=1) and d != scadenza]
    for k in _EMISSIONE_RE.finditer(testo):
        for pos, d in date_trovate:
            if k.end() <= pos <= k.end() + 100:
                return d
    if scadenza and _IDENTITA_RE.search(testo):
        # parole piccole illeggibili: la data di emissione è quella che precede la scadenza
        # di 3-10 anni (validità tipica delle tessere), non la data di nascita
        coppie = [d for _, d in date_trovate
                  if timedelta(days=1090) <= scadenza - d <= timedelta(days=3700)]
        if coppie:
            return max(coppie)
    return None


def trova_scadenza(testo: str) -> date | None:
    """Cerca nel testo la data di scadenza. Ritorna None se non è sicura."""
    if not testo:
        return None
    date_trovate = _date_nel_testo(testo)
    if not date_trovate:
        return None
    candidate = []
    for k in _CHIAVI_RE.finditer(testo):
        for pos, d in date_trovate:
            if k.end() <= pos <= k.end() + 100:
                candidate.append(d)
    if candidate:
        return max(candidate)
    if _IDENTITA_RE.search(testo):
        # documenti d'identità senza la parola "scadenza" leggibile: prendo la data più lontana,
        # ma solo se è futura (così non si scambiano la data di nascita o di emissione per una scadenza)
        oggi = date.today()
        valide = [d for _, d in date_trovate
                  if oggi < d and d.year <= oggi.year + 30]
        if valide:
            return max(valide)
    return None


# ---------------------------------------------------------------- v3.3: bollette e dati utili
INFO_VER = 4  # alzare quando cambia leggi_info(): i testi già letti vengono riesaminati (senza rifare l'OCR)
_BOLLETTA_RE = re.compile(
    r"bollett|fattura|totale\s+da\s+pagare|importo\s+da\s+pagare|da\s+pagare\s+entro|pagare\s+entro|"
    r"avviso\s+di\s+pagamento|pago\s?pa|bollettino|importo\s+dovuto|totale\s+dovuto", re.I)
_IMPORTO_CHIAVI = [r"totale\s+da\s+pagare", r"importo\s+da\s+pagare", r"totale\s+(?:dovuto|fattura|bolletta|documento)",
                   r"importo\s+(?:dovuto|totale|complessivo)", r"da\s+pagare", r"totale\s+euro", r"importo"]
_SOLDI_RE = re.compile(r"(?:€|euro|eur)?\s*(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2})(?!\d)\s*(?:€|euro|eur)?", re.I)
_PAGARE_RE = re.compile(r"pagare\s+entro|da\s+pagare\s+entro|scadenza\s+(?:del\s+)?pagamento|"
                        r"termine\s+(?:ultimo\s+)?(?:di\s+|per\s+il\s+)?pagamento|pagamento\s+entro|"
                        r"data\s+(?:di\s+)?scadenza(?!\s+(?:dell['’]offerta|delle\s+condizioni|del\s+contratto))|"
                        r"scadenza\s+fattura|scadenza\s+bolletta|entro\s+il|scade\s+il|"
                        r"(?<![\w'’])scadenza[ \t]*\n?[ \t]*(?=\d{1,2}/\d{1,2}/\d{4})", re.I)
_ADDEBITO_RE = re.compile(r"addebito\s+(?:diretto|automatico|in\s+conto|sul\s+(?:conto|c/c))|domiciliazion|"
                          r"sepa\s+direct\s+debit|\bsdd\b|\brid\b|verr[àa]\s+addebitat|addebito\s+salvo\s+buon\s+fine|"
                          r"pagamento\s+avverr[àa]\s+(?:con|tramite|mediante)\s+addebito", re.I)
_TARGA_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{2})\s?(\d{3})\s?([A-Z]{2})(?![A-Z0-9])")
_POLIZZA_RE = re.compile(r"polizza\s*(?:n\.?|nr\.?|n°|numero|num\.?)?\s*[:.]?\s*([A-Z0-9][A-Z0-9/\-.]{3,24})", re.I)


# v3.4.4: polizze a rate. Il certificato dice fino a quando la copertura è PAGATA (la vera scadenza);
# il contratto dice il frazionamento e la scadenza della prossima rata.
_FRAZ = {"mensile": 1, "bimestrale": 2, "trimestrale": 3, "quadrimestrale": 4, "semestrale": 6, "annuale": 12}
_FRAZ_RE = re.compile(r"(?:frazionamento|periodicit[àa])(?:\s+del)?\s+premio\s*:?[^\n]{0,80}?"
                      r"\b(mensile|bimestrale|trimestrale|quadrimestrale|semestrale|annuale)\b", re.I)
_RATA_RE = re.compile(r"scadenza\s+(?:della\s+)?(?:prima|prossima)\s+rata|prossima\s+rata|rata\s+successiva\s+(?:il|al)", re.I)
_PAGATO_RE = re.compile(r"periodo\s+di\s+assicurazione\s+per\s+il\s+quale\s+[eèé]['’]?\s*stato\s+pagato", re.I)
_PAGATO_FINE_RE = re.compile(r"(?<![a-z])alle\s+ore\s*(?:24|ventiquattro)?\s*(?:del(?:\s+giorno)?)?\s*"
                             r"(\d{1,2}\s?[./\-]\s?\d{1,2}\s?[./\-]\s?\d{4})", re.I)


def leggi_polizza(testo: str) -> dict:
    """Frazionamento, prossima rata e relativo importo (contratto); fine del periodo pagato (certificato)."""
    out: dict = {}
    m = _FRAZ_RE.search(testo)
    if m:
        out["fraz"] = _FRAZ[m.group(1).lower()]
    for k in _RATA_RE.finditer(testo):
        d = _date_nel_testo(testo[k.end():k.end() + 60])
        if d:
            out["rata"] = d[0][1]
            break
    k = re.search(r"rate\s+successive", testo, re.I)
    if k and out.get("fraz", 12) < 12:
        t = testo[k.end():k.end() + 600]
        j = re.search(r"totale\s+da\s+pagare", t, re.I)
        if j:
            for s_ in _SOLDI_RE.finditer(t[j.end():j.end() + 40]):
                v = _euro(s_.group(1))
                if v and 0 < v < 100000:
                    out["rata_importo"] = round(v, 2)
                    break
        else:  # etichette separate dai valori: la colonna di importi, l'ultimo è il totale
            col = []
            for riga in t.split("\n")[1:]:
                m2 = re.fullmatch(r"\s*-?\s*€\s*(\d{1,3}(?:\.\d{3})*,\d{2})\s*", riga)
                if not m2:
                    if col:
                        break
                    continue
                col.append(_euro(m2.group(1)))
            if len(col) >= 2 and col[-1]:
                out["rata_importo"] = round(col[-1], 2)
    m = _PAGATO_RE.search(testo)
    if m:
        pezzo = testo[m.end():m.end() + 300]
        f = _PAGATO_FINE_RE.search(pezzo)
        d = _date_nel_testo(f.group(1)) if f else []
        if not d:  # in mancanza dell'«alle ore 24 del», la data più lontana nel riquadro
            tutte = _date_nel_testo(pezzo)
            d = [max(tutte, key=lambda x: x[1])] if tutte else []
        if d:
            out["pagato_fino"] = d[0][1]
    # v3.6: il preavviso di disdetta («disdetta … almeno 30 giorni prima della scadenza», «preavviso di 60 giorni»)
    m = re.search(r"(?:disdett\w*|recesso)[^.]{0,120}?(?:almeno|entro|preavviso\s+di)\s+(\d{1,3}|un|due|tre|sei)\s+"
                  r"(giorn\w*|mes\w*)", testo, re.I) or \
        re.search(r"preavviso\s+(?:di\s+)?(?:almeno\s+)?(\d{1,3}|un|due|tre|sei)\s+(giorn\w*|mes\w*)[^.]{0,80}?disdett", testo, re.I)
    if m:
        n = {"un": 1, "due": 2, "tre": 3, "sei": 6}.get(m.group(1).lower()) or int(m.group(1))
        giorni = n * 30 if m.group(2).lower().startswith("mes") else n
        if 1 <= giorni <= 365:
            out["preavviso"] = giorni
    return out


def _euro(t: str) -> float | None:
    try:
        return float(t.replace(".", "").replace(",", ".")) if "," in t else float(t)
    except ValueError:
        return None


def leggi_info(testo: str) -> dict:
    """Dal testo letto: se è una bolletta/fattura, importo, data entro cui pagare e addebito automatico;
    sempre: targa e numero di polizza. Ritorna solo le chiavi trovate."""
    out: dict = {}
    if not testo:
        return out
    for m in _TARGA_RE.finditer(testo.upper()):
        vicino = testo[max(0, m.start() - 60):m.start()].lower()
        if "targa" in vicino or "veicolo" in vicino or "auto" in vicino or "targ" in vicino:
            out["targa"] = "".join(m.groups())
            break
    m = _POLIZZA_RE.search(testo)
    if m and re.search(r"\d", m.group(1)) and len(re.sub(r"\D", "", m.group(1))) >= 4:
        out["polizza"] = m.group(1).strip(".-/")
    if not _BOLLETTA_RE.search(testo) or _IDENTITA_RE.search(testo):
        return out
    if _FRAZ_RE.search(testo) or _PAGATO_RE.search(testo) or \
            re.search(r"(?:contratto|certificato)\s+di\s+assicurazione", testo, re.I):
        return out  # v3.4.4: le polizze hanno le loro rate (leggi_polizza), non sono bollette
    out["bolletta"] = True
    for chiave in _IMPORTO_CHIAVI:
        trovato = None
        for k in re.finditer(chiave, testo, re.I):
            for s_ in _SOLDI_RE.finditer(testo[k.end():k.end() + 80]):
                v = _euro(s_.group(1))
                if v is not None and 0 < v < 100000:
                    trovato = v
                    break
            if trovato:
                break
        if trovato:
            out["importo"] = round(trovato, 2)
            break
    date_trovate = _date_nel_testo(testo)
    oggi = date.today()
    polizza = re.search(r"polizz", testo, re.I)
    for k in _PAGARE_RE.finditer(testo):
        if polizza and re.fullmatch(r"scadenza\s*", k.group(0), re.I):
            continue  # in una polizza «Scadenza» è la fine del contratto, non il termine di pagamento
        cand = [d for pos, d in date_trovate if k.end() <= pos <= k.end() + 60
                and oggi - timedelta(days=400) <= d <= oggi + timedelta(days=400)]
        if cand:
            out["entro"] = cand[0]
            break
    if _ADDEBITO_RE.search(testo):
        out["addebito"] = True
    return out



# ---------------------------------------------------------------- v3.3.2: dati della bolletta e «ricette»
FORNITORI = ["Enel Energia", "Servizio Elettrico Nazionale", "Iren Acqua", "Iren Mercato", "Iren", "Active Network", "Alperia", "A2A", "Edison", "Hera",
             "Plenitude", "Eni", "Acea", "Sorgenia", "Engie", "Illumia", "Estra", "E.ON", "Duferco", "Octopus",
             "Pulsee", "Wekiwi", "NeN", "Dolomiti Energia", "AGSM AIM", "Acinque", "Optima", "Iberdrola",
             "Axpo", "Tim", "Vodafone", "WindTre", "Fastweb", "Iliad", "Sky", "Telepass", "Poste Italiane"]
CAMPI_BOLLETTA = {  # campo: (etichetta per l'utente, tipo)
    "supplier": ("Fornitore", "testo"), "invoice_no": ("Numero fattura", "codice"),
    "customer_code": ("Codice cliente", "codice"), "issue_date": ("Data di emissione", "data"),
    "supply_addr": ("Indirizzo della fornitura", "riga"), "pod": ("POD (luce)", "codice"),
    "pdr": ("PDR (gas)", "codice"), "amount": ("Importo", "soldi"), "pay_due": ("Termine di pagamento", "data")}
_ETICHETTE_GENERICHE = {
    "invoice_no": [r"fattura\s+(?:n\.?|nr\.?|n°|numero)", r"numero\s+(?:della\s+)?fattura(?:\s+elettronica)?",
                   r"n\.\s*fattura", r"numero\s+documento", r"bolletta\s+(?:n\.?|nr\.?|n°|numero)", r"fattura\b"],
    "customer_code": [r"codice\s+cliente", r"cod\.\s*cliente", r"numero\s+cliente", r"n\.\s*cliente",
                      r"codice\s+utente", r"codice\s+contratto", r"numero\s+contratto", r"n\.\s*contratto"],
    "issue_date": [r"data\s+(?:di\s+)?emissione", r"emess[ao]\s+(?:il|in\s+data)", r"data\s+fattura", r"data\s+documento",
                   r"fattura\s+(?:n\.?|nr\.?|n°)\s*\S+\s+del",
                   # «Fattura n.: 123456 2026» e sotto «Data: 15/01/2026»
                   r"fattura\s+(?:n\.?|nr\.?|n°)\s*:?[^\n]{0,30}\n[ \t]*data\s*:"],
    # solo come intestazione (seguita da «:» o da un a capo), non dentro le frasi delle condizioni generali
    # e a inizio riga (non «b) l'indirizzo di fornitura» negli elenchi delle condizioni)
    "supply_addr": [r"(?m)^[ \t]*indirizzo\s+(?:di\s+|della\s+)?(?:fornitura|riconsegna|prelievo)\s*(?::|\n)",
                    r"(?m)^[ \t]*luogo\s+di\s+fornitura\s*(?::|\n)",
                    r"(?m)^[ \t]*indirizzo\s+(?:dell['’]\s*)?utenza\s*(?::|\n)",
                    r"(?m)^[ \t]*punto\s+di\s+(?:fornitura|prelievo)\s*(?::|\n)",
                    r"(?m)^[ \t]*ubicazione\s+(?:della\s+)?fornitura\s*(?::|\n)",
                    r"dati\s+(?:della\s+)?fornitura[^\n]*\n(?:[^\n]*\n)?[ \t]*indirizzo[ \t]*:?[ \t]*\n",
                    r"fornitura\s+sita\s+in"],
}
_CODICE_RE = re.compile(r"(?<![A-Z0-9])(?=[A-Z0-9/\-]*\d)(?=(?:[^\d\s]*\d){3})[A-Z0-9][A-Z0-9/\-]{3,24}(?![A-Z0-9])")
_POD_RE = re.compile(r"(?<![A-Z0-9])(IT\d{3}E\d{7,9}[A-Z0-9]?)(?![A-Z0-9])")
_PDR_RE = re.compile(r"PDR[^\d\n]{0,25}\n?[^\d\n]{0,25}(\d{14})(?!\d)", re.I)


_MESI_RE = re.compile(r"(?<!\d)(\d{1,2})\s+(gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|"
                      r"settembre|ottobre|novembre|dicembre)\s+(\d{4})(?!\d)", re.I)
_MESI_N = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
           "ottobre", "novembre", "dicembre"]


def _date_a_parole(testo: str) -> list[tuple[int, date]]:
    out = []
    for m in _MESI_RE.finditer(testo):
        try:
            out.append((m.start(), date(int(m.group(3)), _MESI_N.index(m.group(2).lower()) + 1, int(m.group(1)))))
        except ValueError:
            pass
    return out


def _dopo(testo: str, etichetta: str, tipo: str, finestra: int = 120):
    """Il primo valore del tipo giusto dopo l'etichetta (regex) nel testo."""
    for m in re.finditer(etichetta, testo, re.I):
        pezzo = testo[m.end():m.end() + finestra]
        if tipo == "data":
            d = _date_nel_testo(pezzo) + _date_a_parole(pezzo)
            if d:
                return min(d)[1]
        elif tipo == "soldi":
            for s_ in _SOLDI_RE.finditer(pezzo):
                v = _euro(s_.group(1))
                if v is not None and abs(v) < 100000:
                    return round(v, 2)
        elif tipo == "codice":
            for c_ in _CODICE_RE.finditer(pezzo.upper()):
                t = c_.group(0).strip("/-")
                if re.fullmatch(r"(?:19|20)\d\d", t):
                    continue  # un anno, non un codice
                if not _DATA_RE.fullmatch(t) and not re.fullmatch(r"\d{1,2}[/\-]\d{1,2}([/\-]\d{2,4})?", t):
                    return t
        elif tipo == "riga":
            righe = [r.strip(" :.-\t") for r in pezzo.split("\n")]
            righe = [r for r in righe if len(re.sub(r"\W", "", r)) >= 5]
            if righe:
                riga = righe[0]
                if len(riga) < 25 and len(righe) > 1 and re.match(r"\d{5}\b", righe[1]):
                    riga += ", " + righe[1]  # via + CAP e comune sulla riga dopo
                return riga[:120]
    return None


def _fornitore(testo: str, mittente: str = "") -> str | None:
    base = f"{mittente}\n{testo[:4000]}"
    for f in FORNITORI:
        if re.search(r"(?<![A-Za-z])" + re.escape(f) + r"(?![A-Za-z])", base, re.I):
            return f
    m = re.search(r"@(?:[\w-]+\.)*?([\w-]+)\.(?:it|eu|com|net)\b", mittente or "")
    return m.group(1).capitalize() if m else None


def leggi_bolletta(testo: str, mittente: str = "", ricetta: dict | None = None) -> dict:
    """Tutti i dati della bolletta: prima la «ricetta» imparata per il fornitore, poi le regole generali."""
    info = leggi_info(testo)
    out = {"supplier": _fornitore(testo, mittente)}
    if info.get("importo") is not None:
        out["amount"] = info["importo"]
    if info.get("entro"):
        out["pay_due"] = info["entro"]
    out["autopay"] = bool(info.get("addebito"))
    for campo, etichette in _ETICHETTE_GENERICHE.items():
        tipo = CAMPI_BOLLETTA[campo][1]
        for e in etichette:
            v = _dopo(testo, e, tipo)
            if v:
                out[campo] = v
                break
    m = _POD_RE.search(testo.upper().replace(" ", ""))
    if m:
        out["pod"] = m.group(1)
    m = _PDR_RE.search(testo)
    if m:
        out["pdr"] = m.group(1)
    for campo, etichetta in (ricetta or {}).items():
        if campo in CAMPI_BOLLETTA and etichetta:
            v = _dopo(testo, etichetta_re(etichetta), CAMPI_BOLLETTA[campo][1])
            if v:
                out[campo] = v
    return {k: v for k, v in out.items() if v not in (None, "")}


def etichetta_re(etichetta: str) -> str:
    """v3.4.5: l'etichetta imparata come espressione: tra una parola e l'altra spazi, a capo o punteggiatura
    («n cliente» trova anche «N. cliente:»)."""
    parole = re.findall(r"[A-Za-zÀ-ÿ0-9'’]+", etichetta)
    return r"[\s.:,°'’/-]+".join(map(re.escape, parole)) if parole else r"(?!)"


def pulisci_etichetta(t: str) -> str:
    """Un'etichetta scritta o selezionata dall'utente: solo parole, minuscole, al massimo 6."""
    parole = [w for w in re.findall(r"[A-Za-zÀ-ÿ'’]+", t or "")]
    return " ".join(parole[-6:]).lower()[:80]


def rileggi_fornitore(c, fornitore: str, salvo: int | None = None) -> tuple[int, int]:
    """v3.4.5: dopo aver imparato (o corretto) la ricetta, rilegge le bollette già archiviate di quel fornitore
    che Tabularium aveva letto da solo. Non tocca quelle confermate a mano. Ritorna (rilette, ora a posto)."""
    ric = c.execute("SELECT fields FROM supplier_recipes WHERE lower(supplier)=lower(%s)", (fornitore,)).fetchone()
    righe = c.execute("""SELECT id, ocr_text, extra, bill_state FROM documents
                         WHERE deleted_at IS NULL AND lower(supplier)=lower(%s) AND pay_auto
                         AND bill_state IN ('', 'verifica', 'ok') AND id <> %s""",
                      (fornitore, salvo or 0)).fetchall()
    bolle = funzione_attiva(c, "bollette")
    ok = 0
    for r in righe:
        b = leggi_bolletta(r["ocr_text"] or "", (r["extra"] or {}).get("mittente", ""), ric["fields"] if ric else None)
        c.execute("""UPDATE documents SET invoice_no=coalesce(%s, invoice_no), customer_code=coalesce(%s, customer_code),
                            issue_date=coalesce(%s, issue_date), supply_addr=coalesce(%s, supply_addr),
                            pod=coalesce(%s, pod), pdr=coalesce(%s, pdr), amount=coalesce(%s, amount),
                            pay_due=coalesce(%s, pay_due), autopay = autopay OR %s
                     WHERE id=%s""",
                  (b.get("invoice_no"), b.get("customer_code"), b.get("issue_date"), b.get("supply_addr"),
                   b.get("pod"), b.get("pdr"), b.get("amount"), b.get("pay_due"), bool(b.get("autopay")), r["id"]))
        collega_bolletta(c, r["id"])
        if bolle and controlla_bolletta(c, r["id"]) == "ok" and r["bill_state"] != "ok":
            ok += 1
    return len(righe), ok


def _forme(valore) -> list[str]:
    if isinstance(valore, date):
        return [valore.strftime(f) for f in ("%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%d/%m/%y")]
    if isinstance(valore, (int, float)):
        v = f"{valore:.2f}"
        return [v.replace(".", ","), v]
    return [str(valore)]


def impara_etichetta(testo: str, valore) -> str | None:
    """Le parole che precedono il valore nel testo (sulla stessa riga o su quella prima): la «ricetta»."""
    for forma in _forme(valore):
        i = testo.find(forma) if forma else -1
        if i < 0 and isinstance(valore, str):
            i = testo.upper().find(forma.upper())
        if i < 0:
            continue
        prima = testo[max(0, i - 160):i]
        righe = [r for r in prima.split("\n")]
        for r in reversed(righe):
            parole = [re.sub(r"[^A-Za-zÀ-ÿ'’]+", "", w) for w in r.split() if not re.search(r"\d", w)]
            parole = [w for w in parole if w]
            if len(" ".join(parole)) >= 4:
                return " ".join(parole[-5:]).lower()
    return None


def controlla_bolletta(c, doc_id: int) -> str:
    """Decide se la bolletta è buona, da verificare o un possibile doppione. Ritorna lo stato."""
    d = c.execute("""SELECT id, supplier, invoice_no, customer_code, issue_date, amount, pay_due, autopay, sha256
                     FROM documents WHERE id=%s""", (doc_id,)).fetchone()
    if not d:
        return ""
    doppio = None
    if d["supplier"] and d["invoice_no"]:
        doppio = c.execute("""SELECT id FROM documents WHERE id<>%s AND deleted_at IS NULL AND lower(supplier)=lower(%s)
                              AND upper(invoice_no)=upper(%s) ORDER BY id LIMIT 1""",
                           (doc_id, d["supplier"], d["invoice_no"])).fetchone()
    elif d["supplier"] and d["issue_date"] and d["amount"] is not None:
        doppio = c.execute("""SELECT id FROM documents WHERE id<>%s AND deleted_at IS NULL AND lower(supplier)=lower(%s)
                              AND issue_date=%s AND amount=%s ORDER BY id LIMIT 1""",
                           (doc_id, d["supplier"], d["issue_date"], d["amount"])).fetchone()
    if doppio:
        c.execute("UPDATE documents SET bill_state='doppione', dup_of=%s WHERE id=%s", (doppio["id"], doc_id))
        return "doppione"
    motivi = []
    ric = c.execute("SELECT fields FROM supplier_recipes WHERE lower(supplier)=lower(%s)",
                    (d["supplier"] or "",)).fetchone() if d["supplier"] else None
    if not ric:
        motivi.append("fornitore nuovo: controlla i dati una volta, poi Tabularium li legge da solo")
    for campo in ("supplier", "invoice_no", "issue_date", "amount"):
        if d[campo] in (None, ""):
            motivi.append(f"manca: {CAMPI_BOLLETTA[campo][0].lower()}")
    if not d["pay_due"] and not d["autopay"]:
        motivi.append("manca: data di pagamento")
    if d["pay_due"] and d["issue_date"] and d["pay_due"] < d["issue_date"]:
        motivi.append("la data di pagamento viene prima dell'emissione")
    if d["amount"] is not None and d["supplier"]:
        media = c.execute("""SELECT avg(amount) AS m, count(*) AS n FROM documents
                             WHERE id<>%s AND deleted_at IS NULL AND bill_state='ok' AND lower(supplier)=lower(%s)
                             AND coalesce(customer_code,'')=coalesce(%s,'') AND amount > 0""",
                          (doc_id, d["supplier"], d["customer_code"])).fetchone()
        if media["n"] and media["n"] >= 2 and float(d["amount"]) > 2 * float(media["m"]):
            motivi.append(f"importo molto più alto del solito (media {float(media['m']):.2f} €)".replace(".", ","))
    stato = "verifica" if motivi else "ok"
    c.execute("UPDATE documents SET bill_state=%s, dup_of=NULL, bill_note=%s WHERE id=%s",
              (stato, "; ".join(motivi), doc_id))
    return stato


def funzione_attiva(c, chiave: str) -> bool:
    return imp_leggi(c).get("fz_" + chiave, "1") == "1"


def riesamina_info() -> None:
    """Una volta, dopo l'aggiornamento: cerca importi, date di pagamento, targhe e polizze nei testi
    già letti (senza rifare la lettura). Toglie la «scadenza» automatica se era la data di pagamento."""
    while not STOP.is_set():
        with pool.connection() as c:
            righe = c.execute("""SELECT id, ocr_text, expiry, expiry_auto FROM documents
                                 WHERE info_ver < %s AND ocr_state IN ('ok','fail','skip') ORDER BY id LIMIT 50""",
                              (INFO_VER,)).fetchall()
            if not righe:
                # v3.4.8, una volta: proposta della famiglia per bollette e polizze già archiviate senza famiglia
                if imp_leggi(c).get("fam_tipo_fatto") != "1":
                    for d in c.execute("""SELECT id FROM documents WHERE deleted_at IS NULL AND family_id IS NULL
                                          AND suggest IS NULL AND (supplier IS NOT NULL OR extra ? 'polizza'
                                          OR extra ? 'certificato' OR extra ? 'fraz')""").fetchall():
                        try:
                            classifica_doc(c, d["id"])
                        except Exception:
                            pass
                    imp_scrivi(c, fam_tipo_fatto="1")
                return
            for r in righe:
                testo = r["ocr_text"] or ""
                scad = applica_info(c, r["id"], testo, r["expiry"])
                if scad and scad != r["expiry"] and (r["expiry_auto"] or not r["expiry"]):
                    c.execute("UPDATE documents SET expiry=%s, expiry_auto=TRUE WHERE id=%s AND NOT expiry_off",
                              (scad, r["id"]))
                if r["expiry_auto"] and r["expiry"] and scad is None:
                    c.execute("UPDATE documents SET expiry=NULL, expiry_auto=FALSE WHERE id=%s", (r["id"],))


def applica_info(c, doc_id: int, testo: str, scad: date | None = None) -> date | None:
    """Salva importo, data di pagamento e dati letti. Ritorna la scadenza da usare: se la «scadenza»
    trovata è in realtà la data entro cui pagare una bolletta, non è la scadenza del documento."""
    info = leggi_info(testo)
    extra = {k: info[k] for k in ("targa", "polizza") if k in info}
    pol = leggi_polizza(testo) if testo else {}
    if pol.get("fraz"):
        extra["fraz"] = pol["fraz"]
    if pol.get("rata"):
        extra["rata"] = pol["rata"].isoformat()
    if pol.get("rata_importo"):
        extra["rata_importo"] = pol["rata_importo"]
    if pol.get("preavviso"):  # v3.6: preavviso di disdetta, solo se non l'ha già scritto l'utente
        c.execute("UPDATE documents SET notice_days=%s WHERE id=%s AND notice_days IS NULL", (pol["preavviso"], doc_id))
    if pol.get("pagato_fino"):
        extra["certificato"] = True
        extra["pagato_fino"] = pol["pagato_fino"].isoformat()
        scad = pol["pagato_fino"]  # la copertura finisce qui, anche se il contratto dura di più
    c.execute("UPDATE documents SET extra = extra || %s::jsonb, info_ver=%s WHERE id=%s",
              (json.dumps(extra), INFO_VER, doc_id))
    if info.get("bolletta"):
        c.execute("""UPDATE documents SET amount = coalesce(%s, amount), pay_due = coalesce(%s, pay_due),
                            autopay = autopay OR %s, pay_auto = TRUE
                     WHERE id=%s AND (pay_auto OR (amount IS NULL AND pay_due IS NULL))""",
                  (info.get("importo"), info.get("entro"), bool(info.get("addebito")), doc_id))
        # v3.3.2: tutti i dati della bolletta, con la «ricetta» del fornitore se c'è
        r = c.execute("SELECT extra, bill_state, pay_auto FROM documents WHERE id=%s", (doc_id,)).fetchone()
        mitt = (r["extra"] or {}).get("mittente", "") if r else ""
        forn = _fornitore(testo, mitt)
        ric = c.execute("SELECT fields FROM supplier_recipes WHERE lower(supplier)=lower(%s)",
                        (forn or "",)).fetchone() if forn else None
        b = leggi_bolletta(testo, mitt, ric["fields"] if ric else None)
        if r and r["pay_auto"] and r["bill_state"] in ("", "verifica", None):
            c.execute("""UPDATE documents SET supplier=%s, invoice_no=%s, customer_code=%s, issue_date=%s,
                                supply_addr=%s, pod=%s, pdr=%s,
                                amount=coalesce(%s, amount), pay_due=coalesce(%s, pay_due), autopay = autopay OR %s
                         WHERE id=%s""",
                      (b.get("supplier"), b.get("invoice_no"), b.get("customer_code"), b.get("issue_date"),
                       b.get("supply_addr"), b.get("pod"), b.get("pdr"), b.get("amount"), b.get("pay_due"),
                       bool(b.get("autopay")), doc_id))
            collega_bolletta(c, doc_id)  # v3.5: casa, intestatario, conto/carta
            if funzione_attiva(c, "bollette"):
                controlla_bolletta(c, doc_id)
        # una bolletta non «scade»: le date che trova sono di pagamento o dell'offerta (v3.3.2)
        if re.search(r"bollett|fattur", testo, re.I) and not re.search(r"polizz", testo, re.I):
            return None
        if scad and scad == info.get("entro"):
            return None
    if pol.get("pagato_fino"):
        # arriva il certificato nuovo (rata pagata): quelli vecchi della stessa auto o polizza non avvisano più
        chiavi = [(k, extra[k]) for k in ("targa", "polizza") if extra.get(k)]
        for k, v in chiavi:
            c.execute("""UPDATE documents SET expiry_off=TRUE WHERE id<>%s AND deleted_at IS NULL
                         AND extra->>'certificato'='true' AND extra->>%s=%s AND NOT expiry_off
                         AND expiry IS NOT NULL AND expiry < %s""", (doc_id, k, v, pol["pagato_fino"]))
    return scad


# ---------------------------------------------------------------- zona a lettura ottica (MRZ)
# Le righe con i «<<<» in fondo a carte d'identità elettroniche e passaporti contengono la data di
# scadenza in forma standard, protetta da cifre di controllo: se il controllo torna, la data è sicura.
_MRZ_CIFRE = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2",
                            "S": "5", "B": "8", "G": "6", "T": "7"})
_MRZ_RIGA2 = re.compile(r"([0-9OQDILZSBGT]{6})([0-9OQDILZSBGT])([MFX<])([0-9OQDILZSBGT]{6})([0-9OQDILZSBGT])")


def _mrz_controllo(campo: str) -> int:
    pesi, tot = (7, 3, 1), 0
    for i, ch in enumerate(campo):
        if ch.isdigit():
            v = int(ch)
        elif ch.isalpha():
            v = ord(ch) - 55
        else:
            v = 0
        tot += v * pesi[i % 3]
    return tot % 10


def _mrz_data(aammgg: str, futura: bool) -> date | None:
    try:
        aa, mm, gg = int(aammgg[:2]), int(aammgg[2:4]), int(aammgg[4:])
        anno = 2000 + aa
        if not futura and anno > date.today().year:
            anno -= 100
        return date(anno, mm, gg)
    except ValueError:
        return None


def leggi_mrz(testo: str) -> date | None:
    """Data di scadenza letta dalla zona MRZ, solo se le cifre di controllo tornano."""
    if not testo or "<" not in testo.replace("«", "<").replace("‹", "<"):
        return None
    for riga in testo.splitlines():
        r = re.sub(r"\s+", "", riga.upper().replace("«", "<").replace("‹", "<"))
        if r.count("<") < 2 and len(r) < 25:
            continue
        for m in _MRZ_RIGA2.finditer(r):
            nascita, c1, _, scad, c2 = (g.translate(_MRZ_CIFRE) for g in m.groups())
            if not (nascita.isdigit() and scad.isdigit() and c1.isdigit() and c2.isdigit()):
                continue
            if _mrz_controllo(nascita) != int(c1) or _mrz_controllo(scad) != int(c2):
                continue
            d = _mrz_data(scad, futura=True)
            if d and 1990 <= d.year <= 2100 and _mrz_data(nascita, futura=False):
                return d
    return None


# ---------------------------------------------------------------- lettura del testo (OCR)
OCR_VERSION = 5  # 5 = v3.1 (MRZ, PDF con immagini): alla prima partenza tutti i documenti vengono riletti  # alzare quando cambia il metodo di lettura: i documenti vengono riletti da soli


def _tesseract(png: bytes, psm: int) -> str:
    if not TESSERACT:
        raise RuntimeError("Il programma di lettura (Tesseract) non è stato trovato: " + (
            "rilancia INSTALLA.BAT per ripararlo." if PIATTAFORMA == "Windows"
            else "esegui «docker compose up -d --build» per ricostruirlo."))
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "pagina.png"
        f.write_bytes(png)
        r = subprocess.run(
            [TESSERACT, str(f), "stdout", "-l", "ita+eng", "--psm", str(psm)],
            capture_output=True, text=True, timeout=240,
            encoding="utf-8", errors="replace", creationflags=SENZA_FINESTRA)
        return r.stdout or ""


def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def prepara_per_ocr(im: Image.Image, canale: int | None = None) -> Image.Image:
    """Ritaglia il contenuto (una tessera su un foglio bianco), lo ingrandisce e ne aumenta il contrasto."""
    g = im.convert("RGB").split()[canale] if canale is not None else ImageOps.grayscale(im)
    # area non bianca: soglia sul "quasi bianco"
    maschera = ImageOps.grayscale(im).point(lambda v: 255 if v < 243 else 0)
    box = maschera.getbbox()
    if box:
        w, h = g.size
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw > w * 0.1 and bh > h * 0.1:  # ignora puntini e polvere
            mx, my = int(bw * 0.04) + 4, int(bh * 0.04) + 4
            g = g.crop((max(0, box[0] - mx), max(0, box[1] - my),
                        min(w, box[2] + mx), min(h, box[3] + my)))
    lato = max(g.size)
    if lato < 2600:  # il testo piccolo si legge molto meglio ingrandito
        f = min(5.0, 2600 / lato)
        g = g.resize((int(g.width * f), int(g.height * f)), Image.LANCZOS)
    elif lato > 4200:
        f = 4200 / lato
        g = g.resize((int(g.width * f), int(g.height * f)), Image.LANCZOS)
    return ImageOps.autocontrast(g, cutoff=2)


def _riconosce(testo: str) -> bool:
    return bool(trova_scadenza(testo) or trova_data_documento(testo))


def _completo(passi: list[str]) -> bool:
    scad = _voto([trova_scadenza(p) for p in passi])
    return bool(scad and _voto([trova_data_documento(p, scad) for p in passi]))


PAROLE_CHIAVE = ("scadenza", "emissione", "repubblica", "italiana", "identit", "cognome", "nome",
                 "nato", "cittadinanza", "statura", "validit", "expiry", "issued", "surname", "birth")


def _punti(testo: str) -> int:
    t = testo.lower()
    return sum(1 for k in PAROLE_CHIAVE if k in t) + len(_date_nel_testo(testo))


def _regioni(im: Image.Image) -> list[Image.Image]:
    """Divide un foglio in blocchi separati da strisce bianche (es. fronte e retro di una tessera)."""
    g = ImageOps.grayscale(im)
    w, h = g.size
    riga = g.point(lambda v: 255 if v < 243 else 0).resize((1, h), Image.BOX)
    pieno = [riga.getpixel((0, y)) > 255 * 0.004 for y in range(h)]
    blocchi, inizio, vuote = [], None, 0
    for y, p in enumerate(pieno):
        if p:
            if inizio is None:
                inizio = y
            fine, vuote = y, 0
        elif inizio is not None:
            vuote += 1
            if vuote > h * 0.10:
                blocchi.append((inizio, fine))
                inizio = None
    if inizio is not None:
        blocchi.append((inizio, fine))
    blocchi = [b for b in blocchi if b[1] - b[0] > h * 0.08] or [(0, h)]
    return [im.crop((0, max(0, y0 - 10), w, min(h, y1 + 10))) for y0, y1 in blocchi]


def _orienta(reg: Image.Image) -> tuple[Image.Image, int]:
    """Prova le rotazioni e tiene quella in cui si leggono più parole attese. Ritorna (immagine, gradi)."""
    def prova(img, gradi):
        r = img.rotate(gradi, expand=True) if gradi else img
        return _punti(_tesseract(_png(prepara_per_ocr(r)), 11)), r
    mig = (0, None)
    punteggi = {}
    for gradi in (0, 180):
        p, r = prova(reg, gradi)
        punteggi[gradi] = (p, r)
    best = max(punteggi, key=lambda k: (punteggi[k][0], k == 0))
    if punteggi[best][0] >= 2:
        return punteggi[best][1], best
    for gradi in (90, 270):
        p, r = prova(reg, gradi)
        punteggi[gradi] = (p, r)
    best = max(punteggi, key=lambda k: (punteggi[k][0], k == 0))
    if punteggi[best][0] < 2:
        return reg, 0
    return punteggi[best][1], best


def _passi_regione(reg: Image.Image) -> list[str]:
    """Più letture della stessa regione a ingrandimenti diversi (le cifre cambiano da una all'altra)."""
    g = ImageOps.grayscale(reg)
    box = ImageOps.grayscale(reg).point(lambda v: 255 if v < 243 else 0).getbbox()
    if box:
        g = g.crop(box)
    passi = []
    for lato in (1800, 2600, 3400):
        f = min(5.0, lato / max(g.size))
        x = g.resize((int(g.width * f), int(g.height * f)), Image.LANCZOS)
        x = ImageOps.autocontrast(x, cutoff=2)
        passi += [_tesseract(_png(x), p) for p in (6, 11, 3)]
        if lato >= 2600 and _completo(passi):
            break
    return passi


def leggi_immagine(im: Image.Image) -> tuple[list[str], str]:
    """Legge un'immagine: separa i blocchi, raddrizza ciascuno e lo legge con più tentativi."""
    passi, nota = [], ""
    for reg in _regioni(im):
        reg2, gradi = _orienta(reg)
        if gradi:
            giro = (360 - gradi) % 360
            nota = nota or (f"Il documento sembra girato: l'ho letto ruotandolo di {gradi} gradi. "
                            f"Per sistemarlo usa «Ruota» ({giro} gradi in senso orario).")
        passi += _passi_regione(reg2)
    return passi, nota


def _voto(valori: list):
    """La data letta più volte nei diversi tentativi vince; a parità, la prima trovata."""
    valori = [v for v in valori if v]
    if not valori:
        return None
    conta: dict = {}
    for v in valori:
        conta[v] = conta.get(v, 0) + 1
    return max(conta, key=lambda k: (conta[k], -valori.index(k)))


def leggi_testo(path: Path, mime: str) -> tuple[list[str], str]:
    """Ritorna (testi letti nei vari tentativi, nota)."""
    passi, nota = [], ""
    if mime == "application/pdf":
        with fitz.open(path) as d:
            for i, pagina in enumerate(d):
                if i >= 10:
                    break
                t = pagina.get_text().strip()
                # Quanta parte della pagina è coperta da immagini (foto, scansioni incollate)?
                area = max(pagina.rect.width * pagina.rect.height, 1)
                coperta = 0.0
                for info in pagina.get_image_info():
                    b = fitz.Rect(info["bbox"]) & pagina.rect
                    if not b.is_empty:
                        coperta += b.width * b.height
                con_immagini = coperta / area >= 0.10
                if t:
                    passi.append(t)
                # v3.0.1: si legge con l'OCR anche un PDF che ha un po' di testo ma il contenuto in immagini
                # (es. «FRONTE / RETRO» scritti sopra la foto della carta d'identità).
                if len(t) < 40 or con_immagini:
                    r = pagina.rect
                    zoom = min(400 / 72, 4500 / max(r.width, r.height, 1))
                    pix = pagina.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
                    with Image.open(io.BytesIO(pix.tobytes("png"))) as im:
                        p, n = leggi_immagine(im.convert("RGB"))
                    passi += p
                    nota = nota or n
    elif mime.startswith("image/"):
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((4500, 4500))
            passi, nota = leggi_immagine(im)
    return passi, nota


def unisci_testi(passi: list[str]) -> str:
    """Unisce i testi dei tentativi togliendo le righe ripetute."""
    viste, righe = set(), []
    for t in passi:
        for r in t.replace("\x00", "").splitlines():
            r = r.strip()
            if r and r.lower() not in viste:
                viste.add(r.lower())
                righe.append(r)
    return "\n".join(righe)


def elabora_ocr() -> None:
    """Lavoro in background: legge il testo dei documenti e cerca scadenza e data."""
    while not STOP.is_set():
        doc = None
        try:
            with pool.connection() as c:
                doc = c.execute(
                    """UPDATE documents SET ocr_state='work'
                       WHERE id = (SELECT id FROM documents WHERE ocr_state='todo'
                                   ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
                       RETURNING id, path, mime""").fetchone()
        except Exception:
            doc = None
        if not doc:
            STOP.wait(4)
            continue
        stato, testo, scad, data, nota = "ok", "", None, None, ""
        try:
            if doc["mime"] == "application/pdf" or doc["mime"].startswith("image/"):
                passi, nota = leggi_testo(ARCHIVIO / doc["path"], doc["mime"])
                testo = unisci_testi(passi)
                scad_mrz = _voto([leggi_mrz(p) for p in passi]) or leggi_mrz(testo)
                scad = scad_mrz or _voto([trova_scadenza(p) for p in passi]) or trova_scadenza(testo)
                data = _voto([trova_data_documento(p, scad) for p in passi])
                if scad_mrz:
                    nota = ("Scadenza letta dalla zona a lettura ottica (le righe con «<<<»): "
                            "le cifre di controllo tornano, quindi la data è affidabile. " + nota).strip()
                if not testo:
                    nota = ("Non sono riuscito a leggere nessun testo: l'immagine potrebbe essere "
                            "troppo piccola, sfocata o scura. Prova una foto più nitida. " + nota).strip()
                elif re.search(r"bollett|fattur", testo, re.I) and not re.search(r"polizz", testo, re.I):
                    nota = (f"Ho letto il testo ({len(testo)} caratteri). È una bolletta o una fattura: non ha una "
                            f"scadenza propria; importo e data di pagamento sono nel riquadro «Pagamento». " + nota).strip()
                elif not scad:
                    nota = (f"Ho letto il testo ({len(testo)} caratteri) ma non ho trovato una data "
                            f"di scadenza. Se il documento ne ha una, inseriscila a mano. " + nota).strip()
            else:
                stato = "skip"
        except Exception as e:
            stato = "fail"
            nota = str(e)[:300] or "Lettura non riuscita."
        try:
            with pool.connection() as c:
                c.execute("""UPDATE documents SET ocr_state=%s, ocr_note=%s, ocr_ver=%s,
                                    ocr_text = CASE WHEN %s <> '' THEN %s ELSE ocr_text END
                             WHERE id=%s""",
                          (stato, nota, OCR_VERSION, testo, testo, doc["id"]))
                scad = applica_info(c, doc["id"], testo, scad) if testo else scad
                if scad:
                    c.execute(
                        """UPDATE documents SET expiry=%s, expiry_auto=TRUE
                           WHERE id=%s AND NOT expiry_off AND (expiry IS NULL OR expiry_auto)""",
                        (scad, doc["id"]))
                if data:
                    c.execute(
                        """UPDATE documents SET doc_date=%s, doc_date_auto=TRUE
                           WHERE id=%s AND (doc_date IS NULL OR doc_date_auto)""",
                        (data, doc["id"]))
        except Exception:
            pass
        try:
            with pool.connection() as c:
                classifica_doc(c, doc["id"])
        except Exception:
            pass


# ---------------------------------------------------------------- v3.2: classificazione automatica
_PAROLA_RE = re.compile(r"[a-zàèéìòóù]{4,}")
_PAROLE_VUOTE = set("""alla alle allo agli dalla dalle dallo dagli della delle dello degli nella nelle nello negli
sulla sulle sullo sugli questo questa questi queste quello quella quelli quelle sono essere stato stata anche
come dove quando perché perche oppure ovvero inoltre presso entro dopo prima sopra sotto senza verso ogni tutti
tutte tutto tutta altro altra altri altre molto meno più piu solo ancora sempre nostro nostra vostro vostra loro
pagina pagine data numero totale euro importo codice fiscale indirizzo telefono email www http https documento
documenti nome cognome firma luogo""".split())
_TITOLO_FILE_RE = re.compile(r"^(img|image|scan|scansione|scansioni|documento|document|doc|file|foto|photo|pxl|dsc|"
                             r"whatsapp|screenshot|cam|camscanner|pagina|senza titolo)[\W_]*\d*|^[\W_\d]+$", re.I)
_MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
         "ottobre", "novembre", "dicembre"]


def _parole(testo: str) -> dict:
    conta: dict = {}
    for p in _PAROLA_RE.findall((testo or "").lower()[:20000]):
        if p not in _PAROLE_VUOTE:
            conta[p] = conta.get(p, 0) + 1
    return conta


def titolo_da_file(doc) -> bool:
    """Vero se il titolo è ancora quello «di fabbrica» (nome del file, IMG_1234, scansione...)."""
    t = (doc["title"] or "").strip()
    return (not t or t == Path(doc["filename"] or "").stem or bool(_TITOLO_FILE_RE.match(t))) \
        and "(esempio)" not in t


def proponi_classificazione(c, doc_id: int) -> dict | None:
    """Confronta il testo del documento con quelli già classificati (famiglia o etichette)
    e propone famiglia, etichette e titolo. Ritorna None se non c'è niente da proporre."""
    doc = c.execute("""SELECT id, title, filename, notes, ocr_text, family_id, doc_date, created_at,
                              supplier, amount, pay_due, pay_auto, bill_state, extra
                       FROM documents WHERE id=%s""", (doc_id,)).fetchone()
    if not doc:
        return None
    tag_doc = {r["tag_id"] for r in c.execute("SELECT tag_id FROM doc_tags WHERE doc_id=%s", (doc_id,)).fetchall()}
    esempi = {int(x) for x in (imp_leggi(c).get("esempi_ids") or "").split(",") if x.isdigit()}
    altri = c.execute(
        """SELECT d.id, d.title, d.notes, d.ocr_text, d.family_id, f.name AS famiglia,
                  coalesce(array_agg(dt.tag_id) FILTER (WHERE dt.tag_id IS NOT NULL), '{}') AS tag_ids
           FROM documents d LEFT JOIN families f ON f.id=d.family_id
                LEFT JOIN doc_tags dt ON dt.doc_id=d.id
           WHERE d.deleted_at IS NULL AND d.id<>%s AND d.suggest IS NULL
           GROUP BY d.id, f.name
           HAVING d.family_id IS NOT NULL OR count(dt.tag_id) > 0
           ORDER BY d.id DESC LIMIT 3000""", (doc_id,)).fetchall()
    altri = [a for a in altri if a["id"] not in esempi]
    testo = " ".join([doc["ocr_text"] or "", doc["notes"] or "",
                      "" if titolo_da_file(doc) else doc["title"] or ""])
    mio = _parole(testo)
    tags = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM tags").fetchall()}
    proposta: dict = {}
    vicini = []
    if mio and altri:
        import math
        vettori = [(a, _parole(" ".join([a["ocr_text"] or "", a["title"] or "", a["notes"] or ""]))) for a in altri]
        df: dict = {}
        for _, v in vettori:
            for p in v:
                df[p] = df.get(p, 0) + 1
        n = len(vettori) + 1
        idf = lambda p: math.log((n + 1) / (df.get(p, 0) + 1)) + 1
        def peso(v):
            return {p: (1 + math.log(k)) * idf(p) for p, k in v.items()}
        a_v = peso(mio)
        a_n = math.sqrt(sum(x * x for x in a_v.values())) or 1
        for a, v in vettori:
            b_v = peso(v)
            b_n = math.sqrt(sum(x * x for x in b_v.values())) or 1
            sim = sum(x * b_v.get(p, 0) for p, x in a_v.items()) / (a_n * b_n)
            if sim > 0.05:
                vicini.append((sim, a))
        vicini.sort(key=lambda t: t[0], reverse=True)
        vicini = vicini[:5]
    if vicini:
        tot = sum(s for s, _ in vicini)
        voti: dict = {}
        for sim, a in vicini:
            if a["family_id"]:
                voti[a["family_id"]] = voti.get(a["family_id"], 0) + sim
        if voti and not doc["family_id"]:
            fid, punti = max(voti.items(), key=lambda t: t[1])
            primo = vicini[0][0]
            accordo = sum(1 for _, a in vicini if a["family_id"] == fid)
            if primo >= 0.2 and punti / tot >= 0.6:
                nome = next(a["famiglia"] for _, a in vicini if a["family_id"] == fid)
                proposta.update(family_id=fid, family=nome,
                                sicura=primo >= 0.35 and punti / tot >= 0.8 and accordo >= 2)
    if not doc["family_id"]:
        # per bollette e polizze vale di più quello che sappiamo del tipo che la somiglianza del testo
        fam = famiglia_per_tipo(c, doc)
        if fam and proposta.get("family_id") == fam["family_id"]:
            proposta.update(sicura=bool(proposta.get("sicura") or fam["sicura"]), perche=fam["perche"])
        elif fam and (not proposta.get("family_id") or fam["sicura"] or not proposta.get("sicura")):
            proposta.update(fam)
    if vicini:
        tot = sum(s for s, _ in vicini)
        voti_t: dict = {}
        for sim, a in vicini:
            for t in a["tag_ids"]:
                voti_t[t] = voti_t.get(t, 0) + sim
        if vicini[0][0] >= 0.2:
            proposta["tag_ids"] = [t for t, pt in voti_t.items() if pt / tot >= 0.5 and t not in tag_doc]
        simile = vicini[0][1]
        proposta["simile"] = {"id": simile["id"], "title": simile["title"]}
    # persone e cose citate per nome: il nome dell'etichetta compare in MAIUSCOLO nel testo
    grezzo = doc["ocr_text"] or ""
    nomi = []
    for tid, nome in tags.items():
        if tid in tag_doc or len(nome) < 3 or nome.lower() == "esempio":
            continue
        if re.search(r"(?<![A-ZÀ-Ý])" + re.escape(nome.upper()) + r"(?![A-ZÀ-Ý])", grezzo):
            nomi.append(tid)
    # prima le etichette trovate per nome nel testo (di solito le persone), poi le altre
    proposta["tag_ids"] = sorted(set(proposta.get("tag_ids", [])) | set(nomi),
                                 key=lambda t: (t not in nomi, tags.get(t, "").lower()))
    proposta["tag_ids"] = [t for t in proposta["tag_ids"] if t in tags and tags[t].lower() != "esempio"]
    proposta["tags"] = [tags[t] for t in proposta["tag_ids"]]
    if titolo_da_file(doc) and (proposta.get("family") or proposta["tags"]):
        quando = doc["doc_date"] or doc["created_at"].date()
        fam = proposta.get("family") or "Documento"
        pezzi = [fam] + [t for t in proposta["tags"] if t.lower() != fam.lower()][:2]
        proposta["title"] = " - ".join(pezzi) + f" - {_MESI[quando.month - 1]} {quando.year}"
    if not (proposta.get("family_id") or proposta["tags"]):
        return None
    return proposta


def famiglia_per_tipo(c, doc) -> dict | None:
    """v3.4.8: per bollette e polizze la famiglia si propone anche senza testi simili.
    1) la famiglia data alle altre bollette dello stesso fornitore (o alle altre polizze);
    2) quella più usata per tutte le bollette;  3) alla prima volta, una famiglia dal nome adatto."""
    x = doc.get("extra") or {}
    polizza = bool(x.get("polizza") or x.get("certificato") or x.get("fraz"))
    bolletta = not polizza and bool(doc.get("supplier") or (doc.get("pay_auto") and (doc.get("amount") is not None
                                                                                      or doc.get("pay_due"))))
    if not (polizza or bolletta) or doc.get("bill_state") == "no":
        return None
    def piu_usata(where: str, args: tuple):
        r = c.execute(f"""SELECT d.family_id, f.name, count(*) AS n FROM documents d JOIN families f ON f.id=d.family_id
                          WHERE d.deleted_at IS NULL AND d.id<>%s AND ({where})
                          GROUP BY d.family_id, f.name ORDER BY n DESC LIMIT 2""", (doc["id"],) + args).fetchall()
        return r
    if polizza:
        passi = [("d.extra ? 'polizza' OR d.extra ? 'certificato' OR d.extra ? 'fraz'", (), "delle altre polizze")]
        nomi = r"assicura|polizz"
    else:
        passi = ([("lower(d.supplier)=lower(%s)", (doc["supplier"],), f"delle altre bollette di {doc['supplier']}")]
                 if doc.get("supplier") else []) + \
                [("d.supplier IS NOT NULL AND d.bill_state <> 'no'", (), "delle altre bollette")]
        nomi = r"bollett|utenz|fattur"
    for where, args, perche in passi:
        r = piu_usata(where, args)
        if r:
            sicura = r[0]["n"] >= 2 and (len(r) == 1 or r[0]["n"] >= 3 * r[1]["n"])
            return {"family_id": r[0]["family_id"], "family": r[0]["name"], "sicura": sicura,
                    "perche": f"è la famiglia {perche}"}
    for f in c.execute("SELECT id, name FROM families ORDER BY id").fetchall():
        if re.search(nomi, f["name"], re.I):
            return {"family_id": f["id"], "family": f["name"], "sicura": False,
                    "perche": "è " + ("una polizza" if polizza else "una bolletta") + " e questa famiglia sembra quella giusta"}
    return None


def applica_proposta(c, doc_id: int, p: dict) -> None:
    p["titolo_prima"] = c.execute("SELECT title FROM documents WHERE id=%s", (doc_id,)).fetchone()["title"]
    if p.get("family_id"):
        c.execute("UPDATE documents SET family_id=%s WHERE id=%s AND family_id IS NULL", (p["family_id"], doc_id))
    if p.get("title"):
        c.execute("UPDATE documents SET title=%s WHERE id=%s", (p["title"], doc_id))
    for t in p.get("tag_ids", []):
        c.execute("INSERT INTO doc_tags (doc_id, tag_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (doc_id, t))


def classifica_doc(c, doc_id: int) -> str:
    """Calcola la proposta e la salva; se l'utente l'ha scelto, la applica da sola quando è sicura.
    Ritorna 'proposta', 'applicata' o ''."""
    if not funzione_attiva(c, "classifica"):
        return ""
    p = proponi_classificazione(c, doc_id)
    if not p:
        c.execute("UPDATE documents SET suggest=NULL WHERE id=%s", (doc_id,))
        return ""
    if p.get("sicura") and imp_leggi(c).get("classifica_auto") == "1":
        applica_proposta(c, doc_id, p)
        p["applicata"] = True
        c.execute("UPDATE documents SET suggest=%s WHERE id=%s", (json.dumps(p), doc_id))
        return "applicata"
    c.execute("UPDATE documents SET suggest=%s WHERE id=%s", (json.dumps(p), doc_id))
    return "proposta"


# ---------------------------------------------------------------- avvisi sul telefono (ntfy)
NTFY_DEFAULT = {"ntfy_on": "0", "ntfy_server": "https://ntfy.sh",
                "ntfy_url": os.environ.get("PUBLIC_URL", ""),  # vuoto = indirizzo attuale del PC (v1.2)
                "ntfy_hour": "8"}


def imp_leggi(c) -> dict:
    d = dict(NTFY_DEFAULT)
    d.update({r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings").fetchall()})
    if not d.get("ntfy_url"):
        d["ntfy_url"] = indirizzo_pubblico()
    if not d.get("ntfy_topic"):
        d["ntfy_topic"] = "tabularium-" + secrets.token_hex(8)
        c.execute("""INSERT INTO settings (key, value) VALUES ('ntfy_topic', %s)
                     ON CONFLICT (key) DO NOTHING""", (d["ntfy_topic"],))
    return d


def imp_scrivi(c, **kv) -> None:
    for k, v in kv.items():
        c.execute("""INSERT INTO settings (key, value) VALUES (%s, %s)
                     ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""", (k, str(v)))


def ntfy_invia(imp: dict, titolo: str, testo: str, link: str = "", urgente: bool = False) -> None:
    """Manda un avviso al telefono. Solleva un'eccezione se il server non risponde."""
    corpo = {"topic": imp["ntfy_topic"], "title": titolo, "message": testo,
             "priority": 4 if urgente else 3, "tags": ["calendar"]}
    if link:
        corpo["click"] = link
    req = urllib.request.Request(
        imp["ntfy_server"].rstrip("/") + "/", data=json.dumps(corpo).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


def _passi(remind_days: int) -> list[int]:
    """Giorni mancanti in cui mandare un avviso: all'inizio del periodo, poi 30, 7, 1 giorno, e il giorno stesso."""
    return sorted({remind_days, 30, 7, 1, 0} & set(range(0, remind_days + 1)) | {0}, reverse=True)


def controlla_avvisi(imp: dict | None = None) -> int:
    """Manda gli avvisi dovuti (uno per documento e per scalino). Ritorna quanti ne ha mandati."""
    inviati = 0
    with pool.connection() as c:
        imp = imp or imp_leggi(c)
        if imp.get("ntfy_on") != "1":
            return 0
        docs = c.execute(
            """SELECT id, title, expiry, remind_days, (expiry - CURRENT_DATE) AS giorni
               FROM documents WHERE deleted_at IS NULL AND expiry IS NOT NULL AND NOT expiry_off
                     AND expiry - remind_days <= CURRENT_DATE
                     AND expiry >= CURRENT_DATE - 30""").fetchall()
        for d in docs:
            g = d["giorni"]
            passi = _passi(d["remind_days"]) if g >= 0 else [-1]
            ora = min([p for p in passi if g <= p] or [-1]) if g >= 0 else -1
            fatti = {r["step"] for r in c.execute(
                "SELECT step FROM notif_sent WHERE doc_id=%s AND expiry=%s", (d["id"], d["expiry"])).fetchall()}
            if ora in fatti:
                continue
            if g > 0:
                t = f"Scade tra {g} {'giorno' if g == 1 else 'giorni'}"
            elif g == 0:
                t = "Scade oggi"
            else:
                t = f"Scaduto da {-g} {'giorno' if g == -1 else 'giorni'}"
            try:
                ntfy_invia(imp, t, f"{d['title']} ({d['expiry'].strftime('%d/%m/%Y')})",
                           f"{imp['ntfy_url'].rstrip('/')}/doc/{d['id']}", urgente=g <= 7)
            except Exception:
                continue  # riproverà al prossimo controllo
            # segno come fatti anche gli scalini più lontani, per non mandare avvisi a raffica
            for p in set(passi) | {ora}:
                if p >= ora:
                    c.execute("""INSERT INTO notif_sent (doc_id, expiry, step) VALUES (%s,%s,%s)
                                 ON CONFLICT DO NOTHING""", (d["id"], d["expiry"], p))
            inviati += 1
        fz = funzioni_leggi(c)
        # v3.3: bollette da pagare (una settimana prima, il giorno prima, il giorno stesso, e una volta se scaduta)
        for r in ([] if not fz["bollette"] else c.execute("""SELECT id, title, pay_due, amount, (pay_due - CURRENT_DATE) AS giorni FROM documents
                              WHERE deleted_at IS NULL AND NOT paid AND NOT autopay AND pay_due IS NOT NULL
                                    AND bill_state NOT IN ('verifica','doppione','no')
                                    AND pay_due <= CURRENT_DATE + 7 AND pay_due >= CURRENT_DATE - 30""").fetchall()):
            g = r["giorni"]
            ora = 7 if g > 1 else 1 if g == 1 else 0 if g == 0 else -1
            if c.execute("SELECT 1 FROM notif_pay WHERE doc_id=%s AND due=%s AND step<=%s",
                         (r["id"], r["pay_due"], ora)).fetchone():
                continue
            soldi = f" - {r['amount']:.2f} €".replace(".", ",") if r["amount"] is not None else ""
            t = (f"Da pagare entro {g} giorni" if g > 1 else "Da pagare domani" if g == 1 else
                 "Da pagare oggi" if g == 0 else "Pagamento scaduto")
            try:
                ntfy_invia(imp, t, f"{r['title']}{soldi} (entro il {r['pay_due']:%d/%m/%Y})",
                           f"{imp['ntfy_url'].rstrip('/')}/doc/{r['id']}", urgente=g <= 1)
            except Exception:
                continue
            for p in (7, 1, 0, -1):
                if p >= ora:
                    c.execute("""INSERT INTO notif_pay (doc_id, due, step) VALUES (%s,%s,%s)
                                 ON CONFLICT DO NOTHING""", (r["id"], r["pay_due"], p))
            inviati += 1
        # v3.4.7/v3.5: addebiti automatici, alla data in cui escono davvero i soldi e per conto (giroconto)
        add = addebiti_previsti(c, date.today(), date.today() + timedelta(days=3), fz) \
            if fz["bollette"] or fz["uscite"] or fz["spese_carta"] else []
        for r in add:
            g = r["giorni"]
            ora = 103 if g > 1 else 101 if g == 1 else 100
            if r["tipo"] == "bolletta":
                gia = c.execute("SELECT 1 FROM notif_pay WHERE doc_id=%s AND due=%s AND step BETWEEN 100 AND %s",
                                (r["id"], r["uscita"], ora)).fetchone()
            else:  # v3.6: uscite che si ripetono e spese delle carte
                gia = c.execute("SELECT 1 FROM notif_out WHERE chiave=%s AND due=%s AND step BETWEEN 100 AND %s",
                                (r["chiave"], r["uscita"], ora)).fetchone()
            if gia:
                continue
            stessi = [x for x in add if x["uscita"] == r["uscita"] and x["conto_id"] == r["conto_id"]]
            tot_g = sum(float(x["amount"] or 0) for x in stessi)
            soldi = f" - {r['amount']:.2f} €".replace(".", ",") if r["amount"] is not None else ""
            dove = "" if r["conto"] == "Conto non indicato" else f" da {r['conto']}"
            tot = (f" In tutto quel giorno{dove}: {tot_g:.2f} € ({len(stessi)} uscite).".replace(".", ",", 1)
                   if len(stessi) > 1 else "")
            via = f", con {r['via']}" if r["via"] else ""
            cosa = "Addebito" if r["tipo"] == "bolletta" else "Uscita"
            t = (f"{cosa}{dove} tra {g} giorni" if g > 1 else f"{cosa}{dove} domani" if g == 1
                 else f"{cosa}{dove} oggi")
            try:
                ntfy_invia(imp, t, f"{r['title']}{soldi} (il {r['uscita']:%d/%m/%Y}{via}).{tot}",
                           f"{imp['ntfy_url'].rstrip('/')}/{'uscite' if fz['conti'] else 'scadenze#addebiti'}",
                           urgente=g <= 1)
            except Exception:
                continue
            for p in (103, 101, 100):
                if p >= ora:
                    if r["tipo"] == "bolletta":
                        c.execute("""INSERT INTO notif_pay (doc_id, due, step) VALUES (%s,%s,%s)
                                     ON CONFLICT DO NOTHING""", (r["id"], r["uscita"], p))
                    else:
                        c.execute("""INSERT INTO notif_out (chiave, due, step) VALUES (%s,%s,%s)
                                     ON CONFLICT DO NOTHING""", (r["chiave"], r["uscita"], p))
            inviati += 1
        # v3.6: ultimo giorno per la disdetta (15 e 3 giorni prima)
        for r in disdette_vicine(c):
            passo = 3 if r["giorni"] <= 3 else 15
            ch = f"dis{r['id']}"
            if c.execute("SELECT 1 FROM notif_out WHERE chiave=%s AND due=%s AND step<=%s",
                         (ch, r["entro"], passo)).fetchone():
                continue
            try:
                ntfy_invia(imp, "Disdetta: ultimi giorni" if passo == 3 else "Disdetta tra poco",
                           f"{r['title']}: per non rinnovare va disdetto entro il {r['entro']:%d/%m/%Y} "
                           f"(scade il {r['expiry']:%d/%m/%Y}).", f"{imp['ntfy_url'].rstrip('/')}/doc/{r['id']}",
                           urgente=passo == 3)
            except Exception:
                continue
            for p in (15, 3):
                if p >= passo:
                    c.execute("INSERT INTO notif_out (chiave, due, step) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                              (ch, r["entro"], p))
            inviati += 1
        # v3.7: fine della garanzia (30 e 7 giorni prima)
        for r in (garanzie_vicine(c) if fz["garanzie"] else []):
            passo = 7 if r["giorni"] <= 7 else 30
            ch = f"gar{r['id']}"
            if c.execute("SELECT 1 FROM notif_out WHERE chiave=%s AND due=%s AND step<=%s",
                         (ch, r["warranty_until"], passo)).fetchone():
                continue
            cosa = r["warranty_item"] or r["title"]
            try:
                ntfy_invia(imp, "Garanzia agli sgoccioli" if passo == 7 else "Garanzia in scadenza",
                           f"{cosa}: la garanzia finisce il {r['warranty_until']:%d/%m/%Y}. Se qualcosa non va, "
                           f"segnalalo prima.", f"{imp['ntfy_url'].rstrip('/')}/doc/{r['id']}")
            except Exception:
                continue
            for p in (30, 7):
                if p >= passo:
                    c.execute("INSERT INTO notif_out (chiave, due, step) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                              (ch, r["warranty_until"], p))
            inviati += 1
        # v3.2: scadenze ricorrenti
        for r in ([] if not fz["ricorrenti"] else c.execute("""SELECT id, title, next_date, remind_days, (next_date - CURRENT_DATE) AS giorni
                              FROM recurring WHERE NOT closed AND (kind <> 'manut' OR %s)
                                    AND next_date - remind_days <= CURRENT_DATE
                                    AND next_date >= CURRENT_DATE - 30""", (fz["manutenzioni"],)).fetchall()):
            g = r["giorni"]
            passi = _passi(r["remind_days"]) if g >= 0 else [-1]
            ora = min([p for p in passi if g <= p] or [-1]) if g >= 0 else -1
            fatti = {x["step"] for x in c.execute(
                "SELECT step FROM notif_rec WHERE rec_id=%s AND due=%s", (r["id"], r["next_date"])).fetchall()}
            if ora in fatti:
                continue
            t = (f"Tra {g} {'giorno' if g == 1 else 'giorni'}" if g > 0 else
                 "Oggi" if g == 0 else f"Scaduta da {-g} {'giorno' if g == -1 else 'giorni'}")
            try:
                ntfy_invia(imp, t, f"{r['title']} ({r['next_date'].strftime('%d/%m/%Y')})",
                           f"{imp['ntfy_url'].rstrip('/')}/scadenze", urgente=g <= 7)
            except Exception:
                continue
            for p in set(passi) | {ora}:
                if p >= ora:
                    c.execute("""INSERT INTO notif_rec (rec_id, due, step) VALUES (%s,%s,%s)
                                 ON CONFLICT DO NOTHING""", (r["id"], r["next_date"], p))
            inviati += 1
    return inviati


def giro_avvisi() -> None:
    """Lavoro in background: controlla le scadenze una volta all'ora, dalle ore impostate in poi."""
    try:
        from zoneinfo import ZoneInfo
        fuso = ZoneInfo(os.environ.get("TZ_APP", "Europe/Rome"))
    except Exception:
        fuso = None
    while not STOP.is_set():
        try:
            with pool.connection() as c:
                imp = imp_leggi(c)
            if int(imp.get("ntfy_hour", 8)) <= datetime.now(fuso).hour:
                controlla_avvisi(imp)
                manda_riepilogo()
                avviso_stato(imp)
        except Exception:
            pass
        STOP.wait(900)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ARCHIVIO.mkdir(parents=True, exist_ok=True)
    (CACHE / "thumbs").mkdir(parents=True, exist_ok=True)
    pool.open()
    for _ in range(30):
        try:
            with pool.connection() as c:
                c.execute(SCHEMA)
                c.execute("UPDATE documents SET ocr_state='todo' WHERE ocr_state='work'")
                # metodo di lettura migliorato: rilegge i documenti già letti col metodo vecchio
                c.execute("""UPDATE documents SET ocr_state='todo' WHERE ocr_ver < %s
                              AND ocr_state IN ('ok', 'fail')""", (OCR_VERSION,))
            break
        except Exception:
            time.sleep(2)
    try:
        with pool.connection() as c:
            if not c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                c.execute("""INSERT INTO users (username, display_name, pw_hash, role)
                             VALUES (%s, %s, %s, 'admin')""",
                          (TAB_USER.lower(), TAB_USER.lower(), hash_pw(TAB_PASSWORD)))
    except Exception:
        pass
    try:
        crea_esempi()
    except Exception:
        pass
    try:
        with pool.connection() as c:
            funzioni_iniziali(c)
    except Exception:
        pass
    STOP.clear()
    lavoro = threading.Thread(target=elabora_ocr, daemon=True)
    lavoro.start()
    threading.Thread(target=giro_avvisi, daemon=True).start()
    threading.Thread(target=riesamina_info, daemon=True).start()
    threading.Thread(target=giro_arrivo, daemon=True).start()
    yield
    STOP.set()
    pool.close()


app = FastAPI(title="Tabularium", lifespan=lifespan)


# ---------------------------------------------------------------- accesso e ruoli
RUOLI = {"lettore": 1, "redattore": 2, "admin": 3}
NOMI_RUOLO = {"admin": "Amministratore", "redattore": "Redattore", "lettore": "Lettore"}
templates.env.globals["nomi_ruolo"] = NOMI_RUOLO


def hash_pw(pw: str) -> str:
    sale = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=sale, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${sale.hex()}${h.hex()}"


def check_pw(pw: str, salvata: str) -> bool:
    try:
        tipo, sale, h = salvata.split("$")
        nuovo = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(sale), n=2 ** 14, r=8, p=1, dklen=32)
        return tipo == "scrypt" and hmac.compare_digest(nuovo.hex(), h)
    except Exception:
        return False


def ruolo_richiesto(metodo: str, path: str) -> str:
    """Il ruolo minimo che serve per aprire una pagina o fare un'azione."""
    if path.startswith(("/utenti", "/avvisi", "/posta", "/famiglie", "/manutenzione", "/stato", "/arrivo",
                        "/funzioni", "/bollette", "/impostazioni",
                        "/calendario/rigenera", "/classifica")):
        return "admin"
    if re.search(r"/purge$|/versione/\d+/elimina$|^/cestino/svuota", path):
        return "admin"
    if path == "/account" or path.startswith(("/invia", "/esporta")) or path.endswith("/filigrana"):
        return "lettore"
    if metodo in ("GET", "HEAD"):
        return "redattore" if path in ("/scansiona", "/cestino") else "lettore"
    return "redattore"


@app.middleware("http")
async def richiedi_login(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static") or path in ("/login", "/healthz", "/favicon.ico") or \
            re.fullmatch(r"/calendario/[0-9a-f]{32}\.ics", path):
        return await call_next(request)
    utente = None
    uid = request.session.get("uid")
    if uid:
        with pool.connection() as c:
            utente = c.execute(
                "SELECT id, username, display_name, email, role FROM users WHERE id=%s AND active",
                (uid,)).fetchone()
    if not utente:
        request.session.clear()
        if path.startswith("/api/"):
            return JSONResponse({"errore": "non autorizzato"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    request.state.utente = utente
    if RUOLI[utente["role"]] < RUOLI[ruolo_richiesto(request.method, path)]:
        if path.startswith("/api/"):
            return JSONResponse({"errore": "permesso negato"}, status_code=403)
        return templates.TemplateResponse(request, "vietato.html", ctx(request), status_code=403)
    # v3.3.2: le pagine delle funzioni spente non si aprono
    with pool.connection() as c:
        request.state.fz = funzioni_leggi(c)
    fz = request.state.fz
    for prefisso, chiave in FZ_PERCORSI:
        if path.startswith(prefisso):
            spenta = (not fz["arrivo_cartella"] and not fz["arrivo_email"]) if chiave is None else not fz[chiave]
            if spenta:
                return templates.TemplateResponse(request, "spenta.html", ctx(request), status_code=404)
    return await call_next(request)


app.add_middleware(SessionMiddleware, secret_key=TAB_SECRET,
                   max_age=60 * 60 * 24 * 30, same_site="lax")
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return RedirectResponse("/static/favicon.ico", status_code=301)


@app.get("/healthz")
def healthz():
    return {"ok": True, "versione": VERSION, "piattaforma": PIATTAFORMA}


@app.get("/login")
def login_form(request: Request):
    return templates.TemplateResponse(request, "login.html", {"errore": None})


PROVE_LOGIN: dict[str, list[float]] = {}


@app.post("/login")
async def login(request: Request):
    form = await request.form()
    ip = request.client.host if request.client else "?"
    adesso = time.time()
    recenti = [t for t in PROVE_LOGIN.get(ip, []) if adesso - t < 300]
    if len(recenti) >= 10:
        return templates.TemplateResponse(
            request, "login.html", {"errore": "Troppi tentativi. Riprova tra qualche minuto."},
            status_code=429)
    with pool.connection() as c:
        u = c.execute("SELECT id, pw_hash FROM users WHERE lower(username)=%s AND active",
                      (str(form.get("utente", "")).strip().lower(),)).fetchone()
    if u and check_pw(str(form.get("password", "")), u["pw_hash"]):
        PROVE_LOGIN.pop(ip, None)
        request.session.clear()
        request.session["uid"] = u["id"]
        return RedirectResponse("/", status_code=303)
    PROVE_LOGIN[ip] = recenti + [adesso]
    return templates.TemplateResponse(
        request, "login.html", {"errore": "Utente o password non corretti."},
        status_code=401)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/licenza")
def licenza(request: Request):
    return templates.TemplateResponse(request, "licenza.html", ctx(request, sel="acc"))


@app.get("/account")
def account(request: Request, msg: str = ""):
    return templates.TemplateResponse(request, "account.html", ctx(request, msg=msg, sel="acc"))


@app.post("/account")
async def account_salva(request: Request):
    form = await request.form()
    u = request.state.utente
    with pool.connection() as c:
        c.execute("UPDATE users SET display_name=%s, email=%s WHERE id=%s",
                  (str(form.get("nome", "")).strip()[:60], str(form.get("email", "")).strip()[:120], u["id"]))
        nuova = str(form.get("nuova", ""))
        if nuova:
            r = c.execute("SELECT pw_hash FROM users WHERE id=%s", (u["id"],)).fetchone()
            if not check_pw(str(form.get("vecchia", "")), r["pw_hash"]):
                return RedirectResponse("/account?msg=La password attuale non è giusta", status_code=303)
            if len(nuova) < 8:
                return RedirectResponse("/account?msg=La nuova password deve avere almeno 8 caratteri", status_code=303)
            c.execute("UPDATE users SET pw_hash=%s WHERE id=%s", (hash_pw(nuova), u["id"]))
            return RedirectResponse("/account?msg=Password cambiata", status_code=303)
    return RedirectResponse("/account?msg=salvato", status_code=303)


# ---------------------------------------------------------------- utenti (solo amministratore)
def _ultimo_admin(c, uid: int) -> bool:
    """True se l'utente è l'unico amministratore attivo."""
    n = c.execute("SELECT count(*) AS n FROM users WHERE role='admin' AND active AND id<>%s", (uid,)).fetchone()["n"]
    return n == 0


@app.get("/utenti")
def utenti(request: Request, msg: str = ""):
    with pool.connection() as c:
        righe = c.execute("""SELECT id, username, display_name, email, role, active
                             FROM users ORDER BY lower(username)""").fetchall()
        lettura = c.execute("""SELECT count(*) FILTER (WHERE ocr_state IN ('todo','work')) AS in_coda,
                                      count(*) AS tot
                               FROM documents WHERE deleted_at IS NULL
                                     AND (mime = 'application/pdf' OR mime LIKE 'image/%%')""").fetchone()
    return templates.TemplateResponse(request, "utenti.html", ctx(request, righe=righe, msg=msg, sel="u",
                                                                  lettura=lettura))


@app.post("/utenti")
async def utente_nuovo(request: Request):
    form = await request.form()
    nome = str(form.get("username", "")).strip().lower()
    pw = str(form.get("password", ""))
    ruolo = str(form.get("role", "lettore"))
    if not re.fullmatch(r"[a-z0-9._-]{2,30}", nome):
        return RedirectResponse("/utenti?msg=Il nome utente può avere solo lettere minuscole, numeri, punto, trattino (da 2 a 30 caratteri)", status_code=303)
    if len(pw) < 8 or ruolo not in RUOLI:
        return RedirectResponse("/utenti?msg=La password deve avere almeno 8 caratteri e il ruolo deve essere valido", status_code=303)
    with pool.connection() as c:
        if c.execute("SELECT 1 FROM users WHERE lower(username)=%s", (nome,)).fetchone():
            return RedirectResponse("/utenti?msg=Esiste già un utente con questo nome", status_code=303)
        c.execute("""INSERT INTO users (username, display_name, email, pw_hash, role)
                     VALUES (%s,%s,%s,%s,%s)""",
                  (nome, str(form.get("display_name", "")).strip()[:60] or nome,
                   str(form.get("email", "")).strip()[:120], hash_pw(pw), ruolo))
    return RedirectResponse(f"/utenti?msg=Utente «{nome}» creato", status_code=303)


@app.post("/utenti/{uid}")
async def utente_modifica(request: Request, uid: int):
    form = await request.form()
    ruolo = str(form.get("role", "lettore"))
    attivo = form.get("active") is not None
    if ruolo not in RUOLI:
        ruolo = "lettore"
    with pool.connection() as c:
        r = c.execute("SELECT id, role FROM users WHERE id=%s", (uid,)).fetchone()
        if not r:
            return RedirectResponse("/utenti", status_code=303)
        if (ruolo != "admin" or not attivo) and _ultimo_admin(c, uid):
            return RedirectResponse("/utenti?msg=Deve restare almeno un amministratore attivo", status_code=303)
        c.execute("""UPDATE users SET display_name=%s, email=%s, role=%s, active=%s WHERE id=%s""",
                  (str(form.get("display_name", "")).strip()[:60], str(form.get("email", "")).strip()[:120],
                   ruolo, attivo, uid))
        nuova = str(form.get("password", ""))
        if nuova:
            if len(nuova) < 8:
                return RedirectResponse("/utenti?msg=La nuova password deve avere almeno 8 caratteri (il resto è stato salvato)", status_code=303)
            c.execute("UPDATE users SET pw_hash=%s WHERE id=%s", (hash_pw(nuova), uid))
    return RedirectResponse("/utenti?msg=Utente aggiornato", status_code=303)


@app.post("/utenti/{uid}/delete")
def utente_elimina(request: Request, uid: int):
    with pool.connection() as c:
        if uid == request.state.utente["id"]:
            return RedirectResponse("/utenti?msg=Non puoi eliminare te stesso", status_code=303)
        if _ultimo_admin(c, uid):
            return RedirectResponse("/utenti?msg=Deve restare almeno un amministratore attivo", status_code=303)
        c.execute("DELETE FROM users WHERE id=%s", (uid,))
    return RedirectResponse("/utenti?msg=Utente eliminato", status_code=303)


# ---------------------------------------------------------------- utilità
def slug(testo: str) -> str:
    t = unicodedata.normalize("NFKD", testo).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", t.lower()).strip("_") or "campo"


def parse_campi(testo: str) -> list[dict]:
    """'Scadenza:data, Compagnia:testo' -> lista di campi."""
    tipi = {"testo": "text", "text": "text", "numero": "number",
            "number": "number", "data": "date", "date": "date"}
    campi, visti = [], set()
    for parte in re.split(r"[,\n;]+", testo):
        parte = parte.strip()
        if not parte:
            continue
        etichetta, _, tipo = parte.partition(":")
        etichetta = etichetta.strip()
        chiave = slug(etichetta)
        if not etichetta or chiave in visti:
            continue
        visti.add(chiave)
        campi.append({"key": chiave, "label": etichetta,
                      "type": tipi.get(tipo.strip().lower(), "text")})
    return campi


def parse_data(s: str) -> date | None:
    try:
        return date.fromisoformat(s.strip())
    except ValueError:
        return None


def data_relativa(s: str, base: date | None = None) -> date | None:
    """v3.6: una data scritta come «2027-05-13», «13/05/2027» o «tra 18 mesi», «tra 2 anni», «tra 10 giorni»."""
    s = (s or "").strip().lower()
    d = parse_data(s)
    if d:
        return d
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", s)
    if m:
        a = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        try:
            return date(a, int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    m = re.fullmatch(r"(?:tra|fra)?\s*(\d{1,3}|un|una|uno)\s+(giorn[oi]|settiman[ae]|mes[ei]|ann[oi])", s)
    if not m:
        return None
    n = 1 if m.group(1) in ("un", "una", "uno") else int(m.group(1))
    base = base or date.today()
    u = m.group(2)
    if u.startswith("gior"):
        return base + timedelta(days=n)
    if u.startswith("sett"):
        return base + timedelta(weeks=n)
    if u.startswith("mes"):
        return piu_mesi(base, n)
    return piu_mesi(base, 12 * n)


def pulisci_etichette(testo: str) -> list[str]:
    viste, nomi = set(), []
    for parte in re.split(r"[,;\n]+", testo or ""):
        nome = " ".join(parte.split())[:60]
        if nome and nome.lower() not in viste:
            viste.add(nome.lower())
            nomi.append(nome)
    return nomi[:30]


def salva_etichette(c, doc_id: int, nomi: list[str]) -> None:
    c.execute("DELETE FROM doc_tags WHERE doc_id=%s", (doc_id,))
    for nome in nomi:
        r = c.execute("SELECT id FROM tags WHERE lower(name)=lower(%s)", (nome,)).fetchone()
        if not r:
            r = c.execute("INSERT INTO tags (name) VALUES (%s) RETURNING id", (nome,)).fetchone()
        c.execute("INSERT INTO doc_tags (doc_id, tag_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                  (doc_id, r["id"]))


THUMB_VER = 2  # v3.1: miniature «intelligenti»; alzare per rigenerarle tutte


def thumb_path(sha: str) -> Path:
    return CACHE / "thumbs" / f"{sha}-v{THUMB_VER}.jpg"


def _ritaglia_bianco(im: Image.Image) -> Image.Image:
    """Toglie i bordi quasi bianchi (fogli A4 con una tessera piccola in mezzo, firme su sfondo chiaro)."""
    g = ImageOps.grayscale(im)
    piccola = g.copy()
    piccola.thumbnail((600, 600))
    k = g.width / piccola.width
    # pixel "con qualcosa": più scuri del bianco della carta
    soglia = piccola.point(lambda v: 255 if v < 225 else 0)
    soglia = soglia.filter(ImageFilter.MaxFilter(5))  # unisce i tratti vicini, ignora i puntini isolati
    box = soglia.getbbox()
    if not box:
        return im
    x0, y0, x1, y1 = (int(v * k) for v in box)
    w, h = x1 - x0, y1 - y0
    if w < 8 or h < 8:
        return im
    m = int(max(w, h) * 0.04) + 4
    return im.crop((max(0, x0 - m), max(0, y0 - m), min(im.width, x1 + m), min(im.height, y1 + m)))


def _componi_miniatura(im: Image.Image) -> Image.Image:
    """Mette il contenuto, intero e centrato, su un foglio 3:4 con un'ombra leggera."""
    W, H, margine = 360, 480, 26
    tela = Image.new("RGB", (W, H), (243, 241, 236))
    im = _ritaglia_bianco(im.convert("RGB"))
    im.thumbnail((W - 2 * margine, H - 2 * margine), Image.LANCZOS)
    if im.width < 40 or im.height < 40:  # contenuto minuscolo: lo ingrandisco un po'
        f = 40 / max(1, min(im.width, im.height))
        im = im.resize((max(1, int(im.width * f)), max(1, int(im.height * f))), Image.LANCZOS)
        im.thumbnail((W - 2 * margine, H - 2 * margine), Image.LANCZOS)
    x, y = (W - im.width) // 2, (H - im.height) // 2
    ombra = Image.new("L", (W, H), 0)
    ImageDraw.Draw(ombra).rectangle((x + 2, y + 4, x + im.width + 2, y + im.height + 4), fill=90)
    ombra = ombra.filter(ImageFilter.GaussianBlur(7))
    tela.paste((120, 116, 108), (0, 0), ombra)
    tela.paste(im, (x, y))
    ImageDraw.Draw(tela).rectangle((x - 1, y - 1, x + im.width, y + im.height), outline=(214, 210, 202))
    return tela


def make_thumb(sha: str, path: Path, mime: str) -> None:
    out = thumb_path(sha)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if mime == "application/pdf":
            with fitz.open(path) as d:
                pag = d[0]
                r = pag.rect
                # pagina con immagini incollate (es. fronte e retro di una tessera su un A4):
                # la miniatura mostra solo la zona delle immagini, senza intestazioni e piè di pagina
                unione = fitz.Rect()
                for info in pag.get_image_info():
                    b = fitz.Rect(info["bbox"]) & r
                    if not b.is_empty and b.width * b.height > r.width * r.height * 0.01:
                        unione |= b
                if not unione.is_empty and unione.width * unione.height < r.width * r.height * 0.8:
                    r = unione
                zoom = min(1400 / max(r.width, r.height, 1), 4)
                pix = pag.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=r)
                im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        elif mime.startswith("image/"):
            with Image.open(path) as src:
                im = ImageOps.exif_transpose(src)
                if im.mode in ("RGBA", "LA", "P"):
                    im = im.convert("RGBA")
                    fondo = Image.new("RGBA", im.size, (255, 255, 255, 255))
                    im = Image.alpha_composite(fondo, im)
                im = im.convert("RGB")
                im.thumbnail((1400, 1400))
        else:
            return
        _componi_miniatura(im).save(out, "JPEG", quality=85)
    except Exception:
        pass


try:  # v3.4: foto HEIC/HEIF dell'iPhone
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_OK = True
except Exception:
    HEIF_OK = False


def heic_in_jpg(data: bytes, filename: str) -> tuple[bytes, str]:
    """Converte le foto HEIC dell'iPhone in JPG (così si vedono ovunque e si leggono)."""
    if not HEIF_OK or Path(filename).suffix.lower() not in (".heic", ".heif"):
        return data, filename
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=92)
        return buf.getvalue(), str(Path(filename).with_suffix(".jpg"))
    except Exception:
        return data, filename


def salva_file(data: bytes, filename: str, titolo: str | None = None,
               family_id: int | None = None) -> tuple[int, bool]:
    """Archivia un file. Ritorna (id, nuovo). Se esiste già (stesso hash) non lo duplica."""
    data, filename = heic_in_jpg(data, filename)
    sha = hashlib.sha256(data).hexdigest()
    with pool.connection() as c:
        riga = c.execute("SELECT id, deleted_at FROM documents WHERE sha256=%s", (sha,)).fetchone()
        if riga:
            if riga["deleted_at"]:
                c.execute("UPDATE documents SET deleted_at=NULL, deleted_by='' WHERE id=%s", (riga["id"],))
            return riga["id"], False
        ext = Path(filename).suffix.lower()
        adesso = datetime.now()
        rel = f"{adesso:%Y/%m}/{sha}{ext}"
        dest = ARCHIVIO / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        titolo = (titolo or Path(filename).stem).strip() or "Senza titolo"
        riga = c.execute(
            """INSERT INTO documents (title, filename, sha256, mime, size, path, family_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (titolo, filename, sha, mime, len(data), rel, family_id)).fetchone()
    make_thumb(sha, dest, mime)
    return riga["id"], True


def ctx(request: Request, **extra) -> dict:
    """Dati comuni a tutte le pagine: famiglie, etichette e documenti in scadenza."""
    with pool.connection() as c:
        famiglie = c.execute(
            """SELECT f.id, f.name, f.fields, count(d.id) AS n
               FROM families f LEFT JOIN documents d ON d.family_id=f.id AND d.deleted_at IS NULL
               GROUP BY f.id ORDER BY lower(f.name)""").fetchall()
        tags = c.execute(
            """SELECT t.id, t.name, count(*) AS n
               FROM tags t JOIN doc_tags dt ON dt.tag_id=t.id
               GROUP BY t.id ORDER BY lower(t.name)""").fetchall()
        scad = c.execute(
            """SELECT id, title, expiry, expiry_auto, (expiry - CURRENT_DATE) AS giorni
               FROM documents
               WHERE deleted_at IS NULL AND expiry IS NOT NULL AND NOT expiry_off
                     AND expiry - remind_days <= CURRENT_DATE
               ORDER BY expiry LIMIT 50""").fetchall()
        n_cestino = c.execute("SELECT count(*) AS n FROM documents WHERE deleted_at IS NOT NULL").fetchone()["n"]
        disdette = disdette_vicine(c)
        garanzie_n = garanzie_vicine(c) if (getattr(request.state, "fz", None) or {}).get("garanzie", True) else []
        ric = c.execute(
            """SELECT id, title, kind, next_date AS expiry, (next_date - CURRENT_DATE) AS giorni FROM recurring
               WHERE NOT closed AND next_date - remind_days <= CURRENT_DATE ORDER BY next_date""").fetchall()
        fz = getattr(request.state, "fz", None) or funzioni_leggi(c)
        if not fz["manutenzioni"]:
            ric = [r for r in ric if r["kind"] != "manut"]
        if not fz["garanzie"]:
            garanzie_n = []
        pag = c.execute(
            """SELECT id, title, pay_due, amount, autopay, (pay_due - CURRENT_DATE) AS giorni FROM documents
               WHERE deleted_at IS NULL AND NOT paid AND pay_due IS NOT NULL AND NOT autopay
                     AND bill_state NOT IN ('verifica','doppione','no')
               AND pay_due <= CURRENT_DATE + 7 AND pay_due >= CURRENT_DATE - 60
               ORDER BY pay_due""").fetchall() if fz["bollette"] else []
        n_uscite, tot_giorni = 0, []
        if fz["bollette"] or fz["uscite"] or fz["spese_carta"]:  # v3.5/v3.6: le uscite alla data in cui escono i soldi
            prossime = addebiti_previsti(c, date.today(), date.today() + timedelta(days=3), fz)
            n_uscite = len(prossime)
            tot_giorni = [g for g in raggruppa_uscite(prossime)[0] if len(g["voci"]) > 1 and g["conto"] != "Conto non indicato"]
            pag = sorted(pag + [{**x, "autopay": True, "pay_due": x["uscita"]} for x in prossime],
                         key=lambda x: x["pay_due"])
        if not fz["ricorrenti"]:
            ric = []
        da_scaricare = c.execute("""SELECT id, title, extra->>'link_area' AS link FROM documents
                                    WHERE deleted_at IS NULL AND extra ? 'da_scaricare' ORDER BY id""").fetchall() \
            if fz["bollette"] else []
        n_verifica = c.execute("""SELECT count(*) AS n FROM documents WHERE deleted_at IS NULL
                                  AND bill_state IN ('verifica','doppione')""").fetchone()["n"] if fz["bollette"] else 0
        r_es = c.execute("SELECT value FROM settings WHERE key='esempi_ids'").fetchone()
    n_manut = len([r for r in ric if r["kind"] == "manut"])
    u = getattr(request.state, "utente", None)
    liv = RUOLI.get(u["role"], 0) if u else 0
    return {"famiglie": famiglie, "tags": tags, "in_scadenza": scad, "ric_scadenza": ric, "pag_scadenza": pag,
            "disdette": disdette, "garanzie_in_scadenza": garanzie_n, "n_garanzie": len(garanzie_n),
            "scadenze_n": len(scad) + len(disdette) + len(ric) - n_manut + len(pag) - n_uscite + len(da_scaricare),
            "n_manut": n_manut, "n_uscite": n_uscite, "oggi": date.today(), "tot_giorni": tot_giorni, "utente": u, "puo_scrivere": liv >= 2,
            "stato_allarme": liv >= 3 and stato_in_breve() == "errore",
            "e_admin": liv >= 3, "n_cestino": n_cestino, "esempi": bool(r_es and r_es["value"]),
            "fz": fz, "n_verifica": n_verifica, "da_scaricare": da_scaricare, **extra}


def disdette_vicine(c, entro: int = 15) -> list:
    """v3.6: contratti e polizze con preavviso di disdetta: l'ultimo giorno utile è vicino."""
    return c.execute(
        """SELECT id, title, expiry, notice_days, (expiry - notice_days) AS entro,
                  (expiry - notice_days - CURRENT_DATE) AS giorni FROM documents
           WHERE deleted_at IS NULL AND notice_days IS NOT NULL AND expiry IS NOT NULL AND NOT expiry_off
                 AND expiry - notice_days - %s <= CURRENT_DATE AND expiry - notice_days >= CURRENT_DATE
           ORDER BY expiry - notice_days""", (entro,)).fetchall()


def tipo_icona(mime: str) -> str:
    if mime == "application/pdf":
        return "PDF"
    if mime.startswith("image/"):
        return "IMG"
    if mime.startswith("audio/"):
        return "AUDIO"
    return "FILE"


templates.env.filters["icona"] = tipo_icona

# v3.1: un colore per famiglia (sempre lo stesso per la stessa famiglia)
COLORI_FAMIGLIA = ["#2f6f8f", "#b05a2a", "#3f7d3a", "#8a3d5c", "#a3842a", "#5b5fa8",
                   "#1f6b65", "#7a4fa0", "#4a6a7a", "#c2416b"]
templates.env.filters["colore_famiglia"] = lambda fid: (
    COLORI_FAMIGLIA[(fid - 1) % len(COLORI_FAMIGLIA)] if fid else "#9aa3a7")


def stato_scadenza(d) -> tuple[str, str] | None:
    """(classe, testo) del bollino sulla miniatura, o None se il documento non ha scadenza.
    v3.4.4: per le bollette non pagate conta il termine di pagamento."""
    if not d.get("expiry") and d.get("pay_due") and not d.get("paid") and d.get("giorni_pag") is not None:
        g, quando = d["giorni_pag"], d["pay_due"].strftime("%d/%m")
        if d.get("autopay"):
            if g < 0:
                return None  # già addebitata
            return ("valido" if g > 7 else "presto"), f"Addebito il {quando}"
        if g < 0:
            return "scaduto", f"Da pagare: era il {quando}"
        return ("presto" if g <= 15 else "valido"), f"Da pagare entro il {quando}"
    if not d.get("expiry") or d.get("expiry_off"):
        return None
    g = d["giorni"]
    if g < 0:
        return "scaduto", "Scaduto"
    if g == 0:
        return "presto", "Scade oggi"
    if g <= (d.get("remind_days") or 90):
        return "presto", f"Scade tra {g} {'giorno' if g == 1 else 'giorni'}"
    return "valido", "Valido fino al " + d["expiry"].strftime("%m/%Y")


templates.env.filters["stato_scadenza"] = stato_scadenza
templates.env.filters["dim"] = lambda n: (
    f"{n/1024:.0f} KB" if n < 1024 * 1024 else f"{n/1024/1024:.1f} MB")


# ---------------------------------------------------------------- libreria
@app.get("/")
def indice(request: Request, q: str = "", famiglia: str = "", etichetta: str = "",
           msg: str = "", proposte: str = ""):
    cond, par = ["d.deleted_at IS NULL"], []
    if proposte:
        cond.append("d.suggest IS NOT NULL")
    if q.strip():
        cond.append("""(d.search @@ websearch_to_tsquery('italian', %s)
                       OR d.title ILIKE %s OR d.fields::text ILIKE %s
                       OR EXISTS (SELECT 1 FROM doc_tags dt JOIN tags t ON t.id=dt.tag_id
                                  WHERE dt.doc_id=d.id AND t.name ILIKE %s))""")
        par += [q, f"%{q}%", f"%{q}%", f"%{q}%"]
    if famiglia == "0":
        cond.append("d.family_id IS NULL")
    elif famiglia.isdigit():
        cond.append("d.family_id = %s")
        par.append(int(famiglia))
    if etichetta.isdigit():
        cond.append("EXISTS (SELECT 1 FROM doc_tags dt WHERE dt.doc_id=d.id AND dt.tag_id=%s)")
        par.append(int(etichetta))
    where = "WHERE " + " AND ".join(cond)
    with pool.connection() as c:
        docs = c.execute(
            f"""SELECT d.id, d.title, d.mime, d.created_at, f.name AS famiglia, d.family_id,
                       d.expiry, d.remind_days, d.expiry_off,
                       (d.expiry - CURRENT_DATE) AS giorni,
                       d.pay_due, d.paid, d.autopay, (d.pay_due - CURRENT_DATE) AS giorni_pag,
                       (SELECT count(*) FROM links l WHERE l.a=d.id OR l.b=d.id) AS n_link,
                       (SELECT string_agg(t.name, ', ' ORDER BY lower(t.name))
                          FROM doc_tags dt JOIN tags t ON t.id=dt.tag_id
                         WHERE dt.doc_id=d.id) AS etichette
                FROM documents d LEFT JOIN families f ON f.id=d.family_id
                {where} ORDER BY d.created_at DESC LIMIT 500""", par).fetchall()
        senza = c.execute("SELECT count(*) AS n FROM documents WHERE family_id IS NULL AND deleted_at IS NULL").fetchone()["n"]
        totale = c.execute("SELECT count(*) AS n FROM documents WHERE deleted_at IS NULL").fetchone()["n"]
        n_proposte = c.execute("""SELECT count(*) AS n FROM documents
                                  WHERE deleted_at IS NULL AND suggest IS NOT NULL""").fetchone()["n"]
    dati = ctx(request, docs=docs, q=q, sel=famiglia, sel_tag=etichetta, msg=msg,
               senza=senza, totale=totale, n_proposte=n_proposte, proposte=proposte)
    dati["nome_tag"] = next((t["name"] for t in dati["tags"] if str(t["id"]) == etichetta), "")
    return templates.TemplateResponse(request, "index.html", dati)


@app.post("/upload")
def upload(request: Request, files: list[UploadFile] = File(...),
           family_id: str = Form("")):
    fam = int(family_id) if family_id.isdigit() else None
    ids, doppi = [], 0
    for f in files:
        if not f.filename:
            continue
        i, nuovo = salva_file(f.file.read(), f.filename, family_id=fam)
        ids.append(i)
        doppi += 0 if nuovo else 1
    if len(ids) == 1:
        return RedirectResponse(f"/doc/{ids[0]}" + ("?msg=gia" if doppi else ""),
                                status_code=303)
    msg = f"Caricati {len(ids) - doppi} documenti"
    if doppi:
        msg += f", {doppi} già presenti (non duplicati)"
    return RedirectResponse(f"/?msg={msg}", status_code=303)


# ---------------------------------------------------------------- documento
def carica_doc(c, doc_id: int):
    return c.execute(
        """SELECT d.*, f.name AS famiglia, f.fields AS defcampi
           FROM documents d LEFT JOIN families f ON f.id=d.family_id
           WHERE d.id=%s""", (doc_id,)).fetchone()


@app.get("/doc/{doc_id}")
def dettaglio(request: Request, doc_id: int, msg: str = ""):
    with pool.connection() as c:
        doc = carica_doc(c, doc_id)
        if not doc or (doc["deleted_at"] and RUOLI[request.state.utente["role"]] < 2):
            return RedirectResponse("/", status_code=303)
        versioni = c.execute("""SELECT id, n, filename, size, created_at, replaced_by, note
                                FROM doc_versions WHERE doc_id=%s ORDER BY n DESC""", (doc_id,)).fetchall()
        collegati = c.execute(
            """SELECT d.id, d.title, d.mime, l.note, f.name AS famiglia
               FROM links l
               JOIN documents d ON d.id = CASE WHEN l.a=%s THEN l.b ELSE l.a END
               LEFT JOIN families f ON f.id=d.family_id
               WHERE (l.a=%s OR l.b=%s) AND d.deleted_at IS NULL ORDER BY d.title""",
            (doc_id, doc_id, doc_id)).fetchall()
        etichette_doc = c.execute(
            """SELECT coalesce(string_agg(t.name, ', ' ORDER BY lower(t.name)), '') AS s
               FROM doc_tags dt JOIN tags t ON t.id=dt.tag_id WHERE dt.doc_id=%s""",
            (doc_id,)).fetchone()["s"]
        fz = funzioni_leggi(c)
        scelte = scelte_collegamenti(c, fz)
        contatto, uscita = None, None
        if fz["rubrica"] and doc["supplier"]:
            contatto = c.execute("""SELECT * FROM contacts WHERE lower(name)=lower(%s)
                                    OR (length(name) >= 4 AND lower(%s) LIKE '%%' || lower(name) || '%%')
                                    ORDER BY length(name) DESC LIMIT 1""", (doc["supplier"], doc["supplier"])).fetchone()
        if fz["conti"] and doc["pay_due"] and doc["autopay"] and not doc["paid"]:
            cn = c.execute("SELECT * FROM accounts WHERE id=%s", (doc["account_id"],)).fetchone() if doc["account_id"] else None
            q, da = data_uscita(doc["pay_due"], cn)
            dc = c.execute("SELECT * FROM accounts WHERE id=%s", (da,)).fetchone() if da else None
            uscita = {"data": q, "conto": nome_conto(dc), "via": nome_conto(cn) if cn and dc and cn["id"] != dc["id"] else ""}
        rate_out = None
        if fz["uscite"] and (doc["extra"] or {}).get("rate_out"):
            rate_out = c.execute("SELECT * FROM outflows WHERE id=%s", (doc["extra"]["rate_out"],)).fetchone()
    disdetta = (doc["expiry"] - timedelta(days=doc["notice_days"])) if doc["expiry"] and doc["notice_days"] else None
    gar = None
    if fz["garanzie"]:
        gar = {"proposta": proponi_garanzia(doc), "scontrino": None, "recenti": []}
        with pool.connection() as c:
            gar["recenti"] = c.execute("""SELECT id, title FROM documents WHERE deleted_at IS NULL AND id<>%s
                                          ORDER BY id DESC LIMIT 40""", (doc_id,)).fetchall()
            if doc["warranty_doc"]:
                gar["scontrino"] = c.execute("SELECT id, title FROM documents WHERE id=%s AND deleted_at IS NULL",
                                             (doc["warranty_doc"],)).fetchone()
    p730 = None
    if fz["cartella730"]:
        anno_p = (doc["doc_date"] or date.today()).year
        p730 = {"anno": doc["tax_year"] or anno_p, "tipo": doc["tax_kind"] or tipo_730_proposto(doc) or "altro"}
    return templates.TemplateResponse(request, "doc.html", ctx(
        request, rate_out=rate_out, disdetta=disdetta, gar=gar, p730=p730, tipi_730=TIPI_730, doc=doc, collegati=collegati, msg=msg, etichette_doc=etichette_doc, versioni=versioni,
        contatto=contatto, uscita=uscita, **scelte, sel=str(doc["family_id"] or "")))


@app.post("/doc/{doc_id}")
async def salva_doc(request: Request, doc_id: int):
    form = await request.form()
    fam = str(form.get("family_id", ""))
    fam_id = int(fam) if fam.isdigit() else None
    data = parse_data(str(form.get("doc_date", "")))
    scadenza = parse_data(str(form.get("expiry", "")))
    try:
        giorni = int(form.get("remind_days", 90))
    except ValueError:
        giorni = 90
    if giorni not in (15, 30, 60, 90, 120, 180, 365):
        giorni = 90
    spento = form.get("expiry_off") is not None
    importo = _euro(str(form.get("amount", "")).replace("€", "").strip()) if str(form.get("amount", "")).strip() else None
    pagare = parse_data(str(form.get("pay_due", "")))
    with pool.connection() as c:
        if "amount" in form:  # il riquadro «Pagamento» c'è solo se la funzione Bollette è accesa
            fz = funzioni_leggi(c)
            c.execute("""UPDATE documents SET amount=%s, pay_due=%s, paid=%s, autopay=%s, pay_auto=FALSE WHERE id=%s""",
                      (importo, pagare, form.get("paid") is not None, _autopay_dal_form(c, form, doc_id, fz), doc_id))
            v = _valori_bolletta(form)
            c.execute("""UPDATE documents SET supplier=%s, invoice_no=%s, customer_code=%s, issue_date=%s,
                                supply_addr=%s, pod=%s, pdr=%s WHERE id=%s""",
                      (v["supplier"], v["invoice_no"], v["customer_code"], v["issue_date"], v["supply_addr"],
                       v["pod"], v["pdr"], doc_id))
            collegamenti_dal_form(c, form, doc_id, fz)
        if "warranty_until" in form:  # v3.7: garanzia
            wu = data_relativa(str(form.get("warranty_until", "")))
            c.execute("UPDATE documents SET warranty_until=%s, warranty_item=%s, warranty_doc=%s WHERE id=%s",
                      (wu, str(form.get("warranty_item", ""))[:200] if wu else "",
                       _id_o_none(form.get("warranty_doc")) if wu else None, doc_id))
        if "notice_days" in form:  # v3.6: preavviso di disdetta
            nd = str(form.get("notice_days", ""))
            c.execute("UPDATE documents SET notice_days=%s WHERE id=%s",
                      (int(nd) if nd.isdigit() and 0 < int(nd) <= 365 else None, doc_id))
        defcampi = []
        if fam_id:
            r = c.execute("SELECT fields FROM families WHERE id=%s", (fam_id,)).fetchone()
            defcampi = r["fields"] if r else []
        valori = {k["key"]: str(form.get("f_" + k["key"], "")).strip()
                  for k in defcampi}
        c.execute(
            """UPDATE documents SET title=%s, family_id=%s, notes=%s, doc_date=%s,
                      fields=%s, expiry=%s, remind_days=%s, expiry_off=%s, expiry_auto=FALSE,
                      doc_date_auto=FALSE
               WHERE id=%s""",
            (str(form.get("title", "")).strip() or "Senza titolo", fam_id,
             str(form.get("notes", "")), data, json.dumps(valori),
             scadenza, giorni, spento, doc_id))
        salva_etichette(c, doc_id, pulisci_etichette(str(form.get("etichette", ""))))
        c.execute("UPDATE documents SET suggest=NULL WHERE id=%s", (doc_id,))  # classificato a mano
    return RedirectResponse(f"/doc/{doc_id}?msg=salvato", status_code=303)


@app.post("/doc/{doc_id}/pagata")
async def segna_pagata(request: Request, doc_id: int):
    form = await request.form()
    with pool.connection() as c:
        r = c.execute("UPDATE documents SET paid=TRUE WHERE id=%s RETURNING title", (doc_id,)).fetchone()
    torna = str(form.get("torna", "")) or "/scadenze#bollette"
    if not torna.startswith("/"):
        torna = "/scadenze#bollette"
    sep = "&" if "?" in torna.split("#")[0] else "?"
    base, _, anc = torna.partition("#")
    return RedirectResponse(base + sep + urlencode({"msg": f"«{r['title'] if r else ''}» segnata come pagata."})
                            + ("#" + anc if anc else ""), status_code=303)


@app.post("/doc/{doc_id}/proposta")
async def proposta_doc(request: Request, doc_id: int):
    """Accetta o scarta la proposta di classificazione (v3.2)."""
    form = await request.form()
    azione = str(form.get("azione", ""))
    with pool.connection() as c:
        r = c.execute("SELECT suggest FROM documents WHERE id=%s", (doc_id,)).fetchone()
        if r and r["suggest"] and azione == "accetta" and not r["suggest"].get("applicata"):
            applica_proposta(c, doc_id, r["suggest"])
            msg = "Proposta applicata."
        elif azione == "togli" and r and r["suggest"] and r["suggest"].get("applicata"):
            p = r["suggest"]
            if p.get("family_id"):
                c.execute("UPDATE documents SET family_id=NULL WHERE id=%s AND family_id=%s", (doc_id, p["family_id"]))
            for t in p.get("tag_ids", []):
                c.execute("DELETE FROM doc_tags WHERE doc_id=%s AND tag_id=%s", (doc_id, t))
            if p.get("title") and p.get("titolo_prima"):
                c.execute("UPDATE documents SET title=%s WHERE id=%s AND title=%s",
                          (p["titolo_prima"], doc_id, p["title"]))
            msg = "Classificazione automatica tolta."
        else:
            msg = "Va bene, nessuna modifica."
        c.execute("UPDATE documents SET suggest=NULL WHERE id=%s", (doc_id,))
    return RedirectResponse(f"/doc/{doc_id}?" + urlencode({"msg": msg}), status_code=303)


def file_orfano(c, path: str, sha: str) -> None:
    """Toglie dal disco un file (e la sua miniatura) solo se nessun documento o versione lo usa più."""
    usato = c.execute("""SELECT (SELECT count(*) FROM documents WHERE path=%s) +
                                (SELECT count(*) FROM doc_versions WHERE path=%s) AS n""", (path, path)).fetchone()["n"]
    if not usato:
        (ARCHIVIO / path).unlink(missing_ok=True)
    usato = c.execute("""SELECT (SELECT count(*) FROM documents WHERE sha256=%s) +
                                (SELECT count(*) FROM doc_versions WHERE sha256=%s) AS n""", (sha, sha)).fetchone()["n"]
    if not usato:
        thumb_path(sha).unlink(missing_ok=True)


def elimina_fisicamente(c, doc_id: int) -> bool:
    doc = c.execute("SELECT sha256, path FROM documents WHERE id=%s", (doc_id,)).fetchone()
    if not doc:
        return False
    vecchie = c.execute("SELECT sha256, path FROM doc_versions WHERE doc_id=%s", (doc_id,)).fetchall()
    c.execute("DELETE FROM documents WHERE id=%s", (doc_id,))  # versioni e collegamenti seguono
    for f in [doc, *vecchie]:
        file_orfano(c, f["path"], f["sha256"])
    return True


@app.post("/doc/{doc_id}/delete")
def elimina(request: Request, doc_id: int):
    """Sposta nel cestino: il documento sparisce dall'elenco ma si può ripristinare."""
    with pool.connection() as c:
        c.execute("""UPDATE documents SET deleted_at=now(), deleted_by=%s
                     WHERE id=%s AND deleted_at IS NULL""",
                  (request.state.utente["username"], doc_id))
    return RedirectResponse("/?msg=Documento spostato nel cestino", status_code=303)


@app.post("/cestino/sposta")
async def cestino_sposta(request: Request):
    """3.4.3: sposta nel cestino i documenti scelti nell'elenco (la doppia conferma è nella pagina)."""
    form = await request.form()
    ids = [int(i) for i in form.getlist("ids") if str(i).isdigit()]
    n = 0
    if ids:
        with pool.connection() as c:
            n = c.execute("""UPDATE documents SET deleted_at=now(), deleted_by=%s
                             WHERE id = ANY(%s) AND deleted_at IS NULL""",
                          (request.state.utente["username"], ids)).rowcount
    msg = "Nessun documento scelto" if not n else \
        ("1 documento spostato nel cestino" if n == 1 else f"{n} documenti spostati nel cestino")
    return RedirectResponse(f"/?msg={msg}", status_code=303)


@app.post("/doc/{doc_id}/purge")
def elimina_definitivo(doc_id: int):
    with pool.connection() as c:
        elimina_fisicamente(c, doc_id)
    return RedirectResponse("/cestino?msg=Documento eliminato per sempre", status_code=303)


@app.get("/cestino")
def cestino(request: Request, msg: str = ""):
    with pool.connection() as c:
        docs = c.execute("""SELECT d.id, d.title, d.mime, d.deleted_at, d.deleted_by, f.name AS famiglia,
                                   (SELECT count(*) FROM doc_versions v WHERE v.doc_id=d.id) AS n_vers
                            FROM documents d LEFT JOIN families f ON f.id=d.family_id
                            WHERE d.deleted_at IS NOT NULL ORDER BY d.deleted_at DESC""").fetchall()
    return templates.TemplateResponse(request, "cestino.html", ctx(request, docs=docs, msg=msg, sel="c"))


@app.post("/cestino/{doc_id}/ripristina")
def ripristina(doc_id: int):
    with pool.connection() as c:
        c.execute("UPDATE documents SET deleted_at=NULL, deleted_by='' WHERE id=%s", (doc_id,))
    return RedirectResponse(f"/doc/{doc_id}?msg=Documento ripristinato", status_code=303)


@app.post("/cestino/svuota")
def svuota_cestino():
    with pool.connection() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM documents WHERE deleted_at IS NOT NULL").fetchall()]
        for i in ids:
            elimina_fisicamente(c, i)
    return RedirectResponse(f"/cestino?msg=Cestino svuotato ({len(ids)} documenti eliminati per sempre)", status_code=303)


# ---------------------------------------------------------------- versioni
def _versione_da_file(c, doc, quando_per: str, nota: str = "") -> None:
    """Mette da parte il file attuale del documento come versione precedente."""
    c.execute("""INSERT INTO doc_versions (doc_id, n, filename, sha256, mime, size, path, created_at, replaced_by, note)
                 VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
              (doc["id"], doc["version"], doc["filename"], doc["sha256"], doc["mime"], doc["size"],
               doc["path"], doc["created_at"], quando_per, nota))


@app.post("/doc/{doc_id}/sostituisci")
def sostituisci(request: Request, doc_id: int, file: UploadFile = File(...), nota: str = Form("")):
    """Carica un file nuovo al posto di quello attuale: il vecchio resta come versione precedente."""
    dati = file.file.read()
    if not dati or not file.filename:
        return RedirectResponse(f"/doc/{doc_id}?msg=Scegli prima il file nuovo", status_code=303)
    dati, nome_file = heic_in_jpg(dati, file.filename)
    file.filename = nome_file
    sha = hashlib.sha256(dati).hexdigest()
    utente = request.state.utente["username"]
    with pool.connection() as c:
        doc = c.execute("SELECT * FROM documents WHERE id=%s", (doc_id,)).fetchone()
        if not doc:
            return RedirectResponse("/", status_code=303)
        if sha == doc["sha256"]:
            return RedirectResponse(f"/doc/{doc_id}?msg=Questo file è identico a quello attuale: non cambia nulla", status_code=303)
        altro = c.execute("SELECT id FROM documents WHERE sha256=%s AND id<>%s", (sha, doc_id)).fetchone()
        if altro:
            return RedirectResponse(f"/doc/{doc_id}?msg=Questo file è già in archivio come un altro documento", status_code=303)
        ext = Path(file.filename).suffix.lower()
        rel = f"{datetime.now():%Y/%m}/{sha}{ext}"
        dest = ARCHIVIO / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(dati)
        mime = mimetypes.guess_type(file.filename)[0] or "application/octet-stream"
        _versione_da_file(c, doc, utente, nota.strip()[:200])
        # le date lette in automatico restano modificabili: un documento rinnovato ne ha di nuove
        c.execute("""UPDATE documents SET filename=%s, sha256=%s, mime=%s, size=%s, path=%s, version=version+1,
                            created_at=now(), ocr_state='todo', ocr_text='',
                            expiry_auto = (expiry IS NOT NULL), doc_date_auto = (doc_date IS NOT NULL)
                     WHERE id=%s""", (Path(file.filename).name, sha, mime, len(dati), rel, doc_id))
        if (doc["extra"] or {}).get("da_scaricare"):  # v3.4: l'avviso diventa la bolletta vera
            c.execute("""UPDATE documents SET extra = extra - 'da_scaricare', bill_state='', pay_auto=TRUE,
                                title = regexp_replace(title, '^Avviso bolletta', 'Bolletta')
                         WHERE id=%s""", (doc_id,))
    make_thumb(sha, dest, mime)
    return RedirectResponse(f"/doc/{doc_id}?msg=File sostituito: il precedente è conservato tra le versioni", status_code=303)


@app.get("/doc/{doc_id}/versione/{vid}/file")
def file_versione(doc_id: int, vid: int, download: int = 0):
    with pool.connection() as c:
        v = c.execute("SELECT filename, mime, path FROM doc_versions WHERE id=%s AND doc_id=%s", (vid, doc_id)).fetchone()
    if not v or not (ARCHIVIO / v["path"]).exists():
        return Response("File non trovato", status_code=404)
    return FileResponse(ARCHIVIO / v["path"], media_type=v["mime"], filename=v["filename"],
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Cache-Control": "private, no-cache"})


@app.post("/doc/{doc_id}/versione/{vid}/ripristina")
def ripristina_versione(request: Request, doc_id: int, vid: int):
    """Rimette in uso una versione vecchia: quella attuale diventa a sua volta una versione precedente."""
    utente = request.state.utente["username"]
    with pool.connection() as c:
        doc = c.execute("SELECT * FROM documents WHERE id=%s", (doc_id,)).fetchone()
        v = c.execute("SELECT * FROM doc_versions WHERE id=%s AND doc_id=%s", (vid, doc_id)).fetchone()
        if not doc or not v:
            return RedirectResponse(f"/doc/{doc_id}", status_code=303)
        altro = c.execute("SELECT id FROM documents WHERE sha256=%s AND id<>%s", (v["sha256"], doc_id)).fetchone()
        if altro:
            return RedirectResponse(f"/doc/{doc_id}?msg=Questa versione è identica a un altro documento già in archivio", status_code=303)
        c.execute("DELETE FROM doc_versions WHERE id=%s", (vid,))
        _versione_da_file(c, doc, utente, f"sostituita dal ripristino della versione {v['n']}")
        c.execute("""UPDATE documents SET filename=%s, sha256=%s, mime=%s, size=%s, path=%s, version=%s,
                            ocr_state='todo', ocr_text='',
                            expiry_auto = (expiry IS NOT NULL), doc_date_auto = (doc_date IS NOT NULL)
                     WHERE id=%s""",
                  (v["filename"], v["sha256"], v["mime"], v["size"], v["path"],
                   (doc["version"] + 1), doc_id))
    p = ARCHIVIO / v["path"]
    if p.exists() and not thumb_path(v["sha256"]).exists():
        make_thumb(v["sha256"], p, v["mime"])
    return RedirectResponse(f"/doc/{doc_id}?msg=Versione {v['n']} rimessa in uso", status_code=303)


@app.post("/doc/{doc_id}/versione/{vid}/elimina")
def elimina_versione(doc_id: int, vid: int):
    with pool.connection() as c:
        v = c.execute("SELECT sha256, path FROM doc_versions WHERE id=%s AND doc_id=%s", (vid, doc_id)).fetchone()
        if v:
            c.execute("DELETE FROM doc_versions WHERE id=%s", (vid,))
            file_orfano(c, v["path"], v["sha256"])
    return RedirectResponse(f"/doc/{doc_id}?msg=Versione eliminata per sempre", status_code=303)


@app.get("/doc/{doc_id}/file")
def scarica(doc_id: int, download: int = 0):
    with pool.connection() as c:
        doc = c.execute("SELECT filename, mime, path FROM documents WHERE id=%s", (doc_id,)).fetchone()
    if not doc or not (ARCHIVIO / doc["path"]).exists():
        return Response("File non trovato", status_code=404)
    return FileResponse(ARCHIVIO / doc["path"], media_type=doc["mime"],
                        filename=doc["filename"],
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Cache-Control": "private, no-cache"})


ICONE = {"PDF": "#9a4a3a", "IMG": "#2f6f8f", "AUDIO": "#7a5c1e", "FILE": "#5c6670"}


@app.get("/doc/{doc_id}/thumb")
def miniatura(doc_id: int):
    with pool.connection() as c:
        doc = c.execute("SELECT sha256, mime, path FROM documents WHERE id=%s", (doc_id,)).fetchone()
    if not doc:
        return Response(status_code=404)
    p = thumb_path(doc["sha256"])
    if not p.exists():
        make_thumb(doc["sha256"], ARCHIVIO / doc["path"], doc["mime"])  # miniature vecchie: rifatte al volo
    if p.exists():
        return FileResponse(p, media_type="image/jpeg",
                            headers={"Cache-Control": "private, no-cache"})
    etichetta = tipo_icona(doc["mime"])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400">'
           f'<rect width="300" height="400" fill="#f3f1ec"/>'
           f'<rect x="90" y="110" width="120" height="150" rx="6" fill="none" '
           f'stroke="{ICONE[etichetta]}" stroke-width="6"/>'
           f'<text x="150" y="205" text-anchor="middle" font-family="sans-serif" '
           f'font-size="30" font-weight="700" fill="{ICONE[etichetta]}">{etichetta}</text></svg>')
    return Response(svg, media_type="image/svg+xml")


@app.get("/api/doc/{doc_id}/stato")
def api_stato(doc_id: int):
    with pool.connection() as c:
        r = c.execute("SELECT ocr_state FROM documents WHERE id=%s", (doc_id,)).fetchone()
    return {"ocr": r["ocr_state"] if r else None}


@app.post("/doc/{doc_id}/ocr")
def rileggi(doc_id: int):
    with pool.connection() as c:
        c.execute("UPDATE documents SET ocr_state='todo' WHERE id=%s", (doc_id,))
    return RedirectResponse(f"/doc/{doc_id}?msg=Rilettura del testo avviata", status_code=303)


# ---------------------------------------------------------------- esporta e stampa
def nome_sicuro(testo: str) -> str:
    t = unicodedata.normalize("NFC", testo or "")
    t = re.sub(r"[^\w .\-]", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" .")
    return t[:80] or "documento"


def _ids_da_form(form) -> list[int]:
    ids = []
    for v in form.getlist("ids"):
        if str(v).isdigit() and int(v) not in ids:
            ids.append(int(v))
    return ids[:500]


def _doc_per_export(ids: list[int]):
    with pool.connection() as c:
        righe = c.execute(
            """SELECT d.*, f.name AS famiglia, f.fields AS defcampi,
                      (SELECT string_agg(t.name, ', ' ORDER BY lower(t.name))
                         FROM doc_tags dt JOIN tags t ON t.id=dt.tag_id
                        WHERE dt.doc_id=d.id) AS etichette
               FROM documents d LEFT JOIN families f ON f.id=d.family_id
               WHERE d.id = ANY(%s) AND d.deleted_at IS NULL""", (ids,)).fetchall()
    per_id = {r["id"]: r for r in righe}
    return [per_id[i] for i in ids if i in per_id]


def _data_it(d) -> str:
    return d.strftime("%d/%m/%Y") if d else ""


@app.post("/esporta/zip")
async def esporta_zip(request: Request):
    ids = _ids_da_form(await request.form())
    docs = _doc_per_export(ids)
    if not docs:
        return RedirectResponse("/?msg=Nessun documento selezionato", status_code=303)
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.close()
    usati: set[str] = set()
    righe_csv = [["Titolo", "Famiglia", "Etichette", "Data del documento", "Scadenza",
                  "Campi", "Note", "File"]]
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as z:
        for d in docs:
            sorgente = ARCHIVIO / d["path"]
            if not sorgente.exists():
                continue
            base = nome_sicuro(d["title"])
            ext = Path(d["filename"]).suffix.lower()
            nome, n = base + ext, 2
            while nome.lower() in usati:
                nome = f"{base} ({n}){ext}"
                n += 1
            usati.add(nome.lower())
            z.write(sorgente, nome)
            etichette_campi = {k["key"]: k["label"] for k in (d["defcampi"] or [])}
            campi = "; ".join(f"{etichette_campi.get(k, k)}: {v}"
                              for k, v in (d["fields"] or {}).items() if v)
            righe_csv.append([d["title"], d["famiglia"] or "", d["etichette"] or "",
                              _data_it(d["doc_date"]), _data_it(d["expiry"]),
                              campi, d["notes"] or "", nome])
        out = io.StringIO()
        csv.writer(out, delimiter=";").writerows(righe_csv)
        z.writestr("elenco.csv", out.getvalue().encode("utf-8-sig"))
    return FileResponse(tmp.name, media_type="application/zip",
                        filename=f"Tabularium-{date.today():%Y-%m-%d}.zip",
                        background=BackgroundTask(os.unlink, tmp.name))


def _pdf_unico(docs) -> tuple[bytes, int]:
    """Un solo PDF con tutti i documenti: PDF accodati, immagini su pagine A4. Audio saltato."""
    out = fitz.open()
    saltati = 0
    for d in docs:
        sorgente = ARCHIVIO / d["path"]
        try:
            if d["mime"] == "application/pdf":
                with fitz.open(sorgente) as src:
                    out.insert_pdf(src)
            elif d["mime"].startswith("image/"):
                with Image.open(sorgente) as im:
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    larga = im.width > im.height
                    pw, ph = (842, 595) if larga else (595, 842)
                    m = 28
                    k = min((pw - 2 * m) / im.width, (ph - 2 * m) / im.height)
                    w, h = im.width * k, im.height * k
                    buf = io.BytesIO()
                    im.save(buf, "JPEG", quality=92)
                pagina = out.new_page(width=pw, height=ph)
                x0, y0 = (pw - w) / 2, (ph - h) / 2
                pagina.insert_image(fitz.Rect(x0, y0, x0 + w, y0 + h), stream=buf.getvalue())
            else:
                saltati += 1
        except Exception:
            saltati += 1
    dati = out.tobytes(garbage=3, deflate=True) if out.page_count else b""
    out.close()
    return dati, saltati


@app.post("/esporta/pdf")
async def esporta_pdf(request: Request):
    ids = _ids_da_form(await request.form())
    docs = _doc_per_export(ids)
    dati, _ = _pdf_unico(docs) if docs else (b"", 0)
    if not dati:
        return RedirectResponse(
            "/?msg=Nessun documento stampabile tra quelli scelti (gli audio non si stampano)",
            status_code=303)
    return Response(dati, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="Tabularium-stampa.pdf"',
                             "Cache-Control": "private, no-store"})


# ---------------------------------------------------------------- rotazione
def ruota_bytes(data: bytes, mime: str, gradi: int) -> bytes:
    """Ruota in senso orario di 90/180/270 gradi un PDF (tutte le pagine) o un'immagine."""
    if mime == "application/pdf":
        with fitz.open(stream=data, filetype="pdf") as d:
            for pagina in d:
                pagina.set_rotation((pagina.rotation + gradi) % 360)
            return d.tobytes(garbage=3, deflate=True)
    with Image.open(io.BytesIO(data)) as im:
        fmt = im.format or "JPEG"
        im = ImageOps.exif_transpose(im).rotate(-gradi, expand=True)
        out = io.BytesIO()
        if fmt == "JPEG":
            im.convert("RGB").save(out, "JPEG", quality=95)
        else:
            im.save(out, fmt)
        return out.getvalue()


@app.post("/doc/{doc_id}/ruota")
async def ruota(doc_id: int, request: Request):
    form = await request.form()
    try:
        gradi = int(form.get("gradi", 90))
    except ValueError:
        gradi = 90
    if gradi not in (90, 180, 270):
        gradi = 90
    with pool.connection() as c:
        doc = c.execute("SELECT sha256, mime, path FROM documents WHERE id=%s", (doc_id,)).fetchone()
        if not doc:
            return RedirectResponse("/", status_code=303)
        if not (doc["mime"] == "application/pdf" or doc["mime"].startswith("image/")):
            return RedirectResponse(f"/doc/{doc_id}?msg=Questo tipo di file non si può ruotare", status_code=303)
        vecchio = ARCHIVIO / doc["path"]
        try:
            nuovo = ruota_bytes(vecchio.read_bytes(), doc["mime"], gradi)
        except Exception:
            return RedirectResponse(f"/doc/{doc_id}?msg=Non sono riuscito a ruotare questo file", status_code=303)
        sha = hashlib.sha256(nuovo).hexdigest()
        gemello = c.execute("SELECT id FROM documents WHERE sha256=%s AND id<>%s", (sha, doc_id)).fetchone()
        if gemello:
            return RedirectResponse(f"/doc/{doc_id}?msg=Esiste già in archivio un documento identico a quello ruotato", status_code=303)
        p = Path(doc["path"])
        rel = f"{p.parent.as_posix()}/{sha}{p.suffix}"
        dest = ARCHIVIO / rel
        dest.write_bytes(nuovo)
        # dopo la rotazione il testo va riletto (la scadenza si legge solo a documento dritto)
        c.execute("UPDATE documents SET sha256=%s, size=%s, path=%s, ocr_state='todo' WHERE id=%s",
                  (sha, len(nuovo), rel, doc_id))
    with pool.connection() as c:
        file_orfano(c, doc["path"], doc["sha256"])
    make_thumb(sha, dest, doc["mime"])
    return RedirectResponse(f"/doc/{doc_id}?msg=ruotato", status_code=303)


# ---------------------------------------------------------------- posta (invio documenti per e-mail)
def _flusso(n: int, nonce: bytes) -> bytes:
    out, i = b"", 0
    while len(out) < n:
        out += hmac.new(TAB_SECRET.encode(), nonce + i.to_bytes(4, "big"), "sha256").digest()
        i += 1
    return out[:n]


def cifra(testo: str) -> str:
    """Nasconde la password della posta nel database (chiave = TAB_SECRET del file .env)."""
    nonce = os.urandom(12)
    b = testo.encode()
    return "enc:" + base64.urlsafe_b64encode(nonce + bytes(x ^ k for x, k in zip(b, _flusso(len(b), nonce)))).decode()


def decifra(valore: str) -> str:
    if not valore.startswith("enc:"):
        return valore
    raw = base64.urlsafe_b64decode(valore[4:])
    nonce, x = raw[:12], raw[12:]
    return bytes(a ^ k for a, k in zip(x, _flusso(len(x), nonce))).decode()


POSTA_BASE = {"smtp_host": "", "smtp_port": "587", "smtp_sec": "starttls", "smtp_user": "",
              "smtp_pass": "", "smtp_from": "", "smtp_max_mb": "15"}


def posta_leggi(c) -> dict:
    d = dict(POSTA_BASE)
    d.update({r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings WHERE key LIKE 'smtp_%%'").fetchall()})
    return d


def posta_pronta(cfg: dict) -> bool:
    return bool(cfg["smtp_host"] and cfg["smtp_from"])


def invia_posta(cfg: dict, a: list[str], oggetto: str, testo: str,
                allegati: list[tuple[str, bytes, str]] | None = None, rispondi_a: str = "") -> None:
    """Spedisce un messaggio con gli allegati. Solleva un'eccezione se qualcosa non va."""
    m = EmailMessage()
    m["From"] = cfg["smtp_from"]
    m["To"] = ", ".join(a)
    m["Subject"] = oggetto
    if rispondi_a:
        m["Reply-To"] = rispondi_a
    m.set_content(testo or " ")
    for nome, dati, mime in allegati or []:
        tipo, _, sotto = (mime or "application/octet-stream").partition("/")
        m.add_attachment(dati, maintype=tipo or "application", subtype=sotto or "octet-stream", filename=nome)
    porta = int(cfg["smtp_port"] or 587)
    ctx_tls = ssl.create_default_context()
    if cfg["smtp_sec"] == "ssl":
        srv = smtplib.SMTP_SSL(cfg["smtp_host"], porta, timeout=40, context=ctx_tls)
    else:
        srv = smtplib.SMTP(cfg["smtp_host"], porta, timeout=40)
    with srv:
        if cfg["smtp_sec"] == "starttls":
            srv.starttls(context=ctx_tls)
        if cfg["smtp_user"]:
            srv.login(cfg["smtp_user"], decifra(cfg["smtp_pass"]))
        srv.send_message(m)


def indirizzi(testo: str) -> tuple[list[str], list[str]]:
    """Separa gli indirizzi scritti dall'utente. Ritorna (validi, scartati)."""
    buoni, cattivi = [], []
    for x in re.split(r"[,;\s]+", testo or ""):
        x = x.strip()
        if not x:
            continue
        (buoni if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[A-Za-z]{2,}", x) else cattivi).append(x)
    return buoni, cattivi


@app.get("/posta")
def posta(request: Request, msg: str = ""):
    with pool.connection() as c:
        cfg = posta_leggi(c)
        registro = c.execute("SELECT * FROM mail_log ORDER BY id DESC LIMIT 15").fetchall()
    cfg["ha_password"] = bool(cfg["smtp_pass"])
    cfg["smtp_pass"] = ""
    return templates.TemplateResponse(request, "posta.html", ctx(request, cfg=cfg, registro=registro, msg=msg, sel="p"))


@app.post("/posta")
async def posta_salva(request: Request):
    form = await request.form()
    with pool.connection() as c:
        vecchia = posta_leggi(c)
        pw = str(form.get("smtp_pass", ""))
        sec = str(form.get("smtp_sec", "starttls"))
        porta = str(form.get("smtp_port", "587")).strip()
        mb = str(form.get("smtp_max_mb", "15")).strip()
        imp_scrivi(c,
            smtp_host=str(form.get("smtp_host", "")).strip(),
            smtp_port=porta if porta.isdigit() else "587",
            smtp_sec=sec if sec in ("ssl", "starttls", "none") else "starttls",
            smtp_user=str(form.get("smtp_user", "")).strip(),
            smtp_from=str(form.get("smtp_from", "")).strip(),
            smtp_max_mb=str(max(1, min(40, int(mb)))) if mb.isdigit() else "15",
            smtp_pass=cifra(pw) if pw else vecchia["smtp_pass"])
        cfg = posta_leggi(c)
    if form.get("azione") == "prova":
        a, _ = indirizzi(str(form.get("prova_a", "")) or request.state.utente["email"])
        if not a:
            return RedirectResponse("/posta?msg=Scrivi un indirizzo e-mail a cui mandare la prova", status_code=303)
        try:
            invia_posta(cfg, a, "Prova di Tabularium", "Se leggi questo messaggio, l'invio delle e-mail funziona.")
            return RedirectResponse("/posta?msg=E-mail di prova inviata: controlla la posta", status_code=303)
        except Exception as e:
            return RedirectResponse(f"/posta?msg=Invio non riuscito: {type(e).__name__}: {str(e)[:150]}", status_code=303)
    return RedirectResponse("/posta?msg=salvato", status_code=303)


def _allegati(docs, come_zip: bool, filigrana: str = "") -> list[tuple[str, bytes, str]]:
    elenco, usati = [], set()
    for d in docs:
        base = nome_sicuro(d["title"])
        dati, mime, ext = (ARCHIVIO / d["path"]).read_bytes(), d["mime"], Path(d["path"]).suffix
        if filigrana and (mime == "application/pdf" or mime.startswith("image/")):
            dati, mime, ext = con_filigrana(dati, mime, filigrana), "application/pdf", ".pdf"
        nome, k = base + ext, 2
        while nome.lower() in usati:
            nome, k = f"{base} ({k}){ext}", k + 1
        usati.add(nome.lower())
        elenco.append((nome, dati, mime))
    if come_zip:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for nome, dati, _ in elenco:
                z.writestr(nome, dati)
        return [("Documenti Tabularium.zip", buf.getvalue(), "application/zip")]
    return elenco


@app.post("/invia")
async def invia(request: Request):
    form = await request.form()
    ids = _ids_da_form(form)
    docs = _doc_per_export(ids)
    if not docs:
        return RedirectResponse("/?msg=Scegli prima almeno un documento da inviare", status_code=303)
    u = request.state.utente
    with pool.connection() as c:
        cfg = posta_leggi(c)
        recenti, visti = [], set()
        for r in c.execute("SELECT to_addrs FROM mail_log WHERE ok ORDER BY id DESC LIMIT 60").fetchall():
            for x in r["to_addrs"].split(", "):
                if x and x.lower() not in visti:
                    visti.add(x.lower())
                    recenti.append(x)

    def pagina(errore="", **v):
        base = {"a": "", "oggetto": docs[0]["title"] if len(docs) == 1 else f"{len(docs)} documenti da Tabularium",
                "testo": "", "zip": False, "filigrana": ""}
        base.update(v)
        return templates.TemplateResponse(request, "invia.html", ctx(
            request, docs=docs, pronta=posta_pronta(cfg), recenti=recenti[:20],
            errore=errore, v=base, max_mb=cfg["smtp_max_mb"]))

    if form.get("azione") != "invia":
        return pagina()
    a_txt, oggetto = str(form.get("a", "")), str(form.get("oggetto", "")).strip()[:200]
    testo, come_zip = str(form.get("testo", "")), form.get("zip") is not None
    filigrana = str(form.get("filigrana", "")).strip()[:80]
    mantieni = dict(a=a_txt, oggetto=oggetto, testo=testo, zip=come_zip, filigrana=filigrana)
    a, cattivi = indirizzi(a_txt)
    if not posta_pronta(cfg):
        return pagina("L'invio delle e-mail non è ancora configurato: chiedi all'amministratore.", **mantieni)
    if cattivi or not a or len(a) > 10:
        return pagina("Controlla gli indirizzi (al massimo 10)" + (": " + ", ".join(cattivi) if cattivi else "."), **mantieni)
    try:
        allegati = _allegati(docs, come_zip, filigrana)
    except Exception:
        return pagina("Non riesco a leggere uno dei file: forse è stato spostato o eliminato.", **mantieni)
    tot = sum(len(x[1]) for x in allegati)
    if tot > int(cfg["smtp_max_mb"]) * 1024 * 1024:
        return pagina(f"Gli allegati pesano {tot / 1048576:.1f} MB: il limite è {cfg['smtp_max_mb']} MB. "
                      "Scegli meno documenti, oppure invia in più messaggi.", **mantieni)
    chi = u["display_name"] or u["username"]
    corpo = (testo.strip() + "\n\n" if testo.strip() else "") + f"-- \nInviato da {chi} con Tabularium."
    errore = ""
    try:
        invia_posta(cfg, a, oggetto or "Documenti da Tabularium", corpo, allegati, u["email"])
    except Exception as e:
        errore = f"{type(e).__name__}: {str(e)[:200]}"
    with pool.connection() as c:
        c.execute("""INSERT INTO mail_log (by_user, to_addrs, subject, doc_ids, ok, error)
                     VALUES (%s,%s,%s,%s,%s,%s)""",
                  (u["username"], ", ".join(a), oggetto, [d["id"] for d in docs], not errore, errore))
    if errore:
        return pagina("L'invio non è riuscito (" + errore + "). Controlla le impostazioni della posta o riprova.", **mantieni)
    return RedirectResponse("/?msg=E-mail inviata a " + ", ".join(a), status_code=303)


# ---------------------------------------------------------------- collegamenti
@app.get("/api/docs")
def api_docs(q: str = "", escludi: int = 0):
    with pool.connection() as c:
        righe = c.execute(
            """SELECT d.id, d.title, f.name AS famiglia FROM documents d
               LEFT JOIN families f ON f.id=d.family_id
               WHERE d.deleted_at IS NULL AND d.id <> %s AND (%s = '' OR d.title ILIKE %s
                     OR d.search @@ websearch_to_tsquery('italian', %s))
               ORDER BY d.title LIMIT 15""",
            (escludi, q, f"%{q}%", q)).fetchall()
    return righe


@app.post("/doc/{doc_id}/link")
async def collega(doc_id: int, request: Request):
    form = await request.form()
    altro = int(form.get("altro", 0) or 0)
    if altro and altro != doc_id:
        a, b = sorted((doc_id, altro))
        with pool.connection() as c:
            c.execute("""INSERT INTO links (a,b,note) VALUES (%s,%s,%s)
                         ON CONFLICT DO NOTHING""",
                      (a, b, str(form.get("note", ""))))
    return RedirectResponse(f"/doc/{doc_id}", status_code=303)


@app.post("/doc/{doc_id}/unlink/{altro}")
def scollega(doc_id: int, altro: int):
    a, b = sorted((doc_id, altro))
    with pool.connection() as c:
        c.execute("DELETE FROM links WHERE a=%s AND b=%s", (a, b))
    return RedirectResponse(f"/doc/{doc_id}", status_code=303)


# ---------------------------------------------------------------- scadenze
RICORRENZE_TIPO = [("Bollo auto", 12), ("Revisione auto", 24), ("Assicurazione auto (RC)", 12),
                   ("Tagliando auto", 12), ("ISEE", 12), ("Dichiarazione dei redditi (730)", 12),
                   ("Controllo caldaia", 12), ("Canone TV", 12), ("Abbonamento trasporti", 12),
                   ("Visita dal dentista", 6)]
MANUT_TIPO = [("Pulizia caldaia", 12), ("Controllo fumi caldaia", 24), ("Pulizia condizionatori", 12),
              ("Revisione estintori", 6), ("Pulizia canna fumaria", 12), ("Cambio filtri depuratore", 6),
              ("Controllo impianto elettrico", 60), ("Spurgo fossa biologica", 24), ("Potatura giardino", 12)]
OGNI_MESI = {1: "ogni mese", 2: "ogni 2 mesi", 3: "ogni 3 mesi", 4: "ogni 4 mesi", 6: "ogni 6 mesi", 12: "ogni anno",
             24: "ogni 2 anni", 36: "ogni 3 anni", 48: "ogni 4 anni", 60: "ogni 5 anni", 120: "ogni 10 anni",
             0: "una volta sola"}


def piu_mesi(d: date, mesi: int) -> date:
    m = d.month - 1 + mesi
    a, m = d.year + m // 12, m % 12 + 1
    import calendar
    return date(a, m, min(d.day, calendar.monthrange(a, m)[1]))


def token_calendario(c) -> str:
    imp = imp_leggi(c)
    if not imp.get("cal_token"):
        imp["cal_token"] = secrets.token_hex(16)
        imp_scrivi(c, cal_token=imp["cal_token"])
    return imp["cal_token"]


@app.get("/scadenze")
def scadenze(request: Request, msg: str = "", modifica: int = 0):
    fz = funzioni_leggi_req(request)
    with pool.connection() as c:
        righe = c.execute(
            """SELECT d.id, d.title, d.expiry, d.remind_days, d.expiry_off, d.expiry_auto,
                      (d.expiry - CURRENT_DATE) AS giorni, f.name AS famiglia
               FROM documents d LEFT JOIN families f ON f.id=d.family_id
               WHERE d.expiry IS NOT NULL AND d.deleted_at IS NULL
               ORDER BY d.expiry_off, d.expiry""").fetchall()
        ricorrenti = c.execute(
            """SELECT *, (next_date - CURRENT_DATE) AS giorni FROM recurring WHERE NOT closed ORDER BY next_date""").fetchall()
        bollette = c.execute(
            """SELECT id, title, pay_due, amount, autopay, pay_auto, (pay_due - CURRENT_DATE) AS giorni FROM documents
               WHERE deleted_at IS NULL AND NOT paid AND pay_due IS NOT NULL
                     AND bill_state NOT IN ('verifica','doppione','no')
                     AND pay_due >= CURRENT_DATE - 365 ORDER BY autopay, pay_due""").fetchall()
        solo_b = {**fz, "uscite": False, "spese_carta": False}
        addebiti_giorni, addebiti_30, addebiti_conti = raggruppa_uscite(
            addebiti_previsti(c, date.today(), date.today() + timedelta(days=120), solo_b) if fz["bollette"] else [])
        if fz["manutenzioni"]:
            ricorrenti = [r for r in ricorrenti if r["kind"] != "manut"]
        token = token_calendario(c)
    for r in righe:
        if r["expiry_off"]:
            r["stato"] = "off"
        elif r["giorni"] < 0:
            r["stato"] = "scaduto"
        elif r["giorni"] <= r["remind_days"]:
            r["stato"] = "presto"
        else:
            r["stato"] = "ok"
    for r in ricorrenti:
        r["stato"] = "scaduto" if r["giorni"] < 0 else "presto" if r["giorni"] <= r["remind_days"] else "ok"
    base = indirizzo_pubblico(request)
    cal_url = f"{base}/calendario/{token}.ics"
    cal_webcal = "webcal://" + cal_url.split("://", 1)[1]
    qr = ""
    try:
        import segno
        buf = io.BytesIO()
        segno.make(cal_webcal, error="m").save(buf, kind="svg", scale=4, border=2, xmldecl=False, svgns=True, nl=False)
        qr = buf.getvalue().decode()
    except Exception:
        pass
    mod = next((r for r in ricorrenti if r["id"] == modifica), None)
    return templates.TemplateResponse(request, "scadenze.html", ctx(
        request, righe=righe, ricorrenti=ricorrenti, bollette=bollette, addebiti_giorni=addebiti_giorni, addebiti_30=addebiti_30,
        addebiti_conti=addebiti_conti, msg=msg, sel="s", tipi=RICORRENZE_TIPO, ogni=OGNI_MESI,
        cal_url=cal_url, cal_webcal=cal_webcal, cal_qr=qr, mod=mod, oggi=date.today()))


@app.post("/doc/{doc_id}/rate")
async def doc_rate(doc_id: int, request: Request):
    """v3.4.4: dalla polizza a rate crea la «scadenza che si ripete» per le rate.
    v3.6: con «Uscite che si ripetono» accesa le rate diventano un'uscita dal conto scelto."""
    form = await request.form()
    fz = funzioni_leggi_req(request)
    with pool.connection() as c:
        d = c.execute("SELECT id, title, extra, expiry FROM documents WHERE id=%s AND deleted_at IS NULL", (doc_id,)).fetchone()
        x = (d or {}).get("extra") or {}
        if not d or not x.get("rata") or not x.get("fraz") or int(x["fraz"]) >= 12:
            return RedirectResponse(f"/doc/{doc_id}?msg=Non ho trovato le rate in questo documento", status_code=303)
        if fz["uscite"]:
            if x.get("rate_out") and c.execute("SELECT 1 FROM outflows WHERE id=%s", (x["rate_out"],)).fetchone():
                return RedirectResponse("/uscite#ripetono", status_code=303)
            cosa = f"auto {x['targa']}" if x.get("targa") else (f"n. {x['polizza']}" if x.get("polizza") else d["title"])
            oid = c.execute("""INSERT INTO outflows (name, category, amount, months, next_date, account_id, doc_id, notes)
                               VALUES (%s,'Assicurazione',%s,%s,%s,%s,%s,%s) RETURNING id""",
                            (f"Rata polizza {cosa}"[:200], x.get("rata_importo"), int(x["fraz"]),
                             date.fromisoformat(x["rata"]), _id_o_none(form.get("account_id")), doc_id,
                             f"Dal documento «{d['title']}»."[:500])).fetchone()["id"]
            c.execute("UPDATE documents SET extra = extra || %s::jsonb WHERE id=%s", (json.dumps({"rate_out": oid}), doc_id))
            return RedirectResponse("/uscite?" + urlencode({"msg": "Rate della polizza messe tra le uscite: avvisi 3 giorni "
                                                           "prima, il giorno prima e il giorno stesso."}) + "#ripetono",
                                    status_code=303)
        if x.get("rate_rec") and c.execute("SELECT 1 FROM recurring WHERE id=%s", (x["rate_rec"],)).fetchone():
            return RedirectResponse("/scadenze#ricorrenti", status_code=303)
        cosa = f"auto {x['targa']}" if x.get("targa") else (f"n. {x['polizza']}" if x.get("polizza") else d["title"])
        note = f"Dal documento «{d['title']}»."
        if x.get("rata_importo"):
            note += f" Importo della rata: {('%.2f' % x['rata_importo']).replace('.', ',')} €."
        mesi = int(x["fraz"]) if int(x["fraz"]) in OGNI_MESI else 6
        rid = c.execute("""INSERT INTO recurring (title, next_date, months, remind_days, notes)
                           VALUES (%s,%s,%s,30,%s) RETURNING id""",
                        (f"Rata polizza {cosa}"[:200], date.fromisoformat(x["rata"]), mesi, note[:500])).fetchone()["id"]
        c.execute("UPDATE documents SET extra = extra || %s::jsonb WHERE id=%s",
                  (json.dumps({"rate_rec": rid}), doc_id))
    return RedirectResponse("/scadenze?" + urlencode({"msg": "Promemoria delle rate creato: avvisa un mese prima di ogni rata."})
                            + "#ricorrenti", status_code=303)


def _id_o_none(v) -> int | None:
    v = str(v or "")
    return int(v) if v.isdigit() else None


def euro(v) -> float | None:
    """«1.234,50», «1234.5», «€ 80» → numero; vuoto o sbagliato → None."""
    t = str(v or "").replace("€", "").replace("EUR", "").strip().replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        n = round(float(t), 2)
    except ValueError:
        return None
    return n if 0 <= n < 10_000_000 else None


def mesi_dal_form(form, campo: str = "months", altro: str = "months_n", base: int = 12) -> int:
    """v3.6: frequenze libere: le voci del menu o «ogni N mesi» scritto a mano (fino a 20 anni)."""
    try:
        mesi = int(form.get(campo, base))
    except ValueError:
        mesi = base
    if mesi == -1:
        try:
            mesi = int(str(form.get(altro, "")).strip())
        except ValueError:
            mesi = base
    return mesi if 0 <= mesi <= 240 else base


@app.post("/ricorrenze")
async def ricorrenza_salva(request: Request):
    form = await request.form()
    titolo = str(form.get("title", "")).strip()[:200]
    quando = data_relativa(str(form.get("quando", "") or "")) or parse_data(str(form.get("next_date", "")))
    mesi = mesi_dal_form(form)
    try:
        giorni = int(form.get("remind_days", 30))
    except ValueError:
        giorni = 30
    giorni = giorni if giorni in (1, 7, 15, 30, 60, 90) else 30
    tipo = "manut" if form.get("kind") == "manut" else ""
    torna = "/manutenzioni" if tipo == "manut" else "/scadenze"
    if not titolo or not quando:
        return RedirectResponse(torna + "?" + urlencode({"msg": "Scrivi cosa scade e la data (anche «tra 18 mesi»)."}),
                                status_code=303)
    casa, chi = _id_o_none(form.get("house_id")), _id_o_none(form.get("contact_id"))
    rid = str(form.get("id", ""))
    note = str(form.get("notes", ""))[:500]
    with pool.connection() as c:
        if rid.isdigit():
            c.execute("""UPDATE recurring SET title=%s, next_date=%s, months=%s, remind_days=%s, notes=%s, kind=%s,
                                house_id=%s, contact_id=%s WHERE id=%s""",
                      (titolo, quando, mesi, giorni, note, tipo, casa, chi, int(rid)))
        else:
            c.execute("""INSERT INTO recurring (title, next_date, months, remind_days, notes, kind, house_id, contact_id)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (titolo, quando, mesi, giorni, note, tipo, casa, chi))
    return RedirectResponse(torna + "?" + urlencode({"msg": f"«{titolo}» salvata: prossima volta il {quando:%d/%m/%Y}."})
                            + ("" if tipo else "#ricorrenti"), status_code=303)


@app.post("/ricorrenze/{rid}/fatto")
async def ricorrenza_fatta(rid: int, request: Request):
    form = await request.form()
    with pool.connection() as c:
        r = c.execute("SELECT * FROM recurring WHERE id=%s", (rid,)).fetchone()
        if not r:
            return RedirectResponse("/scadenze", status_code=303)
        torna = "/manutenzioni" if r["kind"] == "manut" else "/scadenze"
        fatto_il = data_relativa(str(form.get("done_on", ""))) or date.today()
        if r["kind"] == "manut" or form.get("storico"):  # v3.6: lo storico degli interventi
            costo = euro(form.get("cost"))
            c.execute("""INSERT INTO rec_done (rec_id, done_on, contact_id, cost, doc_id, notes)
                         VALUES (%s,%s,%s,%s,%s,%s)""",
                      (rid, fatto_il, _id_o_none(form.get("contact_id")) or r["contact_id"], costo,
                       _id_o_none(form.get("doc_id")), str(form.get("notes", ""))[:500]))
        if r["months"] == 0:
            if r["kind"] == "manut":
                c.execute("UPDATE recurring SET next_date=%s, closed=TRUE WHERE id=%s", (fatto_il, rid))
                msg = f"«{r['title']}» fatta. Resta nello storico: non si ripete."
            else:
                c.execute("DELETE FROM recurring WHERE id=%s", (rid,))
                msg = f"«{r['title']}» fatta e tolta dall'elenco."
        else:
            # la prossima volta si conta da quando è stata fatta davvero (caldaia pulita in ritardo → un anno da allora)
            partenza = fatto_il if r["kind"] == "manut" else r["next_date"]
            prossima = piu_mesi(partenza, r["months"])
            while prossima < date.today():
                prossima = piu_mesi(prossima, r["months"])
            c.execute("UPDATE recurring SET next_date=%s WHERE id=%s", (prossima, rid))
            msg = f"«{r['title']}» fatta: la prossima volta è il {prossima:%d/%m/%Y}."
    return RedirectResponse(torna + "?" + urlencode({"msg": msg}) + ("" if torna == "/manutenzioni" else "#ricorrenti"),
                            status_code=303)


@app.post("/ricorrenze/{rid}/elimina")
def ricorrenza_elimina(rid: int):
    with pool.connection() as c:
        r = c.execute("DELETE FROM recurring WHERE id=%s RETURNING kind", (rid,)).fetchone()
    if r and r["kind"] == "manut":
        return RedirectResponse("/manutenzioni?msg=Manutenzione+eliminata", status_code=303)
    return RedirectResponse("/scadenze?msg=Scadenza+eliminata#ricorrenti", status_code=303)


# ---------------------------------------------------------------- v3.7: garanzie
def garanzie_vicine(c, entro: int = 30) -> list:
    return c.execute(
        """SELECT id, title, warranty_until, warranty_item, (warranty_until - CURRENT_DATE) AS giorni FROM documents
           WHERE deleted_at IS NULL AND warranty_until IS NOT NULL
                 AND warranty_until BETWEEN CURRENT_DATE AND CURRENT_DATE + %s ORDER BY warranty_until""",
        (entro,)).fetchall()


@app.get("/garanzie")
def garanzie(request: Request, msg: str = "", tutte: int = 0):
    with pool.connection() as c:
        righe = c.execute(
            """SELECT d.id, d.title, d.warranty_until, d.warranty_item, d.doc_date, d.amount, d.warranty_doc,
                      s.title AS scontrino, (d.warranty_until - CURRENT_DATE) AS giorni
               FROM documents d LEFT JOIN documents s ON s.id=d.warranty_doc AND s.deleted_at IS NULL
               WHERE d.deleted_at IS NULL AND d.warranty_until IS NOT NULL """ +
            ("" if tutte else "AND d.warranty_until >= CURRENT_DATE - 365 ") +
            "ORDER BY d.warranty_until < CURRENT_DATE, d.warranty_until").fetchall()
        n_scadute = c.execute("""SELECT count(*) AS n FROM documents WHERE deleted_at IS NULL
                                 AND warranty_until < CURRENT_DATE - 365""").fetchone()["n"]
    return templates.TemplateResponse(request, "garanzie.html", ctx(
        request, righe=righe, tutte=tutte, n_vecchie=n_scadute, msg=msg, sel="gar"))


def proponi_garanzia(doc) -> dict:
    """Per uno scontrino o una fattura: data d'acquisto e fine dei 2 anni di garanzia legale per i consumatori."""
    base = doc["doc_date"] or (doc["created_at"].date() if doc.get("created_at") else date.today())
    return {"acquisto": base, "fine": piu_mesi(base, 24)}


# ---------------------------------------------------------------- v3.7: cartella 730
TIPI_730 = {"medica": "Spese mediche e farmacia", "scuola": "Scuola, università, mensa", "mutuo": "Interessi del mutuo",
            "assicurazione": "Assicurazioni vita e infortuni", "casa": "Lavori in casa e bonus",
            "sport": "Sport dei ragazzi", "veterinario": "Veterinario", "altro": "Altre spese"}
_730_PAROLE = {"medica": r"farmaci|ticket|visita|medic|dentist|odontoiatr|ottic|occhial|analisi|referto|ospedal|fisioter",
               "scuola": r"scuol|universit|mensa|tasse universitarie|asilo|retta",
               "mutuo": r"mutuo|interessi passivi|piano di ammortamento",
               "assicurazione": r"polizza vita|infortuni|assicurazione vita",
               "casa": r"ristrutturaz|ecobonus|bonus mobili|caldaia|infissi|bonifico parlante",
               "sport": r"palestra|piscina|associazione sportiva|iscrizione.*(calcio|nuoto|danza)",
               "veterinario": r"veterinar"}


def tipo_730_proposto(d) -> str:
    t = f"{d['title']} {(d.get('famiglia') or '')} {(d.get('ocr_text') or '')[:3000]}".lower()
    for k, rx in _730_PAROLE.items():
        if re.search(rx, t):
            return k
    return ""


@app.get("/730")
def cartella_730(request: Request, msg: str = "", anno: int = 0):
    oggi = date.today()
    anno = anno or (oggi.year - 1 if oggi.month <= 9 else oggi.year)  # fino a settembre si prepara l'anno prima
    with pool.connection() as c:
        righe = c.execute(
            """SELECT d.id, d.title, d.doc_date, d.tax_kind, d.tax_amount, d.amount, f.name AS famiglia
               FROM documents d LEFT JOIN families f ON f.id=d.family_id
               WHERE d.deleted_at IS NULL AND d.tax_year=%s ORDER BY d.tax_kind, d.doc_date NULLS LAST, d.id""",
            (anno,)).fetchall()
        anni = [r["a"] for r in c.execute("""SELECT DISTINCT tax_year AS a FROM documents WHERE tax_year IS NOT NULL
                                             AND deleted_at IS NULL ORDER BY 1 DESC""").fetchall()]
        candidati = c.execute(
            """SELECT d.id, d.title, d.doc_date, d.amount, d.ocr_text, f.name AS famiglia FROM documents d
               LEFT JOIN families f ON f.id=d.family_id
               WHERE d.deleted_at IS NULL AND d.tax_year IS NULL
                     AND (EXTRACT(YEAR FROM d.doc_date)=%s OR (d.doc_date IS NULL AND EXTRACT(YEAR FROM d.created_at)=%s))
               ORDER BY d.doc_date NULLS LAST LIMIT 400""", (anno, anno)).fetchall()
    proposte = []
    for d in candidati:
        k = tipo_730_proposto(d)
        if k:
            proposte.append({**d, "tipo": k})
    gruppi = {}
    for r in righe:
        g = gruppi.setdefault(r["tax_kind"] or "altro", {"voci": [], "tot": 0.0})
        g["voci"].append(r)
        g["tot"] += float(r["tax_amount"] if r["tax_amount"] is not None else (r["amount"] or 0))
    for a in (oggi.year, oggi.year - 1):
        if a not in anni:
            anni.append(a)
    return templates.TemplateResponse(request, "cartella730.html", ctx(
        request, anno=anno, anni=sorted(set(anni), reverse=True), gruppi=gruppi, tipi=TIPI_730,
        totale=sum(g["tot"] for g in gruppi.values()), n=len(righe), proposte=proposte[:60], msg=msg, sel="730"))


@app.post("/730/aggiungi")
async def cartella_730_aggiungi(request: Request):
    """Mette nella cartella 730 uno o più documenti (dalle proposte o dalla scheda del documento)."""
    form = await request.form()
    try:
        anno = int(form.get("anno", 0))
    except ValueError:
        anno = 0
    if not 2000 <= anno <= 2100:
        return RedirectResponse("/730?msg=Anno+non+valido", status_code=303)
    n = 0
    with pool.connection() as c:
        for v in form.getlist("ids"):
            if not str(v).isdigit():
                continue
            k = str(form.get(f"tipo_{v}", form.get("tax_kind", "")))
            k = k if k in TIPI_730 else "altro"
            imp = euro(form.get(f"importo_{v}", form.get("tax_amount", "")))
            c.execute("UPDATE documents SET tax_year=%s, tax_kind=%s, tax_amount=%s WHERE id=%s",
                      (anno, k, imp, int(v)))
            n += 1
    torna = str(form.get("torna", ""))
    if torna.startswith("/doc/"):
        return RedirectResponse(torna + "?msg=Messo+nella+cartella+730", status_code=303)
    return RedirectResponse(f"/730?anno={anno}&" + urlencode({"msg": f"{n} documenti messi nella cartella {anno}."}),
                            status_code=303)


@app.post("/730/togli/{doc_id}")
def cartella_730_togli(doc_id: int, request: Request, anno: int = 0):
    with pool.connection() as c:
        c.execute("UPDATE documents SET tax_year=NULL, tax_kind='', tax_amount=NULL WHERE id=%s", (doc_id,))
    return RedirectResponse(f"/730?anno={anno}&msg=Tolto+dalla+cartella", status_code=303)


# ---------------------------------------------------------------- v3.7: «cosa serve per…»
COSA_SERVE_MODELLI = [
    ("Rinnovo carta d'identità", "Verifica sempre sul sito del tuo Comune: le richieste possono cambiare.", [
        ("Carta d'identità vecchia (o denuncia di smarrimento)", "carta d'identità, carta identita, cie, denuncia"),
        ("Tessera sanitaria (codice fiscale)", "tessera sanitaria, codice fiscale"),
        ("Fototessera recente", "fototessera, foto tessera"),
        ("Ricevuta del pagamento", "ricevuta cie, pagamento cie, ricevuta carta d'identità")]),
    ("Passaporto", "Verifica sempre sul sito della Polizia di Stato: importi e moduli cambiano.", [
        ("Documento d'identità valido", "carta d'identità, carta identita, cie"),
        ("Passaporto vecchio (se c'è)", "passaporto"),
        ("Due fototessere", "fototessera, foto tessera"),
        ("Ricevuta del versamento", "versamento passaporto, bollettino passaporto, ricevuta passaporto"),
        ("Contrassegno amministrativo", "contrassegno passaporto, contrassegno amministrativo")]),
    ("Iscrizione a scuola", "Verifica sul sito della scuola o del Ministero.", [
        ("Documento d'identità del genitore", "carta d'identità, carta identita, cie"),
        ("Codice fiscale del figlio", "tessera sanitaria, codice fiscale"),
        ("Certificato delle vaccinazioni", "vaccinazioni, vaccini, libretto vaccinale"),
        ("ISEE (per mensa e trasporto)", "isee, dsu")]),
    ("Dichiarazione dei redditi (730)", "Porta al CAF anche la cartella 730 dell'anno.", [
        ("Documento d'identità", "carta d'identità, carta identita, cie"),
        ("Tessera sanitaria", "tessera sanitaria, codice fiscale"),
        ("Certificazione Unica (CU)", "certificazione unica, cu 20, modello cu"),
        ("730 dell'anno prima", "730, dichiarazione dei redditi, modello redditi"),
        ("Spese da detrarre (cartella 730)", "farmacia, scontrino parlante, spese mediche"),
        ("Interessi del mutuo", "interessi passivi, mutuo"),
        ("Contratto d'affitto (se in affitto)", "contratto di locazione, affitto")]),
    ("Richiesta di mutuo", "La banca può chiedere altro: chiedi la loro lista.", [
        ("Documento d'identità", "carta d'identità, carta identita, cie"),
        ("Codice fiscale", "tessera sanitaria, codice fiscale"),
        ("Ultime buste paga", "busta paga, cedolino"),
        ("Certificazione Unica (CU) o 730", "certificazione unica, 730"),
        ("Compromesso o proposta d'acquisto", "compromesso, preliminare, proposta d'acquisto"),
        ("Atto di provenienza / visura", "atto, rogito, visura catastale, planimetria")]),
    ("Pratica auto (passaggio o vendita)", "Verifica con l'agenzia o il PRA.", [
        ("Documento d'identità", "carta d'identità, carta identita, cie"),
        ("Carta di circolazione (libretto)", "carta di circolazione, libretto auto"),
        ("Certificato di proprietà", "certificato di proprietà, cdp"),
        ("Assicurazione", "polizza auto, rc auto, assicurazione"),
        ("Ultima revisione", "revisione")]),
]


def cerca_per_parole(c, parole: str) -> list:
    """Documenti che corrispondono ad almeno una parola chiave (titolo, famiglia, etichette, testo)."""
    chiavi = [p.strip().lower() for p in parole.split(",") if len(p.strip()) >= 2][:12]
    if not chiavi:
        return []
    cond, par = [], []
    for k in chiavi:
        like = f"%{k}%"
        cond.append("""(lower(d.title) LIKE %s OR lower(coalesce(f.name,'')) LIKE %s
                        OR EXISTS (SELECT 1 FROM doc_tags dt JOIN tags t ON t.id=dt.tag_id
                                   WHERE dt.doc_id=d.id AND lower(t.name) LIKE %s))""")
        par += [like, like, like]
    return c.execute(
        """SELECT d.id, d.title, d.expiry, d.expiry_off, (d.expiry - CURRENT_DATE) AS giorni FROM documents d
           LEFT JOIN families f ON f.id=d.family_id WHERE d.deleted_at IS NULL AND (""" + " OR ".join(cond) +
        ") ORDER BY d.expiry IS NULL, d.expiry DESC, d.id DESC LIMIT 5", par).fetchall()


def modelli_cosa_serve(c) -> None:
    if c.execute("SELECT 1 FROM settings WHERE key='cosa_serve_modelli'").fetchone():
        return
    for nome, note, voci in COSA_SERVE_MODELLI:
        cid = c.execute("INSERT INTO checklists (name, notes) VALUES (%s,%s) RETURNING id", (nome, note)).fetchone()["id"]
        for i, (lab, kw) in enumerate(voci):
            c.execute("INSERT INTO checklist_items (checklist_id, pos, label, keywords) VALUES (%s,%s,%s,%s)",
                      (cid, i, lab, kw))
    imp_scrivi(c, cosa_serve_modelli="1")


@app.get("/cosa-serve")
def cosa_serve(request: Request, msg: str = "", lista: int = 0, modifica: int = 0):
    with pool.connection() as c:
        modelli_cosa_serve(c)
        liste = c.execute("""SELECT l.id, l.name, (SELECT count(*) FROM checklist_items i WHERE i.checklist_id=l.id) AS n
                             FROM checklists l ORDER BY lower(l.name)""").fetchall()
        sc = next((x for x in liste if x["id"] == lista), None)
        voci, testa = [], None
        if sc:
            testa = c.execute("SELECT * FROM checklists WHERE id=%s", (lista,)).fetchone()
            for v in c.execute("""SELECT i.*, d.title AS doc_titolo, d.expiry AS doc_exp,
                                         (d.expiry - CURRENT_DATE) AS doc_giorni
                                  FROM checklist_items i LEFT JOIN documents d ON d.id=i.doc_id AND d.deleted_at IS NULL
                                  WHERE i.checklist_id=%s ORDER BY i.pos, i.id""", (lista,)).fetchall():
                trovati = [] if v["doc_titolo"] else cerca_per_parole(c, v["keywords"])
                if v["doc_titolo"]:
                    stato = "scaduto" if v["doc_exp"] and v["doc_giorni"] < 0 else "ok"
                elif v["done"]:
                    stato = "fatto"
                elif trovati:
                    validi = [t for t in trovati if not t["expiry"] or t["expiry_off"] or t["giorni"] >= 0]
                    stato = "ok" if validi else "scaduto"
                else:
                    stato = "manca"
                voci.append({**v, "trovati": trovati, "stato": stato})
        recenti = c.execute("SELECT id, title FROM documents WHERE deleted_at IS NULL ORDER BY id DESC LIMIT 80").fetchall() \
            if sc else []
    pronti = sum(1 for v in voci if v["stato"] in ("ok", "fatto"))
    return templates.TemplateResponse(request, "cosa_serve.html", ctx(
        request, liste=liste, lista=testa, voci=voci, pronti=pronti, recenti=recenti, modifica=modifica,
        msg=msg, sel="cs"))


@app.post("/cosa-serve/salva")
async def cosa_serve_salva(request: Request):
    """Crea o modifica una lista: nome, note e una voce per riga («cosa serve | parole chiave»)."""
    form = await request.form()
    nome = str(form.get("name", "")).strip()[:200]
    if not nome:
        return RedirectResponse("/cosa-serve?msg=Scrivi+il+nome+della+lista", status_code=303)
    righe = [r.strip() for r in str(form.get("voci", "")).splitlines() if r.strip()][:60]
    with pool.connection() as c:
        lid = _id_o_none(form.get("id"))
        if lid:
            c.execute("UPDATE checklists SET name=%s, notes=%s WHERE id=%s", (nome, str(form.get("notes", ""))[:500], lid))
            vecchie = {v["label"]: v for v in c.execute("SELECT * FROM checklist_items WHERE checklist_id=%s", (lid,))}
            c.execute("DELETE FROM checklist_items WHERE checklist_id=%s", (lid,))
        else:
            lid = c.execute("INSERT INTO checklists (name, notes) VALUES (%s,%s) RETURNING id",
                            (nome, str(form.get("notes", ""))[:500])).fetchone()["id"]
            vecchie = {}
        for i, r in enumerate(righe):
            lab, _, kw = r.partition("|")
            lab = lab.strip()[:200]
            kw = kw.strip()[:300] or lab.lower()
            v = vecchie.get(lab)
            c.execute("""INSERT INTO checklist_items (checklist_id, pos, label, keywords, doc_id, done)
                         VALUES (%s,%s,%s,%s,%s,%s)""", (lid, i, lab, kw, v["doc_id"] if v else None,
                                                         v["done"] if v else False))
    return RedirectResponse(f"/cosa-serve?lista={lid}&msg=Lista+salvata", status_code=303)


@app.post("/cosa-serve/voce/{vid}")
async def cosa_serve_voce(vid: int, request: Request):
    """Collega un documento a una voce, la segna fatta (es. «fototessera: ce l'ho») o la rimette da cercare."""
    form = await request.form()
    with pool.connection() as c:
        v = c.execute("SELECT checklist_id FROM checklist_items WHERE id=%s", (vid,)).fetchone()
        if not v:
            return RedirectResponse("/cosa-serve", status_code=303)
        az = form.get("azione")
        if az == "collega":
            c.execute("UPDATE checklist_items SET doc_id=%s WHERE id=%s", (_id_o_none(form.get("doc_id")), vid))
        elif az == "fatto":
            c.execute("UPDATE checklist_items SET done=TRUE WHERE id=%s", (vid,))
        else:
            c.execute("UPDATE checklist_items SET done=FALSE, doc_id=NULL WHERE id=%s", (vid,))
    return RedirectResponse(f"/cosa-serve?lista={v['checklist_id']}#v{vid}", status_code=303)


@app.post("/cosa-serve/{lid}/elimina")
def cosa_serve_elimina(lid: int):
    with pool.connection() as c:
        c.execute("DELETE FROM checklists WHERE id=%s", (lid,))
    return RedirectResponse("/cosa-serve?msg=Lista+eliminata", status_code=303)


# ---------------------------------------------------------------- v3.7: scheda emergenza
@app.get("/emergenza")
def emergenza(request: Request, msg: str = "", modifica: int = 0, stampa: int = 0):
    fz = funzioni_leggi_req(request)
    with pool.connection() as c:
        persone = c.execute(
            """SELECT p.*, k.name AS medico, k.phone AS medico_tel FROM persons p
               LEFT JOIN contacts k ON k.id=p.em_doctor ORDER BY p.id""").fetchall()
        rubrica = c.execute("SELECT id, name, category, phone FROM contacts ORDER BY lower(name)").fetchall() \
            if fz["rubrica"] else []
        docs = {}
        for p in persone:
            docs[p["id"]] = c.execute(
                """SELECT d.id, d.title, d.expiry FROM documents d LEFT JOIN families f ON f.id=d.family_id
                   WHERE d.deleted_at IS NULL AND d.person_id=%s
                         AND (lower(coalesce(f.name,'')) ~ 'identit|sanit|patente|passaport|salute'
                              OR lower(d.title) ~ 'identit|sanitari|patente|passaport|allerg|esenzion')
                   ORDER BY d.title LIMIT 8""", (p["id"],)).fetchall()
    mod = next((p for p in persone if p["id"] == modifica), None)
    return templates.TemplateResponse(request, "emergenza.html", ctx(
        request, persone=persone, rubrica=rubrica, docs=docs, mod=mod, stampa=stampa,
        schede=schede_casa(request), tipo="emergenza", msg=msg, sel="el-emergenza"))


@app.post("/emergenza/salva")
async def emergenza_salva(request: Request):
    form = await request.form()
    pid = _id_o_none(form.get("id"))
    if not pid:
        return RedirectResponse("/emergenza", status_code=303)
    val = {k: str(form.get(k, ""))[:1000] for k in ("em_blood", "em_allergies", "em_meds", "em_contacts", "em_notes")}
    with pool.connection() as c:
        c.execute("""UPDATE persons SET em_blood=%s, em_allergies=%s, em_meds=%s, em_contacts=%s, em_notes=%s,
                     em_doctor=%s, em_birth=%s WHERE id=%s""",
                  (val["em_blood"][:20], val["em_allergies"], val["em_meds"], val["em_contacts"], val["em_notes"],
                   _id_o_none(form.get("em_doctor")), data_relativa(str(form.get("em_birth", ""))), pid))
    return RedirectResponse("/emergenza?msg=Scheda+salvata", status_code=303)


# ---------------------------------------------------------------- v3.6: uscite per conto
USCITE_TIPO = ["Mutuo", "Affitto", "Condominio", "Finanziamento", "Abbonamento", "Assicurazione", "Rata", "Tasse",
               "Scuola", "Palestra", "Altro"]


def modelli_tasse() -> list:
    """v3.7: tasse che tornano ogni anno, da completare con l'importo (le date sono quelle abituali: controllale)."""
    oggi = date.today()

    def prossimo(m: int, g: int) -> date:
        d = date(oggi.year, m, g)
        return d if d >= oggi else date(oggi.year + 1, m, g)
    return [("IMU - acconto", 12, prossimo(6, 16)), ("IMU - saldo", 12, prossimo(12, 16)),
            ("TARI (rifiuti)", 12, None), ("Bollo auto", 12, None), ("Canone TV (se non è in bolletta)", 12, None)]


@app.get("/uscite")
def uscite(request: Request, msg: str = "", modifica: int = 0, giorni: int = 31):
    fz = funzioni_leggi_req(request)
    giorni = giorni if giorni in (31, 62, 92) else 31
    with pool.connection() as c:
        lista = addebiti_previsti(c, date.today(), date.today() + timedelta(days=giorni), fz)
        conti = c.execute("""SELECT a.*, l.name AS collegato FROM accounts a LEFT JOIN accounts l ON l.id=a.linked_id
                             ORDER BY a.kind <> 'conto', lower(a.name)""").fetchall()
        ripetono = c.execute(
            """SELECT o.*, a.name AS conto, a.last4, d.title AS documento FROM outflows o
               LEFT JOIN accounts a ON a.id=o.account_id LEFT JOIN documents d ON d.id=o.doc_id AND d.deleted_at IS NULL
               ORDER BY NOT o.active, o.next_date""").fetchall() if fz["uscite"] else []
        carte = []
        if fz["spese_carta"]:
            oggi = date.today()
            mesi = []
            m = _mese(oggi)
            for _ in range(4):
                mesi.append(m)
                m = date(m.year - (m.month == 1), (m.month - 2) % 12 + 1, 1)
            for cn in conti:
                if cn["kind"] != "credito" or not cn["active"]:
                    continue
                fatti = {r["month"]: float(r["amount"]) for r in c.execute(
                    "SELECT month, amount FROM card_spend WHERE account_id=%s AND month >= %s", (cn["id"], mesi[-1]))}
                carte.append({"c": cn, "mesi": [{"m": x, "nome": f"{MESI_IT[x.month - 1]} {x.year}",
                                                  "importo": fatti.get(x), "uscita": data_uscita(x, cn)[0]}
                                                 for x in mesi],
                              "media": media_carta(c, cn["id"], _mese(oggi) + timedelta(days=40))})
        documenti = c.execute("""SELECT id, title FROM documents WHERE deleted_at IS NULL
                                 ORDER BY id DESC LIMIT 60""").fetchall() if fz["uscite"] else []
        l_case = c.execute("SELECT id, name FROM houses ORDER BY lower(name)").fetchall() if fz["case"] else []
    gg, tot, per_conto = raggruppa_uscite(lista, giorni)
    # quanto esce da ogni conto nel periodo, con l'avviso del giorno più pesante
    riep = {}
    for g in gg:
        r = riep.setdefault(g["conto"], {"conto": g["conto"], "scopo": g["scopo"], "tot": 0.0, "max": None, "n": 0})
        r["tot"] += g["tot"]
        r["n"] += len(g["voci"])
        if not r["max"] or g["tot"] > r["max"]["tot"]:
            r["max"] = g
    mod = next((r for r in ripetono if r["id"] == modifica), None)
    return templates.TemplateResponse(request, "uscite.html", ctx(
        request, giorni_us=gg, tot_us=tot, riep=sorted(riep.values(), key=lambda x: x["conto"]), periodo=giorni,
        ripetono=ripetono, carte=carte, conti_l=conti, documenti=documenti, l_case=l_case, mod=mod,
        tipi_us=USCITE_TIPO, modelli_tasse=modelli_tasse(), ogni=OGNI_MESI, scopi=SCOPI_CONTO, msg=msg, sel="us"))


@app.post("/uscite/ripetono")
async def uscita_salva(request: Request):
    form = await request.form()
    nome = str(form.get("name", "")).strip()[:200]
    quando = data_relativa(str(form.get("next_date", "")))
    importo = euro(form.get("amount"))
    if not nome or not quando:
        return RedirectResponse("/uscite?" + urlencode({"msg": "Scrivi il nome e la prossima data."}) + "#ripetono",
                                status_code=303)
    fine = data_relativa(str(form.get("end_date", "")))
    valori = (nome, str(form.get("category", ""))[:60], importo, mesi_dal_form(form, base=1), quando, fine,
              _id_o_none(form.get("account_id")), _id_o_none(form.get("house_id")), _id_o_none(form.get("doc_id")),
              form.get("active") is not None or not str(form.get("id", "")).isdigit(), str(form.get("notes", ""))[:500])
    with pool.connection() as c:
        vid = _id_o_none(form.get("id"))
        if vid:
            c.execute("""UPDATE outflows SET name=%s, category=%s, amount=%s, months=%s, next_date=%s, end_date=%s,
                         account_id=%s, house_id=%s, doc_id=%s, active=%s, notes=%s WHERE id=%s""", valori + (vid,))
        else:
            c.execute("""INSERT INTO outflows (name, category, amount, months, next_date, end_date, account_id, house_id,
                         doc_id, active, notes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", valori)
    return RedirectResponse("/uscite?" + urlencode({"msg": f"Uscita «{nome}» salvata."}) + "#ripetono", status_code=303)


@app.post("/uscite/ripetono/{vid}/elimina")
def uscita_elimina(vid: int):
    with pool.connection() as c:
        c.execute("DELETE FROM outflows WHERE id=%s", (vid,))
    return RedirectResponse("/uscite?msg=Uscita+eliminata#ripetono", status_code=303)


@app.post("/uscite/carte")
async def carte_salva(request: Request):
    """Le spese del mese con le carte di credito, scritte a mano (dall'estratto conto o dall'app della banca)."""
    form = await request.form()
    n = 0
    with pool.connection() as c:
        for k, v in form.items():
            m = re.fullmatch(r"spesa_(\d+)_(\d{4})(\d{2})", k)
            if not m:
                continue
            cid, mese = int(m.group(1)), date(int(m.group(2)), int(m.group(3)), 1)
            importo = euro(v)
            if str(v).strip() == "":
                c.execute("DELETE FROM card_spend WHERE account_id=%s AND month=%s", (cid, mese))
            elif importo is not None:
                c.execute("""INSERT INTO card_spend (account_id, month, amount) VALUES (%s,%s,%s)
                             ON CONFLICT (account_id, month) DO UPDATE SET amount=EXCLUDED.amount""", (cid, mese, importo))
                n += 1
    return RedirectResponse("/uscite?" + urlencode({"msg": "Spese delle carte salvate."}) + "#carte", status_code=303)


# ---------------------------------------------------------------- v3.6: manutenzioni della casa
@app.get("/manutenzioni")
def manutenzioni(request: Request, msg: str = "", modifica: int = 0, casa: str = "", storico: int = 0):
    fz = funzioni_leggi_req(request)
    with pool.connection() as c:
        l_case = c.execute("SELECT id, name FROM houses ORDER BY lower(name)").fetchall() if fz["case"] else []
        l_rubrica = c.execute("SELECT id, name, category, phone FROM contacts ORDER BY lower(name)").fetchall() \
            if fz["rubrica"] else []
        filtro, par = "", []
        if casa.isdigit():
            filtro, par = " AND r.house_id=%s", [int(casa)]
        elif casa == "0":
            filtro = " AND r.house_id IS NULL"
        righe = c.execute(
            """SELECT r.*, (r.next_date - CURRENT_DATE) AS giorni, h.name AS casa, k.name AS ditta, k.phone AS tel,
                      (SELECT max(done_on) FROM rec_done x WHERE x.rec_id=r.id) AS ultima,
                      (SELECT count(*) FROM rec_done x WHERE x.rec_id=r.id) AS n_fatti
               FROM recurring r LEFT JOIN houses h ON h.id=r.house_id LEFT JOIN contacts k ON k.id=r.contact_id
               WHERE r.kind='manut'""" + filtro + " ORDER BY r.closed, r.next_date", par).fetchall()
        for r in righe:
            r["chiusa"] = r["closed"]
            r["stato"] = ("ok" if r["chiusa"] else "scaduto" if r["giorni"] < 0
                          else "presto" if r["giorni"] <= r["remind_days"] else "ok")
        voce_st = None
        storia = []
        if storico:
            voce_st = c.execute("SELECT * FROM recurring WHERE id=%s", (storico,)).fetchone()
            storia = c.execute(
                """SELECT x.*, k.name AS ditta, d.title AS ricevuta FROM rec_done x
                   LEFT JOIN contacts k ON k.id=x.contact_id LEFT JOIN documents d ON d.id=x.doc_id AND d.deleted_at IS NULL
                   WHERE x.rec_id=%s ORDER BY x.done_on DESC, x.id DESC""", (storico,)).fetchall()
        spese = c.execute(
            """SELECT EXTRACT(YEAR FROM x.done_on)::int AS anno, sum(x.cost) AS tot, count(*) AS n FROM rec_done x
               JOIN recurring r ON r.id=x.rec_id WHERE r.kind='manut' """ + filtro.replace("r.house_id", "r.house_id") +
            " GROUP BY 1 ORDER BY 1 DESC LIMIT 5", par).fetchall()
        recenti = c.execute(
            """SELECT id, title FROM documents WHERE deleted_at IS NULL ORDER BY id DESC LIMIT 40""").fetchall()
    mod = next((r for r in righe if r["id"] == modifica), None)
    return templates.TemplateResponse(request, "manutenzioni.html", ctx(
        request, righe=righe, mod=mod, kind="manut", tipi=MANUT_TIPO, ogni=OGNI_MESI, l_case=l_case,
        l_rubrica=l_rubrica, casa=casa, voce_st=voce_st, oggi_iso=date.today().isoformat(), storia=storia, spese=spese, recenti=recenti, msg=msg, sel="mn"))


@app.post("/manutenzioni/storico/{xid}/elimina")
def manutenzione_storico_elimina(xid: int):
    with pool.connection() as c:
        r = c.execute("DELETE FROM rec_done WHERE id=%s RETURNING rec_id", (xid,)).fetchone()
    return RedirectResponse(f"/manutenzioni?storico={r['rec_id'] if r else 0}&msg=Intervento+tolto+dallo+storico#storico",
                            status_code=303)


# ---------------------------------------------------------------- v3.3: documenti in arrivo (cartella e casella e-mail)
ARRIVO = Path(os.environ.get("TAB_ARRIVO_PATH") or (ARCHIVIO.parent / "in-arrivo"))
ESTENSIONI_OK = {".pdf", ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff"}
_VISTI: dict = {}  # file della cartella: nome -> (dimensione, ora) per aspettare che la copia sia finita
ARRIVO_BASE = {"arrivo_on": "1", "arrivo_dopo": "sposta", "imap_on": "0", "imap_host": "", "imap_port": "993",
               "imap_sec": "ssl", "imap_user": "", "imap_pass": "", "imap_cartella": "INBOX", "imap_da": "",
               "imap_letti": "1", "imap_ultimo": "", "imap_esito": "", "arrivo_pulizia": "0", "arrivo_pulito": ""}


def arrivo_leggi(c) -> dict:
    d = dict(ARRIVO_BASE)
    d.update({k: v for k, v in imp_leggi(c).items() if k in ARRIVO_BASE})
    return d


def _registra(c, fonte: str, nome: str, doc_id: int | None, ok: bool = True, nota: str = "") -> None:
    c.execute("INSERT INTO inbox_log (source, name, doc_id, ok, note) VALUES (%s,%s,%s,%s,%s)",
              (fonte, nome[:200], doc_id, ok, nota[:300]))
    c.execute("DELETE FROM inbox_log WHERE id NOT IN (SELECT id FROM inbox_log ORDER BY id DESC LIMIT 300)")


def _come_arrivo(p: Path) -> None:
    """v3.3.1: su Linux le cartelle create da Tabularium (che gira come root) diventano dello stesso
    proprietario di «in-arrivo», così si possono svuotare dalla condivisione di rete o con WinSCP."""
    if os.name == "nt":
        return
    try:
        st = ARRIVO.stat()
        if st.st_uid != 0 and (p.stat().st_uid != st.st_uid or p.stat().st_gid != st.st_gid):
            os.chown(p, st.st_uid, st.st_gid)
            if p.is_dir():
                os.chmod(p, 0o775)
    except Exception:
        pass


def _cartella(c_: Path) -> Path:
    nuove = []
    q = c_
    while not q.exists() and q != ARRIVO and ARRIVO in q.parents:
        nuove.append(q)
        q = q.parent
    c_.mkdir(parents=True, exist_ok=True)
    for q in nuove:
        _come_arrivo(q)
    return c_


def sistema_permessi_arrivo() -> None:
    """Una volta all'avvio: rimette a posto proprietario di «scartati» e «importati» (create da root nella 3.3)."""
    for sotto in ("scartati", "importati"):
        base = ARRIVO / sotto
        if not base.exists():
            continue
        for p_ in [base, *base.rglob("*")]:
            _come_arrivo(p_)


def _dim_cartella(p: Path) -> tuple[int, int]:
    n = b = 0
    try:
        for f in p.rglob("*"):
            if f.is_file():
                n += 1
                b += f.stat().st_size
    except Exception:
        pass
    return n, b


def svuota(sotto: str) -> int:
    base = ARRIVO / sotto
    if sotto not in ("scartati", "importati") or not base.exists():
        return 0
    n = 0
    for f in sorted(base.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        try:
            if f.is_file() or f.is_symlink():
                f.unlink()
                n += 1
            elif f.is_dir():
                f.rmdir()
        except Exception:
            pass
    return n


def pulizia_importati(mesi: int) -> int:
    """Elimina le cartelle mensili di «importati» più vecchie di N mesi (i documenti restano in Tabularium)."""
    if mesi <= 0 or not (ARRIVO / "importati").exists():
        return 0
    oggi = date.today()
    limite = (oggi.year * 12 + oggi.month - 1) - mesi
    n = 0
    for d in (ARRIVO / "importati").iterdir():
        m = re.fullmatch(r"(\d{4})-(\d{2})", d.name)
        if d.is_dir() and m and int(m.group(1)) * 12 + int(m.group(2)) - 1 < limite:
            for f in d.rglob("*"):
                if f.is_file():
                    n += 1
            shutil.rmtree(d, ignore_errors=True)
    return n


def _sposta_in(cartella: Path, f: Path) -> None:
    _cartella(cartella)
    dest = cartella / f.name
    n = 1
    while dest.exists():
        dest = cartella / f"{f.stem} ({n}){f.suffix}"
        n += 1
    shutil.move(str(f), str(dest))


def controlla_cartella(cfg: dict) -> int:
    """Importa i file messi nella cartella «in-arrivo». Ritorna quanti ne ha importati."""
    if cfg.get("arrivo_on") != "1":
        return 0
    ARRIVO.mkdir(parents=True, exist_ok=True)
    adesso, fatti = time.time(), 0
    for f in sorted(ARRIVO.iterdir()):
        if not f.is_file() or f.name.startswith((".", "~$")) or f.suffix.lower() in (".tmp", ".part", ".crdownload"):
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        prima = _VISTI.get(f.name)
        _VISTI[f.name] = (st.st_size, adesso)
        if not prima or prima[0] != st.st_size or adesso - st.st_mtime < 10:
            continue  # la copia potrebbe essere ancora in corso: riprovo al prossimo giro
        _VISTI.pop(f.name, None)
        with pool.connection() as c:
            if f.suffix.lower() not in ESTENSIONI_OK:
                _sposta_in(ARRIVO / "scartati", f)
                _registra(c, "cartella", f.name, None, False, "Tipo di file non adatto: spostato in «scartati».")
                continue
        try:
            i, nuovo = salva_file(f.read_bytes(), f.name)
            if cfg.get("arrivo_dopo") == "elimina":
                f.unlink()
            else:
                _sposta_in(ARRIVO / "importati" / f"{date.today():%Y-%m}", f)
            with pool.connection() as c:
                _registra(c, "cartella", f.name, i, True, "" if nuovo else "Era già in archivio: non duplicato.")
            fatti += nuovo
        except Exception as e:
            with pool.connection() as c:
                _registra(c, "cartella", f.name, None, False, f"{type(e).__name__}: {e}")
    return fatti


def _imap(cfg: dict):
    import imaplib
    porta = int(cfg.get("imap_port") or 993)
    if cfg.get("imap_sec") == "ssl":
        m = imaplib.IMAP4_SSL(cfg["imap_host"], porta, ssl_context=ssl.create_default_context(), timeout=30)
    else:
        m = imaplib.IMAP4(cfg["imap_host"], porta, timeout=30)
        if cfg.get("imap_sec") == "starttls":
            m.starttls(ssl_context=ssl.create_default_context())
    m.login(cfg["imap_user"], decifra(cfg.get("imap_pass", "")))
    return m


def _testo_intestazione(v) -> str:
    from email.header import decode_header, make_header
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return str(v or "")


def sembra_bolletta(dati: bytes, est: str) -> bool:
    """v3.4.6: per gli allegati mandati da un indirizzo di casa. Legge il testo (quello del PDF o, se manca,
    la prima pagina con l'OCR) e dice se è una bolletta, una fattura o una polizza."""
    testo = ""
    try:
        if est == ".pdf":
            with fitz.open(stream=dati, filetype="pdf") as d:
                testo = "\n".join(p.get_text() for i, p in enumerate(d) if i < 3)
                if len(testo.strip()) < 60 and d.page_count:
                    testo = _tesseract(d[0].get_pixmap(dpi=200).tobytes("png"), 6)
        else:
            if est in (".heic", ".heif"):
                dati, _ = heic_in_jpg(dati, "foto" + est)
            im = Image.open(io.BytesIO(dati))
            im = ImageOps.exif_transpose(im).convert("L")
            im.thumbnail((2400, 2400))
            testo = _tesseract(_png(im), 6)
    except Exception:
        return False
    if not testo.strip():
        return False
    if leggi_info(testo).get("bolletta") or leggi_polizza(testo):
        return True
    if re.search(r"(?:contratto|certificato)\s+di\s+assicurazione|polizza\s+n", testo, re.I):
        return True
    return bool(re.search(r"fattur|bollett", testo, re.I) and _fornitore(testo, "") and _SOLDI_RE.search(testo))


def controlla_casella(cfg: dict, prova: bool = False, giorni: int = 0) -> str:
    """Legge i messaggi non letti della casella e importa gli allegati PDF e immagini. Ritorna un esito."""
    import email
    from email.utils import parseaddr
    if not cfg.get("imap_host") or not cfg.get("imap_user"):
        return "Casella non configurata."
    permessi = [x.strip().lower() for x in re.split(r"[,;\s]+", cfg.get("imap_da", "")) if x.strip()]
    casa = [x.strip().lower() for x in re.split(r"[,;\s]+", cfg.get("imap_casa", "")) if x.strip()]
    m = _imap(cfg)
    importati = messaggi = avvisati = 0
    try:
        tipo, _ = m.select(cfg.get("imap_cartella") or "INBOX")
        if tipo != "OK":
            return f"Non trovo la cartella «{cfg.get('imap_cartella')}» nella casella."
        if giorni:  # v3.4.2: «Recupera gli ultimi N giorni», anche i messaggi già letti
            mesi = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
            dal = date.today() - timedelta(days=giorni)
            tipo, dati = m.search(None, "SINCE", f"{dal.day:02d}-{mesi[dal.month - 1]}-{dal.year}")
        else:
            tipo, dati = m.search(None, "UNSEEN")
        numeri = dati[0].split() if tipo == "OK" and dati and dati[0] else []
        if prova:
            return f"Collegamento riuscito: {len(numeri)} messaggi non letti nella cartella «{cfg.get('imap_cartella') or 'INBOX'}»."
        for n in numeri[-(400 if giorni else 50):]:
            tipo, parti = m.fetch(n, "(BODY.PEEK[])")
            if tipo != "OK" or not parti or not isinstance(parti[0], tuple):
                continue
            msg = email.message_from_bytes(parti[0][1])
            chiave = "imap:" + (msg.get("Message-ID") or hashlib.sha256(parti[0][1][:4000]).hexdigest()).strip()
            with pool.connection() as c:
                if c.execute("SELECT 1 FROM inbox_seen WHERE key=%s", (chiave,)).fetchone() and not giorni:
                    continue
                c.execute("INSERT INTO inbox_seen (key) VALUES (%s) ON CONFLICT DO NOTHING", (chiave,))
            cfg["_msgid"] = chiave
            mittente = parseaddr(msg.get("From", ""))[1].lower()
            oggetto = _testo_intestazione(msg.get("Subject", "")).strip()
            def _tra(lista):
                return any(mittente == p or ("@" not in p and mittente.endswith("@" + p.lstrip("@"))) for p in lista)
            # v3.4.6: dagli «indirizzi di casa» solo allegati che sembrano bollette, fatture o polizze
            di_casa = bool(casa) and _tra(casa) and not _tra(permessi)
            if (permessi or casa) and not di_casa and not _tra(permessi):
                with pool.connection() as c:
                    _registra(c, "e-mail", oggetto or mittente, None, False, f"Mittente {mittente} non tra quelli scelti: ignorato.")
                continue
            messaggi += 1
            presi = 0
            allegati = [pt for pt in msg.walk() if pt.get_filename() or pt.get_content_type() == "application/pdf"]
            for pt in allegati:
                nome = _testo_intestazione(pt.get_filename() or "allegato.pdf")
                est = Path(nome).suffix.lower()
                if est not in ESTENSIONI_OK and pt.get_content_type() == "application/pdf":
                    nome, est = nome + ".pdf", ".pdf"
                dati_f = pt.get_payload(decode=True) or b""
                if est not in ESTENSIONI_OK or not dati_f or len(dati_f) > 30 * 1024 * 1024:
                    continue
                if est != ".pdf" and len(dati_f) < 15000:
                    continue  # loghi e immagini della firma
                if di_casa and not sembra_bolletta(dati_f, est):
                    with pool.connection() as c:
                        _registra(c, "e-mail", f"{nome} (da {mittente})", None, False,
                                  "Da un indirizzo di casa ma non sembra una bolletta, una fattura o una polizza: lasciato nella posta.")
                    continue
                titolo = oggetto if (oggetto and len(allegati) == 1) else None
                try:
                    i, nuovo = salva_file(dati_f, nome, titolo=titolo[:200] if titolo else None)
                    with pool.connection() as c:
                        c.execute("UPDATE documents SET extra = extra || %s::jsonb WHERE id=%s",
                                  (json.dumps({"mittente": mittente}), i))
                        _registra(c, "e-mail", f"{nome} (da {mittente})", i, True,
                                  "" if nuovo else "Era già in archivio: non duplicato.")
                    presi += 1
                    importati += nuovo
                except Exception as e:
                    with pool.connection() as c:
                        _registra(c, "e-mail", nome, None, False, f"{type(e).__name__}: {e}")
            if not presi and cfg.get("avvisi_senza_pdf") and not di_casa:
                avvisati += crea_avviso_bolletta(msg, mittente, oggetto, cfg.get("nome", ""))
            if presi and cfg.get("imap_letti") == "1" and not giorni:
                m.store(n, "+FLAGS", "\\Seen")
    finally:
        try:
            m.logout()
        except Exception:
            pass
    esito = f"Messaggi nuovi esaminati: {messaggi}, documenti importati: {importati}"
    if avvisati:
        esito += f", avvisi di bollette senza PDF: {avvisati}"
    return esito + "."


def giro_arrivo() -> None:
    """Lavoro in background: cartella ogni 20 secondi, casella e-mail ogni 5 minuti, pulizia una volta al giorno."""
    ultimo_imap = 0.0
    try:
        ARRIVO.mkdir(parents=True, exist_ok=True)
        sistema_permessi_arrivo()
    except Exception:
        pass
    try:
        with pool.connection() as c:
            caselle_migra(c)
    except Exception:
        pass
    while not STOP.is_set():
        try:
            with pool.connection() as c:
                cfg = arrivo_leggi(c)
                fz = funzioni_leggi(c)
            if not fz["arrivo_cartella"]:
                cfg["arrivo_on"] = "0"
            if not fz["arrivo_email"]:
                cfg["imap_on"] = "0"
            controlla_cartella(cfg)
            oggi = f"{date.today()}"
            if cfg.get("arrivo_pulizia", "0").isdigit() and int(cfg.get("arrivo_pulizia", "0")) > 0 \
                    and cfg.get("arrivo_pulito") != oggi:
                pulizia_importati(int(cfg["arrivo_pulizia"]))
                with pool.connection() as c:
                    imp_scrivi(c, arrivo_pulito=oggi)
            if fz["arrivo_email"] and time.time() - ultimo_imap > 300:
                ultimo_imap = time.time()
                controlla_caselle()
        except Exception:
            pass
        STOP.wait(20)


@app.get("/arrivo")
def arrivo(request: Request, msg: str = ""):
    with pool.connection() as c:
        cfg = arrivo_leggi(c)
        log = c.execute("""SELECT l.*, d.title FROM inbox_log l LEFT JOIN documents d ON d.id=l.doc_id
                           ORDER BY l.id DESC LIMIT 30""").fetchall()
    in_attesa = 0
    try:
        in_attesa = sum(1 for f in ARRIVO.iterdir() if f.is_file() and not f.name.startswith("."))
    except Exception:
        pass
    sc, imp_ = _dim_cartella(ARRIVO / "scartati"), _dim_cartella(ARRIVO / "importati")
    with pool.connection() as c:
        caselle_migra(c)
        caselle = c.execute("SELECT * FROM mailboxes ORDER BY id").fetchall()
    return templates.TemplateResponse(request, "arrivo.html", ctx(
        request, cfg=cfg, log=log, msg=msg, sel="ar", cartella=str(ARRIVO), in_attesa=in_attesa,
        scartati=sc, importati=imp_, caselle=caselle,
        ha_password=bool(cfg.get("imap_pass"))))


@app.post("/arrivo")
async def arrivo_salva(request: Request):
    form = await request.form()
    azione = str(form.get("azione", ""))
    with pool.connection() as c:
        vecchia = arrivo_leggi(c)
        if azione == "cartella":
            pul = str(form.get("arrivo_pulizia", "0"))
            imp_scrivi(c, arrivo_on="1" if form.get("arrivo_on") else "0",
                       arrivo_dopo="elimina" if form.get("arrivo_dopo") == "elimina" else "sposta",
                       arrivo_pulizia=pul if pul in ("0", "1", "3", "6", "12") else "0", arrivo_pulito="")
            return RedirectResponse("/arrivo?msg=salvato", status_code=303)
        if azione in ("svuota_scartati", "svuota_importati"):
            n = svuota(azione.split("_")[1])
            return RedirectResponse("/arrivo?" + urlencode(
                {"msg": f"Eliminati {n} file da «{azione.split('_')[1]}». I documenti in Tabularium non sono stati toccati."}),
                status_code=303)
        porta = str(form.get("imap_port", "993")).strip()
        sec = str(form.get("imap_sec", "ssl"))
        pw = str(form.get("imap_pass", ""))
        imp_scrivi(c, imap_on="1" if form.get("imap_on") else "0",
                   imap_host=str(form.get("imap_host", "")).strip(),
                   imap_port=porta if porta.isdigit() else "993",
                   imap_sec=sec if sec in ("ssl", "starttls", "none") else "ssl",
                   imap_user=str(form.get("imap_user", "")).strip(),
                   imap_pass=cifra(pw) if pw else vecchia["imap_pass"],
                   imap_cartella=str(form.get("imap_cartella", "INBOX")).strip() or "INBOX",
                   imap_da=str(form.get("imap_da", "")).strip()[:500],
                   imap_letti="1" if form.get("imap_letti") else "0")
        cfg = arrivo_leggi(c)
    if azione in ("prova", "ora"):
        try:
            esito = controlla_casella(cfg, prova=(azione == "prova"))
        except Exception as e:
            esito = f"Collegamento non riuscito: {type(e).__name__}: {str(e)[:150]}"
        return RedirectResponse("/arrivo?" + urlencode({"msg": esito}), status_code=303)
    return RedirectResponse("/arrivo?msg=salvato", status_code=303)


# ---------------------------------------------------------------- v3.3: unire più documenti (fronte e retro)
def _immagine_pulita(path: Path, raddrizza: bool) -> Image.Image:
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    if not raddrizza:
        return im
    try:
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=95)
        bgr = _leggi_bgr(buf.getvalue())
        angoli, trovato = _trova_angoli(bgr)
        if trovato:
            out = _raddrizza(bgr, angoli)
            if out.shape[0] * out.shape[1] >= 0.15 * bgr.shape[0] * bgr.shape[1]:
                return Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
    except Exception:
        pass
    return im


def _jpeg(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _misura(im: Image.Image, box_w: float, box_h: float) -> tuple[float, float]:
    """Dimensioni in punti: le tessere (orizzontali, rapporto circa 1,58) a grandezza reale, il resto adattato."""
    r = im.width / im.height
    if 1.45 <= r <= 1.72:
        w = 85.6 / 25.4 * 72 * 1.25  # un po' più grande del vero, ma leggibile e proporzionato
        return w, w / r
    k = min(box_w / im.width, box_h / im.height)
    return im.width * k, im.height * k


def unisci_pdf(docs, raddrizza: bool, stessa_pagina: bool) -> bytes:
    out = fitz.open()
    immagini = [d for d in docs if d["mime"].startswith("image/")]
    if stessa_pagina and len(docs) == 2 and len(immagini) == 2:
        pw, ph, m = 595, 842, 40
        pagina = out.new_page(width=pw, height=ph)
        y = m + 20
        for d in docs:
            im = _immagine_pulita(ARCHIVIO / d["path"], raddrizza)
            w, h = _misura(im, pw - 2 * m, (ph - 2 * m - 60) / 2)
            x = (pw - w) / 2
            pagina.insert_image(fitz.Rect(x, y, x + w, y + h), stream=_jpeg(im))
            y += h + 40
    else:
        for d in docs:
            sorgente = ARCHIVIO / d["path"]
            if d["mime"] == "application/pdf":
                with fitz.open(sorgente) as src:
                    out.insert_pdf(src)
            elif d["mime"].startswith("image/"):
                im = _immagine_pulita(sorgente, raddrizza)
                larga = im.width > im.height
                pw, ph = (842, 595) if larga else (595, 842)
                w, h = _misura(im, pw - 56, ph - 56)
                pagina = out.new_page(width=pw, height=ph)
                x0, y0 = (pw - w) / 2, (ph - h) / 2
                pagina.insert_image(fitz.Rect(x0, y0, x0 + w, y0 + h), stream=_jpeg(im))
    dati = out.tobytes(garbage=3, deflate=True) if out.page_count else b""
    out.close()
    return dati


@app.post("/unisci/scegli")
async def unisci_scegli(request: Request):
    form = await request.form()
    # nell'ordine in cui sono stati caricati (di solito prima il fronte, poi il retro)
    docs = [d for d in _doc_per_export(sorted(_ids_da_form(form)))
            if d["mime"] == "application/pdf" or d["mime"].startswith("image/")]
    if len(docs) < 2:
        return RedirectResponse("/?" + urlencode({"msg": "Per unire scegli almeno due documenti PDF o immagini."}),
                                status_code=303)
    return templates.TemplateResponse(request, "unisci.html", ctx(
        request, docs=docs, solo_immagini=all(d["mime"].startswith("image/") for d in docs)))


@app.post("/unisci")
async def unisci(request: Request):
    form = await request.form()
    ids = _ids_da_form(form)
    if form.get("inverti"):
        ids.reverse()
    docs = [d for d in _doc_per_export(ids) if d["mime"] == "application/pdf" or d["mime"].startswith("image/")]
    if len(docs) < 2:
        return RedirectResponse("/", status_code=303)
    try:
        dati = unisci_pdf(docs, bool(form.get("raddrizza")), bool(form.get("stessa_pagina")))
    except Exception as e:
        return RedirectResponse("/?" + urlencode({"msg": f"Unione non riuscita: {type(e).__name__}"}), status_code=303)
    primo = docs[0]
    titolo = str(form.get("titolo", "")).strip()[:200] or primo["title"]
    nuovo_id, nuovo = salva_file(dati, nome_sicuro(titolo) + ".pdf", titolo=titolo,
                                 family_id=next((d["family_id"] for d in docs if d["family_id"]), None))
    with pool.connection() as c:
        scad = next((d for d in docs if d["expiry"]), None)
        if scad:
            c.execute("""UPDATE documents SET expiry=%s, expiry_auto=%s, remind_days=%s, expiry_off=%s
                         WHERE id=%s""", (scad["expiry"], scad["expiry_auto"], scad["remind_days"],
                                          scad["expiry_off"], nuovo_id))
        c.execute("UPDATE documents SET notes=%s WHERE id=%s",
                  ("\n".join(d["notes"] for d in docs if d["notes"]).strip(), nuovo_id))
        nomi = []
        for d in docs:
            nomi += [t.strip() for t in (d["etichette"] or "").split(",") if t.strip()]
        salva_etichette(c, nuovo_id, list(dict.fromkeys(nomi)))
        vecchi = [d["id"] for d in docs]
        for r in c.execute("SELECT a, b, note FROM links WHERE a = ANY(%s) OR b = ANY(%s)", (vecchi, vecchi)).fetchall():
            altro = r["b"] if r["a"] in vecchi else r["a"]
            if altro not in vecchi and altro != nuovo_id:
                c.execute("INSERT INTO links (a, b, note) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                          (min(altro, nuovo_id), max(altro, nuovo_id), r["note"]))
        if form.get("cestino"):
            c.execute("UPDATE documents SET deleted_at=now(), deleted_by=%s WHERE id = ANY(%s) AND id<>%s",
                      (request.state.utente["username"], vecchi, nuovo_id))
    msg = f"Uniti {len(docs)} documenti in uno solo" + (": gli originali sono nel cestino." if form.get("cestino") else ".")
    return RedirectResponse(f"/doc/{nuovo_id}?" + urlencode({"msg": msg}), status_code=303)


# ---------------------------------------------------------------- v3.3.2: pannello «Funzioni»
# ---------------------------------------------------------------------------------------------------------------------
# v3.5: elenchi (persone di casa, case, conti e carte, rubrica fornitori) e contratti delle bollette
# ---------------------------------------------------------------------------------------------------------------------
TIPI_CONTO = {"conto": "Conto corrente", "credito": "Carta di credito", "debito": "Carta di debito / bancomat",
              "prepagata": "Carta prepagata"}
SCOPI_CONTO = {"": "—", "quotidiano": "Uso quotidiano", "risparmio": "Risparmio", "altro": "Altro"}
ELENCHI = {
    "persone": {"tab": "persons", "titolo": "Persone di casa", "uno": "persona",
                "intro": "Le persone della famiglia. Servono per dire a chi è intestata una bolletta o un contratto "
                         "e chi è titolare di un conto o di una carta.",
                "campi": [("name", "Nome e cognome", "testo", True), ("short", "Come lo chiamate (facoltativo)", "testo", False),
                          ("notes", "Note", "testo", False)]},
    "case": {"tab": "houses", "titolo": "Case", "uno": "casa",
             "intro": "Le vostre case. Scrivi l'indirizzo come compare sulle bollette (via e numero): Tabularium lo usa "
                      "per riconoscere da solo a quale casa si riferisce una bolletta.",
             "campi": [("name", "Nome (es. Casa principale, Casa al mare)", "testo", True),
                       ("address", "Indirizzo (via, numero, comune)", "testo", False), ("notes", "Note", "testo", False)]},
    "conti": {"tab": "accounts", "titolo": "Conti e carte", "uno": "conto o carta",
              "intro": "Conti correnti e carte con cui pagate bollette e spese. Ogni carta dice da quale conto escono "
                       "i soldi: subito per bancomat e prepagate, il giorno di addebito del mese dopo per le carte di "
                       "credito. Per sicurezza Tabularium tiene solo un nome e "
                       "le ultime 4 cifre: non scrivere mai il numero completo, l'IBAN, il PIN o il codice di sicurezza.",
              "campi": [("name", "Nome (es. Conto Banca X, Visa di Mario)", "testo", True),
                        ("kind", "Tipo", "tipo", True), ("purpose", "Conto: a cosa serve", "scopo", False),
                        ("last4", "Ultime 4 cifre", "last4", False),
                        ("bank", "Banca o emittente", "testo", False), ("person_id", "Titolare", "persona", False),
                        ("linked_id", "Carta: conto da cui escono i soldi", "conto", False),
                        ("charge_day", "Carta di credito: giorno di addebito del mese dopo", "giorno", False),
                        ("active", "In uso", "si_no", False), ("notes", "Note", "testo", False)]},
    "rubrica": {"tab": "contacts", "titolo": "Rubrica fornitori", "uno": "recapito",
                "intro": "Fornitori, compagnie, agenzie e artigiani. Se il nome è quello che compare sulle bollette "
                         "(per esempio «Iren Acqua»), i recapiti si vedono anche nella scheda della bolletta.",
                "campi": [("name", "Nome o ditta", "testo", True), ("category", "Cosa fa (es. luce e gas, idraulico)", "testo", False),
                          ("phone", "Telefono", "tel", False), ("email", "E-mail", "email", False),
                          ("website", "Sito o area clienti", "testo", False), ("address", "Indirizzo", "testo", False),
                          ("notes", "Note (es. orari, numero verde guasti)", "testo", False)]},
}


def schede_casa(request: Request) -> list:
    """v3.6: le schede di «Casa e famiglia» (solo quelle delle funzioni accese)."""
    fz = funzioni_leggi_req(request)
    return [(k, t) for k, t, f in (("persone", "Persone", "persone"), ("case", "Case", "case"),
                                   ("conti", "Conti e carte", "conti"), ("rubrica", "Rubrica", "rubrica"),
                                   ("emergenza", "Scheda emergenza", "emergenza")) if fz[f]]


def nome_conto(a) -> str:
    if not a:
        return ""
    return a["name"] + (f"\u00a0…{a['last4']}" if a.get("last4") else "")


def elenco_righe(c, tipo: str) -> list:
    t = ELENCHI[tipo]["tab"]
    if tipo == "conti":
        return c.execute("""SELECT a.*, p.name AS titolare, l.name AS collegato, l.last4 AS collegato4
                            FROM accounts a LEFT JOIN persons p ON p.id=a.person_id
                            LEFT JOIN accounts l ON l.id=a.linked_id
                            ORDER BY NOT a.active, a.kind <> 'conto', lower(a.name)""").fetchall()
    return c.execute(f"SELECT * FROM {t} ORDER BY lower(name)").fetchall()


def scelte_collegamenti(c, fz: dict) -> dict:
    """Le liste per i menu a tendina di case, persone e conti (solo per le funzioni accese)."""
    return {"l_case": c.execute("SELECT id, name, address FROM houses ORDER BY lower(name)").fetchall() if fz.get("case") else [],
            "l_persone": c.execute("SELECT id, name FROM persons ORDER BY lower(name)").fetchall() if fz.get("persone") else [],
            "l_conti": c.execute("SELECT id, name, last4, kind, active FROM accounts ORDER BY NOT active, lower(name)").fetchall()
            if fz.get("conti") else []}


@app.get("/elenco/{tipo}")
def elenco(request: Request, tipo: str, msg: str = "", modifica: int = 0, nuovo: str = ""):
    if tipo not in ELENCHI:
        return RedirectResponse("/", status_code=303)
    with pool.connection() as c:
        righe = elenco_righe(c, tipo)
        persone = c.execute("SELECT id, name FROM persons ORDER BY lower(name)").fetchall()
        conti = c.execute("SELECT id, name, last4, kind FROM accounts WHERE kind='conto' ORDER BY lower(name)").fetchall()
        usi = {}
        if tipo in ("persone", "case", "conti"):
            col = {"persone": "person_id", "case": "house_id", "conti": "account_id"}[tipo]
            usi = {r["k"]: r["n"] for r in c.execute(
                f"SELECT {col} AS k, count(*) AS n FROM documents WHERE deleted_at IS NULL AND {col} IS NOT NULL GROUP BY {col}")}
    voce = next((r for r in righe if r["id"] == modifica), None)
    return templates.TemplateResponse(request, "elenco.html", ctx(
        request, tipo=tipo, spec=ELENCHI[tipo], righe=righe, voce=voce, persone=persone, conti_c=conti,
        tipi_conto=TIPI_CONTO, scopi=SCOPI_CONTO, schede=schede_casa(request), usi=usi, msg=msg, nuovo=nuovo, sel="el-" + tipo))


@app.post("/elenco/{tipo}/salva")
async def elenco_salva(request: Request, tipo: str):
    if tipo not in ELENCHI:
        return RedirectResponse("/", status_code=303)
    spec = ELENCHI[tipo]
    form = await request.form()
    valori, nota = {}, ""
    for campo, _, genere, obblig in spec["campi"]:
        v = str(form.get(campo, "")).strip()
        if genere == "last4":
            cifre = re.sub(r"\D", "", v)
            if len(cifre) > 4:
                nota = " Delle cifre scritte è stato tenuto solo il finale: per sicurezza servono solo le ultime 4."
            v = cifre[-4:]
        elif genere in ("persona", "conto"):
            v = int(v) if v.isdigit() else None
        elif genere == "giorno":
            v = int(v) if v.isdigit() and 1 <= int(v) <= 31 else None
        elif genere == "si_no":
            v = form.get(campo) is not None
        elif genere == "tipo":
            v = v if v in TIPI_CONTO else "conto"
        elif genere == "scopo":
            v = v if v in SCOPI_CONTO else ""
        else:
            v = v[:300]
        if obblig and v in ("", None):
            return RedirectResponse(f"/elenco/{tipo}?" + urlencode({"msg": "Il nome è obbligatorio."}), status_code=303)
        valori[campo] = v
    if tipo == "conti" and valori.get("kind") == "conto":  # v3.6: bancomat e prepagate hanno il loro conto
        valori["linked_id"], valori["charge_day"] = None, None
    if tipo == "conti" and valori.get("kind") in ("debito", "prepagata"):
        valori["charge_day"] = None
    if tipo == "conti" and valori.get("kind") != "conto":
        valori["purpose"] = ""
    if tipo == "conti" and re.search(r"\bIT\d{2}[A-Z]\d{10}", str(valori.get("notes", "")) + str(valori.get("name", "")), re.I):
        return RedirectResponse(f"/elenco/{tipo}?" + urlencode({"msg": "Sembra un IBAN: per sicurezza non va scritto qui."}),
                                status_code=303)
    vid = int(form.get("id")) if str(form.get("id", "")).isdigit() else None
    if tipo == "conti" and vid and valori.get("linked_id") == vid:
        valori["linked_id"] = None
    cols = list(valori)
    with pool.connection() as c:
        if vid:
            c.execute(f"UPDATE {spec['tab']} SET " + ", ".join(f"{k}=%s" for k in cols) + " WHERE id=%s",
                      tuple(valori[k] for k in cols) + (vid,))
        else:
            c.execute(f"INSERT INTO {spec['tab']} (" + ", ".join(cols) + ") VALUES (" + ",".join(["%s"] * len(cols)) + ")",
                      tuple(valori[k] for k in cols))
    return RedirectResponse(f"/elenco/{tipo}?" + urlencode({"msg": "Salvato." + nota}), status_code=303)


@app.post("/elenco/{tipo}/{vid}/elimina")
def elenco_elimina(tipo: str, vid: int):
    if tipo not in ELENCHI:
        return RedirectResponse("/", status_code=303)
    with pool.connection() as c:
        c.execute(f"DELETE FROM {ELENCHI[tipo]['tab']} WHERE id=%s", (vid,))
    return RedirectResponse(f"/elenco/{tipo}?" + urlencode({"msg": "Eliminato. I documenti collegati restano, senza questo collegamento."}),
                            status_code=303)


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\b(via|viale|v\.le|piazza|p\.zza|p\.za|corso|c\.so|strada|str\.|localita|loc\.|largo|vicolo)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def casa_da_indirizzo(c, indirizzo: str):
    """La casa il cui indirizzo (via e numero) compare nell'indirizzo di fornitura della bolletta."""
    if not indirizzo:
        return None
    ind = " " + _norm(indirizzo) + " "
    trovate = []
    for h in c.execute("SELECT id, address FROM houses WHERE address <> ''").fetchall():
        parti = _norm(h["address"]).split()
        num = next((x for x in parti if x[:1].isdigit()), None)
        # le parole della via sono quelle prima del numero civico («Roma» in «Via Roma 10, Piacenza»)
        via = [x for x in (parti[:parti.index(num)] if num else parti[:3]) if len(x) > 2]
        presenti = [x for x in via if f" {x} " in ind]
        if via and presenti and len(presenti) * 2 >= len(via) and (not num or f" {num} " in ind):
            trovate.append(h["id"])
    return trovate[0] if len(trovate) == 1 else None


def persona_dal_testo(c, testo: str):
    """La persona di casa il cui nome e cognome compaiono nella prima parte della bolletta (una sola)."""
    t = " " + _norm((testo or "")[:4000]) + " "
    trovate = []
    for p in c.execute("SELECT id, name FROM persons").fetchall():
        parole = [x for x in _norm(p["name"]).split() if len(x) > 1]
        if len(parole) >= 2 and all(f" {x} " in t for x in parole):
            trovate.append(p["id"])
    return trovate[0] if len(trovate) == 1 else None


def conto_dal_testo(c, testo: str):
    """Se la bolletta dice come si paga e c'è un solo strumento di quel tipo, quello."""
    t = (testo or "").lower()
    if re.search(r"carta\s+di\s+credito", t):
        tipo = "credito"
    elif re.search(r"\bsdd\b|\brid\b|domiciliazion|addebito\s+(?:diretto|sul|in)\s+conto|addebito\s+salvo\s+buon\s+fine|sepa", t):
        tipo = "conto"
    else:
        return None
    r = c.execute("SELECT id FROM accounts WHERE active AND kind=%s", (tipo,)).fetchall()
    return r[0]["id"] if len(r) == 1 else None


def contratto_di(c, supplier: str, codice: str | None):
    if not supplier:
        return None
    if codice:
        r = c.execute("""SELECT * FROM contracts WHERE lower(supplier)=lower(%s) AND customer_code=%s""",
                      (supplier, codice)).fetchone()
        if r:
            return r
    tutti = c.execute("SELECT * FROM contracts WHERE lower(supplier)=lower(%s)", (supplier,)).fetchall()
    if len(tutti) == 1 and (not codice or not tutti[0]["customer_code"]):
        return tutti[0]
    return None


def collega_bolletta(c, doc_id: int) -> None:
    """Casa, intestatario e conto/carta di una bolletta: dal contratto già noto (stesso fornitore e codice cliente),
    altrimenti indovinati dal testo. Riempie solo quello che manca."""
    d = c.execute("""SELECT id, supplier, customer_code, supply_addr, ocr_text, house_id, person_id, account_id, autopay
                     FROM documents WHERE id=%s""", (doc_id,)).fetchone()
    if not d or not d["supplier"]:
        return
    ct = contratto_di(c, d["supplier"], d["customer_code"])
    casa = d["house_id"] or (ct["house_id"] if ct else None) or casa_da_indirizzo(c, d["supply_addr"])
    pers = d["person_id"] or (ct["person_id"] if ct else None) or persona_dal_testo(c, d["ocr_text"])
    conto = d["account_id"] or (ct["account_id"] if ct else None)
    a_mano = bool(ct and ct["by_hand"])
    if not conto and not a_mano:
        conto = conto_dal_testo(c, d["ocr_text"])
    c.execute("""UPDATE documents SET house_id=%s, person_id=%s, account_id=%s,
                        autopay = CASE WHEN %s THEN FALSE WHEN %s IS NOT NULL THEN TRUE ELSE autopay END
                 WHERE id=%s""", (casa, pers, conto, a_mano, conto, doc_id))


def salva_contratto(c, doc_id: int) -> None:
    d = c.execute("SELECT supplier, customer_code, house_id, person_id, account_id, autopay FROM documents WHERE id=%s",
                  (doc_id,)).fetchone()
    if not d or not d["supplier"] or not (d["house_id"] or d["person_id"] or d["account_id"] or not d["autopay"]):
        return
    c.execute("""INSERT INTO contracts (supplier, customer_code, house_id, person_id, account_id, by_hand)
                 VALUES (%s,%s,%s,%s,%s,%s)
                 ON CONFLICT (supplier, customer_code) DO UPDATE SET house_id=EXCLUDED.house_id,
                     person_id=EXCLUDED.person_id, account_id=EXCLUDED.account_id, by_hand=EXCLUDED.by_hand, updated_at=now()""",
              (d["supplier"], d["customer_code"] or "", d["house_id"], d["person_id"], d["account_id"],
               not d["autopay"] and not d["account_id"]))


def _autopay_dal_form(c, form, doc_id: int, fz: dict) -> bool:
    """Con «Conti e carte» accesa decide il menu «Si paga con»; senza, la spunta «Addebito automatico»."""
    if fz.get("conti") and "account_id" in form:
        v = str(form.get("account_id", ""))
        if v.isdigit():
            return True
        if v == "mano":
            return False
        r = c.execute("SELECT autopay FROM documents WHERE id=%s", (doc_id,)).fetchone()
        return bool(r and r["autopay"])
    return form.get("autopay") is not None


def collegamenti_dal_form(c, form, doc_id: int, fz: dict) -> None:
    """I menu «Casa», «Intestata a» e «Si paga con» della scheda o di «Bollette da verificare»."""
    agg = {}
    for campo, chiave in (("house_id", "case"), ("person_id", "persone")):
        if fz.get(chiave) and campo in form:
            v = str(form.get(campo, ""))
            agg[campo] = int(v) if v.isdigit() else None
    if fz.get("conti") and "account_id" in form:
        v = str(form.get("account_id", ""))
        if v == "mano":
            agg["account_id"], agg["autopay"] = None, False
        elif v.isdigit():
            agg["account_id"], agg["autopay"] = int(v), True
        else:
            agg["account_id"] = None
    if agg:
        c.execute("UPDATE documents SET " + ", ".join(f"{k}=%s" for k in agg) + " WHERE id=%s",
                  tuple(agg.values()) + (doc_id,))
        salva_contratto(c, doc_id)


def data_uscita(scad: date, conto) -> tuple[date, int | None]:
    """Quando escono davvero i soldi e da quale conto. Carta di credito: le spese del mese escono dal conto
    collegato il giorno di addebito del mese dopo. Carta di debito e prepagata: subito, dal conto collegato.
    Conto: il giorno stesso."""
    if conto and conto["kind"] == "credito" and conto["charge_day"]:
        a, m = (scad.year + 1, 1) if scad.month == 12 else (scad.year, scad.month + 1)
        g = min(int(conto["charge_day"]), calendar.monthrange(a, m)[1])
        return date(a, m, g), conto["linked_id"] or conto["id"]
    if conto and conto["kind"] in ("credito", "debito", "prepagata") and conto["linked_id"]:
        return scad, conto["linked_id"]
    return scad, (conto["id"] if conto else None)


MESI_IT = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
           "ottobre", "novembre", "dicembre"]


def _mese(d: date) -> date:
    return date(d.year, d.month, 1)


def testo_mesi(m: int) -> str:
    """v3.6: frequenze libere (ogni 18 mesi…)."""
    if m in OGNI_MESI:
        return OGNI_MESI[m]
    if m % 12 == 0:
        return f"ogni {m // 12} anni"
    return f"ogni {m} mesi"


templates.env.globals["testo_mesi"] = testo_mesi


def avanza_uscite(c) -> None:
    """Le uscite che si ripetono vanno avanti da sole (sono addebiti automatici): data passata → prossima volta."""
    oggi = date.today()
    for u in c.execute("SELECT id, next_date, months, end_date FROM outflows WHERE active AND next_date < %s",
                       (oggi,)).fetchall():
        if u["months"] <= 0:
            if u["next_date"] < oggi - timedelta(days=60):
                c.execute("UPDATE outflows SET active=FALSE WHERE id=%s", (u["id"],))
            continue
        d = u["next_date"]
        while d < oggi:
            d = piu_mesi(d, u["months"])
        if u["end_date"] and d > u["end_date"]:
            c.execute("UPDATE outflows SET active=FALSE WHERE id=%s", (u["id"],))
        else:
            c.execute("UPDATE outflows SET next_date=%s WHERE id=%s", (d, u["id"]))


def media_carta(c, conto_id: int, prima_di: date) -> float | None:
    r = c.execute("""SELECT avg(amount) AS m, count(*) AS n FROM (SELECT amount FROM card_spend
                     WHERE account_id=%s AND month < %s ORDER BY month DESC LIMIT 3) x""", (conto_id, prima_di)).fetchone()
    return float(r["m"]) if r and r["n"] else None


def raggruppa_uscite(lista: list, entro: int = 30):
    """Le uscite per giorno e conto, il totale dei prossimi «entro» giorni e il totale per conto."""
    giorni, per_conto = {}, {}
    for b in lista:
        g = giorni.setdefault((b["uscita"], b["conto"]), {"giorno": b["uscita"], "giorni": b["giorni"],
                                                         "conto": b["conto"], "scopo": b.get("scopo", ""),
                                                         "voci": [], "tot": 0.0})
        g["voci"].append(b)
        g["tot"] += float(b["amount"] or 0)
        if b["giorni"] <= entro:
            per_conto[b["conto"]] = per_conto.get(b["conto"], 0.0) + float(b["amount"] or 0)
    return (sorted(giorni.values(), key=lambda x: (x["giorno"], x["conto"])), sum(per_conto.values()),
            sorted(per_conto.items()))


def addebiti_previsti(c, da: date, a: date, fz: dict | None = None) -> list[dict]:
    """Tutto quello che esce dai conti tra «da» e «a», alla data in cui escono davvero i soldi:
    bollette con addebito, uscite che si ripetono (v3.6), spese delle carte di credito (v3.6)."""
    fz = fz if fz is not None else funzioni_leggi(c)
    conti = {r["id"]: r for r in c.execute("SELECT * FROM accounts").fetchall()}
    grezze = []  # (tipo, chiave, id documento, titolo, importo, data della spesa, conto o carta, link)
    if fz.get("bollette"):
        for r in c.execute("""SELECT id, title, pay_due, amount, account_id FROM documents
                              WHERE deleted_at IS NULL AND NOT paid AND autopay AND pay_due IS NOT NULL
                                    AND bill_state NOT IN ('verifica','doppione','no')
                                    AND pay_due BETWEEN %s AND %s ORDER BY pay_due""",
                           (da - timedelta(days=45), a)).fetchall():
            grezze.append(("bolletta", f"d{r['id']}", r["id"], r["title"], r["amount"], r["pay_due"],
                           conti.get(r["account_id"]), f"/doc/{r['id']}"))
    if fz.get("uscite"):
        avanza_uscite(c)
        for u in c.execute("SELECT * FROM outflows WHERE active").fetchall():
            d = u["next_date"]
            while d <= a and (not u["end_date"] or d <= u["end_date"]):
                if d >= da - timedelta(days=45):
                    grezze.append(("uscita", f"o{u['id']}", u["doc_id"], u["name"], u["amount"], d,
                                   conti.get(u["account_id"]), f"/doc/{u['doc_id']}" if u["doc_id"] else "/uscite#ripetono"))
                if u["months"] <= 0:
                    break
                d = piu_mesi(d, u["months"])
    voci = []
    gruppi: dict = {}
    for tipo, chiave, did, titolo, importo, quando, cn, link in grezze:
        if fz.get("spese_carta") and cn and cn["kind"] == "credito" and cn["charge_day"]:
            gruppi.setdefault((cn["id"], _mese(quando)), []).append((tipo, chiave, did, titolo, importo, quando, cn, link))
            continue
        voci.append((tipo, chiave, did, titolo, importo, quando, cn, link, False))
    if fz.get("spese_carta"):
        # ogni carta di credito: il totale del mese (scritto a mano) o una stima, al posto delle singole spese
        for cn in conti.values():
            if cn["kind"] != "credito" or not cn["charge_day"] or not cn["active"]:
                continue
            m = _mese(da - timedelta(days=40))
            while m <= a:  # anche i mesi che devono ancora venire: si spende tutti i mesi
                gruppi.setdefault((cn["id"], m), [])
                m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
        for (cid, mese), dentro in gruppi.items():
            cn = conti[cid]
            somma = sum(float(x[4] or 0) for x in dentro)
            fatto = c.execute("SELECT amount FROM card_spend WHERE account_id=%s AND month=%s", (cid, mese)).fetchone()
            nome = f"Spese di {MESI_IT[mese.month - 1]} con {nome_conto(cn)}"
            if fatto:
                voci.append(("carta", f"c{cid}-{mese:%Y%m}", None, nome, float(fatto["amount"]), mese, cn,
                             "/uscite#carte", False))
                continue
            media = media_carta(c, cid, mese)
            if media is not None or not dentro:
                if media is None:
                    continue
                stima = max(media, somma)
                voci.append(("carta", f"c{cid}-{mese:%Y%m}", None, nome + " (stima)", round(stima, 2), mese, cn,
                             "/uscite#carte", True))
                continue
            voci += [(*x, False) for x in dentro]
    out = []
    for tipo, chiave, did, titolo, importo, quando, cn, link, stima in voci:
        if tipo == "carta":
            uscita, da_conto = data_uscita(quando, cn)
        else:
            uscita, da_conto = data_uscita(quando, cn)
        if not (da <= uscita <= a):
            continue
        dc = conti.get(da_conto)
        out.append({"tipo": tipo, "chiave": chiave, "id": did, "title": titolo,
                    "amount": float(importo) if importo is not None else None, "pay_due": quando,
                    "uscita": uscita, "giorni": (uscita - date.today()).days, "conto_id": da_conto,
                    "conto": nome_conto(dc) or "Conto non indicato", "scopo": (dc or {}).get("purpose", ""),
                    "via": nome_conto(cn) if cn and cn["id"] != da_conto else "", "link": link, "stima": stima})
    return sorted(out, key=lambda x: (x["uscita"], x["conto"], x["title"]))


# ---------------------------------------------------------------------------------------------------------------------
# v3.5.1: ricerca avanzata (come una query su AS400: campi, operatori, condizioni E/O, ordinamento, colonne, CSV)
# ---------------------------------------------------------------------------------------------------------------------
# chiave: (etichetta, tipo, espressione SQL, funzione richiesta)
CAMPI_Q = {
    "title": ("Titolo", "testo", "d.title", None),
    "testo": ("Testo del documento", "parole", "d.search", None),
    "famiglia": ("Famiglia", "scelta", "d.family_id", None),
    "etichetta": ("Etichetta", "etichetta", "", None),
    "doc_date": ("Data del documento", "data", "d.doc_date", None),
    "expiry": ("Data di scadenza", "data", "d.expiry", None),
    "caricato": ("Data di caricamento", "data", "d.created_at::date", None),
    "notes": ("Note", "testo", "d.notes", None),
    "filename": ("Nome del file", "testo", "d.filename", None),
    "supplier": ("Fornitore", "testo", "d.supplier", "bollette"),
    "amount": ("Importo (€)", "numero", "d.amount", "bollette"),
    "pay_due": ("Termine di pagamento", "data", "d.pay_due", "bollette"),
    "paid": ("Pagata", "si_no", "d.paid", "bollette"),
    "autopay": ("Addebito automatico", "si_no", "d.autopay", "bollette"),
    "invoice_no": ("Numero fattura", "testo", "d.invoice_no", "bollette"),
    "customer_code": ("Codice cliente", "testo", "d.customer_code", "bollette"),
    "casa": ("Casa", "scelta", "d.house_id", "case"),
    "persona": ("Intestatario", "scelta", "d.person_id", "persone"),
    "conto": ("Si paga con", "scelta", "d.account_id", "conti"),
}
OPERATORI_Q = {
    "testo": [("contiene", "contiene"), ("non_contiene", "non contiene"), ("=", "è uguale a"), ("!=", "è diverso da"),
              ("inizia", "inizia con"), ("vuoto", "è vuoto"), ("pieno", "non è vuoto")],
    "parole": [("contiene", "contiene le parole")],
    "data": [("=", "="), ("!=", "≠"), (">", ">"), ("<", "<"), (">=", ">="), ("<=", "<="), ("tra", "tra … e …"),
             ("vuoto", "è vuota"), ("pieno", "non è vuota")],
    "numero": [("=", "="), ("!=", "≠"), (">", ">"), ("<", "<"), (">=", ">="), ("<=", "<="), ("tra", "tra … e …"),
               ("vuoto", "è vuoto"), ("pieno", "non è vuoto")],
    "si_no": [("si", "sì"), ("no", "no")],
    "scelta": [("=", "è (una di)"), ("!=", "non è (nessuna di)"), ("vuoto", "non indicata"), ("pieno", "indicata")],
    "etichetta": [("ha", "almeno una di"), ("tutte", "tutte"), ("non_ha", "nessuna di")],
}
COLONNE_Q = ["title", "famiglia", "etichetta", "doc_date", "expiry", "caricato", "supplier", "amount", "pay_due",
             "paid", "invoice_no", "customer_code", "casa", "persona", "conto"]


def _data_q(v: str):
    """gg/mm/aaaa, aaaa-mm-gg, oppure «oggi», «oggi+30», «oggi-7» (comodo nelle ricerche salvate)."""
    v = (v or "").strip().lower().replace(" ", "")
    m = re.fullmatch(r"oggi([+-]\d{1,4})?", v)
    if m:
        return date.today() + timedelta(days=int(m.group(1) or 0))
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", v)
    try:
        if m:
            a = int(m.group(3))
            return date(a + 2000 if a < 100 else a, int(m.group(2)), int(m.group(1)))
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


def _num_q(v: str):
    v = (v or "").strip().replace("€", "").replace(" ", "")
    if "," in v:
        v = v.replace(".", "").replace(",", ".")
    try:
        return float(v)
    except ValueError:
        return None


def query_condizioni(params, fz: dict) -> tuple[list[str], list, list[str]]:
    """Dalle righe del modulo (campo, operatore, valore, valore2) alle condizioni SQL con i parametri.
    I campi e gli operatori arrivano solo dalle liste qui sopra: niente SQL scritto a mano."""
    cond, par, errori = [], [], []
    campi, ops = params.getlist("c"), params.getlist("o")
    v1, v2 = params.getlist("v"), params.getlist("v2")
    for i, campo in enumerate(campi):
        if campo not in CAMPI_Q:
            continue
        nome, tipo, expr, serve = CAMPI_Q[campo]
        if serve and not fz.get(serve):
            continue
        op = ops[i] if i < len(ops) else ""
        if op not in dict(OPERATORI_Q[tipo]):
            continue
        a = v1[i] if i < len(v1) else ""
        b = v2[i] if i < len(v2) else ""
        if op == "vuoto":
            cond.append(f"({expr} IS NULL" + (f" OR {expr} = ''" if tipo == "testo" else "") + ")")
            continue
        if op == "pieno":
            cond.append(f"({expr} IS NOT NULL" + (f" AND {expr} <> ''" if tipo == "testo" else "") + ")")
            continue
        if tipo == "testo":
            if not a.strip():
                errori.append(f"«{nome}»: manca il valore")
                continue
            if op == "contiene":
                cond.append(f"{expr} ILIKE %s"); par.append(f"%{a.strip()}%")
            elif op == "non_contiene":
                cond.append(f"coalesce({expr},'') NOT ILIKE %s"); par.append(f"%{a.strip()}%")
            elif op == "inizia":
                cond.append(f"{expr} ILIKE %s"); par.append(f"{a.strip()}%")
            elif op == "=":
                cond.append(f"lower({expr}) = lower(%s)"); par.append(a.strip())
            else:
                cond.append(f"lower(coalesce({expr},'')) <> lower(%s)"); par.append(a.strip())
        elif tipo == "parole":
            if a.strip():
                cond.append("d.search @@ websearch_to_tsquery('italian', %s)"); par.append(a.strip())
        elif tipo in ("data", "numero"):
            conv = _data_q if tipo == "data" else _num_q
            x = conv(a)
            if x is None:
                errori.append(f"«{nome}»: valore non valido «{a}»")
                continue
            if op == "tra":
                y = conv(b)
                if y is None:
                    errori.append(f"«{nome}»: manca il secondo valore di «tra»")
                    continue
                cond.append(f"{expr} BETWEEN %s AND %s"); par += [min(x, y), max(x, y)]
            elif op == "!=":
                cond.append(f"({expr} IS NULL OR {expr} <> %s)"); par.append(x)
            else:
                cond.append(f"{expr} {op} %s"); par.append(x)
        elif tipo == "si_no":
            cond.append(f"coalesce({expr}, FALSE) = %s"); par.append(op == "si")
        elif tipo in ("scelta", "etichetta"):
            scelti = sorted({int(x) for x in str(a).split(",") if x.strip().isdigit()})  # v3.5.2: anche più valori
            if not scelti:
                errori.append(f"«{nome}»: scegli almeno un valore")
                continue
            if tipo == "scelta":
                cond.append(f"{expr} = ANY(%s)" if op == "=" else f"({expr} IS NULL OR NOT ({expr} = ANY(%s)))")
                par.append(scelti)
            elif op == "tutte":
                cond.append("(SELECT count(DISTINCT dt.tag_id) FROM doc_tags dt WHERE dt.doc_id=d.id "
                            "AND dt.tag_id = ANY(%s)) = %s"); par += [scelti, len(scelti)]
            else:
                esiste = "EXISTS (SELECT 1 FROM doc_tags dt WHERE dt.doc_id=d.id AND dt.tag_id = ANY(%s))"
                cond.append(esiste if op == "ha" else f"NOT {esiste}"); par.append(scelti)
    return cond, par, errori


def query_esegui(c, params, fz: dict, limite: int = 2000):
    cond, par, errori = query_condizioni(params, fz)
    if errori:  # con una condizione sbagliata non si mostra un risultato falso
        return [], errori
    unione = " OR " if params.get("modo") == "o" else " AND "
    where = "d.deleted_at IS NULL" + (f" AND ({unione.join(cond)})" if cond else "")
    ord_campo = params.get("ord", "doc_date")
    if ord_campo not in CAMPI_Q or CAMPI_Q[ord_campo][1] == "parole":
        ord_campo = "doc_date"
    ord_expr = {"famiglia": "lower(f.name)", "casa": "lower(h.name)", "persona": "lower(p.name)",
                "conto": "lower(a.name)", "etichetta": "etichetta", "title": "lower(d.title)",
                "supplier": "lower(d.supplier)"}.get(ord_campo, CAMPI_Q[ord_campo][2])
    verso = "ASC" if params.get("dir") == "asc" else "DESC"
    righe = c.execute(f"""
        SELECT d.id, d.title, d.doc_date, d.expiry, d.created_at::date AS caricato, d.notes, d.filename,
               d.supplier, d.amount, d.pay_due, d.paid, d.autopay, d.invoice_no, d.customer_code,
               f.name AS famiglia, h.name AS casa, p.name AS persona,
               a.name || CASE WHEN a.last4 <> '' THEN ' …' || a.last4 ELSE '' END AS conto,
               (SELECT string_agg(t.name, ', ' ORDER BY lower(t.name)) FROM doc_tags dt JOIN tags t ON t.id=dt.tag_id
                 WHERE dt.doc_id=d.id) AS etichetta
        FROM documents d LEFT JOIN families f ON f.id=d.family_id
             LEFT JOIN houses h ON h.id=d.house_id LEFT JOIN persons p ON p.id=d.person_id
             LEFT JOIN accounts a ON a.id=d.account_id
        WHERE {where}
        ORDER BY {ord_expr} {verso} NULLS LAST, d.id DESC LIMIT {int(limite)}""", par).fetchall()
    return righe, errori


def _q_colonne(params, fz: dict) -> list[str]:
    scelte = [k for k in params.getlist("col") if k in COLONNE_Q]
    if not scelte:
        scelte = ["title", "famiglia", "doc_date", "expiry"]
    return [k for k in scelte if not CAMPI_Q[k][3] or fz.get(CAMPI_Q[k][3])]


def _q_liste(c) -> dict:
    return {"famiglia": [(r["id"], r["name"]) for r in c.execute("SELECT id, name FROM families ORDER BY lower(name)")],
            "casa": [(r["id"], r["name"]) for r in c.execute("SELECT id, name FROM houses ORDER BY lower(name)")],
            "persona": [(r["id"], r["name"]) for r in c.execute("SELECT id, name FROM persons ORDER BY lower(name)")],
            "conto": [(r["id"], r["name"] + (f" …{r['last4']}" if r["last4"] else ""))
                      for r in c.execute("SELECT id, name, last4 FROM accounts ORDER BY lower(name)")],
            "etichetta": [(r["id"], r["name"]) for r in c.execute("SELECT id, name FROM tags ORDER BY lower(name)")]}


def _q_valore(r, k):
    v = r.get(k)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "sì" if v else "no"
    if isinstance(v, date):
        return v.strftime("%d/%m/%Y")
    if k == "amount":
        return f"{float(v):.2f}".replace(".", ",")
    return str(v)


@app.get("/ricerca")
def ricerca(request: Request, msg: str = ""):
    params = request.query_params
    fz = funzioni_leggi_req(request)
    with pool.connection() as c:
        liste = _q_liste(c)
        salvate = c.execute("SELECT id, name, spec FROM saved_queries ORDER BY lower(name)").fetchall()
        righe, errori = ([], [])
        if params.get("vai"):
            righe, errori = query_esegui(c, params, fz)
    campi = {k: v for k, v in CAMPI_Q.items() if not v[3] or fz.get(v[3])}
    colonne = _q_colonne(params, fz)
    totale = sum(float(r["amount"] or 0) for r in righe) if "amount" in colonne else None
    condizioni = list(zip(params.getlist("c"), params.getlist("o"), params.getlist("v"), params.getlist("v2"))) or \
        [("title", "contiene", "", "")]
    qs = str(request.url.query)
    ord_ora, dir_ora = params.get("ord", "doc_date"), params.get("dir", "desc")

    def link_ord(k: str) -> tuple[str, str]:
        """v3.5.3: clic sull'intestazione = ordina per quella colonna; un secondo clic inverte."""
        nuovo = "desc" if (k == ord_ora and dir_ora == "asc") else "asc"
        coppie = [(a, b) for a, b in params.multi_items() if a not in ("ord", "dir", "msg")]
        freccia = ("▲" if dir_ora == "asc" else "▼") if k == ord_ora else ""
        return "/ricerca?" + urlencode(coppie + [("ord", k), ("dir", nuovo)]) + "#risultato", freccia
    return templates.TemplateResponse(request, "ricerca.html", ctx(
        request, campi=campi, operatori=OPERATORI_Q, liste=liste, salvate=salvate, righe=righe, errori=errori,
        colonne=colonne, colonne_possibili=[k for k in COLONNE_Q if k in campi], condizioni=condizioni,
        modo=params.get("modo", "e"), ord=params.get("ord", "doc_date"), dir=params.get("dir", "desc"),
        totale=totale, eseguita=bool(params.get("vai")), qs=qs, valore=_q_valore, link_ord=link_ord, msg=msg,
        sel="ricerca"))


def funzioni_leggi_req(request: Request) -> dict:
    fz = getattr(request.state, "fz", None)
    if fz is None:
        with pool.connection() as c:
            fz = funzioni_leggi(c)
    return fz


@app.get("/ricerca/csv")
def ricerca_csv(request: Request):
    params = request.query_params
    fz = funzioni_leggi_req(request)
    with pool.connection() as c:
        righe, _ = query_esegui(c, params, fz, limite=20000)
    colonne = _q_colonne(params, fz)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow([CAMPI_Q[k][0] for k in colonne])
    for r in righe:
        w.writerow([_q_valore(r, k) for k in colonne])
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="ricerca-{date.today():%Y%m%d}.csv"'})


@app.post("/ricerca/salva")
async def ricerca_salva(request: Request):
    form = await request.form()
    nome = str(form.get("nome", "")).strip()[:100]
    spec = str(form.get("qs", ""))[:4000]
    if not nome or not spec:
        return RedirectResponse("/ricerca?" + urlencode({"msg": "Scrivi un nome per la ricerca."}), status_code=303)
    with pool.connection() as c:
        c.execute("""INSERT INTO saved_queries (name, spec, created_by) VALUES (%s,%s,%s)
                     ON CONFLICT (name) DO UPDATE SET spec=EXCLUDED.spec""",
                  (nome, spec, request.state.utente["username"]))
    return RedirectResponse("/ricerca?" + spec + "&" + urlencode({"msg": f"Ricerca «{nome}» salvata."}), status_code=303)


@app.post("/ricerca/{qid}/elimina")
def ricerca_elimina(qid: int):
    with pool.connection() as c:
        c.execute("DELETE FROM saved_queries WHERE id=%s", (qid,))
    return RedirectResponse("/ricerca?" + urlencode({"msg": "Ricerca salvata eliminata."}), status_code=303)


FUNZIONI = [
    ("bollette", "Bollette e pagamenti",
     "Legge da bollette e fatture fornitore, codice cliente, importo e data di pagamento; pagina «Bollette da verificare», "
     "pulsante «Pagata» e promemoria di pagamento."),
    ("arrivo_cartella", "Documenti in arrivo: cartella",
     "I file messi nella cartella «in-arrivo» (anche dallo scanner o dagli altri PC) entrano da soli in Tabularium."),
    ("arrivo_email", "Documenti in arrivo: casella e-mail",
     "Tabularium legge una casella e-mail e importa gli allegati PDF e le immagini."),
    ("classifica", "Classificazione automatica",
     "Per i documenti nuovi propone famiglia, persone ed etichette imparando da quelli già sistemati."),
    ("ricorrenti", "Scadenze che si ripetono", "Bollo, revisione, ISEE, 730, caldaia… con il pulsante «Fatto»."),
    ("calendario", "Calendario sul telefono", "Un link per vedere tutte le scadenze nel calendario di iPhone o Android."),
    ("avvisi", "Avvisi sul telefono e riepilogo mensile",
     "Notifiche sul telefono per scadenze e pagamenti, riepilogo mensile per e-mail."),
    ("posta", "Posta in uscita", "Invio dei documenti per e-mail direttamente da Tabularium."),
    ("unisci", "Unisci documenti", "Unisce più documenti (per esempio fronte e retro) in un solo PDF."),
    ("persone", "Persone di casa",
     "Un elenco delle persone della famiglia: si sceglie a chi è intestata una bolletta e chi è titolare di un conto."),
    ("case", "Case",
     "Le vostre case (principale, al mare, dei genitori…): ogni bolletta dice a quale casa si riferisce."),
    ("conti", "Conti e carte",
     "Conti correnti e carte (solo nome e ultime 4 cifre): per ogni bolletta o uscita Tabularium calcola quando escono "
     "i soldi e da quale conto. Carta di credito: le spese del mese escono dal conto il giorno di addebito del mese "
     "dopo. Carta di debito o prepagata: subito, dal conto a cui è collegata."),
    ("uscite", "Uscite che si ripetono",
     "Mutuo, affitto, condominio, abbonamenti, rate: importo, ogni quanto, giorno e conto. Entrano nel totale di "
     "ogni giorno per conto, negli avvisi e nel calendario."),
    ("spese_carta", "Spese delle carte di credito",
     "Ogni mese scrivi quanto hai speso con ogni carta di credito; se non lo scrivi Tabularium usa una stima "
     "(la media degli ultimi mesi) e la mette in uscita dal conto il giorno di addebito del mese dopo."),
    ("rubrica", "Rubrica fornitori",
     "Recapiti di fornitori, agenzie e artigiani (telefono, e-mail, sito), richiamabili dalle bollette e dalle "
     "manutenzioni."),
    ("manutenzioni", "Manutenzioni della casa",
     "Caldaia, condizionatori, estintori, visite: ogni scadenza che si ripete può dire a quale casa si riferisce; "
     "con «Fatto» si scrive chi è venuto, quanto è costato e la ricevuta, e resta lo storico degli interventi."),
    ("garanzie", "Garanzie",
     "Per scontrini e fatture di elettrodomestici, telefoni, mobili: fino a quando vale la garanzia, cosa riguarda, "
     "lo scontrino collegato. Avviso un mese prima della fine e un elenco di quelle ancora valide."),
    ("cosa_serve", "Cosa serve per…",
     "Liste dei documenti da preparare per una pratica (passaporto, iscrizione a scuola, mutuo, 730…): Tabularium "
     "cerca nell'archivio e dice cosa hai già, cosa è scaduto e cosa manca. Le liste si modificano e se ne creano di nuove."),
    ("cartella730", "Cartella 730",
     "Per ogni anno i documenti da portare al CAF o al commercialista: spese mediche, scuola, mutuo, assicurazioni, "
     "lavori in casa. Totali per tipo e un clic per scaricarli tutti in un file ZIP o stamparli."),
    ("emergenza", "Scheda emergenza",
     "Per ogni persona di casa: gruppo sanguigno, allergie, farmaci, medico, chi chiamare. Si stampa o si apre "
     "dal telefono. Contiene solo quello che scrivi tu."),
    ("ricerca", "Ricerca avanzata",
     "Estrae elenchi di documenti con più condizioni su campi diversi (=, >, <, >=, <=, tra, contiene…), con "
     "ordinamento, colonne a scelta, totali, esportazione in CSV per Excel e ricerche salvate con un nome."),
]
# v3.6: le funzioni a gradini. Ogni gruppo è un livello; alcune funzioni ne richiedono un'altra.
FZ_GRUPPI = [
    ("documenti", "Documenti", "Come entrano e come si sistemano i documenti.",
     ["arrivo_cartella", "arrivo_email", "classifica", "unisci", "posta"]),
    ("scadenze", "Scadenze e avvisi", "Per non dimenticare rinnovi, revisioni e controlli.",
     ["ricorrenti", "garanzie", "calendario", "avvisi"]),
    ("bollette", "Bollette e pagamenti", "Tabularium legge le bollette e ricorda quando pagarle.",
     ["bollette", "rubrica"]),
    ("casa", "Casa e famiglia", "Chi siete e dove abitate: bollette e manutenzioni dicono di chi e di quale casa sono.",
     ["persone", "case", "manutenzioni", "emergenza"]),
    ("pratiche", "Pratiche di casa", "Per arrivare pronti a uno sportello, al CAF o dal commercialista.",
     ["cosa_serve", "cartella730"]),
    ("soldi", "Conti e uscite", "Quanto esce da ogni conto e in che giorno, per sapere se serve un giroconto.",
     ["conti", "uscite", "spese_carta"]),
    ("strumenti", "Strumenti", "Per chi vuole estrarre elenchi e totali.", ["ricerca"]),
]
FZ_DIPENDE = {"uscite": ["conti"], "spese_carta": ["conti"], "manutenzioni": ["ricorrenti"], "emergenza": ["persone"]}
FZ_DOVE = {
    "bollette": "Menu «Da fare» → «Bollette da verificare»; sui documenti il riquadro «Pagamento».",
    "arrivo_cartella": "Cartella «in-arrivo» sul computer; Impostazioni → «Documenti in arrivo».",
    "arrivo_email": "Impostazioni → «Documenti in arrivo» → Casella e-mail.",
    "classifica": "In alto sui documenti nuovi: «Proposta».",
    "ricorrenti": "Menu «Da fare» → «Scadenze» → «Scadenze che si ripetono».",
    "calendario": "Menu «Da fare» → «Scadenze» → in fondo, il link per il telefono.",
    "avvisi": "Impostazioni → «Telefono e avvisi».",
    "posta": "Sui documenti: «Invia per e-mail»; Impostazioni → «Posta in uscita».",
    "unisci": "Nell'elenco dei documenti: seleziona e «Unisci».",
    "persone": "Menu «Casa e famiglia» → Persone.",
    "case": "Menu «Casa e famiglia» → Case.",
    "conti": "Menu «Casa e famiglia» → Conti e carte; «Da fare» → «Uscite per conto».",
    "uscite": "Menu «Da fare» → «Uscite per conto» → «Uscite che si ripetono».",
    "spese_carta": "Menu «Da fare» → «Uscite per conto» → «Spese delle carte di credito».",
    "rubrica": "Menu «Casa e famiglia» → Rubrica.",
    "manutenzioni": "Menu «Da fare» → «Manutenzioni».",
    "ricerca": "Menu «Documenti» → «Ricerca avanzata».",
    "garanzie": "Menu «Da fare» → «Garanzie»; sui documenti il riquadro «Garanzia».",
    "cosa_serve": "Menu «Documenti» → «Cosa serve per…».",
    "cartella730": "Menu «Documenti» → «Cartella 730»; sui documenti il riquadro «Cartella 730».",
    "emergenza": "Menu «Casa e famiglia» → «Scheda emergenza».",
}
FZ_LIVELLI = {
    "essenziale": ("Essenziale", "Solo i documenti: si caricano, si cercano, scadenze e avvisi.",
                   {"arrivo_cartella", "ricorrenti", "calendario", "avvisi", "unisci"}),
    "bollette": ("Con le bollette", "L'essenziale più le bollette, la rubrica, le persone e le case.",
                 {"arrivo_cartella", "ricorrenti", "calendario", "avvisi", "unisci", "bollette", "classifica",
                  "rubrica", "persone", "case"}),
    "completo": ("Completo", "Tutto acceso: conti, uscite, carte, manutenzioni e ricerca avanzata.", None),
}
FZ_SPENTE_DI_SERIE = {"persone", "case", "conti", "rubrica", "ricerca", "uscite", "spese_carta", "manutenzioni",
                      "garanzie", "cosa_serve", "cartella730", "emergenza"}
FZ_PERCORSI = [("/bollette", "bollette"), ("/arrivo", None), ("/classifica", "classifica"), ("/ricorrenze", "ricorrenti"),
               ("/calendario", "calendario"), ("/avvisi", "avvisi"), ("/posta", "posta"), ("/invia", "posta"),
               ("/unisci", "unisci"), ("/elenco/persone", "persone"), ("/elenco/case", "case"),
               ("/elenco/conti", "conti"), ("/elenco/rubrica", "rubrica"), ("/ricerca", "ricerca"),
               ("/uscite", "conti"), ("/uscite/ripetono", "uscite"), ("/uscite/carte", "spese_carta"),
               ("/manutenzioni", "manutenzioni"), ("/garanzie", "garanzie"), ("/cosa-serve", "cosa_serve"),
               ("/730", "cartella730"), ("/emergenza", "emergenza")]


def funzioni_scelte(c) -> dict:
    """Come l'utente ha messo gli interruttori (senza tener conto delle dipendenze)."""
    imp = imp_leggi(c)
    return {k: imp.get("fz_" + k, "0" if k in FZ_SPENTE_DI_SERIE else "1") == "1" for k, _, _ in FUNZIONI}


def funzioni_leggi(c) -> dict:
    """Le funzioni davvero attive: una funzione che ne richiede un'altra spenta resta ferma (i dati restano)."""
    sc = funzioni_scelte(c)
    return {k: v and all(sc.get(d) for d in FZ_DIPENDE.get(k, [])) for k, v in sc.items()}


def funzioni_iniziali(c) -> None:
    """Una volta: nelle installazioni nuove si parte con l'essenziale, negli aggiornamenti resta tutto acceso."""
    imp = imp_leggi(c)
    if imp.get("funzioni_init"):
        return
    gia_usato = c.execute("""SELECT (SELECT count(*) FROM documents) + (SELECT count(*) FROM users) - 1 AS n""").fetchone()["n"]
    esempi = len([x for x in (imp.get("esempi_ids") or "").split(",") if x.isdigit()])
    nuova = gia_usato - esempi <= 0
    for k, _, _ in FUNZIONI:
        # v3.4.9: chi parte da zero ha i documenti (caricati, dalla cartella in-arrivo, dal telefono) e gli avvisi;
        # bollette, e-mail e il resto si accendono quando si vuole da «Funzioni»
        # v3.6: chi parte da zero ha il livello «Essenziale»
        spenta = (nuova and k not in FZ_LIVELLI["essenziale"][2]) or k in FZ_SPENTE_DI_SERIE
        imp_scrivi(c, **{"fz_" + k: "0" if spenta else "1"})
    imp_scrivi(c, funzioni_init="1")


@app.get("/impostazioni")
def impostazioni(request: Request):
    """v3.6: un'unica pagina per tutte le impostazioni, con una scheda per argomento."""
    fz = funzioni_leggi_req(request)
    accese = sum(1 for v in fz.values() if v)
    schede = [("/funzioni", "Funzioni", f"Cosa usare di Tabularium: {accese} di {len(fz)} accese. Parti dall'essenziale "
               "e accendi il resto un passo alla volta.", "⚙")]
    if fz["avvisi"]:
        schede.append(("/avvisi", "Telefono e avvisi", "Notifiche sul telefono e riepilogo mensile per e-mail.", "🔔"))
    if fz["arrivo_cartella"] or fz["arrivo_email"]:
        schede.append(("/arrivo", "Documenti in arrivo", "La cartella «in-arrivo» e la casella e-mail da cui entrano i "
                       "documenti da soli.", "📥"))
    if fz["posta"]:
        schede.append(("/posta", "Posta in uscita", "Il server di posta per inviare i documenti per e-mail.", "✉"))
    schede += [("/famiglie", "Famiglie", "I tipi di documento e i campi di ciascuno (scadenza, numero, targa…).", "🗂"),
               ("/utenti", "Utenti", "Chi può entrare e cosa può fare: amministratore, redattore, lettore.", "👥"),
               ("/stato", "Stato del sistema", "Spazio su disco, salvataggi, lettura del testo, aggiornamenti.", "🩺")]
    return templates.TemplateResponse(request, "impostazioni.html", ctx(request, schede=schede, sel="imp"))


@app.get("/funzioni")
def funzioni(request: Request, msg: str = ""):
    with pool.connection() as c:
        scelte = funzioni_scelte(c)
        stato = funzioni_leggi(c)
    info = {k: (t, d) for k, t, d in FUNZIONI}
    nomi = {k: t for k, t, _ in FUNZIONI}
    gruppi = [{"id": g, "titolo": t, "testo": d, "voci": [
        {"k": k, "titolo": info[k][0], "testo": info[k][1], "scelta": scelte[k], "attiva": stato[k],
         "dove": FZ_DOVE.get(k, ""), "richiede": [nomi[x] for x in FZ_DIPENDE.get(k, [])],
         "richiede_k": FZ_DIPENDE.get(k, []),
         "ferma": scelte[k] and not stato[k]} for k in voci]} for g, t, d, voci in FZ_GRUPPI]
    livello = ""
    for lk, (_, _, insieme) in FZ_LIVELLI.items():
        if insieme is None and all(scelte.values()) or insieme is not None and {k for k, v in scelte.items() if v} == insieme:
            livello = lk
    # il prossimo passo: il primo gruppo con tutto spento, dopo quelli già usati
    prossimo = None
    for g in gruppi:
        if not any(v["scelta"] for v in g["voci"]):
            prossimo = g
            break
    return templates.TemplateResponse(request, "funzioni.html", ctx(
        request, gruppi=gruppi, livelli=FZ_LIVELLI, livello=livello, prossimo=prossimo, msg=msg, sel="fz"))


@app.post("/funzioni")
async def funzioni_salva(request: Request):
    form = await request.form()
    azione = str(form.get("azione", ""))
    tutte = azione == "tutte"
    livello = FZ_LIVELLI.get(azione[8:]) if azione.startswith("livello:") else None
    with pool.connection() as c:
        prima = funzioni_leggi(c)
        for k, _, _ in FUNZIONI:
            if livello:
                acceso = livello[2] is None or k in livello[2]
            else:
                acceso = bool(tutte or form.get(k))
            imp_scrivi(c, **{"fz_" + k: "1" if acceso else "0"})
        acc = funzioni_leggi(c)
        # v3.4.7: nulla si perde spegnendo «Bollette»; riaccendendola, quelle arrivate nel frattempo vengono controllate
        if prima["bollette"] and not acc["bollette"]:
            imp_scrivi(c, bollette_spente=datetime.now().isoformat(timespec="seconds"))
        n_ripresi = 0
        if acc["bollette"] and not prima["bollette"]:
            for r in c.execute("""SELECT id FROM documents WHERE deleted_at IS NULL AND pay_auto AND bill_state=''
                                  AND (amount IS NOT NULL OR pay_due IS NOT NULL)""").fetchall():
                controlla_bolletta(c, r["id"])
                n_ripresi += 1
        imp_scrivi(c, arrivo_on="1" if acc["arrivo_cartella"] else "0")
        if not acc["arrivo_email"]:
            imp_scrivi(c, imap_on="0")
        if not acc["avvisi"]:
            imp_scrivi(c, ntfy_on="0", riepilogo_on="0")
    msg = (f"Livello «{livello[0]}» applicato." if livello else "Funzioni aggiornate.") + ((" Controllata 1 bolletta arrivata" if n_ripresi == 1 else
                                     f" Controllate {n_ripresi} bollette arrivate") + " mentre la funzione era spenta."
                                    if n_ripresi else "")
    return RedirectResponse("/funzioni?" + urlencode({"msg": msg}), status_code=303)


# ---------------------------------------------------------------- v3.3.2: bollette da verificare
@app.get("/bollette")
def bollette(request: Request, msg: str = ""):
    with pool.connection() as c:
        righe = c.execute(
            """SELECT d.*, o.title AS dup_title, o.issue_date AS dup_issue, o.amount AS dup_amount
               FROM documents d LEFT JOIN documents o ON o.id=d.dup_of
               WHERE d.deleted_at IS NULL AND d.bill_state IN ('verifica','doppione')
               ORDER BY d.bill_state DESC, d.id""").fetchall()
        ricette = c.execute("SELECT supplier, confirmed_at, fields FROM supplier_recipes ORDER BY lower(supplier)").fetchall()
        scelte = scelte_collegamenti(c, funzioni_leggi(c))
    for r in righe:
        testo = r["ocr_text"] or ""
        r["date_testo"] = sorted({d.isoformat() for _, d in _date_nel_testo(testo)})[:40]
        r["soldi_testo"] = sorted({m.group(1) for m in _SOLDI_RE.finditer(testo)}, key=len)[:40]
    return templates.TemplateResponse(request, "bollette.html", ctx(
        request, righe=righe, ricette=ricette, campi=CAMPI_BOLLETTA, msg=msg, sel="b", fornitori=FORNITORI, **scelte))


def _valori_bolletta(form) -> dict:
    v = {}
    for campo, (_, tipo) in CAMPI_BOLLETTA.items():
        grezzo = str(form.get(campo, "")).strip()
        if not grezzo:
            v[campo] = None
        elif tipo == "data":
            v[campo] = parse_data(grezzo)
        elif tipo == "soldi":
            v[campo] = _euro(grezzo.replace("€", "").strip())
        elif tipo == "codice":
            v[campo] = grezzo.upper()[:40]
        else:
            v[campo] = grezzo[:200]
    return v


@app.post("/bollette/{doc_id}")
async def bolletta_decidi(request: Request, doc_id: int):
    form = await request.form()
    azione = str(form.get("azione", ""))
    with pool.connection() as c:
        d = c.execute("SELECT * FROM documents WHERE id=%s", (doc_id,)).fetchone()
        if not d:
            return RedirectResponse("/bollette", status_code=303)
        if azione == "conferma":
            v = _valori_bolletta(form)
            c.execute("""UPDATE documents SET supplier=%s, invoice_no=%s, customer_code=%s, issue_date=%s,
                                supply_addr=%s, pod=%s, pdr=%s, amount=%s, pay_due=%s, autopay=%s,
                                pay_auto=FALSE, bill_state='ok', bill_note='', dup_of=NULL WHERE id=%s""",
                      (v["supplier"], v["invoice_no"], v["customer_code"], v["issue_date"], v["supply_addr"],
                       v["pod"], v["pdr"], v["amount"], v["pay_due"], _autopay_dal_form(c, form, doc_id, funzioni_leggi(c)), doc_id))
            collegamenti_dal_form(c, form, doc_id, funzioni_leggi(c))
            imparati = 0
            if v["supplier"]:
                testo = d["ocr_text"] or ""
                vecchia = c.execute("SELECT fields FROM supplier_recipes WHERE lower(supplier)=lower(%s)",
                                    (v["supplier"],)).fetchone()
                ricetta = dict(vecchia["fields"]) if vecchia else {}
                for campo, valore in v.items():
                    if campo == "supplier" or valore in (None, ""):
                        continue
                    etichetta = impara_etichetta(testo, valore)
                    if etichetta:
                        prova = _dopo(testo, etichetta_re(etichetta), CAMPI_BOLLETTA[campo][1])
                        if prova == valore or (isinstance(valore, float) and prova is not None
                                               and abs(float(prova) - valore) < 0.005):
                            ricetta[campo] = etichetta
                            imparati += 1
                c.execute("""INSERT INTO supplier_recipes (supplier, fields) VALUES (%s,%s)
                             ON CONFLICT (supplier) DO UPDATE SET fields=EXCLUDED.fields, confirmed_at=now()""",
                          (v["supplier"], json.dumps(ricetta)))
            msg = "Bolletta confermata." + (f" Tabularium ha imparato dove trovare {imparati} dati di «{v['supplier']}»."
                                            if imparati else "")
            if not c.execute("SELECT family_id FROM documents WHERE id=%s", (doc_id,)).fetchone()["family_id"]:
                classifica_doc(c, doc_id)
            if v["supplier"]:
                n, ok = rileggi_fornitore(c, v["supplier"], doc_id)
                if n:
                    msg += f" Ha riletto {n} bollett{'a' if n == 1 else 'e'} già archiviat{'a' if n == 1 else 'e'}" + \
                        (f": {ok} ora {'è' if ok == 1 else 'sono'} a posto." if ok else ".")
        elif azione == "non_bolletta":
            c.execute("""UPDATE documents SET bill_state='no', bill_note='', pay_due=NULL, amount=NULL,
                                pay_auto=FALSE WHERE id=%s""", (doc_id,))
            msg = "Va bene: non è una bolletta."
        elif azione == "salta" and d["dup_of"]:
            c.execute("UPDATE documents SET deleted_at=now(), deleted_by=%s, bill_state='no' WHERE id=%s",
                      (request.state.utente["username"], doc_id))
            msg = "Doppione messo nel cestino: resta la bolletta che c'era già."
        elif azione == "sostituisci" and d["dup_of"]:
            o = c.execute("SELECT * FROM documents WHERE id=%s", (d["dup_of"],)).fetchone()
            c.execute("""UPDATE documents SET title=%s, family_id=%s, notes=%s, paid=%s, autopay=%s,
                                bill_state='ok', bill_note='', dup_of=NULL WHERE id=%s""",
                      (o["title"], o["family_id"], o["notes"], o["paid"], o["autopay"] or d["autopay"], doc_id))
            c.execute("""INSERT INTO doc_tags (doc_id, tag_id) SELECT %s, tag_id FROM doc_tags WHERE doc_id=%s
                         ON CONFLICT DO NOTHING""", (doc_id, o["id"]))
            for r in c.execute("SELECT a, b, note FROM links WHERE a=%s OR b=%s", (o["id"], o["id"])).fetchall():
                altro = r["b"] if r["a"] == o["id"] else r["a"]
                if altro != doc_id:
                    c.execute("INSERT INTO links (a, b, note) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                              (min(altro, doc_id), max(altro, doc_id), r["note"]))
            c.execute("UPDATE documents SET deleted_at=now(), deleted_by=%s, bill_state='no' WHERE id=%s",
                      (request.state.utente["username"], o["id"]))
            msg = "Sostituita: il file nuovo ha preso il posto del vecchio (che è nel cestino)."
        elif azione == "entrambe":
            c.execute("UPDATE documents SET dup_of=NULL WHERE id=%s", (doc_id,))
            controlla_bolletta(c, doc_id)
            c.execute("UPDATE documents SET bill_state = CASE WHEN bill_state='doppione' THEN 'verifica' ELSE bill_state END "
                      "WHERE id=%s", (doc_id,))
            msg = "Tenute tutte e due."
        else:
            msg = ""
    return RedirectResponse("/bollette?" + urlencode({"msg": msg}), status_code=303)


@app.get("/bollette/ricetta")
def ricetta_vedi(request: Request, f: str = "", msg: str = ""):
    """v3.4.5: cosa ha imparato Tabularium per un fornitore, con la prova sull'ultima bolletta."""
    with pool.connection() as c:
        ric = c.execute("SELECT supplier, fields, confirmed_at FROM supplier_recipes WHERE lower(supplier)=lower(%s)",
                        (f,)).fetchone()
        if not ric:
            return RedirectResponse("/bollette", status_code=303)
        ultima = c.execute("""SELECT id, title, ocr_text FROM documents WHERE deleted_at IS NULL
                              AND lower(supplier)=lower(%s) AND coalesce(ocr_text,'')<>''
                              ORDER BY coalesce(issue_date, created_at::date) DESC, id DESC LIMIT 1""",
                           (ric["supplier"],)).fetchone()
    testo = (ultima or {}).get("ocr_text") or ""
    righe = []
    for campo, (nome, tipo) in CAMPI_BOLLETTA.items():
        if campo == "supplier":
            continue
        e = (ric["fields"] or {}).get(campo, "")
        v = _dopo(testo, etichetta_re(e), tipo) if (e and testo) else None
        if isinstance(v, date):
            v = v.strftime("%d/%m/%Y")
        elif isinstance(v, float):
            v = f"{v:.2f} €".replace(".", ",")
        righe.append({"campo": campo, "nome": nome, "etichetta": e, "prova": v})
    return templates.TemplateResponse(request, "ricetta.html", ctx(
        request, ric=ric, righe=righe, ultima=ultima, testo=testo[:20000], msg=msg, sel="b"))


@app.post("/bollette/ricetta/salva")
async def ricetta_salva(request: Request):
    form = await request.form()
    forn = str(form.get("supplier", ""))
    with pool.connection() as c:
        ric = c.execute("SELECT supplier, fields FROM supplier_recipes WHERE lower(supplier)=lower(%s)",
                        (forn,)).fetchone()
        if not ric:
            return RedirectResponse("/bollette", status_code=303)
        nuova = {}
        for campo in CAMPI_BOLLETTA:
            if campo == "supplier":
                continue
            e = pulisci_etichetta(str(form.get("e_" + campo, "")))
            if e:
                nuova[campo] = e
        c.execute("UPDATE supplier_recipes SET fields=%s, confirmed_at=now() WHERE supplier=%s",
                  (json.dumps(nuova), ric["supplier"]))
        n, ok = rileggi_fornitore(c, ric["supplier"])
    msg = "Etichette salvate." + (f" Riletta{'' if n == 1 else 'e'} {n} bollett{'a' if n == 1 else 'e'} già archiviat{'a' if n == 1 else 'e'}"
                                  + (f", {ok} ora a posto." if ok else ".") if n else "")
    return RedirectResponse("/bollette/ricetta?" + urlencode({"f": ric["supplier"], "msg": msg}), status_code=303)


@app.post("/bollette/ricetta/elimina")
async def ricetta_elimina(request: Request):
    form = await request.form()
    with pool.connection() as c:
        c.execute("DELETE FROM supplier_recipes WHERE supplier=%s", (str(form.get("supplier", "")),))
    return RedirectResponse("/bollette?msg=Fornitore+dimenticato:+le+sue+prossime+bollette+torneranno+da+verificare",
                            status_code=303)


# ---------------------------------------------------------------- v3.4: più caselle e-mail, avvisi senza PDF
_AVVISO_RE = re.compile(r"bollett|fattur|emission|emess[ao]\s+(?:la|una)|nuova\s+fattura|documento\s+di\s+addebito", re.I)
_LINK_AREA_RE = re.compile(r"area\s*clienti|clienti\.|myaccount|login|accedi|areariservata|area-riservata|"
                           r"bollett|fattur|irenyou|myenel|mya2a|customer", re.I)


def _html_testo(html: str) -> tuple[str, list[tuple[str, str]]]:
    """Testo leggibile e link (testo, indirizzo) di un messaggio HTML."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parti, self.link, self._href, self._txt, self._salta = [], [], None, [], 0

        def handle_starttag(self, tag, attrs):
            if tag in ("style", "script", "head"):
                self._salta += 1
            if tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
                self.parti.append("\n")
            if tag == "a":
                self._href, self._txt = dict(attrs).get("href"), []

        def handle_endtag(self, tag):
            if tag in ("style", "script", "head") and self._salta:
                self._salta -= 1
            if tag == "a" and self._href:
                self.link.append((" ".join("".join(self._txt).split()), self._href))
                self._href = None

        def handle_data(self, d):
            if not self._salta:
                self.parti.append(d)
                if self._href is not None:
                    self._txt.append(d)
    p_ = P()
    try:
        p_.feed(html)
    except Exception:
        pass
    testo = re.sub(r"[ \t\r\f\v]+", " ", "".join(p_.parti))
    testo = re.sub(r"\n\s*\n+", "\n\n", testo).strip()
    return testo, p_.link


def _corpo_messaggio(msg) -> tuple[str, list[tuple[str, str]]]:
    testo, link = "", []
    for pt in msg.walk():
        if pt.get_filename():
            continue
        tipo = pt.get_content_type()
        if tipo not in ("text/plain", "text/html"):
            continue
        try:
            dati = pt.get_payload(decode=True) or b""
            t = dati.decode(pt.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            continue
        if tipo == "text/html":
            t2, l2 = _html_testo(t)
            if len(t2) > len(testo):
                testo, link = t2, l2
        elif not testo:
            testo = t.strip()
            link = [("", u) for u in re.findall(r"https?://\S+", t)]
    return testo, link


def _pdf_da_messaggio(mittente: str, oggetto: str, quando: str, testo: str, link: str) -> bytes:
    """Una copia del messaggio in PDF, da archiviare come documento."""
    font = next((f for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", r"C:\Windows\Fonts\arial.ttf")
                 if Path(f).exists()), None)
    righe = [f"Da: {mittente}", f"Oggetto: {oggetto}", f"Data: {quando}", ""]
    if link:
        righe += [f"Area clienti: {link}", ""]
    righe += testo.split("\n")
    doc = fitz.open()
    import textwrap
    a_capo = []
    for r in righe:
        a_capo += textwrap.wrap(r, 95) or [""]
    for i in range(0, max(len(a_capo), 1), 58):
        pagina = doc.new_page(width=595, height=842)
        corpo = "\n".join(a_capo[i:i + 58])
        if font:
            pagina.insert_textbox(fitz.Rect(48, 48, 547, 800), corpo, fontsize=10, fontname="F0", fontfile=font)
        else:
            pagina.insert_textbox(fitz.Rect(48, 48, 547, 800),
                                  corpo.encode("latin-1", "replace").decode("latin-1"), fontsize=10)
    dati = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return dati


def crea_avviso_bolletta(msg, mittente: str, oggetto: str, casella: str = "") -> int:
    """Messaggio senza allegati che annuncia una bolletta: lo archivia come documento «da scaricare»."""
    testo, link = _corpo_messaggio(msg)
    if not (_AVVISO_RE.search(oggetto or "") or _AVVISO_RE.search(testo[:3000])):
        return 0
    msgid = msg.get("Message-ID", "").strip()
    if msgid:
        with pool.connection() as c:
            if c.execute("SELECT 1 FROM documents WHERE extra->>'msgid'=%s", (msgid,)).fetchone():
                return 0  # avviso già archiviato (per esempio con «Recupera»)
    area = next((u for t, u in link if u.startswith("http") and (_LINK_AREA_RE.search(t) or _LINK_AREA_RE.search(u))),
                "")
    from email.utils import parsedate_to_datetime
    try:
        quando = parsedate_to_datetime(msg.get("Date")).astimezone().strftime("%d/%m/%Y %H:%M")
    except Exception:
        quando = datetime.now().strftime("%d/%m/%Y %H:%M")
    forn = _fornitore(testo, mittente)
    titolo = f"Avviso bolletta {forn or ''} - {oggetto}".replace("  ", " ")[:200]
    dati = _pdf_da_messaggio(mittente, oggetto, quando, testo, area)
    nome = nome_sicuro(f"avviso {forn or 'bolletta'} {quando[:10].replace('/', '-')}") + ".pdf"
    i, nuovo = salva_file(dati, nome, titolo=titolo)
    if not nuovo:
        return 0
    with pool.connection() as c:
        c.execute("""UPDATE documents SET bill_state='no', supplier=%s,
                            extra = extra || %s::jsonb WHERE id=%s""",
                  (forn, json.dumps({"da_scaricare": "1", "link_area": area, "mittente": mittente,
                                     "casella": casella, "avviso_del": quando, "msgid": msgid}), i))
        _registra(c, "e-mail", f"{oggetto} (da {mittente})", i, True,
                  "Bolletta senza PDF allegato: archiviato l'avviso, da scaricare dall'area clienti.")
        imp = imp_leggi(c)
    if imp.get("ntfy_on") == "1":
        try:
            ntfy_invia(imp, f"Bolletta {forn or ''} da scaricare".replace("  ", " "),
                       "È arrivato l'avviso senza PDF: scaricala dall'area clienti e caricala in Tabularium.",
                       f"{imp['ntfy_url'].rstrip('/')}/doc/{i}")
        except Exception:
            pass
    return 1


def caselle_migra(c) -> None:
    """Una volta: la casella unica della 3.3 diventa la prima della lista (3.4)."""
    imp = imp_leggi(c)
    if imp.get("caselle_migrate"):
        return
    if imp.get("imap_host") and imp.get("imap_user"):
        c.execute("""INSERT INTO mailboxes (name, host, port, sec, username, password, folder, senders, mark_read, active,
                                            last_check, last_result)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                  (imp.get("imap_user"), imp["imap_host"], int(imp.get("imap_port") or 993), imp.get("imap_sec") or "ssl",
                   imp["imap_user"], imp.get("imap_pass", ""), imp.get("imap_cartella") or "INBOX",
                   imp.get("imap_da", ""), imp.get("imap_letti", "1") == "1", imp.get("imap_on") == "1",
                   imp.get("imap_ultimo", ""), imp.get("imap_esito", "")))
    imp_scrivi(c, caselle_migrate="1")


def cfg_casella(r, avvisi: bool) -> dict:
    return {"imap_host": r["host"], "imap_port": str(r["port"]), "imap_sec": r["sec"], "imap_user": r["username"],
            "imap_pass": r["password"], "imap_cartella": r["folder"], "imap_da": r["senders"], "imap_casa": r.get("family", ""),
            "imap_letti": "1" if r["mark_read"] else "0", "nome": r["name"] or r["username"],
            "avvisi_senza_pdf": avvisi}


def controlla_caselle(forza_id: int | None = None) -> None:
    with pool.connection() as c:
        fz = funzioni_leggi(c)
        righe = c.execute("SELECT * FROM mailboxes WHERE active OR id=%s ORDER BY id", (forza_id or 0,)).fetchall()
    for r in righe:
        try:
            esito = controlla_casella(cfg_casella(r, fz["bollette"]))
        except Exception as e:
            esito = f"ERRORE: {type(e).__name__}: {str(e)[:200]}"
        with pool.connection() as c:
            c.execute("UPDATE mailboxes SET last_check=%s, last_result=%s WHERE id=%s",
                      (datetime.now().strftime("%d/%m/%Y %H:%M"), esito, r["id"]))


@app.post("/arrivo/casella")
async def casella_salva(request: Request):
    form = await request.form()
    azione = str(form.get("azione", "salva"))
    cid = str(form.get("id", ""))
    with pool.connection() as c:
        vecchia = c.execute("SELECT * FROM mailboxes WHERE id=%s", (int(cid),)).fetchone() if cid.isdigit() else None
        if azione == "elimina" and vecchia:
            c.execute("DELETE FROM mailboxes WHERE id=%s", (vecchia["id"],))
            return RedirectResponse("/arrivo?" + urlencode({"msg": "Casella tolta da Tabularium."}) + "#caselle",
                                    status_code=303)
        utente = str(form.get("username", "")).strip()
        host = str(form.get("host", "")).strip()
        if not host and utente.lower().endswith(("@gmail.com", "@googlemail.com")):
            host = "imap.gmail.com"
        porta = str(form.get("port", "993")).strip()
        sec = str(form.get("sec", "ssl"))
        pw = str(form.get("password", ""))
        valori = (str(form.get("name", "")).strip()[:80] or utente, host, int(porta) if porta.isdigit() else 993,
                  sec if sec in ("ssl", "starttls", "none") else "ssl", utente,
                  cifra(pw) if pw else (vecchia["password"] if vecchia else ""),
                  str(form.get("folder", "INBOX")).strip() or "INBOX", str(form.get("senders", "")).strip()[:1000],
                  form.get("mark_read") is not None, form.get("active") is not None,
                  str(form.get("family", "")).strip()[:1000])
        if not utente or not host:
            return RedirectResponse("/arrivo?" + urlencode({"msg": "Scrivi almeno l'indirizzo e-mail (e il server, se non è Gmail)."})
                                    + "#caselle", status_code=303)
        if vecchia:
            c.execute("""UPDATE mailboxes SET name=%s, host=%s, port=%s, sec=%s, username=%s, password=%s, folder=%s,
                                senders=%s, mark_read=%s, active=%s, family=%s WHERE id=%s""", valori + (vecchia["id"],))
            cid = vecchia["id"]
        else:
            cid = c.execute("""INSERT INTO mailboxes (name, host, port, sec, username, password, folder, senders,
                                                      mark_read, active, family) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                               RETURNING id""", valori).fetchone()["id"]
        r = c.execute("SELECT * FROM mailboxes WHERE id=%s", (cid,)).fetchone()
        fz = funzioni_leggi(c)
    msg = f"Casella «{r['name']}» salvata."
    if azione in ("prova", "ora", "recupera"):
        try:
            msg = controlla_casella(cfg_casella(r, fz["bollette"]), prova=(azione == "prova"),
                                    giorni=30 if azione == "recupera" else 0)
        except Exception as e:
            msg = f"Collegamento non riuscito: {type(e).__name__}: {str(e)[:150]}"
        if azione in ("ora", "recupera"):
            with pool.connection() as c:
                c.execute("UPDATE mailboxes SET last_check=%s, last_result=%s WHERE id=%s",
                          (datetime.now().strftime("%d/%m/%Y %H:%M"), msg, cid))
    return RedirectResponse("/arrivo?" + urlencode({"msg": f"{r['name']}: {msg}"}) + f"#casella-{cid}", status_code=303)


@app.post("/doc/{doc_id}/avviso")
async def avviso_fatto(request: Request, doc_id: int):
    """Avviso di bolletta senza PDF: segnato come sistemato (o ignorato)."""
    with pool.connection() as c:
        c.execute("""UPDATE documents SET extra = extra - 'da_scaricare' WHERE id=%s""", (doc_id,))
    form = await request.form()
    torna = str(form.get("torna", "")) or f"/doc/{doc_id}"
    return RedirectResponse((torna if torna.startswith("/") else "/") , status_code=303)


# ---------------------------------------------------------------- v3.2: calendario per il telefono
def _ics_testo(t: str) -> str:
    return t.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _ics_righe(righe: list[str]) -> str:
    """Spezza le righe lunghe come vuole lo standard (75 byte) e usa CRLF."""
    out = []
    for r in righe:
        b = r.encode("utf-8")
        while len(b) > 74:
            taglio = 74
            while (b[taglio] & 0xC0) == 0x80:
                taglio -= 1
            out.append(b[:taglio].decode("utf-8"))
            b = b" " + b[taglio:]
        out.append(b.decode("utf-8"))
    return "\r\n".join(out) + "\r\n"


@app.get("/calendario/{token}.ics")
def calendario(token: str, request: Request, download: int = 0):
    with pool.connection() as c:
        if not funzione_attiva(c, "calendario") or not secrets.compare_digest(token, token_calendario(c)):
            return Response("Link del calendario non valido o cambiato.", status_code=404, media_type="text/plain")
        docs = c.execute("""SELECT id, title, expiry, remind_days FROM documents
                            WHERE deleted_at IS NULL AND expiry IS NOT NULL AND NOT expiry_off""").fetchall()
        ric = c.execute("SELECT * FROM recurring").fetchall()
        pag = c.execute("""SELECT id, title, pay_due, amount, autopay FROM documents WHERE deleted_at IS NULL
                           AND NOT paid AND pay_due IS NOT NULL
                           AND bill_state NOT IN ('verifica','doppione','no')""").fetchall() if funzione_attiva(c, "bollette") else []
        fzc = funzioni_leggi(c)
        add_cal = addebiti_previsti(c, date.today() - timedelta(days=60), date.today() + timedelta(days=400), fzc) \
            if pag or fzc["uscite"] or fzc["spese_carta"] else []
        if not fzc["ricorrenti"]:
            ric = []
        elif not fzc["manutenzioni"]:
            ric = [x for x in ric if x["kind"] != "manut"]
        ric = [x for x in ric if not x["closed"]]
        dis = c.execute("""SELECT id, title, expiry, notice_days FROM documents WHERE deleted_at IS NULL
                           AND notice_days IS NOT NULL AND expiry IS NOT NULL AND NOT expiry_off""").fetchall()
        gar = c.execute("""SELECT id, title, warranty_until, warranty_item FROM documents WHERE deleted_at IS NULL
                           AND warranty_until >= CURRENT_DATE - 60""").fetchall() if fzc["garanzie"] else []
    base = indirizzo_pubblico(request)
    adesso = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    r = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Tabularium//Scadenze//IT", "CALSCALE:GREGORIAN",
         "METHOD:PUBLISH", "X-WR-CALNAME:Tabularium - Scadenze", "X-WR-TIMEZONE:Europe/Rome",
         "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"]

    def evento(uid, giorno, titolo, desc, link, avviso, regola=""):
        r.extend(["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{adesso}",
                  f"DTSTART;VALUE=DATE:{giorno:%Y%m%d}",
                  f"DTEND;VALUE=DATE:{giorno + timedelta(days=1):%Y%m%d}",
                  f"SUMMARY:{_ics_testo(titolo)}", f"DESCRIPTION:{_ics_testo(desc)}", f"URL:{link}",
                  "TRANSP:TRANSPARENT"])
        if regola:
            r.append(regola)
        r.extend(["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_testo(titolo)}",
                  f"TRIGGER:-P{avviso}DT15H", "END:VALARM", "END:VEVENT"])

    for d in docs:
        evento(f"doc-{d['id']}-{d['expiry']:%Y%m%d}@tabularium", d["expiry"], "Scade: " + d["title"],
               "Documento in Tabularium", f"{base}/doc/{d['id']}", min(d["remind_days"], 30))
    for x in ric:
        regola = f"RRULE:FREQ=MONTHLY;INTERVAL={x['months']}" if x["months"] else ""
        evento(f"ric-{x['id']}@tabularium", x["next_date"], x["title"],
               (x["notes"] or "Scadenza ricorrente") + " - quando l'hai fatta, segnala in Tabularium.",
               f"{base}/{'manutenzioni' if x['kind'] == 'manut' else 'scadenze'}", min(x["remind_days"] or 1, 30), regola)
    for x in dis:
        entro = x["expiry"] - timedelta(days=x["notice_days"])
        evento(f"dis-{x['id']}-{entro:%Y%m%d}@tabularium", entro, "Ultimo giorno per disdire: " + x["title"],
               f"Scade il {x['expiry']:%d/%m/%Y}: se non vuoi rinnovare, la disdetta va mandata entro oggi.",
               f"{base}/doc/{x['id']}", 15)
    for x in gar:
        evento(f"gar-{x['id']}-{x['warranty_until']:%Y%m%d}@tabularium", x["warranty_until"],
               "Fine garanzia: " + (x["warranty_item"] or x["title"]),
               "Ultimo giorno della garanzia: se qualcosa non funziona, va segnalato entro oggi.",
               f"{base}/doc/{x['id']}", 30)
    for x in add_cal:
        soldi = f" ({x['amount']:.2f} €)".replace(".", ",") if x["amount"] is not None else ""
        dove = "" if x["conto"] == "Conto non indicato" else f" da {x['conto']}"
        cosa = "Addebito" if x["tipo"] == "bolletta" else "Uscita"
        evento(f"pag-{x['chiave']}-{x['uscita']:%Y%m%d}@tabularium", x["uscita"], f"{cosa}{dove}: {x['title']}{soldi}",
               "Escono soldi dal conto: controlla di averli (o fai un giroconto).",
               base + x["link"], 3)
    for x in pag:
        soldi = f" ({x['amount']:.2f} €)".replace(".", ",") if x["amount"] is not None else ""
        if x["autopay"]:
            continue
        evento(f"pag-{x['id']}-{x['pay_due']:%Y%m%d}@tabularium", x["pay_due"], f"Da pagare: {x['title']}{soldi}",
               "Bolletta o fattura in Tabularium - quando l'hai pagata premi «Pagata».", f"{base}/doc/{x['id']}", 3)
    r.append("END:VCALENDAR")
    intest = {"Cache-Control": "no-cache"}
    if download:
        intest["Content-Disposition"] = 'attachment; filename="Tabularium-scadenze.ics"'
    return Response(_ics_righe(r), media_type="text/calendar; charset=utf-8", headers=intest)


@app.post("/calendario/rigenera")
def calendario_rigenera():
    with pool.connection() as c:
        imp_scrivi(c, cal_token=secrets.token_hex(16))
    return RedirectResponse("/scadenze?" + urlencode(
        {"msg": "Nuovo link del calendario creato: quello vecchio non funziona più. Aggiungi di nuovo il calendario sui telefoni."})
        + "#calendario", status_code=303)


# ---------------------------------------------------------------- v3.2: stato del sistema
BACKUP_PATH = Path(os.environ.get("TAB_BACKUP_PATH") or (ARCHIVIO.parent / "backup"))
_STATO_CACHE: dict = {"t": 0.0, "v": None}


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB".replace(".", ",")


def stato_sistema() -> list[dict]:
    """Controlli della pagina «Stato del sistema». livello: ok, attenzione, errore, info."""
    out = []
    def voce(livello, titolo, testo, aiuto=""):
        out.append({"livello": livello, "titolo": titolo, "testo": testo, "aiuto": aiuto})
    # spazio
    try:
        du = shutil.disk_usage(ARCHIVIO)
        lib = du.free / du.total
        liv = "errore" if lib < 0.05 or du.free < 2 * 1024 ** 3 else "attenzione" if lib < 0.15 else "ok"
        voce(liv, "Spazio per i documenti",
             f"Liberi {_gb(du.free)} su {_gb(du.total)} ({lib:.0%}).",
             "" if liv == "ok" else "Lo spazio sta finendo: svuota il cestino, elimina le versioni vecchie "
             "o aggiungi spazio al disco dei dati.")
    except Exception as e:
        voce("errore", "Spazio per i documenti", f"Non riesco a leggere la cartella dei documenti: {e}")
    # archivio
    try:
        with pool.connection() as c:
            n = c.execute("""SELECT count(*) AS n, coalesce(sum(size),0) AS b,
                                    count(*) FILTER (WHERE ocr_state IN ('todo','work')) AS da_leggere,
                                    count(*) FILTER (WHERE ocr_state='fail') AS falliti
                             FROM documents WHERE deleted_at IS NULL""").fetchone()
            imp = imp_leggi(c)
            posta_ok = posta_pronta(posta_leggi(c))
        voce("info", "Archivio", f"{n['n']} {'documento' if n['n'] == 1 else 'documenti'}, "
             + f"{n['b'] / 1024 ** 2:.1f}".replace(".", ",") + " MB.")
        if n["da_leggere"]:
            voce("info", "Lettura del testo", f"{n['da_leggere']} documenti in attesa di essere letti: "
                 "ci pensa Tabularium da solo, un documento alla volta.")
        if n["falliti"]:
            voce("attenzione", "Lettura del testo", f"{n['falliti']} documenti non sono stati letti.",
                 "Cercali nell'archivio e usa «Rileggi il testo», oppure caricali di nuovo con una foto più nitida.")
        voce("ok" if imp.get("ntfy_on") == "1" else "attenzione", "Avvisi sul telefono",
             "Attivi." if imp.get("ntfy_on") == "1" else "Spenti: non riceverai gli avvisi delle scadenze.",
             "" if imp.get("ntfy_on") == "1" else "Attivali nella pagina «Avvisi sul telefono».")
        voce("ok" if posta_ok else "info", "Posta in uscita",
             "Configurata." if posta_ok else "Non configurata: servirebbe per il riepilogo mensile e per inviare documenti.")
    except Exception as e:
        voce("errore", "Database", f"Il database non risponde: {e}")
    # backup
    copie = sorted(list(BACKUP_PATH.glob("db/tabularium_*")), key=lambda p: p.stat().st_mtime) \
        if BACKUP_PATH.exists() else []
    if not BACKUP_PATH.exists():
        voce("attenzione", "Backup", "Non vedo la cartella dei backup da qui.",
             "Su Linux serve il file docker-compose.yml della versione 3.2 (aggiorna tutti i file, non solo app).")
    elif not copie:
        voce("errore", "Backup", "Non c'è ancora nessun backup.",
             "Il backup parte da solo ogni giorno. Per farne uno subito: BACKUP.BAT su Windows, "
             "sudo ./backup.sh su Linux.")
    else:
        ultimo = datetime.fromtimestamp(copie[-1].stat().st_mtime)
        ore = (datetime.now() - ultimo).total_seconds() / 3600
        liv = "ok" if ore < 50 else "errore"
        voce(liv, "Backup", f"Ultimo backup il {ultimo:%d/%m/%Y alle %H:%M}; copie conservate: {len(copie)}.",
             "" if liv == "ok" else "Il backup di ogni giorno non sta funzionando: controlla che il computer "
             "resti acceso e guarda il registro del backup.")
    for registro in (BACKUP_PATH / "backup.log", ARCHIVIO.parent.parent / "log" / "backup.log"):
        try:
            if registro.exists():
                riga = [x for x in registro.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()][-1:]
                if riga and "ERRORE" in riga[0].upper():
                    voce("errore", "Ultimo backup non riuscito", riga[0][-200:],
                         "Prova a lanciare il backup a mano e leggi il messaggio di errore.")
                break
        except Exception:
            pass
    # computer Linux (file scritto ogni notte da backup.sh)
    host = BACKUP_PATH / "stato-host.json"
    if PIATTAFORMA == "Linux":
        try:
            h = json.loads(host.read_text(encoding="utf-8"))
            quando = datetime.fromisoformat(h["quando"])
            if not h.get("dati_montato", True):
                voce("errore", "Disco dei dati", "Il disco dei dati non risulta agganciato a /dati.",
                     "Non caricare documenti. Sulla macchina Linux scrivi: findmnt /dati e lsblk, poi sudo mount -a.")
            elif h.get("disco"):
                voce("ok", "Disco dei dati", f"/dati è sul disco {h['disco']}.")
            agg, sic = int(h.get("aggiornamenti", 0)), int(h.get("sicurezza", 0))
            if agg:
                voce("attenzione" if sic or agg >= 20 else "info", "Aggiornamenti di Ubuntu",
                     f"{agg} aggiornamenti in attesa" + (f", di cui {sic} di sicurezza." if sic else "."),
                     "Fai uno snapshot della macchina virtuale, poi: sudo apt update && sudo apt upgrade -y")
            else:
                voce("ok", "Aggiornamenti di Ubuntu", "Il sistema è aggiornato.")
            if h.get("riavvio"):
                voce("attenzione", "Riavvio richiesto", "Ubuntu chiede un riavvio per finire gli aggiornamenti.",
                     "Quando non usa nessuno Tabularium: sudo reboot")
            if (datetime.now() - quando).days >= 3:
                voce("attenzione", "Controllo del computer", f"Ultimo controllo il {quando:%d/%m/%Y}.",
                     "Il controllo avviene insieme al backup notturno: verifica che il backup funzioni.")
        except FileNotFoundError:
            voce("info", "Controllo del computer", "Il primo controllo di dischi e aggiornamenti arriva con il backup "
                 "di stanotte.", "Per averlo subito, sulla macchina Linux: cd ~/tabularium && sudo ./backup.sh")
        except Exception:
            pass
    return out


def stato_in_breve() -> str:
    """'errore', 'attenzione' o 'ok' (con 10 minuti di memoria, per non rallentare le pagine)."""
    if time.time() - _STATO_CACHE["t"] > 600 or _STATO_CACHE["v"] is None:
        try:
            livelli = {v["livello"] for v in stato_sistema()}
            _STATO_CACHE["v"] = "errore" if "errore" in livelli else "attenzione" if "attenzione" in livelli else "ok"
        except Exception:
            _STATO_CACHE["v"] = "ok"
        _STATO_CACHE["t"] = time.time()
    return _STATO_CACHE["v"]


def avviso_stato(imp: dict) -> None:
    """Una volta al giorno: se qualcosa non va, avvisa sul telefono."""
    if imp.get("ntfy_on") != "1" or imp.get("stato_avviso") == f"{date.today()}":
        return
    errori = [v for v in stato_sistema() if v["livello"] == "errore"]
    with pool.connection() as c:
        imp_scrivi(c, stato_avviso=f"{date.today()}")
    if errori:
        try:
            ntfy_invia(imp, "Tabularium: qualcosa non va",
                       "; ".join(f"{v['titolo']}: {v['testo']}" for v in errori)[:900],
                       f"{imp['ntfy_url'].rstrip('/')}/stato", urgente=True)
        except Exception:
            pass


@app.get("/stato")
def stato(request: Request):
    _STATO_CACHE["t"] = 0
    voci = stato_sistema()
    _STATO_CACHE.update(t=time.time(), v="errore" if any(v["livello"] == "errore" for v in voci) else "ok")
    return templates.TemplateResponse(request, "stato.html", ctx(request, voci=voci, sel="st"))


# ---------------------------------------------------------------- avvisi
def indirizzo_pubblico(request: Request | None = None) -> str:
    """Indirizzo da usare dal telefono: PUBLIC_URL se impostato, altrimenti quello con cui si è aperta
    la pagina (se non è il computer stesso), altrimenti l'IP del PC nella rete di casa (Windows)."""
    if os.environ.get("PUBLIC_URL"):
        return os.environ["PUBLIC_URL"].rstrip("/")
    if request is not None:
        host = request.url.hostname or ""
        if host and host not in ("localhost", "127.0.0.1", "::1"):
            return str(request.base_url).rstrip("/")
    return f"http://{_ip_locale()}:{os.environ.get('TAB_PORT', '8080')}"


def _ip_locale() -> str:
    """Indirizzo del PC nella rete di casa (quello da usare dal telefono)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except Exception:
        return "127.0.0.1"


@app.get("/telefono")
def telefono(request: Request):
    ind = indirizzo_pubblico(request)
    qr = ""
    try:
        import segno
        buf = io.BytesIO()
        segno.make(ind, error="m").save(buf, kind="svg", scale=6, border=2,
                                        xmldecl=False, svgns=True, nl=False)
        qr = buf.getvalue().decode()
    except Exception:
        pass
    return templates.TemplateResponse(request, "telefono.html", ctx(
        request, indirizzo=ind, qr=qr, sel="t"))


@app.get("/avvisi")
def avvisi(request: Request, msg: str = ""):
    with pool.connection() as c:
        imp = imp_leggi(c)
    link = "ntfy://" + imp["ntfy_server"].split("://", 1)[-1].rstrip("/") + "/" + imp["ntfy_topic"] + "?subscribe"
    qr = ""
    try:
        import segno
        buf = io.BytesIO()
        segno.make(imp["ntfy_topic"] if False else link, error="m").save(
            buf, kind="svg", scale=5, border=2, xmldecl=False, svgns=True, nl=False)
        qr = buf.getvalue().decode()
    except Exception:
        pass
    return templates.TemplateResponse(request, "avvisi.html", ctx(
        request, imp=imp, qr=qr, link=link, msg=msg, sel="a"))


@app.post("/avvisi")
async def avvisi_salva(request: Request):
    form = await request.form()
    azione = form.get("azione", "salva")
    with pool.connection() as c:
        imp = imp_leggi(c)
        if azione == "nuovo":
            imp_scrivi(c, ntfy_topic="tabularium-" + secrets.token_hex(8))
            return RedirectResponse("/avvisi?msg=Nuovo nome creato: sul telefono devi iscriverti di nuovo.", 303)
        ora = str(min(23, max(0, int(form.get("ora") or 8)))) if str(form.get("ora", "8")).isdigit() else "8"
        if azione in ("riepilogo", "riepilogo_prova"):
            imp_scrivi(c, riepilogo_on="1" if form.get("riepilogo_on") else "0",
                       riepilogo_a=str(form.get("riepilogo_a", "")).strip()[:500])
            if azione == "riepilogo":
                return RedirectResponse("/avvisi?msg=salvato", 303)
        if azione == "riepilogo_prova":
            try:
                esito = manda_riepilogo(forza=True)
            except Exception as e:
                esito = f"Invio non riuscito ({type(e).__name__}): controlla «Posta in uscita»."
            return RedirectResponse("/avvisi?msg=" + urllib.parse.quote(esito), 303)
        imp_scrivi(c, ntfy_on="1" if form.get("attivo") else "0", ntfy_hour=ora,
                   ntfy_url=(form.get("indirizzo") or imp["ntfy_url"]).strip(),
                   ntfy_server=(form.get("server") or imp["ntfy_server"]).strip())
        imp = imp_leggi(c)
    if azione == "prova":
        try:
            ntfy_invia(imp, "Prova di Tabularium", "Se vedi questo messaggio, gli avvisi funzionano.", imp["ntfy_url"])
            return RedirectResponse("/avvisi?msg=Messaggio di prova inviato: guarda il telefono.", 303)
        except Exception as e:
            return RedirectResponse(f"/avvisi?msg=Non sono riuscito a inviare il messaggio ({type(e).__name__}). "
                                    "Controlla che il server abbia internet.", 303)
    if azione == "ora":
        n = controlla_avvisi(imp)
        return RedirectResponse(f"/avvisi?msg=Controllo fatto: {n} avvisi inviati.", 303)
    return RedirectResponse("/avvisi?msg=salvato", 303)


# ---------------------------------------------------------------- v3.1: filigrana sulle copie
def con_filigrana(data: bytes, mime: str, testo: str) -> bytes:
    """Ritorna un PDF con la scritta in diagonale su ogni pagina, «stampata» dentro l'immagine
    (non si toglie modificando il PDF). Serve per le copie dei documenti da mandare ad altri."""
    if mime == "application/pdf":
        src = fitz.open(stream=data, filetype="pdf")
    else:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=92)
        img = fitz.open(stream=buf.getvalue(), filetype="jpg")
        src = fitz.open("pdf", img.convert_to_pdf())
    out = fitz.open()
    testo = testo.strip()[:80]
    for pag in src:
        r = pag.rect
        diag = (r.width ** 2 + r.height ** 2) ** 0.5
        size = max(10, min(40, diag / max(len(testo), 8) * 1.1))
        ang = -math.degrees(math.atan2(r.height, r.width))
        passo = size * 4.2
        y = -diag / 2
        while y < diag * 1.5:
            centro = fitz.Point(r.width / 2, y)
            lung = fitz.get_text_length(testo, fontname="helv", fontsize=size)
            for dx in (-lung * 1.6, 0, lung * 1.6):
                pt = fitz.Point(centro.x - lung / 2 + dx, centro.y)
                pag.insert_text(pt, testo, fontsize=size, fontname="helv", color=(0.55, 0.1, 0.1),
                                fill_opacity=0.28, morph=(centro, fitz.Matrix(ang)), overlay=True)
            y += passo
        pix = pag.get_pixmap(dpi=170)
        nuova = out.new_page(width=r.width, height=r.height)
        nuova.insert_image(nuova.rect, stream=pix.tobytes("jpeg", jpg_quality=88))
    dati = out.tobytes(garbage=3, deflate=True)
    out.close()
    src.close()
    return dati


@app.get("/doc/{doc_id}/filigrana")
def scarica_con_filigrana(doc_id: int, testo: str = ""):
    with pool.connection() as c:
        doc = carica_doc(c, doc_id)
    if not doc or not (doc["mime"] == "application/pdf" or doc["mime"].startswith("image/")):
        return Response(status_code=404)
    testo = testo.strip() or f"Copia - {date.today():%d/%m/%Y}"
    pdf = con_filigrana((ARCHIVIO / doc["path"]).read_bytes(), doc["mime"], testo)
    nome = nome_sicuro(doc["title"]) + " (copia).pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(nome)}"})


# ---------------------------------------------------------------- v3.1: rileggi tutti i documenti
@app.post("/manutenzione/rileggi")
def rileggi_tutti():
    with pool.connection() as c:
        n = c.execute("""UPDATE documents SET ocr_state='todo'
                         WHERE deleted_at IS NULL AND ocr_state <> 'work'
                               AND (mime = 'application/pdf' OR mime LIKE 'image/%%')""").rowcount
    cosa = "1 documento" if n == 1 else f"{n} documenti"
    return RedirectResponse(f"/utenti?msg=Rilettura avviata per {cosa}: ci vuole qualche minuto "
                            "per documento, intanto Tabularium si usa normalmente.", 303)


# ---------------------------------------------------------------- v3.1: riepilogo mensile per e-mail
def testo_riepilogo(c) -> tuple[str, int]:
    righe = c.execute(
        """SELECT id, title, expiry, (expiry - CURRENT_DATE) AS giorni FROM documents
           WHERE deleted_at IS NULL AND expiry IS NOT NULL AND NOT expiry_off
                 AND expiry <= CURRENT_DATE + 62 AND expiry >= CURRENT_DATE - 365
           ORDER BY expiry""").fetchall()
    imp = imp_leggi(c)
    base = imp["ntfy_url"].rstrip("/")
    ric = c.execute("""SELECT id, title, next_date, (next_date - CURRENT_DATE) AS giorni FROM recurring
                       WHERE NOT closed AND next_date <= CURRENT_DATE + 62 ORDER BY next_date""").fetchall()
    scaduti = [r for r in righe if r["giorni"] < 0]
    presto = [r for r in righe if r["giorni"] >= 0]
    parti = [f"Riepilogo delle scadenze di {date.today():%m/%Y}.", ""]
    if scaduti:
        parti.append("GIÀ SCADUTI")
        parti += [f"- {r['title']}: scaduto il {r['expiry']:%d/%m/%Y}  {base}/doc/{r['id']}" for r in scaduti]
        parti.append("")
    if presto:
        parti.append("IN SCADENZA NEI PROSSIMI 2 MESI")
        parti += [f"- {r['title']}: scade il {r['expiry']:%d/%m/%Y} (tra {r['giorni']} giorni)  {base}/doc/{r['id']}"
                  for r in presto]
        parti.append("")
    if not righe:
        parti += ["Nessun documento scaduto o in scadenza nei prossimi due mesi.", ""]
    tutte = c.execute("""SELECT id, title, pay_due, amount, autopay FROM documents
                       WHERE deleted_at IS NULL AND NOT paid AND pay_due IS NOT NULL
                             AND bill_state NOT IN ('verifica','doppione','no')
                             AND pay_due <= CURRENT_DATE + 62 ORDER BY pay_due""").fetchall() if funzione_attiva(c, "bollette") else []
    pag = [r for r in tutte if not r["autopay"]]
    fzr = funzioni_leggi(c)
    add = addebiti_previsti(c, date.today(), date.today() + timedelta(days=62), fzr) \
        if tutte or fzr["uscite"] or fzr["spese_carta"] else []
    if add:
        parti.append("SOLDI CHE ESCONO DAI CONTI (addebiti, uscite fisse, carte)")
        parti += [f"- {r['uscita']:%d/%m/%Y}" + ("" if r["conto"] == "Conto non indicato" else f" ({r['conto']})")
                  + f": {r['title']}" + (f", {r['amount']:.2f} €".replace(".", ",") if r["amount"] is not None else "")
                  + f"  {base}{r['link']}" for r in add]
        if fzr["conti"]:
            _, _, per_conto = raggruppa_uscite(add, 62)
            parti += ["  Totale nei prossimi 2 mesi: " + "; ".join(f"{n} {t:.2f} €".replace(".", ",") for n, t in per_conto)]
        parti.append("")
    if not fzr["ricorrenti"]:
        ric = []
    if pag:
        parti.append("BOLLETTE E FATTURE DA PAGARE")
        parti += [f"- {r['title']}" + (f", {r['amount']:.2f} €".replace(".", ",") if r["amount"] is not None else "")
                  + f": entro il {r['pay_due']:%d/%m/%Y}  {base}/doc/{r['id']}" for r in pag]
        parti.append("")
    if ric:
        parti.append("SCADENZE RICORRENTI (bollo, revisione, ISEE...)")
        parti += [f"- {r['title']}: " + (f"era il {r['next_date']:%d/%m/%Y}, da segnare come fatta"
                                         if r["giorni"] < 0 else f"il {r['next_date']:%d/%m/%Y} (tra {r['giorni']} giorni)")
                  for r in ric]
        parti.append("")
    parti.append(f"Tutte le scadenze: {base}/scadenze")
    return "\n".join(parti), len(righe) + len(ric) + len(pag)


def destinatari_riepilogo(c, imp: dict) -> list[str]:
    a, _ = indirizzi(imp.get("riepilogo_a", ""))
    if a:
        return a
    return [r["email"] for r in c.execute(
        "SELECT email FROM users WHERE active AND email <> '' ORDER BY id").fetchall()][:10]


def manda_riepilogo(forza: bool = False) -> str:
    """Manda il riepilogo mensile se è attivo e non è già partito questo mese. Ritorna un esito."""
    with pool.connection() as c:
        imp = imp_leggi(c)
        mese = f"{date.today():%Y-%m}"
        if not forza and (imp.get("riepilogo_on") != "1" or imp.get("riepilogo_ultimo") == mese):
            return ""
        cfg = posta_leggi(c)
        if not posta_pronta(cfg):
            return "La posta in uscita non è configurata."
        a = destinatari_riepilogo(c, imp)
        if not a:
            return "Nessun destinatario: scrivi un indirizzo o aggiungi l'e-mail agli utenti."
        testo, n = testo_riepilogo(c)
        invia_posta(cfg, a, f"Tabularium: riepilogo scadenze {date.today():%m/%Y}", testo, [], "")
        if not forza:
            imp_scrivi(c, riepilogo_ultimo=mese)
    return f"Riepilogo inviato a {', '.join(a)} ({n} documenti)."


# ---------------------------------------------------------------- v3.1: documenti di esempio
def _pdf_esempio(titolo: str, righe: list[str]) -> bytes:
    d = fitz.open()
    p = d.new_page(width=595, height=842)
    p.draw_rect(fitz.Rect(0, 0, 595, 70), color=None, fill=(0.12, 0.42, 0.4))
    p.insert_text((40, 45), titolo, fontsize=20, fontname="hebo", color=(1, 1, 1))
    y = 120
    for r in righe:
        p.insert_text((40, y), r, fontsize=12, fontname="helv")
        y += 22
    p.insert_text((40, 800), "DOCUMENTO DI ESEMPIO - NON VALIDO", fontsize=10, fontname="hebo", color=(0.6, 0.1, 0.1))
    dati = d.tobytes()
    d.close()
    return dati


def _font(nomi: tuple, size: int):
    """Un carattere disponibile su Linux (DejaVu) o Windows (Arial); altrimenti quello di Pillow."""
    for n in nomi:
        for base in ("", "/usr/share/fonts/truetype/dejavu/"):
            try:
                return ImageFont.truetype(base + n, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _carta_esempio(scad: date) -> bytes:
    im = Image.new("RGB", (856, 540), (214, 230, 238))
    dr = ImageDraw.Draw(im)
    dr.rectangle((0, 0, 856, 70), fill=(31, 92, 140))
    f1, f2, f3 = _font(("DejaVuSans-Bold.ttf", "arialbd.ttf"), 30), _font(("DejaVuSans.ttf", "arial.ttf"), 24), \
        _font(("DejaVuSansMono.ttf", "cour.ttf", "consola.ttf"), 26)
    dr.text((24, 18), "CARTA D'IDENTITÀ - ESEMPIO", font=f1, fill="white")
    dr.rounded_rectangle((30, 100, 250, 380), 10, fill=(170, 180, 186))
    dr.ellipse((95, 150, 185, 240), fill=(140, 150, 156))
    dr.rounded_rectangle((70, 250, 210, 370), 40, fill=(140, 150, 156))
    for i, (k, v) in enumerate([("COGNOME", "ROSSI"), ("NOME", "MARIO"), ("NATO IL", "01.01.1980"),
                                ("EMISSIONE", f"{scad.replace(year=scad.year - 10):%d.%m.%Y}"),
                                ("SCADENZA", f"{scad:%d.%m.%Y}")]):
        dr.text((290, 100 + i * 52), k, font=f2, fill=(80, 90, 96))
        dr.text((500, 100 + i * 52), v, font=f2, fill=(20, 24, 28))
    dr.text((30, 440), "DOCUMENTO DI ESEMPIO - NON VALIDO", font=f3, fill=(150, 30, 30))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def crea_esempi() -> None:
    """Al primissimo avvio (archivio vuoto) aggiunge qualche documento finto, eliminabile con un clic."""
    with pool.connection() as c:
        if imp_leggi(c).get("esempi_fatti") == "1":
            return
        if c.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
            imp_scrivi(c, esempi_fatti="1")
            return
        imp_scrivi(c, esempi_fatti="1")
    oggi = date.today()
    esempi = [
        ("Carta d'identità Mario (esempio)", "esempio-carta.png", _carta_esempio(oggi.replace(year=oggi.year + 6)),
         oggi.replace(year=oggi.year + 6), ["Mario", "Esempio"]),
        ("Polizza auto Fiat Panda (esempio)", "esempio-polizza.pdf",
         _pdf_esempio("Polizza RC Auto - Fiat Panda", ["Contraente: Mario Rossi", "Targa: AB123CD",
                                                      f"Valida fino al {oggi + timedelta(days=40):%d/%m/%Y}"]),
         oggi + timedelta(days=40), ["Mario", "Fiat Panda", "Esempio"]),
        ("Tessera sanitaria Anna (esempio)", "esempio-tessera.pdf",
         _pdf_esempio("Tessera sanitaria", ["Titolare: Anna Rossi", f"Scadenza: {oggi - timedelta(days=12):%d/%m/%Y}"]),
         oggi - timedelta(days=12), ["Anna", "Esempio"]),
        ("Bolletta luce (esempio)", "esempio-bolletta.pdf",
         _pdf_esempio("Bolletta energia elettrica", ["Intestatario: Mario Rossi", "Periodo: bimestre precedente",
                                                     "Importo: 84,50 euro"]),
         None, ["Casa", "Esempio"]),
    ]
    fam_nomi = {"carta": "Carte d'identità", "polizza": "Polizze", "tessera": "Salute", "bolletta": "Casa"}
    fam_id = {}
    with pool.connection() as c:
        for k, n in fam_nomi.items():
            r = c.execute("SELECT id FROM families WHERE lower(name)=lower(%s)", (n,)).fetchone() or \
                c.execute("INSERT INTO families (name) VALUES (%s) RETURNING id", (n,)).fetchone()
            fam_id[k] = r["id"]
    ids = []
    for titolo, nome, dati, scad, etich in esempi:
        try:
            chiave = nome.split("-")[1].split(".")[0]
            i, _ = salva_file(dati, nome, titolo=titolo, family_id=fam_id.get(chiave))
            with pool.connection() as c:
                if scad:
                    c.execute("UPDATE documents SET expiry=%s, expiry_auto=FALSE WHERE id=%s", (scad, i))
                salva_etichette(c, i, etich)
            ids.append(str(i))
        except Exception:
            pass
    with pool.connection() as c:
        imp_scrivi(c, esempi_ids=",".join(ids))


@app.post("/esempi/elimina")
def elimina_esempi():
    with pool.connection() as c:
        ids = [int(x) for x in imp_leggi(c).get("esempi_ids", "").split(",") if x.isdigit()]
        for i in ids:
            elimina_fisicamente(c, i)
        imp_scrivi(c, esempi_ids="")
    return RedirectResponse("/?msg=Documenti di esempio eliminati: ora l'archivio è tutto tuo.", 303)


# ---------------------------------------------------------------- famiglie
@app.get("/famiglie")
def famiglie(request: Request, msg: str = ""):
    with pool.connection() as c:
        auto = imp_leggi(c).get("classifica_auto") == "1"
    return templates.TemplateResponse(request, "famiglie.html", ctx(request, msg=msg, sel="f", auto=auto))


@app.post("/famiglie")
async def nuova_famiglia(request: Request):
    """Crea una famiglia, oppure (v3.1.3) modifica quella indicata da «id»:
    se il nuovo nome è già di un'altra famiglia, le due vengono unite."""
    form = await request.form()
    nome = str(form.get("nome", "")).strip()
    fid = str(form.get("id", "")).strip()
    campi = json.dumps(parse_campi(str(form.get("campi", ""))))
    msg = "Famiglia salvata"
    if nome:
        with pool.connection() as c:
            vecchia = c.execute("SELECT id, name FROM families WHERE id=%s",
                                (int(fid),)).fetchone() if fid.isdigit() else None
            if vecchia:
                altra = c.execute("SELECT id FROM families WHERE lower(name)=lower(%s) AND id<>%s",
                                  (nome, vecchia["id"])).fetchone()
                if altra:
                    n = c.execute("UPDATE documents SET family_id=%s WHERE family_id=%s",
                                  (altra["id"], vecchia["id"])).rowcount
                    c.execute("UPDATE families SET fields=%s WHERE id=%s", (campi, altra["id"]))
                    c.execute("DELETE FROM families WHERE id=%s", (vecchia["id"],))
                    msg = (f"Famiglie unite: {n} " + ("documento spostato" if n == 1 else "documenti spostati")
                           + f" da «{vecchia['name']}» a «{nome}»")
                else:
                    c.execute("UPDATE families SET name=%s, fields=%s WHERE id=%s",
                              (nome, campi, vecchia["id"]))
                    if vecchia["name"] != nome:
                        msg = f"Famiglia rinominata da «{vecchia['name']}» a «{nome}»"
            else:
                c.execute("""INSERT INTO families (name, fields) VALUES (%s,%s)
                             ON CONFLICT (name) DO UPDATE SET fields=EXCLUDED.fields""", (nome, campi))
    return RedirectResponse("/famiglie?" + urlencode({"msg": msg}), status_code=303)


@app.post("/classifica")
async def classifica_impostazioni(request: Request):
    form = await request.form()
    azione = str(form.get("azione", ""))
    with pool.connection() as c:
        if azione == "salva":
            imp_scrivi(c, classifica_auto="1" if form.get("auto") == "1" else "0")
            msg = "Impostazione salvata."
        else:
            ids = [r["id"] for r in c.execute(
                """SELECT d.id FROM documents d WHERE d.deleted_at IS NULL AND d.suggest IS NULL
                   AND (d.family_id IS NULL OR NOT EXISTS (SELECT 1 FROM doc_tags dt WHERE dt.doc_id=d.id))
                   ORDER BY d.id""").fetchall()]
            n_p = n_a = 0
            for i in ids:
                esito = classifica_doc(c, i)
                n_p += esito == "proposta"
                n_a += esito == "applicata"
            msg = f"Controllati {len(ids)} documenti: {n_p} proposte da confermare"
            msg += f", {n_a} classificati da soli." if n_a else "."
    return RedirectResponse("/famiglie?" + urlencode({"msg": msg}), status_code=303)


@app.post("/famiglie/{fid}/delete")
def elimina_famiglia(fid: int):
    with pool.connection() as c:
        c.execute("DELETE FROM families WHERE id=%s", (fid,))
    return RedirectResponse("/famiglie?msg=Famiglia eliminata (i documenti restano)", status_code=303)


# ---------------------------------------------------------------- scansione
# Ritaglio del foglio "come CamScanner": si trovano i 4 angoli, si raddrizza la prospettiva
# e si puliscono sfondo e ombre. Le funzioni sotto lavorano su immagini OpenCV (BGR).
def _ordina_angoli(pts):
    pts = np.array(pts, dtype="float32").reshape(4, 2)
    somma = pts.sum(axis=1)
    diff = np.diff(pts, axis=1).ravel()
    # alto-sinistra, alto-destra, basso-destra, basso-sinistra
    return np.array([pts[somma.argmin()], pts[diff.argmin()], pts[somma.argmax()], pts[diff.argmax()]], dtype="float32")


def _leggi_bgr(dati: bytes, lato_max: int = 2400):
    im = Image.open(io.BytesIO(dati))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((lato_max, lato_max))
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def _trova_angoli(bgr):
    """Cerca il foglio nella foto. Ritorna (angoli in frazioni 0-1 [4x2], trovato)."""
    h, w = bgr.shape[:2]
    r = 800.0 / max(h, w)
    p = cv2.resize(bgr, None, fx=r, fy=r, interpolation=cv2.INTER_AREA) if r < 1 else bgr.copy()
    ph, pw = p.shape[:2]
    area_tot = float(ph * pw)
    grigio = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    sfocato = cv2.GaussianBlur(grigio, (7, 7), 0)
    candidati = []

    def da_maschera(m):
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8), iterations=2)
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:3]:
            if cv2.contourArea(c) < 0.15 * area_tot:
                break
            hull = cv2.convexHull(c)
            peri = cv2.arcLength(hull, True)
            quad = None
            for eps in (0.02, 0.03, 0.05, 0.08):
                ap = cv2.approxPolyDP(hull, eps * peri, True)
                if len(ap) == 4:
                    quad = ap.reshape(4, 2).astype("float32")
                    break
            if quad is None:
                quad = cv2.boxPoints(cv2.minAreaRect(hull)).astype("float32")
            a = cv2.contourArea(quad)
            if 0.15 * area_tot <= a <= 0.97 * area_tot:
                # i punti devono stare dentro l'immagine (con un po' di tolleranza)
                quad[:, 0] = np.clip(quad[:, 0], 0, pw - 1)
                quad[:, 1] = np.clip(quad[:, 1], 0, ph - 1)
                candidati.append((a, quad))

    bordi = cv2.dilate(cv2.Canny(sfocato, 40, 120), np.ones((3, 3), np.uint8))
    da_maschera(bordi)
    _, otsu = cv2.threshold(sfocato, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    da_maschera(otsu)
    da_maschera(255 - otsu)
    if candidati:
        # il foglio e' di solito il quadrilatero piu' grande che non sia tutta la foto
        a, quad = max(candidati, key=lambda t: t[0])
        q = _ordina_angoli(quad)
        return [[float(x) / pw, float(y) / ph] for x, y in q], True
    m = 0.04
    return [[m, m], [1 - m, m], [1 - m, 1 - m], [m, 1 - m]], False


def _sfondo(canale):
    """Stima l'illuminazione (carta + ombre) per poterla togliere."""
    piccolo = cv2.resize(canale, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    k = max(15, (min(piccolo.shape[:2]) // 10) | 1)
    piccolo = cv2.dilate(piccolo, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))  # toglie il testo scuro
    piccolo = cv2.medianBlur(piccolo, k if k % 2 else k + 1)
    return cv2.resize(piccolo, (canale.shape[1], canale.shape[0]), interpolation=cv2.INTER_LINEAR)


def _livelli(img, nero, bianco):
    f = (img.astype("float32") - nero) * (255.0 / max(1, bianco - nero))
    return np.clip(f, 0, 255).astype("uint8")


def _applica_filtro(bgr, filtro: str):
    if filtro == "originale":
        return bgr
    if filtro == "colori":
        canali = cv2.split(bgr)
        out = [cv2.divide(c, np.maximum(_sfondo(c), 1), scale=255) for c in canali]
        return _livelli(cv2.merge(out), 20, 235)
    grigio = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    norm = cv2.divide(grigio, np.maximum(_sfondo(grigio), 1), scale=255)
    if filtro == "grigi":
        return _livelli(norm, 40, 235)
    # bianco e nero "da scanner": sfondo bianco, testo nitido
    out = _livelli(norm, 95, 205)
    sfuma = cv2.GaussianBlur(out, (0, 0), 1.0)
    return cv2.addWeighted(out, 1.6, sfuma, -0.6, 0)


def _raddrizza(bgr, angoli_frazioni):
    h, w = bgr.shape[:2]
    q = _ordina_angoli([[x * w, y * h] for x, y in angoli_frazioni])
    tl, tr, br, bl = q
    larg = max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))
    alt = max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))
    if larg < 40 or alt < 40:
        raise ValueError("area troppo piccola")
    s = min(1.0, 2400.0 / max(larg, alt))
    larg, alt = int(round(larg * s)), int(round(alt * s))
    dst = np.array([[0, 0], [larg - 1, 0], [larg - 1, alt - 1], [0, alt - 1]], dtype="float32")
    M = cv2.getPerspectiveTransform(q, dst)
    return cv2.warpPerspective(bgr, M, (larg, alt), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


@app.post("/scansiona/angoli")
def scansiona_angoli(file: UploadFile = File(...)):
    try:
        bgr = _leggi_bgr(file.file.read(), 1200)
    except Exception:
        return JSONResponse({"errore": "Immagine non valida"}, status_code=400)
    angoli, trovato = _trova_angoli(bgr)
    return {"angoli": angoli, "trovato": trovato}


@app.post("/scansiona/ritaglia")
def scansiona_ritaglia(file: UploadFile = File(...), angoli: str = Form(...), filtro: str = Form("bn")):
    try:
        bgr = _leggi_bgr(file.file.read())
        ang = json.loads(angoli)
        ang = [[min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y)))] for x, y in ang]
        if len(ang) != 4:
            raise ValueError("servono 4 angoli")
        out = _raddrizza(bgr, ang)
    except Exception:
        return JSONResponse({"errore": "Non riesco a ritagliare: controlla i quattro punti"}, status_code=400)
    filtro = {"bn": "bn", "grigi": "grigi", "colori": "colori"}.get(filtro, "originale")
    out = _applica_filtro(out, filtro)
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return Response(buf.tobytes(), media_type="image/jpeg")
@app.get("/scansiona")
def scansiona(request: Request):
    return templates.TemplateResponse(request, "scan.html", ctx(request, sel="scan"))


@app.post("/scansiona")
def scansiona_invia(files: list[UploadFile] = File(...), titolo: str = Form(""),
                    family_id: str = Form("")):
    pagine = []
    for f in files:
        try:
            im = Image.open(io.BytesIO(f.file.read()))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((2400, 2400))
            pagine.append(im)
        except Exception:
            continue
    if not pagine:
        return JSONResponse({"errore": "Nessuna immagine valida"}, status_code=400)
    buf = io.BytesIO()
    pagine[0].save(buf, "PDF", save_all=True, append_images=pagine[1:], resolution=200)
    titolo = titolo.strip() or f"Scansione {datetime.now():%d-%m-%Y %H:%M}"
    fam = int(family_id) if family_id.isdigit() else None
    doc_id, _ = salva_file(buf.getvalue(), slug(titolo) + ".pdf", titolo, fam)
    return {"id": doc_id, "pagine": len(pagine)}
