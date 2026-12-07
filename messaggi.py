"""Impaginazione dei messaggi Telegram (v5.5, 07/12/2026, richiesta di Michele).

Ogni messaggio è fatto di sezioni separate da una riga vuota:
  1. intestazione: simbolo colorato + titolo in grassetto, poi "Radar Conversano · scansione ...";
  2. corpo: i dati, una riga per informazione, ciascuna con il suo simbolo;
  3. sezioni facoltative (attività elettrica, avviso fulmini unito);
  4. piede: avvertenza, nota di ritardo e collegamento al radar (sempre l'ultima sezione).
Il testo usa la formattazione HTML di Telegram (parse_mode=HTML): i valori variabili
passano da esc(). Se Telegram rifiuta la formattazione, testo_semplice() dà la versione
senza tag (vedi gli invii in alert_runner.py).

Colori per livello: 🟡 pioggia in arrivo, 🟠 pioggia entro 5 km, 🔴 precipitazioni intense
entro 10 km, ⚡ attività elettrica. Telegram non permette di colorare il testo: i colori
sono quelli dei simboli.
"""
import html
import re

SEP = "\n\n"
SIMBOLO = {"avvicinamento": "🟡", 1: "🟠", 2: "🔴", "fulmini": "⚡"}


def esc(x):
    return html.escape(str(x), quote=False)


def num(x, decimali=1):
    """Numero con la virgola decimale."""
    return f"{x:.{decimali}f}".replace(".", ",")


def intestazione(simbolo, titolo, sottotitolo):
    return f"{simbolo} <b>{esc(titolo)}</b>\n{esc(sottotitolo)}"


def collegamento(url, testo="Radar Protezione Civile"):
    return f'🔗 <a href="{html.escape(url, quote=True)}">{esc(testo)}</a>'


def sezioni(testo):
    return testo.split(SEP)


def inserisci_sezione(testo, sezione):
    """Inserisce una sezione prima del piede (l'ultima)."""
    s = sezioni(testo)
    if len(s) < 2:
        return testo + SEP + sezione
    return SEP.join(s[:-1] + [sezione, s[-1]])


def aggiungi_al_corpo(testo, riga):
    """Aggiunge una riga in fondo al corpo (seconda sezione)."""
    s = sezioni(testo)
    if len(s) < 3:
        return inserisci_sezione(testo, riga)
    s[1] = s[1] + "\n" + riga
    return SEP.join(s)


def testo_semplice(testo):
    """Versione senza formattazione: collegamenti come "testo: indirizzo", niente tag."""
    t = re.sub(r'<a href="([^"]*)">(.*?)</a>', lambda m: f"{m[2]}: {html.unescape(m[1])}", testo)
    return html.unescape(re.sub(r"</?[a-z]+>", "", t))
