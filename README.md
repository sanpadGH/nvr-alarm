# NVR Alarm

Integración de Home Assistant para ver las grabaciones de un NVR compatible con ONVIF Profile G.

- Lista de detecciones (personas, animales y vehículos) agrupadas por cámara.
- Al abrir una, muestra la grabación de ese momento y el directo.
- Pantalla de alarma: botones fijos, clip de la primera detección, cámaras y recorrido.
- Registro de las últimas 50 alarmas, aparte del historial de Home Assistant.
- Solo lee del NVR. No guarda vídeo en Home Assistant, salvo los clips que pidas con `nvr_alarm.guardar_clip`, que se borran a los 7 días al guardar otro.

## Instalación

1. Ajustes → Marketplace → añadir desde enlace: `sanpadGH/nvr-alarm`, tipo Integración.
2. Instalar y reiniciar Home Assistant.
3. Ajustes → Dispositivos y servicios → Añadir integración → NVR Alarm.

## Requisitos

- Un usuario ONVIF en el NVR con acceso a las grabaciones.
- Vídeo en H.264 o H.265.
- Sensores de detección llamados `binary_sensor.cam_<nombre>_person_detection`, `_pet_detection` o `_vehicle_detection` (o `doorbell` en lugar de `cam_<nombre>`), y una cámara en directo `camera.cam_<nombre>`. La última palabra del nombre debe coincidir con la cámara en el NVR.

## Enlace directo

`/nvr-alarm?camara=cam_<nombre>&momento=<hora unix>` abre ese momento. Sirve como `url` de una notificación.

`/nvr-alarm?alarma=<hora unix>&camara=cam_<nombre>` abre la pantalla de alarma.

## Alarmas

- En las opciones de la integración, elige el sensor que se enciende al saltar la alarma.
- El botón «Parar altavoces» lanza el evento `nvr_alarm_silenciar`. Una automatización tuya tiene que escucharlo.
