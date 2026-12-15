# Manual de usuario — Modos de funcionamiento del DSEM

**Deye Smart Energy Manager (DSEM)** decide cada hora qué debe hacer la
batería del inversor Deye: cargar desde red, descargar a la vivienda o
quedarse en reposo. El **modo de funcionamiento** define qué objetivo
persigue esa decisión y si DSEM solo *calcula* el plan o también lo
*ejecuta* escribiendo en el inversor.

El modo se elige en la entidad **`select.deye_smart_energy_manager_modo`**
(disponible en los paneles DSEM, Inicio y Energy Hub, y en
Herramientas para desarrolladores → Estados).

---

## 1. Los dos grupos de modos

| Grupo | Modos | ¿Escribe en el inversor? |
|---|---|---|
| **Solo lectura** | `shadow`, `manual`, `safe` | ❌ Nunca |
| **Ejecutores** | `auto`, `auto_export`, `economic`, `solar_priority`, `backup`, `target_soc` | ✅ Solo si `enable_control` está activo |

Los modos ejecutores exigen **doble habilitación**:

1. Activar la opción **`enable_control`** en la configuración de la
   integración (Dispositivos y servicios → DSEM → Configurar → Control).
2. Seleccionar el modo en `select.deye_smart_energy_manager_modo`.

Si eliges un modo ejecutor sin `enable_control`, el select lo rechaza
(error de validación) y se queda el modo anterior. Es el seguro
obligatorio: nada escribe en el inversor por accidente.

---

## 2. Modos de solo lectura

### `shadow` — Simulación (solo calcula) · **modo por defecto**

En la UI el modo aparece como «Simulación»; el valor interno sigue siendo
`shadow` — es lo que ven las automatizaciones, los logs y el estado del
select (las condiciones sobre el modo deben usar `shadow`, no «Simulación»).

DSEM hace todo el trabajo excepto actuar: calcula el plan hora a hora,
publica la acción recomendada y el motivo en los sensores y registra cada
decisión en el logbook y en `plan_log.jsonl`. **Nunca toca el inversor.**

- Es el modo inicial obligatorio y el correcto mientras se valida que la
  instalación lee bien (sensores, precios, previsiones).
- Sirve también como "qué haría DSEM si pudiera" — el plan calculado se
  puede comparar con lo que realmente hace el inversor.

### `manual` — Manual

Control 100 % manual de la instalación. DSEM no actúa ni publica
recomendaciones activas: es el modo para cuando el usuario gobierna el
inversor a mano (TOU propio, switches manuales, otras automatizaciones).

### `safe` — Seguro

Solo monitoriza. Ignora cualquier plan que no pueda validarse por
completo (datos ausentes o incoherentes). Es además el **modo de
retirada automática**: si el ejecutor acumula errores persistentes, DSEM
cae a `safe` por sí solo y lo notifica.

---

## 3. Modos ejecutores (requieren `enable_control`)

Todos ejecutan el plan horario calculado por el optimizador; la
diferencia está en **qué optimiza el plan** y, en `auto_export`, en qué
hace la guardia de exportación.

### `auto` — Auto (ejecuta, sin vertido)

El modo general recomendado para la instalación GTS. El optimizador
decide por precio y previsión FV, y el ejecutor aplica el plan con
verificación. La guardia de exportación fuerza **cero vertido**
(`work_mode = Zero Export To CT`, `export_surplus = off`, margen 20 W):
el excedente solar va a la batería o lo recorta el inversor.

**Interruptor «Arbitraje de precio»** (`switch.…_arbitraje_de_precio`,
en la cabecera del panel Batería de Energy Hub): al apagarlo, los modos
basados en coste (`auto`, `auto_export`, `economic`) pasan a planificar
como `solar_priority` — la batería sirve toda hora con déficit hasta la
reserva y **nunca compra por arbitraje** — sin cambiar de modo. Es un
flag runtime: no recarga la integración ni rearma la gracia del
ejecutor, y persiste entre reinicios. El sensor del optimizador lo
muestra en `arbitrage`/`strategy` de `plan_meta`.

### `auto_export` — Auto + vertido a red

Igual que `auto` pero la guardia de exportación se invierte:
`work_mode = Export First` y `export_surplus = on`, para vender el
excedente solar a red cuando compensa. Pensado para instalaciones con
camino físico de exportación. Si la instalación no debe verter, **`auto`
es el modo correcto.**

### `economic` — Económico

**Arbitraje agresivo de mínimo coste** (estrategia `economic` del
optimizador):

- Precarga en horas baratas para cubrir **cualquier déficit por encima
  del suelo de rentabilidad** (eficiencia de ida y vuelta + degradación)
  — no solo el cuartil más caro como hace `auto`.
- **Vende el excedente FV**: comparte la superficie de exportación de
  `auto_export` (`work_mode = Export First`, `export_surplus = on`,
  sin límite de curtido) — lo que no cabe en la batería se vende en vez
  de recortarse.
- Descarga la batería en las horas caras; la guardia de reserva sigue
  activa.

Diferencia con `auto_export`: ambos venden el excedente, pero
`auto_export` mantiene el arbitraje conservador de `auto` — `economic`
amplía la ventana de déficits que justifican precarga. La venta
batería→red directa llegará con el ejecutor TOU (ver
`docs/DESIGN_ONGRID_DISCHARGE_TOU.md` §11).

### `solar_priority` — Prioridad solar

Maximiza el **autoconsumo** (estrategia `solar` del optimizador):

- La batería sirve **toda hora con déficit** (carga > FV) hasta el suelo
  de reserva — incluidas las horas baratas en las que `auto` retendría
  la carga para la punta.
- **Nunca compra energía por arbitraje**: sin precarga en horas baratas
  ni retención para horas caras. La única carga de red permitida es la
  de protección del suelo de reserva (`soc_reserve_charge`), que puede
  dispararse a cualquier precio.
- El excedente FV siempre se almacena antes de verter — igual que en el
  resto de modos.

Útil cuando lo importante es no depender de la red aunque no sea el
céntimo óptimo. Ejecuta con `enable_control` y mantiene el zero-export.

### `backup` — Reserva

Mantiene una **reserva elevada para cortes**: la batería no se usa para
arbitraje por debajo de `backup_reserve_pct` (por defecto **80 %**,
configurable). En la práctica:

- El plan solo optimiza el margen **por encima** del suelo — la casa
  corre de red y la batería queda llena para cortes.
- Si el SOC cae por debajo (descarga residual, corte previo), el plan
  **compra de red para restaurar la reserva** (`soc_reserve_charge`) —
  a cualquier precio, porque la reserva es protección, no economía.
- La reserva se materializa en la tabla TOU: las ventanas de descarga
  escriben `program_soc = backup_reserve_pct`, así la batería solo
  baja de ahí en un corte real (cuando la isla salta por seguridad).
- El excedente FV se almacena con normalidad (hasta `soc_max_pct`).

Recomendado si los cortes son frecuentes. El suelo de seguridad
`reserve_soc_pct` (35 %) sigue aplicando en el resto de modos.

### `target_soc` — Objetivo SOC (restricción)

Modo puntual: **alcanzar un SOC concreto a una hora concreta**. Se
configura con dos entidades propias de DSEM:

- `number.deye_smart_energy_manager_soc_objetivo` — SOC objetivo (%)
- `time.deye_smart_energy_manager_hora_objetivo` — hora límite

El optimizador precarga en las horas baratas previas, descuenta lo que
la FV prevista va a aportar, y si las horas baratas no bastan **fuerza
la carga** en las siguientes más baratas hasta garantizar el objetivo.
Además impone un suelo de trayectoria: bloquea descargas que dejarían el
SOC por debajo de lo necesario para llegar a tiempo. Si es físicamente
inviable, avisa (`soc_target_not_reached`).

Ejemplo de uso: "quiero la batería al 90 % a las 18:00" antes de un pico
de precio o de un posible corte programado.

ℹ️ Los **programas TOU** ya no son un obstáculo: en modos ejecutores la
guardia `tou_discharge` escribe la tabla completa según el plan — las
ventanas de carga quedan con fuente `Grid` y techo = SOC objetivo del
slot, así un `target_soc` de 90 % escribe programas al 90 %. Al salir
del modo ejecutor se restaura la tabla previa del usuario.

### Detección del cargador VE

DSEM lee el cargador del coche (por defecto el dé EV Charger vía
`tuya_local`) a través de tres entidades configurables:
`sensor.de_ev_charger_estado`, `number.de_ev_charger_charge_current` y
`sensor.garaje_de_ev_charger_cargador_ve_potencia` (si falta el sensor
de potencia, la estima como `A × 230 V`).

Cuando el VE carga, esa potencia se suma a la previsión de consumo del
plan — los slots dejan de subestimar la demanda de la vivienda. Con la
topología actual (VE aguas arriba del relé, en el nodo común) la
descarga on-grid lo cubre igual que a la casa: el lazo Zero Export To
CT lee la demanda del coche y el Deye empuja batería/FV al nudo.

**Override de sesión VE** (`ev_discharge_max_w`, por defecto 5.000 W —
0 lo desactiva): mientras el cargador reporta sesión activa, la ventana
TOU que gobierna ese momento se convierte en descarga — suelo =
`reserve_soc_pct` y cap de potencia = este tope (si ya era de descarga,
el cap sube al menos al tope; ventanas de carga `Grid` intactas). Al
acabar la sesión la tabla vuelve al plan sola. Pensado para el patrón
"llegada ~16:00 → el coche come de FV + batería hasta el tope".

**Detección residual de sesión** (`ev_load_entity` − `ev_meter_entity`,
umbral `ev_detect_w` por defecto 1.500 W): el medidor Fronius cubre
solo la rama casa, así que `load_power(bus Load) − medidor` expone el
consumo del VE — la sesión
se detecta aunque la telemetría Tuya del cargador esté caída, que es
su estado habitual. Histéresis de 3 evaluaciones (ON ≥ umbral, OFF ≤
umbral/2). Caveats: el residual incluye también la aerotermia y
cualquier carga fuera del scope del medidor (un pico sostenido de
aerotermia puede marcar sesión — el efecto es benigno: la batería
sirve el nudo igualmente), y solo funciona **conectado a red** — en
isla el VE tira de la acometida, invisible para `load_power`.

El **latch de SOC** se conserva para islas residuales: si `off_grid`
quedó ON (p.ej. una isla manual) y el SOC baja del "Battery Restart
SOC" del inversor (`number.*_battery_restart_soc`, 50 % aquí; si la
entidad falta se usa 50 % por defecto), la guardia escribe OFF y **se
mantiene OFF hasta que el SOC se recupere** — el relé no vuelve a
cerrar en vaivén.

**Override de calidad de red** (`grid_fault_entity`, por defecto
`binary_sensor.incidencia_neutro`): mientras ese sensor esté ON la
guardia **fuerza isla con bypass inmediato** — un neutro degradado
desplaza la estrella y descompensa las tensiones fase-neutro (visto
en vivo 30-11: L2 subió a 245 V y el cargador VE cortó el CP por
protección de tierra). En isla el inversor genera neutro propio y
la instalación queda aislada del fallo. El override gana al latch
de SOC pero respeta el suelo duro `low_soc` y la guarda de corte
general (`og_grid_down`). Como el sensor solo puede medir el
descompensado con la casa conectada a red — al aislarla el Smart
Meter ve la salida balanceada del inversor y se apaga al instante —
la isla forzada se **mantiene hasta que el sensor lleva OFF
20 min seguidos**; cada reconexión actúa de sondeo y vuelve a
detectar un fallo persistente en ~1 min (sin esta retención la
noche del 1-12 produjo ~100 conmutaciones de isla/red).

---

## 4. Qué escribe realmente el ejecutor

Con un modo ejecutor activo, DSEM toca **solo cuatro superficies**, un
cambio por entidad y ciclo (mínimo 10 min entre escrituras):

| Superficie | Qué hace |
|---|---|
| **Tabla TOU** (`time/number/select.program_N_*`) | La guardia `tou_discharge` mapea el plan a las 6 ventanas del inversor: descarga → `program_soc` = reserva (la batería sirve el nudo, contador ≈0 vía Zero Export To CT); carga → `charging=Grid` + techo SOC del slot; bloqueo → `program_soc` = 99 %. Máx. 8 campos por ciclo, tabla previa restaurada al salir del modo ejecutor. Es la vía de descarga desde v0.10.0 (modelo nodo-común). |
| `switch.battery_grid_charging` | ON cuando el plan pide `charge_grid`; OFF el resto. El inversor decide potencia y ritmo. |
| Guardia de exportación (`work_mode`, `export_surplus`, `zero_export_power`) | Mantiene cero vertido en todos los modos salvo `auto_export`/`economic`, que configuran `Export First` + vertido ON. |
| Guardia `off_grid` | **Rol protector**: ya no ejecuta descargas. Fuerza isla solo con el sensor de calidad de red activo y libera islas residuales/manuales cuando es seguro (al instante con SOC ≤ 20 %). |

Lo que **nunca** toca: protecciones del inversor (`*_protection_*`,
SOC shutdown/low, tensiones) ni el switch `microinverter_export_cut_off`
(gestión manual).

## 5. Redes de seguridad del ejecutor

- **Arranque suave:** 5 min de gracia tras iniciar HA.
- **Datos completos:** no escribe si falta alguna entidad o está caduca.
- **Verificación:** lee la entidad tras cada escritura; 3 fallos
  seguidos → espera 30 min y notificación persistente.
- **TOU anti-vaivén:** la tabla deseada debe ser idéntica durante 4
  evaluaciones seguidas antes de tocar el primer campo, y cada ciclo
  escribe como máximo 8 campos — los cambios de plan se propagan
  gradualmente y sin tocar la tabla por un aleteo del plan.
- **TOU rollback:** la tabla del usuario se guarda en la primera
  activación y se restaura campo a campo al salir de los modos
  ejecutores (`manual`/`shadow`/`safe` o al quitar `enable_control`).
- **`off_grid` en isla:** si la tensión L1 baja de 150 V, DSEM cede el
  switch a la automatización de corte de red y no lo toca.
- **`off_grid` anti-vaivén:** una escritura de OFF sobre una isla
  residual exige 8 evaluaciones seguidas (~8 min) de demanda estable.
  La excepción: con SOC en el suelo físico el OFF de protección se
  escribe al momento.
- **`off_grid` latch de SOC:** una isla residual a SOC bajo queda OFF
  enganchada hasta que el SOC vuelva al "Battery Restart SOC" del
  inversor (50 % por defecto si la entidad falta) — el relé no cierra
  en vaivén.
- **Automatización PVPC legada:** la que cargaba en horas baratas se
  desactiva sola mientras haya un modo ejecutor y se restaura al volver
  a `shadow`/`manual`/`safe` o al quitar `enable_control`.
- **Al salir:** al volver a un modo de solo lectura, DSEM restaura lo
  que activó (tabla TOU, `off_grid` a OFF, la automatización PVPC a su
  estado).
- **Suelo de seguridad en modos no ejecutores (`manual`/`shadow`/sin
  `enable_control`):** aunque ninguna guardia actúe, si `off_grid`
  está ON con SOC ≤ 20 % DSEM escribe OFF para reconectar la casa a
  red antes de llegar al `battery_shutdown_soc` del inversor — en
  `manual` nada liberaría la isla y la casa se quedaría sin suministro
  al agotarse la reserva (constante `MANUAL_SAFETY_SOC_PCT`, estado
  `og_safety_release`). Con la red realmente caída la escritura es
  inocua: el inversor no puede sincronizar con una red muerta.

## 6. Qué modo elegir

| Situación | Modo |
|---|---|
| Validando la instalación / solo quiero ver el plan | `shadow` («Simulación») |
| Uso normal, sin vertido a red | **`auto`** |
| Quiero vender el excedente solar | `auto_export` |
| Priorizo ahorro por arbitraje de precio | `economic` |
| Priorizo no depender de la red | `solar_priority` |
| Cortes frecuentes, quiero colchón | `backup` |
| "Quiero X % de batería a las HH:MM" | `target_soc` |
| Lo controlo yo a mano | `manual` |
| DSEM se retiró solo por errores | `safe` (revísalo) |

## 7. Dónde mirar qué está haciendo DSEM

- `sensor.deye_smart_energy_manager_estado_del_optimizador` — modo,
  control habilitado, entidades ausentes/caducas.
- `sensor.deye_smart_energy_manager_proxima_accion_del_plan` — acción
  actual, slots del plan y metadatos (`control`, `zero_export`,
  `offgrid`, `tou_*`, `ev_*`, `price_source`…).
- `sensor.deye_smart_energy_manager_estrategia_actual` — estrategia en
  lenguaje llano.
- Sensores espejo (`potencia_fv`, `potencia_de_red`,
  `potencia_de_bateria`, `soc_de_bateria`) — réplica en vivo de lo que
  DSEM está leyendo del inversor; útiles para comprobar que la entrada
  de datos es sana.
- En el meta del plan, `offgrid` muestra el estado de la guardia:
  `og_ok:on|off` (estado = demanda), `og_pending:on|off:N` (demanda
  pendiente, N evaluaciones de 8), `og_written` / `og_rate_limited` /
  `og_low_soc` / `og_soc_hold` (latch SOC: OFF retenido hasta que
  el SOC alcance el "Battery Restart SOC" del inversor) /
  `og_grid_fault_hold` (isla forzada por incidencia de neutro) /
  `og_grid_fault_clearing` (fallo apagado, retención de 20 min en
  curso)…
- Servicio `deye_smart_energy_manager.reoptimize` — fuerza un
  recálculo inmediato del plan (útil tras enchufar el VE, cambiar el
  límite de carga o corregir una previsión).
- Logbook: cada orden ejecutada con su motivo.
- `config/deye_smart_energy_manager/plan_log.jsonl` — historial de
  planes en JSON.

---

## 8. Limitador de importación de red (fuera de DSEM)

`automation.deye_limitar_carga_de_bateria_a_grid_max_import` es una
automatización independiente de DSEM (funciona en cualquier modo,
incluido `manual`). Su misión: que la **importación total de red nunca
supere `Grid Max Import Power`** del inversor
(`number.deye_sun_15k_sg05lp3_eu_sm2_grid_max_import_power`), que en GTS
está fijado a **9.000 W**.

### Cómo funciona

Cada vez que el inversor publica una lectura de potencia de red (y cada
minuto por seguridad) recalcula la corriente de carga de batería
permitida y la escribe en
`number.deye_sun_15k_sg05lp3_eu_sm2_battery_grid_charging_current`:

```
I_bat = (Grid Max Import − importación sin batería − margen) / V_batería
```

- `importación sin batería` = lo que consume la casa + VE sin contar lo
  que la batería está cargando desde red (`grid_power` − `battery_power`
  cuando carga).
- `margen` = **500 W** de seguridad (variable `margen_w`, editable en la
  automatización).
- El resultado se satura a `[0, battery_max_charging_current]` (100 A en
  GTS): con margen suficiente la carga vuelve sola a plena corriente.
- Solo escribe si el ajuste es de **5 A o más** — no machaca el inversor
  con escrituras por ruido de sensores.
- Si casa + VE ya superan el límite por sí solos, la corriente cae a
  **0 A**: la carga de batería se pausa hasta que sobre margen.

### Ejemplo real (noche de despliegue)

VE cargando a 4,5 kW + casa 1,8 kW + batería a 100 A (5,1 kW) →
importación 11,4 kW > 9 kW. El limitador bajó la corriente a 41 A
(~2,2 kW) y la importación quedó en 8,6 kW. Al terminar la carga del VE
a la 1:30, la corriente vuelve sola a ~100 A en la siguiente evaluación.

### Convivencia con el resto del sistema

- **PVPC** (`pvpc_carga_bateria_deye_en_horas_baratas`) decide **cuándo**
  cargar (switch on/off en horas baratas); el limitador decide **a qué
  ritmo**. No se pisan.
- **DSEM** gestiona el mismo switch en los slots `charge_grid` /
  `soc_reserve_charge`; el limitador solo dimensiona la corriente, así
  que protege igualmente las cargas ordenadas por el plan.
- Si cambias `Grid Max Import Power` en el inversor, el limitador lee el
  nuevo valor en la siguiente evaluación — no hay que tocar nada más.

## 9. Corriente del cargador VE según contexto

`automation.cargador_ve_ajustar_corriente_segun_contexto` ajusta la
consigna de corriente del cargador
(`number.de_ev_charger_charge_current`, pasos discretos de 6 a 32 A/fase,
~690 W por amperio/fase en trifásica) según el contexto. Se activa o
desactiva desde la tarjeta Cargador (botón «Corriente automática» en la
sección Ajustes).

**Topología verificada (07-12):** el VE cuelga del bus **Load** del Deye
— su consumo va dentro de `load_power` y de `grid_power` cuando se
importa. La demanda que ve el contador es `grid_power` a secas (el
Fronius Smart Meter solo mide el feed de vivienda, un subconjunto del
bus: no se suma). El consumo no-VE se calcula como
`max(load_power − potencia aparente del VE, 0)`.

### Con red conectada — tres modos

El comportamiento se elige con **`input_select.cargador_ve_modo`** —
chips «Modo de carga» en las vistas Cargador de Energy Hub y de la
tarjeta Garaje:

| Modo | Qué hace |
|---|---|
| **Boost** (defecto) | Modo *solar-aware*: el VE puede usar el excedente FV **además** del margen de contrato. |
| **Manual** | Consigna fijada por el usuario con `input_number.cargador_ve_corriente_manual` (slider 6–16 A en la tarjeta, visible solo en este modo). |
| **Prioridad batería** | 6 A mientras la batería de casa cargue a más de ~500 W — la FV va primero a la batería; cuando deja de absorber, se comporta como Boost. |

#### Boost — fórmula solar-aware

```
I_VE = (Grid Max Import − consumo_noVE − 500 W + potencia FV) / 690 W
→ paso inferior de la lista, techo 16 A
```

- `consumo_noVE` = `max(load_power − VE aparente, 0) +
  max(−battery_power, 0)` — lo que pide el bus sin contar el coche,
  **más la carga de batería** si está absorbiendo (corrección 09-12:
  sin este término la casa+VE+batería superaron los 9 kW de contrato,
  picos de 13,4 kW en contador).
- `potencia FV` = `microinverter_power` (≥0): el sol que alimenta el bus
  se descuenta del presupuesto porque no pasa por el ICP.
- Por construcción la importación total queda ≤ Grid Max Import − 500 W:
  si cae el sol o arranca la aerotermia, la consigna baja sola en el
  siguiente ciclo (~5 s). Con buen sol el VE puede cargar a 13–16 A sin
  que el contador se acerque al límite — de hecho el OBC del coche
  topa en ~10 A/fase (~7 kW), así que el techo práctico es ese.
- El VE y la batería **se reparten el mismo presupuesto**: si la
  batería está absorbiendo excedente, el paso calculado baja
  (visto 08-12: batería a −2 kW → objetivo 13 A en lugar de 16).
- **Histéresis anti-flapping**: la subida de paso exige que el cálculo
  supere el escalón con ≥0,5 A de margen; las bajadas son inmediatas.
  Evita el vaivén 16↔13 A cada ~5 s en el borde del escalón (incidente
  08-12: cientos de escrituras Modbus inútiles).

#### Manual — consigna del usuario

La consigna elegida se encaja al paso disponible y, **siempre**, se
limita al paso que quepa en el contrato: si la casa sube el consumo y el
contador se acerca a los 9 kW, la consigna baja sola aunque el slider
siga arriba. La protección ICP no se desactiva en ningún modo.

#### Prioridad batería

Con la batería cargando a más de ~500 W la consigna cae a **6 A** — la
FV sobrante va a la batería de casa primero. Al dejar de cargar (o si
solo hay regulación ±100–300 W), la consigna vuelve a la evaluación de
Boost. Pensado para días en que prefieres llenar la casa antes que el
coche.

### En isla — escalonado por SOC

Los umbrales se derivan de los registros del propio inversor (los que
DSEM respeta), más un margen configurable:

| SOC de batería | Consigna |
|---|---|
| ≥ `battery_restart_soc` (50 %) | 10 A |
| ≥ `battery_low_soc` + margen (35 + 5 = 40 %) | 8 A |
| > `battery_low_soc` (35 %) | 6 A |
| ≤ `battery_low_soc` (35 %) | **parada total** (pulsa Stop) |

- **`input_number.cargador_ve_margen_soc_bajo`** (slider 0–30 %,
  por defecto 5): colchón sobre el Low SOC para el piso de 8 A. Ajustable
  desde la UI.
- **Parada por reserva**: en isla y cargando, si el SOC llega al
  `battery_low_soc` (35 %) la automatización pulsa Stop para dejar la
  reserva a la casa. No reanuda sola — reanudación manual o por replug.
- Solo escribe cuando el paso objetivo cambia; se reevalúa con cada
  lectura de potencia/SOC, con cada cambio de modo o de consigna manual
  y cada 2 min por barrido.

### Nota sobre las lecturas del cargador

Los kW y A por fase que muestra el EVSE son **potencia aparente**
(V × A), no real — a consignas parciales el OBC trabaja con PF ~0,85
(5,3 kVA ≈ 4,7 kW reales a 10 A) y a 16 A topea ~10 A/fase (~6,7 kW).
Además su telemetría **se congela** a menudo — el botón «Actualizar» de
la tarjeta fuerza el refresco. La medida real del consumo del coche es
el delta que produce en `load_power`; si el coche está en su límite de
carga, verás «charging» con consumo real ~0.

> **⚠ No reiniciar el cargador con sesión activa.** El botón *Reset*
> (`button.de_ev_charger_reset`) reinicia el firmware y borra la consigna
> al máximo de hardware (~32 A). En isla el coche pide toda esa
> potencia de golpe y el inversor se va a protección por sobrecarga —
> corta el bus Load y se apaga todo lo que cuelga de él, incluidos el
> logger Solarman, el Fronius, el Shelly y el rack de red (incidente
> 09-12: ~1 h sin telemetría). Si hay que reiniciar el EVSE, primero
> desenchufa el coche o abre su magnetotérmico. Un Stop→Start
> (*Parar*→*Iniciar*) suele desbloquear la sesión sin este riesgo.

### Motivo de parada en el aviso de fin de carga

El sensor de plantilla `sensor.cargador_ve_motivo_de_parada` clasifica
por qué terminó una sesión, y
`automation.cargador_ve_aviso_fin_de_carga` lo incluye en la notificación
cuando la carga se detiene sin completarse:

1. `Cable desconectado` — el cargador pasó a `idle`
2. `Reserva de batería (…% en modo isla)` — isla + SOC ≤ Low SOC
3. `Fin del periodo programado (hh:mm-hh:mm)` — la parada ocurrió en los
   5 min siguientes a la hora de fin de la ventana armada
4. `Parada manual (botón, tarjeta o app)` — cualquier otro caso

Los avisos de `completada`/`detenida` solo se envían si el tramo
`charging` previo duró **≥60 s** — los parpadeos que el firmware produce
al rearmar ventanas ya no generan notificaciones (incidente 28-11:
~30 avisos en 10 min). La rama `fallo` sigue avisando siempre.

## 10. Horarios del cargador VE (varios periodos)

`automation.cargador_ve_aplicar_horario_de_carga` gestiona el DP 151
(`charge_mode`) del cargador. El hardware solo guarda **una** ventana,
así que la automatización arma en cada momento la que toca entre los 3
periodos de la tarjeta (P1 = `horario_programado`, P2/P3 =
`periodo_N_activo` + sus `input_datetime`):

| Situación | `charge_mode` | Resultado |
|---|---|---|
| Dentro de una ventana activa | `m=0` (inmediato) | El VE carga al enchufar |
| Fuera, con ventana próxima | `m=1` armada (`ss`/`se`) | Espera al inicio |
| Sin periodos activos | `m=0` | Carga inmediata |

**Por qué `m=0` dentro de ventana:** el firmware 9.2.5 solo auto-arranca
una carga en el borde `ss` de una ventana armada — si el coche se
enchufa *dentro* de la ventana, `m=1` no lo inicia (lo intenta en
ciclos de ~20 s y aborta). Incidente real 28-11: enchufado a las 23 h
no cargó hasta un Start manual a las 03:09.

**Fin de ventana → Stop explícito:** al cruzar el fin, el barrido arma
`m=1` con la siguiente ventana **y**, si el cargador está en
`charging`, pulsa `button.de_ev_charger_stop` una vez. La prueba del
29-11 confirmó que `m=1` armado **no** interrumpe una sesión `m=0` en
curso — la ventana programada solo gobierna arranques, nunca corta —
así que la parada requiere el comando Stop. Consecuencia: una carga
iniciada manualmente *fuera* de ventana con periodos activos también
se detiene en el siguiente barrido (los periodos gobiernan la carga;
para carga libre, desactivar los periodos).

**Nota operativa:** cada escritura del DP151 corta la potencia ~0,3 s
(blip `charging→idle→charging`). El barrido solo escribe cuando el
valor cambia, pero conviene no tocar los toggles de la tarjeta en mitad
de una sesión — cada cambio reescribe el DP.

**Cuándo se reevalúa:** al cambiar cualquier helper, cada minuto
(cubre las fronteras con ≤60 s), a medianoche y al arrancar HA. **No**
reacciona al estado del cargador — ese disparo realimentaba las
escrituras del DP151 creando un bucle con el firmware (parpadeos
`charging↔plugged_in`, ~30 notificaciones la noche del 28-11).

**Sincronización con la app dé:**
`automation.cargador_ve_sincronizar_horario_del_cargador` adopta los
cambios del DP hechos desde fuera de HA: `m=1` externo → se adopta como
Periodo 1; `m=0` externo → desactiva los 3 periodos; `m=2` se ignora.
Las escrituras propias se ignoran comparando con
`input_text.cargador_ve_ultimo_horario_escrito`.
