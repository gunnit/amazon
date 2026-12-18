# Verifica dei dati Amazon

I controlli su dati reali richiedono un ambiente autorizzato con le migrazioni applicate e un collegamento all’account corretto. La [demo locale](review-demo-it.md) usa un archivio temporaneo separato. Non permette il recupero da Amazon né l’importazione di dati dei clienti.

## Controllo in app

1. In **Performance → Panoramica** seleziona un solo account, un solo mercato e il periodo da confrontare. Espandi **Copertura dello storico dal 1° gennaio 2024**. Attiva **Limita al periodo selezionato** e premi **Aggiorna copertura**. Questo controllo legge i dati locali.
2. Annota separatamente spesa osservata, giorni con righe di campagna, giorni documentati per formato e giorni con conversioni incomplete. Un report completo senza attività vale come osservazione. L’assenza del report lascia il giorno scoperto.
3. Espandi **Vendite giornaliere**, **Vendite per ASIN**, poi campagne, ASIN e parole chiave per formato. Per un intervallo **Da verificare su Amazon** l’amministratore può selezionare **Recupera** e confermare la fonte e le date esatte per una finestra. Questa azione richiede un report con i permessi già presenti e può aggiornare i dati locali. Non modifica offerte, campagne o inserzioni. Aggiorna la copertura dopo l’elaborazione. Se manca la conferma o appare un errore, controlla il profilo, il mercato e i permessi prima di riprovare.
4. Per Sponsored Products, Sponsored Brands e Sponsored Display puoi richiedere fino a [24 mesi di dati giornalieri](https://advertising.amazon.com/API/docs/en-us/guides/reporting/ads-v1/dates), fino a ieri. Il recupero manuale parte dai giorni mancanti più vecchi. Ogni richiesta copre al massimo 120 giorni per le campagne e 31 per ASIN o parole chiave. Per le vendite restano disponibili fino a due anni per Seller e quattro per Vendor, con ritardi di pubblicazione rispettivamente di due e quattro giorni. La disponibilità effettiva dipende dal profilo e dai report che Amazon restituisce.
5. Confronta solo giornate comuni. Il totale Seller usa il valore ordinato, il Vendor il valore spedito SOURCING. Per Sponsored Products l’attribuzione è a 7 giorni Seller e 14 giorni Vendor. Le quote organiche sono stime residue. Sono omesse se le vendite attribuite superano il totale o se i dati sono incompatibili. TACoS = spesa / vendite Retail, ACoS = spesa / vendite Ads, ROAS = vendite Ads / spesa. Per ASIN il perimetro pubblicitario comprende SP e SD.

## Recupero da archivio

Usa solo report originali completi per le giornate dichiarate. Conserva gli originali in un luogo autorizzato. Escludi totali mensili, righe aggregate su più profili o valute, dati stimati e giorni ricostruiti per differenza.

- In **Recupera dati da export Amazon** scegli la fonte e **Scarica intestazioni CSV**. Trasforma le colonne dell’export nel tracciato scaricato. Il file deve avere intestazioni esatte, codifica UTF-8, separatore virgola, decimali con il punto, date AAAA-MM-GG già chiuse, massimo 50.000 righe e 16 MB. Copia `account_id` e `marketplace` dalla schermata.
- **seller** e **vendor_sourcing** richiedono la riga `asin=__DAILY_TOTAL__` ogni giorno. Vendite e unità delle eventuali righe ASIN devono quadrare con il totale. Anche il conteggio Seller `order_items` deve quadrare. **vendor_sku** accetta solo corrispondenze ASIN–SKU univoche per articoli esistenti, senza sovrascrivere uno SKU diverso.
- **sp_campaigns**, **sp_advertised_product**, **sp_keyword_targeting** richiedono il profilo Ads e `window` uguale a `7d` Seller o `14d` Vendor. Inserisci vendite, unità e ordini di quella finestra. Per Vendor riporta anche `sales7d`, `units7d`, `orders7d` originali. Per **sb_campaigns**, **sb_keyword_targeting**, **sd_campaigns** e **sd_advertised_product** usa `native`. Raggruppa per giorno e campagna, aggiungendo ASIN o parola chiave e tipo di corrispondenza dove previsti.
- Solo se un report finale conferma l’assenza di attività per l’intero profilo, giorno e formato selezionati, indica `campaign_id=__EMPTY_REPORT__`. Compila account, mercato, data, valuta, profilo e finestra. Lascia vuoti tutti gli altri campi. Un report annullato o mancante non consente questa dichiarazione.
- Seleziona **Verifica file** e controlla intervallo, conteggi e giorni vuoti. La verifica esegue un’anteprima senza salvare i dati. Un amministratore può poi scegliere **Confermo i dati completi e importo** sullo stesso file. Duplicati, conflitti, profili diversi e finestre Ads o Vendor in elaborazione richiedono verifica. Aggiorna la copertura e riconcilia gli importi dopo ogni acquisizione.

Per l’operatore tecnico, dalla cartella `backend` dell’ambiente autorizzato il comando seguente mostra il piano del singolo account in sola lettura. Il parametro facoltativo `--apply` esegue il piano. I valori `retail` e `asin` sono le fonti per le vendite. Per i recuperi lunghi Seller sono disponibili da terminale anche `orders` e `returns`. Gli ordini vengono acquisiti per una giornata locale alla volta, includendo i giorni UTC necessari a coprirla. I resi verificano entrambe le fonti FBA e MFN. Controllare nuovamente le date dopo il recupero.

```powershell
python -m scripts.repair_history --organization <UUID_ORGANIZZAZIONE> --account <UUID_ACCOUNT> --source sp_campaigns --start 2024-01-01 --end 2026-12-14 --limit 1
```

## Verifiche sui dati reali

Per ogni verifica usa lo stesso account, periodo, mercato e valuta su Amazon e nell’app. Conserva gli export e gli importi di riferimento in un archivio privato.

| Controllo | Criterio |
|---|---|
| Spesa Ads | Confronta gli importi giornalieri e individua i periodi senza report. Verifica separatamente le giornate con vendite Retail e dati Ads mancanti. |
| Vendor | Verifica i permessi Retail e le corrispondenze tra SKU e ASIN. Per Sponsored Products usa la finestra di attribuzione di 14 giorni. |
| Campagne | Riconcilia spesa, clic, ordini, unità, vendite attribuite e ROAS. Confronta le viste per ASIN e parola chiave e lo storico a 7, 14 e 30 giorni. |
| Resi Seller | Verifica i flussi FBA e MFN. Se un report risulta annullato, mantieni la copertura incompleta. Controlla quantità, causali e ordini per ora locale. Tieni separati gli ordini di acquisto Vendor. |
| Nuovi articoli | Cerca un tipo di prodotto con le autorizzazioni dell’account. Verifica requisiti, campi a scelta, errori di riga e duplicati. Fermati alla richiesta da approvare. |
