# Report via e-mail

## Verificare il servizio

In **Impostazioni → Notifiche** seleziona **Ricontrolla il servizio email**. Il controllo non spedisce messaggi. La verifica del mittente non conferma la consegna a un destinatario.

- **Accesso negato**. L’amministratore deve verificare che la chiave SendGrid del servizio sia attiva e consenta Mail Send. Se la chiave è revocata, sostituirla nella configurazione del server.
- **Mittente non verificato**. Verificare il mittente o il dominio nell’account SendGrid utilizzato dal servizio.
- **Crediti esauriti**. Verificare il piano di invio e la data del prossimo rinnovo.
- **Controllo non disponibile**. Alcune chiavi consentono l’invio ma non la lettura delle impostazioni. Chiedere all’amministratore di verificare i permessi.

## Programmare un report

In **Performance → Esportazione**, controlla account, periodo, lingua, fuso orario e destinatari. Verifica che la programmazione sia attiva e che il servizio di generazione sia disponibile. Controlla l’esito dell’ultima esecuzione prima di riprovare.

Il riepilogo giornaliero e gli avvisi seguono le preferenze personali e le regole dedicate. Una programmazione di report è indipendente da queste impostazioni.

## Se il messaggio non arriva

Controlla i destinatari e la cartella spam. Per un invio già accettato, l’amministratore può verificare la consegna presso il provider. Se il servizio non è disponibile, consulta **Avvisi** e scarica il file direttamente da **Performance**. Anche il recupero della password via email può essere interessato. In questo caso rivolgiti a un amministratore.
