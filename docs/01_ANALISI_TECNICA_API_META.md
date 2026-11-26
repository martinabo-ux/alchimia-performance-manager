# Fase 1 — Analisi tecnica delle API Meta / Instagram

*Aggiornata a novembre 2026 · Graph API v25.0*

> **Come è stata fatta questa verifica.** La documentazione di developers.facebook.com non era raggiungibile dall'ambiente di sviluppo (rete limitata). L'analisi incrocia quindi:
> 1. fonti tecniche secondarie del 2026 (reference di aprile 2026 basata su v25.0, guide di integratori);
> 2. il changelog Meta noto (deprecazioni del 21/04/2025);
> 3. la conoscenza consolidata dell'API.
>
> I punti incerti **non sono stati dati per buoni**. Il sistema verifica a runtime, account per account, quali metriche Meta accetta davvero (capability probing, vedi §6). Il comando `python -m app.cli verify` della Fase 4 conferma il tutto sui dati reali.

## 1. Quale API usare

| | **Instagram API with Instagram Login** ✅ scelta | Instagram API with Facebook Login |
|---|---|---|
| Host | `graph.instagram.com` | `graph.facebook.com` |
| Requisiti cliente | Account Instagram **Business o Creator** | Account professionale **collegato a una Pagina Facebook** |
| Login del cliente | Credenziali Instagram | Credenziali Facebook + Pagina |
| Permessi | `instagram_business_basic`, `instagram_business_manage_insights` | `instagram_basic`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement` (+ `business_management`) |
| Token | Long-lived 60 giorni, rinnovabile | Page token / System User token (non scadono) |
| Extra | — | Business Discovery (dati pubblici di altri account), hashtag search |

**Entrambe implementate.** *Facebook Login con System User del Business Manager* è la modalità principale per l'agenzia: un solo token che non scade e la scoperta automatica di tutti i clienti. *Instagram Login* con link al cliente resta come alternativa per i clienti la cui Pagina non è nel vostro Business Manager.

**Motivazione originaria per Instagram Login:** Il collegamento per i clienti è più semplice: non serve la Pagina Facebook né l'accesso al Business Manager. I permessi sono minimi e in sola lettura. Gli insights disponibili sono gli stessi. Il codice è predisposto per aggiungere in seguito Facebook Login, se servisse Business Discovery per i benchmark sui competitor.

**Basic Display API**: dismessa a settembre 2025, non utilizzabile.

## 2. Permessi e App Review

* **Scope richiesti:** solo `instagram_business_basic` (profilo e contenuti) e `instagram_business_manage_insights` (statistiche). Nessun permesso di pubblicazione, commenti o messaggi.
* **Standard Access** (senza App Review): funziona solo con account che hanno un ruolo nell'app, cioè admin, developer o **Instagram Tester**. Va bene per la Fase 4 e per i primi clienti, che si aggiungono come tester (App roles → Instagram Testers, con invito da accettare in Instagram → Impostazioni → App e siti web).
* **Advanced Access** (per collegare qualunque cliente): richiede **App Review** dei due permessi e **Business Verification** di Alchimia Studio. Bisogna inoltre fornire un video dimostrativo del flusso e le URL di privacy policy, deauthorize e data deletion. Queste URL sono già implementate: `/privacy`, `/meta/deauthorize`, `/meta/data-deletion`. Tempi indicativi: 2–4 settimane.

## 3. Token

| Passo | Endpoint | Note |
|---|---|---|
| Autorizzazione | `https://www.instagram.com/oauth/authorize` | `response_type=code`, `scope`, `state` anti-CSRF |
| Code → token breve (1h) | `POST https://api.instagram.com/oauth/access_token` | il code va pulito dal suffisso `#_` |
| Breve → long-lived (60 gg) | `GET graph.instagram.com/access_token?grant_type=ig_exchange_token` | richiede app secret |
| Rinnovo (+60 gg) | `GET graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token` | token con almeno 24h e ancora valido |

Un token scaduto **non è recuperabile**: serve un nuovo collegamento del cliente. Il sistema rinnova automaticamente i token a 15 giorni dalla scadenza e avvisa 7 giorni prima. Se il rinnovo fallisce, segnala l'account come "Da ricollegare".

## 4. Dati recuperabili

### 4.1 Metriche account (`GET /{ig-user-id}/insights`)

| Richiesta del brief | Metrica API | Stato | Note |
|---|---|---|---|
| Visualizzazioni totali | `views` | ✅ | `metric_type=total_value`, `period=day` |
| Copertura | `reach` | ✅ | **Non sommabile tra giorni**: per settimana e mese chiediamo il valore deduplicato del periodo |
| Impression | `impressions` | ❌ **Dismessa** | Deprecata il 21/04/2025 per tutte le versioni e sostituita da `views`. In UI e report compare come "n/d – metrica dismessa da Meta" |
| Interazioni | `total_interactions` | ✅ | |
| Mi piace / Commenti / Salvataggi / Condivisioni | `likes`, `comments`, `saves`, `shares` | ✅ | breakdown per `media_product_type` |
| Visite al profilo | `profile_views` | ⚠️ **Incerta** | Assente dalle reference 2026 consultate. Se Meta la rifiuta, si usa la somma di `profile_visits` dei contenuti (feed e storie) |
| Click su link/pulsanti | `profile_links_taps` | ✅ | |
| Nuovi follower | `follower_count` | ✅ con limiti | Time series, **solo ultimi 30 giorni**, solo account con **100+ follower**. Per date più vecchie si usa `follows` |
| Follower persi | `follows_and_unfollows` (breakdown `follow_type`) | ✅ | FOLLOWER = follow, NON_FOLLOWER = unfollow (semantica da confermare in Fase 4: `verify` la confronta con la variazione reale) |
| Crescita netta | — | ✅ calcolata | Differenza tra snapshot giornalieri di `followers_count`. Lo storico precedente al collegamento è ricostruito a ritroso e marcato come *stimato* |
| Account con interazioni | `accounts_engaged` | ✅ | |
| Pubblico (età, città, genere) | `follower_demographics`, `engaged_audience_demographics` | ✅ | Non ancora usate nei report (estensione prevista) |

**Limiti:** finestra massima di 90 giorni per richiesta, conservazione Meta di 2 anni, dati consolidati con un ritardo fino a 48h. Per questo il sistema riscarica sempre gli ultimi 3 giorni. I giorni "Meta" seguono il fuso del Pacifico (`end_time` 07:00/08:00 UTC), quindi i valori giornalieri possono differire leggermente da quelli mostrati in app.

### 4.2 Metriche contenuto (`GET /{ig-media-id}/insights`)

| Metrica | Feed / Carosello | Reel | Storia |
|---|---|---|---|
| `views` | ✅ | ✅ | ✅ |
| `reach` | ✅ | ✅ | ✅ |
| `likes`, `comments`, `saved` | ✅ | ✅ | — |
| `shares` | ✅ | ✅ | ✅ |
| `total_interactions` | ✅ | ✅ | ✅ |
| `profile_visits`, `follows`, `profile_activity` (click link in bio, ecc.) | ✅ | ⚠️ non documentate per i Reel | ✅ |
| `ig_reels_avg_watch_time`, `ig_reels_video_view_total_time` | — | ✅ | — |
| `replies`, `navigation` | — | — | ✅ |
| `plays`, `impressions`, `clips_replays_count`, `ig_reels_aggregated_all_plays_count` | ❌ dismesse | ❌ | ❌ |

**Limiti:** gli insights delle storie sono disponibili solo nelle 24h di pubblicazione, per questo il sistema le legge 4 volte al giorno. Le storie con meno di 5 spettatori restituiscono un errore. I contenuti pubblicati prima del passaggio ad account professionale non hanno insights. Per i caroselli gli insights sono sull'album, non sulle singole slide.

### 4.3 Campi del contenuto (`GET /{ig-user-id}/media`)

`id, caption, media_type, media_product_type, media_url, thumbnail_url, permalink, timestamp, like_count, comments_count, children`

* `media_url` **non viene restituito** per i Reel con audio protetto da copyright. L'anteprima si salva da `thumbnail_url`.
* Le URL delle immagini (CDN) **scadono**: il sistema salva una copia locale delle anteprime, che servono per dashboard e PDF.
* `like_count` viene omesso se il creator nasconde i like (si usa allora la metrica `likes` degli insights).

## 5. Cosa NON è disponibile e alternativa adottata

| Esigenza del brief | Disponibile via API? | Alternativa implementata |
|---|---|---|
| Impression | ❌ dismessa | `views` (metrica sostitutiva ufficiale) |
| **Argomento** del contenuto | ❌ | Classificazione AI (Claude) da didascalia + anteprima, correggibile a mano |
| **Hook iniziale** | ❌ (niente trascrizioni o testo a schermo) | AI dalla prima riga e dall'anteprima, più campo manuale |
| **Durata del Reel** | ❌ nessun campo `duration` | Campo manuale nella scheda del contenuto. In futuro: `ffprobe` su `media_url`, quando restituito |
| Presenza di persone / tipologia di comunicazione | ❌ | Classificazione AI con visione sull'anteprima, correggibile |
| CTA | ❌ | Euristica su parole chiave + AI |
| Conversioni / vendite | ❌ | **Proxy**: nuovi follow + click al link in bio (`profile_activity`) per contenuto. Per le vendite reali servirebbero UTM e Google Analytics o e-commerce (integrazione futura) |
| Follower persi storici | parziale | `follows_and_unfollows`. Se manca: stima = nuovi follower − crescita netta (indicata come stima) |
| Dati dei competitor | ❌ con Instagram Login | Possibile con Facebook Login + Business Discovery (solo dati pubblici) |
| Screenshot dei post | ❌ (vietato lo scraping) | Anteprima ufficiale (`thumbnail_url` / `media_url`) salvata in locale |

Nessuno scraping e nessun metodo non autorizzato: tutti i dati passano dagli endpoint ufficiali con il consenso OAuth del cliente.

## 6. Robustezza ai cambiamenti di Meta

* **Capability probing:** le metriche richieste sono in un unico catalogo (`app/meta/catalog.py`). Se Meta risponde `#100 metric not supported`, la metrica viene isolata e marcata come non disponibile per quell'account e tipo di contenuto. Le altre metriche vengono raccolte comunque. Ogni 7 giorni il sistema riprova. In *Sistema* e nella scheda cliente è visibile quali metriche ogni account fornisce davvero.
* **Valori mancanti = `None`, mai 0**: un dato assente non viene mai confuso con un risultato nullo.
* **Versione API configurabile** (`META_GRAPH_VERSION`).

## 7. Rate limit

L'Instagram Platform consente 4.800 chiamate × impression nelle 24h per account. Il fabbisogno stimato è di circa 40–80 chiamate al giorno per account (la prima importazione ~300). Il client legge gli header `X-App-Usage` e `X-Business-Use-Case-Usage`, rallenta oltre il 90% di utilizzo e ritenta con backoff esponenziale sugli errori 4, 17, 32 e 613.
