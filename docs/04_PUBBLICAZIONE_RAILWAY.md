# Pubblicare il tool su Railway (circa 20 minuti)

Railway prende il codice da GitHub e lo mette online con un indirizzo HTTPS. Il costo è a consumo: per questo tool è nell'ordine di 5–10 $ al mese.

1. Accedi a **railway.com** con il tuo account GitHub (*Login with GitHub*).
2. **New Project → Deploy from GitHub repo** → scegli `alchimia-performance-manager`. Se non compare: *Configure GitHub App* e dai accesso al repository.
3. Nello stesso progetto: **+ Create → Database → PostgreSQL**.
4. Clic sul servizio del tool (non sul database) → **Variables → Raw Editor**, incolla e completa:

   ```
   DATABASE_URL=${{Postgres.DATABASE_URL}}
   ENV=production
   RUN_SCHEDULER_IN_WEB=true
   RAILWAY_RUN_UID=0
   DATA_DIR=/app/data
   TIMEZONE=Europe/Rome
   ADMIN_EMAIL=la-tua-email@alchimia-studio.com
   ADMIN_PASSWORD=una-password-lunga-almeno-12-caratteri
   BASE_URL=https://DA-COMPLETARE-AL-PASSO-6
   META_APP_ID=
   META_APP_SECRET=
   ANTHROPIC_API_KEY=
   ```
   (`META_*` e `ANTHROPIC_API_KEY` si possono compilare anche dopo.)
5. Servizio del tool → **Settings → Volumes → + New Volume**, mount path `/app/data` (anteprime, PDF e chiavi di cifratura generate in automatico).
6. Servizio → **Settings → Networking → Generate Domain** (porta 8080, se richiesta). Copia l'indirizzo (es. `alchimia-performance-manager-production.up.railway.app`) e mettilo in `BASE_URL` con `https://` davanti. In alternativa usa un sottodominio vostro (*Custom Domain*, es. `report.alchimia-studio.com`).
7. Attendi il deploy (pallino verde) e apri l'indirizzo: accedi con `ADMIN_EMAIL` e `ADMIN_PASSWORD`.

Ogni modifica caricata su GitHub viene pubblicata in automatico.

**Importante:** non cancellare il volume. Contiene la chiave che cifra i token Meta: senza di essa il Business Manager andrebbe ricollegato.
