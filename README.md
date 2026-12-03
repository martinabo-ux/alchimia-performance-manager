# Alchimia Social Media Performance Manager

Lo strumento interno di **Alchimia Studio** per analizzare gli account Instagram dei clienti. Raccoglie i dati tramite le API ufficiali Meta, li analizza come farebbe un social media analyst e content strategist, e produce:

* un **riepilogo operativo quotidiano** con commenti interpretativi, anomalie e opportunità;
* un **report settimanale** per cliente (andamento, contenuti, classifiche, analisi strategica, consigli operativi);
* un **report mensile per il cliente** in PDF, con approvazione obbligatoria prima dell'invio;
* un'**analisi strategica interna** e le **raccomandazioni per il PED** del mese successivo;
* una **dashboard** multi-cliente con storico, alert e confronto equo tra clienti.

## Documentazione

| Documento | Contenuto |
|---|---|
| [docs/01_ANALISI_TECNICA_API_META.md](docs/01_ANALISI_TECNICA_API_META.md) | **Fase 1**: dati realmente disponibili, permessi, limiti, cosa manca e alternative adottate |
| [docs/02_ARCHITETTURA.md](docs/02_ARCHITETTURA.md) | **Fase 2**: tecnologie, costi, formule delle metriche, motore di analisi |
| [docs/03_GUIDA_COLLEGAMENTO_E_TEST.md](docs/03_GUIDA_COLLEGAMENTO_E_TEST.md) | **Fasi 4–6**: app Meta, installazione, test su account reale, estensione, automazioni |
| [docs/04_PUBBLICAZIONE_RAILWAY.md](docs/04_PUBBLICAZIONE_RAILWAY.md) | Pubblicazione online su Railway, passo per passo |

## Avvio rapido (sviluppo)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # per lo sviluppo bastano SECRET_KEY e (opzionale) ANTHROPIC_API_KEY
.venv/bin/python -m app.cli create-user tu@alchimia-studio.com
.venv/bin/python -m app.cli demo   # opzionale: cliente DIMOSTRATIVO con dati simulati, etichettato come tale
.venv/bin/python -m app.cli serve  # http://localhost:8000
```

Produzione: `docker compose up -d` (vedi guida, sezione B).

## Test

```bash
.venv/bin/python -m pytest -q
```

La suite (38 test) usa un **simulatore della Graph API** che riproduce i formati di risposta e gli errori reali di Meta. Copre: OAuth e rinnovo token, paginazione, retry e rate limit, metriche non supportate, sincronizzazione completa e idempotente, formule, anomalie, apprendimento dei pattern, generazione dei report e dei PDF, flusso di approvazione, CSRF, onboarding del cliente, callback di cancellazione dati.

## Struttura

```
app/
  meta/        client Graph API, OAuth, catalogo metriche, simulatore (test/demo)
  services/    sync, analytics (numeri), tagging (AI), reports (AI + regole), charts (SVG), render (PDF), mailer
  jobs.py      pipeline giornaliera / settimanale / mensile
  scheduler.py worker delle automazioni
  main.py      dashboard web + pagine di collegamento cliente + callback Meta
  templates/   interfaccia e modelli dei report
tests/
docs/
```
