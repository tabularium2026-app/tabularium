# Tabularium

**L'archivio dei documenti di casa**, per Windows e Linux.

Carte d'identità, polizze, contratti, bollette, certificati: di ogni documento si tiene una sola copia, che si ritrova in pochi secondi dal computer o dal telefono, collegati al wifi di casa. Tabularium ricorda le scadenze e avvisa sul telefono prima che un documento scada.

> **Versione 3.7** · Windows e Linux · software libero, licenza [AGPL-3.0](LICENSE.txt) · di ByMe

*English: Tabularium is a self-hosted home document archive (Windows and Linux) with phone scanning, OCR and expiry reminders. The interface is currently in Italian; English is planned for a future version.*

## Cosa fa

- **Archivio unico** per tutta la famiglia, con famiglie di documenti (Carte d'identità, Polizze…) ed etichette (Mario, Fiat Panda…).
- **Scansione dal telefono**: si fotografa il foglio, Tabularium trova i bordi, lo raddrizza e ne fa un PDF pulito.
- **Lettura del testo (OCR)** con Tesseract: ricerca anche dentro i documenti e date di emissione e scadenza proposte in automatico.
- **Scadenze e avvisi** sul telefono con l'app gratuita [ntfy](https://ntfy.sh).
- **Collegamenti** tra documenti, **versioni** precedenti, **cestino**, nessun doppione.
- **Esportazione** in ZIP (con elenco CSV), **stampa** in un PDF unico, **invio per e-mail**.
- **Utenti e ruoli**: amministratore, redattore, lettore.
- **Copertine chiare** con il **bollino della scadenza** (verde, arancione, rosso) e un colore per famiglia; vista a **griglia o elenco**.
- **Pagina per persona**: tutte le scadenze di una persona in un colpo d'occhio.
- **Lettura della zona MRZ** (le righe «<<<») di carte d'identità e passaporti, per una scadenza sicura.
- **Copie con filigrana** da consegnare ad altri, e **riepilogo mensile** delle scadenze per e-mail.
- **Classificazione automatica**: per i documenti nuovi propone famiglia, persone ed etichette, imparando da quelli già sistemati.
- **Scadenze che si ripetono** (bollo, revisione, ISEE, 730…) con il pulsante «Fatto».
- **Calendario sul telefono** (iPhone e Android) con tutte le scadenze, aggiornato da solo.
- **Stato del sistema**: spazio, backup e, su Linux, disco dei dati e aggiornamenti, con avviso sul telefono se qualcosa non va.
- **Documenti in arrivo**: una cartella (anche di rete, per lo scanner) e più caselle e-mail da cui i documenti entrano da soli; se il fornitore manda solo l'avviso senza PDF, Tabularium ricorda di scaricare la bolletta.
- **Bollette**: fornitore, codice cliente, importo e data letti dal documento; la prima bolletta di ogni fornitore si verifica una volta, poi Tabularium impara; avvisi, «Pagata» e controllo dei doppioni.
- **Pannello «Funzioni» a livelli** (Essenziale, Con le bollette, Completo): si parte semplici e si accende il resto quando serve.
- **Uscite per conto**: bollette con addebito, mutuo, abbonamenti, carte di credito e bancomat, giorno per giorno e conto per conto.
- **Manutenzioni della casa** con storico degli interventi; rate e disdetta delle polizze.
- **Garanzie, «Cosa serve per…», Cartella 730 e Scheda emergenza**: le pratiche di casa a portata di mano.
- **Unisci** fronte e retro in un solo PDF, con le foto raddrizzate.
- **Copie di sicurezza** automatiche ogni giorno.

Tutto resta in casa, su un computer che fa da server. Non serve nessun account online.

## Quale versione scegliere

| | Windows | Linux |
|---|---|---|
| Dove gira | un PC Windows 10/11 di casa | server Ubuntu/Debian (anche in **macchina virtuale**) oppure notebook/PC con Linux derivato da Debian/Ubuntu o Arch |
| Installazione | doppio clic su `INSTALLA.BAT` | `./installa.sh` (Docker) |
| Adatta a | chi vuole la cosa più semplice | chi ha già un server, un mini PC, usa VMware/VirtualBox o ha Linux sul notebook |

Le due versioni hanno **lo stesso programma** e lo stesso numero di versione.

## Prerequisiti

**Windows**
- Windows 10 (1809 o successiva) o Windows 11, 64 bit, con *winget* (Programma di installazione app)
- account amministratore, 4 GB di RAM (8 consigliati), 3 GB liberi più lo spazio per i documenti
- internet durante l'installazione; PC sempre acceso, senza sospensione

**Linux**
- server: Ubuntu Server LTS (24.04 o successiva) o Debian 12+, su un PC o in una macchina virtuale
- notebook/PC con desktop: Ubuntu 22.04+, Linux Mint 21+, Debian 12+, EndeavourOS, Manjaro o Arch
- per la VM: virtualizzazione attiva nel BIOS, 2 CPU, 4 GB di RAM, 20 GB di disco, **rete in modalità bridge**
- internet durante l'installazione; PC host sempre acceso

In entrambi i casi i telefoni devono essere collegati allo stesso wifi.

## Installare

Scarica dalla pagina **Releases** lo zip della tua piattaforma e il manuale PDF.

**Windows** — estrai `Tabularium-3.7-Windows.zip`, fai doppio clic su `INSTALLA.BAT` e rispondi Sì. Il programma non è firmato: se compare l'avviso blu SmartScreen, premi *Ulteriori informazioni* › *Esegui comunque*. Dopo 10-15 minuti scegli la password dell'amministratore. Consigliato: `IMPOSTA-IP.BAT` per l'indirizzo fisso.

**Linux** — nella VM, nel server o sul notebook:

```bash
unzip Tabularium-3.7-Linux.zip && cd tabularium
./installa.sh                 # riconosce il sistema, chiede «server o notebook?», installa Docker e avvia
sudo bash imposta-ip.sh       # solo server: indirizzo fisso (sul notebook riservalo dal router)
```

Le istruzioni complete (anche per creare la macchina virtuale) sono nel **manuale PDF** di ogni versione.

## Struttura del repository

- `windows/` — il pacchetto per Windows, uguale allo zip della Release
- `linux/` — il pacchetto per Linux, uguale allo zip della Release
- la cartella `app/` (il programma) è identica nei due pacchetti

Per installare usa gli zip e i manuali della pagina **Releases**, non i file sciolti.

## Privacy

- Documenti e database restano sul computer di casa. Il database non è raggiungibile dall'esterno.
- Se attivi gli avvisi sul telefono, i messaggi passano dal server pubblico **ntfy.sh** e contengono solo il titolo del documento e i giorni alla scadenza. Si può indicare un altro server ntfy.
- Le e-mail partono solo dal server di posta che imposti tu.

## Da sapere prima di usarlo

- Tabularium è un **progetto personale**, sviluppato nel tempo libero da una persona sola: non c'è assistenza garantita, rispondo quando posso.
- È pensato per la **rete di casa**. **Non renderlo raggiungibile da internet** (niente porte aperte o inoltrate sul router): non è progettato per questo.
- Fai e conserva le **copie di sicurezza**: Tabularium ne crea ogni giorno, ma copiarle su un disco esterno è compito tuo.
- Il programma è fornito **così com'è, senza alcuna garanzia** (vedi la licenza e qui sotto).

## Esclusione di responsabilità

Tabularium è distribuito gratuitamente, «così com'è», senza garanzie di alcun tipo. L'autore non è responsabile di danni diretti o indiretti derivanti dall'uso o dall'impossibilità di usare il programma, tra cui la perdita di documenti o di dati, scadenze o pagamenti mancati, dati letti in modo errato (date, importi, codici) o avvisi non arrivati. Le informazioni lette automaticamente vanno sempre verificate sul documento originale. Le copie di sicurezza, la protezione del computer e della rete e la custodia delle password restano a carico di chi installa e usa il programma. Valgono in ogni caso i termini della licenza GNU AGPL-3.0 (sezioni 15 e 16).

## Sostieni il progetto

Tabularium è gratuito e lo sviluppa una persona sola, nel tempo libero.
Se ti è utile, puoi offrirmi un caffè: ☕ **[Fai una donazione](https://ko-fi.com/tabularium2026)**

La donazione è libera e non dà diritto ad assistenza o funzioni in più: è un grazie.

## Segnalare un problema

Apri una *Issue* qui su GitHub: indica la versione (Windows o Linux), cosa è successo e, se puoi, le ultime righe del registro (`C:\Tabularium\log\tabularium.log` su Windows, `docker compose logs --tail 50 app` su Linux). **Non allegare mai documenti veri o dati personali.**

Per domande che non sono segnalazioni di errori: **tabularium.2026@gmail.com**.

## Licenza

Copyright © 2026 ByMe

Questo programma è software libero: puoi ridistribuirlo e modificarlo secondo i termini della GNU Affero General Public License versione 3. È distribuito **senza alcuna garanzia**. Vedi [LICENSE.txt](LICENSE.txt).

I componenti di terze parti e le loro licenze sono elencati in `TERZE-PARTI.txt` di ciascuna versione.
