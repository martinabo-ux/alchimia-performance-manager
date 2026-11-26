# Fase 2 — Architettura

## Scelte tecnologiche

| Componente | Scelta | Perché |
|---|---|---|
| Linguaggio | **Python 3.13** | Un solo linguaggio per API, analisi dati, AI e PDF |
| Web | **FastAPI** + template Jinja2 (rendering lato server) | Nessun build front-end, pagine leggere e responsive, facile da mantenere |
| Database | **PostgreSQL** in produzione, SQLite in sviluppo e test (SQLAlchemy 2) | Affidabile, gratuito, storico illimitato |
| Automazioni | **APScheduler** in un processo `worker` dedicato | Nessun servizio esterno, niente job duplicati |
| AI | **Claude** (`claude-opus-5-5`) via SDK Anthropic, output strutturato (Pydantic), fallback server-side in caso di rifiuto | Analisi strategica in italiano, schemi validati |
| PDF | **WeasyPrint** (HTML/CSS → PDF) con grafici SVG generati lato server | Stesso grafico in dashboard e PDF, nessun browser headless |
| Sicurezza | Token cifrati **Fernet** (AES-128-CBC + HMAC), password **scrypt**, CSRF, cookie di sessione firmati | |
| Deploy | **Docker Compose**: web + worker + Postgres + Caddy (HTTPS automatico) | Un singolo VPS |

### Costi di gestione stimati

* **VPS** 2 vCPU / 4 GB (Hetzner, OVH, DigitalOcean): **5–20 €/mese**, adeguato per oltre 50 clienti.
* **API Meta**: gratuite.
* **Claude**: classificazione contenuti a effort basso + 1 analisi settimanale + 3 analisi mensili per cliente, più il riepilogo giornaliero. Ordine di grandezza: **pochi euro per cliente al mese** (dipende dal numero di contenuti). Si può disattivare (`AI_ENABLED=false`): il sistema continua a funzionare con commenti generati da regole.
* **Dominio + email SMTP**: quelli già in uso.

## Schema

```
            ┌───────────────── Cliente ─────────────────┐
            │ apre /connect/<token> → login Instagram   │
            └──────────────┬────────────────────────────┘
                           │ OAuth (code → token 60 gg, cifrato)
┌──────────────────────────▼───────────────────────────────────────────┐
│ WEB (FastAPI)                                                        │
│  Dashboard agenzia · Schede cliente · Contenuti · Report · Sistema   │
│  Approvazione report · Callback Meta (deauthorize / data deletion)   │
└──────────┬──────────────────────────────────────────────▲───────────┘
           │                                              │
     ┌─────▼──────┐    ┌───────────────────────────┐      │
     │ PostgreSQL │◄───┤ WORKER (APScheduler)       │      │
     └─────▲──────┘    │  06:15 giornaliero         │      │
           │           │  00:05/12:05/18:05 recenti │      │
           │           │  lun 07:00 settimanale     │      │
           │           │  il 2 del mese, 08:00      │      │
           │           └──┬───────────┬────────────┘      │
           │              │           │                    │
   ┌───────┴──────┐  ┌────▼─────┐ ┌───▼──────────────┐ ┌──┴───────────┐
   │ Sync         │  │ Analytics│ │ Strategist (AI)  │ │ Report/PDF   │
   │ Graph API    │  │ (numeri) │ │ interpreta i     │ │ HTML → PDF   │
   │ probing      │  │ baseline │ │ fatti, non crea  │ │ bozza →      │
   │ retry/limiti │  │ pattern  │ │ numeri           │ │ approvazione │
   └──────────────┘  └──────────┘ └──────────────────┘ └──────────────┘
```

## Principio chiave: i numeri li calcola il codice, l'AI interpreta

1. **`analytics.py`** calcola tutte le metriche, i confronti, le baseline, gli indici, le anomalie e i pattern. È deterministico e testato.
2. Il **pacchetto di fatti** (JSON) viene passato a Claude insieme al **profilo strategico del cliente** (settore, posizionamento, target, tono, pilastri, obiettivi, temi da evitare).
3. Il prompt di sistema impone regole precise: usare solo i numeri forniti, nessuna causalità non dimostrata, citare la numerosità del campione, distinguere gli obiettivi e dare consigli specifici per il cliente.
4. L'output è vincolato a uno **schema** (Pydantic + structured outputs). Se l'AI non è disponibile, il sistema genera testi con regole deterministiche e lo segnala nel report.
5. I report per il cliente nascono **sempre in bozza**. Il team può modificare i testi, poi li approva. Solo dopo l'approvazione il report si può inviare, e da quel momento non si può più sovrascrivere.

## Metriche e formule

| Indicatore | Formula |
|---|---|
| Interazioni | `total_interactions` di Meta, altrimenti like + commenti + salvataggi + condivisioni |
| **Engagement rate** (principale) | interazioni / copertura × 100 |
| ER su follower | interazioni / follower alla pubblicazione × 100 (solo per benchmark di mercato) |
| Tasso di interesse | (salvataggi + condivisioni) / copertura × 100 |
| Tasso visite profilo | visite al profilo / copertura × 100 |
| Tasso di conversione (proxy) | (nuovi follow + click link in bio) / copertura × 100 |
| **Indice** | valore / mediana del cliente per lo stesso formato (ultimi 90 giorni) × 100 |
| Indice complessivo | media geometrica degli indici disponibili (un singolo picco non domina) |
| ER di periodo | interazioni del periodo / copertura deduplicata del periodo (oppure media degli ER giornalieri, dichiarata nel report) |

**Cinque obiettivi**, mai solo le views: *Visibilità* (copertura), *Interazione* (ER), *Interesse* (salvataggi + condivisioni), *Visite al profilo*, *Conversione* (proxy).

**Confronto "a parità di età"**: il sistema salva snapshot delle metriche di ogni contenuto nel tempo. Un Reel di 24h viene confrontato con gli altri Reel *a 24h*, non con i loro valori finali. Finché lo storico degli snapshot non è sufficiente, il confronto usa i valori finali ed è dichiarato "prudente".

**Anomalie**: z-score robusto (mediana e MAD) sui 28 giorni precedenti. Scatta un alert solo con |z| ≥ 3, variazione ≥ 30% e volumi significativi.

**Apprendimento per cliente** (`learn_patterns`): per ogni caratteristica (formato, tipologia, rubrica, argomento, hook, stile, persone, CTA, giorno, fascia oraria, durata, lunghezza della didascalia) e per ogni obiettivo, il sistema confronta la mediana del gruppo con quella degli altri contenuti. Riporta lo scarto, il numero di contenuti e un livello di confidenza (*forte* / *moderata* / *indicativa*). I pattern si aggiornano a ogni ciclo man mano che il cliente pubblica, e sono sempre presentati come correlazioni.

**Confronto tra clienti**: solo indicatori normalizzati (percentuali, tassi, indice "momentum" rispetto alla norma del cliente stesso). Gli account piccoli non vengono penalizzati.

## Modello dati

`Client` (profilo strategico) → `IgAccount` (token cifrato, stato, metriche disponibili) → `AccountDailyMetric` (una riga per giorno) e `Media` → `MediaInsightSnapshot` (serie temporale) e `MediaTags` (classificazione AI o manuale). Inoltre: `PeriodMetric` (copertura deduplicata), `Report` (dati, testi, stato di approvazione), `Alert`, `SyncRun` (log), `OAuthState`, `User`.

Per aggiungere un cliente non serve modificare il codice: basta crearlo dalla dashboard, generare il link e inviarlo.
