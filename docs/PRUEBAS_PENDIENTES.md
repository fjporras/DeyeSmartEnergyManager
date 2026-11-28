# Pruebas pendientes

## Cargador VE — botón "Iniciar" solo funciona desde estado `waiting` (pendiente, 2026-11-27)

**Contexto:** el botón Iniciar (`button.de_ev_charger_charge`, DP 140 `x_do_charge`)
no arranca la carga cuando el cargador está en `plugged_in` (IDLEINS) estable.
Verificado 2026-11-26 ~21:26: `button.press` llega a HA sin errores de
`tuya_local`, pero el dispositivo ignora el comando. Tampoco funciona DP 188
(Refresh) ni `plug_in_action` = Charge. Las sesiones del día (16:26, 19:31)
arrancaron por el evento físico de enchufar (idle → plugged_in → charging en
~7 s), no por comando remoto. Hipótesis: el firmware del GD portable solo
acepta el arranque remoto desde estado `waiting` (flujo "Preguntar").

**Prueba a realizar:**

1. Poner "Acción al enchufar" = **Preguntar** (chip de la tarjeta del cargador
   o app dé).
2. Desenchufar el cable del coche y volver a enchufarlo.
3. Comprobar que `sensor.de_ev_charger_estado` pasa a `waiting`.
4. Pulsar **Iniciar** en la tarjeta — si arranca la carga, se confirma que
   DP 140 solo actúa desde `waiting`.
5. Si no arranca: probar "Cargar ahora" desde la app dé. Si la app sí arranca,
   activar log de depuración de `tuya_local` y comparar qué DP escribe la app
   (posible DP no mapeado en la integración).

**Si se confirma:** ajustar el chip/botón Iniciar de la tarjeta para que también
gestione `plug_in_action` o documentar que el arranque remoto requiere replug.
