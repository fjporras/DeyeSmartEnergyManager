# Architecture Decision Records (ADRs)

Este directorio recoge las decisiones arquitectónicas significativas de
SolarPredict. Aún no hay ADRs; se crean cuando una decisión con alternativas
reales lo justifique (p. ej. elección de proveedor, esquema de persistencia,
modelo de fusión).

## Convención

- Un archivo por decisión: `NNNN-titulo-corto.md` (numeración secuencial).
- Formato sugerido:
  - **Estado**: propuesta | aceptada | deprecada | sustituida por ADR-XXXX
  - **Contexto**: problema y restricciones
  - **Decisión**: qué se eligió
  - **Alternativas consideradas**: y por qué se descartaron
  - **Consecuencias**: positivas y negativas
- Los ADRs son inmutables una vez aceptados; una reversión se documenta como
  ADR nuevo que sustituye al anterior.
