# Checklist — Regulador + VE al lado Grid (11-12-2026)

Cambio físico: reconexión del regulador de tensión y traslado del
cargador VE del bus Load del Deye al tramo **CTs → relé off_grid**
(lado red del relé), con su propio magnetotérmico.

## 0. Antes de tocar nada

- [ ] Estado base anotado: modo DSEM = `auto`, work_mode =
      `Zero Export To CT`, export_surplus = off, isla = off.
- [ ] VE desenchufado y breaker del cargador abierto durante toda la
      obra.
- [ ] Batería con SOC razonable (>60 %) por si la obra deja isla larga.

## 1. Verificación eléctrica (con el instalador)

- [ ] Regulador reconectado y tensiones de fase equilibradas a su
      salida: `sensor.deye_..._grid_l1/l2/l3_voltage` dentro de
      218–242 V y dispersión <10 V (la incidencia de neutro llevaba
      L2 ≈ 243 V).
- [ ] **Punto de empalme del VE**: entre las CTs externas del Deye y el
      relé off_grid — NO entre contador y CTs. Es la condición que hace
      funcionar el Zero Export To CT sobre el coche.
- [ ] El VE **aguas abajo del regulador** (su monitor de tierra era
      sensible al neutro — incidencia 30-11).
- [ ] Magnetotérmico propio del VE verificado.
- [ ] `binary_sensor.incidencia_neutro_registro` = off tras la obra.

## 2. Tras la obra — telemetría

- [ ] Todos los sensores Deye vivos (`load_power`, `grid_power`,
      `battery_power` sin `unavailable`).
- [ ] Shelly respondiendo; **aerotermia rearmada si quedó OFF**
      (arranca con salidas off tras corte del bus Load).
- [ ] `sensor.de_ev_charger_estado` online — si sigue `unavailable`,
      cerrar sesión de la app Tuya y rearmar el breaker del EVSE antes
      de evaluar nada.
- [ ] `number.de_ev_charger_charge_current` verificado ≤16 A antes de
      enchufar el coche.

## 3. Test A — Deye descarga batería al puerto Grid (TOU)

- [ ] Con red conectada y `off_grid` OFF: habilitar
      `select.time_of_use` con ventana activa y observar si
      `battery_power` pasa a positivo sirviendo `load_power`.
- [ ] Resultado A1 (descarga conectado): el off_grid deja de ser el
      mecanismo de descarga → evaluar migrar slots a TOU.
- [ ] Resultado A2 (no descarga): la isla sigue siendo la vía de
      descarga — documentar y cerrar.

## 4. Test B — VE alimentado por FV/batería SIN vertido

Con sol y modo `auto`:

- [ ] Enchufar coche, consigna 10 A.
- [ ] **Esperado**: `grid_power` ≈ 0–20 W aunque el EVSE marque ~5 kW —
      el Deye lo compensa por el puerto Grid. Si `grid_power` sube a
      ~5 kW, el empalme está fuera del lazo de las CTs → revisar.
- [ ] `sensor.deye_..._total_energy_export` no debe incrementarse.
- [ ] Subir a 13–16 A y repetir: meter debe seguir ≈ 0 mientras haya
      excedente.

## 5. Test C — Isla con VE enchufado

- [ ] Forzar isla (switch `off_grid` ON o guardia) con el coche
      cargando.
- [ ] **Esperado**: el VE sigue cargando DE RED (meter lo factura),
      la casa en isla sin sufrir — el coche ya no puede tirar de la
      batería ni tumbar el inversor.
- [ ] Volver a red y confirmar resincronización.

## 6. Adaptación de la automatización de corriente

- [ ] Re-derivar `resto`: el VE ya no está en `load_power` —
      `resto` pasa a basarse en `grid_power` (meter neto); eliminar el
      término `+micro_w` (la FV ya aparece implícita vía zero-export).
- [ ] Rama isla: el escalonado por SOC pierde sentido (el VE no es
      carga de la isla) → cap fijo prudente (10–13 A, límite ICP) o
      eliminar la rama.
- [ ] Test en vivo de la nueva fórmula en los 3 modos
      (Boost/Manual/Prioridad batería).

## 7. Documentación

- [ ] Actualizar topología en `docs/ARCHITECTURE.md`, `USER_MANUAL.md`
      §9 y `ENTITY_AUDIT.md` (grid_power ya incluye al VE solo por su
      parte de red; `load_power` ya no mide el coche).
- [ ] `AGENTS.md`: actualizar regla 4 (topología) y la nota del Reset
      del EVSE (sigue siendo peligroso para el coche/ICP, ya no para la
      isla).
