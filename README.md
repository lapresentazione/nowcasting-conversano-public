# Nowcasting radar Conversano — PGL320

Progetto sperimentale per osservare le precipitazioni stimate dal radar della Protezione Civile intorno alla stazione meteorologica **PGL320** (Conversano-San Vito, coordinate 40.976 N, 17.13 E). Non è un sistema ufficiale di allerta e non garantisce l'anticipo sull'arrivo della pioggia.

## Stato: monitoraggio programmato sperimentale

**Avvio regolare ogni 10 minuti da Google Apps Script** (evento `workflow_dispatch`, script in `apps_script/RadarDispatch.gs`), perché la pianificazione cron di GitHub nella pratica parte con 20-60 minuti di ritardo. Il cron del workflow (minuti 09, 19, 29, 39, 49 e 59 UTC) resta come riserva. Ogni esecuzione elabora tutte le scansioni SRI pubblicate dopo l'ultima già elaborata (fino a 12, cioè 60 minuti), quindi un'esecuzione saltata o in ritardo non fa perdere scansioni e le esecuzioni doppie non producono avvisi doppi. Lo stesso script controlla una volta l'ora che il workflow sia attivo e abbia girato di recente, e in caso contrario avvisa su Telegram.

**Moto delle celle e avviso di avvicinamento** (`movimento.py`): se c'è pioggia entro 60 km, il sistema stima lo spostamento d'insieme delle celle sulle scansioni degli ultimi 30 minuti (correlazione di fase su coppie a 10 minuti) e invia un avviso di avvicinamento quando una cella di almeno 0,5 mm/h e 4 km² è stimata entrare nel cerchio di 5 km entro 5-60 minuti, con almeno due terzi delle stime concordi. Un solo avviso per episodio. **Mappa** (`mappa.py`): a ogni avviso è allegata una mappa di ±50 km con pioggia, cerchi di distanza, costa, freccia del moto e arrivo stimato; se la mappa non riesce, parte il solo testo. Il metodo usa un solo vettore per tutta l'area e non prevede crescita o dissoluzione delle celle: le celle che nascono sopra la stazione non danno preavviso.

**Attività elettrica dal satellite** (`fulmini.py`, dal 01/11/2026): a ogni esecuzione il sistema scarica, in parallelo al radar e con un tempo massimo di 90 secondi, i lampi degli ultimi 30 minuti del Lightning Imager del satellite EUMETSAT MTG (prodotto LI-2-LFL, licenza CC BY 4.0, chiavi nei segreti `EUMETSAT_CONSUMER_KEY` e `EUMETSAT_CONSUMER_SECRET`). Ogni messaggio radar riporta una riga con i lampi entro 40 km negli ultimi 20 minuti e il più vicino; la mappa mostra i lampi degli ultimi 30 minuti. **Avviso di attività elettrica** (regola A): almeno 2 lampi entro 30 km negli ultimi 20 minuti; un nuovo avviso solo dopo 60 minuti senza lampi entro 30 km; se nella stessa esecuzione parte un avviso radar, i due sono uniti in un solo messaggio. Il satellite rileva anche le scariche tra nube e nube: l'avviso indica attività elettrica a quella distanza, non necessariamente fulmini a terra. Senza dati satellitari (chiavi assenti, errore, ritardo oltre 35 minuti) il radar lavora come prima e il messaggio lo dichiara. Il workflow **Fulmini EUMETSAT - prova manuale** (`prova_fulmini.py`) rilegge un periodo passato (fino a 6 ore) senza inviare nulla.

**Mappa per il widget, dal 02/01/2027** (versione 6.2, `mappa_widget.py`): alla fine di ogni giro con una scansione nuova, dopo avvisi, stato e registro, il programma salva nel ramo `mappa-widget` la mappa per la scheda Radar del widget Android "Stazione Conversano": `radar.json` (ora della scansione, testi, arrivo stimato, nome dell'immagine) e un'immagine PNG a fondo scuro. Il ramo ha sempre un solo commit, sostituito ogni volta, con le ultime tre immagini; senza pioggia, fulmini o zone senza dato si usa sempre `senza_pioggia.png`. Se il radar non è leggibile non si salva niente e il widget mostra l'ora dell'ultima scansione vera. Un errore in questo passo è scritto nell'esecuzione e non tocca avvisi, stato e registro. Le mappe allegate ai messaggi Telegram non cambiano.

**Secondo tentativo per i fulmini, dal 28/12/2026** (versione 6.1): dal 23/11 al 28/12 lo scaricamento superava i 90 secondi nel 3,4% dei giri, probabilmente per una richiesta rimasta appesa. Ora, se i dati non arrivano entro 25 secondi o il primo tentativo fallisce, ne parte un secondo in parallelo e si usa il primo che riesce; il tempo massimo resta 90 secondi. Nel registro, solo quando serve: `fulmini_tentativi=2 (riuscito il 2, 34 s)`. Non aiuta se il servizio EUMETSAT è fermo.

**Regole aggiornate il 09/11/2026** (dalla verifica della settimana 02-08/11): un episodio L1/L2 si chiude dopo 20 minuti (4 scansioni) sotto soglia, non più 10, così uno scroscio che si interrompe brevemente non produce un nuovo avviso; l'avviso di avvicinamento non parte se una cella di pioggia è già entro 5 km.

**Regola aggiornata il 07/12/2026** (dalla verifica settimanale del 07/12): dopo un avviso di avvicinamento resta una pausa di 120 minuti, ma se l'arrivo annunciato è passato da più di 45 minuti senza che la pioggia sia arrivata, l'avviso è considerato scaduto e una nuova cella di almeno 2 mm/h può dare un nuovo avviso. Prima la pausa bloccava anche la cella che arrivava davvero (casi del 19/11 e del 23/11). Nel messaggio di avvicinamento l'arrivo è ora indicato come ora ("verso le 14:35") e come minuti contati dall'invio, con un margine di ±10 minuti ricavato dagli avvisi verificati: prima i minuti erano contati dall'ora della scansione, che precede l'invio di circa 11 minuti. Sulla mappa l'etichetta della cella riporta l'ora d'arrivo.

**Messaggi impaginati dal 07/12/2026** (versione 5.5, richiesta di Michele): ogni messaggio è diviso in blocchi separati da una riga vuota (titolo, dati, attività elettrica, avvertenze e collegamento), con un simbolo per riga e il titolo in grassetto. Il simbolo colorato del titolo indica il tipo di avviso: 🟡 pioggia in arrivo, 🟠 pioggia entro 5 km, 🔴 precipitazioni intense entro 10 km, ⚡ attività elettrica. Telegram non permette di colorare il testo, solo di usare simboli. I messaggi usano la formattazione HTML di Telegram; se Telegram la rifiutasse, lo stesso testo parte senza formattazione. L'impaginazione è in `messaggi.py`; soglie, regole e registro non cambiano. I messaggi METAR restano invariati.

**Errori del servizio radar dal 24/12/2026** (versione 5.6, dopo gli errori intermittenti del 23-24/12): se la risposta della Protezione Civile non è utilizzabile, il programma riprova nella stessa esecuzione (3 tentativi in tutto, a 20 secondi l'uno dall'altro) e scrive il motivo nel registro (`radar_tentativi_falliti=N (motivo)`). Se il radar resta illeggibile, l'esecuzione è segnata come fallita, e GitHub manda l'email, solo se l'ultima lettura riuscita è di oltre 30 minuti prima; sotto i 30 minuti resta la riga `errore_radar` nel registro e un avviso nella pagina Actions. Le scansioni saltate vengono recuperate alla prima lettura riuscita. Gli altri errori fanno fallire subito l'esecuzione, come prima. **L'avviso di attività elettrica è controllato anche quando il radar non è leggibile**: in quel caso parte un messaggio di solo testo, senza mappa, che lo dichiara nell'intestazione. Soglie e regole degli avvisi non cambiano.

**Elenco delle scansioni fermo, dal 28/12/2026** (versione 5.7): dal 24/12 il servizio della Protezione Civile restituisce a tratti un elenco vecchio, in cui l'ultima scansione risale anche a giorni prima. In quel caso il programma chiede direttamente i file delle scansioni attese, dalla più recente (età fra 8 e 25 minuti), una volta per esecuzione e per 60 secondi al massimo, e accetta solo un file il cui nome corrisponde all'ora chiesta. Nel registro compare `radar_diretto=HH:MM (motivo)` se riesce, `scaricamento diretto non riuscito: ...` se non riesce; in questo secondo caso vale la regola della versione 5.6. Se il server è del tutto fuori servizio la scansione non si recupera. Soglie e regole degli avvisi non cambiano.

**Guasti lunghi del servizio radar, dal 28/12/2026** (versione 5.8): un guasto del servizio radar non fa più fallire l'esecuzione, quindi GitHub non manda più un'email a ogni giro. Se il radar manca da oltre 30 minuti parte un solo messaggio Telegram ("radar non disponibile"), e un altro quando torna. Nel registro restano la riga `errore_radar` con il motivo e, quando partono i messaggi, `avviso_guasto=1` e `avviso_ripristino=1`. Le esecuzioni falliscono ancora per gli altri errori (registro o stato non leggibili, Telegram, difetti del programma). Questa regola sostituisce quella dei 30 minuti della versione 5.6.

**Riserva dalla mappa ufficiale, dal 28/12/2026** (versione 6.0, `riserva_mappa.py`): quando il servizio radar non è leggibile, il programma legge la pioggia dalle immagini della mappa ufficiale, che stanno in un deposito separato, e invia gli avvisi di pioggia entro 5 km e di precipitazioni intense entro 10 km con le stesse soglie e gli stessi episodi. Il messaggio dichiara che i dati sono di riserva ed è senza mappa; l'avviso di pioggia in arrivo resta sospeso. Quando il radar torna, una pioggia già annunciata non viene annunciata di nuovo. Il messaggio di guasto dice se gli avvisi di pioggia continuano; un altro messaggio parte se la riserva diventa illeggibile per oltre 30 minuti o torna leggibile. Nel registro: `riserva=15:25 L0 punto=0.0 5km=0.0 10km=0.0 40km=0.0 | 15:20 ...` nella riga `errore_radar` (ore italiane, mm/h) e una riga in più, con esito `ok_riserva` e ruolo `riserva`, per ogni avviso inviato. Confronto con i dati originali del registro (14-28/12/2026, 1705 scansioni): correlazione 0,998 sul massimo entro 40 km, livelli L1/L2 uguali in 1434 coppie di scansioni su 1444. Limiti: gradini di 0,39 mm/h, massimo 100 mm/h, percorso delle immagini di pioggia non documentato ufficialmente e quindi soggetto a cambiare.

Il workflow di sorveglianza si trova in `.github/workflows/radar-watch.yml`: legge due scansioni SRI, invia messaggi **solo se** trova un episodio che raggiunge le soglie sperimentali e aggiorna lo stato dell'episodio in `state/stato_avvisi.json`. Il registro di stato è pubblico (timestamp e livelli, non segreti). Gli altri workflow servono per i test:

- **Radar Conversano - prova manuale**: legge due scansioni radar senza inviare notifiche.
- **Radar avvisi - verifica manuale**: esegue test di gestione degli episodi e simulazione senza invio.
- **Telegram - messaggio di prova**: invia *un solo* messaggio di prova quando sono configurati i segreti.

La lettura programmata e gli avvisi radar sono stati configurati dopo il superamento di otto test automatici e di una lettura radar di prova; verificare le prime esecuzioni pianificate nella pagina Actions.

## Funzionamento sperimentale

`nowcasting.py` scarica due scansioni consecutive del prodotto radar **SRI** tramite API della Protezione Civile, verifica timestamp e copertura, e valuta le intensità in mm/h sulla cella della PGL320 e su aree fino a 40 km. Gestisce esplicitamente i valori privi di dato.

Le soglie locali attuali, ancora da calibrare, distinguono pioggia entro 5 km e precipitazioni intense entro 10 km confermate in due scansioni radar. **Il dato SRI stima l'intensità della precipitazione, non misura l'accumulo al suolo, non rileva i fulmini e non dimostra la presenza di un temporale** (l'attività elettrica arriva dal satellite, vedi sopra).

`alert_runner.py` gestisce lo stato degli episodi con lettura/scrittura del file `state/stato_avvisi.json` via GitHub API, così da evitare avvisi ripetuti nella normale operatività. La procedura non garantisce l'assenza assoluta di duplicati in caso di errori/interruzioni durante l'invio.

## Sicurezza e privacy

- Il codice e la cronologia di **questo** repository possono essere resi pubblici, mentre il repository originale di sviluppo rimane privato.
- Non pubblicare mai il token del bot Telegram, il numero `chat_id`, password, URL di API con token o variabili d'ambiente contenenti credenziali.
- I valori `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` devono essere inseriti come **GitHub Actions repository secrets** nelle impostazioni di questo repository, e non vengono copiati dall'altro repository.
- I workflow non eseguono codice di pull request esterne e non concedono accesso ai segreti a contributori esterni.
- La posizione della PGL320 è dichiarata esplicitamente e sarà visibile pubblicamente.
- Le esecuzioni programmate GitHub Actions possono subire ritardi o essere saltate; il sistema non sostituisce le comunicazioni ufficiali della Protezione Civile.

## Prove manuali

In GitHub apri **Actions**, seleziona il workflow da collaudare, poi **Run workflow** sul ramo `main`. Per provare il radar senza invio di notifiche esegui prima **Radar avvisi - verifica manuale** e controlla l'esito dei test.

## Limiti operativi e manutenzione

- GitHub esegue normalmente una verifica ogni 10 minuti, ma le attività pianificate possono essere ritardate o saltate.
- Il radar SRI ha una latenza variabile rispetto alla scansione osservata: non è garantito un anticipo sull'inizio della pioggia.
- Gli avvisi indicano **pioggia stimata nelle vicinanze**, non necessariamente precipitazioni in arrivo sulla PGL320, né presenza di fulmini.
- Le soglie sono sperimentali e possono produrre falsi avvisi o mancare eventi; non sostituiscono le allerte ufficiali.
- In caso di perdita di connettività o dati radar scaduti il programma riprova e poi segnala un errore nel registro `registro/AAAA/AAAA-MM-GG.csv`; il messaggio di guasto su Telegram arriva dallo script Apps Script di sorveglianza, se configurato.
- I workflow pianificati dei repository pubblici GitHub sono disattivati automaticamente dopo 60 giorni senza attività del repository; verificare periodicamente il pannello Actions.
- I runner standard nei repository pubblici sono gratuiti secondo la documentazione GitHub; possibili vincoli diversi per runner a pagamento, storage o altre risorse.
- Per disattivare: aprire **Actions → PGL320 - sorveglianza radar automatica → Disable workflow**.
- Nel caso raro in cui Telegram confermi un invio e il successivo salvataggio dello stato fallisca, può ripetersi una notifica; il sistema non garantisce consegna e deduplicazione assolute.


Licenza: nessuna concessione generale di riutilizzo dichiarata in questa fase.
