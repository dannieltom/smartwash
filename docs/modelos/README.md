# Modelos de análisis y de diseño (versión final)

Los diagramas finales están en el Informe Final v1.0 ([carpeta de entrega](https://drive.google.com/drive/folders/1_qSVyOltpQ6aS0ZzX5S_cDzmLuRNNEhX)): BPMN AS-IS y TO-BE, casos de uso (CU01–CU10 y detalle de los cinco críticos), clases de análisis, secuencias, paquetes, componentes, despliegue, diagrama de clases de diseño y modelo entidad-relación. Aquí se versionan sus fuentes y el esquema de la base de datos.

| Modelo | Sección del Informe Final | Fuente versionada |
|---|---|---|
| BPMN AS-IS y TO-BE | 5.2 | [`fuentes/f02_bpmn_asis.dot`](fuentes/f02_bpmn_asis.dot), [`fuentes/f03_bpmn_tobe.dot`](fuentes/f03_bpmn_tobe.dot) |
| Casos de uso detallados (CU01, CU04, CU06, CU07, CU08) | 5.4 | [`fuentes/f05_cu01.dot`](fuentes/f05_cu01.dot), [`f05_cu04`](fuentes/f05_cu04.dot), [`f05_cu06`](fuentes/f05_cu06.dot), [`f05_cu07`](fuentes/f05_cu07.dot), [`f05_cu08`](fuentes/f05_cu08.dot) |
| Clases de análisis | 5.6 | [`fuentes/f06_clases_analisis.dot`](fuentes/f06_clases_analisis.dot) |
| Arquitectura en capas | 6.1 | [`fuentes/f08_arquitectura.dot`](fuentes/f08_arquitectura.dot) |
| Paquetes y componentes | 6.7 | [`fuentes/f12_paquetes.dot`](fuentes/f12_paquetes.dot), [`fuentes/f13_componentes.dot`](fuentes/f13_componentes.dot) |
| Casos de uso, clases, ciclo de la orden y despliegue (UML) | 5.4, 6.6, 6.7 | [`fuentes/cu.puml`](fuentes/cu.puml), [`cls.puml`](fuentes/cls.puml), [`ciclo.puml`](fuentes/ciclo.puml), [`seq.puml`](fuentes/seq.puml), [`dep.puml`](fuentes/dep.puml) |
| Esquema de la base de datos (PostgreSQL 16, 43 migraciones) | 6.4 y 6.5 | [`esquema/smartwash_esquema.sql`](esquema/smartwash_esquema.sql) |

PDF del esquema, del diagrama ER completo y de la secuencia del ciclo de la orden: [esquema](https://drive.google.com/file/d/15xiLYMm5Odc3tLyJqU2D1xySuEdujlU1/view), [ER](https://drive.google.com/file/d/1fMYWEMqcRWfg5lcpG_1UWBLIge1vtOiP/view), [secuencia](https://drive.google.com/file/d/1GHCWCvIZp8laFbdffMOvcnKu8ZuqTpGo/view).

Los `.dot` se renderizan con Graphviz (`dot -Tpng archivo.dot -o archivo.png`) y los `.puml` con PlantUML.
