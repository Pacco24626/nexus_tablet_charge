"""Controller: decide se ogni caricatore deve stare acceso o spento.

La logica e' la stessa del blueprint da cui nasce questa integrazione, con una
regola sola: la funzione che calcola lo stato desiderato e' pura e idempotente.
Qualunque evento — batteria cambiata, riconciliazione periodica, avvio di Home
Assistant, comando manuale, risposta della sonda — porta allo stesso calcolo,
quindi non esistono stati incoerenti da rimettere a posto.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_state_report_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    ATTR_TRACKER_BATTERY,
    CONF_BATTERY_ENTITY,
    CONF_CHARGER_ENTITY,
    CONF_CRITICAL,
    CONF_MAX_LEVEL,
    CONF_MIN_LEVEL,
    CONF_NIGHT_END,
    CONF_NIGHT_START,
    CONF_PROBE,
    CONF_PROBE_INTERVAL,
    CONF_STALE_HOURS,
    CONF_TABLET_ID,
    CONF_TABLET_NAME,
    CONF_TABLETS,
    DEFAULT_CRITICAL,
    DEFAULT_MAX_LEVEL,
    DEFAULT_MIN_LEVEL,
    DEFAULT_NIGHT_END,
    DEFAULT_NIGHT_START,
    DEFAULT_PROBE,
    DEFAULT_PROBE_INTERVAL,
    DEFAULT_STALE_HOURS,
    DOMAIN,
    GROUP_FAILSAFE,
    GROUP_OK,
    NIGHT_FRESH_HOURS,
    PROBE_CHANNEL,
    PROBE_INTERVAL_MAX,
    PROBE_INTERVAL_MIN,
    PROBE_MESSAGE,
    PROBE_TAG,
    PROBE_TITLE,
    PROBE_WAIT,
    RECONCILE_INTERVAL,
    STATUS_CHARGING,
    STATUS_CRITICAL,
    STATUS_DISABLED,
    STATUS_DISCHARGING,
    STATUS_FAILSAFE,
    STATUS_FORCED,
)

_LOGGER = logging.getLogger(__name__)

# Gli stati in cui il caricatore resta acceso: a caricatore acceso la sonda
# passa ogni ora, perche' e' li' che un livello vecchio costa (la presa non si
# stacca mai sopra la soglia di stop).
_IN_CARICA = (STATUS_CHARGING, STATUS_CRITICAL, STATUS_FORCED)


@dataclass
class Tablet:
    """Un tablet gestito, con i suoi parametri e il suo stato."""

    id: str
    name: str
    battery_entity: str
    charger_entity: str
    min_level: float
    max_level: float

    # --- runtime ---
    enabled: bool = True
    force: bool = False
    status: str = STATUS_DISCHARGING
    level: float = field(default=-1.0)
    stale: bool = False
    # device_tracker della stessa companion app: con la batteria fra gli
    # attributi e' una seconda via per la risposta alla sonda (al risveglio
    # l'app manda la posizione, letta in quel momento).
    tracker_entity: str | None = None
    # La lettura del tracker accettata come risposta a una sonda (livello,
    # istante). Solo quella: lo stato del tracker preso a freddo puo' portare
    # una batteria vecchia di ore con l'istante di adesso, per esempio dopo un
    # riavvio di HA (stato ripristinato) o una modifica nel registro entita'.
    lettura_tracker: tuple[float, datetime] | None = None
    # Istante dell'ultima lettura valida, dalla fonte piu' recente.
    last_report: datetime | None = None
    # Sonda: quando e' partita quella in attesa (None = nessuna in attesa),
    # quando e' partita l'ultima, e se ha avuto risposta.
    probe_sent: datetime | None = None
    last_probe: datetime | None = None
    probe_answered: bool | None = None
    # Per scrivere nel registro una volta sola che la sonda non si puo' mandare.
    probe_unavailable: bool = False


def _livello(valore: Any) -> float | None:
    """Un livello di batteria valido, o None.

    Fuori da 0..100 il dato non e' un livello: l'app manda -100 quando iOS non
    sa la carica, e uno stato «unavailable» quando il sensore e' spento.
    """
    try:
        livello = float(valore)
    except (TypeError, ValueError):
        return None
    if not 0 <= livello <= 100:  # anche NaN, che non supera nessun confronto
        return None
    return livello


def _istante(state: Any) -> datetime:
    # last_reported cambia a ogni invio anche quando il valore e' identico;
    # last_updated e' il ripiego sulle versioni che non lo espongono.
    return getattr(state, "last_reported", None) or state.last_updated


def _orario(valore: Any, ripiego: str) -> time:
    if isinstance(valore, time):
        return valore
    letto = dt_util.parse_time(str(valore)) if valore is not None else None
    return letto if letto is not None else dt_util.parse_time(ripiego)


def durata_notte(inizio: Any, fine: Any) -> timedelta:
    """Durata della fascia notturna, con gli orari come nelle opzioni.

    Inizio uguale a fine: zero, nessuna fascia.
    """
    giorno = date(2000, 1, 1)
    durata = datetime.combine(giorno, _orario(fine, DEFAULT_NIGHT_END)) - datetime.combine(
        giorno, _orario(inizio, DEFAULT_NIGHT_START)
    )
    return durata if durata >= timedelta(0) else durata + timedelta(days=1)


class ChargeController:
    """Gestisce la carica di tutti i tablet di una config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry

        cfg = {**entry.data, **entry.options}
        self.name: str = cfg.get("name", "Tablet")
        self.tablets: list[Tablet] = [
            Tablet(
                id=t[CONF_TABLET_ID],
                name=t[CONF_TABLET_NAME],
                battery_entity=t[CONF_BATTERY_ENTITY],
                charger_entity=t[CONF_CHARGER_ENTITY],
                min_level=float(t.get(CONF_MIN_LEVEL, DEFAULT_MIN_LEVEL)),
                max_level=float(t.get(CONF_MAX_LEVEL, DEFAULT_MAX_LEVEL)),
            )
            for t in cfg.get(CONF_TABLETS, [])
        ]
        self.critical: float = float(cfg.get(CONF_CRITICAL, DEFAULT_CRITICAL))
        self.stale_hours: int = int(cfg.get(CONF_STALE_HOURS, DEFAULT_STALE_HOURS))

        # Sonda: accesa anche sulle voci create prima che esistesse.
        self.probe: bool = bool(cfg.get(CONF_PROBE, DEFAULT_PROBE))
        try:
            intervallo = int(cfg.get(CONF_PROBE_INTERVAL, DEFAULT_PROBE_INTERVAL))
        except (TypeError, ValueError):
            intervallo = DEFAULT_PROBE_INTERVAL
        self.probe_interval: int = max(PROBE_INTERVAL_MIN, min(PROBE_INTERVAL_MAX, intervallo))
        self.night_start: time = _orario(cfg.get(CONF_NIGHT_START), DEFAULT_NIGHT_START)
        self.night_end: time = _orario(cfg.get(CONF_NIGHT_END), DEFAULT_NIGHT_END)

        self._listeners: list[CALLBACK_TYPE] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        # Attesa della sonda ancora da scadere, per tablet: da cancellare allo
        # scarico.
        self._attese: dict[str, CALLBACK_TYPE] = {}
        # Alzata quando siamo NOI a scrivere nelle opzioni (una soglia spostata
        # dal cursore): quella scrittura non deve far ricaricare la voce.
        self._scrittura_nostra = False
        # Falso finche' HA e' in avvio: le entita' della companion tornano una
        # alla volta, e decidere su meta' dei dati vuol dire sbagliare.
        self._pronto = False
        # Vero dopo lo scarico: una riconciliazione rimasta a meta' su un await
        # non deve piu' mandare comandi, sonde o programmare attese.
        self._chiuso = False
        # Se la voce parte durante l'avvio di HA: quando l'avvio e' finito. Fino
        # ad allora HA rimette i valori salvati con l'istante dell'avvio, non
        # con quello in cui il tablet li ha mandati: la loro eta' vera non si
        # conosce. Dopo una ricarica della voce, con HA gia' avviato, resta None.
        self._in_avvio_ha = False
        self._fine_avvio_ha: datetime | None = None

    # -------------------------------------------------------------------------
    # Ciclo di vita
    # -------------------------------------------------------------------------
    async def async_setup(self) -> None:
        for tablet in self.tablets:
            tablet.tracker_entity = self._trova_tracker(tablet)

        osservate = [t.battery_entity for t in self.tablets]
        osservate += [t.tracker_entity for t in self.tablets if t.tracker_entity]
        self._unsubs.append(
            async_track_state_change_event(self.hass, osservate, self._async_battery_changed)
        )
        # Un invio con valore identico non cambia lo stato: aggiorna solo
        # last_reported. E' proprio la risposta tipica della sonda (batteria
        # ferma allo stesso valore), e senza ascoltarlo la si vedrebbe solo al
        # giro periodico, fino a cinque minuti dopo.
        self._unsubs.append(
            async_track_state_report_event(self.hass, osservate, self._async_battery_changed)
        )
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._async_periodic,
                timedelta(seconds=RECONCILE_INTERVAL),
            )
        )

        # A boot in corso i sensori della companion app non hanno ancora
        # riportato nulla: agire adesso vorrebbe dire leggere unknown e far
        # scattare il fail-safe su tutti i tablet. Per lo stesso motivo fino ad
        # allora async_reconcile non fa niente, qualunque cosa la chieda: il
        # tracker, per esempio, torna prima del sensore, e il suo evento
        # basterebbe a decidere su meta' dei dati. async_at_started agisce
        # subito solo a HA avviato del tutto (is_running e' vero anche durante
        # l'avvio), e il suo annullamento vale anche a evento gia' scattato.
        self._in_avvio_ha = self.hass.state is not CoreState.running
        self._unsubs.append(async_at_started(self.hass, self._async_on_started))

    async def async_shutdown(self) -> None:
        self._chiuso = True
        for unsub in self._unsubs + list(self._attese.values()):
            unsub()
        self._unsubs.clear()
        self._attese.clear()
        # Una sonda in attesa lascerebbe la sua notifica sul tablet: il prossimo
        # controller non sa che c'e', e con la sonda spenta nessuna notifica con
        # lo stesso tag la sostituirebbe piu'.
        for tablet in self.tablets:
            if tablet.probe_sent is not None:
                tablet.probe_sent = None
                await self._async_togli_sonda(tablet)

    async def _async_on_started(self, _hass: HomeAssistant) -> None:
        if self._in_avvio_ha:
            self._fine_avvio_ha = dt_util.utcnow()
        self._pronto = True
        await self.async_reconcile()

    async def _async_battery_changed(self, _event: Event) -> None:
        await self.async_reconcile()

    async def _async_periodic(self, _now: datetime) -> None:
        await self.async_reconcile()

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        self._listeners.append(update)

        @callback
        def _remove() -> None:
            self._listeners.remove(update)

        return _remove

    @callback
    def notify(self) -> None:
        for update in list(self._listeners):
            update()

    # -------------------------------------------------------------------------
    # Parametri pilotati dalle entita'
    # -------------------------------------------------------------------------
    def get_tablet(self, tablet_id: str) -> Tablet | None:
        return next((t for t in self.tablets if t.id == tablet_id), None)

    async def async_salva_soglia(self, tablet_id: str, chiave: str, value: float) -> None:
        """Scrive la soglia nelle opzioni della voce, senza farla ricaricare.

        La configurazione e' l'unica fonte di verita' delle soglie: un valore
        scelto dal cursore deve finire li', altrimenti vive solo in memoria e
        al primo riavvio torna quello di prima. Prima questo pezzo mancava e si
        cercava di rimediare ripristinando lo stato dell'entita', che e' un
        modo di tenere due verita' e sperare che coincidano.

        La ricarica si salta perche' ricaricare la voce a ogni cursore mosso
        ricostruirebbe controller ed entita' per cambiare un numero.
        """
        unito = {**self.entry.data, **self.entry.options}
        tablets = [dict(t) for t in unito.get(CONF_TABLETS, [])]
        for t in tablets:
            if t.get(CONF_TABLET_ID) == tablet_id:
                t[chiave] = value
                break
        else:
            return

        self._scrittura_nostra = True
        cambiato = self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_TABLETS: tablets}
        )
        if not cambiato:
            # Niente e' cambiato, quindi nessun ascoltatore scattera': la
            # bandierina va riabbassata, o si mangerebbe la prossima ricarica
            # buona. Si sbaglia di proposito nel verso innocuo: una ricarica in
            # piu' non fa danni, una in meno lascerebbe le opzioni inerti.
            self._scrittura_nostra = False

    @callback
    def consuma_scrittura_nostra(self) -> bool:
        """Vero una volta sola, se l'ultima scrittura nelle opzioni era nostra."""
        era_nostra = self._scrittura_nostra
        self._scrittura_nostra = False
        return era_nostra

    # `riconcilia=False` serve al ripristino degli stati all'avvio: li' il
    # valore va messo nel tablet, ma agire sui caricatori no. A boot in corso
    # i sensori della companion app sono ancora sconosciuti e la
    # riconciliazione scavalcherebbe la guardia di async_setup, mandando ogni
    # tablet in sicurezza: caricatore acceso e notifica «non risponde» a ogni
    # riavvio. La prima riconciliazione la fa l'evento di avvio.
    async def async_set_min(
        self, tablet_id: str, value: float, *, riconcilia: bool = True
    ) -> None:
        if (tablet := self.get_tablet(tablet_id)) is not None:
            tablet.min_level = value
            if riconcilia:
                await self.async_reconcile()

    async def async_set_max(
        self, tablet_id: str, value: float, *, riconcilia: bool = True
    ) -> None:
        if (tablet := self.get_tablet(tablet_id)) is not None:
            tablet.max_level = value
            if riconcilia:
                await self.async_reconcile()

    async def async_set_enabled(
        self, tablet_id: str, value: bool, *, riconcilia: bool = True
    ) -> None:
        if (tablet := self.get_tablet(tablet_id)) is not None:
            tablet.enabled = value
            if not value:
                tablet.force = False
            if riconcilia:
                await self.async_reconcile()

    async def async_force_charge(self, tablet_id: str) -> None:
        """Carica fino alla soglia di stop, poi torna al ciclo normale."""
        if (tablet := self.get_tablet(tablet_id)) is not None:
            tablet.force = True
            await self.async_reconcile()

    # -------------------------------------------------------------------------
    # Riconciliazione
    # -------------------------------------------------------------------------
    async def async_reconcile(self) -> None:
        if not self._pronto:
            # HA ancora in avvio: decide la riconciliazione dell'evento di avvio.
            return
        for tablet in self.tablets:
            if self._chiuso:
                # Scaricato durante un await (il comando bloccante a una presa):
                # il controller nuovo ha gia' preso il suo posto.
                return
            desired, status = self._evaluate(tablet)

            # Anche da disabilitato: una sonda gia' partita va chiusa, o la sua
            # notifica resta sul tablet. Nuove non ne partono, perche' «non
            # gestito» non e' ne' fail-safe ne' in carica.
            await self._async_sonda(tablet, status)
            if status == STATUS_FAILSAFE and tablet.probe_sent is not None:
                # Senza un dato fresco si accenderebbe per sicurezza: prima si
                # aspetta la risposta della sonda appena partita. Il caricatore
                # resta com'e' per al massimo PROBE_WAIT secondi.
                continue

            tablet.status = status
            if desired is None:
                continue
            if self.charger_is_on(tablet) == desired:
                # Nessun comando inutile: ogni scatto e' usura del rele'
                # dell'attuatore.
                continue
            await self._async_set_charger(tablet, desired)

        if self._chiuso:
            # Scaricato durante il comando all'ultimo tablet: le notifiche ora
            # sono del controller nuovo, che puo' averne gia' ritirata una.
            return
        self._sync_notifications()
        self.notify()

    def _evaluate(self, tablet: Tablet) -> tuple[bool | None, str]:
        """Stato desiderato del caricatore e stato dichiarato del tablet.

        Restituisce None quando il caricatore non va toccato.
        """
        # Si legge anche per un tablet non gestito: una sonda partita prima che
        # lo si escludesse deve vedere la risposta, e chiudersi subito.
        level, stale = self._read_battery(tablet)
        tablet.level = level
        tablet.stale = stale

        if not tablet.enabled:
            return None, STATUS_DISABLED

        # Di notte un dato soltanto vecchio puo' voler dire che il tablet dorme
        # (vedi _dorme_di_notte): si decide sull'ultimo livello noto, ma per un
        # dato vecchio non si spegne mai. Un livello mancante (sensore non
        # disponibile) non e' «vecchio»: li' il fail-safe scatta anche di notte.
        dorme = stale and self._dorme_di_notte(tablet)

        # Fail-safe: senza un dato attendibile si carica. Il modo peggiore di
        # sbagliare e' lasciare il caricatore spento non sapendo a che punto e'
        # la batteria: il tablet muore e il pannello a muro resta nero.
        if level < 0 or (stale and not dorme):
            return True, STATUS_FAILSAFE

        if level <= self.critical:
            return True, STATUS_CRITICAL

        if tablet.force:
            # Con un dato vecchio la carica forzata non si chiude: il livello
            # di adesso e' piu' basso di quello letto.
            if level >= tablet.max_level and not dorme:
                tablet.force = False
            else:
                return True, STATUS_FORCED

        if level <= tablet.min_level:
            return True, STATUS_CHARGING
        if level >= tablet.max_level and not dorme:
            return False, STATUS_DISCHARGING

        # Banda morta fra le due soglie: si mantiene lo stato attuale. E' cio'
        # che impedisce al rele' di ticchettare sul valore di soglia. Lo stesso
        # di notte sopra la soglia di stop, con un dato vecchio.
        acceso = self.charger_is_on(tablet)
        return acceso, STATUS_CHARGING if acceso else STATUS_DISCHARGING

    def _letture(self, tablet: Tablet) -> list[tuple[float, datetime]]:
        """Le letture valide del livello: sensore batteria e risposta del tracker."""
        self._raccogli_tracker(tablet)
        state = self.hass.states.get(tablet.battery_entity)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            livello = None
        else:
            livello = _livello(state.state)
        if livello is None:
            # Senza un sensore valido nessuna lettura, e fail-safe come nella
            # 1.1.2. La risposta del tracker a una sonda passata non lo
            # sostituisce: nasconderebbe per ore un sensore spento nell'app.
            return []
        letture = [(livello, _istante(state))]
        if tablet.lettura_tracker is not None:
            letture.append(tablet.lettura_tracker)
        return letture

    def _raccogli_tracker(self, tablet: Tablet) -> None:
        """Tiene la lettura del tracker arrivata entro l'attesa dell'ultima sonda.

        Fuori da quella finestra il tracker non conta: a sonda spenta, quindi,
        il livello viene solo dal sensore, come nella 1.1.2.
        """
        if not tablet.tracker_entity or tablet.last_probe is None:
            return
        tracker = self.hass.states.get(tablet.tracker_entity)
        if tracker is None:
            return
        livello = _livello(tracker.attributes.get(ATTR_TRACKER_BATTERY))
        istante = _istante(tracker)
        fine = tablet.last_probe + timedelta(seconds=PROBE_WAIT)
        if livello is not None and tablet.last_probe < istante <= fine:
            tablet.lettura_tracker = (livello, istante)

    def _read_battery(self, tablet: Tablet) -> tuple[float, bool]:
        """Livello e anzianita' del dato. Livello -1 se non leggibile.

        Fra sensore e tracker vale la lettura piu' recente: al risveglio la
        posizione porta la batteria letta in quel momento, mentre il sensore
        puo' essere fermo da ore.
        """
        letture = self._letture(tablet)
        if not letture:
            return -1.0, False
        level, ultimo = max(letture, key=lambda lettura: lettura[1])
        tablet.last_report = ultimo
        stale = (dt_util.utcnow() - ultimo).total_seconds() > self.stale_hours * 3600
        return level, stale

    def charger_is_on(self, tablet: Tablet) -> bool:
        state = self.hass.states.get(tablet.charger_entity)
        return state is not None and state.state == "on"

    async def _async_set_charger(self, tablet: Tablet, turn_on: bool) -> None:
        service = "turn_on" if turn_on else "turn_off"
        try:
            await self.hass.services.async_call(
                "homeassistant",
                service,
                {"entity_id": tablet.charger_entity},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error(
                "%s: comando %s su %s fallito: %s",
                tablet.name,
                service,
                tablet.charger_entity,
                err,
            )

    # -------------------------------------------------------------------------
    # Sonda
    # -------------------------------------------------------------------------
    async def _async_sonda(self, tablet: Tablet, status: str) -> None:
        """Chiude la sonda in attesa, o ne manda una se serve un dato fresco."""
        adesso = dt_util.utcnow()

        if tablet.probe_sent is not None:
            # Risposta: una lettura valida arrivata DOPO l'invio. Lo stato letto
            # a freddo non basta: dopo un riavvio di HA sensore e tracker hanno
            # valori ripristinati con l'istante dell'avvio.
            if tablet.last_report is not None and tablet.last_report > tablet.probe_sent:
                tablet.probe_answered = True
            elif (adesso - tablet.probe_sent).total_seconds() >= PROBE_WAIT:
                tablet.probe_answered = False
            else:
                return
            tablet.probe_sent = None
            # Subito, finche' l'app e' ancora in primo piano: la cancellazione
            # viaggia come push di background, che a schermo rispento iOS puo'
            # ritardare o scartare.
            await self._async_togli_sonda(tablet)

        if self._sonda_dovuta(tablet, status, adesso):
            await self._async_manda_sonda(tablet, adesso)

    def _sonda_dovuta(self, tablet: Tablet, status: str, adesso: datetime) -> bool:
        if not self.probe or self._notte(adesso):
            return False
        intervallo = timedelta(minutes=self.probe_interval)
        trascorso = tablet.last_probe is None or adesso - tablet.last_probe >= intervallo
        if status == STATUS_FAILSAFE:
            # Dato mancante o troppo vecchio: si chiede prima di accendere.
            # Dopo una sonda senza risposta si riprova solo all'intervallo, non a
            # raffica (il fail-safe intanto copre). Ma se dopo l'ultima sonda e'
            # arrivato un dato (la risposta, o uno mandato dal tablet da solo)
            # il tablet risponde: il dato e' tornato vecchio solo perche' sono
            # passate le ore del fail-safe, che possono essere meno
            # dell'intervallo, e si chiede subito. Mai per un livello mancante:
            # un sensore che va e viene farebbe una sonda a ogni passaggio.
            arrivato_dopo = (
                tablet.last_report is not None
                and tablet.last_probe is not None
                and tablet.last_report > tablet.last_probe
            )
            return trascorso or (tablet.stale and arrivato_dopo)
        if status not in _IN_CARICA or tablet.last_report is None:
            return False
        return trascorso and adesso - tablet.last_report >= intervallo

    def _notte(self, adesso: datetime) -> bool:
        """Dentro la fascia notturna, in ora locale. Inizio uguale a fine: mai."""
        ora = dt_util.as_local(adesso).time()
        inizio, fine = self.night_start, self.night_end
        if inizio == fine:
            return False
        if inizio < fine:
            return inizio <= ora < fine
        return ora >= inizio or ora < fine

    def _inizio_notte(self, adesso: datetime) -> datetime:
        """L'inizio della fascia notturna in corso. Da chiamare solo di notte."""
        locale = dt_util.as_local(adesso)
        inizio = locale.replace(
            hour=self.night_start.hour,
            minute=self.night_start.minute,
            second=self.night_start.second,
            microsecond=0,
        )
        if inizio > locale:
            # Fascia a cavallo della mezzanotte, gia' dopo la mezzanotte.
            inizio -= timedelta(days=1)
        return inizio

    def _dorme_di_notte(self, tablet: Tablet) -> bool:
        """Di notte un dato vecchio vuol dire solo che il tablet dorme?

        La sonda di notte non parte: il caricatore resta com'e' e decide la
        prima sonda del mattino. Un iPad a schermo spento perde pochi punti in
        una notte, mentre accendere per sicurezza vorrebbe dire presa accesa e
        notifica quasi ogni notte. Ma solo se:
        - la sonda e' accesa e si puo' mandare: senza, al mattino non
          deciderebbe nessuno, e vale il fail-safe come nella 1.1.2;
        - il tablet ha mandato il livello poco prima della notte (al piu'
          NIGHT_FRESH_HOURS prima, o le ore del fail-safe se sono meno): un
          tablet gia' in fail-safe la sera, rimesso al muro di notte dopo ore,
          o fermo da quasi un giorno con ore del fail-safe lunghe, non e' un
          tablet che dorme da un livello noto. Per lui il fail-safe resta, e
          riaccende la presa se qualcuno la spegne;
        - il dato non e' un valore rimesso da HA al suo avvio, che porta
          l'istante dell'avvio e sembra fresco anche se non lo e'.
        """
        adesso = dt_util.utcnow()
        if not self.probe or tablet.last_report is None or not self._notte(adesso):
            return False
        if self._fine_avvio_ha is not None and tablet.last_report <= self._fine_avvio_ha:
            return False
        if self._servizio_notify(tablet) is None:
            return False
        margine = timedelta(hours=min(self.stale_hours, NIGHT_FRESH_HOURS))
        return tablet.last_report + margine >= self._inizio_notte(adesso)

    async def _async_manda_sonda(self, tablet: Tablet, adesso: datetime) -> None:
        servizio = self._servizio_notify(tablet)
        if servizio is None:
            if not tablet.probe_unavailable:
                tablet.probe_unavailable = True
                _LOGGER.warning(
                    "%s: sonda non disponibile, resta il fail-safe. Serve un sensore "
                    "della companion app (%s), con le notifiche attive e un nome del "
                    "dispositivo che nessun altro dispositivo dell'app abbia",
                    tablet.name,
                    tablet.battery_entity,
                )
            return
        if tablet.probe_unavailable:
            tablet.probe_unavailable = False
            _LOGGER.info("%s: sonda di nuovo disponibile (notify.%s)", tablet.name, servizio)

        tablet.probe_sent = adesso
        tablet.last_probe = adesso
        tablet.probe_answered = None
        await self._async_notifica(
            tablet,
            servizio,
            {
                "title": PROBE_TITLE,
                "message": PROBE_MESSAGE,
                "data": {
                    "tag": PROBE_TAG,
                    # iOS: muta per davvero. Senza «none» il server delle push
                    # mette il suono di sistema. time-sensitive come la notifica
                    # che ha acceso lo schermo nelle prove; mai «passive», che lo
                    # schermo non lo accende.
                    "push": {"sound": "none", "interruption-level": "time-sensitive"},
                    # Con l'app gia' davanti (qualcuno la sta usando) niente banner.
                    "presentation_options": ["list"],
                    # Android: l'app manda i sensori anche in background, la
                    # notifica non deve suonare ne' disturbare.
                    "channel": PROBE_CHANNEL,
                    "importance": "low",
                },
            },
        )
        self._programma_attesa(tablet)

    def _programma_attesa(self, tablet: Tablet) -> None:
        """Una riconciliazione allo scadere dell'attesa: senza risposta nessun
        evento la chiederebbe, e il fail-safe arriverebbe al giro periodico."""
        if (vecchia := self._attese.pop(tablet.id, None)) is not None:
            vecchia()

        async def _finita(_now: datetime) -> None:
            self._attese.pop(tablet.id, None)
            await self.async_reconcile()

        self._attese[tablet.id] = async_call_later(self.hass, PROBE_WAIT + 1, _finita)

    async def _async_togli_sonda(self, tablet: Tablet) -> None:
        servizio = self._servizio_notify(tablet)
        if servizio is not None:
            await self._async_notifica(
                tablet, servizio, {"message": "clear_notification", "data": {"tag": PROBE_TAG}}
            )

    async def _async_notifica(self, tablet: Tablet, servizio: str, dati: dict) -> None:
        # Con blocking=False arrivano qui solo il servizio sparito nel frattempo
        # e gli errori di schema: un errore della push (limite giornaliero,
        # rete) lo scrive HA nel suo registro e non torna al chiamante. Per
        # quello c'e' l'attesa: senza risposta, fail-safe.
        try:
            await self.hass.services.async_call("notify", servizio, dati, blocking=False)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("%s: notifica a notify.%s fallita: %s", tablet.name, servizio, err)

    def _voce_mobile_app(self, tablet: Tablet) -> ConfigEntry | None:
        """La voce mobile_app (la companion app) a cui appartiene il sensore."""
        voce = er.async_get(self.hass).async_get(tablet.battery_entity)
        if voce is None or voce.platform != "mobile_app" or not voce.config_entry_id:
            return None
        return self.hass.config_entries.async_get_entry(voce.config_entry_id)

    def _trova_tracker(self, tablet: Tablet) -> str | None:
        app = self._voce_mobile_app(tablet)
        device_id = app.data.get("device_id") if app is not None else None
        if not device_id:
            return None
        return er.async_get(self.hass).async_get_entity_id(
            "device_tracker", "mobile_app", device_id
        )

    def _servizio_notify(self, tablet: Tablet) -> str | None:
        """Il servizio notify della companion, ricalcolato a ogni uso.

        Il nome nasce dal nome del dispositivo dato nell'app: se lo si cambia
        li', il servizio vecchio sparisce e ne nasce uno nuovo. Salvarlo in
        configurazione vorrebbe dire perderlo al primo cambio.
        """
        app = self._voce_mobile_app(tablet)
        nome = app.data.get("device_name") if app is not None else None
        if not nome:
            return None
        servizio = slugify(f"mobile_app_{nome}")
        # Due dispositivi con lo stesso nome nell'app (due iPad mai rinominati si
        # chiamano tutti e due «iPad») danno lo stesso servizio, e HA lo fa
        # puntare a uno solo: la sonda di un tablet sveglierebbe l'altro.
        # Contano solo le voci caricate: una registrazione vecchia, disabilitata,
        # dello stesso iPad non e' un destinatario del servizio.
        for altra in self.hass.config_entries.async_entries("mobile_app"):
            if (
                altra.entry_id != app.entry_id
                and altra.state is ConfigEntryState.LOADED
                and slugify(f"mobile_app_{altra.data.get('device_name', '')}") == servizio
            ):
                return None
        return servizio if self.hass.services.has_service("notify", servizio) else None

    # -------------------------------------------------------------------------
    # Notifiche
    # -------------------------------------------------------------------------
    def _sync_notifications(self) -> None:
        """Una notifica per tablet in fail-safe, ritirata quando rientra."""
        for tablet in self.tablets:
            notification_id = f"{DOMAIN}_{self.entry.entry_id}_{tablet.id}"
            if tablet.status == STATUS_FAILSAFE:
                sonda = (
                    " Non ha risposto nemmeno alla notifica di controllo."
                    if tablet.probe_answered is False
                    else ""
                )
                persistent_notification.async_create(
                    self.hass,
                    f"{tablet.name} non riporta il livello di batteria da piu' "
                    f"di {self.stale_hours} ore.{sonda} Il caricatore e' stato acceso "
                    f"in via precauzionale: controlla che la companion app sia "
                    f"attiva sul dispositivo.",
                    title="Carica tablet: fail-safe",
                    notification_id=notification_id,
                )
            else:
                persistent_notification.async_dismiss(self.hass, notification_id)

    # -------------------------------------------------------------------------
    # Stato del gruppo
    # -------------------------------------------------------------------------
    @property
    def group_status(self) -> str:
        if any(t.status == STATUS_FAILSAFE for t in self.tablets):
            return GROUP_FAILSAFE
        return GROUP_OK
