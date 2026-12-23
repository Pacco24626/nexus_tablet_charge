"""Collaudo del controller: ciclo di carica e sonda batteria (controller.py).

controller.py importa Home Assistant: qui se ne simulano i pochi pezzi che usa (stati,
servizi, registro entita', voci di configurazione, ascolto degli stati, attese, orologio).
L'orologio e' finto: si sposta a mano, e le attese scadono quando ci si passa sopra.

Uso: python tests/test_sonda.py
"""

from __future__ import annotations

import asyncio
import enum
import importlib
import importlib.util
import logging
import os
import re
import sys
import types
import unicodedata
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

# NTC_CARTELLA: un'altra copia del componente, per provarci sopra le mutazioni.
CARTELLA = Path(os.environ.get("NTC_CARTELLA") or
                Path(__file__).resolve().parent.parent / "custom_components" / "nexus_tablet_charge")
sys.stdout.reconfigure(encoding="utf-8")

UTC = timezone.utc
LOCALE = timezone(timedelta(hours=1))  # ora solare italiana
ADESSO = [datetime(2026, 12, 22, 10, 0, tzinfo=UTC)]  # le 11 locali


def adesso() -> datetime:
    return ADESSO[0]


# ---------------------------------------------------------------------------
# Home Assistant finto
# ---------------------------------------------------------------------------
def _modulo(nome: str, **attributi) -> types.ModuleType:
    m = types.ModuleType(nome)
    for chiave, valore in attributi.items():
        setattr(m, chiave, valore)
    sys.modules[nome] = m
    return m


class Platform(str, enum.Enum):
    BUTTON = "button"
    NUMBER = "number"
    SENSOR = "sensor"
    SWITCH = "switch"


NOTIFICHE_PERSISTENTI: dict[str, str] = {}
ASCOLTI: list[dict] = []
ATTESE: list[dict] = []
REGISTRO: dict = {}


def _pn_crea(hass, messaggio, title=None, notification_id=None):
    NOTIFICHE_PERSISTENTI[notification_id] = messaggio


def _pn_togli(hass, notification_id):
    NOTIFICHE_PERSISTENTI.pop(notification_id, None)


def _ascolto(tipo):
    def traccia(hass, entita, azione):
        voce = {"tipo": tipo, "entita": list(entita), "azione": azione, "vivo": True}
        ASCOLTI.append(voce)

        def togli() -> None:
            voce["vivo"] = False

        return togli

    return traccia


def _intervallo(hass, azione, ogni):
    voce = {"tipo": "intervallo", "entita": [], "azione": azione, "vivo": True, "ogni": ogni}
    ASCOLTI.append(voce)

    def togli() -> None:
        voce["vivo"] = False

    return togli


def _dopo(hass, ritardo, azione):
    secondi = ritardo.total_seconds() if isinstance(ritardo, timedelta) else ritardo
    voce = {"quando": adesso() + timedelta(seconds=secondi), "azione": azione, "vivo": True}
    ATTESE.append(voce)

    def togli() -> None:
        voce["vivo"] = False

    return togli


def _parse_time(testo):
    for formato in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(str(testo), formato).time()
        except ValueError:
            continue
    return None


def _slugify(testo):
    testo = unicodedata.normalize("NFKD", str(testo)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", testo.lower()).strip("_")


class _RegistroEntita:
    def async_get(self, entity_id):
        return REGISTRO.get(entity_id)

    def async_get_entity_id(self, dominio, piattaforma, unique_id):
        for entity_id, voce in REGISTRO.items():
            if (entity_id.split(".")[0] == dominio and voce.platform == piattaforma
                    and voce.unique_id == unique_id):
                return entity_id
        return None


_modulo("homeassistant")
_modulo("homeassistant.components")
_modulo("homeassistant.components.persistent_notification",
        async_create=_pn_crea, async_dismiss=_pn_togli)
sys.modules["homeassistant.components"].persistent_notification = sys.modules[
    "homeassistant.components.persistent_notification"]
class ConfigEntryState(enum.Enum):
    LOADED = "loaded"
    NOT_LOADED = "not_loaded"


def _al_avvio(hass, azione):
    """async_at_started: subito a HA avviato, altrimenti allo STARTED (annullabile)."""
    if hass.avviato:
        # HA lo lancia come task eager (async_run_hass_job): gira subito, dentro il
        # setup, fino alla prima attesa vera. Qui nessuna attesa sospende davvero,
        # quindi arriva in fondo prima che il setup prosegua.
        lavoro = azione(hass)
        try:
            lavoro.send(None)
        except StopIteration:
            return lambda: None
        raise RuntimeError("il simulatore non prevede attese che sospendono")
    voce = {"azione": azione, "vivo": True}
    hass.all_avvio.append(voce)

    def annulla():
        voce["vivo"] = False

    return annulla


_modulo("homeassistant.config_entries", ConfigEntry=object, ConfigEntryState=ConfigEntryState)
_modulo("homeassistant.const", Platform=Platform,
        EVENT_HOMEASSISTANT_STARTED="homeassistant_started",
        STATE_UNAVAILABLE="unavailable", STATE_UNKNOWN="unknown")
class CoreState(enum.Enum):
    starting = "STARTING"
    running = "RUNNING"


_modulo("homeassistant.core", CALLBACK_TYPE=object, CoreState=CoreState, Event=object,
        HomeAssistant=object,
        callback=lambda f: f)
_modulo("homeassistant.helpers")
_modulo("homeassistant.helpers.entity_registry", async_get=lambda hass: _RegistroEntita())
sys.modules["homeassistant.helpers"].entity_registry = sys.modules[
    "homeassistant.helpers.entity_registry"]
_modulo("homeassistant.helpers.start", async_at_started=_al_avvio)


# Lo Store di HA: un disco finto condiviso fra i controller di una prova (sopravvive al
# «riavvio»). Le scritture in ritardo restano in sospeso finche' non le si fa scadere con
# scrivi_in_ritardo(), come fa HA dopo il ritardo o allo spegnimento.
DISCO: dict[str, object] = {}
IN_RITARDO: dict[str, object] = {}
STORE_GUASTO: list[bool] = [False]


class _Store:
    def __init__(self, hass, versione, chiave) -> None:
        self.chiave = chiave

    async def async_load(self):
        if STORE_GUASTO[0]:
            raise OSError("file illeggibile")
        import copy
        return copy.deepcopy(DISCO.get(self.chiave))

    async def async_save(self, dati) -> None:
        IN_RITARDO.pop(self.chiave, None)
        DISCO[self.chiave] = dati

    def async_delay_save(self, funzione, ritardo=0) -> None:
        IN_RITARDO[self.chiave] = funzione

    async def async_remove(self) -> None:
        IN_RITARDO.pop(self.chiave, None)
        DISCO.pop(self.chiave, None)


def scrivi_in_ritardo() -> None:
    for chiave, funzione in list(IN_RITARDO.items()):
        DISCO[chiave] = funzione()
    IN_RITARDO.clear()


_modulo("homeassistant.helpers.storage", Store=_Store)


# Quel che serve a sensor.py (e a entity.py) per leggere gli attributi dei sensori.
class _Entita:
    hass = None


_modulo("homeassistant.helpers.entity", Entity=_Entita)
_modulo("homeassistant.helpers.device_registry", DeviceInfo=dict)
_modulo("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
_modulo("homeassistant.components.sensor", SensorEntity=object,
        SensorDeviceClass=types.SimpleNamespace(ENUM="enum"))
_modulo("homeassistant.helpers.event",
        async_call_later=_dopo,
        async_track_state_change_event=_ascolto("cambio"),
        async_track_state_report_event=_ascolto("conferma"),
        async_track_time_interval=_intervallo)
_dt = _modulo("homeassistant.util.dt", utcnow=adesso, parse_time=_parse_time,
              as_local=lambda d: d.astimezone(LOCALE))
_modulo("homeassistant.util", slugify=_slugify, dt=_dt)

_modulo("homeassistant.components.frontend", add_extra_js_url=lambda *a, **k: None)
_modulo("homeassistant.components.http", StaticPathConfig=object)
_modulo("homeassistant.loader", async_get_integration=None)


# Il flusso di configurazione: voluptuous e i selettori ridotti all'osso. Uno schema
# diventa un dizionario con chiavi (campo, valore proposto).
class _Qualsiasi:
    def __init__(self, *a, **k) -> None:
        pass

    def __getattr__(self, _nome):
        return _Qualsiasi()

    def __call__(self, *a, **k):
        return _Qualsiasi()


_modulo("voluptuous", Schema=lambda d: d,
        Required=lambda chiave, default=None: (chiave, default),
        Optional=lambda chiave, default=None: (chiave, default))
_selettori = _modulo("homeassistant.helpers.selector")
_selettori.__getattr__ = lambda _nome: _Qualsiasi()
sys.modules["homeassistant.helpers"].selector = _selettori


class _Flusso:
    def __init_subclass__(cls, **_kwargs) -> None:
        super().__init_subclass__()

    def async_show_form(self, **k):
        return {"type": "form", **k}

    def async_show_menu(self, **k):
        return {"type": "menu", **k}

    def async_create_entry(self, **k):
        return {"type": "create_entry", **k}

    def add_suggested_values_to_schema(self, schema, _valori):
        return schema


_ce = sys.modules["homeassistant.config_entries"]
_ce.ConfigFlow, _ce.OptionsFlow, _ce.ConfigFlowResult = _Flusso, _Flusso, dict

pacchetto = types.ModuleType("nexus_tablet_charge")
pacchetto.__path__ = [str(CARTELLA)]
sys.modules["nexus_tablet_charge"] = pacchetto
controller_mod = importlib.import_module("nexus_tablet_charge.controller")
const = importlib.import_module("nexus_tablet_charge.const")
ChargeController = controller_mod.ChargeController
config_flow_mod = importlib.import_module("nexus_tablet_charge.config_flow")
sensor_mod = importlib.import_module("nexus_tablet_charge.sensor")
# __init__.py del componente, caricato a parte: il pacchetto finto qui sopra non lo esegue.
_spec = importlib.util.spec_from_file_location("nexus_tablet_charge._avvio", CARTELLA / "__init__.py")
init_mod = importlib.util.module_from_spec(_spec)
init_mod.__package__ = "nexus_tablet_charge"
_spec.loader.exec_module(init_mod)


class Stato:
    def __init__(self, entity_id, stato, attributi=None, quando=None):
        self.entity_id = entity_id
        self.state = stato
        self.attributes = dict(attributi or {})
        self.last_updated = quando or adesso()
        self.last_reported = self.last_updated


class Servizi:
    def __init__(self, casa) -> None:
        self.casa = casa
        self.chiamate: list[tuple] = []
        self.disponibili: set[tuple[str, str]] = set()

    def has_service(self, dominio, servizio):
        return (dominio, servizio) in self.disponibili

    async def async_call(self, dominio, servizio, dati, blocking=False):
        if dominio == "notify" and (dominio, servizio) not in self.disponibili:
            raise RuntimeError(f"servizio notify.{servizio} inesistente")
        self.chiamate.append((dominio, servizio, dati))
        if dominio == "homeassistant":
            stato = self.casa.states.get(dati["entity_id"])
            stato.state = "on" if servizio == "turn_on" else "off"


class Stati:
    def __init__(self) -> None:
        self.tutti: dict[str, Stato] = {}

    def get(self, entity_id):
        return self.tutti.get(entity_id)


class Casa:
    def __init__(self) -> None:
        self.states = Stati()
        self.services = Servizi(self)
        self.voci: dict[str, types.SimpleNamespace] = {}
        self.config_entries = types.SimpleNamespace(
            async_get_entry=self.voci.get,
            async_entries=lambda dominio: [v for v in self.voci.values()
                                           if getattr(v, "domain", None) == dominio],
        )
        # HA avviato del tutto (CoreState.running). Da falso, async_at_started
        # aspetta lo STARTED: le azioni in attesa sono in all_avvio.
        self.avviato = True
        self.all_avvio: list[dict] = []
        # hass.data: vive quanto il processo di HA (un riavvio vero lo svuoterebbe;
        # qui il controller nuovo di un riavvio lo riscrive allo STARTED).
        self.data: dict = {}

    @property
    def state(self):
        return CoreState.running if self.avviato else CoreState.starting


def voce_app(entry_id: str, nome: str, device_id: str, dominio="mobile_app",
             stato=ConfigEntryState.LOADED):
    return types.SimpleNamespace(entry_id=entry_id, domain=dominio, state=stato,
                                 data={"device_name": nome, "device_id": device_id})


# ---------------------------------------------------------------------------
# Strumenti delle prove
# ---------------------------------------------------------------------------
ESITI = {"ok": 0, "ko": []}
SENSORE = "sensor.ipad_ingresso_battery_level"
TRACKER = "device_tracker.ipad_ingresso"
PRESA = "switch.presa_ipad_ingresso"
SERVIZIO = "mobile_app_ipad_ingresso"


def verifica(nome: str, condizione: bool, dettaglio=None) -> None:
    if condizione:
        ESITI["ok"] += 1
    else:
        ESITI["ko"].append(nome)
        print(f"KO  {nome}  ->  {dettaglio!r}")


def prepara(*, livello="50", eta_min=0.0, presa="off", tracker=True, batteria_tracker=None,
            eta_tracker_min=None, mobile_app=True, servizio=True, opzioni=None):
    """Una casa con un tablet. Restituisce (casa, controller), non ancora avviato."""
    ASCOLTI.clear()
    ATTESE.clear()
    NOTIFICHE_PERSISTENTI.clear()
    REGISTRO.clear()
    DISCO.clear()
    IN_RITARDO.clear()
    STORE_GUASTO[0] = False
    casa = Casa()
    casa.states.tutti[SENSORE] = Stato(SENSORE, livello, {"unit_of_measurement": "%"},
                                        adesso() - timedelta(minutes=eta_min))
    casa.states.tutti[PRESA] = Stato(PRESA, presa)
    if tracker:
        attributi = {"source_type": "gps"}
        if batteria_tracker is not None:
            attributi["battery_level"] = batteria_tracker
        eta_t = eta_min if eta_tracker_min is None else eta_tracker_min
        casa.states.tutti[TRACKER] = Stato(TRACKER, "home", attributi,
                                            adesso() - timedelta(minutes=eta_t))
    casa.voci["voce_app"] = voce_app("voce_app", "iPad Ingresso", "id-ipad-ingresso")
    REGISTRO[SENSORE] = types.SimpleNamespace(
        platform="mobile_app" if mobile_app else "template",
        config_entry_id="voce_app" if mobile_app else None,
        unique_id="webhook_battery_level")
    if tracker:
        REGISTRO[TRACKER] = types.SimpleNamespace(
            platform="mobile_app", config_entry_id="voce_app", unique_id="id-ipad-ingresso")
    if servizio:
        casa.services.disponibili.add(("notify", SERVIZIO))
    dati = {
        "name": "Tablet",
        "critical": 15,
        "stale_hours": 3,
        "tablets": [{
            "id": "tablet_1", "name": "iPad Ingresso", "battery_entity": SENSORE,
            "charger_entity": PRESA, "min_level": 20.0, "max_level": 80.0,
        }],
    }
    voce = types.SimpleNamespace(entry_id="E1", data=dati, options=dict(opzioni or {}))
    return casa, ChargeController(casa, voce)


async def avvio_completato(casa) -> None:
    """Lo STARTED di HA: scattano le azioni di async_at_started non annullate."""
    casa.avviato = True
    for voce in list(casa.all_avvio):
        if voce["vivo"]:
            voce["vivo"] = False
            await voce["azione"](casa)


async def avvia(casa, ctl):
    await ctl.async_setup()
    return ctl.tablets[0]


async def avanza(secondi: float) -> None:
    """Sposta l'orologio e fa scattare le attese scadute, in ordine."""
    fine = adesso() + timedelta(seconds=secondi)
    while True:
        pronte = [a for a in ATTESE if a["vivo"] and a["quando"] <= fine]
        if not pronte:
            break
        prima = min(pronte, key=lambda a: a["quando"])
        ADESSO[0] = prima["quando"]
        prima["vivo"] = False
        await prima["azione"](adesso())
    ADESSO[0] = fine


async def giro(ctl) -> None:
    """La riconciliazione periodica (ogni 5 minuti in Home Assistant)."""
    await ctl._async_periodic(adesso())


async def riporta(casa, entity_id, stato=None, attributi=None) -> None:
    """Un invio della companion: stato/attributi nuovi o identici (solo last_reported)."""
    s = casa.states.get(entity_id)
    nuovo_stato = s.state if stato is None else stato
    nuovi_attributi = dict(s.attributes) if attributi is None else dict(attributi)
    cambiato = nuovo_stato != s.state or nuovi_attributi != s.attributes
    s.state, s.attributes = nuovo_stato, nuovi_attributi
    s.last_reported = adesso()
    if cambiato:
        s.last_updated = adesso()
    tipo = "cambio" if cambiato else "conferma"
    evento = types.SimpleNamespace(data={"entity_id": entity_id}, time_fired=adesso())
    for voce in list(ASCOLTI):
        if voce["vivo"] and voce["tipo"] == tipo and entity_id in voce["entita"]:
            await voce["azione"](evento)


def notifiche(casa):
    return [c for c in casa.services.chiamate if c[0] == "notify"]


def sonde(casa):
    return [c for c in notifiche(casa) if c[2].get("message") != "clear_notification"]


def cancellazioni(casa):
    return [c for c in notifiche(casa) if c[2].get("message") == "clear_notification"]


def comandi(casa):
    return [c[1] for c in casa.services.chiamate if c[0] == "homeassistant"]


def a_ora_locale(ore: int, minuti: int = 0, giorno: int = 22) -> None:
    ADESSO[0] = datetime(2026, 12, giorno, ore, minuti, tzinfo=LOCALE).astimezone(UTC)


class _Registro(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.righe: list[str] = []

    def emit(self, record) -> None:
        self.righe.append(f"{record.levelname} {record.getMessage()}")


REGISTRO_LOG = _Registro()
logging.getLogger("nexus_tablet_charge.controller").addHandler(REGISTRO_LOG)
logging.getLogger("nexus_tablet_charge.controller").setLevel(logging.DEBUG)


# ---------------------------------------------------------------------------
# Prove
# ---------------------------------------------------------------------------
async def prove_ciclo_di_prima() -> None:
    """Il ciclo senza sonda non cambia: soglie, banda morta, critico, forzata, disabilitato."""
    a_ora_locale(11)
    casa, ctl = prepara(livello="50", presa="off")
    t = await avvia(casa, ctl)
    verifica("PRIMA banda morta spenta: nessun comando", comandi(casa) == [], comandi(casa))
    verifica("PRIMA banda morta spenta: in scarica", t.status == "discharging", t.status)
    verifica("PRIMA dato fresco: nessuna sonda", sonde(casa) == [], sonde(casa))

    casa, ctl = prepara(livello="50", presa="on")
    t = await avvia(casa, ctl)
    verifica("PRIMA banda morta accesa: resta accesa, in carica",
             comandi(casa) == [] and t.status == "charging", (comandi(casa), t.status))

    casa, ctl = prepara(livello="19")
    t = await avvia(casa, ctl)
    verifica("PRIMA sotto la soglia di ricarica: accende", comandi(casa) == ["turn_on"], comandi(casa))
    verifica("PRIMA sotto la soglia di ricarica: in carica", t.status == "charging", t.status)

    casa, ctl = prepara(livello="80", presa="on")
    t = await avvia(casa, ctl)
    verifica("PRIMA alla soglia di stop: spegne", comandi(casa) == ["turn_off"], comandi(casa))

    casa, ctl = prepara(livello="14")
    t = await avvia(casa, ctl)
    verifica("PRIMA critico: accende", comandi(casa) == ["turn_on"] and t.status == "critical",
             (comandi(casa), t.status))

    casa, ctl = prepara(livello="50")
    t = await avvia(casa, ctl)
    await ctl.async_force_charge("tablet_1")
    verifica("PRIMA carica forzata: accende", comandi(casa) == ["turn_on"] and t.status == "forced",
             (comandi(casa), t.status))
    await riporta(casa, SENSORE, "80")
    verifica("PRIMA forzata fino alla soglia di stop: spegne e torna al ciclo",
             comandi(casa) == ["turn_on", "turn_off"] and not t.force, (comandi(casa), t.force))

    casa, ctl = prepara(livello="50", eta_min=240)
    t = await avvia(casa, ctl)
    casa.services.chiamate.clear()
    await ctl.async_set_enabled("tablet_1", False)
    verifica("PRIMA disabilitato: non tocca e non sonda",
             comandi(casa) == [] and sonde(casa) == [] and t.status == "disabled",
             (comandi(casa), sonde(casa), t.status))

    casa, ctl = prepara(livello="unavailable", tracker=False, opzioni={"probe": False})
    t = await avvia(casa, ctl)
    verifica("PRIMA sensore non disponibile, sonda spenta: fail-safe acceso",
             comandi(casa) == ["turn_on"] and t.status == "failsafe", (comandi(casa), t.status))
    verifica("PRIMA fail-safe: notifica persistente", len(NOTIFICHE_PERSISTENTI) == 1,
             NOTIFICHE_PERSISTENTI)


async def prove_letture() -> None:
    a_ora_locale(11)
    # Il tracker preso a freddo non conta: dopo un riavvio di HA o una modifica nel
    # registro porta una batteria vecchia con l'istante di adesso.
    casa, ctl = prepara(livello="45", eta_min=5, presa="on", batteria_tracker=85, eta_tracker_min=0)
    t = await avvia(casa, ctl)
    verifica("TRACKER a freddo, piu' recente del sensore: vale il sensore",
             t.level == 45.0 and comandi(casa) == [] and t.status == "charging",
             (t.level, comandi(casa), t.status))
    casa, ctl = prepara(livello="45", eta_min=5, presa="on", batteria_tracker=85, eta_tracker_min=0,
                        opzioni={"probe": False})
    t = await avvia(casa, ctl)
    verifica("TRACKER a freddo, sonda spenta: come la 1.1.2, solo il sensore",
             t.level == 45.0 and comandi(casa) == [], (t.level, comandi(casa)))
    await avanza(60)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 90})
    verifica("TRACKER aggiornato senza sonda in corso: ignorato",
             t.level == 45.0 and comandi(casa) == [], (t.level, comandi(casa)))
    # La risposta del tracker a una sonda conta, e resta valida dopo la finestra.
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", batteria_tracker=60, eta_tracker_min=61)
    t = await avvia(casa, ctl)
    verifica("TRACKER sonda partita", len(sonde(casa)) == 1, sonde(casa))
    await avanza(30)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 70})
    verifica("TRACKER risposta entro il minuto: conta", t.level == 70.0 and t.probe_answered is True,
             (t.level, t.probe_answered))
    await avanza(20 * 60)
    await giro(ctl)
    verifica("TRACKER venti minuti dopo: la sua lettura vale ancora", t.level == 70.0, t.level)
    # Una riscrittura del tracker fuori dalla finestra (registro entita') non la sostituisce.
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 95})
    verifica("TRACKER riscritto fuori dalla finestra: ignorato",
             t.level == 70.0 and comandi(casa) == [], (t.level, comandi(casa)))
    # Lettura del tracker arrivata dopo il minuto: non conta.
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", batteria_tracker=60, eta_tracker_min=61)
    t = await avvia(casa, ctl)
    await avanza(62)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 85})
    verifica("TRACKER dopo il minuto: non conta, niente stacco",
             t.level == 60.0 and comandi(casa) == [] and t.probe_answered is False,
             (t.level, comandi(casa), t.probe_answered))
    # Dopo la sonda successiva la risposta di prima resta (non e' nella finestra nuova).
    casa, ctl = prepara(livello="60", eta_min=150, presa="on", batteria_tracker=60, eta_tracker_min=150)
    t = await avvia(casa, ctl)
    await avanza(20)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 65})
    await avanza(61 * 60)
    await giro(ctl)
    verifica("TRACKER alla sonda dopo: la risposta di prima vale ancora, niente fail-safe",
             len(sonde(casa)) == 2 and t.level == 65.0 and t.status == "charging" and not t.stale,
             (len(sonde(casa)), t.level, t.status, t.stale))
    # Tracker senza batteria (dalla 2027.1): conta solo il sensore, anche se il tracker e' fresco.
    casa, ctl = prepara(livello="70", eta_min=240, batteria_tracker=None, eta_tracker_min=1,
                        opzioni={"probe": False})
    t = await avvia(casa, ctl)
    verifica("LETTURE tracker senza batteria non rinfresca il dato", t.stale and t.status == "failsafe",
             (t.stale, t.status))
    # Valori fuori scala.
    for valore in ("-100", "101", "nan", "abc", "unknown"):
        casa, ctl = prepara(livello=valore, batteria_tracker=None, opzioni={"probe": False})
        t = await avvia(casa, ctl)
        verifica(f"LETTURE sensore {valore!r}: non e' un livello", t.level == -1.0 and t.status == "failsafe",
                 (t.level, t.status))
    casa, ctl = prepara(livello="-100", batteria_tracker=-100, opzioni={"probe": False})
    t = await avvia(casa, ctl)
    verifica("LETTURE tracker -100: non e' un livello", t.level == -1.0, t.level)
    casa, ctl = prepara(livello="0", batteria_tracker=None)
    t = await avvia(casa, ctl)
    verifica("LETTURE 0 e' un livello (critico)", t.level == 0.0 and t.status == "critical", (t.level, t.status))
    casa, ctl = prepara(livello="100", presa="on", batteria_tracker=None)
    t = await avvia(casa, ctl)
    verifica("LETTURE 100 e' un livello", t.level == 100.0 and comandi(casa) == ["turn_off"],
             (t.level, comandi(casa)))
    casa, ctl = prepara(livello="unavailable", batteria_tracker=55, eta_tracker_min=1)
    t = await avvia(casa, ctl)
    verifica("LETTURE sensore spento, tracker a freddo: non basta, sonda", t.level == -1.0 and
             len(sonde(casa)) == 1 and comandi(casa) == [], (t.level, sonde(casa), comandi(casa)))
    await avanza(15)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 55})
    verifica("LETTURE ...anche se il tracker risponde: senza un sensore valido nessun livello",
             t.level == -1.0 and comandi(casa) == [], (t.level, comandi(casa)))
    await avanza(50)
    verifica("LETTURE ...alla scadenza fail-safe, come nella 1.1.2", comandi(casa) == ["turn_on"]
             and t.status == "failsafe", (comandi(casa), t.status))
    # Ascolti: cambi e conferme, sensore e tracker.
    casa, ctl = prepara()
    await avvia(casa, ctl)
    cambi = [v for v in ASCOLTI if v["tipo"] == "cambio"]
    conferme = [v for v in ASCOLTI if v["tipo"] == "conferma"]
    verifica("ASCOLTI cambi su sensore e tracker",
             len(cambi) == 1 and set(cambi[0]["entita"]) == {SENSORE, TRACKER}, cambi)
    verifica("ASCOLTI conferme su sensore e tracker",
             len(conferme) == 1 and set(conferme[0]["entita"]) == {SENSORE, TRACKER}, conferme)
    casa, ctl = prepara(tracker=False)
    await avvia(casa, ctl)
    conferme = [v for v in ASCOLTI if v["tipo"] == "conferma"]
    verifica("ASCOLTI senza tracker: solo il sensore", conferme[0]["entita"] == [SENSORE], conferme)
    casa, ctl = prepara(mobile_app=False)
    t = await avvia(casa, ctl)
    verifica("ASCOLTI sensore non della companion: nessun tracker", t.tracker_entity is None,
             t.tracker_entity)
    # Una conferma (valore identico) rinfresca subito il dato, senza aspettare il giro.
    casa, ctl = prepara(livello="50", eta_min=170, tracker=False, opzioni={"probe": False})
    t = await avvia(casa, ctl)
    await avanza(11 * 60)
    await giro(ctl)
    verifica("CONFERMA prima: dato di 181 min, fail-safe", t.status == "failsafe", t.status)
    await riporta(casa, SENSORE)  # stesso valore: solo last_reported
    verifica("CONFERMA valore identico: esce subito dal fail-safe",
             t.status == "charging" and not t.stale and NOTIFICHE_PERSISTENTI == {},
             (t.status, t.stale, NOTIFICHE_PERSISTENTI))


async def prove_sonda_dato_vecchio() -> None:
    a_ora_locale(11)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    verifica("VECCHIO parte una sonda", len(sonde(casa)) == 1, sonde(casa))
    dominio, servizio, dati = sonde(casa)[0]
    verifica("VECCHIO sonda al servizio della companion", servizio == SERVIZIO, servizio)
    push = dati["data"].get("push", {})
    verifica("VECCHIO sonda muta (sound none)", push.get("sound") == "none", push)
    verifica("VECCHIO sonda time-sensitive (accende lo schermo)",
             push.get("interruption-level") == "time-sensitive", push)
    verifica("VECCHIO sonda con tag fisso", dati["data"].get("tag") == const.PROBE_TAG, dati["data"])
    verifica("VECCHIO sonda senza banner ad app aperta",
             dati["data"].get("presentation_options") == ["list"], dati["data"])
    verifica("VECCHIO in attesa: caricatore non toccato", comandi(casa) == [], comandi(casa))
    verifica("VECCHIO in attesa: niente notifica persistente", NOTIFICHE_PERSISTENTI == {},
             NOTIFICHE_PERSISTENTI)
    verifica("VECCHIO in attesa: lo stato resta quello di prima", t.status == "discharging", t.status)
    verifica("VECCHIO in attesa: esito sconosciuto", t.probe_answered is None, t.probe_answered)
    await giro(ctl)
    verifica("VECCHIO giro durante l'attesa: niente seconda sonda ne' comandi",
             len(sonde(casa)) == 1 and comandi(casa) == [], (sonde(casa), comandi(casa)))
    # La risposta: il sensore confermato (stesso valore) dopo 20 s.
    await avanza(20)
    await riporta(casa, SENSORE)
    verifica("VECCHIO risposta: sonda cancellata", len(cancellazioni(casa)) == 1, cancellazioni(casa))
    verifica("VECCHIO cancellazione col tag",
             cancellazioni(casa)[0][2]["data"] == {"tag": const.PROBE_TAG} if cancellazioni(casa) else False,
             cancellazioni(casa))
    verifica("VECCHIO risposta: esito positivo", t.probe_answered is True, t.probe_answered)
    verifica("VECCHIO risposta: niente fail-safe", t.status == "discharging" and comandi(casa) == [],
             (t.status, comandi(casa)))
    await avanza(60)
    verifica("VECCHIO attesa scaduta dopo la risposta: niente", comandi(casa) == [] and
             len(cancellazioni(casa)) == 1, (comandi(casa), cancellazioni(casa)))

    # Senza risposta: allo scadere dell'attesa, fail-safe.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(31)
    await giro(ctl)
    verifica("NESSUNA giro a 31 s: ancora in attesa", comandi(casa) == [] and t.probe_sent is not None,
             (comandi(casa), t.probe_sent))
    await avanza(28)
    await giro(ctl)
    verifica("NESSUNA giro a 59 s: ancora in attesa", comandi(casa) == [] and t.probe_sent is not None,
             (comandi(casa), t.probe_sent))
    await avanza(2)
    verifica("NESSUNA scaduta: fail-safe acceso", comandi(casa) == ["turn_on"] and t.status == "failsafe",
             (comandi(casa), t.status))
    verifica("NESSUNA scaduta: esito negativo", t.probe_answered is False, t.probe_answered)
    verifica("NESSUNA scaduta: sonda cancellata comunque", len(cancellazioni(casa)) == 1,
             cancellazioni(casa))
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("NESSUNA notifica persistente che dice della sonda", "notifica di controllo" in testo, testo)
    # Niente raffica: la prossima dopo l'intervallo.
    for _ in range(11):
        await avanza(300)
        await giro(ctl)
    verifica("NESSUNA 55 minuti dopo: nessuna nuova sonda", len(sonde(casa)) == 1, len(sonde(casa)))
    await avanza(300)
    await giro(ctl)
    verifica("NESSUNA all'ora: nuova sonda", len(sonde(casa)) == 2, len(sonde(casa)))
    verifica("NESSUNA nuova sonda in fail-safe: la presa resta accesa", comandi(casa) == ["turn_on"],
             comandi(casa))
    # Risposta con livello sopra la soglia di stop: esce dal fail-safe e stacca.
    await avanza(15)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 85})
    verifica("NESSUNA poi risposta dal tracker a 85: stacca", comandi(casa) == ["turn_on", "turn_off"],
             comandi(casa))
    verifica("NESSUNA poi risposta: notifica persistente ritirata", NOTIFICHE_PERSISTENTI == {},
             NOTIFICHE_PERSISTENTI)
    verifica("NESSUNA poi risposta: in scarica", t.status == "discharging", t.status)

    # Sensore spento e nessun tracker: anche li' si chiede prima.
    casa, ctl = prepara(livello="unavailable", tracker=False)
    t = await avvia(casa, ctl)
    verifica("SPENTO sensore non disponibile: sonda prima del fail-safe",
             len(sonde(casa)) == 1 and comandi(casa) == [], (sonde(casa), comandi(casa)))
    await avanza(10)
    await riporta(casa, SENSORE, "45")
    verifica("SPENTO risposta: torna il livello, niente fail-safe",
             t.level == 45.0 and comandi(casa) == [] and t.status == "discharging",
             (t.level, comandi(casa), t.status))

    # Una lettura a freddo, datata prima dell'invio, non e' una risposta.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    s = casa.states.get(SENSORE)
    s.last_reported = adesso() - timedelta(seconds=1)  # un dato vecchio "ritrovato"
    await giro(ctl)
    verifica("FREDDO lettura precedente all'invio: ancora in attesa",
             t.probe_sent is not None and t.probe_answered is None, (t.probe_sent, t.probe_answered))
    s.last_reported = t.probe_sent
    await giro(ctl)
    verifica("FREDDO lettura dello stesso istante dell'invio: non e' una risposta",
             t.probe_sent is not None, t.probe_sent)


async def prove_sonda_in_carica() -> None:
    a_ora_locale(11)
    # In carica nella banda morta, dato di 61 minuti: sonda; risposta a 82 dal tracker: stacca.
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", batteria_tracker=60)
    t = await avvia(casa, ctl)
    verifica("CARICA dato di 61 min a presa accesa: sonda", len(sonde(casa)) == 1, sonde(casa))
    verifica("CARICA in attesa: niente comandi, resta in carica",
             comandi(casa) == [] and t.status == "charging", (comandi(casa), t.status))
    await avanza(25)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 82})
    verifica("CARICA risposta a 82: stacca", comandi(casa) == ["turn_off"], comandi(casa))
    verifica("CARICA risposta: livello dal tracker", t.level == 82.0, t.level)
    verifica("CARICA risposta: sonda cancellata", len(cancellazioni(casa)) == 1, cancellazioni(casa))
    # Risposta sotto la soglia di stop: resta accesa, prossima sonda fra un'ora.
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", batteria_tracker=60)
    t = await avvia(casa, ctl)
    await avanza(25)
    await riporta(casa, SENSORE, "70")
    verifica("CARICA risposta a 70: resta accesa", comandi(casa) == [] and t.status == "charging",
             (comandi(casa), t.status))
    for _ in range(11):
        await avanza(300)
        await giro(ctl)
    verifica("CARICA 55 min dopo: nessuna nuova sonda", len(sonde(casa)) == 1, len(sonde(casa)))
    await avanza(300)
    await giro(ctl)
    verifica("CARICA un'ora dopo: nuova sonda", len(sonde(casa)) == 2, len(sonde(casa)))
    casa, ctl = prepara(livello="60", eta_min=60, presa="on", batteria_tracker=60)
    await avvia(casa, ctl)
    verifica("CARICA dato di 60 min esatti: sonda", len(sonde(casa)) == 1, sonde(casa))
    # Dato di 59 minuti: niente.
    casa, ctl = prepara(livello="60", eta_min=59, presa="on", batteria_tracker=60)
    t = await avvia(casa, ctl)
    verifica("CARICA dato di 59 min: nessuna sonda", sonde(casa) == [], sonde(casa))
    await avanza(61)
    await giro(ctl)
    verifica("CARICA ...che compie l'ora: sonda", len(sonde(casa)) == 1, sonde(casa))
    # Carica critica e forzata contano come in carica.
    casa, ctl = prepara(livello="10", eta_min=61, presa="on", batteria_tracker=10)
    t = await avvia(casa, ctl)
    verifica("CARICA critica: sonda", len(sonde(casa)) == 1 and t.status == "critical",
             (sonde(casa), t.status))
    casa, ctl = prepara(livello="50", eta_min=0, presa="off", batteria_tracker=50)
    t = await avvia(casa, ctl)
    await ctl.async_force_charge("tablet_1")
    await avanza(61 * 60)
    await giro(ctl)
    verifica("CARICA forzata: sonda", len(sonde(casa)) == 1 and t.status == "forced",
             (sonde(casa), t.status))
    # In scarica con dato di 2 ore (non ancora vecchio): niente sonde.
    casa, ctl = prepara(livello="60", eta_min=120, presa="off", batteria_tracker=60)
    t = await avvia(casa, ctl)
    verifica("SCARICA dato di 2 ore: nessuna sonda", sonde(casa) == [] and t.status == "discharging",
             (sonde(casa), t.status))
    # Intervallo configurato a 90 minuti.
    casa, ctl = prepara(livello="60", eta_min=80, presa="on", batteria_tracker=60,
                        opzioni={"probe_interval": 90})
    t = await avvia(casa, ctl)
    verifica("INTERVALLO 90: dato di 80 min, nessuna sonda", sonde(casa) == [], sonde(casa))
    await avanza(11 * 60)
    await giro(ctl)
    verifica("INTERVALLO 90: dato di 91 min, sonda", len(sonde(casa)) == 1, sonde(casa))


async def prove_notte() -> None:
    # Fascia di default 22-7.
    a_ora_locale(23, 30)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    verifica("NOTTE dato vecchio alle 23:30: nessuna sonda", sonde(casa) == [], sonde(casa))
    verifica("NOTTE ...niente fail-safe: presa spenta com'era, nessuna notifica",
             comandi(casa) == [] and t.status == "discharging" and NOTIFICHE_PERSISTENTI == {},
             (comandi(casa), t.status, NOTIFICHE_PERSISTENTI))
    a_ora_locale(6, 59, giorno=23)
    await giro(ctl)
    verifica("NOTTE alle 6:59: ancora nessuna sonda ne' comandi", sonde(casa) == [] and comandi(casa) == [],
             (sonde(casa), comandi(casa)))
    a_ora_locale(7, 0, giorno=23)
    await giro(ctl)
    verifica("NOTTE alle 7:00: la prima sonda del mattino, caricatore fermo in attesa",
             len(sonde(casa)) == 1 and comandi(casa) == [], (sonde(casa), comandi(casa)))
    await avanza(61)
    verifica("NOTTE ...senza risposta: fail-safe al mattino", comandi(casa) == ["turn_on"] and
             t.status == "failsafe", (comandi(casa), t.status))
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("NOTTE ...notifica con la frase della sonda", "notifica di controllo" in testo, testo)
    # In carica a inizio notte, dato che invecchia: resta accesa fino al mattino.
    a_ora_locale(21, 0)
    casa, ctl = prepara(livello="60", eta_min=0, presa="on", batteria_tracker=60)
    t = await avvia(casa, ctl)
    a_ora_locale(4, 0, giorno=23)
    await giro(ctl)
    verifica("NOTTE in carica, dato di 7 ore alle 4: resta accesa, nessuna sonda",
             comandi(casa) == [] and t.status == "charging" and sonde(casa) == [] and t.stale,
             (comandi(casa), t.status, sonde(casa), t.stale))
    # Gia' in fail-safe prima della notte: ci resta, con la sua notifica. (24 ore di carica:
    # senza limite, qui si prova la regola della notte.)
    a_ora_locale(21, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"failsafe_hours": 24})
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("NOTTE fail-safe delle 21 (sonda senza risposta)", t.status == "failsafe" and
             comandi(casa) == ["turn_on"], (t.status, comandi(casa)))
    a_ora_locale(23, 0)
    await giro(ctl)
    verifica("NOTTE ...alle 23 resta in fail-safe, presa accesa, notifica presente",
             t.status == "failsafe" and comandi(casa) == ["turn_on"] and len(NOTIFICHE_PERSISTENTI) == 1,
             (t.status, comandi(casa), NOTIFICHE_PERSISTENTI))
    # Sensore non disponibile di notte: fail-safe come sempre.
    a_ora_locale(23, 0)
    casa, ctl = prepara(livello="unavailable", tracker=False)
    t = await avvia(casa, ctl)
    verifica("NOTTE sensore non disponibile: fail-safe anche di notte",
             comandi(casa) == ["turn_on"] and t.status == "failsafe" and sonde(casa) == [],
             (comandi(casa), t.status, sonde(casa)))
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("NOTTE ...notifica senza la frase della sonda (nessuna sonda partita)",
             testo and "notifica di controllo" not in testo, testo)
    # Sonda spenta: la notte non conta, fail-safe come nella 1.1.2.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"probe": False})
    t = await avvia(casa, ctl)
    verifica("NOTTE sonda spenta: fail-safe come nella 1.1.2",
             comandi(casa) == ["turn_on"] and t.status == "failsafe", (comandi(casa), t.status))
    # Di giorno, con lo stesso dato vecchio, si chiede (prova di controllo).
    a_ora_locale(11)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    await avvia(casa, ctl)
    verifica("NOTTE di giorno lo stesso dato vecchio fa partire la sonda", len(sonde(casa)) == 1,
             sonde(casa))
    a_ora_locale(21, 59)
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", batteria_tracker=60)
    await avvia(casa, ctl)
    verifica("NOTTE alle 21:59 in carica: sonda", len(sonde(casa)) == 1, sonde(casa))
    a_ora_locale(22, 0)
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", batteria_tracker=60)
    t = await avvia(casa, ctl)
    verifica("NOTTE alle 22:00 in carica: niente sonda, resta accesa",
             sonde(casa) == [] and comandi(casa) == [] and t.status == "charging",
             (sonde(casa), comandi(casa), t.status))
    # Di notte i dati spontanei decidono lo stesso.
    await riporta(casa, SENSORE, "81")
    verifica("NOTTE dato spontaneo a 81: stacca", comandi(casa) == ["turn_off"], comandi(casa))
    # Una sonda partita alle 21:59:30 si chiude anche di notte.
    a_ora_locale(21, 59)
    ADESSO[0] += timedelta(seconds=30)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("NOTTE sonda partita prima delle 22 e scaduta dopo: cancellata; dato gia' vecchio "
             "alle 22, fail-safe", comandi(casa) == ["turn_on"] and len(cancellazioni(casa)) == 1
             and t.probe_answered is False, (comandi(casa), cancellazioni(casa), t.probe_answered))
    # Fascia configurata che non passa la mezzanotte, e fascia nulla.
    a_ora_locale(3, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50,
                        opzioni={"night_start": "01:00:00", "night_end": "05:00:00"})
    await avvia(casa, ctl)
    verifica("NOTTE 1-5 alle 3: nessuna sonda", sonde(casa) == [], sonde(casa))
    a_ora_locale(23, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50,
                        opzioni={"night_start": "01:00:00", "night_end": "05:00:00"})
    await avvia(casa, ctl)
    verifica("NOTTE 1-5 alle 23: sonda", len(sonde(casa)) == 1, sonde(casa))
    a_ora_locale(5, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50,
                        opzioni={"night_start": "01:00:00", "night_end": "05:00:00"})
    await avvia(casa, ctl)
    verifica("NOTTE 1-5 alle 5:00 in punto: sonda", len(sonde(casa)) == 1, sonde(casa))
    a_ora_locale(3, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50,
                        opzioni={"night_start": "00:00:00", "night_end": "00:00:00"})
    await avvia(casa, ctl)
    verifica("NOTTE orari uguali: nessuna fascia, sonda alle 3", len(sonde(casa)) == 1, sonde(casa))
    a_ora_locale(23, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50,
                        opzioni={"night_start": "boh", "night_end": None})
    await avvia(casa, ctl)
    verifica("NOTTE orari illeggibili: valgono 22-7", sonde(casa) == [] and
             ctl.night_start == time(22, 0) and ctl.night_end == time(7, 0),
             (sonde(casa), ctl.night_start, ctl.night_end))


async def prove_opzioni_e_servizio() -> None:
    a_ora_locale(11)
    casa, ctl = prepara(livello="50", eta_min=200, opzioni={"probe": False})
    t = await avvia(casa, ctl)
    verifica("SPENTA dato vecchio: fail-safe subito, nessuna notifica",
             comandi(casa) == ["turn_on"] and notifiche(casa) == [], (comandi(casa), notifiche(casa)))
    casa, ctl = prepara(livello="60", eta_min=61, presa="on", opzioni={"probe": False})
    await avvia(casa, ctl)
    verifica("SPENTA in carica col dato di un'ora: nessuna sonda", notifiche(casa) == [], notifiche(casa))
    casa, ctl = prepara()
    verifica("PREDEFINITI sonda accesa, 60 minuti, 22-7",
             ctl.probe is True and ctl.probe_interval == 60 and ctl.night_start == time(22, 0)
             and ctl.night_end == time(7, 0),
             (ctl.probe, ctl.probe_interval, ctl.night_start, ctl.night_end))
    for dato, atteso in ((10, 30), (999, 240), ("x", 60), (45, 45)):
        casa, ctl = prepara(opzioni={"probe_interval": dato})
        verifica(f"INTERVALLO {dato!r} -> {atteso}", ctl.probe_interval == atteso, ctl.probe_interval)
    # Servizio notify mancante: niente sonda, fail-safe subito, una riga sola nel registro.
    REGISTRO_LOG.righe.clear()
    casa, ctl = prepara(livello="50", eta_min=200, servizio=False)
    t = await avvia(casa, ctl)
    verifica("SENZA NOTIFY fail-safe subito", comandi(casa) == ["turn_on"] and t.status == "failsafe",
             (comandi(casa), t.status))
    for _ in range(15):
        await avanza(300)
        await giro(ctl)
    avvisi = [r for r in REGISTRO_LOG.righe if "sonda non disponibile" in r]
    verifica("SENZA NOTIFY una riga sola nel registro", len(avvisi) == 1, avvisi)
    casa.services.disponibili.add(("notify", SERVIZIO))
    await avanza(300)
    await giro(ctl)
    verifica("SENZA NOTIFY poi il servizio torna: sonda", len(sonde(casa)) == 1, sonde(casa))
    verifica("SENZA NOTIFY ...e lo dice", any("di nuovo disponibile" in r for r in REGISTRO_LOG.righe),
             REGISTRO_LOG.righe)
    # Sensore non della companion: niente sonda, nemmeno se la sua voce ha un nome di
    # dispositivo che coincide con un servizio notify.
    casa, ctl = prepara(livello="50", eta_min=200, mobile_app=False)
    t = await avvia(casa, ctl)
    verifica("NON COMPANION fail-safe subito, nessuna notifica",
             comandi(casa) == ["turn_on"] and notifiche(casa) == [], (comandi(casa), notifiche(casa)))
    casa, ctl = prepara(livello="50", eta_min=200, mobile_app=False)
    REGISTRO[SENSORE].config_entry_id = "voce_altra"
    casa.voci["voce_altra"] = voce_app("voce_altra", "iPad Ingresso", "id-ipad-ingresso",
                                       dominio="fully_kiosk")
    t = await avvia(casa, ctl)
    verifica("NON COMPANION con voce somigliante: nessuna notifica, nessun tracker",
             notifiche(casa) == [] and t.tracker_entity is None, (notifiche(casa), t.tracker_entity))
    # Nome cambiato nell'app: il servizio si ricalcola.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    casa.voci["voce_app"].data["device_name"] = "Pannello Sala"
    casa.services.disponibili = {("notify", "mobile_app_pannello_sala")}
    await avanza(10)
    await riporta(casa, SENSORE)
    verifica("NOME CAMBIATO la cancellazione va al servizio nuovo",
             [c[1] for c in cancellazioni(casa)] == ["mobile_app_pannello_sala"], cancellazioni(casa))
    # Un errore della push (limite giornaliero, rete) con blocking=False resta nel registro di
    # HA e non torna al controller: e' il caso «nessuna risposta», provato sopra. Al
    # chiamante arriva solo il servizio sparito fra il controllo e la chiamata
    # (ServiceNotFound): preso, scritto nel registro, e allo scadere fail-safe.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    originale = casa.services.async_call

    async def sparito(dominio, servizio, dati, blocking=False):
        if dominio == "notify":
            raise RuntimeError(f"ServiceNotFound: notify.{servizio}")
        return await originale(dominio, servizio, dati, blocking)

    casa.services.async_call = sparito
    REGISTRO_LOG.righe.clear()
    t = await avvia(casa, ctl)
    verifica("SERVIZIO SPARITO nessuna eccezione, in attesa", t.probe_sent is not None, t.probe_sent)
    await avanza(61)
    verifica("SERVIZIO SPARITO allo scadere fail-safe",
             t.status == "failsafe" and comandi(casa) == ["turn_on"], (t.status, comandi(casa)))
    verifica("SERVIZIO SPARITO scritto nel registro", any("fallita" in r for r in REGISTRO_LOG.righe),
             REGISTRO_LOG.righe)
    # Due dispositivi con lo stesso nome nell'app: HA tiene un solo destinatario, la sonda
    # sveglierebbe l'altro. Niente sonda, una riga nel registro, fail-safe come prima.
    for nome_gemello in ("iPad Ingresso", "iPad-Ingresso"):
        casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
        casa.voci["voce_gemella"] = voce_app("voce_gemella", nome_gemello, "id-altro")
        REGISTRO_LOG.righe.clear()
        t = await avvia(casa, ctl)
        verifica(f"NOMI DOPPI ({nome_gemello}) nessuna notifica, fail-safe subito",
                 notifiche(casa) == [] and comandi(casa) == ["turn_on"], (notifiche(casa), comandi(casa)))
        verifica(f"NOMI DOPPI ({nome_gemello}) scritto nel registro",
                 any("sonda non disponibile" in r for r in REGISTRO_LOG.righe), REGISTRO_LOG.righe)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    casa.voci["voce_kiosk"] = voce_app("voce_kiosk", "iPad Ingresso", "id-altro", dominio="fully_kiosk")
    await avvia(casa, ctl)
    verifica("NOMI DOPPI un'altra integrazione con lo stesso nome non conta", len(sonde(casa)) == 1,
             sonde(casa))
    # Disabilitato con la sonda in attesa e risposta: vista subito, sonda chiusa con esito.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(5)
    await ctl.async_set_enabled("tablet_1", False)
    await avanza(10)
    await riporta(casa, SENSORE, "55")
    verifica("DISABILITATO risposta vista subito: chiusa, cancellata, esito positivo",
             t.probe_sent is None and t.probe_answered is True and len(cancellazioni(casa)) == 1
             and comandi(casa) == [], (t.probe_sent, t.probe_answered, cancellazioni(casa), comandi(casa)))
    # Disabilitato con la sonda in attesa: la sonda si chiude, il caricatore non si tocca.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(10)
    await ctl.async_set_enabled("tablet_1", False)
    verifica("DISABILITATO in attesa: non gestito, niente comandi",
             t.status == "disabled" and comandi(casa) == [], (t.status, comandi(casa)))
    await avanza(55)
    verifica("DISABILITATO allo scadere: sonda chiusa e cancellata",
             t.probe_sent is None and len(cancellazioni(casa)) == 1 and comandi(casa) == [],
             (t.probe_sent, cancellazioni(casa), comandi(casa)))
    for _ in range(15):
        await avanza(300)
        await giro(ctl)
    verifica("DISABILITATO nessuna nuova sonda", len(sonde(casa)) == 1, len(sonde(casa)))
    verifica("DISABILITATO nessuna notifica persistente", NOTIFICHE_PERSISTENTI == {},
             NOTIFICHE_PERSISTENTI)
    # Scarico: l'attesa in corso si cancella, e la notifica della sonda si toglie.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(10)
    await ctl.async_shutdown()
    vive = [a for a in ATTESE if a["vivo"]]
    verifica("SCARICO attesa cancellata", vive == [], vive)
    verifica("SCARICO ascolti tolti", all(not v["vivo"] for v in ASCOLTI), ASCOLTI)
    verifica("SCARICO sonda in attesa cancellata", len(cancellazioni(casa)) == 1 and t.probe_sent is None,
             (cancellazioni(casa), t.probe_sent))
    await ctl.async_reconcile()
    await ctl.async_force_charge("tablet_1")
    verifica("SCARICO dopo: il controller vecchio non fa piu' niente",
             comandi(casa) == [] and len(notifiche(casa)) == 2, (comandi(casa), notifiche(casa)))
    # Scarico mentre il comando bloccante a una presa e' in volo (due tablet): il resto
    # della riconciliazione non parte, niente sonde ne' attese a controller chiuso.
    casa, ctl = prepara(livello="10", eta_min=0)
    sensore_2, presa_2 = "sensor.ipad_sala_battery_level", "switch.presa_ipad_sala"
    casa.states.tutti[sensore_2] = Stato(sensore_2, "50", {}, adesso() - timedelta(minutes=200))
    casa.states.tutti[presa_2] = Stato(presa_2, "off")
    casa.voci["voce_sala"] = voce_app("voce_sala", "iPad Sala", "id-ipad-sala")
    REGISTRO[sensore_2] = types.SimpleNamespace(platform="mobile_app", config_entry_id="voce_sala",
                                                unique_id="webhook_sala_battery_level")
    casa.services.disponibili.add(("notify", "mobile_app_ipad_sala"))
    ctl.tablets.append(controller_mod.Tablet(
        id="tablet_2", name="iPad Sala", battery_entity=sensore_2, charger_entity=presa_2,
        min_level=20.0, max_level=80.0))
    originale = casa.services.async_call

    async def con_scarico(dominio, servizio, dati, blocking=False):
        risultato = await originale(dominio, servizio, dati, blocking)
        if dominio == "homeassistant" and dati["entity_id"] == PRESA:
            await ctl.async_shutdown()
        return risultato

    casa.services.async_call = con_scarico
    await avvia(casa, ctl)
    verifica("SCARICO IN VOLO il primo tablet comandato", comandi(casa) == ["turn_on"], comandi(casa))
    verifica("SCARICO IN VOLO secondo tablet: nessuna sonda, nessuna attesa",
             sonde(casa) == [] and not any(a["vivo"] for a in ATTESE), (sonde(casa), ATTESE))
    await avanza(120)
    verifica("SCARICO IN VOLO dopo: niente comandi al secondo tablet", comandi(casa) == ["turn_on"],
             comandi(casa))
    # Una sola attesa per tablet, anche dopo piu' sonde.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    for _ in range(5):
        await avanza(61)
        await avanza(3600)
        await giro(ctl)
    verifica("ATTESE una sola in memoria per tablet", len(ctl._attese) <= 1, ctl._attese)


async def arriva(casa, entity_id, stato, attributi=None) -> None:
    """Un'entita' che compare (ripristino all'avvio): state_changed con stato vecchio None."""
    casa.states.tutti[entity_id] = Stato(entity_id, stato, attributi)
    evento = types.SimpleNamespace(data={"entity_id": entity_id, "old_state": None},
                                   time_fired=adesso())
    for voce in list(ASCOLTI):
        if voce["vivo"] and voce["tipo"] == "cambio" and entity_id in voce["entita"]:
            await voce["azione"](evento)


async def prove_avvio_e_risposta() -> None:
    a_ora_locale(11)
    # Avvio di HA: le entita' della companion tornano una alla volta, il tracker prima
    # del sensore. Fino all'evento di avvio non si decide niente.
    for attributi_tracker, nome in (({"source_type": "gps"}, "tracker senza batteria (2027.1)"),
                                    ({"source_type": "gps", "battery_level": 85}, "tracker con batteria vecchia")):
        casa, ctl = prepara(livello="45", presa="on")
        casa.avviato = False
        casa.states.tutti.pop(SENSORE)
        casa.states.tutti.pop(TRACKER)
        t = await avvia(casa, ctl)
        await arriva(casa, TRACKER, "home", attributi_tracker)
        verifica(f"AVVIO {nome}: niente prima del sensore",
                 comandi(casa) == [] and notifiche(casa) == [] and NOTIFICHE_PERSISTENTI == {},
                 (comandi(casa), notifiche(casa), NOTIFICHE_PERSISTENTI))
        await arriva(casa, SENSORE, "45", {"unit_of_measurement": "%"})
        await giro(ctl)
        verifica(f"AVVIO {nome}: niente nemmeno dopo, fino all'avvio completato",
                 comandi(casa) == [] and notifiche(casa) == [], (comandi(casa), notifiche(casa)))
        verifica(f"AVVIO {nome}: un solo ascolto dell'evento di avvio", len(casa.all_avvio) == 1,
                 casa.all_avvio)
        await avvio_completato(casa)
        verifica(f"AVVIO {nome}: all'avvio completato decide il sensore (45, presa accesa)",
                 comandi(casa) == [] and sonde(casa) == [] and t.level == 45.0 and t.status == "charging",
                 (comandi(casa), sonde(casa), t.level, t.status))
    # Un comando diretto durante l'avvio non agisce subito, ma non si perde.
    casa, ctl = prepara(livello="50")
    casa.avviato = False
    t = await avvia(casa, ctl)
    await ctl.async_force_charge("tablet_1")
    verifica("AVVIO carica forzata durante l'avvio: nessun comando subito", comandi(casa) == [],
             comandi(casa))
    await avvio_completato(casa)
    verifica("AVVIO ...all'avvio completato: carica forzata", comandi(casa) == ["turn_on"] and
             t.status == "forced", (comandi(casa), t.status))
    # Ore del fail-safe sotto l'intervallo delle sonde (1 h e 120 min): dopo una sonda con
    # risposta, quando il dato torna vecchio si richiede subito invece di accendere.
    casa, ctl = prepara(livello="50", eta_min=200, tracker=False,
                        opzioni={"stale_hours": 1, "probe_interval": 120})
    t = await avvia(casa, ctl)
    await avanza(10)
    await riporta(casa, SENSORE)
    verifica("RISPOSTA prima sonda con risposta", t.probe_answered is True and comandi(casa) == [],
             (t.probe_answered, comandi(casa)))
    await avanza(61 * 60)
    await giro(ctl)
    verifica("RISPOSTA dato di nuovo vecchio dopo 61 min: sonda subito, niente fail-safe",
             len(sonde(casa)) == 2 and comandi(casa) == [] and NOTIFICHE_PERSISTENTI == {},
             (len(sonde(casa)), comandi(casa), NOTIFICHE_PERSISTENTI))
    await avanza(61)
    verifica("RISPOSTA ...stavolta nessuna risposta: fail-safe", comandi(casa) == ["turn_on"] and
             t.probe_answered is False, (comandi(casa), t.probe_answered))
    for _ in range(20):
        await avanza(300)
        await giro(ctl)
    verifica("RISPOSTA dopo una senza risposta si aspetta l'intervallo", len(sonde(casa)) == 2,
             len(sonde(casa)))
    await avanza(20 * 60)
    await giro(ctl)
    verifica("RISPOSTA ...trascorso l'intervallo: nuova sonda", len(sonde(casa)) == 3, len(sonde(casa)))


async def prove_ordine_init() -> None:
    """async_setup_entry vero: le entita' ripristinano prima che il controller decida."""
    a_ora_locale(11)
    casa, vecchio = prepara(livello="50", eta_min=200, batteria_tracker=50)
    voce = vecchio.entry
    voce.async_on_unload = lambda _f: None
    voce.add_update_listener = lambda _f: (lambda: None)
    casa.data = {}
    ordine: list[str] = []

    async def piattaforme(entry, _platforms):
        ordine.append("piattaforme")
        controller = casa.data[const.DOMAIN][entry.entry_id]
        # Lo switch «gestione carica» ripristina lo stato salvato: spento.
        await controller.async_set_enabled("tablet_1", False, riconcilia=False)

    async def nessuna_scheda(_hass):
        ordine.append("scheda")

    casa.config_entries.async_forward_entry_setups = piattaforme
    init_mod._async_registra_card = nessuna_scheda
    await init_mod.async_setup_entry(casa, voce)
    controller = casa.data[const.DOMAIN]["E1"]
    verifica("INIT piattaforme caricate", ordine == ["scheda", "piattaforme"], ordine)
    verifica("INIT tablet escluso ripristinato prima di decidere: niente sonde ne' comandi",
             sonde(casa) == [] and comandi(casa) == [] and controller.tablets[0].status == "disabled",
             (sonde(casa), comandi(casa), controller.tablets[0].status))


async def prove_seconda_verifica() -> None:
    # Fail-safe della sera: se la presa si spegne di notte (comando vocale, blackout della
    # sola presa, tasto) la si riaccende come di giorno. (24 ore di carica: senza limite.)
    a_ora_locale(21, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"failsafe_hours": 24})
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("NOTTE2 fail-safe alle 21:01 (sonda senza risposta)", comandi(casa) == ["turn_on"] and
             t.status == "failsafe", (comandi(casa), t.status))
    a_ora_locale(23, 0)
    casa.states.get(PRESA).state = "off"
    await giro(ctl)
    verifica("NOTTE2 ...presa spenta da fuori alle 23: riaccesa", comandi(casa) == ["turn_on", "turn_on"]
             and t.status == "failsafe", (comandi(casa), t.status))
    # Accensione fallita (presa Wi-Fi offline un attimo): di notte si riprova.
    a_ora_locale(21, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"failsafe_hours": 24})
    originale = casa.services.async_call
    falliti: list[str] = []

    async def presa_offline(dominio, servizio, dati, blocking=False):
        if dominio == "homeassistant" and not falliti:
            falliti.append(servizio)
            raise RuntimeError("presa offline")
        return await originale(dominio, servizio, dati, blocking)

    casa.services.async_call = presa_offline
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("NOTTE2 accensione fallita alle 21:01", falliti == ["turn_on"] and
             casa.states.get(PRESA).state == "off", (falliti, casa.states.get(PRESA).state))
    a_ora_locale(23, 0)
    await giro(ctl)
    verifica("NOTTE2 ...di notte si riprova", comandi(casa) == ["turn_on"] and
             casa.states.get(PRESA).state == "on", (comandi(casa), casa.states.get(PRESA).state))
    # Sonda che non si puo' mandare: al mattino non deciderebbe nessuno, fail-safe.
    for nome, argomenti in (("sensore non della companion", {"tracker": False, "mobile_app": False}),
                            ("companion senza notifiche", {"batteria_tracker": 50, "servizio": False})):
        a_ora_locale(23, 30)
        casa, ctl = prepara(livello="50", eta_min=200, **argomenti)
        t = await avvia(casa, ctl)
        verifica(f"NOTTE2 {nome}: fail-safe anche di notte", comandi(casa) == ["turn_on"] and
                 t.status == "failsafe", (comandi(casa), t.status))
    # Confine: il dato scade proprio all'inizio della notte (dorme), o un minuto prima (no).
    for eta, attesi, nome in ((240, [], "scade alle 22:00: dorme"),
                              (241, ["turn_on"], "scaduto alle 21:59: fail-safe")):
        a_ora_locale(23, 0)
        casa, ctl = prepara(livello="50", eta_min=eta, batteria_tracker=50)
        await avvia(casa, ctl)
        verifica(f"NOTTE2 dato che {nome}", comandi(casa) == attesi, comandi(casa))
    # Di notte con un dato vecchio valgono «carica ora», ricarica e critico; non si spegne mai.
    a_ora_locale(23, 30)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    verifica("NOTTE2 50 vecchio, presa spenta: resta spenta", comandi(casa) == [] and
             t.status == "discharging", (comandi(casa), t.status))
    await ctl.async_force_charge("tablet_1")
    verifica("NOTTE2 ...«carica ora»: accende", comandi(casa) == ["turn_on"] and t.status == "forced",
             (comandi(casa), t.status))
    a_ora_locale(23, 30)
    casa, ctl = prepara(livello="85", eta_min=200, batteria_tracker=85)
    t = await avvia(casa, ctl)
    await ctl.async_force_charge("tablet_1")
    verifica("NOTTE2 «carica ora» con 85 vecchio: accende, non si chiude sul dato vecchio",
             comandi(casa) == ["turn_on"] and t.force and t.status == "forced",
             (comandi(casa), t.force, t.status))
    for livello, stato in (("18", "charging"), ("10", "critical")):
        a_ora_locale(23, 30)
        casa, ctl = prepara(livello=livello, eta_min=200, batteria_tracker=float(livello))
        t = await avvia(casa, ctl)
        verifica(f"NOTTE2 {livello} vecchio di notte, presa spenta: accende ({stato})",
                 comandi(casa) == ["turn_on"] and t.status == stato, (comandi(casa), t.status))
    a_ora_locale(23, 30)
    casa, ctl = prepara(livello="85", eta_min=200, presa="on", batteria_tracker=85)
    t = await avvia(casa, ctl)
    verifica("NOTTE2 85 vecchio, presa accesa: non si spegne per un dato vecchio",
             comandi(casa) == [] and t.status == "charging", (comandi(casa), t.status))
    a_ora_locale(7, 0, giorno=23)
    await giro(ctl)
    await avanza(20)
    await riporta(casa, SENSORE)
    verifica("NOTTE2 ...alle 7 la sonda, risposta 85: si spegne", comandi(casa) == ["turn_off"] and
             len(sonde(casa)) == 1, (comandi(casa), sonde(casa)))
    # Riabilitato di notte con un dato vecchio di ore: non e' un tablet che dorme.
    a_ora_locale(14, 0)
    casa, ctl = prepara(livello="50", eta_min=0, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await ctl.async_set_enabled("tablet_1", False)
    a_ora_locale(23, 30)
    await giro(ctl)
    await ctl.async_set_enabled("tablet_1", True)
    verifica("NOTTE2 riabilitato alle 23:30 col dato delle 14: fail-safe", comandi(casa) == ["turn_on"]
             and t.status == "failsafe", (comandi(casa), t.status))
    # Risposta del tracker, poi sensore non disponibile: fail-safe subito, come nella 1.1.2.
    # (24 ore di carica: senza limite, qui si prova la regola della notte.)
    a_ora_locale(19, 0)
    casa, ctl = prepara(livello="85", eta_min=200, batteria_tracker=85, opzioni={"failsafe_hours": 24})
    t = await avvia(casa, ctl)
    await avanza(30)
    await riporta(casa, TRACKER, attributi={"source_type": "gps", "battery_level": 85})
    verifica("SENSORE SPENTO risposta del tracker: 85", t.level == 85.0 and t.probe_answered is True,
             (t.level, t.probe_answered))
    await avanza(600)
    await riporta(casa, SENSORE, "unavailable")
    verifica("SENSORE SPENTO ...poi sensore non disponibile: fail-safe subito",
             t.status == "failsafe" and comandi(casa) == ["turn_on"] and len(sonde(casa)) == 1,
             (t.status, comandi(casa), sonde(casa)))
    a_ora_locale(23, 0)
    await giro(ctl)
    verifica("SENSORE SPENTO ...anche di notte", t.status == "failsafe" and
             casa.states.get(PRESA).state == "on", (t.status, casa.states.get(PRESA).state))
    # Sensore che va e viene dopo una sonda con risposta: nessuna raffica di sonde.
    a_ora_locale(11)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(10)
    await riporta(casa, SENSORE)
    for _ in range(5):
        await avanza(20)
        await riporta(casa, SENSORE, "unavailable")
        await avanza(20)
        await riporta(casa, SENSORE, "50")
    verifica("ALTERNANZA sensore che va e viene: una sola sonda", len(sonde(casa)) == 1, sonde(casa))
    # Dato spontaneo dopo una sonda senza risposta (ore del fail-safe sotto l'intervallo):
    # quando torna vecchio si chiede subito invece di accendere.
    a_ora_locale(10)
    casa, ctl = prepara(livello="50", eta_min=200, tracker=False,
                        opzioni={"stale_hours": 1, "probe_interval": 120})
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("SPONTANEO sonda senza risposta: fail-safe", comandi(casa) == ["turn_on"], comandi(casa))
    await avanza(19 * 60)
    await riporta(casa, SENSORE, "85")
    verifica("SPONTANEO ...dato spontaneo a 85: stacca", comandi(casa) == ["turn_on", "turn_off"],
             comandi(casa))
    await avanza(61 * 60)
    await giro(ctl)
    verifica("SPONTANEO ...di nuovo vecchio: si chiede invece di accendere",
             len(sonde(casa)) == 2 and comandi(casa) == ["turn_on", "turn_off"],
             (sonde(casa), comandi(casa)))
    # Scarico durante il comando all'ultimo tablet: niente notifiche dal controller chiuso.
    a_ora_locale(11)
    casa, ctl = prepara(livello="50", eta_min=200, servizio=False)
    originale = casa.services.async_call

    async def con_scarico(dominio, servizio, dati, blocking=False):
        risultato = await originale(dominio, servizio, dati, blocking)
        if dominio == "homeassistant":
            await ctl.async_shutdown()
        return risultato

    casa.services.async_call = con_scarico
    await avvia(casa, ctl)
    verifica("SCARICO ULTIMO TABLET comando partito, nessuna notifica dal controller chiuso",
             comandi(casa) == ["turn_on"] and NOTIFICHE_PERSISTENTI == {},
             (comandi(casa), NOTIFICHE_PERSISTENTI))
    # Una registrazione vecchia dello stesso iPad, non caricata, non e' un nome doppio.
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    casa.voci["voce_vecchia"] = voce_app("voce_vecchia", "iPad Ingresso", "id-vecchio",
                                         stato=ConfigEntryState.NOT_LOADED)
    await avvia(casa, ctl)
    verifica("NOMI DOPPI una registrazione vecchia non caricata non conta", len(sonde(casa)) == 1,
             sonde(casa))
    # Scarico prima dello STARTED: l'attesa dell'avvio viene annullata.
    casa, ctl = prepara(livello="50", eta_min=200)
    casa.avviato = False
    await avvia(casa, ctl)
    await ctl.async_shutdown()
    verifica("AVVIO scarico prima dello STARTED: attesa annullata",
             not any(v["vivo"] for v in casa.all_avvio), casa.all_avvio)
    await avvio_completato(casa)
    verifica("AVVIO ...allo STARTED il controller scaricato non fa niente",
             comandi(casa) == [] and notifiche(casa) == [], (comandi(casa), notifiche(casa)))


async def prove_fascia() -> None:
    d = controller_mod.durata_notte
    for inizio, fine, attesa in (("22:00:00", "07:00:00", timedelta(hours=9)),
                                 ("01:00:00", "05:00:00", timedelta(hours=4)),
                                 ("07:00:00", "22:00:00", timedelta(hours=15)),
                                 ("00:01:00", "00:00:00", timedelta(hours=23, minutes=59)),
                                 ("22:00:00", "22:00:00", timedelta(0))):
        verifica(f"FASCIA durata {inizio}-{fine}", d(inizio, fine) == attesa, d(inizio, fine))
    flusso = config_flow_mod.NexusTabletChargeConfigFlow()
    flusso._data = {"name": "Tablet"}
    dati = {"probe": True, "probe_interval": 60, "night_start": "07:00:00", "night_end": "22:00:00"}
    esito = await flusso.async_step_sonda(dict(dati))
    verifica("FASCIA configurazione: 15 ore rifiutate", esito["type"] == "form" and
             esito["errors"] == {"night_end": "notte_troppo_lunga"}, esito)
    verifica("FASCIA configurazione: il modulo ripropone gli orari scritti",
             ("night_start", "07:00:00") in esito["data_schema"], list(esito["data_schema"]))
    esito = await flusso.async_step_sonda({**dati, "night_start": "22:00:00", "night_end": "07:00:00"})
    verifica("FASCIA configurazione: 9 ore accettate", esito["type"] == "create_entry" and
             esito["data"]["night_end"] == "07:00:00", esito)
    opzioni = config_flow_mod.NexusTabletChargeOptionsFlow()
    opzioni.config_entry = types.SimpleNamespace(data={"name": "Tablet", "tablets": []}, options={})
    esito = await opzioni.async_step_sonda({**dati, "night_start": "00:01:00", "night_end": "00:00:00"})
    verifica("FASCIA opzioni: 00:01-00:00 rifiutata", esito["type"] == "form" and
             esito["errors"] == {"night_end": "notte_troppo_lunga"}, esito)
    esito = await opzioni.async_step_sonda({**dati, "night_start": "20:00:00", "night_end": "08:00:00"})
    verifica("FASCIA opzioni: 12 ore esatte accettate", esito["type"] == "create_entry" and
             esito["data"]["night_start"] == "20:00:00", esito)


async def prove_terza_verifica() -> None:
    # Riavvio di HA la sera, con il tablet in fail-safe: il sensore torna col valore salvato e
    # l'istante dell'avvio. Quel valore non vale per la regola della notte.
    a_ora_locale(20, 0)
    casa, ctl = prepara(livello="80", eta_min=200, batteria_tracker=80)
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("RIAVVIO fail-safe alle 20:01", comandi(casa) == ["turn_on"] and t.status == "failsafe",
             (comandi(casa), t.status))
    await ctl.async_shutdown()
    a_ora_locale(23, 0)
    casa.avviato = False
    ctl = ChargeController(casa, ctl.entry)
    await ctl.async_setup()
    casa.states.tutti[SENSORE] = Stato(SENSORE, "80", {"unit_of_measurement": "%"})
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    # Dalla 1.2.0 il fail-safe era in corso (inizio salvato alle 20:00): il valore rimesso non
    # e' un dato nuovo, il fail-safe continua col suo conteggio. Alle 23 le 2 ore sono finite.
    verifica("RIAVVIO alle 23: fail-safe in corso, valore ripristinato: continua, in pausa",
             comandi(casa) == ["turn_on", "turn_off"] and t.status == "failsafe_pause",
             (comandi(casa), t.status))
    a_ora_locale(2, 5, giorno=23)
    await giro(ctl)
    verifica("RIAVVIO ...alle 2:05 sempre in pausa, non «dorme»",
             comandi(casa) == ["turn_on", "turn_off"] and t.status == "failsafe_pause",
             (comandi(casa), t.status))
    # Riavvio la sera senza un fail-safe in corso: il valore rimesso (istante delle 21:30)
    # sembrerebbe arrivato poco prima della notte, ma non vale per la regola della notte.
    a_ora_locale(21, 30)
    casa, ctl = prepara(livello="60", eta_min=0, batteria_tracker=60)
    casa.avviato = False
    await ctl.async_setup()
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    verifica("RIAVVIO 21:30 senza fail-safe in corso: soglie sul valore rimesso",
             t.status == "discharging" and comandi(casa) == [] and t.failsafe_since is None,
             (t.status, comandi(casa), t.failsafe_since))
    a_ora_locale(1, 0, giorno=23)
    await giro(ctl)
    verifica("RIAVVIO ...all'1 il valore rimesso e' vecchio: fail-safe, non «dorme»",
             comandi(casa) == ["turn_on"] and t.status == "failsafe", (comandi(casa), t.status))
    # Dopo il riavvio un invio vero del tablet torna a valere per la regola della notte.
    a_ora_locale(23, 0)
    casa, ctl = prepara(livello="60", eta_min=0, batteria_tracker=60)
    casa.avviato = False
    await ctl.async_setup()
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    await avanza(600)
    await riporta(casa, SENSORE, "59")
    a_ora_locale(2, 30, giorno=23)
    await giro(ctl)
    verifica("RIAVVIO invio vero dopo l'avvio (23:10), vecchio alle 2:30: dorme",
             comandi(casa) == [] and t.status == "discharging" and t.stale, (comandi(casa), t.status, t.stale))
    # Ricarica della voce di notte (HA gia' avviato): gli istanti dei sensori sono veri.
    a_ora_locale(21, 30)
    casa, ctl = prepara(livello="60", eta_min=0, batteria_tracker=60)
    await avvia(casa, ctl)
    await ctl.async_shutdown()
    a_ora_locale(23, 0)
    ctl = ChargeController(casa, ctl.entry)
    t = await avvia(casa, ctl)
    a_ora_locale(1, 0, giorno=23)
    await giro(ctl)
    verifica("RICARICA di notte: il dato delle 21:30, vecchio all'1, dorme",
             comandi(casa) == [] and t.stale and t.status == "discharging", (comandi(casa), t.stale, t.status))
    # Ore del fail-safe lunghe: il dato deve essere arrivato al piu' 3 ore prima della notte.
    a_ora_locale(22, 30)
    casa, ctl = prepara(livello="30", eta_min=24 * 60 + 1, batteria_tracker=30, opzioni={"stale_hours": 24})
    t = await avvia(casa, ctl)
    verifica("ORE LUNGHE (24 h) dato del giorno prima alle 22:29: fail-safe, non «dorme»",
             comandi(casa) == ["turn_on"] and t.status == "failsafe", (comandi(casa), t.status))
    # Ore del fail-safe corte: il margine e' quello, non tre ore.
    a_ora_locale(21, 30)
    casa, ctl = prepara(livello="50", eta_min=61, batteria_tracker=50, opzioni={"stale_hours": 1})
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("ORE CORTE (1 h) dato delle 20:29, fail-safe alle 21:31", t.status == "failsafe" and
             comandi(casa) == ["turn_on"], (t.status, comandi(casa)))
    a_ora_locale(22, 30)
    await giro(ctl)
    verifica("ORE CORTE ...alle 22:30 resta il fail-safe", t.status == "failsafe", t.status)


CHIAVE_DISCO = "nexus_tablet_charge.E1"


def inizio_su_disco(tablet_id="tablet_1"):
    return (((DISCO.get(CHIAVE_DISCO) or {}).get("failsafe") or {}).get(tablet_id) or {}).get("since")


def su_disco(inizi: dict, sensori: dict | None = None) -> None:
    """Scrive il file del fail-safe: {tablet_id: inizio}, sensore di default SENSORE."""
    DISCO[CHIAVE_DISCO] = {"failsafe": {
        tid: {"since": inizio, "battery_entity": (sensori or {}).get(tid, SENSORE)}
        for tid, inizio in inizi.items()}}


def iso_locale(ore: int, minuti: int = 0, giorno: int = 22) -> str:
    return datetime(2026, 12, giorno, ore, minuti, tzinfo=LOCALE).astimezone(UTC).isoformat()


async def prove_limite_failsafe() -> None:
    # Il giro di base: 2 ore accesa dall'inizio del fail-safe, poi pausa fino al giorno dopo.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    scrivi_in_ritardo()
    verifica("LIMITE fail-safe alle 11:01: acceso, inizio salvato alle 11:00",
             comandi(casa) == ["turn_on"] and t.status == "failsafe" and inizio_su_disco() == iso_locale(11),
             (comandi(casa), t.status, inizio_su_disco()))
    verifica("LIMITE nessuna ripresa da annunciare finche' carica", ctl.prossima_carica_failsafe(t) is None,
             ctl.prossima_carica_failsafe(t))
    a_ora_locale(12, 30)
    await giro(ctl)
    await avanza(61)
    verifica("LIMITE 12:31: ancora nelle ore di carica", comandi(casa) == ["turn_on"] and t.status == "failsafe",
             (comandi(casa), t.status))
    a_ora_locale(13, 1)
    await giro(ctl)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("LIMITE 13:01: spento, in pausa", comandi(casa) == ["turn_on", "turn_off"] and
             t.status == "failsafe_pause" and ctl.group_status == "failsafe", (comandi(casa), t.status))
    verifica("LIMITE notifica: ore finite, si riaccende alle 11:00 del 23/12 per altre 2 ore",
             "Le ore di carica di questo giro sono finite" in testo
             and "alle 11:00 del 23/12 per altre 2 ore" in testo and "rimasto acceso" not in testo, testo)
    verifica("LIMITE prossima carica = inizio + 24 ore",
             ctl.prossima_carica_failsafe(t) == datetime.fromisoformat(iso_locale(11, giorno=23)),
             ctl.prossima_carica_failsafe(t))
    a_ora_locale(20, 0)
    await giro(ctl)
    await avanza(61)
    verifica("LIMITE 20:01: sempre in pausa (le sonde continuano)", comandi(casa) == ["turn_on", "turn_off"]
             and t.status == "failsafe_pause", (comandi(casa), t.status))
    a_ora_locale(11, 0, giorno=23)
    await giro(ctl)
    await avanza(61)
    verifica("LIMITE giorno dopo 11:01: riacceso", comandi(casa) == ["turn_on", "turn_off", "turn_on"]
             and t.status == "failsafe", (comandi(casa), t.status))
    a_ora_locale(13, 1, giorno=23)
    await giro(ctl)
    await avanza(61)
    verifica("LIMITE giorno dopo 13:02: di nuovo in pausa",
             comandi(casa) == ["turn_on", "turn_off", "turn_on", "turn_off"] and t.status == "failsafe_pause",
             (comandi(casa), t.status))
    a_ora_locale(13, 30, giorno=23)
    await riporta(casa, SENSORE, "45")
    scrivi_in_ritardo()
    verifica("LIMITE dato fresco: soglie, conteggio azzerato, notifica ritirata",
             t.status == "discharging" and t.failsafe_since is None and inizio_su_disco() is None
             and NOTIFICHE_PERSISTENTI == {} and casa.states.get(PRESA).state == "off",
             (t.status, t.failsafe_since, inizio_su_disco(), NOTIFICHE_PERSISTENTI))
    # Un fail-safe nuovo riparte con le ore intere.
    a_ora_locale(17, 0, giorno=23)
    await giro(ctl)
    await avanza(61)
    a_ora_locale(18, 50, giorno=23)
    await giro(ctl)
    await avanza(61)
    verifica("LIMITE fail-safe nuovo alle 17:00: alle 18:51 ancora acceso",
             t.status == "failsafe" and casa.states.get(PRESA).state == "on", (t.status, comandi(casa)))

    # Ricarica della voce (HA avviato) a meta' delle ore di carica: il conteggio continua, anche
    # con la scrittura su disco ancora in ritardo (la forza lo scarico).
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(12, 0)
    await ctl.async_shutdown()
    verifica("RICARICA lo scarico scrive l'inizio anche senza la scrittura in ritardo",
             inizio_su_disco() == iso_locale(11), (inizio_su_disco(), DISCO))
    ctl = ChargeController(casa, ctl.entry)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(13, 1)
    await giro(ctl)
    await avanza(61)  # la sonda delle 13:01 (l'ultima alle 12:00) tiene lo stato un minuto
    verifica("RICARICA il conteggio riparte dalle 11, non dalle 12: in pausa alle 13:02",
             comandi(casa) == ["turn_on", "turn_off"] and t.status == "failsafe_pause", (comandi(casa), t.status))

    # Riavvio di HA nelle ore di carica: i valori rimessi sembrano freschi, ma il fail-safe era
    # in corso e continua col suo conteggio, finche' il tablet non manda davvero.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(12, 0)
    await ctl.async_shutdown()
    casa.avviato = False
    ctl = ChargeController(casa, ctl.entry)
    await ctl.async_setup()
    casa.states.tutti[SENSORE] = Stato(SENSORE, "50", {"unit_of_measurement": "%"})
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    await avanza(61)
    verifica("RIAVVIO2 valore rimesso: resta in fail-safe, acceso, una sonda",
             t.status == "failsafe" and comandi(casa) == ["turn_on"] and len(sonde(casa)) == 2,
             (t.status, comandi(casa), len(sonde(casa))))
    a_ora_locale(13, 1)
    await giro(ctl)
    await avanza(61)
    verifica("RIAVVIO2 ...alle 13:02 in pausa: le ore contano dalle 11",
             comandi(casa) == ["turn_on", "turn_off"] and t.status == "failsafe_pause", (comandi(casa), t.status))
    await riporta(casa, SENSORE, "50")
    verifica("RIAVVIO2 ...invio vero (valore identico): fail-safe finito, soglie",
             t.status == "discharging" and t.failsafe_since is None, (t.status, t.failsafe_since))
    # Senza un fail-safe in corso il valore rimesso vale come prima (limite noto della 1.1.2).
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=0, presa="on")
    casa.avviato = False
    await ctl.async_setup()
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    verifica("RIAVVIO2 nessun fail-safe in corso: soglie sul valore rimesso",
             t.status == "charging" and comandi(casa) == [], (t.status, comandi(casa)))

    # «Carica ora» in pausa: le ore di carica ripartono da adesso.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(14, 0)
    await giro(ctl)
    await avanza(61)
    verifica("CARICA ORA prima: in pausa alle 14:01", t.status == "failsafe_pause", t.status)
    await ctl.async_force_charge("tablet_1")
    verifica("CARICA ORA in pausa: riacceso subito, conteggio dalle 14:01",
             t.status == "failsafe" and casa.states.get(PRESA).state == "on"
             and t.failsafe_since == adesso(), (t.status, casa.states.get(PRESA).state, t.failsafe_since))
    a_ora_locale(15, 55)
    await giro(ctl)
    await avanza(61)
    verifica("CARICA ORA ...alle 15:56 ancora acceso", t.status == "failsafe", t.status)
    a_ora_locale(16, 5)
    await giro(ctl)
    verifica("CARICA ORA ...alle 16:05 in pausa", t.status == "failsafe_pause", t.status)
    await riporta(casa, SENSORE, "60")
    verifica("CARICA ORA ...poi un dato a 60: carica forzata fino alla soglia di stop",
             t.status == "forced" and casa.states.get(PRESA).state == "on", (t.status, casa.states.get(PRESA).state))
    # Fuori dal fail-safe il pulsante non tocca il conteggio.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=0)
    t = await avvia(casa, ctl)
    await ctl.async_force_charge("tablet_1")
    verifica("CARICA ORA fuori dal fail-safe: nessun conteggio", t.failsafe_since is None and
             t.status == "forced", (t.failsafe_since, t.status))

    # Le ore configurabili: 24 = sempre acceso, 1 = un'ora; valori fuori scala riportati dentro.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"failsafe_hours": 24})
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(17, 30, giorno=23)
    await giro(ctl)
    await avanza(61)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("ORE 24: dopo 30 ore ancora acceso", t.status == "failsafe" and comandi(casa) == ["turn_on"],
             (t.status, comandi(casa)))
    verifica("ORE 24: la notifica non promette un limite", "al massimo" not in testo and
             "acceso in via precauzionale." in testo, testo)
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"failsafe_hours": 1})
    t = await avvia(casa, ctl)
    await avanza(61)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("ORE 1: la notifica dice «al massimo per un'ora ogni 24»", "al massimo per un'ora ogni 24" in testo,
             testo)
    a_ora_locale(12, 1)
    await giro(ctl)
    await avanza(61)  # la sonda delle 12:01 tiene lo stato un minuto
    verifica("ORE 1: alle 12:02 in pausa", t.status == "failsafe_pause", t.status)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("ORE 1 in pausa: «per un'altra ora»", "per un'altra ora" in testo and "altre 1" not in testo, testo)
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=61, batteria_tracker=50, opzioni={"stale_hours": 1})
    t = await avvia(casa, ctl)
    await avanza(61)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("ORE SENZA DATI 1: «da piu' di un'ora»", "da piu' di un'ora" in testo and "1 ore" not in testo,
             testo)
    for valore, atteso in (("abc", 2), (0, 1), (99, 24), ("3", 3), (None, 2)):
        _casa, c = prepara(opzioni={"failsafe_hours": valore})
        verifica(f"ORE opzione {valore!r} -> {atteso}", c.failsafe_hours == atteso, c.failsafe_hours)

    # Il file su disco: guasto, inizio nel futuro, senza fuso, illeggibile, di un altro tablet.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    STORE_GUASTO[0] = True
    REGISTRO_LOG.righe.clear()
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("DISCO guasto: si parte lo stesso, con una riga nel registro",
             t.status == "failsafe" and any("non letto" in r for r in REGISTRO_LOG.righe),
             (t.status, REGISTRO_LOG.righe))
    for nome, salvato in (("nel futuro", (adesso() + timedelta(hours=1)).isoformat()),
                          ("senza fuso", "2026-12-22T09:00:00"),
                          ("illeggibile", "ieri"),
                          ("numero", 12)):
        a_ora_locale(11, 0)
        casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
        su_disco({"tablet_1": salvato})
        t = await avvia(casa, ctl)
        verifica(f"DISCO inizio {nome}: si conta da adesso", t.failsafe_since == adesso(),
                 t.failsafe_since)
    for nome, contenuto in (("lista", ["x"]), ("voce stringa", {"failsafe": {"tablet_1": "x"}}),
                            ("formato vecchio", {"failsafe_since": {"tablet_1": iso_locale(8)}}),
                            ("senza sensore", {"failsafe": {"tablet_1": {"since": iso_locale(8)}}})):
        a_ora_locale(11, 0)
        casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
        DISCO[CHIAVE_DISCO] = contenuto
        t = await avvia(casa, ctl)
        verifica(f"DISCO {nome}: ignorato, si conta da adesso", t.failsafe_since == adesso(),
                 t.failsafe_since)
    # Inizio nel futuro con un valore rimesso dal riavvio: il fail-safe resta in corso.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=0, batteria_tracker=50)
    su_disco({"tablet_1": iso_locale(11, 20)})
    casa.avviato = False
    await ctl.async_setup()
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    await avanza(61)
    verifica("DISCO inizio nel futuro + valore rimesso: fail-safe in corso, conteggio da adesso",
             t.status == "failsafe" and t.failsafe_since is not None
             and t.failsafe_since <= adesso() - timedelta(seconds=60), (t.status, t.failsafe_since))
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    su_disco({"tablet_99": iso_locale(8)}, {"tablet_99": "sensor.ipad_tolto_battery_level"})
    t = await avvia(casa, ctl)
    scrivi_in_ritardo()
    verifica("DISCO inizio di un tablet che non c'e': ignorato, e tolto dal file",
             t.failsafe_since == adesso() and inizio_su_disco("tablet_99") is None
             and inizio_su_disco() == adesso().isoformat(), (t.failsafe_since, DISCO))
    # Un tablet tolto prima di questo: lui scala da tablet_2 a tablet_1, il conteggio resta.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    su_disco({"tablet_1": iso_locale(8), "tablet_2": iso_locale(9)},
             {"tablet_1": "sensor.ipad_tolto_battery_level", "tablet_2": SENSORE})
    t = await avvia(casa, ctl)
    await avanza(61)
    scrivi_in_ritardo()
    verifica("DISCO tablet scalato di posizione: tiene il suo inizio (9:00), in pausa alle 11",
             t.failsafe_since == datetime.fromisoformat(iso_locale(9)) and t.status == "failsafe_pause"
             and inizio_su_disco() == iso_locale(9) and inizio_su_disco("tablet_2") is None,
             (t.failsafe_since, t.status, DISCO))
    # Al posto del tablet ce n'e' un altro (stesso id, sensore diverso): non eredita.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=0, batteria_tracker=50)
    su_disco({"tablet_1": iso_locale(8)}, {"tablet_1": "sensor.ipad_vecchio_battery_level"})
    t = await avvia(casa, ctl)
    scrivi_in_ritardo()
    verifica("DISCO stesso id, altro sensore: niente inizio ereditato, file ripulito",
             t.failsafe_since is None and t.status == "discharging" and DISCO[CHIAVE_DISCO] == {"failsafe": {}},
             (t.failsafe_since, t.status, DISCO))
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    su_disco({"tablet_1": iso_locale(8)})
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("DISCO inizio delle 8 letto: alle 11 le 2 ore sono finite, in pausa",
             t.status == "failsafe_pause" and comandi(casa) == [], (t.status, comandi(casa)))
    await init_mod.async_remove_entry(casa, ctl.entry)
    verifica("DISCO voce eliminata: file tolto", CHIAVE_DISCO not in DISCO, DISCO)

    # Gestione spenta durante il fail-safe: il conteggio finisce, riaccesa riparte intero.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(12, 0)
    await ctl.async_set_enabled("tablet_1", False)
    verifica("GESTIONE spenta: conteggio finito", t.failsafe_since is None and t.status == "disabled",
             (t.failsafe_since, t.status))
    a_ora_locale(13, 30)
    await ctl.async_set_enabled("tablet_1", True)
    await avanza(61)
    a_ora_locale(15, 25)
    await giro(ctl)
    await avanza(61)
    verifica("GESTIONE riaccesa alle 13:30: alle 15:26 ancora nelle ore di carica", t.status == "failsafe",
             t.status)

    # Sensore non disponibile: stesso limite, notifica giusta.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="unavailable", tracker=False)
    t = await avvia(casa, ctl)
    await avanza(61)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("SENSORE SPENTO limite: notifica «livello non valido»", "livello di batteria valido" in testo, testo)
    a_ora_locale(13, 1)
    await giro(ctl)
    await avanza(61)
    verifica("SENSORE SPENTO limite: alle 13:02 in pausa", t.status == "failsafe_pause" and
             casa.states.get(PRESA).state == "off", (t.status, casa.states.get(PRESA).state))

    # Di notte (nessuna sonda) il giro continua: inizio alle 23:30, pausa all'1:31.
    a_ora_locale(23, 30)
    casa, ctl = prepara(livello="unavailable", tracker=False)
    t = await avvia(casa, ctl)
    verifica("NOTTE limite: acceso subito alle 23:30", t.status == "failsafe" and comandi(casa) == ["turn_on"],
             (t.status, comandi(casa)))
    a_ora_locale(1, 31, giorno=23)
    await giro(ctl)
    verifica("NOTTE limite: all'1:31 in pausa", t.status == "failsafe_pause" and
             comandi(casa) == ["turn_on", "turn_off"], (t.status, comandi(casa)))

    # In pausa, durante l'attesa di una sonda il caricatore resta spento; con la risposta si
    # torna alle soglie.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="15", eta_min=200, batteria_tracker=15)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(13, 1)
    await giro(ctl)
    await avanza(61)
    a_ora_locale(14, 10)
    await giro(ctl)
    verifica("PAUSA sonda in attesa: caricatore fermo", casa.states.get(PRESA).state == "off" and
             t.probe_sent is not None, (casa.states.get(PRESA).state, t.probe_sent))
    await avanza(5)
    await riporta(casa, SENSORE, "10")
    verifica("PAUSA ...risposta 10%: critico, acceso", t.status == "critical" and
             casa.states.get(PRESA).state == "on" and t.failsafe_since is None,
             (t.status, casa.states.get(PRESA).state, t.failsafe_since))

    # Il flusso: il campo nuovo c'e', col suo valore proposto, e si salva come intero.
    verifica("FLUSSO protezioni: campo ore di carica, 2 proposte",
             ("failsafe_hours", 2) in config_flow_mod._sicurezza_schema({}),
             list(config_flow_mod._sicurezza_schema({})))
    flusso = config_flow_mod.NexusTabletChargeConfigFlow()
    flusso._data = {"name": "Tablet"}
    await flusso.async_step_sicurezza({"critical": 15, "stale_hours": 3, "failsafe_hours": 4.0})
    verifica("FLUSSO configurazione: ore salvate come intero", flusso._data.get("failsafe_hours") == 4
             and isinstance(flusso._data.get("failsafe_hours"), int), flusso._data)
    opzioni = config_flow_mod.NexusTabletChargeOptionsFlow()
    opzioni.config_entry = types.SimpleNamespace(data={"name": "Tablet", "tablets": []},
                                                 options={"failsafe_hours": 6})
    verifica("FLUSSO opzioni: propone il valore salvato",
             ("failsafe_hours", 6) in config_flow_mod._sicurezza_schema(opzioni._current),
             list(config_flow_mod._sicurezza_schema(opzioni._current)))
    esito = await opzioni.async_step_sicurezza({"critical": 15, "stale_hours": 3, "failsafe_hours": 5})
    verifica("FLUSSO opzioni: ore salvate", esito["type"] == "create_entry" and
             esito["data"]["failsafe_hours"] == 5, esito)


async def prove_revisione_limite() -> None:
    presa = lambda casa, eid=PRESA: casa.states.get(eid).state  # noqa: E731

    # Riavvio di HA in pausa, poi ricarica della voce: il valore rimesso (18, sotto la soglia
    # di ricarica) resta un valore rimesso anche per il controller nuovo.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(14, 0)
    await giro(ctl)
    await avanza(61)
    a_ora_locale(15, 0)
    await ctl.async_shutdown()
    casa.avviato = False
    ctl = ChargeController(casa, ctl.entry)
    await ctl.async_setup()
    casa.states.tutti[SENSORE] = Stato(SENSORE, "18", {"unit_of_measurement": "%"})
    await avanza(20)
    await avvio_completato(casa)
    await avanza(61)
    t = ctl.tablets[0]
    verifica("RIAVVIO+RICARICA 15:01 dopo il riavvio: in pausa, presa spenta",
             t.status == "failsafe_pause" and presa(casa) == "off", (t.status, presa(casa)))
    a_ora_locale(15, 30)
    await ctl.async_shutdown()
    ctl = ChargeController(casa, ctl.entry)
    t = await avvia(casa, ctl)
    await avanza(61)
    scrivi_in_ritardo()
    verifica("RIAVVIO+RICARICA ricarica alle 15:30: resta in pausa, presa spenta, inizio dalle 11",
             t.status == "failsafe_pause" and presa(casa) == "off" and inizio_su_disco() == iso_locale(11),
             (t.status, presa(casa), inizio_su_disco()))
    await riporta(casa, SENSORE, "18")
    verifica("RIAVVIO+RICARICA ...invio vero del tablet (18): soglie, presa accesa",
             t.status == "charging" and presa(casa) == "on" and t.failsafe_since is None,
             (t.status, presa(casa), t.failsafe_since))

    # Orologio che torna indietro di due giorni a fail-safe in corso: la carica resta limitata.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="unavailable", tracker=False)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(11, 5, giorno=20)
    await giro(ctl)
    verifica("OROLOGIO indietro: il conteggio riparte da adesso, acceso",
             t.failsafe_since == adesso() and t.status == "failsafe" and presa(casa) == "on",
             (t.failsafe_since, t.status, presa(casa)))
    a_ora_locale(13, 6, giorno=20)
    await giro(ctl)
    verifica("OROLOGIO ...due ore dopo: in pausa, non 50 ore accesa", t.status == "failsafe_pause"
             and presa(casa) == "off", (t.status, presa(casa)))

    # «Carica ora» in pausa con una sonda dovuta: per il minuto dell'attesa niente ripresa al
    # giorno dopo, ne' nell'attributo ne' nella notifica.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(14, 0)
    await giro(ctl)
    await avanza(61)
    a_ora_locale(15, 30)
    await ctl.async_force_charge("tablet_1")
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("CARICA ORA con sonda in attesa: nessuna ripresa annunciata",
             t.probe_sent is not None and ctl.prossima_carica_failsafe(t) is None and "si riaccende" not in testo,
             (t.probe_sent, ctl.prossima_carica_failsafe(t), testo))
    await avanza(61)
    verifica("CARICA ORA ...finita l'attesa: acceso", t.status == "failsafe" and presa(casa) == "on",
             (t.status, presa(casa)))
    # Inizio di un giro nuovo con la sonda in attesa: lo stesso.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(13, 30)
    await giro(ctl)
    await avanza(61)
    a_ora_locale(11, 0, giorno=23)
    await giro(ctl)
    verifica("GIRO NUOVO con sonda in attesa: non annuncia il 24/12",
             t.probe_sent is not None and ctl.prossima_carica_failsafe(t) is None,
             (t.probe_sent, ctl.prossima_carica_failsafe(t)))

    # Ore di carica che finiscono con una sonda in partenza: la presa resta accesa il minuto
    # dell'attesa, e la notifica non dice ancora «spento».
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(13, 0)
    await giro(ctl)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("FINE ORE con sonda in attesa: ancora acceso, nessuna ripresa, niente «spento»",
             t.probe_sent is not None and t.status == "failsafe" and presa(casa) == "on"
             and ctl.prossima_carica_failsafe(t) is None and "spento" not in testo,
             (t.probe_sent, t.status, presa(casa), ctl.prossima_carica_failsafe(t), testo))
    await avanza(61)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("FINE ORE ...finita l'attesa: in pausa, ripresa annunciata",
             t.status == "failsafe_pause" and presa(casa) == "off" and "si riaccende alle 11:00 del 23/12" in testo,
             (t.status, presa(casa), testo))
    # Riavvio di HA in pausa: dopo lo STARTED, nel minuto della sonda lo stato e' ancora quello
    # di default; l'attributo della ripresa non lo contraddice.
    a_ora_locale(14, 0)
    await ctl.async_shutdown()
    casa.avviato = False
    ctl = ChargeController(casa, ctl.entry)
    await ctl.async_setup()
    casa.states.tutti[SENSORE] = Stato(SENSORE, "50", {"unit_of_measurement": "%"})
    await avanza(20)
    await avvio_completato(casa)
    t = ctl.tablets[0]
    s = sensor_mod.TabletStatusSensor(ctl, t)
    verifica("RIAVVIO IN PAUSA durante la sonda: stato di default, nessuna ripresa esposta",
             t.probe_sent is not None and s.native_value != "failsafe_pause"
             and s.extra_state_attributes["failsafe_next_charge"] is None
             and s.extra_state_attributes["failsafe_since"] is None,
             (t.probe_sent, s.native_value, s.extra_state_attributes))
    await avanza(61)
    verifica("RIAVVIO IN PAUSA ...finita l'attesa: in pausa, ripresa alle 11 del 23/12",
             s.native_value == "failsafe_pause"
             and s.extra_state_attributes["failsafe_next_charge"] == iso_locale(11, giorno=23),
             (s.native_value, s.extra_state_attributes))

    # Ore cambiate a fail-safe in corso (ricarica della voce): valgono subito.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"failsafe_hours": 24})
    t = await avvia(casa, ctl)
    await avanza(61)
    a_ora_locale(16, 0)
    await ctl.async_shutdown()
    ctl.entry.options = {"failsafe_hours": 2}
    ctl = ChargeController(casa, ctl.entry)
    t = await avvia(casa, ctl)
    await avanza(61)
    testo = next(iter(NOTIFICHE_PERSISTENTI.values()), "")
    verifica("OPZIONI 24 -> 2 dopo 5 ore: in pausa, testo senza «rimasto acceso»",
             t.status == "failsafe_pause" and presa(casa) == "off"
             and "Le ore di carica di questo giro sono finite" in testo, (t.status, presa(casa), testo))
    await ctl.async_shutdown()
    ctl.entry.options = {"failsafe_hours": 24}
    ctl = ChargeController(casa, ctl.entry)
    t = await avvia(casa, ctl)
    await avanza(61)
    verifica("OPZIONI 2 -> 24 in pausa: riacceso", t.status == "failsafe" and presa(casa) == "on",
             (t.status, presa(casa)))

    # Due tablet nella stessa voce: due conteggi indipendenti, anche dopo la ricarica.
    sensore2, presa2 = "sensor.ipad_cucina_battery_level", "switch.presa_ipad_cucina"
    t1 = {"id": "tablet_1", "name": "iPad Ingresso", "battery_entity": SENSORE,
          "charger_entity": PRESA, "min_level": 20.0, "max_level": 80.0}
    t2 = {"id": "tablet_2", "name": "iPad Cucina", "battery_entity": sensore2,
          "charger_entity": presa2, "min_level": 20.0, "max_level": 80.0}
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50, opzioni={"tablets": [t1, t2]})
    casa.states.tutti[sensore2] = Stato(sensore2, "unavailable", {})
    casa.states.tutti[presa2] = Stato(presa2, "off")
    await avvia(casa, ctl)
    await avanza(61)
    scrivi_in_ritardo()
    verifica("DUE TABLET: due inizi su disco", inizio_su_disco("tablet_1") is not None
             and inizio_su_disco("tablet_2") == iso_locale(11), DISCO)
    a_ora_locale(12, 0)
    await riporta(casa, SENSORE, "60")
    scrivi_in_ritardo()
    verifica("DUE TABLET: il dato fresco del primo toglie solo il suo",
             inizio_su_disco("tablet_1") is None and inizio_su_disco("tablet_2") == iso_locale(11), DISCO)
    await ctl.async_shutdown()
    ctl = ChargeController(casa, ctl.entry)
    await avvia(casa, ctl)
    a_ora_locale(13, 1)
    await giro(ctl)
    primo, secondo = ctl.tablets
    verifica("DUE TABLET: dopo la ricarica il secondo continua (pausa alle 13:01), il primo no",
             secondo.status == "failsafe_pause" and presa(casa, presa2) == "off"
             and primo.failsafe_since is None, (secondo.status, presa(casa, presa2), primo.failsafe_since))

    # Gli attributi dei sensori.
    a_ora_locale(11, 0)
    casa, ctl = prepara(livello="50", eta_min=200, batteria_tracker=50)
    t = await avvia(casa, ctl)
    s = sensor_mod.TabletStatusSensor(ctl, t)
    verifica("SENSORE durante la sonda: conteggio partito ma failsafe_since non esposto",
             t.probe_sent is not None and t.failsafe_since is not None
             and s.extra_state_attributes["failsafe_since"] is None, s.extra_state_attributes)
    await avanza(61)
    attributi = s.extra_state_attributes
    verifica("SENSORE in fail-safe: inizio alle 11, nessuna ripresa",
             attributi["failsafe_since"] == iso_locale(11) and attributi["failsafe_next_charge"] is None, attributi)
    a_ora_locale(13, 1)
    await giro(ctl)
    await avanza(61)  # la sonda delle 13:01 tiene lo stato un minuto
    attributi = s.extra_state_attributes
    verifica("SENSORE in pausa: ripresa alle 11 del 23/12",
             s.native_value == "failsafe_pause" and attributi["failsafe_next_charge"] == iso_locale(11, giorno=23),
             (s.native_value, attributi))
    g = sensor_mod.GroupStatusSensor(ctl)
    g.hass = casa
    verifica("SENSORE gruppo: fail-safe, 2 ore", g.native_value == "failsafe"
             and g.extra_state_attributes["failsafe_hours"] == 2, (g.native_value, g.extra_state_attributes))
    await riporta(casa, SENSORE, "50")
    verifica("SENSORE dato fresco: attributi del fail-safe vuoti",
             s.extra_state_attributes["failsafe_since"] is None
             and s.extra_state_attributes["failsafe_next_charge"] is None, s.extra_state_attributes)


async def principale() -> None:
    await prove_ordine_init()
    await prove_avvio_e_risposta()
    await prove_ciclo_di_prima()
    await prove_letture()
    await prove_sonda_dato_vecchio()
    await prove_sonda_in_carica()
    await prove_notte()
    await prove_opzioni_e_servizio()
    await prove_seconda_verifica()
    await prove_fascia()
    await prove_terza_verifica()
    await prove_limite_failsafe()
    await prove_revisione_limite()
    if ESITI["ko"]:
        print(f"SONDA: {len(ESITI['ko'])} CONTROLLI FALLITI su {ESITI['ok'] + len(ESITI['ko'])}")
        sys.exit(1)
    print(f"SONDA: TUTTI I CONTROLLI SUPERATI ({ESITI['ok']})")


asyncio.run(principale())
