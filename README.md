# comune-padova-tracker

Script minimo che segnala le nuove pubblicazioni di **abbattimenti di alberi** del Comune di Padova
(pagina [interventi sugli alberi in area pubblica](https://www.comune.padova.it/interventi-sugli-alberi-area-pubblica)).

Gli abbattimenti si eseguono 30 giorni dopo la pubblicazione. In quel periodo si può inviare una contro-perizia via PEC a
verde@pec.comune.padova.it, quindi è utile sapere subito quando compare una riga nuova.

## Uso

```sh
python3 abbattimenti.py              # scarica, confronta con abbattimenti.json, stampa le differenze e salva
python3 abbattimenti.py --dry-run    # come sopra ma senza salvare
python3 abbattimenti.py --from-file pagina.json   # usa un JSON dell'API salvato (test offline)
python3 abbattimenti.py --db altro.json
```

Serve solo Python 3 con la libreria standard.

Codici d'uscita: `0` nessuna modifica, `1` modifiche trovate, `2` errore. Errore vuol dire problema di rete, oppure 0 righe lette, oppure meno della metà di quelle salvate. In caso di errore lo stato **non** viene sovrascritto.

Esempio di output:
```
+ NUOVA   [aree_verdi] 2026-12-03  Abbattimenti (tabella pubblicata in data 3/12/2026)  -> https://…/abbattimenti%203%20dicembre%202026.pdf
~ MODIF.  [stradali] 2026-10-21  …
          date: '2026-10-21' -> '2026-10-22'
- RIMOSSA [stradali] …
```

## Da dove arrivano i dati

Il sito è un'app Angular: l'HTML della pagina è vuoto. Il contenuto si legge dall'API JSON pubblica di Drupal:

```
https://www.comune.padova.it/api/entity?path=/interventi-sugli-alberi-area-pubblica
```

L'HTML si trova in `data.information_partials[*].text_body.processed` e ha due tabelle,
**ELENCO ABBATTIMENTI ALBERATURE STRADALI** e **… IN AREE VERDI**. Ogni riga è una pubblicazione: la prima colonna contiene il link alla tabella e la data, la seconda il link alla relazione.

## Formato di `abbattimenti.json`

```json
{
  "page_changed": "2026-12-17T14:48:24+00:00",
  "fetched_at": "2026-12-28T14:12:00+00:00",
  "rows": [
    {
      "id": "<url tabella, oppure url relazione, oppure hash>",
      "section": "stradali | aree_verdi",
      "label": "Abbattimenti alberi (tabella pubblicata in data 21/10/2026)",
      "date": "2026-10-21",
      "republished": false,
      "tabella_url": "https://…pdf",
      "relazione_url": "https://…pdf"
    }
  ]
}
```

## Prossimi passi possibili
- Seguire anche le pagine d'archivio 2025 e 2024.
- Scaricare i PDF nuovi ed estrarre i singoli alberi (via, specie, cartellino).
- Avvisi Telegram o email, e un'esecuzione automatica con cron o GitHub Actions.
