<img src="icons/logo.png" alt="Nexus Tablet Charge" width="360">

# Nexus Tablet Charge

Gestione del ciclo di carica dei tablet a muro in Home Assistant, configurabile
interamente dall'interfaccia. Serve a non lasciare un tablet perennemente
attaccato al caricatore.

## Perché

Una cella al litio tenuta stabilmente al 100% invecchia molto più in fretta di una
che lavora in una banda intermedia. Su un tablet incassato a muro, sostituire la
batteria significa smontare il pannello: conviene evitare di doverlo fare.

Questa integrazione tiene la batteria fra due soglie — sotto la minima accende il
caricatore, sopra la massima lo spegne — comandando l'uscita elettrica a cui è
collegato il caricabatterie.

## Requisiti

- **Companion app di Home Assistant** installata sul tablet, con i sensori di
  batteria abilitati in *Impostazioni app → Sensori*. È l'unica fonte del livello
  di carica: senza, l'integrazione non ha nulla da leggere.
- Per la **sonda batteria** (dalla 1.2.0): notifiche della companion app permesse sul
  tablet e, su iPad, **Accesso Guidato** attivo. Vedi [La sonda batteria](#la-sonda-batteria).
- Un'uscita comandabile (`switch` o `light`) che alimenta il caricatore.
- Home Assistant 2024.12 o superiore.

> Su iPad: la companion app è l'unica strada. Fully Kiosk Browser non esiste per
> iOS, e Safari non pubblica sensori verso Home Assistant.

## Installazione via HACS

1. In **HACS** — da Home Assistant 2026.11 si chiama **Marketplace**, in *Impostazioni* — cerca **Nexus Tablet Charge** e installala
2. **Riavvia Home Assistant**
3. **Impostazioni → Dispositivi e servizi → Aggiungi integrazione → Nexus Tablet Charge**

> Per provare una versione non ancora pubblicata si può aggiungere questo repository a mano, come *repository personalizzato* di categoria **Integration**: `https://github.com/Pacco24626/nexus_tablet_charge`

## Configurazione

1. **Nome gruppo** — puoi creare più gruppi se gestisci impianti diversi.
2. **Tablet** — nome, sensore batteria, uscita del caricatore, soglie. La spunta
   *"Aggiungi un altro tablet"* ricicla lo step: nessun limite al numero di tablet.
3. **Protezioni** — soglia critica, ore di silenzio prima del fail-safe e ore di carica
   in fail-safe ogni 24 ore (2 di default).
4. **Sonda batteria** — accesa di default: minuti fra due sonde e fascia notturna.

Tutto rimodificabile da **Configura** senza reinstallare.

## Entità generate

Per ogni tablet:

| Entità | Descrizione |
|---|---|
| `number.<tablet>_soglia_di_ricarica` | Sotto questo livello il caricatore si accende |
| `number.<tablet>_soglia_di_stop` | Sopra questo livello si spegne |
| `switch.<tablet>_gestione_carica` | Spento, l'integrazione non tocca il caricatore |
| `button.<tablet>_carica_ora` | Carica fino alla soglia di stop, poi torna al ciclo |
| `sensor.<tablet>_stato` | `charging` / `discharging` / `critical` / `forced` / `failsafe` / `failsafe_pause` / `disabled` |

Più, per il gruppo, `sensor.<gruppo>_stato`, che porta negli attributi la mappa
completa usata dalla card.

## Le tre protezioni

**Banda morta.** Fra le due soglie lo stato del caricatore viene mantenuto, non
ricalcolato. È ciò che impedisce al relè dell'attuatore di ticchettare avanti e
indietro sul valore di soglia. Prima di ogni comando si verifica che lo stato
debba cambiare davvero.

**Soglia critica.** Sotto il livello critico si carica comunque, ignorando ogni
altra condizione tranne la disabilitazione manuale.

> **Su iPad il livello va a passi del 5 %.** Da iOS 17 il sistema dà alle app la
> batteria arrotondata al 5 % più vicino (79 diventa 80), e la companion app manda
> quello. Le soglie quindi scattano su multipli di 5: con 80 la presa si stacca
> quando iOS dice 80, cioè con un livello vero fra circa 77,5 e 82,5. Una soglia non
> multipla di 5 equivale al multiplo successivo nel verso del confronto.

**Fail-safe sul sensore.** Se il sensore diventa non disponibile, o smette di
riportare per più delle ore configurate, il caricatore **viene acceso** e arriva una
notifica. È deliberato: il modo peggiore di sbagliare è lasciare il caricatore
spento non sapendo a che punto è la batteria, perché il tablet si scarica, muore, e
il pannello a muro resta nero finché qualcuno non se ne accorge. La notifica viene
ritirata da sola quando il sensore torna a parlare.

**Ma non per sempre** (dalla 1.2.0). In fail-safe il caricatore resta acceso al massimo per
le ore di carica configurate (2 di default), poi si spegne e lo stato diventa
`failsafe_pause`. Se il dato continua a mancare, si riaccende per altrettante ore ogni 24,
contate dall'inizio del fail-safe. Un iPad senza dati di solito dorme a schermo spento e
consuma poco: perde qualche punto al giorno, e due ore di carica al giorno lo coprono con
margine, senza lasciare la presa accesa per giorni. Appena arriva un dato si torna alle
soglie, e il prossimo fail-safe riparte con le ore intere. Il conteggio sopravvive al
riavvio di Home Assistant e alla ricarica della voce; **Carica ora** lo fa ripartire da
adesso. In pausa una presa accesa a mano viene rispenta entro 5 minuti: per caricare
subito c'è **Carica ora**, per comandarla a mano si spegne la gestione. Negli attributi di
`sensor.<tablet>_stato`, a fail-safe in corso, `failsafe_since` è l'inizio del conteggio
delle ore di carica (lo sposta **Carica ora**) e, in pausa, `failsafe_next_charge` dice
quando si riaccende. Con 24 ore il caricatore resta acceso, come nella 1.1.2.

Attenzione ai tablet a **schermo sempre acceso**: un tablet Android in kiosk, che manda i
sensori anche in background, o qualunque tablet acceso la cui app ha perso il collegamento
con Home Assistant (rete, URL, accesso revocato) o ha il sensore di batteria spento. Lì un
fail-safe non vuol dire tablet addormentato, e due ore di carica al giorno non bastano: la
notifica di fail-safe va presa sul serio, o le ore alzate (24 = sempre acceso).

Dalla 1.2.0, prima di accendere si chiede il dato al tablet con la
[sonda batteria](#la-sonda-batteria): il fail-safe scatta solo se non risponde. Di notte,
con la sonda accesa, un dato che invecchia di notte non lo fa scattare (vedi sotto).

## Tarare `stale_hours` sul campo

Su iOS il sistema sospende le app in background: quando lo schermo del tablet è
spento, i sensori della companion app si aggiornano molto più di rado. Se la
cadenza reale supera le ore configurate, il fail-safe scatta di continuo e il
caricatore resta acceso in permanenza — cioè esattamente ciò che si voleva evitare.

Sul tablet servono **Aggiornamento app in background** attivo e permesso di
posizione **"Sempre"**. Poi tieni d'occhio per un giorno la cronologia del sensore
di batteria: se vedi buchi da quattro o cinque ore, alza `stale_hours` di
conseguenza. Il parametro esiste per questo.

Con la sonda accesa il problema si riduce: a dato vecchio si sveglia il tablet invece
di accendere subito il caricatore. `stale_hours` resta la soglia oltre la quale si
chiede, e quella del fail-safe quando la sonda non ha risposta.

## La sonda batteria

A schermo spento iOS sospende la companion app, e il livello di batteria può restare
fermo per ore. Due cose vanno storte: il fail-safe scatta su un dato solo vecchio, e a
caricatore acceso nessuno vede la batteria passare la soglia di stop, così la presa
resta alimentata.

La sonda è una notifica **muta** mandata alla companion app del tablet. Su un iPad in
Accesso Guidato accende lo schermo e porta l'app in primo piano: l'app rimanda subito i
sensori, batteria compresa. Appena arriva la risposta, o dopo un minuto senza, la notifica
viene tolta.

Quando parte:

- **Prima del fail-safe.** Se il dato è più vecchio delle ore configurate, o il sensore
  non è disponibile, si chiede prima di accendere. Se la risposta arriva entro un minuto,
  si decide sul livello vero.
- **A caricatore acceso.** Se il dato ha più dei minuti configurati (60 di default),
  parte una sonda: sopra la soglia di stop la presa si stacca.
- **Mai nella fascia notturna** (22–7 di default, al massimo 12 ore). Se il tablet ha
  mandato il livello poco prima della notte (al più 3 ore prima), che il dato invecchi
  vuol dire solo che dorme: niente fail-safe, per un dato vecchio il caricatore non si
  spegne, e decide la prima sonda del mattino. «Carica ora», la soglia di ricarica e il
  livello critico valgono anche di notte, sull'ultimo livello noto. Il fail-safe scatta
  come sempre se il sensore non è disponibile, se il dato era già vecchio la sera, se è
  il valore rimesso da Home Assistant al riavvio o se la sonda non si può mandare. I dati
  che il tablet manda da solo contano anche di notte.

Dopo una sonda senza risposta la prossima aspetta l'intervallo configurato: niente
raffiche, e nel frattempo vale il fail-safe. Se invece dopo l'ultima sonda il tablet ha
mandato un dato, quando quel dato torna vecchio si chiede subito.

Si spegne da **Configura → Sonda batteria**. Spenta, l'integrazione aspetta i dati che il
tablet manda da solo, come prima della 1.2.0.

**Da dove legge il livello.** Dal sensore di batteria scelto, come sempre. Come risposta a
una sonda vale anche l'attributo `battery_level` del `device_tracker` della stessa
companion app, se arriva entro il minuto: al risveglio l'app manda anche la posizione, con
la batteria letta in quel momento. Fuori da quel minuto il tracker non conta, perché dopo
un riavvio di Home Assistant porta una batteria vecchia con l'orario di adesso. E non
sostituisce il sensore: con il sensore non disponibile vale il fail-safe, come nella 1.1.2. Da Home
Assistant 2027.1 il tracker non porta più la batteria: resta il sensore, che l'app rimanda
comunque a ogni risveglio.

**Cosa guardare.** Negli attributi di `sensor.<tablet>_stato`: `last_probe` è l'ultima
sonda, `probe_answered` vale `true` se il tablet ha risposto e `false` se non ha risposto
entro un minuto. Se la sonda non si può mandare (sensore che non è della companion app,
servizio di notifica assente, due dispositivi con lo stesso nome nell'app) lo dice una
riga nel registro, e resta il fail-safe, anche di notte.

**Limiti.**

- Serve l'**Accesso Guidato**. A iPad bloccato la notifica accende la schermata di blocco
  ma l'app resta sospesa, e non risponde. Lo stesso dopo un riavvio dell'iPad, finché
  qualcuno non rimette l'Accesso Guidato: nel frattempo vale il fail-safe.
- Le sonde contano nel limite giornaliero delle notifiche push della companion app (500
  al giorno per dispositivo), insieme a tutte le altre mandate allo stesso tablet. Con
  60 minuti e la notte di default sono al più una quindicina al giorno.
- Dopo un riavvio di Home Assistant i sensori ripristinati portano l'orario del riavvio e
  sembrano freschi: la prima sonda può arrivare fino a un intervallo più tardi, e il
  fail-safe, come nella 1.1.2, fino alle ore configurate. Per la regola della notte quei
  valori non contano, e nemmeno per un fail-safe già in corso al riavvio: quello continua,
  con il suo conteggio, finché il tablet non manda un dato nuovo.
- Servono anche lo schermo libero e le notifiche: con una custodia magnetica chiusa
  l'iPad non accende lo schermo, e la sonda non ha risposta.

## Scheda dedicata

**Dalla 1.1.0 la scheda e' dentro l'integrazione**: la serve e la registra lei come
risorsa Lovelace, con la versione nell'URL. Niente da installare a parte, niente risorsa
da aggiungere a mano, niente cache da svuotare dopo un aggiornamento.

La si aggiunge alla plancia come qualunque altra scheda, cercando *Nexus Tablet Charge*
fra le schede personalizzate. Senza, il gruppo si comanda con le schede standard.

### Chi arriva dalla 1.0.x

Se avevi installato **Nexus Tablet Charge Card** come pacchetto separato da HACS, dopo
l'aggiornamento lo stesso file risulterebbe caricato **due volte** — una dall'integrazione
e una da HACS — e il browser userebbe quello che arriva per primo. Una volta sola:

1. **Impostazioni → Plance → Risorse**: togli la riga che punta a
   `/hacsfiles/nexus_tablet_charge_card/nexus-tablet-charge-card.js`.
2. **HACS**: disinstalla *Nexus Tablet Charge Card*.
3. Ricarica la pagina.

L'integrazione lo segnala anche nel registro all'avvio, finche' la vecchia risorsa resta.
Il repository della scheda separata non viene piu' aggiornato: la versione buona e' quella
dentro l'integrazione.

## Licenza

Apache 2.0 — Copyright 2026 Automatic Systems. Vedi [LICENSE](LICENSE).
