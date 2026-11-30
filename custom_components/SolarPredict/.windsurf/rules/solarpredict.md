# SolarPredict — Reglas de ingeniería del proyecto

## Arquitectura

- Arquitectura modular: el núcleo (`src/solarpredict`) es independiente de
  Home Assistant y de cualquier proveedor externo.
- Separar lógica de negocio de infraestructura (HTTP, BBDD, filesystem).
- Separar proveedores de la lógica de predicción: el núcleo solo conoce
  interfaces (`Protocol`/ABC), nunca implementaciones concretas ni SDKs.
- No crear módulos especulativos ni funcionalidad fuera de la tarea asignada.

## Código Python

- Python tipado: anotaciones en APIs públicas y firmas de funciones.
- Preferir `async` para operaciones de E/S (HTTP, BBDD, disco).
- Nunca bloquear el event loop: nada de `time.sleep`, requests síncronos ni
  CPU-bound largo en corrutinas (usar executors si procede).
- Evitar dependencias innecesarias; justificar cada librería nueva.
- Seguir las convenciones de Ruff (lint + format configurados en pyproject).

## Seguridad

- Nunca hardcodear credenciales ni tokens en el código.
- Nunca exponer secretos en logs, trazas ni mensajes de error.
- Validar siempre los datos que llegan de servicios externos.
- No modificar silenciosamente configuración ni ajustes de seguridad.

## Robustez

- Manejar los fallos de proveedores con elegancia: timeouts, reintentos,
  fallback, degradación parcial — nunca tumbar el forecast completo.
- Preservar compatibilidad hacia atrás cuando sea práctico.

## Tests

- Escribir tests para toda funcionalidad nueva.
- Mockear siempre las APIs externas en tests.
- Nunca depender de servicios externos en vivo ni de red.

## Proceso

- Documentar los cambios arquitectónicos (ADR en `docs/decisions/` cuando
  haya alternativas reales).
- Trabajo por tareas: alcance definido, validación ejecutada de verdad,
  informe y parada. No anticipar fases futuras.
