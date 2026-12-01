# Informe de incidencia de calidad de suministro — Desplazamiento de neutro

**Para:** Distribuidora de electricidad — Dpto. Calidad de Suministro / Averías
**De:** [Titular del contrato]
**CUPS:** [ES00XXXXXXXXXXXXXXXXXX]
**Dirección del suministro:** [Dirección completa], Fuengirola (Málaga)
**Fecha del informe:** 1 de diciembre de 2026
**Periodo analizado:** 23 de noviembre – 1 de diciembre de 2026

---

## 1. Resumen de la incidencia

Desde al menos el 23 de noviembre de 2026 se registran en el punto de
suministro **excursiones recurrentes y diarias de la tensión fase-neutro**,
compatibles con un **desplazamiento del punto neutro (conductor neutro
degradado, suelto o con alta impedancia)** en la red de distribución o en la
acometida.

La fase afectada principalmente es **L2**, cuya tensión supera de forma
reiterada el límite reglamentario de **230 V +10 % = 253 V**
(UNE-EN 50160 / RD 1955/2000), llegando a un **máximo registrado de 254,9 V**
el 30 de noviembre. Simultáneamente, la fase L1 desciende por debajo de
214 V, lo que confirma el patrón característico de desplazamiento de neutro:
cuando una fase sube, otra baja.

## 2. Datos medidos

Instrumento: analizador trifásico Fronius Smart Meter 63A, instalado en el
punto de conexión de la vivienda. Resolución: 1 minuto.

### 2.1 Estadísticas diarias de tensión fase-neutro (V)

| Día | L1 mín | L1 media | L1 máx | L2 mín | L2 media | L2 máx | L3 mín | L3 media | L3 máx |
|-----|--------|----------|--------|--------|----------|--------|--------|----------|--------|
| 23-nov | 216,5 | 231,0 | 239,9 | 228,8 | 236,1 | **253,5** | 227,7 | 233,1 | 244,8 |
| 24-nov | 218,5 | 231,1 | 239,5 | 225,9 | 234,9 | 245,7 | 219,8 | 231,7 | 243,2 |
| 25-nov | 215,4 | 232,0 | 242,6 | 226,4 | 236,3 | **253,2** | 222,7 | 231,4 | 243,9 |
| 26-nov | 216,8 | 232,3 | 243,8 | 227,5 | 236,7 | **252,0** | 219,5 | 231,7 | 243,1 |
| 27-nov | 218,0 | 231,4 | 241,4 | 226,9 | 236,0 | **252,4** | 224,3 | 232,1 | 243,9 |
| 28-nov | **213,5** | 230,8 | 242,0 | 226,8 | 234,3 | **251,8** | 225,8 | 231,4 | 243,7 |
| 29-nov | **213,8** | 231,0 | 242,3 | 227,3 | 234,1 | 249,6 | 221,4 | 230,6 | 244,0 |
| 30-nov | 216,2 | 231,8 | 243,5 | 227,7 | 237,1 | **254,9** | 219,1 | 230,5 | 243,9 |
| 01-dic | 219,3 | 231,7 | 241,5 | 229,0 | 233,9 | **252,6** | 226,7 | 230,3 | 241,4 |

**Valores en negrita:** fuera o al límite del rango reglamentario
207 V – 253 V (230 V ±10 %).

### 2.2 Episodios detectados

- Monitorización automática activada el **30-nov a las 23:22**.
- Entre el 30-nov 23:22 y el 01-dic 15:22 (16 h) se registraron **121
  episodios** de dispersión de tensiones >10 V entre fases o fase fuera del
  rango 218–242 V.
- Ejemplos de la tarde del 01-dic (reconexiones periódicas a red):

| Hora (01-dic) | L1 (V) | L2 (V) | L3 (V) | Duración |
|---|---|---|---|---|
| 12:37 | 239,6 | 246,3 | — | ~1 min |
| 12:57 | 241,5 | 248,3 | — | ~1 min |
| 13:28 | 234,3 | **251,1** | — | ~1 min |
| 13:58 | 229,8 | **252,6** | — | ~1 min |
| 14:28 | 239,0 | 242,3 | — | ~1 min |
| 14:59 | — | 247,0 | 241,0 | ~1 min |
| 15:15–15:22 | 227,9–232,3 | **243,6–246,0** | 238,5–240,3 | **7 min** |

## 3. Efectos observados en la instalación

1. **Disparo del monitor de tierra del cargador de vehículo eléctrico**
   (30 de noviembre): el desequilibrio fase-neutro hizo caer el piloto CP a
   mitad de sesión de carga.
2. **Riesgo para equipos conectados**: sobretensión sostenida de hasta
   254,9 V en L2 puede dañar fuentes de alimentación, electrónica y
   electrodomésticos conectados a esa fase.
3. **Ciclos de desconexión de protección**: el sistema de gestión
   energética de la vivienda aisló la instalación de la red más de 100
   veces en 16 horas como medida de protección.

## 4. Diagnóstico técnico

El patrón de mediciones es el característico de un **neutro de distribución
degradado o flotante**:

- Las tensiones fase-neutro divergen en sentidos opuestos (L2 sube mientras
  L1 baja), manteniendo la suma equilibrada.
- La dispersión aumenta con el desequilibrio de cargas del sector.
- La condición es **persistente**: se reproduce en cada medición, todos los
  días del periodo observado.

Posibles puntos de fallo a verificar por la distribuidora:

- Conexión del neutro en la acometida del suministro.
- Neutro en la línea de distribución BT del sector.
- Borne de neutro en el transformador/centro de seccionamiento.
- CGP y embarrado del armario de distribución.

## 5. Petición

1. **Inspección urgente** del conductor neutro y sus conexiones en la
   línea de distribución, acometida y punto de alimentación del sector.
2. Verificación de las tensiones fase-neutro en el punto de suministro y en
   el transformador de referencia.
3. Comunicación del resultado y las actuaciones realizadas.
4. Se continuará monitorizando el punto de suministro y se remitirán
   **informes semanales de seguimiento** hasta la resolución definitiva.

## 6. Advertencia

La sobretensión sostenida fuera de los límites reglamentarios puede causar
**daños en los equipos del abonado**. Se reserva el derecho de reclamar los
daños que pudieran producirse mientras la incidencia permanezca sin
resolver, conforme al RD 1955/2000 y a la normativa de calidad de
suministro vigente.

---

*Datos recopilados automáticamente por el sistema de monitorización
energética de la vivienda (Home Assistant + Fronius Smart Meter 63A).
Registros históricos completos disponibles a petición.*

**Firma:**
[Titular]
[DNI/NIF]
[Contacto: teléfono / email]
