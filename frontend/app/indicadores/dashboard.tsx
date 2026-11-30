"use client";

import { useEffect, useState, type ReactNode } from "react";

import {
  getClientesFrecuentes,
  getIndicadoresFidelizacion,
  getOrdenesPorEstado,
  getServiciosYPrendas,
  getVentas,
  type ClientesFrecuentes,
  type FiltroIndicador,
  type IndicadoresFidelizacion,
  type OrdenesPorEstado,
  type Rol,
  type ServiciosYPrendas,
  type Ventas,
} from "@/lib/api";
import { formatCOP, formatFecha } from "@/lib/format";
import { ClayButton, ClayCard, ClayField, ClayInput } from "../components/ui/clay";
import { BarrasHorizontales, BarrasVerticales, Dona, EnlaceBarra, type Barra } from "./graficos";

type Datos<T> = T | "cargando" | "error" | null;

function hoyIso() {
  const hoy = new Date();
  return new Date(hoy.getTime() - hoy.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

function mesDeHoy() {
  return hoyIso().slice(0, 7);
}

async function leer<T>(promesa: Promise<Response>): Promise<Datos<T>> {
  const response = await promesa.catch(() => null);
  if (!response) return "error";
  if (!response.ok) return "error";
  return (await response.json().catch(() => null)) as T | null;
}

/** Carga datos identificados por `clave` (p. ej. el periodo pedido): si `clave` cambia antes de
 * que la respuesta llegue, esa respuesta vieja se descarta. Mientras tanto se ve "cargando", nunca
 * el dato de la clave anterior. El setState vive en el `.then`, nunca de forma sincrona en el efecto. */
function useCargaPorClave<T>(clave: string, cargar: () => Promise<Datos<T>>): Datos<T> {
  const [cargado, setCargado] = useState<{ datos: Datos<T>; clave: string }>({
    datos: "cargando",
    clave: "",
  });

  useEffect(() => {
    let cancelado = false;
    cargar().then((datos) => {
      if (!cancelado) setCargado({ datos, clave });
    });
    return () => {
      cancelado = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `cargar` se recrea cada render; `clave` ya identifica la peticion
  }, [clave]);

  return cargado.clave === clave ? cargado.datos : "cargando";
}

function Dato({ etiqueta, children }: { etiqueta: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-semibold tracking-wide text-(--sw-ink-soft) uppercase">{etiqueta}</dt>
      <dd className="mt-1 text-xl font-black text-(--sw-ink) tabular-nums">{children}</dd>
    </div>
  );
}

function CargandoOError({ datos }: { datos: "cargando" | "error" | null }) {
  if (datos === "cargando") return <p className="text-sm text-(--sw-ink-soft)">Cargando...</p>;
  return <p className="text-sm text-(--sw-ink-soft)">No se pudo cargar este indicador.</p>;
}

function VentasCard({ datos }: { datos: Datos<Ventas> }) {
  if (datos === "cargando" || datos === "error" || datos === null) {
    return (
      <ClayCard>
        <h2 className="sw-eyebrow">Ventas</h2>
        <div className="mt-3">
          <CargandoOError datos={datos} />
        </div>
      </ClayCard>
    );
  }
  return (
    <ClayCard>
      <h2 className="sw-eyebrow">Ventas</h2>
      <p className="mt-3 text-3xl font-black text-(--sw-ink) tabular-nums">{formatCOP(datos.total)}</p>
      {datos.sin_datos ? (
        <p className="mt-2 text-sm text-(--sw-ink-soft)">No hay ventas registradas en este periodo.</p>
      ) : (
        datos.periodo.tipo !== "dia" && (
          <>
            <div className="mt-4">
              <BarrasVerticales
                descripcion="Ventas por dia del periodo"
                formatoEje={(valor) => formatCOP(valor)}
                datos={datos.por_dia.map((fila) => ({
                  clave: fila.fecha,
                  etiqueta: formatFecha(fila.fecha),
                  valor: Number(fila.total),
                  detalle: formatCOP(fila.total),
                }))}
              />
            </div>
            <details className="mt-4 text-sm">
              <summary className="cursor-pointer font-semibold text-(--sw-ink)">Ver detalle por dia</summary>
              <ul className="mt-2 flex flex-col gap-1 text-(--sw-ink-soft)">
                {datos.por_dia.map((fila) => (
                  <li key={fila.fecha} className="flex justify-between gap-4">
                    <span>{formatFecha(fila.fecha)}</span>
                    <span className="font-semibold text-(--sw-ink) tabular-nums">{formatCOP(fila.total)}</span>
                  </li>
                ))}
              </ul>
            </details>
          </>
        )
      )}
    </ClayCard>
  );
}

function ServiciosYPrendasCard({ datos }: { datos: Datos<ServiciosYPrendas> }) {
  if (datos === "cargando" || datos === "error" || datos === null) {
    return (
      <ClayCard>
        <h2 className="sw-eyebrow">Servicios y prendas</h2>
        <div className="mt-3">
          <CargandoOError datos={datos} />
        </div>
      </ClayCard>
    );
  }
  return (
    <ClayCard>
      <h2 className="sw-eyebrow">Servicios y prendas</h2>
      {datos.sin_datos ? (
        <p className="mt-3 text-sm text-(--sw-ink-soft)">No hay ordenes recibidas en este periodo.</p>
      ) : (
        <div className="mt-4 grid grid-cols-1 gap-6 sm:grid-cols-2">
          <div>
            <h3 className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">Servicios</h3>
            <div className="mt-3">
              <BarrasHorizontales
                descripcion="Servicios mas solicitados"
                datos={datos.servicios.map((s) => ({
                  clave: String(s.id),
                  etiqueta: s.nombre,
                  valor: s.cantidad,
                  detalle: `${s.cantidad} · ${formatCOP(s.valor)}`,
                }))}
              />
            </div>
          </div>
          <div>
            <h3 className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">Tipos de prenda</h3>
            <div className="mt-3">
              <BarrasHorizontales
                descripcion="Tipos de prenda mas recibidos"
                datos={datos.tipos_de_prenda.map((t) => ({
                  clave: String(t.id),
                  etiqueta: t.nombre,
                  valor: t.cantidad,
                  detalle: `${t.cantidad} · ${formatCOP(t.valor)}`,
                }))}
              />
            </div>
          </div>
        </div>
      )}
      <p className="mt-4 text-xs text-(--sw-ink-soft)">{datos.nota}</p>
    </ClayCard>
  );
}

function ClientesFrecuentesCard({ datos }: { datos: Datos<ClientesFrecuentes> }) {
  if (datos === "cargando" || datos === "error" || datos === null) {
    return (
      <ClayCard>
        <h2 className="sw-eyebrow">Clientes mas frecuentes</h2>
        <div className="mt-3">
          <CargandoOError datos={datos} />
        </div>
      </ClayCard>
    );
  }
  return (
    <ClayCard>
      <h2 className="sw-eyebrow">Clientes mas frecuentes</h2>
      {datos.sin_datos ? (
        <p className="mt-3 text-sm text-(--sw-ink-soft)">No hay ordenes en este periodo.</p>
      ) : (
        <div className="mt-4">
          <BarrasHorizontales
            descripcion="Clientes con mas ordenes"
            datos={datos.clientes.map<Barra>((c) => ({
              clave: String(c.id),
              etiqueta: c.nombre_completo,
              valor: c.ordenes,
              detalle: `${c.ordenes} ordenes`,
              href: `/clientes/${c.id}/ordenes`,
            }))}
            nombre={(barra) => <EnlaceBarra href={barra.href}>{barra.etiqueta}</EnlaceBarra>}
          />
        </div>
      )}
    </ClayCard>
  );
}

function OrdenesPorEstadoCard({ datos }: { datos: Datos<OrdenesPorEstado> }) {
  if (datos === "cargando" || datos === "error" || datos === null) {
    return (
      <ClayCard>
        <h2 className="sw-eyebrow">Ordenes por estado</h2>
        <div className="mt-3">
          <CargandoOError datos={datos} />
        </div>
      </ClayCard>
    );
  }
  return (
    <ClayCard>
      <h2 className="sw-eyebrow">Ordenes por estado ({datos.total} en total)</h2>
      <div className="mt-4">
        <BarrasHorizontales
          descripcion="Ordenes por estado"
          color="var(--sw-viz-2)"
          datos={datos.estados.map((fila) => ({
            clave: fila.estado,
            etiqueta: fila.estado,
            valor: fila.ordenes,
            detalle: String(fila.ordenes),
          }))}
        />
      </div>
    </ClayCard>
  );
}

function FidelizacionCard({ datos }: { datos: Datos<IndicadoresFidelizacion> }) {
  if (datos === "cargando" || datos === "error" || datos === null) {
    return (
      <ClayCard>
        <h2 className="sw-eyebrow">Fidelizacion</h2>
        <div className="mt-3">
          <CargandoOError datos={datos} />
        </div>
      </ClayCard>
    );
  }
  return (
    <ClayCard>
      <h2 className="sw-eyebrow">Fidelizacion</h2>
      <dl className="mt-3 grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Dato etiqueta="Puntos en circulacion">{datos.puntos_en_circulacion}</Dato>
        <Dato etiqueta="Promociones vigentes">{datos.promociones_vigentes}</Dato>
        <Dato etiqueta="Puntos por inactividad (periodo)">{datos.puntos_por_inactividad}</Dato>
        <Dato etiqueta="Clientes inactivos">
          {datos.clientes_inactivos === null ? (
            <span className="text-sm font-normal text-(--sw-ink-soft)">Sin reglas configuradas</span>
          ) : (
            datos.clientes_inactivos
          )}
        </Dato>
      </dl>
      <h3 className="mt-6 text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">
        Clientes por clasificacion
      </h3>
      <div className="mt-3">
        <Dona
          descripcion="Clientes por clasificacion"
          centro={{
            valor: String(datos.clientes_por_clasificacion.reduce((suma, fila) => suma + fila.clientes, 0)),
            etiqueta: "clientes",
          }}
          partes={datos.clientes_por_clasificacion.map((fila, i) => ({
            clave: fila.clasificacion,
            etiqueta: fila.clasificacion,
            valor: fila.clientes,
            color: `var(--sw-viz-${(i % 3) + 1})`,
          }))}
        />
      </div>
    </ClayCard>
  );
}

export default function IndicadoresDashboard({ rol }: { rol: Rol }) {
  const esAdministrador = rol === "administrador";
  const [modo, setModo] = useState<"dia" | "mes" | "rango">("dia");
  const [dia, setDia] = useState(hoyIso());
  const [mes, setMes] = useState(mesDeHoy());
  const [desde, setDesde] = useState(hoyIso());
  const [hasta, setHasta] = useState(hoyIso());

  const rangoInvalido = modo === "rango" && (!desde || !hasta || desde > hasta);
  const filtro: FiltroIndicador = modo === "dia" ? { dia } : modo === "mes" ? { mes } : { desde, hasta };
  const claveFiltro = modo === "dia" ? `dia:${dia}` : modo === "mes" ? `mes:${mes}` : `rango:${desde}:${hasta}`;
  const claveAdmin = esAdministrador ? claveFiltro : "";

  const ventas = useCargaPorClave<Ventas>(claveFiltro, () =>
    rangoInvalido ? Promise.resolve("error") : leer(getVentas(filtro)),
  );
  const serviciosYPrendas = useCargaPorClave<ServiciosYPrendas>(claveAdmin, () =>
    esAdministrador && !rangoInvalido ? leer(getServiciosYPrendas(filtro)) : Promise.resolve("cargando"),
  );
  const clientesFrecuentes = useCargaPorClave<ClientesFrecuentes>(claveAdmin, () =>
    esAdministrador && !rangoInvalido ? leer(getClientesFrecuentes(filtro)) : Promise.resolve("cargando"),
  );
  const fidelizacion = useCargaPorClave<IndicadoresFidelizacion>(claveAdmin, () =>
    esAdministrador && !rangoInvalido ? leer(getIndicadoresFidelizacion(filtro)) : Promise.resolve("cargando"),
  );
  const ordenesPorEstado = useCargaPorClave<OrdenesPorEstado>(esAdministrador ? "ordenes-por-estado" : "", () =>
    esAdministrador ? leer(getOrdenesPorEstado()) : Promise.resolve("cargando"),
  );

  return (
    <div className="flex flex-col gap-6">
      {esAdministrador && (
        <ClayCard>
          <div className="flex flex-wrap items-end gap-4">
            <div className="flex gap-2">
              <ClayButton
                type="button"
                variant={modo === "dia" ? "primario" : "secundario"}
                onClick={() => setModo("dia")}
              >
                Por dia
              </ClayButton>
              <ClayButton
                type="button"
                variant={modo === "mes" ? "primario" : "secundario"}
                onClick={() => setModo("mes")}
              >
                Por mes
              </ClayButton>
              <ClayButton
                type="button"
                variant={modo === "rango" ? "primario" : "secundario"}
                onClick={() => setModo("rango")}
              >
                Por rango
              </ClayButton>
            </div>
            {modo === "dia" ? (
              <ClayField label="Dia">
                <ClayInput type="date" value={dia} max={hoyIso()} onChange={(e) => setDia(e.target.value)} />
              </ClayField>
            ) : modo === "mes" ? (
              <ClayField label="Mes">
                <ClayInput type="month" value={mes} max={mesDeHoy()} onChange={(e) => setMes(e.target.value)} />
              </ClayField>
            ) : (
              <>
                <ClayField label="Desde">
                  <ClayInput type="date" value={desde} max={hoyIso()} onChange={(e) => setDesde(e.target.value)} />
                </ClayField>
                <ClayField label="Hasta">
                  <ClayInput type="date" value={hasta} max={hoyIso()} onChange={(e) => setHasta(e.target.value)} />
                </ClayField>
              </>
            )}
          </div>
          {rangoInvalido && (
            <p role="alert" className="mt-3 text-sm text-(--sw-danger)">
              Elige las dos fechas y que &quot;Desde&quot; no sea posterior a &quot;Hasta&quot;.
            </p>
          )}
        </ClayCard>
      )}

      {!esAdministrador && (
        <p className="text-sm text-(--sw-ink-soft)">Como recepcionista solo puedes consultar las ventas de hoy.</p>
      )}

      <VentasCard datos={ventas} />

      {esAdministrador && (
        <>
          <ServiciosYPrendasCard datos={serviciosYPrendas} />
          <div className="grid grid-cols-1 gap-6 sm:grid-cols-2">
            <ClientesFrecuentesCard datos={clientesFrecuentes} />
            <OrdenesPorEstadoCard datos={ordenesPorEstado} />
          </div>
          <FidelizacionCard datos={fidelizacion} />
        </>
      )}
    </div>
  );
}
