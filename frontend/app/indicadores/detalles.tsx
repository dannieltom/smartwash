"use client";

import Link from "next/link";
import { useEffect, useRef, type ReactNode } from "react";

import type { Cliente, ClienteInactivo, EstadoOrden, Orden, Pagina, Promocion } from "@/lib/api";
import { formatCOP, formatFecha } from "@/lib/format";
import { CargandoOError, type Datos } from "./carga";

function Panel({ titulo, onCerrar, children }: { titulo: string; onCerrar: () => void; children: ReactNode }) {
  const ventana = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    if (ventana.current && !ventana.current.open) ventana.current.showModal();
  }, []);

  return (
    <dialog
      ref={ventana}
      aria-label={titulo}
      onClose={onCerrar}
      onClick={(e) => {
        if (e.target === ventana.current) onCerrar();
      }}
      className="m-auto max-h-[80vh] w-[min(34rem,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-(--sw-hairline) bg-(--sw-surface) p-0 text-(--sw-ink) shadow-2xl backdrop:bg-black/60 backdrop:backdrop-blur-sm motion-safe:animate-[sw-aparece_0.2s_ease-out]"
    >
      <div className="flex items-start justify-between gap-4 border-b border-(--sw-hairline) px-5 py-4">
        <h3 className="text-base font-bold text-(--sw-ink)">{titulo}</h3>
        <button
          type="button"
          onClick={onCerrar}
          aria-label="Cerrar"
          className="-mt-1 -mr-2 flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-full text-xl leading-none text-(--sw-ink-soft) hover:bg-(--sw-guias) hover:text-(--sw-ink) focus-visible:ring-2 focus-visible:ring-(--sw-viz-1) focus-visible:outline-none"
        >
          ×
        </button>
      </div>
      <div className="max-h-[calc(80vh-4.5rem)] overflow-y-auto px-5 py-4">{children}</div>
    </dialog>
  );
}

function Estado({ datos }: { datos: "cargando" | "error" | null }) {
  return <CargandoOError datos={datos} />;
}

function Filas({ children }: { children: ReactNode }) {
  return <ul className="m-0 flex list-none flex-col divide-y divide-(--sw-hairline) p-0 text-sm">{children}</ul>;
}

function Fila({
  href,
  principal,
  secundario,
  derecha,
}: {
  href: string;
  principal: string;
  secundario: string;
  derecha: string;
}) {
  return (
    <li>
      <Link href={href} className="flex items-center justify-between gap-4 rounded-md px-1 py-2 hover:bg-(--sw-guias)">
        <span className="min-w-0">
          <span className="block truncate font-semibold text-(--sw-ink) underline">{principal}</span>
          <span className="block truncate text-xs text-(--sw-ink-soft)">{secundario}</span>
        </span>
        <span className="shrink-0 text-right text-(--sw-ink) tabular-nums">{derecha}</span>
      </Link>
    </li>
  );
}

function Mas({ total, mostradas, href, nombre }: { total: number; mostradas: number; href: string; nombre: string }) {
  if (total <= mostradas) return null;
  return (
    <p className="mt-3 text-xs text-(--sw-ink-soft)">
      Se muestran {mostradas} de {total}.{" "}
      <Link href={href} className="font-semibold text-(--sw-ink) underline">
        Ver todas en {nombre}
      </Link>
    </p>
  );
}

export function PanelOrdenes({
  estado,
  datos,
  onCerrar,
}: {
  estado: EstadoOrden;
  datos: Datos<Pagina<Orden>>;
  onCerrar: () => void;
}) {
  const cargada = datos !== "cargando" && datos !== "error" && datos !== null;
  return (
    <Panel
      titulo={cargada ? `Ordenes en estado ${estado} (${datos.total})` : `Ordenes en estado ${estado}`}
      onCerrar={onCerrar}
    >
      {!cargada ? (
        <Estado datos={datos} />
      ) : datos.resultados.length === 0 ? (
        <p className="text-sm text-(--sw-ink-soft)">No hay ordenes en este estado.</p>
      ) : (
        <>
          <Filas>
            {datos.resultados.map((o) => (
              <Fila
                key={o.id}
                href={`/ordenes/${o.id}`}
                principal={o.codigo}
                secundario={`${o.cliente_nombre} · ${formatFecha(o.creado_en.slice(0, 10))}`}
                derecha={formatCOP(o.valor_total)}
              />
            ))}
          </Filas>
          <Mas
            total={datos.total}
            mostradas={datos.resultados.length}
            href={`/ordenes?estado=${encodeURIComponent(estado)}`}
            nombre="Ordenes"
          />
        </>
      )}
    </Panel>
  );
}

export function PanelClientes({
  clasificacion,
  datos,
  onCerrar,
}: {
  clasificacion: Cliente["clasificacion"];
  datos: Datos<Pagina<Cliente>>;
  onCerrar: () => void;
}) {
  const cargada = datos !== "cargando" && datos !== "error" && datos !== null;
  return (
    <Panel
      titulo={cargada ? `Clientes ${clasificacion} (${datos.total})` : `Clientes ${clasificacion}`}
      onCerrar={onCerrar}
    >
      {!cargada ? (
        <Estado datos={datos} />
      ) : datos.resultados.length === 0 ? (
        <p className="text-sm text-(--sw-ink-soft)">No hay clientes con esta clasificacion.</p>
      ) : (
        <>
          <p className="mb-1 text-xs text-(--sw-ink-soft)">Toca un cliente para ver las ordenes que hizo.</p>
          <Filas>
            {datos.resultados.map((c) => (
              <Fila
                key={c.id}
                href={`/clientes/${c.id}/ordenes`}
                principal={c.nombre_completo}
                secundario={`Documento ${c.documento}`}
                derecha={`${c.puntos} pts`}
              />
            ))}
          </Filas>
          <Mas
            total={datos.total}
            mostradas={datos.resultados.length}
            href={`/clientes?clasificacion=${encodeURIComponent(clasificacion)}`}
            nombre="Clientes"
          />
        </>
      )}
    </Panel>
  );
}

export function PanelPromociones({ datos, onCerrar }: { datos: Datos<Promocion[]>; onCerrar: () => void }) {
  const vigentes = Array.isArray(datos) ? datos.filter((p) => p.disponible) : [];
  return (
    <Panel titulo={`Promociones vigentes${Array.isArray(datos) ? ` (${vigentes.length})` : ""}`} onCerrar={onCerrar}>
      {!Array.isArray(datos) ? (
        <Estado datos={datos as "cargando" | "error" | null} />
      ) : vigentes.length === 0 ? (
        <p className="text-sm text-(--sw-ink-soft)">No hay promociones vigentes hoy.</p>
      ) : (
        <ul className="m-0 flex list-none flex-col divide-y divide-(--sw-hairline) p-0 text-sm">
          {vigentes.map((p) => (
            <li key={p.id} className="flex items-start justify-between gap-4 py-2">
              <span className="min-w-0">
                <span className="block font-semibold text-(--sw-ink)">{p.nombre}</span>
                <span className="block text-xs text-(--sw-ink-soft)">
                  Hasta {formatFecha(p.vigente_hasta)}
                  {p.segmentos.length > 0 && ` · Para ${p.segmentos.join(", ")}`}
                </span>
              </span>
              <span className="shrink-0 font-semibold text-(--sw-ink) tabular-nums">
                {p.tipo === "porcentaje" ? `${Number(p.valor)}%` : formatCOP(p.valor)}
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-3 text-xs">
        <Link href="/fidelizacion/promociones" className="font-semibold text-(--sw-ink) underline">
          Administrar promociones
        </Link>
      </p>
    </Panel>
  );
}

export function PanelInactivos({
  datos,
  onCerrar,
}: {
  datos: Datos<ClienteInactivo[] | "sin-reglas">;
  onCerrar: () => void;
}) {
  return (
    <Panel titulo={`Clientes inactivos${Array.isArray(datos) ? ` (${datos.length})` : ""}`} onCerrar={onCerrar}>
      {datos === "sin-reglas" ? (
        <p className="text-sm text-(--sw-ink-soft)">
          Aun no hay reglas de inactividad.{" "}
          <Link href="/fidelizacion" className="font-semibold text-(--sw-ink) underline">
            Configurarlas
          </Link>
        </p>
      ) : !Array.isArray(datos) ? (
        <Estado datos={datos as "cargando" | "error" | null} />
      ) : datos.length === 0 ? (
        <p className="text-sm text-(--sw-ink-soft)">No hay clientes inactivos.</p>
      ) : (
        <>
          <p className="mb-1 text-xs text-(--sw-ink-soft)">Toca un cliente para ver las ordenes que hizo.</p>
          <Filas>
            {datos.map((c) => (
              <Fila
                key={c.id}
                href={`/clientes/${c.id}/ordenes`}
                principal={c.nombre_completo}
                secundario={`${c.clasificacion} · Ultima actividad ${formatFecha(c.ultima_actividad)}`}
                derecha={`${c.dias_inactivo} dias`}
              />
            ))}
          </Filas>
        </>
      )}
    </Panel>
  );
}
