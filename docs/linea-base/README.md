# Línea base de requerimientos (LB 1.0 → v1.0)

Documento de Visión: https://drive.google.com/file/d/1kbWz9NrgxioyyXAKKOlvpiYV5DB2O0mD/view

## Definición de Listo (DoR)
Historia con rol, acción y beneficio; criterios de aceptación en formato Gherkin con al menos un caso negativo; CU y RF asociados; puntos estimados y precondiciones.

## Definición de Terminado (DoD)
Criterios de aceptación cumplidos; prueba de la regla de negocio; pull request revisado e integrado a dev; desplegado en la URL pública; modelo actualizado. Una historia que incumple un punto de la DoD vuelve al Product Backlog.

## Requerimientos funcionales (44)
| Módulo | RF | Requerimiento funcional | CU | Historias |
|---|---|---|---|---|
| Usuarios y roles (EP01) | RF01 | Autenticación. Inicio y cierre de sesión de usuarios autorizados. |  | HU01 |
| Usuarios y roles (EP01) | RF02 | Recuperación de contraseña. Recuperar la contraseña mediante correo electrónico. |  | HU02 |
| Usuarios y roles (EP01) | RF03 | Gestión de roles. Manejar permisos por perfil (administrador, recepcionista, operario). |  | HU03 |
| Usuarios y roles (EP01) | RF04 | Gestión de empleados. Registrar y actualizar información básica de empleados. |  | HU03 |
| Usuarios y roles (EP01) | RF11 | Auditoría de usuarios. Consultar el historial de acciones de cada usuario interno. |  | HU04 |
| Clientes (EP02) | RF12 | Gestión de clientes. Registrar, consultar y actualizar información de clientes. |  | HU05 |
| Clientes (EP02) | RF13 | Historial del cliente. Consultar todas las órdenes y servicios de un cliente. |  | HU06 |
| Catálogo y tarifas (EP03) | RF05 | Catálogo de servicios. Administrar tipos de servicio. |  | HU07 |
| Catálogo y tarifas (EP03) | RF06 | Gestión de tarifas. Configurar precios por tipo de prenda y servicio. |  | HU07 |
| Catálogo y tarifas (EP03) | RF07 | Descuentos. Configurar reglas de descuento autorizadas. |  | HU08 |
| Órdenes y prendas (EP04) | RF14 | Registro y modificación de la orden. Crear la orden con sus prendas/servicios; permitir agregar prendas y servicios mientras la orden esté «En espera», «Recibida» o «Clasificada», con recálculo automático (desde «En proceso» lo adicional va en otra orden). |  | HU09 |
| Órdenes y prendas (EP04) | RF15 | Registro de prendas. Registrar individualmente o por grupos las prendas recibidas. |  | HU09 |
| Órdenes y prendas (EP04) | RF16 | Clasificación de prendas. Clasificar las prendas por tipo, material u otra categoría. |  | HU09 |
| Órdenes y prendas (EP04) | RF17 | Estado inicial (inspección de recepción). Registrar el estado visible de la prenda al recibirla. |  | HU09 |
| Órdenes y prendas (EP04) | RF20 | Asignación de operarios. Asignar órdenes o actividades a empleados responsables. |  | HU10 |
| Órdenes y prendas (EP04) | RF22 | Entrega verificada. Verificar cada prenda contra lo solicitado; si no coincide, marcar la prenda como Novedad, Daño o Pérdida y registrar la decisión del cliente. |  | HU12 |
| Órdenes y prendas (EP04) | RF25 | Cancelación de orden. Cancelar una orden con motivo desde «En espera», «Recibida» o «Clasificada», o desde «Con novedad» si el cliente decide no continuar; el abono se devuelve. |  | HU13 |
| Órdenes y prendas (EP04) | RF29 | Bandeja de trabajo. Consultar las órdenes o tareas asignadas y pendientes. |  | HU11 |
| Órdenes y prendas (EP04) | RF33 | Número único de orden. Generar automáticamente un identificador único por orden. |  | HU09 |
| Órdenes y prendas (EP04) | RF34 | Cálculo automático y fecha estimada. Calcular/recalcular el valor de la orden y estimar la fecha de entrega |  | HU09 |
| Trazabilidad y estados (EP05) | RF28 | Estados de la orden. Gestionar los estados definidos; reproceso sin límite si falla el control de calidad, sin costo para el cliente. |  | HU14 |
| Trazabilidad y estados (EP05) | RF31 | Consulta de estado de orden (Cliente). Consultar el estado actual de su orden mediante el código asignado. |  | HU17 |
| Trazabilidad y estados (EP05) | RF35 | Trazabilidad. Registrar automáticamente cada cambio de estado, sin permitir su eliminación. |  | HU15 |
| Trazabilidad y estados (EP05) | RF36 | Priorización. Identificar órdenes próximas a vencer (fecha estimada de hoy o de los próximos 2 días, valor configurable) o retrasadas, entre los estados «Recibida» y «Lista para entrega». |  | HU16 |
| Trazabilidad y estados (EP05) | RF37 | Alertas. Generar alertas internas sobre órdenes próximas a vencer o retrasadas; se calculan en cada consulta, sin almacenarse, y el operario solo ve las de sus órdenes. |  | HU16 |
| Incidencias y postventa (EP06) | RF18 | Observaciones. Registrar manchas, daños u observaciones, en recepción (Recepcionista) y antes de ejecutar (Operario). |  | HU18 |
| Incidencias y postventa (EP06) | RF19 | Evidencia fotográfica. Adjuntar fotografías ante novedades, en ambos momentos de inspección. |  | HU18, HU19 |
| Incidencias y postventa (EP06) | RF27 | Queja postventa. El cliente registra una queja sobre el servicio recibido después de la entrega, solo sobre órdenes «Entregada»; queda pendiente de gestión manual por la Recepcionista. |  | HU20 |
| Incidencias y postventa (EP06) | RF30 | Incidencias y novedad ajena. Registrar novedades con fotografía durante la ejecución o en la entrega; la orden pasa a «Con novedad» y solo avanza cuando la Recepcionista registra la decisión del cliente, sin plazo de 24 horas ni servicio adicional. |  | HU19 |
| Pagos (EP07) | RF21 | Registrar pago y verificar fidelización. Registrar el pago; verificar automáticamente el descuento de fidelización antes de cerrar el cobro final. |  | HU21 |
| Pagos (EP07) | RF23 | Comprobante digital. Generar el comprobante al pasar la orden a Entregada. |  | HU22 |
| Pagos (EP07) | RF26 | Abono obligatorio. Exigir, una sola vez, un abono del 30 % del valor total de la orden (redondeado hacia arriba); mientras no se registre, la orden permanece en estado “En espera” y no puede asignarse a un operario. |  | HU23 |
| Pagos (EP07) | RF44 | Bloqueo automático por pago incompleto. Impedir marcar una orden como pagada/entregada si el pago no está completo, sin excepciones. |  | HU24 |
| Fidelización (EP08) | RF08 | Promociones generales. Crear promociones con vigencia (ej. fechas conmemorativas). |  | HU28 |
| Fidelización (EP08) | RF09 | Segmentación de promociones. Asignar promociones a segmentos de clientes. |  | HU28 |
| Fidelización (EP08) | RF24 | Canje de puntos. Utilizar los puntos de un cliente para obtener beneficios. |  | HU27 |
| Fidelización (EP08) | RF32 | Consulta de puntos y beneficios (Cliente). Consultar los puntos acumulados y beneficios disponibles. |  | HU30 |
| Fidelización (EP08) | RF38 | Historial y clasificación automática. Consolidar consumo y clasificar al cliente, una vez la orden está Pagada y Entregada. |  | HU25 |
| Fidelización (EP08) | RF39 | Acumulación de puntos. Acumular puntos automáticamente según los servicios adquiridos. |  | HU26 |
| Fidelización (EP08) | RF40 | Detección de clientes inactivos. Identificar clientes sin servicios durante un período configurable. |  | HU29 |
| Fidelización (EP08) | RF41 | Beneficios automáticos. Asignar beneficios cuando un cliente cumpla las reglas de fidelización. |  | HU29 |
| Notificaciones (EP09) | RF42 | Notificaciones automáticas del evento. Generar la notificación según el evento: orden lista, recordatorio, promoción, o novedad ajena (RF30). |  | HU31, HU32 |
| Notificaciones (EP09) | RF43 | Registro de comunicaciones. Registrar todas las comunicaciones enviadas a cada cliente. |  | HU33 |
| Indicadores y reportes (EP10) | RF10 | Dashboard de indicadores. Consultar el tablero de indicadores operativos, comerciales y de fidelización. |  | HU34 |

## Requerimientos no funcionales (20)
| Código | Requisito no funcional | Descripción y métrica | Verificación |
|---|---|---|---|
| RNF01 | Usabilidad | Rastreo público con un solo campo; errores indicados por campo; menús según el rol. | Demostración en vivo con usuarios del equipo (flujo crítico sin ayuda). Resultado: Verificado. |
| RNF02 | Diseño responsive | Interfaz adaptable desde ancho móvil hasta 1024 px o más (Tailwind). | Revisión en el navegador en ancho móvil y de escritorio. Resultado: Verificado. |
| RNF03 | Rendimiento | Endpoint /api/health responde en menos de 1 s en condiciones normales; medido 185–272 ms. | 5 mediciones el 02/12/2026. Resultado: Verificado. |
| RNF04 | Seguridad de contraseñas e intentos | Contraseñas con hash PBKDF2; bloqueo de 15 min tras 5 intentos fallidos; recuperación limitada a 5 solicitudes por hora por origen y 3 por cuenta. | Pruebas automáticas de accounts (90). Resultado: Aprobado. |
| RNF05 | Control de acceso | El 100 % de los endpoints protegidos exige sesión y valida el rol en el backend (403 si no corresponde). | Pruebas de 403 por rol; core/permissions.py. Resultado: Aprobado. |
| RNF06 | Sesiones | Sesión por cookie con CSRF y cierre manual; cierre por inactividad con parámetro configurable. | Revisión de configuración: tope de inactividad sin configurar (valor por defecto de Django). Resultado: Parcial. |
| RNF07 | Integridad de la información | Validaciones en el servidor: documento único, tarifas sin cruces, foto ≤ 500 KB, 33 restricciones CHECK. | Pruebas de modelos y serializers. Resultado: Aprobado. |
| RNF08 | Auditoría | Operaciones críticas con usuario, fecha y acción (RegistroAuditoria e historial). | Pruebas de auditoría; consulta de trazabilidad. Resultado: Aprobado. |
| RNF09 | Disponibilidad | URL pública activa y health check /api/health configurado en render.yaml. | Verificación del 02/12/2026; el plan gratuito duerme tras inactividad. Resultado: Verificado. |
| RNF10 | Respaldo | Copia de la base con pg_dump y pg_restore en la migración a Neon. | Procedimiento manual ejecutado. Resultado: Verificado (manual). |
| RNF11 | Recuperación | Restauración con pg_restore validada en la migración Render → Neon. | Restauración ejecutada y verificada. Resultado: Verificado (manual). |
| RNF12 | Escalabilidad | Arquitectura modular y relacional que admite nuevas sedes; la sede aún no está modelada. | Revisión de diseño. Resultado: Cumple (diseño). |
| RNF13 | Mantenibilidad | 10 aplicaciones Django por dominio con capas vista, serializer y modelo. | Revisión de código y de paquetes. Resultado: Verificado. |
| RNF14 | Compatibilidad | Funciona en navegadores basados en Chromium (Chrome, Edge). | Pruebas manuales; Firefox y Safari no verificados. Resultado: Verificado. |
| RNF15 | Protección de datos | La consulta pública expone solo código, estado y fecha; datos de clientes solo a roles internos; cookies seguras. | Pruebas de consulta pública y revisión de permisos. Resultado: Verificado. |
| RNF16 | Persistencia | Creación de la orden en una transacción atómica; bloqueo de fila (select_for_update) en pagos. | Pruebas de órdenes y pagos. Resultado: Aprobado. |
| RNF17 | Trazabilidad | HistorialOrden inmutable: sin eliminar ni modificar; 100 % de los cambios de estado registrados. | Pruebas de historial (inmutabilidad). Resultado: Aprobado. |
| RNF18 | Calidad del código | Commits feat/fix con clave Jira, un PR por historia, ESLint y carpeta docs/. | Revisión de PR y npm run lint. Resultado: Verificado. |
| RNF19 | Pruebas | Módulos críticos con pruebas funcionales, unitarias y de integración: 793 pruebas del backend (0 fallidas) y 68 funcionales en Jira. | Corrida del 02/12/2026 (Tabla 19). Resultado: Aprobado. |
| RNF20 | Despliegue | README con instalación, render.yaml y documentación OpenAPI en /api/docs/. | Revisión del repositorio y del Anexo 2. Resultado: Verificado. |

## Control de cambios a la línea base
| Versión | Descripción del cambio | Fecha | Responsables |
|---|---|---|---|
| LB 1.0 | Línea base del Sprint 0: 44 RF, 20 RNF, 10 CU, 34 historias en 10 épicas (+EP00), DoR y DoD. | Sprint 0 (previo al 14/09/2026) | Equipo; aprobada por el PO y el docente |
| LB 1.1 | Ajuste de planificación: HU20 y HU22 (6 puntos) pasan del Sprint 3 al Sprint 4 antes de iniciar el Sprint 3; ninguna historia se trasladó entre sprints ya iniciados. | 21/10/2026 | Juan Daniel Torres (PO) |
| LB 1.2 | Cambio de alcance: precio por servicio calculado con peso y factor del material; afecta HU09, HU11 y HU12 y exige migración de datos de precios. | 15/10/2026 | Juan Daniel Torres |
| LB 1.3 | Descuentos de daños y pérdidas por unidad, no por línea; el sistema calcula el total (PR #10 y #14); nuevas subtareas de desarrollo en HU19. | 26/10/2026 | Juan Daniel Torres, Faiber Galvis |
| LB 1.4 | Decisión de producto sobre HU13/HU19: una orden «Con novedad» cuyo cliente decide no continuar puede cancelarse. | 24/10/2026 | Juan Daniel Torres (PO) |
| LB 1.5 | Línea de tiempo de etapas en el rastreo público y fecha estimada con estado de pago. | Sprint 3 (nov. 2026) | Sebastián Iscala, Yoset Piedrahita |
| LB 1.6 | Control de acceso por rol validado en el backend y expiración de sesión (tarea T8, SCRUM-57); canje de puntos limitado al saldo pendiente. | Sprint 4 (nov. 2026) | Juan Daniel Torres |
| LB 1.7 | Caja del día coherente: venta = pagos − devoluciones, motivo de cada cobro y devolución, órdenes por estado al cierre (PR #65 a #71). | 01/12/2026 | Juan Daniel Torres |
