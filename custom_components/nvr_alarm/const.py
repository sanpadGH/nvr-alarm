"""Constantes."""

DOMAIN = "nvr_alarm"
PANEL_URL = "nvr-alarm"
PUERTO_ONVIF = 8080

SEGUNDOS_ANTES = 5
SEGUNDOS_DESPUES = 15

MAX_CLIPS = 6  # clips en memoria a la vez
CADUCIDAD = 15 * 60  # segundos que un clip sigue en memoria
MARGEN = 30  # segundos que se insiste si el final aun no esta grabado
