"""Costanti dell'integrazione Nexus Tablet Charge."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "nexus_tablet_charge"
MANUFACTURER = "Nexus-T"
MODEL = "Gestione carica tablet"

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

# --- Chiavi di configurazione -------------------------------------------------
CONF_TABLETS = "tablets"
CONF_TABLET_ID = "id"
CONF_TABLET_NAME = "name"
CONF_BATTERY_ENTITY = "battery_entity"
CONF_CHARGER_ENTITY = "charger_entity"
CONF_MIN_LEVEL = "min_level"
CONF_MAX_LEVEL = "max_level"
CONF_ADD_ANOTHER = "add_another"

CONF_CRITICAL = "critical"
CONF_STALE_HOURS = "stale_hours"
CONF_FAILSAFE_HOURS = "failsafe_hours"

CONF_PROBE = "probe"
CONF_PROBE_INTERVAL = "probe_interval"
CONF_NIGHT_START = "night_start"
CONF_NIGHT_END = "night_end"

# --- Stati per tablet ---------------------------------------------------------
STATUS_CHARGING = "charging"
STATUS_DISCHARGING = "discharging"
STATUS_CRITICAL = "critical"
STATUS_FORCED = "forced"
STATUS_FAILSAFE = "failsafe"
# Fail-safe con il caricatore spento: le ore di carica di questo giro sono finite.
STATUS_FAILSAFE_PAUSE = "failsafe_pause"
STATUS_DISABLED = "disabled"
STATUS_OPTIONS = [
    STATUS_CHARGING,
    STATUS_DISCHARGING,
    STATUS_CRITICAL,
    STATUS_FORCED,
    STATUS_FAILSAFE,
    STATUS_FAILSAFE_PAUSE,
    STATUS_DISABLED,
]

# --- Stato del gruppo ---------------------------------------------------------
GROUP_OK = "ok"
GROUP_FAILSAFE = "failsafe"
GROUP_OPTIONS = [GROUP_OK, GROUP_FAILSAFE]

# --- Chiavi delle entita' -----------------------------------------------------
KEY_GROUP_STATUS = "group_status"


def tablet_key(tablet_id: str, suffix: str) -> str:
    """Chiave univoca di un'entita' legata a un tablet."""
    return f"{tablet_id}_{suffix}"


KEY_MIN = "min_level"
KEY_MAX = "max_level"
KEY_ENABLE = "enable"
KEY_FORCE = "force"
KEY_STATUS = "status"

# --- Parametri operativi ------------------------------------------------------
# Riconciliazione periodica: copre il sensore che si blocca senza diventare
# unavailable e qualunque comando manuale sull'uscita del caricatore.
RECONCILE_INTERVAL = 300

DEFAULT_MIN_LEVEL = 40
DEFAULT_MAX_LEVEL = 80
DEFAULT_CRITICAL = 15
DEFAULT_STALE_HOURS = 3

# --- Tempo massimo del fail-safe ----------------------------------------------
# Senza un dato il caricatore si accende, ma non per sempre: al massimo
# DEFAULT_FAILSAFE_HOURS ore ogni FAILSAFE_CYCLE_HOURS, contate dall'inizio del
# fail-safe. Un tablet resta senza dati soprattutto quando dorme a schermo
# spento, e allora consuma poco (un iPad addormentato perde qualche punto al
# giorno): due ore di carica al giorno bastano, e la presa non resta accesa per
# giorni. 24 ore = sempre acceso, come fino alla 1.1.2.
DEFAULT_FAILSAFE_HOURS = 2
FAILSAFE_HOURS_MIN = 1
FAILSAFE_HOURS_MAX = 24
FAILSAFE_CYCLE_HOURS = 24
# Dove si salva l'inizio del fail-safe: senza, ogni riavvio di HA o ricarica
# della voce regalerebbe altre ore di carica.
STORAGE_VERSION = 1

# --- Sonda batteria -----------------------------------------------------------
# A schermo spento iOS sospende la companion app e il livello resta fermo per
# ore. Una notifica visibile accende lo schermo di un iPad in Accesso Guidato
# e porta l'app in primo piano: al risveglio l'app rimanda i sensori (e la
# posizione, con la batteria fra gli attributi del device_tracker). La sonda e'
# quella notifica, muta, mandata solo quando serve un dato fresco.
DEFAULT_PROBE = True
# Minuti fra due sonde, e anzianita' del dato oltre la quale a caricatore
# acceso se ne manda una. Meno di mezz'ora accenderebbe lo schermo troppo
# spesso.
DEFAULT_PROBE_INTERVAL = 60
PROBE_INTERVAL_MIN = 30
PROBE_INTERVAL_MAX = 240
# Niente sonde di notte: lo schermo che si accende in casa al buio disturba.
DEFAULT_NIGHT_START = "22:00:00"
DEFAULT_NIGHT_END = "07:00:00"
# Di notte un dato vecchio non fa scattare il fail-safe: una fascia lunga quasi
# un giorno (orari scambiati, 00:01-00:00) lo toglierebbe quasi sempre.
NIGHT_MAX_HOURS = 12
# ...e vale solo per un tablet che ha mandato il livello poco prima della notte:
# al piu' tre ore prima (o meno, con ore del fail-safe piu' corte). Con ore del
# fail-safe lunghe, altrimenti, «fresco a inizio notte» vorrebbe dire anche un
# dato di quasi un giorno.
NIGHT_FRESH_HOURS = 3
# Secondi di attesa della risposta. Al risveglio i sensori partono subito, la
# posizione puo' metterci fino a 30 s (timeout del fix nell'app) piu' la rete,
# e il servizio notify puo' ripiegare dal push locale al cloud dopo 10 s.
PROBE_WAIT = 60
# Tag fisso: una sonda nuova sostituisce la precedente, e una cancellazione
# che non arriva lascia al massimo una notifica nel Centro Notifiche.
PROBE_TAG = "nexus_tablet_charge_probe"
PROBE_CHANNEL = "nexus_tablet_charge_probe"
PROBE_TITLE = "Nexus Tablet Charge"
PROBE_MESSAGE = "Controllo batteria"
# Attributo del device_tracker della companion. La 2027.1 lo toglie dal
# tracker di mobile_app: da li' in poi il livello arriva solo dal sensore, che
# l'app rimanda comunque a ogni risveglio.
ATTR_TRACKER_BATTERY = "battery_level"

# --- Scheda Lovelace ----------------------------------------------------------
# Servita dall'integrazione: nessuna risorsa da aggiungere a mano.
CARD_URL_BASE = "/nexus_tablet_charge"
CARD_FILE = "nexus-tablet-charge-card.js"
