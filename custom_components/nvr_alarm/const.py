"""Constantes."""

DOMAIN = "nvr_alarm"
PANEL_URL = "nvr-alarm"
EVENTO_SILENCIAR = "nvr_alarm_silenciar"
PUERTO_ONVIF = 8080

SEGUNDOS_ANTES = 5
SEGUNDOS_DESPUES = 15

MAX_CLIPS = 6  # clips en memoria a la vez
CADUCIDAD = 15 * 60  # segundos que un clip sigue en memoria
MARGEN = 30  # segundos que se insiste si el final aun no esta grabado

CONF_ALARMA = "alarma"
MAX_ALARMAS = 50  # alarmas que se recuerdan
CARPETA = "nvr_alarm"  # dentro de la carpeta de medios local
DIAS_CLIPS = 7  # los clips guardados se borran pasados estos dias
