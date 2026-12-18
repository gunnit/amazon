# Limiti noti

Alcune cose non ci sono, o ci sono solo in parte. Non sono guasti: sono limiti di Amazon o scelte di perimetro. Leggere questa pagina prima di aprire una segnalazione ti risparmia tempo, e ti dà la risposta pronta quando è il cliente a chiedere.

## Verifica la copertura dei dati Ads prima di confrontare due periodi

La prima data disponibile dipende dal profilo Ads collegato, dal formato pubblicitario e dal report. Controlla che entrambi i periodi coprano lo stesso marketplace e gli stessi formati. Per alcuni giorni potresti avere i totali della campagna senza il dettaglio per parola chiave o prodotto pubblicizzato. **Se manca una riga, non puoi concludere che la spesa o le vendite siano pari a zero.**

Amazon Ads consente di recuperare fino a 24 mesi di dati giornalieri, in intervalli di massimo 120 giorni. Il recupero parte dai giorni più vecchi. I limiti condivisi tra gli account possono allungare i tempi di attesa. Puoi seguire ogni report in **Copertura dello storico**.

Per **Sponsored Products**, Amazon attribuisce le vendite su una finestra di 7 giorni per i Seller e di 14 giorni per i Vendor. I dati più recenti possono cambiare con l’arrivo di nuovi acquisti. Per **Sponsored Brands** e **Sponsored Display**, Inthezon usa i valori di attribuzione che Amazon fornisce per ciascun formato.

Per confrontare ROAS e ACoS, usa le vendite attribuite. Una campagna Vendor, per esempio, può avere vendite attribuite anche se la colonna a 7 giorni è vuota. Confronta periodi con la stessa finestra di attribuzione.

## Recensioni e valutazioni dei concorrenti

Nelle schede dei prodotti concorrenti, **valutazione in stelle** e **numero di recensioni** compaiono nella maggior parte dei casi come **N/D**.

Non è un dato mancante per errore: Amazon non fornisce queste informazioni per i prodotti di terzi. Non c'è una configurazione che le sblocchi.

Restano invece normalmente disponibili **prezzo** e **posizione di vendita** dei concorrenti, che sono i due indicatori su cui puoi lavorare davvero.

## Cosa Amazon non ci lascia verificare

Il controllo di Qualità listing è grigio («non verificabile») quando Amazon non fornisce il dato tramite le API:

- **Video**: non è esposto, quindi non è mai verificabile.
- **Testo promozionale sull'immagine principale**: non viene controllato. Sfondo bianco e riempimento sì.
- **Item highlights**: verificabili solo quando Amazon li restituisce per quella scheda.
- **Keyword backend**: leggibili solo se l'account ha accesso alla scheda (codice vendor e SKU).

Il pulsante **Verifica accesso Amazon** in Catalogo mostra cosa è disponibile per ogni account.

## Modifiche e ripristini del catalogo

- **Contenuti A+.** La protezione confronta i documenti che Amazon rende visibili per ASIN e marketplace. Le versioni approvate in passato possono avere solo il conteggio delle pubblicazioni. Approva una scansione aggiornata per iniziare a rilevare le modifiche interne ai moduli. Il ripristino avviene manualmente su Seller Central o Vendor Central.
- **Modelli NIS ufficiali di Amazon**: non ancora supportati. I nuovi articoli si validano sul tipo di prodotto Amazon (attributi obbligatori e verifica di Amazon).
- **Immagini**: si sostituiscono dall'aggiornamento massivo tramite URL, ma sugli account Vendor le rimozioni vanno fatte a mano su Vendor Central.
- **Immagini dopo una modifica accettata**: Amazon ricarica le immagini sui propri server e le pubblica con un indirizzo diverso da quello inviato. Per questo, dopo una modifica delle immagini accettata da Amazon (aggiornamento massivo, nuovo articolo o ripristino), la scansione successiva può segnalare una volta «Immagini» in Protezione contenuti. Controlla il confronto: se le immagini sono quelle giuste, un amministratore la accetta come nuovo riferimento e la segnalazione non si ripresenta.
- **Account senza accesso in scrittura** (per esempio Vendor senza codice vendor o SKU): le modifiche approvate escono come file da caricare a mano su Vendor Central.
- **Notifiche di Amazon**: non le usiamo. Il catalogo si controlla con una scansione giornaliera, quindi una modifica può essere segnalata fino al giorno dopo.

## Le funzioni di intelligenza artificiale

Alcune parti della piattaforma sono generate da un servizio esterno di intelligenza artificiale, che funziona a **crediti**:

- le raccomandazioni strategiche;
- l'analisi di mercato;
- i testi discorsivi dell'analisi di marca.

Quando i crediti finiscono, **solo queste sezioni** smettono di produrre contenuti nuovi. Continui a vedere quelli già generati, ma non se ne aggiungono.

Tutto il resto — vendite, ordini, campagne, catalogo, esportazioni — continua a funzionare normalmente. Se noti che solo queste tre sezioni si sono fermate mentre i numeri si aggiornano, il sospetto giusto sono i crediti, non un guasto.

## Quanto storico è disponibile

Dipende dal tipo di account:

| Tipo di account | Storico vendite |
| --- | --- |
| Seller Central | fino a **24 mesi** |
| Vendor Central | oltre i 24 mesi |

Il tetto dei 24 mesi sugli account Seller è imposto da Amazon: più indietro di così i dati non vengono proprio consegnati. Gli account Vendor arrivano più lontano.

Tienilo presente quando prepari confronti anno su anno: su un account Seller collegato da poco, il periodo di confronto potrebbe non esistere.
