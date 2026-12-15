# DESIGN — Descarga on-grid por TOU (estrategia "nodo común")

> Estado: **borrador para revisión** — pendiente del experimento de
> validación (§9) antes de implementar.
> Fecha: 13-12-2026. Rama objetivo: v0.10.x.

## 1. Contexto y decisión

Tras la reubicación del cargador VE (12-12/13-12) la topología quedó:

```
Acometida ── CTs ── nodo VE ──[relé interno]── Grid in ── bus Load ── casa
                              │
                              └── VE (EVSE) cuelga aquí
```

Consecuencias verificadas en vivo (13-12):

- `grid_power` (CTs) = medida real del contador: VE + inversor + casa.
- El lazo **Zero Export To CT** empuja FV por el puerto Grid hacia el
  nodo: el VE carga de sol directo sin pasar por el contador
  (verificado ~5,6 kW).
- En isla (relé abierto) el VE queda **fuera** del dominio del Deye:
  solo ve acometida.
- La batería **sí puede descargar estando conectada** — la tabla TOU lo
  gobierna. La planta la tiene bloqueada con `program_N_soc = 99 %` en
  las 6 franjas (artefacto de configuración, no limitación de firmware;
  manual SG05LP3 §System Work Mode: *"when the grid is present, only
  the time of use [table governs] — then the battery will discharge"*).
  Evidencia de que la energía de batería llega al camino de red:
  VALIDATION 22-11 ("la batería revendía a la red").

**Decisión (usuario, 13-12):** la topología nueva se queda; la estrategia
evoluciona de "descarga = isla" a "descarga = nodo común vía TOU",
habilitando además el arbitraje completo
(`red/FV → batería`, `batería → casa+VE`, `batería → red`).

## 2. Objetivos / no objetivos

Objetivos:

- Descargar la batería **sin abrir el relé**: cubrir casa **y** VE con
  contador ≈ 0, sin ciclos de isla.
- Permitir que el VE se alimente de FV **y** de batería en el mismo
  dominio de medida (los CTs ven todo).
- Habilitar arbitraje: carga barata (valle PVPC / excedente) → descarga
  en horas caras; opcionalmente venta a red (`auto_export`).
- `off_grid` vuelve a su rol protector: cortes reales, incidencias de
  neutro, suelo de seguridad SOC.

No objetivos:

- Venta sistemática de batería a red (marginal: remuneración
  ~0,04–0,07 €/kWh vs desgaste ~0,10–0,15 €/kWh). Queda como capacidad
  disponible para `auto_export`, no como objetivo del plan por defecto.
- Tocar protecciones del inversor (shutdown/low/restart SOC, tensiones).

## 3. El modelo operativo nuevo

| Acción del plan | Mecanismo (nuevo) | Mecanismo (viejo, deprecado) |
|---|---|---|
| `discharge` | TOU: suelo `program_soc` bajo en la franja → batería cubre nodo | `off_grid` ON (isla) |
| `charge_grid` | `battery_grid_charging` + `charge_current` guard (sin cambios) + ventana TOU `charging` ∈ {Grid, Both} | igual |
| `charge_pv` | batería absorbe excedente (nativo) + curtail guards | igual |
| `import`/`hold`/`idle` | TOU suelo alto (bloquea descarga) | `off_grid` OFF |
| `export` (`auto_export`) | `export_surplus` + `Export First` (sin cambios) | igual |
| Corte real de red | el Deye isla solo (nativo) | igual |

## 4. Superficie de escritura nueva: la tabla TOU

El ejecutor pasa a escribir los 6 programas como "partitura" del día.
Entidades (prefijo `deye_sun_15k_sg05lp3_eu_sm2`):

| Entidad | Rango | Semántica (manual SG05LP3) |
|---|---|---|
| `select.*_time_of_use` | Week/… | Activa la tabla (ya = Week) |
| `time.*_program_N_time` | HH:MM | Inicio de la franja N (hasta el inicio de la siguiente; la última cruza medianoche) |
| `number.*_program_N_power` | W | **Potencia máxima de descarga** de la franja |
| `number.*_program_N_soc` | 0–100 | **Suelo de descarga** en la franja (modo `Capacity`); también techo de carga si la franja carga |
| `number.*_program_N_voltage` | 0–61 V | Suelo de descarga por tensión (alterno al SOC) |
| `select.*_program_N_charging` | Disabled/Grid/Generator/Both | Fuentes de carga permitidas en la franja |

Configuración actual de la planta: franjas fijas
01:00/05:00/09:00/13:00/17:00/21:00, `power=15000 W`, `soc=99 %`,
`voltage=49 V`, `charging=Both|Grid`.

### Regla de mapeo plan → franja

Para cada franja h del día:

| Acción prevista | `program_soc` | `program_power` | `program_charging` |
|---|---|---|---|
| `discharge` | suelo = `reserve_soc_pct` (35 %) | W del plan (≤ `max_discharge_w`, ≤ `grid_max_import` margen) | Disabled (no cargar de red en franja cara) |
| `charge_grid` | **techo** = objetivo SOC del slot | 15 000 W (la corriente real la fija `charge_current` guard) | Grid o Both |
| `charge_pv`/`idle`/`hold`/`import` | 99 % (bloquea descarga) | 15 000 W | Disabled |
| `export` | 99 % | 15 000 W | Disabled |

**Doble rol de `program_soc`** — precaución clave de diseño: el mismo
campo es *suelo* en franja de descarga y *techo* en franja de carga.
El escritor debe conocer la dirección prevista de la franja antes de
fijar el valor. `program_voltage` se alinea con el suelo eléctrico
equivalente (≈ `low_voltage` configurado, 47,5 V) para no cortar la
descarga antes de tiempo ni quedarse corto de protección.

### Nueva guardia: `tou_discharge`

Nueva familia junto a las existentes (`async_apply_tou_discharge_guard`):

- Reescribe la tabla cuando el plan cambia (misma cadencia de
  evaluación; escritura verificada + backoff como el resto de guardias).
- Cálculo de franjas: la tabla tiene 6 slots; el plan tiene hasta
  `horizon` horas. Política: los 6 slots cubren las franjas de
  **transición** del plan (un slot por cada tramo contiguo de misma
  acción), priorizando las próximas ~24 h. Si el plan tiene >6 tramos,
  se fusionan los más cortos/irrelevantes (`idle` con `hold`, etc.).
- **Persistencia**: misma histéresis anti-flap que `off_grid`
  (no reescribir la tabla por un cambio de un solo tick).
- **Restore**: al salir de modo ejecutor, restaurar la tabla previa del
  usuario (mismo mecanismo de marcador `conflict_prev` / snapshot que
  usa `_manage_conflict` con la automatización PVPC).
- **Puerta de seguridad**: en `manual`/`shadow`/`safe` no se escribe
  nada (igual que hoy). La constante de suelo `MANUAL_SAFETY_SOC_PCT`
  sigue protegiendo `off_grid` mientras exista el switch.

## 5. Reperfilado de `off_grid` (rol protector)

La guardia `off_grid` deja de ser el ejecutor de descarga. Conserva:

- **Suelo manual** (`MANUAL_SAFETY_SOC_PCT` = 20 %, v0.9.20): si la isla
  está ON en modo no ejecutor, sigue soltándola al 20 %.
- **Latch SOC** (`_offgrid_soc_latch`): si se usa la isla (caso
  residual: modo isla-manual por preferencia del usuario, o
  reconfiguración temporal) el ciclo reserve_soc → restart_soc sigue.
- **Corte real**: el Deye isla solo por hardware — no se toca.

Eliminado: `want_on` ligado a `plan.action == discharge` — el plan ya no
pide isla para descargar. El override de seguridad por tensión/alarmas
que pueda existir se mantiene.

> Decisión pendiente (revisión): ¿conservamos un modo/flag
> `island_discharge` para usuarios que prefieran isla nocturna?
> Recomendación: no — un solo modelo reduce superficie de fallo. La
> isla queda como herramienta manual.

## 6. El VE en el dominio CT — cambios de modelo

El VE deja de vivir en `load_power`:

| Pieza | Cambio |
|---|---|
| `ev_boost_kw` (coordinator) | Re-derivar: el boost de demanda del VE pertenece al dominio CT (`grid_power`), no al forecast del bus Load. Con telemetría EVSE viva usar `ev_power_entity`; sin ella, el delta de `grid_power` sobre línea base (casa + bat − FV) — mismo criterio que el balance manual verificado 13-12. |
| Automatización `cargador_ve_ajustar_corriente` | Re-derivar `resto`: hoy `load_w − ev_w` asume VE en Load — ya no. Nueva fórmula sobre `grid_power`: `resto = max(grid_w − ev_w,0) + max(−bat_w,0)` o equivalente; la rama "isla" queda obsoleta en intención (el VE ya no toca batería desde isla — reevaluar si se conserva como limitador de red). |
| Regla operativa AGENTS.md nº3 | Actualizar: "medida real del VE = delta en `grid_power`", no `load_power`. |
| Optimizador (model.py) | La demanda del VE entra en la serie de *déficit de contador*, no en `load_power`. El SOC-planner la ve igual (es demanda que la batería puede cubrir vía nodo). |

## 7. Arbitraje

| Flujo | Implementación | Notas |
|---|---|---|
| `red → batería` en valle | `charge_grid` + TOU `charging=Grid/Both` + `charge_current` guard (ya existe) | El plan ya lo hace; con nodo común la batería cubrirá después casa+VE |
| `batería → casa+VE` en punta | `tou_discharge` (este diseño) | Núcleo del cambio |
| `batería → red` (venta) | `auto_export` + `export_surplus`/`Export First` (ya existe) | Capacidad disponible; el optimizador debe exigir precio de venta > umbral de desgaste (ver OPTIMIZATION.md: ~0,21 €/kWh spread mínimo) |
| `VE de red` en valle | `cargador_ve_ajustar_corriente` rama red (ya existe, a re-derivar) | El propio coche hace de "batería barata" |

## 8. Seguridad — qué se conserva

- `battery_shutdown_soc` (10 %): el suelo TOU por franja queda siempre
  ≥ `reserve_soc_pct` del DSEM (35 %) ≫ 10 % — la descarga controlada
  nunca se acerca al shutdown. Además con red presente el shutdown
  físico no aplica (manual: solo en off-grid).
- `MANUAL_SAFETY_SOC_PCT` (20 %) en isla residual + automatización de
  avisos escalonados `isla_aviso_soc_en_modo_no_ejecutor`: se conservan.
- `zero_export` + `pv_curtail` + `gen_cutoff` guards: sin cambios —
  siguen recortando vertido no deseado.
- Verificación de escritura, backoff, notificaciones de conflicto:
  idénticos al resto de guardias.

## 9. Plan de migración

| Fase | Contenido | Criterio de salida |
|---|---|---|
| 0 | ✅ **Verificado 15-12-2026**: `program_soc` 99→40 en la franja activa con el VE cargando → batería descargó 2,3 kW al nudo, contador 3.537 W → 23 W, sin vertido; modulación en tiempo real. Ver VALIDATION.md §9 | ✅ Hecho |
| 1 | ✅ **Implementado en v0.10.0** (sin validación live previa — decisión del usuario): `tou.py` + executor `tou_discharge` escritura verificada; guardia off_grid reperfilada; modelo VE→dominio CT | Tests unitarios + live en `shadow` (plan publicado, sin escritura) |
| 2 | Activación en `auto` supervisada 1 semana; métricas: import/export ≈ 0, SOC sigue trayectoria, sin flap de tabla | Validación datos |
| 3 | Re-derivar automatización EVSE + forecast ev_boost; docs + AGENTS.md | Cierre del cambio de dominio VE |

Rollback: restaurar tabla TOU previa (snapshot en `conflict_prev`) +
volver `off_grid` a ejecutor de descarga (git revert parcial de la
guardia) — ambos reversibles.

## 10. Riesgos y preguntas abiertas

1. **¿La descarga on-grid cubre la demanda medida por CTs o solo el
   puerto Load?** Hipótesis (manual + comportamiento FV observado):
   cubre el nodo completo — el CT es la referencia de demanda. El
   experimento de fase 0 lo resuelve.
2. **`program_soc` < `low_soc` (35 %)** — ¿el inversor admite suelos por
   debajo? Rango expuesto 0–100; política: nunca < `reserve_soc_pct`.
3. **`program_charging` en franja de descarga**: fijar `Disabled` para
   que una punta de precio no dispare carga de red accidental.
4. **Solape con `battery_grid_charging` switch**: en franja `charge_grid`
   el switch abre permiso y `program_soc` pone el techo — orden de
   escritura importa (primero techo, luego permiso).
5. **Telemetría EVSE** sigue `unavailable` (sesión Tuya robada) — los
   puntos de §6 dependen de su recuperación o del estimador por CTs.
6. **`time_of_use=Week` vs weekday flags**: la tabla diaria es única;
   el DSEM la reescribe a diario con el plan — no hay tabla "de fin de
   semana" separada que preservar (verificar si el selector expone
   granularidad de días).

## 11. Diferenciación real de modos (roadmap)

Hasta v0.9.20 los modos ejecutores `solar_priority`, `economic` y
`backup` eran etiquetas: todos producían el mismo plan de arbitraje de
mínimo coste — `PlannerInput` no recibía el modo. Se introduce
`PlannerInput.strategy` como punto de extensión
(`optimizer.STRATEGY_COST` / `STRATEGY_SOLAR`):

| Modo | Estrategia | Semántica | Estado |
|---|---|---|---|
| `auto`, `auto_export` | `cost` | Arbitraje de mínimo coste | ✅ vigente |
| `solar_priority` | `solar` | Autoconsumo puro: batería sirve TODA hora con déficit hasta la reserva; nunca carga de red por arbitraje; sin hold-for-expensive; la guardia de reserva sigue comprando si el suelo lo exige | ✅ implementado |
| `economic` | `economic` | Arbitraje agresivo: precarga para cualquier déficit sobre el suelo de rentabilidad (sin cuartil P75) + superficie de venta compartida con `auto_export` (excedente FV se vende, no se recorta). Venta batería→red pendiente del ejecutor TOU | ✅ implementado (parcial: sin bat→red) |
| `backup` | `cost` + suelo elevado | Reserva para cortes `backup_reserve_pct` (def. 80 %) como suelo de arbitraje; la guardia off_grid bloquea la isla bajo el suelo (`og_backup_floor`) salvo fallo real de red | ✅ implementado |
| `target_soc` | `cost` + constraint | Ya diferenciado (objetivo SOC/hora) | ✅ vigente |

En la estrategia `solar` se desactivan `cheap_ok` (precarga económica)
y `hold` (retención barata) — la batería drena a demanda en vez de
esperar la punta. Con el modelo isla actual eso significa `off_grid`
ON en toda hora con déficit; con el ejecutor TOU significará
`program_soc` bajo permanente — la semántica sobrevive al cambio de
superficie de escritura. En `economic` el umbral de déficit caro baja
del cuartil P75 al suelo de rentabilidad (round-trip + degradación) y
el ejecutor abre la superficie de venta — cuando exista el ejecutor
TOU, `economic` es el candidato natural para el arbitraje batería→red.
`backup` eleva el suelo efectivo a `backup_reserve_pct` en el plan
(BatteryParams.reserve_pct) y añade la puerta `og_backup_floor` en la
guardia off_grid — con el ejecutor TOU, su equivalente será
`program_soc` nunca por debajo de la reserva.
