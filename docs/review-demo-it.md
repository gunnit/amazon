# Prova locale con dati simulati

**Prima scelta** · Confronta i dati reali con i report Amazon dello stesso account, marketplace e periodo. Mostra le lacune come tali. Per una prova con dati simulati usa l’ambiente locale qui sotto. Tutti gli importi di questa guida sono simulati.

## Apertura e arresto

1. Apri [Panoramica · periodo completo](http://127.0.0.1:8188/performance?tab=overview&demo=full). L’accesso è automatico. Cerca la fascia marrone **DEMO LOCALE** e l’account **DEMO Seller IT**. Se il sito è spento, fai doppio clic su [review-demo.cmd](../review-demo.cmd) nella cartella del progetto. Al messaggio `Uvicorn running`, apri di nuovo il collegamento. Il primo avvio può richiedere circa un minuto.
2. Non inserire credenziali o dati cliente. La demo simula anche la validazione Amazon. Collegamento, invio, approvazione del catalogo e pianificazione dei report sono bloccati. Puoi provare l’approvazione Ads sulle due campagne di esempio. Le modifiche restano nella sessione locale.
3. Per azzerare le prove, chiudi con **Ctrl+C** nella finestra di avvio o esegui `.\review-demo.cmd --stop` nella cartella del progetto. Aspetta l’arresto del server e riavvia. I dati della sessione sono temporanei. Gli export già scaricati restano sul PC.

## Percorso guidato · 10 minuti

| Minuti | Dove andare | Cosa verificare insieme |
|---|---|---|
| 0–2 | [Panoramica](http://127.0.0.1:8188/performance?tab=overview&demo=full) · 1 ottobre – 16 dicembre 2026 | 77 giorni su 77. Vendite 211.331,40 €, di cui 48.154,70 € attribuiti alle Ads (22,79%) e 77,21% di organico stimato. Spesa 11.707,44 €, TACoS 5,54%, ACoS 24,31%, ROAS 4,11×. I 10.046 ordini Seller sono raggruppati per ora di Roma. |
| 2–3 | [Storico incompleto](http://127.0.0.1:8188/performance?tab=overview&demo=partial) | Nel primo trimestre 2024 le vendite coprono 91 giorni. Mancano di proposito i report Sponsored Products di gennaio. I rapporti usano i 60 giorni dal 1° febbraio al 31 marzo. In fondo a **Panoramica** espandi **Copertura dello storico**, **DEMO Seller IT** e **SP · ASIN**. Verifica la richiesta di un export dal 1° al 31 gennaio. |
| 3–4 | [Ads vs Organico](http://127.0.0.1:8188/performance?tab=ads-vs-organic&demo=full) | Apri la campagna **Utensili**, poi **Prodotti pubblicizzati**, **Parole chiave**, **Storico** e **Per giorno**. Distingui la parola chiave acquistata dalla ricerca dell’utente. Il dettaglio delle 77 giornate è impaginato. |
| 4–5 | **Analisi Resi** e **Per ASIN** | Il Seller ha 260 resi con motivazione. Dal filtro account togli il Seller e seleziona solo **DEMO Vendor IT**. Verifica i 77 resi senza causale, tre SKU e una riga senza SKU, con ACoS e ROAS calcolati sui dati a 14 giorni. Controlla **Inventario**. |
| 5–6 | [Esportazione](http://127.0.0.1:8188/performance?tab=export&demo=full) | Verifica date e account nel riquadro **Report cliente · PowerPoint**. Scarica e apri il file. Confronta KPI e filtri con la schermata. Mostra salute del catalogo, termini di ricerca e concorrenti. Apri **Programma questo PowerPoint** e annulla. Raccogli le differenze rispetto al modello concordato. |
| 6–8 | [Catalogo](http://127.0.0.1:8188/catalog) → **Aggiornamento massivo** | Seleziona **DEMO Seller IT** e cerca **pasta senza glutine** nei **Nuovi articoli**. Scegli **PASTA**, scarica il modello, compila la seconda riga come sotto e ricarica. Deve esserci una richiesta da approvare, senza invii. |
| 8–10 | [Automazioni Ads](http://127.0.0.1:8188/ads-automation?demo=full) | Prova un’offerta e una fascia oraria con le istruzioni qui sotto. Verifica chi dovrà approvare le proposte. |

### Riga Excel di esempio

| sku | product_type | item_name | brand | item_weight.value | item_weight.unit |
|---|---|---|---|---:|---|
| DEMO-GF-001 | PASTA | Penne di riso senza glutine 500 g | DEMO | 500 | grams |

Prima prova con l’unità mancante per vedere l’errore. Poi usa **grams** dal menu. La tipologia e lo schema di prova sono sintetici. Per un account reale occorre controllare quali tipi e campi restituisce Amazon Italia per il venditore autorizzato.

### Offerte e fasce orarie in prova

Apri [Automazioni Ads](http://127.0.0.1:8188/ads-automation?demo=full). Qui le due campagne di esempio hanno uno storico simulato proprio, datato rispetto al giorno della prova e separato dai dati della Panoramica. Il caricamento di dati Ads esterni è bloccato.

1. In **Borracce termiche · Italia** lascia il ROAS obiettivo a 4×. Per **borraccia termica** verifica 112 clic, ROAS 6× e aumento da 0,80 € a 0,88 €. Il termine **borraccia sport** resta invariato perché ha solo 14 clic.
2. Scegli **Valuta**. Controlla offerta, ASIN e ID nella proposta, poi **Approva in prova**. In **Registro** scegli **Annulla operazione** e **Conferma annullamento**. Mostra il ripristino in **Offerte**.
3. In **Fasce orarie** confronta le barre delle 00 e delle 19. Il grafico usa le ultime 168 ore complete di dati Ads simulati. Per provare la pausa, lascia selezionato il giorno corrente. Imposta come inizio l’ora in corso a Roma e come fine l’ora successiva. Scegli **Metti in pausa**, **Verifica regola**, **Approva in prova**. La campagna passa a **In pausa**.
4. Seleziona **Disattiva regola** e **Approva in prova** per tornare ad **Attiva**. La verifica avviene solo all’approvazione. La demo non esegue attività automatiche né invia richieste ad Amazon. Per ripetere l’intero percorso, riavvia la demo.

## Decisione prima della presentazione

- [ ] **Dati reali** · Confermati account, autorizzazioni, valuta, date, SKU e confrontabilità. Il totale Ads è verificato anche per ASIN e campagna, con attribuzione Seller a 7 giorni e Vendor a 14.
- [ ] **Demo locale** · Se i dati reali sono incompleti o riservati, dichiarare la simulazione prima di condividere lo schermo. Chiudere le altre schede e verificare la fascia DEMO. Provare i due periodi, scaricare il file e validare una riga senza approvarla.
- [ ] **Stop** · Interrompere se appaiono nomi cliente reali nell’ambiente simulato, se manca la fascia oppure se nell’export di prova manca il marchio DEMO. Non presentare una validazione simulata come conferma di Amazon.

## Riproduzione tecnica

Sul PC preparato per la prova, `.\review-demo.cmd` usa l’ambiente virtuale Python del backend e PostgreSQL nella cartella locale `backend/var/review/postgres` esclusa da Git.

Su un altro PC Windows, installa Python 3.11 e le dipendenze di `backend/requirements.txt` nell’ambiente `backend/.venv`. Esegui `npm ci` in `frontend`. Scarica la distribuzione completa di [PostgreSQL 16 per Windows](https://www.postgresql.org/download/windows/) con i fusi UTC ed Europe/Rome. Per l’avvio dal file CMD, copia `bin`, `lib` e `share` in `backend/var/review/postgres` oppure aggiungi la cartella `bin` al PATH. In alternativa, dalla radice del progetto e con l’ambiente virtuale attivo, esegui `python backend/scripts/review_demo.py --pg-bin "<cartella bin PostgreSQL>"`.

Lascia libere le porte locali 8188 e 55418. La demo crea un cluster privato, applica le migrazioni e genera nuovi dati di prova. Ignora le configurazioni applicative esistenti, limita le connessioni alla base dati locale e lascia disattivate le attività pianificate. L’avvio abilita `ADS_AUTOMATION_REVIEW`, `VITE_ADS_AUTOMATION_REVIEW` e `VITE_ADS_AUTOMATION_EXAMPLE_ONLY` solo per questa istanza e la sua build locale. Evita di pubblicare questa anteprima su una rete condivisa.
