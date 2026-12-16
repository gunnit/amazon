# Automazioni Ads · prova locale

La pagina mostra come valutare una proposta per Sponsored Products in euro. Le modifiche restano in due tabelle dedicate. Nessuna approvazione, regola o annullamento invia richieste di modifica ad Amazon. Le campagne, i report e le statistiche dell’applicazione restano invariati.

## Preparare la demo isolata

1. Integrare anche il commit di collegamento. Sul database della demo applicare la migrazione Alembic `053_ads_review`, che parte da `052_vendor_insights`. Se altri rami aggiungono migrazioni, verificare che esista una sola testa prima di eseguire `alembic upgrade head`.
2. Avviare il backend con `ADS_AUTOMATION_REVIEW=true`. Avviare Vite o compilare il frontend con `VITE_ADS_AUTOMATION_REVIEW=true`. Entrambe le opzioni sono disattivate per impostazione predefinita.
3. Accedere come amministratore di un’organizzazione con almeno un account Amazon attivo. Per l’esempio basta un account locale senza credenziali Ads. Gli altri membri possono leggere il risultato.
4. Aprire **Automazioni Ads** nella barra laterale oppure `/ads-automation`. Scegliere l’account e poi **Esempio**. L’ambiente di prova e i dati importati hanno registri indipendenti.

Non serve attivare lo scheduler generale per la presentazione. Lasciarlo spento nella demo isolata evita di avviare anche gli altri lavori dell’applicazione. In questo caso una regola viene valutata una sola volta all’approvazione. Usare **Disattiva regola** o **Registro** per rimuoverla. L’avvio successivo dello scheduler non rende ricorrente una prova singola.

## Percorso di verifica

- Sulla campagna attiva lasciare ROAS 4 oppure scegliere ACoS 25% e salvare. I risultati provengono da 14 giorni di clic con finestra di attribuzione conclusa. L’esempio mostra un aumento da 0,80 € a 0,88 €, una riduzione da 0,70 € a 0,63 € e una parola chiave con soli 14 clic che resta invariata.
- Con **Valuta** controllare motivazione, ASIN, ID e prezzo. **Approva in prova** aggiorna la proiezione. In **Registro** annullare la modifica e verificare il ritorno al prezzo iniziale.
- In **Fasce orarie** confrontare la mezzanotte con le ore serali, selezionando le barre. Impostare per esempio la pausa dalle 00:00 alle 02:00 di venerdì nel fuso Europe/Rome. Per vedere un cambiamento immediato scegliere il giorno e l’ora in corso. Controllare l’anteprima e approvare. Disattivare la regola per provarne una diversa.
- Nella campagna in pausa provare **Riattiva**. Sulla campagna attiva provare una modifica temporanea dell’offerta del −10%. Gli intervalli che superano la mezzanotte seguono il giorno di inizio.
- Tornare ad **Account**. Le campagne prive di dati adeguati mostrano le informazioni mancanti. Per una verifica con dati propri seguire la [guida alle esportazioni](ads-automation-import.md).

## Criteri e limiti della prova

Il calcolo confronta il rapporto fra vendite attribuite e spesa totali con l’obiettivo. Per ACoS espresso in percentuale l’obiettivo ROAS equivalente è 100 diviso ACoS. Entro il 10% dall’obiettivo l’offerta resta invariata. Oltre quella soglia la variazione è metà dello scostamento relativo, ridotta in proporzione ai clic sotto i 100 e limitata al 10%. Le variazioni sono arrotondate verso il prezzo di partenza. Servono almeno 30 clic e 5 € di spesa. Sono limiti prudenziali della prova, da calibrare con i responsabili delle campagne.

- Un’offerta richiede storico coerente, una sola associazione ASIN per gruppo, un ID stabile, limiti rispettati e spazio di spesa per almeno un clic. Massimo tre approvazioni di offerte per campagna in 24 ore. L’annullamento non libera la quota. Nessuna variazione si accumula sulla stessa parola chiave senza ripristino o nuovi dati.
- Le anteprime valgono cinque minuti e sono vincolate all’operatore, all’account, all’autorizzazione, alla campagna e alla revisione. L’approvazione ripete i controlli sotto lock. Il registro conserva l’azione, l’autore, l’orario e i dati della proposta.
- Con lo scheduler dell’applicazione già attivo, il controllo avviene ogni minuto. Al massimo una regola per campagna, valida sette giorni, variazione temporanea massima ±15%. Il sistema ricontrolla i permessi e conserva il valore di partenza. Se la spesa o lo stato sono scaduti il ripristino automatico resta in attesa. Una conferma esplicita può sempre rimuovere la proiezione locale.
- Lo stato e la spesa importati richiedono un aggiornamento entro 15 minuti. Le fasce orarie richiedono anche 168 ore complete da [Amazon Marketing Stream](https://advertising.amazon.com/library/guides/amazon-marketing-stream). I dati sintetici dell’esempio si aggiornano a ogni valutazione. Nessuna ora è ricostruita dagli ordini retail.

La soglia di spesa limita le proposte. Non garantisce il costo finale di una campagna Amazon. Per interventi reali occorrono ancora acquisizione autenticata e continua delle osservazioni, riconciliazione dei report, verifica delle autorizzazioni e delle operazioni Ads supportate, verifica del budget effettivo, gestione delle risposte parziali e rilettura prima e dopo ogni intervento. Non esiste un’opzione per attivare le scritture Amazon in questa versione.

## Verifiche ripetibili

Da `backend`, utilizzare un PostgreSQL locale di prova già migrato, impostare `ADS_AUTOMATION_TEST_DATABASE_URL` sul relativo URL locale ed eseguire `python -m pytest -q tests/test_ads_automation_api.py tests/test_ads_automation_daypart.py tests/test_ads_automation_optimizer.py tests/test_ads_automation_reports.py tests/test_ads_automation_review.py tests/test_ads_automation_wiring.py`. I test API vengono saltati in assenza della variabile. Gli altri test non richiedono credenziali né richieste ad Amazon.

Da `frontend`, eseguire `npm run build` e `npm run check:i18n`. Per i test browser avviare Vite su localhost porta 5173 e usare `npx playwright test ads-automation.spec.ts`. Impostare la stessa opzione `VITE_ADS_AUTOMATION_REVIEW` in entrambi i processi. Ripetere con l’opzione disattivata per verificare l’assenza della voce di navigazione e della pagina. Le risposte API del test browser sono simulate.
