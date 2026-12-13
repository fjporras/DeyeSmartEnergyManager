# AGENTS.md — Reglas operativas de la planta real

Este repo gobierna una instalación **en producción** (casa real con Deye 15K,
Fronius Symo, batería y cargador VE). Cualquier acción sobre entidades tiene
efecto físico inmediato sobre la vivienda.

## Reglas de seguridad (obligatorias)

1. **NUNCA pulsar `button.de_ev_charger_reset` con el coche enchufado ni con
   sesión activa.** El reset borra la consigna al máximo de hardware (~32 A);
   en isla (solo batería) el coche pide toda esa potencia y el Deye se va a
   protección por sobrecarga, cortando el bus Load y apagando TODA la
   supervisión (incidente real 09-12: corte de luz en toda la casa ~1 h).
   Para desbloquear una sesión usar Stop → Start, que es seguro.

2. **En general, no ejecutar acciones físicas irreversibles o de alto impacto
   sin confirmación explícita**: reboots de equipos, cortes de breakers,
   cambios de límites de batería (`*_shutdown_soc`, `*_low_soc`,
   `*_restart_soc` — ver ENTITY_AUDIT.md, "no modificar por DSEM").

3. **La telemetría del EVSE miente**: sus kW/A son aparentes (PF ~0,85) y se
   congelan. La medida real del VE es el delta en `load_power` del Deye.
   Antes de concluir "carga/no carga" mirar `load_power`, nunca solo el
   panel del cargador.

4. **Topología verificada (07-12)**: VE y aerotermia cuelgan del bus Load del
   Deye; el Fronius meter es subconjunto (no se suma a `grid_power` — doble
   contaje). La piscina (`shellypro2_30c6f78bfa18_output_0`) sí está dentro
   del meter. Demanda real en contador = `grid_power` a secas.

5. **Tras un corte del bus Load, el Shelly arranca con salidas OFF** — hay
   que rearmar la aerotermia (`output_1`) manualmente.

## Entorno MCP ha-gts-solutions

- Escrituras (`ha_config_set_*`, `ha_call_service`) requieren `BestPracticeKey`
  — obtenerla antes con `ha_get_skill_guide(skill='home-assistant-best-practices',
  file='references/automation-patterns.md')`; rota cada hora. Pasar
  `MandatoryBPS=false` en las escrituras siguientes.
- `ha_call_service` usa `entity_id` (no `target_entity`).
- `ha_get_history` con `source="statistics"` + `period="5minute"` da
  medias/máx/mín agregados; sin `source` da eventos discretos.
- `python_transform` en `ha_config_set_automation`: sandbox sin closures ni
  variables de comprehension — usar bucles `for` explícitos.

## Verificación

- Tests DSEM: `pytest tests/test_control.py` (Python, stdlib únicamente).
