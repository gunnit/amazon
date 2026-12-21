# Report trimestrale

Il report trimestrale è una presentazione PowerPoint (PPTX) pronta da portare al cliente: i numeri del trimestre, il confronto con il periodo precedente, un'analisi e le azioni suggerite.

## Cosa contiene

Le slide, nell'ordine:

1. Copertina, con trimestre, paesi e filtri usati.
2. Indicatori chiave: ricavi, unità vendute, spesa pubblicitaria, vendite da pubblicità, ROAS, ACoS, TACOS, tasso di reso. Ognuno è confrontato con il **trimestre precedente** e con lo **stesso trimestre dell'anno prima**.
3. Andamento mensile dei ricavi, con grafico.
4. Ricavi per ASIN, con i dieci prodotti che generano più fatturato e quelli con il calo maggiore.
5. Termini di ricerca da Brand Analytics per paese, quando disponibili.
6. Prezzo e BSR dei concorrenti monitorati, se disponibili.
7. Note sulla copertura dei dati e sulle fonti.
8. Risultati e azioni suggerite, se supportati dai dati.

## Generarlo

Da **Performance**, nel riquadro **Report trimestrale**: scegli anno, trimestre, lingua (italiano o inglese) e almeno un account; ogni account è un paese. I filtri facoltativi sono **Brand**, **Categoria** e un elenco di **ASIN** (fino a 500, uno per riga o separati da virgola). Con **Genera report trimestrale** scarichi il file. Anche la Dashboard ha ora i filtri per brand e categoria.

Per proiettare i risultati con il cliente sotto alias, attiva **Modalità presentazione**. Il file con suffisso `-presentation.pptx` contiene tre slide con periodo e paesi, KPI e copertura dei dati, andamento mensile. I filtri selezionati si applicano ai dati aggregati. I nomi dei clienti e gli identificativi dei prodotti sono esclusi dal file.

## Programmarlo

Nei report programmati scegli la frequenza **Trimestrale**: il report parte il primo giorno di ogni trimestre all'ora impostata e riguarda il trimestre appena concluso, per gli account scelti o per tutti. Il report trimestrale non si combina con gli altri report. L'invio via e-mail segue le stesse regole degli altri report programmati (vedi Report via e-mail).

## Dato effettivo o stima

Ogni cifra ha un'etichetta sulla fonte: **Dato effettivo** (report Amazon: Vendor Central, Seller Central, Amazon Ads, Brand Analytics) oppure **Stima** (previsioni, Helium 10). Oggi i numeri del report sono tutti dati effettivi. Se il trimestre non è ancora finito, la slide lo dice e usa i dati fino a oggi.

## Insight con l'intelligenza artificiale

Quando il servizio è disponibile, l’intelligenza artificiale elabora i risultati del trimestre. Se il servizio non risponde o i crediti sono esauriti, il report applica regole ai dati disponibili su ricavi, variazioni per ASIN, TACoS, concorrenti, termini di ricerca e resi.

## Dati che possono mancare

- Gli account **vendor** non hanno i termini di ricerca di Brand Analytics.
- La spesa pubblicitaria non si può calcolare con un filtro per brand o categoria.
- Gli importi di paesi con valuta diversa sono sommati senza conversione in euro.
- Prima di interpretare le variazioni di spesa o vendite, verifica la copertura dei dati Ads per ogni trimestre e formato pubblicitario (vedi Limiti noti).

Ogni mancanza è elencata nelle **Note sui dati**.
