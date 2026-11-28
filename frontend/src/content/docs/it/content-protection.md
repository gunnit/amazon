# Protezione contenuti

**Catalogo > Protezione contenuti** confronta ogni giorno la scheda prodotto online con la **versione approvata** dal brand e segnala quello che è cambiato senza autorizzazione.

## La versione approvata

È il contenuto di riferimento da proteggere. La imposti in due modi:

- **Approva contenuti attuali come riferimento**: il contenuto online di oggi diventa la versione approvata, per tutti i prodotti. Si salvano anche le famiglie di varianti (vedi Variazioni).
- **Aggiornamento massivo > Imposta come versione approvata**: carichi un file Excel nel formato dell'esportazione e quello diventa il riferimento. Su Amazon non cambia nulla.

Entrambe le azioni sono riservate agli **amministratori**. Prima di approvare controlla che il contenuto online sia davvero quello giusto: dove oggi è diverso dalla versione approvata finora, la sostituisce.

## Il confronto giornaliero

Con la scansione notturna (05:00 UTC, se attivata dall'amministratore della piattaforma) oppure con **Avvia scansione** si confrontano titolo, bullet point (testo e ordine), descrizione, immagini (sostituite, mancanti, riordinate), contenuti A+ e attributi. Per i contenuti A+, approva una scansione che ha letto i documenti pubblicati. Le scansioni successive rilevano modifiche a testo, immagini e ordine dei moduli anche a parità di conteggio. Una lettura A+ incompleta conserva l'ultima osservazione e le segnalazioni aperte.

Ogni differenza diventa una modifica da controllare, con il tipo di modifica: **Modificato**, **Rimosso**, **Aggiunto**, **Riordinato**. Gli stati sono:

| Stato | Significato |
| --- | --- |
| Da verificare | Rilevata, in attesa di una decisione |
| Presa visione | Vista dall'operatore |
| Ripristino richiesto | Esiste già una richiesta in Approvazioni |
| Risolta | Il contenuto online è tornato uguale alla versione approvata |

Una modifica si chiude da sola quando il contenuto torna uguale; non se ne apre una seconda per la stessa differenza. Finché la richiesta di ripristino è in Approvazioni (da verificare, validata, solo file o approvata) la modifica resta bloccata; quando la richiesta è stata inviata o si è chiusa e la scansione vede ancora la differenza, la modifica si può di nuovo accettare o ripristinare.

## Confronto affiancato

**Confronta** apre a sinistra la versione approvata e a destra quella online ora. Per i testi le parole tolte e quelle nuove sono evidenziate; per le immagini sono segnate quelle cambiate.

## Accetta o ripristina

- **Accetta come nuovo riferimento**: la modifica era voluta, il contenuto online diventa la versione approvata. Solo amministratori, perché cambia la versione approvata.
- **Ripristina**: riporta online il contenuto approvato. Non modifica nulla subito: crea una richiesta che passa da **Approvazioni** (vedi Aggiornamento massivo e approvazioni). Puoi selezionare più modifiche e ripristinarle insieme.

I **contenuti A+** non si ripristinano dalle API: li ripristini a mano su Seller Central o Vendor Central.

## Storico

**Storico** mostra tutte le versioni del contenuto di un prodotto, con le date in cui è stata vista online e le differenze tra una versione e la precedente. Una nuova versione si registra solo quando il contenuto cambia.
