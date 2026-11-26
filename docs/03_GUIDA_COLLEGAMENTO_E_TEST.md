# Fasi 4–6 — Installazione, test su account reale, estensione, automazione

## A. Creare l'app Meta (una volta, circa 30 minuti)

1. Vai su **developers.facebook.com → Le mie app → Crea app**, scegli il tipo **Business** e collegala al Business Portfolio di Alchimia Studio.
2. Aggiungi il prodotto **Instagram → API setup with Instagram login**.
3. Copia **Instagram App ID** e **Instagram App Secret** nel `.env` come `META_APP_ID` e `META_APP_SECRET`.
4. In *Business login settings* inserisci:
   * **OAuth redirect URI:** `https://<tuo-dominio>/oauth/instagram/callback`
   * **Deauthorize callback URL:** `https://<tuo-dominio>/meta/deauthorize`
   * **Data deletion request URL:** `https://<tuo-dominio>/meta/data-deletion`
5. In *Impostazioni → Di base* indica la Privacy Policy URL: `https://<tuo-dominio>/privacy`.

## A-bis. Collegamento unico tramite Business Manager (consigliato per l'agenzia)

Invece di mandare un link a ogni cliente, il tool si collega **una volta** al Business Manager di Alchimia Studio con un **System User**. Ogni mattina (o con il pulsante *Aggiorna elenco clienti*) legge tutte le Pagine assegnate e i relativi account Instagram: crea in automatico i clienti nuovi e segnala quelli rimossi.

**Prerequisiti per ogni cliente**
* La Pagina Facebook del cliente è nel vostro Business Manager (di proprietà o condivisa come partner).
* L'account Instagram del cliente è **professionale e collegato alla sua Pagina**.

**Passi (una volta)**
1. Nell'app Meta aggiungi il prodotto **Facebook Login for Business** e collega l'app al Business Manager (Impostazioni → Account → App).
2. Business Manager → Utenti → **Utenti di sistema** → Aggiungi (Amministratore) → **Assegna risorse**: Pagine (ed eventuali account Instagram) dei clienti; assegna anche l'app.
3. **Genera nuovo token** → app del tool → scadenza **Mai** → permessi `instagram_basic`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement` (+ `business_management`).
4. Nel tool: menu **Business Manager** → incolla il token → *Collega e cerca i clienti*. In alternativa: `python -m app.cli business-connect`.
5. Completa il **profilo strategico** dei clienti creati in automatico (sono in dashboard con un alert dedicato).

**Accesso avanzato:** per leggere Pagine e account Instagram che appartengono ad aziende diverse dalla vostra (i clienti) Meta può richiedere l'**Advanced Access** dei permessi (App Review + Business Verification). Il test della Fase 4 si fa prima su una Pagina di proprietà del vostro BM o su cui avete un ruolo nell'app. Se un account cliente restituisce errori di permesso, il motivo compare in *Sistema* e serve la review.

## B. Installare sul server

```bash
git clone <repo> alchimia && cd alchimia
cp .env.example .env          # compila DOMAIN, BASE_URL, segreti, Meta, Anthropic, SMTP
docker compose run --rm web python -m app.cli gen-key      # incolla il risultato in ENCRYPTION_KEY
docker compose up -d
docker compose exec web python -m app.cli create-user tu@alchimia-studio.com --admin
```

Il DNS del dominio deve puntare al server: Caddy ottiene il certificato HTTPS in automatico. Accedi poi a `https://<dominio>`. La pagina **Sistema** mostra se l'app Meta e l'AI sono configurate.

Sviluppo locale senza Docker: `python -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m app.cli serve`.

## C. FASE 4 — Primo account di prova

1. **Rendi tester l'account di prova** (finché l'app non ha superato l'App Review): App roles → Roles → *Instagram Testers* → aggiungi lo username. Poi, da quell'account Instagram: Impostazioni → App e siti web → Inviti tester → Accetta. L'account deve essere **Business o Creator**.
2. Nella dashboard: **+ Cliente**, compila il profilo strategico e poi **Genera link di collegamento**.
3. Apri il link, premi **Continua su Instagram**, accedi con l'account di prova e accetta i permessi. Al ritorno la pagina conferma il collegamento e parte il primo import (90 giorni di storico e fino a 120 contenuti).
4. Dopo 1–2 minuti, verifica i dati:
   ```bash
   docker compose exec web python -m app.cli verify --account <username>
   ```
   Il comando stampa:
   * le metriche **effettivamente disponibili** per l'account, con il motivo di eventuali rifiuti di Meta;
   * gli ultimi 10 giorni (views, reach, interazioni, follower), da confrontare con **Instagram → Dashboard professionale → Insights**;
   * gli ultimi 5 contenuti con il permalink, da confrontare con **Visualizza insights** di ciascun post;
   * il controllo di coerenza **follows − unfollows ≈ variazione reale dei follower**, che conferma la semantica di `follows_and_unfollows` (disponibile dal secondo giorno, quando ci sono due snapshot reali).
5. **Verifica dell'aggiornamento:** il giorno dopo, rilancia `verify`. Devono comparire un nuovo giorno, un nuovo snapshot del totale follower e i contenuti recenti con "Aggiornato" alla data odierna. Le piccole differenze rispetto all'app sono normali: i dati si consolidano fino a 48h e i giorni Meta seguono il fuso del Pacifico.

Cosa annotare se qualcosa non torna: l'output di `verify` e la pagina *Sistema → Log esecuzioni* (i messaggi di errore Meta sono salvati senza token).

## D. FASE 5 — Estensione a tutti i clienti

* **Prima dell'App Review:** aggiungi ogni cliente come Instagram Tester (passo C.1) e invia il link.
* **Per il collegamento libero:** completa la **Business Verification** e chiedi l'**Advanced Access** per `instagram_business_basic` e `instagram_business_manage_insights`. Per la richiesta servono un video del flusso (link → login Instagram → dashboard con i dati), la descrizione dell'uso ("analisi delle performance per i clienti dell'agenzia, sola lettura") e le URL della sezione A.
* Ogni nuovo cliente si aggiunge dalla dashboard, senza toccare il codice. Le sezioni **profilo strategico** (posizionamento, tono, pilastri, temi da evitare) sono quelle che rendono i consigli specifici: vanno compilate con cura.
* **Correggi le classificazioni** dei primi contenuti (scheda contenuto → *Classificazione*): le correzioni manuali non vengono mai sovrascritte e migliorano i pattern appresi.

## E. FASE 6 — Automazioni (attive con il servizio `worker`)

| Quando (Europe/Rome) | Cosa |
|---|---|
| Ogni giorno 06:15 | Rinnovo dei token in scadenza → aggiornamento dati di tutti gli account → classificazione dei nuovi contenuti → riepilogo operativo con commenti, anomalie e opportunità → alert |
| 00:05, 12:05, 18:05 | Snapshot dei contenuti delle ultime 72h (curve di crescita, confronto a parità di età) e delle storie (insights disponibili solo per 24h) |
| Lunedì 07:00 | Report settimanale interno per cliente (sezioni A–E) |
| Il 2 del mese 08:00 | Report mensile per il cliente (**bozza**), analisi strategica interna, raccomandazioni PED del mese successivo |

I report per i clienti **non vengono mai inviati in automatico**: compaiono in *Dashboard → Report in attesa di approvazione*. Dal report puoi modificare i testi, **Approvare**, poi **Inviare via email** (SMTP) oppure scaricare il PDF e **segnarlo come inviato**.

Esecuzione manuale dei job: `python -m app.cli daily | weekly | monthly`. Monitoraggio: `/healthz` (ultimo job giornaliero) e la pagina *Sistema*.

## F. Backup e sicurezza

* Backup giornaliero di Postgres (`pg_dump`) e del volume `appdata` (anteprime e PDF).
* Conserva la **ENCRYPTION_KEY** in un posto sicuro: senza la chiave i token salvati non sono leggibili e tutti i clienti andrebbero ricollegati.
* I token non compaiono mai in UI, log o messaggi di errore (sono redatti).
