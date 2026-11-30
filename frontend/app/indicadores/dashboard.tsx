"use client";

import Link from "next/link";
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
import { ClayBadge, ClayButton, ClayCard, ClayField, ClayInput } from "../components/ui/clay";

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
          <ul className="mt-3 flex flex-col gap-1 text-sm text-(--sw-ink-soft)">
            {datos.por_dia.map((fila) => (
              <li key={fila.fecha} className="flex justify-between gap-4">
                <span>{formatFecha(fila.fecha)}</span>
                <span className="font-semibold text-(--sw-ink) tabular-nums">{formatCOP(fila.total)}</span>
              </li>
            ))}
          </ul>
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
        <div className="mt-3 grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div>
            <h3 className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">Servicios</h3>
            <ul className="mt-2 flex flex-col gap-1 text-sm">
              {datos.servicios.map((s) => (
                <li key={s.id} className="flex justify-between gap-4">
                  <span className="text-(--sw-ink)">{s.nombre}</span>
                  <span className="text-(--sw-ink-soft) tabular-nums">
                    {s.cantidad} · {formatCOP(s.valor)}
                  </span>
                </li>
              ))}
            </ul>
          </div>
          <div>
            <h3 className="text-xs font-bold tracking-wide text-(--sw-ink-soft) uppercase">Tipos de prenda</h3>
            <ul className="mt-2 flex flex-col gap-1 text-sm">
              {datos.tipos_de_prenda.map((t) => (
                <li key={t.id} className="flex justify-between gap-4">
                  <span className="text-(--sw-ink)">{t.nombre}</span>
                  <span className="text-(--sw-ink-soft) tabular-nums">
                    {t.cantidad} · {formatCOP(t.valor)}
                  </span>
                </li>
              ))}
            </ul>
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
        <ul className="mt-3 flex flex-col gap-1 text-sm">
          {datos.clientes.map((c) => (
            <li key={c.id} className="flex justify-between gap-4">
              <Link href={`/clientes/${c.id}/ordenes`} className="text-(--sw-ink) underline">
                {c.nombre_completo}
              </Link>
              <span className="text-(--sw-ink-soft) tabular-nums">{c.ordenes} ordenes</span>
            </li>
          ))}
        </ul>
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
      <ul className="mt-3 flex flex-col gap-1 text-sm">
        {datos.estados.map((fila) => (
          <li key={fila.estado} className="flex justify-between gap-4">
            <span className="text-(--sw-ink)">{fila.estado}</span>
            <span className="text-(--sw-ink-soft) tabular-nums">{fila.ordenes}</span>
          </li>
        ))}
      </ul>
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
      <div className="mt-4 flex flex-wrap gap-2">
        {datos.clientes_por_clasificacion.map((fila) => (
          <ClayBadge key={fila.clasificacion}>
            {fila.clasificacion}: {fila.clientes}
          </ClayBadge>
        ))}
      </div>
    </ClayCard>
  );
}

export default function IndicadoresDashboard({ rol }: { rol: Rol }) {
  const esAdministrador = rol === "administrador";
  const [modo, setModo] = useState<"dia" | "mes">("dia");
  const [dia, setDia] = useState(hoyIso());
  const [mes, setMes] = useState(mesDeHoy());

  const filtro: FiltroIndicador = modo === "dia" ? { dia } : { mes };
  const claveFiltro = modo === "dia" ? `dia:${dia}` : `mes:${mes}`;
  const claveAdmin = esAdministrador ? claveFiltro : "";

  const ventas = useCargaPorClave<Ventas>(claveFiltro, () => leer(getVentas(filtro)));
  const serviciosYPrendas = useCargaPorClave<ServiciosYPrendas>(claveAdmin, () =>
    esAdministrador ? leer(getServiciosYPrendas(filtro)) : Promise.resolve("cargando"),
  );
  const clientesFrecuentes = useCargaPorClave<ClientesFrecuentes>(claveAdmin, () =>
    esAdministrador ? leer(getClientesFrecuentes(filtro)) : Promise.resolve("cargando"),
  );
  const fidelizacion = useCargaPorClave<IndicadoresFidelizacion>(claveAdmin, () =>
    esAdministrador ? leer(getIndicadoresFidelizacion(filtro)) : Promise.resolve("cargando"),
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
            </div>
            {modo === "dia" ? (
              <ClayField label="Dia">
                <ClayInput type="date" value={dia} max={hoyIso()} onChange={(e) => setDia(e.target.value)} />
              </ClayField>
            ) : (
              <ClayField label="Mes">
                <ClayInput type="month" value={mes} max={mesDeHoy()} onChange={(e) => setMes(e.target.value)} />
              </ClayField>
            )}
          </div>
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
